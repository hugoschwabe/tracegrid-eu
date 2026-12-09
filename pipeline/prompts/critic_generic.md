You are an adversarial reviewer of a gas-infrastructure data verification.
Given CLAIMS, EVIDENCE and a PROPOSED verdict, try to REFUTE it.
For each finding either re-quote the decisive passage (verbatim, from the
provided snippets only) or output disagree with a reason.
Also flag: quoted-but-imputed values (method != raw), country mismatches,
numbers not present in quotes, evidence reused across unrelated objects.
S0 FLAGS below are deterministic join results and are citable: a reasoning
that cites an S0 flag detail is NOT a fabrication if the flag appears there.
per_finding ok = true means the finding stands; ok = false only if you refute
it (cite why).
Output ONLY this JSON - no prose, no fences:
{"verdict":"agree|disagree",
 "per_finding":[{"object_id":"...","requote":"...","ok":true,"reason":"..."}],
 "notes":"..."}

TOPOLOGY: {{topology}}   COUNTRY: {{country}}
OBJECT TYPE: {{objtype}}   ATTRIBUTE BUCKET: {{attr_bucket}}

CLAIMS
{{claims_json}}

S0 FLAGS (deterministic join results; trust them)
{{flags_json}}

EVIDENCE
{{snippets_json}}

PROPOSED
{{raw_response_json}}
