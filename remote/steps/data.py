"""Builds tokenized training arrays: python data.py cpt|sft|dpo"""
import hashlib
import json
import os
import random
import sys

import numpy as np

import common

p = common.profile()
kind = sys.argv[1]
out_dir = os.path.join(common.run_dir(p), kind)
os.makedirs(out_dir, exist_ok=True)
L = int(p["seq_len"])


def tokenizer():
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(p["model"])


def save(**arrays):
    tmp = os.path.join(out_dir, "data.tmp.npz")
    np.savez(tmp, **arrays)
    os.replace(tmp, os.path.join(out_dir, "data.npz"))


def read_jsonl(path, keys):
    rows = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            missing = [k for k in keys if not str(row.get(k, "")).strip()]
            if missing:
                raise SystemExit(f"{path} line {n}: missing {missing}")
            rows.append(row)
    return rows


def cpt():
    from datasets import load_dataset
    tok = tokenizer()
    total = int(float(p["cpt_tokens_m"]) * 1e6)
    sources = [
        ("FineWeb2 Vietnamese", 0.75, ("HuggingFaceFW/fineweb-2", "vie_Latn"), "text"),
        ("Wikipedia Vietnamese", 0.10, ("wikimedia/wikipedia", "20231101.vi"), "text"),
        ("English", 0.10, ("HuggingFaceFW/fineweb-edu", "sample-10BT"), "text"),
        ("Code", 0.05, ("codeparrot/codeparrot-clean-valid", "default"), "content"),
    ]
    seen, chunks = set(), []
    sep = tok.eos_token_id
    for name, share, (repo, config), field in sources:
        want = int(total * share)
        got, buf, report = 0, [], 0
        print(f"== {name}: collecting {want / 1e6:.1f}M tokens", flush=True)
        for row in load_dataset(repo, config, split="train", streaming=True):
            text = (row[field] or "").strip()
            if len(text) < 200 or len(text) > 100_000:
                continue
            h = hashlib.blake2b(" ".join(text.split()).lower().encode(), digest_size=12).digest()
            if h in seen:
                continue
            seen.add(h)
            buf += tok.encode(text, add_special_tokens=False) + [sep]
            while len(buf) >= L and got < want:
                chunks.append(np.array(buf[:L], dtype=np.int32))
                buf = buf[L:]
                got += L
            if got - report >= max(want // 10, L):
                report = got
                print(f"   {got / 1e6:.1f}M / {want / 1e6:.1f}M", flush=True)
            if got >= want:
                break
    ids = np.stack(chunks)
    save(input_ids=ids)
    print(f"Saved {len(ids):,} sequences of {L} tokens ({ids.size / 1e6:.1f}M tokens).")


def encode_pair(tok, prompt, answer):
    a = tok.encode(common.chat_prompt(prompt), add_special_tokens=False)
    b = tok.encode(answer.strip() + "<|im_end|>", add_special_tokens=False)
    if len(a) + len(b) > L:
        return None
    pad = L - len(a) - len(b)
    fill = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id
    return a + b + [fill] * pad, [-100] * len(a) + b + [-100] * pad


def sft():
    from datasets import load_dataset
    tok = tokenizer()
    pairs = []
    custom = os.path.join(common.DATA, "sft.jsonl")
    if os.path.exists(custom):
        rows = read_jsonl(custom, ["prompt", "response"])
        pairs += [(r["prompt"], r["response"]) for r in rows]
        print(f"{len(rows):,} rows from {custom}")
    aya = load_dataset("CohereLabs/aya_dataset", split="train")
    aya = aya.filter(lambda r: r["language"] == "Vietnamese")
    print(f"{len(aya):,} Vietnamese rows from Aya")
    pairs += [(r["inputs"], r["targets"]) for r in aya]
    pairs = list(dict.fromkeys(pairs))
    random.Random(42).shuffle(pairs)
    ids, labels, skipped = [], [], 0
    for q, a in pairs:
        if len(ids) >= int(p["sft_max_rows"]):
            break
        e = encode_pair(tok, q, a)
        if e is None:
            skipped += 1
            continue
        ids.append(e[0])
        labels.append(e[1])
    if not ids:
        raise SystemExit("No usable conversations fit in seq_len. Increase seq_len.")
    save(input_ids=np.array(ids, np.int32), labels=np.array(labels, np.int32))
    print(f"Saved {len(ids):,} conversations ({skipped:,} skipped as longer than {L} tokens).")


def dpo():
    path = os.path.join(common.DATA, "dpo.jsonl")
    if not os.path.exists(path):
        raise SystemExit(f'Put your preference pairs in {path}, one {{"prompt","chosen","rejected"}} JSON object per line.')
    tok = tokenizer()
    out = {k: [] for k in ("chosen_ids", "chosen_labels", "rejected_ids", "rejected_labels")}
    skipped = 0
    for r in read_jsonl(path, ["prompt", "chosen", "rejected"]):
        c, x = encode_pair(tok, r["prompt"], r["chosen"]), encode_pair(tok, r["prompt"], r["rejected"])
        if c is None or x is None:
            skipped += 1
            continue
        out["chosen_ids"].append(c[0]); out["chosen_labels"].append(c[1])
        out["rejected_ids"].append(x[0]); out["rejected_labels"].append(x[1])
    if not out["chosen_ids"]:
        raise SystemExit("No usable pairs fit in seq_len.")
    save(**{k: np.array(v, np.int32) for k, v in out.items()})
    print(f"Saved {len(out['chosen_ids']):,} pairs ({skipped:,} skipped as too long).")


{"cpt": cpt, "sft": sft, "dpo": dpo}[kind]()
sys.stdout.flush()
# datasets' streaming threads can abort during interpreter teardown; the work is already saved
os._exit(0)
