# 第三者監査 P0-1〜P1-2 修正と公開検証記録

2026年12月21日。監査基準コミットは `17e619fc`、並行作業取り込み元は `11f7ea34`。修正統合コミットは `1d7af34`（ワークフロー修正 `54f995c`）、本番データ反映確認コミットは `66025a6`（BOATRATE夜間）・`3d6a21f`（JRA夜間）。

## 修正前後の実測値

| 項目 | 修正前 | 修正後 |
|---|---:|---:|
| JRA夜間パリティ（`202609050612` 含む20R・63,668比較） | `AssertionError`（最大誤差 `8.607e-4`） | 合格（最大誤差 `4.979e-13`、`50689668421`） |
| JRA公開データ（`jra_data.json` / `today_races.json`） | 夜間更新停止 | `to=2026-12-20`（4,555R）/ `2026-12-21 07:45 JST` |
| BOATRATE 2026-12-21公式B 144R（app vs shadow / 新旧B） | TOP15差 47R・単勝1位差 3R（最大差 `0.02668`） | TOP15差 0R・単勝1位差 0R（最大差 `0`） |
| BOATRATE実データパリティ（v6 250R / v7 251R） | — | 最大差 `4.441e-15`（全120通り・周辺確率） |
| `boatrace/data/racer_features.json` v7状態 | `ratings`/`motors`/`rated_day` 欠損 | 1,640名 / 1,516機 / `rated_day=2026-12-21`（gzip 302,749 B） |
| BOATRATE通常起動の自サイト転送量（gzip） | 約988 KiB（当日版＋全選手版二重取得） | **422.1 KiB**（`#compare` 当日レース **420.2 KiB**） |
| BOATRATE 24場巡回後 JSヒープ（`check_mobile_memory.py`） | 7.89 MiB（`11f7ea34` 単独） | **5.959 MiB**（初期 3.83 MiB、DOM解放維持） |
| 予想実績（当日結果待ち144R存在時） | 前日確定回収率が「未確定」表示 | 前日確定分（12/20 152R・回収率 84.02%）を明示表示 |
| JRA予想実績（公式締切未確認35R） | 「全記録 35/35R (100%)」と混在 | 「公式締切確認済み 0/35R (0.00%) ／ 参考 35R」＋参考バナー分離（**2026-12-25 に数え方を変更**。[集計方法](race-records.md) の「JRAの締切の数え方」） |

## 原因と修正概要

### P0-1: JRA自動更新の復旧（`b1ed7ba`）
- **原因**: Python 3.12 `sum()`（Neumaier補償加算）と JS `+=` の 1 ULP 差が `202609050612` 馬番15の `rel_last_margin` で木9の閾値 `0.225` を跨いだこと、`math.log1p`/`Math.log1p` 差、および未丸め係数からの `parity.json` 生成。
- **修正**: `scripts/jra/train_jra.py` で IEEE-754 左結合加算 `_sum_f64` と `2^20` 特徴量量子化（`feature_scale`）を導入し、シリアライズ後係数で `parity.json` を生成。`jra/race-model.mjs` で任意 `feature_scale` に対応し、旧v3互換とシャドウ固定ピン保護のため `jra/frozen/race-model-v3.mjs` を凍結保存。`scripts/jra/test_parity_regression.py` と `scripts/jra/fixtures/race_202609050612.json` を追加。

### P0-2: BOATRATE予測経路の統一（`b1ed7ba`）
- **原因**: `normalizeOfficialToday` が公式Bの年齢・体重・見出しを OpenAPI 項目へ混在格納していたこと、`train_models.py` の `round(rno_norm, 6)` と B単独SG/G1 `grade_p=0.0`、および旧4列B＋OpenAPI `P` 時の v7見出しフォールバック不一致。
- **修正**: `boatrace/live-race.mjs` に `HIGH_CLASS_RE`・`resolveRaceGrade`・`resolveGradeP`・`resolveExtWeightAge` を集約し、`bAge`/`bWeight`/`header`/`hasOpenApiProgram` を分離。`boatrace/app.js`・`scripts/shadow/predict.mjs`・`scripts/train_models.py`・`scripts/replay_boat_rank_calibration.py`・`scripts/boat_parity_inputs.mjs` を単一仕様へ統一。`scripts/test_boat_input_paths.py`（新旧B×v6/v7×B単独/部分展示/完全展示の全24組合せ）を追加。

### P0-3: v7前向き検証の安全性（`a2070ba`, `54f995c`, `66025a6`）
- **原因**: `racer_features.json` の `ratings`/`motors`/`rated_day` 欠損時に `capture_v7` が exit 0 で終了していたこと、サーバー受領時刻の台帳未永続化、未確認LIVEや途中欠損日の除外・保留不足。
- **修正**: `scripts/shadow/v7_protocol.py` に `check_v7_feature_state` を追加して欠損・因果日違反時に `RuntimeError` を送出、`scripts/shadow/capture.py` で公開Pages上の `ratings.mjs` も照合。`scripts/shadow/checkpoint.py` に `stamp_verified_rows` でサーバー時刻 `receipt` を付与。`scripts/shadow/evaluate_v7.py` で未検証・時刻不備・公式直前未確認LIVEを除外し、30日未満・結果未取得日・全欠損日・途中欠損日（PRE `<80%`）を保留。開始前に `scripts/shadow/v7-protocol.json` の `predict.mjs` ピンを更新し、`daily-pipeline.yml` の `export_web_json.py` 直後に `check_v7_feature_state` 検証を追加（あわせて朝リトライのインデントされたBashヒアドキュメント `PY` を修正）。本番 `model_params.json` は v6 を維持。

### P1-1: 軽量化と通信障害対策（`a2070ba`）
- **原因**: 通常起動・タブ切替で即時 `ensureFullRoster()` が走り二重取得となっていたこと、`boatrace_active.json` のネットワーク例外未捕捉、および `racer_features.json` 失敗時に不完全な全選手状態で上書きしていたこと。
- **修正**: `scripts/stage_venues.py` の `active_ids` を当日＋クイック選手へ統一。`boatrace/app.js` の全選手取得を真に必要な操作時のみに限定し、`boatrace_active` / `racer_features_active` 障害時の全選手版フォールバックと、`ensureFullRoster()` の原子的検証（失敗時は正常な当日版世代を保持し警告表示・リトライ可能、初期特徴量失敗時は不完全な予測を停止）を実装。`#data-reload-warning` を全タブ可視化し、`scripts/check_boat_browser.py` に通常起動転送量・4種の障害注入テストを追加。

### P1-2: 公開実績の更新改善とJRA参考分離（`a2070ba`）
- **原因**: `race-records.yml` の確定処理が `15 14,23 * * *` のみで遅延時に翌朝03:21まで未採点が残り、`--quick` が過去日をスキップしていたこと。UI側で当日未確定時に前日確定回収率を隠し、JRA見出しで参考記録を公式記録と合算していたこと。
- **修正**: `scripts/race_records.py` に `has_unsettled` を追加し、`--quick` 実行時でも直近14日以内の過去未採点・払戻未確認日を自動再確認。`.github/workflows/race-records.yml` にオフピーク夜間・早朝cron（`23 13,14,15,23 * * *`）と `workflow_run` 確定処理・`lhasa` 常設を追加。`boatrace/forecast-records.mjs` / `forecast-records.html` / `forecast-records.css` に `settledAggregate`・`coverageHeadline`・参考記録バナーを追加し、確定日回収率の閲覧とJRA参考分離を実装（`11f7ea34` の `DETAIL_DAYS = 3` と閉鎖DOM解放は維持）。

## 再現コマンド

```bash
set -euo pipefail
for f in boatrace/*.js boatrace/*.mjs jra/*.js jra/*.mjs; do node --check "$f"; done
rm -rf .work/pages-check && mkdir -p .work/pages-check
cp -a index.html eva boatrace jra .work/pages-check/
bash scripts/stage_web_assets.sh .work/pages-check
PUBLIC_SITE=.work/pages-check node --test scripts/test_*.mjs scripts/jra/test_*.mjs
python3 -m unittest discover -s scripts -p 'test_*.py'
python3 -m unittest discover -s scripts/jra -p 'test_*.py'
python3 -m unittest discover -s scripts/shadow -p 'test_*.py'
python3 scripts/check_web_size.py
python3 scripts/check_web_size.py --root .work/pages-check
python3 scripts/verify_boat_real_parity.py --work .work/real-parity --model boatrace/data/model_params.json
python3 scripts/verify_boat_real_parity.py --work .work/real-parity --model scripts/shadow/v7-model.json
python3 scripts/check_boat_browser.py --site .work/pages-check --race-json .work/real-parity/20261220.json --width 390
python3 scripts/check_boat_browser.py --site .work/pages-check --race-json .work/real-parity/20261220.json --width 320
python3 scripts/check_mobile_memory.py --site .work/pages-check --records .work/race-records-check --day 2026-12-20
```

## 残存リスク
1. `2026-12-22 00:00 JST` 開始の v7 前向き検証について、初回 `race-shadow.yml` キャプチャと週次チェックポイント（`receipt` 付与・公式直前照合率）を実稼働で確認する必要がある。
2. JRA予想実績はUI分離済みだが、正式成績（`official`）の蓄積には週末開催時の公式発売締切時刻付き観測の継続確認が必要。→ 出馬表に締切が載らないと分かったため、2026-12-25 に発走15分前までの記録をすべて締切前として数える形に変えた。
3. GitHub Actions の大規模遅延時はオフピーク分散でも数十分〜1時間程度の採点遅延が起こり得る。
