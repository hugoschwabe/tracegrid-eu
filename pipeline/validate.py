"""P0 evidence validation: pressure class, geometry strength, corroboration.

Majority voting over route overlays is invalid on its own: the EU_BASE model
carries coarse nominal diameters while GIS sources carry per-pipe values, and
midpoint overlays routinely hit neighbouring pipelines of a different pressure
class. This pre-pass classifies every dn object's best tier<=3 raw match and
writes qc_flags (surfaced to the LLM as trusted S0 flags):

  numeric_ok        defensible numeric candidate (tier<=3, raw, <=NUMERIC_MATCH_KM,
                    MOP >= NUMERIC_MIN_MOP, value differs from current)
  pressure_mismatch best match sits on a lower-pressure segment
  weak_geometry     best match farther than NUMERIC_MATCH_KM
  solo_doc          numeric_ok but a single document lineage supports the value
"""
import collections
import json
import sqlite3

from . import config as C

_FLAGS = ("numeric_ok", "pressure_mismatch", "weak_geometry", "solo_doc")


def _family(ref):
    r = (ref or "").lower()
    if "fluxys" in r or "arcgis" in r:
        return "fluxys"
    if "netzwerktopologie" in r or "pl_benelux" in r or "gem" in r:
        return "gem"
    return (r.rsplit("/", 1)[-1]) or "unknown"


def run():
    jc = sqlite3.connect(C.JOINS_DB)
    cc = sqlite3.connect(C.CLAIMS_DB)
    cur = {}
    for topo, oid, v in cc.execute(
            "select topology, obj_id, current_value from claims "
            "where bucket='dn'"):
        try:
            cur[(topo, int(oid))] = float(v)
        except (TypeError, ValueError):
            pass
    per = collections.defaultdict(list)
    allrows = collections.defaultdict(list)
    for obj, ref, dist, prov, tier, attrs in jc.execute(
            "select obj, ref_file, dist_km, prov, tier, attrs "
            "from route_feats"):
        t_, _, oid = obj.partition(":")
        if not oid.isdigit() or (t_, int(oid)) not in cur:
            continue
        a = json.loads(attrs or "{}")
        if a.get("dn_mm") is None:
            continue
        rec = (dist or 99.0, ref, a.get("dn_mm"), a.get("pressure_bar"))
        if prov == "imputed":
            continue
        allrows[(t_, int(oid))].append(rec)
        if tier is not None and tier <= C.NUMERIC_MAX_TIER:
            per[(t_, int(oid))].append(rec)
    jc.execute("delete from qc_flags where flag in (%s)"
               % ",".join("?" * len(_FLAGS)), list(_FLAGS))
    n = collections.Counter()
    for key, rows in per.items():
        want = cur[key]
        diff = [r for r in rows if r[2] != want]
        if not diff:
            continue
        best = min(diff)
        dist, ref, dn, mop = best
        if mop is not None and mop < C.NUMERIC_MIN_MOP:
            jc.execute("insert or replace into qc_flags values(?,?,?,?)",
                       (key[0], key[1], "pressure_mismatch",
                        f"MOP={mop} bar for dn={dn} at {dist} km ({ref})"))
            n["pressure_mismatch"] += 1
        elif dist > C.NUMERIC_MATCH_KM:
            jc.execute("insert or replace into qc_flags values(?,?,?,?)",
                       (key[0], key[1], "weak_geometry",
                        f"best tier<={C.NUMERIC_MAX_TIER} match {dist} km "
                        f"({ref})"))
            n["weak_geometry"] += 1
        else:
            fams = {_family(r1) for d1, r1, dn1, m1 in allrows[key]
                    if dn1 == dn and d1 <= C.NUMERIC_MATCH_KM
                    and (m1 is None or m1 >= C.NUMERIC_MIN_MOP)}
            jc.execute("insert or replace into qc_flags values(?,?,?,?)",
                       (key[0], key[1], "numeric_ok",
                        f"dn={dn} at {dist} km, lineages={len(fams)} ({ref})"))
            n["numeric_ok"] += 1
            if len(fams) < 2:
                jc.execute("insert or replace into qc_flags values(?,?,?,?)",
                           (key[0], key[1], "solo_doc",
                            f"only lineage {_family(ref)} supports dn={dn}"))
                n["solo_doc"] += 1
    jc.commit()
    jc.close()
    cc.close()
    print("validate:", dict(n))


if __name__ == "__main__":
    run()
