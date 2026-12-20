const racerDefault = [0, 1, 0];
const motorDefault = [0, 1, 0, 0, 0];
const classes = { A1: 1, A2: .33, B1: -.33, B2: -1 };
export const neutralRatings = [...racerDefault, ...motorDefault, 0, 0, 0, 0, 0, 0, -.33, 0, 0, 0];

export function ratingFeatures(entries, header, gender, features, venue) {
  const state = entries.map(e => [
    ...(features?.ratings?.[e[1]] ?? racerDefault),
    ...(e[4] == null ? motorDefault : features?.motors?.[venue + "-" + e[4]] ?? motorDefault),
  ]);
  const combined = state.map(row => row[0] + .6 * row[3]);
  const mean = combined.reduce((a, b) => a + b, 0) / combined.length;
  const flags = [Number(/進入固定/.test(header)), Number(/優勝/.test(header) && !/準優/.test(header)),
    Number(/準優/.test(header)), Number(/ドリーム|特選|特別|選抜/.test(header))];
  return entries.map((e, i) => {
    const series = (String(e[8] ?? "").match(/[1-6]/g) ?? []).map(Number);
    const last = series.pop();
    const recent = last == null ? 0 : (3.5 - last) / 3;
    const delta = series.length ? (series.reduce((a, b) => a + b, 0) / series.length - last) / 3 : 0;
    return [...state[i], combined[i] - mean, ...flags, Number(flags.slice(1).some(Boolean)),
      classes[e[3]] ?? -.33, +(gender(e[1]) === "F"), recent, delta];
  });
}
