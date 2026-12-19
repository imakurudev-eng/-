#!/usr/bin/env bash
set -euo pipefail

packages=scripts/ocr/node_modules
destination="$1/boatrace/ocr-assets"
mkdir -p "$destination"
cp "$packages/tesseract.js/dist/"{tesseract.esm.min.js,worker.min.js,worker.min.js.LICENSE.txt} "$destination/"
cp "$packages/tesseract.js-core/"{tesseract-core-lstm.wasm.js,tesseract-core-simd-lstm.wasm.js} "$destination/"
cp "$packages/tesseract.js-core/LICENSE" "$destination/LICENSE-APACHE-2.0"
cp "$packages/@tesseract.js-data/eng/4.0.0_best_int/eng.traineddata.gz" "$destination/"
cp "$packages/tesseract.js/LICENSE.md" "$destination/LICENSE-TESSERACT.md"

for font in jetbrains-mono plus-jakarta-sans; do
  source="$packages/@fontsource-variable/$font"
  for app in boatrace jra; do
    if [ -d "$1/$app" ]; then
      output="$1/$app/fonts/$font"
      mkdir -p "$output/files"
      cp "$source/index.css" "$source/LICENSE" "$output/"
      cp "$source/files/"*-wght-normal.woff2 "$output/files/"
    fi
  done
done

# Keep the authoritative whole-history files for auditing and fallback.
python3 scripts/stage_venues.py "$1"
