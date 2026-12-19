const app = new URLSearchParams(location.search).get("app") === "jra" ? "jra" : "boatrace";
const byId = id => document.getElementById("records-" + id);
const name = app === "jra" ? "TURFRATE" : "BOATRATE";
const base = "https://raw.githubusercontent.com/imakurudev-eng/-/race-records/" + app + "/";
const repository = "https://github.com/imakurudev-eng/-";
const duration = byId("period"), mode = byId("mode"), daySelect = byId("day");
let days = [], detailRequest = 0;

byId("title").textContent = name + " 予想実績";
document.title = byId("title").textContent;
byId(app === "jra" ? "jra" : "boat").setAttribute("aria-current", "page");
byId("mode-label").hidden = app !== "jra";
const storedTheme = localStorage.getItem(app === "jra" ? "turfrate_theme" : "boatrate_theme");
if (storedTheme === "dark" || storedTheme === "light") document.documentElement.dataset.theme = storedTheme;

function add(parent, tag, text, cls) {
  const el = document.createElement(tag);
  el.textContent = text;
  if (cls) el.className = cls;
  parent.append(el);
  return el;
}
const yen = n => n.toLocaleString("ja-JP") + "円";
const ratio = (a, b) => b ? (a / b * 100).toFixed(2) + "%" : "集計待ち";
const jst = value => new Date(value).toLocaleString("ja-JP", { timeZone: "Asia/Tokyo" });
const get = async name => {
  const response = await fetch(base + name, { signal: AbortSignal.timeout(10000) });
  if (!response.ok) throw new Error("data unavailable");
  return response.json();
};

function renderPeriod() {
  const n = Number(duration.value);
  const since = new Date(Date.now() + 9 * 3600000 - (n - 1) * 86400000);
  const selected = duration.value === "all" ? days : days.filter(d => d.day >= since.toISOString().slice(0, 10));
  const group = mode.value;
  const sum = key => selected.reduce((a, d) => a + (d[group]?.[key] || 0), 0);
  const target = selected.reduce((a, d) => a + d.target, 0);
  const recorded = sum("recorded"), graded = sum("graded"), stake = sum("stake");
  const hasUnconfirmed = sum("pending") > 0 || sum("missing_pay") > 0;
  const metrics = byId("metrics");
  metrics.replaceChildren();
  byId("status").textContent = selected.length
    ? selected.at(-1).day + "〜" + selected[0].day + "（日本時間・" + selected.length + "開催日）"
    : "この期間は記録の集計待ちです。";
  if (target) {
    const amount = sum("confirmed_return");
    for (const [label, value] of [
      ["記録", recorded + "/" + target + "R（" + ratio(recorded, target) + "）"],
      ...(app === "jra" ? [["記録の内訳", "出馬表 " + sum("pre") + "R ／ 全頭体重あり " + sum("live") + "R"]] : []),
      ["照合完了", graded + "R"],
      ["単勝Top1", ratio(sum("win"), graded)],
      ["3連単TOP15", ratio(sum("top15"), graded)],
      ["照合済みの購入想定額", graded ? yen(stake) : "集計待ち"],
      ["払戻総額", hasUnconfirmed ? "未確定" : graded ? yen(amount) : "集計待ち"],
      ["差引収支", hasUnconfirmed ? "未確定" : graded ? yen(amount - stake) : "集計待ち"],
      ["回収率", hasUnconfirmed ? "未確定" : ratio(amount, stake)],
    ]) {
      const item = add(metrics, "span", label + " ", "meta-chip");
      add(item, "strong", value);
    }
  }
  byId("notes").textContent = target
    ? "結果待ち " + sum("pending") + "R ／ 払戻未確認 " + sum("missing_pay") + "R ／ 出走・発走変更 " +
      sum("field_changed") + "R ／ 同着・返還等 " + sum("special_result") + "R。例外レースは集計対象外。"
    : "";
  const oldDay = daySelect.value;
  daySelect.replaceChildren(new Option("選択", ""));
  for (const d of selected) daySelect.add(new Option(d.day, d.day));
  daySelect.disabled = !selected.length;
  daySelect.value = selected.some(d => d.day === oldDay) ? oldDay : "";
  renderDay();
}

async function renderDay() {
  const seq = ++detailRequest, day = daySelect.value;
  const out = byId("detail"), status = byId("detail-status");
  out.replaceChildren();
  status.textContent = day ? "開催日の記録を読み込んでいます。" : "";
  if (!day) return;
  try {
    const { races } = await get(day + ".json");
    if (seq !== detailRequest) return;
    const rows = races.filter(row => row.group === mode.value);
    status.textContent = rows.length ? rows.length + "レース" : "この条件の予想記録はありません。";
    for (const row of rows) {
      const { forecast: f, result: r } = row;
      const details = add(out, "details", "", "forecast-summary");
      add(details, "summary", "場コード " + f.venue + "・" + f.number + "R ／ " + ({
        graded: r.rank ? "3連単 " + r.rank + "位で的中" : "3連単TOP15圏外",
        field_changed: "出走・発走変更", special_result: "同着・返還等", pending: "結果待ち",
      }[r.status] || "未確認"));
      add(details, "p", "記録 " + jst(row.proof_time) + " JST ／ モデル " + row.model.slice(0, 12) +
        " ／ " + (f.mode === "live" ? "全頭体重あり" : "出走表") +
        (typeof f.weights === "number" ? "（体重 " + f.weights + "/" + f.ids.length + "頭）" : ""));
      add(details, "p", "的中組番 " + (r.actual || "未確定") + " ／ 公式3連単払戻 " +
        (r.official_pay == null ? "未確認" : yen(r.official_pay)));
      add(details, "p", "単勝1位 " + f.top1[0] + "番（" + ratio(f.top1[1], 1) + "） ／ TOP15合計 " + ratio(f.mass, 1));
      add(details, "p", f.top15.map(([code, p]) => code + " " + ratio(p, 1)).join(" ／ "));
      add(details, "a", "発走前記録の実行ログ").href = repository + "/actions/runs/" + row.run + "/attempts/" + row.attempt;
      if (r.source && app === "boatrace") {
        add(details, "span", " ／ ");
        add(details, "a", "公式結果ファイル").href = r.source;
      } else if (r.source) {
        add(details, "p", "JRA公式結果の参照番号 " + r.source);
      }
    }
  } catch {
    if (seq === detailRequest) status.textContent = "記録を読み込めませんでした。開催日を再選択してください。";
  }
}

async function load() {
  byId("retry").hidden = true;
  try {
    days = (await get("index.json")).days;
    renderPeriod();
  } catch {
    byId("status").textContent = "集計を取得できませんでした。";
    byId("retry").hidden = false;
  }
}

duration.onchange = renderPeriod;
mode.onchange = renderPeriod;
daySelect.onchange = renderDay;
byId("retry").onclick = load;
load();
