"""Correction of the BOATRATE v6 forecast: reference implementation of boatrace/refine.mjs.

The published model stays untouched. Its forecast is split into 1st place, 2nd given 1st and 3rd given both,
and every step is corrected with the daily form (boat_form.py) and with values of the race card.
Then every step is mixed with the long-run forecast of the race (boat_long.py), where there is one. That forecast is made
the evening before, so exhibit() ends with what the exhibition would have changed in it.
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


def beside(values, lanes, step):
    """The value of the boat `step` lanes further out, -9 where there is none."""
    lane = lanes + step
    found = np.take_along_axis(values, np.take_along_axis(np.argsort(lanes, 1), np.clip(lane, 0, 5), 1), 1)
    return np.where((lane >= 0) & (lane <= 5), found, -9.0)


def tree_inputs(logs, lanes, x, items, picks):
    """One row per frame as the next finisher after the frames in `picks`."""
    at = np.arange(len(lanes))
    power = .5 * x[:, :, AT["motor_exh"]] + .5 * x[:, :, AT["racer_exh"]] + .3 * x[:, :, AT["meet_exh"]]
    columns = [lanes, *np.moveaxis(x, 2, 0), beside(logs[0], lanes, -1), beside(logs[0], lanes, 1), beside(power, lanes, -1),
               beside(power, lanes, 1), logs[0], items[:, :, AT["win_rate"]], items[:, :, AT["class"]]]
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


def chain(step):
    """(n, 120) probabilities from step(picks), those of the next finisher by race and row of `picks`."""
    first, second = step(np.zeros((1, 0), int)), step(np.arange(6)[:, None])
    third = np.zeros((len(first), 6, 6, 6))
    third[:, PAIRS[:, 0], PAIRS[:, 1]] = step(PAIRS)
    return first[:, 0, I] * second[:, I, J] * third[:, I, J, K]


def refine(par, tickets, lanes, items):
    """(n, 120) forecasts of the model with par["heads"], the entry course by frame (0-5) and the item rows."""
    n = len(tickets)
    logs, x = split(tickets), centre(items, par["sd"])

    def step(picks):
        """Probabilities of the next finisher, by race and row of `picks`. All rows together: one pass over the trees."""
        again = lambda values: np.repeat(values, len(picks), 0)
        z = scores(par, [again(v) for v in logs], again(lanes), again(x), again(items), [np.tile(p, n) for p in picks.T])
        return softmax(z, axis=1).reshape(n, len(picks), 6)

    return chain(step)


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


def exhibition(usual, items):
    """What the exhibition times show, by frame in 0.1 s: ahead of the mean of the race, ahead of what is usual for this racer,
    motor, hull and frame, and ahead of the best other boat. Unknown times count as the mean, as do all of a race with fewer
    than four."""
    times = items[:, :, AT["exhibition"]]
    seen = np.isfinite(times)
    seen &= seen.sum(1, keepdims=True) >= 4

    def centred(values):
        mean = np.where(seen, values, 0.0).sum(1, keepdims=True) / np.maximum(1, seen.sum(1, keepdims=True))
        return np.where(seen, values - mean, 0.0)

    speed = np.clip(-10 * centred(np.where(seen, times, 0.0)), -2, 2)
    surprise = centred(speed - (sum(items[:, :, AT[name]] for name in ("racer_exh", "motor_exh", "hull_exh")) + np.asarray(usual)))
    ranked = np.sort(np.where(seen, speed, -9.0), 1)
    lead = np.where(seen & (speed >= ranked[:, -1:]), speed - ranked[:, -2:-1], speed - ranked[:, -1:])
    return speed, surprise, np.where(seen.any(1, keepdims=True), lead, 0.0)


def exhibition_inputs(logs, own, lanes, seen, items, picks):
    """Tree inputs of exhibit(): one row per frame as the next finisher after the frames in `picks`."""
    at, inner, win, (speed, surprise, lead) = np.arange(len(lanes)), np.argmin(lanes, 1), logs[0], seen
    of = lambda values, frame: np.repeat(values[at, frame][:, None], 6, 1)
    columns = [lanes, lanes - np.arange(6), win, speed, surprise, lead, beside(speed, lanes, -1), beside(speed, lanes, 1),
               beside(surprise, lanes, -1), beside(surprise, lanes, 1), of(speed, inner), of(surprise, inner), beside(win, lanes, -1),
               beside(win, lanes, 1), of(win, inner), *(items[:, :, AT[name]] for name in ("meet_exh", "racer_exh", "motor_exh"))]
    for k, pick in enumerate(picks):
        before = given(logs, picks[:k + 1])
        columns += [np.where(np.isfinite(before), before, -20.0), of(lanes, pick), lanes - of(lanes, pick), of(speed, pick),
                    of(surprise, pick), of(win, pick)]
    left = np.isfinite(given(logs, picks))
    after, card = (np.where(left, given(v, picks), 0.0) for v in own)
    columns.append(np.clip(after - card, -5, 5))  # how far the exhibition moved the own forecast
    return np.floor(np.stack(columns, 2) * GRID + .5)


def exhibit(par, tickets, own, lanes, items):
    """The mixed forecast (n, 120) with what the exhibition would have changed in its long-run part.

    own: the own forecasts in it after the exhibition and from the race card alone, both (n, 120).
    Few trees, learned from large models that know the exhibition times and are too big for a page (fit_boat_exhibit.py)."""
    n = len(tickets)
    logs, own, seen = split(tickets), [split(v) for v in own], exhibition(par["usual"], items)

    def step(picks):
        again = lambda values: np.repeat(values, len(picks), 0)
        now, ahead = [again(v) for v in logs], [np.tile(p, n) for p in picks.T]
        z = given(now, ahead).copy()
        left = np.isfinite(z)
        z[left] += tree_sum(par["trees"][len(ahead)], exhibition_inputs(
            now, [[again(v) for v in part] for part in own], again(lanes), [again(v) for v in seen], again(items), ahead)[left])
        return softmax(z, axis=1).reshape(n, len(picks), 6)

    return chain(step)


def forecast(model, params, races):
    """(n, 120) forecasts as in the browser, mixed like the model while exhibition times come in.

    races: (slots, contexts, form) or (slots, contexts, form, numbers of the long-run forecast or None).
    """
    longs = [race[3] if len(race) > 3 else None for race in races]
    races = [race[:3] for race in races]

    def with_long(mode, tickets, at):
        """Mixed with the long-run forecast, and which rows have one."""
        known = [k for k, i in enumerate(at) if longs[i] is not None]
        out = tickets.copy()
        if known:
            out[known] = mix(params["long"][mode], tickets[known], np.array([longs[at[k]] for k in known]))
        return out, known

    own = {**model, "rank_heads": {mode: params[mode]["heads"] for mode in ("pre", "live")}}
    before = np.array([race_prediction(own, [[*s[:3], None, *s[4:]] for s in slots], contexts) for slots, contexts, _ in races])
    items = np.array([np.concatenate([np.asarray(form, float), card_items(slots, contexts)], 1) for slots, contexts, form in races])
    card = refine(params["pre"], before, np.array([[s[1] - 1 for s in race[0]] for race in races]), items[:, :, :len(ITEMS["pre"])])
    out, _ = with_long("pre", card, range(len(races)))
    share = np.array([live_fraction(sum(s[3] is not None for s in race[0])) for race in races], float)[:, None]
    seen = np.flatnonzero(share)
    if len(seen):
        f, mixed = share[seen], np.array([race_prediction(own, *races[i][:2]) for i in seen])
        lanes = np.array([effective_live_courses(races[i][0]) for i in seen])
        alone = refine(params["live"], (mixed - (1 - f) * before[seen]) / f, lanes, items[seen])
        live, known = with_long("live", alone, seen)
        if known and "exhibit" in params["long"]:
            live[known] = exhibit(params["long"]["exhibit"], live[known], (alone[known], card[seen[known]]), lanes[known], items[seen[known]])
        out[seen] = (1 - f) * out[seen] + f * live
    return out
