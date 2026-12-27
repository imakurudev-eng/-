import io
import json
import os
import re
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

import checkpoint
import numpy as np
from capture import (
    HERE,
    PINS,
    ROOT,
    boat_cards,
    digest,
    eligible,
    encode,
    event,
    parsed,
    predict,
    ratings,
)
from checkpoint import consolidate
from evaluate import evaluate, labels, record_key, summary, values


def distribution(pair, n, field):
    out = np.zeros((n, n, n))
    out[tuple(zip(*permutations(range(n), 3)))] = pair[field]
    return out


def outputs(t):
    p = t.sum(2)
    w = p.sum(1)
    t2 = w + p.sum(0)
    return np.r_[t.ravel(), p.ravel(), w, t2, t2 + t.sum((0, 1))]


class TestShadow(unittest.TestCase):
    def test_b1_every_ticket_and_marginal(self):
        data = json.loads((ROOT / "boatrace/data/today_races.json").read_bytes())
        cards = list(boat_cards(data, data["date"]))
        if not cards:
            self.skipTest("Published boat history has reached the program date")
        rows = predict("boatrace", cards[:16])
        ratios = np.zeros((6, 6, 6))
        ratios[tuple(zip(*permutations(range(6), 3)))] = json.loads(
            (HERE / "b1.json").read_bytes()
        )
        self.assertTrue(any(rows))
        for p in filter(None, rows):
            t = distribution(p, 6, "pre")
            q = t * ratios
            q *= t.sum((1, 2), keepdims=True) / q.sum((1, 2), keepdims=True)
            np.testing.assert_allclose(
                outputs(q), outputs(distribution(p, 6, "alt")), atol=1e-9, rtol=0
            )

    def test_j1_partial_live_and_market_exclusion(self):
        days = json.loads((ROOT / "jra/data/today_races.json").read_bytes())["days"]
        r = next(
            (
                r
                for venues in days.values()
                for races in venues.values()
                for r in races
                if r["surf"] == "芝"
                and len(r["horses"]) >= 5
                and all(h.get("snap") for h in r["horses"])
            ),
            None,
        )
        if not r:
            self.skipTest("Published JRA card missing")
        n = len(r["horses"])
        z = np.linspace(-1, 1, n)
        card = {"card": r, "ids": list(range(n)), "z": z.tolist()}
        for h in r["horses"]:
            h["hw"] = 480
        full = predict("jra", [card])[0]
        self.assertEqual(full["mode"], "live")
        self.assertEqual(full["alt"], full["pre"])
        r["horses"][0]["hw"] = None
        p = predict("jra", [card])[0]
        self.assertEqual(p["mode"], "pre")
        for h in r["horses"]:
            h.update(odds=999.0, pop=18, finish=1)
        self.assertEqual(p, predict("jra", [card])[0])
        q = distribution(p, n, "pre") * np.exp(
            0.35 * z[:, None, None] + 0.2 * z[None, :, None] + 0.1 * z[None, None, :]
        )
        np.testing.assert_allclose(
            outputs(q / q.sum()), outputs(distribution(p, n, "alt")), atol=1e-9, rtol=0
        )

    def test_cutoff(self):
        r = event("2027-01-02", "09", 4, "11:15", [], "2027-01-02T01:59:58Z", "", 15)
        self.assertTrue(eligible(r, parsed("2027-01-02T02:00:00Z")))
        self.assertFalse(eligible(r, parsed("2027-01-02T02:00:14Z")))
        r["deadline"] = "2027-01-02T02:00:00Z"
        self.assertFalse(eligible(r, parsed("2027-01-02T01:59:59Z")))

    def test_past_only_and_labels(self):
        db = sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE races(race_id,race_date,surface,jyo,rno);
        CREATE TABLE entries(race_id,umaban,horse_id,finish,finish_status);
        INSERT INTO races VALUES(1,'2027-01-02','芝','01',1);""")
        db.executemany(
            'INSERT INTO entries VALUES(?,?,?,?,"")',
            [(1, i, str(i), i) for i in range(1, 6)],
        )
        self.assertFalse(ratings(db, "2027-01-02"))
        self.assertAlmostEqual(ratings(db, "2027-01-03")["1"], 0.4)
        self.assertEqual(next(iter(labels(db, "jra")))[2], [0, 1, 2])
        db.execute("UPDATE entries SET finish=2 WHERE finish=3")
        self.assertFalse(list(labels(db, "jra")))

    def test_no_automatic_promotion(self):
        v = values([1 / 120] * 120, [0, 1, 2], 6)
        ok, m = summary({i: np.stack([v, v]) for i in range(62)})
        self.assertFalse(ok)
        self.assertEqual(m["TOP15"]["lo"], 0)
        self.assertAlmostEqual(m["ECE2"]["base"], 0)

    def test_checkpoint_and_missing_deadline(self):
        db = sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE races(race_id,race_date,surface,jyo,rno);
        CREATE TABLE entries(race_id,umaban,horse_id,finish,finish_status);
        INSERT INTO races VALUES(1,'2027-01-02','芝','01',1);""")
        ids = [[i, str(i)] for i in range(1, 6)]
        db.executemany(
            'INSERT INTO entries VALUES(?,?,?,?,"")', [(1, i, j, i) for i, j in ids]
        )
        r = event("2027-01-02", "01", 1, "11:15", ids, "2027-01-02T01:30:00Z", "", 15)
        m, js = PINS["jra"]
        pair = {"pre": [1 / 60] * 60, "alt": [1 / 60] * 60, "mode": "pre"}

        def make(minute):
            row = {
                "app": "jra",
                "race": r,
                "pair": pair,
                "pair_sha": digest(encode(pair)),
                "files": {"data/model_params.json": m, "race-model.mjs": js},
                "committed": "2027-01-02T01:31:00Z",
                "pages": "2027-01-02T01:32:00Z",
                "predicted": f"2027-01-02T01:{minute}:00Z",
                "b1": digest((HERE / "b1.json").read_bytes()),
            }
            row["record_sha"] = digest(encode(row))
            return encode(row) + b"\n"

        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "run.jsonl"
            out = Path(d) / "ledger.jsonl.gz"
            src.write_bytes(make(35))
            result = evaluate(db, "jra", [src])
            self.assertEqual(result["counts"]["unknown_deadline"], 1)
            old = src.read_bytes()
            r["deadline"] = "2027-01-02T02:14:00Z"
            src.write_bytes(make(40) + old)
            self.assertEqual(consolidate([src], out), 1)
            result = evaluate(db, "jra", [out])
            self.assertEqual(result["counts"]["qualified"], 1)
            self.assertNotIn("metrics", result)

    def test_changed_payload_fails(self):
        m, js = PINS["jra"]
        row = {
            "app": "jra",
            "race": {"day": "2027-01-02"},
            "pair": {},
            "pair_sha": "tampered",
            "files": {"data/model_params.json": m, "race-model.mjs": js},
            "b1": digest((HERE / "b1.json").read_bytes()),
        }
        with self.assertRaises(ValueError):
            record_key(row, "jra")


class CheckpointListTest(unittest.TestCase):
    def test_busy_period_is_collected_completely_within_the_request_budget(self):
        now = datetime(2027, 1, 1, 16, 31, tzinfo=UTC)
        repo, runs, artifacts = "o/r", [], []

        def add(at, title, name):
            n = len(runs) + 1
            runs.append({"id": n, "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "conclusion": "success",
                         "display_title": f"Prospective race audit {title}", "head_repository": {"full_name": repo}})
            artifacts.append({"id": n * 10, "name": f"{name}-{n}-1", "workflow_run": {"id": n},
                              "created_at": runs[-1]["created_at"]})

        start = datetime(2026, 12, 10, tzinfo=UTC)
        for i in range(1300):
            at = start + timedelta(minutes=24 * i)
            if at >= now:
                break
            add(at, "checkpoint" if i == 450 else "capture", "paired-ledger" if i == 450 else "race-pairs")
        previous = runs[450]
        calls, taken = [], []

        def api(path):
            calls.append(path)
            if path.endswith("/zip"):
                taken.append(int(path.split("/")[-2]))
                raw = io.BytesIO()
                with zipfile.ZipFile(raw, "w") as z:
                    z.writestr("empty.jsonl", b"")
                return raw.getvalue()
            page = int(re.search(r"&page=(\d+)", path)[1])
            if "/workflows/" in path:
                since, until = re.search(r"created=([\d-]+)\.\.([\d-]+)&", path).groups()
                key, items = "workflow_runs", [r for r in runs if since <= r["created_at"][:10] <= until]
            else:
                key, items = "artifacts", artifacts
            return json.dumps({key: items[::-1][:1000 if key == "workflow_runs" else None][(page - 1) * 100:page * 100]})

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp, patch.object(checkpoint, "api", api), \
                patch.object(checkpoint, "datetime", Clock), patch.dict(os.environ, GITHUB_REPOSITORY=repo):
            os.chdir(tmp)
            try:
                checkpoint.main()
                self.assertTrue(Path("paired-ledger.jsonl.gz").exists())
            finally:
                os.chdir(cwd)
        limit = (datetime.fromisoformat(previous["created_at"]) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(sorted(taken), [r["id"] * 10 for r in runs if r["created_at"] >= limit])
        self.assertLess(len(calls) - len(taken), 40)
