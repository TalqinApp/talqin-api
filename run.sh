#!/usr/bin/env bash
# Starts the Talqin API on http://localhost:8000 (its addresses at /docs). The app (talqin-mobile, also web.talqin.app) runs apart.
# Run it from the Python environment that has the requirements installed (see README.md).
#   ./run.sh                            the default model (models/talqin_model_v1_0)
#   ./run.sh /path/to/model             another model folder
#   ./run.sh --int8 [/path/to/model]    the model compressed to 8 bits, on the CPU (even with a GPU)
#   ./run.sh --network                  also open to other devices, at this computer's IP (see README.md)
#   ./run.sh --stream /path/to/model    the streaming model that devices run to follow the reciter
#                                       (default models/talqin_stream_v1_0; without one, the server follows)
set -e
host=127.0.0.1  # this computer only
while [ $# -gt 0 ]; do
  case "$1" in
    --int8) export INT8=1 ;;
    --network) host=0.0.0.0 ;;  # every network address of this computer, localhost too
    --stream)
      [ -d "${2:-}" ] || { echo "No streaming model folder at ${2:-(missing)}" >&2; exit 1; }
      export STREAM_MODEL_DIR="$(realpath "$2")"
      shift ;;
    -*) echo "Unknown option $1 (the options are --int8, --network and --stream <folder>)" >&2; exit 1 ;;
    *)
      [ -d "$1" ] || { echo "No model folder at $1" >&2; exit 1; }
      export MODEL_DIR="$(realpath "$1")" ;;  # before the cd below, so a relative path works too
  esac
  shift
done
cd "$(dirname "$0")"
if [ "$host" = 0.0.0.0 ]; then
  echo "Also on the network: http://$(hostname -I | awk '{print $1}'):8000"
fi
exec python3 -m uvicorn talqin.api.app:app --host "$host" --port 8000
