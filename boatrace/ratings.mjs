const racerDefault = [0, 1, 0];
const motorDefault = [0, 1, 0, 0, 0];
const classes = { A1: 1, A2: .33, B1: -.33, B2: -1 };
export const neutralRatings = [...racerDefault, ...motorDefault, 0, 0, 0, 0, 0, 0, -.33, 0, 0, 0];

export function ratingFeatures(entries, header, gender, features, venue, resets = new Set()) {
  const state = entries.map(e => [
    ...(features?.racer?.(e[1]) ?? features?.ratings?.[e[1]] ?? racerDefault),
    ...(e[4] == null || resets.has(e[4]) ? motorDefault :
      features?.motor?.(venue + "-" + e[4]) ?? features?.motors?.[venue + "-" + e[4]] ?? motorDefault),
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

// Packing releases the parsed dictionaries after the model bundle is bound.
export function bindRatingState(features) {
  const pack = (source, width) => {
    const keys = Object.keys(source || {});
    const data = new Float64Array(keys.length * width);
    const offsets = new Map();
    keys.forEach((key, i) => {
      offsets.set(key, i * width);
      data.set(source[key].slice(0, width), i * width);
    });
    return key => {
      const offset = offsets.get(String(key));
      return offset === undefined ? null : data.subarray(offset, offset + width);
    };
  };
  return {
    racer: pack(features.ratings, 3),
    motor: pack(features.motors, 5),
    motor_last_days: features.motor_last_days,
    motor_venue_days: features.motor_venue_days,
    motor_exchange_days: features.motor_exchange_days,
    motor_zero_majority: features.motor_zero_majority,
    rated_day: features.rated_day,
  };
}

export function motorDayResets(features, venue, raceDay, entries) {
  const reset = new Set();
  if (!features || !raceDay || !entries?.length) return reset;
  const day = Date.parse(raceDay + "T00:00:00Z") / 86400000;
  const zeros = new Map();
  for (const e of entries) {
    if (e[4] != null) zeros.set(e[4], (zeros.get(e[4]) ?? true) && e[5] === 0);
  }
  const majority = zeros.size > 0 && [...zeros.values()].filter(Boolean).length * 2 >= zeros.size;
  const previous = features.motor_venue_days?.[venue] ?? -Infinity;
  const venueReset = (majority && features.motor_zero_majority?.[venue] === false) ||
    (features.motor_exchange_days?.[venue] || []).some(d => previous < d && d <= day);
  if (venueReset) return new Set(zeros.keys());
  for (const [no, zero] of zeros) {
    const key = venue + "-" + no;
    const row = features.motor?.(key) ?? features.motors?.[key];
    const elapsed = day - (features.motor_last_days?.[key] ?? day);
    if (elapsed > 85 || (zero && elapsed >= 14 && Math.round((row?.[4] ?? 0) * 120) >= 10)) reset.add(no);
  }
  return reset;
}
