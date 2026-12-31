# BOATRATEの実装と検証

基準コミットは `34207e765ac974070c5da9652fb3bdd769a47941`。標準予想実績と既存シャドウ記録の取得時刻や過去の予想は変更しない。従来の固定比較ではv6の推論ファイルと番組表級別の扱いを保存している。

## 再現コマンド

```bash
node --test scripts/test_*.mjs
python -m unittest discover -s scripts -p 'test_*.py'
python -m unittest discover -s scripts/shadow
python scripts/check_web_size.py
python scripts/verify_boat_real_parity.py --work .work/real-parity
```

実レースは2026年12月20日のBoatrace Open APIの固定コミットから取得する。完全展示50件と、異なる実レース50件の展示を2・3・4・5艇にマスクしたケースを使う。実測展示の欠測実態や的中率の評価には使用しない。照合対象は120通り、30通りの2連単、6艇の1着・連対・3連対確率。

## 訓練と前向き評価

v6の日次評価は日付が変わるたびに、前日までの公式Kで履歴を更新する。独立評価は30日窓で全体3,500件以上、学習・候補選定との重複を除いて公式Bで検証可能なPREが1,500件以上。LIVEは締切前に取得した展示3艇以上が500件に届いた時点で厳格に判定する。それまでは件数と差を監視する。

v7は公式Bの場日単位で、番組表の全ユニーク機番の50%以上が2連対率0.0に変わった日を交換日と判定する。個別機番の補助判定は既知10走以上・14日以上の間隔・0.0。任意の `scripts/boat_motor_exchanges.json`（例 `{"01":["2027-06-01"]}`）で公式に確認済みの日付を上書きできる。学習ではPREの半数に公式B単独、全体の10%にモーター情報欠損を再現する。数値計算はfloat64、木の入力は `2^20` の固定小数点境界をPythonとJavaScriptで共有する。

```bash
OPENBLAS_NUM_THREADS=1 python scripts/train_models.py --v7 \
  --db .work/boatrace_history.sqlite --work .work/boatrate-v7
python scripts/verify_boat_real_parity.py --work .work/real-parity \
  --model scripts/shadow/v7-model.json
```

`scripts/shadow/v7-protocol.json` は2026年12月22日〜2027年1月20日（JST）の30日間と、v7モデル・推論コードのSHA-256を固定する。公開版のv6とv7を同じ入力で予測し、各日のv6識別子も保存する。PREは公式Bのみを締切10分前まで、LIVEは公式Bと直前情報を照合して展示3艇以上の場合に締切2分前まで取得する。PRE・LIVEを別々に保存し、Actionsアーティファクトのサーバー記録時刻が締切条件を過ぎたものは集計から除外する。記録は、オッズ収集の待機ジョブ（`boat-odds.yml`）の中で動く `scripts/shadow/pace.py` が、日本時間 08:12〜22:32 の20分おき（最大で1日44回。最終レースの締切2分前まで）に起動する。GitHubの定期実行は1日39回の設定に対して3〜4回しか動かないため、予備として残す。B1/B4のアーカイブは従来のキーで保持する。

```bash
python scripts/shadow/capture.py boatrace --v7
python scripts/shadow/evaluate_v7.py --db .work/boatrace_history.sqlite \
  --ledger paired-ledger.jsonl.gz
```

開始日前に期間・候補を含むコミットをmainへ反映できなければ、新しい未接触の連続30日を先に固定する。昇格の必要条件はPRE 3,500件以上、LIVE 500件以上、PREの3連単LogLoss差の95%上限が0未満、連対ECEが1.2%以下、3連対ECEが1.5%以下。確率評価だけが改善した場合は `hold_probability_only`。LIVEや他の指標の悪化も保留する。データ・検証・公開の権限は分け、集計が合格してもモデルの入れ替えは審査後に行う。モデルを入れ替えたら、期待値（EV）の係数も決め直す（[競艇の期待値の計算](boat-odds-ev.md)）。旧 `scripts/evaluate_boat_v7.py` はSQLite再現用。

日次の同一スキーマ更新ではPREで3連単LogLossの点推定非劣化、単勝LogLoss差+0.0005以下、較正の各上限を確認する。24場の直近30日診断は検証タブとJob Summaryで確認できる。1Cは予測時の進入と確定進入が一致したレースのみ。場の3連単LogLossは、両窓60件以上のとき前回公開評価から+0.10以上を警戒とする。風・波などの警戒バッジは、前向きデータで過信が確認された条件をモデルに明記した場合に表示する。

## 調子補正（v6の予想に重ねる層）

v6の120通りの予想を、1着・2着・3着の順に分けて計算し直す層です。v6のモデル、推論コード、固定ファイルは変えていません。画面では「v6＋調子補正」と表示します。その上に、次の節の長期データの予想を混ぜています。

| 役割 | ファイル |
|---|---|
| 前日までの「調子」を作る（毎晩、標準ライブラリのみ、約10秒） | `scripts/boat_form.py` → `boatrace/data/form_state.json` |
| 補正の計算（ブラウザと一覧） | `boatrace/refine.mjs`、`scripts/forecast_boat.mjs` |
| 補正の計算（Pythonの基準実装） | `scripts/boat_refine.py` |
| 係数と、長期データの予想を混ぜる重みを決める（手動） | `scripts/fit_boat_refine.py` → `boatrace/data/refine_params.json` |

- **使う値**: 調子14項目（選手・モーター・ボート・今節の、展示タイムの差と、予想より勝てているか・着に入れているか）、出走表の13項目（体重・勝率・級別・平均ST・モーターなど）、展示後の3項目（展示タイム・展示ST・チルト）。どれもレース内の平均との差で見ます。
- **計算**: 2着・3着の係数を決め直し、上の値の重みを足し、小さな木（深さ4・葉12まで）を重ねます。木の入力・しきい値・葉はすべて整数で、PythonとJavaScriptが必ず同じ枝に入ります。
- **外れる条件**: 次のどれかに当てはまるレースは、自動で補正なしのv6になります。`refine_params.json` の `base_version` が公開中のモデルの `version` と違う。`form_state.json` と `racer_features.json` の `as_of` が違う。調子の最終日がレースの日より前でない。一覧と詳細画面の片方だけに補正が入っているときは、一覧に注意が出ます。
- **配信**: 当日の調子は、選んだ開催場の `data/venues/<場>-<hash>.json` の `form` に入れます。過去の日付や選手の入れ替えなどで全選手データを読むときだけ、`form_state.json` を全部読みます。

### 確かめた結果

係数は2026年11月6日までのレースだけで決め、11月7日〜12月26日の7,333レースで公開中のv6と比べました。かっこ内は差の95%区間（開催日単位の再標本化）です。

| | 出走表・v6 | 出走表・補正後 | 展示後・v6 | 展示後・補正後 |
|---|---:|---:|---:|---:|
| 3連単LogLoss | 3.7259 | 3.6824（−0.049〜−0.037） | 3.7018 | 3.6642（−0.043〜−0.032） |
| TOP15的中率 | 64.6% | 65.7%（+0.7〜+1.6pt） | 65.0% | 65.8%（+0.1〜+1.4pt） |
| TOP10的中率 | 53.6% | 55.4%（+1.2〜+2.4pt） | 54.4% | 55.3%（+0.2〜+1.5pt） |
| TOP5的中率 | 36.9% | 38.1%（+0.5〜+1.8pt） | 37.6% | 38.5%（+0.3〜+1.6pt） |
| 1着的中率 | 59.4% | 59.9%（+0.1〜+1.1pt） | 59.8% | 60.1%（−0.1〜+0.8pt） |
| 確率のずれ（ECE）1着 | 0.45% | 0.52% | 0.40% | 0.46% |
| 確率のずれ（ECE）2着以内 | 0.79% | 0.59% | 0.84% | 0.33% |
| 確率のずれ（ECE）3着以内 | 1.16% | 0.51% | 1.15% | 0.43% |

- 使う項目や木の大きさは11月6日までのデータだけで選びました。ただし、この50日間はそれより前の別の比較で一度見ています。
- 配信用に数値の形式を小さくしたので、同じ設定で2回測っています。差は小数第4位でした（出走表のLogLossで3.6822と3.6824）。表は公開した形式の値です。
- まったく使っていなかった12月27日・28日は、その朝に公開された番組表とモデルに、係数を11月6日までで決めた補正を重ねました。展示後の361レースで、LogLossは3.7216→3.6697（レース単位の95%区間 −0.084〜−0.022）、TOP15は61.8%→62.9%です。
- 公開APIの値（体重・平均ST・3連対率）がないレースでも、補正したほうが良い結果でした。同じ期間の1つおきの3,667レースで、LogLossは3.7412→3.7203（−0.031〜−0.011）、TOP15は63.8%→64.3%（−0.5〜+1.3pt）です。
- 1着の確率のずれは少し増えました。
- 公開用の係数は、確かめたあとに12月26日までの全レースで決め直したものです。

### 係数を作り直すとき

モデルの `version` を変えたとき、項目を変えたとき、データが数か月たまったときに作り直します。24か月分の履歴（`.work/boatrace_history.sqlite`）と `lightgbm` が必要で、4コアで30分ほどかかります。

```bash
OPENBLAS_NUM_THREADS=2 python scripts/fit_boat_refine.py --db .work/boatrace_history.sqlite \
  --work .work/refine --check 2027-02-01 --output .work/refine/refine_params.json \
  --long .work/long/a.npz .work/long/c.npz --live boatrace/data/long_live.json --long-model scripts/boat_long_model.json.gz
```

- 混ぜる重みも一緒に決めるので、長期データの予想（`--long`）と展示後補正の木（`--live`）も要ります。作り方は次の2節にあります。

- 補正の元になるv6の予想は、そのレースを学習に使っていないモデルで作り直します。`fit_boat_refine.py` の `BLOCKS` に、学習と予想の期間が書いてあります。履歴は24か月分しか残らないので、流す前に手元の履歴の範囲へ合わせます。
- `--check` の日より前のレースだけで係数を決め、その日からのレースで公開中のモデルと比べます。悪くなっていれば `boatrace/data/` へ置かないでください。
- 置き換えたら、`verify_boat_real_parity.py`、`test_boat_refine.py`、`check_boat_browser.py` を流し、`boatrace/index.html` の「合計確率と過去の的中率を比べる」の表と、上の表の数字を直します。検証タブの表は `refine_params.json` の `check` から自動で出ます。
- v7の前向き検証は、補正なしのv6とv7を比べています。v7へ替えるか決めるときは、公開中の予想（v6＋調子補正＋長期データの予想）とも比べ、v7の予想で係数を作り直してから替えてください。

## 長期データの予想（調子補正のあとに混ぜる層）

公式サイトの長い期間の成績で学んだ、v6とは別の予想です。当日の出走表だけから、展示の前に120通りの確率を出します。画面では「＋長期」と表示します。

| 役割 | ファイル |
|---|---|
| 入力の計算と予想（学習と毎日の計算で同じコード） | `scripts/boat_long.py` |
| 学習済みの係数 | `scripts/boat_long_model.json.gz` |
| 毎日の予想（夜の処理の最後、`scripts/today_card.py` から。約20秒） | `boatrace/data/long_forecast.json` |
| 混ぜる計算 | `boatrace/refine.mjs` の `mix`、`scripts/boat_refine.py` の `mix` |
| 学習（手動） | 木は `scripts/fit_boat_long.py`、ネットは `scripts/fit_boat_net.py` |

- **入力**: 出走表の値と、前日までの直近725日の成績・公表済み期別成績から作った約204項目です（v2）。v1の約110項目に加え、①2014〜2015年固定の場×コース別期待着順から算出した1/2/3着別の残差とボート交換世代リセット、②期別ファイルの3着数・4期減衰コース成績・前期差・地元水面フラグ（既存 `fan` テーブルのみで完結）、③コース×選手の決まり手傾向・場別決まり手傾向・内隣/1CとのST/展示/F持ち比較・今節得点推移・進入不確実性エントロピー、④前日までの結果のみで日次更新する相手補正Plackett-Luce Elo（選手・コース帯・モーター）を含みます。725日窓は、サイトが持つ24か月の履歴だけで毎日計算できるようにするためです。
- **計算**: まず進入コース分布（上位6通り）と事前決まり手確率（逃げ・差し・まくり・まくり差し）を予想し、次に1着・2着・3着を順に予想します。各段は、線形の式に性質の異なる2本のLightGBM木（通常木340本×0.55＋Extra-Trees 340本×0.45、学習時は半減期4年の近時重み付き）を重ね、確率3%以上の進入パターンで周辺化します。
- **ネット（v3で追加）**: 同じ入力を、6艇を一度に見比べる小さなネット（約32万個の数値）でも計算します。木の予想とネットの予想を、確率の対数で半分ずつ平均した値が、公開する長期データの予想です。単独の成績は木と同じくらいですが、外し方が違うので、平均すると良くなります。夜の処理では `numpy` だけで計算し、ネットをブラウザへは送りません。学習済みの数値は木と同じ `scripts/boat_long_model.json.gz` の `net` にあり、識別子は両方をまとめて1つです。
- **混ぜ方**: 1着・2着・3着の段ごとに、2つの予想の確率の対数へ重みを掛けて足します。重みは出走表用、展示後用、展示タイムで直した予想用の3組です。
- **外れる条件**: 次のどれかに当てはまるレースは、混ぜずに「v6＋調子補正」になります。日付・成績の最終日・モデルの識別子（`refine_params.json` の `long.model`）が合わない。6艇の選手が番組表と違う。画面で進入コースを手で変えた。朝の処理は履歴を持たないので、夜の処理で番組表が出ていなかった日は長期データの予想がない。
- **配信**: `form` と同じように、選んだ開催場の `data/venues/<場>-<hash>.json` の `long` に入れます。ブラウザへの配信形式（`long_forecast.json` v1）は変えていません。

### 長期データの予想を確かめた結果

v2の設計と特徴量選択は2026年上半期（2026年1月1日〜6月30日・26,959R）の検証で固定し、未接触の後半6か月（2026年7月1日〜12月28日・27,258R・181開催日）で単独比較を1回だけ行いました。長期モデル単体で、v1比 3連単LogLoss `3.69439 → 3.68575`（差の95%区間 −0.01049〜−0.00670）、1着的中率 `58.40% → 58.63%`（+0.04〜+0.43pt）、TOP15 `64.94% → 65.28%`（+0.09〜+0.60pt）、1着ECE `0.18% → 0.16%` でした。

BOATRATE本体への組み込み確認（v3: 木とネットの平均＋展示タイムの小さな補正）では、学習も重みも2026年11月6日までのレースだけで決め、11月7日〜12月26日の7,333レースで比べました。かっこ内は「v6＋調子補正」からの差の95%区間（開催日単位の再標本化）です。この期間は設計の検討でも見ているため、初めて見る期間での最後の確認は2027年1月21日以降のレースで行います。

| | 出走表・混ぜる前 | 出走表・混ぜた後（v3） | 展示後・混ぜる前 | 展示後・混ぜた後（v3） |
|---|---:|---:|---:|---:|
| 3連単LogLoss | 3.6824 | 3.6461（−0.042〜−0.031） | 3.6642 | 3.6362 |
| TOP15的中率 | 65.7% | 66.3%（−0.0〜+1.2pt） | 65.8% | 66.5% |
| 1着的中率 | 59.9% | 60.2% | 60.1% | 60.5% |
| 確率のずれ（ECE）1着 | 0.52% | 0.37% | 0.46% | 0.39% |

- 直前まで公開していたv2と同じ7,333レースで比べると、3連単LogLossは出走表で−0.0085（−0.0114〜−0.0056）、展示後で−0.0095（−0.0116〜−0.0074）です。TOP15は出走表で+0.14pt（−0.23〜+0.49）、展示後で+0.25pt（−0.05〜+0.54）で、この件数では偶然の範囲を抜けていません。
- ネットを加える効果は、2022〜2025年を1年ずつ区切って、その年より前のレースだけで学んだ形でも確かめました。209,749レースで、長期データの予想だけを比べた3連単LogLossは−0.0128（−0.0134〜−0.0121）、47か月すべてで改善しました。
- 補正なしのv6と比べると、3連単LogLossは出走表で `3.7259 → 3.6461`、展示後で `3.7018 → 3.6362`、TOP15は出走表で `64.6% → 66.3%`（+1.1〜+2.4pt）、展示後で `65.0% → 66.5%`（+0.8〜+2.2pt）です。
- 公開用のモデル（`scripts/boat_long_model.json.gz`、約3.09 MB gzip）は2026年12月28日までの全レースで学習したものです。木の部分はv2から変えていません。

### 長期データの予想を作り直すとき

学習には、公式サイトの全期間のデータベースが要ります。非公開リポジトリ `boatrace-archive` の README の手順で作ります（公式データの複製なので、公開の場所には置きません）。`lightgbm`・`scipy`・`numpy` が必要です。GitHub Actions では流しません。

```bash
A=boatrace.sqlite; W=.work/long; F=2016-01-01
# 進入の予想と、年ごとの入力（一度作れば使い回せる）
python scripts/fit_boat_long.py $A $W entry --first 2020-01-01 --stop 2025-04-01
python scripts/fit_boat_long.py $A $W inputs --first $F
# 確かめるための予想: 学習に使っていない期間を予想する。a は重みを決める期間、c は確かめる期間（--check の日から）
python scripts/fit_boat_long.py $A $W fit --first $F --stop 2025-12-01 --output $W/a_trees.json.gz
python scripts/fit_boat_net.py $W --first $F --stop 2025-12-01 --model $W/a_trees.json.gz --output $W/a.json.gz
python scripts/fit_boat_long.py $A $W predict --first 2025-12-01 --stop 2027-02-01 --model $W/a.json.gz --output $W/a.npz
python scripts/fit_boat_long.py $A $W fit --first $F --stop 2027-02-01 --output $W/c_trees.json.gz
python scripts/fit_boat_net.py $W --first $F --stop 2027-02-01 --model $W/c_trees.json.gz --output $W/c.json.gz
python scripts/fit_boat_long.py $A $W predict --first 2027-02-01 --model $W/c.json.gz --output $W/c.npz
# 公開するモデル: 全部のレースで学ぶ。--stop は最後のレースの翌日
python scripts/fit_boat_long.py $A $W fit --first $F --output $W/all.json.gz
python scripts/fit_boat_net.py $W --first $F --stop 2027-12-29 --model $W/all.json.gz --output scripts/boat_long_model.json.gz
# 混ぜる重みと、公開中の予想との比較（--live に展示補正の木を渡す）
python scripts/fit_boat_refine.py --db .work/boatrace_history.sqlite --work .work/refine --check 2027-02-01 \
  --long $W/a.npz $W/c.npz --live boatrace/data/long_live.json --long-model scripts/boat_long_model.json.gz \
  --output .work/refine/refine_params.json
```

4コア・メモリ15 GBの機械で、入力の計算に約15分、`fit` 1回に約25〜30分（`--ckpt` / `--prep-bins` / `--max-sec` で段ごとに再開可能）、`fit_boat_refine.py` に約25分かかります。夜の処理での当日計算は18場開催（216R）で約44秒です。

- **学ぶ期間と近時重み**: 2016年から（587,633R）を使い、学習時の各レースに半減期4年（1,460日）の指数重みを付けています。1枠勝率の長期上昇（2016年50.8%→2019年以降約55〜56%）に追従しつつ、長期サンプル数を保ちます。
- **モデル構成**: 各段で通常GBDT（葉63・深さ8・340本・重み0.55）と Extra-Trees GBDT（葉31・深さ6・340本・重み0.45）を組み合わせます。
- **ネットの学習**: `fit_boat_net.py` だけは JAX（CPU版）が要ります。4コアで1回約20分です。毎日の処理と試験では使いません。学習の回数（12周）は2022年だけで選び、2023〜2025年で確かめました。
- 新しいモデルを `main` に入れると、次の夜の処理まで識別子が合わず、その日の残りは「＋長期」が外れます。最終レースの締切後、夜の処理の前に入れてください。
- モデルのファイル（`scripts/boat_long_model.json.gz`）と `refine_params.json` は必ず一緒に置き換えます。識別子が合わない間は、長期データの予想を混ぜません。
- 入力の計算（`boat_long.py`）を変えたら、`inputs` からやり直します。`WINDOW` を伸ばすときは、サイトの履歴が同じ長さだけ必要です。

## 展示タイムで長期データの予想を直す層（v3 案A'・2027年2月下旬公開予定）

長期データの予想は前の晩に作るので、展示タイムを知りません。展示タイムが4艇以上そろったら、混ぜる直前に小さな木（`long_live.json`）で長期データの予想（v3・木とネットの平均）を直接直し、専用の重み（`refine_params.json` の `long.seen`）で混ぜます。直したときは、画面の表示が「＋長期（展示で補正）」になります。

> **公開時期の制約**: v7 の前向き検証（`2026-12-22`〜`2027-01-20`）と、v3 の最後の確認（`2027-01-21` 以降の 5,200R、`docs/boatrate-final-check.md`）を完了するまで `main` へは入れません。準備ブランチ（`feat/boat-long-live-v3`）上の `boatrace/data/refine_params.json` は `2026-12-22` 未満のデータのみで作った検証用係数（`fitted_until: 2026-12-21`）であり、2027年2月下旬の公開直前に最新履歴で作り直してからマージします。

| 役割 | ファイル |
|---|---|
| 選手・モーター・今節の展示の癖と、予想した進入（毎晩） | `scripts/boat_long.py` → `long_forecast.json` の各レースの `exh` |
| 木（全レース共通、267本 `[147, 58, 62]`、ID `83defc0591839b5e`、gzip約9.4 KiB） | `boatrace/data/long_live.json` |
| 直す計算 | `boatrace/refine.mjs` の `longAfterExhibition`、`scripts/boat_refine.py` の `with_exhibition` |
| 木の学習（手動） | `scripts/fit_boat_live.py`（土台は `fit_boat_long.py --half`＋`fit_boat_net.py --half`） |

- **計算**: 展示タイムをレース内の平均・枠・選手とモーターの癖・隣の艇と比べ、1着・2着・3着の段ごとに確率を直します。入力・しきい値・葉はすべて整数です。混ぜる重みは、直した予想で別に決めた `refine_params.json` の `long.seen` を使います。
- **`exh` の形**: 6艇分の整数を4行（選手・モーター・今節の癖は1/1000単位、予想した進入は0〜5）。`version` は1のままで、`exh` がないファイルも今までどおり読めます。
- **配信**: 木（`long_live.json`、gzip 9.36 KiB）は、展示タイムが4艇以上そろったレースを開いたときに一度だけ遅延取得します。初回の通信には入りません。`refine_params.json` から旧 `long.exhibit` を外すことで約 −1.05 KiB 減るため、`exh`（1場あたり約 +0.54 KiB）と JS 差分（+0.42 KiB）を含めても初回通信量は v3 とほぼ同等以下（18場開催で通常起動 574.8 KiB / `#compare` 674.0 KiB、上限 722 KiB）に収まります。
- **外れる条件**: 次のどれかに当てはまると、前の晩の予想をそのまま混ぜます。展示タイムが3艇以下。`exh` がない。木を読めない。木の `id` が `refine_params.json` の `long.trees` と違う。
- `long_live.json` と `refine_params.json` は必ず一緒に置き換えます。

### 確かめた結果（v3 土台・2期間再現検証）

木は v3（木＋ネット平均）の学習外予想（2016〜2024年の半分 240,110R で学習、2025年1〜11月の 48,942R で停止）から直接学習しました。評価には `2026-12-22` 以降を一切使わず、重み・補正も各評価期間より前だけで学習した2期間分割（期間1: `2026-04-01`〜`08-15`・19,685R、期間2: `2026-08-16`〜`12-21`・18,968R、合算 38,653R・259日）と直近45日（`2026-11-07`〜`12-21`・6,554R）で比較しました。かっこ内は開催日単位の再標本化による95%区間です。なお、どちらも過去の設計で見た期間のため、未使用期間での確認ではありません。

| 展示後（合算 38,653R・259日） | 基準1（v3 展示補正なし） | 基準2（v3 1手本再現） | 案A'（v3 再学習 `long_live.json`） | 基準2からの差（95%区間） |
|---|---:|---:|---:|---:|
| 3連単LogLoss | 3.66465 | 3.66272 | **3.66080** | **−0.00192（−0.00258〜−0.00126）** |
| 期間1（19,685R）LogLoss | 3.65429 | 3.65258 | **3.65105** | **−0.00153（−0.00249〜−0.00058）** |
| 期間2（18,968R）LogLoss | 3.67541 | 3.67324 | **3.67091** | **−0.00233（−0.00325〜−0.00143）** |
| TOP15的中率 | 65.75% | 65.83% | 65.81% | −0.02pt（−0.20〜+0.15pt） |
| TOP5的中率 | 37.64% | 37.73% | 37.75% | +0.02pt（−0.19〜+0.23pt） |
| 1着的中率 | 58.78% | 58.77% | 58.73% | −0.04pt（−0.19〜+0.11pt） |
| ECE（1着 / 2着以内 / 3着以内） | 0.26 / 0.25 / 0.23% | 0.26 / 0.25 / 0.22% | 0.26 / 0.22 / 0.23% | 悪化なし（±0.03pt以内） |

- 直近6,554R（`2026-11-07`〜`12-21`、`BLOCKS[4]` 修正済み `refine_params.json` の `check`）では、展示後の3連単LogLossは v6単独 `3.71889` → 展示補正なし `3.65741` → 案A' `3.65144`（展示補正単体 **−0.00597 [−0.00809〜−0.00366]**）、TOP15 `64.63% → 66.01% → 66.25%`、1着ECE `0.457%` です。
- 案A' の上に旧 `exhibit`（20本×3段）を重ねる案B' は合算 +0.00006（[+0.000001, +0.000124]）悪化のため不採用、単一式へまとめる案C0'（3.66120）も案A' に届きませんでした。
- `fit_boat_refine.py` の `BLOCKS[4]`（旧 `2026-11-07` までの学習モデルで `2026-09-24` から予想していた約6週間の重なり）を `2026-09-24` へ修正済みです（重なり区間のv6生LogLoss楽観バイアスは PRE +0.00092 / LIVE +0.00053、最終混合後 6,554R への影響は −0.00002〜−0.00006）。

### 木を作り直すとき

長期モデルの作り方か、`exh` の値の作り方を変えたときに作り直します。`$A`・`$W`・`$F` は前の節と同じです。

```bash
# 半分のレースで木とネットを学び、残りの半分を予想する（--first と --stop は両方で同じにする）
python scripts/fit_boat_long.py $A $W fit --half --first $F --stop 2025-01-01 --output $W/half_trees.json.gz
python scripts/fit_boat_net.py $W --half --first $F --stop 2025-01-01 --model $W/half_trees.json.gz --output $W/half.json.gz
python scripts/fit_boat_long.py $A $W predict --half --first $F --stop 2025-01-01 --model $W/half.json.gz --output $W/half.npz
# 本数と大きさを決めるための、あとの期間の予想
python scripts/fit_boat_long.py $A $W fit --first $F --stop 2025-01-01 --output $W/s_trees.json.gz
python scripts/fit_boat_net.py $W --first $F --stop 2025-01-01 --model $W/s_trees.json.gz --output $W/s.json.gz
python scripts/fit_boat_long.py $A $W predict --first 2025-01-01 --stop 2025-12-01 --model $W/s.json.gz --output $W/s.npz
python scripts/fit_boat_live.py $W --fit $W/half.npz --stop $W/s.npz
```

そのあと、前の節の `fit_boat_refine.py` で重みを決め直します。重みを決める期間（`WEIGH` から）は、木の学習に入れないでください。2026年12月30日より前に作った `inputs_*.npz` には展示タイムが入っていないため、`inputs` からやり直すか `--archive $A` を指定します。

## 公開前と復旧時の確認

最近14日間の実績は `race-records` の `boatrace/index.json` で確認する。結果照合済み件数、予測対象の構成、取得率と欠測、TOP15的中率、同一レースの平均予測確率を確認する。安定版の同一レース予測が取得できる場合は開催日単位の比較を使う。取得障害などで比較不能な場合は自動判定を保留する。

```bash
git fetch origin race-records
git show FETCH_HEAD:boatrace/index.json | jq '
  .days[:14] | map({day, target, recorded: .official.recorded, graded: .official.graded,
  TOP15: .official.top15, expected_TOP15: .official.predicted_mass})
'
```

復旧はGitHubの直前安定コミットを取得し、変更セットとして次の整合するファイルを戻す。番組表と実績には当時の記録を残し、過去の予想を新モデルで差し替えない。

```bash
git restore --source "$BOAT_PREVIOUS_GOOD_SHA" -- \
  boatrace/data/model_params.json boatrace/data/model_eval.json \
  boatrace/data/eval_history.json boatrace/data/racer_features.json \
  boatrace/data/boatrace_data.json boatrace/data/local_affinity.json \
  boatrace/data/local_course_counts.json boatrace/data/program_scores.json \
  boatrace/data/today_races.json
python scripts/verify_boat_real_parity.py --work .work/rollback-parity
python scripts/check_web_size.py
git diff --check
```

調子補正の `form_state.json` は、`racer_features.json` と日付が合わなければ使われない。戻したSHAに同じファイルがあれば一緒に戻し、なければ次の夜の処理が作り直すまで補正なしのv6で動く。

過去の番組表を戻すと、当日分は取得待ちになる。旧モデルの履歴終端が当日より前で、公式Bが取得できる場合は新しい番組表と予想を対で生成する。復旧コミットのPagesワークフローで `scripts/deploy_pages.sh` が検証済みアーティファクトを配信する。同スクリプトを単体で実行するには、そのワークフローの認証と成果物が必要。

Chromiumで移動順、前付け、展示クリア、EVオッズ保持、世代不一致、日付跨ぎを再現する場合は、Playwrightを用意し、リポジトリ直下で実行する。

```bash
mkdir -p .work/pages-check
cp -a boatrace .work/pages-check/
bash scripts/stage_web_assets.sh .work/pages-check
PUBLIC_SITE=.work/pages-check node --test scripts/test_web_performance.mjs
python scripts/check_web_size.py --root .work/pages-check
python scripts/check_boat_browser.py --site .work/pages-check \
  --race-json .work/real-parity/20261220.json
```

## 今回のローカル検証

2024年12月6日〜2026年12月5日の保存済み公式履歴から109,108レースを抽出した。評価30日間は5,955レース。旧データ上で再学習したv6と開発中のv7を比較した。公開中のChampionとの前向き比較は未実施。

| モード | 再学習v6の3連単LogLoss | v7の3連単LogLoss | 再学習v6のTOP15 | v7のTOP15 |
|---|---:|---:|---:|---:|
| 出走表 | 3.75172 | 3.73106 | 63.83% | 64.67% |
| 展示を使用できる場合は反映 | 3.72832 | 3.71561 | 64.38% | 65.17% |

学習済みv7の250ケースで、全120買い目と周辺確率の最大差は `4.44e-15`。v7の係数はgzip 98,371バイト。レーティング入りの `racer_features.json` は別の書き出し試験でgzip 298,864バイトだった。会場別24ファイルの最大はgzip 40,475バイト。

Chromiumでは幅320px・390pxでヘッダー高105px。JSTの日付跨ぎ、世代不一致、展示進入と枠番の分離、背景更新後の展示クリアと手入力オッズ保持を確認した。320pxの再現には `check_boat_browser.py` に `--width 320` を追加する。

## 追加仕様の検証

追加仕様適用後の学習済みv7を、12月20日の実レース100件から作った完全展示・部分展示250ケースと、モーター情報欠損1ケースで検証した。全120買い目と周辺確率の最大差は `4.44e-15`。再書き出しした `racer_features.json` はgzip 300,889バイト。公開資産のファイル別上限チェックを通過した。

ChromiumでレースA→B→Aおよび再読込後のオッズ保持、検証タブを開いたときだけの評価JSON取得、シンプル・詳細切替、データ世代警告を確認した。条件付き再計算で欠場前の6艇を確定できない場合は、従来どおり予想を停止する。

## 統合ブランチでの追加強化（v7シャドウ監査と初期通信量削減）

- **LIVE直前情報の独立突合**: `scripts/shadow/v7_protocol.py` でLIVE対象レースに対し公式直前情報ページ（`boatrace.jp/owpc/pc/race/beforeinfo`）を低頻度で取得し、展示タイム（許容差0.005秒）および展示進入コースを突合する。結果（`matched` / `mismatch` / `unavailable`）、取得元、取得時刻をシャドウ台帳へ保存し、`evaluate_v7.py` で `mismatch` を集計から除外する。
- **初下ろし機フラグの台帳記録**: `v7_protocol.py` に公式Bベースのモーター交換判定（`motor_exchange_provenance`）を追加し、各カードの `motor_exchange_frames` / `motor_venue_reset` をシャドウ台帳へ保存する。`evaluate_v7.py` の `motor` リスク群はこのフラグで集計する。
- **深インと展示進入変更の分離**: `app.js` および `evaluate_v7.py` のリスク群で、1枠1コースかつ4〜6枠のいずれかが3コース以内に入るケースを `deep_in` として `course`（展示進入変更）から分離観測する。
- **標本不足時の詳細報告**: `evaluate_v7.py` がPRE・LIVEの不足件数と欠損時間帯（JST）を `shortfall` として出力し、Job Summaryへ記載する。
- **初期通信量の削減（当日出走選手サブセット配信）**: `scripts/stage_venues.py` が `boatrace_active.json` と `racer_features_active.json`（当日出走選手＋クイック選択選手のみ、行内容はフルJSONと完全一致）を生成し、初期表示と当日レース遷移ではサブセットのみを取得する。他タブ遷移・選手検索・過去日表示・プリセット・OCR・テキスト貼付時にフル名簿を遅延取得する。
- **検証結果**: Node 25件、Python 34件、Shadow 23件、`check_web_size`（リポジトリおよびステージ構成）、実レースパリティ（v6: 250ケース / v7: 251ケース、最大差 `4.44e-15`）、Playwright（390px・320px、ヘッダー高105px、エラー0件）を全通過。初回レース遷移までの自サイト資産通信量は **557.7 KiB gzip**（目標722 KiB以下を達成、変更前883.2 KiB・初期924 KiBから削減）。
