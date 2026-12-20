// Each Pages build supplies content-addressed venue files. Local checkouts and
// old cached HTML can always use the original, version-checked history pair.
const DECODED_LIMIT = 3;

// Keep a lossless copy for offline revisits without retaining thousands of
// small arrays per venue. Compression is optional on older mobile browsers.
async function archive(row) {
  const blob = new Blob([JSON.stringify(row)]);
  if (typeof CompressionStream === "function" && typeof DecompressionStream === "function") {
    try {
      const stream = blob.stream().pipeThrough(new CompressionStream("gzip"));
      return { gzip: true, blob: await new Response(stream).blob() };
    } catch { /* retain the plain blob */ }
  }
  return { gzip: false, blob };
}

export function venueData(day, manifest, request = fetch, pinned = () => false) {
  const files = new Map(manifest.split(" ").filter(x => /^\d{2}-[a-f0-9]{16}$/.test(x))
    .map(x => [x.slice(0, 2), x]));
  const cache = new Map();
  const pending = new Map();
  // Bounded by the manifest (one entry per venue) and scoped to this generation.
  const archived = new Map();
  let full;

  function remember(jcd, row) {
    cache.set(jcd, row);
    for (const [key, value] of cache) {
      if (cache.size <= DECODED_LIMIT) break;
      if (key === jcd || pinned(key)) continue;
      cache.delete(key);
      // Legacy full-history fallbacks already retain their source rows.
      if (files.has(key) && !full) archived.set(key, archive(value).catch(() => null));
    }
    return row;
  }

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
    if (archived.has(jcd)) {
      const copy = await archived.get(jcd);
      archived.delete(jcd);
      if (copy) {
        try {
          const body = copy.gzip ? copy.blob.stream().pipeThrough(new DecompressionStream("gzip")) : copy.blob;
          return await new Response(body).json();
        } catch { /* retry the versioned source */ }
      }
    }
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
        pending.set(jcd, load(jcd).then(row => remember(jcd, row))
          .finally(() => pending.delete(jcd)));
      }
      return pending.get(jcd);
    },
  };
}
