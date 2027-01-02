/* Live BOAT RACE program, preview, result, tide & weather fetcher (GitHub Pages CORS-safe, zero backend)
 * - Program / Preview / Result: Boatrace Open API v1 (GitHub Pages JSON, ~10-min updates) + ./data/today_races.json fallback
 * - Tide (12 tidal venues) & Hourly Wind Forecast: Open-Meteo Marine & Forecast API (free, keyless, CORS *)
 */

const OPENAPI_BASE = "https://boatraceopenapi.github.io/api/v1";
const OPEN_METEO_MARINE = "https://marine-api.open-meteo.com/v1/marine";
const OPEN_METEO_FORECAST = "https://api.open-meteo.com/v1/forecast";

const GRADE_LABEL = {
  1: "SG",
  2: "G1",
  3: "G2",
  4: "G3",
  5: "一般",
  6: "PG1",
};

const TECHNIQUE_LABEL = {
  1: "逃げ",
  2: "差し",
  3: "まくり",
  4: "まくり差し",
  5: "抜き",
  6: "恵まれ",
};

const PLACE_LABEL = {
  7: "妨",
  8: "エ",
  9: "転",
  10: "落",
  11: "沈",
  12: "不",
  13: "失",
  14: "F",
  15: "L",
  16: "欠",
  99: "—",
};

const COMPASS_16 = [
  "北", "北北東", "北東", "東北東", "東", "東南東", "南東", "南南東",
  "南", "南南西", "南西", "西南西", "西", "西北西", "北西", "北北西",
];

// [lat, lon, hasTide, officialStadiumUrl]
export const STADIUM_META = {
  "01": [36.39, 139.29, false, "https://www.kiryu-kyotei.com/"],
  "02": [35.80, 139.66, false, "https://www.boatrace-toda.jp/"],
  "03": [35.63, 139.88, true,  "https://www.boatrace-edogawa.com/"],
  "04": [35.58, 139.77, true,  "https://www.heiwajima.gr.jp/"],
  "05": [35.65, 139.50, false, "https://www.boatrace-tamagawa.com/"],
  "06": [34.67, 137.60, true,  "https://www.boatrace-hamanako.jp/"],
  "07": [34.81, 137.20, false, "https://www.gamagori-kyotei.com/"],
  "08": [34.89, 136.83, false, "https://www.boatrace-tokoname.jp/"],
  "09": [34.69, 136.52, false, "https://www.boatrace-tsu.com/"],
  "10": [36.22, 136.15, false, "https://www.boatrace-mikuni.jp/"],
  "11": [35.02, 135.86, false, "https://www.boatrace-biwako.jp/"],
  "12": [34.61, 135.47, false, "https://www.boatrace-suminoe.jp/"],
  "13": [34.72, 135.39, false, "https://www.boatrace-amagasaki.jp/"],
  "14": [34.18, 134.63, true,  "https://www.n14.jp/"],
  "15": [34.31, 133.79, true,  "https://www.marugameboat.jp/"],
  "16": [34.44, 133.80, true,  "https://www.kojimaboat.jp/"],
  "17": [34.31, 132.32, true,  "https://www.boatrace-miyajima.com/"],
  "18": [33.99, 131.83, true,  "https://www.boatrace-tokuyama.jp/"],
  "19": [34.00, 131.02, true,  "https://www.boatrace-shimonoseki.jp/"],
  "20": [33.92, 130.80, true,  "https://www.wmb.jp/"],
  "21": [33.89, 130.66, false, "https://www.boatrace-ashiya.com/"],
  "22": [33.61, 130.39, true,  "https://www.boatrace-fukuoka.com/"],
  "23": [33.42, 130.00, false, "https://www.boatrace-karatsu.jp/"],
  "24": [32.89, 129.93, true,  "https://omurakyotei.jp/"],
};

const JST_DATE_FMT = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Tokyo",
  dateStyle: "short",
});

const JST_TIME_FMT = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const ENV_CACHE = new Map();
const ENV_CACHE_MAX = 32;

function setEnvCache(key, value) {
  if (ENV_CACHE.has(key)) ENV_CACHE.delete(key);
  ENV_CACHE.set(key, value);
  while (ENV_CACHE.size > ENV_CACHE_MAX) {
    ENV_CACHE.delete(ENV_CACHE.keys().next().value);
  }
}

export function getJstDate(now = new Date()) {
  return JST_DATE_FMT.format(now);
}

export function getJstHHMM(now = new Date()) {
  return JST_TIME_FMT.format(now);
}

export function padJcd(jcd) {
  return String(jcd).padStart(2, "0");
}

export function windRelationLabel(code) {
  if (code == null) return "";
  if (code === 17) return "無風";
  if (code >= 3 && code <= 7) return "追い風";
  if (code >= 11 && code <= 15) return "向かい風";
  return "横風";
}

export function officialRaceUrls(dateIso, jcd, rno) {
  const hd = String(dateIso || "").replace(/-/g, "");
  const code = padJcd(jcd);
  const q = `rno=${rno}&jcd=${code}&hd=${hd}`;
  return {
    racelist: `https://www.boatrace.jp/owpc/pc/race/racelist?${q}`,
    beforeinfo: `https://www.boatrace.jp/owpc/pc/race/beforeinfo?${q}`,
    odds3t: `https://www.boatrace.jp/owpc/pc/race/odds3t?${q}`,
    stadiumHome: STADIUM_META[code]?.[3] || `https://www.boatrace.jp/owpc/pc/data/stadium?jcd=${code}`,
  };
}

function finiteOrNull(v) {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function parseHHMM(closedAt) {
  if (!closedAt) return null;
  const m = String(closedAt).match(/(\d{1,2}:\d{2})/);
  return m ? m[1].padStart(5, "0") : null;
}

export const HIGH_CLASS_RE = /優勝|準優|ドリーム|選抜|特選|特別/;

export function resolveRaceGrade(title, genders = [], gradeNumber = null) {
  if (gradeNumber === 1) return "SG";
  if (gradeNumber === 2 || gradeNumber === 6) return "G1";
  const text = String(title || "");
  if (/\bSG\b|グランプリ|ボートレースダービー|全日本選手権|オーシャンカップ|ボートレースメモリアル|ボートレースクラシック|グランドチャンピオン|チャレンジカップ|ボートレースオールスター/i.test(text)) return "SG";
  if (/G[ⅠI1]|開設.{0,5}周年記念|地区選手権|ヤングダービー|名人戦|マスターズチャンピオン/i.test(text)) return "G1";
  if (/女子|レディース|オールレディース|ヴィーナス|クイーンズ/.test(text) ||
      (genders.length === 6 && genders.every(g => g === "F"))) return "women";
  return "general";
}

export function resolveGradeP(gradeNumber, grade) {
  if ([1, 2, 6].includes(gradeNumber)) return 1.0;
  if ([3, 4].includes(gradeNumber)) return 0.5;
  if (gradeNumber == null) return (grade === "SG" || grade === "G1") ? 1.0 : 0.0;
  return 0.0;
}

export function resolveExtWeightAge({
  modelVersion = 6,
  hasOpenApiProgram = false,
  openapiWeight = null,
  openapiAge = null,
  bWeight = null,
  bAge = null,
  fanAge = null,
}) {
  if (modelVersion >= 7 && (bWeight != null || bAge != null)) {
    return [bWeight ?? null, bAge ?? fanAge ?? null];
  }
  if (hasOpenApiProgram) {
    return [openapiWeight ?? null, openapiAge ?? fanAge ?? null];
  }
  return [null, fanAge ?? null];
}

function modelGradeFromOpenApi(gradeNumber, title) {
  if (gradeNumber === 1) return "SG";
  if (gradeNumber === 2 || gradeNumber === 6) return "G1";
  if (/女子|レディース|オールレディース|ヴィーナス|クイーンズ/.test(title || "")) return "women";
  return "";
}

function formatLastModifiedJst(headerValue) {
  if (!headerValue) return null;
  const d = new Date(headerValue);
  if (Number.isNaN(d.getTime())) return null;
  return `${JST_TIME_FMT.format(d)} JST更新`;
}

function formatParts(rawParts) {
  if (!Array.isArray(rawParts)) return [];
  const out = [];
  for (const item of rawParts) {
    if (!item) continue;
    if (typeof item === "string") {
      out.push(item);
    } else if (typeof item === "object") {
      const name = item.number_source || item.name || "";
      if (!name) continue;
      const qty = finiteOrNull(item.quantity);
      out.push(qty && qty > 1 ? `${name}×${qty}` : name);
    }
  }
  return out;
}

function formatPlaceLabel(place, source) {
  if (place != null && place >= 1 && place <= 6) return `${place}着`;
  if (place != null && PLACE_LABEL[place]) return PLACE_LABEL[place];
  return source ? String(source) : "—";
}

function parseResult(resObj) {
  if (!resObj || typeof resObj !== "object") return null;
  const resRacers = resObj.racers || {};
  const boats = [];
  for (let frame = 1; frame <= 6; frame++) {
    const rb = resRacers[String(frame)];
    if (!rb) continue;
    const place = finiteOrNull(rb.place_number);
    boats.push({
      frame,
      course: finiteOrNull(rb.course_number),
      st: finiteOrNull(rb.start_timing),
      stSource: rb.start_timing_source || null,
      place,
      placeLabel: formatPlaceLabel(place, rb.place_number_source),
      reg: finiteOrNull(rb.number),
      name: rb.name || "",
    });
  }
  const hasPlace = boats.some(b => b.place != null);
  if (!hasPlace) return null;

  boats.sort((a, b) => (a.place ?? 99) - (b.place ?? 99) || a.frame - b.frame);
  const payouts = resObj.payouts || {};
  const normPay = arr => Array.isArray(arr)
    ? arr.filter(x => x && x.combination).map(x => ({
      combination: String(x.combination),
      amount: finiteOrNull(x.amount),
      label: x.label || null,
    }))
    : [];

  const windDirCode = finiteOrNull(resObj.wind_direction_number);
  return {
    technique: TECHNIQUE_LABEL[resObj.technique_number] || resObj.technique_number_source || null,
    remarks: resObj.remarks || null,
    refunds: Array.isArray(resObj.refunds) ? resObj.refunds.filter(Number.isInteger) : [],
    windSpeed: finiteOrNull(resObj.wind_speed),
    windDir: resObj.wind_direction_number_source || null,
    windRelation: windRelationLabel(windDirCode),
    waveHeight: finiteOrNull(resObj.wave_height),
    boats,
    payouts: {
      win: normPay(payouts.win),
      exacta: normPay(payouts.exacta),
      quinella: normPay(payouts.quinella),
      trifecta: normPay(payouts.trifecta),
    },
  };
}

function buildOfficialProgramMap(officialToday) {
  const map = new Map();
  if (!officialToday?.venues) return map;
  for (const [jcd, races] of Object.entries(officialToday.venues)) {
    const code = padJcd(jcd);
    for (const race of races) {
      const [rno, , , boats, header] = race;
      const byFrame = new Map();
      for (const b of boats || []) {
        byFrame.set(b[0], {
          reg: b[1],
          series: b[8] || "",
          bAge: finiteOrNull(b[13]),
          bWeight: finiteOrNull(b[14]),
        });
      }
      map.set(`${code}:${rno}`, {
        byFrame,
        header: header || officialToday.headers?.[code]?.[rno] || "",
      });
    }
  }
  return map;
}

export function normalizeOpenApiDay(payload, requestedDate, { updatedAt = null, officialToday = null } = {}) {
  const stadiumsObj = payload?.programs?.stadiums;
  if (!stadiumsObj || typeof stadiumsObj !== "object") return null;

  let detectedDate = null;
  const officialPrograms = officialToday?.date === requestedDate ? buildOfficialProgramMap(officialToday) : new Map();
  const venues = {};

  const sortedStadiumKeys = Object.keys(stadiumsObj).sort((a, b) => Number(a) - Number(b));
  for (const stKey of sortedStadiumKeys) {
    const jcd = padJcd(stKey);
    const racesObj = stadiumsObj[stKey]?.races;
    if (!racesObj || typeof racesObj !== "object") continue;

    const raceList = [];
    const sortedRnos = Object.keys(racesObj).sort((a, b) => Number(a) - Number(b));
    for (const rKey of sortedRnos) {
      const r = racesObj[rKey];
      if (!r || !r.racers) continue;
      if (r.date !== requestedDate || (r.stadium_number != null && Number(r.stadium_number) !== Number(jcd))) continue;
      if (!detectedDate && r.date) detectedDate = r.date;
      const raceDate = r.date || requestedDate;
      const rno = Number(r.race_number ?? rKey);
      if (rno !== Number(rKey) || !Number.isInteger(rno) || rno < 1 || rno > 12) continue;
      const belongs = row => row && (!row.date || row.date === requestedDate) &&
        (row.stadium_number == null || Number(row.stadium_number) === Number(jcd)) &&
        (row.race_number == null || Number(row.race_number) === rno);
      const pv = belongs(r.preview) ? r.preview : null;
      const pvRacers = pv?.racers || {};
      const officialRace = officialPrograms.get(`${jcd}:${rno}`);
      const seriesMap = officialRace?.byFrame;

      const boats = [];
      for (let frame = 1; frame <= 6; frame++) {
        const b = r.racers[String(frame)];
        if (!b || b.number == null) continue;
        const candidate = pvRacers[String(frame)];
        const pvb = candidate && (candidate.entry_number == null || candidate.entry_number === frame) && (candidate.number == null || Number(candidate.number) === Number(b.number))
          ? candidate : null;
        const previewCourse = Number.isInteger(pvb?.course_number) && pvb.course_number >= 1 && pvb.course_number <= 6
          ? pvb.course_number
          : null;
        const previewExh = finiteOrNull(pvb?.exhibition_time);
        const offBoat = seriesMap?.get(frame)?.reg === Number(b.number) ? seriesMap.get(frame) : null;
        boats.push({
          frame,
          course: frame,
          reg: Number(b.number),
          name: b.name || `登録番号 ${b.number}`,
          grade: b.rank_number_source || "—",
          branch: b.branch_number_source || "",
          age: finiteOrNull(b.age),
          weight: finiteOrNull(pvb?.weight) ?? finiteOrNull(b.weight),
          bAge: offBoat?.bAge ?? null,
          bWeight: offBoat?.bWeight ?? null,
          weightAdj: finiteOrNull(pvb?.weight_adjustment),
          flying: finiteOrNull(b.flying_count),
          late: finiteOrNull(b.late_count),
          avgSt: finiteOrNull(b.average_start_timing),
          natWr: finiteOrNull(b.national_win_rate),
          natTop2: finiteOrNull(b.national_top_2_percent),
          natTop3: finiteOrNull(b.national_top_3_percent),
          locWr: finiteOrNull(b.local_win_rate),
          locTop2: finiteOrNull(b.local_top_2_percent),
          locTop3: finiteOrNull(b.local_top_3_percent),
          motorNo: finiteOrNull(b.motor_number),
          motor: finiteOrNull(b.motor_top_2_percent),
          motorTop3: finiteOrNull(b.motor_top_3_percent),
          hullNo: finiteOrNull(b.boat_number),
          hullRate: finiteOrNull(b.boat_top_2_percent),
          hullTop3: finiteOrNull(b.boat_top_3_percent),
          series: offBoat ? offBoat.series : "",
          previewCourse,
          previewExh: previewExh !== null && previewExh >= 5 && previewExh <= 9 ? previewExh : null,
          previewSt: pvb?.start_timing_source || null,
          previewStVal: finiteOrNull(pvb?.start_timing),
          tilt: finiteOrNull(pvb?.tilt_adjustment),
          propeller: typeof pvb?.propeller === "string" && pvb.propeller.trim() ? pvb.propeller.trim() : null,
          parts: formatParts(pvb?.parts),
        });
      }
      if (!boats.length || new Set(boats.map(b => b.reg)).size !== boats.length) continue;
      const presentFrames = new Set(boats.map(b => b.frame));
      const missingFrames = [1, 2, 3, 4, 5, 6].filter(f => !presentFrames.has(f));
      const scratchedRace = boats.length !== 6;

      const exhCount = boats.filter(b => b.previewExh !== null).length;
      const hasCourseChange = boats.some(b => b.previewCourse !== null && b.previewCourse !== b.frame);
      const previewCourses = !scratchedRace && boats.every(b => b.previewCourse !== null) && new Set(boats.map(b => b.previewCourse)).size === 6
        ? boats.map(b => b.previewCourse)
        : null;
      const previewMissingFrames = !scratchedRace && exhCount >= 4 && exhCount < 6
        ? boats.filter(b => b.previewExh === null && b.previewCourse === null).map(b => b.frame)
        : [];
      const windSpeed = finiteOrNull(pv?.wind_speed);
      const waveHeight = finiteOrNull(pv?.wave_height);
      const windDirCode = finiteOrNull(pv?.wind_direction_number);
      const windDir = pv?.wind_direction_number_source || null;
      const weather = pv?.weather_number_source || null;
      const hasPreview = windSpeed !== null || waveHeight !== null || weather !== null || exhCount > 0;
      const parsed = belongs(r.result) ? parseResult(r.result) : null;
      const result = parsed && parsed.boats.every(b => !b.reg || boats.some(x => x.frame === b.frame && x.reg === b.reg))
        ? parsed : null;
      const refundFrames = result?.refunds?.length ? result.refunds.slice() : [];

      raceList.push({
        rno,
        deadline: parseHHMM(r.closed_at),
        title: r.title || "",
        subtitle: r.subtitle || "",
        header: officialRace?.header || r.subtitle || "",
        hasOpenApiProgram: true,
        dayLabel: r.day_number_source || "",
        distance: finiteOrNull(r.distance),
        gradeNumber: finiteOrNull(r.grade_number),
        gradeLabel: GRADE_LABEL[r.grade_number] || "一般",
        modelGrade: modelGradeFromOpenApi(r.grade_number, r.title),
        boats,
        scratchedRace,
        missingFrames,
        previewMissingFrames,
        refundFrames,
        preview: hasPreview ? {
          windSpeed,
          waveHeight,
          windDir,
          windDirCode,
          windRelation: windRelationLabel(windDirCode),
          weather,
          airTemp: finiteOrNull(pv?.air_temperature),
          waterTemp: finiteOrNull(pv?.water_temperature),
          exhCount,
          hasCourseChange,
          previewCourses,
        } : null,
        result,
        finished: Boolean(result),
        officialUrls: officialRaceUrls(raceDate, jcd, rno),
      });
    }

    if (raceList.length > 0) {
      venues[jcd] = raceList;
    }
  }

  const venueCodes = Object.keys(venues).sort((a, b) => a.localeCompare(b));
  if (!venueCodes.length) return null;

  return {
    date: detectedDate || requestedDate,
    source: "openapi",
    sourceLabel: updatedAt ? `公開API自動取得（${updatedAt}）` : "公開API自動取得（約10分間隔更新）",
    updatedAt,
    venueCodes,
    venues,
  };
}

export function normalizeOfficialToday(officialToday) {
  if (!officialToday?.date || !officialToday?.venues) return null;
  const date = officialToday.date;
  const venues = {};

  for (const [rawJcd, races] of Object.entries(officialToday.venues)) {
    const jcd = padJcd(rawJcd);
    const list = [];
    for (const item of races || []) {
      const [rno, deadline, title, rawBoats, header, details] = item;
      if (!Array.isArray(rawBoats) || rawBoats.length !== 6) continue;
      // Open API card fields saved with the card (export_board.py). The published list is computed with them as well.
      const saved = details?.b?.length === 6 ? details : null;
      const field = (i, at) => finiteOrNull(saved?.b[i][at]);
      const boats = rawBoats.map((b, i) => ({
        frame: b[0] ?? i + 1,
        course: b[0] ?? i + 1,
        reg: b[1],
        name: b[2],
        grade: b[3] || "—",
        branch: "",
        age: field(i, 0),
        weight: field(i, 1),
        bAge: finiteOrNull(b[13]),
        bWeight: finiteOrNull(b[14]),
        weightAdj: null,
        flying: field(i, 2),
        late: field(i, 3),
        avgSt: field(i, 4),
        natWr: finiteOrNull(b[9]),
        natTop2: finiteOrNull(b[10]),
        natTop3: field(i, 5),
        locWr: finiteOrNull(b[11]),
        locTop2: finiteOrNull(b[12]),
        locTop3: field(i, 6),
        motorNo: finiteOrNull(b[4]),
        motor: finiteOrNull(b[5]),
        motorTop3: field(i, 7),
        hullNo: finiteOrNull(b[6]),
        hullRate: finiteOrNull(b[7]),
        hullTop3: field(i, 8),
        series: b[8] || "",
        previewCourse: null,
        previewExh: null,
        previewSt: null,
        previewStVal: null,
        tilt: null,
        propeller: null,
        parts: [],
      }));
      const raceHeader = header || officialToday.headers?.[jcd]?.[rno] || "";
      list.push({
        rno,
        deadline: deadline || null,
        title: title || "",
        subtitle: saved?.sub || raceHeader,
        header: raceHeader,
        hasOpenApiProgram: Boolean(saved),
        dayLabel: "",
        gradeNumber: finiteOrNull(saved?.g),
        gradeLabel: saved ? GRADE_LABEL[saved.g] || "一般" : "",
        modelGrade: saved ? modelGradeFromOpenApi(saved.g, title) : "",
        boats,
        preview: null,
        result: null,
        finished: false,
        officialUrls: officialRaceUrls(date, jcd, rno),
      });
    }
    list.sort((a, b) => a.rno - b.rno);
    if (list.length) venues[jcd] = list;
  }

  const venueCodes = Object.keys(venues).sort((a, b) => a.localeCompare(b));
  if (!venueCodes.length) return null;

  return {
    date,
    source: "official",
    sourceLabel: "公式番組表（朝バッチ取得）",
    updatedAt: null,
    venueCodes,
    venues,
  };
}

async function fetchJsonWithTimeout(url, { forceRefresh = false, timeoutMs = 10000 } = {}) {
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const fetchUrl = forceRefresh ? `${url}${url.includes("?") ? "&" : "?"}_t=${Date.now()}` : url;
    const resp = await fetch(fetchUrl, {
      cache: forceRefresh ? "no-store" : "default",
      signal: controller?.signal,
    });
    if (!resp.ok) return null;
    const modified = resp.headers.get("last-modified");
    const data = await resp.json();
    return { data, modified, updatedAt: formatLastModifiedJst(modified) };
  } catch {
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

// GitHub Pages can serve the same alias for ten minutes. Resolve a version first,
// then request only the dated file from that version, with Pages as backup.
async function upstreamVersion() {
  const res = await fetchJsonWithTimeout("https://api.github.com/repos/boatraceopenapi/api/branches/gh-pages",
    { forceRefresh: true, timeoutMs: 3000 });
  const commit = res?.data?.commit;
  const stamp = commit?.commit?.committer?.date;
  if (!/^[0-9a-f]{40}$/.test(commit?.sha) || !Number.isFinite(Date.parse(stamp)) ||
      Date.parse(stamp) > Date.now() + 60000) return null;
  return { sha: commit.sha, stamp };
}

export async function loadRaceDay(dateIso, { officialToday = null, forceRefresh = false, previous = null } = {}) {
  const today = getJstDate();
  const date = dateIso || today;
  const path = date.slice(0, 4) + "/" + date.replaceAll("-", "") + ".json";
  const current = date === today;
  const version = current ? await upstreamVersion() : null;
  if (version && previous?.date === date && previous.revision === version.sha && !previous.incomplete) {
    return { ...previous, verified: true, failure: null };
  }
  const sources = [];
  if (version) sources.push(["https://raw.githubusercontent.com/boatraceopenapi/api/" + version.sha + "/docs/v1/" + path, true]);
  sources.push([OPENAPI_BASE + "/" + path, false]);
  if (current) sources.push([OPENAPI_BASE + "/today.json", false]);
  for (const [url, pinned] of sources) {
    const res = await fetchJsonWithTimeout(url, { forceRefresh: !pinned && (forceRefresh || current), timeoutMs: 6500 });
    if (!res) continue;
    const stamp = pinned ? version.stamp : res.modified;
    let normalized;
    try {
      normalized = normalizeOpenApiDay(res.data, date, {
        updatedAt: formatLastModifiedJst(stamp), officialToday,
      });
    } catch { continue; }
    if (!normalized) continue;
    return { ...normalized, published: stamp, revision: pinned ? version.sha : null, verified: pinned || !current };
  }
  return officialToday?.date === date ? normalizeOfficialToday(officialToday) : null;
}

function sameEntries(a, b) {
  return a.boats.length === b.boats.length && a.boats.every((boat, i) =>
    boat.frame === b.boats[i].frame && boat.reg === b.boats[i].reg);
}

function gainsEvidence(old, race) {
  if (!race || !sameEntries(old, race)) return false;
  if (race.result) {
    if (!old.result) return true;
    return !old.result.payouts.trifecta.length && !!race.result.payouts.trifecta.length &&
      JSON.stringify(old.result.boats) === JSON.stringify(race.result.boats);
  }
  return !old.result && race.preview?.exhCount > (old.preview?.exhCount || 0);
}

function protectRace(old, race) {
  if (!sameEntries(old, race)) {
    const subset = race.boats.every(b => old.boats.some(a => a.frame === b.frame && a.reg === b.reg));
    const podiumPresent = old.result?.boats.filter(b => b.place >= 1 && b.place <= 3)
      .every(b => race.boats.some(a => a.frame === b.frame));
    if (subset && podiumPresent && !race.result) {
      return { ...race, result: old.result, refundFrames: old.refundFrames, finished: true, retained: true };
    }
    return race;
  }
  const keep = () => ({ ...old, retained: true });
  if (old.result && !race.result) return keep();
  if (old.result && race.result) {
    const podium = result => result.boats.filter(b => b.place >= 1 && b.place <= 3)
      .map(b => [b.place, b.frame]);
    const before = podium(old.result), after = podium(race.result);
    if (before.length > after.length && !race.refundFrames.length) return keep();
    if (JSON.stringify(before) === JSON.stringify(after) && JSON.stringify(old.refundFrames) === JSON.stringify(race.refundFrames)) {
      const payouts = { ...race.result.payouts };
      for (const [kind, confirmed] of Object.entries(old.result.payouts)) {
        const incoming = payouts[kind];
        if (confirmed.length && (incoming.length < confirmed.length ||
            incoming.some(row => !Number.isFinite(row.amount) || row.amount <= 0))) {
          payouts[kind] = confirmed;
          race = { ...race, retained: true };
        }
      }
      race = { ...race, result: { ...race.result, payouts } };
    }
  }
  // Do not splice together individual preview values across different publications.
  if (!race.result && (race.preview?.exhCount || 0) < (old.preview?.exhCount || 0) && old.preview && old.deadline === race.deadline &&
      old.boats.every((b, i) => b.motorNo === race.boats[i].motorNo && b.hullNo === race.boats[i].hullNo)) return keep();
  return race;
}

export function reconcileDay(previous, next) {
  if (!previous || previous.source !== "openapi" || (next && previous.date !== next.date)) return next;
  if (!next || next.source !== "openapi") return { ...previous, failure: "速報の取得失敗" };
  if (next.revision && previous.revision === next.revision && !previous.incomplete) return next;
  const prior = Date.parse(previous.published), stamp = Date.parse(next.published);
  // A cached alias may add missing observations. Older data cannot replace
  // previously accepted observations for the other races.
  const hasNewEvidence = !next.verified && Object.entries(next.venues).some(([jcd, races]) =>
    races.some(race => {
      const before = previous.venues[jcd]?.find(old => old.rno === race.rno);
      return before && gainsEvidence(before, race);
    }));
  const oldAlias = !next.verified && Number.isFinite(prior) && (!Number.isFinite(stamp) || stamp < prior);
  if ((!hasNewEvidence && oldAlias) ||
      (previous.revision && next.revision && Number.isFinite(prior) && stamp < prior)) {
    return { ...previous, failure: "古い速報・配信時刻未確認" };
  }
  const venues = { ...next.venues };
  let incomplete = false;
  for (const [jcd, oldRaces] of Object.entries(previous.venues)) {
    const merged = new Map((venues[jcd] || []).map(r => [r.rno, r]));
    for (const old of oldRaces) {
      const race = merged.get(old.rno);
      const value = race ? (oldAlias && !gainsEvidence(old, race) ? { ...old, retained: true } : protectRace(old, race))
        : { ...old, retained: true, unavailable: true };
      if (value.retained) incomplete = true;
      merged.set(old.rno, value);
    }
    venues[jcd] = [...merged.values()].sort((a, b) => a.rno - b.rno);
  }
  return { ...next, published: oldAlias ? previous.published : next.published, venues, venueCodes: Object.keys(venues).sort(), incomplete };
}

export function liveStatus(day, race, checkedAt) {
  if (!day) return "速報・番組表を取得できませんでした";
  if (day.source === "official") return "速報未取得・公式番組表のみ";
  const status = [];
  if (day.failure) status.push(day.failure + "・取得済みを保持");
  else if (!day.verified) status.push("予備配信・最新版未確認");
  if (race?.unavailable) status.push("このレースは速報から欠落・開催状況を公式で確認");
  else if (race?.retained) status.push("一部の情報は前回取得分");
  else if (day.incomplete) status.push("一部のレースは前回取得分");
  if (!race?.finished && day.date === getJstDate(new Date(checkedAt)) &&
      checkedAt - Date.parse(day.published) >= 25 * 60000) status.push("速報の更新待ち");
  return status.join(" ／ ");
}

export function pickDefaultRace(races, dateIso, now = new Date()) {
  if (!races?.length) return null;
  const jstToday = getJstDate(now);
  if (dateIso !== jstToday) {
    return races[races.length - 1];
  }
  const nowHHMM = getJstHHMM(now);
  const upcomingByTime = races.find(r => !r.finished && r.deadline && r.deadline >= nowHHMM);
  if (upcomingByTime) return upcomingByTime;
  const unfinished = races.find(r => !r.finished);
  if (unfinished) return unfinished;
  return races[races.length - 1];
}

export function pickDefaultVenue(dayData, allowedSet, now = new Date()) {
  if (!dayData?.venueCodes?.length) return null;
  const codes = dayData.venueCodes.filter(j => !allowedSet || allowedSet.has(j));
  if (!codes.length) return null;
  const jstToday = getJstDate(now);
  if (dayData.date === jstToday) {
    const nowHHMM = getJstHHMM(now);
    const active = codes.find(j => (dayData.venues[j] || []).some(r => !r.finished && (!r.deadline || r.deadline >= nowHHMM)));
    if (active) return active;
    const unfinished = codes.find(j => (dayData.venues[j] || []).some(r => !r.finished));
    if (unfinished) return unfinished;
  }
  return codes[0];
}

/* ---------- Same-day Track Bias & Racer Earlier Runs ---------- */

export function computeVenueTrend(races, targetRno) {
  if (!Array.isArray(races) || !races.length) return null;
  const prior = races.filter(r => r.finished && r.result && r.rno < targetRno);
  const pool = prior.length ? prior : races.filter(r => r.finished && r.result);
  if (!pool.length) return null;

  let c1Wins = 0;
  let validWinners = 0;
  const techniques = {};
  const trifectaPays = [];
  let manshuCount = 0;
  const winds = [];

  for (const r of pool) {
    const winner = r.result.boats.find(b => b.place === 1);
    if (winner) {
      validWinners++;
      if ((winner.course ?? winner.frame) === 1) c1Wins++;
    }
    if (r.result.technique) {
      techniques[r.result.technique] = (techniques[r.result.technique] || 0) + 1;
    }
    const pay3t = r.result.payouts?.trifecta?.[0]?.amount;
    if (pay3t != null) {
      trifectaPays.push(pay3t);
      if (pay3t >= 10000) manshuCount++;
    }
    if (r.result.windSpeed != null) {
      winds.push({ rno: r.rno, speed: r.result.windSpeed, rel: r.result.windRelation });
    }
  }

  return {
    count: pool.length,
    fromRno: pool[0].rno,
    toRno: pool[pool.length - 1].rno,
    isPriorOnly: prior.length > 0,
    c1Wins,
    validWinners,
    c1WinPct: validWinners ? (c1Wins / validWinners) * 100 : null,
    techniques,
    avgTrifecta: trifectaPays.length
      ? Math.round(trifectaPays.reduce((s, v) => s + v, 0) / trifectaPays.length)
      : null,
    manshuCount,
    recentWinds: winds.slice(-3),
  };
}

export function getSameDayPriorRuns(races, targetRno) {
  const map = new Map();
  if (!Array.isArray(races)) return map;
  for (const r of races) {
    if (r.rno >= targetRno || !r.finished || !r.result) continue;
    const exhMap = new Map();
    const validExhs = [];
    for (const b of r.boats || []) {
      if (b.previewExh != null) {
        exhMap.set(b.reg, b.previewExh);
        validExhs.push(b.previewExh);
      }
    }
    for (const rb of r.result.boats) {
      if (rb.reg == null) continue;
      const exh = exhMap.get(rb.reg) ?? null;
      const exhRank = exh != null ? validExhs.filter(t => t < exh).length + 1 : null;
      const entry = {
        rno: r.rno,
        frame: rb.frame,
        course: rb.course ?? rb.frame,
        place: rb.place,
        placeLabel: rb.placeLabel,
        st: rb.st,
        stSource: rb.stSource,
        exh,
        exhRank,
      };
      if (!map.has(rb.reg)) map.set(rb.reg, []);
      map.get(rb.reg).push(entry);
    }
  }
  return map;
}

/* ---------- Tide (12 Tidal Venues) & Hourly Forecast Wind (Open-Meteo) ---------- */

function parseHourFloat(hhmm) {
  if (!hhmm) return 12;
  const [h, m] = hhmm.split(":").map(Number);
  return Number.isFinite(h) ? Math.max(0, Math.min(23.9, h + (Number.isFinite(m) ? m / 60 : 0))) : 12;
}

function summarizeTideSeries(series, deadlineHHMM) {
  if (!Array.isArray(series) || series.length < 24) return null;
  const vals = series.slice(0, 24).map(v => finiteOrNull(v));
  const hf = parseHourFloat(deadlineHHMM);
  const hIdx = Math.max(0, Math.min(23, Math.floor(hf)));
  if (vals[hIdx] === null) return null;
  const validVals = vals.filter(v => v !== null);
  if (validVals.length < 2) return null;

  const minVal = Math.min(...validVals);
  const maxVal = Math.max(...validVals);
  const rangeM = maxVal - minVal;
  const rangeCm = Math.round(rangeM * 100);

  const highs = [];
  const lows = [];
  for (let h = 1; h < 23; h++) {
    if (vals[h] === null || vals[h - 1] === null || vals[h + 1] === null) continue;
    if (vals[h] >= vals[h - 1] && vals[h] > vals[h + 1]) highs.push(`${String(h).padStart(2, "0")}:00`);
    if (vals[h] <= vals[h - 1] && vals[h] < vals[h + 1]) lows.push(`${String(h).padStart(2, "0")}:00`);
  }
  if (!highs.length) highs.push(`${String(vals.indexOf(maxVal)).padStart(2, "0")}:00`);
  if (!lows.length) lows.push(`${String(vals.indexOf(minVal)).padStart(2, "0")}:00`);

  const h0 = hIdx;
  const h1 = Math.min(23, h0 + 1);
  const frac = hf - h0;
  const current = vals[h1] !== null ? vals[h0] * (1 - frac) + vals[h1] * frac : vals[h0];
  const prev = vals[Math.max(0, h0 - 1)];
  const next = vals[Math.min(23, h0 + 1)];
  const slope = prev !== null && next !== null ? next - prev : 0;
  const rel = rangeM > 0.05 ? (current - minVal) / rangeM : 0.5;

  let phase = "中潮位";
  let racingHint = "";
  if (rel >= 0.85 && Math.abs(slope) <= rangeM * 0.25) {
    phase = "満潮前後";
    racingHint = "高潮位・水面重め（イン寄り・差し注意）";
  } else if (rel <= 0.15 && Math.abs(slope) <= rangeM * 0.25) {
    phase = "干潮前後";
    racingHint = "低潮位・水面穏やか（捲り・スピード戦有利）";
  } else if (slope > 0) {
    phase = "上げ潮";
    racingHint = "潮位上昇中（うねり注意・イン＆差し寄り）";
  } else {
    phase = "下げ潮";
    racingHint = "潮位低下中（乗りやすく捲りも決まりやすい）";
  }

  const levelAtHour = Number(vals[hIdx].toFixed(4));
  const slopeAtHour = prev !== null && next !== null ? Number((next - prev).toFixed(4)) : 0;

  return { phase, racingHint, rangeCm, highs, lows, rel, levelAtHour, slopeAtHour };
}

function summarizeForecast(hourly, deadlineHHMM) {
  if (!hourly?.wind_speed_10m) return null;
  const idx = Math.min(23, Math.max(0, Math.round(parseHourFloat(deadlineHHMM))));
  const windSpeed = finiteOrNull(hourly.wind_speed_10m[idx]);
  const windDeg = finiteOrNull(hourly.wind_direction_10m?.[idx]);
  const temp = finiteOrNull(hourly.temperature_2m?.[idx]);
  if (windSpeed === null) return null;
  const windDir = windDeg != null ? COMPASS_16[Math.round(((windDeg % 360) + 360) % 360 / 22.5) % 16] : "";
  return { windSpeed: Number(windSpeed.toFixed(1)), windDir, temp };
}

export function clearEnvironmentCache(jcd = null, dateIso = null) {
  if (jcd && dateIso) {
    ENV_CACHE.delete(`${padJcd(jcd)}:${dateIso}`);
  } else {
    ENV_CACHE.clear();
  }
}

export async function fetchVenueEnvironment(jcd, dateIso, deadlineHHMM, { forceRefresh = false } = {}) {
  const code = padJcd(jcd);
  const meta = STADIUM_META[code];
  if (!meta || !dateIso) return null;
  const [lat, lon, hasTide] = meta;
  const key = `${code}:${dateIso}`;

  let raw = forceRefresh ? null : ENV_CACHE.get(key);
  const needTide = hasTide && !raw?.tideSeries;
  const needForecast = !raw?.forecastHourly;
  if (!raw || needTide || needForecast) {
    const marineUrl = needTide
      ? `${OPEN_METEO_MARINE}?latitude=${lat}&longitude=${lon}&hourly=sea_level_height_msl&timezone=Asia%2FTokyo&start_date=${dateIso}&end_date=${dateIso}`
      : null;
    const forecastUrl = needForecast
      ? `${OPEN_METEO_FORECAST}?latitude=${lat}&longitude=${lon}&hourly=wind_speed_10m,wind_direction_10m,temperature_2m&wind_speed_unit=ms&timezone=Asia%2FTokyo&start_date=${dateIso}&end_date=${dateIso}`
      : null;

    const [marineRes, forecastRes] = await Promise.all([
      marineUrl ? fetchJsonWithTimeout(marineUrl, { forceRefresh, timeoutMs: 8000 }) : Promise.resolve(null),
      forecastUrl ? fetchJsonWithTimeout(forecastUrl, { forceRefresh, timeoutMs: 8000 }) : Promise.resolve(null),
    ]);
    raw = {
      tideSeries: raw?.tideSeries || marineRes?.data?.hourly?.sea_level_height_msl || null,
      forecastHourly: raw?.forecastHourly || forecastRes?.data?.hourly || null,
    };
    if ((!hasTide || raw.tideSeries) && raw.forecastHourly) {
      setEnvCache(key, raw);
    } else if (raw.tideSeries || raw.forecastHourly) {
      setEnvCache(key, raw);
    }
  }

  return {
    hasTide,
    tide: raw.tideSeries ? summarizeTideSeries(raw.tideSeries, deadlineHHMM) : null,
    forecast: raw.forecastHourly ? summarizeForecast(raw.forecastHourly, deadlineHHMM) : null,
  };
}
