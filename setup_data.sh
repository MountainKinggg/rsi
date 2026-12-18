#!/bin/sh
# Setup is separate from the offline demonstration. No model calls are made.
set -eu
cd "$(dirname "$0")" || exit 1
bench="${1:-all}"
case "$bench" in bird|perf|all) ;; *) echo "usage: ./setup_data.sh [bird|perf|all]" >&2; exit 2 ;; esac
PY="${RSI_PYTHON:-$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3)}"
"$PY" -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
case "$bench" in bird|all)
  mkdir -p data/bird/gold
  if [ ! -f data/bird/gold/mini_dev_sqlite.jsonl ]; then
    curl -fsSL --retry 3 -o data/bird/gold/questions.part \
      https://huggingface.co/datasets/birdsql/bird_mini_dev/resolve/main/data/mini_dev_sqlite.jsonl
    mv data/bird/gold/questions.part data/bird/gold/mini_dev_sqlite.jsonl
  fi
  if [ ! -d data/bird/databases ]; then
    stage="$(mktemp -d data/bird/stage.XXXXXX)"
    trap 'rm -rf "$stage"' EXIT
    curl -fsSL --retry 3 -o "$stage/minidev.zip" https://bird-bench.oss-cn-beijing.aliyuncs.com/minidev.zip
    unzip -q "$stage/minidev.zip" 'minidev/MINIDEV/dev_databases/*' -d "$stage"
    mv "$stage/minidev/MINIDEV/dev_databases" data/bird/databases
  fi
  "$PY" -m core.prepare_locked bird
;; esac
case "$bench" in perf|all)
  mkdir -p data/sweeff/repo data/sweeff/venv
  if [ ! -d data/sweeff/repo/sympy/.git ]; then
    git clone -q --filter=blob:none --no-checkout https://github.com/sympy/sympy.git data/sweeff/repo/sympy
  fi
  if [ ! -d data/sweeff/venv/py311 ]; then
    uv venv -q --python 3.11.15 data/sweeff/venv/py311
  fi
  uv pip install -q --python data/sweeff/venv/py311/bin/python -r provenance/requirements-perf.txt
  "$PY" -m core.prepare_locked perf
;; esac
