#!/usr/bin/env bash
# Builds the web page when its source changed, then serves everything on http://localhost:8000
# Run it from the Python environment that has the requirements installed (see README.md).
#   ./run.sh                          the default model (models/talqin_model_v1_0)
#   ./run.sh /path/to/model           another model folder
#   ./run.sh --int8 [/path/to/model]  the model compressed to 8 bits, on the CPU (even with a GPU)
set -e
for arg in "$@"; do
  case "$arg" in
    --int8) export INT8=1 ;;
    -*) echo "Unknown option $arg (the only option is --int8)" >&2; exit 1 ;;
    *)
      [ -d "$arg" ] || { echo "No model folder at $arg" >&2; exit 1; }
      export MODEL_DIR="$(realpath "$arg")" ;;  # before the cd below, so a relative path works too
  esac
done
cd "$(dirname "$0")"
if [ ! -d web/dist ] || [ -n "$(find web/src web/public web/index.html -newer web/dist -print -quit)" ]; then
  (cd web && { [ -d node_modules ] || npm install --no-bin-links; } && npm run build)  # --no-bin-links: also works on drives without symlinks
fi
exec python3 -m uvicorn server.main:app --host 127.0.0.1 --port 8000
