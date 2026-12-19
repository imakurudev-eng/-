"""Conditional corrections to a complete, lexicographic trifecta distribution."""

from functools import lru_cache
from itertools import permutations

import numpy as np
from scipy.optimize import minimize
from scipy.special import softmax


@lru_cache
def order(n):
    if not 5 <= n <= 18:
        raise ValueError("Unsupported field")
    return np.array(list(permutations(range(n), 3))).T


def validate(p, n):
    p = np.asarray(p, dtype=float)
    if (
        p.shape != (order(n).shape[1],)
        or not np.isfinite(p).all()
        or p.min() <= 0
        or abs(p.sum() - 1) > 1e-9
    ):
        raise ValueError("Expected a positive, normalized trifecta distribution")
    return p


def design(p, n, name):
    i, j, k = order(n)
    win = p.reshape(n, -1).sum(1)
    first = win.argmax()
    if name == "B6" and n == 6:
        x = [
            j / 5,
            k / 5,
            j < i,
            k < i,
            abs(i - j) == 1,
            abs(i - k) == 1,
            abs(j - k) == 1,
            (i - j) * (j - k) > 0,
        ]
    elif name == "J6":
        x = [(j == first) | (k == first)]
    elif name in ("B4", "B5", "J4", "J5"):
        x = []
        for pos in (j, k):
            strength = np.log(n * win[pos])
            fav = pos == first
            x.extend([strength, fav, strength * (i == first), fav * (i == first)])
    else:
        raise ValueError("Unsupported correction or field")
    return np.array(x, dtype=float).T


def correct(p, n, mode, name, beta):
    p = validate(p, n)
    if mode == "live":
        return p.copy()
    if mode != "pre":
        raise ValueError("Unknown mode")
    offset = design(p, n, name) @ np.asarray(beta)
    total = p.reshape(n, -1).sum(1, keepdims=True)
    dist = softmax((np.log(p) + offset).reshape(n, -1), axis=1)
    return validate((dist * total).ravel(), n)


def fit(train, name):
    # Only the observed winner contributes to the conditional log-likelihood.
    # Restrict the risk set before normalization for B5/J5.
    rows, base, target, lengths = [], [], [], []
    for r in train:
        p, n, y = r.p, r.n, r.y
        o = order(n)
        mask = o[0] == y[0]
        if name.endswith("5"):
            band = np.zeros(len(p), bool)
            band[np.argsort(-p, kind="stable")[5:25]] = True
            mask &= band
        hit = (o == np.array(y)[:, None]).all(0)
        if not (mask & hit).any() or mask.sum() < 2:
            continue
        x = design(p, n, name)
        rows.append(x[mask])
        base.append(np.log(p[mask]))
        target.append(hit[mask].astype(float))
        lengths.append(mask.sum())
    X, lp, t = (np.concatenate(group) for group in (rows, base, target))
    ix = np.r_[0, np.cumsum(lengths)[:-1]]

    def objective(beta):
        z = lp + X @ beta
        top = np.maximum.reduceat(z, ix)
        v = np.exp(z - np.repeat(top, lengths))
        s = np.add.reduceat(v, ix)
        loss = (top + np.log(s)).sum() - z @ t + 100 * (beta @ beta)
        grad = X.T @ (v / np.repeat(s, lengths) - t) + 200 * beta
        return loss, grad

    res = minimize(
        objective,
        np.zeros(X.shape[1]),
        jac=True,
        method="L-BFGS-B",
        options={"ftol": 1e-13, "gtol": 1e-8},
    )
    if not res.success or np.max(np.abs(res.jac)) > 0.001:
        raise ValueError(f"Fit did not converge: {res.message} {res.jac}")
    return res.x.round(10).tolist(), len(rows)
