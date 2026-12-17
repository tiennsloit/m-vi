#!/usr/bin/env bash
# Runs one step. The agent sets MVI_HOME, MVI_STEP, MVI_JOB_DIR and MVI_PAUSE_FILE.
set -euo pipefail
S="$MVI_HOME/steps"
PY="$MVI_HOME/venv/bin/python"
export HF_HOME="$MVI_HOME/hf"
export MVI_PROFILE="$MVI_JOB_DIR/profile.json"
mkdir -p "$MVI_HOME/work" "$MVI_HOME/data"

need_env() {
  if [ ! -f "$MVI_HOME/venv/.ready" ]; then
    echo "The training environment is not installed. Run 'Install training environment' first."
    exit 1
  fi
}

train() {
  need_env
  local n
  n=$("$PY" -c 'import torch; print(max(1, torch.cuda.device_count()))')
  rm -f "$MVI_JOB_DIR/paused"
  echo "using $n process(es)"
  "$PY" -m torch.distributed.run --standalone --nproc_per_node="$n" "$S/train.py" "$@"
  if [ -f "$MVI_JOB_DIR/paused" ]; then exit 75; fi
}

case "$MVI_STEP" in
  check)     exec bash "$S/check.sh" ;;
  setup)     exec bash "$S/setup.sh" ;;
  smoke)     train smoke ;;
  train_cpt) train cpt ;;
  train_sft) train sft ;;
  train_dpo) train dpo ;;
  data_cpt)  need_env; exec "$PY" "$S/data.py" cpt ;;
  data_sft)  need_env; exec "$PY" "$S/data.py" sft ;;
  data_dpo)  need_env; exec "$PY" "$S/data.py" dpo ;;
  eval_base) need_env; exec "$PY" "$S/evaluate.py" base ;;
  eval_cpt)  need_env; exec "$PY" "$S/evaluate.py" cpt ;;
  eval_sft)  need_env; exec "$PY" "$S/evaluate.py" sft ;;
  eval_dpo)  need_env; exec "$PY" "$S/evaluate.py" dpo ;;
  samples)   need_env; exec "$PY" "$S/evaluate.py" samples ;;
  export)    need_env; exec "$PY" "$S/export.py" ;;
  *) echo "unknown step: $MVI_STEP"; exit 2 ;;
esac
