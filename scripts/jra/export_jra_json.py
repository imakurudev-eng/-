#!/usr/bin/env python3
"""Export compact web-ready JRA JSON assets (< 500 KiB gzipped each) for TURFRATE."""
from __future__ import annotations

import argparse
import gzip
import json
import shutil
import sqlite3
import sys
import zlib
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_jra import JYO_MAP
from train_jra import (
    COND_MAP,
    GRADE_MAP,
    SEX_MAP,
    SURF_MAP,
    WalkForwardState,
    _eb_logit,
    _rec_rate_logit,
    dist_band,
    load_races_from_db,
    causal_races,
)

COURSE_NOTES = {
    "01": ("右", "平坦・洋芝の大回りコーナー。持続力と先行力が鍵"),
    "02": ("右", "直線262mとJRA最短・洋芝タフ馬場。逃げ先行圧倒的"),
    "03": ("右", "小回りスパイラルカーブ。捲りと内枠先行が活きる波乱場"),
    "04": ("左", "直線659m（外回り）・直線1000m名物。外枠＆決め手勝負"),
    "05": ("左", "直線525m＋緩やかな坂。上がり3Fの瞬発力と実力通り決着"),
    "06": ("右", "直線310m＋急坂2.2m。立ち回りの上手さとパワー先行有利"),
    "07": ("左", "直線412m＋急坂。ダートは外枠・差しも決まるタフコース"),
    "08": ("右", "淀の坂（3角下り）＋平坦直線。内回り先行・外回り瞬発力"),
    "09": ("右", "直線急坂＋外回り474m。底力と高速上がりの総合力勝負"),
    "10": ("右", "平坦小回り・高速決着。内枠先行とハイペース差しが交錯"),
}


def write_compact_json(path: Path, obj) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.write_bytes(raw)
    gz = len(gzip.compress(raw, mtime=0))
    print(f"Wrote {path} (raw {len(raw):,} B, gzip {gz:,} B)", flush=True)
    if gz > 500 * 1024:
        print(f"WARNING: {path} exceeds 500 KiB gzipped ({gz:,} B)!", flush=True)
    return gz


def classify_style(c4_pos: int | None, n: int) -> int:
    """0=逃げ, 1=先行, 2=差し, 3=追込"""
    if c4_pos is None or n <= 1:
        return 1
    pct = (c4_pos - 1.0) / (n - 1.0)
    if c4_pos <= 2 and pct <= 0.14:
        return 0
    if pct <= 0.38:
        return 1
    if pct <= 0.72:
        return 2
    return 3


def observed_stables(db_path: Path) -> dict[str, str]:
    """Trainer affiliations printed on the official racecards, the latest card winning.

    The `trainers` table says 美浦 for every trainer. It feeds training, so it is left alone here.
    """
    with closing(sqlite3.connect(db_path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pre_race_snapshots'").fetchone():
            return {}
        cards = db.execute("SELECT payload_gz FROM pre_race_snapshots WHERE source='jra_denma' "
                           "ORDER BY race_date, fetched_at")
        return {e[4]: e[10] for (raw,) in cards for e in json.loads(zlib.decompress(raw))["entries"]
                if e[4] and e[10]}


def export_all(db_path: Path, work_dir: Path, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Promote or keep Champion model_params.json & model_eval.json
    eval_src = work_dir / "model_eval.json"
    mp_src = work_dir / "model_params.json"
    if not eval_src.exists() or not mp_src.exists():
        raise FileNotFoundError(f"Missing trained artifacts in {work_dir}")
    eval_report = json.loads(eval_src.read_text(encoding="utf-8"))
    promoted = bool((eval_report.get("promotion") or {}).get("promoted", True))

    dst_mp = out_dir / "model_params.json"
    dst_ev = out_dir / "model_eval.json"
    if promoted or not dst_mp.exists():
        shutil.copy2(mp_src, dst_mp)
        shutil.copy2(eval_src, dst_ev)
        print(f"Deployed model_params.json & model_eval.json (promoted={promoted})", flush=True)
    else:
        print("Kept existing Champion model_params.json & model_eval.json (promotion guard active)", flush=True)

    deployed_mp = json.loads(dst_mp.read_text(encoding="utf-8"))
    model_as_of = deployed_mp.get("as_of")

    # 2. Replay full walk-forward history for exact latest snapshots & descriptive aggregates
    races = load_races_from_db(db_path)
    stables = observed_stables(db_path)
    for _, ents in races:
        for e in ents:
            e["stable"] = stables.get(e["trainer_id"], "")  # unknown stays blank
    wf = WalkForwardState()

    # Aggregators
    c_stats = {
        jyo: {
            "n_races": 0, "turf_n": 0, "dirt_n": 0,
            "waku_n": [0] * 8, "waku_w": [0] * 8, "waku_t3": [0] * 8,
            "tw_n": [0] * 8, "tw_w": [0] * 8, "dw_n": [0] * 8, "dw_w": [0] * 8,
            "style_w": [0] * 4, "style_tot": 0,
            "pays_3t": [], "manshu": 0, "manba100": 0, "fav1_w": 0, "fav1_n": 0,
        }
        for jyo in JYO_MAP
    }

    j_agg = defaultdict(lambda: {
        "name": "", "n": 0, "w": 0, "t2": 0, "t3": 0,
        "surf": [[0, 0, 0], [0, 0, 0], [0, 0, 0]],  # [n, w, t3]
        "dist": [[0, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0]],
        "jyo": defaultdict(lambda: [0, 0, 0]),
        "graded": [0, 0, 0],  # G1-G3
    })
    t_agg = defaultdict(lambda: {"name": "", "stable": "", "n": 0, "w": 0, "t2": 0, "t3": 0})
    s_agg = defaultdict(lambda: {
        "n": 0, "w": 0, "t3": 0,
        "surf": [[0, 0, 0], [0, 0, 0], [0, 0, 0]],
        "dist": [[0, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0]],
        "heavy": [0, 0, 0], "debut": [0, 0, 0],
    })

    # Analytics: track_cond, waku_surface, style_surface, pop_matrix, wakuren combos
    cond_agg = {c: {"n": 0, "in_w": 0, "in_n": 0, "out_w": 0, "out_n": 0, "front_w": 0, "close_w": 0, "pays": []} for c in ("良", "稍重", "重", "不良")}
    waku_surf_agg = {0: [[0, 0, 0] for _ in range(8)], 1: [[0, 0, 0] for _ in range(8)]}
    style_surf_agg = {0: [[0, 0, 0] for _ in range(4)], 1: [[0, 0, 0] for _ in range(4)]}
    pop_agg = defaultdict(lambda: [0, 0, 0, 0.0])  # [n, w, t3, win_pay_sum]
    wakuren_agg = defaultdict(lambda: [0, 0])  # [count, pay_sum]

    g1_candidates = []

    all_dates = [r["race_date"] for r, _ in races]
    max_day_ord = date.fromisoformat(all_dates[-1]).toordinal()

    for race, ents in causal_races(races, wf):
        rdate = race["race_date"]
        rday = date.fromisoformat(rdate).toordinal()
        jyo = race["jyo"]
        surf = SURF_MAP.get(race["surface"], 0)
        dist = race["distance"] or 1600
        db = dist_band(dist)
        cond = race["track_cond"] if race["track_cond"] in cond_agg else "良"
        gord = GRADE_MAP.get(race["grade"], 2)
        n = len(ents)

        # Capture preset G1/G2 races BEFORE updating wf state so snapshots are authentic!
        if gord >= 7 and n >= 10 and rdate >= "2026-01-01":
            gb, sb = wf.get_course_biases(jyo, surf, db)
            preset_horses = []
            for e in ents:
                sn = wf.snapshot_horse(e, rday, jyo, surf, dist, gord, direction=race.get("direction") or "")
                preset_horses.append({
                    "u": e["umaban"], "w": e["waku"], "hid": e["horse_id"], "name": e["horse_name"],
                    "sex": e["sex"], "age": e["age"], "wt": e["weight_carried"], "alw": e["allowance"],
                    "jid": e["jockey_id"], "j": e["jockey_name"], "tid": e["trainer_id"], "t": e["trainer_name"],
                    "st": e.get("stable", ""), "sire": e.get("sire_name", ""), "dsire": e.get("damsire_name", ""),
                    "hw": e["horse_weight"], "hwd": e["weight_diff"], "blk": e["blinker"],
                    "odds": e["odds"], "pop": e["pop"], "snap": sn,
                })
            g1_candidates.append({
                "key": race["race_id"],
                "label": f"{race['title'][:12]}（{JYO_MAP[jyo][0]}{race['surface']}{dist}m）",
                "race": {
                    "rid": race["race_id"], "date": rdate, "jyo": jyo, "rno": race["rno"],
                    "title": race["title"], "grade": race["grade"], "surf": race["surface"],
                    "dir": race.get("direction") or "", "dist": dist, "cond": cond,
                    "wtc": race.get("weight_cond") or "", "prize": race.get("prize1"),
                    "horses": preset_horses, "biases": [*gb, *sb],
                },
            })

        # Update descriptive stats
        cs = c_stats.get(jyo)
        if cs:
            cs["n_races"] += 1
            if surf == 0:
                cs["turf_n"] += 1
            elif surf == 1:
                cs["dirt_n"] += 1

        try:
            pj = json.loads(race["payload"])
            pays = pj.get("payouts") or {}
        except Exception:
            pays = {}

        p3t_list = pays.get("3連単") or []
        if p3t_list and cs:
            p3 = p3t_list[0]["p"]
            cs["pays_3t"].append(p3)
            if p3 >= 10000:
                cs["manshu"] += 1
            if p3 >= 100000:
                cs["manba100"] += 1
            cond_agg[cond]["pays"].append(p3)

        for wk_item in pays.get("枠連") or []:
            wakuren_agg[wk_item["c"]][0] += 1
            wakuren_agg[wk_item["c"]][1] += wk_item["p"]

        win_pay_by_u = {}
        for wp in pays.get("単勝") or []:
            if wp["c"].isdigit():
                win_pay_by_u[int(wp["c"])] = wp["p"]

        cond_agg[cond]["n"] += 1

        for e in ents:
            fin = e["finish"]
            w_flag = 1 if fin == 1 else 0
            t2_flag = 1 if fin <= 2 else 0
            t3_flag = 1 if fin <= 3 else 0
            waku = e["waku"] or 0
            st_cls = classify_style(e["c4_pos"], n)

            if cs and 1 <= waku <= 8:
                wi = waku - 1
                cs["waku_n"][wi] += 1
                cs["waku_w"][wi] += w_flag
                cs["waku_t3"][wi] += t3_flag
                if surf == 0:
                    cs["tw_n"][wi] += 1
                    cs["tw_w"][wi] += w_flag
                elif surf == 1:
                    cs["dw_n"][wi] += 1
                    cs["dw_w"][wi] += w_flag
            if cs and w_flag:
                cs["style_w"][st_cls] += 1
                cs["style_tot"] += 1
            if cs and e["pop"] == 1:
                cs["fav1_n"] += 1
                cs["fav1_w"] += w_flag

            if 1 <= waku <= 8:
                if waku <= 2:
                    cond_agg[cond]["in_n"] += 1
                    cond_agg[cond]["in_w"] += w_flag
                elif waku >= 7:
                    cond_agg[cond]["out_n"] += 1
                    cond_agg[cond]["out_w"] += w_flag
                if surf in (0, 1):
                    waku_surf_agg[surf][waku - 1][0] += 1
                    waku_surf_agg[surf][waku - 1][1] += w_flag
                    waku_surf_agg[surf][waku - 1][2] += t3_flag

            if w_flag:
                if st_cls <= 1:
                    cond_agg[cond]["front_w"] += 1
                else:
                    cond_agg[cond]["close_w"] += 1
            if surf in (0, 1):
                style_surf_agg[surf][st_cls][0] += 1
                style_surf_agg[surf][st_cls][1] += w_flag
                style_surf_agg[surf][st_cls][2] += t3_flag

            if e["pop"] is not None:
                pk = min(10, int(e["pop"]))
                pop_agg[pk][0] += 1
                pop_agg[pk][1] += w_flag
                pop_agg[pk][2] += t3_flag
                if w_flag and e["umaban"] in win_pay_by_u:
                    pop_agg[pk][3] += win_pay_by_u[e["umaban"]]

            # Jockey
            jid = e.get("jockey_id") or ""
            if jid:
                ja = j_agg[jid]
                ja["name"] = e["jockey_name"]
                ja["n"] += 1
                ja["w"] += w_flag
                ja["t2"] += t2_flag
                ja["t3"] += t3_flag
                ja["surf"][surf][0] += 1
                ja["surf"][surf][1] += w_flag
                ja["surf"][surf][2] += t3_flag
                ja["dist"][db][0] += 1
                ja["dist"][db][1] += w_flag
                ja["dist"][db][2] += t3_flag
                ja["jyo"][jyo][0] += 1
                ja["jyo"][jyo][1] += w_flag
                ja["jyo"][jyo][2] += t3_flag
                if gord >= 6:
                    ja["graded"][0] += 1
                    ja["graded"][1] += w_flag
                    ja["graded"][2] += t3_flag

            # Trainer
            tid = e.get("trainer_id") or ""
            if tid:
                ta = t_agg[tid]
                ta["name"] = e["trainer_name"]
                ta["stable"] = e.get("stable") or ta["stable"]
                ta["n"] += 1
                ta["w"] += w_flag
                ta["t2"] += t2_flag
                ta["t3"] += t3_flag

            # Sire
            sire = e.get("sire_name") or ""
            if sire:
                sa = s_agg[sire]
                sa["n"] += 1
                sa["w"] += w_flag
                sa["t3"] += t3_flag
                sa["surf"][surf][0] += 1
                sa["surf"][surf][1] += w_flag
                sa["surf"][surf][2] += t3_flag
                sa["dist"][db][0] += 1
                sa["dist"][db][1] += w_flag
                sa["dist"][db][2] += t3_flag
                if COND_MAP.get(cond, 0) >= 2:
                    sa["heavy"][0] += 1
                    sa["heavy"][1] += w_flag
                    sa["heavy"][2] += t3_flag
                if gord == 0:
                    sa["debut"][0] += 1
                    sa["debut"][1] += w_flag
                    sa["debut"][2] += t3_flag


    pct = lambda num, den: round(100.0 * num / den, 1) if den > 0 else 0.0
    r4 = lambda x: round(float(x), 4)

    # Format 10 racecourses
    courses_out = []
    for jyo in sorted(JYO_MAP.keys()):
        name, area = JYO_MAP[jyo]
        d_main, note = COURSE_NOTES[jyo]
        cs = c_stats[jyo]
        nr = cs["n_races"]
        pays = sorted(cs["pays_3t"])
        avg3t = int(round(sum(pays) / len(pays))) if pays else 0
        med3t = int(pays[len(pays) // 2]) if pays else 0
        biases = {}
        for sf in (0, 1, 2):
            for db in (0, 1, 2, 3):
                gb, sb = wf.get_course_biases(jyo, sf, db)
                biases[f"{sf}_{db}"] = [r4(gb[0]), r4(gb[1]), r4(gb[2]), r4(sb[0]), r4(sb[1])]
        courses_out.append({
            "jyo": jyo,
            "name": name,
            "area": area,
            "dir": d_main,
            "note": note,
            "n_races": nr,
            "turf_n": cs["turf_n"],
            "dirt_n": cs["dirt_n"],
            "waku_w": [pct(cs["waku_w"][i], cs["waku_n"][i]) for i in range(8)],
            "waku_t3": [pct(cs["waku_t3"][i], cs["waku_n"][i]) for i in range(8)],
            "turf_waku_w": [pct(cs["tw_w"][i], cs["tw_n"][i]) for i in range(8)],
            "dirt_waku_w": [pct(cs["dw_w"][i], cs["dw_n"][i]) for i in range(8)],
            "style_share": [pct(cs["style_w"][i], cs["style_tot"]) for i in range(4)],
            "manshu": pct(cs["manshu"], len(pays)),
            "manba100": pct(cs["manba100"], len(pays)),
            "avg3t": avg3t,
            "med3t": med3t,
            "fav1_w": pct(cs["fav1_w"], cs["fav1_n"]),
            "biases": biases,
        })

    # Format active Jockeys (min 15 rides, sorted by wins desc)
    jockeys_out = []
    for jid, ja in sorted(j_agg.items(), key=lambda kv: (-kv[1]["w"], -kv[1]["n"])):
        if ja["n"] < 15:
            continue
        wfa = wf.j_all.get(jid, [0, 0, 0, 0, 0])
        eb_w = _eb_logit(wfa[1], wfa[3], wfa[0], 50.0, 0.075)
        eb_t3 = _eb_logit(wfa[2], wfa[4], wfa[0], 40.0, 0.22)
        r90_eb = _rec_rate_logit(wf.j_rec90[jid], max_day_ord, 90, 25.0, 0.075) if jid in wf.j_rec90 else 0.0
        r90_dq = wf.j_rec90.get(jid, [])
        r90_n = len(r90_dq)
        r90_w = pct(sum(x[1] for x in r90_dq), r90_n)
        snap_jyo = {}
        jyo_stats = {}
        for jyo in JYO_MAP:
            jj = wf.j_jyo.get((jid, jyo))
            if jj and jj[0] >= 5:
                snap_jyo[jyo] = r4(_eb_logit(jj[1], jj[2], jj[0], 40.0, 0.075))
            jr = ja["jyo"].get(jyo)
            if jr and jr[0] >= 5:
                jyo_stats[jyo] = [pct(jr[1], jr[0]), pct(jr[2], jr[0]), jr[0]]
        snap_surf = []
        for sf in (0, 1, 2):
            js = wf.j_surf.get((jid, sf))
            snap_surf.append(r4(_eb_logit(js[1], js[2], js[0], 40.0, 0.075)) if js else 0.0)
        snap_dist = []
        for db_i in range(4):
            jd = wf.j_dist.get((jid, db_i))
            snap_dist.append(r4(_eb_logit(jd[1], jd[2], jd[0], 40.0, 0.075)) if jd else 0.0)
        jp = wf.j_pos.get(jid)
        j_pos_b = (jp[0] / (jp[1] + 30.0)) if jp else 0.0
        jockeys_out.append({
            "id": jid,
            "name": ja["name"],
            "n": ja["n"],
            "w": ja["w"],
            "wp": pct(ja["w"], ja["n"]),
            "t2p": pct(ja["t2"], ja["n"]),
            "t3p": pct(ja["t3"], ja["n"]),
            "tw": pct(ja["surf"][0][1], ja["surf"][0][0]),
            "tt3": pct(ja["surf"][0][2], ja["surf"][0][0]),
            "tn": ja["surf"][0][0],
            "dw": pct(ja["surf"][1][1], ja["surf"][1][0]),
            "dt3": pct(ja["surf"][1][2], ja["surf"][1][0]),
            "dn": ja["surf"][1][0],
            "r90w": r90_w,
            "r90n": r90_n,
            "dist_w": [pct(ja["dist"][b][1], ja["dist"][b][0]) for b in range(4)],
            "dist_t3": [pct(ja["dist"][b][2], ja["dist"][b][0]) for b in range(4)],
            "jyo": jyo_stats,
            "gr_w": pct(ja["graded"][1], ja["graded"][0]),
            "gr_t3": pct(ja["graded"][2], ja["graded"][0]),
            "gr_n": ja["graded"][0],
            "snap": [r4(eb_w), r4(eb_t3), r4(r90_eb), r4(j_pos_b)],
            "snap_jyo": snap_jyo,
            "snap_surf": snap_surf,
            "snap_dist": snap_dist,
        })

    # Format active Sires (top 120 by starts, min 15 starts)
    sires_out = []
    sb_hv = wf.sire_base_heavy
    p_ht3_b = (sb_hv[2] / sb_hv[0]) if sb_hv[0] >= 50 else 0.22
    sb_db = wf.sire_base_debut
    p_dbw_b = (sb_db[1] / sb_db[0]) if sb_db[0] >= 50 else 0.075
    sb_all_n = sum(v[0] for v in wf.sire_base_surf.values())
    p_t3_all = (sum(v[2] for v in wf.sire_base_surf.values()) / sb_all_n) if sb_all_n >= 50 else 0.22
    for sname, sa in sorted(s_agg.items(), key=lambda kv: (-kv[1]["w"], -kv[1]["n"]))[:140]:
        if sa["n"] < 15:
            continue
        snap_surf = {}
        for sf in (0, 1, 2):
            sb_sf = wf.sire_base_surf.get(sf)
            p_sw_b = (sb_sf[1] / sb_sf[0]) if (sb_sf and sb_sf[0] >= 50) else 0.075
            p_st3_b = (sb_sf[2] / sb_sf[0]) if (sb_sf and sb_sf[0] >= 50) else 0.22
            ss = wf.s_surf.get((sname, sf))
            if ss and ss[0] > 0:
                snap_surf[str(sf)] = [
                    r4(_eb_logit(ss[1], ss[0] * p_sw_b, ss[0], 60.0, p_sw_b)),
                    r4(_eb_logit(ss[2], ss[0] * p_st3_b, ss[0], 50.0, p_st3_b)),
                ]
            else:
                snap_surf[str(sf)] = [0.0, 0.0]
        snap_dist = []
        for db in range(4):
            sd = wf.s_dist.get((sname, db))
            snap_dist.append(r4(_eb_logit(sd[1], sd[0] * p_t3_all, sd[0], 50.0, p_t3_all)) if sd else 0.0)
        sh = wf.s_heavy.get(sname)
        sdb = wf.s_debut.get(sname)
        sires_out.append({
            "name": sname,
            "n": sa["n"],
            "w": sa["w"],
            "wp": pct(sa["w"], sa["n"]),
            "t3p": pct(sa["t3"], sa["n"]),
            "tw": pct(sa["surf"][0][1], sa["surf"][0][0]),
            "tt3": pct(sa["surf"][0][2], sa["surf"][0][0]),
            "tn": sa["surf"][0][0],
            "dw": pct(sa["surf"][1][1], sa["surf"][1][0]),
            "dt3": pct(sa["surf"][1][2], sa["surf"][1][0]),
            "dn": sa["surf"][1][0],
            "ht3": pct(sa["heavy"][2], sa["heavy"][0]),
            "dbw": pct(sa["debut"][1], sa["debut"][0]),
            "dist_t3": [pct(sa["dist"][b][2], sa["dist"][b][0]) for b in range(4)],
            "snap_surf": snap_surf,
            "snap_dist": snap_dist,
            "snap_heavy": r4(_eb_logit(sh[1], sh[0] * p_ht3_b, sh[0], 35.0, p_ht3_b)) if sh else 0.0,
            "snap_debut": r4(_eb_logit(sdb[1], sdb[0] * p_dbw_b, sdb[0], 30.0, p_dbw_b)) if sdb else 0.0,
        })

    # Trainers (top 120)
    trainers_out = []
    for tid, ta in sorted(t_agg.items(), key=lambda kv: (-kv[1]["w"], -kv[1]["n"]))[:150]:
        if ta["n"] < 20:
            continue
        wft = wf.t_all.get(tid, [0, 0, 0, 0, 0])
        t_snap_surf = []
        for sf in (0, 1, 2):
            ts = wf.t_surf.get((tid, sf))
            t_snap_surf.append(r4(_eb_logit(ts[1], ts[2], ts[0], 35.0, 0.075)) if ts else 0.0)
        trainers_out.append({
            "id": tid,
            "name": ta["name"],
            "stable": ta["stable"],
            "n": ta["n"],
            "w": ta["w"],
            "wp": pct(ta["w"], ta["n"]),
            "t2p": pct(ta["t2"], ta["n"]),
            "t3p": pct(ta["t3"], ta["n"]),
            "snap": [
                r4(_eb_logit(wft[1], wft[3], wft[0], 50.0, 0.075)),
                r4(_eb_logit(wft[2], wft[4], wft[0], 40.0, 0.22)),
                r4(_rec_rate_logit(wf.t_rec90[tid], max_day_ord, 90, 25.0, 0.075)) if tid in wf.t_rec90 else 0.0,
            ],
            "snap_surf": t_snap_surf,
        })

    # Rankings for View 4
    j_min80 = [j for j in jockeys_out if j["n"] >= 80]
    local_kings = []
    for j in j_min80:
        for jyo, (wp_j, t3_j, n_j) in j["jyo"].items():
            if n_j >= 40:
                diff = round(wp_j - j["wp"], 1)
                if diff > 1.5:
                    local_kings.append({
                        "id": j["id"], "name": j["name"], "jyo": jyo, "course": JYO_MAP[jyo][0],
                        "obs_wp": wp_j, "base_wp": j["wp"], "diff_pt": diff, "t3p": t3_j, "n": n_j,
                    })
    local_kings.sort(key=lambda x: (-x["diff_pt"], -x["obs_wp"]))

    rankings = {
        "jockey_wins": sorted(jockeys_out, key=lambda x: (-x["w"], -x["wp"]))[:12],
        "jockey_overall": sorted(j_min80, key=lambda x: (-x["wp"], -x["w"]))[:12],
        "jockey_turf": sorted([j for j in jockeys_out if j["tn"] >= 50], key=lambda x: (-x["tw"], -x["tt3"]))[:10],
        "jockey_dirt": sorted([j for j in jockeys_out if j["dn"] >= 50], key=lambda x: (-x["dw"], -x["dt3"]))[:10],
        "jockey_graded": sorted([j for j in jockeys_out if j["gr_n"] >= 15], key=lambda x: (-x["gr_w"], -x["gr_t3"]))[:10],
        "local_kings": local_kings[:10],
        "sire_turf": sorted([s for s in sires_out if s["tn"] >= 40], key=lambda x: (-x["tw"], -x["tt3"]))[:10],
        "sire_dirt": sorted([s for s in sires_out if s["dn"] >= 40], key=lambda x: (-x["dw"], -x["dt3"]))[:10],
        "trainer_overall": sorted(trainers_out, key=lambda x: (-x["w"], -x["wp"]))[:12],
    }

    # Analytics summary
    track_cond_out = {}
    for c, v in cond_agg.items():
        ft = v["front_w"] + v["close_w"]
        track_cond_out[c] = {
            "n": v["n"],
            "in_w": pct(v["in_w"], v["in_n"]),
            "out_w": pct(v["out_w"], v["out_n"]),
            "front_share": pct(v["front_w"], ft),
            "close_share": pct(v["close_w"], ft),
            "avg3t": int(round(sum(v["pays"]) / len(v["pays"]))) if v["pays"] else 0,
        }

    waku_surf_out = {
        "芝": [[pct(r[1], r[0]), pct(r[2], r[0])] for r in waku_surf_agg[0]],
        "ダート": [[pct(r[1], r[0]), pct(r[2], r[0])] for r in waku_surf_agg[1]],
    }
    style_names = ["逃げ", "先行", "差し", "追込"]
    style_surf_out = {
        "芝": [{"style": style_names[i], "wp": pct(r[1], r[0]), "t3p": pct(r[2], r[0]), "n": r[0]} for i, r in enumerate(style_surf_agg[0])],
        "ダート": [{"style": style_names[i], "wp": pct(r[1], r[0]), "t3p": pct(r[2], r[0]), "n": r[0]} for i, r in enumerate(style_surf_agg[1])],
    }
    pop_out = []
    for pk in range(1, 11):
        r = pop_agg[pk]
        pop_out.append({
            "pop": f"{pk}人気" if pk < 10 else "10人気〜",
            "n": r[0],
            "wp": pct(r[1], r[0]),
            "t3p": pct(r[2], r[0]),
            "roi": round(r[3] / (r[0] * 100.0) * 100.0, 1) if r[0] > 0 else 0.0,
        })
    top_wakuren = [
        {"combo": k, "pct": pct(v[0], len(races)), "avg_pay": int(round(v[1] / v[0]))}
        for k, v in sorted(wakuren_agg.items(), key=lambda kv: -kv[1][0])[:8]
    ]

    # Pick up to 4 iconic G1/G2 presets (most recent distinct titles)
    seen_titles = set()
    presets_out = []
    for cand in reversed(g1_candidates):
        t = cand["race"]["title"]
        if t in seen_titles:
            continue
        seen_titles.add(t)
        presets_out.append(cand)
        if len(presets_out) >= 4:
            break

    jra_data = {
        "meta": {
            "from": all_dates[0],
            "to": all_dates[-1],
            "races": len(races),
            "entries": sum(len(e) for _, e in races),
            "active_jockeys": len(jockeys_out),
            "active_sires": len(sires_out),
            "active_trainers": len(trainers_out),
            "model_as_of": model_as_of,
            **({"model_id": deployed_mp["model_id"]} if deployed_mp.get("model_id") else {}),
            "features_as_of": all_dates[-1],
            "source": "JRA公式 (www.jra.go.jp)",
        },
        "courses": courses_out,
        "jockeys": jockeys_out,
        "sires": sires_out,
        "trainers": trainers_out,
        "rankings": rankings,
        "analytics": {
            "track_cond": track_cond_out,
            "waku_surface": waku_surf_out,
            "style_surface": style_surf_out,
            "pop_matrix": pop_out,
            "top_wakuren": top_wakuren,
        },
        "presets": presets_out,
    }
    write_compact_json(out_dir / "jra_data.json", jra_data)

    # Ensure today_races.json exists (fallback from latest 2 race days in SQLite until live racecard refreshes it)
    today_path = out_dir / "today_races.json"
    if not today_path.exists() and races:
        recent_dates = sorted(set(all_dates))[-2:]
        days_fb: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
        wf_fb = WalkForwardState()
        for race, ents in causal_races(races, wf_fb):
            rdate = race["race_date"]
            rday = date.fromisoformat(rdate).toordinal()
            jyo = race["jyo"]
            surf = SURF_MAP.get(race["surface"], 0)
            dist = race["distance"] or 1600
            gord = GRADE_MAP.get(race["grade"], 2)
            if rdate in recent_dates:
                try:
                    pj = json.loads(race["payload"])
                except Exception:
                    pj = {}
                podium = [
                    {"fin": e["finish"], "u": e["umaban"], "w": e["waku"], "name": e["horse_name"],
                     "j": e["jockey_name"], "t": e["time_sec"], "l3": e["last_3f"], "pop": e["pop"]}
                    for e in sorted(ents, key=lambda x: x["finish"])[:3]
                ]
                horses_fb = []
                for e in ents:
                    sn = wf_fb.snapshot_horse(e, rday, jyo, surf, dist, gord, direction=race.get("direction") or "")
                    horses_fb.append({
                        "u": e["umaban"], "w": e["waku"], "hid": e["horse_id"], "name": e["horse_name"],
                        "sex": e["sex"], "age": e["age"], "wt": e["weight_carried"], "alw": e["allowance"],
                        "jid": e["jockey_id"], "j": e["jockey_name"], "tid": e["trainer_id"], "t": e["trainer_name"],
                        "st": e.get("stable", ""), "sire": e.get("sire_name", ""), "dsire": e.get("damsire_name", ""),
                        "hw": e["horse_weight"], "hwd": e["weight_diff"], "blk": e["blinker"],
                        "odds": e["odds"], "pop": e["pop"], "snap": sn,
                    })
                days_fb[rdate][jyo].append({
                    "rid": race["race_id"], "rno": race["rno"], "time": race["start_time"],
                    "title": race["title"], "grade": race["grade"], "surf": race["surface"],
                    "dir": race["direction"], "dist": dist, "wth": race["weather"],
                    "cond": race["track_cond"] or "良", "age": race["age_cond"],
                    "wtc": race["weight_cond"], "prize": race["prize1"], "horses": horses_fb,
                    "biases": [v for group in wf_fb.get_course_biases(jyo, surf, dist_band(dist)) for v in group],
                    "result": {
                        "podium": podium, "payouts": pj.get("payouts", {}),
                        "first_3f": race.get("first_3f"), "last_3f": race.get("last_3f"),
                        "result_cname": pj.get("result_cname", ""),
                    },
                })
        fb_payload = {
            "updated_at": f"{recent_dates[-1]} (JRA公式実績ベース)",
            "source": "JRA公式 (www.jra.go.jp)",
            "default_date": recent_dates[-1],
            "dates": recent_dates,
            "baba": {},
            "days": {d: dict(sorted(days_fb[d].items())) for d in recent_dates},
        }
        write_compact_json(today_path, fb_payload)


def main():
    cli = argparse.ArgumentParser(description="Export TURFRATE JRA web JSON assets")
    cli.add_argument("--db", default=".work/jra_history.sqlite", type=Path)
    cli.add_argument("--work", default=".work/jra", type=Path)
    cli.add_argument("--output", default="jra/data", type=Path)
    args = cli.parse_args()
    export_all(args.db, args.work, args.output)


if __name__ == "__main__":
    main()
