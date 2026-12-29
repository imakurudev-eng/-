// Trifectas are mutually exclusive. Keep unconditional mass even after filtering.
export function coverage(tickets, count = tickets.length) {
  return tickets.slice(0, count).reduce((sum, ticket) => sum + ticket[1], 0);
}

const percent = p => (100 * p).toFixed(1) + "%";
const limits = [3, 6, 10, 15];
const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/;

function defaultJstDate(now = new Date()) {
  return new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Tokyo",
    dateStyle: "short",
  }).format(now);
}

export function formatCoverage(tickets, limit, refund, meta = {}) {
  const {
    mode = "",
    filterLabel = "",
    caution = refund ? "返還あり・参考値" : "",
    showOptions = true,
    boardRef = null,
    showTotalHint = false,
  } = meta;
  const size = showOptions ? Math.min(limit, tickets.length) : tickets.length;
  const mass = coverage(tickets, size);
  const parts = [];
  if (caution) parts.push(caution);
  if (mode) parts.push(mode);
  const scope = filterLabel
    ? `${filterLabel} ${showOptions ? "上位" : ""}${size}点の合計確率`
    : `表示中の組み合わせ ${size}点の合計確率`;
  let tail = `${scope} ${percent(mass)}`;
  if (showTotalHint) tail += "（全120通り比）";
  parts.push(tail);
  let caption = parts.join(" · ");
  if (boardRef && boardRef.mass != null) {
    caption += ` ／ 朝・出走表のみ ${boardRef.count}点 ${percent(boardRef.mass)}`;
  }
  return { size, mass, showOptions, caption };
}

export function renderCoverage(panel, tickets, limit, refund, meta = {}) {
  if (!panel) return;
  panel.hidden = !tickets.length;
  if (panel.hidden) return;
  const options = panel.querySelector(".coverage-options");
  const info = formatCoverage(tickets, limit, refund, meta);
  options.hidden = !info.showOptions;
  if (info.showOptions) {
    if (!options.children.length) {
      for (const n of limits) {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.limit = String(n);
        button.innerHTML = '<span></span><strong></strong>';
        options.append(button);
      }
    }
    for (const button of options.children) {
      const n = Number(button.dataset.limit);
      button.setAttribute("aria-pressed", String(n === limit));
      button.firstElementChild.textContent = (n > tickets.length ? "最大" : "") + n + "点";
      button.lastElementChild.textContent = percent(coverage(tickets, n));
    }
  }
  const captionEl = panel.querySelector(".coverage-caption");
  captionEl.textContent = info.caption;
  captionEl.classList.toggle("is-caution", Boolean(meta.caution || refund));
}

function isValidProgramCard(card) {
  if (!card || !TIME_RE.test(card[1])) return false;
  const entries = card[3];
  if (!Array.isArray(entries) || entries.length !== 6) return false;
  const seen = new Set();
  for (let i = 0; i < 6; i++) {
    const e = entries[i];
    if (!e || e[0] !== i + 1 || seen.has(e[1])) return false;
    seen.add(e[1]);
  }
  return true;
}

function matchOddsStatus(oddsFeed, date, venue, number, ids) {
  if (!oddsFeed || oddsFeed.date !== date || !oddsFeed.races) return null;
  const row = oddsFeed.races[`${venue}-${number}`];
  if (!row || !Array.isArray(row.ids) || row.ids.length !== 6) return null;
  for (let i = 0; i < 6; i++) {
    if (row.ids[i] !== ids[i]) return null;
  }
  const hasTri = Array.isArray(row.trifecta) && row.trifecta.some(v => typeof v === "number" && Number.isFinite(v) && v >= 1.0);
  if (!hasTri) return null;
  return Number.isFinite(row.lead_sec) && row.lead_sec > 270 ? "provisional" : "captured";
}

const GRADE_TAG = { 1: "SG", 2: "G1", 3: "G2", 4: "G3", 6: "PG1" };

function resolveMajorTag(card, race) {
  // The sources state the grade as a number (5 = 一般). Names can only replace a missing one: a general series
  // may be called "BTS横浜開設19周年記念", or have 特選 in the title of all its races.
  const grade = race?.gradeNumber ?? card?.[5]?.g;
  const stated = GRADE_TAG[grade] || Object.values(GRADE_TAG).find(tag => tag === race?.gradeLabel);
  if (stated) return stated;
  const series = `${race?.title || ""} ${card?.[2] || ""}`;
  if (grade == null) {
    if (/\bSG\b|ボートレース(?:ダービー|メモリアル|クラシック|オールスター)|全日本選手権|オーシャンカップ|グランドチャンピオン|チャレンジカップ|グランプリ/i.test(series)) return "SG";
    if (/G[ⅠI1]|地区選手権|ヤングダービー|マスターズチャンピオン/i.test(series)) return "G1";
  }
  const name = `${race?.subtitle || ""} ${card?.[4] || ""}`;
  if (/準優/.test(name)) return "準優"; // Before 優勝, because the official name is 準優勝戦.
  if (/優勝/.test(name)) return "優勝";
  if (/ドリーム|選抜|特選/.test(name)) return "特選";
  return "";
}

export function analyzeProgramRows(program, scores, live, now, oddsFeed = null) {
  const counts = {
    total: 0,
    unscored: 0,
    scratched: 0,
    refund: 0,
    previewMissing: 0,
    changed: 0,
    missingLive: 0,
  };
  if (!program || scores?.date !== program.date || scores.fetched_at !== program.fetched_at) {
    return { rows: [], counts };
  }
  const validCards = new Map();
  for (const [venue, list] of Object.entries(program.venues || {})) {
    for (const card of list || []) {
      if (isValidProgramCard(card)) validCards.set(`${venue}:${card[0]}`, card);
    }
  }
  counts.total = validCards.size;

  const sameDayLive = live?.date === program.date ? live : null;
  const hasOpenApiDay = Boolean(
    sameDayLive?.source === "openapi" && Object.keys(sameDayLive.venues || {}).length > 0,
  );
  const scoredKeys = new Set();
  const rows = [];

  for (const row of scores.races || []) {
    const { venue, number, ids, win, top } = row;
    const key = `${venue}:${number}`;
    const card = validCards.get(key);
    if (!card || scoredKeys.has(key)) continue;
    scoredKeys.add(key);
    const entries = card[3];
    if (ids.length !== 6 || new Set(ids).size !== 6 ||
        entries.some((e, i) => e[1] !== ids[i])) {
      counts.changed++;
      continue;
    }
    const race = sameDayLive?.venues?.[venue]?.find(r => r.rno === number) ?? null;
    if (hasOpenApiDay && (!race || race.unavailable)) {
      counts.missingLive++;
      continue;
    }
    if (race) {
      if (race.scratchedRace || race.boats.length !== 6) {
        counts.scratched++;
        continue;
      }
      if (race.refundFrames?.length || race.result?.refunds?.length) {
        counts.refund++;
        continue;
      }
      if (race.boats.some(b => ids[b.frame - 1] !== b.reg)) {
        counts.changed++;
        continue;
      }
      if (race.previewMissingFrames?.length) {
        counts.previewMissing++;
        continue;
      }
    }
    const time = race?.deadline || card[1];
    const deadline = Date.parse(program.date + "T" + time + ":00+09:00");
    if (!Number.isFinite(deadline)) continue;
    const first = win.indexOf(Math.max(...win));
    const closed = Boolean(race?.finished) || deadline <= now;
    const majorTag = resolveMajorTag(card, race);
    rows.push({
      venue, number, ids, top, time, deadline, race, first,
      c1Win: win[0] ?? 0,
      hasCourseChange: Boolean(race?.preview?.hasCourseChange),
      oddsStatus: matchOddsStatus(oddsFeed, program.date, venue, number, ids),
      majorTag,
      isMajor: Boolean(majorTag),
      imminent: !closed && deadline > now && deadline - now <= 10 * 60 * 1000,
      missingHistory: Array.isArray(row.missing_history)
        ? entries.map(e => e[0]).filter(frame => row.missing_history.includes(frame)) : [],
      name: entries[first][2].replace(/[\s　]+/g, ""),
      winner: win[first], coverage: coverage(top),
      closed,
    });
  }
  counts.unscored = Math.max(0, counts.total - scoredKeys.size);
  return { rows, counts };
}

export function programRows(program, scores, live, now, oddsFeed = null) {
  return analyzeProgramRows(program, scores, live, now, oddsFeed).rows;
}

export function formatExclusionSummary(counts) {
  if (!counts) return "";
  const items = [
    ["欠場", counts.scratched],
    ["返還", counts.refund],
    ["展示欠測", counts.previewMissing],
    ["中止・未配信", counts.missingLive],
    ["出走変更", counts.changed],
    ["算出不可", counts.unscored],
  ].filter(([, n]) => n > 0);
  if (!items.length) return "";
  const total = items.reduce((sum, [, n]) => sum + n, 0);
  return `除外 ${total}R（${items.map(([label, n]) => `${label} ${n}`).join("・")}）`;
}

export function mountProgramBoard({
  venueName, racerName = (_, name) => name, openRace, escapeHTML, todayDate = defaultJstDate,
}) {
  const panel = document.getElementById("compare");
  const alertEl = document.getElementById("board-alert");
  const status = document.getElementById("board-status");
  const date = document.getElementById("board-date");
  const list = document.getElementById("board-rows");
  const more = document.getElementById("board-more");
  const sort = document.getElementById("board-sort");
  const venueFilter = document.getElementById("board-venue");
  const tagFilter = document.getElementById("board-tag");
  const high = document.getElementById("board-high");
  const upcoming = document.getElementById("board-open");
  const exhibition = document.getElementById("board-exhibition");
  let pinned = new Set();
  try {
    const saved = JSON.parse(localStorage.getItem("boatrate:pinned-venues"));
    if (Array.isArray(saved)) pinned = new Set(saved.filter(v => /^[0-9]{2}$/.test(v)));
  } catch {}

  function countdown(deadline, now) {
    if (deadline <= now) return "締切済";
    const seconds = Math.ceil((deadline - now) / 1000);
    if (seconds >= 3600) return `残り${Math.floor(seconds / 3600)}時間${Math.floor(seconds / 60) % 60}分`;
    return `残り${Math.floor(seconds / 60)}分${String(seconds % 60).padStart(2, "0")}秒`;
  }

  function updateCountdowns() {
    if (!panel.open || document.hidden) return;
    const now = Date.now();
    for (const node of list.querySelectorAll("[data-deadline]")) {
      const dl = Number(node.dataset.deadline);
      if (dl <= now) { render(); return; }
      node.textContent = countdown(dl, now);
      node.classList.toggle("is-imminent", dl - now <= 10 * 60 * 1000);
    }
    timer = setTimeout(updateCountdowns, 1000);
  }
  let program, scores, live, oddsFeed, selected, timer, modelMeta;
  let scoreByKey = new Map();
  let limit = 5;
  let automaticScope = true;
  let lastVenueKey = "";

  function syncVenueOptions(allRows) {
    if (!venueFilter) return;
    const venues = [...new Set(allRows.map(r => r.venue))].sort((a, b) => a.localeCompare(b));
    const key = venues.join(",") + "|" + [...pinned].sort().join(",");
    if (key === lastVenueKey) return;
    lastVenueKey = key;
    const prev = venueFilter.value || "all";
    venueFilter.replaceChildren(
      new Option(venues.length ? `全場（${venues.length}場）` : "全場", "all"),
      ...venues.map(v => new Option(`${pinned.has(v) ? "★ " : ""}${v} ${venueName(v)}`, v)),
    );
    venueFilter.value = prev === "all" || venues.includes(prev) ? prev : "all";
  }

  function updateHeaderAndAlerts() {
    if (!program || !scores) {
      if (alertEl) {
        alertEl.hidden = true;
        alertEl.textContent = "";
      }
      date.classList.remove("is-stale");
      return false;
    }
    const isStale = program.date !== todayDate();
    date.textContent = isStale ? `${program.date}（本日分 取得待ち）` : `${program.date}　朝・出走表`;
    date.classList.toggle("is-stale", isStale);
    document.getElementById("board-refined").hidden = !scores.refine_sha256;
    document.getElementById("board-long").hidden = !scores.long_model;

    const notices = [];
    if (isStale) {
      notices.push(`本日の公式番組表は取得待ちのため、前回（${program.date}）分を表示中です。下のレース選択では公開APIから本日分を開けます。`);
    }
    const modelMismatch = Boolean(
      modelMeta && (
        (scores.model_version != null && modelMeta.version != null && scores.model_version !== modelMeta.version) ||
        (scores.model_as_of && modelMeta.as_of && scores.model_as_of !== modelMeta.as_of) ||
        (scores.features_as_of && modelMeta.features_as_of && scores.features_as_of !== modelMeta.features_as_of)
      ),
    );
    if (modelMismatch) {
      notices.push("一覧は更新前のモデル・成績データで作成されています。詳細画面は最新の計算値です。");
    } else if (modelMeta && Boolean(scores.refine_sha256) !== modelMeta.refined) {
      notices.push("調子補正が一覧と詳細画面の片方だけに入っているため、確率が変わります。");
    }
    if (alertEl) {
      alertEl.hidden = !notices.length;
      alertEl.textContent = notices.join(" ");
    }
    return isStale;
  }

  function render() {
    clearTimeout(timer);
    if (!panel.open) {
      if (list.childElementCount) list.replaceChildren();
      return;
    }
    if (!scores || !program) return;
    const now = Date.now();
    updateHeaderAndAlerts();
    const { rows: all, counts } = analyzeProgramRows(program, scores, live, now, oddsFeed);
    syncVenueOptions(all);
    const pending = all.filter(r => !r.closed);
    if (automaticScope) {
      upcoming.checked = pending.length > 0;
      automaticScope = false;
    }
    const selectedVenue = venueFilter?.value || "all";
    const selectedTag = tagFilter?.value || "all";
    const rows = (upcoming.checked ? pending : all)
      .filter(row => {
        if (selectedVenue !== "all" && row.venue !== selectedVenue) return false;
        if (high.checked && row.coverage < 0.7) return false;
        if (exhibition.checked && row.race?.preview?.exhCount !== 6) return false;
        if (selectedTag === "odds" && !row.oddsStatus) return false;
        if (selectedTag === "course" && !row.hasCourseChange) return false;
        if (selectedTag === "major" && !row.isMajor) return false;
        if (selectedTag === "upset" && !(row.c1Win < 0.45)) return false;
        return true;
      });
    const rank = sort.value;
    const count = Number(rank) || 15;
    for (const row of rows) row.mass = coverage(row.top, count);
    const priority = row => rank === "time" ? 0 : rank === "winner" ? row.winner : row.mass;
    rows.sort((a, b) => Number(pinned.has(b.venue)) - Number(pinned.has(a.venue)) ||
      (rank === "time" ? Number(a.closed) - Number(b.closed) : priority(b) - priority(a)) || a.deadline - b.deadline ||
      a.venue.localeCompare(b.venue) || a.number - b.number);
    const active = list.querySelector("details[open]")?.dataset.key;
    const fragment = document.createDocumentFragment();
    const summary = pending.length ? "締切前 " + pending.length + "R" : "全レース締切済";
    const oddsReadyCount = all.filter(r => r.oddsStatus).length;
    const oddsSuffix = oddsReadyCount > 0 ? `　·　4分前オッズ済 ${oddsReadyCount}R` : "";
    const excl = formatExclusionSummary(counts);
    const exclSuffix = excl ? "　·　" + excl : "";
    status.textContent = !pending.length && upcoming.checked
      ? "全レース締切済。「締切前のみ」を外すと全件が表示されます。" + oddsSuffix + exclSuffix
      : !rows.length
        ? "条件に合うレースがありません。絞り込みを変更してください。" + oddsSuffix + exclSuffix
        : summary + "　·　" + rows.length + "R 該当" + oddsSuffix + exclSuffix + "　·　締切は日本時間";
    for (const row of rows.slice(0, limit)) {
      const item = document.createElement("details");
      item.className = "board-race";
      item.name = "board-selection";
      item.dataset.key = row.venue + "-" + row.number;
      item.open = item.dataset.key === active;
      const location = venueName(row.venue) + " " + row.number + "R";
      const frame = row.first + 1;
      const tags = [];
      if (row.majorTag) tags.push(`<span class="board-tag is-major">${escapeHTML(row.majorTag)}</span>`);
      if (row.oddsStatus === "captured") tags.push('<span class="board-tag is-odds">4分前オッズ</span>');
      else if (row.oddsStatus === "provisional") tags.push('<span class="board-tag is-warn">仮オッズ</span>');
      if (row.hasCourseChange) tags.push('<span class="board-tag is-warn">進入変更</span>');
      item.innerHTML = `
        <summary>
          <span class="board-place"><b>${escapeHTML(location)}</b><small>${row.closed ? "締切済" : "締切"} ${escapeHTML(row.time)}</small>
            ${row.closed ? "" : `<small class="${row.imminent ? "is-imminent" : ""}" data-deadline="${row.deadline}">${countdown(row.deadline, now)}</small>`}
            ${tags.length ? `<span class="board-tags">${tags.join("")}</span>` : ""}
            ${row.missingHistory.length ? "<small>選手履歴なし</small>" : ""}</span>
          <span class="board-fav"><span class="boat-pill b${frame}">${frame}</span>
            <span>${escapeHTML(racerName(row.ids[row.first], row.name))}<small>1着 ${percent(row.winner)}</small></span>
          </span>
          <span class="board-mass"><span>TOP${count} <strong>${percent(row.mass)}</strong></span>
            <meter min="0" max="1" value="${row.mass}" aria-label="3連単上位${count}点の合計確率"></meter>
          </span>
          <span class="board-arrow" aria-hidden="true"></span>
        </summary>`;
      // Most rows stay closed. Create their splits and 15 tickets on first use.
      const showDetails = () => {
        if (!item.open || item.childElementCount > 1) return;
        const detail = document.createElement("div");
        detail.className = "board-detail";
        detail.innerHTML = `
          ${row.missingHistory.length ? `<p class="board-note">${row.missingHistory.join("・")}号艇は選手履歴なし。履歴を標準値で補った参考予想です。</p>` : ""}
          <div class="board-splits">${limits.map(n => `<span>上位${n}点 <b>${percent(coverage(row.top, n))}</b></span>`).join("")}</div>
          <ol>${row.top.map(([code, p]) => `<li><b class="mono">${escapeHTML(code)}</b> ${(100 * p).toFixed(2)}%</li>`).join("")}</ol>`;
        if (row.race && selected === program.date) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "chip-btn";
          button.textContent = location + " の詳細を開く →";
          button.onclick = () => openRace(row.venue, row.number, count);
          detail.append(button);
        }
        item.append(detail);
      };
      item.ontoggle = showDetails;
      showDetails();
      const container = document.createElement("div");
      container.className = "board-row-with-actions";
      const buttons = document.createElement("div");
      buttons.className = "board-row-actions";
      const pin = document.createElement("button");
      pin.type = "button";
      pin.className = "chip-btn";
      pin.textContent = pinned.has(row.venue) ? "★" : "☆";
      pin.setAttribute("aria-label", venueName(row.venue) + "をお気に入りに固定");
      pin.setAttribute("aria-pressed", String(pinned.has(row.venue)));
      pin.onclick = () => {
        if (!pinned.delete(row.venue)) pinned.add(row.venue);
        try { localStorage.setItem("boatrate:pinned-venues", JSON.stringify([...pinned])); } catch {}
        render();
      };
      buttons.append(pin);
      if (row.race && selected === program.date) {
        const go = document.createElement("button");
        go.type = "button";
        go.className = "chip-btn";
        go.textContent = "開く";
        go.setAttribute("aria-label", location + "を開く");
        go.onclick = () => openRace(row.venue, row.number, count);
        buttons.append(go);
      }
      container.append(item, buttons);
      fragment.append(container);
    }
    list.replaceChildren(fragment);
    more.hidden = rows.length <= limit;
    more.textContent = "さらに" + Math.min(10, Math.max(0, rows.length - limit)) + "レースを表示";
    if (rows.some(row => !row.closed)) timer = setTimeout(updateCountdowns, 1000);
  }
  panel.ontoggle = render;
  for (const input of [sort, venueFilter, tagFilter, high, upcoming, exhibition].filter(Boolean)) {
    input.onchange = () => {
      if (input === upcoming) automaticScope = false;
      limit = 5;
      render();
    };
  }
  more.onclick = () => { limit += 10; render(); };
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      if (panel.open) render();
      else updateHeaderAndAlerts();
    }
  });
  return {
    setProgram(raw, forecasts) {
      program = raw;
      scores = forecasts;
      scoreByKey = new Map();
      lastVenueKey = "";
      if (!program || !scores || program.date !== scores.date || program.fetched_at !== scores.fetched_at) {
        program = scores = null;
        date.textContent = "更新待ち";
        date.classList.remove("is-stale");
        if (alertEl) {
          alertEl.hidden = true;
          alertEl.textContent = "";
        }
        document.getElementById("board-clock").textContent = "";
        status.textContent = "公式番組表と予想の更新を待っています。";
        list.replaceChildren();
        more.hidden = true;
        return;
      }
      if (live && live.date !== program.date) live = null;
      for (const r of scores.races || []) {
        scoreByKey.set(`${r.venue}:${r.number}`, r);
      }
      const time = iso => new Date(iso).toLocaleTimeString("ja-JP", {
        hour: "2-digit", minute: "2-digit", timeZone: "Asia/Tokyo",
      });
      document.getElementById("board-clock").textContent =
        "番組表取得 " + time(program.fetched_at) + "・一覧作成 " + time(scores.generated_at) + "（日本時間）。";
      updateHeaderAndAlerts();
      automaticScope = true;
      limit = 5;
      render();
    },
    setLive(day, requestedDate = day?.date ?? null) {
      selected = day?.date ?? requestedDate ?? null;
      if (!day) {
        if (!requestedDate || !program || program.date === requestedDate) live = null;
      } else if (!program || program.date === day.date) {
        live = day;
      }
      render();
    },
    setOddsFeed(feed) {
      oddsFeed = feed || null;
      if (panel.open) render();
    },
    setModelMeta(meta) {
      modelMeta = meta;
      updateHeaderAndAlerts();
    },
    getReference(activeRace, raceSlots, count) {
      if (!program || !scores || !activeRace || activeRace.date !== program.date) return null;
      if (!Array.isArray(raceSlots) || raceSlots.length !== 6) return null;
      const row = scoreByKey.get(`${activeRace.jcd}:${activeRace.race?.rno}`);
      if (!row || !Array.isArray(row.ids) || row.ids.length !== 6) return null;
      for (let i = 0; i < 6; i++) {
        if (raceSlots[i]?.reg !== row.ids[i]) return null;
      }
      const n = Math.min(count, row.top.length);
      if (n <= 0) return null;
      return { count: n, mass: coverage(row.top, n) };
    },
  };
}
