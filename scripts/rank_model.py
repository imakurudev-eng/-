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
    columns = [np.log(win), scores[:, :, 1], scores[:, :, 2], *[lanes == k for k in range(1, 6)]]
    eligible = np.ones_like(win, dtype=bool)
    for boat in previous:
        gap = lanes - np.broadcast_to(boat, (n,))[:, None]
        eligible &= gap != 0
        columns.extend([gap > 0, gap == 1, gap == -1, abs(gap) / 5])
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
            return loss + .001 * (w @ w), np.einsum('rc,rcf->f', residual, f) / len(f) + .002*w

        fit = minimize(objective, np.zeros(x.shape[-1]), jac=True, method="L-BFGS-B",
                       options={"ftol": 1e-11, "maxiter": 250})
        if not fit.success:
            raise RuntimeError(fit.message)
        logits = np.where(eligible[calibration], x[calibration] @ fit.x, -np.inf)
        actual = logits[np.arange(len(logits)), correct[calibration]]
        scale = minimize_scalar(lambda t: np.mean(logsumexp(t*logits, axis=1)-t*actual),
                                bounds=(.4, 2), method="bounded").x
        heads.append((scale*fit.x).round(8).tolist())
    return heads


def power_heads(win, place):
    order = np.argsort(place, axis=1)
    heads = []
    for stage in (1, 2):
        logw = np.log(win)
        rows = np.arange(len(win))
        logw[rows[:, None], order[:, :stage]] = -np.inf
        actual = logw[rows, order[:, stage]]
        beta = minimize_scalar(lambda b: np.mean(logsumexp(b*logw, axis=1)-b*actual),
                               bounds=(.2, 2), method="bounded").x
        heads.append([round(float(beta), 8)] + [0.]*(7+4*stage))
    return heads


def distribution(scores, win, heads):
    # Only the relative frame positions depend on the hypothetical finish.
    # Compute common boat scores once before enumerating the 30 ordered pairs.
    base = [np.log(win)*h[0] + scores[:, :, 1]*h[1] + scores[:, :, 2]*h[2]
            + np.r_[0, h[3:8]] for h in heads]

    def conditional(stage, previous):
        score = base[stage].copy()
        for k, boat in enumerate(previous):
            gap = np.arange(6) - boat
            contrasts = np.stack([gap > 0, gap == 1, gap == -1, abs(gap)/5], axis=1)
            score += contrasts @ heads[stage][8+4*k:12+4*k]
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


def marginal(tickets):
    return np.stack([tickets @ included for included in MEMBERS], axis=2)


def rank_scores(tickets, place):
    order = np.argsort(place, axis=1)[:, :3]
    observed = (ORDERS[None, :, :] == order[:, None, :]).all(axis=2)
    if not np.all(observed.sum(axis=1) == 1):
        raise ValueError("Expected exactly one first, second and third")
    logloss = -np.log(tickets[observed])
    top = np.argsort(-tickets, axis=1, kind="stable")[:, :15]
    mass = np.take_along_axis(tickets, top, axis=1).sum(axis=1)
    hit = np.take_along_axis(observed, top, axis=1).any(axis=1)
    def reliability(predicted, actual, edges):
        bins = []
        for lo, hi in zip(edges, edges[1:]):
            selected = (predicted >= lo) & (predicted < hi)
            if selected.any():
                bins.append([lo, min(1, hi), int(selected.sum()), round(predicted[selected].mean(), 6),
                             round(actual[selected].mean(), 6)])
        return bins

    return {"log_loss": round(logloss.mean(), 6), "top15_mass": round(mass.mean(), 6),
            "top15_hit": round(hit.mean(), 6),
            "bins": reliability(mass, hit, [0, .45, .55, .65, .75, 1.01]),
            "ticket_bins": reliability(tickets, observed, [0, .005, .01, .02, .05, .10, 1.01])}, logloss


def calibrate_concentration(scores, win, place, heads):
    # Choose a single sharpness on calibration dates only. Evaluate ticket mass and
    # hit frequency together; the conditional softmax keeps each winner's mass fixed.
    best = None
    for scale in np.linspace(.85, 1.25, 17):
        candidate = [(np.asarray(h)*scale).round(8).tolist() for h in heads]
        stats, _ = rank_scores(distribution(scores, win, candidate), place)
        objective = stats["log_loss"] + 8*(stats["top15_mass"]-stats["top15_hit"])**2
        if best is None or objective < best[0]:
            best = objective, candidate
    return best[1]


def loss_interval(delta, dates):
    days, group = np.unique(dates, return_inverse=True)
    rng = np.random.default_rng(1201)
    weights = rng.multinomial(len(days), np.full(len(days), 1/len(days)), size=5000)
    means = (weights @ np.bincount(group, weights=delta)) / (weights @ np.bincount(group))
    return np.quantile(means, [.025, .975]).round(6).tolist()
