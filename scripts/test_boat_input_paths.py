"""Verify BOATRATE input-path unification across old/new raw B programs, OpenAPI previews, JS, and Python."""
from __future__ import annotations

import itertools
import json
import subprocess
import sys
import unittest
from pathlib import Path

import numpy as np
from scipy.special import softmax

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import rank_model as rank
import ratings_state as ratings
import train_models as tm

ORDERS = list(itertools.permutations(range(1, 7), 3))
BRANCHES = tm.BRANCHES


def _marginals(trifecta_120: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    win = np.zeros(6, dtype=np.float64)
    top2 = np.zeros(6, dtype=np.float64)
    top3 = np.zeros(6, dtype=np.float64)
    for (a, b, c), p in zip(ORDERS, trifecta_120, strict=True):
        win[a - 1] += p
        top2[a - 1] += p
        top2[b - 1] += p
        top3[a - 1] += p
        top3[b - 1] += p
        top3[c - 1] += p
    return win, top2, top3


def _python_predict_race(model: dict, slots: list, contexts: list) -> np.ndarray:
    pre_feat = np.asarray([tm.race_features(slots, contexts, use_exhibition=False)], dtype=np.float64)
    pre_tickets = tm.boat_tickets(model, pre_feat, None, "pre")[0]
    exh_count = sum(s[3] is not None for s in slots)
    frac = float(tm.live_fraction(np.array([exh_count]))[0])
    if frac <= 0.0:
        return pre_tickets
    live_feat = np.asarray([tm.race_features(slots, contexts, use_exhibition=True)], dtype=np.float64)
    pv_courses = np.asarray([tm.effective_live_courses(slots)], dtype=np.int64)
    live_tickets = tm.boat_tickets(model, live_feat, pv_courses, "live")[0]
    return (1.0 - frac) * pre_tickets + frac * live_tickets


def _python_context(racer_row, feat_bundle, local_aff, local_dir, stadium, frame, season, grade, home, race_meta):
    reg = racer_row[0] if racer_row else None
    r_feat = feat_bundle["racers"].get(str(reg)) if reg is not None else None
    r_rec = feat_bundle["recent"].get(str(reg)) if reg is not None else None
    r_tac = feat_bundle["tactical"].get(str(reg)) if reg is not None else None
    course_stats = racer_row[11][frame - 1] if racer_row and racer_row[11] else None
    neutral = [0, 0, 0, 0, 0.17]
    if r_feat:
        windows = [*r_feat[frame - 1], course_stats[:5] if course_stats else neutral]
    else:
        windows = [neutral, neutral, neutral]
    racer_tuple = (windows, racer_row[9] if racer_row else 5.45, racer_row[7] if racer_row else 0)
    venue = stadium["history"][frame - 1]
    seasonal = stadium["season_history"][season][frame - 1]
    loc = local_aff.get(str(reg), {}).get(stadium["jcd"]) if reg is not None else None
    loc_vec = (loc[5], loc[6], loc[7]) if loc and len(loc) >= 8 else (0.0, 0.0, 0.0)
    ent = racer_row[15][frame - 1] if racer_row and racer_row[15] else 0.0
    dir_row = local_dir.get(str(reg), {}).get(stadium["jcd"], [None] * 6)[frame - 1] if reg is not None else None
    direct_vec = dir_row if dir_row else [0, 0, 0, 0]
    wp = stadium.get("weather_proxy") or [stadium["wind"], stadium["wave"]]
    return [
        racer_tuple,
        venue,
        seasonal,
        loc_vec,
        ent,
        1 if home else 0,
        grade,
        wp[0],
        wp[1],
        r_rec if r_rec else list(tm.DEFAULT_RECENT),
        r_tac if r_tac else list(tm.DEFAULT_TACTICAL),
        direct_vec,
        list(race_meta),
    ]


class BoatInputPathUnificationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data_dir = ROOT / "boatrace/data"
        cls.base = json.loads((data_dir / "boatrace_data.json").read_text(encoding="utf-8"))
        cls.features = json.loads((data_dir / "racer_features.json").read_text(encoding="utf-8"))
        cls.local_aff = json.loads((data_dir / "local_affinity.json").read_text(encoding="utf-8"))
        cls.local_dir = json.loads((data_dir / "local_course_counts.json").read_text(encoding="utf-8"))["counts"]
        cls.v6 = json.loads((data_dir / "model_params.json").read_text(encoding="utf-8"))
        cls.v7 = json.loads((ROOT / "scripts/shadow/v7-model.json").read_text(encoding="utf-8"))
        cls.racer_by_id = {r[0]: r for r in cls.base["racers"]}
        cls.stadium_by_id = {s["jcd"]: s for s in cls.base["stadiums"]}

        # Pick 6 real racers with complete history in boatrace_data.json
        picked = [r for r in cls.base["racers"] if str(r[0]) in cls.features["racers"]][:6]
        cls.ids = [r[0] for r in picked]
        cls.day = "2026-12-21"
        cls.venue = "02"
        cls.rno = 11
        cls.clock = "16:05"
        cls.title = "SGグランプリ"
        cls.header = "準優勝戦"

        # Old 13-col and new 15-col official B entries (deliberately different age/weight from fanbook)
        cls.old_entries = [
            [i + 1, r[0], r[1], r[4], 10 + i, 36.5 + i, 20 + i, 34.0 + i, "123", 6.1 + i * 0.1, 45.0, 6.0, 42.0]
            for i, r in enumerate(picked)
        ]
        cls.new_entries = [
            [*e, float((r[6] or 35) + 3), 51.5 + i * 0.5]
            for i, (e, r) in enumerate(zip(cls.old_entries, picked, strict=True))
        ]
        cls.old_today = {
            "date": cls.day,
            "fetched_at": "2026-12-20T22:00:00Z",
            "venues": {cls.venue: [[cls.rno, cls.clock, cls.title, cls.old_entries]]},
        }
        cls.new_today = {
            "date": cls.day,
            "fetched_at": "2026-12-20T22:00:00Z",
            "venues": {cls.venue: [[cls.rno, cls.clock, cls.title, cls.new_entries, cls.header]]},
        }

    def _make_openapi(self, exh_count: int) -> tuple[dict, dict]:
        # Build matching OpenAPI v1 raw payload + kind='P' compact record for complete/partial exhibition
        exh_times = [6.74, 6.79, 6.81, 6.77, 6.85, 6.82]
        courses = [2, 1, 3, 4, 5, 6] if exh_count == 6 else [1, 2, 3, 4, 5, 6]
        racers_obj = {}
        pv_racers_obj = {}
        p_boats = []
        for i, e in enumerate(self.old_entries):
            frame, reg, name, grade = e[0], e[1], e[2], e[3]
            has_exh = i < exh_count
            o_age = 31 + i
            o_weight = 52.0 + i * 0.4
            exh = exh_times[i] if has_exh else None
            crs = courses[i] if has_exh else None
            st = 0.08 + i * 0.02 if has_exh else None
            tilt = -0.5 if i == 0 else 0.0
            racers_obj[str(frame)] = {
                "number": reg,
                "name": name,
                "rank_number_source": grade,
                "branch_number_source": self.racer_by_id[reg][3],
                "age": o_age,
                "weight": o_weight,
                "flying_count": 1 if frame == 1 else 0,
                "late_count": 0,
                "average_start_timing": 0.15 + i * 0.01,
                "national_win_rate": e[9],
                "national_top_2_percent": e[10],
                "national_top_3_percent": 62.0 - i * 2.0,
                "local_win_rate": e[11],
                "local_top_2_percent": e[12],
                "local_top_3_percent": 58.0 - i * 2.0,
                "motor_number": e[4],
                "motor_top_2_percent": e[5],
                "motor_top_3_percent": 55.0,
                "boat_number": e[6],
                "boat_top_2_percent": e[7],
                "boat_top_3_percent": 51.0,
            }
            pv_racers_obj[str(frame)] = {
                "entry_number": frame,
                "number": reg,
                "course_number": crs,
                "exhibition_time": exh,
                "start_timing": st,
                "weight": o_weight,
                "weight_adjustment": 0.5 if frame == 2 else 0.0,
                "tilt_adjustment": tilt,
                "propeller": "新" if frame == 3 else "",
                "parts": ["リング×2"] if frame == 4 else [],
            }
            p_boats.append([
                frame, reg, o_age, o_weight,
                1 if frame == 1 else 0, 0, 0.15 + i * 0.01,
                62.0 - i * 2.0, 58.0 - i * 2.0, 55.0, 51.0,
                crs, st, exh, tilt, 0.5 if frame == 2 else 0.0,
                1 if frame == 3 else 0, 1 if frame == 4 else 0,
            ])
        openapi = {
            "programs": {
                "stadiums": {
                    str(int(self.venue)): {
                        "races": {
                            str(self.rno): {
                                "date": self.day,
                                "stadium_number": int(self.venue),
                                "race_number": self.rno,
                                "closed_at": f"{self.day} {self.clock}:00",
                                "title": self.title,
                                "subtitle": "特選",
                                "grade_number": 1,
                                "racers": racers_obj,
                                "preview": {
                                    "date": self.day,
                                    "stadium_number": int(self.venue),
                                    "race_number": self.rno,
                                    "wind_speed": 4.0,
                                    "wind_direction_number": 13,
                                    "wave_height": 3.0,
                                    "weather_number": 1,
                                    "air_temperature": 12.0,
                                    "water_temperature": 11.5,
                                    "racers": pv_racers_obj,
                                },
                            }
                        }
                    }
                }
            }
        }
        p_rec = {
            "g": 1,
            "sub": "特選",
            "cl": self.clock,
            "pv": [4.0, 13, 3.0, 1, 12.0, 11.5],
            "b": p_boats,
        }
        return openapi, p_rec

    def _run_js_paths(self, model_path: str, raw_b: dict, openapi: dict | None, p_rec: dict | None) -> tuple[np.ndarray, np.ndarray]:
        payload = {
            "modelPath": model_path,
            "rawB": raw_b,
            "openapi": openapi,
            "pRec": p_rec,
            "day": self.day,
            "venue": self.venue,
            "rno": self.rno,
            "clock": self.clock,
            "title": self.title,
        }
        script = r"""
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
import { HIGH_CLASS_RE, normalizeOfficialToday, normalizeOpenApiDay, resolveExtWeightAge, resolveGradeP, resolveRaceGrade } from './boatrace/live-race.mjs';
import { CLASS_MAP, assembleModelContext, predictRace } from './boatrace/race-model.mjs';
import { bindRatingState, motorDayResets, ratingFeatures } from './boatrace/ratings.mjs';

const inp = JSON.parse(fs.readFileSync(0, 'utf8'));
const read = p => JSON.parse(fs.readFileSync(p, 'utf8'));
const model = read(inp.modelPath);
const base = read('boatrace/data/boatrace_data.json');
const feat = read('boatrace/data/racer_features.json');
const local = read('boatrace/data/local_affinity.json');
const direct = read('boatrace/data/local_course_counts.json').counts;
const branches = '群馬 埼玉 東京 東京 東京 静岡 愛知 愛知 三重 福井 滋賀 大阪 兵庫 徳島 香川 岡山 広島 山口 山口 福岡 福岡 福岡 佐賀 長崎'.split(' ');
const racerById = new Map(base.racers.map(a => [a[0], {
  reg: a[0], name: a[1], branch: a[3], grade: a[4], gender: a[5], age: a[6],
  ability: a[7], eff_wr: a[9], courses: a[11], entryChanges: a[15],
  features: feat.racers[a[0]], recent: feat.recent[a[0]], tactical: feat.tactical[a[0]],
}]));
const stadium = base.stadiums.find(s => s.jcd === inp.venue);
const season = ['winter','spring','summer','autumn'][Math.floor(Number(inp.day.slice(5,7))%12/3)];

// Path 1: app.js + live-race.mjs
const dayObj = inp.openapi
  ? normalizeOpenApiDay(inp.openapi, inp.day, { officialToday: inp.rawB })
  : normalizeOfficialToday(inp.rawB);
const race = dayObj.venues[inp.venue].find(r => r.rno === inp.rno);
const racers = race.boats.map(b => ({ ...(racerById.get(b.reg) || {}), reg: b.reg, name: b.name, grade: b.grade }));
const hasOpenApiProgram = Boolean(race.hasOpenApiProgram);
const isHighClass = hasOpenApiProgram && HIGH_CLASS_RE.test(race.subtitle || '') ? 1 : 0;
const bound = model.version === 7 ? bindRatingState(feat) : null;
const rawEntries = inp.rawB.venues[inp.venue][0][3];
const rawHeader = inp.rawB.venues[inp.venue][0][4] || '';
const resets = model.version === 7 ? motorDayResets(bound, inp.venue, inp.day, rawEntries) : null;
const ratings = model.version === 7 ? ratingFeatures(
  race.boats.map((b, i) => [i + 1, b.reg, b.name, b.grade, b.motorNo, null, null, null, b.series]),
  rawHeader || race.header || race.subtitle || '',
  id => racerById.get(id)?.gender,
  bound,
  inp.venue,
  resets,
) : null;
const slots = race.boats.map((b, i) => {
  const [extW, extA] = resolveExtWeightAge({
    modelVersion: model.version,
    hasOpenApiProgram,
    openapiWeight: b.weight,
    openapiAge: b.age,
    bWeight: b.bWeight,
    bAge: b.bAge,
    fanAge: racers[i].age ?? null,
  });
  const ext = [b.flying, b.late, b.avgSt, b.natTop3, b.locTop3, b.motorTop3, b.hullTop3, extW, extA, CLASS_MAP[racers[i].grade] ?? -0.33];
  const hasPv = b.previewCourse != null || b.previewStVal != null || b.tilt != null || b.propeller || (b.parts && b.parts.length);
  const pv = hasPv ? [b.previewCourse, b.previewStVal, b.tilt, b.weightAdj, b.propeller ? 1 : 0, b.parts.length] : null;
  return [i + 1, i + 1, b.motor, b.previewExh, b.hullRate, b.natWr, b.natTop2, b.locWr, b.locTop2, b.series, ext, pv, ...(ratings ? [ratings[i]] : [])];
});
const grade = resolveRaceGrade(race.title, racers.map(r => r.gender), race.gradeNumber ?? null);
const hour = Number((race.deadline || '14:00').slice(0, 2));
const pvRace = race.preview;
const meta = [isHighClass, pvRace?.windSpeed ?? null, pvRace?.windDirCode ?? null, pvRace?.waveHeight ?? null, pvRace?.waterTemp ?? null, 0, 0, +(hour >= 18), +(hour <= 11), (race.rno - 6.5) / 5.5, resolveGradeP(race.gradeNumber ?? null, grade)];
const ctx = slots.map(([frame, course], i) => assembleModelContext(
  racers[i], stadium, course, frame, season, grade, null, null,
  local[racers[i].reg]?.[inp.venue] ?? null,
  racers[i].branch === branches[Number(inp.venue) - 1],
  direct[racers[i].reg]?.[inp.venue]?.[frame - 1] ?? null,
  meta,
));
const appTri = predictRace(model, slots, ctx).trifecta
  .map(([code, p]) => [...code.split('-').map(x => Number(x) - 1), p])
  .sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2])
  .map(t => t[3]);

// Path 2: scripts/shadow/predict.mjs
const card = {
  day: inp.day,
  venue: inp.venue,
  number: inp.rno,
  clock: inp.clock,
  ids: rawEntries.map(e => e[1]),
  entries: rawEntries,
  header: rawHeader,
  grade: resolveRaceGrade(inp.title, rawEntries.map(e => racerById.get(e[1])?.gender)),
  board_only: true,
  preview: inp.pRec,
};
const shadowPayload = model.version === 7
  ? { app: 'boatrace', races: [card], candidate: model }
  : { app: 'boatrace', races: [card] };
const shadowOut = JSON.parse(execFileSync('node', ['scripts/shadow/predict.mjs'], {
  input: JSON.stringify(shadowPayload),
  encoding: 'utf8',
}));
const shadowTri = model.version === 7 ? shadowOut[0].alt : shadowOut[0].pre;
process.stdout.write(JSON.stringify({ appTri, shadowTri }));
"""
        out = json.loads(subprocess.check_output(
            ["node", "--input-type=module", "-e", script],
            cwd=ROOT,
            input=json.dumps(payload),
            text=True,
        ))
        return np.asarray(out["appTri"], dtype=np.float64), np.asarray(out["shadowTri"], dtype=np.float64)

    def _run_python_path(self, model: dict, raw_b: dict, p_rec: dict | None) -> np.ndarray:
        race_row = raw_b["venues"][self.venue][0]
        entries = race_row[3]
        header = race_row[4] if len(race_row) > 4 else ""
        genders = [self.racer_by_id[e[1]][5] for e in entries]
        grade = tm.meet_grade(self.title, genders, grade_number=p_rec.get("g") if p_rec else None)
        p_in = p_rec if p_rec else {"cl": self.clock}
        exts, pvs, meta = tm.unpack_enrichment(
            entries, p_in, rno=self.rno,
            grade=grade,
            model_version=model["version"],
            age_lookup=lambda reg: self.racer_by_id[reg][6],
        )
        exh_by_reg = {b[1]: b[13] for b in p_rec["b"]} if p_rec else {}
        slots = [
            [r[0], r[0], r[5], exh_by_reg.get(r[1]), r[7], r[9], r[10], r[11], r[12], r[8], exts[i], pvs[i]]
            for i, r in enumerate(entries)
        ]
        if model["version"] == 7:
            eff_header = header or (p_rec.get("sub") if p_rec else "") or ""
            sup = ratings.race_features(
                entries,
                eff_header,
                lambda reg: self.racer_by_id[reg][5],
                lambda reg: self.features.get("ratings", {}).get(str(reg), ratings.EMPTY_RACER),
                lambda no: self.features.get("motors", {}).get(f"{self.venue}-{no}", ratings.EMPTY_MOTOR),
            )
            for i, slot in enumerate(slots):
                slot.append(sup[i])
        season = tm.SEASONS[(int(self.day[5:7]) % 12) // 3]
        stadium = self.stadium_by_id[self.venue]
        contexts = [
            _python_context(
                self.racer_by_id[r[1]], self.features, self.local_aff, self.local_dir,
                stadium, r[0], season, grade,
                self.racer_by_id[r[1]][3] == BRANCHES[int(self.venue) - 1],
                meta,
            )
            for r in entries
        ]
        return _python_predict_race(model, slots, contexts)

    def _assert_all_paths_match(self, model_path: str, model: dict, raw_b: dict, openapi: dict | None, p_rec: dict | None, label: str):
        app_tri, shadow_tri = self._run_js_paths(model_path, raw_b, openapi, p_rec)
        py_tri = self._run_python_path(model, raw_b, p_rec)
        for name, a, b in (("app vs shadow", app_tri, shadow_tri), ("app vs python", app_tri, py_tri), ("shadow vs python", shadow_tri, py_tri)):
            max_tri = float(np.max(np.abs(a - b)))
            self.assertLess(max_tri, 1e-9, f"{label} {name} trifecta max diff={max_tri}")
            ma, mb = _marginals(a), _marginals(b)
            for m_name, va, vb in zip(("win", "top2", "top3"), ma, mb, strict=True):
                max_m = float(np.max(np.abs(va - vb)))
                self.assertLess(max_m, 1e-9, f"{label} {name} {m_name} max diff={max_m}")
        return app_tri

    def test_v6_and_v7_unified_across_old_new_b_and_all_exhibition_modes(self):
        for model_name, model_path, model in (
            ("v6", "boatrace/data/model_params.json", self.v6),
            ("v7", "scripts/shadow/v7-model.json", self.v7),
        ):
            for fmt_name, raw_b in (("old_B", self.old_today), ("new_B", self.new_today)):
                # B-only PRE
                tri_pre = self._assert_all_paths_match(model_path, model, raw_b, None, None, f"{model_name}/{fmt_name}/B_only")
                # Partial exhibition (2, 3, 4, 5 boats) and complete exhibition (6 boats)
                for exh_n in (2, 3, 4, 5, 6):
                    openapi, p_rec = self._make_openapi(exh_n)
                    self._assert_all_paths_match(model_path, model, raw_b, openapi, p_rec, f"{model_name}/{fmt_name}/exh_{exh_n}")
                if model_name == "v6" and fmt_name == "old_B":
                    v6_old_pre = tri_pre
                elif model_name == "v6" and fmt_name == "new_B":
                    # Backward compatibility: v6 B-only predictions must be identical on old 13-col and new 15-col B files
                    self.assertLess(float(np.max(np.abs(v6_old_pre - tri_pre))), 1e-12)

    def test_the_saved_card_fields_replace_an_unreachable_api(self):
        """Without the API the page computes the same forecast as the published list (export_board.py)."""
        _, p_rec = self._make_openapi(6)
        details = {"g": p_rec["g"], "sub": p_rec["sub"], "b": [b[2:11] for b in p_rec["b"]]}
        card = {**details, "cl": self.clock, "pv": None,
                "b": [[*b[:11], None, None, None, None, None, 0, 0] for b in p_rec["b"]]}
        for path, model in (("boatrace/data/model_params.json", self.v6), ("scripts/shadow/v7-model.json", self.v7)):
            saved = json.loads(json.dumps(self.new_today))
            bare = self._assert_all_paths_match(path, model, saved, None, None, "B only")
            race = saved["venues"][self.venue][0]
            race[4:] = [race[4] if len(race) > 4 else "", details]
            found = self._assert_all_paths_match(path, model, saved, None, card, "saved fields")
            self.assertGreater(float(np.max(np.abs(found - bare))), 1e-3)


if __name__ == "__main__":
    unittest.main()
