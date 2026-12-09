import hashlib
import json
import os
import time

B32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def ulid():
    t = int(time.time() * 1000)
    ts = "".join(B32[(t >> (9 - i) * 5) & 31] for i in range(10))
    rnd = "".join(B32[b % 32] for b in os.urandom(16))
    return ts + rnd


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def jdump(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def jl_append(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(jdump(obj) + "\n")


def latest_run():
    """Newest run that actually has decisions, by collection time."""
    from . import config as C
    cands = []
    if C.RUNS.exists():
        for d in os.listdir(C.RUNS):
            dj = C.RUNS / d / "decisions.jsonl"
            if dj.exists():
                cands.append((dj.stat().st_mtime, d))
    return max(cands)[1] if cands else None


def jl_read(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)
