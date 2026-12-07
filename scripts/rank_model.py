"""Sequential top-three probabilities for a six-boat field. Slots stay in frame order."""
from itertools import permutations

import numpy as np
from scipy.optimize import minimize, minimize_scalar
from scipy.special import logsumexp, softmax

ORDERS = np.array(list(permutations(range(6), 3)))
MEMBERS = np.array([[(order[:k] == lane).any() for lane in range(6)]
                    for k in (1, 2, 3) for order in ORDERS]).reshape(3, 120, 6)


def design(scores, win, previous):
    n = len(win)
    lanes = np.broadcast_to(np.arange(6), (n, 6))
    columns = [np.log(np.clip(win, 1e-7, 1.0)), scores[:, :, 1], scores[:, :, 2], *[lanes == k for k in range(1, 6)]]
    eligible = np.ones_like(win, dtype=bool)
    for boat in previous:
        gap = lanes - np.broadcast_to(boat, (n,))[:, None]
        eligible &= gap != 0
        columns.extend([gap > 0, gap == 1, gap == -1, abs(gap) / 5])
    return np.stack(columns, axis=-1), eligible


def design_v4(scores, win_logits, win, previous, courses=None):
    """Winner-lane & makuri-carryover interaction design for 2nd/3rd place conditional softmax."""
    n = len(win)
    lanes = np.broadcast_to(np.arange(6), (n, 6)) if courses is None else courses
    rows = np.arange(n)
    w0_idx = previous[0]
    w0_lane = lanes[rows, w0_idx][:, None]
    w0_is_1 = (w0_lane == 0).astype(np.float64)
    w0_is_2 = (w0_lane == 1).astype(np.float64)
    w0_out = (w0_lane >= 2).astype(np.float64)

    s2_minus_s1 = scores[:, :, 1] - win_logits
    s3_minus_s2 = scores[:, :, 2] - scores[:, :, 1]

    columns = [
        np.log(np.clip(win, 1e-7, 1.0)),
        win_logits,
        scores[:, :, 1],
        scores[:, :, 2],
        s2_minus_s1,
        s3_minus_s2,
        *[lanes == k for k in range(1, 6)],
        w0_is_1 * (lanes == 1),
        w0_is_1 * (lanes == 2),
        w0_is_1 * (lanes >= 3),
        w0_is_2 * (lanes == 0),
        w0_out * (lanes == 0),
    ]
    eligible = np.ones_like(win, dtype=bool)
    for k, boat_idx in enumerate(previous):
        boat_lane = lanes[rows, boat_idx][:, None]
        gap = lanes - boat_lane
        eligible &= np.arange(6)[None, :] != boat_idx[:, None]
        columns.extend([
            gap > 0,
            gap == 1,
            gap == -1,
            np.abs(gap) / 5.0,
            (w0_out * (gap == 1)) if k == 0 else (w0_out * (gap > 0)),
            (w0_out * (gap > 0)) if k == 0 else ((lanes - w0_lane) == 1),
        ])
    return np.stack(columns, axis=-1), eligible


def fit_heads(scores, win, place, calibration):
    order = np.argsort(place, axis=1)[:, :3]
    heads = []
    for stage in (1, 2):
        x, eligible = design(scores, win, order[:, :stage].T)
        correct = order[:, stage]
        f, allowed, chosen = x[~calibration], eligible[~calibration], correct[~calibration]
        rows = np.arange(len(f))

        def objective(w):
            logits = np.where(allowed, f @ w, -np.inf)
            residual = softmax(logits, axis=1)
            residual[rows, chosen] -= 1
            loss = np.mean(logsumexp(logits, axis=1) - logits[rows, chosen])
            return loss + .001 * (w @ w), np.einsum("rc,rcf->f", residual, f) / len(f) + .002 * w

        fit = minimize(objective, np.zeros(x.shape[-1]), jac=True, method="L-BFGS-B",
                       options={"ftol": 1e-11, "maxiter": 250})
        if not fit.success:
            raise RuntimeError(fit.message)
        logits = np.where(eligible[calibration], x[calibration] @ fit.x, -np.inf)
        actual = logits[np.arange(len(logits)), correct[calibration]]
        scale = minimize_scalar(lambda t: np.mean(logsumexp(t * logits, axis=1) - t * actual),
                                bounds=(.4, 2), method="bounded").x
        heads.append((scale * fit.x).round(8).tolist())
    return heads


def fit_heads_v4(scores, win_logits, win, place, calibration):
    order = np.argsort(place, axis=1)[:, :3]
    heads = []
    for stage in (1, 2):
        x, eligible = design_v4(scores, win_logits, win, order[:, :stage].T)
        correct = order[:, stage]
        f, allowed, chosen = x[~calibration], eligible[~calibration], correct[~calibration]
        rows = np.arange(len(f))

        def objective(w):
            logits = np.where(allowed, f @ w, -np.inf)
            residual = softmax(logits, axis=1)
            residual[rows, chosen] -= 1.0
            loss = np.mean(logsumexp(logits, axis=1) - logits[rows, chosen])
            return loss + .001 * (w @ w), np.einsum("rc,rcf->f", residual, f) / len(f) + .002 * w

        fit = minimize(objective, np.zeros(x.shape[-1]), jac=True, method="L-BFGS-B",
                       options={"ftol": 1e-11, "maxiter": 300})
        if not fit.success:
            raise RuntimeError(fit.message)
        logits = np.where(eligible[calibration], x[calibration] @ fit.x, -np.inf)
        actual = logits[np.arange(len(logits)), correct[calibration]]
        scale = minimize_scalar(lambda t: np.mean(logsumexp(t * logits, axis=1) - t * actual),
                                bounds=(.4, 2), method="bounded").x
        heads.append((scale * fit.x).round(8).tolist())
    return heads


def power_heads(win, place):
    order = np.argsort(place, axis=1)
    heads = []
    for stage in (1, 2):
        logw = np.log(np.clip(win, 1e-7, 1.0))
        rows = np.arange(len(win))
        logw[rows[:, None], order[:, :stage]] = -np.inf
        actual = logw[rows, order[:, stage]]
        beta = minimize_scalar(lambda b: np.mean(logsumexp(b * logw, axis=1) - b * actual),
                               bounds=(.2, 2), method="bounded").x
        heads.append([round(float(beta), 8)] + [0.] * (7 + 4 * stage))
    return heads


def power_heads_v4(win, place):
    order = np.argsort(place, axis=1)
    heads = []
    for stage in (1, 2):
        logw = np.log(np.clip(win, 1e-7, 1.0))
        rows = np.arange(len(win))
        logw[rows[:, None], order[:, :stage]] = -np.inf
        actual = logw[rows, order[:, stage]]
        beta = minimize_scalar(lambda b: np.mean(logsumexp(b * logw, axis=1) - b * actual),
                               bounds=(.2, 2), method="bounded").x
        heads.append([round(float(beta), 8)] + [0.] * (15 + 6 * stage))
    return heads


def distribution(scores, win, heads):
    logw = np.log(np.clip(win, 1e-7, 1.0))
    base = [logw * h[0] + scores[:, :, 1] * h[1] + scores[:, :, 2] * h[2]
            + np.r_[0, h[3:8]] for h in heads]

    def conditional(stage, previous):
        score = base[stage].copy()
        for k, boat in enumerate(previous):
            gap = np.arange(6) - boat
            contrasts = np.stack([gap > 0, gap == 1, gap == -1, abs(gap) / 5], axis=1)
            score += contrasts @ heads[stage][8 + 4 * k:12 + 4 * k]
        score[:, previous] = -np.inf
        return softmax(score, axis=1)

    tickets = np.empty((len(win), len(ORDERS)))
    for i in range(6):
        second = conditional(0, [i])
        for j in range(6):
            if i == j:
                continue
            idx = (ORDERS[:, 0] == i) & (ORDERS[:, 1] == j)
            third = conditional(1, [i, j])
            tickets[:, idx] = win[:, i, None] * second[:, j, None] * third[:, ORDERS[idx, 2]]
    return tickets


def distribution_v4(scores, win_logits, win, heads, courses=None):
    n = len(win)
    lanes = np.broadcast_to(np.arange(6), (n, 6)) if courses is None else np.asarray(courses, dtype=np.int64)
    logw = np.log(np.clip(win, 1e-7, 1.0))
    s2_m1 = scores[:, :, 1] - win_logits
    s3_m2 = scores[:, :, 2] - scores[:, :, 1]

    base = []
    for h in heads:
        lane_bias = np.r_[0.0, h[6:11]][lanes]
        b = (logw * h[0] + win_logits * h[1] + scores[:, :, 1] * h[2] + scores[:, :, 2] * h[3]
             + s2_m1 * h[4] + s3_m2 * h[5] + lane_bias)
        base.append(b)

    def conditional(stage, previous):
        h = heads[stage]
        w0_lane = lanes[:, previous[0]][:, None]
        w0_is_1 = (w0_lane == 0).astype(np.float64)
        w0_is_2 = (w0_lane == 1).astype(np.float64)
        w0_out = (w0_lane >= 2).astype(np.float64)

        score = base[stage].copy()
        score += (w0_is_1 * (lanes == 1)) * h[11]
        score += (w0_is_1 * (lanes == 2)) * h[12]
        score += (w0_is_1 * (lanes >= 3)) * h[13]
        score += (w0_is_2 * (lanes == 0)) * h[14]
        score += (w0_out * (lanes == 0)) * h[15]

        for k, boat_idx in enumerate(previous):
            boat_lane = lanes[:, boat_idx][:, None]
            gap = lanes - boat_lane
            off = 16 + 6 * k
            score += (gap > 0) * h[off]
            score += (gap == 1) * h[off + 1]
            score += (gap == -1) * h[off + 2]
            score += (np.abs(gap) / 5.0) * h[off + 3]
            if k == 0:
                score += (w0_out * (gap == 1)) * h[off + 4]
                score += (w0_out * (gap > 0)) * h[off + 5]
            else:
                score += (w0_out * (gap > 0)) * h[off + 4]
                score += ((lanes - w0_lane) == 1) * h[off + 5]
        score[:, previous] = -np.inf
        return softmax(score, axis=1)

    tickets = np.empty((n, len(ORDERS)))
    for i in range(6):
        second = conditional(0, [i])
        for j in range(6):
            if i == j:
                continue
            idx = (ORDERS[:, 0] == i) & (ORDERS[:, 1] == j)
            third = conditional(1, [i, j])
            tickets[:, idx] = win[:, i, None] * second[:, j, None] * third[:, ORDERS[idx, 2]]
    return tickets


def marginal(tickets):
    return np.stack([tickets @ included for included in MEMBERS], axis=2)


def rank_scores(tickets, place, *, include_bins=True):
    order = np.argsort(place, axis=1)[:, :3]
    observed = (ORDERS[None, :, :] == order[:, None, :]).all(axis=2)
    if not np.all(observed.sum(axis=1) == 1):
        raise ValueError("Expected exactly one first, second and third")
    logloss = -np.log(np.clip(tickets[observed], 1e-12, 1.0))
    top = np.argsort(-tickets, axis=1, kind="stable")[:, :15]
    mass = np.take_along_axis(tickets, top, axis=1).sum(axis=1)
    hit = np.take_along_axis(observed, top, axis=1).any(axis=1)

    def reliability(predicted, actual, edges):
        bins = []
        for lo, hi in zip(edges, edges[1:]):
            selected = (predicted >= lo) & (predicted < hi)
            if selected.any():
                bins.append([lo, min(1, hi), int(selected.sum()), round(float(predicted[selected].mean()), 6),
                             round(float(actual[selected].mean()), 6)])
        return bins

    stats = {"log_loss": round(float(logloss.mean()), 6), "top15_mass": round(float(mass.mean()), 6),
             "top15_hit": round(float(hit.mean()), 6)}
    if include_bins:
        stats["bins"] = reliability(mass, hit, [0, .45, .55, .65, .75, 1.01])
        stats["ticket_bins"] = reliability(tickets, observed, [0, .005, .01, .02, .05, .10, 1.01])
    return stats, logloss


def calibrate_concentration(scores, win, place, heads):
    best = None
    for scale in np.linspace(.85, 1.25, 17):
        candidate = [(np.asarray(h) * scale).round(8).tolist() for h in heads]
        stats, _ = rank_scores(distribution(scores, win, candidate), place)
        objective = stats["log_loss"] + 8 * (stats["top15_mass"] - stats["top15_hit"]) ** 2
        if best is None or objective < best[0]:
            best = objective, candidate
    return best[1]


def calibrate_concentration_v4(scores, win_logits, win, place, heads):
    best = None
    grid = (0.90, 0.95, 1.00, 1.05, 1.10)
    h0, h1 = np.asarray(heads[0]), np.asarray(heads[1])
    for s2 in grid:
        c0 = (h0 * s2).round(8).tolist()
        for s3 in grid:
            candidate = [c0, (h1 * s3).round(8).tolist()]
            stats, _ = rank_scores(distribution_v4(scores, win_logits, win, candidate), place)
            objective = stats["log_loss"] + 8 * (stats["top15_mass"] - stats["top15_hit"]) ** 2
            if best is None or objective < best[0]:
                best = objective, candidate
    return best[1]


def design_v5(scores, win_logits, win, previous, courses=None):
    """BOATRATE v6 Full 6x6 Suji (winner-course x follower-course) + winner-dominance rank design."""
    n = len(win)
    lanes = np.broadcast_to(np.arange(6), (n, 6)) if courses is None else np.asarray(courses, dtype=np.int64)
    rows = np.arange(n)
    w0_idx = previous[0]
    w0_lane = lanes[rows, w0_idx][:, None]
    w0_p = win[rows, w0_idx][:, None]
    w0_out = (w0_lane >= 2).astype(np.float64)

    logw = np.log(np.clip(win, 1e-7, 1.0))
    s2_m1 = scores[:, :, 1] - win_logits
    s3_m2 = scores[:, :, 2] - scores[:, :, 1]

    columns = [
        logw,
        win_logits,
        scores[:, :, 1],
        scores[:, :, 2],
        s2_m1,
        s3_m2,
        *[lanes == k for k in range(1, 6)],
        # Full 6x6 Suji (winner course x remaining course transition priors)
        (w0_lane == 0) * (lanes == 1),
        (w0_lane == 0) * (lanes == 2),
        (w0_lane == 0) * (lanes == 3),
        (w0_lane == 0) * (lanes == 4),
        (w0_lane == 1) * (lanes == 0),
        (w0_lane == 1) * (lanes == 2),
        (w0_lane == 1) * (lanes == 3),
        (w0_lane == 2) * (lanes == 0),
        (w0_lane == 2) * (lanes == 1),
        (w0_lane == 2) * (lanes == 3),
        (w0_lane == 3) * (lanes == 0),
        (w0_lane == 3) * (lanes == 1),
        (w0_lane == 3) * (lanes == 4),
        (w0_lane >= 4) * (lanes == 0),
        (w0_lane >= 4) * (lanes == 1),
        # Winner-dominance conditioning
        w0_p * logw,
        w0_p * (lanes == 0),
    ]
    eligible = np.ones_like(win, dtype=bool)
    for k, boat_idx in enumerate(previous):
        boat_lane = lanes[rows, boat_idx][:, None]
        gap = lanes - boat_lane
        eligible &= np.arange(6)[None, :] != boat_idx[:, None]
        columns.extend([
            gap > 0,
            gap == 1,
            gap == -1,
            np.abs(gap) / 5.0,
            (w0_out * (gap == 1)) if k == 0 else (w0_out * (gap > 0)),
            (w0_out * (gap > 0)) if k == 0 else ((lanes - w0_lane) == 1),
        ])
    return np.stack(columns, axis=-1), eligible


def fit_heads_v5(scores, win_logits, win, place, calibration, courses=None):
    order = np.argsort(place, axis=1)[:, :3]
    heads = []
    for stage in (1, 2):
        x, eligible = design_v5(scores, win_logits, win, order[:, :stage].T, courses=courses)
        correct = order[:, stage]
        f, allowed, chosen = x[~calibration], eligible[~calibration], correct[~calibration]
        rows = np.arange(len(f))

        def objective(w):
            logits = np.where(allowed, f @ w, -np.inf)
            residual = softmax(logits, axis=1)
            residual[rows, chosen] -= 1.0
            loss = np.mean(logsumexp(logits, axis=1) - logits[rows, chosen])
            return loss + .001 * (w @ w), np.einsum("rc,rcf->f", residual, f) / len(f) + .002 * w

        fit = minimize(objective, np.zeros(x.shape[-1]), jac=True, method="L-BFGS-B",
                       options={"ftol": 1e-11, "maxiter": 350})
        if not fit.success:
            raise RuntimeError(fit.message)
        logits = np.where(eligible[calibration], x[calibration] @ fit.x, -np.inf)
        actual = logits[np.arange(len(logits)), correct[calibration]]
        scale = minimize_scalar(lambda t: np.mean(logsumexp(t * logits, axis=1) - t * actual),
                                bounds=(.4, 2), method="bounded").x
        heads.append((scale * fit.x).round(8).tolist())
    return heads


def power_heads_v5(win, place):
    order = np.argsort(place, axis=1)
    heads = []
    for stage in (1, 2):
        logw = np.log(np.clip(win, 1e-7, 1.0))
        rows = np.arange(len(win))
        logw[rows[:, None], order[:, :stage]] = -np.inf
        actual = logw[rows, order[:, stage]]
        beta = minimize_scalar(lambda b: np.mean(logsumexp(b * logw, axis=1) - b * actual),
                               bounds=(.2, 2), method="bounded").x
        heads.append([round(float(beta), 8)] + [0.] * (27 + 6 * stage))
    return heads


def _rank_stages_v5(scores, win_logits, win, heads, courses):
    n = len(win)
    lanes = np.broadcast_to(np.arange(6), (n, 6)) if courses is None else np.asarray(courses, dtype=np.int64)
    logw = np.log(np.clip(win, 1e-7, 1.0))
    s2_m1 = scores[:, :, 1] - win_logits
    s3_m2 = scores[:, :, 2] - scores[:, :, 1]

    base = []
    for h in heads:
        lane_bias = np.r_[0.0, h[6:11]][lanes]
        b = (logw * h[0] + win_logits * h[1] + scores[:, :, 1] * h[2] + scores[:, :, 2] * h[3]
             + s2_m1 * h[4] + s3_m2 * h[5] + lane_bias)
        base.append(b)

    def conditional(stage, previous):
        h = heads[stage]
        w0_lane = lanes[:, previous[0]][:, None]
        w0_p = win[:, previous[0]][:, None]
        w0_out = (w0_lane >= 2).astype(np.float64)

        score = base[stage].copy()
        score += ((w0_lane == 0) * (lanes == 1)) * h[11]
        score += ((w0_lane == 0) * (lanes == 2)) * h[12]
        score += ((w0_lane == 0) * (lanes == 3)) * h[13]
        score += ((w0_lane == 0) * (lanes == 4)) * h[14]
        score += ((w0_lane == 1) * (lanes == 0)) * h[15]
        score += ((w0_lane == 1) * (lanes == 2)) * h[16]
        score += ((w0_lane == 1) * (lanes == 3)) * h[17]
        score += ((w0_lane == 2) * (lanes == 0)) * h[18]
        score += ((w0_lane == 2) * (lanes == 1)) * h[19]
        score += ((w0_lane == 2) * (lanes == 3)) * h[20]
        score += ((w0_lane == 3) * (lanes == 0)) * h[21]
        score += ((w0_lane == 3) * (lanes == 1)) * h[22]
        score += ((w0_lane == 3) * (lanes == 4)) * h[23]
        score += ((w0_lane >= 4) * (lanes == 0)) * h[24]
        score += ((w0_lane >= 4) * (lanes == 1)) * h[25]
        score += (w0_p * logw) * h[26]
        score += (w0_p * (lanes == 0)) * h[27]

        for k, boat_idx in enumerate(previous):
            boat_lane = lanes[:, boat_idx][:, None]
            gap = lanes - boat_lane
            off = 28 + 6 * k
            score += (gap > 0) * h[off]
            score += (gap == 1) * h[off + 1]
            score += (gap == -1) * h[off + 2]
            score += (np.abs(gap) / 5.0) * h[off + 3]
            if k == 0:
                score += (w0_out * (gap == 1)) * h[off + 4]
                score += (w0_out * (gap > 0)) * h[off + 5]
            else:
                score += (w0_out * (gap > 0)) * h[off + 4]
                score += ((lanes - w0_lane) == 1) * h[off + 5]
        score[:, previous] = -np.inf
        return softmax(score, axis=1)

    pairs = np.empty((n, 30, 1))
    thirds = np.empty((n, 30, 4))
    pair_index = 0
    for i in range(6):
        second = conditional(0, [i])
        for j in range(6):
            if i == j:
                continue
            third = conditional(1, [i, j])
            remaining = [k for k in range(6) if k != i and k != j]
            pairs[:, pair_index, 0] = win[:, i] * second[:, j]
            thirds[:, pair_index, :] = third[:, remaining]
            pair_index += 1
    return pairs, thirds


def distribution_v5(scores, win_logits, win, heads, courses=None):
    pairs, thirds = _rank_stages_v5(scores, win_logits, win, heads, courses)
    return (pairs * thirds).reshape(len(win), 120)


def calibrate_concentration_v5(scores, win_logits, win, place, heads, courses=None):
    best = None
    grid = (0.90, 0.95, 1.00, 1.05, 1.10)
    h0, h1 = np.asarray(heads[0]), np.asarray(heads[1])
    stages = {}
    for scale in grid:
        candidate = [(h0 * scale).round(8).tolist(), (h1 * scale).round(8).tolist()]
        stages[scale] = _rank_stages_v5(scores, win_logits, win, candidate, courses)
    for s2 in grid:
        for s3 in grid:
            candidate = [(h0 * s2).round(8).tolist(), (h1 * s3).round(8).tolist()]
            tickets = (stages[s2][0] * stages[s3][1]).reshape(len(win), 120)
            stats, _ = rank_scores(tickets, place, include_bins=False)
            objective = stats["log_loss"] + 8 * (stats["top15_mass"] - stats["top15_hit"]) ** 2
            if best is None or objective < best[0]:
                best = objective, candidate
    return best[1]


def loss_interval(delta, dates):
    days, group = np.unique(dates, return_inverse=True)
    rng = np.random.default_rng(1201)
    weights = rng.multinomial(len(days), np.full(len(days), 1 / len(days)), size=5000)
    means = (weights @ np.bincount(group, weights=delta)) / (weights @ np.bincount(group))
    return np.quantile(means, [.025, .975]).round(6).tolist()
