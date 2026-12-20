// Only pack the known 6 courses × 2 history windows × 5 finite statistics.
// Preserve missing values and other layouts verbatim. No float32 conversion.
export function packWindows(windows) {
  if (!Array.isArray(windows) || windows.length !== 6) return windows;
  const values = new Float64Array(60);
  let offset = 0;
  for (const pair of windows) {
    if (!Array.isArray(pair) || pair.length !== 2) return windows;
    for (const stats of pair) {
      if (!Array.isArray(stats) || stats.length !== 5) return windows;
      for (const value of stats) {
        if (!Number.isFinite(value)) return windows;
        values[offset++] = value;
      }
    }
  }
  return values;
}

// Materialize just the selected course for the existing model input contract.
export function withCourseWindows(racer, course) {
  const values = racer.features;
  if (!(values instanceof Float64Array)) return racer;
  const offset = (course - 1) * 10;
  const features = [];
  features[course - 1] = [
    Array.from(values.subarray(offset, offset + 5)),
    Array.from(values.subarray(offset + 5, offset + 10)),
  ];
  return { ...racer, features };
}
