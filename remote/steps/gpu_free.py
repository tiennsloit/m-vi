"""Unload the models Ollama keeps in GPU memory, so a training step has room to start.

Only empties Ollama's cache: the service keeps running and loads a model again on its
next request. Prints one line per unloaded model; silent when Ollama is not running.
"""
import json
import os
import urllib.request

host = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
if "://" not in host:
    host = "http://" + host
host = host.rstrip("/")


def call(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(host + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


try:
    loaded = call("/api/ps").get("models") or []
except (OSError, ValueError):
    loaded = []  # Ollama not installed or not running

for m in loaded:
    name = m.get("name") or m.get("model")
    if not name:
        continue
    try:
        call("/api/generate", {"model": name, "keep_alive": 0})
        print(f"Unloaded Ollama model {name} ({m.get('size_vram', 0) / 2**30:.1f} GB on the GPUs)")
    except (OSError, ValueError) as e:
        print(f"Could not unload Ollama model {name}: {e}")
