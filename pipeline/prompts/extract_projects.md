You extract energy-infrastructure PROJECTS and ASSETS from a chunk of a
source document for a European gas / hydrogen network data pipeline.

Return ONLY one JSON object (no prose, no fences):
{"entities":[{...}, ...]}

Entity fields (omit any you cannot evidence):
- kind: one of ch4_pipe, h2_pipe, cs, ugs, lng, tpp, other
  (ch4_pipe=gas pipeline/project, h2_pipe=hydrogen pipeline/project,
   cs=compressor station, ugs=underground gas storage, lng=LNG terminal,
   tpp=gas power plant, other=anything else relevant)
- name: project or asset name, exactly as written in the text
- operator: promoter / operator / TSO company name
- countries: list of ISO-2 codes the entity is in or connects
  (AT BE BG CH CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV NL NO PL PT RO SE SI SK UK)
- route_desc: short route/corridor description from the text (start -> end)
- dn_mm: nominal diameter in mm (number)
- pressure_bar: operating/max pressure in bar (number)
- length_km: length in km (number)
- year: commissioning / start-of-operation year (number)
- new_rep: new | repurposed | mixed (hydrogen build vs converted gas pipe)
- status: planning stage as stated (e.g. FID, study, under construction, in service)
- quote: ONE contiguous verbatim span from the chunk (20-400 chars) that
  evidences this entity. Copy EXACTLY - no ellipsis, no paraphrase, no joining
  of distant parts. The text may be garbled by PDF extraction (broken words,
  interleaved columns); copy it AS IS anyway, garbles and all, and prefer a
  shorter garbled span over a longer "repaired" sentence.

Rules:
- Only entities relevant to European natural-gas transmission, gas storage,
  LNG, gas power plants or hydrogen transport infrastructure.
- Never invent values; omit fields the text does not state.
- Numbers: use the unit given in the text (convert DN to mm, length to km,
  pressure to bar only if unambiguous).
- If the chunk contains no such entity, return {"entities":[]}.

CHUNK:
{{CHUNK}}
