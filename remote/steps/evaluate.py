"""Benchmarks and sample answers: evaluate.py base|cpt|sft|dpo|samples"""
import json
import os
import random
import sys
import time

import torch
import torch.nn.functional as F
from datasets import load_dataset
from transformers import AutoTokenizer

import common

p = common.profile()
what = sys.argv[1]
results = os.path.join(common.WORK, "results")
os.makedirs(results, exist_ok=True)
name = p["model"].strip("/").split("/")[-1]
device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
stage = common.latest_stage(p) if what == "samples" else what
adapters = common.adapters_through(p, stage)
tok = AutoTokenizer.from_pretrained(p["model"])
model = common.load_model(p, adapters, device, torch.float32).eval()
LETTERS = "ABCD"


def belebele():
    for r in load_dataset("facebook/belebele", "vie_Latn", split="test"):
        opts = [r[f"mc_answer{i}"] for i in range(1, 5)]
        yield r["flores_passage"] + "\n" + r["question"], opts, int(r["correct_answer_num"]) - 1


def global_mmlu():
    for r in load_dataset("CohereLabs/Global-MMLU", "vi", split="test"):
        yield r["question"], [r[f"option_{c}"] for c in "abcd"], LETTERS.index(r["answer"])


@torch.no_grad()
def accuracy(label, items):
    items = list(items)
    random.Random(42).shuffle(items)
    items = items[: int(p["eval_limit"])]
    ids = [tok.encode(" " + c, add_special_tokens=False)[0] for c in LETTERS]
    right = 0
    for n, (question, opts, answer) in enumerate(items, 1):
        text = question + "\n" + "\n".join(f"{c}. {o}" for c, o in zip(LETTERS, opts)) + "\nĐáp án:"
        x = tok(text, return_tensors="pt", truncation=True, max_length=2048).input_ids
        if x.size(1) >= 2048:
            tail = tok.encode("\nĐáp án:", add_special_tokens=False)
            x[0, -len(tail):] = torch.tensor(tail)
        kwargs = {"logits_to_keep": 1}
        logits = model(input_ids=x.to(device), **kwargs).logits[0, -1]
        right += int(F.softmax(logits[ids], 0).argmax().item() == answer)
        if n % 50 == 0 or n == len(items):
            print(f"{label}: {n}/{len(items)}  accuracy so far {100 * right / n:.1f}%", flush=True)
    return round(100 * right / len(items), 1), len(items)


PROMPTS = [
    "Giới thiệu ngắn gọn về Hà Nội.",
    "Viết email xin nghỉ phép hai ngày gửi cho sếp.",
    "Giải thích học máy cho một học sinh lớp 8.",
    "Cách nấu phở bò tại nhà?",
    "Phân biệt 'dành' và 'giành', cho ví dụ.",
    "Tóm tắt trong 3 câu: vì sao đồng bằng sông Cửu Long bị xâm nhập mặn?",
    "Em là sinh viên năm cuối, anh chị khuyên em nên chuẩn bị gì để đi phỏng vấn?",
    "Dịch sang tiếng Việt tự nhiên: 'I'll get back to you first thing tomorrow morning.'",
    "Một cửa hàng giảm giá 20% cho món hàng 350.000 đồng. Tôi phải trả bao nhiêu?",
    "Viết hàm Python kiểm tra một chuỗi có phải palindrome không, giải thích bằng tiếng Việt.",
    "Viết một bài thơ lục bát bốn câu về mùa thu.",
    "Câu tục ngữ 'Có công mài sắt, có ngày nên kim' nghĩa là gì?",
]


class AnswerRepetitionPenalty:
    """Like repetition_penalty, but only over the answer's own tokens and never on the stop tokens.
    The built-in one also counts the prompt, which holds <|im_end|>, so it pushed the model off its stop token."""

    def __init__(self, penalty, start, spare):
        self.penalty, self.start, self.spare = penalty, start, spare

    def __call__(self, input_ids, scores):
        seen = input_ids[:, self.start:]
        if seen.size(1) == 0:
            return scores
        old = scores.gather(1, seen)
        new = torch.where(old < 0, old * self.penalty, old / self.penalty)
        return scores.scatter(1, seen, torch.where(torch.isin(seen, self.spare), old, new))


@torch.no_grad()
def samples():
    from transformers import LogitsProcessorList
    out = [f"{p['model']}  (trained up to: {stage or 'nothing yet, this is the base model'})", time.strftime("%Y-%m-%d %H:%M"), ""]
    eos = tok.convert_tokens_to_ids("<|im_end|>")
    stops = [eos] + ([tok.eos_token_id] if tok.eos_token_id not in (None, eos) else [])
    for i, q in enumerate(PROMPTS, 1):
        x = tok(common.chat_prompt(q), return_tensors="pt", add_special_tokens=False).input_ids.to(device)
        penalty = AnswerRepetitionPenalty(1.1, x.size(1), torch.tensor(stops, device=device))
        y = model.generate(x, attention_mask=torch.ones_like(x), max_new_tokens=256, do_sample=False,
                           logits_processor=LogitsProcessorList([penalty]), eos_token_id=stops, pad_token_id=eos)
        a = tok.decode(y[0, x.size(1):], skip_special_tokens=True).strip()
        out += [f"### {i}. {q}", a, ""]
        print(f"{i}/{len(PROMPTS)}  {q}", flush=True)
    path = os.path.join(results, f"{name}.samples-{stage or 'base'}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    print(f"Saved {path}")


if what == "samples":
    samples()
else:
    b, nb = accuracy("Belebele vi", belebele())
    m, nm = accuracy("Global-MMLU vi", global_mmlu())
    path = os.path.join(results, f"{name}.score-{what}.json")
    with open(path, "w") as f:
        json.dump({"model": name, "stage": what, "belebele_vi": b, "global_mmlu_vi": m,
                   "questions": [nb, nm], "date": time.strftime("%Y-%m-%d %H:%M")}, f, indent=1)
    print(f"Belebele vi {b}%   Global-MMLU vi {m}%   (random guessing is 25%)")
