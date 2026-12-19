# BOATRATE / TURFRATE 前向き検証

基準は 9975eb0f94e9eaa156d9c86293cbc1df58f695af。仮説と判定は [事前仕様](../scripts/shadow/protocol.md) に従う。2026年のデータは動作確認専用。モデルへの自動反映、販売、投票、Pages の更新はこのワークフローにはない。

## 記録

main への導入後、既存の競艇・JRA パイプライン成功後に Prospective race audit が動く。手動実行の capture では両方を対象にする。checkpoint では保存済みの記録を集約する。収集元へのリクエスト数や既存の実行間隔は変えず、当日分の更新だけを使用する。発走直前に専用の再取得を保証する仕組みはない。現在の頻度で95%を満たせなければ判定は保留になる。

- 競艇は公式Bの枠なり・展示なし。直前APIや本番の確定進入を入力しない。前日までの公開履歴を使い、締切10分前までに受信、Git保存、Pages上の同一内容確認、試算を終えた版を保存する。B1の係数は2026年11月7日〜12月6日、4,314件。各3連単を(観測件数+25)/(期待件数+25)倍して、1着ごとに元の単勝確率に戻す。手動入力、展示、個人設定の再現対象ではない。
- JRA は当日平地5〜18頭。予定発走15分前で切り、公式出馬表の取得履歴を馬番・ID・斤量・体重・馬場などで突き合わせる。出馬表HTMLは展開後のバイト列でSHA256を計算。公式の締切、予定発走、本文ハッシュ、過去走の履歴境界が確認できない場合は参考記録。締切を予定発走から推定しない。結果付き、取消記載、馬ID重複などは記録しない。
- J1 は過去の平地の各着順から対戦得点と期待値の差を頭数−1で平均し、0.8/√(1+既走数/5)倍して実力値を更新。予測日より前の履歴だけを使い、同日分は一括更新。初期値0。PREの全3連単に exp(0.35z1+0.20z2+0.10z3) を掛け、全体を正規化する。全頭体重が揃ったliveは両者同一。
- 記録中のSHAはチェックアウト時のGit HEAD。committedはそのコミット日時で、カードの初回公開時刻とは限らない。pagesは必要なJSONと推論モジュールのバイト一致を最後に確認したUTC時刻。エンドユーザーへの到達や全地域のCDNの状態は保証しない。predictedは推論完了UTC。元の公開データは該当SHAから取得できる。出力には全3連単を0始まりの相異なる添字の辞書順で記録。馬体重未取得数などは race.weights と race.ids から判別できる。
- 公開パラメータまたは推論モジュールのハッシュが変われば試験を停止する。公開側の既存自動昇格には介入しない。停止時は原因を確認し、別モデルを混ぜず新しい期間を登録する。Pages更新が遅れた場合の版不一致もエラーとする。

## 保存と監視

GitHub Actionsの書き込み権限は不要。race-pairs-* が各回の記録。毎月1日・15日UTCのジョブで前回の paired-ledger-* と以降の記録をまとめ、同一レースは判定時刻内の最新版だけを残す。個別ファイルも集約版も保持は最長90日。スケジュール停止、権限不足、保持設定変更で記録を失う可能性がある。1か月以上の集約失敗や前回集約の消失は要調査。公開リポジトリ上の成果物として扱い、認証情報を入れない。

## 再現・評価

Python 3.12、Node 22以上。リポジトリのルートで実行する。

```bash
python -m pip install -r scripts/requirements.txt
python -m unittest discover -s scripts/shadow -v
python -m unittest discover -s scripts -p 'test*.py'
python scripts/check_web_size.py
git diff --exit-code 9975eb0 -- index.html eva/ boatrace/ jra/
python scripts/shadow/capture.py boatrace
python scripts/shadow/capture.py jra --db .work/jra_history.sqlite
python scripts/shadow/evaluate.py boatrace .work/boatrace_history.sqlite .work/shadow
python scripts/shadow/evaluate.py jra .work/jra_history.sqlite .work/shadow
```

capture は実時間・当日限定。各 SQLite は既存の履歴を展開したもの。evaluate は .work/shadow 以下の jsonl または jsonl.gz を読む。最終評価には期間全体をカバーする公式正解DBと最終日以降の集約版を使う。履歴はローリングなので期間冒頭の削除前に別途保存が必要。分母はDB内の有効レース数であり、公式日別開催件数との照合は独立に必要。集計中は件数とカバー率だけを返す。期間末以降、60日以上かつ95%以上のときだけ、日別ペア再抽出10,000回、出走者単位の等幅12ビンECEと的中・損失を計算する。review_required は人による追加確認待ち。公開モデルを書き換えない。

比較用のパリティ検査は現行JavaScript出力からの補正について、全3連単・2連単・単勝・連対・3連対をPythonで再計算する。既存モデル本体は既存の検査を継続。統合時は生入力からの全出力差1e-9未満、各JSON gzip 500 KiB未満、保護対象無変更を再確認する。

## 2026年12月19日の追加検証

[勝者に応じた相手の補正 B4・J4](race-conditional-2026-12-19.md) は同じ開催日の現行分布を使い、締切前に計算と両言語の照合が終わった場合だけ記録に conditional を追加する。B1・J1の判定コマンドと条件はそのまま。追加案は evaluate.py の `--conditional` で個別集計し、旧記録から追加分を遡って作らない。
