"""AP-A (CH4) change report per Arbeitspaket point 4.1-4.6 (aufgabenstellung).

Every applied change is labelled with its section, old->new value,
reasoning, source (tier + locator) and confidence. Section 4.1 includes
the OSM route refit of v0007 (per-segment CSV appendix).
"""
import csv
import json
import math
import sqlite3
import sys

from . import config as C
from .util import latest_run

SEC = {"project_attribution": "4.1", "ic": "4.1", "dn": "4.2", "cs": "4.3",
       "lng": "4.4", "ugs": "4.5", "tpp": "4.6"}
TITLES = {
    "4.1": "Leitungsverlaeufe und Netzstruktur",
    "4.2": "Rohrdurchmesser / DN",
    "4.3": "Verdichterstationen",
    "4.4": "Knoten (LNG-/Import-/Einspeisepunkte)",
    "4.5": "Erdgasspeicher (UGS)",
    "4.6": "Gaskraftwerke",
}


def _km(x0, y0, x1, y1):
    return math.hypot((x1 or 0) - (x0 or 0), (y1 or 0) - (y0 or 0)) / 1000.0


def _evidence_bits(r, fd):
    ev = fd.get("evidence") or r.get("evidence", [])[:1] or [{}]
    e = ev[0]
    src = f"{e.get('source_id', '')} @ {e.get('locator', '')}"
    return src, e.get("tier", ""), (e.get("quote") or "")[:160]


def _ops_by_section(con, version):
    """bucket -> list of change dicts from applied decisions."""
    out = {}
    for (rec,) in con.execute(
            "select record from decisions where applied=? and topology='CH4'",
            (version,)):
        r = json.loads(rec)
        bucket = r["scope"]["attr_bucket"]
        sec = SEC.get(bucket)
        if not sec:
            continue
        fmap = {(f.get("object_id"), f.get("attr")): f for f in r.get(
            "findings", [])}
        for o in r.get("ops", []):
            tgt = str(o.get("target", ""))
            obj = tgt.split("id=")[-1].rstrip("]") if "id=" in tgt else tgt
            fd = fmap.get((str(o.get("obj") or obj), o.get("attr")), {})
            src, tier, quote = _evidence_bits(r, fd)
            docs = sorted({e.get("source_id") for e in
                           (fd.get("evidence") or r.get("evidence", []))
                           if e.get("source_id")})
            out.setdefault(sec, []).append({
                "obj": obj, "cc": r["scope"]["country"],
                "attr": o.get("attr"), "old": o.get("old"),
                "new": o.get("new"), "why": fd.get("reasoning", ""),
                "src": src, "tier": tier, "quote": quote, "docs": docs,
                "conf": fd.get("eff_confidence") or r.get("confidence"),
                "job": r["job_id"]})
    return out


def _gaps(con):
    """bucket -> verdict counts incl. held/rejected (negative searches)."""
    g = {}
    for v, b, n in con.execute(
            "select verdict, bucket, count(*) from decisions "
            "where topology='CH4' group by 1,2"):
        g.setdefault(b, {})[v] = n
    return g


def _osm_appendix(osm_db, out_csv):
    con = sqlite3.connect(osm_db)
    seg = {}
    for sid, line, cc, status in con.execute(
            "select seg_id, line_id, country, status from segments"):
        seg[(sid,)] = (line, cc, status)
    ln = {l: (nm, op) for l, nm, op in con.execute(
        "select line_id, name, operator from lines")}
    moved = {}
    rows = []
    for nid, x0, y0, x1, y1, kind, flag in con.execute(
            "select node_id, old_x, old_y, new_x, new_y, kind, flag "
            "from node_moves"):
        km = _km(x0, y0, x1, y1)
        moved[nid] = km
        rows.append((nid, kind, flag, round(km, 3)))
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["node_id", "kind", "flags", "displacement_km",
                    "seg_id", "line_id", "line_name", "operator", "country",
                    "fit_status"])
        by_node = {}
        for sid, a, b in con.execute(
                "select seg_id, a_node, b_node from segments"):
            for n in (a, b):
                by_node.setdefault(n, []).append(sid)
        nm, op = {}, {}
        for nid, kind, flag, km in rows:
            sids = by_node.get(nid, [])
            sid = sids[0] if sids else ""
            line, cc, status = seg.get((sid,), (None, "", ""))
            w.writerow([nid, kind, flag, km, sid, line if line else "",
                        ln.get(line, ("", ""))[0] if line else "",
                        ln.get(line, ("", ""))[1] if line else "", cc, status])
    n_ins = con.execute("select count(distinct new_elem_id) "
                        "from inserts").fetchone()[0]
    merged = con.execute("select count(*) from (select seg_id from seg_pipes "
                         "group by seg_id having count(distinct pipe_id) > 1)"
                         ).fetchone()[0]
    fit = dict(con.execute("select status, count(*) from pipe_match "
                           "group by 1"))
    disp = [r[3] for r in rows]
    return {"moved": len(rows), "inserts": n_ins, "merged": merged,
            "fit": fit, "mean_km": sum(disp) / max(len(disp), 1),
            "far": sum(1 for d in disp if d > 10)}


def report4(run_id=None, version="v0008"):
    if not run_id:
        run_id = latest_run()
    con = sqlite3.connect(C.RUNS / run_id / "decisions.db")
    out = C.REPORTS / run_id
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / "osm_changes_v0007.csv"
    osm = _osm_appendix(C.WORK / "osm_topo.db", csv_path)
    ops = _ops_by_section(con, version)
    gaps = _gaps(con)

    md = [f"# Aenderungslog Arbeitspaket A (CH4) – Version {version}\n",
          f"Parent: v0007 (OSM-Route-Fit), Basis: EU_BASE_11. Run {run_id}.\n"]
    for sec in sorted(TITLES):
        md.append(f"\n## §{sec} {TITLES[sec]}\n")
        if sec == "4.1":
            md.append(
                f"**OSM-Route-Fit (v0007):** {osm['moved']} Knoten entlang "
                f"geprüfter OSM-Trassen verschoben (Mittlere Verschiebung "
                f"{osm['mean_km']:.1f} km, {osm['far']} > 10 km), "
                f"{osm['inserts']} neue Segmente eingefügt, {osm['merged']} "
                f"Segmente zu Linien zusammengeführt. Passung: "
                f"{osm['fit'].get('matched', 0)} exakt / "
                f"{osm['fit'].get('loose', 0)} locker / "
                f"{osm['fit'].get('ambiguous', 0)} mehrdeutig (nicht "
                f"übernommen) / {osm['fit'].get('no_match', 0)} ohne "
                f"OSM-Trasse (unverändert). Einzelnachweise je Knoten: "
                f"`osm_changes_v0007.csv`. Confidence B/C.\n")
        rows = ops.get(sec, [])
        if rows:
            md.append("| Objekt | Land | Attribut | alt | neu | Quelle "
                      "(tier) | Fundstelle | Confidence | Begruendung |\n"
                      "|---|---|---|---|---|---|---|---|---|")
            for r in sorted(rows, key=lambda x: (x["cc"] or "", str(x["obj"]))):
                md.append(
                    f"| {r['obj']} | {r['cc']} | {r['attr']} | {r['old']} "
                    f"| {r['new']} | {r['src']} (t{r['tier']}) | "
                    f"{r['quote']} | {r['conf']} | {r['why'][:220]} |")
        g = gaps.get("ic" if sec == "4.1" else
                     {"4.2": "dn", "4.3": "cs", "4.4": "lng",
                      "4.5": "ugs", "4.6": "tpp"}[sec], {})
        neg = ", ".join(f"{v}: {n}" for v, n in sorted(g.items()))
        note = {"4.3": " (Verschieben fehlender/falscher Stationen und "
                       "Ergaenzungen folgen in Arbeitspaket-A-Runde 2)",
                "4.5": " (Fehlensuche gegen GIE/AGSI-Register folgt in "
                       "Runde 2)",
                "4.6": " — die TPP-Vorschläge der Evidenz-Pipeline waren "
                       "internal IDs/NUTS-Codes, nicht ENTSO-E-"
                       "Anlagen-IDs; verworfen (held). Neubezug über "
                       "ENTSO-E Unit Maps / nationale Register erforderlich.",
                "4.1": " (Topologiekorrekturen Abzweigungen/Parallel-"
                       "leitungen: Reverse-Overlay in Vorbereitung)"}.get(sec, "")
        md.append(f"\n*Geprüfte Entscheidungen (negativ/keep):* {neg or '-'}"
                  f"{note}\n")
    md.append("\n## Verwendete Dokumente\n"
              "Alle Pfade relativ zum Projektstamm `tracegrid-eu/`. "
              "Grundlage der Änderungen (Evidenz-Zitate je Entscheidung):\n")
    docix = {}
    for sec, rows in ops.items():
        for r in rows:
            for d in r["docs"]:
                e = docix.setdefault(d, {"n": 0, "secs": set()})
                e["n"] += 1
                e["secs"].add(sec)
    md.append("| Dokument | Änderungen | betreffen § |\n|---|---|---|")
    for d, e in sorted(docix.items(), key=lambda x: (-x[1]["n"], x[0])):
        md.append(f"| {d} | {e['n']} | "
                  f"{', '.join(sorted(e['secs']))} |")
    md.append(
        "\nWeitere Eingaben: Basistopologie `EU_BASE_11` (XML), "
        "OSM-Trassenextrakt `sources/osm/"
        "eu_gas_pipes_2026-11-12.json.gz` (Overpass, §4.1 Route-Fit), "
        "Referenzregister-APIs GIE AGSI/ALSI "
        "(`sources/api_agsi_sites/`, `sources/api_alsi_sites/`).\n")
    md.append("\n## Methodik\nEvidenz-Pipeline (Claims -> Retrieval inkl. "
              "Projektverzeichnis-Kandidaten -> LLM-Entscheidung -> Critic "
              "-> harte Gates G1 Verbatim-Zitat + Dokument-Hash + "
              "Geometrie/MOP für numerische Werte). Nur patch-eligible und "
              "angewendete Änderungen ({}) im Log; gehaltene (held) und "
              "verworfene Vorschläge als Lücke dokumentiert.".format(
                  version))
    path = out / f"aenderungslog_CH4_{version}.md"
    path.write_text("\n".join(md), encoding="utf-8")
    print(f"wrote {path}  ({sum(len(v) for v in ops.values())} evidence "
          f"changes + OSM fit, appendix {csv_path})")


if __name__ == "__main__":
    report4(sys.argv[1] if len(sys.argv) > 1 else None)
