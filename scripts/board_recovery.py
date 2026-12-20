"""Decide which part of the official daily BOAT program has to be recovered."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo


def action(data: Path, day: str) -> str:
    def read(name):
        return json.loads((data / (name + ".json")).read_bytes())

    model = read("model_params")
    features = read("racer_features")["as_of"]
    if max(model["as_of"], features, read("boatrace_data")["meta"]["to"],
           read("local_course_counts")["as_of"], read("local_affinity")["_as_of"]) >= day:
        return "blocked"
    try:
        program = read("today_races")
        if program["date"] != day or not program.get("fetched_at") or not any(program["venues"].values()):
            return "program"
    except (OSError, KeyError, ValueError, AttributeError, TypeError):
        return "program"
    try:
        scores = read("program_scores")
        digest = hashlib.sha256((data / "model_params.json").read_bytes()).hexdigest()
        if (scores["date"] == day and scores["fetched_at"] == program["fetched_at"] and scores["races"]
                and scores["model_sha256"] == digest and scores["model_as_of"] == model["as_of"]
                and scores["features_as_of"] == features):
            return "current"
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return "board"


if __name__ == "__main__":
    print(action(Path("boatrace/data"), datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()))
