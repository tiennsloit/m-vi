#!/usr/bin/env bash
set -euo pipefail
cd "$MVI_HOME"
export UV_INSTALL_DIR="$MVI_HOME/bin" UV_NO_MODIFY_PATH=1
export UV_PYTHON_INSTALL_DIR="$MVI_HOME/python" UV_CACHE_DIR="$MVI_HOME/uv-cache"
rm -f venv/.ready
if [ ! -x bin/uv ]; then
  echo "== Installing uv"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
echo "== Python 3.11"
[ -x venv/bin/python ] || bin/uv venv --python 3.11 venv
echo "== PyTorch 2.7.1 + CUDA 12.6 (this build still supports Maxwell and Pascal)"
bin/uv pip install --python venv/bin/python torch==2.7.1 --index-url https://download.pytorch.org/whl/cu126
echo "== Training libraries"
bin/uv pip install --python venv/bin/python "transformers==4.57.1" "peft==0.17.1" "datasets==3.6.0" "numpy<2.3" sentencepiece protobuf pyyaml tqdm
echo "== Checking CUDA"
venv/bin/python - <<'PY'
import torch
if not torch.cuda.is_available():
    raise SystemExit("PROBLEM: PyTorch cannot see a GPU. Run 'Check the PC' and fix the driver first.")
for i in range(torch.cuda.device_count()):
    x = torch.randn(512, 512, device=f"cuda:{i}")
    (x @ x).sum().item()
    print(f"GPU {i}: {torch.cuda.get_device_name(i)} works")
PY
touch venv/.ready
echo "Environment ready."
