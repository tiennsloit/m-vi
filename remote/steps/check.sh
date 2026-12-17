#!/usr/bin/env bash
bad=0
echo "== System"
grep PRETTY_NAME /etc/os-release 2>/dev/null | cut -d= -f2 | tr -d '"'
echo "CPU cores: $(nproc)"
free -h 2>/dev/null
echo "== Disk"
df -h "$MVI_HOME"
avail=$(df -Pk "$MVI_HOME" | awk 'NR==2 {print int($4/1024/1024)}')
[ "$avail" -lt 60 ] && echo "WARNING: ${avail} GB free. A 4B run wants about 60 GB (models, data, export)."
echo "== GPU"
if command -v nvidia-smi >/dev/null; then
  nvidia-smi --query-gpu=index,name,driver_version,memory.total --format=csv || bad=1
else
  echo "PROBLEM: nvidia-smi not found. Install the NVIDIA driver (branch 580 is the last one for Maxwell/Pascal):"
  echo "  sudo apt install nvidia-driver-580 && sudo reboot"
  bad=1
fi
echo "== Tools"
for t in curl git crontab; do
  if command -v $t >/dev/null; then echo "$t ok"; else echo "PROBLEM: $t is missing (sudo apt install $([ $t = crontab ] && echo cron || echo $t))"; bad=1; fi
done
echo "== Internet"
if curl -sfI -m 15 https://huggingface.co >/dev/null; then echo "huggingface.co ok"; else echo "PROBLEM: cannot reach huggingface.co"; bad=1; fi
[ $bad = 0 ] && echo "All good."
exit $bad
