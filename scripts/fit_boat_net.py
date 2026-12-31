"""Fit the network of the long-run forecast (boat_long.Network) and put it into a model file. Run by hand, never on GitHub Actions.

It reads the same yearly inputs as the trees and compares the six boats at once. It is no better than the trees, but it errs
elsewhere: the mean of both is what helps. Needs JAX (CPU, about 20 minutes on 4 cores), which nothing else here uses.
  python scripts/fit_boat_net.py WORK --first 2016-01-01 --stop 2025-12-01 --model TREES.json.gz --output MODEL.json.gz
WORK is that of fit_boat_long.py. Only races before --stop are used, so --stop must be that of the trees in --model.
"""
import argparse
import gzip
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

import jax
import jax.numpy as jnp
import numpy as np

import boat_long as L
import fit_boat_long as F
from rank_model import ORDERS

SIZE, HEADS, LAYERS, BATCH, RATE, DROP, DECAY = 128, L.Network.HEADS, 2, 1024, 1.5e-3, .15, .02
EPOCHS = 12  # chosen on 2022 alone (4, 7 or 12), then confirmed on 2023, 2024 and 2025
SHARE = .5
HALF_LIFE = F.RECENCY_HALFLIFE
SAME = jnp.eye(6, dtype=bool)
I, J, K = (jnp.array(v) for v in ORDERS.T)


def start(key, inputs):
    """Starting numbers by name."""
    keys, p = iter(jax.random.split(key, 60)), {}

    def dense(name, a, b, scale=1.0):
        p[f"{name}.w"], p[f"{name}.b"] = scale * jax.random.normal(next(keys), (a, b)) / np.sqrt(a), jnp.zeros(b)

    dense("in", inputs, SIZE)
    p["lane"], p["venue"] = .3 * jax.random.normal(next(keys), (6, SIZE)), .1 * jax.random.normal(next(keys), (24, SIZE))
    p["venue_lane"], p["pair2"], p["pair3"], p["norm"] = jnp.zeros((24, 6)), jnp.zeros((6, 6)), jnp.zeros((6, 6)), jnp.ones(SIZE)
    for k in range(LAYERS):
        p[f"layers.{k}.n1"] = p[f"layers.{k}.n2"] = jnp.ones(SIZE)
        for name, a, b, scale in (("q", 1, 1, 1), ("k", 1, 1, 1), ("v", 1, 1, 1), ("o", 1, 1, .3), ("up", 1, 2, 1), ("down", 2, 1, .3)):
            dense(f"layers.{k}.{name}", a * SIZE, b * SIZE, scale)
    for name in ("one", "two", "three"):
        dense(name, SIZE, 1, .1)
    for name in ("a2", "b2", "a3", "b3", "c3", "d3"):
        dense(name, SIZE, 32, .3)
    return p


def tickets(p, x, lane, venue, key):
    """boat_long.Network.some() for the training, with dropout."""
    keys, n = iter(jax.random.split(key, 1 + 2 * LAYERS)), len(x)
    drop = lambda h: h * jax.random.bernoulli(next(keys), 1 - DROP, h.shape) / (1 - DROP)
    dense = lambda name, h: h @ p[f"{name}.w"] + p[f"{name}.b"]

    def norm(name, h):
        h = h - h.mean(-1, keepdims=True)
        return p[name] * h / jnp.sqrt((h ** 2).mean(-1, keepdims=True) + 1e-6)

    h = dense("in", drop(x)) + p["lane"][lane] + p["venue"][venue][:, None]
    for layer in (f"layers.{k}" for k in range(LAYERS)):
        u = norm(f"{layer}.n1", h)
        q, k, v = (dense(f"{layer}.{name}", u).reshape(n, 6, HEADS, SIZE // HEADS) for name in "qkv")
        seen = jax.nn.softmax(jnp.einsum("nihd,njhd->nhij", q, k) / np.sqrt(SIZE // HEADS), 3)
        h = h + drop(dense(f"{layer}.o", jnp.einsum("nhij,njhd->nihd", seen, v).reshape(n, 6, SIZE)))
        h = h + drop(dense(f"{layer}.down", jax.nn.gelu(dense(f"{layer}.up", norm(f"{layer}.n2", h)))))
    h = norm("norm", h)
    courses = lane[:, :, None], lane[:, None, :]
    pair = lambda a, b: jnp.einsum("nid,njd->nij", a, b) / 4
    first = dense("one", h)[..., 0] + p["venue_lane"][venue[:, None], lane]
    second = dense("two", h)[..., 0][:, None] + pair(dense("a2", h), dense("b2", h)) + p["pair2"][courses]
    third = (dense("three", h)[..., 0][:, None, None] + (pair(dense("a3", h), dense("c3", h)) + p["pair3"][courses])[:, :, None]
             + pair(dense("b3", h), dense("d3", h))[:, None])
    second = jnp.where(SAME, -1e9, second)
    third = jnp.where(SAME[:, None] | SAME[None], -1e9, third)
    behind = lambda z: jax.nn.log_softmax(z, -1)
    return behind(first)[:, I] + behind(second)[:, I, J] + behind(third)[:, I, J, K]


def loss(p, x, lane, venue, code, weight, key):
    return -(weight * tickets(p, x, lane, venue, key)[jnp.arange(len(code)), code]).mean()


@jax.jit
def step(p, m, v, mean, t, rate, key, *batch):
    """One step of Adam with weight decay. `mean` is the running mean of the numbers, which is what gets published."""
    value, g = jax.value_and_grad(loss)(p, *batch, key)
    size = jnp.sqrt(sum((a ** 2).sum() for a in g.values()))
    each = lambda f, *trees: jax.tree.map(f, *trees)
    g = each(lambda a: a * jnp.minimum(1, 1 / (size + 1e-9)), g)
    m, v = each(lambda a, b: .9 * a + .1 * b, m, g), each(lambda a, b: .99 * a + .01 * b * b, v, g)
    p = each(lambda q, a, b: q - rate * (a / (1 - .9 ** t) / (jnp.sqrt(b / (1 - .99 ** t)) + 1e-8) + (DECAY * q if q.ndim == 2 else 0)), p, m, v)
    return p, m, v, each(lambda a, b: .999 * a + .001 * b, mean, p), value


def fit(field, order, ids, epochs, seed):
    """The entry `net` of the model file."""
    few = field.values[::9].reshape(-1, len(field.names)).astype(float)
    spread = np.nanstd(few, 0) + 1e-6
    short = lambda values: [float(f"{v:.7g}") for v in values]
    net = {"share": SHARE, "mean": short(np.nanmean(few, 0)), "sd": short(spread), "flags": np.flatnonzero(np.isnan(few).mean(0) > .02).tolist()}
    del few
    x = np.concatenate([L.network_inputs(field.values[a:a + 20000], field.names, net).astype(np.float16) for a in range(0, field.n, 20000)])
    lane, venue = field.lane.astype(np.int32), (ids // 100 % 100 - 1).astype(np.int32)
    assert (field["venue"][:, 0] == venue + 1).all()
    code = (ORDERS[None] == order[:, None]).all(2).argmax(1).astype(np.int32)
    day = L.day_number(ids // 10000).astype(float)
    weight = .5 ** ((day.max() - day) / HALF_LIFE)
    weight = (weight / weight.mean()).astype(np.float32)
    field.values = None
    key, rng = jax.random.PRNGKey(seed), np.random.default_rng(seed)
    p = start(key, x.shape[2])
    m, v, mean = jax.tree.map(jnp.zeros_like, p), jax.tree.map(jnp.zeros_like, p), p
    steps, t = len(x) // BATCH, 0
    for epoch in range(epochs):
        for rows in np.array_split(rng.permutation(len(x)), steps):
            t, rows = t + 1, rows[:len(x) // steps]
            rate = RATE * min(1, t / 300) * .5 * (1 + np.cos(np.pi * t / (epochs * steps)))
            key, now = jax.random.split(key)
            p, m, v, mean, value = step(p, m, v, mean, t, rate, now, x[rows].astype(np.float32), lane[rows], venue[rows], code[rows], weight[rows])
        F.say(f"round {epoch + 1} of {epochs}: loss of the last races {float(value):.4f}")
    return {**net, "seed": seed, "epochs": epochs, "numbers": L.packed({name: np.asarray(a) for name, a in sorted(mean.items())})}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("work", type=Path)
    parser.add_argument("--first", type=F.ymd, required=True)
    parser.add_argument("--stop", type=F.ymd, required=True)
    parser.add_argument("--model", required=True, help="the trees (fit_boat_long.py fit)")
    parser.add_argument("--output", required=True)
    parser.add_argument("--half", action="store_true", help="fit on the same random half as fit_boat_long.py fit --half")
    parser.add_argument("--epochs", type=int, default=EPOCHS)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    saved = L.read_model(args.model)
    if not saved["trained_to"] < args.stop:
        parser.error(f"The trees know races to {saved['trained_to']}")
    last_before = int(f"{date(args.stop // 10000, args.stop // 100 % 100, args.stop % 100) - timedelta(days=1):%Y%m%d}")
    field, order, ids, _ = F.load_inputs(args.work, args.first, last_before if args.half else min(last_before, saved["trained_to"]))
    use = ids // 10000 < args.stop
    if args.half:
        use = np.flatnonzero(use)[F.fitted_half(ids[use])]
    if not (isinstance(use, np.ndarray) and use.dtype == bool and use.all()):
        field, order, ids = field.some(use), order[use], ids[use]
    if sorted(field.names) != sorted(saved["inputs"]) or (field.n, ids.max() // 10000) != (saved["races"], saved["trained_to"]):
        parser.error("The trees were fitted on other inputs or races")
    if field.names != saved["inputs"]:  # the network must read the inputs in the order of the model file
        field = L.Field(saved["inputs"], field.values[:, :, [field.names.index(name) for name in saved["inputs"]]], field.lanes, field.chance)
    F.say(f"{field.n:,} races")
    saved["net"] = fit(field, order, ids, args.epochs, args.seed)
    del saved["id"]
    saved["id"] = hashlib.sha256(json.dumps(saved, sort_keys=True).encode()).hexdigest()[:16]
    raw = gzip.compress(json.dumps(saved, separators=(",", ":")).encode(), mtime=0)
    Path(args.output).write_bytes(raw)
    F.say(f"model {saved['id']}: {len(raw) / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
