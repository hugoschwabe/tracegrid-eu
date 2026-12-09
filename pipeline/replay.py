"""Offline replay: re-runs the CURRENT gates + verdict derivation over stored
transcripts of a past run - no LLM calls. Regression test for harness changes:
snippets are recovered from the proposer prompt (exactly what the model saw),
_full text from text_idx, then gates.evaluate decides the derived verdict."""
import json
import re
import sqlite3

from . import agent, config as C, gates, retrieve


def _parse_snips(prompt):
    i = prompt.find("EVIDENCE SNIPPETS")
    j = prompt.find("[", i)
    if j < 0:
        return []
    depth = 0
    for k in range(j, len(prompt)):
        if prompt[k] == "[":
            depth += 1
        elif prompt[k] == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(prompt[j:k + 1])
                except ValueError:
                    return []
    return []


def _restore(idx, snips):
    for s in snips:
        loc = s.get("locator", "")
        if loc.endswith("@@"):
            loc = loc[:-2]
        blk = retrieve._block_text(idx, s.get("source_id", ""), loc)
        if blk:
            s["_full"] = blk[2]
        if s.get("dist_km") is not None:
            s["_dist"] = s["dist_km"]
        if s.get("prov"):
            s["_prov"] = s["prov"]
        m = re.search(r"pressure_bar=([\d.]+)", s.get("text", ""))
        if m:
            s["_mop"] = float(m.group(1))
    return snips


def replay_job(idx, rec, rdir):
    tpath = rdir / "transcripts" / (rec["job_id"] + ".jsonl")
    tr = [json.loads(l) for l in open(tpath, encoding="utf-8") if l.strip()]
    props = [t for t in tr if t["stage"] == "proposer"]
    crits = [t for t in tr if t["stage"] == "critic"]
    parsed = agent.parse_json(props[-1]["raw"]) if props else None
    if parsed is None:
        return {"old": rec["verdict"], "new": "flag", "ops": 0, "pe": False,
                "note": "unparseable"}
    snips = _restore(idx, _parse_snips(props[0]["prompt"]))
    cv = "agree"
    if crits:
        cp = agent.parse_json(crits[-1]["raw"])
        cv = (cp or {}).get("verdict", "disagree")
        if cv == "disagree" and cp:
            pf = {str(p.get("object_id")): p.get("ok")
                  for p in cp.get("per_finding", []) if isinstance(p, dict)}
            if pf:
                kept = [f for f in parsed.get("findings", [])
                        if pf.get(str(f.get("object_id")), True) is not False]
                if kept and len(kept) < len(parsed.get("findings", [])):
                    parsed["findings"] = kept
                    cv = "agree"
    g, ev, ops, pe, verdict = gates.evaluate(
        parsed, snips, rec["scope"]["topology"], cv)
    if cv == "disagree":
        pe = False
        verdict = "flag"
    return {"old": rec["verdict"], "new": verdict, "ops": len(ops),
            "pe": pe, "note": g.get("details", "")[:120]}


def run(run_id):
    rdir = C.RUNS / run_id
    recs = [json.loads(l) for l in
            open(rdir / "decisions.jsonl", encoding="utf-8") if l.strip()]
    idx = sqlite3.connect(str(C.TEXT_IDX_DB))
    changes = 0
    n_ops = n_pe = 0
    for rec in recs:
        r = replay_job(idx, rec, rdir)
        n_ops += r["ops"]
        n_pe += 1 if r["pe"] else 0
        mark = " " if r["old"] == r["new"] else "*"
        if r["old"] != r["new"]:
            changes += 1
        print(f"{mark} {rec['job_id'][-6:]} {rec['scope']['attr_bucket']:>20} "
              f"{r['old']:>12} -> {r['new']:<12} ops={r['ops']} "
              f"pe={int(r['pe'])}  {r['note'][:80]}")
    idx.close()
    print(f"\nreplay {run_id}: {len(recs)} jobs, {changes} verdict changes, "
          f"{n_ops} ops, {n_pe} patch-eligible")
