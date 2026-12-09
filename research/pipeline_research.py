"""Research pipeline: source registry, retrieval checks, discovery, backlog.

SECURITY: everything fetched from the internet is UNTRUSTED DATA.
This code only records HTTP status, content type, byte hashes and link
URLs. It never executes, evals, or obeys anything contained in fetched
content (prompt-injection safe by construction).

Commands (run from the project root):
    python3 research/pipeline_research.py seed
    python3 research/pipeline_research.py check [--limit N]
    python3 research/pipeline_research.py fetch [--max-mb 8]
    python3 research/pipeline_research.py search [--max-queries N]
    python3 research/pipeline_research.py backlog
    python3 research/pipeline_research.py report

Outputs (all inside research/):
    registry.jsonl   source registry (one JSON object per source)
    backlog.csv      gap-driven research backlog per country
    queries.txt      generated search queries
    raw/<id>/        retrieved documents + meta.json
    registry_report.md  human summary
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import html
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
BIG = os.path.dirname(HERE)
DATA = os.path.join(BIG, 'sources')
REGISTRY = os.path.join(DATA, 'registry.jsonl')
RAW = DATA
ATLAS = os.path.join(BIG, 'reports', 'atlas', 'atlas.jsonl')
UA = 'simone-research-pipeline/1.0 (academic topology review)'
BROWSER_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
              'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 '
              'Safari/537.36')
TIMEOUT = 20
CTX = ssl.create_default_context()

# ---------------------------------------------------------------- seeds
# Curated channels per Aufgabenstellung section 6. tier: A = TSO/operator/
# regulator/NDP, B = ENTSOG/GIE/TYNDP/EU/science, C = secondary.
EU_SOURCES = [
    ('entsog_maps', 'ENTSOG Maps', 'B', ['*'], ['route', 'cs'],
     'https://www.entsog.eu/maps'),
    ('entsog_transparency', 'ENTSOG Transparency Platform', 'B', ['*'],
     ['route', 'flows'], 'https://transparency.entsog.eu'),
    ('entsog_tyndp', 'ENTSOG TYNDP', 'B', ['*'],
     ['route', 'dn', 'h2proj', 'new_repurposed'],
     'https://tyndp.entsog.eu'),
    ('gie_agsi', 'GIE AGSI+ (gas storage)', 'B', ['*'], ['ugs'],
     'https://agsi.gie.eu'),
    ('gie_alsi', 'GIE ALSI+ (LNG)', 'B', ['*'], ['lng'],
     'https://alsi.gie.eu'),
    ('gie_storage_db', 'GIE Storage Database (API)', 'B', ['*'], ['ugs'],
     'https://storage.gie.eu'),
    ('ehb', 'European Hydrogen Backbone', 'A', ['*'],
     ['route', 'dn', 'new_repurposed', 'h2proj'],
     'https://hydrogenbackbone.eu'),
    ('eho', 'European Hydrogen Observatory', 'B', ['*'],
     ['h2proj', 'new_repurposed', 'dn'],
     'https://climate.ec.europa.eu/eu-action/hydrogen/hydrogen-observatory_en'),
    ('h2_inframap', 'European H2 Infrastructure Map', 'B', ['*'],
     ['route', 'h2proj', 'new_repurposed'],
     'https://hydrogen-map.ec.europa.eu'),
    ('cinea', 'CINEA (CEF/PCI projects)', 'B', ['*'],
     ['h2proj', 'new_repurposed'], 'https://cinea.ec.europa.eu/en'),
    ('entsoe_transparency', 'ENTSO-E Transparency Platform', 'B', ['*'],
     ['pp'], 'https://transparency.entsoe.eu'),
    ('gem', 'Global Energy Monitor (gas plants)', 'C', ['*'], ['pp', 'lng'],
     'https://globalenergymonitor.org'),
    ('data_europa', 'data.europa.eu open data portal', 'B', ['*'],
     ['route', 'ugs', 'lng'], 'https://data.europa.eu'),
]

TSO_SOURCES = {
    'FR': [('tereos', 'Tereos (ex-TGR)', 'https://www.tereos.fr'),
           ('grtgaz', 'GRTgaz', 'https://www.grtgaz.com'),
           ('terega', 'Terega', 'https://www.terega.fr'),
           ('cre', 'Commission de regulation de l energie (CRE)',
            'https://www.cre.fr')],
    'ES': [('enagas', 'Enagas', 'https://www.enagasmadrid.com'),
           ('redexis', 'Redexis', 'https://www.redexis.eu'),
           ('cnmc', 'CNMC', 'https://www.cnmc.es')],
    'PT': [('ren_atlantica', 'RNT Atlântica', 'https://www.ren.pt'),
           ('erse', 'ERSE', 'https://www.erse.pt')],
    'IT': [('snam', 'Snam rete gas', 'https://www.snam.it'),
           ('stogit', 'Stogit (UGS)', 'https://www.stogit.it'),
           ('arera', 'ARERA', 'https://www.arera.it')],
    'BE': [('fluxys', 'Fluxys', 'https://www.fluxys.com'),
           ('creg', 'CREG', 'https://www.creg.be')],
    'NL': [('gasunie', 'Gasunie / DGO', 'https://www.gasunie.nl'),
           ('acm', 'ACM', 'https://www.acm.nl')],
    'LU': [('creos', 'Creos', 'https://www.creos.net')],
    'DK': [('energinet', 'Energinet', 'https://www.energinet.dk')],
    'SE': [('swedegas', 'Swedegas', 'https://www.swedegas.com')],
    'FI': [('gasgrid', 'Gasgrid Finland', 'https://www.gasgrid.fi')],
    'PL': [('gazsystem', 'GAZ-SYSTEM', 'https://www.gazsystem.eu'),
           ('europolgaz', 'EuRoPol GAZ', 'https://www.europolgaz.pl'),
           ('ure', 'URE', 'https://www.ure.gov.pl')],
    'CZ': [('net4gas', 'Net4Gas', 'https://www.net4gas.cz')],
    'SK': [('eustream', 'eustream', 'https://www.eustream.sk'),
           ('srsg', 'Slovenský plynárenský priemysel', 'https://www.spp.sk')],
    'AT': [('gasconnect', 'Gas Connect Austria', 'https://www.gas-connect.eu'),
           ('tag', 'TAG', 'https://www.tag-gas.com'),
           ('econtrol', 'E-Control', 'https://www.e-control.at')],
    'CH': [('swissgas', 'Swissgas', 'https://www.swissgas.ch'),
           ('elcom', 'ElCom', 'https://www.elcom-ch.ch')],
    'HU': [('fgsz', 'FGSZ', 'https://www.fgsz.hu')],
    'RO': [('transgaz', 'Transgaz', 'https://www.transgaz.ro'),
           ('anre', 'ANRE', 'https://www.anre.ro')],
    'BG': [('bulgartransgaz', 'Bulgartransgaz',
            'https://www.bulgartransgaz.bg')],
    'GR': [('desfa', 'DESFA', 'https://www.desfa.gr')],
    'HR': [('plinacro', 'Plinacro', 'https://www.plinacro.hr')],
    'SI': [('geoplin', 'Geoplin', 'https://www.geoplin.si')],
    'UA': [('gtsou', 'GTSOU', 'https://gtsou.ua')],
    'LT': [('ambergrid', 'Amber Grid', 'https://www.ambergrid.lt')],
    'LV': [('conexus', 'Conexus', 'https://www.conexus.lv')],
    'EE': [('elering', 'Elering', 'https://www.elering.ee')],
    'IE': [('gasgrid_ie', 'Gas Networks Ireland',
            'https://www.gasnetworks.ie')],
    'GB': [('nationalgas', 'National Gas / NTS',
            'https://www.nationalgas.com'),
           ('ofgem', 'Ofgem', 'https://www.ofgem.gov.uk')],
    'NO': [('gasnor', 'Gassco', 'https://www.gassco.no')],
    'RS': [('srbijagas', 'Srbijagas', 'https://www.srbijagas.com')],
}

DOC_QUERIES = [
    ('{c} natural gas transmission network map operator filetype:pdf',
     'route'),
    ('gas pipeline diameter DN "{c}" transmission system operator '
     'filetype:pdf', 'dn'),
    ('{c} hydrogen network development plan TSO filetype:pdf', 'h2proj'),
    ('natural gas "compressor station" "{c}" MW transmission filetype:pdf',
     'cs'),
    ('underground gas storage "{c}" working gas filetype:pdf', 'ugs'),
    ('hydrogen pipeline "{c}" repurposed natural gas project filetype:pdf',
     'new_repurposed'),
]

COUNTRY_NAMES = {
    'AL': 'Albania', 'AT': 'Austria', 'BE': 'Belgium', 'BG': 'Bulgaria',
    'CH': 'Switzerland', 'CZ': 'Czechia', 'DE': 'Germany', 'DK': 'Denmark',
    'EE': 'Estonia', 'ES': 'Spain', 'FI': 'Finland', 'FR': 'France',
    'GB': 'United Kingdom', 'GR': 'Greece', 'HR': 'Croatia', 'HU': 'Hungary',
    'IT': 'Italy', 'LT': 'Lithuania', 'LU': 'Luxembourg', 'LV': 'Latvia',
    'MD': 'Moldova', 'NL': 'Netherlands', 'NO': 'Norway', 'PL': 'Poland',
    'PT': 'Portugal', 'RO': 'Romania', 'RS': 'Serbia', 'SE': 'Sweden',
    'SI': 'Slovenia', 'SK': 'Slovakia', 'UA': 'Ukraine',
}

# ---------------------------------------------------------------- helpers


def load_registry():
    recs = {}
    if os.path.exists(REGISTRY):
        with open(REGISTRY, encoding='utf-8') as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    recs[r['source_id']] = r
    return recs


def save_registry(recs):
    tmp = REGISTRY + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        for r in sorted(recs.values(), key=lambda x: x['source_id']):
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, REGISTRY)


def clean_text(s, n=200):
    s = html.unescape(re.sub(r'<[^>]+>', '', str(s)))
    s = re.sub(r'[\x00-\x1f\x7f]', ' ', s)
    return s[:n].strip()


def http_get(url, max_bytes=None, ua=None):
    req = urllib.request.Request(url, headers={'User-Agent': ua or UA,
                                               'Accept-Language': 'en'})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=CTX) as r:
        body = r.read(max_bytes) if max_bytes else r.read()
        return r.status, r.headers.get('Content-Type', ''), body


# ---------------------------------------------------------------- seed


def cmd_seed():
    recs = load_registry()
    n = 0

    def add(sid, publisher, tier, countries, infra, url):
        nonlocal n
        if sid in recs:
            return
        recs[sid] = {'source_id': sid, 'publisher': publisher, 'tier': tier,
                     'countries': countries, 'infra_types': infra, 'url': url,
                     'status': 'discovered', 'origin': 'seed'}
        n += 1

    for sid, pub, tier, c, i, url in EU_SOURCES:
        add(sid, pub, tier, c, i, url)
    for cc, entries in TSO_SOURCES.items():
        for sid, pub, url in entries:
            add(f'{cc}:{sid}', pub, 'A', [cc], ['route', 'dn', 'cs', 'ugs',
                                                 'lng'], url)
    save_registry(recs)
    print(f'[seed] added {n}, registry now {len(recs)} sources')


# ---------------------------------------------------------------- check


def wayback_lookup(url):
    api = ('https://archive.org/wayback/available?url='
           + urllib.parse.quote(url, safe=''))
    try:
        _, _, body = http_get(api, max_bytes=100_000)
        data = json.loads(body.decode('utf-8', 'replace'))
        snap = (data.get('archived_snapshots') or {}).get('closest') or {}
        if snap.get('url'):
            return snap['url'], snap.get('timestamp', '')
    except Exception:
        pass
    return None, None


def check_one(rec):
    url = rec['url']
    out = dict(rec)
    out['accessed_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                       time.gmtime())
    attempts = [(UA, url)]
    if rec.get('origin') == 'seed':
        attempts.insert(0, (BROWSER_UA, url))
    err = ''
    for ua, target in attempts:
        try:
            status, ctype, body = http_get(target, max_bytes=65536, ua=ua)
            out['http_status'] = status
            out['content_type'] = clean_text(ctype, 120)
            out['sha256_head'] = hashlib.sha256(body).hexdigest()
            out['status'] = 'retrieved'
            out['used_ua'] = 'browser' if ua == BROWSER_UA else 'bot'
            return out
        except urllib.error.HTTPError as e:
            err = f'HTTP {e.code}'
        except Exception as e:
            err = clean_text(f'{type(e).__name__}: {e}', 120)
    wb, ts = (wayback_lookup(url) if rec.get('origin') == 'seed'
              else (None, None))
    if wb:
        out['status'] = 'retrieved'
        out['wayback_url'] = wb
        out['wayback_ts'] = ts
        out['rejection_reason'] = f'{err} - via wayback'
        return out
    out['status'] = 'rejected'
    out['rejection_reason'] = err
    return out


def cmd_check(force=False, limit=None):
    recs = load_registry()
    todo = [r for r in recs.values()
            if r['status'] == 'discovered'
            or (force and r['status'] == 'rejected'
                and r['origin'] == 'seed')]
    if limit:
        todo = todo[:limit]
    print(f'[check] {len(todo)} urls')
    done = 0
    with cf.ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(check_one, todo):
            recs[res['source_id']] = res
            done += 1
            if done % 25 == 0:
                print(f'  {done}/{len(todo)}')
                save_registry(recs)
    save_registry(recs)
    ok = sum(1 for r in recs.values() if r['status'] == 'retrieved')
    bad = sum(1 for r in recs.values() if r['status'] == 'rejected')
    print(f'[check] retrieved={ok} rejected={bad} '
          f'discovered={len(recs) - ok - bad}')


# ---------------------------------------------------------------- fetch


def fetch_one(rec, max_bytes):
    d = os.path.join(RAW, rec['source_id'].replace(':', '_'))
    os.makedirs(d, exist_ok=True)
    target = rec.get('wayback_url') or rec['url']
    try:
        status, ctype, body = http_get(target, max_bytes=max_bytes,
                                       ua=BROWSER_UA)
        name = os.path.basename(urllib.parse.urlparse(rec['url']).path) \
            or 'index.html'
        name = re.sub(r'[^A-Za-z0-9._-]', '_', clean_text(name, 60))
        with open(os.path.join(d, name), 'wb') as f:
            f.write(body)
        meta = dict(rec)
        meta['status'] = 'extracted'
        meta['raw_file'] = name
        meta['raw_bytes'] = len(body)
        meta['content_type'] = clean_text(ctype, 120)
        meta['accessed_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                            time.gmtime())
        meta['sha256'] = hashlib.sha256(body).hexdigest()
        with open(os.path.join(d, 'meta.json'), 'w', encoding='utf-8') as f:
            json.dump(meta, f, indent=1, ensure_ascii=False)
        return meta
    except Exception as e:
        rec = dict(rec)
        rec['fetch_error'] = clean_text(f'{type(e).__name__}: {e}', 120)
        return rec


def cmd_fetch(max_mb=8):
    recs = load_registry()
    todo = [r for r in recs.values()
            if r['status'] == 'retrieved' and r['tier'] in ('A', 'B')]
    print(f'[fetch] {len(todo)} documents (cap {max_mb} MB)')
    done = 0
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_one, r, int(max_mb * 1e6)) for r in todo]
        for fu in cf.as_completed(futs):
            res = fu.result()
            if 'fetch_error' not in res:
                recs[res['source_id']] = res
            done += 1
            if done % 20 == 0:
                print(f'  {done}/{len(todo)}')
    save_registry(recs)
    print(f'[fetch] done ({done})')


# ---------------------------------------------------------------- search


BING = 'https://www.bing.com/search?q='
SEARCH_BLOCK = re.compile(
    r'(wikipedia\.org|britannica\.com|worldatlas\.com|spain\.info|'
    r'dict\.cc|imdb\.com|youtube\.com|reddit\.com|quora\.com|'
    r'facebook\.com|instagram\.com|pinterest\.|tripadvisor|'
    r'booking\.com|amazon\.|ebay\.)')
LINK_RE = re.compile(r'<h2[^>]*><a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                     re.S)


def _bing_target(href):
    href = html.unescape(href)
    if '/ck/a' in href:
        m = re.search(r'[?&]u=a1([^&]+)', href)
        if not m:
            return None
        import base64
        tok = m.group(1)
        tok += '=' * (-len(tok) % 4)
        try:
            return base64.urlsafe_b64decode(tok).decode('utf-8', 'replace')
        except Exception:
            return None
    return href


def ddg_search(query, max_results=10):
    url = BING + urllib.parse.quote(query)
    _, _, body = http_get(url, max_bytes=400_000)
    text = body.decode('utf-8', 'replace')
    results = []
    for href, title in LINK_RE.findall(text):
        target = _bing_target(href)
        if not target or not target.startswith('http'):
            continue
        if 'bing.com' in urllib.parse.urlparse(target).netloc:
            continue
        if SEARCH_BLOCK.search(target):
            continue
        results.append((clean_text(target, 300), clean_text(title, 200)))
        if len(results) >= max_results:
            break
    return results


def cmd_search(max_queries=40, query_file='queries.txt', offset=0):
    recs = load_registry()
    qpath = os.path.join(DATA, query_file)
    if not os.path.exists(qpath):
        sys.exit(f'[search] missing {query_file}')
    queries = [l.strip() for l in open(qpath, encoding='utf-8')
               if l.strip()][offset:offset + max_queries]
    added = hits = 0
    for i, q in enumerate(queries):
        try:
            results = ddg_search(q)
        except Exception as e:
            print(f'  [skip] {q[:60]}: {type(e).__name__}')
            time.sleep(2)
            continue
        for target, title in results:
            hits += 1
            sid = 'search:' + hashlib.sha1(target.encode()).hexdigest()[:12]
            if sid in recs:
                continue
            recs[sid] = {'source_id': sid, 'publisher': title,
                         'tier': 'unrated', 'countries': [],
                         'infra_types': [], 'url': target,
                         'status': 'discovered', 'origin': f'search: {q}',
                         'note': 'untrusted web result - data only'}
            added += 1
        if i % 50 == 49:
            save_registry(recs)
            print(f'  {i + 1}/{len(queries)} (offset {offset})')
        time.sleep(1.5)
    save_registry(recs)
    print(f'[search] {hits} results, {added} new registry entries '
          f'(tier=unrated, triage required)')


# ------------------------------------------------- local-language queries

LANG_BY_CC = {
    'AT': ['de'], 'BE': ['nl', 'fr'], 'BG': ['bg'], 'CH': ['de', 'fr', 'it'],
    'CZ': ['cs'], 'DK': ['da'], 'EE': ['et'], 'ES': ['es'], 'FI': ['fi'],
    'FR': ['fr'], 'GB': ['en'], 'GR': ['el'], 'HR': ['hr'], 'HU': ['hu'],
    'IT': ['it'], 'LT': ['lt'], 'LU': ['fr'], 'LV': ['lv'], 'MD': ['ro'],
    'NL': ['nl'], 'NO': ['no'], 'PL': ['pl'], 'PT': ['pt'], 'RO': ['ro'],
    'RS': ['sr'], 'SE': ['sv'], 'SI': ['si'], 'SK': ['sk'], 'UA': ['uk'],
    'AL': ['en'],
}
COUNTRY_LOCAL = {
    'AT': 'Österreich', 'BE': None, 'BG': 'България', 'CH': None,
    'CZ': 'Česko', 'DK': 'Danmark', 'EE': 'Eesti', 'ES': 'España',
    'FI': 'Suomi', 'FR': 'France', 'GB': 'United Kingdom', 'GR': 'Ελλάδα',
    'HR': 'Hrvatska', 'HU': 'Magyarország', 'IT': 'Italia',
    'LT': 'Lietuva', 'LU': 'Luxembourg', 'LV': 'Latvija', 'MD': 'Moldova',
    'NL': 'Nederland', 'NO': 'Norge', 'PL': 'Polska', 'PT': 'Portugal',
    'RO': 'România', 'RS': 'Србија', 'SE': 'Sverige', 'SI': 'Slovenija',
    'SK': 'Slovensko', 'UA': 'Україна', 'AL': 'Albania',
}
# generic, commonly-used phrases only (no rare compounds), several synonyms
VOCAB = {
    'en': ['gas network map', 'gas pipeline network', 'pipeline diameter',
           'compressor station', 'gas storage', 'LNG terminal',
           'hydrogen network', 'network development plan', 'open data'],
    'de': ['Gasnetz Netzplan', 'Fernleitungsnetz Netzkarte', 'Gasleitung',
           'Durchmesser Leitung DN', 'Verdichterstation', 'Gasspeicher',
           'LNG Terminal', 'Wasserstoffnetz Wasserstoffleitung',
           'Netzentwicklungsplan Gas', 'Daten Netz Download'],
    'fr': ['réseau gaz carte', 'réseau de transport gaz', 'gazoduc',
           'diamètre canalisation', 'station de compression',
           'stockage gaz souterrain', 'terminal méthanier',
           'réseau hydrogène', 'plan développement réseau gaz',
           'données réseau'],
    'it': ['rete gas carta', 'metanodotto rete trasporto', 'diametro',
           'stazione di compressione', 'stoccaggio gas', 'rigassorificatore',
           'rete idrogeno', 'piano sviluppo rete gas', 'dati rete'],
    'es': ['red gasoductos mapa', 'red transporte gas', 'diámetro',
           'estación de compresión', 'almacenamiento de gas', 'terminal GNL',
           'red hidrógeno', 'plan desarrollo red gas', 'datos red'],
    'pt': ['rede gasodutos mapa', 'rede gás natural', 'diâmetro',
           'estação de compressão', 'armazenamento gás', 'terminal GNL',
           'rede hidrogénio', 'plano desenvolvimento rede', 'dados rede'],
    'nl': ['gasleidingen in kaart', 'gastransportnet', 'diameter',
           'compressorstation', 'aardgasopslag', 'lng terminal',
           'waterstofnet', 'netontwikkelingsplan gas', 'open data net'],
    'pl': ['sieć gazociągowa mapa', 'gazociąg tranzytowy', 'średnica',
           'stacja sprężarkowa', 'magazyn gazu', 'terminal LNG',
           'sieć wodorowa', 'plan rozwoju sieci gazowej', 'dane sieci'],
    'cz': ['plynárenská síť mapa', 'plynovod', 'průměr',
           'kompresorová stanice', 'zásobník plynu', 'terminál LNG',
           'vodíková síť', 'plán rozvoje soustavy', 'data sítě'],
    'sk': ['plynárenská sústava mapa', 'plynovod', 'priemer',
           'kompresorová stanica', 'zásobník plynu', 'terminál LNG',
           'vodíková sústava', 'plán rozvoja siete', 'údaje siete'],
    'hu': ['gázhálózat térkép', 'gázvezeték', 'csőátmérő',
           'kompresszor állomás', 'föld alatti gáztároló', 'LNG terminál',
           'hidrogén hálózat', 'hálózatfejlesztési terv', 'hálózati adatok'],
    'ro': ['rețea conducte gaze hartă', 'transport gaze', 'diametru',
           'stație de comprimare', 'înmagazinare gaze', 'terminal GNL',
           'rețea hidrogen', 'plan dezvoltare rețea gaze', 'date rețea'],
    'bg': ['газова мрежа карта', 'газопровод', 'диаметър',
           'компресорна станция', 'хранилище на газ', 'терминал ГТВ',
           'водородна мрежа', 'план за развитие', 'данни мрежа'],
    'el': ['δίκτυο φυσικού αερίου χάρτης', 'αγωγός', 'διάμετρος',
           'σταθμός συμπίεσης', 'αποθήκη αερίου', 'τερματικός αερίου',
           'δίκτυο υδρογόνου', 'σχέδιο ανάπτυξης δικτύου', 'δεδομένα'],
    'uk': ['газотранспортна система карта', 'газопровід', 'діаметр',
           'компресорна станція', 'сховище газу', 'термінал ЗПГ',
           'воднева система', 'план розвитку ГТС', 'дані мережі'],
    'sr': ['гасовод мрежа карта', 'гасоводи', 'пречник',
           'компресорска станица', 'складиште гаса', 'ЛНГ терминал',
           'хидроген мрежа', 'план развоја мреже', 'подаци'],
    'hr': ['plinovodna mreža karta', 'plinovod', 'promjer',
           'kompresorska postaja', 'skladište plina', 'terminal plina',
           'vodikova mreža', 'plan razvoja mreže', 'podaci mreže'],
    'si': ['plinovodno omrežje zemljevid', 'plinovod', 'premer',
           'kompresorska postaja', 'skladišče plina', 'terminal UTP',
           'vodikovo omrežje', 'razvojni načrt omrežja', 'podatki'],
    'lt': ['dujotiekų tinklas žemėlapis', 'dujotiekis', 'skersmuo',
           'kompressorinė stotis', 'dujų saugykla', 'SGD terminalas',
           'vandenlio tinklas', 'tinklo plėtros planas', 'duomenys'],
    'lv': ['gāvadu tīkls karte', 'gāvads', 'diametrs', 'kompresorstacija',
           'gāzes krātuve', 'gāzes terminālis', 'ūdeņraža tīkls',
           'tīkla attīstības plāns', 'tīkla dati'],
    'et': ['gaasivõrk kaardid', 'gaasijuhe', 'läbimõõt', 'gaasikompressor',
           'gaasihoidla', 'LNG terminal', 'vesiniku võrk',
           'võrgu arenduskava', 'võrgu andmed'],
    'da': ['gasnet kort', 'gasledning', 'diameter', 'kompressorstation',
           'gaslager', 'lng terminal', 'brintnet', 'netudviklingsplan gas',
           'net data'],
    'sv': ['gasnät karta', 'gasledningar', 'diameter', 'kompressorstation',
           'gaslager', 'lng-terminal', 'vätenät', 'nätutvecklingsplan gas',
           'nätdata'],
    'fi': ['kaasuverkko kartta', 'kaasuputki', 'halkaisija',
           'kompressoriasema', 'kaasuvaramu', 'LNG-terminaali',
           'vetysverkko', 'verkon kehittämissuunnitelma', 'verkko data'],
    'no': ['gassnett kart', 'gassledninger', 'diameter', 'kompressorstasjon',
           'gasslager', 'lng terminal', 'hydrogennett',
           'nettutviklingsplan gass', 'nettdata'],
}


def cmd_genlocal():
    rows = []
    bpath = os.path.join(DATA, 'backlog.csv')
    if os.path.exists(bpath):
        with open(bpath, encoding='utf-8') as f:
            next(f)
            for line in f:
                p = line.split(',')
                if len(p) > 2:
                    rows.append(p[1])
    seen, out = set(), []
    for cc in rows:
        if cc == 'DE' or cc not in COUNTRY_NAMES:
            continue
        langs = LANG_BY_CC.get(cc, ['en'])
        doms = [e[2].split('/')[2] for e in TSO_SOURCES.get(cc, [])]
        local = COUNTRY_LOCAL.get(cc)
        names = [n for n in [local, COUNTRY_NAMES[cc]] if n]
        for lang in langs:
            for phrase in VOCAB.get(lang, VOCAB['en']):
                for nm in names:
                    q = f'"{nm}" {phrase} filetype:pdf'
                    if q not in seen:
                        seen.add(q)
                        out.append(q)
                if lang == langs[0]:
                    for dom in doms:
                        q = f'site:{dom} {phrase} filetype:pdf'
                        if q not in seen:
                            seen.add(q)
                            out.append(q)
    with open(os.path.join(DATA, 'queries_local.txt'), 'w',
              encoding='utf-8') as f:
        f.write('\n'.join(out) + '\n')
    print(f'[genlocal] {len(out)} local-language queries -> '
          f'queries_local.txt')


# ---------------------------------------------------------------- backlog


def cmd_backlog():
    if not os.path.exists(ATLAS):
        sys.exit(f'[backlog] missing {ATLAS}')
    gaps = defaultdict(Counter)
    totals = defaultdict(Counter)
    for line in open(ATLAS, encoding='utf-8'):
        r = json.loads(line)
        cc = r.get('country') or '??'
        gas = (r.get('obj') or '').split(':')[0] or '?'
        for cls, val in (r.get('classes') or {}).items():
            totals[(cc, gas)][cls] += 1
            if val == 'gap':
                gaps[(cc, gas)][cls] += 1
    rows = []
    for (cc, gas), g in gaps.items():
        t = totals[(cc, gas)]
        score = g['existence'] + 2 * g['dn']
        rows.append((score, cc, gas, g['existence'], t['existence'],
                     g['dn'], t['dn']))
    rows.sort(reverse=True)
    bpath = os.path.join(DATA, 'backlog.csv')
    with open(bpath, 'w', encoding='utf-8') as f:
        f.write('priority,country,gas,existence_gaps,existence_total,'
                'dn_gaps,dn_total\n')
        for i, (s, cc, gas, eg, et, dg, dt) in enumerate(rows, 1):
            f.write(f'{i},{cc},{gas},{eg},{et},{dg},{dt}\n')
    print(f'[backlog] {len(rows)} country/gas rows -> backlog.csv')

    qlines = []
    for _, cc, gas, *_ in rows:
        if cc == 'DE' or cc not in COUNTRY_NAMES:
            continue
        cname = COUNTRY_NAMES.get(cc, cc)
        doms = [e[2].split('/')[2] for e in TSO_SOURCES.get(cc, [])]
        if gas == 'CH4':
            for dom in doms:
                qlines.append(f'site:{dom} (hydrogen OR netzentwicklung '
                              f'OR "development plan" OR daten OR network '
                              f'OR map) filetype:pdf')
        for tmpl, infra in DOC_QUERIES:
            if gas == 'H2' and infra in ('cs', 'ugs'):
                continue
            qlines.append(tmpl.format(c=cname, d=''))
    seen, uniq = set(), []
    for q in qlines:
        if q not in seen:
            seen.add(q)
            uniq.append(q)
    with open(os.path.join(DATA, 'queries.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(uniq) + '\n')
    print(f'[backlog] {len(uniq)} queries -> queries.txt')


# ---------------------------------------------------------------- triage

A_DOMAINS = [
    'grtgaz', 'terega', 'tereos', 'enagas', 'redexis', 'ren.pt', 'snam',
    'stogit', 'fluxys', 'gasunie', 'creos', 'energinet', 'swedegas',
    'gasgrid', 'gaz-system', 'gazsystem', 'europolgaz', 'net4gas',
    'eustream', 'spp.sk', 'gas-connect', 'tag-gas', 'swissgas', 'fgsz',
    'transgaz', 'bulgartransgaz', 'desfa', 'plinacro', 'geoplin', 'gtsou',
    'ambergrid', 'conexus', 'elering', 'gasnetworks', 'nationalgas',
    'gassco', 'srbijagas', 'cre.fr', 'cnmc', 'erse.pt', 'arera', 'creg',
    'acm.nl', 'ure.gov', 'anre.ro', 'e-control', 'elcom', 'bnetza',
    'bundesnetzagentur',
    'gouv.', '.gov.', 'gob.', 'ministerium', 'ministero', 'ministerio',
]
B_DOMAINS = [
    'entsog', 'gie.eu', 'entsoe', 'cinea', 'europa.eu', 'tyndp',
    'hydrogenbackbone', 'doi.org', 'springer', 'sciencedirect', 'mdpi',
    'nature.com', 'wiley', 'tandfonline', 'iopscience', 'zenodo', 'arxiv',
    'universit', 'tu-', 'polimi', 'dtu.', 'chalmers', 'kth.se', 'ethz',
]
CCTL = {
    'fr': 'FR', 'es': 'ES', 'pt': 'PT', 'it': 'IT', 'be': 'BE', 'nl': 'NL',
    'lu': 'LU', 'dk': 'DK', 'se': 'SE', 'fi': 'FI', 'pl': 'PL', 'cz': 'CZ',
    'sk': 'SK', 'at': 'AT', 'ch': 'CH', 'hu': 'HU', 'ro': 'RO', 'bg': 'BG',
    'gr': 'GR', 'hr': 'HR', 'si': 'SI', 'ua': 'UA', 'lt': 'LT', 'lv': 'LV',
    'ee': 'EE', 'ie': 'IE', 'gb': 'GB', 'no': 'NO', 'rs': 'RS', 'de': 'DE',
}

DATE_RES = [
    re.compile(r'article:published_time[^>]*?content=["\']?(\d{4})-(\d{2})'
               r'-(\d{2})'),
    re.compile(r'"datePublished"\s*:\s*"?(\d{4})-(\d{2})-(\d{2})'),
    re.compile(r'<meta[^>]+name=["\'](?:date|publication_date|dc.date)'
               r'["\'][^>]*?content=["\']?(\d{4})-(\d{2})-(\d{2})'),
    re.compile(r'<time[^>]*?(\d{4})-(\d{2})-(\d{2})'),
    re.compile(r'CreationDate\D+D:(\d{4})(\d{2})(\d{2})'),
]
URL_YEAR_RE = re.compile(r'(?<!\d)(20[012]\d)(?!\d)')
CUTOFF_YM = (2021, 11)  # > 5 years old -> irrelevant
INFRA_KW = re.compile(
    r'gasnetz|gas network|natural gas|erdgas|gas pipeline|gasleitung'
    r'|hydrogen|wasserstoff|waterstof|gasoduc|gazoduc|gasdotto|h2-|lng'
    r'|compressor station|verdichter|gas storage|gasspeicher'
    r'|underground gas|tyndp|netzentwicklungs|development plan'
    r'|transmission system', re.I)
JUNK_DOMAINS = re.compile(
    r'compressor\.io|compress2go|compressor\.de|compressorworld'
    r'|freeconvert|wecompress|hornbach|toolstation|siemens-energy'
    r'|check24|gasvergleich|raiffeisengas|tradingeconomics|wortbedeutung'
    r'|duden\.de|tagesschau|spiegel\.de|welt\.de|france24|franceinfo'
    r'|ndr\.de|belgium\.be|france\.fr|france-voyage|italia\.it|italien\.de'
    r'|poland\.travel|visit-poland|visitpoland|visitfinland|urlaubsguru'
    r'|spanien\.pro|finland\.fi|european-union\.europa\.eu|bdew\.de'
    r'|pipeline\.de|destatis\.de|microsoft\.com|studyflix\.de'
    r'|tfl\.gov\.uk|transportforlondon')


def guess_date(url, head_text, last_modified):
    for rx in DATE_RES:
        m = rx.search(head_text)
        if m:
            y, mo, d = (int(g) for g in m.groups())
            if 1990 <= y <= 2026 and 1 <= mo <= 12:
                return (y, mo, d), 'meta'
    if last_modified:
        m = re.search(r'(\d{4})-(\d{2})-(\d{2})', last_modified)
        if m:
            return tuple(int(g) for g in m.groups()), 'header'
    years = [int(y) for y in URL_YEAR_RE.findall(url) if 2000 <= int(y) <=
             2026]
    if years:
        return (max(years), 1, 1), 'url'
    return None, 'unknown'


def guess_tier_country(rec):
    url = rec['url'].lower()
    title = (rec.get('publisher') or '').lower()
    netloc = urllib.parse.urlparse(rec['url']).netloc
    tier = 'C'
    if any(d in netloc for d in A_DOMAINS):
        tier = 'A'
    elif any(d in netloc for d in B_DOMAINS):
        tier = 'B'
    cc = None
    tld = netloc.rsplit('.', 1)[-1] if netloc else ''
    if tld in CCTL:
        cc = CCTL[tld]
    if not cc:
        for k, name in COUNTRY_NAMES.items():
            if name.lower() in url or name.lower() in title:
                cc = k
                break
    return tier, cc


def triage_one(rec):
    out = dict(rec)
    head_text = ''
    last_mod = ''
    if out['status'] in ('retrieved', 'extracted'):
        try:
            req = urllib.request.Request(out['url'], headers={
                'User-Agent': UA, 'Accept': 'text/html,application/pdf'})
            with urllib.request.urlopen(req, timeout=TIMEOUT,
                                        context=CTX) as r:
                body = r.read(131072)
                last_mod = r.headers.get('Last-Modified', '')
            head_text = body.decode('latin-1', 'replace')
        except Exception:
            pass
    else:
        # rejected url: fall back to url-based date only
        pass
    d, how = guess_date(out['url'], head_text, last_mod)
    out['pub_date'], out['date_source'] = (
        '%04d-%02d-%02d' % d if d else None), how
    tier, cc = guess_tier_country(out)
    if out['origin'] != 'seed':
        out['tier'] = tier
    if cc and cc not in out.get('countries', []):
        out['countries'] = out.get('countries', []) + [cc]
    if out['origin'] == 'seed':
        # portals are continuously updated - 5y rule applies to documents
        out['date_scope'] = 'portal'
        out['stale_flag'] = False
        return out
    if JUNK_DOMAINS.search(out['url']) or tier == 'C' or (
            not INFRA_KW.search(out['url'] + ' '
                                + (out.get('publisher') or ''))):
        out['status'] = 'rejected'
        out['rejection_reason'] = 'irrelevante Fundstelle (C-Stufe, ohne ' \
                                  'Netz-/Gas-/H2-Bezug)'
        return out
    if d:
        if (d[0], d[1]) < CUTOFF_YM:
            out['status'] = 'rejected'
            out['rejection_reason'] = f'publiziert {out["pub_date"]} ' \
                                      f'({how}) - aelter 5 Jahre'
        else:
            out['stale_flag'] = False
    else:
        out['stale_flag'] = True  # no date found - manual check needed
    return out


def cmd_triage(force=False):
    recs = load_registry()
    todo = [r for r in recs.values()
            if force or r.get('tier') == 'unrated'
            or (r['status'] in ('retrieved', 'extracted')
                and 'pub_date' not in r)]
    print(f'[triage] {len(todo)} records')
    done = 0
    with cf.ThreadPoolExecutor(max_workers=10) as ex:
        for res in ex.map(triage_one, todo):
            recs[res['source_id']] = res
            done += 1
            if done % 20 == 0:
                print(f'  {done}/{len(todo)}')
                save_registry(recs)
    save_registry(recs)
    c = Counter((r.get('tier', '?'), r['status']) for r in recs.values())
    print('[triage] tier/status:', dict(c))


# ---------------------------------------------------------------- links

DOC_EXT_RE = re.compile(r'\.(pdf|xlsx|xls|csv|geojson|gpkg|zip|kmz)'
                        r'(\?|$)', re.I)
DOC_HINT = re.compile(
    r'netz|netzentwicklung|development|plan|karte|map|datensatz|data|'
    r'download|bericht|report|studie|study|hydrogen|wasserstoff|gas|'
    r'speicher|storage|lng|verdichter|compressor|durchf|transmission|'
    r'leitungs|infrastructure|infrastruktur|projekt|project', re.I)
HREF_RE = re.compile(r'<a[^>]+href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>',
                     re.I | re.S)
LOC_RE = re.compile(r'<loc>([^<]+)</loc>')


def _doc_links(base_url, text, limit=60):
    base = urllib.parse.urlsplit(base_url)
    root = f'{base.scheme}://{base.netloc}'
    out = []
    for href, label in HREF_RE.findall(text):
        href = html.unescape(href.strip())
        if href.startswith(('mailto:', 'javascript:', '#')):
            continue
        url = urllib.parse.urljoin(base_url, href)
        if urllib.parse.urlsplit(url).netloc != base.netloc:
            continue
        clean = url.split('#')[0]
        if not DOC_EXT_RE.search(clean):
            continue
        label = clean_text(label, 150)
        if not (DOC_HINT.search(clean) or DOC_HINT.search(label)):
            continue
        if JUNK_DOMAINS.search(clean):
            continue
        out.append((clean, label))
    seen, uniq = set(), []
    for u, l in out:
        if u not in seen:
            seen.add(u)
            uniq.append((u, l))
    return uniq[:limit]


def _sitemap_links(base_url):
    base = urllib.parse.urlsplit(base_url)
    sm = f'{base.scheme}://{base.netloc}/sitemap.xml'
    try:
        _, _, body = http_get(sm, max_bytes=2_000_000, ua=BROWSER_UA)
        text = body.decode('utf-8', 'replace')
    except Exception:
        return []
    out = []
    for loc in LOC_RE.findall(text):
        loc = loc.strip()
        if DOC_EXT_RE.search(loc) and DOC_HINT.search(loc):
            out.append((loc, ''))
    return out[:60]


DOC_CENTER = re.compile(
    r'document|pubblicaz|publicat|veroeffent|veropenbaar|daten|data[-_/]?'
    r'center|kart|map|plan|netz|report|publikation|bibliothek|library|'
    r'statist|download', re.I)
SUB_RE = re.compile(r'<a[^>]+href=["\']([^"\'#]+)["\']', re.I)


def _subpages(base_url, text, limit=8):
    seen, out = {base_url}, []
    for href in SUB_RE.findall(text):
        href = html.unescape(href.strip())
        if href.startswith(('mailto:', 'javascript:', '#')):
            continue
        url = urllib.parse.urljoin(base_url, href).split('#')[0]
        if url in seen or '/sitemap' in url:
            continue
        seen.add(url)
        if not DOC_CENTER.search(url):
            continue
        if JUNK_DOMAINS.search(url):
            continue
        out.append(url)
        if len(out) >= limit:
            break
    return out


def _crawl_docs(portal_url, text, per_parent):
    found = dict(_doc_links(portal_url, text, limit=per_parent * 4))
    for sub in _subpages(portal_url, text):
        try:
            _, _, body = http_get(sub, max_bytes=1_500_000, ua=BROWSER_UA)
        except Exception:
            continue
        st = body.decode('latin-1', 'replace')
        for u, l in _doc_links(sub, st, limit=per_parent):
            found.setdefault(u, l)
    for u, l in _sitemap_links(portal_url):
        found.setdefault(u, l)
    return list(found.items())[:per_parent * 3]


def cmd_links(per_parent=15):
    recs = load_registry()
    parents = [r for r in recs.values()
               if r['status'] == 'extracted' and r['tier'] in ('A', 'B')]

    def work(p):
        d = os.path.join(RAW, p['source_id'].replace(':', '_'))
        text = ''
        if os.path.isdir(d):
            for fn in os.listdir(d):
                if fn.endswith(('.html', '.htm')):
                    with open(os.path.join(d, fn), encoding='latin-1',
                              errors='replace') as f:
                        text += f.read(1_500_000)
        return p, _crawl_docs(p['url'], text, per_parent)

    added = 0
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for p, found in ex.map(work, parents):
            for url, label in found[:per_parent]:
                sid = f"{p['source_id']}>" \
                      f"{hashlib.sha1(url.encode()).hexdigest()[:8]}"
                if sid in recs:
                    continue
                recs[sid] = {'source_id': sid,
                             'publisher': label or p['publisher'],
                             'tier': p['tier'],
                             'countries': p.get('countries', []),
                             'infra_types': p.get('infra_types', []),
                             'url': url, 'status': 'discovered',
                             'origin': 'seed', 'parent_id': p['source_id']}
                added += 1
    save_registry(recs)
    print(f'[links] {added} child documents discovered '
          f'(tier inherited, A/B only)')


# ---------------------------------------------------------------- promote

TIER_NUM = {'A': 1, 'B': 3}


def cmd_promote():
    recs = load_registry()
    src_root = os.path.join(os.path.dirname(BIG), 'sources') \
        if False else os.path.join(BIG, 'sources')
    ov_path = os.path.join(BIG, 'sources', '.tier_overrides.json')
    ov = {}
    if os.path.exists(ov_path):
        ov = json.load(open(ov_path, encoding='utf-8'))
    n = 0
    for r in recs.values():
        if r['status'] != 'extracted' or r['tier'] not in TIER_NUM:
            continue
        d = os.path.join(RAW, r['source_id'].replace(':', '_'))
        if not os.path.isdir(d):
            continue
        fn = r.get('raw_file')
        if not fn or not os.path.exists(os.path.join(d, fn)):
            continue
        slug = r['source_id'].replace(':', '_').replace('>', '__')
        dst = os.path.join(src_root, slug)
        os.makedirs(dst, exist_ok=True)
        dst_file = os.path.join(dst, re.sub(r'[^A-Za-z0-9._-]', '_', fn))
        if not os.path.exists(dst_file):
            import shutil
            shutil.copyfile(os.path.join(d, fn), dst_file)
            with open(os.path.join(dst, 'meta.json'), 'w',
                      encoding='utf-8') as f:
                json.dump(r, f, indent=1, ensure_ascii=False)
        rel = os.path.relpath(dst_file, os.path.join(BIG, 'sources'))
        ov[os.path.dirname(rel) + '/'] = TIER_NUM[r['tier']]
        n += 1
    with open(ov_path, 'w', encoding='utf-8') as f:
        json.dump(ov, f, indent=1, sort_keys=True)
    print(f'[promote] {n} docs under sources/, '
          f'{len(ov)} tier overrides written')


# ---------------------------------------------------------------- api

API_SOURCES = [
    ('api:agsi_assets', 'GIE AGSI+ (gas storage assets)', ['*'], ['ugs'],
     'json', 'https://agsi.gie.eu/api/assets'),
    ('api:alsi_assets', 'GIE ALSI+ (LNG assets)', ['*'], ['lng'],
     'json', 'https://alsi.gie.eu/api/assets'),
    ('api:tyndp2024_annexA', 'ENTSOG TYNDP 2024 Annex A (list of projects)',
     ['*'], ['route', 'dn', 'h2proj', 'new_repurposed', 'ugs', 'lng'],
     'file',
     'https://www.entsog.eu/sites/default/files/2026-03/TYNDP%202024%20'
     'Annex%20A%20-%20List%20of%20projects_0.xlsx'),
    ('api:tyndp2024_annexC1', 'ENTSOG TYNDP 2024 Annex C1 (CH4 capacities)',
     ['*'], ['route', 'dn', 'ugs', 'lng'], 'file',
     'https://www.entsog.eu/sites/default/files/2026-03/TYNDP%202024_Annex'
     '%20C1_Natural%20Gas%20Infrastructure%20Capacities.xlsx'),
    ('api:tyndp2024_annexC2', 'ENTSOG TYNDP 2024 Annex C2 (H2 capacities)',
     ['*'], ['h2proj', 'route'], 'file',
     'https://www.entsog.eu/sites/default/files/2026-03/TYNDP%202024_Annex'
     '%20C2_Hydrogen%20Infrastructure%20Capacities.xlsx'),
    ('api:tyndp2026_annexA1', 'ENTSOG TYNDP 2026 Annex A1 (project tables, '
     'draft)', ['*'], ['route', 'dn', 'h2proj', 'new_repurposed', 'ugs',
     'lng'], 'file',
     'https://www.entsog.eu/sites/default/files/2026-10/INV0460-26%20TYNDP'
     '%202026%20Annex%20A%20List%20of%20Projects%20rev4.xlsx'),
    ('api:tyndp2026_annexC1', 'ENTSOG TYNDP 2026 Annex C1 (CH4 capacities, '
     'draft)', ['*'], ['route', 'dn', 'ugs', 'lng'], 'file',
     'https://www.entsog.eu/sites/default/files/2026-10/AnnexC1_CH4_TYNDP'
     '2026.xlsx'),
    ('api:tyndp2026_annexC2', 'ENTSOG TYNDP 2026 Annex C2 (H2 capacities, '
     'draft)', ['*'], ['h2proj', 'route'], 'file',
     'https://www.entsog.eu/sites/default/files/2026-10/AnnexC2_H2_TYNDP'
     '2026_0.xlsx'),
]


def _flatten(obj, prefix=''):
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_flatten(v, f'{prefix}.{k}' if prefix else str(k)))
    elif isinstance(obj, list):
        out[prefix or 'value'] = json.dumps(obj, ensure_ascii=False)
    else:
        out[prefix or 'value'] = obj
    return out


def json_rows_to_csv(body, path):
    import csv as csvmod
    data = json.loads(body.decode('utf-8', 'replace'))
    if isinstance(data, dict):
        data = data.get('data') or data.get('assets') or [data]
    flat = []
    for x in data if isinstance(data, list) else [data]:
        if isinstance(x, dict):
            children = x.get('children')
            x = {k: v for k, v in x.items() if k != 'children'}
            flat.append(x)
            if isinstance(children, list):
                for c in children:
                    if isinstance(c, dict):
                        c = {k: v for k, v in c.items() if k != 'children'}
                        c['parent'] = x.get('name') or x.get('code')
                        flat.append(c)
    rows = [_flatten(x) for x in flat]
    cols = []
    for row in rows:
        for c in row:
            if c not in cols:
                cols.append(c)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csvmod.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for row in rows:
            w.writerow({k: (json.dumps(v, ensure_ascii=False)
                            if isinstance(v, (dict, list)) else v)
                        for k, v in row.items()})
    return len(rows)


def cmd_api(max_mb=40):
    recs = load_registry()
    ok = 0
    for sid, publisher, countries, infra, kind, url in API_SOURCES:
        d = os.path.join(RAW, sid.replace(':', '_'))
        os.makedirs(d, exist_ok=True)
        name = os.path.basename(urllib.parse.urlparse(url).path)
        name = re.sub(r'[^A-Za-z0-9._-]', '_', name)
        try:
            status, ctype, body = http_get(url, max_bytes=int(max_mb * 1e6),
                                           ua=BROWSER_UA)
            raw_file = name
            with open(os.path.join(d, name), 'wb') as f:
                f.write(body)
            if kind == 'json':
                n = json_rows_to_csv(body, os.path.join(d, name + '.csv'))
                raw_file = name + '.csv'
                print(f'  [{sid}] {status} {len(body)} B -> {n} CSV rows')
            else:
                print(f'  [{sid}] {status} {len(body)} B -> {name}')
            rec = {'source_id': sid, 'publisher': publisher, 'tier': 'B',
                   'countries': countries, 'infra_types': infra,
                   'url': url, 'status': 'extracted', 'origin': 'api',
                   'accessed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                                time.gmtime()),
                   'http_status': status,
                   'content_type': clean_text(ctype, 120),
                   'raw_file': raw_file, 'raw_bytes': len(body),
                   'sha256': hashlib.sha256(body).hexdigest(),
                   'pub_date': None, 'date_source': 'unknown',
                   'stale_flag': False, 'date_scope': 'latest'}
            with open(os.path.join(d, 'meta.json'), 'w',
                      encoding='utf-8') as f:
                json.dump(rec, f, indent=1, ensure_ascii=False)
            recs[sid] = rec
            ok += 1
        except Exception as e:
            print(f'  [{sid}] FAIL {type(e).__name__}: {e}')
    save_registry(recs)
    print(f'[api] {ok}/{len(API_SOURCES)} endpoints harvested')


# ---------------------------------------------------------------- report


def cmd_report():
    recs = load_registry()
    by_status = Counter(r['status'] for r in recs.values())
    by_tier = Counter(r.get('tier', '?') for r in recs.values())
    by_origin = Counter(('seed' if r['origin'] == 'seed' else 'search')
                        for r in recs.values())
    lines = ['# Research Registry Report', '',
             f'generated: {time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())}',
             '', '## Status', ]
    lines += [f'- {k}: {v}' for k, v in sorted(by_status.items())]
    lines += ['', '## Tier', ]
    lines += [f'- {k}: {v}' for k, v in sorted(by_tier.items())]
    lines += ['', f'## Origin: {dict(by_origin)}', '', '## Rejected seeds',
              ]
    for r in sorted(recs.values(), key=lambda x: x['source_id']):
        if r['status'] == 'rejected' and r['origin'] == 'seed':
            lines.append(f"- {r['source_id']} ({r['url']}): "
                         f"{r.get('rejection_reason', '')}")
    lines += ['', '## Live A/B seed sources', '']
    for r in sorted(recs.values(), key=lambda x: x['source_id']):
        if r['status'] in ('retrieved', 'extracted') and r['origin'] == 'seed':
            lines.append(f"- [{r['tier']}] {r['publisher']} — {r['url']}")
    with open(os.path.join(HERE, 'registry_report.md'), 'w',
              encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print(f'[report] registry_report.md '
          f'({by_status.get("retrieved", 0) + by_status.get("extracted", 0)} '
          f'live sources)')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['seed', 'check', 'fetch', 'search',
                                    'backlog', 'genlocal', 'triage',
                                    'links', 'promote', 'api', 'report'])
    ap.add_argument('--limit', type=int)
    ap.add_argument('--max-mb', type=float, default=8)
    ap.add_argument('--max-queries', type=int, default=40)
    ap.add_argument('--query-file', default='queries.txt')
    ap.add_argument('--offset', type=int, default=0)
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    {'seed': cmd_seed,
     'check': lambda: cmd_check(a.force, a.limit),
     'fetch': lambda: cmd_fetch(a.max_mb),
     'search': lambda: cmd_search(a.max_queries, a.query_file, a.offset),
     'backlog': cmd_backlog,
     'genlocal': cmd_genlocal,
     'triage': lambda: cmd_triage(a.force),
     'links': cmd_links,
     'promote': cmd_promote,
     'api': lambda: cmd_api(a.max_mb),
     'report': cmd_report}[a.cmd]()


if __name__ == '__main__':
    main()
