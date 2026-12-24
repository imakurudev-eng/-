"""Skip scheduled JRA refits only when all training inputs are unchanged."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "jra/data"
STATE = DATA / "training_state.json"


def history_digest(db):
    h = hashlib.sha256()
    queries = [
        "SELECT * FROM races ORDER BY race_id",
        "SELECT * FROM entries ORDER BY race_id, umaban",
        # Future cards add horses too. They count once a race of theirs is in the history.
        "SELECT horse_id, sire_name, damsire_name FROM horses "
        "WHERE horse_id IN (SELECT horse_id FROM entries) ORDER BY horse_id",
        "SELECT trainer_id, stable FROM trainers ORDER BY trainer_id",
    ]
    # Include historical observations used by promotion. Future cards, weight
    # polling and the SQLite file layout should not force another model fit.
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pre_race_snapshot_observations'"
    ).fetchone():
        queries.append("""SELECT o.race_date,o.venue,o.rno,o.fetched_at,o.deadline_at,o.payload_sha
        FROM pre_race_snapshot_observations o JOIN pre_race_snapshots p
        USING(source,race_date,venue,rno,payload_sha)
        WHERE o.source='jra_denma' AND o.race_date <= (SELECT MAX(race_date) FROM races)
        ORDER BY o.race_date,o.venue,o.rno,o.fetched_at,o.payload_sha""")
    for sql in queries:
        h.update(sql.encode())
        cur = db.execute(sql)
        h.update(repr(cur.description).encode())
        for row in cur:
            h.update(repr(row).encode())
            h.update(b"\n")
    return h.hexdigest()


def pipeline_digest():
    h = hashlib.sha256()
    for name in (
        "scripts/jra/train_jra.py",
        "scripts/jra/rank_jra.py",
        "scripts/jra/export_jra_json.py",
        "scripts/jra/update_jra_history.py",
        "scripts/jra/training_inputs.py",
        "scripts/race_snapshots.py",
        "scripts/requirements.txt",
        ".github/workflows/jra-pipeline.yml",
        "jra/data/model_params.json",
        "jra/data/model_eval.json",
        "jra/data/jra_data.json",
        "jra/data/eval_history.json",
    ):
        h.update((ROOT / name).read_bytes())
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("db", type=Path)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        current = {"history": history_digest(db), "pipeline": pipeline_digest()}
    if args.record:
        STATE.write_text(json.dumps(current, sort_keys=True) + "\n")
    else:
        unchanged = STATE.is_file() and json.loads(STATE.read_bytes()) == current
        print("train=false" if unchanged else "train=true")


if __name__ == "__main__":
    main()
