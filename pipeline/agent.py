import json
import os
import re
import subprocess
import threading
import time

from . import config as C

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

_SEM = threading.Semaphore(C.MAX_INFLIGHT)
_PROCS = {}
_PL = threading.Lock()
_PID = [0]


def _ensure_home():
    home = C.OPENCODE_HOME / "opencode"
    home.mkdir(parents=True, exist_ok=True)
    link = home / "auth.json"
    src = C.USER_OPENCODE_HOME / "auth.json"
    if src.exists() and not link.exists():
        link.symlink_to(src)
    return str(C.OPENCODE_HOME)


def kill_all():
    with _PL:
        procs = list(_PROCS.values())
    for p in procs:
        try:
            p.terminate()
        except OSError:
            pass
    deadline = time.time() + 5
    for p in procs:
        while p.poll() is None and time.time() < deadline:
            time.sleep(0.1)
        if p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass


def _env():
    return dict(os.environ, XDG_DATA_HOME=_ensure_home())


def template_hash(name):
    from .util import sha256_file
    return sha256_file(C.PROMPTS / name)


def render(name, mapping):
    txt = (C.PROMPTS / name).read_text(encoding="utf-8")
    for k, v in mapping.items():
        txt = txt.replace("{{" + k + "}}", v)
    return txt


def _clean_snippets(snippets):
    out = []
    for s in snippets:
        d = {k: v for k, v in s.items() if not k.startswith("_")}
        if s.get("_dist") is not None:
            d["dist_km"] = s["_dist"]
        if s.get("_prov"):
            d["prov"] = s["_prov"]
        out.append(d)
    return out


def parse_json(text, required=("verdict",)):
    """Extract the last balanced JSON object containing all `required` keys."""
    t = _ANSI.sub("", text)
    best = None
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", t):
        try:
            obj, _ = dec.raw_decode(t[m.start():])
        except ValueError:
            continue
        if isinstance(obj, dict) and all(k in obj for k in required):
            best = obj
    return best


_TRANSIENT = re.compile(
    r"concurrent|stream|quota|429|rate.?limit|overloaded|busy|reset", re.I)


def _spawn(cmd, timeout=None):
    with _PL:
        _PID[0] += 1
        key = _PID[0]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env=_env(), start_new_session=True)
    with _PL:
        _PROCS[key] = p
    timed_out = False
    try:
        try:
            out, errb = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            p.kill()
            out, errb = p.communicate()
    finally:
        with _PL:
            _PROCS.pop(key, None)
    return p, out or "", errb or "", timed_out


def call(prompt, sandbox=None, timeout=None, retries=2, required=("verdict",),
         model=None):
    """Run one headless opencode turn; returns (raw_text, parsed_or_None)."""
    sandbox = sandbox or "."
    timeout = timeout or C.CALL_TIMEOUT_S
    os.makedirs(sandbox, exist_ok=True)
    cmd = ["opencode", "run", "--model", model or C.MODEL, "--dir", sandbox,
           "--title", f"bigproj {os.path.basename(sandbox)}", prompt]
    err = ""
    for attempt in range(retries + 1):
        with _SEM:
            try:
                p, raw, perr, timed_out = _spawn(cmd, timeout)
                rc = p.returncode
            except OSError as e:
                rc, raw, perr, timed_out = -1, "", str(e), False
        if timed_out:
            rc, err = -99, f"timeout after {timeout}s"
        elif rc == 0:
            parsed = parse_json(raw, required)
            if parsed is not None:
                return raw, parsed
            err = f"no JSON in output (rc={rc})"
        else:
            err = f"rc={rc}: {(perr or raw)[-400:]}"
        if attempt < retries and (timed_out or _TRANSIENT.search(err or "")):
            time.sleep(C.RETRY_BACKOFF_S * (attempt + 1))
    return err, None


def proposer(job, claims, snippets, flags):
    prompt = render("verify_generic.md", {
        "topology": job["topology"], "country": job["country"],
        "objtype": job["objtype"], "attr_bucket": job["attr_bucket"],
        "claims_json": json.dumps(claims, ensure_ascii=False, indent=1),
        "flags_json": json.dumps(flags, ensure_ascii=False, indent=1),
        "snippets_json": json.dumps(_clean_snippets(snippets),
                                    ensure_ascii=False, indent=1),
    })
    return prompt, call(prompt, sandbox=job["_sandbox"])


def critic(job, claims, snippets, proposed, flags=None):
    prompt = render("critic_generic.md", {
        "topology": job["topology"], "country": job["country"],
        "objtype": job["objtype"], "attr_bucket": job["attr_bucket"],
        "claims_json": json.dumps(claims, ensure_ascii=False, indent=1),
        "flags_json": json.dumps(flags or [], ensure_ascii=False, indent=1),
        "snippets_json": json.dumps(_clean_snippets(snippets),
                                    ensure_ascii=False, indent=1),
        "raw_response_json": json.dumps(proposed, ensure_ascii=False, indent=1),
    })
    return prompt, call(prompt, sandbox=job["_sandbox"])
