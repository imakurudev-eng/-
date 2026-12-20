import fs from "node:fs";
import { ratingFeatures } from "../boatrace/ratings.mjs";
import { normalizeOpenApiDay } from "../boatrace/live-race.mjs";
import { assembleModelContext, CLASS_MAP } from "../boatrace/race-model.mjs";

const [path, date] = process.argv.slice(2);
const read = name => JSON.parse(fs.readFileSync("boatrace/data/" + name + ".json"));
const base = read("boatrace_data");
const histories = new Map(base.racers.map(row => [row[0], row]));
const extra = read("racer_features");
const locality = read("local_affinity");
const direct = read("local_course_counts").counts;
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
    const meta = [Number(/優勝|準優|ドリーム|特選/.test(race.subtitle)), p.windSpeed, p.windDirCode,
      p.waveHeight, p.waterTemp, 0, 0, +(hour >= 18), +(hour <= 11), (race.rno - 6.5) / 5.5,
      [1, 2, 6].includes(race.gradeNumber) ? 1 : [3, 4].includes(race.gradeNumber) ? .5 : 0];
    const slots = race.boats.map(b => [b.frame, b.frame, b.motor, b.previewExh, b.hullRate, b.natWr, b.natTop2,
      b.locWr, b.locTop2, b.series, [b.flying, b.late, b.avgSt, b.natTop3, b.locTop3, b.motorTop3, b.hullTop3,
        b.weight, b.age, CLASS_MAP[b.grade] ?? -.33], [b.previewCourse, b.previewStVal, b.tilt, b.weightAdj,
        b.propeller ? 1 : 0, b.parts.length]]);
    const entries = race.boats.map(b => [b.frame, b.reg, b.name, b.grade, b.motorNo, null, null, null, b.series]);
    const ratings = ratingFeatures(entries, race.subtitle, id => histories.get(id)?.[5], extra, venue);
    slots.forEach((slot, i) => slot.push(ratings[i]));
    const contexts = race.boats.map(b => {
      const h = histories.get(b.reg);
      const r = { reg: b.reg, ability: h?.[7], eff_wr: h?.[9], courses: h?.[11], entryChanges: h?.[15],
        features: extra.racers[b.reg], recent: extra.recent[b.reg], tactical: extra.tactical[b.reg] };
      return assembleModelContext(r, stadium, b.frame, b.frame, season, race.modelGrade, null, null,
        locality[b.reg]?.[venue], false, direct[b.reg]?.[venue]?.[b.frame - 1], meta);
    });
    rows.push({ venue, race: race.rno, slots, contexts });
  }
}
if (rows.length < 100) throw new Error("Insufficient complete real exhibition races: " + rows.length);
process.stdout.write(JSON.stringify(rows.slice(0, 100)));
