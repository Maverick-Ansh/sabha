"""Train a small model to do desk work better, with GRPO and the hub's own checker as the reward (sabha/deskgym.py).

Each step: take B questions about the owner's tables, sample G answers (SQL queries) per question, run every query,
reward 1.0 right / 0.2 ran but wrong / 0.0 error. Within each question's group the advantage is
    A_i = (r_i - mean(r)) / (std(r) + 1e-4)
so an answer counts as good only by beating its siblings. The loss per answer token is
    -A_i * log p(token) + beta * KL(policy || base)     (KL with the k3 estimator: e^(b-p) - (b-p) - 1)
averaged over each answer's tokens, then over answers. One update per batch, so the PPO ratio is 1 and its clip never
binds: that is the plain policy gradient GRPO reduces to. Only LoRA adapters train; the base is the KL reference
(adapters switched off), so no second copy of the model is held.

Run where a GPU is free (a second Kaggle box, or after freeing GPU 1), with the drive the questions came from:
    python -m sabha.deskgym export --n 600 --out gym.jsonl
    SABHA_DRIVE=<data>/drive python scripts/train_grpo.py --gym gym.jsonl --steps 80
    --smoke: 2 tiny steps (works on a CPU), to check the loop end to end.
Writes <out>/log.jsonl (reward, accuracy, loss, KL per step) and the adapter in <out>/adapter.
"""

import argparse
import json
import random
import sys
import time
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sabha import deskgym  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gym", required=True)
    ap.add_argument("--model", default="Qwen/Qwen2.5-0.5B-Instruct")
    ap.add_argument("--steps", type=int, default=80)
    ap.add_argument("--batch", type=int, default=4, help="questions per step")
    ap.add_argument("--group", type=int, default=6, help="answers sampled per question")
    ap.add_argument("--max-new", type=int, default=160)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--beta", type=float, default=0.02)
    ap.add_argument("--eval", type=int, default=40, help="held-out questions, scored greedily before and after")
    ap.add_argument("--out", default="runs/grpo_deskgym")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    if a.smoke:
        a.steps, a.batch, a.group, a.max_new, a.eval = 2, 2, 2, 48, 2
    random.seed(a.seed)
    torch.manual_seed(a.seed)

    import peft.import_utils as _pi
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer
    # the Kaggle image has torchao 0.10, which peft refuses (ImportError at get_peft_model); LoRA here never needs it
    _pi.is_torchao_available = lambda: False
    try:
        import peft.tuners.lora.torchao as _pt
        _pt.is_torchao_available = lambda: False
    except Exception:  # noqa: BLE001
        pass

    items = [json.loads(ln) for ln in open(a.gym, encoding="utf-8") if ln.strip()]
    ev, tr = items[-a.eval:], items[:-a.eval] or items
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if dev == "cuda" else torch.float32  # T4: fp16, never bf16
    tok = AutoTokenizer.from_pretrained(a.model)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    base = AutoModelForCausalLM.from_pretrained(a.model, torch_dtype=dtype).to(dev)
    base.gradient_checkpointing_enable()
    base.enable_input_require_grads()
    model = get_peft_model(base, LoraConfig(r=16, lora_alpha=32, lora_dropout=0.0, task_type="CAUSAL_LM",
                                            target_modules=["q_proj", "k_proj", "v_proj", "o_proj"]))
    for p in model.parameters():  # adapters in fp32: fp16 Adam steps underflow
        if p.requires_grad:
            p.data = p.data.float()
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=a.lr)
    con = deskgym.connect()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.jsonl", "a", encoding="utf-8")

    def prompt_text(it):  # text, not ids: newer transformers return an Encoding for return_tensors here
        return tok.apply_chat_template(it["messages"], add_generation_prompt=True, tokenize=False)

    @torch.no_grad()
    def generate(its, n, greedy=False):
        enc = tok([prompt_text(it) for it in its], return_tensors="pt", padding=True, add_special_tokens=False).to(dev)
        with torch.autocast(dev, dtype=dtype, enabled=dev == "cuda"):
            g = model.generate(**enc, max_new_tokens=a.max_new, do_sample=not greedy, temperature=1.0, top_p=0.95,
                               num_return_sequences=n, pad_token_id=tok.pad_token_id)
        return enc["input_ids"].repeat_interleave(n, 0), g[:, enc["input_ids"].shape[1]:]

    def evaluate(tag):
        model.eval()
        rs = []
        for i in range(0, len(ev), 4):
            _, comp = generate(ev[i:i + 4], 1, greedy=True)
            for it, c in zip(ev[i:i + 4], comp):
                rs.append(deskgym.score(it, tok.decode(c, skip_special_tokens=True), con)["reward"])
        acc = sum(r >= 1.0 for r in rs) / max(len(rs), 1)
        print(f"[{tag}] held-out accuracy {acc:.3f} over {len(rs)} questions (mean reward {sum(rs) / max(len(rs), 1):.3f})", flush=True)
        logf.write(json.dumps({"eval": tag, "accuracy": acc, "n": len(rs)}) + "\n")
        return acc

    def token_logps(ids, mask_from, attn):
        with torch.autocast(dev, dtype=dtype, enabled=dev == "cuda"):
            logits = model(input_ids=ids, attention_mask=attn).logits[:, :-1].float()
        lp = torch.log_softmax(logits, -1).gather(-1, ids[:, 1:, None])[..., 0]
        return lp[:, mask_from - 1:]

    acc0 = evaluate("before")
    for step in range(1, a.steps + 1):
        t0 = time.time()
        its = random.sample(tr, min(a.batch, len(tr)))
        model.eval()
        prompts, comps = generate(its, a.group)
        texts = [tok.decode(c, skip_special_tokens=True) for c in comps]
        rewards = torch.tensor([deskgym.score(its[i // a.group], t, con)["reward"] for i, t in enumerate(texts)])
        r = rewards.view(-1, a.group)
        adv = ((r - r.mean(1, keepdim=True)) / (r.std(1, keepdim=True) + 1e-4)).view(-1)
        keep = (r.std(1) > 0).repeat_interleave(a.group)  # a group where every answer scored the same teaches nothing
        info = {"step": step, "reward": round(rewards.mean().item(), 4), "acc": round((rewards >= 1).float().mean().item(), 4)}
        if keep.any():
            model.train()
            ids = torch.cat([prompts, comps], 1)[keep]
            P = prompts.shape[1]
            cmask = torch.ones_like(comps, dtype=torch.float)
            for i, c in enumerate(comps):  # answer tokens up to and including the first end-of-sequence
                eos = (c == tok.eos_token_id).nonzero()
                if len(eos):
                    cmask[i, eos[0, 0] + 1:] = 0
            cmask = cmask[keep]
            attn = (ids != tok.pad_token_id).long()  # left padding off in the prompt
            attn[:, P:] = cmask.long()  # nothing after the answer's end
            lp = token_logps(ids, P, attn)
            with torch.no_grad(), model.disable_adapter():
                ref = token_logps(ids, P, attn)
            d = ref - lp
            kl = torch.exp(d) - d - 1
            per_tok = -adv[keep, None].to(lp.device) * lp + a.beta * kl
            loss = ((per_tok * cmask).sum(1) / cmask.sum(1).clamp(min=1)).mean()
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_([p for p in model.parameters() if p.requires_grad], 1.0)
            opt.step()
            info.update(loss=round(loss.item(), 4), kl=round(((kl * cmask).sum() / cmask.sum()).item(), 5), used=int(keep.sum()))
        else:
            info.update(skipped="every group scored the same")
        info["secs"] = round(time.time() - t0, 1)
        print(json.dumps(info), flush=True)
        logf.write(json.dumps(info) + "\n")
        logf.flush()
    acc1 = evaluate("after")
    model.save_pretrained(out / "adapter")
    print(f"held-out accuracy {acc0:.3f} -> {acc1:.3f}; adapter in {out / 'adapter'}")


if __name__ == "__main__":
    main()
