"""3-Band Multi-Layer Residual Stream Tap for Sabha World Model (ADITI / Shrishti).

Extracts early-mid (~40%), causal world-state sweet-spot (~60%), and late-mid epistemic (~78%)
hidden states from a frozen Host LLM (default Qwen/Qwen2.5-Coder-1.5B-Instruct, ~3.1 GB VRAM in fp16).
"""
from __future__ import annotations

import json
import os
import time
from typing import Dict, List, Tuple

import torch
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

BANDS_28 = ([10, 11, 12], [16, 17, 18], [21, 22, 23])


def get_layer_bands(n_layers: int) -> Tuple[List[int], List[int], List[int]]:
    if n_layers == 28:
        return BANDS_28

    def _band(c: float) -> List[int]:
        m = max(2, min(n_layers - 1, int(round(n_layers * c))))
        return [m - 1, m, min(n_layers, m + 1)]

    return (_band(0.40), _band(0.60), _band(0.78))


class MultiBandHostLLMTap:
    def __init__(self, model_name: str = "Qwen/Qwen2.5-Coder-1.5B-Instruct", device: str = "cuda:0", max_length: int = 448):
        self.model_name = model_name
        self.device = device
        self.max_length = max_length
        self.tokenizer = AutoTokenizer.from_pretrained(model_name, trust_remote_code=False)
        if self.tokenizer.pad_token is None:
            self.tokenizer.pad_token = self.tokenizer.eos_token
        self.tokenizer.padding_side = "right"

        dtype = torch.float16 if str(device).startswith("cuda") else torch.float32
        self.model = AutoModelForCausalLM.from_pretrained(
            model_name, torch_dtype=dtype, device_map={"": device}, trust_remote_code=False
        ).eval()
        for p in self.model.parameters():
            p.requires_grad_(False)

        self.n_layers = self.model.config.num_hidden_layers
        self.d_model = self.model.config.hidden_size
        self.bands = get_layer_bands(self.n_layers)

    @torch.no_grad()
    def _pool_3bands(self, hidden_states, attention_mask, start_indices=None) -> torch.Tensor:
        B = attention_mask.shape[0]
        lengths = attention_mask.sum(dim=1).long()
        last_idx = (lengths - 1).clamp(min=0)

        span_mask = attention_mask.float().clone()
        if start_indices is not None:
            for b, st in enumerate(start_indices):
                st_c = min(max(0, st), max(0, int(lengths[b].item()) - 1))
                if st_c > 0:
                    span_mask[b, :st_c] = 0.0
        denom = span_mask.sum(dim=1, keepdim=True).clamp(min=1.0)
        b_arange = torch.arange(B, device=attention_mask.device)

        band_vecs = []
        for layer_ids in self.bands:
            mid = torch.stack([hidden_states[i] for i in layer_ids], dim=0).mean(dim=0).float()
            last_v = mid[b_arange, last_idx]
            mean_v = (mid * span_mask.unsqueeze(-1)).sum(dim=1) / denom
            band_vecs.append(0.5 * mean_v + 0.5 * last_v)
        return torch.stack(band_vecs, dim=1)

    @torch.no_grad()
    def encode_texts(self, texts: List[str], batch_size: int = 20) -> torch.Tensor:
        outs = []
        for i in range(0, len(texts), batch_size):
            enc = self.tokenizer(
                texts[i : i + batch_size], return_tensors="pt", padding=True,
                truncation=True, max_length=self.max_length,
            ).to(self.device)
            out = self.model.model(**enc, output_hidden_states=True, use_cache=False)
            outs.append(self._pool_3bands(out.hidden_states, enc["attention_mask"]).cpu().half())
            del out
        return torch.cat(outs, dim=0)

    @torch.no_grad()
    def encode_actions_with_softmax(self, prefixes: List[str], actions: List[str], batch_size: int = 16):
        a_vecs, nlls, ents = [], [], []
        for i in range(0, len(prefixes), batch_size):
            pb = prefixes[i : i + batch_size]
            ab = actions[i : i + batch_size]
            full = [p + a for p, a in zip(pb, ab)]
            pref_lens = [
                len(self.tokenizer.encode(p, add_special_tokens=True, truncation=True, max_length=self.max_length - 20))
                for p in pb
            ]
            enc = self.tokenizer(
                full, return_tensors="pt", padding=True, truncation=True, max_length=self.max_length
            ).to(self.device)
            out = self.model.model(**enc, output_hidden_states=True, use_cache=False)
            a_vecs.append(self._pool_3bands(out.hidden_states, enc["attention_mask"], start_indices=pref_lens).cpu().half())

            last_h = out.last_hidden_state
            lengths = enc["attention_mask"].sum(dim=1).long()
            b_nll, b_ent = [], []
            for b, pl in enumerate(pref_lens):
                st = max(0, min(pl - 1, int(lengths[b].item()) - 2))
                en = max(st + 1, int(lengths[b].item()) - 1)
                lg = self.model.lm_head(last_h[b, st:en, :]).float()
                tgt = enc["input_ids"][b, st + 1 : en + 1]
                lp = F.log_softmax(lg, dim=-1)
                tok_nll = -lp.gather(-1, tgt.unsqueeze(-1)).squeeze(-1)
                tok_ent = -(lp.exp() * lp).sum(dim=-1)
                b_nll.append(tok_nll.mean().cpu())
                b_ent.append(tok_ent.mean().cpu())
            nlls.append(torch.stack(b_nll))
            ents.append(torch.stack(b_ent))
            del out
        return torch.cat(a_vecs, dim=0), torch.cat(nlls, dim=0), torch.cat(ents, dim=0)


def extract_dataset_latents(
    dataset_jsonl: str,
    out_pt: str,
    *,
    model_name: str = "Qwen/Qwen2.5-Coder-1.5B-Instruct",
    device: str = "cuda:0",
    tap: MultiBandHostLLMTap | None = None,
) -> dict:
    """Single-GPU clean extraction (works on cuda:1 right alongside vLLM on cuda:0)."""
    t0 = time.time()
    with open(dataset_jsonl, "r", encoding="utf-8") as f:
        samples = [json.loads(ln) for ln in f if ln.strip()]
    own_tap = tap is None
    if tap is None:
        tap = MultiBandHostLLMTap(model_name=model_name, device=device, max_length=448)
    print(f"[tap | {device}] Extracting 3-band latents for {len(samples)} transitions...", flush=True)

    g_txts = [f"[GOAL_BASIN]\n{s['goal_text']}" for s in samples]
    ug = list(dict.fromkeys(g_txts))
    g_map = {t: i for i, t in enumerate(ug)}
    g_all = tap.encode_texts(ug, batch_size=24)[[g_map[t] for t in g_txts]]

    s_txts = [f"[GOAL]\n{s['goal_text']}\n[STATE]\n{s['state_text']}" for s in samples]
    us = list(dict.fromkeys(s_txts))
    s_map = {t: i for i, t in enumerate(us)}
    q_all = tap.encode_texts(us, batch_size=20)[[s_map[t] for t in s_txts]]

    prefs = [f"[GOAL]\n{s['goal_text']}\n[STATE]\n{s['state_text']}\n[CANDIDATE_ACTION]\n" for s in samples]
    acts = [s["action_text"] for s in samples]
    a_all, nll, ent = tap.encode_actions_with_softmax(prefs, acts, batch_size=16)

    n_txts = [f"[GOAL]\n{s['goal_text']}\n[STATE]\n{s['next_state_text']}" for s in samples]
    un = list(dict.fromkeys(n_txts))
    n_map = {t: i for i, t in enumerate(un)}
    zn_all = tap.encode_texts(un, batch_size=20)[[n_map[t] for t in n_txts]]

    payload = {
        "model_name": tap.model_name,
        "bands": tap.bands,
        "d_model": tap.d_model,
        "q_llm": q_all,
        "a_llm": a_all,
        "g_llm": g_all,
        "z_next_llm": zn_all,
        "softmax_nll": nll.float(),
        "softmax_entropy": ent.float(),
        "meta": samples,
    }
    os.makedirs(os.path.dirname(os.path.abspath(out_pt)), exist_ok=True)
    torch.save(payload, out_pt)
    if own_tap:
        del tap
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    print(f"[tap | {device}] Saved {len(samples)} transitions -> {out_pt} in {time.time() - t0:.1f}s", flush=True)
    return payload
