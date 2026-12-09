# OSM-guided CH4 topology rebuild plan (2026-11-12, rev. 1c — IMPLEMENTED)

REV. 1c (measured Phase 1 + approved revision, 2026-11-12): the strict
gate FAILED — only 8.0% of model length matched at d̄≤4 km (model geometry
is systematically ~5 km coarse vs OSM; median midpoint distance 5.8 km).
User-approved two-tier revision: (a) a second LOOSE tier (sub-chord
d̄≤10 km, same cov/θ/dominance rules) marks pipes `loose`; (b) per-segment
RIGID translation toward the corridor (≤10 km) is solved by fixed-point
iteration; (c) every shifted segment must then pass the FULL STRICT
re-match (d̄≤4 km, cov≥0.8, θ≤35°) or it is reverted (`loose_rejected`).
Result: 20.5% total coverage (8.0% strict + 12.5% loose-snapped), verify
PASS. See `reports/osm_rebuild_report.md`.

REV. 1b (self-challenge, empirically grounded on the archived pull):
- TSO/DSO (§5.4) gains tier-0 signals found in the data: `usage=
  transmission|distribution` (11,045 / 3,407 ways) and
  `operator:wikidata` (8,248 ways) as canonical operator key.
- Only 22% of OSM way endpoints coincide → strict endpoint-sharing was
  too tight; merge tolerance ≤150 m.
- FR has 95% operator but 10% name coverage → operator-equality merging
  would weld whole networks into blobs; name-equality or wikidata +
  bearing continuity required.
- 7% of ways carry fixme/note (1,233/1,196) → adaptive ε, never snap
  targets on flagged ways.
- Missing rules added: country-border cuts (else country_report can't
  attribute segments), UGS-fed branch cuts, parallel-track handling,
  gap-aware coverage, chord subdivision, unitLength conversion,
  reversibility, analysis-product declaration.

Goal: derive a NEW CH4 XML (`EU_BASE_11_OSM1`) from the current topology +
the archived OSM gas pull (`research/raw/osm/eu_gas_pipes_2026-11-12.json.gz`)
with (1) OSM-line-based segments as LLM units, (2) moderate spatial
refinement toward OSM geometry, (3) per-segment operator. Originals
untouched (§9); everything versioned + logged.

Grounded facts (verified 2026-11-12):
- element types: pipe 36,428 / control valve 2,588 / valve 2,007 /
  compressor station 191; node degrees 1:33k, 2:18.6k, ≥3:3.8k.
- node roles via NAME prefixes: `CS<nn>-*` (cs internals), `IND*`, `DSO*`,
  `IN*`, `TPP*`, `ST*`, `GPR_*` = endpoint/special; `N*`, `VK*` = plain.
- model x/y are meters (EPSG:3035-like); lon/lat also in topology.db.
- OSM pull: 32,985 gas ways; TSO/DSO classification per
  network_lifecycle_plan §5.4 is a HARD prerequisite (DSO excluded).

## Phase 0 — preparation
- Work in EPSG:3035 (verify affine vs model x/y once via least-squares on
  100 nodes; store transform in work/osm_topo.db).
- Filter OSM ways: class ∈ {TSO, TSO-likely} (§5.4 output, now with
  tier-0 signals: `usage=transmission` → TSO, `usage=distribution|
  household_distribution` → DSO; `operator:wikidata` as registry key;
  ways with `fixme`/`interpolated` kept as evidence but never snap-targets).
- OSM line-object assembly: union-find adjacent ways (endpoint distance
  ≤ 150 m — only 22% of endpoints coincide exactly) when
  normalized(name) equal OR (both unnamed AND same operator:wikidata);
  always require bearing continuity ≤ 60°. Never merge on bare operator
  string equality (FR blob risk). Parallel tracks (multiple ways between
  the same junction pair) stay SEPARATE tracks inside the object —
  physically distinct pipes must stay distinct segments.
  Cap: a line object must be ≥ 20 km or a named entity, else stays a
  single-way line object.

## Phase 1 — pipe → line-object correspondence (the similarity question)
For each old pipe (chord a→b; chords > 15 km subdivided into ≤ 5 km
sub-chords — long straights cross curves and would fail d̄ unfairly)
score every nearby line object (grid index, 10 km cells):
- d̄ = length-weighted mean distance from chord samples (1 km steps) to the
  OSM polyline;  θ = mean bearing difference;  cov = FRACTION OF MAPPED
  CHORD inside a 5 km buffer of the line — gap-aware: chord stretches
  with no OSM geometry within 15 km are excluded from both numerator and
  denominator, but mapped fraction must itself be ≥ 0.5 (else
  `osm_gap`, no match).
- MATCH iff d̄ ≤ 4 km AND cov ≥ 0.8 AND θ ≤ 35° AND DOMINANCE with
  score = cov / (1 + d̄/2): best ≤ 0.5 × runner-up (two near-equal
  candidates = ambiguous, flagged not guessed).
- STUBS EXCLUDED: pipes < 1 km, cs-internal pipes, and offtake taps do
  not participate (bearing noise, station interiors are not corridors).
- no match → pipe keeps `oldseg` grouping (chain between boundary nodes),
  flagged `no_osm_match` (feeds gap report; ~60% of length is unmatched
  today — that part gets NO operator and NO snapping).
- Output table `pipe_line(pipe_id, line_id, score, d_bar, cov, theta)`.

## Phase 2 — segmentation (rev. 1a: spatial identity rules, taps do NOT cut)
- Segment boundaries ONLY at:
  a) cs attachment nodes (cs is always its own network section),
  b) line-object boundaries (OSM name/operator identity change),
  c) true branch junctions: a degree-≥3 node cuts only if the branch
     continues ≥ 25 km or belongs to a different line object,
  d) country borders (segments must be country-attributable for the
     §7.3 country matrix — a split point gets a new node on the border),
  e) UGS-fed branches: any branch terminating at a storage node (`ST*`,
     verified UGS) cuts regardless of length (storage sections are
     operationally independent).
- OFFTAKE TAPS DO NOT CUT: nodes of prefix IND/DSO/TPP/IN fed by a short
  branch off the trunk are absorbed into the surrounding segment; the
  segment records them as an `offtakes` attribute list (operator's
  customers stay inside one segment — one trunk line, one verification).
- degree-2 plain nodes are never boundaries (absorbed by chain-building).
- Per line object: subgraph of matched pipes → maximal chains between
  consecutive boundary nodes (or line-object ends).
- Size control: if a chain > 250 km with no boundary node, split at OSM way
  boundaries inside it (prefer) else at nearest degree-2 point every
  ~200 km — keeps LLM jobs tractable without fragmenting.
- Segment ID = `OSM<line_obj_id>-<seq>`; store all member old pipe ids,
  member OSM way ids, per-way length overlap, best-fit way id
  (= dominant by overlap; answers "id of the osm way that fits best").
- Old pipes crossing a line-object boundary mid-pipe: split old pipe at
  the projection point (new node, cost counted against node budget).

## Phase 3 — spatial fit (minimal nodes, bounded shifts, rigid cs)
Iterate ≤ 5 passes until stable; per pass:
1. SNAP: each free plain node (degree ≤ 2, not special) projected onto its
  line-object polyline; accept shift ≤ 10 km, else keep + flag
  `snap_rejected` (5–10 km snaps flagged `snap_far` for review — most
  real corrections are < 5 km). Never snap to `fixme`/`interpolated`
  way geometry.
2. INSERT: per segment, DP-style minimum-vertex approximation (Imai–Iri:
  fewest polyline vertices within ε max deviation; ε = 1.5 km clean OSM,
  2.5 km if member ways carry `fixme`/`interpolated` — chasing noisy
  OSM with dense nodes is overfitting) over the OSM
  geometry between its fixed endpoints; insert candidates only where
  deviation > ε. Global budget: added nodes ≤ 20% of existing node count
  (~11k), allocated greedily by deviation-area per segment (biggest
  geometric error first). This is the disk-size governor.
3. COUPLE:
  - cs clusters = nodes with `CS<nn>` prefix ∪ nodes of cs elements ∪
    internal pipes < 2 km (connected component). Internal layout is
    schematic → translation is the ONLY degree of freedom (no rotation,
    no scaling). Desired translation solved from the TRUNK ATTACHMENT
    points (nodes where the cluster connects to corridor pipes): project
    attachments onto the line-object polyline; translation = minimizer of
    summed squared attachment residuals searched over {mean projection}
    ∪ {translations sliding along the polyline between the two projected
    points} (1-D scan, 1 km steps) — keeps BOTH ends on the corridor even
    when it curves.
  - cs rigidity OVERRIDES junction consensus (junction rules apply only
    to non-cs nodes); corridor pipes into a moved cs follow its nodes.
  - junction consensus (non-cs shared nodes): shift =
    length-weighted mean of member segments' desired shifts; if
    disagreement > 5 km → zero shift + flag (topology must not tear).
  - no move + flag if: corridor unmatched (no OSM), residual after best
    translation > 15 km, or cluster touches ≥2 line objects that
    themselves disagree.
4. CHECK: recompute per-segment max deviation; segments still > ε with
  budget exhausted stay coarse + flagged (documented, not hidden).
- Recompute element `length` from new geometry; `diameter/roughness/
  subsystem` propagate to any split pieces (§9 segmentation rule).

## Phase 4 — operator per segment
- Segment operator = length-weighted majority of member OSM ways'
  normalized operators (TSO registry §5.4); store
  `operator`, `operator_src="osm way/<id> @2026-11-12"`,
  `operator_conf` (A if ≥90% overlap agrees, B if ≥60%, else empty).
- Conflicting operators inside one line object = likely mis-grouped
  Phase-0 union → split line object at the disagreement instead of voting.
- cs segments: operator = operator of the dominant attached corridor
  (longest matched line object touching the cluster); canonical operator
  string from the wikidata-keyed registry, not raw OSM spelling.

## Phase 5 — XML emission + integrity
- Writer clones the source XML tree (lxml), rewrites NODES/ELEMENTS for
  changed/added parts; new ids from reserved block 9xxxxxx, new nodes
  named `OSMN<seq>` (alias = provenance string); `length` attribute is in
  WORLD UNITS (ROOT unitLength ≈ 1.00024e-6) → convert km→units, never
  write km; every change row → `osm_rebuild_changelog.csv`
  (§7.1 schema: obj, alt, neu, quelle=osm way id + access date,
  Fundstelle = coordinates of matched vertex, Begründung = fit stats).
- Gates before acceptance: topo.py re-parse OK; no orphan NODE (every node
  in ≥1 ELEMENT); every pipe a/b node exists; lengths > 0; country counts
  within 20% of before; node/element counts within budget; diff summary
  per country (moved nodes histogram, inserted nodes, segments, operator
  coverage).
- atlas.py before/after render per country for the human review session.
- REVERSIBILITY: mapping tables (old_node → new position/status, old_pipe
  → segment membership, absorbed nodes) must allow exact regeneration of
  the original XML from new XML + tables; verified by a round-trip test.
- DECLARATION: the output is an ANALYSIS PRODUCT — node insertion changes
  simulation behaviour; it never silently replaces EU_BASE_11.XML for
  runs, only the human review session promotes it.

## Phase 6 — verification (prove-style)
- Sample 20 segments/country: recompute d̄/cov/θ from raw OSM + raw XML
  (independent code path); R2 verbatim: operator strings cited with way
  id + access date. Fail → roll back that country's rebuild only.

## Parameters (defaults, all overridable in one config block)
merge tol 150 m | match: d̄≤4 km, cov≥0.8 (mapped fraction ≥0.5), θ≤35°,
dominance 0.5, sub-chord 5 km above 15 km | stub skip < 1 km | snap ≤10 km
(far-flag ≥5 km) | ε 1.5 km clean / 2.5 km flagged | insert budget ≤20%
nodes | segment max 250 km | cs move ≤15 km | junction conflict 5 km.

## Effort & ordering (after §5.4 classification exists)
1. Phase 0+1 (line objects + correspondence + stats) — ~1 d, READ-ONLY,
   produces the coverage report that decides everything downstream.
2. Phase 2 segmentation as sidecar table (no XML yet) — ~0.5 d.
3. Phase 3 fitting simulation + diff report (no XML) — ~1 d.
4. Phase 4+5 XML writer + gates — ~1 d.
5. Phase 6 + atlas diffs + human review — ~0.5 d.
Go/no-go gate after step 1: if <50% of DE/PL/ES length matches an OSM
line object, rebuild scope narrows to per-country opt-in.
MEASURED (rev. 1c): strict match DE 8% / PL 2% / ES 8% → gate failed;
resolved via the two-tier revision above instead of scope narrowing
(user decision 2026-11-12). Loose tier per-country (strict+loose km %):
BE 41+33, FR 13+21, AT 12+22, ES 8+20, DE 8+19, NL 9+5, PL 2+7.

## Known risks
- OSM geometry quality: `interpolated`/`disused` ways excluded; imagery-
  traced lines can be systematically offset → per-segment fit gate ε and
  flags keep this visible, never silent.
- Unmatched length keeps old structure (no regression, no gain). Share
  unknown: old route_feats corpus left 61% unmatched, but the OSM proxy
  (73% of midpoints within 10 km, 91% within 25 km) suggests better;
  Phase 1 measures the exact number under the strict criteria.
- OSM version drift: everything pinned to the 2026-11-12 pull; ids
  re-verified at write time against the archive, not live OSM.
