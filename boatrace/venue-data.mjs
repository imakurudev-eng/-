// Each Pages build supplies content-addressed venue files. Local checkouts and
// old cached HTML can always use the original, version-checked history pair.
export function venueData(day, manifest, request = fetch) {
  const files = new Map(manifest.split(" ").filter(x => /^\d{2}-[a-f0-9]{16}$/.test(x))
    .map(x => [x.slice(0, 2), x]));
  const cache = new Map();
  const pending = new Map();
  let full;

  async function read(path) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const r = await request("./data/" + path + ".json", { signal: controller.signal });
      if (!r.ok) throw Error("HTTP " + r.status);
      return await r.json();
    } finally {
      clearTimeout(timeout);
    }
  }

  async function load(jcd) {
    if (files.has(jcd)) {
      try {
        const row = await read("venues/" + files.get(jcd));
        if (row.jcd === jcd && row.as_of === day && row.affinity && row.courses) return row;
      } catch { /* Fall back to the original files, without combining generations. */ }
    }
    full ??= Promise.all([read("local_affinity"), read("local_course_counts")]).catch(err => {
      full = null;
      throw err;
    });
    const [affinity, courses] = await full;
    if (affinity._as_of !== day || courses.as_of !== day || !courses.counts) {
      full = null;
      throw Error("Local history dates are inconsistent");
    }
    const extract = source => {
      const values = {};
      for (const reg in source) if (source[reg]?.[jcd]) values[reg] = source[reg][jcd];
      return values;
    };
    return { jcd, as_of: day, affinity: extract(affinity), courses: extract(courses.counts) };
  }

  return {
    has: jcd => cache.has(jcd),
    get: jcd => cache.get(jcd),
    ensure(jcd) {
      if (cache.has(jcd)) return Promise.resolve(cache.get(jcd));
      if (!pending.has(jcd)) {
        pending.set(jcd, load(jcd).then(row => {
          cache.set(jcd, row);
          return row;
        }).finally(() => pending.delete(jcd)));
      }
      return pending.get(jcd);
    },
  };
}
