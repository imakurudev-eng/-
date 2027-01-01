// The second forecast after the exhibition: with the venue's own times of the exhibition (one lap, turn, straight) on top.
// Loaded when the switch on the page is used. Reference, fit and check: scripts/fit_boat_site.py. Both must agree within 1e-9.
import { summarizeRace } from "./race-model.mjs?v=7-support1";

const BOATS = [0, 1, 2, 3, 4, 5];

// race: a forecast of predictRace() or refinedRace(). times: [lap, turn, straight] in seconds by frame, all known.
export function siteRace({ sd, cut, weights }, race, times) {
  const mean = sd.map((_, c) => times.reduce((total, row) => total + row[c], 0) / 6);
  const x = times.map(row => row.map((v, c) => Math.min(cut, Math.max(-cut, (mean[c] - v) / sd[c]))));
  const lift = weights.map(w => x.map(row => Math.exp(row.reduce((total, v, c) => total + v * w[c], 0))));
  const p = Object.fromEntries(race.trifecta);
  const sum = values => values.reduce((a, b) => a + b, 0);
  const cube = BOATS.map(i => BOATS.map(j => BOATS.map(k => p[`${i + 1}-${j + 1}-${k + 1}`] ?? 0)));
  const share = (values, k) => {
    const raised = values.map((v, i) => v * lift[k][i]);
    return raised.map(v => v / sum(raised));
  };
  const first = share(cube.map(rows => sum(rows.map(sum))), 0);
  const tickets = [];
  for (const i of BOATS) {
    const second = share(cube[i].map(sum), 1);
    for (const j of BOATS) {
      const third = share(cube[i][j], 2);
      for (const k of BOATS) if (i !== j && i !== k && j !== k) tickets.push(first[i] * second[j] * third[k]);
    }
  }
  return summarizeRace(tickets);
}

export async function loadSiteForecast() {
  const reply = await fetch(new URL("./data/site_exhibition.json?v=1", import.meta.url));
  if (!reply.ok) throw new Error(`site_exhibition.json: ${reply.status}`);
  const params = await reply.json();
  return (race, times) => siteRace(params, race, times);
}
