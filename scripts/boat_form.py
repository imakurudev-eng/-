"""Daily form of racers, motors and hulls, for the correction of the forecast in boatrace/refine.mjs.

Learned day by day from the official results, against what was to be expected:
- exhibition time (0.1 s, positive = faster) against the racer's usual time, the frame and the other boats
- finish against a plain expectation from the entry course, win rate, class and motor rate (EXPECTED)
The values of a race use earlier days only. Standard library only.
"""
import argparse
from datetime import date
from itertools import groupby
import json
from math import exp
import sqlite3

from official import write_json
from ratings_state import zero_rates

ITEMS = ("racer_exh", "motor_exh", "hull_exh", "meet_exh", "racer_win", "racer_place", "racer_win_long",
         "racer_place_long", "motor_win", "motor_place", "hull_win", "hull_place", "meet_win", "meet_place")
UNIT = 1000  # the published values are integers in units of 1/1000
CLASS = {"A1": 1.0, "A2": 0.33, "B1": -0.33, "B2": -1.0}
MEET_GAP = 2  # days without a race that a meet may have
# Logits by finishing place (1st, 2nd, 3rd) and entry course: constant, win rate - 5.45, class, (motor rate - 35) / 10.
# Fitted on the races before 2025-10-01 and kept fixed, so that the form values keep their meaning.
EXPECTED = (
    ((1.539, .548, .348, .116), (.214, .501, .169, .145), (.167, .523, .189, .093),
     (.008, .502, .114, .159), (-.512, .523, .154, .12), (-1.417, .592, -.004, .219)),
    ((.776, .343, .197, .104), (.383, .417, .154, .11), (.233, .451, .116, .095),
     (-.032, .456, .129, .117), (-.376, .467, .117, .064), (-.984, .5, .161, .17)),
    ((.233, .278, .125, .1), (.146, .341, .154, .084), (.159, .38, .149, .11),
     (.058, .405, .146, .086), (-.153, .39, .158, .08), (-.444, .487, .169, .083)),
)


def epoch(day):
    return (day - date(1970, 1, 1)).days


class Form:
    def __init__(self):
        self.racers, self.motors, self.hulls, self.meets = {}, {}, {}, {}
        self.frame = [0.0] * 6
        self.zero, self.venue_day = {}, {}

    def begin(self, venue, day, entries):
        """A venue whose motor rates turn to zero has new motors (same rule as motorDayResets in ratings.mjs)."""
        if self.venue_day.get(venue) == day:
            return
        self.venue_day[venue] = day
        zeros = zero_rates(entries)
        if zeros:
            majority = sum(zeros.values()) * 2 >= len(zeros)
            if majority and self.zero.get(venue) is False:
                self.motors = {k: v for k, v in self.motors.items() if k[0] != venue}
            self.zero[venue] = majority

    def values(self, venue, day, entry):
        reg, motor = entry[1], (venue, entry[4])
        r, m, h, s = self.racers.get(reg), self.motors.get(motor), self.hulls.get((venue, entry[6])), self.meets.get(reg)
        if s and (s[0] != motor or day - s[1] > MEET_GAP):
            s = None
        return (r[0] if r else 0.0, m[0] / (m[1] + 4) if m else 0.0, h[0] / (h[1] + 10) if h else 0.0,
                s[3] / (s[2] + 1) if s else 0.0,
                *((r[2] / (r[4] + 20), r[3] / (r[4] + 20), r[5] / (r[7] + 60), r[6] / (r[7] + 60)) if r else (0.0,) * 4),
                *((m[2] / (m[4] + 15), m[3] / (m[4] + 15)) if m else (0.0, 0.0)),
                *((h[2] / (h[4] + 30), h[3] / (h[4] + 30)) if h else (0.0, 0.0)),
                *((s[5] / (s[4] + 2), s[6] / (s[4] + 2)) if s else (0.0, 0.0)))

    def speed(self, rows):
        """Exhibition times against what the racers and frames usually show in this company."""
        known = [(i, -10 * r[4], (self.racers[e[1]][0] if e[1] in self.racers else 0.0) + self.frame[e[0] - 1])
                 for i, (e, r) in enumerate(rows) if r[4] is not None]
        out = [None] * len(rows)
        if len(known) >= 4:
            shift = sum(x - usual for _, x, usual in known) / len(known)
            for i, x, usual in known:
                out[i] = max(-2.0, min(2.0, x - usual - shift))
        return out

    @staticmethod
    def finish(rows):
        """(1st place, 2nd and 3rd place) minus their expectation, for the boats that raced to a result."""
        out = [None] * len(rows)
        ran = [i for i, (_, r) in enumerate(rows) if isinstance(r[2], int) or str(r[2]).startswith("S")]
        order = [[i for i in ran if rows[i][1][2] == place] for place in (1, 2, 3)]
        if len(ran) < 4 or any(len(x) != 1 for x in order):
            return out
        gap = {i: [0.0, 0.0] for i in ran}
        for step, (chosen,) in enumerate(order):
            weight = {}
            for i in ran:
                e, r = rows[i]
                a, b, c, d = EXPECTED[step][(r[3] or e[0]) - 1]
                motor = max(-3.0, min(3.0, (e[5] - 35) / 10)) if e[5] else 0.0
                weight[i] = exp(a + b * ((e[9] or 4.0) - 5.45) + c * CLASS.get(e[3], -.33) + d * motor)
            total = sum(weight.values())
            for i in ran:
                gap[i][step > 0] += (i == chosen) - weight[i] / total
            ran.remove(chosen)
        for i, v in gap.items():
            out[i] = v
        return out

    def end(self, day, races):
        """Learn from a finished day. races: (venue, race number, program, result) as archived."""
        seen = []
        for venue, _, program, final in races:
            result = {b[1]: b for b in final["boats"]}
            rows = [(e, result[e[1]]) for e in program["boats"] if e[1] in result]
            seen.append((venue, rows, self.speed(rows), self.finish(rows)))
        for venue, rows, speeds, finishes in seen:
            for (e, _), v, gap in zip(rows, speeds, finishes):
                key = (venue, e[4])
                r = self.racers.setdefault(e[1], [0.0] * 8)
                m = self.motors.setdefault(key, [0.0] * 5) if e[4] else [0.0] * 5
                h = self.hulls.setdefault((venue, e[6]), [0.0] * 5) if e[6] else [0.0] * 5
                s = self.meets.get(e[1])
                if not s or s[0] != key or day - s[1] > MEET_GAP:
                    s = self.meets[e[1]] = [key, day, 0, 0.0, 0, 0.0, 0.0]
                s[1] = day
                if v is not None:
                    rest = v - m[0] / (m[1] + 4)
                    m[0], m[1] = .9 * m[0] + v, .9 * m[1] + 1
                    h[0], h[1] = .95 * h[0] + rest, .95 * h[1] + 1
                    r[1] = .98 * r[1] + 1
                    r[0] += rest / (r[1] + 6)
                    self.frame[e[0] - 1] += v * .0005
                    s[2] += 1
                    s[3] += v
                if gap:
                    a, b = gap
                    r[2:8] = [.97 * r[2] + a, .97 * r[3] + b, .97 * r[4] + 1, .998 * r[5] + a, .998 * r[6] + b, .998 * r[7] + 1]
                    m[2:5] = [.95 * m[2] + a, .95 * m[3] + b, .95 * m[4] + 1]
                    h[2:5] = [.98 * h[2] + a, .98 * h[3] + b, .98 * h[4] + 1]
                    s[4] += 1
                    s[5] += a
                    s[6] += b

    def export(self, day):
        """The state after `day`, as read by formRows() in refine.mjs."""
        n = epoch(day)
        rounded = lambda row: [round(v * UNIT) for v in row]
        blank = lambda **at: self.values(at.get("venue"), n, [0, at.get("reg"), "", "", at.get("motor"), 0, at.get("hull")])
        name = lambda key: f"{key[0]}-{key[1]}"
        tables = {
            "racers": {str(k): rounded([v[i] for i in (0, 4, 5, 6, 7)]) for k in sorted(self.racers) for v in [blank(reg=k)]},
            "motors": {name(k): rounded([v[i] for i in (1, 8, 9)]) for k in sorted(self.motors)
                       for v in [blank(venue=k[0], motor=k[1])]},
            "hulls": {name(k): rounded([v[i] for i in (2, 10, 11)]) for k in sorted(self.hulls)
                      for v in [blank(venue=k[0], hull=k[1])]},
            "meets": {str(k): [name(s[0]), s[1], *rounded([v[i] for i in (3, 12, 13)])] for k, s in sorted(self.meets.items())
                      if n - s[1] < MEET_GAP for v in [blank(reg=k, venue=s[0][0], motor=s[0][1])]},
        }
        return {"version": 1, "as_of": day.isoformat(), "motor_zero_majority": dict(self.zero),
                "motor_venue_days": dict(self.venue_day), **tables}


def replay(db, visit=None):
    """Learn from every day of the history database. visit(form, day, races) sees the state before each day."""
    form, last = Form(), None
    query = """SELECT k.race_date,k.jcd,k.rno,b.payload,k.payload FROM archive k JOIN archive b
               ON b.kind='B' AND b.race_date=k.race_date AND b.jcd=k.jcd AND b.rno=k.rno
               WHERE k.kind='K' ORDER BY k.race_date,k.jcd,k.rno"""
    for iso, rows in groupby(db.execute(query), key=lambda r: r[0]):
        last = date.fromisoformat(iso)
        day = epoch(last)
        races = [(venue, number, json.loads(b), json.loads(k)) for _, venue, number, b, k in rows]
        for venue, card in groupby(races, key=lambda r: r[0]):
            form.begin(venue, day, [e for _, _, program, _ in card for e in program["boats"]])
        if visit:
            visit(form, last, races)
        form.end(day, races)
    return form, last


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=".work/boatrace_history.sqlite")
    parser.add_argument("--output", default="boatrace/data/form_state.json")
    args = parser.parse_args()
    state, day = replay(sqlite3.connect(args.db))
    write_json(args.output, state.export(day))
    print(f"Form state to {day}: {len(state.racers)} racers, {len(state.motors)} motors, {len(state.hulls)} hulls")
