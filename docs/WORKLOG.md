# 共同作業ログ（Codex / Gemini 共通）

新しい作業を完了したら、**先頭の「現在の本番状態」を更新し、「作業履歴」の一番上に追記**してください。

## 現在の本番状態（2026-12-21 08:40 JST 時点）

- **最新 `main` コミット**: `3d6a21f`（コード最新 `54f995c` + BOAT夜間 `66025a6` + JRA夜間 `3d6a21f`）
- **稼働モデル**:
  - BOATRATE: **v6**（`as_of: 2026-12-06`、`racer_features.json`: `as_of: 2026-12-20` / `rated_day: 2026-12-21`、gzip 302,749 B）
  - TURFRATE (JRA): **v3**（`as_of: 2026-12-06`、`jra_data.json`: `to: 2026-12-20` 4,555R、`today_races.json`: `2026-12-21 07:45 JST`）
- **進行中・監視中のイベント**:
  - **BOATRATE v7 前向き検証**: `2026-12-22`〜`2027-01-20` JST（`scripts/shadow/v7-protocol.json` 固定済み。期間開始後のモデル・プロトコル変更・再学習は禁止）。目標 PRE ≥ 3,500R / LIVE ≥ 500R（公式直前照合 `matched` のみ評価対象）。
  - **JRA公式発売締切付き記録**: 現状 `race-records` 上は公式締切確認済み 0R / 参考 35R。UI上で明確分離済みだが、週末開催時の `official` 記録取得状況を引き続き監視。
- **維持すべき重要最適化（退行禁止）**:
  - `11f7ea34` モバイルメモリ最適化（`boatrace/racer-windows.mjs`, `boatrace/venue-data.mjs` LRU, 遅延 `getSearchIndex()`, `forecast-records.mjs` 閉鎖DOM解放＋3日キャッシュ上限）
  - `a2070ba` 初回転送量削減（通常起動 422.1 KiB / `#compare` 420.2 KiB gzip）と特徴量障害時の原子的な旧世代保持・自動フォールバック

---

## 追記テンプレート

```markdown
### YYYY-MM-DD HH:MM JST | Agent（Codex / Gemini） | コミット `<sha>`
- **担当範囲**:
- **主な変更ファイル**:
- **検証結果**:
- **次担当への引き継ぎ・注意点**:
```

---

## 作業履歴（新しい順）

### 2026-12-21 07:50 JST | Gemini (Antigravity) | コミット `b1ed7ba`〜`3d6a21f`
- **担当範囲**: 第三者監査 P0-1〜P1-2 修正、`11f7ea34` との競合なし統合、`daily-pipeline.yml` Bashヒアドキュメント構文エラー修正、本番Actions・実画面公開確認（詳細: `docs/audit-fixes-2026-12-21.md`）。
- **主な変更ファイル**:
  - P0-1: `scripts/jra/train_jra.py`, `jra/race-model.mjs`, `jra/frozen/race-model-v3.mjs`, `scripts/jra/test_parity_regression.py`, `scripts/jra/fixtures/race_202609050612.json`
  - P0-2: `boatrace/live-race.mjs`, `boatrace/app.js`, `scripts/shadow/predict.mjs`, `scripts/train_models.py`, `scripts/replay_boat_rank_calibration.py`, `scripts/boat_parity_inputs.mjs`, `scripts/test_boat_input_paths.py`
  - P0-3: `scripts/shadow/v7_protocol.py`, `scripts/shadow/capture.py`, `scripts/shadow/checkpoint.py`, `scripts/shadow/evaluate_v7.py`, `scripts/shadow/v7-protocol.json`, `scripts/shadow/test_v7.py`
  - P1-1: `boatrace/app.js`, `boatrace/index.html`, `scripts/stage_venues.py`, `scripts/check_boat_browser.py`
  - P1-2: `scripts/race_records.py`, `.github/workflows/race-records.yml`, `boatrace/forecast-records.mjs`, `boatrace/forecast-records.html`, `boatrace/forecast-records.css`, `scripts/test_race_records.py`, `scripts/test_forecast_records.mjs`
  - CI: `.github/workflows/daily-pipeline.yml`（`check_v7_feature_state`・新テスト追加・朝リトライ `PY` インデント修正）
- **検証結果**:
  - Node 37/37 pass、Python 92/92 pass、`check_web_size.py` 合格
  - JRA夜間Actions `50689668421` 成功（20R・63,668比較、最大誤差 `4.98e-13` `< 1e-9`）
  - BOATRATE夜間Actions `50688771610` 成功（`racer_features.json` に `ratings` 1,640名 / `motors` 1,516機 / `rated_day: 2026-12-21` 反映、gzip 302,749 B）
  - `check_boat_browser.py`（390px/320px）合格（通常起動 422.1 KiB / `#compare` 420.2 KiB、通信障害注入4種合格）
  - `check_mobile_memory.py` 合格（24場後 JSヒープ 3.83→5.959 MiB、DOM解放維持）
  - 公開URL 4画面（`boatrace/`, `forecast-records.html`, `forecast-records.html?app=jra`, `jra/`）実ブラウザ確認済み
- **次担当への引き継ぎ・注意点**:
  - `2026-12-22 00:00 JST` から v7 シャドウ記録が自動開始。初回キャプチャ成功と週次チェックポイントの `receipt` 付与を確認すること。
  - `scripts/shadow/v7-protocol.json` と `boatrace/race-model.mjs` / `boatrace/ratings.mjs` / `scripts/shadow/predict.mjs` は試験期間中変更しないこと。

### 2026-12-21 06:48 JST | Codex | コミット `11f7ea34`
- **担当範囲**: モバイル環境でのJSメモリ最適化および実績詳細DOM解放（詳細: `docs/mobile-memory-2026-12-21.md`）。
- **主な変更ファイル**: `boatrace/racer-windows.mjs`, `boatrace/venue-data.mjs`, `boatrace/app.js`, `boatrace/forecast-records.mjs`, `scripts/check_mobile_memory.py`, `scripts/test_web_performance.mjs`
- **検証結果**: 24場巡回後JSヒープ 19.89 → 7.89 MiB（約60%削減）、BOAT/JRA実績詳細DOM解放確認、表示文面SHA-256一致。
- **次担当への引き継ぎ・注意点**: `boatrace/app.js` 改修時は `packWindows`/`withCourseWindows`・遅延 `getSearchIndex()`・LRU場別読み込みを維持し、`check_mobile_memory.py` で退行確認すること。

### 2026-12-21 06:12 JST | Codex → Gemini 統合 | コミット `17e619f`（元ブランチ `codex/boatrate-phases` `6d81b97`）
- **担当範囲**: 朝番組表公開の分離、v7シャドウ台帳プロトコル導入、欠場艇条件付き再正規化、セッション内EVオッズ保持、検証JSON遅延取得、全場ボードUI強化（詳細: `docs/boatrate-phases.md`）。
- **検証結果**: v6 250件・v7 251件実データパリティ最大差 `4.44e-15`、320/390px回帰通過。
