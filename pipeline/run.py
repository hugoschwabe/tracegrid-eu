import argparse
import json
import os
import re
import signal
import sqlite3
import threading
import time

from tqdm import tqdm

from . import agent, config as C, gates, retrieve
from .util import jl_append, sha256_bytes, sha256_file, ulid, now_iso

_lock = threading.Lock()
_done = [0]
_stop = threading.Event()
_bar = [None]


def _shard_filter(shard):
    filt, args = "", []
    if shard:
        parts = shard.split("/")
        cols = ["topology", "country", "attr_bucket"]
        conds = []
        for col, val in zip(cols, parts):
            if val:
                conds.append(f"{col}=?")
                args.append(val)
        if conds:
            filt = " and " + " and ".join(conds)
    return filt, args


def _stopped():
    return _stop.is_set() or C.STOP_FILE.exists()


_KILLED = re.compile(r"rc=(-\d+|128|137|143)\b")


def _current_version():
    ns = [int(d[1:]) for d in os.listdir(C.TOPOLOGIES)
          if re.fullmatch(r"v\d{4}", d)] if C.TOPOLOGIES.exists() else []
    return f"v{max(ns):04d}" if ns else "v0000"


def _active_path():
    return C.RUNS / "active.json"


def _load_active():
    try:
        return json.loads(_active_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _set_active(key, run_id):
    d = _load_active()
    if run_id is None:
        d.pop(key, None)
    else:
        d[key] = run_id
    _active_path().write_text(json.dumps(d, indent=1) + "\n",
                              encoding="utf-8")


def _request_stop(*_):
    _stop.set()
    agent.kill_all()


def _claim(qq, worker, shard, now, run_id):
    filt, args = _shard_filter(shard)
    qq.execute(
        "update jobs set status='claimed', lease_until=?, worker=?, run_id=? "
        "where job_id = (select job_id from jobs where "
        "(status='pending' or (status='claimed' and lease_until<?))" + filt +
        " order by priority, job_id limit 1)",
        [now + C.LEASE_TTL_S, worker, run_id, now] + args)
    row = qq.execute(
        "select job_id, priority, topology, country, objtype, attr_bucket, "
        "object_ids, run_id from jobs where worker=? and run_id=? and "
        "status='claimed' order by job_id limit 1", (worker, run_id)).fetchone()
    qq.commit()
    return row


def _fetch_claims(cc, topology, country, objtype, bucket, obj_ids):
    # country is only a job label: claims may have NULL country ('??'/'EU'
    # buckets), so they must not be filtered on it or they become unreachable
    q = ("select claim_id, obj_id, obj_kind, obj_name, attr, current_value, "
         "s0_join, s0_result, bucket from claims where topology=? "
         "and objtype=? and bucket=? and obj_id in (%s)" %
         ",".join("?" * len(obj_ids)))
    out = []
    for r in cc.execute(q, [topology, objtype, bucket] + obj_ids):
        out.append({"claim_id": r[0], "object_id": r[1], "obj_kind": r[2],
                    "obj_name": r[3], "attr": r[4], "current_value": r[5],
                    "s0_join": r[6], "s0_result": r[7], "bucket": r[8]})
    return out


def _snip_clean(snippets):
    return [{k: v for k, v in s.items() if not k.startswith("_")}
            for s in snippets]


def process_job(row, worker, run_id, rdir, idx, manifest_sha, topo_ver):
    job_id, priority, topology, country, objtype, bucket, obj_ids, _ = row
    obj_ids = json.loads(obj_ids)
    t0 = time.time()
    cc = sqlite3.connect(C.CLAIMS_DB)
    qq = sqlite3.connect(C.QUEUE_DB)
    job = {"job_id": job_id, "topology": topology, "country": country,
           "objtype": objtype, "attr_bucket": bucket,
           "_sandbox": os.path.join(rdir, "sandbox", job_id)}
    os.makedirs(job["_sandbox"], exist_ok=True)
    claims = _fetch_claims(cc, topology, country, objtype, bucket, obj_ids)
    if not claims:
        qq.execute("update jobs set status='skipped' where job_id=?", (job_id,))
        qq.commit()
        jl_append(os.path.join(rdir, "events.jsonl"),
                  {"job_id": job_id, "status": "skipped", "verdict": "no_claims",
                   "ts": now_iso()})
        with _lock:
            _done[0] += 1
            if _bar[0] is not None:
                _bar[0].update(1)
                _bar[0].set_postfix_str(f"{country}/{objtype}/{bucket} NO CLAIMS")
        print(f"warning: job {job_id} ({topology}/{country}/{objtype}/{bucket}) "
              f"matched 0 claims -> skipped")
        cc.close()
        return
    flags = []
    topo = sqlite3.connect(C.TOPOLOGY_DB)
    jc = sqlite3.connect(C.JOINS_DB)
    for cl in claims:
        for f in jc.execute(
                "select flag, detail from qc_flags where topology=? and id=?",
                (topology, int(cl["object_id"]) if str(cl["object_id"]).isdigit() else -1)):
            flags.append({"object_id": cl["object_id"], "flag": f[0], "detail": f[1]})
    snippets = retrieve.retrieve(idx, claims, country, jc=jc)
    prompt, (raw, parsed) = agent.proposer(job, claims, snippets, flags)
    tpath = os.path.join(rdir, "transcripts", job_id + ".jsonl")
    jl_append(tpath, {"stage": "proposer", "prompt": prompt, "raw": raw})
    created = now_iso()
    record = {
        "job_id": job_id, "run_id": run_id, "worker": worker, "seq": int(t0),
        "created_utc": created, "closed_utc": now_iso(),
        "scope": {"topology": topology, "country": country,
                  "object_type": objtype, "attr_bucket": bucket,
                  "object_ids": [cl["object_id"] for cl in claims]},
        "priority": priority,
        "inputs": {
            "corpus_manifest_sha256": manifest_sha, "topology_version": topo_ver,
            "claims": [{"claim_id": cl["claim_id"],
                        "current_value": cl["current_value"],
                        "s0_join": cl["s0_join"], "s0_result": cl["s0_result"]}
                       for cl in claims],
            "retrieval": {"queries": [bucket, country, topology],
                          "snippets": _snip_clean(snippets)},
            "prompt": {"template": "verify_generic",
                       "sha256": agent.template_hash("verify_generic.md"),
                       "model_id": C.MODEL, "params": {"temperature": 0}}},
        "transcript_ref": {"path": os.path.relpath(tpath, C.ROOT),
                           "sha256": sha256_file(tpath)},
        "rule_ids": sorted({j for cl in claims for j in
                            str(cl["s0_join"]).replace("/", " ").split()
                            if j.startswith("J-")}),
    }
    if parsed is None and (_stopped() or _KILLED.search(raw or "")):
        # interrupted by stop/signal, not a bad model answer: keep it claimable
        qq.execute("update jobs set status='pending', lease_until=0, worker=-1 "
                   "where job_id=?", (job_id,))
        qq.commit()
        jl_append(os.path.join(rdir, "events.jsonl"),
                  {"job_id": job_id, "status": "killed",
                   "wall_s": round(time.time() - t0, 1), "ts": now_iso()})
        topo.close()
        jc.close()
        cc.close()
        return
    if parsed is None:
        record.update({"verdict": "flag", "confidence": "C",
                       "raw_response": {"text": raw[:4000],
                                        "sha256": sha256_bytes(raw.encode())},
                       "evidence": [], "gates": {"schema_valid": False,
                                                 "details": "unparseable response"},
                       "critic": {"verdict": "disagree", "notes": "not run"},
                       "patch_eligible": False, "ops": [], "gaps": []})
        status = "failed"
    else:
        kind_map = {cl["object_id"]: cl["obj_kind"] for cl in claims}
        for f in parsed.get("findings", []):
            f["target_kind"] = kind_map.get(str(f.get("object_id")), "element")
        if parsed.get("findings"):
            cprompt, (craw, cparsed) = agent.critic(job, claims, snippets,
                                                    parsed, flags)
            jl_append(tpath, {"stage": "critic", "prompt": cprompt, "raw": craw})
            cv = (cparsed or {}).get("verdict", "disagree")
            cnotes = (cparsed or {}).get("notes", "")
            craw_full = craw
            if cv == "disagree" and cparsed:
                pf = {str(p.get("object_id")): p.get("ok")
                      for p in cparsed.get("per_finding", [])
                      if isinstance(p, dict)}
                if pf:
                    kept = [f for f in parsed["findings"]
                            if pf.get(str(f.get("object_id")), True)
                            is not False]
                    if kept and len(kept) < len(parsed["findings"]):
                        cnotes = (f"partial refutation: dropped "
                                  f"{len(parsed['findings']) - len(kept)}; "
                                  + cnotes)
                        parsed["findings"] = kept
                        cv = "agree"
        else:
            cv, cnotes, craw_full = "agree", "vacuous: no findings", ""
        g, evidence, ops, pe, verdict = gates.evaluate(parsed, snippets,
                                                       topology, cv)
        if cv == "disagree":
            pe = False
            verdict = "flag"
        record["findings"] = parsed.get("findings", [])
        record.update({
            "raw_response": {"text": raw[:8000],
                             "sha256": sha256_bytes(raw.encode())},
            "evidence": evidence, "gates": g,
            "critic": {"verdict": cv, "notes": cnotes[:1000],
                       "raw": craw_full[:4000]},
            "verdict": verdict,
            "verdict_model": g.get("verdict_model", parsed["verdict"]),
            "confidence": parsed["confidence"],
            "patch_eligible": pe, "ops": ops,
            "gaps": parsed.get("gaps", [])})
        if pe and not ops:
            record["gates"]["details"] += "; patch_eligible but no XML-mapped ops"
        status = "done"
    record["transcript_ref"]["sha256"] = sha256_file(tpath)
    with _lock:
        _done[0] += 1
        if _bar[0] is not None:
            _bar[0].update(1)
            _bar[0].set_postfix_str(
                f"{country}/{objtype}/{bucket} {record['verdict']} "
                f"{int(time.time() - t0)}s")
    jl_append(os.path.join(rdir, "ledger", f"worker-{worker}.jsonl"), record)
    jl_append(os.path.join(rdir, "events.jsonl"),
              {"job_id": job_id, "status": status, "wall_s": round(time.time() - t0, 1),
               "n_snippets": len(snippets), "verdict": record["verdict"], "ts": now_iso()})
    qq.execute("update jobs set status=?, attempts=attempts+1 where job_id=?",
               (status, job_id))
    qq.commit()
    topo.close()
    jc.close()
    cc.close()


def _worker(k, run_id, rdir, manifest_sha, shard, limit, topo_ver):
    idx = sqlite3.connect(str(C.TEXT_IDX_DB))
    qq = sqlite3.connect(C.QUEUE_DB, timeout=30)
    while not _stopped():
        with _lock:
            if limit and _done[0] + _claimed_n[0] >= limit:
                break
            _claimed_n[0] += 1
        row = _claim(qq, k, shard, time.time(), run_id)
        if row is None:
            break
        try:
            process_job(row, k, run_id, rdir, idx, manifest_sha, topo_ver)
        except Exception:
            import traceback
            traceback.print_exc()
            qq.execute("update jobs set status='pending', lease_until=0 "
                       "where job_id=?", (row[0],))
            qq.commit()
    qq.execute("update jobs set status='pending', lease_until=0, worker=-1 "
               "where worker=? and run_id=? and status='claimed'", (k, run_id))
    qq.commit()
    idx.close()
    qq.close()


_claimed_n = [0]


def run(workers=None, shard=None, run_id=None, limit=0, fresh=False):
    workers = workers or C.WORKERS
    key = shard or "ALL"
    if not run_id and not fresh:
        run_id = _load_active().get(key)
        if run_id:
            print(f"resuming run {run_id} for shard {key} "
                  f"(same command resumes; --fresh starts new)")
    run_id = run_id or ulid()
    rdir = C.RUNS / run_id
    os.makedirs(rdir / "ledger", exist_ok=True)
    os.makedirs(rdir / "transcripts", exist_ok=True)
    if C.STOP_FILE.exists():
        C.STOP_FILE.unlink()
    _stop.clear()
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    manifest_sha = sha256_file(C.MANIFEST)
    print(f"run {run_id}: building retrieval index...")
    retrieve.build()
    filt, args = _shard_filter(shard)
    qq = sqlite3.connect(C.QUEUE_DB)
    cur = qq.execute("update jobs set status='pending', lease_until=0, "
                     "worker=-1 where status='claimed'" + filt, args)
    if cur.rowcount:
        print(f"run {run_id}: reclaimed {cur.rowcount} stale claimed job(s) "
              f"(assumes no other run process is active on this shard)")
    qq.commit()
    done_n = qq.execute("select count(*) from jobs where status='done'" +
                        filt, args).fetchone()[0]
    total = qq.execute("select count(*) from jobs where status='pending'" +
                       filt, args).fetchone()[0]
    if done_n:
        print(f"run {run_id}: {done_n} done, {total} pending for this shard")
    _set_active(key, run_id)
    qq.close()
    if limit:
        total = min(total, limit)
    _bar[0] = tqdm(total=total, unit="job", desc=run_id)
    print(f"run {run_id}: workers={workers} inflight<={C.MAX_INFLIGHT} "
          f"shard={shard} limit={limit or 'all'} "
          f"(stop: `python -m pipeline stop` or Ctrl-C)")
    topo_ver = _current_version()
    ths = [threading.Thread(target=_worker,
                            args=(k, run_id, rdir, manifest_sha, shard, limit,
                                  topo_ver))
           for k in range(workers)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    _bar[0].close()
    _bar[0] = None
    qq = sqlite3.connect(C.QUEUE_DB)
    qq.execute("update jobs set status='pending', lease_until=0, worker=-1 "
               "where run_id=? and status='claimed'", (run_id,))
    qq.commit()
    left = qq.execute("select count(*) from jobs where status='pending'" +
                      filt, args).fetchone()[0]
    qq.close()
    if C.STOP_FILE.exists():
        C.STOP_FILE.unlink()
    stopped = _stopped()
    if not left and not limit:
        _set_active(key, None)
    elif stopped:
        print(f"run {run_id}: resume later with the same command "
              f"(active pointer: {key} -> {run_id})")
    verb = "stopped after" if stopped else "processed"
    print(f"run {run_id}: {verb} {_done[0]} jobs -> {rdir}"
          + (f" ({left} pending left)" if left else ""))
    return run_id


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=C.WORKERS)
    ap.add_argument("--shard", default=None)
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--fresh", action="store_true",
                    help="start a new run instead of resuming the active one")
    a = ap.parse_args()
    run(a.workers, a.shard, a.run_id, a.limit, a.fresh)
