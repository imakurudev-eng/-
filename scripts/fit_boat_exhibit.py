"""Fit the long-run forecast once more with the exhibition times among its inputs. Run by hand, never on GitHub Actions.

This model is far too big for a page. Its forecasts teach the few small trees that the page has (fit_boat_refine.py --exhibit,
boat_refine.exhibit). Commands and files are those of fit_boat_long.py, whose WORK already holds the entry model and the yearly inputs:

  python scripts/fit_boat_exhibit.py ARCHIVE.sqlite WORK fit     --first 2016-01-01 --stop 2025-12-01 --output EXHIBIT.json.gz
  python scripts/fit_boat_exhibit.py ARCHIVE.sqlite WORK predict --first 2025-12-01 --model EXHIBIT.json.gz --output exhibit.npz
"""
import sqlite3
import sys

import numpy as np

import boat_long as L
import fit_boat_long as F

load_inputs, with_rivals, after = F.load_inputs, L.with_rivals, L.after


def exhibition_times(archive, ids):
    """(n, 6) seconds by frame, nan where unknown."""
    out, by_id = np.full((len(ids), 6), np.nan, np.float32), np.argsort(ids)
    rows = np.array(sqlite3.connect(f"file:{archive}?mode=ro", uri=True).execute(
        "SELECT race_id, boat - 1, exhibition FROM results WHERE exhibition BETWEEN 501 AND 899 AND race_id BETWEEN ? AND ?",
        (int(ids.min()), int(ids.max()))).fetchall(), np.int64)
    at = by_id[np.minimum(np.searchsorted(ids[by_id], rows[:, 0]), len(ids) - 1)]
    ours = ids[at] == rows[:, 0]
    out[at[ours], rows[ours, 1]] = rows[ours, 2] / 100
    return out


def with_times(work, first, last, regular=True):
    """load_inputs() with one more column."""
    field, order, ids, method_code = load_inputs(work, first, last, regular)
    values = np.concatenate([field.values, exhibition_times(sys.argv[1], ids)[:, :, None]], 2)
    return L.Field([*field.names, "time"], values, field.lanes, field.chance), order, ids, method_code


def centred(values):
    known = np.isfinite(values)
    return np.where(known, values - (np.where(known, values, 0).sum(1) / np.maximum(known.sum(1), 1))[:, None], np.nan)


def speeds(field):
    """Speed in 0.1 s against the mean of the race, and against what is usual for racer, motor, hull and frame."""
    times = np.where(np.isfinite(field["time"]).sum(1, keepdims=True) >= 4, field["time"].astype(float), np.nan)
    speed = (-10 * centred(times)).clip(-2, 2)
    return speed, centred(speed - (field["racer_exh"] + field["motor_exh"] + field["hull_exh"] + L.EXHIBITION))


def beside_rivals(field, power):
    """with_rivals() and the speeds: own, of the neighbours and of the inner courses."""
    (speed, surprise), frame_at = speeds(field), np.argsort(field.lane, 1)
    near = lambda values, step: L.neighbour(values, field.lane, frame_at, step)
    course = lambda values, c: np.broadcast_to(np.take_along_axis(values, frame_at[:, c:c + 1], 1), values.shape)
    filled = np.nan_to_num(speed, nan=-9)
    ranked = np.sort(filled, 1)
    lead = np.where(speed >= ranked[:, -1:], speed - ranked[:, -2:-1], speed - ranked[:, -1:])
    place = np.where(np.isfinite(speed), (filled[:, None, :] > filled[:, :, None]).sum(2), np.nan)
    columns = [speed, surprise, lead, place, near(speed, -1), near(speed, 1), near(surprise, -1), near(surprise, 1), course(speed, 0),
               course(surprise, 0), course(speed, 1), course(speed, 2), course(speed, 3),
               np.broadcast_to(np.nan_to_num(speed).std(1)[:, None], speed.shape)]
    return np.concatenate([with_rivals(field, power), np.stack(columns, 2).astype(np.float32)], 2)


def behind(field, rows, power, placed, kim_probs=None):
    """after() and how fast the boats ahead were."""
    found, left = after(field, rows, power, placed, kim_probs)
    (speed, surprise), at, columns = speeds(field), np.arange(field.n), []
    for p in placed:
        ahead = speed[at, p][:, None]
        columns += [np.broadcast_to(ahead, speed.shape), np.broadcast_to(surprise[at, p][:, None], speed.shape), speed - ahead]
    return np.concatenate([found, np.stack(columns, 2).astype(np.float32)], 2), left


if __name__ == "__main__":
    F.load_inputs, L.with_rivals, L.after = with_times, beside_rivals, behind
    F.main()
