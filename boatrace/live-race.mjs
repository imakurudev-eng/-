/* Live BOAT RACE program & preview fetcher (GitHub Pages CORS-safe, zero backend)
 * Primary: Boatrace Open API v1 (GitHub Pages JSON, ~10-min updates, Access-Control-Allow-Origin: *)
 * Fallback & enrichment: local official ./data/today_races.json (mbrace.or.jp daily B-archive)
 */

const OPENAPI_BASE = "https://boatraceopenapi.github.io/api/v1";

const GRADE_LABEL = {
  1: "SG",
  2: "G1",
  3: "G2",
  4: "G3",
  5: "一般",
  6: "PG1",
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

function buildOfficialSeriesMap(officialToday) {
  const map = new Map();
  if (!officialToday?.venues) return map;
  for (const [jcd, races] of Object.entries(officialToday.venues)) {
    const code = padJcd(jcd);
    for (const race of races) {
      const [rno, , , boats] = race;
      const byFrame = new Map();
      for (const b of boats || []) {
        byFrame.set(b[0], b[8] || "");
      }
      map.set(`${code}:${rno}`, byFrame);
    }
  }
  return map;
}

export function normalizeOpenApiDay(payload, requestedDate, { updatedAt = null, officialToday = null } = {}) {
  const stadiumsObj = payload?.programs?.stadiums;
  if (!stadiumsObj || typeof stadiumsObj !== "object") return null;

  let detectedDate = null;
  const officialSeries = officialToday?.date === requestedDate ? buildOfficialSeriesMap(officialToday) : new Map();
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
      if (!detectedDate && r.date) detectedDate = r.date;
      const raceDate = r.date || requestedDate;
      const rno = Number(r.race_number ?? rKey);
      const pv = r.preview || null;
      const pvRacers = pv?.racers || {};
      const resRacers = r.result?.racers || {};
      const seriesMap = officialSeries.get(`${jcd}:${rno}`);

      const boats = [];
      for (let frame = 1; frame <= 6; frame++) {
        const b = r.racers[String(frame)];
        if (!b || b.number == null) continue;
        const pvb = pvRacers[String(frame)] || null;
        const previewCourse = Number.isInteger(pvb?.course_number) && pvb.course_number >= 1 && pvb.course_number <= 6
          ? pvb.course_number
          : null;
        const previewExh = finiteOrNull(pvb?.exhibition_time);
        const parts = Array.isArray(pvb?.parts) ? pvb.parts.filter(Boolean) : [];
        boats.push({
          frame,
          course: frame,
          reg: Number(b.number),
          name: b.name || `登録番号 ${b.number}`,
          grade: b.rank_number_source || "—",
          branch: b.branch_number_source || "",
          age: finiteOrNull(b.age),
          weight: finiteOrNull(pvb?.weight) ?? finiteOrNull(b.weight),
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
          series: seriesMap?.get(frame) || "",
          previewCourse,
          previewExh: previewExh !== null && previewExh >= 5 && previewExh <= 9 ? previewExh : null,
          previewSt: pvb?.start_timing_source || null,
          tilt: finiteOrNull(pvb?.tilt_adjustment),
          parts,
        });
      }
      if (boats.length !== 6) continue;

      const exhCount = boats.filter(b => b.previewExh !== null).length;
      const hasCourseChange = boats.some(b => b.previewCourse !== null && b.previewCourse !== b.frame);
      const previewCourses = boats.every(b => b.previewCourse !== null)
        ? boats.map(b => b.previewCourse)
        : null;
      const windSpeed = finiteOrNull(pv?.wind_speed);
      const waveHeight = finiteOrNull(pv?.wave_height);
      const windDirCode = finiteOrNull(pv?.wind_direction_number);
      const windDir = pv?.wind_direction_number_source || null;
      const weather = pv?.weather_number_source || null;
      const hasPreview = windSpeed !== null || waveHeight !== null || weather !== null || exhCount > 0;
      const finished = Object.values(resRacers).some(rb => rb && rb.place_number != null);

      raceList.push({
        rno,
        deadline: parseHHMM(r.closed_at),
        title: r.title || "",
        subtitle: r.subtitle || "",
        dayLabel: r.day_number_source || "",
        gradeLabel: GRADE_LABEL[r.grade_number] || "一般",
        modelGrade: modelGradeFromOpenApi(r.grade_number, r.title),
        boats,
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
        finished,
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
      const [rno, deadline, title, rawBoats] = item;
      if (!Array.isArray(rawBoats) || rawBoats.length !== 6) continue;
      const boats = rawBoats.map((b, i) => ({
        frame: b[0] ?? i + 1,
        course: b[0] ?? i + 1,
        reg: b[1],
        name: b[2],
        grade: b[3] || "—",
        branch: "",
        age: null,
        weight: null,
        weightAdj: null,
        flying: null,
        late: null,
        avgSt: null,
        natWr: finiteOrNull(b[9]),
        natTop2: finiteOrNull(b[10]),
        natTop3: null,
        locWr: finiteOrNull(b[11]),
        locTop2: finiteOrNull(b[12]),
        locTop3: null,
        motorNo: finiteOrNull(b[4]),
        motor: finiteOrNull(b[5]),
        motorTop3: null,
        hullNo: finiteOrNull(b[6]),
        hullRate: finiteOrNull(b[7]),
        hullTop3: null,
        series: b[8] || "",
        previewCourse: null,
        previewExh: null,
        previewSt: null,
        tilt: null,
        parts: [],
      }));
      list.push({
        rno,
        deadline: deadline || null,
        title: title || "",
        subtitle: "",
        dayLabel: "",
        gradeLabel: "",
        modelGrade: "",
        boats,
        preview: null,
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

async function fetchJsonWithTimeout(url, { forceRefresh = false, timeoutMs = 12000 } = {}) {
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const fetchUrl = forceRefresh ? `${url}${url.includes("?") ? "&" : "?"}_t=${Date.now()}` : url;
    const resp = await fetch(fetchUrl, {
      cache: forceRefresh ? "no-store" : "default",
      signal: controller?.signal,
    });
    if (!resp.ok) return null;
    const updatedAt = formatLastModifiedJst(resp.headers.get("last-modified"));
    const data = await resp.json();
    return { data, updatedAt };
  } catch {
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

export async function loadRaceDay(dateIso, { officialToday = null, forceRefresh = false } = {}) {
  const jstToday = getJstDate();
  const targetDate = dateIso || jstToday;
  const [yyyy, mm, dd] = targetDate.split("-");
  const datedUrl = `${OPENAPI_BASE}/${yyyy}/${yyyy}${mm}${dd}.json`;

  const urls = targetDate === jstToday
    ? [`${OPENAPI_BASE}/today.json`, datedUrl]
    : [datedUrl];

  for (const url of urls) {
    const res = await fetchJsonWithTimeout(url, { forceRefresh });
    if (!res) continue;
    const normalized = normalizeOpenApiDay(res.data, targetDate, {
      updatedAt: res.updatedAt,
      officialToday,
    });
    if (normalized && normalized.date === targetDate) {
      return normalized;
    }
  }

  if (officialToday && officialToday.date === targetDate) {
    return normalizeOfficialToday(officialToday);
  }

  return null;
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
