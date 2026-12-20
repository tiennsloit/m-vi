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

# NCCL 2.26 (PyTorch 2.7) fails with "operation not supported" on some drivers (e.g. 535).
# Try it once per driver version; if it fails, sync the GPUs with gloo instead (LoRA grads are small).
pick_backend() {
  local drv cache
  drv=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1)
  cache="$MVI_HOME/nccl-$drv"
  if [ ! -f "$cache" ]; then
    if timeout 120 "$PY" -m torch.distributed.run --standalone --nproc_per_node="$1" "$S/nccl_probe.py" >/dev/null 2>&1; then
      echo nccl > "$cache"
    else
      echo gloo > "$cache"
    fi
  fi
  cat "$cache"
}

# Other programs holding GPU memory make training run out of memory.
gpu_users() {
  nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader 2>/dev/null |
    while IFS=, read -r uuid pid name mem; do
      idx=$(nvidia-smi --query-gpu=index,uuid --format=csv,noheader | grep "$uuid" | cut -d, -f1)
      echo "  GPU $idx: ${name# } (pid$pid) is using$mem"
    done
}

train() {
  need_env
  local n
  n=$("$PY" -c 'import torch; print(max(1, torch.cuda.device_count()))')
  rm -f "$MVI_JOB_DIR/paused" "$MVI_JOB_DIR/gpu_busy"
  # Ollama keeps models in GPU memory after use; drop them (it reloads on its next request).
  local freed
  freed=$("$PY" "$S/gpu_free.py" || true)
  if [ -n "$freed" ]; then
    echo "$freed"
    sleep 3  # let the driver release the memory
  fi
  local others
  others=$(gpu_users)
  if [ -n "$others" ]; then
    echo "Warning: other programs are using GPU memory, so training may run out of memory:"
    echo "$others"
  fi
  export MVI_BACKEND=gloo
  if [ "$n" -gt 1 ]; then MVI_BACKEND=$(pick_backend "$n"); fi
  echo "using $n process(es), GPU sync: $MVI_BACKEND"
  local rc=0
  "$PY" -m torch.distributed.run --standalone --nproc_per_node="$n" "$S/train.py" "$@" || rc=$?
  if [ -f "$MVI_JOB_DIR/paused" ]; then exit 75; fi
  if [ -f "$MVI_JOB_DIR/gpu_busy" ]; then exit 76; fi  # out of GPU memory: the agent retries later
  exit "$rc"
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
