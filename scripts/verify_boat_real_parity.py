"""Use observed race inputs for numerical parity only. No result enters the scorer."""

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.request import urlopen

import boat_refine
import rank_model as rank
from train_models import race_prediction


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument(
        "--archive", type=Path, help="Use a local copy of the pinned archive"
    )
    parser.add_argument(
        "--model", type=Path, default=Path("boatrace/data/model_params.json")
    )
    parser.add_argument(
        "--refine", type=Path, default=Path("boatrace/data/refine_params.json"), help="Correction of that model"
    )
    parser.add_argument(
        "--live", type=Path, default=Path("boatrace/data/long_live.json"), help="Trees that correct the long-run forecast"
    )
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    path = args.archive or args.work / "20261220.json"
    if not path.exists() and not args.archive:
        url = "https://raw.githubusercontent.com/boatraceopenapi/api/4b0498f1dd320c27f9546abd0953c13342262811/docs/v1/2026/20261220.json"
        with urlopen(url, timeout=20) as response:
            path.write_bytes(response.read(4_000_001))
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    if checksum != "ee43bb842978e765f2df25654a276be2572b3905b1610299fff099f68e447833":
        parser.error("Real race input fixture failed its SHA-256 check")
    print("Source SHA-256:", checksum)
    rows = json.loads(
        subprocess.check_output(
            ["node", "scripts/boat_parity_inputs.mjs", path, "2026-12-20"]
        )
    )
    model = json.loads(args.model.read_bytes())
    refinement = json.loads(args.refine.read_bytes())
    live = json.loads(args.live.read_bytes())
    refined = refinement["base_version"] == model["version"]
    fixtures, races = [], []
    for index, row in enumerate(rows):
        for count in [6, 0] if index < 50 else [3, 2, 4, 5]:
            slots = deepcopy(row["slots"])
            for i, slot in enumerate(slots):
                if (i - index) % 6 >= count:
                    slot[3] = None
            p = race_prediction(model, slots, row["contexts"])
            fixtures.append(
                {
                    **row,
                    "slots": slots,
                    "tickets": p.tolist(),
                    "probabilities": rank.marginal(p[None])[0].tolist(),
                }
            )
            # Any numbers of a realistic size serve this comparison. Every third race goes without.
            long = [300 + (37 * index + 101 * k + 13 * k * k) % 900 for k in range(120)] if index % 3 else None
            # So does any usual exhibition. Every fifth race has none, as in the files before 2026-12-31.
            lanes = [(i + index) % 6 if index % 2 else i for i in range(6)]
            exh = [*([(211 * index + 97 * i * (k + 1)) % 1200 - 600 for i in range(6)] for k in range(3)), lanes]
            fixtures[-1]["long"] = long and ({"logs": long, "exh": exh} if index % 5 else {"logs": long})
            races.append((slots, row["contexts"], row["form"], long, exh if long and index % 5 else None))
    if refined:
        for fixture, q in zip(fixtures, boat_refine.forecast(model, refinement, races, live), strict=True):
            fixture["refined"] = [q.tolist(), rank.marginal(q[None])[0].tolist()]
    if model["version"] == 7:
        # Neutral motor state for manual paste, OCR, presets and simulator fixtures.
        row = rows[0]
        slots = deepcopy(row["slots"])
        mean = sum(slot[12][0] for slot in slots) / 6
        for slot in slots:
            slot[12][3:8] = [0., 1., 0., 0., 0.]
            slot[12][8] = slot[12][0] - mean
        p = race_prediction(model, slots, row["contexts"])
        marginals = rank.marginal(p[None])[0]
        if len(p) != 120 or not (p > 0).all() or abs(p.sum() - 1) >= 1e-12:
            raise ValueError("Missing motor IDs broke the joint distribution")
        if (abs(marginals.sum(axis=0) - [1., 2., 3.]) >= 1e-12).any():
            raise ValueError("Missing motor IDs broke marginal probability sums")
        fixtures.append({**row, "slots": slots, "tickets": p.tolist(), "probabilities": marginals.tolist()})
    output = args.work / "real-boat-parity.json"
    output.write_text(json.dumps(fixtures, allow_nan=False))
    subprocess.run(
        ["node", "scripts/verify_parity.mjs", output, args.model, args.refine, args.live], check=True
    )


if __name__ == "__main__":
    main()
