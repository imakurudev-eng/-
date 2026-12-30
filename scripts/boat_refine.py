"""Correction of the BOATRATE v6 forecast: reference implementation of boatrace/refine.mjs.

The published model stays untouched. Its forecast is split into 1st place, 2nd given 1st and 3rd given both,
and every step is corrected with the daily form (boat_form.py) and with values of the race card.
Then every step is mixed with the long-run forecast of the race (boat_long.py), where there is one.
That forecast is made the night before. Once the exhibition times are known, small trees (fit_boat_live.py, published as
boatrace/data/long_live.json) correct it before it is mixed.
The other numbers come from fit_boat_refine.py and are published as boatrace/data/refine_params.json.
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
HABIT_UNIT = 1000  # of the usual exhibition of racer, motor and meet, published with the long-run forecast
TIMES = 4  # exhibition times that the correction of the long-run forecast needs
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


def usable_times(times):
    """The exhibition times by race and frame, nan where unknown, and the races with enough of them."""
    times = np.asarray(times, float)
    times = np.where((times > 5) & (times < 9), times, np.nan)
    return times, np.isfinite(times).sum(1) >= TIMES


def live_rows(frames, habits, times):
    """What the trees of long_live.json know about each boat, by race, frame and column, with the course and both speeds.

    habits: (n, 4, 6) the usual exhibition of racer, motor and meet in units of 1/HABIT_UNIT and the expected course (0-5).
    """
    habits = np.asarray(habits)
    lanes, (own, motor, meet) = habits[:, 3].astype(int), np.moveaxis(habits[:, :3] / HABIT_UNIT, 1, 0)
    seen, frame_at = np.isfinite(times), np.argsort(lanes, 1)
    mean = np.where(seen, times, 0.0).sum(1, keepdims=True) / seen.sum(1, keepdims=True)
    speed = (-10 * (times - mean)).clip(-2, 2) - np.asarray(frames)
    fresh = speed - own - motor

    def beside(step):
        lane = lanes + step
        found = np.take_along_axis(speed, np.take_along_axis(frame_at, np.clip(lane, 0, 5), 1), 1)
        return np.where((lane >= 0) & (lane <= 5), found, np.nan)

    filled = np.where(seen, times, 99.0)
    rank = np.where(seen, np.argsort(np.argsort(filled, 1, kind="stable"), 1, kind="stable"), np.nan)
    columns = [lanes, speed, speed - own, fresh, speed - own - meet, speed - beside(-1), speed - beside(1),
               speed - np.take_along_axis(speed, frame_at[:, :1], 1), rank, 10 * (times - filled.min(1, keepdims=True))]
    return np.stack(columns, 2), lanes, speed, fresh


def live_inputs(boats, logs, picks):
    """One row per frame as the next finisher after the frames in `picks`. boats: from live_rows()."""
    rows, lanes, speed, fresh = boats
    at = np.arange(len(lanes))
    columns = [*np.moveaxis(rows, 2, 0), logs[0]]
    for k, pick in enumerate(picks):
        of = lambda values: np.repeat(values[at, pick][:, None], 6, 1)
        columns += [given(logs, picks[:k + 1]), of(lanes), lanes - of(lanes), speed - of(speed), fresh - of(fresh)]
    columns = np.stack(columns, 2)
    return np.floor(np.where(np.isfinite(columns), columns, -9.0) * GRID + .5)


def with_exhibition(live, long, habits, times):
    """The numbers of the long-run forecast after the exhibition. Every race needs TIMES usable times."""
    n = len(long)
    logs, boats = split(np.exp(-np.asarray(long) / LONG_UNIT)), live_rows(live["frames"], habits, times)

    def step(picks):
        again = lambda values: np.repeat(values, len(picks), 0)
        rows, tiled = [again(v) for v in logs], [np.tile(p, n) for p in picks.T]
        z = given(rows, tiled).copy()
        left = np.isfinite(z)
        z[left] += tree_sum(live["trees"][len(tiled)], live_inputs([again(v) for v in boats], rows, tiled)[left])
        return softmax(z, axis=1).reshape(n, len(picks), 6)

    first, second = step(np.zeros((1, 0), int)), step(np.arange(6)[:, None])
    third = np.zeros((n, 6, 6, 6))
    third[:, PAIRS[:, 0], PAIRS[:, 1]] = step(PAIRS)
    return -LONG_UNIT * np.log((first[:, 0, I] * second[:, I, J] * third[:, I, J, K]).clip(1e-15))


def usable_live(params, live):
    """The published trees are the ones that the weights of the mix were made for."""
    return bool(live) and live["version"] == 1 and "seen" in params["long"] and params["long"].get("trees") == live["id"]


def forecast(model, params, races, live=None):
    """(n, 120) forecasts as in the browser, mixed like the model while exhibition times come in.

    races: (slots, contexts, form), then the numbers of the long-run forecast or None, then its "exh" or None.
    live: long_live.json, or None to leave the long-run forecast as it was the night before.
    """
    longs, habits = ([race[k] if len(race) > k else None for race in races] for k in (3, 4))
    races = [race[:3] for race in races]
    if not usable_live(params, live):
        habits = [None] * len(races)

    def with_long(mode, tickets, at):
        known = [k for k, i in enumerate(at) if longs[i] is not None]
        if not known:
            return tickets
        numbers, weights = np.array([longs[at[k]] for k in known], float), [mode] * len(known)
        if mode == "live":
            times, enough = usable_times([[np.nan if s[3] is None else s[3] for s in races[at[k]][0]] for k in known])
            new = [k for k in range(len(known)) if enough[k] and habits[at[known[k]]] is not None]
            if new:
                numbers[new] = with_exhibition(live, numbers[new], [habits[at[known[k]]] for k in new], times[new])
            weights = ["seen" if k in new else mode for k in range(len(known))]
        for name in set(weights):
            rows = [k for k, w in enumerate(weights) if w == name]
            to = [known[k] for k in rows]
            tickets[to] = mix(params["long"][name], tickets[to], numbers[rows])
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
        late = refine(params["live"], (mixed - (1 - f) * before[seen]) / f,
                      np.array([effective_live_courses(races[i][0]) for i in seen]), items[seen])
        late = with_long("live", late, seen)
        out[seen] = (1 - f) * out[seen] + f * late
    return out
