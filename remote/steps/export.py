"""Merges the trained LoRAs into the base model and converts it to a Q8_0 GGUF."""
import os
import shutil
import subprocess
import sys

import torch
from transformers import AutoTokenizer

import common

p = common.profile()
stage = common.latest_stage(p)
if not stage:
    raise SystemExit(f"Nothing has been trained for {p['model']} yet.")
name = p["model"].strip("/").split("/")[-1]
out = os.path.join(common.WORK, "export")
merged = os.path.join(out, f"{name}-vi-{stage}")
shutil.rmtree(merged, ignore_errors=True)
os.makedirs(out, exist_ok=True)

print(f"Merging {name} up to {stage}", flush=True)
model = common.load_model(p, common.adapters_through(p, stage), "cpu", torch.float32)
model.to(torch.bfloat16).save_pretrained(merged)
del model
AutoTokenizer.from_pretrained(p["model"]).save_pretrained(merged)

llama = os.path.join(common.HOME, "llama.cpp")
if not os.path.exists(os.path.join(llama, "convert_hf_to_gguf.py")):
    shutil.rmtree(llama, ignore_errors=True)
    subprocess.run(["git", "clone", "--depth", "1", "https://github.com/ggml-org/llama.cpp", llama], check=True)
gguf = merged + "-q8_0.gguf"
print("Converting to GGUF", flush=True)
# Runs in the training venv: llama.cpp's own requirements file would download a second multi-GB PyTorch.
subprocess.run([sys.executable, os.path.join(llama, "convert_hf_to_gguf.py"), merged,
                "--outtype", "q8_0", "--outfile", gguf], check=True)
shutil.rmtree(merged)
print(f"Done: {gguf} ({os.path.getsize(gguf) / 2**30:.1f} GB)")
