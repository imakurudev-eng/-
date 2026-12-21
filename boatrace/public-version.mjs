// Branch URLs can stay cached on an edge after a successful push, even with a query string.
// Resolve only a public commit ID. No credentials or write access in the browser.
export async function publicRevision(branch, request = fetch) {
  if (!["jra-weights", "race-records", "main", "jra-results", "boat-odds"].includes(branch)) return null;
  try {
    const r = await request("https://api.github.com/repos/imakurudev-eng/-/commits/" + branch, {
      cache: "no-store", headers: { Accept: "application/vnd.github.sha" },
      signal: AbortSignal.timeout(3000),
    });
    if (!r.ok) return null;
    const revision = (await r.text()).trim();
    return /^[a-f0-9]{40}$/.test(revision) ? revision : null;
  } catch {
    return null;
  }
}
