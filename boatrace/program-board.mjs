// Trifectas are mutually exclusive. Keep unconditional mass even after filtering.
export function coverage(tickets, count = tickets.length) {
  return tickets.slice(0, count).reduce((sum, ticket) => sum + ticket[1], 0);
}

const percent = p => (100 * p).toFixed(1) + "%";
const limits = [3, 6, 10, 15];

export function renderCoverage(panel, tickets, limit, refund) {
  panel.hidden = !tickets.length;
  if (panel.hidden) return;
  const options = panel.querySelector(".coverage-options");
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
  const size = Math.min(limit, tickets.length);
  const note = refund ? "返還あり・参考値" : "表示中の組み合わせ";
  panel.querySelector(".coverage-caption").textContent =
    note + " " + size + "点の合計確率 " + percent(coverage(tickets, size));
}

export function programRows(program, scores, live, now) {
  if (!program || scores?.date !== program.date || scores.fetched_at !== program.fetched_at) return [];
  const rows = [];
  for (const row of scores.races) {
    const { venue, number, ids, win, top } = row;
    const card = program.venues[venue]?.find(r => r[0] === number);
    if (!card || !/^([01]\d|2[0-3]):[0-5]\d$/.test(card[1])) continue;
    const entries = card[3];
    if (entries.length !== 6 || ids.length !== 6 || new Set(ids).size !== 6 ||
        entries.some((e, i) => e[0] !== i + 1 || e[1] !== ids[i])) continue;
    const race = live?.date === program.date
      ? live.venues[venue]?.find(r => r.rno === number) : null;
    if (race && (race.scratchedRace || race.refundFrames?.length || race.boats.length !== 6 ||
        race.boats.some(b => ids[b.frame - 1] !== b.reg))) continue;
    const time = race?.deadline || card[1];
    const deadline = Date.parse(program.date + "T" + time + ":00+09:00");
    if (!Number.isFinite(deadline)) continue;
    const first = win.indexOf(Math.max(...win));
    rows.push({
      venue, number, top, time, deadline, race, first,
      name: entries[first][2].replace(/[\s　]+/g, ""),
      winner: win[first], coverage: coverage(top),
      closed: Boolean(race?.finished) || deadline <= now,
    });
  }
  return rows;
}

export function mountProgramBoard({ venueName, openRace, escapeHTML }) {
  const panel = document.getElementById("compare");
  const status = document.getElementById("board-status");
  const date = document.getElementById("board-date");
  const list = document.getElementById("board-rows");
  const more = document.getElementById("board-more");
  const sort = document.getElementById("board-sort");
  const high = document.getElementById("board-high");
  const upcoming = document.getElementById("board-open");
  let program, scores, live, selected, timer;
  let limit = 5;
  let automaticScope = true;

  function render() {
    clearTimeout(timer);
    if (!panel.open || !scores || !program) return;
    const now = Date.now();
    const all = programRows(program, scores, live, now);
    const pending = all.filter(r => !r.closed);
    if (automaticScope) {
      upcoming.checked = pending.length > 0;
      automaticScope = false;
    }
    const rows = (upcoming.checked ? pending : all)
      .filter(row => !high.checked || row.coverage >= 0.7);
    const rank = sort.value;
    const count = Number(rank) || 15;
    for (const row of rows) row.mass = coverage(row.top, count);
    const priority = row => rank === "time" ? 0 : rank === "winner" ? row.winner : row.mass;
    rows.sort((a, b) => priority(b) - priority(a) || a.deadline - b.deadline ||
      a.venue.localeCompare(b.venue) || a.number - b.number);
    const active = list.querySelector("details[open]")?.dataset.key;
    const fragment = document.createDocumentFragment();
    const summary = pending.length ? "締切前 " + pending.length + "R" : "全レース締切済";
    status.textContent = !pending.length && upcoming.checked ? "全レース締切済。「締切前のみ」を外すと全件が表示されます。" :
      !rows.length ? "条件に合うレースがありません。絞り込みを変更してください。" :
      summary + "　·　" + rows.length + "R 該当　·　締切は日本時間";
    for (const row of rows.slice(0, limit)) {
      const item = document.createElement("details");
      item.className = "board-race";
      item.name = "board-selection";
      item.dataset.key = row.venue + "-" + row.number;
      item.open = item.dataset.key === active;
      const location = venueName(row.venue) + " " + row.number + "R";
      const frame = row.first + 1;
      item.innerHTML = `
        <summary>
          <span class="board-place"><b>${escapeHTML(location)}</b><small>${row.closed ? "締切済" : "締切"} ${escapeHTML(row.time)}</small></span>
          <span class="board-fav"><span class="boat-pill b${frame}">${frame}</span>
            <span>${escapeHTML(row.name)}<small>1着 ${percent(row.winner)}</small></span>
          </span>
          <span class="board-mass"><span>TOP${count} <strong>${percent(row.mass)}</strong></span>
            <meter min="0" max="1" value="${row.mass}" aria-label="3連単上位${count}点の合計確率"></meter>
          </span>
          <span class="board-arrow" aria-hidden="true"></span>
        </summary>
        <div class="board-detail">
          <div class="board-splits">${limits.map(n => `<span>上位${n}点 <b>${percent(coverage(row.top, n))}</b></span>`).join("")}</div>
          <ol>${row.top.map(([code, p]) => `<li><b class="mono">${escapeHTML(code)}</b> ${(100 * p).toFixed(2)}%</li>`).join("")}</ol>
        </div>`;
      if (row.race && selected === program.date) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "chip-btn";
        button.textContent = location + " の詳細を開く →";
        button.onclick = () => openRace(row.venue, row.number, count);
        item.lastElementChild.append(button);
      }
      fragment.append(item);
    }
    list.replaceChildren(fragment);
    more.hidden = rows.length <= limit;
    more.textContent = "さらに" + Math.min(10, Math.max(0, rows.length - limit)) + "レースを表示";
    if (pending.length) {
      const next = Math.min(...pending.map(r => r.deadline));
      timer = setTimeout(render, Math.min(86400000, next - now + 100));
    }
  }
  panel.ontoggle = render;
  for (const input of [sort, high, upcoming]) {
    input.onchange = () => {
      if (input === upcoming) automaticScope = false;
      limit = 5;
      render();
    };
  }
  more.onclick = () => { limit += 10; render(); };
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && panel.open) render();
  });
  return {
    setProgram(raw, forecasts) {
      program = raw;
      scores = forecasts;
      if (!program || !scores || program.date !== scores.date || program.fetched_at !== scores.fetched_at) {
        program = scores = null;
        date.textContent = "更新待ち";
        document.getElementById("board-clock").textContent = "";
        status.textContent = "公式番組表と予想の更新を待っています。";
        list.replaceChildren();
        more.hidden = true;
        return;
      }
      date.textContent = program.date + "　出走表";
      const time = iso => new Date(iso).toLocaleTimeString("ja-JP", {
        hour: "2-digit", minute: "2-digit", timeZone: "Asia/Tokyo",
      });
      document.getElementById("board-clock").textContent =
        "番組表取得 " + time(program.fetched_at) + "・一覧作成 " + time(scores.generated_at) + "（日本時間）。";
      automaticScope = true;
      limit = 5;
      render();
    },
    setLive(day) {
      selected = day?.date;
      if (day && (!program || program.date === selected)) live = day;
      render();
    },
  };
}
