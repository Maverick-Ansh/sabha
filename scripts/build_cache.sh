#!/usr/bin/env bash
# Pack the installed /opt/vllm virtualenv into a fast-boot archive that a team can upload once as a
# Kaggle Dataset (`sabha-cache`). Any teammate who attaches that dataset to their Kaggle notebook
# cuts vLLM setup from ~4-5 minutes down to ~15 seconds.
#
# Usage (run once on a Kaggle box after box_setup.sh succeeds):
#   bash scripts/build_cache.sh [/kaggle/working/sabha-cache]
set -euo pipefail
OUT="${1:-/kaggle/working/sabha-cache}"
VLLM_DIR="${SABHA_VLLM_DIR:-/opt/vllm}"
[ -x "$VLLM_DIR/bin/vllm" ] || { echo "vLLM not found at $VLLM_DIR — run scripts/box_setup.sh first"; exit 1; }
mkdir -p "$OUT"
if command -v zstd >/dev/null 2>&1; then
  echo "Packing $VLLM_DIR -> $OUT/vllm-venv.tar.zst ..."
  tar --use-compress-program="zstd -T0 -3" -cf "$OUT/vllm-venv.tar.zst" -C "$VLLM_DIR" .
else
  echo "Packing $VLLM_DIR -> $OUT/vllm-venv.tar.gz ..."
  tar -czf "$OUT/vllm-venv.tar.gz" -C "$VLLM_DIR" .
fi
ls -lh "$OUT"
echo "Done! Upload $OUT as a Kaggle Dataset named 'sabha-cache' and attach it to any Sabha notebook."
