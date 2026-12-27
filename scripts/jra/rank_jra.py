"""Variable-field-size (N=5..18) sequential top-three conditional rank model for JRA."""
from __future__ import annotations

import numpy as np


def _softmax_1d(x: np.ndarray) -> np.ndarray:
    m = np.max(x)
    e = np.exp(x - m)
    return e / np.sum(e)


def _stage_features_race(
    win_logits: np.ndarray,
    s2: np.ndarray,
    s3: np.ndarray,
    win: np.ndarray,
    gate_pct: np.ndarray,
    run_style: np.ndarray,
    prev_indices: list[int],
) -> tuple[np.ndarray, np.ndarray]:
    """Return (X[N, F], eligible[N]) for a single race conditional on prev_indices."""
    n = len(win)
    logw = np.log(np.clip(win, 1e-7, 1.0))
    n_scale = (n - 14.0) / 4.0
    cols = [
        logw,
        s2 - win_logits,
        s3 - s2,
        gate_pct,
        run_style,
        n_scale * logw,
    ]
    eligible = np.ones(n, dtype=bool)
    for idx in prev_indices:
        eligible[idx] = False
        cols.append(np.abs(gate_pct - gate_pct[idx]))
        cols.append(np.abs(run_style - run_style[idx]))
    return np.stack(cols, axis=-1), eligible


def fit_rank_heads(races: list[dict], cal_mask: np.ndarray) -> tuple[list[list[float]], list[list[float]]]:
    """Fit both full conditional pace/draw rank heads and Power-Harville baseline heads.

    Each race dict has:
      win_logits, s2, s3, win, gate_pct, run_style (1D float arrays of length N)
      order: [idx_1st, idx_2nd, idx_3rd] (valid integers < N)
    """
    from scipy.optimize import minimize, minimize_scalar
    from scipy.special import logsumexp

    direct_heads = []
    power_heads = []
    for stage in (1, 2):
        # Gather padded arrays for fast vectorized L-BFGS-B optimization
        tr_X, tr_el, tr_y = [], [], []
        ca_X, ca_el, ca_y = [], [], []
        max_n = max(len(r["win"]) for r in races)
        n_feat = 6 + 2 * stage

        for r, is_cal in zip(races, cal_mask):
            order = r["order"]
            if len(order) < 3:
                continue
            X, el = _stage_features_race(
                r["win_logits"], r["s2"], r["s3"], r["win"],
                r["gate_pct"], r["run_style"], order[:stage],
            )
            n = len(r["win"])
            Xp = np.zeros((max_n, n_feat), dtype=np.float64)
            elp = np.zeros(max_n, dtype=bool)
            Xp[:n] = X
            elp[:n] = el
            if is_cal:
                ca_X.append(Xp)
                ca_el.append(elp)
                ca_y.append(order[stage])
            else:
                tr_X.append(Xp)
                tr_el.append(elp)
                tr_y.append(order[stage])

        tr_X = np.asarray(tr_X)
        tr_el = np.asarray(tr_el)
        tr_y = np.asarray(tr_y, dtype=np.int64)
        ca_X = np.asarray(ca_X)
        ca_el = np.asarray(ca_el)
        ca_y = np.asarray(ca_y, dtype=np.int64)
        rows = np.arange(len(tr_X))
        crows = np.arange(len(ca_X))

        def objective(w):
            logits = np.where(tr_el, tr_X @ w, -np.inf)
            lse = logsumexp(logits, axis=1)
            probs = np.exp(logits - lse[:, None])
            probs = np.where(tr_el, probs, 0.0)
            probs[rows, tr_y] -= 1.0
            loss = float(np.mean(lse - logits[rows, tr_y])) + 0.002 * float(w @ w)
            grad = np.einsum("rn,rnf->f", probs, tr_X) / len(tr_X) + 0.004 * w
            return loss, grad

        w0 = np.zeros(n_feat, dtype=np.float64)
        w0[0] = 1.0
        fit = minimize(objective, w0, jac=True, method="L-BFGS-B", options={"ftol": 1e-11, "maxiter": 250})
        w_hat = fit.x

        # Calibrate temperature on calibration split
        ca_logits = np.where(ca_el, ca_X @ w_hat, -np.inf)
        ca_actual = ca_logits[crows, ca_y]
        scale = minimize_scalar(
            lambda t: float(np.mean(logsumexp(t * ca_logits, axis=1) - t * ca_actual)),
            bounds=(0.4, 1.8),
            method="bounded",
        ).x
        direct_heads.append((scale * w_hat).round(8).tolist())

        # Power-Harville baseline (only log(win) coefficient)
        all_logw = np.where(ca_el, ca_X[:, :, 0], -np.inf)
        all_act = all_logw[crows, ca_y]
        beta = minimize_scalar(
            lambda b: float(np.mean(logsumexp(b * all_logw, axis=1) - b * all_act)),
            bounds=(0.3, 1.6),
            method="bounded",
        ).x
        power_heads.append([round(float(beta), 8)] + [0.0] * (n_feat - 1))

    return direct_heads, power_heads


def race_rank_distribution(
    win_logits: np.ndarray,
    s2: np.ndarray,
    s3: np.ndarray,
    win: np.ndarray,
    gate_pct: np.ndarray,
    run_style: np.ndarray,
    heads: list[list[float]],
    return_list: bool = True,
) -> dict:
    """Compute exact Win/Top2/Top3 marginals and Exacta/Trifecta distributions for 1 race (N<=18)."""
    n = len(win)
    logw = np.log(np.clip(win, 1e-7, 1.0))
    n_scale = (n - 14.0) / 4.0
    d2 = s2 - win_logits
    d3 = s3 - s2

    h2 = heads[0]
    h3 = heads[1]

    base2 = (
        h2[0] * logw + h2[1] * d2 + h2[2] * d3
        + h2[3] * gate_pct + h2[4] * run_style + h2[5] * (n_scale * logw)
    )
    base3 = (
        h3[0] * logw + h3[1] * d2 + h3[2] * d3
        + h3[3] * gate_pct + h3[4] * run_style + h3[5] * (n_scale * logw)
    )

    gate_diff = np.abs(gate_pct[:, None] - gate_pct[None, :])   # (N, N)
    style_diff = np.abs(run_style[:, None] - run_style[None, :])  # (N, N)

    # Stage 2: (i, j) matrix
    sc2 = base2[None, :] + h2[6] * gate_diff + h2[7] * style_diff
    np.fill_diagonal(sc2, -np.inf)
    sc2_max = np.max(sc2, axis=1, keepdims=True)
    e2 = np.exp(sc2 - sc2_max)
    p2 = e2 / np.sum(e2, axis=1, keepdims=True)
    exacta = win[:, None] * p2  # (N, N)

    # Stage 3: (i, j, k) 3D tensor
    sc3 = (
        base3[None, None, :]
        + h3[6] * gate_diff[:, None, :]
        + h3[7] * style_diff[:, None, :]
        + h3[8] * gate_diff[None, :, :]
        + h3[9] * style_diff[None, :, :]
    )
    idx_n = np.arange(n)
    sc3[idx_n, :, idx_n] = -np.inf  # k == i
    sc3[:, idx_n, idx_n] = -np.inf  # k == j
    sc3[idx_n, idx_n, :] = -np.inf  # i == j
    # Safe softmax along k (avoid NaN on diagonal i == j)
    sc3_max = np.max(sc3, axis=2, keepdims=True)
    sc3_max_clean = np.where(np.isfinite(sc3_max), sc3_max, 0.0)
    sc3_safe = np.where(np.isfinite(sc3_max), sc3 - sc3_max_clean, -np.inf)
    e3 = np.exp(sc3_safe)
    denom3 = np.sum(e3, axis=2, keepdims=True)
    p3 = np.where(denom3 > 0, e3 / np.where(denom3 > 0, denom3, 1.0), 0.0)
    tri_tensor = exacta[:, :, None] * p3  # (N, N, N), 0 on any duplicate index

    top2 = np.clip(win + np.sum(exacta, axis=0), 0.0, 1.0)
    top3 = np.clip(top2 + np.sum(tri_tensor, axis=(0, 1)), 0.0, 1.0)

    out = {
        "win": win,
        "top2": top2,
        "top3": top3,
        "exacta": exacta,
        "tri_tensor": tri_tensor,
    }
    if return_list:
        flat = tri_tensor.ravel()
        # Return only valid distinct triples sorted or unsorted
        nz = np.flatnonzero(flat > 0)
        ii = nz // (n * n)
        rem = nz % (n * n)
        jj = rem // n
        kk = rem % n
        out["trifecta"] = list(zip(ii.tolist(), jj.tolist(), kk.tolist(), flat[nz].tolist()))
    return out


def _ece(y: np.ndarray, p: np.ndarray, bins: int = 12) -> float:
    edges = np.linspace(0.0, 1.0, bins + 1)
    ece = 0.0
    n = len(y)
    if n == 0:
        return 0.0
    for lo, hi in zip(edges, edges[1:]):
        m = (p >= lo) & (p < hi if hi < 1.0 else p <= hi)
        if m.any():
            ece += (m.sum() / n) * abs(float(p[m].mean()) - float(y[m].mean()))
    return float(ece)


def evaluate_rank_heads(races: list[dict], heads: list[list[float]], *, return_losses: bool = False):
    """Evaluate trifecta, exacta, and top-2/top-3 marginal calibration on held-out races."""
    tri_ll = []
    exa_ll = []
    t15_hit = []
    t15_mass = []
    t30_hit = []
    top3_probs = []
    top3_obs = []
    top2_probs = []
    top2_obs = []

    for r in races:
        order = r["order"]
        if len(order) < 3:
            continue
        i0, i1, i2 = order[0], order[1], order[2]
        n = len(r["win"])
        dist = race_rank_distribution(
            r["win_logits"], r["s2"], r["s3"], r["win"],
            r["gate_pct"], r["run_style"], heads, return_list=False,
        )
        p_exa = max(1e-12, float(dist["exacta"][i0, i1]))
        exa_ll.append(-np.log(p_exa))

        tri = dist["tri_tensor"]
        p_tri = max(1e-12, float(tri[i0, i1, i2]))
        tri_ll.append(-np.log(p_tri))

        flat = tri.ravel()
        obs_flat_idx = (i0 * n + i1) * n + i2
        k_top = min(30, len(flat))
        top_idx = np.argpartition(-flat, k_top - 1)[:k_top]
        top_idx = top_idx[np.argsort(-flat[top_idx])]
        top15 = top_idx[:15]
        t15_mass.append(float(flat[top15].sum()))
        t15_hit.append(1.0 if obs_flat_idx in top15 else 0.0)
        t30_hit.append(1.0 if obs_flat_idx in top_idx else 0.0)

        y2 = np.zeros(n)
        y3 = np.zeros(n)
        y2[[i0, i1]] = 1.0
        y3[[i0, i1, i2]] = 1.0
        top2_probs.append(dist["top2"])
        top2_obs.append(y2)
        top3_probs.append(dist["top3"])
        top3_obs.append(y3)

    p3 = np.concatenate(top3_probs)
    y3 = np.concatenate(top3_obs)
    p2 = np.concatenate(top2_probs)
    y2 = np.concatenate(top2_obs)

    stats = {
        "n_races": len(tri_ll),
        "exacta_ll": round(float(np.mean(exa_ll)), 5),
        "trifecta_ll": round(float(np.mean(tri_ll)), 5),
        "top15_mass": round(float(np.mean(t15_mass)), 5),
        "top15_hit": round(float(np.mean(t15_hit)), 5),
        "top30_hit": round(float(np.mean(t30_hit)), 5),
        "top2_brier": round(float(np.mean((p2 - y2) ** 2)), 5),
        "top3_brier": round(float(np.mean((p3 - y3) ** 2)), 5),
        "top2_ece": round(_ece(y2, p2), 5),
        "top3_ece": round(_ece(y3, p3), 5),
    }
    if return_losses:
        return stats, np.asarray(tri_ll, dtype=np.float64)
    return stats
