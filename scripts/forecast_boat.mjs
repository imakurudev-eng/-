// Forecasts of BOATRATE v6 with the correction of refine.mjs, and of v6 alone, for the public board and later checks.
// The inputs are assembled as in shadow/predict.mjs, which stays frozen for the running experiments.
import fs from "node:fs";
import { HIGH_CLASS_RE, resolveExtWeightAge, resolveGradeP } from "../boatrace/live-race.mjs";
import { CLASS_MAP, assembleModelContext, predictRace } from "../boatrace/race-model.mjs";
import { formRows, longLogs, refinedRace, usableRefinement } from "../boatrace/refine.mjs";

const { day, races, entries: venueEntries, long } = JSON.parse(fs.readFileSync(0, "utf8"));
const read = name => JSON.parse(fs.readFileSync(new URL(`../boatrace/data/${name}.json`, import.meta.url)));
const readOptional = name => {
  try { return read(name); } catch { return null; }
};
const model = read("model_params");
const params = read("refine_params");
const rough = readOptional("rough_water");
const state = read("form_state");
const data = read("boatrace_data");
const features = read("racer_features");
const local = read("local_affinity");
const direct = read("local_course_counts");
const racers = new Map(data.racers.map(r => [r[0], r]));
const branches = "群馬 埼玉 東京 東京 東京 静岡 愛知 愛知 三重 福井 滋賀 大阪 兵庫 徳島 香川 岡山 広島 山口 山口 福岡 福岡 福岡 佐賀 長崎".split(" ");
const season = ["winter", "spring", "summer", "autumn"][Math.floor(Number(day.slice(5, 7)) % 12 / 3)];
const usable = usableRefinement(params, model);

function forecast({ venue, number, entries, grade, clock, preview }) {
  const stadium = data.stadiums.find(s => s.jcd === venue);
  const hour = Number(clock.slice(0, 2));
  const [wind, windDir, wave, , , water] = preview?.pv ?? [];
  const g = preview?.g ?? null;
  const effective = g === 1 ? "SG" : [2, 6].includes(g) ? "G1" : grade;
  const meta = [Number(HIGH_CLASS_RE.test(preview?.sub || "")), wind ?? null, windDir ?? null, wave ?? null, water ?? null,
    0, 0, Number(hour >= 18), Number(hour <= 11), (number - 6.5) / 5.5, resolveGradeP(g, effective)];
  const slots = [], contexts = [];
  for (const e of entries) {
    const [frame, id] = e;
    const known = racers.get(id);
    const racer = known ? { reg: id, ability: known[7], eff_wr: known[9], courses: known[11], entryChanges: known[15],
      features: features.racers[id], recent: features.recent[id], tactical: features.tactical[id] } : { reg: id };
    const card = preview?.b[frame - 1];
    const [weight, age] = resolveExtWeightAge({
      modelVersion: model.version, hasOpenApiProgram: Boolean(card),
      openapiWeight: card?.[3] ?? null, openapiAge: card?.[2] ?? null,
      bWeight: e[14] ?? null, bAge: e[13] ?? null, fanAge: known?.[6] ?? null,
    });
    const ext = [...(card ? card.slice(4, 11) : Array(7).fill(null)), weight, age,
      CLASS_MAP[e[3]] ?? CLASS_MAP[known?.[4]] ?? -.33];
    const seen = card ? [card[11], card[12], card[14], card[15], card[16], card[17]] : null;
    slots.push([frame, frame, e[5], card?.[13] ?? null, e[7], e[9], e[10], e[11], e[12], e[8], ext, seen]);
    contexts.push(assembleModelContext(racer, stadium, frame, frame, season, effective, null, null, local[id]?.[venue],
      known?.[3] === branches[Number(venue) - 1], direct.counts[id]?.[venue]?.[frame - 1], meta));
  }
  const plain = predictRace(model, slots, contexts);
  const form = usable && formRows(state, features.as_of, venue, day, entries.map(e => [e[1], e[4], e[6]]), venueEntries[venue]);
  const logs = usable && longLogs(long, params, features.as_of, venue, day, number, entries.map(e => e[1]));
  const row = race => race.trifecta.toSorted(([a], [b]) => a.localeCompare(b)).map(([, p]) => p);
  return { plain: row(plain), refined: form ? row(refinedRace(model, params, slots, contexts, form, logs, rough)) : null, mixed: Boolean(form && logs) };
}

process.stdout.write(JSON.stringify(races.map(forecast)));
