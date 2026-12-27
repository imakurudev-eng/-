import { publicRevision } from "./public-version.mjs?v=3";

const RAW_BASE = "https://raw.githubusercontent.com/imakurudev-eng/-/";

export const TRIFECTA_CODES = (() => {
  const out = [];
  for (let i = 1; i <= 6; i++) {
    for (let j = 1; j <= 6; j++) {
      if (j === i) continue;
      for (let k = 1; k <= 6; k++) {
        if (k === i || k === j) continue;
        out.push(`${i}-${j}-${k}`);
      }
    }
  }
  return out;
})();

export const QUINELLA_CODES = (() => {
  const out = [];
  for (let i = 1; i <= 6; i++) {
    for (let j = i + 1; j <= 6; j++) {
      out.push(`${i}=${j}`);
    }
  }
  return out;
})();

const jstClockFmt = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

function formatJstClock(isoOrMs) {
  const t = typeof isoOrMs === "number" ? isoOrMs : Date.parse(isoOrMs);
  if (!Number.isFinite(t)) return "";
  return jstClockFmt.format(new Date(t));
}

// While the commit lookup is rate limited, the branch URL can return a copy that is minutes old.
export function isOlderFeed(current, next) {
  if (!current || !next) return false;
  if (current.date !== next.date) return next.date < current.date;
  const shown = Date.parse(current.updated_at);
  const incoming = Date.parse(next.updated_at);
  // A copy without a readable time never replaces one that has it.
  if (Number.isFinite(shown) !== Number.isFinite(incoming)) return Number.isFinite(shown);
  if (Number.isFinite(shown) && shown !== incoming) return incoming < shown;
  return Object.keys(next.races || {}).length < Object.keys(current.races || {}).length;
}

export async function fetchBoatOddsFeed(request = fetch) {
  const rev = await publicRevision("boat-odds", request);
  const fetchFrom = async ref => {
    const res = await request(`${RAW_BASE}${ref}/odds.json`, {
      cache: ref === "boat-odds" ? "no-store" : "default",
      signal: AbortSignal.timeout(8000),
    });
    if (!res.ok) return null;
    const data = await res.json();
    if (!data || typeof data.date !== "string" || !data.races || typeof data.races !== "object") {
      return null;
    }
    return data;
  };
  try {
    if (rev) {
      const pinned = await fetchFrom(rev);
      if (pinned) return { feed: pinned, revision: rev };
    }
  } catch {
    // Fall back to direct branch URL below.
  }
  try {
    const direct = await fetchFrom("boat-odds");
    return { feed: direct, revision: rev };
  } catch {
    return { feed: null, revision: null };
  }
}

export function extractRaceAutoOdds(feed, activeRace) {
  if (!feed || !activeRace?.race || feed.date !== activeRace.date) return null;
  const key = `${activeRace.jcd}-${activeRace.race.rno}`;
  const row = feed.races?.[key];
  if (!row || !Array.isArray(row.trifecta) || row.trifecta.length !== 120) return null;
  if (!Array.isArray(row.ids) || row.ids.length !== 6) return null;

  const boats = activeRace.race.boats || [];
  if (!boats.length) return null;
  for (const b of boats) {
    if (b.frame >= 1 && b.frame <= 6 && b.reg > 0 && row.ids[b.frame - 1] !== b.reg) {
      return null;
    }
  }

  const map = new Map();
  for (let i = 0; i < 120; i++) {
    const v = row.trifecta[i];
    if (typeof v === "number" && Number.isFinite(v) && v >= 1.0) {
      map.set(TRIFECTA_CODES[i], v);
    }
  }

  let quinellaMap = null;
  if (Array.isArray(row.quinella) && row.quinella.length === 15) {
    const qm = new Map();
    for (let i = 0; i < 15; i++) {
      const v = row.quinella[i];
      if (typeof v === "number" && Number.isFinite(v) && v >= 1.0) {
        qm.set(QUINELLA_CODES[i], v);
      }
    }
    if (qm.size > 0) quinellaMap = qm;
  }

  if (map.size === 0 && !quinellaMap) return null;
  return {
    map,
    quinellaMap,
    meta: {
      deadline: row.deadline || activeRace.race.deadline || "",
      oddsUpdated: row.odds_updated || null,
      fetchedAt: row.fetched_at || null,
      leadSec: Number.isFinite(row.lead_sec) ? row.lead_sec : null,
      scratched: Array.isArray(row.scratched) ? row.scratched : [],
      count: map.size,
      quinellaCount: quinellaMap ? quinellaMap.size : 0,
    },
  };
}

// The forecast and the odds about 4 minutes before the deadline combine as forecast^a × (1 / odds)^b.
// PROB gives the chance of a ticket, SHARE its part of the pool when sales close. Fit and check: docs/boat-odds-ev.md.
const TRIFECTA_PROB = [0.61, 0.53];
const TRIFECTA_SHARE = [0.25, 0.79];
const QUINELLA_SHARE = [0.54, 0.42];
const PAYOUT_RATE = 0.75;

function pooled(rows, odds, [a, b]) {
  const weights = rows.map(([code, p]) => p ** a * odds.get(code) ** -b);
  const total = weights.reduce((sum, w) => sum + w, 0);
  return weights.map(w => w / total);
}

// code → chance and expected payout of each ticket on sale. Null unless the odds cover the whole pool.
function estimateReturns(rows, odds, share, prob = null) {
  let sold = 0;
  for (const v of odds?.values() ?? []) sold += 1 / v;
  if (Math.abs(sold * PAYOUT_RATE - 1) > 0.1) return null;
  const onSale = rows.filter(([code]) => odds.has(code));
  const mass = onSale.reduce((sum, [, p]) => sum + p, 0);
  const chance = prob ? pooled(onSale, odds, prob).map(q => q * mass) : onSale.map(([, p]) => p);
  const shares = pooled(onSale, odds, share);
  return new Map(onSale.map(([code], i) => [code, { prob: chance[i], payout: PAYOUT_RATE / shares[i] }]));
}

const validOdds = v => typeof v === "number" && Number.isFinite(v) && v >= 1.0;

// code → { prob, odds, payout, ev, source } of each 3連単 with odds. Typed odds count as the payout.
// Without the odds of the whole pool the forecast stands alone, and payout equals the odds.
export function trifectaReturns(
  trifecta,
  { autoOdds = null, manualOdds = null, isRefundCode = () => false } = {},
) {
  const rows = trifecta.filter(([code, p]) => p > 0 && !isRefundCode(code));
  const market = estimateReturns(rows, autoOdds, TRIFECTA_SHARE, TRIFECTA_PROB);
  const out = new Map();
  for (const [code, p] of rows) {
    const manual = manualOdds?.get(code);
    const source = validOdds(manual) ? "manual" : "auto";
    const odds = source === "manual" ? manual : autoOdds?.get(code);
    if (!validOdds(odds)) continue;
    const estimate = market?.get(code);
    const prob = estimate?.prob ?? p;
    const payout = source === "manual" ? odds : estimate?.payout ?? odds;
    out.set(code, { prob, odds, payout, ev: prob * payout, source, adjusted: Boolean(estimate) });
  }
  return out;
}

export function rankTopEvTrifectas(
  trifecta,
  { autoOdds = null, manualOdds = null, isRefundCode = () => false, head = "all", limit = 10 } = {},
) {
  if (!Array.isArray(trifecta) || trifecta.length === 0) {
    return { items: [], totalWithOdds: 0, plusCount: 0, hasAuto: false, hasManual: false };
  }

  const returns = trifectaReturns(trifecta, { autoOdds, manualOdds, isRefundCode });
  const ranked = [];
  // The rank is that of the forecast among all non-refund combinations (trifecta is sorted by probability desc).
  let probRank = 0;
  for (const [code, , winner] of trifecta) {
    if (isRefundCode(code)) continue;
    probRank++;
    const row = returns.get(code);
    if (!row || (head !== "all" && String(winner) !== String(head))) continue;
    ranked.push({ code, ...row, fairOdds: 1 / row.prob, probRank, winner });
  }

  ranked.sort((a, b) => (b.ev - a.ev) || (b.prob - a.prob) || a.code.localeCompare(b.code));
  return {
    items: ranked.slice(0, Math.max(0, limit)),
    totalWithOdds: ranked.length,
    plusCount: ranked.filter(row => row.ev >= 1.0).length,
    hasAuto: ranked.some(row => row.source === "auto"),
    hasManual: ranked.some(row => row.source === "manual"),
  };
}

export function aggregateQuinellaProbs(trifecta, { isRefundCode = () => false } = {}) {
  if (!Array.isArray(trifecta) || trifecta.length === 0) return [];
  const totals = new Map();
  for (let i = 0; i < trifecta.length; i++) {
    const [code, p] = trifecta[i];
    if (isRefundCode(code) || !(p > 0)) continue;
    const parts = String(code).split("-");
    if (parts.length < 2) continue;
    const f1 = Number(parts[0]);
    const f2 = Number(parts[1]);
    if (!(f1 >= 1 && f1 <= 6 && f2 >= 1 && f2 <= 6 && f1 !== f2)) continue;
    const a = f1 < f2 ? f1 : f2;
    const b = f1 < f2 ? f2 : f1;
    const qCode = `${a}=${b}`;
    const prev = totals.get(qCode);
    if (prev) prev.prob += p;
    else totals.set(qCode, { code: qCode, a, b, prob: p });
  }
  const rows = [...totals.values()];
  rows.sort((x, y) => (y.prob - x.prob) || (x.a - y.a) || (x.b - y.b));
  for (let i = 0; i < rows.length; i++) {
    rows[i].probRank = i + 1;
  }
  return rows;
}

export function rankValueQuinellas(
  trifecta,
  { autoQuinella = null, isRefundCode = () => false, minEv = 1.0, maxPick = 6, fallbackCount = 3, showAll = false } = {},
) {
  if (!Array.isArray(trifecta) || trifecta.length === 0 || !autoQuinella || autoQuinella.size === 0) {
    return { items: [], totalWithOdds: 0, plusCount: 0, mode: "empty" };
  }
  const probs = aggregateQuinellaProbs(trifecta, { isRefundCode });
  const market = estimateReturns(probs.map(row => [row.code, row.prob]), autoQuinella, QUINELLA_SHARE);
  const ranked = [];
  for (let i = 0; i < probs.length; i++) {
    const row = probs[i];
    const odds = autoQuinella.get(row.code);
    if (!validOdds(odds)) continue;
    const payout = market?.get(row.code)?.payout ?? odds;
    ranked.push({
      code: row.code,
      a: row.a,
      b: row.b,
      prob: row.prob,
      odds,
      payout,
      ev: row.prob * payout,
      fairOdds: 1 / row.prob,
      probRank: row.probRank,
      source: "auto",
    });
  }
  ranked.sort((x, y) => (y.ev - x.ev) || (y.prob - x.prob) || x.code.localeCompare(y.code));
  let plusCount = 0;
  for (let i = 0; i < ranked.length; i++) {
    if (ranked[i].ev >= minEv) plusCount++;
  }
  let items;
  let mode;
  if (showAll) {
    items = ranked;
    mode = "all";
  } else if (plusCount > 0) {
    items = ranked.filter(x => x.ev >= minEv).slice(0, Math.max(1, maxPick));
    mode = "value";
  } else {
    items = ranked.slice(0, Math.max(0, fallbackCount));
    mode = "reference";
  }
  return {
    items,
    totalWithOdds: ranked.length,
    plusCount,
    mode,
  };
}

// Odds taken before a postponed deadline moved. The collector takes them again at the new T-4min.
export function isProvisionalOdds(autoMeta) {
  return autoMeta?.leadSec != null && autoMeta.leadSec > 270;
}

export function oddsScheduleInfo(activeRace, autoMeta, nowMs = Date.now()) {
  if (!activeRace?.race) {
    return { state: "manual", badge: "手入力", message: "各買い目の発売オッズを入力すると期待値順に上位10通りを表示します。", nextPollMs: null };
  }
  const dlStr = autoMeta?.deadline || activeRace.race.deadline || "";
  if (autoMeta) {
    const fetchedClock = formatJstClock(autoMeta.fetchedAt);
    const bits = [];
    if (fetchedClock) bits.push(`${fetchedClock} JST取得`);
    if (autoMeta.oddsUpdated) bits.push(`公式更新 ${autoMeta.oddsUpdated}`);
    if (dlStr) bits.push(`締切予定 ${dlStr}`);
    const taken = `${bits.join(" · ")}（${autoMeta.count}/120通り）`;
    if (isProvisionalOdds(autoMeta)) {
      // Keep the odds on display, and wait for the regular ones by the postponed deadline.
      const wait = oddsScheduleInfo({ ...activeRace, race: { ...activeRace.race, deadline: dlStr } }, null, nowMs);
      const outlook = wait.state === "upcoming"
        ? `締切約4分前（${formatJstClock(Date.parse(`${activeRace.date}T${dlStr}:00+09:00`) - 240 * 1000)}頃）に自動で再取得します`
        : wait.state === "imminent"
          ? "締切4分前オッズの反映待ちです。自動で再確認します"
          : "締切4分前オッズの記録はありません";
      return {
        state: wait.state,
        badge: wait.state === "closed" ? "繰下げ前の仮オッズ" : "仮オッズ（再取得待ち）",
        message: `締切繰下げ前の仮オッズ：${taken}。${outlook}。`,
        nextPollMs: wait.nextPollMs,
      };
    }
    return {
      state: "captured",
      badge: "締切4分前オッズ",
      message: taken,
      nextPollMs: null,
    };
  }

  const todayJst = new Date(nowMs + 9 * 3600000).toISOString().slice(0, 10);
  if (activeRace.date !== todayJst || !/^\d{2}:\d{2}$/.test(dlStr)) {
    return {
      state: "closed",
      badge: "未取得",
      message: "このレースの締切4分前オッズは未取得です（下の買い目欄に手入力すると期待値TOP10を算出します）。",
      nextPollMs: null,
    };
  }
  const dlMs = Date.parse(`${activeRace.date}T${dlStr}:00+09:00`);
  const leadSec = (dlMs - nowMs) / 1000;
  const targetClock = formatJstClock(dlMs - 240 * 1000);

  if (leadSec > 235) {
    // The collector commit lands a few seconds after T-4min.
    const nextPollMs = Math.max(5000, Math.min(dlMs - 235 * 1000 - nowMs, 3600 * 1000));
    return {
      state: "upcoming",
      badge: `${targetClock}頃 自動取得`,
      message: `締切予定 ${dlStr} の約4分前（${targetClock}頃）に公式3連単オッズを自動取得し、期待値の高い順に10通り表示します。`,
      nextPollMs,
    };
  }
  if (leadSec >= -90) {
    return {
      state: "imminent",
      badge: "4分前オッズ取得中",
      message: `締切4分前オッズ（${targetClock}頃）を取得・反映待ちです。自動で再確認します。`,
      // Each check costs one of the 60 GitHub API calls an hour. Slow down once the usual arrival has passed.
      nextPollMs: leadSec >= 180 ? 20000 : 45000,
    };
  }
  return {
    state: "closed",
    badge: "記録なし",
    message: "このレースの締切4分前オッズ記録はありません（手入力オッズで期待値TOP10を算出できます）。",
    nextPollMs: null,
  };
}

/**
 * Expand a boatrace formation block (A - B - C) excluding duplicate boat numbers.
 */
export function expandBoatFormation(first, second, third) {
  const out = [];
  for (const a of first) {
    for (const b of second) {
      if (b === a) continue;
      for (const c of third) {
        if (c === a || c === b) continue;
        out.push(`${a}-${b}-${c}`);
      }
    }
  }
  return out;
}

/**
 * Losslessly compress 3連単 EV items into exact Teleboat formations (zero surplus/duplicate combos).
 */
export function buildBoatFormations(items) {
  if (!Array.isArray(items) || items.length === 0) return [];
  const byCode = new Map();
  for (const item of items) {
    const parts = String(item?.code || "").split("-").map(Number);
    if (parts.length !== 3) continue;
    const [f1, f2, f3] = parts;
    if (!(f1 >= 1 && f1 <= 6 && f2 >= 1 && f2 <= 6 && f3 >= 1 && f3 <= 6)) continue;
    if (f1 === f2 || f2 === f3 || f1 === f3) continue;
    if (!byCode.has(item.code)) {
      byCode.set(item.code, { ...item, f1, f2, f3 });
    }
  }
  if (byCode.size === 0) return [];

  // Step 1: Group by (f1, f2) -> sorted third leg list.
  const pairGroups = new Map();
  for (const t of byCode.values()) {
    const pk = `${t.f1}-${t.f2}`;
    let g = pairGroups.get(pk);
    if (!g) {
      g = { first: [t.f1], second: [t.f2], third: [], tickets: [] };
      pairGroups.set(pk, g);
    }
    g.third.push(t.f3);
    g.tickets.push(t);
  }
  for (const g of pairGroups.values()) g.third.sort((a, b) => a - b);

  // Step 2: Merge same-first groups whenever unioned (second, third) expands to the EXACT ticket set (e.g. 1-2,3-2,3,4,5).
  const mergedByFirst = [];
  for (const g of pairGroups.values()) {
    const target = mergedByFirst.find(b => {
      if (b.first[0] !== g.first[0]) return false;
      const mergedSecond = [...new Set([...b.second, ...g.second])].sort((a, b2) => a - b2);
      const mergedThird = [...new Set([...b.third, ...g.third])].sort((a, b2) => a - b2);
      const exp = expandBoatFormation(b.first, mergedSecond, mergedThird);
      if (exp.length !== b.tickets.length + g.tickets.length) return false;
      const codeSet = new Set([...b.tickets, ...g.tickets].map(t => t.code));
      return exp.every(c => codeSet.has(c));
    });
    if (target) {
      target.second = [...new Set([...target.second, ...g.second])].sort((a, b) => a - b);
      target.third = [...new Set([...target.third, ...g.third])].sort((a, b) => a - b);
      target.tickets = [...target.tickets, ...g.tickets];
    } else {
      mergedByFirst.push({ first: g.first.slice(), second: g.second.slice(), third: g.third.slice(), tickets: g.tickets.slice() });
    }
  }

  // Step 3: Merge across different first boats when unioned (first, second, third) expands to the EXACT ticket set.
  const blocks = [];
  for (const g of mergedByFirst) {
    const target = blocks.find(b => {
      const mergedFirst = [...new Set([...b.first, ...g.first])].sort((a, b2) => a - b2);
      const mergedSecond = [...new Set([...b.second, ...g.second])].sort((a, b2) => a - b2);
      const mergedThird = [...new Set([...b.third, ...g.third])].sort((a, b2) => a - b2);
      const exp = expandBoatFormation(mergedFirst, mergedSecond, mergedThird);
      if (exp.length !== b.tickets.length + g.tickets.length) return false;
      const codeSet = new Set([...b.tickets, ...g.tickets].map(t => t.code));
      return exp.every(c => codeSet.has(c));
    });
    if (target) {
      target.first = [...new Set([...target.first, ...g.first])].sort((a, b) => a - b);
      target.second = [...new Set([...target.second, ...g.second])].sort((a, b) => a - b);
      target.third = [...new Set([...target.third, ...g.third])].sort((a, b) => a - b);
      target.tickets = [...target.tickets, ...g.tickets];
    } else {
      blocks.push({ first: g.first.slice(), second: g.second.slice(), third: g.third.slice(), tickets: g.tickets.slice() });
    }
  }

  return blocks.map(blk => {
    blk.tickets.sort((a, b) => (b.ev - a.ev) || (b.prob - a.prob) || a.code.localeCompare(b.code));
    const count = blk.tickets.length;
    const maxEv = blk.tickets[0].ev;
    const avgEv = blk.tickets.reduce((s, t) => s + t.ev, 0) / count;
    const totalProb = blk.tickets.reduce((s, t) => s + t.prob, 0);
    const oddsList = blk.tickets.map(t => t.odds);
    return {
      first: blk.first,
      second: blk.second,
      third: blk.third,
      display: `${blk.first.join(",")}-${blk.second.join(",")}-${blk.third.join(",")}`,
      count,
      maxEv,
      avgEv,
      totalProb,
      minOdds: Math.min(...oddsList),
      maxOdds: Math.max(...oddsList),
      tickets: blk.tickets,
    };
  }).sort((a, b) => (b.maxEv - a.maxEv) || (b.count - a.count) || a.display.localeCompare(b.display));
}

export function formatBoatCopyMemo(blocks, { title = "", totalTickets = 0, quinellas = [] } = {}) {
  const lines = [];
  if (title) lines.push(`【${title}】`);
  (blocks || []).forEach((blk, i) => {
    lines.push(`${i + 1}. ${blk.display}（${blk.count}点 / 最大EV ${blk.maxEv.toFixed(2)}）`);
  });
  const count = totalTickets || (blocks || []).reduce((s, b) => s + b.count, 0);
  if (blocks?.length) {
    lines.push(`合計 ${count}点（${blocks.length}組・余剰0点）`);
  }
  const qPlus = (quinellas || []).filter(q => q.ev >= 1.0);
  if (qPlus.length > 0) {
    lines.push(`【2連複 EV≥1.0】 ${qPlus.map(q => `${q.code}(EV ${q.ev.toFixed(2)} / ${q.odds.toFixed(1)}倍)`).join("・")}`);
  }
  return lines.join("\n");
}
