# Agent Collaboration Guide (Codex / Gemini Shared)

作業開始前に必ず以下を確認し、完了後に `docs/WORKLOG.md` を更新してください。

## 1. 開始前チェック
1. `git fetch origin main` で最新 `main` を確認し、並行作業のコミットを取り込んでから編集する。
2. `docs/WORKLOG.md` の先頭（現在の本番状態・固定ピン・保留事項・直近ログ）を確認し、既に修正・実装済みの項目を再実装したり上書きしない。
3. 特に `boatrace/app.js` / `boatrace/forecast-records.mjs` は競合しやすいため、ファイル全体を上書きせず差分統合する。

## 2. 絶対に守る制約
- 無料運用・登録不要・静的 GitHub Pages を維持（有料API・外部サーバー不可）。
- ルートの `index.html`、`eva/`、および `race-records` ブランチの過去予測記録を破壊・遡及変更しない。
- 公開 JSON は各 gzip 500 KiB 未満（`boatrace/data/racer_features.json` は 320 KiB 未満）。
- Python ↔ JavaScript の確率差は `< 1e-9` を厳守（許容誤差やテスト閾値の緩和禁止）。
- モデル精度・数値精度・既存機能を犠牲にした軽量化を禁止。
- 未検証候補（例: BOATRATE v7）を昇格条件達成前に本番昇格させない（現行本番: BOATRATE v6＋調子補正＋長期データの予想 / TURFRATE v3）。
- 固定ピンや凍結済みプロトコルを変更しない:
  - `scripts/shadow/capture.py` (`PINS`、`boatrace/frozen/race-model-v6.mjs`、`jra/frozen/race-model-v3.mjs`)
  - `scripts/shadow/v7-protocol.json`（試験期間 `2026-12-22`〜`2027-01-20` JST 開始後は変更禁止）
- BOATRATEの画面・一覧・予想実績の確率は「v6＋調子補正」に「長期データの予想」を混ぜたもの（`docs/boatrate-phases.md`）。計算は `boatrace/refine.mjs` と `scripts/boat_refine.py` にあり、直すときは両方を直して `verify_boat_real_parity.py` と `test_boat_refine.py` で一致を確かめる。
  - 長期データの予想は、夜の処理の最後に `scripts/boat_long.py` が `boatrace/data/long_forecast.json` へ書く（ブラウザでは計算しない）。木と、ネット（`boat_long.Network`、学習は手動の `scripts/fit_boat_net.py`）の平均を書く。`scripts/boat_long_model.json.gz` と `refine_params.json` は必ず一緒に置き換える。日付や識別子が合わない間は、混ぜずに「v6＋調子補正」になる。
    - `scripts/boat_long.py`（`site_races()`）と `scripts/fit_boat_long.py`（`archive_races()`）を変更する際は、`fan` 37列形式と全特徴量を完全一致させ、実データ重複日で NaN 不一致0件・高相関パリティおよび当日結果反転・欠損に対する無漏洩テスト（`test_boat_long.py`）を確認する。
    - `scripts/fit_boat_long.py` 等で LightGBM の `Dataset.save_binary()` を使って学習を再開する場合は、`save_binary()` が `init_score` を保存しないため、必ず `init_score` を別ファイル保存してロード直後に `set_init_score()` と存在アサーションを行う。
    - `scripts/fit_boat_long.py predict` や `fit_boat_exhibit.py predict` で年別入力（`inputs_YYYY.npz`）から予測する場合は、年別ファイル間で特徴量列順が異なるケースに備えて必ずモデルの `saved["inputs"]` 順へ明示整列してから推論し、少数レースで `Forecast.tickets()` とのパリティを確認する。
    - LightGBM 学習（`fit_boat_refine.py` / `fit_boat_long.py` 等）を複数プロセス並列で同時に走らせると OpenMP スレッド競合で大幅に遅延するため、`num_threads` を明示分割しない限り1プロセスずつ順次実行する。特に `fit_boat_refine.py` 実行時は `OPENBLAS_NUM_THREADS=2` を明示指定し、中断した過去プロセスの残留がないことを確認する。
  - `boatrace/data/refine_params.json` は手で書き換えず、`scripts/fit_boat_refine.py` で作る。モデルの `version` を変えたら作り直す（合わない間は自動で補正なしになる）。
  - `boatrace/data/rough_water.json` も手で書き換えず、`scripts/fit_boat_rough.py` で作る。`long` なし単独（`v6+form`）では風係数の符号が反転するため、`long` 混成時かつ `base_version`・`long_model` 一致時の直前荒天レース（`wind > 3m` または `wave > 3cm`）のみに限定適用する（穏やか水面・事前予想は完全 0 変動、モデル更新で不一致の間は自動無効化）。
  - `boatrace/data/form_state.json` は夜の処理が `racer_features.json` と同じ日付で作る。片方だけを更新・復旧すると補正が外れる。
  - 当日の調子は `data/venues/` の開催場ごとのファイルに入れて配信する。初回の読み込みに `form_state.json` 全体を足さない（18場開催で約672 KiB、上限722 KiB）。
  - 場の独自展示（`scripts/fetch_original_exh.py` / `scripts/boat_site_exhibition.py` / `boatrace/site-exhibition.mjs`）は、周回短縮（安定板等）時に一周だけ `--.--` や大村の `測定不能` になり（`[None, turn, straight]` として記録。見出しも大村は漢字の `回り足`）、悪天候時はまわり足・直線が10秒台になることもある（例: 2027-01-01 鳴門6R 10.83）。`boatrace/data/site_exhibition.json` の現行重みは3種同時学習（一周と直線の共線性あり）のため、予想計算・`odds.json` の `site` 付与は3種×6艇そろったレースのみに限定する。大村（`24`）のSPページは展示掲出中のみ独自展示テーブルが出現し翌日・展示前は非掲載に戻るため、実ページ確認は開催当日の展示時間帯に行う。
  - `boatrace/race-model.mjs` の `effectiveLiveCourses()` は `slot[1] !== slot[0]` を手動進入オーバーライドとする設計である。公式・API レース（`manualCourse === false`）は学習・パリティ規約どおり `slot[1] = frame` を維持し、画面で手動進入コースを変更したとき（`s.manualCourse === true`）のみ `slot[1]` に `s.course` を渡す。
- `scripts/requirements.txt` を導入しない軽量ワークフロー（`boat-odds.yml` / `jra-odds.yml` / `jra-weights.yml` / `jra-results.yml` / `race-records.yml` 等）から呼ぶスクリプト・テストは Python 標準ライブラリのみで完結させ、`numpy` 等への推移的 import を入れない（変更時は `numpy` 未導入環境で対象テストを実行して確認）。
- GitHub Actions のマルチチェックアウト（`git -C` で配信ブランチへ push する構成）は認証配置互換のため `actions/checkout@v5`（Node 24）を維持し、挙動変更のある `v6` 以降へ検証なしで更新しない。
- モバイル画面で CSS Grid 配下に横スクロール表（`overflow-x: auto`）を含むカード・`<details>` を配置する場合は、親グリッド項目に `min-width: 0; max-width: 100%` を指定して 320px/390px 幅の横はみ出しを防ぐ。

## 3. 最低限の回帰確認コマンド
変更領域に応じて以下を実行し、結果を `docs/WORKLOG.md` に記録する。

```bash
# 構文・配信サイズ・単体テスト
for f in boatrace/*.js boatrace/*.mjs jra/*.js jra/*.mjs; do node --check "$f"; done
python3 scripts/check_web_size.py
PUBLIC_SITE=.work/pages-check node --test scripts/test_*.mjs scripts/jra/test_*.mjs
python3 -m unittest discover -s scripts -p 'test_*.py'
python3 -m unittest discover -s scripts/jra -p 'test_*.py'
python3 -m unittest discover -s scripts/shadow -p 'test_*.py'

# 実データパリティ・モバイルUI/障害注入・メモリ回帰
python3 scripts/verify_boat_real_parity.py --work .work/real-parity --model boatrace/data/model_params.json
python3 scripts/verify_boat_real_parity.py --work .work/real-parity --model scripts/shadow/v7-model.json
python3 scripts/check_boat_browser.py --site .work/pages-check --race-json .work/real-parity/20261220.json --width 390
python3 scripts/check_mobile_memory.py --site .work/pages-check --records .work/race-records-check --day 2026-12-20
```

- ブラウザ検証スクリプト（`check_boat_browser.py` / `check_refresh_browser.py` / `check_mobile_memory.py`）は既定で `/usr/bin/chromium` を参照するため、`/usr/bin/google-chrome` 環境では `BOAT_CHROMIUM=/usr/bin/google-chrome` を指定して実行する。
- Playwright E2E で `.race-results-grid`・`#race-table-wrap` 配下（`content-visibility: auto`）の画面外要素を検証する際は `innerText` が空文字を返すため `textContent`（またはスクロール後）で参照し、60秒間隔ポーリング検証では `Date.now()` が固定される `page.clock.set_fixed_time()` ではなく `page.clock.install()` を使う。

## 4. 主要ドキュメント
- `docs/WORKLOG.md` — 最新の稼働状態・共同作業ログ・引き継ぎメモ
- `docs/audit-fixes-2026-12-21.md` — P0-1〜P1-2監査修正の実測値と再現手順
- `docs/mobile-memory-2026-12-21.md` — モバイルメモリ最適化（`11f7ea34`）の実測値と再現手順
- `docs/boatrate-phases.md` — フェーズ実装・検証・ロールバック手順
- `docs/race-shadow.md` / `docs/race-records.md` — シャドウ検証・公開予想実績の仕様
