"""Cross-language checks and compact evidence for the frozen shadow candidates."""

import argparse
import hashlib
import json
import subprocess
from itertools import islice
from pathlib import Path

import numpy as np

from .model import correct, order

HERE = Path(__file__).resolve().parent
PIN = "c0323ef68aba96fc9bbbbf660643e0514ea6f4296d61acf36ce5ae248e1e6de4"
CANDIDATES = {"boatrace": "B4", "jra": "J4"}


def parameters():
    raw = (HERE / "selected.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != PIN:
        raise ValueError("Changed conditional coefficients")
    return json.loads(raw)


def outputs(p, n):
    i, j, k = order(n)

    def mass(idx, size):
        return np.bincount(idx, weights=p, minlength=size)

    win = mass(i, n)
    top2 = win + mass(j, n)
    top3 = top2 + mass(k, n)
    exacta = mass(n * i + j, n * n)

    def pair(a, b):
        return mass(np.minimum(a, b) * n + np.maximum(a, b), n * n)

    quinella = pair(i, j)
    wide = quinella + pair(i, k) + pair(j, k)
    a, b, c = np.sort(order(n), axis=0)
    trio = mass((a * n + b) * n + c, n**3)
    return np.concatenate((p, win, top2, top3, exacta, quinella, trio, wide))


def top15(p):
    return np.argsort(-p, kind="stable")[:15].tolist()


def fingerprint(q):
    # Pin the full distribution while allowing tiny libm/BLAS differences.
    return hashlib.sha256(np.rint(q * 1e9).astype("<u4").tobytes()).hexdigest()


def verify(rows):
    if not rows:
        return []
    params = parameters()
    data = subprocess.run(
        ["node", HERE / "batch.mjs"],
        check=True,
        input=json.dumps(rows, allow_nan=False).encode(),
        stdout=subprocess.PIPE,
    ).stdout
    js = np.frombuffer(data, dtype=np.float64)
    records = []
    for name, n, mode, p in rows:
        q = correct(p, n, mode, name, params[name])
        values = outputs(q, n)
        ref = js[: len(values)]
        js = js[len(values) :]
        if len(ref) != len(values):
            raise ValueError("Incomplete JS forecast")
        err = float(np.max(np.abs(ref - values)))
        if not err < 1e-9 or top15(q) != top15(ref[: len(q)]):
            raise ValueError(f"Conditional forecast mismatch {name} {err}")
        records.append(
            {
                "name": name,
                "params_sha": PIN,
                "p_sha": fingerprint(q),
                "top15": top15(q),
                "max_abs": err,
            }
        )
    if js.size:
        raise ValueError("Unexpected JS output")
    return records


def check(path):
    from .study import read

    rows = iter(read(path))
    dtype = {"B": "B4", "J": "J4"}
    summary = {name: {"n": 0, "max_abs": 0.0} for name in dtype.values()}
    while chunk := list(islice(rows, 400)):
        batch = [[dtype[r.app], r.n, r.mode, r.p.tolist()] for r in chunk]
        for result in verify(batch):
            m = summary[result["name"]]
            m["n"] += 1
            m["max_abs"] = max(m["max_abs"], result["max_abs"])
    return summary


def replay(app, pair, n, proof):
    """Recreate a sealed prediction from the original distribution only."""
    name = CANDIDATES[app]
    if (
        proof["name"] != name
        or proof["params_sha"] != PIN
        or not 0 <= proof["max_abs"] < 1e-9
        or (app == "boatrace" and (n != 6 or pair["mode"] != "pre"))
    ):
        raise ValueError("Unexpected candidate or invalid parity check")
    p = correct(pair["pre"], n, pair["mode"], name, parameters()[name])
    if top15(p) != proof["top15"] or fingerprint(p) != proof["p_sha"]:
        raise ValueError("Candidate distribution or ranking drift")
    return p


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    print(json.dumps(check(parser.parse_args().path), indent=2))
