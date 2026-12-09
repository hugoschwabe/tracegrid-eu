# Network lifecycle + country-completion plan (2026-11-12, rev. 3)

REV. 3 (component-based verification + OSM/ownership evidence layers):
- Verification unit changes from single pipe to **network component**
  (J-14 below): CH4 dn has 16,227 claims but 7,052 are <2 km and 11,373
  <5 km model stubs; §12 "keine Scheingenauigkeit" argues against
  per-stub verification. Components = ref-line anchored, never
  graph-only (topology is anonymous: names are `N-x^N-y`, no aliases,
  no operator field → graph grouping would weld different operators).
- J-15 `osm_join` + measured OSM usability table (see §5).
- Ownership layer decision: no single clean download reaches 90% pipe
  attribution; stack = GEM request + national registers + ENTSOG IC
  operator table as boundary check; OSM partial (see §5).

REV. 2 (after requirement re-check + pre-scout discussion):

Closes two gaps vs aufgabenstellung.md: (1) no add/remove of pipes
(structural changes), (2) no per-country completion loop (§3, §7.3, §12).

REV. 2 (after requirement re-check + pre-scout discussion):
- Centerpiece is now the **Country Project Dossier (CPD)** - a per-country,
  register-backed project index with source locators; the decision LLM
  attributes an element to a project FIRST, then verifies attributes
  against that project's cited sources. Dossier entries always carry
  doc+locator; stage 2 must cite raw snippets, never the dossier summary
  (protects R2 verbatim rule + §12 reproducibility; prevents stage-1
  attribution errors compounding silently).
- Auto `add_element` geometry generation DEMOTED to "proposed additions"
  report + human-approved deterministic insertion (in scope per §4.1/4.3/
  4.5/5.1 but §8 prioritization + §9 integrity forbid LLM-invented
  geometry on the 18.11 deadline).
- Removals reframed: aufgabenstellung does NOT require deletion; it
  requires current planning status + documentation (§5.1). Sidecar +
  human-gated delete stays, but as documentation feature, low priority.
- PROMOTED: §5.3 mixed H2 project segmentation into new/repurposed
  segments - the structural change the brief explicitly demands (§9
  "Bei Segmentierung ... Attribute korrekt übertragen"); the CPD is what
  makes it decidable.
- CPD helps H2 attribution/DN/new-vs-repurposed/lifecycle strongly; NOT
  used for CH4 operating-pipe DN where J-08 route overlay is primary
  evidence.

## 0. Country Project Dossier (CPD) — centerpiece (rev. 2)

**Problem it solves:** jobs currently retrieve with internal IDs
(`X-0460`, `RP_0113`) that appear in no real document — H2/DE snippets are
100% junk coordinate rows. And the LLM never explicitly decides *which
real-world project a model element belongs to*, although §5.1/5.3 are
project-centric.

**Construction (per country, once, cached in `work/projects.db`):**
1. Deterministic core = `lifecycle_register` (J-13 below) filtered by
   country: TYNDP code, name, carrier, kind (new/repurposed/mixed),
   status 2024/2026, YIC 2024/2026, DN, length, source rel+locator.
2. LLM augmentation pass over country-tagged tier≤3 corpus docs: extract
   project mentions not in TYNDP (EHB, national NDPs, TSO project pages)
   → same schema, each field carrying `doc + locator` citation. No
   citation ⇒ row rejected (deterministic validation).

**Two-stage decision flow (H2 buckets + lifecycle):**
- **Stage A (attribution):** element (name/alias/geometry/country) + CPD →
  which project, if any? Output `project_code + confidence + reasoning`;
  "no project" is a first-class answer. Low-confidence attributions still
  proceed to stage B but cap confidence at C.
- **Stage B (attributes/lifecycle):** retrieval is re-run with the
  attributed project's name/code as query terms (hits real TYNDP/EHB/NDP
  text), plus the project's cited locators served as structured snippets.
  Verdicts/ops as today — but every finding must cite the RAW snippet,
  never the CPD summary (R2 preserved; stage-1 errors can't launder
  themselves into stage-2 "evidence"; critic re-checks attribution).
- CPD doubles as the evidence index for §5.3 segmentation and as the
  checklist for "missing projects" (CPD rows with no element match).

**Scope limit:** CPD drives H2 attribution/DN/new-vs-repurposed/lifecycle.
CH4 operating-pipe DN keeps J-08 route overlay as primary evidence.

## 1. Structural changes: add / remove / segment

**Current state (blind spot confirmed):** `plan.py` creates claims only for
objects that already exist in the XML; `patch.py:apply_ops` only does
`set_attr` on `ELEMENT|NODE[id=N]`; the verifier's `completeness` field
(`verify_generic.md:29`) is never consumed downstream.

### 1.1 Data basis — already local
- TYNDP 2024 Annex A (final) vs TYNDP 2026 Annex A (draft) — both harvested
  to `research/raw/api_tyndp*_annexA*/`. Edition diff = cancelled / new /
  status-changed projects. C1/C2 capacity annexes corroborate DN/length.
- New/Repurposed + YIC columns already feed J-03/h2_match today.

### 1.2 New join J-13 `lifecycle` (joins.py)
- Parse both Annex A editions into `lifecycle_register(project_code, name,
  carrier, kind, status_2024, status_2026, yic_2024, yic_2026, dn_mm,
  length_km, countries, source_rel)` — this table is also the CPD core.
- Link to topology via existing h2_match/J-03 bridge; classify:
  - **add**: register project, status ∈ {in service, under construction,
    FID}, YIC ≤ 2040, no matching topology element.
  - **remove-candidate**: topology object mapped to a project
    cancelled/withdrawn in the 2026 draft, or planned YIC passed with no
    in-service corroboration.
  - **drift**: status/YIC/kind changed between editions (documentation
    value even when no op is emitted).
- CH4 removals: TYNDP PC-project cancellations + country corpus shutdown
  mentions (TSO pages); expected rare, mostly H2.

### 1.3 New job buckets (plan.py)
- `lifecycle_add`, `lifecycle_remove`, `segment_mixed` claims per country
  (chunked like the rest). Retrieval serves the register row as a
  **structured snippet** (`register:TYNDP-2024-xxx`) + narrative project
  docs via the CPD pointers.
- `segment_mixed` (§5.3, PROMOTED): elements whose attributed CPD project
  is mixed new/repurposed → LLM decides the split points (which sub-routes
  are repurposed CH4 vs new-build, per §5.3 "räumlich und technisch mit
  der CH₄-Topologie abgleichen", corroborated by J-12 h2_corroborated).
  Output = structured split proposal (segment list w/ kind + DN source);
  execution is deterministic + human-approved, attributes copied per §9.
- Priorities: H2 lifecycle/segmentation = 2 (with project_attribution);
  CH4 = 3.

### 1.4 Ops & execution policy (gates.py, patch.py) — rev. 2
- `add_element`: **NOT auto-patched.** LLM emits proposed additions
  (project, endpoints snapped to nearest existing nodes ≤ R km, DN, kind,
  citations) into the country report; insertion only via
  `override --approve` → deterministic script with reserved ID block
  (9xxxxxx) + `integrity()` re-check. §8/§9 + deadline rationale.
- `remove_element`: **never hard-delete automatically.** Two-stage:
  1. machine writes `removals.json` sidecar in the version dir + changelog
     entry — topology unchanged, §9 "no orphaned ends" guaranteed.
  2. human approval via `override --verdict` + `replay` performs the actual
     ELEMENT/NODE deletion with integrity re-check.
- `set_attr` unchanged (still the only auto-applied op).
- manifest.json already records applied ops per version → audit intact.

## 2. Country completion loop

- `run --country XX`: one-flag filter across both topologies and all buckets
  (`--shard` already supports topology/country/bucket patterns; add a
  country-only predicate in `run.py:_shard_filter`).
- New command `country_report <CC>`: emits `reports/countries/<CC>.md` +
  `.csv` with
  - §7.1 change/verification log (object, land, typ, attribut, alt/neu,
    prüfergebnis, quelle+URL, stand, fundstelle, begründung, confidence)
    built from decisions.db + claims + citations;
  - §7.3 tracking row (CH4 route/DN, CH4 knoten, H2 route/DN,
    new/repurposed, lifecycle, status/lücken);
  - gaps list (verdicts no_evidence/flag + `completeness` entries).
- Country **done** = all its jobs terminal AND country_report generated;
  `matrix` gains a done/partial/open column per country.
- Processing order: gate-eligible evidence density from matrix.csv
  (quick wins first), DE last as reference case (§3).

## 3. Better LLM decisions

1. **CPD two-stage flow (§0)** — the biggest single decision-quality win:
   attribution before attribute-verification; retrieval re-queried by
   project name/code instead of internal IDs.
2. **Retrieval hygiene** (biggest cheap win): cap per-file snippet share
   (~30%), drop F-tier from numeric buckets, prefer structured/register
   snippets. Today H2/DE retrieve-test snippets are 100% coordinate rows
   from `Nodes_Info_with_degree.xlsx`, crowding out real documents.
3. **Register snippets**: verbatim TYNDP rows (code, status, DN, YIC) make
   R2/R6 verbatim-source compliance trivial and numerics gate cleanly.
4. **§3 source hierarchy in prompt**: encode the 5-level priority as a
   tier→priority map with recency/detail tie-break; require
   `source_priority` per finding.
5. **Contradiction pairing**: when both 2024 and 2026 register rows match
   an object, serve both and require documenting both values (§3 last
   paragraph) — feeds the `contradiction` verdict path.
6. **Critic upgrades**: re-check stage-A attribution independently; confirm
   endpoint plausibility for `add` proposals and cancellation evidence for
   `remove` candidates; confirm split evidence for `segment_mixed`.
7. **Close the gaps loop**: `completeness`/`gaps` from every verdict flow
   into the country_report gap list, so "geprüft, nichts gefunden" is
   automatically documented (§7 requirement) instead of vanishing.

## 5. Components + OSM/ownership evidence layers (rev. 3)

### 5.1 J-14 `components` — verification unit = network component
Topology is anonymous (pipe names `N-x^N-y`, no aliases, no operator
field, single subsystem) → graph-only grouping is FORBIDDEN (would weld
different operators at junctions). Anchor = external evidence:
- component = pipes corroborated by the same `ref_file+ref_id` in
  route_feats (19,334 pipes → 7,156 ref lines; union-find over shared
  refs; extend only along degree-2 continuations inside the same ref
  geometry, never across refs).
- unmatched pipes (20,201, incl. 1,238 ≥20 km trunks): no graph merging;
  length floor for individual claims (≥5 km or source-named); sub-floor
  stubs inherit the corridor/component verdict, logged once per corridor.
- intra-component DN disagreement = flag (multi-line corridor or dirty
  grouping), never averaged.
- claims/jobs attach to components; findings fan out to members with
  per-member alt/neu; §7.1 keeps per-pipe rows sharing one finding ID.
- Effect: 16,227 CH4 dn claims → ~5–7k component jobs; H2 already
  component-shaped via J-01 families/CPD.

### 5.2 J-15 `osm_join` — measured usability (pull 2026-11-12)
32,985 gas ways / 166,495 km (raw gz: `research/raw/osm/`, analysis:
`research/osm_gas_analysis.py`). CH4 pipe midpoints → nearest OSM vertex:
BE 99.9% / HU 93.4% / AT 87.3% / DE 85.7% / ES 82.8% / FR 80.5% within
10 km; PL 56.5 / NL 52.8 / CZ 48.2 / IT 37.6 (weak). Operator tagging:
FR 95 / IE 97 / BE 93 / AT 91 / EE 92 / DK 84 / CH 81 / DE 73 / NL 72 /
ES 65 %; IT 5 / SK 14 / PL 24 / CZ 24 / LT 3 %.
- New bucket `node_geom` (set_attr lon/lat on NODE): enabled for
  strong countries only; gate = single unambiguous OSM corridor match,
  bounded shift, no TSO-corroborated coord; cite `way/<id>` + access
  date; confidence cap B (OSM = bottom of §3 hierarchy).
- operator/name enrichment joins components where tagged ≥70% countries.
- NOT critical path for IT/CZ/NL/PL.

### 5.3 Ownership layer stack (no single 90% download exists)
1. GEM GGIT full pipelines table (owner+parent, Nov 2025 release) —
   request via form (public download = aggregates only); targets the
   unmatched trunk pipes; brief allows GEM as supplementary.
2. National registers per priority country (e.g. Gaz-System network map,
   FNB/netztransparenz DE) — complete but one portal per country.
3. ENTSOG System Capacity Map 2026 XLSX (already local): From/To
   operator at 383 interconnects → free component-boundary check
   (operators either side of an IC must differ).
Realistic download-only attribution: 60–80% of length; components do NOT
wait on ownership labels (built from ref-anchor + geometry + country).

### 5.4 TSO/DSO separation of OSM gas ways (no attribute exists — derived)
Verified on the 2026-11-12 pull: hierarchical `pipeline=*` tagging is
unused/misused (values: substation, underground…); `pressure=*` on only
14% of ways, ~half unparseable. Classification must be derived:
1. `tso_registry` (work/osm_class.db): normalized operator names seeded
   from ENTSOG System Capacity Map 2026 From/To Operator columns
   (official TSO spellings, already local) + TYNDP Annex A promoters +
   ENTSOG member names in corpus; alias table for variants
   (Gaz-System ≡ GAZ-SYSTEM ≡ "Gaz-System S.A.").
2. Per-way class: **TSO** if operator matches registry → **TSO-likely**
   if no operator but way matches a CH4 topology edge ≤5 km corridor
   (our model IS transmission — the join itself is the filter) →
   **DSO** if operator known-DSO or urban-context heuristic (short way,
   dense city buffer) → else **unknown**.
3. J-15 consumers: operator labels only from class=TSO; node_geom
   sanity checks may use TSO+TSO-likely; DSO ways excluded entirely.
4. Persist `ways_class.json` next to the raw pull; per-country counts
   into the analysis script output for §12 gap documentation.
ASAP note: DSO ways currently live only in the raw OSM pull — nothing
contaminated in FTS corpus/claims yet; the class filter lands with J-15
implementation (step 4 of §6), before any join output is consumed.

## 6. Execution order (deadline 18.11., rev. 3)

1. J-13 lifecycle join + register table (data already local) — ~1 d
2. Retrieval hygiene fixes — hours
3. J-14 components (union-find over route_feats + length floor + claim
   regrouping) — ~0.5 d
4. J-15 osm_join (raw already local) incl. §5.4 TSO/DSO classification +
   `node_geom` bucket for strong countries — ~0.5 d
5. CPD build (register core + per-country corpus augmentation) — ~1 d
6. Stage-A attribution prompt + re-wired retrieval for H2 buckets — ~0.5 d
7. lifecycle_add/remove + segment_mixed job buckets (proposal outputs,
   sidecar removals) — ~1 d
8. `--country` filter + `country_report` (incl. proposed-additions +
   gaps sections) — hours
9. Pilot: one priority country (e.g. PL or ES) end-to-end: CPD → run →
   patch → prove → country_report; DE as reference after; then expand
   per matrix priority.
   Dropped from pre-deadline scope: auto-insert script for additions
   (proposed-list only), hard-delete replay mechanics beyond sidecar,
   GEM request follow-up (do it day 1, arrives whenever).
