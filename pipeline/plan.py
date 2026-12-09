import json
import re
import sqlite3

from . import config as C
from .util import ulid


def _con():
    return sqlite3.connect(C.CLAIMS_DB)


def _qcon():
    return sqlite3.connect(C.QUEUE_DB)


def init():
    cc = _con()
    cc.execute("drop table if exists claims")
    cc.execute("""create table claims(
        claim_id text primary key, topology text, obj_id text, obj_kind text,
        obj_name text, country text, objtype text, attr text, current_value text,
        s0_join text, s0_result text, bucket text)""")
    qq = _qcon()
    qq.execute("drop table if exists jobs")
    qq.execute("""create table jobs(
        job_id text primary key, priority int, topology text, country text,
        objtype text, attr_bucket text, object_ids text,
        status text default 'pending', lease_until real default 0,
        attempts int default 0, worker int default -1, run_id text default '')""")
    return cc, qq


def add_claim(cc, topology, obj_id, obj_kind, obj_name, country, objtype,
              attr, current, s0_join, s0_result, bucket):
    cid = f"C-{topology}-{obj_id}-{attr}"
    cc.execute("insert or replace into claims values(?,?,?,?,?,?,?,?,?,?,?,?)",
               (cid, topology, str(obj_id), obj_kind, obj_name, country,
                objtype, attr, current, s0_join, s0_result, bucket))


def chunked_job(qq, priority, topology, country, objtype, bucket, obj_ids, cap):
    obj_ids = sorted(obj_ids)
    for i in range(0, len(obj_ids), cap):
        qq.execute("insert into jobs(job_id,priority,topology,country,objtype,"
                   "attr_bucket,object_ids) values(?,?,?,?,?,?,?)",
                   (ulid(), priority, topology, country or "??", objtype, bucket,
                    json.dumps(obj_ids[i:i + cap])))


def _join_map(jc, table, keycol="obj"):
    out = {}
    for r in jc.execute(f"select * from {table}"):
        out[str(r[0])] = r
    return out


def plan_cc(cc, qq, topo, jc):
    # 1. CH4 pipe DN where a vector reference corroborates the route (J-08)
    dn = {}
    for obj, ref, dist in jc.execute("select obj, ref_file, dist_km from route_match"):
        dn[obj] = f"J-08 route corroborated by {ref} ({dist} km)"
    for eid, name, cc_, dia in topo.execute(
            "select id, name, country, diameter_mm from elements "
            "where topology='CH4' and type='pipe'"):
        if f"CH4:{eid}" in dn:
            add_claim(cc, "CH4", eid, "element", name, cc_, "pipe", "diameter",
                      dia, "J-08", dn[f"CH4:{eid}"], "dn")
    objs = [r[0] for r in cc.execute(
        "select obj_id from claims where topology='CH4' and bucket='dn'")]
    by_cc = {}
    for (oid,) in [(o,) for o in objs]:
        row = cc.execute("select country from claims where topology='CH4' "
                         "and obj_id=? and bucket='dn'", (oid,)).fetchone()
        by_cc.setdefault(row[0], []).append(oid)
    for k, v in by_cc.items():
        chunked_job(qq, 1, "CH4", k, "pipe", "dn", v, 25)

    # 2. H2 project attribution / DN / new-vs-repurposed (J-01/J-02/J-03/J-12)
    j03 = {r[0]: r[1] for r in jc.execute("select obj, code from j03")}
    corr = {str(r[0]): r for r in jc.execute(
        "select h2_id, ch4_id, dist_km from h2_corroborated")}
    fams = {}
    for pid, rep, members, ncl, ccs, spread in jc.execute(
            "select pid, rep, members, n_clusters, countries, spread_km from j01"):
        for eid in json.loads(members):
            fams[str(eid)] = (pid, ncl, spread)
    rows = topo.execute(
        "select id, name, alias, country, diameter_mm from elements "
        "where topology='H2' and type='pipe'").fetchall()
    attrib, dn_h2, nvr = {}, {}, {}
    for eid, name, alias, cc_, dia in rows:
        eid = str(eid)
        fam = fams.get(eid)
        kind = None
        m = re.search(r"\b(rp|nb)\b", (alias or "").lower())
        if m:
            kind = "repurposed" if m.group(1) == "rp" else "new"
        if fam:
            pid, ncl, spread = fam
            s0 = f"J-01 alias {alias} -> project {pid}"
            if ncl > 1:
                s0 += f" | J-02 INCOHERENT: {ncl} clusters, spread ~{spread} km"
            code = j03.get(f"H2:{eid}")
            s0 += f" | J-03 candidate {code}" if code else " | J-03 none"
            add_claim(cc, "H2", eid, "element", name, cc_, "pipe", "alias",
                      alias, "J-01", s0, "project_attribution")
            attrib.setdefault(cc_, []).append(eid)
            add_claim(cc, "H2", eid, "element", name, cc_, "pipe", "diameter",
                      dia, "J-03", s0, "dn")
            dn_h2.setdefault(cc_, []).append(eid)
        if kind:
            s0 = f"alias token -> {kind}"
            if eid in corr:
                s0 += f" | J-12 CH4 pipe {corr[eid][1]} at {corr[eid][2]} km (repurposing-plausible)"
            add_claim(cc, "H2", eid, "element", name, cc_, "pipe", "params.kind",
                      kind, "J-01/J-12", s0, "new_vs_repurposed")
            nvr.setdefault(cc_, []).append(eid)
    for k, v in attrib.items():
        chunked_job(qq, 2, "H2", k, "pipe", "project_attribution", v, 20)
    for k, v in dn_h2.items():
        chunked_job(qq, 2, "H2", k, "pipe", "dn", v, 20)
    for k, v in nvr.items():
        chunked_job(qq, 2, "H2", k, "pipe", "new_vs_repurposed", v, 30)


def plan_infra(cc, qq, topo, jc):
    # 3./4./5. CS / UGS / LNG identity vs reference registers (J-07/J-05/J-06)
    for bucket, prio, objtype in (("cs", 3, "compressor_station"),
                                  ("ugs", 4, "storage"),
                                  ("lng", 4, "lng")):
        groups = {}
        for kind, obj, ref_id, ref_name, dist, ns in jc.execute(
                "select kind,obj,ref_id,ref_name,dist_km,name_score from infra_join "
                "where kind=?", (bucket,)):
            topo_, oid = obj.split(":")
            r = topo.execute(
                f"select name, alias, country from {obj_kind_table(oid, bucket)} "
                "where topology=? and id=?",
                (topo_, int(oid))).fetchone()
            if not r:
                continue
            name, alias, cc_ = r
            s0 = f"NN match {dist} km -> {ref_name} [{ref_id}], name_score {ns}"
            add_claim(cc, topo_, oid, obj_kind(oid, bucket), name, cc_, objtype,
                      "alias", alias, "J-07" if bucket == "cs" else
                      ("J-05" if bucket == "ugs" else "J-06"), s0, bucket)
            groups.setdefault((topo_, cc_), []).append(str(oid))
        for (t_, k), v in groups.items():
            chunked_job(qq, prio, t_, k, objtype, bucket, v, 20)

    # 6. TPP identity (J-04: ENTSO-E ids in node_ctx params)
    groups = {}
    for nid, name, cc_, raw in topo.execute(
            "select n.id, n.name, n.country, x.raw from nodes n "
            "join node_ctx x on x.topology=n.topology and x.name=n.name "
            "where n.topology='CH4' and json_extract(x.raw,'$.type')='TPP'"):
        entsoe = ""
        try:
            params = json.loads(json.loads(raw).get("params") or "{}")
            if isinstance(params, dict):
                entsoe = params.get("entsoe_id") or params.get("entsoe") or ""
        except (ValueError, TypeError):
            pass
        add_claim(cc, "CH4", nid, "node", name, cc_, "tpp", "params.entsoe_id",
                  entsoe, "J-04", f"params entsoe_id={entsoe or 'absent'}", "tpp")
        groups.setdefault(cc_, []).append(str(nid))
    for k, v in groups.items():
        chunked_job(qq, 5, "CH4", k, "tpp", "tpp", v, 25)

    # 7. IC country pair (J-10)
    groups = {}
    for t, obj, name in jc.execute("select topology, obj, name from ic_flags"):
        kind, oid = obj.split(":")
        add_claim(cc, t, oid, kind, name, None, "ic", "params.country_pair",
                  "", "J-10", f"IC name {name}", "ic")
        groups.setdefault(t, []).append(str(oid))
    for k, v in groups.items():
        chunked_job(qq, 6, k, "EU", "ic", "ic", v, 30)


def obj_kind(oid, bucket):
    return "element" if bucket == "cs" else "node"


def obj_kind_table(oid, bucket):
    return "elements" if bucket == "cs" else "nodes"


def plan_qc(cc, jc, topo):
    n = 0
    for t, oid, flag, detail in jc.execute("select topology,id,flag,detail from qc_flags"):
        add_claim(cc, t, oid, "node", "", None, "qc", flag, "", "J-11",
                  detail, "qc")
        n += 1
    print(f"J-11 QC claims: {n} (deterministic, no LLM jobs)")


def run():
    cc, qq = init()
    topo = sqlite3.connect(C.TOPOLOGY_DB)
    jc = sqlite3.connect(C.JOINS_DB)
    plan_cc(cc, qq, topo, jc)
    plan_infra(cc, qq, topo, jc)
    plan_qc(cc, jc, topo)
    cc.commit()
    qq.commit()
    n_claims = cc.execute("select count(*) from claims").fetchone()[0]
    print(f"claims: {n_claims}")
    for r in qq.execute("select priority, topology, attr_bucket, count(*) "
                        "from jobs group by 1,2,3 order by 1"):
        print("  jobs", r)
    print("jobs:", qq.execute("select count(*) from jobs").fetchone()[0])


if __name__ == "__main__":
    run()
