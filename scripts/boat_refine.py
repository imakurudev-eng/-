"""Correction of the BOATRATE v6 forecast: reference implementation of boatrace/refine.mjs.

The published model stays untouched. Its forecast is split into 1st place, 2nd given 1st and 3rd given both,
and every step is corrected with the daily form (boat_form.py) and with values of the race card.
Then every step is mixed with the long-run forecast of the race (boat_long.py), where there is one.
The numbers come from fit_boat_refine.py and are published as boatrace/data/refine_params.json.
"""
import numpy as np
from scipy.special import softmax

from boat_form import ITEMS as FORM
from rank_model import ORDERS
from train_models import effective_live_courses, live_fraction, parse_series, race_prediction

CARD = ("weight", "win_rate", "momentum", "class", "age", "avg_st", "top3", "motor2", "motor3", "series",
        "local_win", "recent_st", "hull2")
LIVE = ("exhibition", "exhibition_st", "tilt")
ITEMS = {"pre": FORM + CARD, "live": FORM + CARD + LIVE}
GRID = 1024  # tree inputs are whole numbers in units of 1/GRID, so that Python and the browser take the same branches
LEAF = 1000  # so are the leaves, in units of 1/LEAF
LONG_UNIT = 100  # -log(probability) of the long-run forecast is published in units of 1/LONG_UNIT
AT = {name: i for i, name in enumerate(ITEMS["live"])}
I, J, K = ORDERS.T
PAIRS = np.array([(i, j) for i in range(6) for j in range(6) if i != j])


def known(value, low, high):
    return float(value) if value is not None and low <= value <= high else np.nan


def card_items(slots, contexts):
    """Values already on the race card, one row per frame. nan = unknown."""
    rows = []
    for slot, context in zip(slots, contexts):
        ext = (slot[10] if len(slot) > 10 else None) or [None] * 10
        seen = (slot[11] if len(slot) > 11 else None) or [None] * 6
        fan = context[0][1]
        win = slot[5] if len(slot) > 5 and slot[5] is not None and slot[5] > 0 else fan
        start = known(seen[1], -9, 9)
        rows.append([
            known(ext[7], 40, 70), win, win - fan, -.33 if ext[9] is None else ext[9], known(ext[8], 15, 80),
            known(ext[2], .05, .4), known(ext[3], .01, 100), known(slot[2], .01, 100), known(ext[5], .01, 100),
            parse_series(slot[9] if len(slot) > 9 else ""), known(slot[7] if len(slot) > 7 else None, .01, 12),
            context[9][3], known(slot[4], .01, 100),
            known(slot[3], 5, 9), start if np.isnan(start) else min(.4, max(-.1, start)), known(seen[2], -9, 9),
        ])
    return np.array(rows, dtype=float)


def centre(items, sd):
    """Distance from the mean of the race in units of the usual spread. Unknown values count as the mean."""
    seen = np.isfinite(items)
    filled = np.where(seen, items, 0.0)
    mean = filled.sum(1, keepdims=True) / np.maximum(1, seen.sum(1, keepdims=True))
    return np.where(seen, (filled - mean) / np.asarray(sd), 0.0)


def split(tickets):
    """Logs of P(1st), P(2nd | 1st) and P(3rd | 1st, 2nd) by frame. Impossible places are -inf."""
    cube = np.zeros((len(tickets), 6, 6, 6))
    cube[:, I, J, K] = tickets
    pair = cube.sum(3)
    win = pair.sum(2)
    with np.errstate(divide="ignore", invalid="ignore"):
        logs = np.log(win), np.log(pair / win[:, :, None]), np.log(cube / pair[:, :, :, None])
    return [np.where(np.isnan(x), -np.inf, x) for x in logs]


def given(logs, picks):
    at = np.arange(len(logs[0]))
    return logs[0] if not picks else logs[len(picks)][(at, *picks)]


def tree_inputs(logs, lanes, x, items, picks):
    """One row per frame as the next finisher after the frames in `picks`."""
    at = np.arange(len(lanes))
    power = .5 * x[:, :, AT["motor_exh"]] + .5 * x[:, :, AT["racer_exh"]] + .3 * x[:, :, AT["meet_exh"]]
    frame_at = np.argsort(lanes, 1)

    def beside(values, step):
        lane = lanes + step
        found = np.take_along_axis(values, np.take_along_axis(frame_at, np.clip(lane, 0, 5), 1), 1)
        return np.where((lane >= 0) & (lane <= 5), found, -9.0)

    columns = [lanes, *np.moveaxis(x, 2, 0), beside(logs[0], -1), beside(logs[0], 1), beside(power, -1), beside(power, 1),
               logs[0], items[:, :, AT["win_rate"]], items[:, :, AT["class"]]]
    for k, pick in enumerate(picks):
        lane = np.repeat(lanes[at, pick][:, None], 6, 1)
        columns += [given(logs, picks[:k + 1]), lane, lanes - lane, np.repeat(logs[0][at, pick][:, None], 6, 1),
                    np.repeat(power[at, pick][:, None], 6, 1)]
    return np.floor(np.stack(columns, 2) * GRID + .5)


def tree_sum(trees, rows):
    """Sum of the leaves that the rows reach. A tree is [input, threshold, tree if <=, tree if >], a leaf a number."""
    def leaf(node):
        if not isinstance(node, list):
            return node
        column, threshold, low, high = node
        return np.where(rows[:, column] <= threshold, leaf(low), leaf(high))

    return sum(leaf(tree) for tree in trees) / LEAF


def linear(par, logs, lanes, x, picks):
    base = given(logs, picks)
    if picks:
        return base + x @ np.asarray(par["second" if len(picks) == 1 else "third"])
    w = np.asarray(par["win"])[lanes]
    return base + w[:, :, 0] + w[:, :, 1] * base + (w[:, :, 2:] * x).sum(2)


def scores(par, logs, lanes, x, items, picks):
    z = linear(par, logs, lanes, x, picks)
    left = np.isfinite(z)
    z[left] += tree_sum(par["trees"][len(picks)], tree_inputs(logs, lanes, x, items, picks)[left])
    return z


def refine(par, tickets, lanes, items):
    """(n, 120) forecasts of the model with par["heads"], the entry course by frame (0-5) and the item rows."""
    n = len(tickets)
    logs, x = split(tickets), centre(items, par["sd"])

    def step(picks):
        """Probabilities of the next finisher, by race and row of `picks`. All rows together: one pass over the trees."""
        again = lambda values: np.repeat(values, len(picks), 0)
        z = scores(par, [again(v) for v in logs], again(lanes), again(x), again(items), [np.tile(p, n) for p in picks.T])
        return softmax(z, axis=1).reshape(n, len(picks), 6)

    first, second = step(np.zeros((1, 0), int)), step(np.arange(6)[:, None])
    third = np.zeros((n, 6, 6, 6))
    third[:, PAIRS[:, 0], PAIRS[:, 1]] = step(PAIRS)
    return first[:, 0, I] * second[:, I, J] * third[:, I, J, K]


def mix(weights, tickets, long):
    """Weighted logs of the corrected forecast and of the long-run forecast (published numbers), place by place."""
    steps = []
    for (own, other), a, b in zip(np.reshape(weights, (3, 2)), split(tickets), split(np.exp(-np.asarray(long) / LONG_UNIT))):
        left = np.isfinite(a)
        z = np.full(a.shape, -np.inf)
        z[left] = own * a[left] + other * b[left]
        possible = left.any(-1)
        p = np.zeros(a.shape)
        p[possible] = softmax(z[possible], axis=-1)
        steps.append(p)
    first, second, third = steps
    return first[:, I] * second[:, I, J] * third[:, I, J, K]


def forecast(model, params, races):
    """(n, 120) forecasts as in the browser, mixed like the model while exhibition times come in.

    races: (slots, contexts, form) or (slots, contexts, form, numbers of the long-run forecast or None).
    """
    longs = [race[3] if len(race) > 3 else None for race in races]
    races = [race[:3] for race in races]

    def with_long(mode, tickets, at):
        known = [k for k, i in enumerate(at) if longs[i] is not None]
        if known:
            tickets[known] = mix(params["long"][mode], tickets[known], np.array([longs[at[k]] for k in known]))
        return tickets

    own = {**model, "rank_heads": {mode: params[mode]["heads"] for mode in ("pre", "live")}}
    before = np.array([race_prediction(own, [[*s[:3], None, *s[4:]] for s in slots], contexts) for slots, contexts, _ in races])
    items = np.array([np.concatenate([np.asarray(form, float), card_items(slots, contexts)], 1) for slots, contexts, form in races])
    out = refine(params["pre"], before, np.array([[s[1] - 1 for s in race[0]] for race in races]), items[:, :, :len(ITEMS["pre"])])
    out = with_long("pre", out, range(len(races)))
    share = np.array([live_fraction(sum(s[3] is not None for s in race[0])) for race in races], float)[:, None]
    seen = np.flatnonzero(share)
    if len(seen):
        f, mixed = share[seen], np.array([race_prediction(own, *races[i][:2]) for i in seen])
        live = refine(params["live"], (mixed - (1 - f) * before[seen]) / f,
                      np.array([effective_live_courses(races[i][0]) for i in seen]), items[seen])
        live = with_long("live", live, seen)
        out[seen] = (1 - f) * out[seen] + f * live
    return out
