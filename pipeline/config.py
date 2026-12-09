from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # project root (tracegrid-eu)
REPO = ROOT.parent.parent                              # simone_pipeline repo
PIPE = ROOT / "pipeline"
SOURCES = ROOT / "sources"
ORIGINALS = ROOT / "originals"
WORK = ROOT / "work"
TEXT = WORK / "text"
RUNS = WORK / "runs"
TOPOLOGIES = ROOT / "topologies"
REPORTS = ROOT / "reports"
PROVE = ROOT / "prove"
PROMPTS = PIPE / "prompts"

NUTS_SHP = REPO / "NUTS3" / "NUTS_RG_20M_2024_4326.shp"
ENTSOG = SOURCES / "entsog"
CH4_XML = ENTSOG / "EU_BASE_11.XML"
H2_XML = ENTSOG / "EU_H2_CS_2050.XML"
# delivered topology file names in topologies/vNNNN/ (current, legacy):
# v0026+ use the NEW_* names; older version dirs keep the original names.
TOPO_NAMES = {"CH4": ("NEW_CH4_TOPO.XML", "EU_BASE_11.XML"),
              "H2": ("NEW_H2_TOPO.XML", "EU_H2_CS_2050.XML")}
NODE_CTX_CSV = SOURCES / "EU_CH4_nodes" / "Tabelle1.csv"

REGISTRY_DB = WORK / "registry.db"
TOPOLOGY_DB = WORK / "topology.db"
JOINS_DB = WORK / "joins.db"
CLAIMS_DB = WORK / "claims.db"
QUEUE_DB = WORK / "queue.db"
TEXT_IDX_DB = WORK / "text_idx.db"
MANIFEST = WORK / "corpus_manifest.json"

MODEL = "gufo/Qwen3.8-Flash-Next"
WORKERS = 4
LEASE_TTL_S = 900

# isolated opencode data home so headless child sessions never pollute the
# user's interactive session list (auth.json is symlinked in at first use)
OPENCODE_HOME = WORK / "opencode_home"
USER_OPENCODE_HOME = Path.home() / ".local" / "share" / "opencode"
MAX_INFLIGHT = 4                       # concurrent `opencode run` processes
RETRY_BACKOFF_S = 20                   # extra wait per retry on stream/quota errors
CALL_TIMEOUT_S = 900                   # hard kill for a hung `opencode run` child
STOP_FILE = WORK / "STOP"              # `python -m pipeline stop` touches this
RETRIEVAL_K = 25
SNIPPET_MAX_CHARS = 1200

# element-name prefixes this pipeline created itself (reconstruction links,
# h2inframap corridors and their connectors, manual draws).  Their colour is an
# identity, not a diff: they must stay red/blue in every later version instead
# of decaying to the provenance colour of the base network.
INSERTED_PREFIX = ("H2KOR", "H2IMP", "H2IML", "H2EDIT")

DN_RANGE = (100, 1600)                 # mm, G3
PRESSURE_RANGE = {"CH4": (16, 100), "H2": (30, 100)}   # bar
PIPE_LEN_RANGE = (0.01, 1200)          # km
J02_EPS_KM = 25
J05_MATCH_KM = 25
J07_MATCH_KM = 15
J08_BUFFER_KM = 5
J08_CORR_KM = 5
# radius in which a project name printed on an h2inframap.eu corridor line may
# name a pipe of ours (tier B: a curated map, so it is labelled as such and
# never overrides a tier-A corridor or TYNDP attribution)
H2IM_NAME_KM = 5
J12_BUFFER_KM = 3
NUMERIC_MAX_TIER = 3                   # numeric evidence needs tier <= 3 ...
NUMERIC_MATCH_KM = 0.5                 # ... plus raw prov and <= 0.5 km overlay match
NUMERIC_MIN_MOP = 30.0                 # matched segment must be transmission MOP (bar)

LOAD_TYPES = {"IN", "DSO", "PDSO", "Northstream"}      # pivot P5: structural QC only

COUNTRIES = {
    "AT": "Austria", "BE": "Belgium", "BG": "Bulgaria", "CH": "Switzerland",
    "CZ": "Czechia|Czech Republic", "DE": "Germany", "DK": "Denmark",
    "EE": "Estonia", "ES": "Spain|Espana", "FI": "Finland", "FR": "France",
    "GR": "Greece", "HR": "Croatia", "HU": "Hungary", "IE": "Ireland",
    "IT": "Italy", "LT": "Lithuania", "LU": "Luxembourg", "LV": "Latvia",
    "NL": "Netherlands|Niederlande|Nederland", "NO": "Norway", "PL": "Poland|Polen",
    "PT": "Portugal", "RO": "Romania|Rumania", "SE": "Sweden|Schweden",
    "SI": "Slovenia", "SK": "Slovakia|Slowakei", "UK": "United Kingdom|UK|Britain",
    "GB": "United Kingdom|UK|Britain", "EU": "Europe|Europa|EU",
    "CY": "Cyprus", "BA": "Bosnia and Herzegovina|Bosnia", "RS": "Serbia",
    "UA": "Ukraine", "MD": "Moldova", "ME": "Montenegro", "MK": "North Macedonia",
    "AL": "Albania", "TR": "Turkey|Türkiye|Turkiye", "XK": "Kosovo",
}

# tier heuristics (override in sources/.tier_overrides.json: {rel_path_prefix: tier})
TIER_RULES = [
    (1, ["fluxys_reseau", "gascade", "grtgaz", "gasunie", "enagas", "terie",
         "terna", "ogp", "sweden gasnet", "transustria", "gipore", "ren ",
         "eustream", "bursgas", "fNB", "net4gh"]),
    (2, ["regulier", "regulator", "bnetza", "e-control", "creg", "nrani"]),
    (3, ["tyndp", "entsog", "ty-sys", "agsi", "alsi"]),
    (4, ["iggielgn", "abschlussarbeiten", "iggie", "osm", "openstreetmap",
         "wri", "gppd"]),
]
