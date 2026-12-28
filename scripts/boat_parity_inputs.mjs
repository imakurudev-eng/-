import fs from "node:fs";
import { ratingFeatures } from "../boatrace/ratings.mjs";
import { HIGH_CLASS_RE, normalizeOpenApiDay, resolveGradeP, resolveRaceGrade } from "../boatrace/live-race.mjs";
import { assembleModelContext, CLASS_MAP } from "../boatrace/race-model.mjs";
import { formRows } from "../boatrace/refine.mjs";

const BRANCHES = "群馬 埼玉 東京 東京 東京 静岡 愛知 愛知 三重 福井 滋賀 大阪 兵庫 徳島 香川 岡山 広島 山口 山口 福岡 福岡 福岡 佐賀 長崎".split(" ");
const [path, date] = process.argv.slice(2);
const read = name => JSON.parse(fs.readFileSync("boatrace/data/" + name + ".json"));
const base = read("boatrace_data");
const histories = new Map(base.racers.map(row => [row[0], row]));
const extra = read("racer_features");
const locality = read("local_affinity");
const direct = read("local_course_counts").counts;
// Any values of a realistic size serve this comparison, so the published state stands in for the state before that day.
const state = { ...read("form_state"), as_of: "" };
const day = normalizeOpenApiDay(JSON.parse(fs.readFileSync(path)), date);
const season = ["winter", "spring", "summer", "autumn"][Math.floor(Number(date.slice(5, 7)) % 12 / 3)];
const rows = [];
for (const venue of day.venueCodes) {
  const stadium = base.stadiums.find(s => s.jcd === venue);
  if (!stadium) continue;
  for (const race of day.venues[venue]) {
    if (race.boats.length !== 6 || race.preview?.exhCount !== 6) continue;
    const p = race.preview;
    const hour = Number(race.deadline?.slice(0, 2) ?? 14);
    const grade = resolveRaceGrade(race.title, race.boats.map(b => histories.get(b.reg)?.[5]), race.gradeNumber);
    const meta = [Number(HIGH_CLASS_RE.test(race.subtitle)), p.windSpeed, p.windDirCode,
      p.waveHeight, p.waterTemp, 0, 0, +(hour >= 18), +(hour <= 11), (race.rno - 6.5) / 5.5,
      resolveGradeP(race.gradeNumber, grade)];
    const slots = race.boats.map(b => [b.frame, b.frame, b.motor, b.previewExh, b.hullRate, b.natWr, b.natTop2,
      b.locWr, b.locTop2, b.series, [b.flying, b.late, b.avgSt, b.natTop3, b.locTop3, b.motorTop3, b.hullTop3,
        b.weight, b.age ?? histories.get(b.reg)?.[6] ?? null, CLASS_MAP[b.grade] ?? -.33], [b.previewCourse, b.previewStVal, b.tilt, b.weightAdj,
        b.propeller ? 1 : 0, b.parts.length]]);
    const entries = race.boats.map(b => [b.frame, b.reg, b.name, b.grade, b.motorNo, null, null, null, b.series]);
    const ratings = ratingFeatures(entries, race.header || race.subtitle, id => histories.get(id)?.[5], extra, venue);
    slots.forEach((slot, i) => slot.push(ratings[i]));
    const contexts = race.boats.map(b => {
      const h = histories.get(b.reg);
      const r = { reg: b.reg, ability: h?.[7], eff_wr: h?.[9], courses: h?.[11], entryChanges: h?.[15],
        features: extra.racers[b.reg], recent: extra.recent[b.reg], tactical: extra.tactical[b.reg] };
      const home = h?.[3] === BRANCHES[Number(venue) - 1];
      return assembleModelContext(r, stadium, b.frame, b.frame, season, grade, null, null,
        locality[b.reg]?.[venue], home, direct[b.reg]?.[venue]?.[b.frame - 1], meta);
    });
    rows.push({ venue, race: race.rno, slots, contexts, form: formRows(state, state.as_of, venue, date, race.boats.map(b => [b.reg, b.motorNo, b.hullNo])) });
  }
}
if (rows.length < 100) throw new Error("Insufficient complete real exhibition races: " + rows.length);
process.stdout.write(JSON.stringify(rows.slice(0, 100)));
