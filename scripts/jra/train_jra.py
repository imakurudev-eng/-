#!/usr/bin/env python3
"""Zero-leakage walk-forward JRA ML pipeline:
Variable-field-size (N=5..18) Softmax CondLogit + Compact Pure-JS Residual Softmax LightGBM
+ Champion/Challenger Auto-Promotion Gate + Sequential Pace-Correlated Rank Model.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sqlite3
import sys
from collections import defaultdict, deque
from datetime import date, timedelta
from pathlib import Path

import lightgbm as lgb
import numpy as np
from scipy.optimize import minimize, minimize_scalar
from scipy.special import expit, logsumexp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rank_jra import evaluate_rank_heads, fit_rank_heads, race_rank_distribution

MODEL_VERSION = 1
N_FEATURES = 73

SURF_MAP = {"芝": 0, "ダート": 1, "障害": 2}
COND_MAP = {"良": 0, "稍重": 1, "重": 2, "不良": 3}
COND_HEAVY = (0.0, 0.35, 0.70, 1.0)
GRADE_MAP = {
    "新馬": 0, "未勝利": 1, "一般": 2, "1勝": 2, "2勝": 3,
    "3勝": 4, "OP": 5, "L": 5, "G3": 6, "G2": 7, "G1": 8,
}
SEX_MAP = {"牡": 0, "牝": 1, "セ": 2}

FEATURE_NAMES = [
    "gate_pct", "gate_pct_sq", "is_inner", "is_outer", "gate_x_dirt", "gate_x_turf_short",
    "course_gate_bias", "log_inv_n", "track_heavy",
    "h_starts_log", "h_is_debut", "h_eb_win", "h_eb_top3", "h_rec_fin", "h_last_fin",
    "h_last2_fin", "h_form_trend", "h_last_margin", "h_rec_margin", "h_last3f_rel",
    "h_speed_idx", "h_surf_top3", "h_dist_top3", "h_jyo_top3", "h_heavy_x_cond",
    "days_log", "is_rento", "is_layoff", "is_fresh", "class_diff", "prev_grade_lvl",
    "dist_diff", "surf_switch", "same_jockey",
    "j_eb_win", "j_eb_top3", "j_rec90_win", "j_jyo_win", "j_surf_win", "jockey_upgrade",
    "t_eb_win", "t_eb_top3", "t_rec90_win", "jt_combo_top3",
    "s_surf_win", "s_surf_top3", "s_dist_top3", "s_jyo_top3", "s_heavy_x_cond",
    "s_debut_x_debut", "ds_surf_top3",
    "is_female", "is_gelding", "age_z", "age_sq", "wt_rel", "allowance", "blinker", "is_ritto",
    "hw_z", "hw_dirt", "hwd_val", "hwd_abs",
    "rel_h_top3", "gap_best_h_top3", "rel_speed", "gap_best_speed", "rel_last_margin",
    "rel_last3f", "rel_j_win", "pace_pressure", "course_style_match", "last_is_win",
]
assert len(FEATURE_NAMES) == N_FEATURES


def dist_band(dist: int) -> int:
    if dist <= 1400:
        return 0  # Sprint
    if dist <= 1800:
        return 1  # Mile
    if dist <= 2200:
        return 2  # Mid
    return 3      # Long


def _clamp_p(p: float) -> float:
    return max(0.001, min(0.999, p))


def _logit(p: float) -> float:
    p = _clamp_p(p)
    return math.log(p / (1.0 - p))


def _eb_logit(wins: float, expected: float, n: float, prior_n: float, base_p: float) -> float:
    """Empirical Bayes log-odds relative to expected field-size rate."""
    if n <= 0:
        return 0.0
    exp_rate = max(0.01, min(0.90, expected / n)) if expected > 0 else base_p
    p_hat = (wins + prior_n * exp_rate) / (n + prior_n)
    return _logit(p_hat) - _logit(exp_rate)


def _rec_rate_logit(dq: deque, cur_day: int, window_days: int, prior_n: float, base_p: float) -> float:
    """Recent window EB log-odds from deque of (day_ord, win, exp_p)."""
    while dq and (cur_day - dq[0][0]) > window_days:
        dq.popleft()
    n = len(dq)
    if n == 0:
        return 0.0
    w = sum(x[1] for x in dq)
    e = sum(x[2] for x in dq)
    return _eb_logit(w, e, n, prior_n, base_p)


class WalkForwardState:
    """Strict causal walk-forward accumulator updated ONLY AFTER a race completes."""

    def __init__(self):
        # Horse stats: hid -> dict
        self.horse: dict[str, dict] = {}
        # Jockey stats: jid -> [n, w, t3, exp_w, exp_t3], rec90 deque, (jid,jyo), (jid,surf)
        self.j_all = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
        self.j_rec90: dict[str, deque] = defaultdict(deque)
        self.j_jyo = defaultdict(lambda: [0.0, 0.0, 0.0])  # [n, w, exp_w]
        self.j_surf = defaultdict(lambda: [0.0, 0.0, 0.0])

        # Trainer stats
        self.t_all = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
        self.t_rec90: dict[str, deque] = defaultdict(deque)
        self.jt = defaultdict(lambda: [0.0, 0.0, 0.0])  # [n, t3, exp_t3]

        # Sire & Damsire stats
        self.s_surf = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])  # [n, w, t3, exp_w, exp_t3]
        self.s_dist = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.s_jyo = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.s_heavy = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.s_debut = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.ds_surf = defaultdict(lambda: [0.0, 0.0, 0.0])

        # Course × Surface × DistBand gate-tertile & running-style bias
        self.course_gate = defaultdict(lambda: [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        self.course_style = defaultdict(lambda: [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])  # front vs closer

        # Causal par time per (jyo, surf, dist, cond_heavy_bin): [sum_time, count]
        self.par_time = defaultdict(lambda: [0.0, 0.0])
        self.par_surf_dist = defaultdict(lambda: [0.0, 0.0])

    def get_course_biases(self, jyo: str, surf: int, dband: int) -> tuple[list[float], list[float]]:
        key = (jyo, surf, dband)
        cg = self.course_gate.get(key)
        if cg:
            gb = [round(_eb_logit(g[1], g[2], g[0], 80.0, 0.075), 5) for g in cg]
        else:
            gb = [0.0, 0.0, 0.0]
        cs = self.course_style.get(key)
        if cs:
            sb = [round(_eb_logit(s[1], s[2], s[0], 100.0, 0.075), 5) for s in cs]
        else:
            sb = [0.0, 0.0]
        return gb, sb

    def snapshot_horse(
        self,
        e: dict,
        race_day: int,
        jyo: str,
        surf: int,
        dist: int,
        grade_ord: int,
    ) -> dict:
        db = dist_band(dist)
        hid = e.get("horse_id") or ""
        jid = e.get("jockey_id") or ""
        tid = e.get("trainer_id") or ""
        sire = e.get("sire_name") or ""
        dsire = e.get("damsire_name") or ""

        hs = self.horse.get(hid)
        if hs:
            starts = hs["n"]
            eb_w = _eb_logit(hs["w"], hs["exp_w"], starts, 8.0, 0.075)
            eb_t3 = _eb_logit(hs["t3"], hs["exp_t3"], starts, 6.0, 0.22)
            # Exponentially weighted recent form (decay 0.65 per run)
            hist_runs = hs["runs"]
            w_sum = 0.0
            fin_acc = 0.0
            m_sum = 0.0
            m_acc = 0.0
            l3_sum = 0.0
            l3_acc = 0.0
            sp_sum = 0.0
            sp_acc = 0.0
            st_sum = 0.0
            st_acc = 0.0
            fr_cnt = 0.0
            fr_n = 0.0
            wt = 1.0
            for run in reversed(hist_runs):
                fin_acc += wt * run["fin_pct"]
                w_sum += wt
                if run["margin"] is not None:
                    m_acc += wt * run["margin"]
                    m_sum += wt
                if run["l3_rel"] is not None:
                    l3_acc += wt * run["l3_rel"]
                    l3_sum += wt
                if run["speed"] is not None:
                    sp_acc += wt * run["speed"]
                    sp_sum += wt
                if run["c4_pct"] is not None:
                    st_acc += wt * run["c4_pct"]
                    st_sum += wt
                if run["c1_pct"] is not None:
                    fr_n += wt
                    if run["c1_pct"] <= 0.28:
                        fr_cnt += wt
                wt *= 0.65

            rec_fin = (fin_acc / (w_sum + 1.2)) if w_sum > 0 else 0.0
            last_fin = hist_runs[-1]["fin_pct"] if hist_runs else 0.0
            last2_fin = hist_runs[-2]["fin_pct"] if len(hist_runs) >= 2 else rec_fin
            last_margin = hist_runs[-1]["margin"] if (hist_runs and hist_runs[-1]["margin"] is not None) else -0.55
            rec_margin = ((m_acc + 1.0 * (-0.55)) / (m_sum + 1.0)) if m_sum > 0 else -0.55
            last3f_rel = (l3_acc / (l3_sum + 1.2)) if l3_sum > 0 else 0.0
            speed_idx = (sp_acc / (sp_sum + 1.2)) if sp_sum > 0 else 0.0
            run_style = ((st_acc + 1.5 * 0.5) / (st_sum + 1.5)) if st_sum > 0 else 0.5
            front_rate = ((fr_cnt + 1.5 * 0.22) / (fr_n + 1.5)) if fr_n > 0 else 0.22

            sf = hs["surf"].get(surf, [0.0, 0.0, 0.0])
            df = hs["dist"].get(db, [0.0, 0.0, 0.0])
            jf = hs["jyo"].get(jyo, [0.0, 0.0, 0.0])
            hf = hs["heavy"]
            surf_t3 = _eb_logit(sf[1], sf[2], sf[0], 5.0, 0.22)
            dist_t3 = _eb_logit(df[1], df[2], df[0], 5.0, 0.22)
            jyo_t3 = _eb_logit(jf[1], jf[2], jf[0], 5.0, 0.22)
            heavy_t3 = _eb_logit(hf[1], hf[2], hf[0], 4.0, 0.22)

            last_r = hist_runs[-1]
            days_since = max(1, race_day - last_r["day"])
            prev_grade = last_r["grade_ord"]
            prev_dist = last_r["dist"]
            surf_switch = 1 if last_r["surf"] != surf else 0
            same_jockey = 1 if (jid and last_r["jid"] == jid) else 0
            prev_j_win = last_r["j_win"]
            last_is_win = 1 if last_r["won"] else 0
        else:
            starts = 0
            eb_w = eb_t3 = rec_fin = last_fin = last2_fin = 0.0
            last_margin = rec_margin = -0.55
            last3f_rel = speed_idx = 0.0
            run_style = 0.5
            front_rate = 0.22
            surf_t3 = dist_t3 = jyo_t3 = heavy_t3 = 0.0
            days_since = None
            prev_grade = grade_ord
            prev_dist = dist
            surf_switch = 0
            same_jockey = 0
            prev_j_win = 0.0
            last_is_win = 0

        # Jockey stats
        ja = self.j_all.get(jid)
        if ja and ja[0] > 0:
            j_w = _eb_logit(ja[1], ja[3], ja[0], 50.0, 0.075)
            j_t3 = _eb_logit(ja[2], ja[4], ja[0], 40.0, 0.22)
        else:
            j_w = j_t3 = 0.0
        j_r90 = _rec_rate_logit(self.j_rec90[jid], race_day, 90, 25.0, 0.075) if jid in self.j_rec90 else 0.0
        jj = self.j_jyo.get((jid, jyo))
        j_jyo = _eb_logit(jj[1], jj[2], jj[0], 40.0, 0.075) if jj else 0.0
        js = self.j_surf.get((jid, surf))
        j_surf = _eb_logit(js[1], js[2], js[0], 40.0, 0.075) if js else 0.0

        # Trainer stats
        ta = self.t_all.get(tid)
        if ta and ta[0] > 0:
            t_w = _eb_logit(ta[1], ta[3], ta[0], 50.0, 0.075)
            t_t3 = _eb_logit(ta[2], ta[4], ta[0], 40.0, 0.22)
        else:
            t_w = t_t3 = 0.0
        t_r90 = _rec_rate_logit(self.t_rec90[tid], race_day, 90, 25.0, 0.075) if tid in self.t_rec90 else 0.0
        jtc = self.jt.get((jid, tid))
        jt_t3 = _eb_logit(jtc[1], jtc[2], jtc[0], 20.0, 0.22) if jtc else 0.0

        # Sire & Damsire stats
        ss = self.s_surf.get((sire, surf)) if sire else None
        if ss and ss[0] > 0:
            s_sw = _eb_logit(ss[1], ss[3], ss[0], 60.0, 0.075)
            s_st3 = _eb_logit(ss[2], ss[4], ss[0], 50.0, 0.22)
        else:
            s_sw = s_st3 = 0.0
        sd = self.s_dist.get((sire, db)) if sire else None
        s_dt3 = _eb_logit(sd[1], sd[2], sd[0], 50.0, 0.22) if sd else 0.0
        sj = self.s_jyo.get((sire, jyo)) if sire else None
        s_jt3 = _eb_logit(sj[1], sj[2], sj[0], 50.0, 0.22) if sj else 0.0
        sh = self.s_heavy.get(sire) if sire else None
        s_ht3 = _eb_logit(sh[1], sh[2], sh[0], 35.0, 0.22) if sh else 0.0
        sdb = self.s_debut.get(sire) if sire else None
        s_dbw = _eb_logit(sdb[1], sdb[2], sdb[0], 30.0, 0.075) if sdb else 0.0
        dss = self.ds_surf.get((dsire, surf)) if dsire else None
        ds_st3 = _eb_logit(dss[1], dss[2], dss[0], 60.0, 0.22) if dss else 0.0

        r5 = lambda x: round(float(x), 5)
        return {
            "h": [
                int(starts), r5(eb_w), r5(eb_t3), r5(rec_fin), r5(last_fin), r5(last2_fin),
                r5(last_margin), r5(rec_margin), r5(last3f_rel), r5(speed_idx),
                r5(run_style), r5(front_rate), r5(surf_t3), r5(dist_t3), r5(jyo_t3), r5(heavy_t3),
            ],
            "tr": [
                days_since, int(prev_grade), int(prev_dist), int(surf_switch),
                int(same_jockey), r5(prev_j_win), int(last_is_win),
            ],
            "j": [r5(j_w), r5(j_t3), r5(j_r90), r5(j_jyo), r5(j_surf)],
            "t": [r5(t_w), r5(t_t3), r5(t_r90), r5(jt_t3)],
            "s": [r5(s_sw), r5(s_st3), r5(s_dt3), r5(s_jt3), r5(s_ht3), r5(s_dbw), r5(ds_st3)],
        }

    def update_race(self, race: dict, entries: list[dict], race_day: int):
        """Update all walk-forward accumulators AFTER race outcome is observed."""
        starters = [e for e in entries if e["finish"] is not None]
        n = len(starters)
        if n < 3:
            return
        jyo = race["jyo"]
        surf = SURF_MAP.get(race["surface"], 0)
        dist = race["distance"] or 1600
        db = dist_band(dist)
        cond_code = COND_MAP.get(race["track_cond"], 0)
        is_heavy = cond_code >= 2
        grade_ord = GRADE_MAP.get(race["grade"], 2)
        exp_w = 1.0 / n
        exp_t3 = min(1.0, 3.0 / n)

        # Causal par time BEFORE adding this race's finish times
        pk = (jyo, surf, dist, 1 if is_heavy else 0)
        pt = self.par_time.get(pk)
        if pt and pt[1] >= 5:
            par_t = pt[0] / pt[1]
        else:
            ps = self.par_surf_dist.get((surf, dist))
            par_t = (ps[0] / ps[1]) if (ps and ps[1] >= 5) else None

        l3s = [e["last_3f"] for e in starters if e["last_3f"] is not None and 28.0 <= e["last_3f"] <= 50.0]
        mean_l3 = (sum(l3s) / len(l3s)) if len(l3s) >= 3 else None

        # Pre-update jockey win logits for saving into horse's run history
        j_win_now = {}
        for e in starters:
            jid = e.get("jockey_id") or ""
            if jid not in j_win_now:
                ja = self.j_all.get(jid)
                j_win_now[jid] = _eb_logit(ja[1], ja[3], ja[0], 50.0, 0.075) if (ja and ja[0] > 0) else 0.0

        # Update course gate & running style biases
        cg = self.course_gate[(jyo, surf, db)]
        cs = self.course_style[(jyo, surf, db)]

        sorted_by_uma = sorted(starters, key=lambda x: x["umaban"])
        uma_rank = {e["umaban"]: idx for idx, e in enumerate(sorted_by_uma)}

        for e in starters:
            fin = e["finish"]
            won = 1.0 if fin == 1 else 0.0
            t3 = 1.0 if fin <= 3 else 0.0
            fin_pct = 0.5 - (fin - 1.0) / max(1.0, n - 1.0)  # +0.5=1st, -0.5=last
            margin = -min(e["margin_sec"], 4.0) / 2.0 if e["margin_sec"] is not None else None
            l3_rel = (
                max(-3.0, min(3.0, mean_l3 - e["last_3f"]))
                if (mean_l3 is not None and e["last_3f"] is not None and 28.0 <= e["last_3f"] <= 50.0)
                else None
            )
            speed = (
                max(-4.0, min(4.0, (par_t - e["time_sec"]) / max(1.0, dist / 1000.0)))
                if (par_t is not None and e["time_sec"] is not None and surf != 2)
                else None
            )
            c1_pct = (e["c1_pos"] - 1.0) / max(1.0, n - 1.0) if e["c1_pos"] is not None else None
            c4_pct = (e["c4_pos"] - 1.0) / max(1.0, n - 1.0) if e["c4_pos"] is not None else None

            # Gate tertile bias
            gp = uma_rank[e["umaban"]] / max(1.0, n - 1.0)
            gt = 0 if gp < 0.34 else (1 if gp < 0.67 else 2)
            cg[gt][0] += 1.0
            cg[gt][1] += won
            cg[gt][2] += exp_w

            # Running style bias (using horse's PRIOR style before this race to stay strictly causal!)
            hid = e.get("horse_id") or ""
            prev_hs = self.horse.get(hid)
            if prev_hs and prev_hs["runs"]:
                prev_c4s = [r["c4_pct"] for r in prev_hs["runs"][-4:] if r["c4_pct"] is not None]
                if prev_c4s:
                    avg_st = sum(prev_c4s) / len(prev_c4s)
                    sb_idx = 0 if avg_st <= 0.40 else 1
                    cs[sb_idx][0] += 1.0
                    cs[sb_idx][1] += won
                    cs[sb_idx][2] += exp_w

            # Horse update
            if hid:
                hs = self.horse.get(hid)
                if hs is None:
                    hs = {
                        "n": 0.0, "w": 0.0, "t3": 0.0, "exp_w": 0.0, "exp_t3": 0.0,
                        "surf": {}, "dist": {}, "jyo": {}, "heavy": [0.0, 0.0, 0.0],
                        "runs": [],
                    }
                    self.horse[hid] = hs
                hs["n"] += 1.0
                hs["w"] += won
                hs["t3"] += t3
                hs["exp_w"] += exp_w
                hs["exp_t3"] += exp_t3
                for bucket_map, bkey in ((hs["surf"], surf), (hs["dist"], db), (hs["jyo"], jyo)):
                    row = bucket_map.get(bkey)
                    if row is None:
                        row = [0.0, 0.0, 0.0]
                        bucket_map[bkey] = row
                    row[0] += 1.0
                    row[1] += t3
                    row[2] += exp_t3
                if is_heavy:
                    hs["heavy"][0] += 1.0
                    hs["heavy"][1] += t3
                    hs["heavy"][2] += exp_t3
                hs["runs"].append(
                    {
                        "day": race_day,
                        "fin_pct": fin_pct,
                        "margin": margin,
                        "l3_rel": l3_rel,
                        "speed": speed,
                        "c1_pct": c1_pct,
                        "c4_pct": c4_pct,
                        "grade_ord": grade_ord,
                        "dist": dist,
                        "surf": surf,
                        "jid": e.get("jockey_id") or "",
                        "j_win": j_win_now.get(e.get("jockey_id") or "", 0.0),
                        "won": bool(won),
                    }
                )
                if len(hs["runs"]) > 8:
                    hs["runs"] = hs["runs"][-8:]

            # Jockey update
            jid = e.get("jockey_id") or ""
            if jid:
                ja = self.j_all[jid]
                ja[0] += 1.0
                ja[1] += won
                ja[2] += t3
                ja[3] += exp_w
                ja[4] += exp_t3
                self.j_rec90[jid].append((race_day, won, exp_w))
                jj = self.j_jyo[(jid, jyo)]
                jj[0] += 1.0
                jj[1] += won
                jj[2] += exp_w
                js = self.j_surf[(jid, surf)]
                js[0] += 1.0
                js[1] += won
                js[2] += exp_w

            # Trainer & JxT update
            tid = e.get("trainer_id") or ""
            if tid:
                ta = self.t_all[tid]
                ta[0] += 1.0
                ta[1] += won
                ta[2] += t3
                ta[3] += exp_w
                ta[4] += exp_t3
                self.t_rec90[tid].append((race_day, won, exp_w))
                if jid:
                    jtc = self.jt[(jid, tid)]
                    jtc[0] += 1.0
                    jtc[1] += t3
                    jtc[2] += exp_t3

            # Sire & Damsire update
            sire = e.get("sire_name") or ""
            if sire:
                ss = self.s_surf[(sire, surf)]
                ss[0] += 1.0
                ss[1] += won
                ss[2] += t3
                ss[3] += exp_w
                ss[4] += exp_t3
                sd = self.s_dist[(sire, db)]
                sd[0] += 1.0
                sd[1] += t3
                sd[2] += exp_t3
                sj = self.s_jyo[(sire, jyo)]
                sj[0] += 1.0
                sj[1] += t3
                sj[2] += exp_t3
                if is_heavy:
                    sh = self.s_heavy[sire]
                    sh[0] += 1.0
                    sh[1] += t3
                    sh[2] += exp_t3
                if grade_ord == 0:
                    sdb = self.s_debut[sire]
                    sdb[0] += 1.0
                    sdb[1] += won
                    sdb[2] += exp_w
            dsire = e.get("damsire_name") or ""
            if dsire:
                dss = self.ds_surf[(dsire, surf)]
                dss[0] += 1.0
                dss[1] += t3
                dss[2] += exp_t3

        # Update causal par time AFTER computing speed indices (use top-3 average time!)
        top3_times = [e["time_sec"] for e in starters if e["finish"] <= 3 and e["time_sec"] is not None]
        if top3_times and surf != 2:
            avg_top3 = sum(top3_times) / len(top3_times)
            pt_row = self.par_time[pk]
            pt_row[0] += avg_top3
            pt_row[1] += 1.0
            ps_row = self.par_surf_dist[(surf, dist)]
            ps_row[0] += avg_top3
            ps_row[1] += 1.0


def build_race_features(
    race_ctx: list[float],
    entries: list[list],
    snaps: list[dict],
    live_weight: bool,
) -> np.ndarray:
    """Pure deterministic 73-feature tensor builder — MUST match jra/race-model.mjs bit-for-bit (<1e-9)!

    race_ctx = [surf_code, dist, cond_code, grade_ord, gate_b0, gate_b1, gate_b2, style_b0, style_b1]
    entry[i] = [umaban, waku, sex_code, age, wt, alw, blk, is_ritto, hw, hwd]
    """
    n = len(entries)
    surf_code = int(race_ctx[0])
    dist = float(race_ctx[1] or 1600)
    cond_code = int(race_ctx[2])
    grade_ord = float(race_ctx[3])
    gb0, gb1, gb2 = float(race_ctx[4]), float(race_ctx[5]), float(race_ctx[6])
    sb0, sb1 = float(race_ctx[7]), float(race_ctx[8])

    is_turf = 1.0 if surf_code == 0 else 0.0
    is_dirt = 1.0 if surf_code == 1 else 0.0
    is_short_turf = 1.0 if (surf_code == 0 and dist <= 1400.0) else 0.0
    track_heavy = COND_HEAVY[cond_code] if 0 <= cond_code <= 3 else 0.0
    log_inv_n = math.log(1.0 / max(1, n))

    wts = [float(e[4]) if e[4] is not None else 56.0 for e in entries]
    mean_wt = sum(wts) / n

    h_top3s = [float(sn["h"][2]) for sn in snaps]
    h_speeds = [float(sn["h"][9]) for sn in snaps]
    h_margins = [float(sn["h"][6]) for sn in snaps]
    h_l3s = [float(sn["h"][8]) for sn in snaps]
    j_wins = [float(sn["j"][0]) for sn in snaps]
    front_rates = [float(sn["h"][11]) for sn in snaps]

    mean_h_t3 = sum(h_top3s) / n
    mean_sp = sum(h_speeds) / n
    mean_mg = sum(h_margins) / n
    mean_l3 = sum(h_l3s) / n
    mean_jw = sum(j_wins) / n
    n_front = sum(front_rates)

    # Sort order of umaban for normalized gate_pct
    order_idx = sorted(range(n), key=lambda k: entries[k][0])
    gate_rank = [0] * n
    for pos, k in enumerate(order_idx):
        gate_rank[k] = pos

    X = np.zeros((n, N_FEATURES), dtype=np.float64)
    for i in range(n):
        e = entries[i]
        sn = snaps[i]
        h, tr, j, t, s = sn["h"], sn["tr"], sn["j"], sn["t"], sn["s"]

        gp = gate_rank[i] / max(1.0, n - 1.0)
        waku = int(e[1] or 0)
        is_inner = 1.0 if (1 <= waku <= 2) else 0.0
        is_outer = 1.0 if (waku >= 7) else 0.0
        c_gb = gb0 if gp < 0.34 else (gb1 if gp < 0.67 else gb2)

        starts = float(h[0])
        is_debut = 1.0 if starts <= 0.0 else 0.0
        days = tr[0]
        if days is None:
            days_log = 0.0
            is_rento = is_layoff = is_fresh = 0.0
        else:
            d_val = float(days)
            days_log = (math.log1p(min(d_val, 365.0)) - 3.5) / 1.2
            is_rento = 1.0 if d_val <= 10.0 else 0.0
            is_layoff = 1.0 if d_val >= 90.0 else 0.0
            is_fresh = 1.0 if (14.0 <= d_val <= 45.0) else 0.0

        age_val = float(e[3] or 4)
        age_z = (min(age_val, 9.0) - 3.5) / 1.5

        hw = e[8]
        hwd = e[9]
        if live_weight and hw is not None and 340 <= hw <= 640:
            hw_z = (float(hw) - 475.0) / 30.0
            hw_dirt = hw_z * is_dirt
            if hwd is not None:
                c_hwd = max(-24.0, min(24.0, float(hwd))) / 10.0
                hwd_val = c_hwd
                hwd_abs = abs(c_hwd)
            else:
                hwd_val = 0.0
                hwd_abs = 0.0
        else:
            hw_z = hw_dirt = hwd_val = hwd_abs = 0.0

        # Max of others for top3 & speed
        other_t3 = max((h_top3s[k] for k in range(n) if k != i), default=0.0)
        other_sp = max((h_speeds[k] for k in range(n) if k != i), default=0.0)

        run_style = float(h[10])
        front_rate = float(h[11])

        row = X[i]
        row[0] = gp
        row[1] = gp * gp
        row[2] = is_inner
        row[3] = is_outer
        row[4] = gp * is_dirt
        row[5] = gp * is_short_turf
        row[6] = c_gb
        row[7] = log_inv_n
        row[8] = track_heavy

        row[9] = math.log1p(starts) / 3.0
        row[10] = is_debut
        row[11] = float(h[1])
        row[12] = float(h[2])
        row[13] = float(h[3])
        row[14] = float(h[4])
        row[15] = float(h[5])
        row[16] = float(h[4]) - float(h[3])
        row[17] = float(h[6])
        row[18] = float(h[7])
        row[19] = float(h[8])
        row[20] = float(h[9])
        row[21] = float(h[12])
        row[22] = float(h[13])
        row[23] = float(h[14])
        row[24] = float(h[15]) * track_heavy

        row[25] = days_log
        row[26] = is_rento
        row[27] = is_layoff
        row[28] = is_fresh
        row[29] = (grade_ord - float(tr[1])) / 2.0
        row[30] = (float(tr[1]) - 2.0) / 3.0
        row[31] = (dist - float(tr[2])) / 400.0
        row[32] = float(tr[3])
        row[33] = float(tr[4])

        row[34] = float(j[0])
        row[35] = float(j[1])
        row[36] = float(j[2])
        row[37] = float(j[3])
        row[38] = float(j[4])
        row[39] = (float(j[0]) - float(tr[5])) if starts > 0.0 else 0.0
        row[40] = float(t[0])
        row[41] = float(t[1])
        row[42] = float(t[2])
        row[43] = float(t[3])

        row[44] = float(s[0])
        row[45] = float(s[1])
        row[46] = float(s[2])
        row[47] = float(s[3])
        row[48] = float(s[4]) * track_heavy
        row[49] = float(s[5]) * is_debut
        row[50] = float(s[6])

        row[51] = 1.0 if int(e[2]) == 1 else 0.0
        row[52] = 1.0 if int(e[2]) == 2 else 0.0
        row[53] = age_z
        row[54] = age_z * age_z
        row[55] = (wts[i] - mean_wt) / 2.0
        row[56] = float(e[5] or 0) / 3.0
        row[57] = float(e[6] or 0)
        row[58] = float(e[7] or 0)

        row[59] = hw_z
        row[60] = hw_dirt
        row[61] = hwd_val
        row[62] = hwd_abs

        row[63] = h_top3s[i] - mean_h_t3
        row[64] = h_top3s[i] - other_t3
        row[65] = h_speeds[i] - mean_sp
        row[66] = h_speeds[i] - other_sp
        row[67] = h_margins[i] - mean_mg
        row[68] = h_l3s[i] - mean_l3
        row[69] = j_wins[i] - mean_jw
        row[70] = front_rate * (n_front - 2.5)
        row[71] = (1.0 - run_style) * sb0 + run_style * sb1
        row[72] = float(tr[6])

    return X


def load_races_from_db(db_path: Path) -> list[tuple[dict, list[dict]]]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    horses_map = {
        r["horse_id"]: (r["sire_name"] or "", r["damsire_name"] or "")
        for r in con.execute("SELECT horse_id, sire_name, damsire_name FROM horses")
    }
    trainers_map = {
        r["trainer_id"]: (r["stable"] or "")
        for r in con.execute("SELECT trainer_id, stable FROM trainers")
    }
    races_rows = [
        dict(r) for r in con.execute("SELECT * FROM races ORDER BY race_date ASC, race_id ASC")
    ]
    ents_by_race: dict[str, list[dict]] = defaultdict(list)
    for r in con.execute("SELECT * FROM entries ORDER BY race_id ASC, umaban ASC"):
        d = dict(r)
        sire, dsire = horses_map.get(d["horse_id"], ("", ""))
        d["sire_name"] = sire
        d["damsire_name"] = dsire
        d["stable"] = trainers_map.get(d["trainer_id"], "")
        ents_by_race[d["race_id"]].append(d)
    con.close()

    out = []
    for race in races_rows:
        ents = [e for e in ents_by_race.get(race["race_id"], []) if e["finish"] is not None]
        if len(ents) >= 5:
            out.append((race, ents))
    return out


def build_latest_snapshots(db_path: Path, before_date: str | None = None):
    """Run causal walk-forward replay strictly before before_date and return snapshot callable."""
    races = load_races_from_db(db_path)
    wf = WalkForwardState()
    for race, ents in races:
        if before_date and race["race_date"] >= before_date:
            continue
        rday = date.fromisoformat(race["race_date"]).toordinal()
        wf.update_race(race, ents, rday)

    def _snap_entry(entry: dict, hdr: dict) -> dict:
        rday = date.fromisoformat(hdr["race_date"]).toordinal()
        surf = SURF_MAP.get(hdr["surface"], 0)
        dist = hdr["distance"] or 1600
        gord = GRADE_MAP.get(hdr["grade"], 2)
        return wf.snapshot_horse(entry, rday, hdr["jyo"], surf, dist, gord)

    return _snap_entry


# ---------- Compact Pure-JS Tree Serialization & Evaluation ----------
def _serialize_lgb_trees(booster: lgb.Booster, scale: float = 1.0) -> list[list]:
    dump = booster.dump_model()
    trees = []
    for tree_info in dump["tree_info"]:
        root = tree_info["tree_structure"]
        feat, thresh, left, right, vals = [], [], [], [], []

        def walk(node: dict) -> int:
            if "leaf_value" in node:
                idx = len(vals)
                vals.append(round(float(node["leaf_value"]) * scale, 6))
                return -idx - 1
            idx = len(feat)
            feat.append(int(node["split_feature"]))
            thresh.append(round(float(node["threshold"]), 6))
            left.append(0)
            right.append(0)
            l_id = walk(node["left_child"])
            r_id = walk(node["right_child"])
            left[idx] = l_id
            right[idx] = r_id
            return idx

        walk(root)
        trees.append([feat, thresh, left, right, vals])
    return trees


def eval_trees_batch(trees: list[list], X: np.ndarray) -> np.ndarray:
    out = np.zeros(len(X), dtype=np.float64)
    if not trees:
        return out
    for feat, thresh, left, right, vals in trees:
        nodes = np.zeros(len(X), dtype=np.int64)
        active = np.ones(len(X), dtype=bool)
        while active.any():
            idx = np.where(active)[0]
            cur = nodes[idx]
            f_idx = np.array([feat[c] for c in cur])
            th = np.array([thresh[c] for c in cur])
            go_left = X[idx, f_idx] <= th
            nxt = np.where(go_left, [left[c] for c in cur], [right[c] for c in cur])
            nodes[idx] = nxt
            done_mask = nxt < 0
            if done_mask.any():
                d_idx = idx[done_mask]
                out[d_idx] += np.array([vals[-int(n) - 1] for n in nxt[done_mask]])
                active[d_idx] = False
    return out


# ---------- Variable-Field-Size Conditional Logit + Residual Softmax GBDT ----------
def _pack_variable_races(race_X_list: list[np.ndarray], winners: list[int]):
    """Pack variable-N races into padded 3D tensor (R, max_N, F) + valid mask (R, max_N)."""
    n_r = len(race_X_list)
    max_n = max(len(x) for x in race_X_list)
    n_f = race_X_list[0].shape[1]
    X_pad = np.zeros((n_r, max_n, n_f), dtype=np.float64)
    mask = np.zeros((n_r, max_n), dtype=bool)
    for r, x in enumerate(race_X_list):
        k = len(x)
        X_pad[r, :k] = x
        mask[r, :k] = True
    return X_pad, mask, np.asarray(winners, dtype=np.int64)


def fit_cond_logit(
    tr_X: np.ndarray, tr_mask: np.ndarray, tr_y: np.ndarray,
    cal_X: np.ndarray, cal_mask: np.ndarray, cal_y: np.ndarray,
    feat_idx: list[int] | None = None,
    l2_grid: tuple[float, ...] = (0.002, 0.008, 0.025, 0.08),
) -> tuple[np.ndarray, float]:
    """Fit variable-N Softmax Conditional Logit with L2 selection + temperature calibration."""
    if feat_idx is not None:
        tr_sub = tr_X[:, :, feat_idx]
        cal_sub = cal_X[:, :, feat_idx]
    else:
        tr_sub, cal_sub = tr_X, cal_X
    n_r, _, n_f = tr_sub.shape
    rows = np.arange(n_r)
    crows = np.arange(len(cal_sub))

    best = None
    for reg in l2_grid:
        def obj(w):
            logits = np.where(tr_mask, tr_sub @ w, -np.inf)
            lse = logsumexp(logits, axis=1)
            probs = np.exp(logits - lse[:, None])
            probs = np.where(tr_mask, probs, 0.0)
            probs[rows, tr_y] -= 1.0
            loss = float(np.mean(lse - logits[rows, tr_y])) + reg * float(w @ w)
            grad = np.einsum("rn,rnf->f", probs, tr_sub) / n_r + 2.0 * reg * w
            return loss, grad

        fit = minimize(obj, np.zeros(n_f), jac=True, method="L-BFGS-B", options={"ftol": 1e-10, "maxiter": 350})
        cal_logits = np.where(cal_mask, cal_sub @ fit.x, -np.inf)
        cal_lse = logsumexp(cal_logits, axis=1)
        cal_ll = float(np.mean(cal_lse - cal_logits[crows, cal_y]))
        if best is None or cal_ll < best[0]:
            best = (cal_ll, fit.x, cal_logits)

    _, w_best, cal_logits = best
    actual = cal_logits[crows, cal_y]
    scale = minimize_scalar(
        lambda t: float(np.mean(logsumexp(t * cal_logits, axis=1) - t * actual)),
        bounds=(0.4, 1.8),
        method="bounded",
    ).x
    w_full = np.zeros(tr_X.shape[2], dtype=np.float64)
    if feat_idx is not None:
        w_full[feat_idx] = scale * w_best
    else:
        w_full = scale * w_best
    return np.round(w_full, 8), float(scale)


def fit_binary_logit(
    X_flat: np.ndarray, y_flat: np.ndarray,
    cal_X_flat: np.ndarray, cal_y_flat: np.ndarray,
    l2: float = 0.003,
) -> tuple[float, np.ndarray]:
    """Fit binary logistic head for auxiliary Top-2 / Top-3 scoring."""
    n, f = X_flat.shape

    def obj(params):
        b, w = params[0], params[1:]
        z = b + X_flat @ w
        p = expit(z)
        loss = float(np.mean(np.logaddexp(0.0, z) - y_flat * z)) + l2 * float(w @ w)
        diff = (p - y_flat) / n
        grad = np.empty(f + 1, dtype=np.float64)
        grad[0] = float(np.sum(diff))
        grad[1:] = X_flat.T @ diff + 2.0 * l2 * w
        return loss, grad

    fit = minimize(obj, np.zeros(f + 1), jac=True, method="L-BFGS-B", options={"ftol": 1e-9, "maxiter": 250})
    b, w = fit.x[0], fit.x[1:]
    # Calibrate on cal split
    cz = b + cal_X_flat @ w
    t = minimize_scalar(
        lambda s: float(np.mean(np.logaddexp(0.0, s * cz) - cal_y_flat * (s * cz))),
        bounds=(0.5, 1.5),
        method="bounded",
    ).x
    return round(float(t * b), 8), np.round(t * w, 8)


def fit_residual_softmax_gbdt(
    tr_X_list: list[np.ndarray], tr_y: list[int], tr_init_list: list[np.ndarray],
    cal_X_list: list[np.ndarray], cal_y: list[int], cal_init_list: list[np.ndarray],
    params: dict,
) -> tuple[list[list], float]:
    """Fit compact depth-3 Residual Softmax LightGBM on exact variable-N race softmax cross-entropy."""
    tr_sizes = [len(x) for x in tr_X_list]
    cal_sizes = [len(x) for x in cal_X_list]
    tr_X = np.vstack(tr_X_list)
    cal_X = np.vstack(cal_X_list)
    tr_init = np.concatenate(tr_init_list)
    cal_init = np.concatenate(cal_init_list)

    tr_y_flat = np.zeros(len(tr_X), dtype=np.float64)
    off = 0
    for sz, wy in zip(tr_sizes, tr_y):
        tr_y_flat[off + wy] = 1.0
        off += sz

    cal_y_flat = np.zeros(len(cal_X), dtype=np.float64)
    off = 0
    for sz, wy in zip(cal_sizes, cal_y):
        cal_y_flat[off + wy] = 1.0
        off += sz

    def _race_softmax_grad(preds, dataset):
        sizes = dataset._race_sizes
        y = dataset.get_label()
        grad = np.empty_like(preds)
        hess = np.empty_like(preds)
        o = 0
        for sz in sizes:
            sl = preds[o : o + sz]
            m = np.max(sl)
            e = np.exp(sl - m)
            p = e / np.sum(e)
            grad[o : o + sz] = p - y[o : o + sz]
            hess[o : o + sz] = np.maximum(p * (1.0 - p), 1e-6)
            o += sz
        return grad, hess

    def _race_softmax_eval(preds, dataset):
        sizes = dataset._race_sizes
        wy_list = dataset._race_winners
        o = 0
        tot = 0.0
        for sz, wy in zip(sizes, wy_list):
            sl = preds[o : o + sz]
            m = np.max(sl)
            lse = m + math.log(float(np.sum(np.exp(sl - m))))
            tot += lse - float(sl[wy])
            o += sz
        return "race_ll", tot / len(sizes), False

    dtr = lgb.Dataset(tr_X, label=tr_y_flat, init_score=tr_init, free_raw_data=False)
    dtr._race_sizes = tr_sizes
    dtr._race_winners = tr_y
    dca = lgb.Dataset(cal_X, label=cal_y_flat, init_score=cal_init, reference=dtr, free_raw_data=False)
    dca._race_sizes = cal_sizes
    dca._race_winners = cal_y

    lgb_params = {
        "objective": _race_softmax_grad,
        "boosting_type": "gbdt",
        "max_depth": params.get("max_depth", 3),
        "num_leaves": params.get("num_leaves", 7),
        "learning_rate": params.get("lr", 0.04),
        "min_child_samples": params.get("min_child", 120),
        "subsample": 0.8,
        "subsample_freq": 1,
        "colsample_bytree": params.get("colsample", 0.7),
        "reg_alpha": params.get("reg_alpha", 2.0),
        "reg_lambda": params.get("reg_lambda", 25.0),
        "verbose": -1,
        "n_jobs": 4,
        "seed": 42,
    }

    booster = lgb.train(
        lgb_params,
        dtr,
        num_boost_round=params.get("max_rounds", 120),
        valid_sets=[dca],
        feval=_race_softmax_eval,
        callbacks=[lgb.early_stopping(20, verbose=False)],
    )

    # Calibrate residual weight alpha on cal split!
    raw_trees = _serialize_lgb_trees(booster, scale=1.0)
    cal_res = eval_trees_batch(raw_trees, cal_X)

    def cal_ll_alpha(a: float) -> float:
        o = 0
        tot = 0.0
        for sz, wy in zip(cal_sizes, cal_y):
            sl = cal_init[o : o + sz] + a * cal_res[o : o + sz]
            m = np.max(sl)
            lse = m + math.log(float(np.sum(np.exp(sl - m))))
            tot += lse - float(sl[wy])
            o += sz
        return tot / len(cal_sizes)

    alpha = minimize_scalar(cal_ll_alpha, bounds=(0.0, 1.5), method="bounded").x
    if alpha < 0.03:
        return [], 0.0
    trees = _serialize_lgb_trees(booster, scale=float(alpha))
    return trees, round(float(alpha), 5)


# ---------- Evaluation Metrics ----------
def binary_auc(y: np.ndarray, p: np.ndarray) -> float:
    pos = y == 1
    n_pos = int(pos.sum())
    n_neg = len(y) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    order = np.argsort(p, kind="mergesort")
    ranks = np.empty(len(p), dtype=np.float64)
    ranks[order] = np.arange(1, len(p) + 1)
    # Handle ties accurately
    sp = p[order]
    i = 0
    while i < len(sp):
        j = i + 1
        while j < len(sp) and sp[j] == sp[i]:
            j += 1
        if j - i > 1:
            avg_r = 0.5 * (i + 1 + j)
            ranks[order[i:j]] = avg_r
        i = j
    return float((ranks[pos].sum() - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg))


def expected_cal_error(y: np.ndarray, p: np.ndarray, bins: int = 12) -> float:
    edges = np.linspace(0.0, 1.0, bins + 1)
    ece = 0.0
    n = len(y)
    for lo, hi in zip(edges, edges[1:]):
        m = (p >= lo) & (p < hi if hi < 1.0 else p <= hi)
        if m.any():
            ece += (m.sum() / n) * abs(float(p[m].mean()) - float(y[m].mean()))
    return float(ece)


def evaluate_win_predictions(races_meta: list[dict], probs_list: list[np.ndarray]) -> dict:
    race_lls = []
    top1_hits = []
    top3_hits = []  # winner in model's top 3 picks
    all_p = []
    all_y = []
    roi_bet = 0.0
    roi_ret = 0.0

    for meta, probs in zip(races_meta, probs_list):
        wy = meta["winner_idx"]
        race_lls.append(-math.log(max(1e-12, float(probs[wy]))))
        order = np.argsort(-probs, kind="stable")
        top1_hits.append(1.0 if int(order[0]) == wy else 0.0)
        top3_hits.append(1.0 if wy in order[:3] else 0.0)

        y = np.zeros(len(probs), dtype=np.float64)
        y[wy] = 1.0
        all_p.append(probs)
        all_y.append(y)

        # Flat win bet on Top-1 pick (if winner odds known)
        roi_bet += 100.0
        if int(order[0]) == wy and meta.get("win_pay"):
            roi_ret += float(meta["win_pay"])

    p_flat = np.concatenate(all_p)
    y_flat = np.concatenate(all_y)
    brier = float(np.mean((p_flat - y_flat) ** 2))
    bin_ll = float(np.mean(-(y_flat * np.log(np.clip(p_flat, 1e-12, 1.0)) + (1 - y_flat) * np.log(np.clip(1 - p_flat, 1e-12, 1.0)))))
    return {
        "n_races": len(races_meta),
        "race_ll": round(float(np.mean(race_lls)), 5),
        "log_loss": round(bin_ll, 5),
        "brier": round(brier, 5),
        "auc": round(binary_auc(y_flat, p_flat), 5),
        "ece": round(expected_cal_error(y_flat, p_flat), 5),
        "top1_hit": round(float(np.mean(top1_hits)), 5),
        "top3_contains_winner": round(float(np.mean(top3_hits)), 5),
        "top1_win_roi": round(roi_ret / max(1.0, roi_bet), 4),
    }


def predict_race_win(X: np.ndarray, w: np.ndarray, trees: list[list]) -> tuple[np.ndarray, np.ndarray]:
    logits = X @ w
    if trees:
        logits = logits + eval_trees_batch(trees, X)
    logits = logits - float(np.mean(logits))
    m = float(np.max(logits))
    e = np.exp(logits - m)
    return logits, e / float(np.sum(e))


def run_training(db_path: Path, work_dir: Path, test_days: int, cal_days: int, champion_eval: Path | None):
    work_dir.mkdir(parents=True, exist_ok=True)
    races = load_races_from_db(db_path)
    if len(races) < 300:
        raise RuntimeError(f"Need at least 300 races to train, found {len(races)}")

    all_dates = sorted({r["race_date"] for r, _ in races})
    max_date = date.fromisoformat(all_dates[-1])
    min_date = date.fromisoformat(all_dates[0])
    test_cutoff = (max_date - timedelta(days=test_days)).isoformat()
    cal_cutoff = (max_date - timedelta(days=test_days + cal_days)).isoformat()
    warmup_cutoff = (min_date + timedelta(days=min(75, max(20, (max_date - min_date).days // 6)))).isoformat()

    print(
        f"Walk-forward replay: {len(races):,} races ({all_dates[0]}..{all_dates[-1]}) | "
        f"warmup<{warmup_cutoff} | cal>={cal_cutoff} | test>={test_cutoff}",
        flush=True,
    )

    wf = WalkForwardState()
    dataset = []  # list of dicts per race after warmup

    rng = np.random.default_rng(20261205)

    for race, ents in races:
        rdate = race["race_date"]
        rday = date.fromisoformat(rdate).toordinal()
        surf = SURF_MAP.get(race["surface"], 0)
        dist = race["distance"] or 1600
        db = dist_band(dist)
        cond_code = COND_MAP.get(race["track_cond"], 0)
        grade_ord = GRADE_MAP.get(race["grade"], 2)

        # Build strictly causal features BEFORE updating state!
        if rdate >= warmup_cutoff:
            gb, sb = wf.get_course_biases(race["jyo"], surf, db)
            race_ctx = [surf, dist, cond_code, grade_ord, gb[0], gb[1], gb[2], sb[0], sb[1]]
            raw_entries = []
            snaps = []
            winner_idx = None
            order = []
            fin_list = []

            for idx, e in enumerate(ents):
                sn = wf.snapshot_horse(e, rday, race["jyo"], surf, dist, grade_ord)
                snaps.append(sn)
                raw_entries.append([
                    int(e["umaban"]),
                    int(e["waku"] or 0),
                    SEX_MAP.get(e["sex"], 0),
                    int(e["age"] or 4),
                    float(e["weight_carried"]) if e["weight_carried"] is not None else 56.0,
                    int(e["allowance"] or 0),
                    int(e["blinker"] or 0),
                    1 if e.get("stable") == "栗東" else 0,
                    e["horse_weight"],
                    e["weight_diff"],
                ])
                fin_list.append((e["finish"], idx))
                if e["finish"] == 1 and winner_idx is None:
                    winner_idx = idx

            fin_list.sort(key=lambda x: (x[0], x[1]))
            order = [idx for _, idx in fin_list[:3]]
            if winner_idx is not None and len(order) >= 3:
                X_pre = build_race_features(race_ctx, raw_entries, snaps, live_weight=False)
                # Deterministic 15% weight masking on train races so live model stays robust when weights are missing
                mask_hw = (rdate < cal_cutoff) and (rng.random() < 0.15)
                X_live = build_race_features(race_ctx, raw_entries, snaps, live_weight=(not mask_hw))

                # Extract official single win payout for flat-bet ROI evaluation (never ML feature!)
                win_pay = None
                try:
                    p_json = json.loads(race["payload"])
                    for wp in (p_json.get("payouts") or {}).get("単勝") or []:
                        if wp["c"].isdigit() and int(wp["c"]) == ents[winner_idx]["umaban"]:
                            win_pay = wp["p"]
                            break
                except Exception:
                    pass

                # Market odds popularity benchmark (strictly benchmark only!)
                pops = [e["pop"] if e["pop"] is not None else 99 for e in ents]
                fav_idx = int(np.argmin(pops))

                dataset.append(
                    {
                        "race_id": race["race_id"],
                        "race_date": rdate,
                        "jyo": race["jyo"],
                        "n": len(ents),
                        "race_ctx": race_ctx,
                        "entries": raw_entries,
                        "snaps": snaps,
                        "X_pre": X_pre,
                        "X_live": X_live,
                        "winner_idx": winner_idx,
                        "order": order,
                        "win_pay": win_pay,
                        "fav_hit": 1.0 if fav_idx == winner_idx else 0.0,
                    }
                )

        # Update causal walk-forward state AFTER generating features
        wf.update_race(race, ents, rday)

    tr_races = [d for d in dataset if d["race_date"] < cal_cutoff]
    cal_races = [d for d in dataset if cal_cutoff <= d["race_date"] < test_cutoff]
    te_races = [d for d in dataset if d["race_date"] >= test_cutoff]
    print(f"Split: train={len(tr_races):,}R | cal={len(cal_races):,}R | frozen_test={len(te_races):,}R", flush=True)

    # Pack arrays for fast optimization
    tr_Xp, tr_m, tr_y = _pack_variable_races([d["X_pre"] for d in tr_races], [d["winner_idx"] for d in tr_races])
    ca_Xp, ca_m, ca_y = _pack_variable_races([d["X_pre"] for d in cal_races], [d["winner_idx"] for d in cal_races])
    tr_Xl, _, _ = _pack_variable_races([d["X_live"] for d in tr_races], [d["winner_idx"] for d in tr_races])
    ca_Xl, _, _ = _pack_variable_races([d["X_live"] for d in cal_races], [d["winner_idx"] for d in cal_races])

    # ---------- Ablation Ladder (Zero-Leakage Frozen Test) ----------
    ablation_groups = {
        "baseline_gate": list(range(0, 9)),
        "jockey_trainer_sire": list(range(0, 9)) + list(range(34, 59)),
        "horse_form_speed": list(range(0, 59)) + [72],
        "pre_linear": list(range(0, 59)) + list(range(63, 73)),
        "live_linear": list(range(0, N_FEATURES)),
    }
    ablation_eval = {}
    weights_by_key = {}
    for name, idxs in ablation_groups.items():
        use_live = (name == "live_linear")
        w, _ = fit_cond_logit(
            tr_Xl if use_live else tr_Xp, tr_m, tr_y,
            ca_Xl if use_live else ca_Xp, ca_m, ca_y,
            feat_idx=idxs,
        )
        weights_by_key[name] = w
        te_probs = [predict_race_win(d["X_live"] if use_live else d["X_pre"], w, [])[1] for d in te_races]
        ablation_eval[name] = evaluate_win_predictions(te_races, te_probs)
        print(f"  ablation [{name:20s}]: race_LL={ablation_eval[name]['race_ll']:.5f} AUC={ablation_eval[name]['auc']:.5f} ECE={ablation_eval[name]['ece']*100:.2f}% Top1={ablation_eval[name]['top1_hit']*100:.2f}%", flush=True)

    # ---------- Challenger Evaluation: Residual Softmax LightGBM ----------
    w_pre = weights_by_key["pre_linear"]
    w_live = weights_by_key["live_linear"]

    challenger_specs = [
        ("linear", None),
        ("hybrid_d3", {"max_depth": 3, "num_leaves": 7, "lr": 0.04, "min_child": 140, "reg_lambda": 25.0, "max_rounds": 120}),
        ("hybrid_d3_reg", {"max_depth": 3, "num_leaves": 6, "lr": 0.03, "min_child": 220, "reg_lambda": 45.0, "max_rounds": 120}),
    ]

    def pick_best_engine(mode_name: str, w_lin: np.ndarray, use_live: bool):
        tr_X_list = [d["X_live"] if use_live else d["X_pre"] for d in tr_races]
        ca_X_list = [d["X_live"] if use_live else d["X_pre"] for d in cal_races]
        te_X_list = [d["X_live"] if use_live else d["X_pre"] for d in te_races]
        tr_init = [x @ w_lin for x in tr_X_list]
        ca_init = [x @ w_lin for x in ca_X_list]

        cands = {}
        best_eng = ("linear", [], 0.0, None)
        for eng_name, spec in challenger_specs:
            if spec is None:
                trees, alpha = [], 0.0
            else:
                trees, alpha = fit_residual_softmax_gbdt(
                    tr_X_list, [d["winner_idx"] for d in tr_races], tr_init,
                    ca_X_list, [d["winner_idx"] for d in cal_races], ca_init,
                    spec,
                )
            ca_probs = [predict_race_win(x, w_lin, trees)[1] for x in ca_X_list]
            te_probs = [predict_race_win(x, w_lin, trees)[1] for x in te_X_list]
            ca_m_ev = evaluate_win_predictions(cal_races, ca_probs)
            te_m_ev = evaluate_win_predictions(te_races, te_probs)
            cands[eng_name] = {
                "cal_race_ll": ca_m_ev["race_ll"],
                "test_race_ll": te_m_ev["race_ll"],
                "test_auc": te_m_ev["auc"],
                "test_ece": te_m_ev["ece"],
                "test_top1": te_m_ev["top1_hit"],
                "n_trees": len(trees),
                "alpha": alpha,
            }
            print(
                f"  challenger [{mode_name}/{eng_name:13s}]: cal_LL={ca_m_ev['race_ll']:.5f} "
                f"test_LL={te_m_ev['race_ll']:.5f} AUC={te_m_ev['auc']:.5f} "
                f"Top1={te_m_ev['top1_hit']*100:.2f}% trees={len(trees)}",
                flush=True,
            )
            # Pick engine strictly on CAL race_ll (with tiny parsimony margin 0.0005 for GBDT)
            eff_ll = ca_m_ev["race_ll"] + (0.0005 if trees else 0.0)
            if best_eng[3] is None or eff_ll < best_eng[3]:
                best_eng = (eng_name, trees, alpha, eff_ll)
        return best_eng[0], best_eng[1], best_eng[2], cands

    pre_engine, pre_trees, pre_alpha, pre_cands = pick_best_engine("pre", w_pre, use_live=False)
    live_engine, live_trees, live_alpha, live_cands = pick_best_engine("live", w_live, use_live=True)

    # ---------- Auxiliary Top-2 / Top-3 Binary Heads for Sequential Rank Model ----------
    def fit_aux_heads(use_live: bool):
        tr_Xf = np.vstack([d["X_live"] if use_live else d["X_pre"] for d in tr_races])
        ca_Xf = np.vstack([d["X_live"] if use_live else d["X_pre"] for d in cal_races])
        y2_tr = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:2]).astype(np.float64) for d in tr_races
        ])
        y3_tr = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:3]).astype(np.float64) for d in tr_races
        ])
        y2_ca = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:2]).astype(np.float64) for d in cal_races
        ])
        y3_ca = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:3]).astype(np.float64) for d in cal_races
        ])
        b2, w2 = fit_binary_logit(tr_Xf, y2_tr, ca_Xf, y2_ca)
        b3, w3 = fit_binary_logit(tr_Xf, y3_tr, ca_Xf, y3_ca)
        return (b2, w2), (b3, w3)

    (b2_pre, w2_pre), (b3_pre, w3_pre) = fit_aux_heads(False)
    (b2_live, w2_live), (b3_live, w3_live) = fit_aux_heads(True)

    # ---------- Sequential Pace/Draw Rank Heads (Direct vs Power-Harville) ----------
    def build_rank_items(race_list, w_win, trees, b2, w2, b3, w3, use_live: bool):
        X_list = [d["X_live"] if use_live else d["X_pre"] for d in race_list]
        X_all = np.vstack(X_list)
        lin_all = X_all @ w_win
        if trees:
            lin_all = lin_all + eval_trees_batch(trees, X_all)
        s2_all = b2 + X_all @ w2
        s3_all = b3 + X_all @ w3
        items = []
        off = 0
        for d, X in zip(race_list, X_list):
            k = len(X)
            wl = lin_all[off : off + k]
            wl = wl - float(np.mean(wl))
            m = float(np.max(wl))
            e = np.exp(wl - m)
            wp = e / float(np.sum(e))
            s2 = s2_all[off : off + k]
            s2 = s2 - float(np.mean(s2))
            s3 = s3_all[off : off + k]
            s3 = s3 - float(np.mean(s3))
            off += k
            items.append(
                {
                    "win_logits": wl,
                    "s2": s2,
                    "s3": s3,
                    "win": wp,
                    "gate_pct": X[:, 0],
                    "run_style": np.array([sn["h"][10] for sn in d["snaps"]], dtype=np.float64),
                    "order": d["order"],
                }
            )
        return items

    trca_races = tr_races + cal_races
    cal_mask = np.array([False] * len(tr_races) + [True] * len(cal_races))

    pre_trca_items = build_rank_items(trca_races, w_pre, pre_trees, b2_pre, w2_pre, b3_pre, w3_pre, False)
    live_trca_items = build_rank_items(trca_races, w_live, live_trees, b2_live, w2_live, b3_live, w3_live, True)
    pre_te_items = build_rank_items(te_races, w_pre, pre_trees, b2_pre, w2_pre, b3_pre, w3_pre, False)
    live_te_items = build_rank_items(te_races, w_live, live_trees, b2_live, w2_live, b3_live, w3_live, True)

    pre_dir_h, pre_pow_h = fit_rank_heads(pre_trca_items, cal_mask)
    live_dir_h, live_pow_h = fit_rank_heads(live_trca_items, cal_mask)

    # Evaluate both direct and power-harville on CAL to select active rank method (zero test snooping!)
    cal_slice = slice(len(tr_races), len(trca_races))
    cal_dir_ev = evaluate_rank_heads(live_trca_items[cal_slice], live_dir_h)
    cal_pow_ev = evaluate_rank_heads(live_trca_items[cal_slice], live_pow_h)
    rank_active = "direct" if cal_dir_ev["trifecta_ll"] <= cal_pow_ev["trifecta_ll"] else "power"
    pre_heads = pre_dir_h if rank_active == "direct" else pre_pow_h
    live_heads = live_dir_h if rank_active == "direct" else live_pow_h

    pre_rank_ev = evaluate_rank_heads(pre_te_items, pre_heads)
    live_rank_ev = evaluate_rank_heads(live_te_items, live_heads)
    print(
        f"  rank [{rank_active}]: pre 3T_LL={pre_rank_ev['trifecta_ll']:.4f} TOP15={pre_rank_ev['top15_hit']*100:.2f}% | "
        f"live 3T_LL={live_rank_ev['trifecta_ll']:.4f} TOP15={live_rank_ev['top15_hit']*100:.2f}% TOP30={live_rank_ev['top30_hit']*100:.2f}%",
        flush=True,
    )

    # Final test evaluation for deployed pre & live models
    pre_te_probs = [predict_race_win(d["X_pre"], w_pre, pre_trees)[1] for d in te_races]
    live_te_probs = [predict_race_win(d["X_live"], w_live, live_trees)[1] for d in te_races]
    ablation_eval["pre_deployed"] = evaluate_win_predictions(te_races, pre_te_probs)
    ablation_eval["live_deployed"] = evaluate_win_predictions(te_races, live_te_probs)
    # Market 1st-favorite reference accuracy (for display comparison ONLY!)
    fav_acc = round(float(np.mean([d["fav_hit"] for d in te_races])), 5)

    # Daily test breakdown for Phase 3 Auto-Loop Monitor
    by_day = defaultdict(list)
    for idx, d in enumerate(te_races):
        by_day[d["race_date"]].append(idx)
    daily_test = []
    for dt in sorted(by_day.keys()):
        idxs = by_day[dt]
        sub_r = [te_races[i] for i in idxs]
        sub_pre = [pre_te_probs[i] for i in idxs]
        sub_live = [live_te_probs[i] for i in idxs]
        sub_live_rank = [live_te_items[i] for i in idxs]
        ev_p = evaluate_win_predictions(sub_r, sub_pre)
        ev_l = evaluate_win_predictions(sub_r, sub_live)
        rk_l = evaluate_rank_heads(sub_live_rank, live_heads)
        daily_test.append(
            {
                "date": dt,
                "races": len(sub_r),
                "pre_top1": ev_p["top1_hit"],
                "live_top1": ev_l["top1_hit"],
                "live_top3": ev_l["top3_contains_winner"],
                "live_t15": rk_l["top15_hit"],
                "live_auc": ev_l["auc"],
                "live_race_ll": ev_l["race_ll"],
                "live_3t_ll": rk_l["trifecta_ll"],
            }
        )

    # Champion/Challenger promotion gate
    promoted = True
    promo_reason = "initial_champion"
    if champion_eval and champion_eval.exists():
        try:
            old = json.loads(champion_eval.read_text(encoding="utf-8"))
            old_ll = (old.get("models") or {}).get("live_deployed", {}).get("race_ll")
            new_ll = ablation_eval["live_deployed"]["race_ll"]
            if old_ll is not None and new_ll > old_ll + 0.03:
                promoted = False
                promo_reason = f"kept_champion_guard ({new_ll:.5f} vs {old_ll:.5f})"
            else:
                promo_reason = f"promoted ({new_ll:.5f} vs {old_ll:.5f})" if old_ll else "promoted"
        except Exception:
            promo_reason = "promoted"

    # Build Parity Test Fixtures (10 diverse test races covering N=7..18, turf/dirt, missing/present weight)
    parity_fixtures = []
    pick_idxs = np.linspace(0, len(te_races) - 1, min(10, len(te_races)), dtype=int).tolist()
    for pi in pick_idxs:
        d = te_races[pi]
        for live_flag in (False, True):
            X = build_race_features(d["race_ctx"], d["entries"], d["snaps"], live_weight=live_flag)
            w_u = w_live if live_flag else w_pre
            t_u = live_trees if live_flag else pre_trees
            b2_u, w2_u = (b2_live, w2_live) if live_flag else (b2_pre, w2_pre)
            b3_u, w3_u = (b3_live, w3_live) if live_flag else (b3_pre, w3_pre)
            h_u = live_heads if live_flag else pre_heads

            wl, wp = predict_race_win(X, w_u, t_u)
            s2 = b2_u + X @ w2_u
            s2 = s2 - float(np.mean(s2))
            s3 = b3_u + X @ w3_u
            s3 = s3 - float(np.mean(s3))
            rdist = race_rank_distribution(
                wl, s2, s3, wp, X[:, 0],
                np.array([sn["h"][10] for sn in d["snaps"]], dtype=np.float64),
                h_u,
            )
            tris_top = sorted(rdist["trifecta"], key=lambda x: -x[3])[:5]
            parity_fixtures.append(
                {
                    "race_id": d["race_id"],
                    "live": live_flag,
                    "race_ctx": d["race_ctx"],
                    "entries": d["entries"],
                    "snaps": d["snaps"],
                    "expected": {
                        "win": [round(float(x), 12) for x in rdist["win"]],
                        "top2": [round(float(x), 12) for x in rdist["top2"]],
                        "top3": [round(float(x), 12) for x in rdist["top3"]],
                        "top5_tri": [[a, b, c, round(float(p), 12)] for a, b, c, p in tris_top],
                    },
                }
            )

    as_of = all_dates[-1]
    model_params = {
        "version": MODEL_VERSION,
        "as_of": as_of,
        "features": FEATURE_NAMES,
        "pre": {
            "engine": pre_engine,
            "w": [round(float(x), 8) for x in w_pre],
            "b2": b2_pre,
            "w2": [round(float(x), 8) for x in w2_pre],
            "b3": b3_pre,
            "w3": [round(float(x), 8) for x in w3_pre],
            "trees": pre_trees,
            "rank_heads": pre_heads,
        },
        "live": {
            "engine": live_engine,
            "w": [round(float(x), 8) for x in w_live],
            "b2": b2_live,
            "w2": [round(float(x), 8) for x in w2_live],
            "b3": b3_live,
            "w3": [round(float(x), 8) for x in w3_live],
            "trees": live_trees,
            "rank_heads": live_heads,
        },
        "rank_active": rank_active,
    }

    # DB asset stats for Auto-Loop Monitor
    con = sqlite3.connect(db_path)
    n_tot_races = con.execute("SELECT COUNT(*) FROM races").fetchone()[0]
    n_tot_entries = con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    n_pedigrees = con.execute("SELECT COUNT(*) FROM horses WHERE sire_name != ''").fetchone()[0]
    n_jockeys = con.execute("SELECT COUNT(DISTINCT jockey_id) FROM entries WHERE jockey_id != ''").fetchone()[0]
    con.close()

    model_eval = {
        "model_version": MODEL_VERSION,
        "history": [all_dates[0], all_dates[-1]],
        "train": [tr_races[0]["race_date"], tr_races[-1]["race_date"]],
        "cal": [cal_races[0]["race_date"], cal_races[-1]["race_date"]],
        "test": [te_races[0]["race_date"], te_races[-1]["race_date"]],
        "train_races": len(tr_races) + len(cal_races),
        "test_races": len(te_races),
        "market_fav_top1": fav_acc,
        "models": ablation_eval,
        "ranking": {
            "active": rank_active,
            "pre": pre_rank_ev,
            "live": live_rank_ev,
        },
        "challenger": {
            "pre": pre_cands,
            "live": live_cands,
        },
        "promotion": {
            "promoted": promoted,
            "reason": promo_reason,
            "pre_engine": pre_engine,
            "live_engine": live_engine,
        },
        "assets": {
            "races": n_tot_races,
            "entries": n_tot_entries,
            "pedigrees": n_pedigrees,
            "jockeys": n_jockeys,
        },
        "daily_test": daily_test,
    }

    mp_path = work_dir / "model_params.json"
    ev_path = work_dir / "model_eval.json"
    pf_path = work_dir / "parity.json"
    mp_path.write_text(json.dumps(model_params, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    ev_path.write_text(json.dumps(model_eval, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    pf_path.write_text(json.dumps(parity_fixtures, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    gz_mp = len(gzip.compress(mp_path.read_bytes(), mtime=0))
    print(f"Saved {mp_path} (gzip {gz_mp:,} bytes), {ev_path}, {pf_path} ({len(parity_fixtures)} fixtures)", flush=True)


def run_verify_model(model_path: Path, work_dir: Path):
    """Generate synthetic edge-case parity fixtures for ANY deployed model_params.json (works without SQLite in CI!)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    mp = json.loads(model_path.read_text(encoding="utf-8"))
    rng = np.random.default_rng(777)
    fixtures = []
    for n_h in (8, 12, 16, 18):
        for live_flag in (False, True):
            race_ctx = [
                int(rng.integers(0, 2)),
                int(rng.choice([1200, 1600, 1800, 2000, 2400])),
                int(rng.integers(0, 4)),
                int(rng.integers(0, 9)),
                round(float(rng.normal(0, 0.15)), 4),
                round(float(rng.normal(0, 0.1)), 4),
                round(float(rng.normal(0, 0.15)), 4),
                round(float(rng.normal(0, 0.12)), 4),
                round(float(rng.normal(0, 0.12)), 4),
            ]
            entries = []
            snaps = []
            for u in range(1, n_h + 1):
                waku = min(8, 1 + (u - 1) * 8 // n_h)
                has_w = live_flag and (u % 5 != 0)
                entries.append([
                    u, waku, int(rng.integers(0, 3)), int(rng.integers(2, 8)),
                    float(rng.choice([53.0, 55.0, 56.0, 57.0, 58.0])),
                    int(rng.choice([0, 0, 0, 1, 2, 3])),
                    int(rng.choice([0, 0, 1])),
                    int(rng.integers(0, 2)),
                    int(rng.integers(430, 530)) if has_w else None,
                    int(rng.integers(-14, 15)) if has_w else None,
                ])
                starts = int(rng.choice([0, 2, 6, 14, 25]))
                snaps.append({
                    "h": [
                        starts,
                        *[round(float(rng.normal(0, 0.4)), 4) for _ in range(9)],
                        round(float(rng.uniform(0.1, 0.9)), 4),
                        round(float(rng.uniform(0.05, 0.7)), 4),
                        *[round(float(rng.normal(0, 0.35)), 4) for _ in range(4)],
                    ],
                    "tr": [
                        None if starts == 0 else int(rng.integers(7, 160)),
                        int(rng.integers(0, 8)),
                        int(rng.choice([1200, 1600, 1800, 2000])),
                        int(rng.integers(0, 2)),
                        int(rng.integers(0, 2)),
                        round(float(rng.normal(0, 0.3)), 4),
                        int(rng.integers(0, 2)),
                    ],
                    "j": [round(float(rng.normal(0, 0.35)), 4) for _ in range(5)],
                    "t": [round(float(rng.normal(0, 0.3)), 4) for _ in range(4)],
                    "s": [round(float(rng.normal(0, 0.3)), 4) for _ in range(7)],
                })
            X = build_race_features(race_ctx, entries, snaps, live_weight=live_flag)
            blk = mp["live"] if live_flag else mp["pre"]
            w_u = np.asarray(blk["w"], dtype=np.float64)
            wl, wp = predict_race_win(X, w_u, blk["trees"])
            s2 = float(blk["b2"]) + X @ np.asarray(blk["w2"], dtype=np.float64)
            s2 = s2 - float(np.mean(s2))
            s3 = float(blk["b3"]) + X @ np.asarray(blk["w3"], dtype=np.float64)
            s3 = s3 - float(np.mean(s3))
            rdist = race_rank_distribution(
                wl, s2, s3, wp, X[:, 0],
                np.array([sn["h"][10] for sn in snaps], dtype=np.float64),
                blk["rank_heads"],
            )
            tris_top = sorted(rdist["trifecta"], key=lambda x: -x[3])[:5]
            fixtures.append(
                {
                    "race_id": f"synth_{n_h}_{int(live_flag)}",
                    "live": live_flag,
                    "race_ctx": race_ctx,
                    "entries": entries,
                    "snaps": snaps,
                    "expected": {
                        "win": [round(float(x), 12) for x in rdist["win"]],
                        "top2": [round(float(x), 12) for x in rdist["top2"]],
                        "top3": [round(float(x), 12) for x in rdist["top3"]],
                        "top5_tri": [[a, b, c, round(float(p), 12)] for a, b, c, p in tris_top],
                    },
                }
            )
    pf = work_dir / "parity.json"
    pf.write_text(json.dumps(fixtures, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {len(fixtures)} synthetic parity fixtures to {pf}", flush=True)


def main():
    cli = argparse.ArgumentParser(description="Train JRA zero-leakage CondLogit + Residual GBDT + Rank models")
    cli.add_argument("--db", default=".work/jra_history.sqlite", type=Path)
    cli.add_argument("--work", default=".work/jra", type=Path)
    cli.add_argument("--test-days", default=75, type=int)
    cli.add_argument("--cal-days", default=45, type=int)
    cli.add_argument("--champion-eval", default=None, type=Path)
    cli.add_argument("--verify-model", default=None, type=Path)
    args = cli.parse_args()
    if args.verify_model:
        run_verify_model(args.verify_model, args.work)
    else:
        run_training(args.db, args.work, args.test_days, args.cal_days, args.champion_eval)


if __name__ == "__main__":
    main()
