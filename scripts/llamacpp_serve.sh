#!/usr/bin/env bash
# Serve a GGUF model with llama.cpp over every GPU of the box, for models vLLM cannot run here (an architecture newer
# than the pinned vLLM 0.33, or one too big for two T4s in vLLM's formats). OpenAI-compatible: the hub registers it as
# a plain base_url model (POST /api/models), like the vLLM servers.
#
# usage: llamacpp_serve.sh NAME PORT GGUF CTX [OT_REGEX] [extra llama-server args...]
#   GGUF      the first shard (…-00001-of-0000N.gguf); llama.cpp finds the others
#   CTX       total context, shared by the parallel slots (SLOTS, default 4)
#   OT_REGEX  tensors kept in CPU memory (llama.cpp --override-tensor), e.g. the per-layer embedding tables of
#             Qwen4: a lookup per token, cheap on the CPU, and 10.7 GiB the GPUs need for the experts. Empty = none.
# env: LCPP (llama-server path), SPLIT (tensor split, default 1,1), SLOTS, SABHA_LOGS
# serve stop NAME: llamacpp_serve.sh stop NAME
RUN=${LCPP_RUN:-${SABHA_LOGS:-/kaggle/working/sabha_data/logs}}  # pid files (not /tmp: it can go read-only on Kaggle)
if [ "$1" = stop ]; then
  P=$(cat "$RUN/lcpp_$2.pid" 2>/dev/null); [ -n "$P" ] && kill -9 -- -"$P" 2>/dev/null; rm -f "$RUN/lcpp_$2.pid"; exit 0
fi
NAME=$1; PORT=$2; GGUF=$3; CTX=${4:-32768}; OT=${5:-}; shift 5 2>/dev/null || shift $#
LCPP=${LCPP:-/kaggle/working/llama.cpp/build/bin/llama-server}
LOGDIR=${SABHA_LOGS:-/kaggle/working/sabha_data/logs}; mkdir -p "$LOGDIR"; LOG=$LOGDIR/$NAME.llamacpp.log
ARGS=(-m "$GGUF" --alias "$NAME" --host 127.0.0.1 --port "$PORT" -ngl 999 --split-mode layer --tensor-split "${SPLIT:-1,1}"
      -c "$CTX" -np "${SLOTS:-4}" -fa on --jinja --metrics)
[ -n "$OT" ] && ARGS+=(--override-tensor "$OT=CPU")
echo "[lcpp $NAME $(date +%H:%M:%S)] $LCPP ${ARGS[*]} $*" >> "$LOG"
setsid "$LCPP" "${ARGS[@]}" "$@" >> "$LOG" 2>&1 &
mkdir -p "$RUN"; echo $! > "$RUN/lcpp_$NAME.pid"
echo "started $NAME pid $(cat "$RUN/lcpp_$NAME.pid"), log $LOG"
