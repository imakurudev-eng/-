"""Long-run forecast of BOATRATE: a second forecast of the day's races, learned from years of official results.

fit_boat_long.py fits it on the official archive. Here the same inputs are computed from the rolling two-year history,
so one implementation serves both. Every input uses earlier days only. Two models of different kinds read them, trees and a small
network that compares the six boats at once (fit_boat_net.py), and the forecast is the mean of both. The site mixes the forecast with the corrected
v6 forecast (boat_refine.py, refine.mjs). It is written once a day as boatrace/data/long_forecast.json.
"""
import argparse
import base64
import gzip
import json
import re
import sqlite3
import unicodedata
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
HABIT_UNIT = 1000  # of the published usual exhibition of racer, motor and meet
GRADES = ("A1", "A2", "B1", "B2")
CLASS = np.array([1.0, .33, -.33, -1.0])
SIDES = np.array([0, 1, 1, 2, 2, 2])  # entry courses taken together: inside, 2-3, outside
FRAMES = np.array([0, 1, 1, 2, 3, 4])  # frames taken together when learning who moves in
MOVE_AHEAD = ("まくり", "まくり差し")
METHOD_CODE = {"逃げ": 0, "差し": 1, "まくり": 2, "まくり差し": 3}
MEET = (  # meets by the words of their title, later lines win
    (1, r"G3|GIII|オールレディース|企業杯|イースタンヤング|ウエスタンヤング|マスターズリーグ"),
    (2, r"G2|GII(?!I)|モーターボート大賞|レディースオールスター|レディースチャレンジ|秩父宮|全国ボートレース甲子園"),
    (3, r"G1|GI(?!I)|周年|地区選手権|ダイヤモンドカップ|高松宮|ヤングダービー|名人戦|マスターズチャンピオン|女王座|レディースチャンピオン|新鋭王座|クイーンズ"),
    (4, r"SG|総理大臣杯|ボートレースクラシック|オールスター$|笹川|グランドチャンピオン|オーシャンカップ|メモリアル|ダービー$|全日本選手権|チャレンジカップ|グランプリ|賞金王"),
)
# Usual values that the other boats are compared with, from the races of 2017-09 to 2026-12.
EXHIBITION = np.array([.1688, .0417, -.0194, -.0421, -.0785, -.0697])  # by frame, in 0.1 s against the mean of the race
START = np.array([.15422, .16556, .16108, .16343, .16763, .18348])  # start timing by entry course, in seconds

# Venue-to-home-branch mapping (official 24 venues -> 18 prefectural branches in the fan book).
VENUE_BRANCH = {
    1: "群馬", 2: "埼玉", 3: "東京", 4: "東京", 5: "東京", 6: "静岡",
    7: "愛知", 8: "愛知", 9: "三重", 10: "福井", 11: "滋賀", 12: "大阪",
    13: "兵庫", 14: "徳島", 15: "香川", 16: "岡山", 17: "広島", 18: "山口",
    19: "山口", 20: "福岡", 21: "福岡", 22: "福岡", 23: "佐賀", 24: "長崎",
}
BRANCH_TO_ID = {b: i + 1 for i, b in enumerate(sorted(set(VENUE_BRANCH.values())))}
VENUE_BRANCH_ID = np.array([0] + [BRANCH_TO_ID[VENUE_BRANCH[v]] for v in range(1, 25)], dtype=np.int32)

# Pre-2016 (2014-01-01..2015-12-31, 102,837 regular races) fixed venue x course expected logits for 1st, 2nd, 3rd place.
VENUE_EXPECTED = (
    ((
        (1.08048, 0.16137, 0.03847, 0.15508, -0.36786, -1.06753),
        (0.93420, 0.16452, 0.10968, 0.19723, -0.38284, -1.02278),
        (1.18609, 0.46058, 0.02273, -0.02480, -0.61564, -1.02896),
        (1.03003, 0.17163, 0.04908, 0.02685, -0.39388, -0.88371),
        (1.16824, 0.22032, 0.09793, 0.03774, -0.44083, -1.08341),
        (1.14163, 0.22347, 0.08216, 0.05072, -0.39391, -1.10408),
        (1.33626, 0.08271, -0.00341, 0.15475, -0.42886, -1.14143),
        (1.16007, 0.21516, 0.02279, 0.07693, -0.56155, -0.91339),
        (1.25267, 0.23389, 0.04040, -0.10222, -0.56239, -0.86235),
        (1.26684, 0.35462, 0.10648, -0.05722, -0.52239, -1.14833),
        (0.91722, 0.25650, 0.04970, 0.16629, -0.41107, -0.97865),
        (1.44288, 0.22876, -0.04588, -0.00204, -0.53854, -1.08519),
        (1.33556, 0.15363, -0.05116, 0.01963, -0.39680, -1.06086),
        (0.63547, 0.07726, 0.02507, 0.02065, -0.26802, -0.49042),
        (1.17769, 0.11664, 0.10527, 0.09575, -0.41606, -1.07929),
        (1.35115, 0.22857, -0.03162, -0.00031, -0.41477, -1.13300),
        (1.20107, 0.01969, 0.09872, -0.10222, -0.33659, -0.88067),
        (1.45794, 0.30357, 0.01509, -0.11477, -0.49151, -1.17033),
        (1.31085, 0.25972, -0.02500, -0.02951, -0.54275, -0.97331),
        (1.25253, 0.17295, 0.12638, 0.03816, -0.50605, -1.08396),
        (1.13763, -0.02467, -0.03632, 0.14225, -0.25959, -0.95929),
        (1.04254, 0.36093, 0.34432, 0.00946, -0.45231, -1.30494),
        (1.18572, 0.29769, 0.10317, 0.01881, -0.58680, -1.01859),
        (1.49906, 0.22318, 0.01471, -0.08812, -0.57873, -1.07009),
    ), (
        (0.60180, 0.46352, 0.14071), (0.55315, 0.28928, 0.14842), (0.57697, 0.20678, 0.16799),
        (0.48150, 0.19990, 0.17747), (0.50712, 0.14143, 0.18202), (0.61755, -0.17733, 0.19757),
    )),
    ((
        (0.61372, 0.24450, 0.08754, -0.04782, -0.19587, -0.70208),
        (0.44927, 0.29799, 0.05158, -0.00626, -0.19946, -0.59311),
        (0.75127, 0.31142, 0.00729, -0.08709, -0.29035, -0.69255),
        (0.51399, 0.26550, 0.09533, 0.00887, -0.30377, -0.57992),
        (0.54756, 0.21287, 0.12770, 0.05329, -0.28279, -0.65862),
        (0.61118, 0.32676, 0.04475, -0.00131, -0.27917, -0.70222),
        (0.53429, 0.24941, 0.17096, -0.01824, -0.22388, -0.71254),
        (0.62481, 0.28467, 0.11116, -0.09696, -0.27815, -0.64552),
        (0.64263, 0.37897, 0.05978, -0.01168, -0.35062, -0.71908),
        (0.77881, 0.39834, 0.10105, -0.00757, -0.42533, -0.84530),
        (0.53053, 0.33119, 0.01145, 0.01443, -0.28601, -0.60158),
        (0.69637, 0.29698, 0.12276, -0.02332, -0.32360, -0.76918),
        (0.68356, 0.28179, 0.06742, 0.00482, -0.32153, -0.71607),
        (0.38274, 0.24790, 0.18697, 0.01433, -0.41220, -0.41975),
        (0.60911, 0.26094, 0.14401, -0.03180, -0.32177, -0.66049),
        (0.68308, 0.26734, 0.03707, 0.02067, -0.34529, -0.66287),
        (0.61488, 0.25317, 0.12335, -0.03356, -0.32006, -0.63779),
        (0.80956, 0.41643, 0.04905, -0.00490, -0.44835, -0.82179),
        (0.78132, 0.36207, 0.04546, -0.07210, -0.40864, -0.70812),
        (0.69126, 0.29637, 0.12168, -0.05748, -0.35198, -0.69984),
        (0.58339, 0.29564, 0.04361, 0.04034, -0.29561, -0.66737),
        (0.53772, 0.40764, 0.18300, 0.05517, -0.38384, -0.79969),
        (0.69086, 0.34170, 0.12740, -0.00582, -0.41769, -0.73645),
        (0.86727, 0.37133, 0.09160, -0.05025, -0.40378, -0.87617),
    ), (
        (0.41509, 0.23993, 0.10683), (0.46221, 0.17324, 0.12133), (0.46046, 0.15991, 0.11066),
        (0.43751, 0.17596, 0.11633), (0.46692, 0.11820, 0.12869), (0.56917, -0.01970, 0.15063),
    )),
    ((
        (0.16678, 0.12603, 0.03851, 0.04376, -0.05761, -0.31748),
        (0.14153, 0.14094, -0.09080, 0.02345, -0.03921, -0.17590),
        (0.32329, 0.15453, 0.04547, -0.13412, -0.13238, -0.25678),
        (0.13341, 0.10414, 0.06305, 0.06123, -0.13402, -0.22780),
        (0.16216, 0.08231, 0.01577, 0.11510, -0.13311, -0.24223),
        (0.20106, 0.03513, 0.03395, 0.05505, -0.06213, -0.26306),
        (0.04968, 0.07534, 0.01307, 0.07903, 0.00816, -0.22529),
        (0.12025, 0.02781, 0.08174, 0.01381, -0.01792, -0.22568),
        (0.24520, 0.11435, 0.07332, 0.05090, -0.15790, -0.32587),
        (0.19830, 0.19742, 0.11312, -0.00307, -0.16203, -0.34374),
        (0.16219, 0.09140, 0.09883, -0.00546, -0.13016, -0.21680),
        (0.20570, 0.16036, 0.06225, 0.05034, -0.11910, -0.35954),
        (0.21178, 0.06720, 0.03819, 0.09464, -0.10310, -0.30871),
        (0.22806, 0.18341, 0.00473, -0.11060, -0.06244, -0.24317),
        (0.04789, 0.10918, 0.06271, 0.06742, -0.09273, -0.19448),
        (0.20214, 0.08310, -0.00847, 0.05862, -0.14497, -0.19042),
        (0.10662, 0.09924, 0.08336, 0.04432, -0.09081, -0.24272),
        (0.19508, 0.23808, 0.07913, 0.06325, -0.18383, -0.39171),
        (0.25037, 0.16145, 0.07801, 0.01681, -0.21858, -0.28807),
        (0.20393, 0.10428, 0.05033, -0.00631, -0.10468, -0.24754),
        (0.10008, 0.05410, 0.10245, 0.04059, -0.10263, -0.19460),
        (0.19765, 0.21421, 0.06276, 0.14411, -0.18238, -0.43636),
        (0.27383, 0.16162, 0.07441, 0.03979, -0.19546, -0.35419),
        (0.24871, 0.10841, 0.10548, 0.02397, -0.07777, -0.40880),
    ), (
        (0.35156, 0.17070, 0.07617), (0.38322, 0.13096, 0.09152), (0.39867, 0.15462, 0.10827),
        (0.38674, 0.18541, 0.11956), (0.45350, 0.06440, 0.09184), (0.51898, 0.04336, 0.09148),
    )),
)


def day_number(days):
    text = np.char.mod("%08d", np.asarray(days))
    return np.array([f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in text], dtype="datetime64[D]").astype(int)


def meet_grade(titles):
    """0 for an ordinary meet up to 4 for the highest class."""
    known, back = np.unique(titles, return_inverse=True)
    found = [max([0, *(k for k, words in MEET if re.search(words, unicodedata.normalize("NFKC", str(t)).upper()))]) for t in known]
    return np.array(found)[back]


def meet_so_far(series):
    """Finishes in the running meet as printed on the card: count, mean, last, wins, points, trend, top2 rate, accident flag."""
    pts_map = {"1": 10.0, "2": 8.0, "3": 6.0, "4": 4.0, "5": 2.0, "6": 1.0}
    known, back = np.unique(series, return_inverse=True)
    rows = []
    for text in known:
        s = unicodedata.normalize("NFKC", str(text)).upper()
        places = [int(c) for c in s if c in "123456"]
        pts = [pts_map[c] for c in s if c in pts_map]
        acc = float(any(c in "FLSK" for c in s))
        if places:
            mean_pts = float(np.mean(pts))
            trend = float(pts[-1] - mean_pts) if len(pts) >= 2 else 0.0
            top2_rate = sum(1 for p in pts if p >= 8.0) / len(pts)
            rows.append((len(places), np.mean(places), places[-1], places.count(1), mean_pts, trend, top2_rate, acc))
        else:
            rows.append((0, np.nan, np.nan, 0, np.nan, 0.0, np.nan, acc))
    return np.array(rows, dtype=float)[back.reshape(-1)].reshape(*series.shape, 8)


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
        """Finishes minus what course, win rate, class and motor promise (both national and venue-specific scales)."""
        n = self.n
        w_rel = np.nan_to_num(self.win, nan=4.0) - 5.45
        cls = CLASS[self.grade]
        mot = np.nan_to_num((self.motor2 - 35) / 10).clip(-3, 3)
        traits = np.stack([np.ones((n, 6)), w_rel, cls, mot], 2)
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

        # Separate 1st, 2nd and 3rd place residuals adjusted for pre-2016 venue x course baselines.
        v_traits = traits[:, :, 1:]
        v_idx = np.clip(self.venue - 1, 0, 23)[:, None]
        left = self.counted.copy()
        vsteps = []
        for k in range(3):
            vc_tab, sl_tab = np.asarray(VENUE_EXPECTED[k][0]), np.asarray(VENUE_EXPECTED[k][1])
            z = np.where(left, vc_tab[v_idx, self.lane] + (sl_tab[self.lane] * v_traits).sum(2), -np.inf)
            p = np.zeros((n, 6))
            p[self.decided] = softmax(z[self.decided], axis=1)
            gap = -p
            gap[at, self.order[:, k]] += self.decided
            vsteps.append(gap)
            left[at, self.order[:, k]] = False
        self.vg1, self.vg2, self.vg3 = vsteps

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


def _equipment_ages(r, number, rate):
    """New motors or hulls arrive when most rates at a venue turn to zero. Returns generation and age in days."""
    key = r.venue * 100000 + r.day
    days, back = np.unique(key, return_inverse=True)
    numbered = np.bincount(back, (number > 0).sum(1))
    new = np.bincount(back, ((number > 0) & ~(rate > 0)).sum(1)) >= .5 * np.maximum(numbered, 1)
    starts = np.r_[False, new[1:] & ~new[:-1] & (days[1:] // 100000 == days[:-1] // 100000)]
    generation = np.cumsum(starts)[back]
    first = np.full(generation.max() + 1, 10**9)
    np.minimum.at(first, generation, r.day)
    return generation, np.minimum(400, r.day - first[generation])


def motor_ages(r):
    """New motors arrive when most rates of a venue turn to zero. Returns the generation of each race and its age in days."""
    return _equipment_ages(r, r.motor, r.motor2)


def hull_ages(r):
    """New hulls arrive when most hull rates of a venue turn to zero. Returns the generation of each race and its age in days."""
    return _equipment_ages(r, r.hull, r.hull2)


def programme_links(r, motors):
    """From the order of each racer's races: meet id, days since last race day, second race that day, and causal meet day."""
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
    meet_ids = np.cumsum(~running)
    first_day = np.full(int(meet_ids.max()) + 1 if len(meet_ids) else 1, 10**9)
    np.minimum.at(first_day, meet_ids, day)
    meet, rest, second, mday = np.full((r.n, 6), -1), np.full((r.n, 6), np.nan), np.zeros((r.n, 6)), np.full((r.n, 6), np.nan)
    meet[race, frame] = meet_ids
    rest[race, frame] = np.where(earlier >= 0, np.minimum(200, day - earlier), np.nan)
    second[race, frame] = today * 1.0 - np.r_[today[1:], False] * ~today
    mday[race, frame] = np.minimum(10, day - first_day[meet_ids] + 1)
    return meet, rest, second, mday


def half_year_records(r, rows, lane):
    """Official record of the racers in force on the day, with 4-term decayed course stats, momentum and home-water flag."""
    n = len(rows)
    table = np.asarray(r.records, float).reshape(-1, 37)
    if not len(table):
        empty = np.full((n, 6), np.nan)
        return {k: empty.copy() for k in (
            "sex", "fan_win", "fan_st", "ability", "fan_c_top2", "fan_c_win", "fan_c_st", "fan_c_n", "fan_starts",
            "fan_c_p2", "fan_c_p3", "fan_c_top3", "fan2y_c_win", "fan2y_c_top2", "fan2y_c_top3", "fan2y_c_st",
            "fan2y_c_n", "fan2y_win", "fan2y_ability", "fan_ability_diff", "fan_win_diff", "fan_st_diff",
            "win_vs_fan", "is_home")}
    table = table[np.lexsort((table[:, 1], table[:, 0]))]
    code = table[:, 0].astype(np.int64) * 10000 + table[:, 1].astype(np.int64)
    reg, half = r.reg[rows], r.half[rows][:, None]

    def lookup(offset):
        want = join(reg, 10000, half - offset)
        at = np.minimum(np.searchsorted(code, want), len(code) - 1)
        hit = (want >= 0) & (code[at] == want)
        return at, hit

    at0, hit0 = lookup(0)
    at1, hit1 = lookup(1)
    val = lambda at, hit, col: np.where(hit & (table[at, col] > 0), table[at, col], np.nan)

    # Columns 7..36 hold 5 blocks of 6 courses: entries, p1, p2, p3, avg_st.
    c_pick = lambda at, hit, blk: np.where(hit, table[at, 7 + 6 * blk + lane], 0.0)
    runs0, p1_0, p2_0, p3_0, st0 = (c_pick(at0, hit0, k) for k in range(5))

    w_runs = np.zeros((n, 6))
    w_p1, w_p2, w_p3 = np.zeros((n, 6)), np.zeros((n, 6)), np.zeros((n, 6))
    w_st_num, w_st_den = np.zeros((n, 6)), np.zeros((n, 6))
    w_win_num, w_win_den = np.zeros((n, 6)), np.zeros((n, 6))
    w_ab_num, w_ab_den = np.zeros((n, 6)), np.zeros((n, 6))
    for off, dec in enumerate((1.0, 0.65, 0.42, 0.27)):
        atk, hitk = lookup(off)
        rk, k1, k2, k3, kst = (c_pick(atk, hitk, b) for b in range(5))
        w_runs += dec * rk
        w_p1 += dec * k1
        w_p2 += dec * k2
        w_p3 += dec * k3
        ok_st = hitk & (rk > 0) & (kst > 0)
        w_st_num += dec * np.where(ok_st, rk * kst, 0.0)
        w_st_den += dec * np.where(ok_st, rk, 0.0)
        ok_w = hitk & (table[atk, 3] > 0)
        w_win_num += dec * np.where(ok_w, table[atk, 3], 0.0)
        w_win_den += dec * ok_w
        ok_a = hitk & (table[atk, 5] > 0)
        w_ab_num += dec * np.where(ok_a, table[atk, 5], 0.0)
        w_ab_den += dec * ok_a

    fw0, fw1 = val(at0, hit0, 3), val(at1, hit1, 3)
    fst0, fst1 = val(at0, hit0, 4), val(at1, hit1, 4)
    ab0, ab1 = val(at0, hit0, 5), val(at1, hit1, 5)
    v_branch = VENUE_BRANCH_ID[r.venue[rows]][:, None]
    r_branch = np.where(hit0, table[at0, 6].astype(np.int32), 0)
    return {
        "sex": val(at0, hit0, 2), "fan_win": fw0, "fan_st": fst0, "ability": ab0,
        "fan_c_top2": (p1_0 + p2_0 + 2) / (runs0 + 6), "fan_c_win": (p1_0 + 1) / (runs0 + 6),
        "fan_c_st": np.where((runs0 > 0) & (st0 > 0), st0, np.nan), "fan_c_n": np.where(hit0, runs0, np.nan),
        "fan_starts": np.where(hit0, table[:, 7:13].sum(1)[at0], np.nan),
        "fan_c_p2": (p2_0 + 1.0) / (runs0 + 6.0), "fan_c_p3": (p3_0 + 1.0) / (runs0 + 6.0),
        "fan_c_top3": (p1_0 + p2_0 + p3_0 + 3.0) / (runs0 + 9.0),
        "fan2y_c_win": (w_p1 + 1.5) / (w_runs + 9.0), "fan2y_c_top2": (w_p1 + w_p2 + 3.0) / (w_runs + 9.0),
        "fan2y_c_top3": (w_p1 + w_p2 + w_p3 + 4.5) / (w_runs + 9.0),
        "fan2y_c_st": np.where(w_st_den > 0, w_st_num / np.maximum(w_st_den, 1e-9), np.nan),
        "fan2y_c_n": w_runs,
        "fan2y_win": np.where(w_win_den > 0, w_win_num / np.maximum(w_win_den, 1e-9), np.nan),
        "fan2y_ability": np.where(w_ab_den > 0, w_ab_num / np.maximum(w_ab_den, 1e-9), np.nan),
        "fan_ability_diff": ab0 - ab1, "fan_win_diff": fw0 - fw1, "fan_st_diff": fst0 - fst1,
        "win_vs_fan": r.win[rows] - fw0, "is_home": ((v_branch > 0) & (r_branch == v_branch)).astype(float),
    }


def compute_causal_elo(r, motors, rows, pred_lane):
    """Day-by-day opponent-adjusted Plackett-Luce ratings for racers, racer-sides and motors (strictly earlier days)."""
    n = r.n
    uniq_reg, reg_inv = np.unique(r.reg, return_inverse=True)
    reg_inv = reg_inv.reshape(n, 6)
    uniq_mot, mot_inv = np.unique(motors, return_inverse=True)
    mot_inv = mot_inv.reshape(n, 6)
    mot_valid = motors >= 0

    vc_tabs = [np.asarray(VENUE_EXPECTED[k][0], dtype=np.float64) for k in range(3)]
    r_slow, r_fast = np.zeros(len(uniq_reg)), np.zeros(len(uniq_reg))
    r_side = np.zeros((len(uniq_reg), 3))
    m_rat = np.zeros(len(uniq_mot))

    out_slow, out_fast = np.zeros((n, 6), np.float32), np.zeros((n, 6), np.float32)
    out_side_all = np.zeros((n, 6, 3), np.float32)
    out_mot = np.zeros((n, 6), np.float32)

    day_change = np.r_[0, np.flatnonzero(r.day[1:] != r.day[:-1]) + 1, n] if n else np.zeros(1, int)
    sides_all = SIDES[r.lane]
    for d_i in range(len(day_change) - 1):
        a, b = int(day_change[d_i]), int(day_change[d_i + 1])
        ri, mi, mv = reg_inv[a:b], mot_inv[a:b], mot_valid[a:b]
        out_slow[a:b], out_fast[a:b] = r_slow[ri], r_fast[ri]
        out_side_all[a:b] = r_side[ri]
        out_mot[a:b] = np.where(mv, m_rat[mi], 0.0)

        dec = r.decided[a:b]
        if not dec.any():
            continue
        idx = np.flatnonzero(dec)
        ri_d, mi_d, mv_d = ri[idx], mi[idx], mv[idx]
        ln_d, sd_d = r.lane[a:b][idx], sides_all[a:b][idx]
        vn_d = np.clip(r.venue[a:b][idx] - 1, 0, 23)[:, None]
        ord_d, cnt_d = r.order[a:b][idx], r.counted[a:b][idx].copy()
        at_d = np.arange(len(idx))

        base_skill = r_slow[ri_d] + 0.4 * r_side[ri_d, sd_d] + np.where(mv_d, m_rat[mi_d], 0.0)
        grad = np.zeros_like(base_skill)
        for k, (vc_tab, w_stage) in enumerate(zip(vc_tabs, (1.0, 0.5, 0.3))):
            z = np.where(cnt_d, vc_tab[vn_d, ln_d] + base_skill, -np.inf)
            g = -softmax(z, axis=1)
            g[at_d, ord_d[:, k]] += 1.0
            grad += w_stage * np.where(cnt_d, g, 0.0)
            cnt_d[at_d, ord_d[:, k]] = False

        rf_flat, g_flat = ri_d.ravel(), grad.ravel()
        np.add.at(r_slow, rf_flat, 0.045 * g_flat)
        np.add.at(r_fast, rf_flat, 0.14 * g_flat)
        np.add.at(r_side, (rf_flat, sd_d.ravel()), 0.035 * g_flat)
        mv_flat = mv_d.ravel()
        if mv_flat.any():
            np.add.at(m_rat, mi_d.ravel()[mv_flat], 0.065 * g_flat[mv_flat])

        touched_r = np.unique(rf_flat)
        r_slow[touched_r] *= 0.9992
        r_fast[touched_r] *= 0.992
        r_side[touched_r] *= 0.999
        if mv_flat.any():
            m_rat[np.unique(mi_d.ravel()[mv_flat])] *= 0.996

    rs, rf = out_slow[rows], out_fast[rows]
    rside = np.take_along_axis(out_side_all[rows], SIDES[pred_lane][:, :, None], axis=2)[:, :, 0]
    mr = out_mot[rows]
    r_mean, m_mean = rs.mean(axis=1, keepdims=True), mr.mean(axis=1, keepdims=True)
    frame_at = np.argsort(pred_lane, axis=1)
    c1_elo = np.broadcast_to(np.take_along_axis(rs, frame_at[:, :1], axis=1), rs.shape)
    return {
        "elo_r_slow": rs, "elo_r_fast": rf, "elo_r_side": rside, "elo_m": mr,
        "elo_r_rel": rs - r_mean, "elo_m_rel": mr - m_mean, "elo_r_vs_c1": rs - c1_elo,
        "elo_field_mean": np.broadcast_to(r_mean, rs.shape), "elo_total": rs + 0.4 * rside + mr,
    }


def inputs(r, rows, entry_model):
    """Everything the forecast sees of some races (indices), by name, plus top-6 entry courses and probabilities."""
    n = len(rows)
    one = lambda values: np.broadcast_to(np.asarray(values, float)[:, None], (n, 6))
    meet = meet_so_far(r.series[rows])
    x = {"frame": r.frame[rows], "grade": r.grade[rows], "win": r.win[rows], "two": r.two[rows], "lwin": r.local_win[rows],
         "ltwo": r.local_two[rows], "motor2": r.motor2[rows], "hull2": r.hull2[rows], "weight": r.weight[rows],
         "age": r.age[rows], "ser_n": meet[:, :, 0], "ser_mean": meet[:, :, 1], "ser_last": meet[:, :, 2],
         "ser_win": meet[:, :, 3], "ser_pts": meet[:, :, 4], "ser_trend": meet[:, :, 5], "ser_top2": meet[:, :, 6],
         "ser_fls": meet[:, :, 7]}

    lanes, chance = entries(entry_card(r, rows), r.fixed[rows], entry_model)
    lane = lanes[:, 0]
    share = np.zeros((n, 6, 6))
    for k in range(lanes.shape[1]):
        np.put_along_axis(share, lanes[:, k, :, None],
                          np.take_along_axis(share, lanes[:, k, :, None], 2) + chance[:, k, None, None], 2)
    x.update(lane=lane, lane_mean=(share * np.arange(6)).sum(2), lane_sure=one(chance[:, 0]), lane1=share[:, :, 0],
             inside=share[:, :, :3].sum(2),
             lane_entropy=one(-(chance * np.log(np.clip(chance, 1e-12, 1.0))).sum(axis=1)))

    # Exhibition times against the race, then against what racer, motor and hull usually show.
    timed = r.started & (r.exhibition > 5) & (r.exhibition < 9)
    count = timed.sum(1)
    mean = np.where(timed, r.exhibition, 0).sum(1) / np.maximum(count, 1)
    seen = timed & (count >= 4)[:, None]
    speed = np.where(seen, (-10 * (np.nan_to_num(r.exhibition) - mean[:, None])).clip(-2, 2) - EXHIBITION, 0)
    generation, age = motor_ages(r)
    hgen, hage = hull_ages(r)
    motors = np.where(r.motor > 0, (generation[:, None] * 100 + r.venues) * 1000 + r.motor, -1)
    hulls = np.where(r.hull > 0, r.venues * 1000 + r.hull, -1)
    hulls_gen = np.where(r.hull > 0, (hgen[:, None] * 100 + r.venues) * 1000 + r.hull, -1)
    (own,), _ = r.usual(r.reg, seen, .98, 6, speed)
    rest = np.where(seen, speed - own + (np.where(seen, own, 0).sum(1) / np.maximum(count, 1))[:, None], 0)
    (motor,), motor_seen = r.usual(motors, seen, .9, 4, rest)
    hull_exh_gen, hull_gen_seen = r.usual(hulls_gen, seen, .95, 10, np.where(seen, rest - motor, 0), rows=rows)
    x.update(racer_exh=own[rows], motor_age=one(age[rows]), motor_exh=motor[rows], motor_seen=motor_seen[rows],
             motor_exh_slow=r.usual(motors, seen, .97, 8, rest, rows=rows)[0][0],
             hull_exh=r.usual(hulls, seen, .95, 10, np.where(seen, rest - motor, 0), rows=rows)[0][0],
             hull_age=one(hage[rows]), hull_exh_gen=hull_exh_gen[0], hull_gen_seen=hull_gen_seen)

    meets, idle, second, mday = programme_links(r, motors)
    x["rest_days"], x["second_run"], x["meet_day"] = idle[rows], second[rows], mday[rows]
    clocked = r.started & np.isfinite(r.start)
    late = np.where(clocked, (np.nan_to_num(r.start) - START[r.lane]).clip(-.2, .3), 0)
    x["meet_exh"] = r.usual(meets, seen, 1, 1, speed - own, rows=rows)[0][0]
    (x["meet_win"], x["meet_place"], x["meet_v1"], x["meet_v2"], x["meet_v3"]), x["meet_n"] = r.usual(
        meets, r.counted, 1, 2, r.gap_win, r.gap_place, r.vg1, r.vg2, r.vg3, rows=rows)
    x["meet_st"] = r.usual(meets, clocked, 1, 3, late, rows=rows)[0][0]

    def learn(name, key, use, decay, prior, values, ask=None, count=False):
        means, races_seen = r.usual(key, use, decay, prior, *values.values(), rows=rows, ask=ask)
        x.update({f"{name}_{value}": m for value, m in zip(values, means)})
        if count:
            x[f"{name}_n"] = races_seen

    finish = {"win": r.gap_win, "place": r.gap_place}
    vfin = {"v1": r.vg1, "v2": r.vg2, "v3": r.vg3}
    both = {**finish, **vfin}
    for name, decay, prior in (("r90", .9, 8), ("r99", .99, 30), ("r998", .998, 60), ("r9995", .9995, 60)):
        learn(name, r.reg, r.counted, decay, prior, finish, count=name == "r9995")
    learn("r97", r.reg, r.counted, .97, 20, both)
    learn("r995", r.reg, r.counted, .995, 50, vfin)
    learn("rc", join(r.reg, 10, r.lane), r.counted, .99, 25, both, join(r.reg[rows], 10, lane), True)
    learn("rg", join(r.reg, 10, SIDES[r.lane]), r.counted, .995, 40, finish, join(r.reg[rows], 10, SIDES[lane]))
    learn("rv", join(r.reg, 100, r.venues), r.counted, .99, 30, finish)
    learn("rough", r.reg, r.counted & ((r.wave >= 5) | (r.wind >= 6))[:, None], .99, 30, finish)
    learn("m95", motors, r.counted, .95, 15, both)
    learn("m99", motors, r.counted, .99, 25, both, count=True)
    learn("h98", hulls, r.counted, .98, 30, finish)
    learn("h98g", hulls_gen, r.counted, .98, 30, vfin)
    learn("mc", join(motors, 10, SIDES[r.lane]), r.counted, .98, 25, finish, join(motors[rows], 10, SIDES[lane]))

    first = np.zeros((r.n, 6))
    first[np.arange(r.n), r.order[:, 0]] = r.decided
    ahead, inside = np.isin(r.method, MOVE_AHEAD)[:, None], (r.method == "差し")[:, None]
    learn("style", r.reg, r.counted, .99, 30, {"makuri": ahead * first, "sashi": inside * first, "first": first})
    learn("hold", r.reg, r.counted & (r.lane == 0), .985, 12,
          {"own": first, "mak": ahead * (first == 0), "sas": inside * (first == 0)})
    learn("rc_kim", join(r.reg, 10, r.lane), r.counted, .99, 20,
          {"mak": (r.method == "まくり")[:, None] * first, "sas": inside * first,
           "msas": (r.method == "まくり差し")[:, None] * first}, join(r.reg[rows], 10, lane))
    learn("v_kim", r.venues, r.counted & (r.frame == 0), .999, 200,
          {"nige": (r.method == "逃げ")[:, None] * 1.0, "sas": inside * 1.0,
           "mak": (r.method == "まくり")[:, None] * 1.0, "msas": (r.method == "まくり差し")[:, None] * 1.0})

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
    x.update(compute_causal_elo(r, motors, rows, lane))

    # Tactical neighbor and Course-1 / Course-2 / Course-4 matchup interactions.
    frame_at = np.argsort(lane, axis=1)
    get_c = lambda arr, c: np.broadcast_to(np.take_along_axis(arr, frame_at[:, c:c + 1], axis=1), arr.shape)
    near = lambda arr, step: neighbour(arr, lane, frame_at, step)
    st97, stq, fheld = x["st97_v"], x["stq_fast"], x["f_held"]
    tot_exh = x["motor_exh"] + x["racer_exh"]
    win_f = np.nan_to_num(x["win"], nan=4.5)
    ab_f = np.nan_to_num(x["ability"], nan=50.0)
    m2_f = np.nan_to_num(x["motor2"], nan=33.0)
    c1_st, c3_st, c4_st = get_c(st97, 0), get_c(st97, 2), get_c(st97, 3)
    x.update({
        "c1_hold_own": get_c(x["hold_own"], 0), "c1_hold_mak": get_c(x["hold_mak"], 0), "c1_hold_sas": get_c(x["hold_sas"], 0),
        "c1_f_held": get_c(fheld, 0), "c2_f_held": get_c(fheld, 1), "in_f_held": near(fheld, -1), "out_f_held": near(fheld, 1),
        "c1_st97": c1_st, "c2_st97": get_c(st97, 1), "c1_stq": get_c(stq, 0), "in_stq": near(stq, -1), "out_stq": near(stq, 1),
        "st_vs_in": st97 - near(st97, -1), "st_vs_out": st97 - near(st97, 1), "st_vs_c1": st97 - c1_st,
        "exh_vs_in": tot_exh - near(tot_exh, -1), "exh_vs_out": tot_exh - near(tot_exh, 1), "exh_vs_c1": tot_exh - get_c(tot_exh, 0),
        "c4_kado_st_edge": c4_st - c3_st,
        "in_rc_mak": near(x["rc_kim_mak"], -1), "out_rc_mak": near(x["rc_kim_mak"], 1),
        "in_rc_sas": near(x["rc_kim_sas"], -1), "out_rc_msas": near(x["rc_kim_msas"], 1),
        "c2_wall_top2": get_c(x["fan2y_c_top2"], 1), "c3_mak": get_c(x["rc_kim_mak"], 2), "c4_mak": get_c(x["rc_kim_mak"], 3),
        "win_vs_c1": win_f - get_c(win_f, 0), "ability_vs_c1": ab_f - get_c(ab_f, 0), "motor2_vs_c1": m2_f - get_c(m2_f, 0),
        "c1_win_gap": get_c(win_f, 0) - (win_f.sum(1, keepdims=True) - get_c(win_f, 0)) / 5.0,
        "field_std_win": np.broadcast_to(win_f.std(axis=1, keepdims=True), win_f.shape),
        "field_mean_win": np.broadcast_to(win_f.mean(axis=1, keepdims=True), win_f.shape),
    })

    has = lambda *words: np.array([any(w in name for w in words) for name in r.name[rows]])
    x.update(venue=r.venues[rows], month=one(r.month[rows]), rno=one(r.number[rows]),
             deadline=one(np.where(r.clock[rows] > 0, r.clock[rows] / 60, np.nan)), fixed=one(r.fixed[rows]),
             title=one(meet_grade(r.title[rows])), final=one(has("優勝戦") * 2 - has("準優勝戦") * 1.0),
             special=one(has("特選", "特賞", "選抜", "ドリーム")), n_a1=one((x["grade"] == 0).sum(1)),
             women=one((x["sex"] == 2).sum(1)))
    for name in ("win", "two", "motor2", "hull2", "weight", "ability", "r998_win", "motor_exh", "racer_exh", "st97_v"):
        known = np.isfinite(x[name])
        x[f"{name}_rel"] = x[name] - (np.where(known, x[name], 0).sum(1) / np.maximum(known.sum(1), 1))[:, None]
    return {name: np.asarray(v, np.float32) for name, v in x.items()}, lanes.astype(np.int8), chance.astype(np.float32)


# --- The forecast: who is 1st, then 2nd, then 3rd -----------------------------------------------------------------------

LINEAR = (
    "win", "two", "lwin", "motor2", "hull2", "weight", "age", "ser_mean", "racer_exh", "motor_exh", "motor_exh_slow",
    "hull_exh", "meet_exh", "meet_win", "meet_place", "meet_st", "r90_win", "r90_place", "r97_win", "r97_place",
    "r99_win", "r99_place", "r998_win", "r998_place", "r9995_win", "r9995_place", "rc_win", "rc_place", "rg_win",
    "rv_win", "rv_place", "rough_win", "m95_win", "m95_place", "m99_win", "m99_place", "h98_win", "h98_place",
    "style_makuri", "style_sashi", "hold_own", "hold_mak", "st97_v", "st97_sq", "st998_v", "stq_fast", "f_held",
    "vc_win", "vc_place", "vcm_win", "vcnow_win", "vr_win", "ability", "fan_win", "fan_st", "fan_c_top2", "fan_c_win",
    "lane_mean", "lane1", "inside", "rest_days",
    "hull_exh_gen", "r97_v1", "r97_v2", "r97_v3", "r995_v1", "r995_v2", "r995_v3",
    "rc_v1", "rc_v2", "rc_v3", "m95_v1", "m95_v2", "m99_v1", "h98g_v1", "meet_v1", "meet_v2",
    "fan_c_p2", "fan_c_p3", "fan_c_top3", "fan2y_c_win", "fan2y_c_top2", "fan2y_c_top3",
    "fan2y_c_st", "fan2y_win", "fan2y_ability", "fan_ability_diff", "win_vs_fan", "is_home",
    "rc_kim_mak", "rc_kim_sas", "rc_kim_msas", "st_vs_in", "st_vs_out", "exh_vs_in", "exh_vs_out",
    "in_f_held", "ser_pts", "ser_fls",
    "elo_r_slow", "elo_r_fast", "elo_r_side", "elo_m", "elo_total",
)
BESIDE = ("st97_v", "style_makuri", "motor_exh", "racer_exh", "win", "rc_win",
          "rc_place", "f_held", "hold_own", "style_sashi", "stq_fast", "elo_r_slow")
AHEAD = ("win", "lane_mean", "st97_v", "style_makuri", "style_sashi", "motor_exh",
         "hold_own", "f_held", "rc_kim_mak", "rc_kim_sas", "elo_r_slow")
KIM_BOAT = ("win", "motor2", "st97_v", "stq_fast", "f_held", "hold_own", "hold_mak", "hold_sas",
            "style_makuri", "style_sashi", "motor_exh", "racer_exh", "rc_win", "elo_r_slow",
            "rc_kim_mak", "rc_kim_sas", "rc_kim_msas")
KIM_RACE = ("venue", "month", "rno", "fixed", "title", "v_kim_nige", "v_kim_sas", "v_kim_mak", "v_kim_msas")


class Field:
    """Inputs of some races as one array (races, frames, inputs), with top-k entry distributions."""

    def __init__(self, names, values, lanes, chance=None):
        self.names, self.values = list(names), values
        if lanes.ndim == 2:
            self.lanes = lanes[:, None, :]
            self.chance = np.ones((len(values), 1), np.float32) if chance is None else chance
        else:
            self.lanes = lanes
            self.chance = chance if chance is not None else np.eye(1, lanes.shape[1], dtype=np.float32).repeat(len(values), 0)
        self.lane = self.lanes[:, 0]
        self.n = len(values)
        self._index = {name: i for i, name in enumerate(self.names)}

    def __getitem__(self, name):
        return self.values[:, :, self._index[name]]

    def some(self, at):
        return Field(self.names, self.values[at], self.lanes[at], self.chance[at])

    def with_lane(self, lane):
        vals = self.values.copy()
        if "lane" in self._index:
            vals[:, :, self._index["lane"]] = lane
        return Field(self.names, vals, lane)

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


def kim_inputs(field, lane):
    """Race-level feature matrix (n, 6*len(KIM_BOAT) + len(KIM_RACE)) ordered by expected course for kimarite prediction."""
    fa = np.argsort(lane, axis=1)
    feats = [np.take_along_axis(field[c], fa, axis=1) for c in KIM_BOAT]
    feats += [field[c][:, 0:1] for c in KIM_RACE]
    return np.concatenate(feats, axis=1).astype(np.float32)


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
    p_win = softmax(power, axis=1)
    ent = -(p_win * np.log(np.clip(p_win, 1e-12, 1.0))).sum(axis=1, keepdims=True)
    columns = [
        power, power - best_other, first(power), near(power, -1), near(power, 1), near(power, 2),
        np.argsort(np.argsort(-power, 1), 1), p_win,
        np.broadcast_to(np.take_along_axis(power, frame_at[:, 1:2], 1), power.shape),
        np.broadcast_to(np.take_along_axis(power, frame_at[:, 2:3], 1), power.shape),
        np.broadcast_to(np.take_along_axis(power, frame_at[:, 3:4], 1), power.shape),
        np.broadcast_to(ent, power.shape),
    ]
    for name in BESIDE:
        v = field[name]
        columns += [near(v, -1), near(v, 1), first(v)]
    return np.concatenate([field.values, np.stack(columns, 2).astype(np.float32)], 2)


def after(field, rows, power, placed, kim_probs=None):
    """Inputs for the place behind the boats in `placed` (arrays of frames), and which boats are left."""
    n, lane = field.n, field.lane
    at, left = np.arange(n), np.ones((n, 6), bool)
    for p in placed:
        left[at, p] = False
    open_power = np.where(left, power, np.nan)
    p_win = softmax(power, axis=1)
    columns = [open_power - np.nanmax(open_power, 1, keepdims=True),
               np.broadcast_to(p_win[at, placed[0]][:, None], (n, 6)), p_win]
    if kim_probs is not None:
        for m in range(kim_probs.shape[1]):
            columns.append(np.broadcast_to(kim_probs[:, m:m + 1], (n, 6)))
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


def packed(numbers):
    """Numbers of the network as text: shape and half precision, by name."""
    return {name: [list(np.shape(v)), base64.b64encode(np.asarray(v, "<f2").tobytes()).decode()] for name, v in numbers.items()}


def network_inputs(values, names, net):
    """What the network reads: every input in units of its usual spread, unknown as the mean, and which of them are unknown.

    The venue is no quantity. The network knows it by its number."""
    x = (values - np.asarray(net["mean"])) / np.asarray(net["sd"])
    unknown = np.isnan(x)
    x = np.where(unknown, 0, x).clip(-6, 6)
    x[:, :, names.index("venue")] = 0
    return np.concatenate([x, unknown[:, :, net["flags"]]], 2)


class Network:
    """Set attention over the six boats, fitted by fit_boat_net.py. Only the most likely entry is asked."""
    HEADS = 4

    def __init__(self, net):
        self.net = net
        self.p = {name: np.frombuffer(base64.b64decode(text), "<f2").reshape(shape).astype(float) for name, (shape, text) in net["numbers"].items()}
        self.layers = sum(name.endswith(".n1") for name in self.p)

    def dense(self, name, h):
        return h @ self.p[f"{name}.w"] + self.p[f"{name}.b"]

    def norm(self, name, h):
        h = h - h.mean(-1, keepdims=True)
        return self.p[name] * h / np.sqrt((h ** 2).mean(-1, keepdims=True) + 1e-6)

    def tickets(self, field, block=2000):
        """Logs of the 120 finishing orders."""
        return np.concatenate([self.some(field.values[a:a + block], field.names, field.lane[a:a + block].astype(int), field["venue"][a:a + block, 0].astype(int) - 1)
                               for a in range(0, field.n, block)])

    def some(self, values, names, lane, venue):
        p, dense, norm = self.p, self.dense, self.norm
        n, size = len(values), len(p["norm"])
        part = size // self.HEADS
        h = dense("in", network_inputs(values, names, self.net)) + p["lane"][lane] + p["venue"][venue][:, None]
        for layer in (f"layers.{k}" for k in range(self.layers)):
            u = norm(f"{layer}.n1", h)
            q, k, v = (dense(f"{layer}.{name}", u).reshape(n, 6, self.HEADS, part) for name in "qkv")
            seen = softmax(np.einsum("nihd,njhd->nhij", q, k) / np.sqrt(part), axis=3)
            h = h + dense(f"{layer}.o", np.einsum("nhij,njhd->nihd", seen, v).reshape(n, 6, size))
            up = dense(f"{layer}.up", norm(f"{layer}.n2", h))
            h = h + dense(f"{layer}.down", .5 * up * (1 + np.tanh(np.sqrt(2 / np.pi) * (up + .044715 * up ** 3))))
        h = norm("norm", h)
        courses = lane[:, :, None], lane[:, None, :]
        pair = lambda a, b: np.einsum("nid,njd->nij", a, b) / 4
        first = dense("one", h)[..., 0] + p["venue_lane"][venue[:, None], lane]
        second = dense("two", h)[..., 0][:, None] + pair(dense("a2", h), dense("b2", h)) + p["pair2"][courses]
        third = (dense("three", h)[..., 0][:, None, None] + (pair(dense("a3", h), dense("c3", h)) + p["pair3"][courses])[:, :, None]
                 + pair(dense("b3", h), dense("d3", h))[:, None])
        i, j, k = ORDERS.T
        same = np.eye(6, dtype=bool)
        second = np.where(same, -np.inf, second)
        third = np.where(same[:, None] | same[None], -np.inf, third)
        third[:, same] = 0  # nobody finishes twice, never read
        behind = lambda z: z - logsumexp(z, axis=-1, keepdims=True)
        return behind(first)[:, i] + behind(second)[:, i, j] + behind(third)[:, i, j, k]


class Forecast:
    """The fitted numbers: spreads, linear starts, pre-race kimarite model, and stage ensembles with entry marginalization."""

    def __init__(self, saved):
        self.names, self.spread, self.weights = saved["inputs"], saved["spread"], saved["weights"]
        self.entry = lgb.Booster(model_str=saved["entry_trees"])
        self.kim = lgb.Booster(model_str=saved["kim_trees"])
        self.stage_weights = [float(w) for w in saved["stage_weights"]]
        self.trees = [[lgb.Booster(model_str=text) for text in stage] for stage in saved["trees"]]
        self.net = Network(saved["net"]) if "net" in saved else None

    def place(self, field, gaps, rows, power, placed, kim_probs):
        """Logs of who comes next behind `placed`."""
        stage = len(placed)
        if placed:
            rows, left = after(field, rows, power, placed, kim_probs=kim_probs)
            z = linear(self.weights[stage], gaps, field.lane, course_pairs(field.lane, placed))
        else:
            left, z = np.ones((field.n, 6), bool), power.copy()
        x_flat = rows[left]
        wsum = sum(self.stage_weights)
        delta = np.zeros(len(x_flat), dtype=float)
        for bst, w in zip(self.trees[stage], self.stage_weights):
            delta += (w / wsum) * bst.predict(x_flat, raw_score=True)
        z[left] += delta
        z[~left] = -np.inf
        return logs(z)

    def _tickets_for_lane(self, field, block=2000):
        out = np.zeros((field.n, len(ORDERS)))
        kim_all = self.kim.predict(kim_inputs(field, field.lane)).astype(np.float32)
        for a in range(0, field.n, block):
            part = field.some(slice(a, a + block))
            bkim = kim_all[a:a + block]
            gaps, _ = part.gaps(self.spread)
            power = linear(self.weights[0], gaps, part.lane)
            rows = with_rivals(part, power)
            ask = lambda *placed: self.place(part, gaps, rows, power, [np.full(part.n, p) for p in placed], bkim)
            first, second, third = ask(), {}, {}
            for k, (i, j, h) in enumerate(ORDERS.tolist()):
                if i not in second:
                    second[i] = ask(i)
                if (i, j) not in third:
                    third[i, j] = ask(i, j)
                out[a:a + block, k] = first[:, i] + second[i][:, j] + third[i, j][:, h]
        return out

    def tickets(self, field):
        """Logs of the 120 finishing orders: the mean of the logs of the trees and of the network."""
        found = self.tree_tickets(field)
        if self.net is None:
            return found
        share = self.net.net["share"]
        return logs((1 - share) * found + share * self.net.tickets(field))

    def tree_tickets(self, field, block=2000, entry_min_prob=0.03):
        """The same from the trees alone, marginalized over likely entry-course permutations."""
        lp0 = self._tickets_for_lane(field.with_lane(field.lanes[:, 0]), block=block)
        if field.lanes.shape[1] == 1:
            return lp0
        probs = np.exp(lp0) * field.chance[:, 0:1]
        w_used = field.chance[:, 0:1].copy()
        for m in range(1, field.lanes.shape[1]):
            idx = np.flatnonzero(field.chance[:, m] >= entry_min_prob)
            if not len(idx):
                continue
            lpm = self._tickets_for_lane(field.some(idx).with_lane(field.lanes[idx, m]), block=block)
            wm = field.chance[idx, m:m + 1]
            probs[idx] += np.exp(lpm) * wm
            w_used[idx] += wm
        probs /= np.maximum(w_used, 1e-12)
        return np.log(np.clip(probs, 1e-15, 1.0))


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
        records.append([r[0], term, 2 if r[5] == "F" else 1, r[8], r[9], r[7], BRANCH_TO_ID.get(r[3] or "", 0),
                        *courses[0], *courses[1], *courses[2], *courses[3], *courses[4]])
    return {"id": np.array([row[0] for row in rows], np.int64), **race, **{k: np.array(v) for k, v in words.items()}, **real, **whole,
            "started": started, "series": series, "records": np.array(records, float).reshape(-1, 37)}


def usual_exhibition(field):
    """The usual exhibition of racer, motor and meet and the expected course: what the correction after the exhibition needs
    (boat_refine.with_exhibition), one row each by frame."""
    usual = [np.rint(HABIT_UNIT * field[name].astype(float)) for name in ("racer_exh", "motor_exh", "meet_exh")]
    return np.stack([*usual, field.lanes[:, 0]], 1).astype(int)


def day_forecast(db, card, saved):
    """The published numbers of every race on the card."""
    model = Forecast(saved)
    races = Races(site_races(db, card))
    at = np.flatnonzero(races.id // 10000 == int(card["date"].replace("-", "")))
    values, lanes, chance = inputs(races, at, model.entry)
    field = Field(model.names, np.stack([values[name] for name in model.names], 2), lanes, chance)
    out = {}
    for i, row in zip(at, np.rint(-UNIT * model.tickets(field)).astype(int)):
        out.setdefault(f"{races.venue[i]:02d}", {})[str(races.number[i])] = {"ids": races.reg[i].tolist(), "logs": row.tolist()}
    for i, row in zip(at, usual_exhibition(field)):
        out[f"{races.venue[i]:02d}"][str(races.number[i])]["exh"] = row.tolist()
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
