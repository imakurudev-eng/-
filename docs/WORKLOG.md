# 共同作業ログ（Codex / Gemini 共通）

新しい作業を完了したら、**先頭の「現在の本番状態」を更新し、「作業履歴」の一番上に追記**してください。

## 現在の本番状態（2027-01-03 00:01 JST 時点）

- **いちばん新しい公開（本件）**: 安定板使用・2周短縮（1200m）のゼロ追加リクエスト取得＆UI警告＋直前荒天水面補正（`boatrace/data/rough_water.json`、726 B / gzip 395 B）。既存の `v6＋調子補正＋長期データの予想＋exhibit` の上で、長期予想混成時かつ直前風速 > 3m または波高 > 3cm の荒天レースのみに限定適用（穏やか水面・事前予想は完全 0.00000 変動）。
- **最新 `main` ベース**: `c4441fd`（`9105862` 大村 `測定不能`・`回り足` 対応＆手動進入バグ修正、`c4441fd` `AGENTS.md` ルール追記）。
- **直近の修正（本件）**: 非公開 `imakurudev-eng/boatrace-archive`（2005〜2026-12-28・118.7万R）の系統的分析で実証された特徴量・モデリング改善を `boat_long` v2（`b42c46a`）および v3（`e9e63e9a7abed6a1`）として本番統合済み。
- **その前の修正**: `fcf2378`（長期データの予想 v1 混成）・`f5a75fb`（全場中止時の公式K読み取り修正）・`8f6008a`（作業ログ更新）が `main` 反映済み。
- **さらに前の修正**: `702e5b0`（BOATRATE 調子補正）、`f89124a`・`8d6f075`（TURFRATE 割安な複勝・3連単的中確率順・単勝複勝オッズ保存）、`fedb841`（中止レース扱い等）はいずれも `main` 反映済み。
- **配信専用ブランチ**:
  - `race-records`（過去予想実績。push 競合時の3回リトライ追加）
  - `boat-odds`（BOATRATE 当日締切4分前公式3連単・2連複オッズ `odds.json`、gzip < 500 KiB — 本件から安定板使用レースに `"stabilizer": true`、短縮レースに `"distance": 1200` も追加リクエスト 0 回で自動記録）
  - `jra-odds`（TURFRATE JRA 当日締切4分前公式3連単オッズ：軽量インデックス `odds.json`＋レース別 `odds/{rid}.json`、各ファイル gzip < 500 KiB。12/26 は不具合で0R、同日夜に修正し、12/27 は全24Rを取得。次の開催から、同じファイルの `wide` に公式ワイドオッズ、`odds.json` の各レースの `win_place` に単勝・複勝オッズも入る）
  - `jra-weights` / `jra-results`（マージ安全な `push_json_feed` 化＋2枠リレー運用）
- **稼働モデル**:
  - BOATRATE: **v6＋調子補正＋長期データの予想（v3、`e9e63e9a7abed6a1`）＋展示タイムの小さな補正＋直前荒天水面補正（`rough_water.json`、直前風 > 3m または波 > 3cm のみ発動）**（v6は `as_of: 2026-12-06`、補正係数は 12/26 までのレースで決定、長期モデル v3 `e9e63e9a7abed6a1`、荒天水面補正 `rough_water.json` は 2026-12-26 までの本番再現 OOS で学習）
  - TURFRATE (JRA): **v3**（`as_of: 2026-12-06`、`jra_data.json`: `to: 2026-12-27`、`today_races.json`: `169.4 KiB` gzip + `today_runs.json`: `14.0 KiB` gzip に分離済み（合算 `183.3 KiB`、分離前 `196.2 KiB` より `-12.9 KiB` 軽量化））。レース画面に初めに出る勝率は「オッズ込み」（過去の市場の評価から学んだ点数と発走前の単勝オッズ。`docs/turfrate-market.md`）で、v3は「AIだけ」を押すと出る。予想実績の公式集計はv3のまま、同一レース並置比較セクション（`blend_compare`）を追加
- **進行中・監視中のイベント**:
  - **BOATRATE v7 前向き検証**: `2026-12-22`〜`2027-01-20` JST（**実施中**。`scripts/shadow/v7-protocol.json` 固定済み。期間開始後のモデル・プロトコル変更・再学習は禁止）。目標 PRE ≥ 3,500R / LIVE ≥ 500R（公式直前照合 `matched` のみ評価対象）。
  - **BOATRATE 締切4分前オッズ収集**: `.github/workflows/boat-odds.yml`（`daily-pipeline.yml` 完了時の `workflow_run` 起動＋毎時バックアップ cron＋`window1→window2→window3` 最大15.6h連続リレー。3枠で最終レースまで終わらなければ `handover` が次の収集を起動、目標リード240秒・ウィンドウ270〜15秒、3連単120通り＋2連複15通りを取得。失敗時は45秒おきに5回まで試す）。2027-01-20 までは、同じジョブの中の `scripts/shadow/pace.py` が v7 の記録（`race-shadow.yml`）も20分おきに起動する。
  - **競艇の当日番組表の公開**: 夜の処理（`daily-pipeline.yml` の evening）の最後に `scripts/today_card.py` が、当日分が未公開なら番組表と予想を公開する。番組表が先に公開済みなら、その夜に取り込んだ成績で一覧の予想だけを作り直す。23時台に終わった場合は翌日 00:45 JST まで待つ。朝の予約（07:13 JST）と snapshot の復旧は今までどおり残す。12/25 分は、日付が変わった直後の 0:03 に `scripts/shadow/pace.py` が朝の更新を起動し、0:04 に公開された（run 51610604937、`461a6ad`）。
  - **TURFRATE (JRA) 締切4分前3連単オッズ収集**: `.github/workflows/jra-odds.yml`（`JRA autonomous pipeline and Pages`・`JRA race-day weights` 完了時の `workflow_run` 起動＋毎時バックアップ cron 08:07〜18:07 JST＋`window1→window2→window3` 最大15.6h連続リレー＋`handover` 自動引き継ぎ、目標リード240秒・ウィンドウ270〜15秒）。開催日の未明（おおむね 00:45 以降）に起動した分は、最初の取得の70分前まで待ってから収集と馬体重の監視を始める（`window2`/`window3` は `--no-weight-kick`）。**開催日の実運用は 2026-12-26 が初回**（0R）。12/27 は全24Rを、締切の237〜267秒前に取得した。発走・締切の変更は、取得が済むまで `odds.json` の `shifted_deadlines` に残し、次の枠へ引き継ぐ。画面も、取得前はこの締切に従う。
  - **競馬の馬体重・確定結果のリアルタイム監視**: `.github/workflows/jra-weights.yml`（2枠×5.2hリレー、03:23〜18:23 JST cron）・`.github/workflows/jra-results.yml`（2枠×3.5hリレー、08:11〜19:11 JST cron）。いずれも `scripts/data_branch.py:push_json_feed` でリモートとマージしながら安全に配信する。
  - **画面のオッズ再確認（競艇・競馬共通）**: 締切235秒前に最初の確認、180秒前まで20秒ごと、締切90秒後まで45秒ごと（GitHub API の未認証上限は1時間60回）。
  - **競馬の予想実績の数え方**: 2026-12-25 に利用者の指示で変更。発走予定15分前までに終わった記録を、すべて「締切前の記録」として数える（JRAの発売締切は発走の1〜2分前。出馬表に締切は載らず、保存済みの 1,087 件すべてで空だった）。`race-records` の `official` / `reference` の印と過去の記録は変えていない。
  - **競馬モデルの自動昇格ゲート**: 2026-12-28 に利用者承認のもと、`scripts/race_snapshots.py` の `observed_before_jra` へ移行し、`scripts/jra/train_jra.py` でも明示締切がない JRA 観測は「発走予定15分前（`race["start_time"]` または `payload["scheduled"]` − 15分）」を締切として判定するよう整合済み（明示締切がある場合は厳格判定を維持。現行本番 v3 は未変更、保存済み出馬表が `promo_cutoff` に入る 2027年2月末ごろから `>= 150R` かつ全統計ゲート達成時のみ昇格が機能する）。
  - **競馬の出馬表の一部公開**: 枠順の確定前は、そろった開催から順に公開する。金曜の朝は土曜の全レースと日曜のG1、土曜の昼に日曜の残りが出る。残り件数は `today_races.json` の `waiting`（日付ごと）と画面に出る。
  - **v7 のチェックポイント**: 12/23 の初回（run 51176311314）は `Late workflow receipt` で失敗。受領時刻の比べ方を直し、実際の記録で集計が最後まで通ることを手元で確認した。修正後の集計は、12/23 の手動実行（run 51346869557）で GitHub Actions 上でも最後まで通った。次の予約は 2027-01-02 01:31 JST 以降。
  - **v7 の期間中の集計**: 利用者の承認を得て、件数だけを出す修正を 2026-12-23 に `main` へ反映した。v6/v7 の成績比較は、期間が終わり最終日の結果がそろってから出る。次の集計からは、件数を実行の注釈（annotation）にも出す。`gh api repos/{owner}/{repo}/check-runs/{job_id}/annotations` で読める。
  - **v7 の LIVE の件数不足（対策を `main` へ反映済み、効果は未確認）**: 以前のペースだと約330R で、500R に届かない見込みだった。利用者の承認を得て、記録を20分おきにする変更を 2026-12-23 に反映した（下の作業履歴）。12/24 は時刻どおり20分おきに動いたが、番組表が未公開だったため 08:12〜08:52 の3回は記録が0件だった（同日に対策。下の作業履歴）。LIVE の1日の件数は引き続き確認する。
  - **展示後補正の次期改善（案A'、リモート待機ブランチ `origin/feat/boat-long-live-v3` `9c9903f`・未公開）**: v3 土台で再学習した `long_live.json`（ID `83defc0591839b5e`・gzip 9.36 KiB）＋ `BLOCKS[4]` 修正を実装・全回帰検証済み。v7 前向き検証（〜2027-01-20）および v3 最終確認（2027-01-21〜5,200R）の完了後、**2027年2月下旬**に最新履歴で `refine_params.json` を作り直してから `main` へ公開予定（本番コード・モデル・データは無変更）。
  - **場ごとの展示の数字（一周・まわり足・直線）の締切前の記録**: 2027-01-01〜2027-03-31、オッズ収集の中で毎日読む（1日110回まで）。`boat-odds` の `exhibition_trial.json`。周回を短くしたレースは一周が `--.--` や `測定不能`（大村）なので、まわり足と直線だけを記録する（一周は null）。3つそろったレースだけ、同じ数字を `odds.json` の各レースの `site` にも載せ、画面の「独自展示入り」の予想（試験中、標準の予想とは別）だけが使う。標準の予想に入れるかは、3月末ごろに効果を見て利用者が決める。
- **維持すべき重要最適化（退行禁止）**:
  - `11f7ea34` モバイルメモリ最適化（`boatrace/racer-windows.mjs`, `boatrace/venue-data.mjs` LRU, 遅延 `getSearchIndex()`, `forecast-records.mjs` 閉鎖DOM解放＋3日キャッシュ上限）
  - `a2070ba` 初回転送量削減（通常起動 514.6 KiB / `#compare` 597.2 KiB、目標 722 KiB 以下。2027-01-02 実測は通常起動 572.1 KiB / `#compare` 665.2 KiB gzip）と特徴量障害時の原子的な旧世代保持・自動フォールバック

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

### 2027-01-03 00:04 JST | Antigravity (Gemini) | コミット `HEAD`（ベース `6366c5c`） | `rough_water.json` 運用ルールを `AGENTS.md` へ追記し、`GEMINI.md` のルール追記方針を更新
- **担当範囲**: 利用者の指示（「毎回確認せず追記してよい」）に基づき、`boatrace/data/rough_water.json` の生成・適用制約を `AGENTS.md` へ追記し、`GEMINI.md` のルール追記手順を「都度確認せず直接 `AGENTS.md` へ簡潔に追記して報告」へ更新。アプリ・モデル・データ・ワークフローは無変更。
- **主な変更ファイル**: `AGENTS.md`、`GEMINI.md`、`docs/WORKLOG.md`
- **検証結果**: `git diff --check`、`python3 scripts/check_web_size.py` 合格（ドキュメントのみ変更）。

### 2027-01-03 00:01 JST | Antigravity (Gemini) | コミット `6366c5c`（ベース `c4441fd`） | 安定板・1200m短縮の自動記録＆UI警告と、OOS実証済み直前荒天水面補正（`rough_water.json`）を実装・公開
- **担当範囲**: 利用者承認（B案）に基づく、①安定板使用（`安定板使用`）および2周短縮（`1200m`）の公式データ分析・ゼロ追加リクエスト収集・UI警告実装、②`boatrace-archive`（719,076R）＋`boatrace_history.sqlite`（実レース前 `P` プレビュー 112,260R）を用いた完全リークなし OOS 学習・検証と、本番パイプライン（`v6＋調子補正＋長期予想＋exhibit`）上での有意改善が実証された直前荒天水面補正（`boatrace/data/rough_water.json`）の実装・公開。v6/v7 固定ファイル、`model_params.json`、`refine_params.json`、`site_exhibition.json`、`boat_long_model.json.gz`、ルート `index.html`、`eva/`、過去 `race-records`、ワークフローは一切無変更。
- **実証分析の要約（完全 OOS・本番同一パイプライン `v6+form+long+exhibit` 上）**:
  - 公式 K ファイルには `安定板` の記載が 0 件のため、まず `boat_live_odds.py` の既存 `odds3t` HTML から追加 HTTP リクエスト 0 回で `stabilizer`・`distance` を取得・蓄積する仕組みを構築（実ページ検証済: 2027-01-02 23-1R 通常 / 19-6R 1800m+安定板 / 24-2R 1200m+安定板）。
  - 本番の直前予想は `v6_live（36.7%）＋長期予想 long（63.6%）＋exhibit` 混成のため、前夜計算の `long` 側が直前気象（風速・場相対風向・波高）を 63.6% 希釈しており、荒天水面で1着確率の過信・風向差（追い風2コース差し増／向かい風1・2コース減）の過小評価が残ることを実証。
  - **荒天限定 6特徴量 `log1p` 飽和モデル**（`w3_c1, wv3_c1, hw3_c2, tw3_c2, bw_w4, bw_wv4` × 3着順＝18係数、L2=800、`wind > 3m` または `wave > 3cm` かつ `long` 混成時のみ発動）を月次ウォークフォワード 43,961R（2026-03〜2026-12、各月とも過去データのみで学習）で検証した結果：
    - **全レース（43,961R）**: 3連単 LogLoss **`-0.000476`（95% CI `[-0.000722, -0.000237]`）**、**10/10 か月全月改善**、TOP15 `+0.01pt`、1着 ECE **`0.002138 → 0.001514`（-29.2%）**。
    - **荒れ水面（風≥4m | 波≥4cm | 1200m、12,582R）**: **`-0.001663`（95% CI `[-0.002494, -0.000828]`）**、TOP15 `+0.05pt`。
    - **強風（風≥5m、5,942R）**: **`-0.003105`（95% CI `[-0.004846, -0.001403]`）**、TOP15 `+0.19pt`。
    - **追い風強風（≥5m、2,791R）**: **`-0.00525`（95% CI `[-0.00795, -0.00241]`）**、TOP15 `+0.14pt`。
    - **高波（波≥6cm、1,741R）**: **`-0.005708`（95% CI `[-0.010481, -0.001031]`）**、TOP15 `+0.06pt`。
    - **2周短縮（1200m、1,227R）**: **`-0.00310`**、TOP15 `+0.24pt`。
    - **穏やか水面（風≤3m・波≤3cm・1800m、31,356R）＆事前予想**: **完全 `0.00000`（ビット同一）**。
    - なお `long` なし単独（`v6+form`）では風係数の符号が反転するため、`long` 混成時かつ `base_version`・`long_model` 一致時のみ有効化する安全ゲートを設けた。また `1200m` 直接係数は気象統制後の増分が有意でないため入れず、UI警告＋荒天気象経由の自動補正とした。
- **主な変更ファイル**:
  - `scripts/boat_live_odds.py`（`parse_odds3t()` へ `stabilizer`・`distance` 抽出追加、`capture_due_races()` で通常時 0 バイト増のまま `stabilizer: true`・非1800m `distance` を記録）
  - `boatrace/live-race.mjs`・`boatrace/live-odds.mjs`（OpenAPI `distance` および `odds.json` の `meta.stabilizer` / `meta.distance` を保持・公開）
  - `scripts/fit_boat_rough.py`（新規・手動学習＆ウォークフォワード95% CIゲート付き `rough_water.json` 生成スクリプト）、`boatrace/data/rough_water.json`（新規・726 B / gzip 395 B）
  - `scripts/boat_refine.py`・`boatrace/refine.mjs`（`usableRoughWater` / `roughWaterActive` / `roughWater` 追加、Python↔JS `< 1e-9` 一致）
  - `boatrace/app.js`・`boatrace/index.html`（`rough_water.json` 読み込み＆`refinedRace()` 適用、荒天補正発動時の「荒天水面補正反映」表示、`安定板使用`・`1200m短縮` のチップ／戦術警戒／予想の要点表示、キャッシュ版番更新 `refine.mjs?v=4`・`live-race.mjs?v=20270102-1`・`live-odds.mjs?v=20270102-1`・`app.js?v=20270102-3`）
  - `scripts/stage_venues.py`（`BUNDLE_NAMES` へ `rough_water.json` 追加）、`scripts/forecast_boat.mjs`、`scripts/verify_boat_real_parity.py`、`scripts/verify_parity.mjs`
  - `scripts/test_boat_live_odds.py`、`scripts/test_boat_live_odds.mjs`、`scripts/test_boat_refine.py`、`scripts/check_refresh_browser.py`（単体・パリティ・ブラウザ E2E テスト追加）
- **検証結果**:
  - 構文・サイズ: 全 `boatrace/*.{js,mjs}`・`jra/*.{js,mjs}` `node --check` 合格、`check_web_size.py`（リポジトリ＆`.work/pages-check`）合格（`rough_water.json` 395 B gzip、`app.js` 63,408 B gzip、`refine.mjs` 5,184 B gzip）。
  - 単体テスト: `PUBLIC_SITE=.work/pages-check node --test` **81/81** 合格（0 skip）、`numpy` 未導入の標準ライブラリ環境で `test_fetch_original_exh`＋`test_boat_live_odds`＋`test_check_web_size` **45/45**＆`scripts/shadow/test_pace.py` **16/16** 合格、フル Python テスト `scripts/` **117/117**・`scripts/jra/` **87/87**・`scripts/shadow/` **47/47**（計 **251/251**）全件合格。
  - 実データパリティ: `verify_boat_real_parity.py` v6（300R・調子補正＆`rough_water.json` 込・120通り）最大差 **`4.44e-15`**・v7（301R・120通り）最大差 **`4.44e-15`**（ともに `< 1e-9` 合格）。
  - ブラウザ E2E・メモリ: `check_boat_browser.py` 390px・320px 全合格（通常起動 `572.1 KiB` / `#compare` `665.2 KiB` gzip、上限 `722 KiB` 以内）、`check_mobile_memory.py` **5/5** 合格、`check_refresh_browser.py` **37/37** 合格（新設 `boat_stabilizer_and_shortened_alerts_render`・`boat_rough_water_adjusts_live_forecast` 含む）。
- **次担当への引き継ぎ・注意点**:
  - `boatrace/data/rough_water.json` は `base_version` と `long_model` に紐づくため、将来 `model_params.json` や `boat_long_model.json.gz`（2027年2月下旬の `feat/boat-long-live-v3` 統合など）を更新した際は、不一致の間は自動で無効化される。必要に応じて `scripts/fit_boat_rough.py` で再生成すること（手で書き換えない）。
  - 今後 `boat-odds` の `odds.json` に実測の `"stabilizer": true` が冬場を通じて十分蓄積されたら、`fit_boat_rough.py` で安定板直接フラグの OOS 効果を追加検証できる。

### 2027-01-02 18:12 JST | Antigravity (Gemini) | コミット `9105862`（ベース `295109b`） | 大村の周回短縮 `測定不能`・`回り足` 対応と手動進入コース計算・展示2艇注記バグを修正
- **担当範囲**: 展示タイム・独自展示タイムの深掘り点検（実データ・数理・コード）で見つかった実害バグの修正（利用者承認の A案）。v6/v7 固定ファイル、`model_params.json`、`refine_params.json`、`site_exhibition.json`、過去予想実績、`index.html`（ルート）・`eva/`、ワークフロー、通常（手動進入なし）公式レースの予想確率は一切無変更。
- **主な変更ファイル**:
  - `scripts/fetch_original_exh.py`（`TIMES_RE` の一周欠損側に `(?:測定|計測)不能` を追加）
  - `scripts/boat_site_exhibition.py`（`named` 判定に大村見出し `"回り足"` を追加）
  - `boatrace/app.js`（手動進入コース変更 `s.manualCourse` オン時のみ `slot[1]` に `s.course ?? i + 1` を渡し、出走表モード・直前モード双方で手動進入が正しく計算・表示されるよう修正。展示反映下限注記を `times.length > 0 && times.length < 3` へ修正）
  - `boatrace/index.html`（`app.js?v=20270102-2` へキャッシュ版番更新）
  - `scripts/test_fetch_original_exh.py`、`scripts/test_boat_live_odds.py`、`scripts/check_refresh_browser.py`（大村 `測定不能`/`回り足` 単体テスト、手動進入 PRE/LIVE＋2艇展示注記のブラウザ回帰テスト追加）
  - `docs/WORKLOG.md`
- **検証結果**:
  - 構文・サイズ: 全 `boatrace/*.{js,mjs}`・`jra/*.{js,mjs}` `node --check` 合格、`check_web_size.py`（リポジトリ＆`.work/pages-check`）合格（`boatrace/app.js` 配信版 62,785 B gzip）。
  - 単体テスト: `PUBLIC_SITE=.work/pages-check node --test` **81/81** 合格（0 skip）、`numpy` 未導入の標準ライブラリ環境で `test_fetch_original_exh`＋`test_boat_live_odds`＋`test_check_web_size` **44/44**＆`scripts/shadow/test_pace.py` **16/16** 合格、フル Python テスト `scripts/` **115/115**・`scripts/jra/` **87/87**・`scripts/shadow/` **47/47**（計 **249/249**）全件合格。
  - 実データパリティ: `verify_boat_real_parity.py` v6（300R・調子補正込・120通り）最大差 `4.44e-15`・v7（301R・120通り）最大差 `4.44e-15`（ともに `< 1e-9` 合格）。
  - 実ページ照合（1ページ、メモリ上のみ）: 大村 2027-01-02 1R（`74,659 B`、`測定不能`）で `named=True`・6艇 `[None, turn, straight]` 完全一致を確認。
  - ブラウザ E2E・メモリ: `check_boat_browser.py` 390px・320px 全合格（初回 570.2 KiB / `#compare` 663.3 KiB gzip）、`check_mobile_memory.py` 5/5 合格、`check_refresh_browser.py` **35/35** 合格（新設 `boat_manual_course_moves_the_forecast` 含む）。
- **次担当への引き継ぎ・注意点**:
  - 独自展示タイムの数理面（3月末の再評価・再学習時に `history.sqlite` で検証すべき課題）: ①1艇外れ値による6艇算術平均汚染＆`±2.5`クリップ飽和（直近3日間約150R中24件・約15%で発生、最速艇の勝率逆転を確認）、②場ごとの計測距離差によるレース内SD最大3.5倍の偏り（直線SD 若松 `0.034s` vs 鳴門 `0.119s`）、③3着直線重み `-0.0345` の共線性および冬場に多い周回短縮2種レース向け重み検討。
  - 今夜 23:19 JST ごろの `daily-pipeline`（`evening`）ログで、修正版による 1/1・1/2 分（大村含む）の `Original exhibition (O)` 取得件数を確認する。

### 2027-01-02 08:58 JST | Antigravity (Gemini) | コミット `HEAD`（ベース `7a7736d`） | `af8adde` の実ページ照合（23ページ）完了＋独自展示の注意点を `AGENTS.md` へ追記
- **担当範囲**: Claude 公開版 `af8adde`（`7a7736d`）の [`parse_original_exh()`](scripts/fetch_original_exh.py) 実ページ検証（既知10場の通常・短縮・10秒台・欠場・展示前 計23ページを1.2秒間隔・メモリ上で照合）および、利用者の承認に基づく `AGENTS.md` への再発防止ルール追記。アプリ・スクリプト・モデル・重み・v6/v7 固定ファイル・ルート `index.html`・`eva/`・過去実績・ワークフローは一切無変更。
- **主な変更ファイル**: `AGENTS.md`、`docs/WORKLOG.md`
- **検証結果**:
  - 実ページ照合（23ページ、リポジトリ保存なし）: 大村（`24`）を除く既知9場の通常・短縮（1/2 三国1R・1/1 鳴門6R `10.83`・1/1 芦屋8R 欠場艇あり・1/1 下関8R/若松12R 復活含む）と展示前5場で **全艇 100% 一致・誤拾い 0 件・展示前誤検出 0 件**。短縮ダッシュは確認9場すべて半角 `--.--`。
  - 手元単体テスト `test_fetch_original_exh.py`・`test_boat_live_odds.py`（32件）全合格、`git diff --check`・`python3 scripts/check_web_size.py` 合格（ドキュメント2ファイルのみ変更、`daily-pipeline.yml` の `push` トリガ対象外）。
- **次担当への引き継ぎ・注意点**:
  - 残る時刻待ち確認3点: ①12:14 JST 以降の `boat-odds`（新コード切替後の `exhibition_trial.json` / `odds.json`）、②17:34 JST 以降の大村（`24`）実テーブル確認（展示掲出中のみ表示されるため朝時点は57.7 KiB・非掲載）、③23:19 JST ごろの `daily-pipeline`（`evening`）ログで 1/1 取り直し（旧コード夜の記録は `10 races across 2 venues`）と 1/2 分の件数確認。

### 2027-01-02 08:45 JST | Claude Code | コミット `af8adde`（ベース `cfa2c0f`） | 一周が `--.--` のレースを読めず、場ごと読むのをやめていた不具合などを修正
- **担当範囲**: 利用者から届いたバグ報告（別のエージェントが1/1の場のページを見て作成）のうち、利用者が選んだ範囲。予想、重み（`site_exhibition.json`）、予想実績、v6・v7、ワークフローは無変更。
- **主な変更ファイル**: `scripts/fetch_original_exh.py`、`scripts/boat_site_exhibition.py`、`boatrace/app.js`、`boatrace/index.html`、試験（`scripts/test_fetch_original_exh.py` を新設、`test_boat_live_odds.py`、`check_refresh_browser.py`）
- **原因と変更内容**:
  - **読み取り**: 一周が `--.--`（2周に短縮したレースなど）の艇は行ごと捨てていた。4艇そろわないとレース全体が「数字なし」。報告によると1/1は8場86Rのうち68Rがこれだった。一周を null にして、まわり足と直線を残す。範囲も広げた（一周30〜49.99、まわり足3〜15.99、直線4〜15.99。1/1の鳴門6Rにまわり足10.83）。
  - **3レースで打ち切る決まり（`GIVE_UP`）**: 上の理由で前半に「数字なし」が続き、下関7〜12R・若松11〜12R（3つそろっていた）を読まなかった。一周だけないレースも「数字あり」と数えるので、打ち切らなくなる。決まり自体は変えていない。
  - **締切の延長**: 延びる前に2回読んで数字がなかったレースを、新しい締切の7分前・5分前に読み直す。
  - **夜の収集**: 既知の10場（`KNOWN`、`fetch_original_exh.py` に移した）は、1Rが読めなくても2R以降を読む。ほかの場は従来どおり1Rで確かめる。
  - **画面**: 独自展示入りのボタンを読み込み中にもう一度押すと、2回切り替わっていた。押せないようにした。数字が変わったときも予想を描き直す。
- **予想に使う範囲は同じ**: `attach()` は、3つ×6艇そろったレースだけに `site` を付ける（変更なし）。重みは3つそろったレースで学んだもの。学習（`fit_boat_site.py`）は一周が null のレースを自動で除く。
- **外部サイトへのアクセス**: 場のページは1日64回（1/1）から、上限の110回近くまで増える見込み。上限は変えていない。夜の収集は、1Rが読めない日に1場あたり最大11回増える。利用者の承認済み（1/2）。上限に届く日は、遅い時間の場（大村など）が読めないことがある（12/31は大村11・12R）。
- **やらなかったこと**: 報告の「記録が落ちる」（`data_branch.py`）は、12/20〜1/1のログで本番の衝突が0回、落ちても次の保存で戻るので見送り。`data_branch.py` は競馬のオッズ収集も使う。最速の色づけ、結果カードの表示などの改善も見送り。
- **検証結果**: `scripts` 113件（新しい5件は元のコードで失敗）、`scripts/shadow` 47件、Node 52件＋配信6件、配信サイズ、`check_boat_browser.py`（390px・320px）、`check_refresh_browser.py` 34件（独自展示の確認は元の `app.js` で失敗）、`check_mobile_memory.py` 5ケースに合格。`app.js` は gzip で18バイト減（古いコメントを短くした）。初回の読み込みは 662.9 KiB（`#compare`、1/2の開催分）。
- **訂正**: 2027-01-01 17:16の記録の「`GIVE_UP` はこのままでよい」「短縮レースは数字が出ない」は、同じ読み取りの欠点から出た誤り。
- **次担当への引き継ぎ・注意点**:
  - 大村（24）はページの作りが違い、1/1に読めなかった理由は未確認。
  - 一周のないレースを予想に使うかは、まわり足と直線だけの重みを学んで効果を見てから。3月末の判断に合わせる。
  - 1/1の分は、その夜の収集で取れていない。1/2夜（23:19）の収集が、直した読み取りで1/1も読み直す見込み（`--lookback-days 2`）。

### 2027-01-01 17:46 JST | Claude Code | コミット `HEAD`（ベース `2c04a34`） | 締切が2回延びたレースのオッズを取り逃す不具合を修正
- **担当範囲**: 1/1の常滑12R（開催された）のオッズが、延長後の締切（16:12）の前に取れていなかったことの調査と修正。予想、画面、ワークフローは無変更。
- **主な変更ファイル**: `scripts/boat_live_odds.py`（1か所）、`scripts/test_boat_live_odds.py`
- **原因**: 延長されたレースのページは、販売が再開されるまで「締切時オッズ」（更新時刻なし）と出ることがある。収集はこれを「もう締め切った」と判断し、新しい締切が先にあっても、そのレースを二度と見なかった。12/26の宮島7Rのログに残っている（締切 13:17→13:35、`skipped post-close snapshot (lead=1331s)`）。
- **変更内容**: 締切を過ぎたとき（残り15秒未満）だけ、そのレースを終わりにする。締切前に「締切時オッズ」と出たときは、ふつうの失敗と同じに数える（45秒あけて、合わせて5回まで）。
- **外部サイトへのアクセス**: ふだんは増えない。12/22〜12/31のログで本番に起きたのは1回だけ。起きたときに、そのレースで数回ふえる。
- **検証結果**: `test_boat_live_odds.py` 30件（宮島7Rの流れを再現する1件を追加。元のコードでは失敗する）、`test_pace.py` 16件、`test_boat_live_odds.mjs` 14件に合格。
- **次担当への引き継ぎ・注意点**:
  - 1/1の常滑12Rが同じ流れだったかは、そのときの回（run 53098633721）が終わるとログで確かめられる。
  - 12/24〜1/1で締切が延びたレースは142。延長後に取り直せなかったのは5つで、3つは成績なし（12/25の大村6R・丸亀10R、1/1の三国5R）、2つが取り逃し（12/26の宮島7R、1/1の常滑12R）。
  - 延びた締切が前倒しに戻ることもある（1/1の常滑7R、13:20→13:17。締切52秒前に取得）。途中で締切を見直すには読む回数が増えるので、変えていない。

### 2027-01-01 17:16 JST | Claude Code | コミット `HEAD`（ベース `562a496`） | 切り替えボタンの間隔と、独自展示入りのときの色。公開後の確かめで分かったこと
- **担当範囲**: 利用者の依頼「その間に何か修正点や改善点があればなおしておいて」。見た目だけの変更。予想、収集、ワークフローは無変更。
- **主な変更ファイル**: `boatrace/style.css`（レース画面の切り替えボタンの間を8pxあけた。独自展示入りのときはボタンに色をつけた）、`boatrace/index.html`・`boatrace/forecast-records.html`（CSSの版の印）
- **検証結果**: Node 42件＋配信6件、`check_boat_browser.py`（390px・320px）、`check_refresh_browser.py` 34件、配信サイズに合格。初回の通信量は 622.6 KiB（`#compare`）のまま。明るい画面、暗い画面、PCの幅を目で確かめた。
- **分かったこと（変更なし）**:
  - **3レース続けて数字がなければその場をやめる規則（`GIVE_UP`）は、このままでよい。** 12/2〜12/26の132場日のうち、3レース続けて数字が出なかった日は7日あり、そのあとに数字が戻ったレースは0。7日のうち5日は、数字の消えたレースがすべて公式成績で1200mへの短縮だった。
  - **結果の出たレースには展示タイムが自動で入らない**ので、独自展示入りのボタンも出ない。見るときは「6艇の詳細・展示入力を編集」→「API展示を参考入力」。利用者は今のままでよいとの判断。
  - **オッズ収集の `window2`・`window3` は `if: always()` なので、普通の cancel では止まらない。** 止めるには `gh api -X POST repos/{owner}/{repo}/actions/runs/{run_id}/force-cancel`。次の回は待機中のものがすぐ始まる（1/1は25秒）。強制停止した回のログは残らなかった。
  - 1/1の常滑12Rは、締切が15:40から16:12に延びたあと取り直せず、延びる前のオッズだけが残った。同じ日のほかの延長25件あまりは取り直せている。利用者によると、このレースは開催された（＝取り逃し。次の記録を参照）。

### 2027-01-01 15:10 JST | Claude Code | コミット `HEAD`（ベース `535a624`） | 場の独自展示（一周・まわり足・直線）を入れた予想を、標準の予想とは別の切り替えとして用意
- **担当範囲**: 利用者の依頼「独自展示データ予想に取り入れたパターンも用意して」。標準の予想、予想実績の記録、一覧、v6・v7、`refine_params.json`、ワークフロー、外部サイトを読む回数は無変更。
- **主な変更ファイル**:
  - `boatrace/site-exhibition.mjs`・`boatrace/data/site_exhibition.json`（新規）: 完成した展示後の予想に、1着・2着・3着の段ごとに3つの数字の重み（計9個）を足す。切り替えを押したときだけ読む。
  - `scripts/fit_boat_site.py`（新規、手動）: 重みの計算と、画面と同じ計算の見本。
  - `scripts/boat_site_exhibition.py`（`attach`）・`scripts/boat_live_odds.py`: 6艇すべての数字がそろったレースだけ、`odds.json` の行に `site` として載せる。画面の通信回数は増えない。
  - `boatrace/app.js`・`boatrace/index.html`: 「標準の予想　独自展示入りに切替」のボタン。数字があり、展示タイムが6艇そろい、長期データの予想が使えるときだけ出る。選手欄にも数字を出す。
- **効果（12/2〜12/26の1,508レース、25日。1日ずつ除いて決めた重みで採点）**: 3連単の対数損失 3.5475 → 3.5381（差 −0.0095、95%の幅 −0.0162〜−0.0029）。前の日までのデータだけで決めた重みでも −0.0108（−0.0172〜−0.0044、1,094レース）。上位15点の的中率は 69.56% のまま（−0.63〜+0.65ポイント）、1着の的中率は −0.13ポイント（−0.73〜+0.38）。的中率が上がるとは言えない。
- **検証結果**: `scripts` 103件、`scripts/shadow` 47件、Node 72件＋配信6件、PythonとJavaScriptの差 1e-9 未満、`check_boat_browser.py`（390px・320px）、`check_refresh_browser.py`（1件追加）、`check_mobile_memory.py` 5ケース、配信サイズに合格。初回の通信量は 622.6 KiB（`#compare`）。1/1の実際の `odds.json` は gzip 30.1 → 30.5 KiB。1/1唐津8Rの実際のオッズと数字で表示を確認した（展示タイムは手元から読めないため仮の値）。
- **次担当への引き継ぎ・注意点**:
  - 重みは夜の処理で集めた数字（レース後の記録）で決めた。締切前に読んだ数字は、12/31の92レースで並び・単位・ばらつきが同じだった。
  - 安定板などで周回を短くしたレースには数字が出ないことが多い。そのときボタンは出ない。
  - EV（期待値）の補正は標準の予想で決めた係数のまま。
  - オッズ収集は、公開後に始まる次の枠から `site` を載せる。

### 2026-12-31 22:56 JST | Claude Code | コミット `HEAD`（ベース `995ada4`） | 場ごとの展示の数字を、締切7分前に毎日読んで記録する（3月31日まで）
- **担当範囲**: 12/31の1日の試しの結果を受けて、利用者が「毎日読み、締切前の記録もためる」を選んだ。モデル、係数、予想、画面、ワークフローは無変更。
- **主な変更ファイル**: `scripts/boat_site_exhibition.py`、`scripts/test_boat_live_odds.py`
- **試しの結果（12/31）**: 数字の出る8場の94レースのうち、7分前に88、5分前の読み直しで3レースの正しい数字が取れた。大村6Rのページには5Rと同じ数字が出ていた。大村9R・10Rは数字がなく、11R・12Rは1日110回の上限で読んでいない。オッズは216レースすべてを締切209〜250秒前に取得した。
- **変更内容**:
  - 1日だけの条件を外し、最終日を 2027-03-31 にした。過ぎると何もしない。
  - 数字の出る10場（`KNOWN`）だけを読む。12/31は、出ない6場の下見に12回使っていた。過去179日では、この10場の合計は1日平均66レース、最多96レース。上限110回は変えていない。
  - 同じ場の別のレースと同じ数字は、前のレースの残りとみなして取らない（`same_as` に相手のレースを残す）。5分前にもう一度だけ読む。
- **記録の読み方**: その日の分は `boat-odds` の `exhibition_trial.json`。過去の日は、同じブランチの履歴でその日の最後のコミットから読む（オッズと同じ）。
- **検証結果**: `scripts` 101件、`test_pace.py` 16件、`test_boat_live_odds.mjs` 14件、配信サイズに合格。12/31の実際の記録に当てると、大村6Rだけが「前のレースと同じ」と判定された。
- **次担当への引き継ぎ・注意点**:
  - 大村は夜の処理（`fetch_original_exh.py`）でほとんど取れていない（12/2〜12/26で14レース）。大村では締切前の記録が主なデータになる。
  - 効果の判定は3月末ごろ（約3,700レース）。それまで予想には使わない。

### 2026-12-31 14:58 JST | Antigravity (Gemini) | コミット `HEAD`（ベース `9eea17e`） | `AGENTS.md` へ再発防止ルール3点追記＋待機ブランチ `feat/boat-long-live-v3` をリモート退避
- **担当範囲**: 利用者の承認（A案）に基づき、①次期展示後補正（案A'・v3土台再学習 `long_live.json` ID `83defc0591839b5e`＋`BLOCKS[4]` 修正・全回帰検証済み）の待機ブランチ `feat/boat-long-live-v3`（`9c9903f`）をリモートへ退避プッシュ、②今回の検討・学習で判明した再発防止ルール3点（年別 `.npz` 推論時の `saved["inputs"]` 列順明示整列＋パリティ確認、LightGBM 学習の順次実行、`fit_boat_refine.py` の `OPENBLAS_NUM_THREADS=2` 明示指定＋残留プロセス確認）を `main` の `AGENTS.md` へ先行反映。本番アプリ・モデル・係数・v7 固定ファイル・`PINS`・ルート `index.html`・`eva/`・過去実績は一切無変更。
- **主な変更ファイル**: `AGENTS.md`, `docs/WORKLOG.md`
- **検証結果**: `git diff --name-only origin/main` でドキュメント2ファイルのみ変更を確認、`git diff --check`・`python3 scripts/check_web_size.py` 合格。`feat/boat-long-live-v3` の退避プッシュおよび本ドキュメント更新はいずれも `daily-pipeline.yml` の `push` トリガ対象外。
- **次担当への引き継ぎ・注意点**: `origin/feat/boat-long-live-v3` は **2027年2月下旬**（v7 前向き検証および v3 5,200R 最終確認の完了後）まで `main` へマージしないこと。公開直前に最新 `origin/main` へリベースし、最新履歴で `refine_params.json` を再生成・全回帰検証してから反映する。

### 2026-12-30 20:50 JST | Claude Code | コミット `HEAD`（ベース `f12da6e`） | BOATRATE の長期データの予想にネットを加え、展示タイムの小さな補正を足した（v3）
- **担当範囲**: 利用者の承認（設計報告の決定1）を受けた公開。①長期データの予想を、今の木と、6艇を一度に見比べるネットの平均にした。②展示後だけ、混ぜたあとに小さな木（20本×3段）を足した。③初回の通信量を先に減らすため、配信用のJSからコメントだけの行を除いた。v6のモデル、調子補正の `pre`/`live` 係数、長期モデルの木、v7固定ファイル、`PINS`、EVの係数、ルート `index.html`、`eva/`、過去の予想実績は無変更。
- **主な変更ファイル**:
  - `scripts/boat_long.py`（`Network`）・`scripts/boat_long_model.json.gz`（ID `e9e63e9a7abed6a1`、3.09 MB）: 夜の計算は `numpy` だけ。予約・ジョブ・依存は増やしていない。
  - `boatrace/refine.mjs`・`scripts/boat_refine.py`（`exhibit`）・`boatrace/data/refine_params.json`（`long.exhibit` と重み）
  - `scripts/fit_boat_net.py`・`scripts/fit_boat_exhibit.py`（新規、手動）・`scripts/fit_boat_refine.py`（`--exhibit` が必須）
  - `scripts/stage_venues.py`: コメント行の除去。`scripts/shadow/test_board.py`: モデルを替えた直後（識別子が違う間）は「＋長期」なしが正しい、という決まりを試験に入れた。
- **検証結果**:
  - 直前まで公開していたv2との比較（11/7〜12/26・7,333R、学習・重みは11/6まで）: 3連単LogLoss 出走表 −0.0085（−0.0114〜−0.0056）、展示後 −0.0095（−0.0116〜−0.0074）。TOP15は展示後 +0.25pt（−0.05〜+0.54）。この期間は設計の検討でも見ている。
  - Node 81件、Python（`scripts` 93件・`scripts/jra` 87件・`scripts/shadow` 47件）、パリティ（v6 300件・v7 301件、最大差 4.44e-15）、配信サイズ、`check_boat_browser.py`（390px・320px）、`check_refresh_browser.py`、`check_mobile_memory.py`（5ケース。venues・boatrace は公開中の版と同じ値）に合格。画面試験は、公開直後と次の夜の処理後の両方の状態で流した。
  - 初回の通信量（16場）: 通常起動 542.2→540.3 KiB、`#compare` 636.4→634.4 KiB（上限722 KiB）。
- **次担当への引き継ぎ・注意点**:
  - 公開から次の夜の処理まで、詳細画面は「v6＋調子補正」になり、一覧は公開前に作った「＋長期」入りの値のまま。夜の処理のあとに `long_forecast.json` の `model` と `program_scores.json` の `long_model` が `e9e63e9a7abed6a1` でそろったかを確認する。
  - 戻すときは、このコミットを `git revert` する（モデルと `refine_params.json` が一緒に戻る）。戻した日の残りも「＋長期」が外れる。
  - 小さな補正の手本の2本目の台本はこのリポジトリにない（`docs/boatrate-phases.md` の「作り直すとき」）。
  - 最後の確認（2027-01-21以降の5,200レースで1回だけ）の合格条件は、12/30に利用者が承認した。`docs/boatrate-final-check.md` に固定してある。結果を見てから変えない。
  - 場ごとの展示の数字（一周・まわり足・直線）は、予想に使う方針を利用者が決めた（12/30）。締切前に出ているかは未確認で、これを先に確かめる。
  - その確認として、12/31の1日だけ、オッズ収集の中で締切7分前に場のページを読む（`scripts/boat_site_exhibition.py`）。数字が無ければ5分前にもう一度だけ読む。3レース続けて無い場はやめ、これまで一度も取れていない場は最初の1レースだけ見る。その日の上限は110回。
  - 記録は `boat-odds` ブランチの `exhibition_trial.json`。画面にも予想にも使わない。12/31を過ぎると何もしない。続けるか外すかは、結果を見て利用者が決める。

### 2026-12-30 06:42 JST | Antigravity (Gemini) | コミット `HEAD`（ベース `d1ffe54`） | `AGENTS.md` へ `boat_long` パリティ・LightGBM `save_binary()` 注意点を追記＋v2 本番切替確認
- **担当範囲**: 利用者の承認を受け、`boat_long` v2 実装時に判明した2件の再発防止ルール（`site_races()`/`archive_races()` 37列 `fan` 整合と実データパリティ確認、LightGBM `Dataset.save_binary()` 再開時の `init_score` 別保存＋`set_init_score()` 必須化）を `AGENTS.md` へ追記。あわせて初回自動バッチ（`d1ffe54`）で `long_forecast.json`・`program_scores.json` が v2 モデルID `f6d01a7520903537` へ正常切替したことを確認。
- **主な変更ファイル**: `AGENTS.md`, `docs/WORKLOG.md`
- **検証結果**: `d1ffe54` の `long_forecast.json`（2026-12-30・16場192R・`as_of: 2026-12-29`）と `program_scores.json`・`refine_params.json` の全3ファイルで `model = f6d01a7520903537` 一致を確認、`git diff --check`・`check_web_size.py` 合格（ドキュメントのみ変更）。
- **次担当への引き継ぎ・注意点**: `boat_long` v2 は実運用稼働中。今後は `race-records` の前向き30日実績と v7 前向き検証（〜2027-01-20）の完了を監視する。

### 2026-12-30 03:30 JST | Antigravity (Gemini) | コミット `b42c46a`（ベース `85634f8`） | BOATRATE 長期モデルを v2 へ強化し的中率・確率精度をさらに改善
- **担当範囲**: 非公開アーカイブ `imakurudev-eng/boatrace-archive`（2005〜2026-12-28・118.7万R）での的中率向上分析から実証された事前予測改善（場×コース期待値残差分離・ボート交換世代リセット・既存 `fan` テーブルからの3着数/4期減衰/地元水面・コース別/場別決まり手傾向・戦術隣接比較・日次因果相手補正Plackett-Luce Elo・事前4クラス決まり手モデル・4年半減期の近時重み・2モデルGBDTアンサンブル・進入コース周辺化）を `boat_long` v2 として本番統合し、あわせて `refine_params.json` の混合重みと検証値を再学習した。v6モデル・調子補正の `pre`/`live` 係数・v7固定ファイル・`PINS`・EV係数・ブラウザJS・ルート `index.html`・`eva/`・過去予想実績は無変更。`boatrace-archive` の元データ・SQLiteは一切公開リポジトリに含めない。
- **主な変更ファイル**:
  - `scripts/boat_long.py`・`scripts/fit_boat_long.py`: v2 入力計算（204項目、`site_races()` と `archive_races()` で完全一致）・事前4クラス決まり手モデル・各段2モデル（通常GBDT＋Extra-Trees）アンサンブル・進入周辺化（確率3%以上）・`--ckpt`/`--prep-bins`/`--max-sec` による再開学習対応。
  - `scripts/boat_long_model.json.gz`: 2016-01-01〜2026-12-28 の 587,633R で学習した本番 v2 モデル（ID `f6d01a7520903537`、gzip 2.44 MB）。
  - `boatrace/data/refine_params.json`: `long.model` を `f6d01a7520903537` へ更新し、外挿予測（2025-12-01〜2026-12-26・57,676R）で再学習した混合重み（PRE `[0.2001, 0.8256, 0.2114, 0.8022, 0.253, 0.7718]`・LIVE `[0.4627, 0.5631, 0.4777, 0.5502, 0.4387, 0.5987]`）と 7,333R 検証結果を反映。
  - `scripts/test_boat_long.py`: v2 の無漏洩テスト（`lanes`・`chance` 含む204項目ビット一致）および `version: 2` / `kim_trees` / 2モデル構造検証へ更新。
  - `boatrace/index.html`・`docs/boatrate-phases.md`・`docs/WORKLOG.md`: 「合計確率と過去の的中率を比べる」較正表と運用ドキュメントを更新。
- **検証結果**:
  - 独立6か月最終検証（`2026-07-01〜2026-12-28`・27,258R・181日・1回のみ評価）: `boat_long` 単体で v1比 3連単LogLoss `3.69439 → 3.68575`（`−0.00864`、95%CI `[−0.01049, −0.00670]`）、1着的中率 `58.40% → 58.63%`（`+0.23pt` `[+0.04, +0.43]`）、2連単1点 `24.88% → 25.12%`、3連単TOP5 `36.84% → 37.27%`、TOP15 `64.94% → 65.28%`（`+0.34pt` `[+0.09, +0.60]`）、1着ECE `0.18% → 0.16%`。
  - BOATRATE 混成外挿検証（`2026-11-07〜2026-12-26`・7,333R、11/6までで学習・重み決定）: 出走表 3連単LogLoss `3.6824 → 3.6581`（v1混成 `3.6610` 比 `−0.0029`、v6単独 `3.7259` 比 `−0.0678`）、TOP15 `66.14%`（合計確率70%以上 `78.6% → 79.2%` [2,408/3,042R, 95%CI `77.7〜80.7%`]）、TOP5 `38.43% → 38.66%`。展示後 3連単LogLoss `3.6642 → 3.6479`（v1混成 `3.6499` 比 `−0.0020`、v6単独 `3.7018` 比 `−0.0539`）。
  - 実データ `site_races()` vs `archive_races()` 特徴量パリティ（2026-12-20・168R）: 地元フラグ・4期減衰期別・今節成績・ボート世代等すべて NaN不一致0件・相関 `0.996〜1.000`。当日実行時間: 18場216R で 44.4秒。
  - 回帰確認一式: JS/MJS構文、`check_web_size.py`（リポジトリ＆ステージ）、Node 81件、Python（`scripts` 90件・`scripts/jra` 87件・`scripts/shadow` 47件）、numpy無し軽量テスト 31件、実データパリティ（v6 300件・全件補正＋200件長期混成 / v7 301件、最大差 `4.44e-15`）、`check_boat_browser.py`（390px・320px、初回通信量 `542.3 KiB` / `#compare` `632.8 KiB` gzip ≤ 722 KiB）、`check_refresh_browser.py`（33件）、`check_mobile_memory.py`（5ケース）、実当日番組表での `＋長期` v2 混成（192/192R一致）にすべて合格。
- **次担当への引き継ぎ・注意点**:
  - 次回の夜間処理（`daily-pipeline.yml` → `today_card.py` → `boat_long.py`）が新モデルID `f6d01a7520903537` で `long_forecast.json` と `program_scores.json` を同時更新し、自動で「＋長期（v2）」へ切り替わる（それまでは識別子不一致のため安全に「v6＋調子補正」で稼働）。初回夜間処理後に `long_forecast.json` の `model` と `program_scores.json` の `long_model` が `f6d01a7520903537` で一致していることを確認する。
  - 展示タイムを追加した展示後モデル（`proposed_exh_v2`）は最終検証でさらに `−0.00896` LogLoss・`+0.37pt` TOP15 の上積みを確認したが、ブラウザへのモデル配信なしに展示後再推論を行うには別途軽量設計が必要なため、今回は静的配信・初回転送量増減0を維持する事前層（`boat_long` v2）のみ本番反映とした。

### 2026-12-29 15:03 JST | Claude Code | コミット `fcf2378`（ベース `0f10c0a`） | BOATRATE の予想に「長期データの予想」を混ぜて精度を上げた（`main` へ反映済み）
- **担当範囲**: 利用者の依頼「予想クオリティを0.1%でも上げる」への2回目の対応。公式サイトの成績のうち2016年以降の約59万レースで学んだ別の予想を、「v6＋調子補正」に混ぜる。v6のモデル、調子補正の係数、v7固定ファイル、`scripts/shadow/capture.py` の `PINS`、EVの係数、ルート `index.html`・`eva/`・過去の予想実績は無変更。仕組み・結果・作り直し方は `docs/boatrate-phases.md` の「長期データの予想」。
- **主な変更ファイル**:
  - `scripts/boat_long.py`・`scripts/boat_long_model.json.gz`（新規）: 当日の出走表と、サイトが持つ24か月の履歴だけで120通りの確率を出す。夜の処理の最後（`scripts/today_card.py`）で `boatrace/data/long_forecast.json` に書く。予約・ジョブは増やしていない。
  - `scripts/fit_boat_long.py`（新規、手動）: 公式データの全期間のデータベースから学習する。`scripts/fit_boat_refine.py` は、混ぜる重みも一緒に決めるようになった（`--long`・`--long-model` が必須）。
  - `boatrace/refine.mjs`・`scripts/boat_refine.py` の `mix`: 混ぜる計算。JavaScriptとPythonの両方にある。`boatrace/data/refine_params.json` は `version: 2` になり、`long`（重みとモデルの識別子）が入った。`pre`・`live` の値は公開中と同じ。
  - `boatrace/app.js`・`boatrace/program-board.mjs`・`boatrace/index.html`: 「＋長期」の表示、一覧の注記、検証タブの表、「合計確率と過去の的中率を比べる」の表の更新。
  - `scripts/stage_venues.py`: 開催場ごとのファイルに `long` を入れる。`scripts/race_records.py`・`boatrace/forecast-records.mjs`: 予想実績の記録に `long`（モデルの識別子）を残す。
  - `scripts/push_data.sh`・`.github/workflows/daily-pipeline.yml`: 途中のpushに未完成の予想を含めない指定と、push時の対象ファイルを足した。
- **検証結果**:
  - 学習も重みも11/6までで決め、設計を固めてから11/7〜12/26の7,333Rで1回だけ「v6＋調子補正」と比べた。出走表は3連単LogLoss 3.6820→3.6610（差の95%区間 −0.025〜−0.017）、TOP15 65.8→66.1%（−0.2〜+0.7pt）。展示後は3.6642→3.6499（−0.018〜−0.010）、TOP15 65.8→66.2%（+0.0〜+0.8pt）。確率のずれも小さくなった。
  - 12/22〜28の1,101R（その朝の番組表、展示後）では、LogLoss 3.5771→3.5608（レース単位で −0.027〜−0.006）、TOP15 67.1→66.7%。EVの係数は決め直しても良くならず、変えていない（`docs/boat-odds-ev.md`）。
  - v6のパリティ300通り（すべて補正つき、3分の2は長期データつき）とv7の301通りは、最大差 4.44e-15。
  - Node 81件、Python（`scripts` 90件・`scripts/jra` 87件・`scripts/shadow` 47件）、配信サイズ、`check_boat_browser.py`（390px・320px）、`check_refresh_browser.py`、`check_mobile_memory.py` 5ケースに合格。軽量ワークフローから呼ぶ試験は、numpyを読めなくした状態でも合格。
  - 組み上げたサイトで、一覧と詳細画面の確率が6場90通りで一致することを、「＋長期」が出る状態と、公開した当日の状態の両方で確かめた。
  - 初回の読み込みは18場開催の12/29で676.5 KiB（公開中は671.9 KiB、上限722 KiB）。過去2年で最も多い20場では約720 KiBの見込みで、余裕はほとんどない。次に初回の読み込みを増やす変更をするときは、先に減らすこと。
  - 夜の処理は1日約20〜30秒延びる見込み（18場の12/29で、計算が約17〜22秒）。
- **次担当への引き継ぎ・注意点**:
  - 公開した日の一覧と画面は、その日の終わりまで「v6＋調子補正」のまま。`long_forecast.json` は、わざと過去の日付（12/28の番組表）で置いてある。次の夜の処理が翌日分を作り、そこから「＋長期」になる。最初の夜のあとに、`long_forecast.json` の `date`・`as_of` と `program_scores.json` の `long_model` がそろったかを確認する。
  - 長期データの予想を作れなかった日（夜の処理で番組表が出ていない、計算の失敗など）は、自動で「v6＋調子補正」になる。失敗したときは Actions に警告が出る。
  - 学習に使った公式データの全期間のデータベースは、公式サイトの規約があるため公開リポジトリには置かない。置き場所（非公開の `boatrace-archive`）は利用者の作成待ち。
  - `BLOCKS` や `WEIGH`（`fit_boat_refine.py`）の日付は、作り直すときに手元の履歴の範囲へ合わせる。
  - 1か月ほどたったら、予想実績で効き目を確かめる。v7へ替えるか決めるときは、この予想とも比べる。

### 2026-12-29 11:45 JST | Claude Code | コミット `f5a75fb`（ベース `24ca67e`） | 場がまるごと中止の日に、公式Kの全場の結果を捨てていた不具合を直した（`main` へは未反映）
- **担当範囲**: 公式K（競走成績）の読み取り。場がまるごと中止になると、その場の「データは、この場の全レース終了後に登録されます。」という断り書きがずっと残る。`parse()` はこの断り書きを見つけると、その日の全場の結果を「まだ途中」として捨てていた。断り書きのある公式Kも、翌日6時（日本時間）以降は使うようにした。それより前は今までどおり「まだ途中」とする。モデル、v7固定ファイル、過去の予想実績は無変更。
- **影響していた範囲**: 24か月の履歴で6日（2026-05-16〜18 尼崎、07-30〜31・08-01 津）の、ほかの場の852R（約0.8%）が抜けている。同じことが起きた日は、予想実績もその日の全レースが「結果待ち」のままになるところだった。
- **主な変更ファイル**: `scripts/fetch_results_and_programs.py`（`parse()` に `closed`、`load()` で判定）、`scripts/test_update_availability.py`（試験を1件追加）、`docs/race-records.md`（説明）
- **検証結果**:
  - 6日分の実ファイルで、その夜は「まだ途中」、翌日6時以降は 144・120・120・132・180・156R を読めることを確かめた。中止の場のレースは、予想実績で今までどおり「中止」になる（`boat_cancelled` の既存の作り）。
  - 公式の 2017年10月〜2026年12月の3,375日で、断り書きは100場日。公式Kが場を黙って省いた例は0件。公式Kは当日の20:52〜23:20ごろに書き終わっている。
  - Python（`scripts` 83件・`scripts/shadow` 47件・`scripts/jra` 87件）に合格。JavaScriptは変えていないので、Nodeと画面の試験は流していない。
- **次担当への引き継ぎ・注意点**:
  - 抜けている過去の6日分は、取り直しの範囲（直近30日）の外なので自動では埋まらない。埋めると `racer_features.json` と予想の値がわずかに動くため、v7の前向き検証（〜2027-01-20）が終わってから取り直す。
  - 本体の履歴と今の公式ファイルを比べたところ、2026-06-10 以前の486日・1,330Rで、フライングした艇の行が抜けている（古い読み取り処理の名残）。フライング・返還のあったレースはもともと学習から外しているので、影響は小さい。これも同じ取り直しで直る。

### 2026-12-29 08:20 JST | Claude Code | コミット `702e5b0`（ベース `9e599d4`） | BOATRATE の予想に「調子補正」を重ねて精度を上げた（2026-12-29 08:30 JST に `main` へ反映）
- **担当範囲**: 利用者の依頼「予想クオリティを0.1%でも上げる」への対応。v6の120通りの予想に、前日までの選手・モーター・ボートの調子と出走表の値で補正する層を足した。v6のモデル、v7固定ファイル、`scripts/shadow/capture.py` の `PINS`、ルート `index.html`・`eva/`・過去の予想実績は無変更。仕組み・結果・係数の作り直し方は `docs/boatrate-phases.md` の「調子補正」。
- **主な変更ファイル**:
  - `boatrace/refine.mjs`・`scripts/boat_refine.py`（新規）: 補正の計算。JavaScriptとPythonの両方にある。
  - `scripts/boat_form.py`（新規、標準ライブラリのみ）: 夜の処理で `boatrace/data/form_state.json` を作る。`scripts/fit_boat_refine.py`（新規、手動）: 係数 `boatrace/data/refine_params.json` を作る。
  - `scripts/forecast_boat.mjs`（新規）・`scripts/shadow/export_board.py`: 朝の一覧も補正後の確率にする。補正前の計算が固定の `predict.mjs` と一致しなければ、補正を使わない。
  - `boatrace/app.js`・`boatrace/program-board.mjs`・`boatrace/index.html`: 画面への反映、一覧の注記と食い違いの注意、検証タブの「調子補正の効果」、「合計確率と過去の的中率を比べる」の表の更新。
  - `boatrace/live-race.mjs`: 公開APIを読めないとき、番組表に保存済みのF/L・平均ST・3連対率・体重・レース格を使う。以前は、この場合だけ詳細画面と一覧の確率が違っていた。
  - `scripts/stage_venues.py`: 当日の調子は開催場ごとのファイルに入れる。v6の画面が使わないv7用の値（`ratings`・`motors`・`motor_last_days`）を、当日用の `racer_features_active.json` から外した（全選手版はそのまま）。
  - `scripts/race_records.py`・`boatrace/forecast-records.mjs`: 補正後の予想の記録に `refine`（係数のSHA-256）を残す。
  - `.github/workflows/daily-pipeline.yml`: 夜の処理に `boat_form.py` を1行（約10秒）と、push時の対象ファイルを足した。予約とジョブは増やしていない。
  - `scripts/fit_boat_odds_ev.py`: 公開前の予想で試す `--overlay` を足した。EVの係数（`live-odds.mjs`）は確かめて変えなかった（`docs/boat-odds-ev.md`）。
- **検証結果**:
  - 係数を11/6までで決め、11/7〜12/26の7,333Rで公開中のv6と比較。出走表は3連単LogLoss 3.7259→3.6824（差の95%区間 −0.049〜−0.037）、TOP15 64.6→65.7%（+0.7〜+1.6pt）。展示後は3.7018→3.6642、TOP15 65.0→65.8%（+0.1〜+1.4pt）。
  - 使っていない12/27〜28の361R（その朝の番組表とモデル、展示後）でも、LogLoss 3.7216→3.6697（−0.084〜−0.022）、TOP15 61.8→62.9%。
  - v6のパリティ300通り（すべて補正つきも照合）とv7の301通りは、最大差 4.44e-15。
  - Node 81件、Python（`scripts` 82件・`scripts/jra` 87件・`scripts/shadow` 47件）、配信サイズ、`check_boat_browser.py`（390px・320px）、`check_refresh_browser.py` 33件、`check_mobile_memory.py` 5ケースに合格。numpyなしのPythonで、軽量ワークフローから呼ぶ試験も合格。
  - 初回の読み込みは18場開催の12/29で671.9 KiB（上限722 KiB）。過去2年で最も多い20場でも約715 KiBの見込み。
  - 翌朝の状態を手元で作り、一覧と詳細画面の確率が18場・270通りで一致することを、外部通信を止めた状態でも確かめた。
- **次担当への引き継ぎ・注意点**:
  - `form_state.json` の `as_of` が `racer_features.json` と違うと、補正は自動で外れてv6だけになる。公開時は両方とも 2026-12-27。ずれたときは、同じ日までの履歴で `scripts/boat_form.py` を流し直す（次の夜の処理でもそろう）。
  - 公開した日の一覧は補正なしのまま（朝に作成済みのため）で、詳細画面だけが補正後になる。一覧に注意文が出る。次の夜の処理からは一覧もそろう。
  - 1着の確率のずれ（ECE）は 0.45→0.52% に少し増えた。1か月ほどたったら、予想実績と `fit_boat_refine.py --check` で効き目を確かめる。
  - v7の前向き検証は補正なしのv6との比較のまま。v7へ替えるか決めるときは「v6＋調子補正」とも比べる。
  - 照合試験の乱数ケースで、公開中のv6だけがPythonとJavaScriptで7e-5ずれることがある。公開中のモデルの木に `feature_scale` がなく、勝率がレース平均とちょうど同じときに最後の1ビットで枝が変わるため。公開物はすべてJavaScriptで計算しているので影響はない。以後のモデルには入る。試験側は `feature_scale` を補っている。

### 2026-12-29 07:32 JST | Claude Code | コミット `f89124a`・`8d6f075` | TURFRATE に「割安な複勝（参考）」・3連単の的中確率順・締切4分前の単勝/複勝の保存（2026-12-29 07:49 JST に `main` へ反映）
- **担当範囲**: 利用者の承認を得て、過去の確定オッズで調べた結果を画面とデータ収集に反映した。画面の見本を見せ、公開の承認を得てから `main` に入れた。v3のモデル・「オッズ込み」の計算・v7固定ファイル・ルート `index.html`・`eva/`・過去の予想実績は無変更。
- **主な変更ファイル**:
  - `scripts/jra/live_odds.py`: 3連単・ワイドのあとに、同じレースの単勝・複勝ページを1つ読み、`odds.json` の各レースに `win_place` を足す。失敗しても警告だけで、3連単とワイドの保存は続く。JRAへの要求は1レースにつき1回増える（前の要求から1秒あける）。
  - `jra/place-bets.mjs`（新規）・`scripts/jra/place_bets.py`（新規、標準ライブラリのみ）: 「割安な複勝」の計算。定数は両方で同じにしておく。
  - `jra/app.js`・`jra/index.html`・`jra/style.css`: 一覧 `#place-board` を「全場の予想を比較」の下に足した。3連単の一覧と資金配分に「的中確率順／期待値順」の切り替えを付け、初めは的中確率順にした。過去の回収率も出す。ワイドの回収率の表示は、画面と同じ選び方で測り直した値に替えた。
  - `jra/live-odds.mjs`: `rankTopEvTrifectas` と `buildExactFormations` に `order: "prob"` を足した。指定しなければ今までと同じ期待値順。
  - `.github/workflows/jra-pipeline.yml`: 夜の処理に、`jra/data/place_record.json` へ「割安な複勝」の成績を1日1行足す手順を1つ加えた。予約・ジョブは増やしていない。`.github/workflows/daily-pipeline.yml` は試験の一覧に1ファイル足しただけ。
  - `docs/turfrate-market.md`: 「買い方ごとの回収率」の節（効かなかった案と、次に確かめる候補を含む）。
  - `?v=` は `jra/app.js`・`jra/style.css`・`jra/live-odds.mjs`・`jra/place-bets.mjs` が `20261229-1`。
- **検証結果**:
  - 構文、配信サイズ、Node 81件、Python（`scripts` 74件・`scripts/jra` 87件・`scripts/shadow` 46件）に合格。numpyなしのPythonで、軽量ワークフローから呼ぶ試験も合格。
  - 「割安な複勝」は過去7,869レースでPythonとJavaScriptの一覧が一致し、差は最大 3.6e-15。v3のパリティは最大 4.99e-13。
  - `check_refresh_browser.py` 33件（一覧の1日の流れと、並び順の切り替えの2件を追加）、`check_mobile_memory.py` の競馬2ケース、`check_boat_browser.py` 390pxに合格。320px・390px・1280pxで横はみ出しなし。
  - 夜の手順は、手元の模擬リポジトリで `push_data.sh` まで通した。途中に別のデータ更新が入った場合と、14日以内にオッズの記録がない場合も確かめた。
- **次担当への引き継ぎ・注意点**:
  - 締切前の単勝・複勝ページは、まだ本番で読んでいない。次の開催で最初のレースのあと、`odds.json` に `win_place` が入ったかを確認する。Actionsの記録では `win/place 09:28` のように時刻が出れば成功、`none` なら読めていない。
  - 「割安な複勝」の条件と定数は、確かめる期間を見る前に決めた値。実績がたまる前に動かさない。
  - 3連単の「EV≥1.0のみ」＋的中確率順は、過去では回収率が高めだったが、結果を見たあとで見つけた組み合わせ。別のレースで確かめるまで初期設定にしない。

### 2026-12-28 17:36 JST | Claude Code | コミット `fedb841`（ベース `c171dc8`） | 直近の修正の見直し（中止レースの扱い・一覧のタグ・トリガミ表示・ワイドの合成オッズ・JRA拒否後の待機）
- **担当範囲**: 利用者の依頼で、12/27〜28 の変更（`ca900b8`・`e35868f`・`31bf378`・`4d09ca4`・`c171dc8`）を見直し、見つかった不具合を修正した。モデル・予測計算・v7固定ファイル・ルート `index.html`・`eva/`・記録済みの予想は無変更。
- **主な変更ファイル**:
  - `scripts/race_records.py`・`boatrace/forecast-records.mjs`・`boatrace/forecast-records.html`・`docs/race-records.md`: 公式Kは中止レースを載せないため、12/25（丸亀9〜12R・大村5〜12R）と 12/26（三国の全12R）が「結果待ち」のまま残り、2開催日分が確定日の回収率から外れ、公式Kも毎回取り直していた。新しい状態 `cancelled`（中止）を足した。
  - `boatrace/program-board.mjs`: 一覧のタグは、番組表のグレード番号とレース名だけで決める。準優勝戦が「優勝」、一般戦の「BTS横浜開設19周年記念」が「G1」、シリーズ名に「特選」が入る開催の全レースが「特選」になっていた。グレード番号だけが分かるPG1の開催は、タグが付いていなかった。
  - `boatrace/live-odds.mjs`・`boatrace/app.js`: 合成オッズ1.0倍未満を一律に「全点トリガミ」としていた。配分した全点が投資額を下回るときだけにした。払戻が投資額と同じ買い目があるときは「全点プラス回収」としない。結果との照合の見出しも、繰下げ前のオッズなら「仮オッズ」と書く。
  - `jra/live-odds.mjs`: ワイドは1レースで複数点が当たり得るため、合成オッズを出さない。
  - `scripts/jra/live_odds.py`: JRAに拒否されたあと、残りレースがあれば10分待ってから次の枠へ渡す。待たないと、3枠と `handover` が開催日のあいだ短い間隔で繰り返し、拒否された直後の問い合わせが続く。
  - `?v=` は `boatrace/app.js`・`jra/app.js`・`boatrace/forecast-records.mjs` が `20261228-2`、`boatrace/program-board.mjs`・`boatrace/live-odds.mjs`・`jra/live-odds.mjs` が `20261228-1`。
- **検証結果**: 構文、配信サイズ、Node 76件、Python（`scripts` 74件・`scripts/jra` 82件・`scripts/shadow` 46件）、numpyなしのPython 3.12での軽量ワークフロー対象試験、v6/v7実データのパリティ（最大差 4.4e-15）、`check_boat_browser.py`（390px・320px）、`check_refresh_browser.py`、`check_mobile_memory.py` の全5ケースに合格。公開済みの記録の写しで照合をやり直し、変わったのは中止24Rの状態だけ（予想・的中・払戻は一致）。確定日分は 6開催日895R・73.64% → 8開催日1,192R・75.92%。同じ照合の2回目は公式Kを読まない。
- **次担当への引き継ぎ・注意点**:
  - モデルに渡す格の判定（`boatrace/live-race.mjs` の `resolveRaceGrade`）は、番組表で一般戦と分かっていても「BTS○○開設N周年記念」をG1とみなす。学習側（`scripts/train_models.py` の `meet_grade`）も同じ規則なので、片方だけ直すと学習と予測がずれる。次の再学習の候補とし、v7の検証期間（〜2027-01-20）中は変えない。
  - JRAの開催中止・レース中止は、まだ例がなく扱いを決めていない。起きると「結果待ち」のまま残る。

### 2026-12-28 17:21 JST | Gemini | ベース `4d09ca4` | CSS Grid 横スクロール・`#race-table-wrap`・`actions/checkout@v5` の注意事項を `AGENTS.md` に追記
- **担当範囲**: 利用者の承認により、今回の実装・検証で判明した3点（CSS Grid 配下の横スクロール表での `min-width: 0; max-width: 100%` 必須、`#race-table-wrap` の `content-visibility: auto` における `textContent` 参照、マルチチェックアウト構成での `actions/checkout@v5` 維持）を `AGENTS.md` へ追記。コード・モデル・配信データは無変更。
- **主な変更ファイル**: `AGENTS.md`、`docs/WORKLOG.md`
- **検証結果**: `AGENTS.md` サイズ確認（< 24,000 B 上限）、`python3 scripts/check_web_size.py` 合格、`git diff` で対象外ファイルへの差分ゼロを確認。
- **次担当への引き継ぎ・注意点**: なし。

### 2026-12-28 17:16 JST | Gemini | ベース `c0cb635` | A/B/C一括導入（BOATRATE 6艇直前ミニ情報＆設定保存＆CIガード / 予想実績の日別推移＆会場サマリー / JRA `today_runs.json` 分離・昇格締切フォールバック・Actions Node 24移行）
- **担当範囲**: 利用者の指示（「全部実装したら処理の重さなど問題ないか検討し問題なければ公開」）に基づき、処理負荷・配信サイズ・メモリへの影響を事前評価した上で A・B・C の全項目を実装・検証。現行本番モデル（BOATRATE v6 / TURFRATE v3）・予測計算式・v7固定ファイル（`capture.py` / `v7-protocol.json` / `v7-model.json`）・ルート `index.html`・`eva/`・`race-records` 過去記録は一切無変更。
- **主な変更ファイル**:
  - **A（BOATRATE 直前UX＆CI回帰ガード）**: `boatrace/app.js`・`boatrace/style.css`・`boatrace/index.html`（`?v=20261228-1`）、`scripts/check_boat_browser.py`
  - **B（公開予想実績の日別推移＆会場サマリー）**: `boatrace/forecast-records.html`・`boatrace/forecast-records.css`・`boatrace/forecast-records.mjs`（`?v=20261228-1`）、`scripts/test_forecast_records.mjs`
  - **C-1（JRA `today_races.json` 500 KiB 対策）**: `scripts/jra/fetch_jra.py`、`jra/app.js`、`jra/index.html`（`?v=20261228-1`）、`jra/data/today_races.json`、`jra/data/today_runs.json`（新規）、`scripts/jra/test_racecards.py`、`.github/workflows/jra-pipeline.yml`
  - **C-2（JRA 昇格ゲート締切フォールバック）**: `scripts/race_snapshots.py`（標準ライブラリ完結 `scheduled_cutoff_utc` / `observed_before_jra`）、`scripts/jra/train_jra.py`、`scripts/test_race_snapshots.py`
  - **C-3（GitHub Actions Node 24 移行）**: `.github/workflows/*.yml`（9件）、`.github/actions/backfill-segment/action.yml`
- **主な変更内容**:
  - **A**: 6艇表（`#race-table-wrap`）の選手欄下段に取得済みの展示タイム・展示ST（F警告）・モーター2連率・F/L・チルト・部品/ペラ交換・当日既走をコンパクト1行（`.boat-mini-meta`）で表示（追加通信0B）。`#boat-stake-panel` の対象・配分方式・予算を `localStorage`（`boatrate:stake-prefs`）へ保存・復元。`scripts/check_boat_browser.py` に `.boat-mini-meta`・`#race-result-review` 順序・`#boat-stake-panel` 永続化＆閉鎖DOM解放・`#compare` フィルタ/バッジ＆閉鎖DOM解放・`.racer-jump-btn` の回帰検査を追加。
  - **B**: `forecast-records.mjs` に `summarizeDailyTrend` / `summarizeDayByVenue` を追加。追加通信0Bで、初期閉鎖・閉鎖時DOM解放の折りたたみ日別推移パネル `#records-trend-panel`（日付クリックで詳細ジャンプ）と、選択日の開催場別サマリーチップ `#records-venue-summary`（クリックで会場フィルタ切替）を表示。CSS Grid のモバイル幅あふれを `min-width: 0; max-width: 100%` で防止。
  - **C-1**: 凍結 `capture.py` が参照しない画面表示専用の近走データ `h["runs"]`（未参照の `mg`/`pop` も除外）を `jra/data/today_runs.json` へ分離（`today_races.json` が `196.2 → 169.4 KiB` gzip `-26.8 KiB`、`today_runs.json` は `14.0 KiB` gzip、合算 `183.3 KiB` で従来比 `-12.9 KiB` 軽量化、3場×3日 108R でも `500 KiB` 上限に対し余裕を確保）。`jra/app.js` は `today_runs.json` を並列任意取得し、404/未配置時は `h.runs` へ無エラーでフォールバック。レース当日の定期馬体重ポーリングでは `today_races.json` のみ再取得し `-26.8 KiB/回` 軽量化。
  - **C-2**: `scripts/race_snapshots.py` に `observed_before_jra` を追加し、明示締切がない JRA 出馬表観測では発走予定15分前（`start_time` または `payload["scheduled"]` − 15分 JST→UTC）を締切として厳格判定（明示締切がある場合は従来どおり厳格優先）。
  - **C-3**: 全10個の Actions 定義を Node 24 対応版（`checkout@v5` / `setup-python@v6` / `setup-node@v5` / `cache/{restore,save}@v5` / `upload-artifact@v6` / `configure-pages@v6` / `upload-pages-artifact@v5`）へ更新。
- **検証結果**:
  - 構文・YAML・サイズ: 全 `boatrace/*.{js,mjs}`・`jra/*.{js,mjs}` `node --check`、変更 Python `py_compile`、全10 `.github/**/*.yml` `YAML.load_file`、`check_web_size.py`（リポジトリ＆`.work/pages-check`）全件合格。
  - 単体テスト: `PUBLIC_SITE=.work/pages-check node --test` **75/75** 合格（0 skip）、`numpy` 未導入の標準ライブラリ環境で軽量ワークフロー対象全12テストファイル全件合格、フル Python テスト `scripts/` **72/72**・`scripts/jra/` **82/82**・`scripts/shadow/` **46/46**（計 **200/200**）全件合格。
  - 実データパリティ（`< 1e-9`）: BOATRATE v6 `4.44e-15`、BOATRATE v7 `4.44e-15`、TURFRATE v3 `4.99e-13`（30,270比較）合格。
  - 実ブラウザ＆メモリ回帰: `check_boat_browser.py` 390px・320px 合格（通常 `514.6 KiB` / `#compare` `597.2 KiB` gzip `<= 722 KiB`・ヘッダ `105px`・全A/B/Cガード＆障害注入合格）、`check_refresh_browser.py` **31/31** 合格、`check_mobile_memory.py` 全5系統合格（`turfrate` 18頭 `5.316→6.706 MiB`・`10534→10538` ノード、`boat_odds` 180R `6.628→8.811 MiB`・`5926→5919` ノード、`records` 競艇 `2987→2988`・JRA `1022→1023` ノードで閉鎖DOM復帰）、専用 Playwright E2E（B 予想実績 390/320px × 明暗 × 競艇/JRA 8通り＋C-1 JRA `today_runs.json` 通常＆404フォールバック 4通り＝計 **12/12**）横はみ出しゼロ・エラー0件で合格。固定ファイル差分ゼロ確認済み。
- **次担当への引き継ぎ・注意点**:
  - `jra/data/today_runs.json` は `scripts/jra/fetch_jra.py` および `.github/workflows/jra-pipeline.yml` が `today_races.json` と対で更新・コミットする（`today_runs.json` が未配置でも `jra/app.js` は `h.runs` フォールバックで無エラー動作）。
  - `actions/checkout@v5` は認証ファイル配置変更の入った `v6` を避けて既存 `git -C` マルチチェックアウト構成と完全互換の Node 24 版を採用している。

### 2026-12-28 01:13 JST | Gemini | ベース `31bf378` | ブラウザ回帰検証の注意事項を `AGENTS.md` に追記
- **担当範囲**: 利用者の承認により、ブラウザ回帰・Playwright E2E 検証時のハマりどころ（`BOAT_CHROMIUM=/usr/bin/google-chrome` 指定、`.race-results-grid` の `content-visibility: auto` に伴う `textContent` 参照、定期ポーリング検証での `page.clock.install()` 使用）を `AGENTS.md` 第3節へ追記。コード・モデル・配信データは無変更。
- **主な変更ファイル**: `AGENTS.md`（4,334 B）、`docs/WORKLOG.md`
- **検証結果**: `AGENTS.md` サイズ確認（4,334 B < 24,000 B 上限）、`python3 scripts/check_web_size.py` 合格、`git diff` で対象外ファイルへの差分ゼロを確認。
- **次担当への引き継ぎ・注意点**: なし。

### 2026-12-28 00:21 JST | Gemini | ベース `e35868f` | TURFRATE 不具合3件修正・実戦UX強化（出走表AI/市場併記・理論確率ワイド/軸フィルタ・ダッチング資金配分）・予想実績 `blend` vs `v3` 並置比較
- **担当範囲**: 利用者の承認（A案）により、TURFRATE（`jra/`）の既知不具合3件修正・レース当日実戦UX強化3項目・公開予想実績（`forecast-records.html?app=jra`）での `blend`（オッズ込み）対 `v3` 同一レース並置比較を導入。現行本番モデル（TURFRATE v3 / BOATRATE v6）・予測計算式・v7固定ファイル・ルート `index.html`・`eva/`・`race-records` 過去観測および公式 `official`/`reference` 集計は一切無変更。
- **主な変更ファイル**:
  - TURFRATE 画面・ロジック: `jra/live-odds.mjs`（`?v=20261227-4`）、`jra/index.html`、`jra/style.css`（`?v=20261227-3`）、`jra/app.js`（`?v=20261227-6`）
  - 公開予想実績（標準ライブラリ完結）: `scripts/race_records.py`、`boatrace/forecast-records.html`、`boatrace/forecast-records.css`（`?v=20261227-2`）、`boatrace/forecast-records.mjs`（`?v=20261227-2`）
  - テスト: `scripts/jra/test_live_odds.mjs`、`scripts/test_forecast_records.mjs`、`scripts/test_race_records.py`、`docs/WORKLOG.md`
- **主な変更内容**:
  - **不具合3件修正**: (1) EVカードの `ワイド` タブ表示時に3連単EVフィルタバッジ（`オッズあり` / `EV≥1.0`）がワイド件数で上書きされる不具合を `!lastEvFormationState.wide` ガードで修正、(2) View 1 初期URL復元（`readInitialUrl`）で `fm=cold` が無視されていた不具合を修正（旧 `slump` 互換維持）、(3) 発走前単勝オッズ更新（`odds_at` 変化）時に `#compare` 比較ボードのキャッシュ破棄・即時再描画を追加。
  - **実戦UX強化**: (1) 出走表ヘッダをモード連動（`1着率（オッズ込み）` / `AI 1着率`）とし、各馬セル下段に反対側の順位・勝率（`AI X位 Y.Y%` / `混 X位 Y.Y%`）を並置表示、(2) 理論確率カードに `ワイド` タブ（`computeWideProbs`、取消除外再正規化＋締切4分前公式ワイド下限オッズ自動統合）・軸馬フィルタ `#secondary-axis-filter`・買い目コピーを追加、(3) EVカード内に折りたたみ・閉鎖時DOM解放の資金配分シミュレーター `#jra-alloc-panel`（`allocateStake` 100円単位ミニマックス払戻均等ダッチング・均等買い切替・合成オッズ/払戻幅/EV・配分メモコピー `formatAllocationCopyMemo`）を追加。
  - **予想実績 `blend` 並置比較**: `scripts/race_records.py`（Python標準ライブラリのみ）に `grade_blend()` を追加し、JRAの `settle_day()` で公式 `v3` 集計を一切変えずに各行 `blend_result` と日次 `blend_compare`（同一対象レースでの `v3` vs `blend` および `with_odds`）を加算記録。`boatrace/forecast-records.mjs` は JRA かつデータ存在時のみ `#records-blend-compare` と展開行内 `オッズ込み参考` を表示（BOATRATEおよび12/27以前は非表示）。
- **検証結果**:
  - 構文・サイズ: 全 `boatrace/*.{js,mjs}`・`jra/*.{js,mjs}` `node --check`、`py_compile`、`check_web_size.py`（リポジトリ＆`.work/pages-check`）合格（`jra/app.js` 51.6 KiB / `jra/live-odds.mjs` 10.6 KiB / `forecast-records.mjs` 9.5 KiB gzip）。
  - 単体テスト: `PUBLIC_SITE=.work/pages-check node --test` **73/73** 合格（0 skip）、`numpy` 未導入の標準ライブラリ環境で軽量ワークフロー対象 Python テスト **107/107**（`scripts/` 50・`scripts/jra/` 41・`scripts/shadow/test_pace.py` 16）全件合格。
  - 実データ再集計確認: `origin/race-records` の実 `2026-12-27` 観測を一時コピーで再集計し、v3 `reference` 集計 `(23, 22, 3, 3)` 不変のまま `blend_compare`（同一12R・照合11R・特払1・単勝 `v3 0/11` vs `blend 3/11`）生成を確認。
  - 実ブラウザ＆メモリ回帰: `check_refresh_browser.py --only jra_` **14/14** 合格、`check_mobile_memory.py` 全5系統合格（`jra` 閉鎖時984ノード復帰、`turfrate` 18頭定常 `6.315→6.736 MiB`・`10536→10540` ノード、`boat_odds` 192R `8.700→8.928 MiB`）、専用 Playwright E2E（不具合3件・UX3項目・320/390/1280px × 明暗テーマ6パターン・BOATRATE非表示確認）すべて横はみ出しゼロ・エラー0件で合格。固定ファイル差分ゼロ確認済み。
- **次担当への引き継ぎ・注意点**:
  - `race-records` ブランチの実 `2026-12-27.json` / `index.json` は次回 `race-records.yml` 実行（または手動再集計）から `blend_compare` が反映される（過去観測ファイル自体は不変）。
  - 今回スコープ外とした B案2点（`scripts/jra/train_jra.py` の `observed_before` 昇格ゲート判定見直し、`jra/data/today_races.json` の3場×3日開催時 500 KiB 接近対策）は引き続き別途検討事項。

### 2026-12-28 00:14 JST | Gemini | ベース `400466c` | BOATRATE 実戦UX包括強化（A: 合成オッズ＆ダッチング資金配分 / B: 全場比較ボード絞り込み＆バッジ / C: 確定結果上部移設・2連複払戻＆EV答え合わせ・選手ジャンプ）
- **担当範囲**: 利用者の指示により BOATRATE の実戦向け改善3領域（A・B・C）を導入。現行本番モデル（v6）・v7固定ファイル（`capture.py` / `v7-protocol.json` / `v7-model.json`）・予測計算式・ルート `index.html`・`eva/`・`jra/`・`race-records` は一切無変更。
- **主な変更ファイル**:
  - 画面・ロジック: `boatrace/live-odds.mjs`（`?v=20261227-2`）、`boatrace/program-board.mjs`（`?v=20261227-1`）、`boatrace/live-race.mjs`（`?v=20261227-1`）、`boatrace/index.html`、`boatrace/style.css`（`?v=20261227-2`）、`boatrace/app.js`（`?v=20261227-2`）
  - テスト: `scripts/test_boat_live_odds.mjs`（2件追加）、`scripts/test_boat_board.mjs`（1件追加）、`scripts/test_live_refresh.mjs`（1件追加）、`docs/WORKLOG.md`
- **主な変更内容**:
  - **A（合成オッズ＆100円単位ダッチング資金配分）**: `computeSyntheticOdds` / `allocateBoatStakes`（O(N log B) 厳密ミニマックス払戻均等ダッチング・均等買い切替・トリガミ判定・予算不足警告）/ `formatBoatStakeMemo` を実装し、`#race-ev-top10-card` 内に折りたたみ式パネル `#boat-stake-panel`（閉鎖時DOM解放・対象6種切替・予算プリセット・金額入りメモコピー）を追加。
  - **B（全場比較ボード `#compare` 強化）**: 追加通信ゼロで `BOAT_ODDS_FEED` を `programBoard.setOddsFeed()` へ連携。開催場フィルタ `#board-venue`、条件フィルタ `#board-tag`（4分前オッズ済・展示進入変更・SG/G1/準優/優勝/特選・イン波乱警戒 1枠45%未満）、各行のinlineバッジ（`4分前オッズ`/`仮オッズ`/`進入変更`/`SG`等）および締切10分以内の強調表示を追加（パネル閉鎖時はDOM解放）。
  - **C（確定結果答え合わせ＆回遊改善）**: `#race-result-review` をレース画面上部（`#today-races` 直下・`#race-forecast-summary` 上）へ移設。`live-race.mjs` で Open API の `payouts.quinella`（2連複払戻）を取得・保持し、`evaluateBoatResultEv` により締切4分前 3連単 EV TOP10・EV≥1.00・2連複 EV≥1.00 の的中順位と均等回収率を表示。6艇表の選手名クリック（`.racer-jump-btn`）で該当選手・競艇場・コースをセットして「勝率即時予測」へ直接移動できる導線を追加。
- **検証結果**:
  - 構文・サイズ: 全 `boatrace/*.{js,mjs}`・`jra/*.{js,mjs}` `node --check` 合格、`check_web_size.py`（リポジトリ＆`.work/pages-check`）合格。
  - 単体テスト: `PUBLIC_SITE=.work/pages-check node --test` **70/70** 合格（0 skip）、Python `scripts/` **70/70**・`scripts/jra/` **81/81**・`scripts/shadow/` **46/46**（計 **197/197**）合格。
  - 実データパリティ（`< 1e-9`）: BOATRATE v6 最大差 `4.44e-15`、v7 最大差 `4.44e-15` 合格。
  - 実ブラウザ＆メモリ回帰: `check_boat_browser.py` 390px・320px 合格（ヘッダ105px・通常 525.5 KiB / `#compare` 612.5 KiB gzip `<= 722 KiB`・全障害注入合格）、`check_refresh_browser.py` **31/31** 合格、`check_mobile_memory.py` 全5系統合格（`boat_odds` 192R `8.687→8.930 MiB`・`5855→5848` ノード、閉鎖時DOM復帰維持）、A/B/C 専用 Playwright E2E（390px/320px × 明暗テーマ4パターン）すべて横はみ出しゼロ・コンソールエラー0件で合格。
- **次担当への引き継ぎ・注意点**: 既存の `boatrace/app.js` / `live-odds.mjs` / `program-board.mjs` / `live-race.mjs` / `style.css` の `?v=` を `index.html` の `modulepreload` と揃えて更新済み。

### 2026-12-27 23:48 JST | Gemini | ベース `d6656a8` | 軽量ワークフローの標準ライブラリ完結制約を `AGENTS.md` に追記
- **担当範囲**: 利用者の承認により、`scripts/requirements.txt` を導入しない軽量ワークフロー（`boat-odds.yml` / `jra-odds.yml` / `jra-weights.yml` / `jra-results.yml` / `race-records.yml` 等）から呼ぶスクリプト・テストに外部依存（`numpy` 等）を含めない制約を `AGENTS.md` へ追記。コード・モデル・配信データは無変更。
- **主な変更ファイル**: `AGENTS.md`（3,677 B）、`docs/WORKLOG.md`
- **検証結果**: `AGENTS.md` サイズ確認（3,677 B < 24,000 B 上限）、`python3 scripts/check_web_size.py` 合格、`numpy` 未導入環境で上記5ワークフロー対象の全8テストファイル（計101件）が全件合格することを確認。
- **次担当への引き継ぎ・注意点**: `d6656a8` の修正は GitHub Actions `boat-odds.yml` run `52119027935`（`window1` 33秒）でも成功確認済み。

### 2026-12-27 22:55 JST | Gemini | ベース `8c8c1c7` | `BOAT RACE T-3m official odds` (`boat-odds.yml`) `window1` の `ModuleNotFoundError: numpy` 修正
- **担当範囲**: `boat-odds.yml` の `window1` が `scripts/shadow/test_pace.py` 実行時に `ModuleNotFoundError: No module named 'numpy'` で開始10秒後に失敗していた不具合（runs `52077335367` / `52091729841` / `52116383720`）の修正。本番ロジック・モデル・固定ファイル（`capture.py` / `v7-protocol.json`）・配信データは無変更。
- **原因**: `ca900b8` で `numpy` 未導入の `boat-odds.yml` に `test_pace.py` を追加した一方、`test_pace.py` 末尾の `CheckpointListTest` が `checkpoint` → `capture` → `train_models` → `numpy` を読み込んでいたため。
- **主な変更ファイル**: `scripts/shadow/test_pace.py`（`CheckpointListTest` と `checkpoint`/`re`/`zipfile` の import を削除）、`scripts/shadow/test_shadow.py`（`CheckpointListTest` をそのまま移設）、`docs/WORKLOG.md`
- **検証結果**:
  - `numpy` 未導入の標準ライブラリ環境: `test_boat_live_odds.py` 21件・`test_pace.py` 16件・`test_boat_live_odds.mjs` 12件が全件合格
  - `numpy`/`scipy`/`lightgbm` 入り環境: `scripts/shadow` 全46件（移設した `test_shadow.CheckpointListTest` を含む）が全件合格
  - 全 JS/MJS `node --check` 合格、`python3 scripts/check_web_size.py` 合格
- **次担当への引き継ぎ・注意点**: `boat-odds.yml` は Python 標準ライブラリ専用ジョブのため、同ワークフローから呼ぶテストには `numpy` 等への推移的依存を含めないこと。

### 2026-12-27 20:52 JST | Gemini | ベース `1839f74` | Antigravity × Gemini 覚醒コア憲法を `GEMINI.md` に追加
- **担当範囲**: 利用者の指示により「Antigravity × Gemini 覚醒コア憲法」をリポジトリ直下 `GEMINI.md` に追加（併せてアカウント専用カスタムスキル `core-constitution` も登録）。既存のアプリ・モデル・配信データ・`AGENTS.md`・固定ファイルは無変更。
- **主な変更ファイル**: `GEMINI.md`（新規、2,250 B）、`docs/WORKLOG.md`
- **検証結果**: `GEMINI.md` サイズ確認（2,250 B < 24,000 B 上限）、カスタムスキル `core-constitution` の再読込確認、`python3 scripts/check_web_size.py` 合格、`git diff` で対象外ファイルへの差分ゼロを確認。
- **次担当への引き継ぎ・注意点**: Antigravity / Gemini は `AGENTS.md` と `GEMINI.md` の両方を常時ルールとして読み込む。

### 2026-12-27 17:13 JST | Claude Code | `9c3a814` | 期待値リストのワイドを公式オッズに対応
- **担当範囲**: 締切4分前の公式ワイドオッズの収集と表示。「オッズの妙味」で回収率が上がるかの検証（利用者の指示）。モデルと予想の計算は無変更。
- **主な変更ファイル**: `scripts/jra/live_odds.py`、`jra/live-odds.mjs`（`?v=20261227-3`）、`jra/app.js`（`?v=20261227-5`）、`jra/index.html`、`docs/turfrate-market.md`、試験2件（`test_live_odds.py`・`.mjs`）
- **変更内容**:
  - 3連単のページにあるワイドのリンクを1回だけ読み、`odds/{rid}.json` の `wide`（`odds_updated` と、組の順に下限・上限を10倍した `t`）に入れる。読めない、組が欠けている、取消が合わない、締切後、前日、更新から10分を超えて古い、のどれかなら入れず、3連単だけを今までどおり公開する
  - 画面は、公式があれば「○〜○倍」と出し、期待値は下限で計算する。なければ今までどおり「推定」と出す。12/27 までの記録に `wide` はないので、推定のまま
- **検証結果**:
  - 実物のページ: 12/27 の全24レース（2,348組）を読めた。確定した払戻72点は、すべて最終オッズの下限〜上限に入った。12/26 の18頭・7頭・取消のあるレースも同じ形。有馬記念の実物で、表示だけを発売中に変え、収集から画面の読み込みまで通した
  - 妙味: 2,536レースで、AIが人気より高く評価した組（1.2倍以上）のワイドの回収率は 69.7%、それ以外は 78.6%。回収率は上がらないので、画面と `docs/turfrate-market.md` に明記した
  - Node 66件、Python 81・70件、`check_refresh_browser.py` 31件、`check_web_size.py`、320/390/1280px の画面確認に合格
- **次担当への引き継ぎ・注意点**:
  - 発売中のワイドのページはまだ見ていない（確かめたのは発売終了後のもの）。次の開催の最初のレースで、収集のログに `wide HH:MM` と出るか確かめる。`wide none` なら、その前の警告に理由が出る
  - 記録がたまったら、締切4分前の公式オッズで、期待値の順と回収率の関係を確かめ直す

### 2026-12-27 17:02 JST | Claude Code | `ac63b20` | 競馬の馬体重が画面から消える不具合の修正と、的中率の数字の訂正
- **担当範囲**: 開催日の画面で、一度出た馬体重が消えることがある不具合の修正。画面と文書に載せた的中率の訂正。12/27 の全24レースの確認。モデル・予想の計算・オッズの収集は無変更。
- **原因（馬体重）**: JRAは同じ出馬表のページでも、30分以上古い写しを返すことがある。画面は取得時刻だけで新旧を決めていたので、古い写しがあとから届くと、先に読めていた馬体重を使わなくなった。12/27 は有馬記念で延べ36分間消えていた（ほかの23レースは0分）。
- **主な変更ファイル**:
  - 画面: `jra/live-weights.mjs`・`market-blend.mjs`（`?v=20261227-2`）、`jra/app.js`（`?v=20261227-4`）、`jra/index.html`
  - 試験: `scripts/jra/test_live_weights.mjs`（1件追加。直す前のコードでは失敗する）
  - 文書: `docs/turfrate-market.md`
- **変更内容**:
  - 先に読めた馬体重や取消が、あとから届いた出馬表にないときは、出馬表のほうが古い写しとみなし、先の馬体重とオッズを残す（`isOlderCopy`）。予想の記録（`withWeights` の既定の動き）は変えていない
  - 的中率を、いまの履歴で計算し直した値に差し替えた。「1位の馬が勝つ」は 29.9% → 29.3%（v3は 27.6% → 27.7%）。下の 12:30 の項目の数字は、2,406頭の父の名前が空だったときのもの。いまは空が581頭まで減っている。どの項目もv3より良い、という結論は変わらない
- **検証結果**:
  - Node 65件、Python（`scripts/jra` 80件、`scripts` 70件）、`check_refresh_browser.py` 31件、`check_web_size.py`、`node --check` 合格。`scripts/shadow` と競艇・メモリの試験は、コードを変えていないので流していない
  - 12/27 の配信と出馬表の履歴で再現すると、馬体重が消えていた時間は、延べ641分中36分から0分になった
- **12/27 の確認**:
  - 収集は、3連単オッズ・馬体重・結果とも24/24R。馬体重の監視は 12:52 に新しい版へ切り替え、単勝オッズは 13:10 以降の11Rで届いた
  - 混合の成績は、1位が勝つ 5/24、馬連5点 6/24、3連複10点 6/24、3連単15点 1/24。LogLoss は混合 2.305、オッズだけ 2.303、v3 2.324 で、1日分では優劣を決められない（`docs/turfrate-market.md`）
  - ワイドの推定オッズは、全24レース・72点の払戻と比べて、実際÷推定の中央値 1.03、対数の標準偏差 0.36
- **次担当への引き継ぎ・注意点**:
  - 期待値リストのワイドは、この時点では3連単からの推定オッズ（17:13 の項目で公式に対応）

### 2026-12-27 14:35 JST | Claude Code | 競馬の期待値リストに「ワイド」を追加
- 公式のワイドオッズは集めていないので、締切4分前の3連単オッズから推定する（払戻率 0.775 ÷ その2頭を含む並びの票の割合）。`jra/live-odds.mjs` の `rankWideEv`。的中確率2%以上だけを期待値順に並べ、画面に「推定」と明記した。3連単の9割以上にオッズがないと出さない。
- 今日の18レース・54点の実際の払戻と比べ、実際÷推定の中央値 1.02、対数の標準偏差 0.35。期待値順に買った場合の成績は未検証。
- オッズの収集・予測計算・モデルは無変更。試験は `scripts/jra/test_live_odds.mjs` に1件追加。次は公式ワイドオッズの取得。

### 2026-12-27 13:30 JST | Gemini | TURFRATE / BOATRATE / 予想実績 / 配信パイプライン包括品質改善（ベース `c029c0d`）
- **担当範囲**: TURFRATE（`jra/`）・BOATRATE（`boatrace/`）・公開予想実績（`boatrace/forecast-records.*`）・ライブ収集スクリプト／GitHub Actions ワークフロー・TURFRATE EV校正ツールの包括品質改善（利用者の指示）。現行本番モデル（BOATRATE v6 / TURFRATE v3）・v7固定ファイル・ルート `index.html`・`eva/`・`race-records` 過去記録は一切無変更。
- **主な変更ファイル**:
  - TURFRATE UI/UX・a11y: `jra/index.html`・`jra/style.css`・`jra/app.js`（`?v=20261227-2`、`live-weights.mjs?v=20261227-1` / `market-blend.mjs?v=20261227-1` preload 整合）
  - BOATRATE UI/UX・フォーメーション・a11y: `boatrace/live-odds.mjs`・`boatrace/index.html`・`boatrace/style.css`・`boatrace/app.js`（`?v=20261227-1`）
  - 公開予想実績: `boatrace/forecast-records.html`・`forecast-records.mjs`・`forecast-records.css`（`?v=20261227-1`）
  - データ収集・検証・サイズ制限: `scripts/data_branch.py`、`scripts/jra/live_weights.py`、`scripts/jra/live_results.py`、`scripts/jra/live_odds.py`、`scripts/jra/fetch_jra.py`、`scripts/jra/jra_history_cache.sh`、`scripts/race_records.py`、`scripts/fetch_enrichment.py`、`scripts/fetch_results_and_programs.py`、`scripts/today_card.py`、`scripts/check_web_size.py`、`scripts/stage_venues.py`
  - ワークフロー: `.github/workflows/{boat-odds,daily-pipeline,jra-odds,jra-pipeline,jra-results,jra-weights,race-records,race-shadow}.yml`
  - TURFRATE オフラインEV校正ツール・遅延import: `scripts/jra/fit_jra_odds_ev.py`（新規）、`scripts/jra/train_jra.py`、`scripts/jra/rank_jra.py`
  - テスト: `scripts/test_boat_live_odds.mjs`、`scripts/test_forecast_records.mjs`、`scripts/test_check_web_size.py`、`scripts/jra/test_fit_jra_odds_ev.py`（新規）、`scripts/jra/test_live_{weights,results,odds}.py`、`scripts/jra/test_racecards.py`
- **主な変更内容**:
  - **TURFRATE UI/UX・a11y**: 全レース比較ボード `<details id="compare">`（`オッズ込み`/`AIだけ` 切替と O(N) `blendWin` で同期・閉鎖時DOM解放）、`sessionStorage` 手入力保持＆リセット、EV表示を倍率表記（`EV 1.45` / `EV≥1.0` / `EVが1.00を超える`）へ統一、取消馬除外＋確率再正規化・5/10/15/30点カバレッジ帯 `#jra-ticket-coverage`・馬連/馬単/3連複グリッドの3連単EVフィルタ分離・手動＋自動オッズ統合、当日因果バイアス `computeLiveDayBias`、レース直リンクURL共有（`?view=race&date=...&v=...&r=...#race`）、ARIA tab/keyboard 操作・`:focus-visible`・`prefers-reduced-motion`・44pxタップ領域・未使用CSS削減・stale preload 修正。
  - **BOATRATE UI/UX・フォーメーション・a11y**: 3連単EVの完全無損失テレボートフォーメーション圧縮（`buildBoatFormations` / `expandBoatFormation` / `formatBoatCopyMemo`、余剰・重複ゼロ検証済み）＋ `TOP10リスト` / `フォーメーション` 切替＋ `投票メモコピー`、レース切替・点数変更時の `fullTickets` 状態リセット、展示入力時の自動直前モード有効化（`enablePreviewIfDisabled`）、数値風速入力時のプルダウン排他制御（`syncWindSelectState`）、会場切替時の `ACTIVE_RACE` クリア、`#exh-select` 初期 `hidden` によるCLS解消、HTMLエスケープ強化・ゼロ割ガード・`[data-term]` セレクタ修正、レース直リンクURL共有（`?view=race&date=...&v=JCD&rno=RNO#race`）、ARIA tab/keyboard・`:focus-visible`・`prefers-reduced-motion`。
  - **公開予想実績**: JRAでも競馬場・状態フィルタを有効化、「的中のみ」フィルタ追加、日別KPIサマリーバー `#records-day-summary`（`filterDayRaces` / `summarizeDayRaces`、追加fetchゼロ・閉鎖DOM解放と3日LRU維持）、明暗テーマ切替 `#records-theme-toggle`、符号付き色分け収支・外部リンク `rel="noopener noreferrer"`。
  - **配信スクリプト・ワークフロー強化**: `jra-weights` / `jra-results` をマージ安全な `push_json_feed`＋2枠リレー化、`jra-weights.py` の90分誤検知リカバリ修正と30分周期出馬表再読込、`jra-results.py` の発走遅延時払戻再確認補正、`jra-odds.yml` に `handover` ジョブ追加・`window2`/`window3` へ `--no-weight-kick`・レート制限時の継続出力、`fetch_jra.py` のソケット解放・14日分3連単払戻欠損自己修復・日付別因果ウォークフォワードスナップショット化、`jra_history_cache.sh` の `PRAGMA quick_check` 前後検証、`race_records.py` の `proof_time()` 3回リトライ＋ページング、`fetch_enrichment.py` の直近7日0行プレビュー誤固定防止、`fetch_results_and_programs.py` の30日B/K未ペア自己修復、`today_card.py` の exit 75 調停、`check_web_size.py`/`stage_venues.py` のサイズ上限統一（`racer_features.json` < 320 KiB / `venues/*.json` < 300 KiB / 他 < 500 KiB）、`race-records.yml` push 3回リトライ、各ワークフローの `pip`/`npm` キャッシュ・全JS/Python/Nodeテスト網羅・no-op 夜間実行の冗長ステップ省略。
  - **TURFRATE モデル検証・EV校正ツール**: `train_jra.py` / `rank_jra.py` の `lightgbm`/`scipy` 遅延 import 化、可変頭数（5〜18頭・控除率反映 `0.725`）対応の `scripts/jra/fit_jra_odds_ev.py` 追加。オフラインアブレーション（`tr=2518 / ca=467 / pr=320 / te=558`）の結果、`max_alpha=2.00` は cal 過適合で promo/test とも悪化（`2.17365→2.17504`, `2.15899→2.15949`）、`mask_hw=15%` 除去も live GBDT の cal/promo/test/AUC すべて悪化（`2.17404→2.17472`, `2.16399→2.16427`）と判明したため、現行 `train_jra.py` のハイパーパラメータは維持した。
- **検証結果**:
  - 構文・YAML: `node --check` 全 `boatrace/*.{js,mjs}` / `jra/*.{js,mjs}`、`bash -n scripts/jra/jra_history_cache.sh`、全9ワークフロー YAML パース合格。
  - 配信サイズ: `check_web_size.py`（リポジトリ＆`.work/pages-check`）合格（`racer_features.json` 302,063 B / 295.0 KiB、`local_affinity.json` 458,717 B / 448.0 KiB）。
  - 単体テスト: Node **63/63** 合格、Python `scripts/` **70/70**・`scripts/jra/` **80/80**・`scripts/shadow/` **46/46**（計 196/196）合格。
  - 数値一致（`< 1e-9`）: BOATRATE v6 実データ最大差 `4.44e-15`、BOATRATE v7 実データ最大差 `4.44e-15`、TURFRATE v3 12フィールド 30,270 比較最大差 `4.99e-13`。
  - 実ブラウザ回帰: `check_boat_browser.py` 390px・320px 合格（ヘッダ105px、通常起動 517.1 KiB gzip、`#compare` 604.2 KiB gzip、全障害注入・フォールバック合格）、`check_refresh_browser.py` **31/31** 合格、`check_mobile_memory.py` 全5系統合格（`venues` 4.20→6.33 MiB / `boatrace` 閉鎖時2881ノード復帰 / `jra` 閉鎖時975ノード復帰 / `turfrate` 18頭定常 6.38〜6.61 MiB / `boat_odds` 192R定常 8.59〜8.81 MiB）、320/390/1280px × 明暗テーマ UIスモーク全6パターン＋直リンク復元合格（横はみ出し・コンソールエラー0件）。
  - 固定11ファイル（`boatrace/frozen/*`, `jra/frozen/*`, `model_params.json`, `v7-model.json`, `v7-protocol.json`, `capture.py`, `index.html`, `eva/` 等）の差分ゼロを確認。
- **次担当への引き継ぎ・注意点**:
  - `scripts/jra/train_jra.py` の遅延 import 変更によりハッシュが変わるため、次回 JRA パイプライン実行時に `market_model` が1回だけ自動再学習される（約1〜1.5分、仕様どおりで安全）。
  - `scripts/jra/fit_jra_odds_ev.py` は `jra-odds` ブランチに 2〜4 開催週末分の実測オッズが蓄積してから係数校正と画面適用の要否を判断する。

### 2026-12-27 12:30 JST | Claude Code | 競馬の勝率の計算「オッズ込み」を公開
- **担当範囲**: 競馬の的中率を上げる方法の調査と検証、効果を確かめられたものの組み込みと公開（利用者の指示。有馬記念の発走前に公開することも利用者が決めた）。競艇は触っていない。
- **主な変更ファイル**:
  - 新規: `scripts/jra/market_prior.py`（過去の市場の評価を手本にした学習と点数付け）、`jra/market-blend.mjs`（発走前の単勝オッズと混ぜる）、`scripts/jra/evaluate_market.py`（検証の再現と係数の決め直し）、`docs/turfrate-market.md`（方法・成績・限界・戻し方）
  - 画面: `jra/app.js`・`index.html`・`style.css`・`live-weights.mjs`（`?v=20261227-1`）
  - 収集と記録: `scripts/jra/fetch_jra.py`（`mk`・`mk_to`・`odds_at`）、`scripts/jra/live_weights.py`（馬体重と同じページの単勝オッズ・人気を `market` に入れる）、`scripts/forecast_jra.mjs`・`scripts/race_records.py`（記録に `blend` を残す）、`.github/workflows/jra-pipeline.yml`（`odds_at` だけの違いでは公開し直さない）
  - 試験: `test_market_prior.py`・`test_market_blend.mjs`（新規）、`test_live_weights.py`・`.mjs`、`test_racecards.py`、`test_race_records.py`、`check_refresh_browser.py`（1件追加）
- **変更内容**:
  - レース画面は、過去の市場の評価を手本に学んだ点数と、発走前の単勝オッズを混ぜた勝率を初めに出す。「AIだけ」を押すと今までのTURFRATE v3に戻る。v3のモデル、`model_params.json`、予想実績の数え方は無変更
  - 単勝オッズは、開催日は馬体重の配信と一緒に届く。オッズだけが新しいときは勝率と買い目だけを描き直し、開いた項目と選択位置は保つ
  - 点数付けや記録の追加分が失敗しても、出馬表の公開とv3の記録は続く
- **検証結果**:
  - 2026-04-01〜12-20 の2,536レースを、その日より前の成績だけで学び直して予想。オッズなしの点数だけで、1位の勝率 27.6→29.9%、馬連5点 36.6→40.3%、3連複10点 33.6→36.8%、3連単15点 15.3→18.1%。どれも開催日単位の95%区間がゼロを含まない。勝ち馬のLogLoss は 2.1383→2.0513
  - 混合は、125レース・344回分の発走前オッズで、確定オッズとのKLがオッズだけの 0.095 から 0.054 に下がった。締切直前はオッズが最も正確で、上乗せはほぼない。回収率が上がるとは言えない
  - 設定に使っていない 12/26 の24レースでは、混合はv3より良く、オッズだけとはほぼ同じだった。1日では優劣を決められない
  - Node 61件、Python 69・73・46件、`check_refresh_browser.py` 31件、`check_mobile_memory.py`（競馬の2件）、`check_web_size.py` 合格。GitHub Actions と同じ Python 3.12 でも競馬の73件と公開時の試験が合格。競艇だけの試験は、コードを変えていないので流していない
- **利用分数**: 開催日の夜に約1〜1.5分（月10〜20分ほど）の見込み。オッズの追加はJRAへの要求も分数も増やさない
- **次担当への引き継ぎ・注意点**:
  - 学習したモデルは履歴DBの `market_model` 表にある。`market_prior.py` か `train_jra.py` を1文字でも変えると、次の処理で1回だけ学び直す（約1.5分）
  - `mk` は公開後の最初の出馬表の処理から入る。それまで画面はv3だけになる
  - 公開したときに動いている馬体重の監視（`jra-weights.yml`）は、終わるまで古いコードのまま単勝オッズを配らない。次に始まった監視から届く
  - 係数を変えるときは `market_prior.py`、`market-blend.mjs`、`app.js` の検証の表、`docs/turfrate-market.md` を一緒に直す

### 2026-12-26 19:10 JST | Claude Code | 競馬のオッズ収集の修正
- **担当範囲**: 開催日の初日（12/26）に、締切4分前の3連単オッズが全24レースとも取れなかった不具合の修正。利用者の承認を得て `main` へ反映。
- **原因**: ①オッズのリンク名を `pw158ou`＋数字2文字に限っていた。開催中のリンクは `pw158ouS3…Z/xx` で、1件も当たらなかった（数字の形は過去の開催のページ）。試験の見本も数字の形で作っていたため、試験は通っていた。②前日発売の終了後に出る「前日最終オッズ」を「最終オッズ」（締切後）と読んでいた。
- **主な変更ファイル**: `scripts/jra/live_odds.py`、`scripts/jra/test_live_odds.py`（見本を `S3` の形に変え、試験を3件追加）。前日最終オッズは公開せず、時間内で取り直す。発売締切の予告時刻も締切後と読まない。
- **検証結果**: JRAの実物で、12/26 の全24レースのリンクと有馬記念のリンクを発見。有馬記念（3,360通り）・ホープフルS（4,080通り）・阪神カップ（2,184通り）の全オッズと出走馬の照合が一致。実物の有馬記念のページの表示だけを発売中に差し替え、収集・書き出し・画面側の読み込みまで通ることを確認。Python 68・64、Node 15 は合格。追加した3件は、直す前のコードで失敗する。
- **次担当への引き継ぎ・注意点**: 12/27 の最初のレース（阪神1R）で、本番の収集が初めて成功した（9:30:01 取得、締切239秒前、公式の更新 9:28、3,359/3,360通り）。調査用のワークフローは作業ブランチだけで動かし、`main` には入れていない。


### 2026-12-25 13:37 JST | Claude Code | `cd0e278`（朝の一覧）と `483e395`（期待値）（ベース `483ae5a`）
- **公開の範囲**: 利用者の指示で、この2つだけを先に `main` へ反映した（run 51725594892 成功）。待機ジョブの統合と一覧の作り直しは含まない。本番の画面で、11-8 の実際のオッズから補正確率と確定見込が出ることを確認した。
- **担当範囲**: 競艇の予想の精度を上げる方法の調査と検証、効果を確かめられたものの取り入れ（利用者の指示。`main` への公開まで依頼あり）。
- **主な変更ファイル**:
  - 朝の一覧: `scripts/shadow/export_board.py`、`scripts/fetch_enrichment.py`、`boatrace/program-board.mjs`（`?v=20261225-2`）、`docs/race-records.md`
  - 期待値: `boatrace/live-odds.mjs`（`?v=20261225-1`）、`boatrace/app.js`（`?v=20261225-3`）、`scripts/fit_boat_odds_ev.py`（新規）、`docs/boat-odds-ev.md`（新規）
  - 両方: `boatrace/index.html`。試験は `scripts/shadow/test_board.py`、`scripts/test_boat_live_odds.mjs`、`scripts/check_boat_browser.py`
- **変更内容（朝の一覧）**: 朝の一覧と、予想実績に記録する標準予想に、公開API（Boatrace Open API）の出走表の項目（F/L・平均ST・3連対率・年齢・体重・レース格）を使う。モデルは学習のときからこの項目を持っていたが、一覧では空のまま計算していた。モデルの係数と推論コードは変えていない。値は `today_races.json` の各レースの6番目の要素に入れる。公開APIに値がないレースと、公開APIが使えないときは、今までどおり公式Bだけで作る
- **変更内容（期待値）**: 3連単と2連複のEVを「的中確率 × 確定見込」に変えた。3連単の確率にはオッズの情報を混ぜ、締切までに倍率が動く分も見込む（[計算と検証](boat-odds-ev.md)）。1着率・TOP15・買い目の確率・予想実績は、AIの確率のまま
- **検証結果（精度）**:
  - 朝の一覧: 11/07〜12/19 の6,256Rで、3連単LogLossが −0.0080（開催日単位の95%区間 −0.0110〜−0.0052）、TOP15が 63.67% → 64.08%。12/22〜25 の534Rを本番と同じ手順で作り直すと、LogLossが −0.0174（−0.0321〜−0.0090）、TOP15が 68.35% → 69.85%
  - 期待値: 12/22〜25 の599Rで、3連単のEV上位10点は、以前の表示1.48に対して回収率71%。今の計算では表示0.88に対して86%。係数を決めたあとの102R（12/25 午後）だけでは、以前が1.48に対して49%、今が0.89に対して84%（22:40 に集計し、画面の注記と文書を更新）
- **見送った候補**（カッコ内は3連単LogLossの差。小さいほどよい）:
  - モーターと選手の最近の成績（−0.004〜−0.007）は v7 に入っているので、v7 の前向き検証に任せる
  - 同じ日の前走（−0.0011）、残差GBDTを大きくする（−0.0004〜−0.0017、モデルの配信サイズは76KB → 198KB）は、効果が小さい
  - オリジナル展示（一周・まわり足・直線）は1,057Rで −0.0042（95%区間 −0.0136〜+0.0058）。データが増えたら見直す
  - 会場ごとのイン傾向、直近を重くする学習、3着までの順序で学習する方法は、改善が見られないか、期間によって変わった
- **検証結果（試験）**:
  - Node 56件、Python 68・61・46件、v6・v7 の実データ一致、`check_boat_browser.py` 390 / 320px、`check_refresh_browser.py`、`check_mobile_memory.py`、`check_web_size.py` 合格
  - 新しい形の一覧データ（180Rすべてに値が付いたもの）を入れた写しでも、同じ試験が合格。予想実績の記録は180 / 180R、v7 とシャドウ検証の入力、オッズ収集の対象は変わらない
  - 買い目欄だけ以前の計算に戻した画面を、`check_boat_browser.py` に足した確認が見つける
- **次担当への引き継ぎ・注意点**:
  - 夜の処理のログに「N cards with Open API details」と出る。値の付かないレースがあると警告も出る
  - 「過去の的中率」の表（`boatrace/index.html`）は、今のモデルの出走表モードで11/07〜12/19を作り直した。モデルを入れ替えたら、この表とEVの係数を決め直す
  - 期待値だけを元に戻すときは、コミット「Update the EV figures with all races of 12/25」→ `483e395` の順に `git revert` する。`app.js` の版番号は公開していない `20261225-2` になるので、古いキャッシュは使われない。朝の一覧の変更は別のコミットなので残る

### 2026-12-25 11:10 JST | Claude Code | `f0c7f4b`（統合）と `aa93781`（一覧）（ベース `7089e2e`）
- **担当範囲**: 待つだけのジョブ2つ（競艇のオッズ収集と、v7 の時計役）の統合（利用者の指示）。確認の途中で見つけた、競艇の一覧が昼前まで1日古い成績のままになる不具合の修正。
- **主な変更ファイル**: `.github/workflows/boat-odds.yml`、`.github/workflows/race-shadow-pacer.yml`（削除）、`scripts/shadow/pace.py`、`scripts/today_card.py`、`docs/boatrate-phases.md`。試験は `scripts/shadow/test_pace.py`、`scripts/test_update_availability.py`
- **変更内容（統合）**:
  - `boat-odds.yml` の3つの枠は `pace.py` を動かす。`pace.py` は `boat_live_odds.py`（無変更）を動かしながら、v7 の記録を今までと同じ時刻に起動する。記録の処理 `race-shadow.yml` と v7 の固定ファイルは変えていない
  - 片方が失敗しても、もう片方は止めず、60秒後に立て直す。両方に残りがなくなったときだけ `finished=true` を書く
  - 立て直せないまま枠が終わったら、実行を赤（失敗）にし、次の収集を自分で頼んでおく（window3 が失敗すると `handover` が動かないため）。立て直せたときは赤くならず、エラーの注釈だけが残る
  - 枠の交代の間に来た回は、次の枠が始まりしだい送る。以前の時計役は、交代に15秒かかると約3%の日で1回抜ける作りだった
  - 最終レースの締切2分前を過ぎた回は送らない（記録できる予想がない）
  - 番組表が未公開なら、今までどおり朝の更新を頼む。公開後5分以内に、同じジョブの中でオッズ収集を始める。このため `boat-odds.yml` は、BOAT の処理が失敗で終わったときも起動する。毎時の予約でも起動するので、時計にも予備ができた
  - 枠のジョブの権限に `actions: write` を足した（時計役が使っていたもの）
- **変更内容（一覧）**: 日付が変わった直後に番組表が公開されると、5時ごろの夜の処理が成績を更新しても一覧は作り直されず、朝の予約（実際は11〜12時ごろ）まで「更新前のモデル・成績データで作成」の注意書きが出ていた（12/22・23・25）。その間は標準予想の記録も `version_mismatch` で増えない。夜の処理の最後の `today_card.py` が、この場合も一覧を作り直す（約3秒）
- **利用分数**: 2つの合計は 12/24 が1,850分。まとめると同じ日で1,058分になる。1日に約800〜1,300分減る見込み（2027-01-20 まで。期間後は、起動してすぐ終わる時計役のジョブがなくなるだけ）
- **検証結果**:
  - 模擬の時計で、0〜8時の276通りの開始時刻と交代時間を試し、44回がそれぞれ1回ずつ送られる。わざと壊した20通りのコードを、試験がすべて見つけた
  - 本物の `pace.py` と `boat_live_odds.py` を、GitHub への依頼だけ偽物にして実時間で動かした。収集の強制終了、時計の失敗、収集が直らない、番組表の遅れ、番組表が最後まで出ない、期間外、全レース終了後の7場面とも設計どおり
  - 12/25 の公開データで一覧を作り直し、判定が `board` から `current` に変わった。1着確率の差は中央値0.27ポイント、最大2.53ポイント
  - Python 68・61・44件、`actionlint` 合格
- **次担当への引き継ぎ・注意点**:
  - 1台が落ちると両方止まる。次の枠か待機中の起動が1〜2分で引き継ぎ、抜けた回を送る
  - 2027-01-20 の後は、3つの枠を `python -u scripts/boat_live_odds.py --publish .work/boat-odds --max-hours 5.2` に戻し、`pace.py`・`test_pace.py` の時計の部分・`actions: write` を消してよい。消すまでも、期間外は収集だけが動く
  - 統合だけを元に戻すときは、`f0c7f4b` を `git revert` して push し、`race-shadow-pacer.yml` を手動で起動する。一覧の修正は別のコミットなので残る

### 2026-12-25 07:50 JST | Claude Code | `7089e2e`（ベース `25f3637`）
- **担当範囲**: 競馬の予想実績の数え方の変更（利用者の指示）。
- **主な変更ファイル**: `boatrace/forecast-records.mjs`・`forecast-records.html`・`forecast-records.css`（`?v=20261225-1`）、`scripts/test_forecast_records.mjs`、`scripts/test_race_records.py`、`scripts/check_mobile_memory.py`、`docs/race-records.md`、`docs/audit-fixes-2026-12-21.md`（注記のみ）
- **変更内容**:
  - 競馬は「公式締切確認済み 0 / 35R」のまま増えない作りだった。出馬表に締切が載らないため。発走予定15分前までに終わった記録は、発走の1〜2分前の発売締切より必ず前なので、すべて「締切前の記録」として数える（35 / 35R）
  - 分ける意味がなくなった「集計区分」の選択欄と、参考記録の注意書きを外した。開くとすぐ的中率と収支が出る。各レースの明細に発走予定を加え、記録が締切前だと見比べられるようにした
  - 競艇の数字と表示は変わらない。幅390pxで「実際の的中率」が2行に折れていたのを直した
- **検証結果**:
  - 12/20 の実データで、以前「参考記録」を選んだときの数字と一致（照合31R、3連単TOP15 5/31、単勝1位 10/31、回収率73.89%）。競艇の画面の文字は、該当なしのときの1文（「この区分の」→「この条件の」）のほかは同じ
  - 開催日の途中（結果待ち・記録漏れ・未記録あり）を再現した記録でも、件数と確定日の収支が正しく出る。両競技・明暗・幅320 / 390 / 1280px で axe の違反と横のはみ出しは0件
  - Node 55件、Python 67・61・33件、`check_mobile_memory.py`、`check_web_size.py` 合格
  - 公開（run 51680497211）の後、本番の110ファイルが点検した写しと一致。本番の実績ページは競馬 35 / 35R（回収率73.89%）、競艇 962 / 972R で、例外は0件
- **次担当への引き継ぎ・注意点**:
  - 「15分前までに終わった記録だけ採用する」ことが新しい数え方の前提。`scripts/test_race_records.py` で固定した
  - [前向き検証](race-shadow.md) の「締切を予定発走から推定しない」という方針は変えていない

### 2026-12-25 06:20 JST | Claude Code | `25f3637`（ベース `415537e`）
- **担当範囲**: `2831b0b` の公開後に本番の画面を操作して点検し、見つけた検索欄・名前・手入力欄の問題を直した。
- **主な変更ファイル**:
  - 画面: `boatrace/app.js`・`index.html`・`style.css`・`program-board.mjs`、`jra/app.js`・`index.html`、`boatrace/forecast-records.html`（版番号のみ）。変えたファイルは `?v=20261225-1`
  - 競馬の収集: `scripts/jra/fetch_jra.py`
  - 試験: `scripts/check_refresh_browser.py`（新規3件）, `scripts/check_boat_browser.py`（手入力欄の幅とボタンの確認を追加）, `scripts/jra/test_racecards.py`（新規4件）
- **変更内容**:
  - 競艇の選手検索は、12/21 の `a2070ba`（当日の選手だけを先に読む）から、最初に欄を開くと候補がすぐ「該当する選手が見つかりません」に変わっていた。選んだあとに候補が開き直す、入力の途中で離れると欄と計算の選手が食い違う、当日いない選手のURLを開くと欄に別の選手名が出る、という問題もあわせて直した
  - 競馬の騎手検索も、入力の途中で離れたら計算中の騎手名に戻す。候補がないときの表示と、キーボードでの選択を足した。両サイトとも、日本語変換中の Enter では候補を選ばない
  - 公式番組表の選手名は4文字までで切れている（12/25 は664人中58人）。選手一覧の名前で補う（`fullName`。登録番号が同じで、前の部分が一致するときだけ）
  - 競馬の出馬表で、JRA の個人ページへのリンクがない騎手（地方所属・短期免許）と調教師（地方・海外所属）の名前が空になっていた（12/19・20 は騎手47頭、調教師5頭）。文字だけの名前も読む。人名の形でないものは空のままにし、実行の警告に出す
  - 6艇の手入力欄は、スマホで「モーター率」などの見出しが折れ、幅320pxでは1文字ずつ縦に並んでいた。値が `100.00` のときは末尾が切れていた。狭いときは見出しを上の行に置く
  - 「6艇へ一括反映」のボタンがタブと同じ `nav-btn` で、タブを切り替えると色が消えていた
  - 出走表が出る前の数分だけ残っていた読み上げ用の属性の違反を直した
- **検証結果**:
  - `2831b0b` の公開は 12/25 0:03 に成功（run 51610408744、56秒）。本番の81ファイルが、点検済みの写しと一致
  - 新しい試験は公開中の版で落ち、直した版で合格。競馬の出馬表の試験は、直しを1つずつ外した3通りでも該当する試験だけが落ちた
  - 名前が切れる58人の75レースをすべて開き、切れた名前は0か所（公開中の版は18レースで103か所）
  - `check_refresh_browser.py` 30件、`check_boat_browser.py` 390 / 320px、`check_mobile_memory.py`、Node 54件、Python 66・61・33件、`check_web_size.py` 合格。全画面の操作（明暗、390 / 320px）で axe の違反0件
- **次担当への引き継ぎ・注意点**:
  - リンクのない騎手の名前は画面の表示だけに使い、予想の入力には渡さない（`refresh_racecard` の `known`）。学習データではこの騎手に番号がなく、「前走と同じ騎手か」が常に0になる。名前を渡すと、学習と予想の条件がずれる
  - JRA の実際のページはこの作業環境から開けないため、リンクのない名前は推定した形で試験した。12/25 10:31 ごろの出馬表の処理で、`j` と `t` が空の馬が残っていないか、`Racecard name not understood` の警告が出ていないかを確認する
  - 画面を axe で点検するとき、固定の見出しが半分重なったボタンは `target-size` の違反として出る。部品を画面の中央に置いて測り直す

### 2026-12-24 23:55 JST | Claude Code | `2831b0b`（ベース `d4f59b7`）
- **担当範囲**: `d4f59b7` の公開後に本番のサイトを開いて点検し、見つけた画面の問題を直した。
- **主な変更ファイル**: `boatrace/` と `jra/` の `style.css`（`?v=20261224-2`）・`index.html`、`jra/app.js`（`?v=20261224-2`、入力欄の幅だけ）、`boatrace/forecast-records.html`（版番号のみ）
- **変更内容**:
  - スマホの見出しで、4つ目のタブ「データ解説・ランキング」が画面の外に隠れ（幅390pxでは目印もなし）、641〜1160px でも一部しか見えなかった。文字を2行に折り返し、4つとも常に見えるようにした
  - 競馬版のスマホの見出し（固定表示）が171pxあったのを、競艇版と同じ105pxにした
  - 期待値が1.00以上の枠の中にある「4分前」の印の文字色が薄かった。オッズが入ったときだけ出るため、公開前の点検では見えていなかった
  - 競馬の3連単のオッズ欄は、スマホで4桁以上の数字の末尾が切れていた。欄を広げ、999999.9 まで入るようにした
  - 競艇の「6艇の詳細・展示入力を編集」が、上のカードとくっついていた
- **検証結果**:
  - `d4f59b7` の公開は 23:41 に成功（run 51606729766、66秒）。本番の81ファイルが、点検済みの写しとすべて一致
  - オッズ待ち・オッズあり・手入力・取消・発走繰下げ・結果ありの状態を再現し、明暗2色で axe の違反0件。10通りの幅（320〜1280px）でタブの見切れ0件
  - `check_boat_browser.py` 390 / 320px、`check_refresh_browser.py` 27件、`check_mobile_memory.py`、Node 54件、`check_web_size.py` 合格
- **次担当への引き継ぎ・注意点**: 画面の点検は、オッズなどの実データが入った状態でも行う（`check_refresh_browser.py` の `jra_odds`・`boat_odds` で再現できる）

### 2026-12-24 23:39 JST | Claude Code | `d4f59b7`（ベース `1edfa13`）
- **担当範囲**: 改善点の洗い出しと修正（利用者の指示。`main` への公開まで依頼あり）。
- **主な変更ファイル**:
  - 競馬の収集: `scripts/jra/fetch_jra.py`, `scripts/jra/live_odds.py`, `scripts/jra/live_weights.py`, `scripts/jra/training_inputs.py`, `.github/workflows/jra-odds.yml`, `.github/workflows/jra-weights.yml`
  - 競艇の収集: `scripts/fetch_kibetsu.py`, `scripts/fetch_stadiums.py`
  - 画面: `boatrace/` と `jra/` の `app.js`・`index.html`・`style.css`、`boatrace/forecast-records.html`（`?v=20261224-1`）
  - 試験: `scripts/jra/test_racecards.py`（新規6件）, `scripts/jra/test_live_odds.py`, `scripts/jra/test_training_inputs.py`, `scripts/test_update_availability.py`, `scripts/shadow/test_pace.py`, `scripts/test_live_refresh.mjs`
- **変更内容**:
  - 土曜の出馬表が、日曜の枠順がそろう土曜の昼まで公開されなかった。そろった開催から公開する
  - 確定後のレースの馬場がすべて「良」、天候が空になっていた。結果ページの値を使う。発表前は画面に「発表前（良で計算）」と出す
  - 開催日の朝の起動が遅れると、オッズの最初の数レースを逃す。未明の起動から待ち、待つ間は30分ごとに `main` の出馬表を読み直す。馬体重の監視は3時間から5.2時間にした
  - 発走後に読んだ出馬表を観測記録に残していたため、出馬表の訪問のたびに再学習が動いていた。発走後の記録をやめ、再学習の入力から未出走の馬を除いた
  - 期別成績（1月1日・7月1日に切替）を前日の夜に取る。新しい期のファイルがない、または読めないときは前の期のまま続ける。場の表も、読めない場だけ前回の値を使う（以前はどちらも夜の処理全体が止まった）
  - 競馬の「勝率即時予測」の騎手・枠番の一覧と要因の棒が、見た目の定義がなく崩れていた。競艇の「開催場別ドリフト診断」も同じ
  - 文字色を濃くし、入力欄を16px以上にした（iPhone の自動拡大を防ぐ）。検索欄・選択欄・横スクロールする表に読み上げ用の名前を付けた。スマホでも足元から競艇版・競馬版を行き来できる
  - 期待値の文言から「妙味」「おいしい目」を外し、12/22・23 の257Rの実績（3連単 EV1.00以上: 計算上87回に対し的中65回、回収率69%）を競艇の説明に加えた
  - 競艇の選手名の余白を整えた。選手を手で変えると姓が1文字だけになる不具合も直る
  - 公開ジョブの試験1件（`test_live_refresh.mjs`）が、日本時間の 23:36〜24:00 に動かすと必ず落ち、公開を止める状態だった。時刻を固定した
- **検証結果**:
  - 単体試験は `scripts` 66件、`scripts/jra` 57件、`scripts/shadow` 33件、Node 54件がすべて合格。追加した試験が修正前のコードで落ちることも確認
  - v6・v7 パリティ最大差 `4.44e-15`、`check_boat_browser.py` 390 / 320px、`check_refresh_browser.py` 27件、`check_mobile_memory.py`、`check_web_size.py`、actionlint 合格
  - 時計を 12/24 23:50、12/25 0:05、12/31 23:50、1/1 0:10・7:00、1/22 5:00（JST）にずらして全試験を流し、日時で落ちる試験がほかにないことを確認。`time.sleep` を使う1件だけは時計をずらす道具が対応せず、実際の時刻でだけ確認した
  - 「土曜36R＋日曜11Rだけ」のデータを作り、単体試験・ブラウザ試験・画面表示を確認
  - axe（WCAG 2.1 / 2.2 AA）の違反は、幅390pxの明るい配色の9画面で583か所（文字色561、選択欄の名前8、横スクロールする表12、検索欄2）から0件。320px と暗い配色も0件
  - モデル、`v7-protocol.json` と固定ファイル、`capture.py`、`index.html`、`eva/` は変更なし
- **次担当への引き継ぎ・注意点**:
  - 未確認: GitHub Actions 上での動作。12/25 10:31 ごろの処理で土曜の出馬表が公開されるか、12/26 の最初のレースから競馬のオッズが取れるか、12/31 の夜に `fan2610` が取れるか
  - `training_inputs.py` を変えたので、次の夜の再学習は入力が同じでも1回動く
  - **候補（未実施、利用者の判断待ち）**: 公式締切が取れない前提での正式記録の扱い（12/25 に実施）／Actions の部品の Node 24 対応版への更新（有馬の週末の後）／待機ジョブ2つの統合／オッズ等の再配信の規約の確認／2027年の火・水の開催日の日中の更新

### 2026-12-24 18:52 JST | Claude Code | 競馬の調教師の所属の表示
- **担当範囲**: 調教師一覧と過去G1の出走馬の所属が、全員「美浦」と表示される不具合（利用者の指示）。
- **主な変更ファイル**: `scripts/jra/export_jra_json.py`, `scripts/jra/test_export.py`（新規）
- **変更内容**: 公開データを作るときだけ、履歴DBに残る公式出馬表の記録（12/5〜）から所属を引く。記録のない調教師は空欄（画面では「—」）。学習に使う `trainers.stable` は変えない。
- **検証結果**:
  - 実データで変更前後の `jra_data.json` を作り、違うのは所属の3項目だけ。変更前の再生成は公開中のものと完全に一致
  - 公開150人は栗東84・美浦63・空欄3（国枝 栄、萩原 清、田村 康仁）。出馬表の記録で所属が食い違う調教師は0人
  - `scripts/jra` 48件の試験、構文、配信サイズが合格。幅390pxのブラウザで調教師一覧と過去G1の表示を確認
- **次担当への引き継ぎ・注意点**:
  - 画面に反映されるのは、次の競馬の夜の処理で `jra_data.json` が作り直されたとき
  - **候補（未実施）: 所属を学習にも使う**。DBの複製で所属を正して再学習すると、605R（2026-10-24〜12-20、20日）で単勝の対数損失が -0.0029（日ごとの95%信頼区間 -0.0058〜+0.0001）、3連単が -0.0035（-0.0076〜+0.0003）。改善の傾向はあるが、偶然の範囲を否定できない。`fetch_trainer_stables` の取得方法を直すには、JRAの調教師ページの実物の確認が要る

### 2026-12-24 18:34 JST | Claude Code | 有馬記念メモ第3版（文書のみ）
- **担当範囲**: 有馬記念の確定枠順で TURFRATE v3 を計算し直し、`docs/arima-kinen-2026-notes.md` の「6」に追記。モデル・データ・画面は無変更。
- **検証結果**: 枠ランダム600回平均で 12/22 の表を再現してから（勝率の差は0.1pt以内）、確定枠を入れた。文書だけの変更なので、試験は流していない。
- **次担当への引き継ぎ・注意点**:
  - 枠順は報道による。JRA公式の出馬表との照合は未実施
  - **未修正の不具合**: 履歴DBの調教師の所属が194人全員「美浦」で、公開中の `jra_data.json` と競馬の調教師一覧も150人全員「美浦」になっている。`fetch_jra.py` の `fetch_trainer_stables` が、調教師ページで最初に出る「美浦|栗東」を拾っているのが原因とみられる。所属の特徴量は学習時に全員0だったので、現行モデルの予測には影響しない（有馬の16頭で正しい値に変えても結果は同じ）。直すと次の再学習から特徴量が有効になるので、モデルへの影響を評価してから反映する

### 2026-12-24 09:30 JST | Claude Code | `49375ab`（ベース `8c2262d`、利用者の承認後に `main` へ反映）
- **担当範囲**: 12/24 朝に競艇の番組表が公開されず、オッズ収集と v7 の記録が止まった障害の復旧と、恒久対策（利用者の指示）。
- **原因**: 朝の予約起動（07:13・08:02 JST）が来なかった。夜の処理が日付をまたいだときに当日分も公開する手順は `6d81b97`（12/20）で削除されていた。12/22・23 は snapshot の復旧が偶然0時過ぎに動いて間に合っていた。
- **復旧**: 09:17 に `phase=morning` を手動で起動し、09:18 に公開。オッズは 09:27 締切のレースから取得（それより前の6レースは未取得）。
- **主な変更ファイル**: `scripts/today_card.py`（新規）, `.github/workflows/daily-pipeline.yml`, `.github/workflows/boat-odds.yml`, `scripts/shadow/pace.py`, `scripts/shadow/test_pace.py`, `scripts/test_update_availability.py`
- **変更内容**:
  - 夜の処理の最後で、当日分が未公開なら番組表と予想を公開する。失敗しても夜の処理の結果には影響しない（`continue-on-error`）
  - v7 の待機ジョブは、番組表が未公開なら朝の処理を起動し、公開後にオッズ収集と予想実績を起動する。その間は中身のない記録を起動しない
  - オッズ収集は、3枠（15.6時間）で最終レースまで終わらなければ次の収集を起動する
- **検証結果**:
  - `scripts` 62件、`scripts/jra` 46件、`scripts/shadow` 33件の試験がすべて合格。actionlint、`check_web_size.py` 合格
  - 前夜の状態（`713e3c6`）の複製で通しで実行し、番組表と予想168レースが当日朝の本番（`8c2262d`）と一致（生成時刻を除く）。公式サイトからの取得だけは当日朝の番組表で代用
  - モデル、`v7-protocol.json`、`capture.py`、`predict.mjs`、画面、`index.html`、`eva/` は変更なし
- **次担当への引き継ぎ・注意点**:
  - **`GITHUB_TOKEN` で起動した処理の完了では `workflow_run` が動かない**（12/20 の run 50591144430 で後続0件、公式文書とも一致）。`gh workflow run` で処理を起動するときは、後続も明示的に起動する
  - 未確認: GitHub Actions 上での動作。次の夜の処理で「Publish today's program…」の手順、番組表の公開時刻、オッズ収集の開始を確認する
  - 夜の処理が朝まで一度も動かない日は防げない。待機ジョブの予備は v7 の期間（〜2027-01-20）で終わる

### 2026-12-23 21:10 JST | Claude Code | `e203a51`（ベース `927b50b`、利用者の承認後に `main` へ反映）
- **担当範囲**: BOATRATE v7 の記録回数を増やす変更の用意（利用者の指示）。利用者が変更案を確認し、承認した。
- **主な変更ファイル**: `.github/workflows/race-shadow-pacer.yml`（新規）, `scripts/shadow/pace.py`（新規）, `scripts/shadow/test_pace.py`（新規）, `.github/workflows/race-shadow.yml`, `scripts/shadow/checkpoint.py`
- **変更内容**:
  - 待機ジョブが 08:12〜22:32 JST の20分おきに記録を起動する。日次処理の完了で始まり、5.2時間ごとに次へ引き継ぐ。期間（〜2027-01-20）が終わると自動で止まる
  - 手動起動に `boat` を足した。v7 の記録だけを行い、試験と競馬の記録は飛ばす（どちらも日次処理の完了時に今までどおり動く）
  - 集計が成果物の一覧をまとめて取るようにした。今の方式のまま回数を増やすと、2027-01-02 の集計で約1,380回の問い合わせになり、トークンの上限（1時間1,000回）を超える。変更後は約660回
  - モデル・`v7-protocol.json`・`capture.py`・判定・指標・しきい値は変えていない。起動時刻はレースの結果と関係なく決まる
- **検証結果**:
  - 12/20〜23 の実際の締切時刻で見積もると、LIVE は20分おきで1日22〜33R。残り28日で、公式照合の一致率を85%と置いて約520〜790R。展示が公開される早さは、これまでの約11R からの逆算
  - 実際の実行一覧で、修正前後の `checkpoint.py` が集める成果物は60件で同一。問い合わせは173回から64回に減った
  - `scripts/shadow` の30件すべて合格、actionlint 合格
- **次担当への引き継ぎ・注意点**:
  - 反映後の手動の `checkpoint`（run 51346869557）は成功した。LIVE の件数は作業環境から読めず未確認。run のページの Summary に出ている
  - 集計に失敗したまま次の予約まで置くと、対象が増えて1時間の上限を超えるので、数日以内に手動の `checkpoint` でやり直す
  - 期間が終わったら `race-shadow-pacer.yml` と `pace.py` は削除してよい

### 2026-12-23 20:29 JST | Claude Code | `118a712`（ベース `581802f`、利用者の承認後に `main` へ反映）
- **担当範囲**: BOATRATE v7 の成績評価の予行演習（利用者の指示）と、そこで見つかった途中成績の表示の修正。
- **主な変更ファイル**: `scripts/shadow/evaluate_v7.py`, `scripts/shadow/test_v7.py`
- **変更内容**: 期間が終わり最終日の結果がそろうまで、`metrics` と `risk` を空にして件数だけを出す。判定・指標・しきい値・`v7-protocol.json`・モデル・記録処理は変えていない。
- **予行演習の方法**: `history-snapshot` の 2026-11-20〜12-19 の実際の番組・結果を32日ずらして試験期間に当て、作り物の確率で記録を作った。`checkpoint.py` と `evaluate_v7.py` の本体を、予約どおりの4回（1/2・1/9・1/16・1/23 の 01:31 JST）の時点で通した。実際の v6/v7 の成績は計算していない。
- **検証結果**:
  - 4回とも集計から判定まで完了。前回の台帳の引き継ぎも正常で、記録の除外は0件。最終回の PRE 4,476R の3連単 LogLoss は、別に計算した値と一致
  - 修正の前後で、最終回の判定と件数は同じ。途中の3回は、修正前は成績の表が出て、修正後は件数だけになった
  - LIVE を1日11Rにすると `hold_coverage`、期間中の1日の結果が抜けると `hold_missing_results` になることを確認
  - `scripts/shadow` の27件すべて合格
- **次担当への引き継ぎ・注意点**:
  - **LIVE の件数不足**: 台帳の v7 は 12/23 11:02 JST までで323件。番組は 12/22 が144R、12/23 が168R で計312R なので、LIVE は約11件とみられる（推計。記録の本体はこの環境から取得できなかった）。30日で約330R にとどまり、成績に関係なく `hold_coverage` になる見込み。記録の定期実行は1日39回の設定だが、12/21〜22 は1日3〜4回しか動いていない。回数を増やすかは利用者の判断が要る。
  - **結果の抜け**: 日次処理が公式結果を取り直すのは直近7日分だけ。過去2年では 2026-05-16〜18 と 07-30〜08-01 の結果が抜けたまま。期間中に同じことが起きると `hold_missing_results` が続くので、7日以内に気づく必要がある。

### 2026-12-23 13:12 JST | Claude Code | 本コミット（ベース `916d0b8`）
- **担当範囲**: 競馬の画面が、発走が繰り下がっても元の締切の90秒後にオッズの自動再確認をやめる不具合の修正（利用者の指示）。
- **主な変更ファイル**: `jra/app.js`（取得前のレースは `shifted_deadlines` の発走・締切を使う）, `jra/live-odds.mjs`（「変更後の締切予定」と表示）, `jra/index.html`（`?v=20261223-3` のみ）, `scripts/jra/live_odds.py`（繰下げだけを配信するときも `updated_at` を進める）, `scripts/check_refresh_browser.py`（25→27件）, 単体試験2本, `docs/audit-2026-12-23.md`
- **検証結果**:
  - 追加したブラウザ試験2件は `916d0b8` の画面で失敗、修正後に合格。`check_refresh_browser.py` は27件すべて合格
  - 単体試験は Python 58＋46＋27、Node 54 がすべて合格。`check_web_size.py`、`check_boat_browser.py` 390px 合格
  - `check_mobile_memory.py` の競馬本体（3周後）6.921→6.906 MiB、表示内容のハッシュは一致
  - モデルと競艇の画面は変えていないため、パリティは流していない
- **次担当への引き継ぎ・注意点**:
  - 未確認: 実データでの繰下げ。次の開催日に、`jra-odds` の `odds.json` に `shifted_deadlines` が載ったレースで、画面に「変更後の締切予定」が出るかを確かめる。

### 2026-12-23 13:02 JST | Claude Code | `916d0b8`（ベース `e5cd532`）
- **担当範囲**: `e5cd532` のレビューで見つかった P1 5件・P2 5件と、判断待ちだった仕様3件の修正（利用者の指示）。1件ごとの内容と試験名は `docs/audit-2026-12-23.md` の「追加修正」。
- **主な変更ファイル**:
  - 収集: `scripts/data_branch.py`（統合と push の失敗処理）, `scripts/boat_live_odds.py`（45秒おき5回、早まった締切の引き継ぎ）, `scripts/jra/live_odds.py`（繰下げの引き継ぎ）
  - 画面: `boatrace/app.js`, `boatrace/live-odds.mjs`, `boatrace/screenshot-ocr.mjs`, `jra/live-odds.mjs`, `jra/app.js` と両 `index.html`（`?v=20261223-2` のみ）
  - 試験: `scripts/check_refresh_browser.py`（19→25件）, オッズの単体試験4本
- **検証結果**:
  - 単体試験は Python 58＋46＋27、Node 54 がすべて合格。追加した試験が修正前のコードで落ちることも確認
  - v6・v7 パリティ最大差 `4.44e-15`、`check_boat_browser.py` 390 / 320px、`check_refresh_browser.py` 25件、`check_mobile_memory.py`、`check_web_size.py` 合格
  - メモリ（修正前→後）: 競艇本体 8.111→8.117 MiB、競馬本体 6.910→6.921 MiB、表示内容のハッシュは一致。転送量は競艇の通常起動 480.7→481.0 KiB
  - 凍結・保護ファイル、`scripts/shadow/`、`index.html`、`eva/`、ワークフローの変更なし（`git diff --name-only e5cd532`）
- **次担当への引き継ぎ・注意点**:
  - 稼働中の収集枠は開始時のコードのまま動く。収集側の修正が効くのは次の枠から。
  - 未確認: GitHub Actions 上と本番画面での動作、iPhone 実機。競馬の繰下げの引き継ぎは次の開催日に `jra-odds` の `odds.json` で確かめる。
  - 競馬の画面が `shifted_deadlines` を読まない点は、次のコミットで修正した。
  - `check_refresh_browser.py` で時計を進める前に `settle()` で取得の完了を待つ。待たないと、タイマーが実行中の取得に合流して不安定になる。

### 2026-12-23 11:42 JST | Claude Code | 本コミット（ベース `8173a2b`）
- **担当範囲**: 公開後の競艇オッズ収集の確認と、そこで見つけた不具合（公式の締切が番組表より早いと、約20秒ごとに公式ページを取り直す）の修正。
- **主な変更ファイル**: `scripts/boat_live_odds.py`, `scripts/jra/live_odds.py`（公式の締切が早いときも、その時刻に合わせる）, 各単体試験, `docs/audit-2026-12-23.md`
- **検証結果**:
  - 追加した試験2件は修正前に失敗、修正後に合格。単体試験は Python 49＋40＋27、Node 52 がすべて合格
  - 12/23 の配信履歴で、唐津2〜4Rが各8回、5Rが2回取得されていたことを確認（いずれも修正前のコードの枠）
  - `b64777c` 以降のコードの枠（window3、11:23 JST〜）で7レースを締切の230〜239秒前に取得。取りこぼし0。繰下げの唐津7Rも枠をまたいで取り直した
- **次担当への引き継ぎ・注意点**:
  - 稼働中の window3 は開始時のコードのまま動く。今回の修正が効くのは次の枠から。

### 2026-12-23 11:10 JST | Claude Code | `eb7c75a`（ベース `b64777c`）
- **担当範囲**: BOATRATE v7 検証のチェックポイント（集計）が `Late workflow receipt` で止まる不具合の修正（利用者の指示）。
- **主な変更ファイル**: `scripts/shadow/v7_protocol.py`（`receipt_end` を追加）, `scripts/shadow/checkpoint.py`, `scripts/shadow/test_v7.py`, `docs/audit-2026-12-23.md`
- **変更内容**: GitHub の受領時刻は秒までしかないため、その秒の終わりとして予測時刻・締切と比べる。締切と同じ秒の受領は採らない。`v7-protocol.json`・`capture.py`・`predict.mjs`・モデル・評価の指標としきい値は変えていない。
- **検証結果**:
  - 追加した試験は修正前に失敗、修正後に合格。`scripts/shadow` の27件すべて合格
  - 実際の記録18回分・2,049件で集計が完了（同じ秒に受領した174件を含む）。締切の扱いを変えたことで外れた記録は0件。台帳のv7の323件は評価側の検証もすべて通った。成績は計算も表示もしていない
  - 直前の `b64777c` は公開済み。競艇・競馬・実績画面を 390 / 320px で開き、エラーと横はみ出しなし
- **次担当への引き継ぎ・注意点**:
  - 未確認: GitHub Actions 上でのチェックポイントの実行。続けて動く `evaluate_v7.py` は、実データではまだ一度も動いていない。

### 2026-12-23 09:24 JST | Claude Code | `b64777c`（ベース `5c2493b`）
- **担当範囲**: 競馬・競艇・共通実績画面・収集処理のメモリ、非同期競合、障害耐性の監査と修正。P0 なし、P1 10件と P2 6件を修正、仕様判断が要る4件は提案として分離。詳細と再現条件は `docs/audit-2026-12-23.md`。
- **主な変更ファイル**:
  - 画面: `boatrace/app.js`, `boatrace/live-odds.mjs`, `boatrace/screenshot-ocr.mjs`, `jra/app.js`, `jra/live-odds.mjs`, 両 `index.html`（`?v=` のみ）
  - 収集: `scripts/data_branch.py`（新規。配信ブランチへの push と衝突時の統合）, `scripts/boat_live_odds.py`, `scripts/jra/live_odds.py`, `scripts/jra/live_weights.py`, `scripts/jra/live_results.py`, `scripts/race_records.py`
  - 試験: `scripts/check_refresh_browser.py`（新規。通信はすべて差し替え）, `scripts/check_mobile_memory.py`（競馬本体とオッズ込みの競艇本体を追加）, 各単体試験
- **検証結果**:
  - 指定の回帰試験12項目すべて合格: Node 52、Python 48＋39＋26、v6・v7 パリティ最大差 `4.44e-15`、`check_boat_browser.py` 390 / 320px、`check_mobile_memory.py`
  - `check_refresh_browser.py`: 修正前は19件中16件失敗、修正後は19件すべて合格
  - メモリ（修正前→後）: 競馬本体 全36R巡回3周後 6.682→6.692 MiB、競艇本体 当日全場巡回3周後 7.864→7.877 MiB、DOMノード数は同じ。転送量は競艇の通常起動 480.1→480.7 KiB
  - 凍結・保護ファイル、`index.html`、`eva/`、ワークフローの変更なし（`git diff --name-only`）
- **次担当への引き継ぎ・注意点**:
  - 未確認: iPhone 実機、修正後の JRA の馬体重・結果・オッズ収集の GitHub Actions 上での実行。
  - 画面のオッズ更新まわりを変えたら、`python3 scripts/check_refresh_browser.py --site .work/pages-check --race-json .work/real-parity/20261220.json` も流す（CI には未登録）。
  - `live_weights.py` の既存試験は、push 失敗時の呼び出し回数を3回から5回（再送2回分）に変えた。全部失敗したら例外になり、実績処理を起動しない点は同じ。

### 2026-12-23 07:54 JST | Gemini (Antigravity) | 本コミット（ベース `e806538`）
- **担当範囲**: 他AIによる `docs/arima-kinen-2026-notes.md` の検証結果を全出典URL・JRA公式レーティング表（`04/05/06/11-g1.html`）・JRA履歴DB（4,555R）で直接裏取りしたうえで第2版へ更新。「確認できた事実（出典URL＋日付付き）」「推測」「未確認」を厳密分離し、元の12/22推論出力を保持したまま EV制約（`model_eval.json` `pre_deployed`）・720R追加検証3件（EV帯別データ制約＋人気順代理EV・市場代理ブレンド・古馬混合芝GⅠの3歳×短縮 `n=6` 判断不能）と改定予想印・見直し条件を反映（モデル重み・コード・公開JSON一切無変更）。
- **主な変更ファイル**:
  - `docs/arima-kinen-2026-notes.md`
  - `docs/WORKLOG.md`
- **検証結果**:
  - `python3 scripts/check_web_size.py` 合格、`git diff --name-only` で `docs/` 配下2ファイルのみ変更を確認（`index.html`, `eva/`, `boatrace/`, `jra/`, `scripts/` 無変更）。
- **次担当への引き継ぎ・注意点**:
  - 12/23〜24の日本馬最終追い切り、および 12/24 17:00〜の公開枠順抽選会後に確定枠順で TURFRATE v3 再推論（枠順中立値との差分比較）を実施して `docs/arima-kinen-2026-notes.md` を更新する。
  - BOATRATE v7 シャドウ検証期間（`2026-12-22`〜`2027-01-20` JST）継続中につき、`scripts/shadow/v7-*` および予測モデルコードは変更禁止。

### 2026-12-23 07:04 JST | Gemini (Antigravity) | コミット `e806538`（ベース `d9248da`）
- **担当範囲**: 2026年有馬記念に向けた外部定性メモ（note記事要約）、TURFRATE v3 本番モデル＋`jra-history-snapshot`（2026-12-20時点 4,555R）による出走予定16頭の枠順ランダム600回平均事前推論・要因分解・モデル盲点整理、および他AI向け Deep Research 検証チェックリストを `docs/arima-kinen-2026-notes.md` として追加（コード・予測モデル・公開JSON・凍結ピン一切無変更）。
- **主な変更ファイル**:
  - `docs/arima-kinen-2026-notes.md`（新規追加）
  - `docs/WORKLOG.md`
- **検証結果**:
  - `python3 scripts/check_web_size.py` 合格、`git diff --name-only` で `docs/` 配下2ファイルのみ変更を確認（`index.html`, `eva/`, `boatrace/`, `jra/`, `scripts/` 無変更）。
- **次担当への引き継ぎ・注意点**:
  - 12/24（木）の有馬記念枠順確定後および他AIのDeep Research検証結果を受けて、`docs/arima-kinen-2026-notes.md` を更新・再推論可能。
  - BOATRATE v7 シャドウ検証期間（`2026-12-22`〜`2027-01-20` JST）継続中につき、`scripts/shadow/v7-*` および予測モデルコードは変更禁止。

### 2026-12-22 12:38 JST | Gemini (Antigravity) | コミット `eb10117`（ベース `2ca12cc`）
- **担当範囲**: BOATRATE の締切4分前オッズ収集に公式2連複（`odds2tf`、15通り）を追加し、着順分布（3連単120通り）から厳密集計した2連複確率と掛け合わせて期待値の高い「おいしい目（`EV ≥ 1.00` 優先ピックアップ、全15通り展開トグル付き）」を表示する項目を追加。あわせて、ウィンドウ切替時に公式締切繰下げ済みのレース時刻を引き継ぐ `sync_shifted_deadlines` を追加（予測モデル・特徴量・凍結ピン無変更）。
- **主な変更ファイル**:
  - バックエンド: `scripts/boat_live_odds.py`, `scripts/test_boat_live_odds.py`
  - フロントエンド: `boatrace/live-odds.mjs`, `boatrace/app.js`, `boatrace/index.html`, `boatrace/style.css`
  - テスト: `scripts/test_boat_live_odds.mjs`, `scripts/check_boat_browser.py`
- **検証結果**:
  - 公式実データ検証: `odds2tf` 実ページ（`02-6`）で15/15通りのパース成功を確認
  - 構文・サイズ・全単体テスト: `node --check` 全JS/MJS 合格、`check_web_size.py` 合格、Node 51/51 pass（2連複確率和 `1.0`・`P(a=b)=P(a-b)+P(b-a)` `< 1e-14`・欠場除外・妙味/参考/全表示モード含む）、Python 105/105 OK
  - モバイルUI・メモリ回帰: `check_boat_browser.py`（390px・320px）で3連単TOP10＋2連複ピックアップ＋全15通り切替＋横はみ出しゼロ＋障害注入4種合格、`check_mobile_memory.py` 合格（`11f7ea34` 維持）、保護ファイル変更ゼロ
  - 公開後、稼働中の `boat-odds.yml` 監視ジョブを2連複対応版へ切り替え、実レースで `trifecta` 120通り＋`quinella` 15通りの同時配信を確認
- **次担当への引き継ぎ・注意点**:
  - BOATRATE v7 シャドウ検証期間（`2026-12-22`〜`2027-01-20` JST）継続中につき、`scripts/shadow/v7-*` および予測モデルコードは変更禁止。

### 2026-12-22 12:16 JST | Gemini (Antigravity) | コミット `2ca12cc`（ベース `21da849`）
- **担当範囲**: 締切直前の投票余裕を確保するため、BOATRATE・JRA 双方の公式3連単オッズ自動取得タイミングを **締切3分前（180s）→ 締切4分前（240s、ウィンドウ 270s〜15s）** へ前倒し。あわせて取得中（`imminent`）に手動確認ボタンを押した際の誤認トーストを「取得・反映中です。まもなく表示されます」へ修正し、自動再確認間隔を 25秒→10秒へ短縮。
- **主な変更ファイル**:
  - BOATRATE: `scripts/boat_live_odds.py`, `boatrace/live-odds.mjs`, `boatrace/app.js`, `boatrace/index.html`, `scripts/test_boat_live_odds.py`, `scripts/test_boat_live_odds.mjs`, `scripts/check_boat_browser.py`
  - JRA: `scripts/jra/live_odds.py`, `jra/live-odds.mjs`, `jra/app.js`, `jra/index.html`, `scripts/jra/test_live_odds.py`, `scripts/jra/test_live_odds.mjs`
- **検証結果**:
  - `boatrace/`・`jra/` 内の旧「3分前」文言ゼロ確認、`node --check` 全JS/MJS 合格、`check_web_size.py` 合格
  - Node 全単体テスト・Python 全単体テスト・Playwright 390px モバイルブラウザ回帰テストすべて合格、保護ファイル変更ゼロ
  - 稼働中の `boat-odds.yml` 監視ジョブを4分前版へ即時切替え、締切約4分前（`lead_sec ≈ 230–240s`）での実配信を確認
- **次担当への引き継ぎ・注意点**:
  - BOATRATE v7 シャドウ検証期間（`2026-12-22`〜`2027-01-20` JST）継続中につき、`scripts/shadow/v7-*` および予測モデルコードは変更禁止。

### 2026-12-22 12:03 JST | Gemini (Antigravity) | コミット `21da849`（ベース `dd3b7a3`）
- **担当範囲**: JRA（TURFRATE）の締切3分前オッズ収集（`jra-odds.yml`・`scripts/jra/live_odds.py`）に、BOATRATE同様の GitHub Actions cron 欠落対策とレート制限保護を実装。`workflow_run`（`JRA autonomous pipeline and Pages` / `JRA race-day weights` 完了時）起動＋毎時バックアップ cron（08:07〜16:07 JST）＋3ジョブ連続リレー（`5.2h × 3 = 15.6h`）、失敗・発売終了レースの30秒バックオフ＆最大3回打ち切り（1秒連打による `jra._RATE_BLOCKED` 抑止）、`git push` リベース再試行、6時前／非開催日／完了時の即終了と残ウィンドウ自動スキップを追加。
- **主な変更ファイル**:
  - `.github/workflows/jra-odds.yml`
  - `scripts/jra/live_odds.py`
  - `scripts/jra/test_live_odds.py`
- **検証結果**:
  - `jra-odds.yml` YAML + `bash -n` 合格（3ジョブ `window1/window2/window3`）
  - Python 単体テスト（`scripts/jra` 36件・`scripts/test_boat_live_odds.py`・`scripts/shadow` 26件）および Node 単体テスト全件合格、`check_web_size.py` 合格、保護ファイル変更ゼロ
  - Actions `jra-odds.yml` 手動起動で `window1` 正常終了＆`finished=true` による `window2/window3` 自動スキップを確認
- **次担当への引き継ぎ・注意点**:
  - 次の週末・祝日JRA開催日に、`workflow_run` 起動から 1R〜12R の実 T-3m オッズが `jra-odds` ブランチへ連続配信されることを確認すること。
  - BOATRATE v7 シャドウ検証期間（`2026-12-22`〜`2027-01-20` JST）継続中につき、`scripts/shadow/v7-*` および予測モデルコードは変更禁止。

### 2026-12-22 11:52 JST | Gemini (Antigravity) | コミット `dd3b7a3`（ベース `200edc2`）
- **担当範囲**: GitHub Actions の `schedule:` cron 欠落により `boat-odds.yml`（08:13 / 11:13 JST）が起動せず午前レースのオッズが未配信となった障害を修正。`workflow_run` 起動＋毎時バックアップ cron＋3ジョブ連続リレー（`5.2h × 3 = 15.6h`）および失敗レースのバックオフ／push再試行を追加。
- **主な変更ファイル**:
  - `.github/workflows/boat-odds.yml`
  - `scripts/boat_live_odds.py`
  - `scripts/test_boat_live_odds.py`
- **検証結果**:
  - Workflow YAML + `bash -n` 合格、Python・Node 単体テスト全件合格、`check_web_size.py` 合格、保護ファイル変更ゼロ。
  - 公開後、`boat-odds.yml` 実起動および `boat-odds` ブランチ `odds.json` への締切3分前実オッズ配信を確認。
- **次担当への引き継ぎ・注意点**:
  - GitHub Actions 無料枠の `schedule:` cron は数時間欠落することが実測確認された（2026-12-22 09:49〜11:47 JST で全リポジトリの定期cron発火ゼロ）。週末の JRA 開催前に `.github/workflows/jra-odds.yml` も同様に `workflow_run`（`JRA autonomous pipeline and Pages` 完了時）＋2〜3ジョブ連続リレー＋高頻度バックアップ cron へ強化することを推奨。

### 2026-12-22 09:15 JST | Antigravity | コミット `200edc2`（ベース `0e53679`）
- **担当範囲**: TURFRATE（JRA：`jra/`）に公式3連単オッズの締切約3分前（T-3分）自動収集・配信基盤（`jra-odds` orphan ブランチ）と、EVトップ60抽出＋余剰・重複0点の厳密フォーメーション変換UI（IPAT／マークカード対応）を実装（予測特徴量へは一切不使用、TURFRATE v3・凍結モデル・`boatrace/`・`scripts/shadow/` 無変更）。
- **主な変更ファイル**:
  - バックエンド・Actions: `scripts/jra/live_odds.py`, `.github/workflows/jra-odds.yml`, `.github/workflows/daily-pipeline.yml`, orphan ブランチ `jra-odds`（`odds.json`＋`odds/{rid}.json`、18頭フルゲート1R約10.7 KiB gzip・全36Rでも各ファイル gzip < 500 KiB 厳守）
  - フロントエンド: `jra/public-version.mjs`, `jra/live-odds.mjs`, `jra/app.js`, `jra/index.html`, `jra/style.css`
  - テスト: `scripts/jra/test_live_odds.py`, `scripts/jra/test_live_odds.mjs`
- **検証結果**:
  - JRA公式実測検証: `www.jra.go.jp/robots.txt`（`Disallow:` 空）確認、`pw15oli00/6D`→`pw15orl`→`pw158ou` で 2026-12-20 全36Rリンク発見および16頭（3,276/3,360有効・票数なし除外）・18頭フルゲート（4,896/4,896）・取消あり15頭（2番取消検出・2,730/2,730）のパーサ実測合格
  - 構文・サイズ・YAML: `node --check` 全JS/MJS 合格、Workflow YAML + `bash -n` 合格、`check_web_size.py`（チェックアウト・`.work/pages-check` 両方）合格
  - 単体テスト: Node 49/49 pass（18頭ランダム100試行・`1-2.3.4-4.5.6`自己除外統合・2桁馬番・実TURFRATE v3 18頭エンドツーエンドの厳密フォーメーション不変条件含む）、Python 101/101 OK（`scripts` 40 / `scripts/jra` 35 / `scripts/shadow` 26）
  - 厳密パリティ (`< 1e-9`): JRA 12条件 30,270比較 最大誤差 `4.99e-13`、BOAT v6 250件・v7 251件 最大誤差 `4.44e-15`
  - モバイルUI・ブラウザ回帰: JRA 390px・320px とも18頭立てモックオッズで厳密フォーメーション60点→12組・展開/閉鎖DOM解放・TOP20/40/60・EV≥1.0・EV順リスト・通信障害フォールバック・横はみ出しゼロ（`390/390`, `320/320`）合格；`check_boat_browser.py`（390px: 通常443.6 KiB / `#compare` 499.6 KiB・障害注入4種）合格
  - メモリ回帰: `check_mobile_memory.py` 合格（24場巡回後 JSヒープ `3.832 → 5.961 MiB`、BOAT/JRA実績DOM解放維持、`11f7ea34` 退行ゼロ）
  - 保護ファイル（`index.html`, `eva/`, `boatrace/`, `jra/race-model.mjs`, `jra/frozen/`, `scripts/shadow/`）変更ゼロ
- **次担当への引き継ぎ・注意点**:
  - JRA開催日（土日および祝日変則開催）に `.github/workflows/jra-odds.yml` が `jra-odds` ブランチへ `odds.json` と `odds/{rid}.json` を自動配信する。週末開催時に実レース T-3m 取得ログとフロント表示を確認すること。
  - BOATRATE v7 シャドウ検証期間（`2026-12-22`〜`2027-01-20` JST）継続中につき、`scripts/shadow/v7-*` および予測モデルコードは変更禁止。

### 2026-12-22 08:05 JST | Gemini (Antigravity) | コミット `0e53679`（ベース `763fe45`）
- **担当範囲**: BOATRATE に公式3連単オッズの締切3分前（T-3分）自動収集・配信基盤と、予測確率×3分前オッズの期待値（EV）トップ10表示 UI を実装（予測特徴量へは一切使用せず、v6/v7モデルおよび凍結ピン無変更）。
- **主な変更ファイル**:
  - バックエンド・Actions: `scripts/boat_live_odds.py`, `.github/workflows/boat-odds.yml`, `.github/workflows/daily-pipeline.yml`, orphan ブランチ `boat-odds`（`odds.json`）
  - フロントエンド: `boatrace/live-odds.mjs`, `boatrace/public-version.mjs`, `boatrace/app.js`, `boatrace/index.html`, `boatrace/style.css`
  - テスト: `scripts/test_boat_live_odds.py`, `scripts/test_boat_live_odds.mjs`, `scripts/check_boat_browser.py`
- **検証結果**:
  - `node --check` 全JS/MJS 合格、Workflow YAML + `bash -n` 合格、`check_web_size.py`（チェックアウト・`.work/pages-check` 両方）合格
  - Node 単体テスト 42/42 pass、Python 単体テスト 96/96 OK（`scripts` 40 / `scripts/jra` 30 / `scripts/shadow` 26）
  - 実データパリティ: v6 250件・v7 251件とも全120通り最大誤差 `4.44e-15`（`< 1e-9`）
  - `check_boat_browser.py`（390px・320px）合格: `#compare` EVトップ10降順表示・横はみ出しゼロ確認、自サイト転送量 `#compare` 499.6 KiB / 通常起動 443.6 KiB gzip、通信障害注入4種すべて合格
  - `check_mobile_memory.py` 合格: 24場巡回後 JSヒープ `3.832 → 5.961 MiB`（`11f7ea34` 最適化維持）、BOAT/JRA 実績DOM解放維持
  - 保護ファイル（`index.html`, `eva/`, `jra/`, `boatrace/race-model.mjs`, `boatrace/ratings.mjs`, `boatrace/frozen/`, `scripts/shadow/`）変更ゼロ
- **次担当への引き継ぎ・注意点**:
  - Codex 側で JRA（`jra/`）向けに同等の「締切3分前オッズ自動取得＋EVトップ60 厳密フォーメーション表示」を独立実装予定。`boatrace/` や `boat-odds` には触れず、`jra-odds` ブランチ・`.github/workflows/jra-odds.yml` として分離すること。
  - v7 シャドウ検証期間（`2026-12-22`〜`2027-01-20` JST）開始中につき、`scripts/shadow/v7-*` および予測モデルコードは絶対に変更しないこと。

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
