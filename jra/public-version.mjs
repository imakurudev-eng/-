// Resolve public GitHub branch commit SHA so raw.githubusercontent.com fetches
// bypass stale CDN edge caches without credentials or write access.
const ALLOWED_BRANCHES = new Set(["jra-weights", "jra-results", "jra-odds", "race-records", "main"]);

export async function publicRevision(branch, request = fetch) {
  if (!ALLOWED_BRANCHES.has(branch)) return null;
  try {
    const res = await request("https://api.github.com/repos/imakurudev-eng/-/commits/" + branch, {
      cache: "no-store",
      headers: { Accept: "application/vnd.github.sha" },
      signal: AbortSignal.timeout(3000),
    });
    if (!res.ok) return null;
    const revision = (await res.text()).trim();
    return /^[a-f0-9]{40}$/.test(revision) ? revision : null;
  } catch {
    return null;
  }
}
