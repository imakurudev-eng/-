"""Store payloads once and keep each independently timed observation."""
import hashlib
import json
import os
import zlib

OBSERVATIONS = """
CREATE TABLE IF NOT EXISTS pre_race_snapshot_observations (
    source TEXT NOT NULL, race_date TEXT NOT NULL, venue TEXT NOT NULL, rno INTEGER NOT NULL,
    payload_sha TEXT NOT NULL, fetched_at TEXT NOT NULL, deadline_at TEXT NOT NULL,
    source_ver TEXT NOT NULL,
    PRIMARY KEY (source, race_date, venue, rno, fetched_at, payload_sha, deadline_at, source_ver)
) WITHOUT ROWID
"""


def record_snapshots(db, rows):
    if not rows:
        return 0
    payloads, observations = [], []
    for source, day, venue, rno, fetched, deadline, version, data in rows:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()
        digest = hashlib.sha256(raw).hexdigest()[:16]
        key = source, day, str(venue), int(rno)
        version = version or ""
        payloads.append((*key, fetched, deadline, version, int(bool(deadline and fetched < deadline)),
                         digest, zlib.compress(raw, level=6)))
        observations.append((*key, digest, fetched, deadline or "", version))
    with db:
        db.execute(OBSERVATIONS)
        db.executemany("INSERT OR IGNORE INTO pre_race_snapshots VALUES (?,?,?,?,?,?,?,?,?,?)", payloads)
        written = db.executemany(
            "INSERT OR IGNORE INTO pre_race_snapshot_observations VALUES (?,?,?,?,?,?,?,?)", observations
        )
    return written.rowcount


def observations(db, source, first, last):
    """Return observations grouped by race in reverse time order, latest first."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='pre_race_snapshot_observations'").fetchone() is None:
        return {}
    rows = db.execute("""
        SELECT o.race_date,o.venue,o.rno,o.fetched_at,o.deadline_at,p.payload_gz
          FROM pre_race_snapshot_observations o JOIN pre_race_snapshots p
         USING (source,race_date,venue,rno,payload_sha)
         WHERE o.source=? AND o.race_date BETWEEN ? AND ?
         ORDER BY o.race_date,o.venue,o.rno,o.fetched_at DESC
    """, (source, first, last))
    result = {}
    for day, venue, rno, fetched, deadline, payload in rows:
        result.setdefault((day, venue, rno), []).append((fetched, deadline, json.loads(zlib.decompress(payload))))
    return result


def observed_before(rows, cutoff, *, require_deadline=True):
    if not cutoff:
        return None
    for fetched, declared, value in rows:
        if fetched < cutoff and (not require_deadline or (declared and fetched < declared)):
            return value
    return None


def job_summary(title, message):
    print(f"{title} — {message}", flush=True)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as out:
            out.write(f"\n### {title}\n\n{message}\n")
