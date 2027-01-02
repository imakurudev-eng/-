"""Fit the live rough-water adjustment layer (boatrace/data/rough_water.json) on top of
BOATRATE v6 + form + long-run forecast + exhibit.

Run by hand when refine_params.json or boat_long_model.json.gz changes; never on GitHub Actions.
  OPENBLAS_NUM_THREADS=2 python scripts/fit_boat_rough.py \
      --oos .work/refine_exp/prod_oos.npz --output boatrace/data/rough_water.json

Mathematical specification (exact parity with boatrace/refine.mjs & scripts/boat_refine.py):
  Applies ONLY in live mode (share > 0) when the long-run forecast is mixed in AND pre-race
  wind > 3 m/s or wave > 3 cm. On calm races (wind <= 3, wave <= 3) and pre-race forecasts,
  all 6 features are identically 0.0 (exact bit-for-bit identity).

  Features per boat (lane in 0..5, base_z = stage log-prob of remaining boats, bm = mean(base_z[left])):
    0: w3_c1  = log1p(clip(wind - 3, 0, 12)) * (lane == 0)
    1: wv3_c1 = log1p(clip(wave - 3, 0, 15)) * (lane == 0)
    2: hw3_c2 = log1p(clip(wind - 3, 0, 12)) * (11 <= wdir <= 15) * (lane == 1)
    3: tw3_c2 = log1p(clip(wind - 3, 0, 12)) * (3 <= wdir <= 7) * (lane == 1)
    4: bw_w4  = (base_z - bm) * log1p(clip(wind - 4, 0, 11))
    5: bw_wv4 = (base_z - bm) * log1p(clip(wave - 4, 0, 14))
"""
import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.special import logsumexp

from boat_refine import given, rough_water, split
from official import write_json
import rank_model as rank
import train_models as T

FEATURES = ("w3_c1", "wv3_c1", "hw3_c2", "tw3_c2", "bw_w4", "bw_wv4")
L2 = 800.0


def _stage_features(lanes, wind, wdir, wave, base_z):
    w_ok = np.isfinite(wind)
    wv_ok = np.isfinite(wave)
    w3 = np.where(w_ok, np.log1p(np.clip(wind - 3.0, 0.0, 12.0)), 0.0)[:, None]
    w4 = np.where(w_ok, np.log1p(np.clip(wind - 4.0, 0.0, 11.0)), 0.0)[:, None]
    wv3 = np.where(wv_ok, np.log1p(np.clip(wave - 3.0, 0.0, 15.0)), 0.0)[:, None]
    wv4 = np.where(wv_ok, np.log1p(np.clip(wave - 4.0, 0.0, 14.0)), 0.0)[:, None]
    hw3 = np.where(w_ok & (wdir >= 11) & (wdir <= 15), np.log1p(np.clip(wind - 3.0, 0.0, 12.0)), 0.0)[:, None]
    tw3 = np.where(w_ok & (wdir >= 3) & (wdir <= 7), np.log1p(np.clip(wind - 3.0, 0.0, 12.0)), 0.0)[:, None]
    c1 = (lanes == 0).astype(float)
    c2 = (lanes == 1).astype(float)
    left = np.isfinite(base_z)
    bz = np.where(left, base_z, 0.0)
    bm = bz.sum(1, keepdims=True) / np.maximum(1, left.sum(1, keepdims=True))
    bw = np.where(left, bz - bm, 0.0)
    return np.stack([w3 * c1, wv3 * c1, hw3 * c2, tw3 * c2, bw * w4, bw * wv4], 2)


def _fit_stage(X, base_z, chosen, l2=L2):
    n, _, f = X.shape
    left = np.isfinite(base_z)
    Xm = np.where(left[:, :, None], X, 0.0)
    at = np.arange(n)

    def obj(w):
        z = base_z + np.einsum("nbf,f->nb", Xm, w)
        lse = logsumexp(z, axis=1)
        p = np.exp(z - lse[:, None])
        loss = float(np.mean(lse - z[at, chosen])) + 0.5 * l2 / n * float(w @ w)
        p[at, chosen] -= 1.0
        grad = np.einsum("nb,nbf->f", p, Xm) / n + (l2 / n) * w
        return loss, grad

    return np.round(minimize(obj, np.zeros(f), jac=True, method="L-BFGS-B").x, 4).tolist()


def fit_weights(tickets, lanes, wind, wdir, wave, order, l2=L2):
    logs = split(tickets)
    weights = []
    for k in range(3):
        bz = given(logs, list(order[:, :k].T))
        X = _stage_features(lanes, wind, wdir, wave, bz)
        weights.append(_fit_stage(X, bz, order[:, k], l2=l2))
    return weights


def walk_forward_check(Z, l2=L2):
    dates = Z["dates"]
    place = Z["place"]
    order = np.argsort(place, 1)[:, :3]
    prod = Z["prod_oos"].astype(float)
    lanes = Z["lanes"]
    wind = Z["wind"].astype(float)
    wdir = Z["wdir"]
    wave = Z["wave"].astype(float)
    is_short = Z["is_short"] > 0.5

    months = sorted(set(d[:7] for d in dates if d >= "2026-03-01"))
    te_idx, preds, improved_months = [], [], 0
    for ym in months:
        tr = np.flatnonzero(dates < f"{ym}-01")
        te = np.flatnonzero((dates >= f"{ym}-01") & (dates < f"{ym}-99"))
        w = fit_weights(prod[tr], lanes[tr], wind[tr], wdir[tr], wave[tr], order[tr], l2=l2)
        par = {"version": 1, "curve": "log1p", "features": list(FEATURES), "weights": w}
        meta = np.stack([wind[te], wdir[te].astype(float), wave[te]], 1)
        pr = rough_water(par, prod[te], lanes[te], meta)
        te_idx.append(te)
        preds.append(pr)
        hit = (rank.ORDERS[None] == order[te][:, None]).all(2)
        if (-np.log(np.clip(pr[hit], 1e-12, 1.0)) + np.log(np.clip(prod[te][hit], 1e-12, 1.0))).mean() < 0:
            improved_months += 1

    idx = np.concatenate(te_idx)
    new_p, old_p = np.concatenate(preds), prod[idx]
    o_te, d_te, pl_te = order[idx], dates[idx], place[idx]
    hit = (rank.ORDERS[None] == o_te[:, None]).all(2)
    diff = -np.log(np.clip(new_p[hit], 1e-12, 1.0)) + np.log(np.clip(old_p[hit], 1e-12, 1.0))
    mn, mb = rank.marginal(new_p), rank.marginal(old_p)
    w_te, wv_te, sh_te = wind[idx], wave[idx], is_short[idx]
    rough_m = sh_te | (np.isfinite(w_te) & (w_te >= 4)) | (np.isfinite(wv_te) & (wv_te >= 4))
    wind5_m = np.isfinite(w_te) & (w_te >= 5)
    wave6_m = np.isfinite(wv_te) & (wv_te >= 6)

    def ci(mask):
        lo, hi = rank.loss_interval(diff[mask], d_te[mask])
        return [round(float(lo), 6), round(float(hi), 6)]

    return {
        "races": int(len(idx)),
        "first": str(min(d_te)),
        "last": str(max(d_te)),
        "months_improved": [int(improved_months), len(months)],
        "all_delta": round(float(diff.mean()), 6),
        "all_ci95": ci(np.ones(len(idx), bool)),
        "rough_races": int(rough_m.sum()),
        "rough_delta": round(float(diff[rough_m].mean()), 6),
        "rough_ci95": ci(rough_m),
        "wind5_delta": round(float(diff[wind5_m].mean()), 6),
        "wind5_ci95": ci(wind5_m),
        "wave6_delta": round(float(diff[wave6_m].mean()), 6),
        "wave6_ci95": ci(wave6_m),
        "win_ece_before": round(float(T.metrics(mb[:, :, 0], pl_te, 0)["ece"]), 6),
        "win_ece_after": round(float(T.metrics(mn[:, :, 0], pl_te, 0)["ece"]), 6),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--oos", required=True, help="prod_oos.npz built on strictly OOS v6+form+long+exhibit")
    parser.add_argument("--model", default="boatrace/data/model_params.json")
    parser.add_argument("--refine", default="boatrace/data/refine_params.json")
    parser.add_argument("--l2", type=float, default=L2)
    parser.add_argument("--output")
    args = parser.parse_args()

    model = json.loads(Path(args.model).read_text())
    refine = json.loads(Path(args.refine).read_text())
    Z = np.load(args.oos)
    order = np.argsort(Z["place"], 1)[:, :3]
    prod = Z["prod_oos"].astype(float)
    check = walk_forward_check(Z, l2=args.l2)
    if check["all_ci95"][1] >= 0 or check["rough_ci95"][1] >= 0:
        raise SystemExit(f"Rough-water check did not pass 95% CI < 0: {json.dumps(check)}")

    weights = fit_weights(prod, Z["lanes"], Z["wind"].astype(float), Z["wdir"], Z["wave"].astype(float), order, l2=args.l2)
    result = {
        "version": 1,
        "base_version": model["version"],
        "long_model": refine["long"]["model"],
        "fitted_until": str(max(Z["dates"])),
        "curve": "log1p",
        "l2": args.l2,
        "features": list(FEATURES),
        "weights": weights,
        "check": check,
    }
    print(json.dumps(result, indent=2))
    if args.output:
        write_json(args.output, result)


if __name__ == "__main__":
    main()
