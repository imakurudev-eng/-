# BOATRATE と実績画面のメモリ検証

2026年12月21日。比較元は `17e619fc`、台帳は `ea6f6381`。幅390pxのLinux版Chromiumで同じ番組表・選手統計・モデル・実績を使用。表示文面のSHA-256は修正前後で一致した。下表は一回の計測例で、端末やブラウザの版によって変動する。

| 条件 | 変更前 | 変更後 |
|---|---:|---:|
| 勝率即時予測の初期表示、JS使用量 | 7.00 MiB | 5.83 MiB |
| 1〜24場の順に選択後、JS使用量 | 19.89 MiB | 7.89 MiB |
| 12月20日競艇の全実績を2回開閉した後のDOMノード | 21,012 | 2,831 |
| 同日JRA参考記録を2回開閉した後のDOMノード | 4,776 | 959 |

JS使用量はGC後のCDP Runtime.getHeapUsageのusedSizeとbackingStorageSizeの合計。圧縮Blob等のブラウザ側管理領域、描画バッファ、端末全体やピークメモリは評価外。DOMノード数はページ全体。展開中は全ての買い目を保持する。実績の詳細は直近に閲覧した3日分をメモリに保持し、それ以前は同じ公開世代から再取得する。

競艇の全場巡回後に通信を止め、01・02・24場の再表示を照合した。選手履歴は有限数値の6×2×5配列だけを倍精度のまま格納する。全選手・全コースと欠損値をNodeテストで照合。12月20日実レース100件のモデル入力も圧縮前後で一致。採点・学習・公開台帳の変更はない。

## 再現

PythonのPlaywright、Chromium、Node.js 22以上を使用。両方を同じデータで測るには、修正を含むコミットで以下を実行する。フォントを含める場合は両方とも scripts/stage_venues.py の呼び出しを bash scripts/stage_web_assets.sh に置き換え、事前に scripts/ocr で npm ci を実行する。この検証では両方とも同一の配信用フォントを配置した。

```bash
set -eu
work=$(mktemp -d)
git fetch origin race-records:refs/remotes/origin/race-records
mkdir "$work/records"
git archive ea6f6381 boatrace jra | tar -x -C "$work/records"
for rev in 17e619fc HEAD; do
  mkdir "$work/$rev"
  git archive "$rev" boatrace | tar -x -C "$work/$rev"
  python scripts/stage_venues.py "$work/$rev"
  python scripts/check_mobile_memory.py --site "$work/$rev" --records "$work/records" --day 2026-12-20
done
PUBLIC_SITE="$work/HEAD" node --test scripts/test_web_performance.mjs
python scripts/verify_boat_real_parity.py --work "$work/parity"
```
