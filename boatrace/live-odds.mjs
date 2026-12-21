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
  if (map.size === 0) return null;
  return {
    map,
    meta: {
      deadline: row.deadline || activeRace.race.deadline || "",
      oddsUpdated: row.odds_updated || null,
      fetchedAt: row.fetched_at || null,
      leadSec: Number.isFinite(row.lead_sec) ? row.lead_sec : null,
      scratched: Array.isArray(row.scratched) ? row.scratched : [],
      count: map.size,
    },
  };
}

export function rankTopEvTrifectas(
  trifecta,
  { autoOdds = null, manualOdds = null, isRefundCode = () => false, head = "all", limit = 10 } = {},
) {
  if (!Array.isArray(trifecta) || trifecta.length === 0) {
    return { items: [], totalWithOdds: 0, plusCount: 0, hasAuto: false, hasManual: false };
  }

  // Assign probability rank among all non-refund combinations (trifecta is sorted by probability desc).
  const probRank = new Map();
  let r = 0;
  for (let i = 0; i < trifecta.length; i++) {
    const [code] = trifecta[i];
    if (isRefundCode(code)) continue;
    probRank.set(code, ++r);
  }

  const ranked = [];
  let hasAuto = false;
  let hasManual = false;
  for (let i = 0; i < trifecta.length; i++) {
    const [code, p, winner] = trifecta[i];
    if (isRefundCode(code)) continue;
    if (head !== "all" && String(winner) !== String(head)) continue;
    if (!(p > 0)) continue;
    const man = manualOdds?.get(code);
    const aut = autoOdds?.get(code);
    const useManual = typeof man === "number" && Number.isFinite(man) && man >= 1.0;
    const useAuto = !useManual && typeof aut === "number" && Number.isFinite(aut) && aut >= 1.0;
    if (!useManual && !useAuto) continue;
    const odds = useManual ? man : aut;
    const source = useManual ? "manual" : "auto";
    if (useManual) hasManual = true;
    if (useAuto) hasAuto = true;
    ranked.push({
      code,
      prob: p,
      odds,
      ev: p * odds,
      fairOdds: 1 / p,
      probRank: probRank.get(code) || i + 1,
      source,
      winner,
    });
  }

  ranked.sort((a, b) => (b.ev - a.ev) || (b.prob - a.prob) || a.code.localeCompare(b.code));
  let plusCount = 0;
  for (let i = 0; i < ranked.length; i++) {
    if (ranked[i].ev >= 1.0) plusCount++;
  }
  return {
    items: ranked.slice(0, Math.max(0, limit)),
    totalWithOdds: ranked.length,
    plusCount,
    hasAuto,
    hasManual,
  };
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
    return {
      state: "captured",
      badge: "締切3分前オッズ",
      message: `${bits.join(" · ")}（${autoMeta.count}/120通り）`,
      nextPollMs: null,
    };
  }

  const todayJst = new Date(nowMs + 9 * 3600000).toISOString().slice(0, 10);
  if (activeRace.date !== todayJst || !/^\d{2}:\d{2}$/.test(dlStr)) {
    return {
      state: "closed",
      badge: "未取得",
      message: "このレースの締切3分前オッズは未取得です（下の買い目欄に手入力すると期待値TOP10を算出します）。",
      nextPollMs: null,
    };
  }
  const dlMs = Date.parse(`${activeRace.date}T${dlStr}:00+09:00`);
  const leadSec = (dlMs - nowMs) / 1000;
  const targetClock = formatJstClock(dlMs - 180 * 1000);

  if (leadSec > 210) {
    // Wake ~10s after T-3min (T-170s) so the collector commit has landed.
    const nextPollMs = Math.max(15000, Math.min(dlMs - 170 * 1000 - nowMs, 3600 * 1000));
    return {
      state: "upcoming",
      badge: `${targetClock}頃 自動取得`,
      message: `締切予定 ${dlStr} の約3分前（${targetClock}頃）に公式3連単オッズを自動取得し、期待値の高い順に10通り表示します。`,
      nextPollMs,
    };
  }
  if (leadSec >= -90) {
    return {
      state: "imminent",
      badge: "3分前オッズ取得中",
      message: `締切3分前オッズ（${targetClock}頃）を取得・反映待ちです。自動で再確認します。`,
      nextPollMs: 25000,
    };
  }
  return {
    state: "closed",
    badge: "記録なし",
    message: "このレースの締切3分前オッズ記録はありません（手入力オッズで期待値TOP10を算出できます）。",
    nextPollMs: null,
  };
}
