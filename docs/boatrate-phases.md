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

v7は以下のコマンドで別ディレクトリに生成する。B単独のPRE混在は学習用の半数に適用する。モーターは場と番号で区別し、85日超の休止でリセットする。トラッカーは確認済みの交換日一覧を渡せる。公式24場の交換日一覧を自動取得する処理は未接続。

```bash
OPENBLAS_NUM_THREADS=1 python scripts/train_models.py --v7 \
  --db .work/boatrace_history.sqlite --work .work/boatrate-v7 \
  --champion-eval boatrace/data/model_eval.json
python scripts/verify_boat_real_parity.py --work .work/real-parity \
  --model .work/boatrate-v7/model_params.json
sha256sum boatrace/data/model_params.json .work/boatrate-v7/model_params.json
```

採用判定前に `start`、`end`、時差付きの `registered_at`、`champion_sha256`、`candidate_sha256` を含むJSONをコミットし、開始日より前に両モデルと期間の固定を証明できる公開履歴を残す。未接触の30日以上で、公式B取得時刻を証明できるPREを3,500件以上、締切前のB・Pを確認できるLIVEを500件以上確保する。v6は有効な展示が3艇未満のとき出走表予想を使う。

```bash
python scripts/evaluate_boat_v7.py --db .work/boatrace_history.sqlite \
  --protocol .work/boatrate-v7/protocol.json \
  --champion boatrace/data/model_params.json \
  --candidate .work/boatrate-v7/model_params.json
```

判定はPREの3連単LogLoss差の95%上限が0未満、連対ECEが1.2%以下、3連対ECEが1.5%以下。LIVEはLogLoss・単勝Top1・3連単Top15の点推定がいずれも劣化しないことを要求する。昇格の可否は候補の診断用レポートと区別する。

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
