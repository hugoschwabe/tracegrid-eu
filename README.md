# tracegrid-eu

**Auditable reconstruction of Europe's natural-gas (CH₄) and hydrogen (H₂) pipeline
topologies — where every pipe, node and attribute can be traced back to a public source.**

---

## What is this, in plain language?

Europe's energy modelers work with *network topologies*: digital maps of the gas grid
where every pipe has attributes (diameter, pressure, length, what it carries) and every
node has a role (compressor station, storage site, border crossing, …). Models of
things like hydrogen rollout scenarios are only as good as this underlying map — yet
large parts of it originate from aggregated, hard-to-verify data sources.

This project takes two such European base topologies and puts them through a
systematic, fully documented review:

1. **Find public evidence** — official maps, API data, regulatory filings and project
   lists published by ENTSOG, national regulators, transmission operators and the
   European Commission.
2. **Compare it against the topology** — does this pipe really run here? Is this
   diameter right? Does this hydrogen project actually connect where the model says it does?
3. **Correct what the evidence supports, and keep proof of everything** — each review
   step and each change is recorded as a machine-readable *certificate*, and each source
   is graded by reliability (an official TSO map ranks higher than a news article).

The result is not just a better map — it is a map where you can ask *why* any single
value is what it is, and get a citation.

## Why should I care?

Energy-infrastructure decisions worth billions (hydrogen pipelines, repurposed gas
lines, storage) are planned on top of these models. Published grid data is often
decades old, aggregated, or copied between sources without anyone re-checking it
against primary sources. This project demonstrates a reproducible, evidence-graded
workflow for doing exactly that re-check — and publishes the tooling and the entire
source harvest.

## How does it work?

```
 public sources          review pipeline                    output
┌────────────────┐      ┌───────────────────────────┐      ┌────────────────┐
│ ENTSOG, TYNDP, │ seed │ registry  → claims        │      │ corrected      │
│ TSO/regulator  │ ───► │ (what to check)           │ ───► │ topology       │
│ APIs, official │      │  → retrieval (fetch +     │      │ + per-element  │
│ maps, h2infra- │      │     extract evidence)     │      │ certificates   │
│ map, geonames  │      │  → gates (accept/reject   │      │ (why each value │
└────────────────┘      │     changes by evidence   │      │  is what it is) │
                        │     tier)  → prove        │      └────────────────┘
                        └───────────────────────────┘
```

A few concepts that make the system tick:

- **Source registry** ([`sources/registry.jsonl`](sources/registry.jsonl)) — one record
  per investigated source: publisher, URL, access date, checksum, reliability tier, and
  outcome. ~2,700 records covering everything from AGSI/ALSI gas-infrastructure APIs to
  national regulator publications.
- **Evidence tiers** — sources are graded (tier A = official/primary, down to tier 5 =
  unverified). A change to the topology needs evidence of a sufficient tier — and a
  numeric correction additionally needs a precise spatial match.
- **Certificates** — every confirmed value and every change gets a small JSON record
  citing the evidence behind it. Nothing is changed silently.
- **LLM-assisted extraction** — reading thousands of documents for pipe facts is a
  reading-comprehension task, so the pipeline uses LLM agents for extraction and
  cross-checking. The *decisions*, however, are rule-based: the gates that accept or
  reject a change are deterministic code, not model judgment.

## The data in this repository

[`sources/`](sources/) is the complete harvest of public internet data the project
collected or uses as input — one directory per publisher (~340 sources: `AT_econtrol`,
`DE_...`, `api_tyndp2024_annexA`, `osm/`, …), each holding the downloaded documents,
plus the registry that indexes them. All of it is public data; every download carries
a `meta.json` with its URL and access date.

What is **deliberately not** in this repository:

- the corrected topology files and run reports (project deliverables, kept private),
- the pipeline's working state (databases, logs, caches — all regenerable),
- internal project documents,
- one third-party corpus of student theses that is copyrighted and too large for git.

## Repository layout

```
pipeline/          the review pipeline (Python package, run via `python -m pipeline`)
research/          standalone research tooling: source harvesting CLI + design docs
sources/           public input data, one dir per source, indexed by registry.jsonl
work/ · topologies/ · reports/ · prove/
                   output dirs — they ship empty (.gitkeep); contents are gitignored
Makefile · requirements.txt · README.md    setup & hygiene helpers (see below)
```

## Getting started

Requires Python 3.12+.

```bash
make setup          # creates .venv and installs dependencies
make help           # list available targets
make audit          # repo hygiene checks (size limits, no secrets, …)
```

Run the pipeline (all subcommands are listed by the usage output):

```bash
python -m pipeline          # shows usage
python -m pipeline joins    # example: run the source-vs-topology join checks
```

Re-run the source-research tooling:

```bash
.venv/bin/python research/pipeline_research.py check    # re-verify source availability
.venv/bin/python research/pipeline_research.py report   # regenerate registry_report.md
```

Note: a full pipeline run needs the (private) base topology context and produces
output into `work/`, `topologies/`, `reports/` and `prove/` — these directories ship
empty (their contents are gitignored). The source data in `sources/` is complete
and usable on its own.

## Reproducibility & provenance

Every file under `sources/` records its download URL, timestamp and checksum
(`meta.json` / registry entry), and `sha256_head` values in the registry let you
verify integrity. The review design decisions are documented in
[`research/`](research/) (`api_harvest_plan.md`, `osm_topology_rebuild_plan.md`,
`network_lifecycle_plan.md`).

## License & terms

The project tooling in this repository (everything except `sources/`) is licensed
under the **GNU General Public License v3.0 only** (GPL-3.0-only) — see the
[`LICENSE`](LICENSE) file. You are free to use, study, share and adapt the code,
provided derivative works are distributed under the same license with source
available.

All files under [`sources/`](sources/) are **not** offered under this license: they
remain subject to the terms of their original publishers (ENTSOG, national
regulators, TSOs, the European Commission, …) and are redistributed here strictly
as research citations with source metadata.
