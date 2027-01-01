"""LoRA training, launched by torchrun: train.py smoke|cpt|sft|dpo

Pausable: when the agent creates $MVI_PAUSE_FILE, all ranks stop at the next optimizer
step, rank 0 saves adapter + optimizer + position and leaves a "paused" marker in the job dir.
Running it again continues from that checkpoint. It also checkpoints every 15 minutes.
"""
import math
import os
import shutil
import signal
import sys
import time

import numpy as np
import torch
import torch.distributed as dist
import torch.nn.functional as F
from torch.nn.parallel import DistributedDataParallel as DDP

import common

PAUSED_EXIT = 75
kind = sys.argv[1]
p = common.profile()
smoke = kind == "smoke"

cuda = torch.cuda.is_available()
rank, world = int(os.environ.get("RANK", 0)), int(os.environ.get("WORLD_SIZE", 1))
local = int(os.environ.get("LOCAL_RANK", 0))
if cuda:
    torch.cuda.set_device(local)
    device = torch.device("cuda", local)
else:
    device = torch.device("cpu")


def on_crash(kind_, err, tb):
    """Out of GPU memory usually means another program took it: leave a marker so the agent
    retries later from the last checkpoint instead of failing the step."""
    if isinstance(err, torch.OutOfMemoryError) and os.environ.get("MVI_JOB_DIR"):
        open(os.path.join(os.environ["MVI_JOB_DIR"], "gpu_busy"), "w").close()
        print(f"[rank{rank}] Out of GPU memory on GPU {local}: {str(err).splitlines()[0]}", flush=True)
        return
    sys.__excepthook__(kind_, err, tb)


sys.excepthook = on_crash
dist.init_process_group(os.environ.get("MVI_BACKEND", "nccl") if cuda else "gloo")
main = rank == 0


def log(msg):
    if main:
        print(msg, flush=True)


terminate = False


def on_term(*_):
    global terminate
    terminate = True


signal.signal(signal.SIGTERM, on_term)
pause_file = os.environ.get("MVI_PAUSE_FILE", "")


def should_pause():
    flag = torch.tensor([int(terminate or (pause_file != "" and os.path.exists(pause_file)))], device=device)
    dist.all_reduce(flag, op=dist.ReduceOp.MAX)
    return bool(flag.item())


L = int(p["seq_len"])
bs, accum = int(p["batch_size"]), int(p["grad_accum"])

if smoke:
    accum = 2
    rng = np.random.default_rng(0)
    data = {"input_ids": rng.integers(100, 10000, size=(5 * bs * accum * world, L)).astype(np.int32)}
    stage_dir = None
    previous = []
else:
    stage_dir = os.path.join(common.run_dir(p), kind)
    path = os.path.join(stage_dir, "data.npz")
    if not os.path.exists(path):
        raise SystemExit(f"No prepared data for {kind} ({p['model']}). Run the matching 'Prepare' step first.")
    data = dict(np.load(path))
    previous = common.adapters_before(p, kind)
    if kind == "dpo" and not any(a == common.adapter_dir(p, "sft") for a in previous):
        raise SystemExit("DPO needs a finished SFT run first.")

n = len(next(iter(data.values())))
per_step = bs * accum * world
steps = n // per_step
if steps == 0:
    raise SystemExit(f"Only {n} samples, but one step needs {per_step}. Lower grad_accum or prepare more data.")
order = np.random.default_rng(42).permutation(n)

# fp32 on purpose: Maxwell/Pascal get nothing from fp16, and bf16-trained models can overflow in it
if not main:
    dist.barrier()  # rank 0 downloads the model once; the others then load it from the cache
model = common.load_model(p, previous, device, torch.float32)
if main:
    dist.barrier()
model.config.use_cache = False
from peft import LoraConfig, get_peft_model, get_peft_model_state_dict, set_peft_model_state_dict

torch.manual_seed(42)
# Chat stages must learn to end a turn with <|im_end|>. Its embedding row is barely trained in a base
# model and "all-linear" LoRA can't reach it, so the model emitted a look-alike junk token instead.
# Train just that row (tied to the output layer in Qwen3, so both sides learn).
chat_tokens = {}
if kind in ("sft", "dpo"):
    from transformers import AutoTokenizer
    chat_tokens = {"trainable_token_indices": {"embed_tokens": [
        AutoTokenizer.from_pretrained(p["model"]).convert_tokens_to_ids("<|im_end|>")]}}
model = get_peft_model(model, LoraConfig(
    r=int(p["lora_r"]), lora_alpha=2 * int(p["lora_r"]), lora_dropout=0.0,
    target_modules="all-linear", task_type="CAUSAL_LM", **chat_tokens))
model.enable_input_require_grads()
# Checkpointing recomputes activations (~30% slower) to save memory. "auto": only when the
# weights take more than a third of the GPU; small models train faster without it.
weights = sum(x.numel() * x.element_size() for x in model.parameters())
gpu_total = torch.cuda.get_device_properties(local).total_memory if cuda else 0
ckpt_setting = str(p.get("checkpointing", "auto"))
use_ckpt = ckpt_setting == "on" or (ckpt_setting == "auto" and cuda and weights > gpu_total / 3)
if use_ckpt:
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
model.train()

params = [x for x in model.parameters() if x.requires_grad]
opt = torch.optim.AdamW(params, lr=float(p["lr"]))
step = 0
ckpt_path = os.path.join(stage_dir, "checkpoint.pt") if stage_dir else None
if ckpt_path and os.path.exists(ckpt_path):
    ck = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    if ck["steps"] != steps:
        raise SystemExit("Data or batch settings changed since the saved checkpoint. "
                         f"Restore them, or delete {ckpt_path} to start this stage over.")
    set_peft_model_state_dict(model, ck["adapter"])
    opt.load_state_dict(ck["optimizer"])
    step = ck["step"]
    log(f"Resuming from step {step}/{steps}")

ddp = DDP(model, device_ids=[local] if cuda else None, find_unused_parameters=False)


def save_checkpoint():
    if main:
        tmp = ckpt_path + ".tmp"
        torch.save({"step": step, "steps": steps, "optimizer": opt.state_dict(),
                    "adapter": {k: v.cpu() for k, v in get_peft_model_state_dict(model).items()}}, tmp)
        os.replace(tmp, ckpt_path)
    dist.barrier()


def lr_at(s):
    warm = max(1, min(100, steps // 20))
    if s < warm:
        return (s + 1) / warm
    return 0.1 + 0.45 * (1 + math.cos(math.pi * (s - warm) / max(1, steps - warm)))


def tensor(key, idx):
    return torch.from_numpy(data[key][idx].astype(np.int64)).to(device)


def sequence_logprob(logits, labels):
    logits, labels = logits[:, :-1], labels[:, 1:]
    mask = labels != -100
    lp = -F.cross_entropy(logits.reshape(-1, logits.size(-1)), labels.masked_fill(~mask, 0).reshape(-1), reduction="none")
    return (lp.view_as(labels) * mask).sum(1)


def loss_for(idx):
    if kind == "dpo":
        ids = torch.cat([tensor("chosen_ids", idx), tensor("rejected_ids", idx)])
        labels = torch.cat([tensor("chosen_labels", idx), tensor("rejected_labels", idx)])
        with torch.no_grad(), model.disable_adapter():
            ref = sequence_logprob(model(input_ids=ids).logits, labels)
        pol = sequence_logprob(ddp(input_ids=ids).logits, labels)
        diff = (pol[:len(idx)] - pol[len(idx):]) - (ref[:len(idx)] - ref[len(idx):])
        return -F.logsigmoid(0.1 * diff).mean()
    ids = tensor("input_ids", idx)
    labels = tensor("labels", idx) if "labels" in data else ids
    logits = ddp(input_ids=ids).logits
    return F.cross_entropy(logits[:, :-1].reshape(-1, logits.size(-1)), labels[:, 1:].reshape(-1), ignore_index=-100)


log(f"{kind}: {p['model']} on {world} x {torch.cuda.get_device_name(local) if cuda else 'CPU'}, {steps} steps, "
    f"GPU sync {dist.get_backend()}, gradient checkpointing {'on' if use_ckpt else 'off'}")
t0 = last_log = last_save = time.time()
first = step
while step < steps:
    for g in opt.param_groups:
        g["lr"] = float(p["lr"]) * lr_at(step)
    opt.zero_grad(set_to_none=True)
    total = 0.0
    for micro in range(accum):
        start = step * per_step + (micro * world + rank) * bs
        idx = order[start:start + bs]
        if micro < accum - 1:
            with ddp.no_sync():
                loss = loss_for(idx) / accum
                loss.backward()
        else:
            loss = loss_for(idx) / accum
            loss.backward()
        total += loss.item()
    if not math.isfinite(total):
        raise SystemExit(f"Loss became {total} at step {step}. Try a lower learning rate.")
    torch.nn.utils.clip_grad_norm_(params, 1.0)
    opt.step()
    step += 1

    now = time.time()
    if main and (step == first + 1 or step == steps or now - last_log > 30):
        speed = (step - first) * per_step * L * (2 if kind == "dpo" else 1) / (now - t0)
        eta = (steps - step) * (now - t0) / (step - first) / 3600
        log(f"step {step}/{steps}  loss {total:.3f}  {speed:,.0f} tokens/s  ~{eta:.1f} h of run time left")
        last_log = now
    if smoke:
        if should_pause():
            sys.exit(PAUSED_EXIT)
        continue
    if step < steps:
        if should_pause():
            save_checkpoint()
            log(f"Paused at step {step}/{steps}. Checkpoint saved.")
            if main:
                open(os.path.join(os.environ["MVI_JOB_DIR"], "paused"), "w").close()
            dist.destroy_process_group()
            sys.exit(0)  # not 75: torchrun would report a crash. run.sh turns the marker into 75.
        flag = torch.tensor([int(now - last_save > 900)], device=device)
        dist.broadcast(flag, 0)
        if flag.item():
            save_checkpoint()
            last_save = time.time()

if smoke:
    if cuda:
        log(f"Peak VRAM per GPU: {torch.cuda.max_memory_allocated() / 2**30:.1f} GB")
    log("Smoke test passed.")
else:
    if main:
        final = common.adapter_dir(p, kind)
        tmp = final + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        model.save_pretrained(tmp)
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
        if os.path.exists(ckpt_path):
            os.remove(ckpt_path)
        log(f"Done. Adapter saved to {final}")
dist.barrier()
dist.destroy_process_group()
