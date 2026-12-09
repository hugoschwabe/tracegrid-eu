import json
import re

from . import config as C

VERDICTS = {"improve", "keep", "no_evidence", "flag", "contradiction"}
CONF = {"A", "B", "C"}
NUMERIC_ATTRS = ("diameter", "length", "pressure", "power")
XML_ATTR = {"diameter": "diameter", "alias": "alias"}

_text_cache = {}


def _text(sha):
    if sha not in _text_cache:
        if len(_text_cache) > 32:
            _text_cache.clear()
        try:
            _text_cache[sha] = (C.TEXT / (sha + ".md")).read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            _text_cache[sha] = None
    return _text_cache[sha]


_manifest = None


def _manifest_hashes():
    global _manifest
    if _manifest is None:
        try:
            data = json.loads(C.MANIFEST.read_text(encoding="utf-8"))
            rows = data if isinstance(data, list) else data.get("files", [])
            _manifest = {r["sha256"] for r in rows}
        except (OSError, ValueError, KeyError):
            _manifest = set()
    return _manifest


def check_schema(r):
    if not isinstance(r, dict):
        return False, "not a dict"
    if r.get("verdict") not in VERDICTS:
        return False, "bad verdict"
    if r.get("confidence") not in CONF:
        return False, "bad confidence"
    if not isinstance(r.get("findings", []), list):
        return False, "findings not list"
    for f in r.get("findings", []):
        if not isinstance(f, dict) or "object_id" not in f or "attr" not in f:
            return False, "bad finding"
        if not isinstance(f.get("evidence_idx", []), list):
            return False, "bad evidence_idx"
    return True, ""


def _needle_candidates(v):
    s = str(v).strip()
    out = [s]
    if s.endswith(".0"):
        out.append(s[:-2])
    m = re.fullmatch(r"([-+]?\d+)(\.\d+)", s)
    if m:
        out.append(m.group(1))
    return out


def _find_needle(full, cand):
    if re.fullmatch(r"[-+]?\d+(\.\d+)?", cand):
        # numeric needles must match whole tokens: '600' may not hit '16000'
        pat = re.compile(rf"(?<!\d)(?<!\d\.){re.escape(cand)}"
                         r"(?!\d)(?!\.(?!0(?!\d)))")
        m = pat.search(full)
        return m.start() if m else -1
    return full.find(cand)


def _quote_for(full, needle):
    for cand in _needle_candidates(needle):
        i = _find_needle(full, cand)
        if i >= 0:
            a = full.rfind("\n", 0, i) + 1
            b = full.find("\n", i)
            b = len(full) if b < 0 else b
            return full[a:b].strip(), cand
    return None, None


def extract_evidence(resp, snippets):
    """Returns (per_finding, evidence_list, ok, details)."""
    evidence, details = [], []
    ok = True
    used = {}
    for f in resp.get("findings", []):
        proposed = f.get("proposed")
        idxs = f.get("evidence_idx", [])
        f_ev = []
        if proposed in (None, "", "null"):
            f["evidence"] = []
            continue
        if not idxs:
            ok = False
            details.append(f"finding {f['object_id']}: proposed without evidence")
            f["evidence"] = []
            continue
        matched = False
        for i in idxs:
            if not isinstance(i, int) or not (0 <= i < len(snippets)):
                ok = False
                details.append(f"finding {f['object_id']}: evidence_idx {i} not served")
                continue
            sn = snippets[i]
            full = sn.get("_full") or sn["text"]
            quote, _ = _quote_for(full, proposed)
            if quote is None:
                details.append(f"finding {f['object_id']}: proposed '{proposed}' "
                               f"not verbatim in snippet {i} ({sn['source_id']})")
                continue
            txt = _text(sn["doc_hash"])
            if txt is None:
                ok = False
                details.append(f"missing marked text {sn['doc_hash'][:12]}")
                continue
            off = -1
            if full and full is not sn["text"]:
                anchor = txt.find(full[:120])
                if anchor >= 0:
                    off = txt.find(quote, anchor)
            if off < 0:
                off = txt.find(quote)
            if off < 0:
                ok = False
                details.append("quote not in marked text")
                continue
            ev = {"source_id": sn["source_id"], "doc_hash": sn["doc_hash"],
                  "locator": sn["locator"], "quote": quote,
                  "char_offsets": [off, off + len(quote)], "tier": sn["tier"],
                  "dist_km": sn.get("_dist"), "prov": sn.get("_prov"),
                  "mop": sn.get("_mop")}
            key = (ev["doc_hash"], ev["locator"], ev["char_offsets"][0])
            used.setdefault(key, set()).add(str(f["object_id"]))
            if ev not in evidence:
                evidence.append(ev)
            f_ev.append(ev)
            matched = True
        if not matched:
            ok = False
        f["evidence"] = f_ev
        f["gate_pass"] = matched
    reused = {k: len(v) for k, v in used.items() if len(v) > 3}
    if reused:
        details.append(f"evidence reused across >3 objects: {len(reused)}")
    return ok, evidence, "; ".join(details[:6])


def tier_rule(confidence, attr, tiers, evs=None):
    if not tiers:
        return False, "no evidence"
    best = min(tiers)
    if confidence == "A" and best > 2:
        return False, f"A requires tier<=2, got {best}"
    if confidence == "B" and best > 4:
        return False, f"B requires tier<=4, got {best}"
    if any(attr.startswith(a) for a in NUMERIC_ATTRS):
        if best > C.NUMERIC_MAX_TIER:
            return False, (f"numeric attr from tier-{best} source blocked "
                           f"(max tier {C.NUMERIC_MAX_TIER}, J-13/§10)")
        if evs is not None and not any(
                e.get("prov") != "imputed"
                and e.get("dist_km") is not None
                and e["dist_km"] <= C.NUMERIC_MATCH_KM
                and (e.get("mop") is None or e["mop"] >= C.NUMERIC_MIN_MOP)
                for e in evs):
            return False, (f"numeric value lacks raw evidence within "
                           f"{C.NUMERIC_MATCH_KM} km match distance and "
                           f">= {C.NUMERIC_MIN_MOP} bar")
    return True, ""


def g3_domain(topology, attr, proposed):
    """Deterministic range checks; returns (ok, name, detail)."""
    if proposed in (None, ""):
        return True, attr, "n/a"
    try:
        v = float(str(proposed).split()[0])
    except ValueError:
        return True, attr, "non-numeric"
    if attr.startswith("diameter"):
        lo, hi = C.DN_RANGE
        return lo <= v <= hi and v == int(v), "dn_whitelist", f"{v}"
    if attr.startswith("pressure"):
        lo, hi = C.PRESSURE_RANGE[topology]
        return lo <= v <= hi, "pressure", f"{v}"
    if attr.startswith("length"):
        lo, hi = C.PIPE_LEN_RANGE
        return lo <= v <= hi, "pipe_length", f"{v}"
    return True, attr, "ok"


def evaluate(resp, snippets, topology, critic_verdict):
    """Full gate evaluation. Returns (gates, evidence, ops, patch_eligible,
    verdict). The verdict is DERIVED by the harness from the per-finding gate
    results, not taken from the model's batch verdict field (the model's word
    is kept in gates['verdict_model'] for audit)."""
    gates = {"schema_valid": False, "g1_quote": None, "g1_hash": None,
             "g1_tier": None, "g3_domain": {}, "details": ""}
    ops, evidence = [], []
    ok, why = check_schema(resp)
    gates["schema_valid"] = ok
    if not ok:
        gates["details"] = why
        return gates, evidence, ops, False, "flag"
    vmodel = resp["verdict"]
    conf = resp["confidence"]
    findings = resp.get("findings", [])
    proposed_any = [f for f in findings
                    if f.get("proposed") not in (None, "", "null")]
    if not proposed_any:
        v = vmodel if vmodel in ("keep", "no_evidence", "contradiction",
                                 "flag") else "flag"
        gates["details"] = f"{v}: no proposed values, G1 vacuous"
        return gates, evidence, ops, False, v

    g1_ok, evidence, g1_detail = extract_evidence(resp, snippets)
    gates["g1_quote"] = g1_ok
    hashes = _manifest_hashes()
    gates["g1_hash"] = (all(e["doc_hash"] in hashes for e in evidence)
                        if evidence else g1_ok)
    if not gates["g1_hash"]:
        gates["details"] = "evidence doc_hash not in corpus manifest"
        return gates, evidence, ops, False, "flag"

    g3 = {}
    failed = []
    for f in proposed_any:
        a, v = f.get("attr"), f.get("proposed")
        ok3, name, det3 = g3_domain(topology, a, v)
        g3[name] = ok3
        okf = bool(f.get("gate_pass"))
        tiers = [e["tier"] for e in f.get("evidence", []) if e["tier"]]
        fconf = f.get("confidence") or conf
        while fconf and not tier_rule(fconf, a or "", tiers,
                                      f.get("evidence"))[0] and fconf != "C":
            fconf = {"A": "B", "B": "C"}[fconf]
        f["eff_confidence"] = fconf
        ok_t, det_t = tier_rule(fconf, a or "", tiers, f.get("evidence"))
        f["passed"] = okf and ok3 and ok_t
        if not f["passed"]:
            failed.append(f"{f['object_id']}: "
                          + ("not verbatim in cited snippets" if not okf
                             else f"G3 {name} fail ({det3})" if not ok3
                             else det_t))
    gates["g3_domain"] = g3
    passed = [f for f in proposed_any if f.get("passed")]
    gates["g1_tier"] = bool(passed) and not any(
        f.get("gate_pass") and not f.get("passed") for f in proposed_any
        if f.get("evidence"))

    if passed:
        verdict = "improve"
    elif vmodel == "contradiction":
        verdict = "contradiction"
    else:
        verdict = "flag"
    gates["verdict_model"] = vmodel
    detail = g1_detail
    if failed:
        detail = (detail + "; " if detail else "") + "; ".join(failed[:6])
    if passed:
        detail = (f"derived improve: {len(passed)}/{len(proposed_any)} "
                  f"findings gated" + ("; " + detail if detail else ""))
    gates["details"] = detail or "no findings passed gates"

    patch_eligible = (bool(passed) and critic_verdict == "agree"
                      and gates["g1_hash"]
                      and any(f["eff_confidence"] in ("A", "B")
                              for f in passed))
    if patch_eligible:
        for f in passed:
            if f["eff_confidence"] not in ("A", "B"):
                continue
            attr = XML_ATTR.get(f.get("attr"))
            if attr and f.get("proposed"):
                oid = str(f["object_id"])
                kind = ("ELEMENT" if f.get("target_kind", "element") == "element"
                        else "NODE")
                ops.append({"op": "set_attr", "target": f"{kind}[id={oid}]",
                            "attr": attr, "old": str(f.get("old", "")),
                            "new": str(f["proposed"]).strip()})
    return gates, evidence, ops, patch_eligible, verdict
