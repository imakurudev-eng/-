"""Walk-forward racer and motor ratings using complete official B/K joins."""

from dataclasses import dataclass
from datetime import date
import json
import math
from pathlib import Path
import re

FEATURES = (
    "r_elo",
    "r_unc",
    "r_in_elo",
    "m_elo",
    "m_unc",
    "m_exh_ema",
    "m_age",
    "m_runs",
    "combined_rating_relative",
    "is_kotei",
    "is_final",
    "is_semi",
    "is_special",
    "is_hc_b",
    "b_cls",
    "is_female",
    "ser_recent",
    "ser_delta",
)
CLASS = {"A1": 1.0, "A2": 0.33, "B1": -0.33, "B2": -1.0}
COURSE = (
    math.log(0.55),
    math.log(0.14),
    math.log(0.12),
    math.log(0.10),
    math.log(0.065),
    math.log(0.025),
)
EMPTY_RACER = (0.0, 1.0, 0.0)
EMPTY_MOTOR = (0.0, 1.0, 0.0, 0.0, 0.0)


def parse_header(header):
    return [
        int("進入固定" in header),
        int("優勝" in header and "準優" not in header),
        int("準優" in header),
        int(bool(re.search("ドリーム|特選|特別|選抜", header))),
    ]


def race_features(entries, header, gender, racer, motor, *, mask_motor=False):
    """Inputs are ordered official B entries and one immutable, prior-day rating state."""
    rows = [list(racer(e[1])) + list(EMPTY_MOTOR if mask_motor or e[4] is None else motor(e[4])) for e in entries]
    combined = [r[0] + 0.6 * r[3] for r in rows]
    mean = sum(combined) / len(rows)
    flags = parse_header(header)
    for i, (e, row) in enumerate(zip(entries, rows, strict=True)):
        series = [int(n) for n in re.findall(r"[1-6]", e[8] or "")]
        recent = (3.5 - series[-1]) / 3 if series else 0.0
        delta = (
            (sum(series[:-1]) / len(series[:-1]) - series[-1]) / 3
            if len(series) > 1
            else 0.0
        )
        row.extend(
            [
                combined[i] - mean,
                *flags,
                int(any(flags[1:])),
                CLASS.get(e[3], -0.33),
                int(gender(e[1]) == "F"),
                recent,
                delta,
            ]
        )
    return rows


def exchange_calendar(path=None):
    path = Path(path or Path(__file__).with_name("boat_motor_exchanges.json"))
    if not path.exists():
        return {}
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict) or any(v not in {f"{i:02}" for i in range(1, 25)} for v in raw):
        raise ValueError("Invalid motor exchange calendar venue")
    return {v: tuple(sorted({date.fromisoformat(d) for d in dates})) for v, dates in raw.items()}


def venue_programs(db, day):
    venues = {}
    for venue, raw in db.execute(
        "SELECT jcd,payload FROM archive WHERE kind='B' AND race_date=? ORDER BY jcd,rno", (day,)
    ):
        venues.setdefault(venue, []).extend(json.loads(raw)["boats"])
    return venues


def zero_rates(entries):
    # Count each known motor number once. A missing or conflicting rate is never an unambiguous zero.
    machines = {}
    for entry in entries:
        number, rate = entry[4:6]
        if number is not None:
            machines[number] = machines.get(number, True) and rate == 0.0
    return machines


@dataclass
class Racer:
    elo: float = 0.0
    count: int = 0
    inside: float = 0.0


@dataclass
class Motor:
    first: date
    last: date
    elo: float = 0.0
    count: int = 0
    exhibition: float = 0.0


class DisentangledRatingTracker:
    def __init__(self, exchanges=None):
        self.racers = {}
        self.motors = {}
        self.exchanges = exchange_calendar() if exchanges is None else exchanges
        self.previous_rates = {}
        self.venue_days = {}
        self.venue_resets = []

    def begin_venue_day(self, venue, day, entries):
        """Use only the B card to reset state before scoring a venue day."""
        if self.venue_days.get(venue) == day:
            return
        zeros = zero_rates(entries)
        previous_day = self.venue_days.get(venue)
        before = self.previous_rates.get(venue)
        majority = sum(zeros.values()) * 2 >= len(zeros) if zeros else None
        automatic = before is False and majority is True
        manual = any((previous_day is None or previous_day < d) and d <= day
                     for d in self.exchanges.get(venue, ()))
        if automatic or manual:
            self.motors = {key: row for key, row in self.motors.items() if key[0] != venue}
            self.venue_resets.append((venue, day.isoformat()))
        for number, zero in zeros.items():
            key = (venue, number)
            row = self.motors.get(key)
            if row and zero and row.count >= 10 and (day - row.last).days >= 14:
                del self.motors[key]
        if majority is not None:
            self.previous_rates[venue] = majority
        self.venue_days[venue] = day

    def publication(self, day):
        """Return the pre-race metadata needed to apply the same reset in the browser."""
        anchor = date(1970, 1, 1)
        return {
            "rated_day": day.isoformat(),
            "motor_zero_majority": self.previous_rates,
            "motor_venue_days": {v: (d - anchor).days for v, d in self.venue_days.items()},
            "motor_exchange_days": {
                v: [(d - anchor).days for d in dates if d >= day]
                for v, dates in self.exchanges.items()
            },
            "motor_last_days": {f"{v}-{n}": (r.last - anchor).days for (v, n), r in self.motors.items()
                                if self.motor_valid(v, n, r, day)},
        }

    def racer(self, reg):
        row = self.racers.get(reg)
        if row is None:
            return EMPTY_RACER
        return row.elo, 1 / math.sqrt(1 + row.count / 15), row.inside

    def motor_valid(self, venue, number, row, day):
        if row is None or (day - row.last).days > 85:
            return False
        return not any(row.last < d <= day for d in self.exchanges.get(venue, ()))

    def motor(self, venue, number, day):
        row = self.motors.get((venue, number))
        if not self.motor_valid(venue, number, row, day):
            return EMPTY_MOTOR
        return (
            row.elo,
            1 / math.sqrt(1 + row.count / 10),
            row.exhibition,
            (day - row.first).days / 365,
            row.count / 120,
        )

    def export(self, day):
        return (
            {str(k): list(self.racer(k)) for k in sorted(self.racers)},
            {
                f"{v}-{n}": list(self.motor(v, n, day))
                for (v, n), row in sorted(self.motors.items())
                if self.motor_valid(v, n, row, day)
            },
        )

    def update(self, venue, day, entries, finish):
        """Call after all predictions for this day. K course and exhibition enter future states only."""
        if len(entries) != 6 or not all(e[1] in finish for e in entries):
            return
        actual = [finish[e[1]] for e in entries]
        top = [
            next((i for i, r in enumerate(actual) if r[2] == place), None)
            for place in (1, 2, 3)
        ]
        if None in top:
            return
        courses = [
            r[3] if r[3] in range(1, 7) else e[0] for e, r in zip(entries, actual)
        ]
        states = [self.racers.setdefault(e[1], Racer()) for e in entries]
        motors = []
        for e in entries:
            key = (venue, e[4])
            row = self.motors.get(key)
            if e[4] is not None and not self.motor_valid(venue, e[4], row, day):
                row = self.motors[key] = Motor(day, day)
            motors.append(row)
        scores = [
            COURSE[c - 1]
            + r.elo
            + (r.inside if c == 1 else 0.0)
            + 0.6 * (m.elo if m else 0.0)
            for c, r, m in zip(courses, states, motors)
        ]
        available = list(range(6))
        grad = [0.0] * 6
        for winner in top:
            maximum = max(scores[i] for i in available)
            mass = [math.exp(scores[i] - maximum) for i in available]
            total = sum(mass)
            for i, value in zip(available, mass):
                grad[i] -= value / total
            grad[winner] += 1.0
            available.remove(winner)
        times = [r[4] for r in actual if r[4] is not None]
        mean = sum(times) / len(times) if times else 0.0
        sd = (
            math.sqrt(sum((x - mean) ** 2 for x in times) / len(times))
            if len(times) >= 3
            else 0.0
        )
        for i, (r, m) in enumerate(zip(states, motors)):
            r.elo += 0.045 * grad[i]
            r.count += 1
            if courses[i] == 1:
                r.inside += 0.03 * grad[i]
            if m:
                m.elo += 0.025 * grad[i]
                m.last = day
                m.count += 1
                if sd > 0 and actual[i][4] is not None:
                    m.exhibition += 0.12 * ((mean - actual[i][4]) / sd - m.exhibition)
