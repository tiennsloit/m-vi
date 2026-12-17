"""Shared settings, paths and model loading for the training steps."""
import json
import os

HOME = os.environ["MVI_HOME"]
WORK = os.path.join(HOME, "work")
DATA = os.path.join(HOME, "data")

DEFAULTS = {
    "model": "Qwen/Qwen3-0.6B-Base",
    "seq_len": 512,
    "cpt_tokens_m": 5,
    "sft_max_rows": 30000,
    "batch_size": 1,
    "grad_accum": 16,
    "lora_r": 16,
    "lr": 1e-4,
    "eval_limit": 500,
}


def profile():
    p = dict(DEFAULTS)
    path = os.environ.get("MVI_PROFILE")
    if path and os.path.exists(path):
        with open(path) as f:
            p.update({k: v for k, v in json.load(f).items() if v not in ("", None)})
    return p


def run_dir(p):
    """Everything produced for one base model, so switching models never mixes artifacts."""
    d = os.path.join(WORK, p["model"].strip("/").replace("/", "--"))
    os.makedirs(d, exist_ok=True)
    return d


def adapter_dir(p, stage):
    return os.path.join(run_dir(p), stage, "adapter")


ORDER = ["cpt", "sft", "dpo"]


def adapters_before(p, stage):
    """Finished adapters to merge into the base before working on `stage`."""
    out = []
    for s in ORDER[: ORDER.index(stage)]:
        d = adapter_dir(p, s)
        if os.path.exists(os.path.join(d, "adapter_config.json")):
            out.append(d)
    return out


def latest_stage(p):
    done = [s for s in ORDER if os.path.exists(os.path.join(adapter_dir(p, s), "adapter_config.json"))]
    return done[-1] if done else None


def adapters_through(p, stage):
    if stage in (None, "base"):
        return []
    d = adapter_dir(p, stage)
    if not os.path.exists(os.path.join(d, "adapter_config.json")):
        raise SystemExit(f"There is no finished '{stage}' training for {p['model']}. Run that training step first.")
    return adapters_before(p, stage) + [d]


def load_model(p, adapters, device, dtype):
    from peft import PeftModel
    from transformers import AutoModelForCausalLM
    model = AutoModelForCausalLM.from_pretrained(p["model"], torch_dtype=dtype, attn_implementation="sdpa")
    for a in adapters:
        print(f"merging {a}", flush=True)
        model = PeftModel.from_pretrained(model, a).merge_and_unload()
    return model.to(device)


def chat_prompt(text):
    return f"<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n"
