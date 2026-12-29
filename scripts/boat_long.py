"""Long-run forecast of BOATRATE: a second forecast of the day's races, learned from years of official results.

fit_boat_long.py fits it on the official archive. Here the same inputs are computed from the rolling two-year history,
so one implementation serves both. Every input uses earlier days only. The site mixes the forecast with the corrected
v6 forecast (boat_refine.py, refine.mjs). It is written once a day as boatrace/data/long_forecast.json.
"""
import argparse
import gzip
import json
import re
import sqlite3
import unicodedata
from datetime import date
from pathlib import Path

import lightgbm as lgb
import numpy as np
from scipy.signal import lfilter
from scipy.special import logsumexp, softmax

from boat_form import EXPECTED
from official import write_json
from rank_model import ORDERS

MODEL = Path(__file__).with_name("boat_long_model.json.gz")
WINDOW = 725  # days of history behind every input: a little less than the site keeps
UNIT = 100  # the published numbers are -log(probability) in units of 1/100
GRADES = ("A1", "A2", "B1", "B2")
CLASS = np.array([1.0, .33, -.33, -1.0])
SIDES = np.array([0, 1, 1, 2, 2, 2])  # entry courses taken together: inside, 2-3, outside
FRAMES = np.array([0, 1, 1, 2, 3, 4])  # frames taken together when learning who moves in
MOVE_AHEAD = ("まくり", "まくり差し")
MEET = (  # meets by the words of their title, later lines win
    (1, r"G3|GIII|オールレディース|企業杯|イースタンヤング|ウエスタンヤング|マスターズリーグ"),
    (2, r"G2|GII(?!I)|モーターボート大賞|レディースオールスター|レディースチャレンジ|秩父宮|全国ボートレース甲子園"),
    (3, r"G1|GI(?!I)|周年|地区選手権|ダイヤモンドカップ|高松宮|ヤングダービー|名人戦|マスターズチャンピオン|女王座|レディースチャンピオン|新鋭王座|クイーンズ"),
    (4, r"SG|総理大臣杯|ボートレースクラシック|オールスター$|笹川|グランドチャンピオン|オーシャンカップ|メモリアル|ダービー$|全日本選手権|チャレンジカップ|グランプリ|賞金王"),
)
# Usual values that the other boats are compared with, from the races of 2017-09 to 2026-12.
EXHIBITION = np.array([.1688, .0417, -.0194, -.0421, -.0785, -.0697])  # by frame, in 0.1 s against the mean of the race
START = np.array([.15422, .16556, .16108, .16343, .16763, .18348])  # start timing by entry course, in seconds


def day_number(days):
    text = np.char.mod("%08d", np.asarray(days))
    return np.array([f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in text], dtype="datetime64[D]").astype(int)


def meet_grade(titles):
    """0 for an ordinary meet up to 4 for the highest class."""
    known, back = np.unique(titles, return_inverse=True)
    found = [max([0, *(k for k, words in MEET if re.search(words, unicodedata.normalize("NFKC", str(t)).upper()))]) for t in known]
    return np.array(found)[back]


def meet_so_far(series):
    """Finishes in the running meet as printed on the card: how many, their mean, the last one and the wins."""
    known, back = np.unique(series, return_inverse=True)
    rows = []
    for text in known:
        places = [int(c) for c in unicodedata.normalize("NFKC", str(text)) if c in "123456"]
        rows.append((len(places), np.mean(places), places[-1], places.count(1)) if places else (0, np.nan, np.nan, 0))
    return np.array(rows, dtype=float)[back.reshape(-1)].reshape(*series.shape, 4)


class Races:
    """Races in order of time, boats by frame. Boats that did not start as on the card have no result."""

    def __init__(self, data, window=WINDOW):
        self.__dict__.update(data)
        self.window = window
        self.n = n = len(self.id)
        if n and not (np.diff(self.id) > 0).all():
            raise ValueError("Races must be in order")
        ymd = self.id // 10000
        days, back = np.unique(ymd, return_inverse=True)
        self.day = day_number(days)[back]
        self.venue, self.number, self.month = self.id // 100 % 100, self.id % 100, ymd // 100 % 100
        self.half = ymd // 10000 * 2 + (self.month >= 7) + 1  # term of the half-year records in force
        self.days = np.broadcast_to(self.day[:, None], (n, 6))
        self.frame = np.broadcast_to(np.arange(6), (n, 6))
        self.venues = np.broadcast_to(self.venue[:, None], (n, 6)).astype(np.int64)
        self.lane = np.where((self.course > 0) & self.started, self.course - 1, self.frame)
        self.whole = self.started.all(1) & (np.sort(np.where(self.started, self.course, 0), 1) == np.arange(1, 7)).all(1)
        ran = self.started & ((self.place > 0) | (self.mark == 1))
        decided = ran.sum(1) >= 4
        self.order = np.zeros((n, 3), int)
        for k in range(3):
            there = (self.place == k + 1) & ran
            decided &= there.sum(1) == 1
            self.order[:, k] = there.argmax(1)
        self.decided, self.counted = decided, decided[:, None] & ran
        self.regular = decided & self.started.all(1) & (self.mark <= 1).all(1)  # no refunds: used for fitting
        self.expect()

    def expect(self):
        """Finishes minus what course, win rate, class and motor promise (the scale of boat_form.EXPECTED)."""
        n = self.n
        traits = np.stack([np.ones((n, 6)), np.nan_to_num(self.win, nan=4.0) - 5.45, CLASS[self.grade],
                           np.nan_to_num((self.motor2 - 35) / 10).clip(-3, 3)], 2)
        left, at = self.counted.copy(), np.arange(n)
        steps = []
        for k in range(3):
            z = np.where(left, (np.array(EXPECTED[k])[self.lane] * traits).sum(2), -np.inf)
            p = np.zeros((n, 6))
            p[self.decided] = softmax(z[self.decided], axis=1)
            gap = -p
            gap[at, self.order[:, k]] += self.decided
            steps.append(gap)
            left[at, self.order[:, k]] = False
        self.gap_win, self.gap_place = steps[0], steps[1] + steps[2]

    def sums(self, key, use, decay, *values):
        """Sums over the earlier races of a group, the latest counting most. key < 0: in no group."""
        race, frame = np.nonzero(use & (key >= 0))
        group = key[race, frame].astype(np.int64)
        order = np.lexsort((self.id[race], group))
        race, frame, group = race[order], frame[order], group[order]
        begin = np.r_[True, group[1:] != group[:-1]] if len(group) else np.zeros(0, bool)
        first = np.maximum.accumulate(np.where(begin, np.arange(len(group)), 0))
        total = np.empty((len(group), len(values) + 1))
        for c, value in enumerate([*values, 1.0]):
            run = lfilter([1.0], [1.0, -decay], np.broadcast_to(value, key.shape)[race, frame])
            total[:, c] = run - np.where(first > 0, run[first - 1], 0) * float(decay) ** (np.arange(len(group)) - first + 1)
        return group * 100000 + self.day[race], group, total, decay

    def before(self, table, key, rows):
        """Those sums for some races, as they stood before the race day. What is older than the window is forgotten."""
        code, group, total, decay = table
        flat, out = key.ravel().astype(np.int64), np.zeros((key.size, total.shape[1]))
        if len(code):
            day = self.days[rows].ravel()
            end = np.searchsorted(code, flat * 100000 + day) - 1
            old = np.searchsorted(code, flat * 100000 + day - self.window) - 1
            found = (flat >= 0) & (end >= 0) & (group[end] == flat)
            out[found] = total[end[found]]
            aged = found & (old >= 0) & (group[old] == flat)
            out[aged] -= total[old[aged]] * (float(decay) ** (end[aged] - old[aged]))[:, None]
        # Without the rounding a sum of nothing could come out as 1e-17, and the trees tell that from zero.
        return out.reshape(*key.shape, -1).round(9) + 0.0

    def usual(self, key, use, decay, prior, *values, rows=slice(None), ask=None):
        """Means of the values, pulled to zero as if `prior` races of nothing special had been seen. ask: other keys to look up."""
        s = self.before(self.sums(key, use, decay, *values), key[rows] if ask is None else ask, rows)
        return [s[:, :, k] / (s[:, :, -1] + prior) for k in range(len(values))], s[:, :, -1]


def join(key, size, part):
    """One number for a pair of keys. Unknown stays unknown."""
    return np.where(key >= 0, key.astype(np.int64) * size + part, -1)


# --- Who takes which course ---------------------------------------------------------------------------------------------

HABITS = ("took0", "took1", "took2", "tookn", "tookslow0", "tookslow1", "tookslown", "tookfast0", "tookgrp0", "tookgrp1",
          "tookgrpn", "gave0", "gave1", "gaven")


def habits(r, rows):
    """How often the racers of some races move in past others or let others in."""
    whole = (r.whole & ~r.fixed)[:, None]
    gained = sum(np.where((np.arange(6) > b)[None], r.lane < r.lane[:, b:b + 1], False) for b in range(6))
    lost = sum(np.where((np.arange(6) < b)[None], r.lane > r.lane[:, b:b + 1], False) for b in range(6))
    out = {}

    def learn(name, key, use, decay, prior, usual, *values):
        s = r.before(r.sums(key, use, decay, *values), key[rows], rows)
        for k, u in enumerate(usual):
            out[f"{name}{k}"] = (s[:, :, k] + prior * u) / (s[:, :, -1] + prior)
        out[f"{name}n"] = s[:, :, -1]

    inner, outer = whole & (r.frame >= 1), whole & (r.frame <= 4)
    took, gave = (gained > 0) * 1.0, (lost > 0) * 1.0
    learn("took", r.reg, inner, .98, 8, (.075, .12, .03), took, gained, (r.lane == 0) * 1.0)
    learn("tookslow", r.reg, inner, .997, 8, (.075, .12), took, gained)
    learn("tookfast", r.reg, inner, .9, 3, (.075,), took)
    learn("tookgrp", join(r.reg, 10, FRAMES[r.frame]), inner, .985, 5, (.075, .12), took, gained)
    learn("gave", r.reg, outer, .98, 15, (.1, .02), gave, (r.lane == 5) * 1.0)
    out["venue"] = r.usual(r.venues, inner, .9995, 500, took, rows=rows)[0][0]
    return out


def entry_rows(card, at, lanes, step):
    """Inputs of the boats still outside for course step + 1. lanes: courses taken so far, 9 = none yet."""
    n = len(at)
    left = lanes >= step
    some = {name: card[name][at] for name in HABITS}
    moves, gains = np.where(left, some["tookgrp0"], 0), np.where(left, some["took1"], 0)
    behind, ahead, behind_gain = np.zeros((3, n, 6))
    for b in range(6):
        if b < 5:
            behind[:, b], behind_gain[:, b] = moves[:, b + 1:].max(1), gains[:, b + 1:].max(1)
        if b > 0:
            ahead[:, b] = moves[:, :b].max(1)
    frame = np.broadcast_to(np.arange(6), (n, 6))
    grade = card["grade"][at].astype(float)
    columns = [np.full((n, 6), step), frame, np.cumsum(left, 1) - 1, left[:, ::-1].cumsum(1)[:, ::-1] - 1, behind, ahead,
               behind_gain, *some.values(), grade, card["win"][at], card["age"][at], card["venue"][at],
               np.broadcast_to((grade == 0).mean(1)[:, None], (n, 6)), frame - step]
    return np.stack(columns, 2)[left].astype(np.float32), left


def entry_card(r, rows):
    return {**habits(r, rows), "grade": r.grade[rows], "win": r.win[rows], "age": r.age[rows]}


def entries(card, fixed, model, width=6, block=20000):
    """The likely entries: courses by frame (n, width, 6) and their probabilities. In races with fixed entry nobody moves."""
    lanes, chance = np.zeros((len(fixed), width, 6), int), np.zeros((len(fixed), width))
    lanes[:, 0], chance[:, 0] = np.arange(6), 1.0
    free = np.flatnonzero(~fixed)
    for a in range(0, len(free), block):
        at = free[a:a + block]
        n = len(at)
        taken, p = np.full((n, 1, 6), 9), np.ones((n, 1))
        for step in range(5):
            wide = p.shape[1]
            rows, left = entry_rows(card, np.repeat(at, wide), taken.reshape(-1, 6), step)
            z = np.full((n * wide, 6), -np.inf)
            z[left] = model.predict(rows, raw_score=True)
            q = (softmax(z, axis=1) * p.reshape(-1, 1)).reshape(n, -1)
            best = np.argsort(-q, 1, kind="stable")[:, :width]
            p = np.take_along_axis(q, best, 1)
            taken = np.take_along_axis(taken, (best // 6)[:, :, None], 1)
            np.put_along_axis(taken, (best % 6)[:, :, None], step, 2)
        lanes[at], chance[at] = np.where(taken == 9, 5, taken), p / p.sum(1, keepdims=True)
    return lanes, chance


# --- Inputs of the forecast ---------------------------------------------------------------------------------------------


def motor_ages(r):
    """New motors arrive when most rates of a venue turn to zero. Returns the generation of each race and its age in days."""
    key = r.venue * 100000 + r.day
    days, back = np.unique(key, return_inverse=True)
    numbered = np.bincount(back, (r.motor > 0).sum(1))
    new = np.bincount(back, ((r.motor > 0) & ~(r.motor2 > 0)).sum(1)) >= .5 * np.maximum(numbered, 1)
    starts = np.r_[False, new[1:] & ~new[:-1] & (days[1:] // 100000 == days[:-1] // 100000)]
    generation = np.cumsum(starts)[back]
    first = np.full(generation.max() + 1, 10**9)
    np.minimum.at(first, generation, r.day)
    return generation, np.minimum(400, r.day - first[generation])


def programme_links(r, motors):
    """From the order of each racer's races: the meet it belongs to, days since the last race day, and a second race that day."""
    race, frame = np.nonzero(r.reg > 0)
    reg = r.reg[race, frame]
    order = np.lexsort((r.id[race], reg))
    race, frame, reg = race[order], frame[order], reg[order]
    day, motor, venue = r.day[race], motors[race, frame], r.venue[race]
    same = np.r_[False, reg[1:] == reg[:-1]]
    today = same & np.r_[False, day[1:] == day[:-1]]
    running = same & np.r_[False, (motor[1:] == motor[:-1]) & (venue[1:] == venue[:-1]) & (np.diff(day) <= 2)]
    starts = np.flatnonzero(~today)
    earlier = np.where(same[starts], day[np.maximum(starts - 1, 0)], -1)
    earlier = np.repeat(earlier, np.diff(np.r_[starts, len(day)]))
    meet, rest, second = np.full((r.n, 6), -1), np.full((r.n, 6), np.nan), np.zeros((r.n, 6))
    meet[race, frame] = np.cumsum(~running)
    rest[race, frame] = np.where(earlier >= 0, np.minimum(200, day - earlier), np.nan)
    second[race, frame] = today * 1.0 - np.r_[today[1:], False] * ~today
    return meet, rest, second


def half_year_records(r, rows, lane):
    """Official record of the racers in force on the day, with their results from the expected course."""
    table = r.records[np.lexsort((r.records[:, 1], r.records[:, 0]))]
    code = table[:, 0].astype(np.int64) * 10000 + table[:, 1].astype(np.int64)
    want = join(r.reg[rows], 10000, r.half[rows][:, None])
    at = np.minimum(np.searchsorted(code, want), len(code) - 1)
    hit = code[at] == want
    value = lambda column: np.where(hit & (table[at, column] > 0), table[at, column], np.nan)
    runs, wins, top2, start = (np.where(hit, table[at, 6 + 6 * k + lane], 0) for k in range(4))
    return {"sex": value(2), "fan_win": value(3), "fan_st": value(4), "ability": value(5),
            "fan_c_top2": (top2 + 2) / (runs + 6), "fan_c_win": (wins + 1) / (runs + 6),
            "fan_c_st": np.where((runs > 0) & (start > 0), start, np.nan), "fan_c_n": np.where(hit, runs, np.nan),
            "fan_starts": np.where(hit, table[:, 6:12].sum(1)[at], np.nan)}


def inputs(r, rows, entry_model):
    """Everything the forecast sees of some races (indices), by name, and the most likely entry."""
    n = len(rows)
    one = lambda values: np.broadcast_to(np.asarray(values, float)[:, None], (n, 6))
    meet = meet_so_far(r.series[rows])
    x = {"frame": r.frame[rows], "grade": r.grade[rows], "win": r.win[rows], "two": r.two[rows], "lwin": r.local_win[rows],
         "ltwo": r.local_two[rows], "motor2": r.motor2[rows], "hull2": r.hull2[rows], "weight": r.weight[rows],
         "age": r.age[rows], "ser_n": meet[:, :, 0], "ser_mean": meet[:, :, 1], "ser_last": meet[:, :, 2], "ser_win": meet[:, :, 3]}

    lanes, chance = entries(entry_card(r, rows), r.fixed[rows], entry_model)
    lane = lanes[:, 0]
    share = np.zeros((n, 6, 6))
    for k in range(lanes.shape[1]):
        np.put_along_axis(share, lanes[:, k, :, None],
                          np.take_along_axis(share, lanes[:, k, :, None], 2) + chance[:, k, None, None], 2)
    x.update(lane=lane, lane_mean=(share * np.arange(6)).sum(2), lane_sure=one(chance[:, 0]), lane1=share[:, :, 0],
             inside=share[:, :, :3].sum(2))

    # Exhibition times against the race, then against what racer, motor and hull usually show.
    timed = r.started & (r.exhibition > 5) & (r.exhibition < 9)
    count = timed.sum(1)
    mean = np.where(timed, r.exhibition, 0).sum(1) / np.maximum(count, 1)
    seen = timed & (count >= 4)[:, None]
    speed = np.where(seen, (-10 * (np.nan_to_num(r.exhibition) - mean[:, None])).clip(-2, 2) - EXHIBITION, 0)
    generation, age = motor_ages(r)
    motors = np.where(r.motor > 0, (generation[:, None] * 100 + r.venues) * 1000 + r.motor, -1)
    hulls = np.where(r.hull > 0, r.venues * 1000 + r.hull, -1)
    (own,), _ = r.usual(r.reg, seen, .98, 6, speed)
    rest = np.where(seen, speed - own + (np.where(seen, own, 0).sum(1) / np.maximum(count, 1))[:, None], 0)
    (motor,), motor_seen = r.usual(motors, seen, .9, 4, rest)
    x.update(racer_exh=own[rows], motor_age=one(age[rows]), motor_exh=motor[rows], motor_seen=motor_seen[rows],
             motor_exh_slow=r.usual(motors, seen, .97, 8, rest, rows=rows)[0][0],
             hull_exh=r.usual(hulls, seen, .95, 10, np.where(seen, rest - motor, 0), rows=rows)[0][0])

    meets, idle, second = programme_links(r, motors)
    x["rest_days"], x["second_run"] = idle[rows], second[rows]
    clocked = r.started & np.isfinite(r.start)
    late = np.where(clocked, (np.nan_to_num(r.start) - START[r.lane]).clip(-.2, .3), 0)
    x["meet_exh"] = r.usual(meets, seen, 1, 1, speed - own, rows=rows)[0][0]
    (x["meet_win"], x["meet_place"]), x["meet_n"] = r.usual(meets, r.counted, 1, 2, r.gap_win, r.gap_place, rows=rows)
    x["meet_st"] = r.usual(meets, clocked, 1, 3, late, rows=rows)[0][0]

    def learn(name, key, use, decay, prior, values, ask=None, count=False):
        means, races_seen = r.usual(key, use, decay, prior, *values.values(), rows=rows, ask=ask)
        x.update({f"{name}_{value}": m for value, m in zip(values, means)})
        if count:
            x[f"{name}_n"] = races_seen

    finish = {"win": r.gap_win, "place": r.gap_place}
    for name, decay, prior in (("r90", .9, 8), ("r97", .97, 20), ("r99", .99, 30), ("r998", .998, 60), ("r9995", .9995, 60)):
        learn(name, r.reg, r.counted, decay, prior, finish, count=name == "r9995")
    learn("rc", join(r.reg, 10, r.lane), r.counted, .99, 25, finish, join(r.reg[rows], 10, lane), True)
    learn("rg", join(r.reg, 10, SIDES[r.lane]), r.counted, .995, 40, finish, join(r.reg[rows], 10, SIDES[lane]))
    learn("rv", join(r.reg, 100, r.venues), r.counted, .99, 30, finish)
    learn("rough", r.reg, r.counted & ((r.wave >= 5) | (r.wind >= 6))[:, None], .99, 30, finish)
    learn("m95", motors, r.counted, .95, 15, finish)
    learn("m99", motors, r.counted, .99, 25, finish, count=True)
    learn("h98", hulls, r.counted, .98, 30, finish)
    learn("mc", join(motors, 10, SIDES[r.lane]), r.counted, .98, 25, finish, join(motors[rows], 10, SIDES[lane]))

    first = np.zeros((r.n, 6))
    first[np.arange(r.n), r.order[:, 0]] = r.decided
    ahead, inside = np.isin(r.method, MOVE_AHEAD)[:, None], (r.method == "差し")[:, None]
    learn("style", r.reg, r.counted, .99, 30, {"makuri": ahead * first, "sashi": inside * first, "first": first})
    learn("hold", r.reg, r.counted & (r.lane == 0), .985, 12,
          {"own": first, "mak": ahead * (first == 0), "sas": inside * (first == 0)})
    learn("st97", r.reg, clocked, .97, 15, {"v": late, "sq": late * late})
    learn("st998", r.reg, clocked, .998, 30, {"v": late})
    learn("stq", r.reg, clocked, .98, 15, {"fast": np.where(clocked, np.nan_to_num(r.start) < .12, 0)})
    # False starts count for the grades from May 1 and November 1.
    period = r.id // 100000000 * 2 + np.where(r.month >= 11, 2, np.where(r.month >= 5, 1, 0))
    held = join(r.reg, 100000, period[:, None])
    s = r.before(r.sums(held, r.started, 1, (r.mark == 2) * 1.0), held[rows], rows)
    x["f_held"], x["period_n"] = s[:, :, 0], s[:, :, 1]

    for name, part, decay, prior, values in (
            ("vc", r.venues, .9995, 200, {**finish, "first": first}), ("vcm", r.venues * 100 + r.month[:, None], .9995, 200, finish),
            ("vcnow", r.venues, .985, 40, {"win": r.gap_win, "first": first}),
            ("vr", r.venues * 100 + r.number[:, None], .997, 60, {"win": r.gap_win, "first": first})):
        learn(name, join(part, 10, r.lane), r.counted, decay, prior, values, join(part[rows], 10, lane))

    x.update(half_year_records(r, rows, lane))
    has = lambda *words: np.array([any(w in name for w in words) for name in r.name[rows]])
    x.update(venue=r.venues[rows], month=one(r.month[rows]), rno=one(r.number[rows]),
             deadline=one(np.where(r.clock[rows] > 0, r.clock[rows] / 60, np.nan)), fixed=one(r.fixed[rows]),
             title=one(meet_grade(r.title[rows])), final=one(has("優勝戦") * 2 - has("準優勝戦") * 1.0),
             special=one(has("特選", "特賞", "選抜", "ドリーム")), n_a1=one((x["grade"] == 0).sum(1)),
             women=one((x["sex"] == 2).sum(1)))
    for name in ("win", "two", "motor2", "hull2", "weight", "ability", "r998_win", "motor_exh", "racer_exh", "st97_v"):
        known = np.isfinite(x[name])
        x[f"{name}_rel"] = x[name] - (np.where(known, x[name], 0).sum(1) / np.maximum(known.sum(1), 1))[:, None]
    return {name: np.asarray(v, np.float32) for name, v in x.items()}, lane


# --- The forecast: who is 1st, then 2nd, then 3rd -----------------------------------------------------------------------

LINEAR = ("win", "two", "lwin", "motor2", "hull2", "weight", "age", "ser_mean", "racer_exh", "motor_exh", "motor_exh_slow",
          "hull_exh", "meet_exh", "meet_win", "meet_place", "meet_st", "r90_win", "r90_place", "r97_win", "r97_place",
          "r99_win", "r99_place", "r998_win", "r998_place", "r9995_win", "r9995_place", "rc_win", "rc_place", "rg_win",
          "rv_win", "rv_place", "rough_win", "m95_win", "m95_place", "m99_win", "m99_place", "h98_win", "h98_place",
          "style_makuri", "style_sashi", "hold_own", "hold_mak", "st97_v", "st97_sq", "st998_v", "stq_fast", "f_held",
          "vc_win", "vc_place", "vcm_win", "vcnow_win", "vr_win", "ability", "fan_win", "fan_st", "fan_c_top2", "fan_c_win",
          "lane_mean", "lane1", "inside", "rest_days")
BESIDE = ("st97_v", "style_makuri", "motor_exh", "racer_exh", "win", "rc_win")  # also seen of the neighbours and of course 1
AHEAD = ("win", "lane_mean", "st97_v", "style_makuri", "style_sashi", "motor_exh")  # also seen of the boats already placed


class Field:
    """Inputs of some races as one array (races, frames, inputs)."""

    def __init__(self, names, values, lane):
        self.names, self.values, self.lane = list(names), values, lane
        self.n = len(values)

    def __getitem__(self, name):
        return self.values[:, :, self.names.index(name)]

    def some(self, at):
        return Field(self.names, self.values[at], self.lane[at])

    def gaps(self, spread=None):
        """Distance from the mean of the race in units of the usual spread. Returns the spread too."""
        grade = self["grade"]
        x = np.stack([*(self[name] for name in LINEAR), *(grade == k for k in (0, 1, 3))], 2).astype(np.float32)
        seen = np.isfinite(x)
        x = np.where(seen, x, 0)
        x = np.where(seen, x - x.sum(1, keepdims=True) / np.maximum(seen.sum(1, keepdims=True), 1), 0)
        if spread is None:
            spread = x.reshape(-1, x.shape[2]).std(0) + 1e-6
        return np.clip(x / np.asarray(spread, np.float32), -5, 5), spread


def linear(weights, gaps, lane, extra=None):
    """Course constants, extra columns, weights of the gaps, and (if there are more) further weights of every course."""
    w, f = np.asarray(weights, np.float32), gaps.shape[2]
    e = 0 if extra is None else extra.shape[2]
    z = w[:6][lane] + gaps @ w[6 + e:6 + e + f]
    if e:
        z = z + extra @ w[6:6 + e]
    if len(w) > 6 + e + f:
        for c, own in enumerate(w[6 + e + f:].reshape(6, f)):
            z[lane == c] += gaps[lane == c] @ own
    return z.astype(float)


def neighbour(values, lane, frame_at, step):
    there = lane + step
    found = np.take_along_axis(values, np.take_along_axis(frame_at, np.clip(there, 0, 5), 1), 1)
    return np.where((there >= 0) & (there <= 5), found, np.nan)


def with_rivals(field, power):
    """The inputs plus what the boat meets in this race: strengths of the others by their expected course."""
    frame_at, ranked = np.argsort(field.lane, 1), np.sort(power, 1)
    best_other = np.where(power == ranked[:, -1:], ranked[:, -2:-1], ranked[:, -1:])
    first = lambda v: np.broadcast_to(np.take_along_axis(v, frame_at[:, :1], 1), v.shape)
    near = lambda v, step: neighbour(v, field.lane, frame_at, step)
    columns = [power, power - best_other, first(power), near(power, -1), near(power, 1), near(power, 2),
               np.argsort(np.argsort(-power, 1), 1), softmax(power, axis=1)]
    for name in BESIDE:
        columns += [near(field[name], -1), near(field[name], 1), first(field[name])]
    return np.concatenate([field.values, np.stack(columns, 2).astype(np.float32)], 2)


def after(field, rows, power, placed):
    """Inputs for the place behind the boats in `placed` (arrays of frames), and which boats are left."""
    n, lane = field.n, field.lane
    at, left = np.arange(n), np.ones((n, 6), bool)
    for p in placed:
        left[at, p] = False
    open_power = np.where(left, power, np.nan)
    columns = [open_power - np.nanmax(open_power, 1, keepdims=True)]
    for p in placed:
        there = lane[at, p][:, None]
        columns += [np.broadcast_to(there, (n, 6)), lane - there, np.broadcast_to(power[at, p][:, None], (n, 6)),
                    *(np.broadcast_to(field[name][at, p][:, None], (n, 6)) for name in AHEAD)]
    if len(placed) == 2:
        columns.append(sum((lane < lane[at, p][:, None]) * 1.0 for p in placed))
    return np.concatenate([rows, np.stack(columns, 2).astype(np.float32)], 2), left


def course_pairs(lane, placed):
    """Own course against the courses of the boats already placed, as 36 switches for each of them."""
    n = len(lane)
    at, out = np.arange(n), np.zeros((n, 6, 36 * len(placed)), np.float32)
    for k, p in enumerate(placed):
        out[at[:, None], np.arange(6)[None], 36 * k + lane * 6 + lane[at, p][:, None]] = 1
    return out


def logs(z):
    return z - logsumexp(z, axis=1, keepdims=True)


class Forecast:
    """The fitted numbers: spreads of the inputs and, for each place, a linear start with trees on top."""

    def __init__(self, saved):
        self.names, self.spread, self.weights = saved["inputs"], saved["spread"], saved["weights"]
        self.entry = lgb.Booster(model_str=saved["entry_trees"])
        self.trees = [lgb.Booster(model_str=text) for text in saved["trees"]]

    def place(self, field, gaps, rows, power, placed):
        """Logs of who comes next behind `placed`."""
        if placed:
            rows, left = after(field, rows, power, placed)
            z = linear(self.weights[len(placed)], gaps, field.lane, course_pairs(field.lane, placed))
        else:
            left, z = np.ones((field.n, 6), bool), power.copy()
        z[left] += self.trees[len(placed)].predict(rows[left], raw_score=True)
        z[~left] = -np.inf
        return logs(z)

    def tickets(self, field, block=2000):
        """Logs of the 120 finishing orders."""
        out = np.zeros((field.n, len(ORDERS)))
        for a in range(0, field.n, block):
            part = field.some(slice(a, a + block))
            gaps, _ = part.gaps(self.spread)
            power = linear(self.weights[0], gaps, part.lane)
            rows = with_rivals(part, power)
            ask = lambda *placed: self.place(part, gaps, rows, power, [np.full(part.n, p) for p in placed])
            first, second, third = ask(), {}, {}
            for k, (i, j, h) in enumerate(ORDERS.tolist()):
                if i not in second:
                    second[i] = ask(i)
                if (i, j) not in third:
                    third[i, j] = ask(i, j)
                out[a:a + block, k] = first[:, i] + second[i][:, j] + third[i, j][:, h]
        return out


# --- The day's card -----------------------------------------------------------------------------------------------------


def number_or_nan(value, low=0.0):
    return value if value is not None and value > low else np.nan


def site_races(db, card=None):
    """Arrays for Races from the history of the site and, without results, the published card of a later day."""
    rows = [(int(day.replace("-", "")) * 10000 + int(venue) * 100 + race, json.loads(program), json.loads(result) if result else None)
            for day, venue, race, program, result in db.execute(
                """SELECT b.race_date, b.jcd, b.rno, b.payload, k.payload FROM archive b LEFT JOIN archive k
                   ON k.kind = 'K' AND (k.race_date, k.jcd, k.rno) = (b.race_date, b.jcd, b.rno)
                   WHERE b.kind = 'B' ORDER BY b.race_date, b.jcd, b.rno""")]
    if card:
        day = int(card["date"].replace("-", ""))
        rows += [(day * 10000 + int(venue) * 100 + race[0], {"boats": race[3], "title": race[2], "header": race[4], "deadline": race[1]}, None)
                 for venue, races in sorted(card["venues"].items()) for race in sorted(races, key=lambda r: r[0])]
    rows = [row for row in rows if sorted(b[0] for b in row[1]["boats"]) == [1, 2, 3, 4, 5, 6]]
    n = len(rows)
    real = {name: np.full((n, 6), np.nan) for name in ("win", "two", "local_win", "local_two", "motor2", "hull2", "weight", "age",
                                                       "start", "exhibition")}
    whole = {name: np.zeros((n, 6), int) for name in ("reg", "grade", "motor", "hull", "place", "mark", "course")}
    started, series = np.zeros((n, 6), bool), np.full((n, 6), "", dtype="<U16")
    race = {"fixed": np.zeros(n, bool), "clock": np.zeros(n), "wind": np.full(n, -1.0), "wave": np.full(n, -1.0)}
    words = {"name": [""] * n, "title": [""] * n, "method": [""] * n}
    for i, (_, program, result) in enumerate(rows):
        header = program["header"]
        race["fixed"][i] = "進入固定" in header
        words["name"][i], words["title"][i] = header, program["title"] or ""
        if program.get("deadline"):
            hours, minutes = program["deadline"].split(":")
            race["clock"][i] = int(hours) * 60 + int(minutes)
        finished = {b[1]: b for b in result["boats"]} if result else {}
        listed = {b[0] for b in result["boats"]} if result else set(range(1, 7))
        for boat in program["boats"]:
            at = i, boat[0] - 1
            whole["reg"][at], whole["grade"][at] = boat[1], GRADES.index(boat[3])
            whole["motor"][at], whole["hull"][at] = boat[4] or 0, boat[6] or 0
            for name, column in (("motor2", 5), ("hull2", 7), ("win", 9), ("two", 10), ("local_win", 11), ("local_two", 12)):
                real[name][at] = number_or_nan(boat[column])
            if len(boat) > 14:
                real["age"][at], real["weight"][at] = number_or_nan(boat[13]), number_or_nan(boat[14], 30)
            series[at] = boat[8] or ""
            if boat[0] not in listed:  # the site's reader leaves out about half of the false starts, and nothing else
                started[at], whole["mark"][at] = True, 2
            final = finished.get(boat[1])
            if final and final[0] == boat[0]:
                started[at] = True
                if isinstance(final[2], int):
                    whole["place"][at] = final[2]
                else:
                    whole["mark"][at] = {"S": 1, "F": 2, "L": 3}.get(final[2][0], 4)
                whole["course"][at] = final[3] or 0
                real["exhibition"][at], real["start"][at] = (np.nan if v is None else v for v in final[4:6])
        if result:
            words["method"][i] = result.get("method") or ""
            if result.get("conditions"):
                race["wind"][i], race["wave"][i] = map(float, result["conditions"][2:4])
    records = []
    for period, payload in db.execute("SELECT period, payload FROM fan"):
        r = json.loads(payload)
        term = (2000 + int(period[:2]) + (period[2:] == "10")) * 2 + (1 if period[2:] == "10" else 2)
        courses = list(zip(*r[12]))
        records.append([r[0], term, 2 if r[5] == "F" else 1, r[8], r[9], r[7], *courses[0], *courses[1],
                        *(a + b for a, b in zip(*courses[1:3])), *courses[4]])
    return {"id": np.array([row[0] for row in rows], np.int64), **race, **{k: np.array(v) for k, v in words.items()}, **real, **whole,
            "started": started, "series": series, "records": np.array(records, float)}


def day_forecast(db, card, saved):
    """The published numbers of every race on the card."""
    model = Forecast(saved)
    races = Races(site_races(db, card))
    at = np.flatnonzero(races.id // 10000 == int(card["date"].replace("-", "")))
    values, lane = inputs(races, at, model.entry)
    field = Field(model.names, np.stack([values[name] for name in model.names], 2), lane)
    out = {}
    for i, row in zip(at, np.rint(-UNIT * model.tickets(field)).astype(int)):
        out.setdefault(f"{races.venue[i]:02d}", {})[str(races.number[i])] = {"ids": races.reg[i].tolist(), "logs": row.tolist()}
    return out


def read_model(path=MODEL):
    return json.loads(gzip.decompress(Path(path).read_bytes()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=".work/boatrace_history.sqlite")
    parser.add_argument("--directory", type=Path, default=Path("boatrace/data"), help="holds today_races.json, receives long_forecast.json")
    args = parser.parse_args()
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    card, saved = json.loads((args.directory / "today_races.json").read_bytes()), read_model()
    last = db.execute("SELECT max(race_date) FROM archive WHERE kind = 'K'").fetchone()[0]
    if not last < card["date"]:
        raise SystemExit(f"The history reaches the race day {card['date']}")
    venues = day_forecast(db, card, saved)
    write_json(args.directory / "long_forecast.json",
               {"version": 1, "model": saved["id"], "date": card["date"], "as_of": last, "venues": venues})
    print(f"Long-run forecast for {card['date']} from results to {last}: {sum(map(len, venues.values()))} races")


if __name__ == "__main__":
    main()
