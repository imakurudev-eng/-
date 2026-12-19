// Build a compact rank lookup only for markets with manual inputs. A new
// prediction has new arrays, so corrections and withdrawals cannot reuse ranks.
const ranks = new WeakMap();
const markets = { "3t": "trifecta", "3f": "trio", q: "quinella", ex: "exacta" };
const keyOf = ([a, b, c], n, triple) => triple ? (a * n + b) * n + c : a * n + b;

export function quotedTickets(horses, pred, odds, source = null) {
  if (!odds.size) return [];
  const n = horses.length;
  const positions = new Map(horses.map((h, i) => [h.u, i]));
  const items = [];
  for (const [key, value] of odds) {
    const [type, code] = key.split(":");
    const list = pred[markets[type]];
    if (!list?.length || (source && list !== source)) continue;
    const triple = type === "3t" || type === "3f";
    const ids = code.split(/[-→]/).map(u => positions.get(Number(u)));
    if (ids.length !== (triple ? 3 : 2) || ids.some(i => i == null)) continue;
    if (type === "q" || type === "3f") ids.sort((a,b) => a-b);
    let index = ranks.get(list);
    if (!index) {
      index = new Uint16Array(triple ? n*n*n : n*n);
      list.forEach((row, rank) => { index[keyOf(row, n, triple)] = rank + 1; });
      ranks.set(list, index);
    }
    const rank = index[keyOf(ids, n, triple)] - 1;
    if (rank < 0) continue;
    const row = list[rank];
    const prob = row[row.length-1];
    items.push({ key, code, prob, rank, head: horses[row[0]].u, ev: prob * value });
  }
  return items;
}
