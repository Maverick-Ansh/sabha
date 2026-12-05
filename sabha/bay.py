"""Bay: run one Hugging Face specialist over a batch of inputs, on the GPU kept free for specialists
(sabha/specialists.py picks the model and writes the spec; this file only runs it).

    python -m sabha.bay run --spec spec.json --inputs in.jsonl --out out.jsonl [--limit N]

Each input line is {"id", "text" | "audio" (a file path) | "image" (a file path)}. Each output line is
{"id", "raw", "err"}: raw is what the model gave, before the task's own post-processing (labels mapped, numbers
pulled out). The last stdout line is a JSON summary: ok, load_s, run_s, device, peak_mb, n, errors, info.

Engines (spec["engine"]):
  classify   a sequence classifier: raw = {"label", "scores"} with the model's own label names
  zeroshot   an NLI model with candidate labels (spec["labels"]): raw = {"label", "scores"}
  tokens     a token classifier (named entities): raw = [{"text", "type", "score"}] with the model's own types
  seq2seq    an encoder-decoder (translation, summaries): raw = text. spec: prefix, src_lang, tgt_lang, gen
  chat       a causal language model: raw = text. spec: system, template ("{input}"), max_new_tokens, quant
  asr        speech to text: raw = text. spec: call_kwargs (for Whisper, e.g. {"language": "en"})
  ocr        an image-to-text encoder-decoder (TrOCR and the like): raw = text
  vlm        an image + prompt chat model: raw = text. spec: template (the prompt), max_new_tokens

The model runs with the code Transformers ships: a repo that needs its own code (trust_remote_code) is refused.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback

os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")

ENGINES = ("classify", "zeroshot", "tokens", "seq2seq", "chat", "asr", "ocr", "vlm")


def _torch():
    import torch
    return torch


def _device():
    torch = _torch()
    return "cuda:0" if torch.cuda.is_available() else "cpu"


def _dtype(spec: dict, params: float | None = None):
    torch = _torch()
    want = str(spec.get("dtype") or "").lower()
    if want in ("float32", "fp32"):
        return torch.float32
    if want in ("float16", "fp16", "half"):
        return torch.float16
    if not torch.cuda.is_available():
        return torch.float32
    # small encoder-decoders (T5, Marian, NLLB) can overflow in fp16; they fit in fp32 easily
    if params is not None and params < 1.2e9 and spec.get("engine") in ("seq2seq", "classify", "tokens", "zeroshot"):
        return torch.float32
    return torch.float16


def _params(model) -> float:
    try:
        return float(sum(p.numel() for p in model.parameters()))
    except Exception:  # noqa: BLE001
        return 0.0


def _batches(items: list, n: int):
    for i in range(0, len(items), max(1, n)):
        yield items[i:i + n]


def _audio(path: str):
    import numpy as np
    import soundfile as sf
    arr, sr = sf.read(path, dtype="float32", always_2d=False)
    if getattr(arr, "ndim", 1) > 1:
        arr = arr.mean(axis=1)
    if sr != 16000:
        import librosa
        arr = librosa.resample(np.asarray(arr), orig_sr=sr, target_sr=16000)
        sr = 16000
    return {"raw": arr, "sampling_rate": sr}


def _image(path: str):
    from PIL import Image
    return Image.open(path).convert("RGB")


# ---------------------------------------------------------------- engines: each returns (run_batch(items) -> raws, info)


def load_classify(spec: dict):
    torch = _torch()
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(spec["model"])
    model = AutoModelForSequenceClassification.from_pretrained(spec["model"])
    model = model.to(dtype=_dtype(spec, _params(model)), device=_device()).eval()
    id2label = {int(k): str(v) for k, v in (model.config.id2label or {}).items()}

    def run(batch):
        enc = tok([x.get("text") or "" for x in batch], padding=True, truncation=True, max_length=int(spec.get("max_length") or 512),
                  return_tensors="pt").to(model.device)
        with torch.no_grad():
            logits = model(**enc).logits.float()
        if getattr(model.config, "problem_type", "") == "multi_label_classification":
            probs = torch.sigmoid(logits)
        else:
            probs = torch.softmax(logits, -1)
        out = []
        for row in probs.cpu().tolist():
            order = sorted(range(len(row)), key=lambda i: -row[i])
            out.append({"label": id2label.get(order[0], str(order[0])),
                        "scores": {id2label.get(i, str(i)): round(row[i], 4) for i in order[:5]}})
        return out
    return run, {"labels": list(id2label.values()), "params": _params(model)}


def load_zeroshot(spec: dict):
    from transformers import pipeline
    labels = [str(x) for x in spec.get("labels") or []]
    if not labels:
        raise ValueError("a zeroshot spec needs labels")
    pipe = pipeline("zero-shot-classification", model=spec["model"], device=0 if _device() != "cpu" else -1)
    hyp = spec.get("hypothesis_template") or "This example is {}."

    def run(batch):
        res = pipe([x.get("text") or "" for x in batch], candidate_labels=labels, hypothesis_template=hyp, multi_label=False)
        res = res if isinstance(res, list) else [res]
        return [{"label": r["labels"][0], "scores": {lab: round(float(s), 4) for lab, s in zip(r["labels"], r["scores"])}} for r in res]
    return run, {"labels": labels, "params": _params(pipe.model)}


def load_tokens(spec: dict):
    from transformers import pipeline
    # "first": a word takes the tag of its first piece, so "Botes" never comes back as "Bo" + "##tes" (seen with "simple")
    dev = 0 if _device() != "cpu" else -1
    try:
        pipe = pipeline("token-classification", model=spec["model"], aggregation_strategy=spec.get("aggregation") or "first", device=dev)
    except ValueError:  # "first" needs a fast tokenizer with offsets
        pipe = pipeline("token-classification", model=spec["model"], aggregation_strategy="simple", device=dev)
    labels = sorted({str(v) for v in (pipe.model.config.id2label or {}).values()})

    def run(batch):
        res = pipe([x.get("text") or "" for x in batch])
        if batch and res and isinstance(res[0], dict):  # one input came back unwrapped
            res = [res]
        out = []
        for ents in res:
            out.append([{"text": str(e.get("word", "")).strip(), "type": str(e.get("entity_group") or e.get("entity") or ""),
                         "score": round(float(e.get("score", 0)), 4)} for e in ents])
        return out
    return run, {"labels": labels, "params": _params(pipe.model)}


# ISO 639-1 -> the FLORES-200 codes NLLB uses (the common ones; others pass through)
FLORES = {"en": "eng_Latn", "hi": "hin_Deva", "bn": "ben_Beng", "ta": "tam_Taml", "te": "tel_Telu", "mr": "mar_Deva",
          "gu": "guj_Gujr", "kn": "kan_Knda", "ml": "mal_Mlym", "pa": "pan_Guru", "ur": "urd_Arab", "ne": "npi_Deva",
          "fr": "fra_Latn", "de": "deu_Latn", "es": "spa_Latn", "it": "ita_Latn", "pt": "por_Latn", "ru": "rus_Cyrl",
          "zh": "zho_Hans", "ja": "jpn_Jpan", "ko": "kor_Hang", "ar": "arb_Arab", "tr": "tur_Latn", "nl": "nld_Latn"}


def _lang_codes(tok) -> set:
    known = set()
    for attr in ("lang_code_to_id", "fairseq_lang_to_ids", "lang_token_to_id"):
        known |= set((getattr(tok, attr, None) or {}).keys())
    known |= {t for t in (getattr(tok, "additional_special_tokens", None) or []) if isinstance(t, str)
              and re.fullmatch(r"(__)?[a-z]{2,3}(_[A-Za-z]{2,4})?(__)?", t)}
    return known


def _tok_id(tok, t: str):
    """The id of a whole token, or None when the tokenizer does not have it as one token."""
    try:
        i = tok.convert_tokens_to_ids(t)
    except Exception:  # noqa: BLE001
        return None
    return None if i is None or i == tok.unk_token_id else i


def lang_code(tok, code: str) -> str | None:
    """The tokenizer's own spelling of a language code: 'hi' -> 'hi_IN' (mBART-50), 'hin_Deva' (NLLB), 'hi' (M2M100).
    None when this tokenizer has no such language token (a one-language model). The orchestrator writes plain ISO codes;
    each multilingual family spells them its own way (seen: mBART got 'en'). The codes are probed in the vocabulary itself:
    this transformers keeps NLLB's codes there, not in the attributes, and a guard that only read the attributes stripped
    NLLB's target language, so it wrote Punjabi, Tamil and Sotho for Hindi."""
    if not code:
        return None
    base = code.split("_")[0].split("-")[0].strip("_").lower()
    if hasattr(tok, "get_lang_token"):  # M2M100: takes "hi" and wraps it as "__hi__" itself
        return base if _tok_id(tok, tok.get_lang_token(base)) is not None else None
    bare = re.fullmatch(r"[a-z]{2,3}", code) is not None  # "hi" is also an ordinary word piece in NLLB's vocabulary:
    cands = ([] if bare else [code]) + [FLORES.get(base), f"{base}_XX"]  # a bare code tries the language-token spellings first
    for cand in cands:
        if cand and _tok_id(tok, cand) is not None:
            return cand
    known = _lang_codes(tok)
    for k in sorted(known):  # hi -> hi_IN
        if k.strip("_").lower().startswith(base + "_") and _tok_id(tok, k) is not None:
            return k
    return code if code in known else None


def load_seq2seq(spec: dict):
    torch = _torch()
    from transformers import AutoConfig, AutoModelForSeq2SeqLM, AutoTokenizer
    cfg = AutoConfig.from_pretrained(spec["model"])
    if not getattr(cfg, "is_encoder_decoder", False):  # a decoder-only model tagged translation/summarization (seen: Hy-MT2):
        task = str(spec.get("prefix") or spec.get("system") or "").strip()  # run it as a chat model with the same instruction
        if not task:
            task = f"Translate the text into {spec.get('tgt_lang')}. Reply with the translation only." if spec.get("tgt_lang") else "Do the task. Reply with the result only."
        run, info = load_chat({**spec, "engine": "chat", "system": task, "template": "{input}"})
        return run, {**info, "note": "decoder-only model: run as chat"}
    tok = AutoTokenizer.from_pretrained(spec["model"])
    # each code the tokenizer does not have as a token is dropped: a one-language model (BART, T5, Pegasus) ignores
    # them (seen: eng_Latn sent to distilbart for summaries)
    asked_tgt = str(spec.get("tgt_lang") or "")
    spec = {**spec, "src_lang": lang_code(tok, spec.get("src_lang")), "tgt_lang": lang_code(tok, spec.get("tgt_lang"))}
    note = ""
    if spec.get("tgt_lang") and spec.get("prefix"):  # NLLB/mBART/M2M take the language as a token: a text prefix is just
        spec = {**spec, "prefix": ""}  # more text to translate (seen: "translate from eng_Latn to hin_Deva:" came out in Hindi)
        note = "prefix dropped: the target language is a token"
    if asked_tgt and not spec.get("tgt_lang"):  # MADLAD-400 marks the target with a "<2xx>" token at the start of the input
        base = asked_tgt.split("_")[0].split("-")[0].lower()
        base = {v.split("_")[0]: k for k, v in FLORES.items()}.get(base, base)  # hin -> hi
        if _tok_id(tok, f"<2{base}>") is not None:
            spec = {**spec, "prefix": f"<2{base}> "}
            note = f"target marked with <2{base}>"
    if spec.get("src_lang"):
        try:
            tok = AutoTokenizer.from_pretrained(spec["model"], src_lang=spec["src_lang"])
        except (TypeError, ValueError, KeyError):
            pass
        if hasattr(tok, "src_lang"):
            try:
                tok.src_lang = spec["src_lang"]
            except (KeyError, ValueError):
                pass
    model = AutoModelForSeq2SeqLM.from_pretrained(spec["model"])
    model = model.to(dtype=_dtype(spec, _params(model)), device=_device()).eval()
    gen = {"max_new_tokens": int(spec.get("max_new_tokens") or 256), "num_beams": 4}
    gen.update({k: v for k, v in (spec.get("gen") or {}).items() if k in ("num_beams", "max_new_tokens", "min_new_tokens", "length_penalty",
                                                                          "no_repeat_ngram_size", "early_stopping", "repetition_penalty")})
    if spec.get("tgt_lang"):
        tl = spec["tgt_lang"]
        tid = tok.get_lang_id(tl) if hasattr(tok, "get_lang_id") else tok.convert_tokens_to_ids(tl)
        if tid is None or tid == tok.unk_token_id:
            raise ValueError(f"the tokenizer does not know the target language code {tl!r}")
        gen["forced_bos_token_id"] = tid
    prefix = str(spec.get("prefix") or "")

    def run(batch):
        enc = tok([prefix + (x.get("text") or "") for x in batch], padding=True, truncation=True,
                  max_length=int(spec.get("max_length") or 1024), return_tensors="pt").to(model.device)
        with torch.no_grad():
            outs = model.generate(**enc, **gen)
        return [t.strip() for t in tok.batch_decode(outs, skip_special_tokens=True)]
    return run, {"params": _params(model), "gen": {k: v for k, v in gen.items()}, "src_lang": spec.get("src_lang"), "tgt_lang": spec.get("tgt_lang"),
                 "prefix": prefix, **({"note": note} if note else {})}


def _bnb(spec: dict, params_hint: float):
    if str(spec.get("quant") or "") == "4bit" or (not spec.get("quant") and params_hint > 4.6e9):
        torch = _torch()
        from transformers import BitsAndBytesConfig
        return BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_compute_dtype=torch.float16, bnb_4bit_quant_type="nf4")
    return None


def load_chat(spec: dict):
    torch = _torch()
    from transformers import AutoModelForCausalLM, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(spec["model"])
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    q = _bnb(spec, float(spec.get("params") or 0))
    kw = {"quantization_config": q, "device_map": {"": 0}} if q is not None else {}
    model = AutoModelForCausalLM.from_pretrained(spec["model"], dtype=torch.float16, **kw)
    if q is None:
        model = model.to(_device())
    model.eval()
    system = str(spec.get("system") or "").strip()
    template = str(spec.get("template") or "{input}")
    has_tpl = bool(getattr(tok, "chat_template", None))

    def prompt_of(text: str) -> str:
        user = template.replace("{input}", text)
        if not has_tpl:
            return (system + "\n\n" if system else "") + user + "\n"
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
        try:
            return tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False)
        except Exception:  # noqa: BLE001  (some templates refuse a system turn)
            merged = [{"role": "user", "content": (system + "\n\n" if system else "") + user}]
            return tok.apply_chat_template(merged, tokenize=False, add_generation_prompt=True)

    max_new = int(spec.get("max_new_tokens") or 512)

    def run(batch):
        prompts = [prompt_of(x.get("text") or "") for x in batch]
        enc = tok(prompts, return_tensors="pt", padding=True, add_special_tokens=False).to(model.device)
        with torch.no_grad():
            outs = model.generate(**enc, max_new_tokens=max_new, do_sample=False, pad_token_id=tok.pad_token_id)
        new = outs[:, enc["input_ids"].shape[1]:]
        if new.shape[1] >= max_new:  # rows still going at the cap were cut off (no end token, no padding after it)
            info["truncated"] += int((new[:, -1] != tok.pad_token_id).sum().item())
        return [t.strip() for t in tok.batch_decode(new, skip_special_tokens=True)]
    info = {"params": _params(model), "chat_template": has_tpl, "quant": "4bit" if q is not None else "fp16",
            "max_new_tokens": max_new, "truncated": 0}
    return run, info


def load_asr(spec: dict):
    torch = _torch()
    from transformers import pipeline
    pipe = pipeline("automatic-speech-recognition", model=spec["model"], device=0 if _device() != "cpu" else -1,
                    dtype=torch.float16 if _device() != "cpu" else torch.float32)
    call = dict(spec.get("call_kwargs") or {})
    gen = call.pop("generate_kwargs", None) or {}
    for k in ("language", "task"):
        if k in call:
            gen[k] = call.pop(k)

    def run(batch):
        audios = [_audio(x["audio"]) for x in batch]
        kw = dict(call)
        if gen:
            kw["generate_kwargs"] = gen
        res = pipe(audios, batch_size=len(audios), **kw)
        res = res if isinstance(res, list) else [res]
        return [str(r.get("text", "")).strip() for r in res]
    return run, {"params": _params(pipe.model)}


def load_ocr(spec: dict):
    torch = _torch()
    from transformers import AutoProcessor, VisionEncoderDecoderModel
    proc = AutoProcessor.from_pretrained(spec["model"])
    model = VisionEncoderDecoderModel.from_pretrained(spec["model"])
    model = model.to(dtype=_dtype(spec, 0) if _device() != "cpu" else torch.float32, device=_device()).eval()
    max_new = int(spec.get("max_new_tokens") or 128)

    def run(batch):
        imgs = [_image(x["image"]) for x in batch]
        pv = proc(images=imgs, return_tensors="pt").pixel_values.to(model.device, dtype=model.dtype)
        with torch.no_grad():
            outs = model.generate(pv, max_new_tokens=max_new, num_beams=int((spec.get("gen") or {}).get("num_beams") or 1))
        return [t.strip() for t in proc.batch_decode(outs, skip_special_tokens=True)]
    return run, {"params": _params(model)}


def load_vlm(spec: dict):
    torch = _torch()
    import transformers
    from transformers import AutoProcessor
    auto = getattr(transformers, "AutoModelForImageTextToText", None) or getattr(transformers, "AutoModelForVision2Seq")
    proc = AutoProcessor.from_pretrained(spec["model"])
    q = _bnb(spec, float(spec.get("params") or 0))
    kw = {"quantization_config": q, "device_map": {"": 0}} if q is not None else {}
    model = auto.from_pretrained(spec["model"], dtype=torch.float16, **kw)
    if q is None:
        model = model.to(_device())
    model.eval()
    prompt = str(spec.get("template") or "Read the text in this image. Reply with the text only.").replace("{input}", "")
    max_new = int(spec.get("max_new_tokens") or 256)
    if hasattr(proc, "tokenizer") and proc.tokenizer is not None:
        proc.tokenizer.padding_side = "left"

    def run(batch):
        out = []
        for x in batch:  # one image at a time: processors differ in how they batch images
            img = _image(x["image"])
            msgs = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": prompt}]}]
            text = proc.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False)
            enc = proc(text=[text], images=[img], return_tensors="pt").to(model.device)
            with torch.no_grad():
                gen = model.generate(**enc, max_new_tokens=max_new, do_sample=False)
            out.append(proc.batch_decode(gen[:, enc["input_ids"].shape[1]:], skip_special_tokens=True)[0].strip())
        return out
    return run, {"params": _params(model), "quant": "4bit" if q is not None else "fp16"}


LOADERS = {"classify": load_classify, "zeroshot": load_zeroshot, "tokens": load_tokens, "seq2seq": load_seq2seq,
           "chat": load_chat, "asr": load_asr, "ocr": load_ocr, "vlm": load_vlm}
DEFAULT_BATCH = {"classify": 32, "zeroshot": 8, "tokens": 16, "seq2seq": 8, "chat": 8, "asr": 8, "ocr": 8, "vlm": 1}


# ---------------------------------------------------------------- run


def run(spec: dict, items: list[dict], out_path: str | None) -> dict:
    torch = _torch()
    eng = spec.get("engine")
    if eng not in LOADERS:
        return {"ok": False, "error": f"unknown engine {eng!r}; one of {', '.join(ENGINES)}"}
    if spec.get("trust_remote_code"):
        return {"ok": False, "error": "this repo needs its own code (trust_remote_code), which the bay does not run"}
    t0 = time.time()
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    try:
        fn, info = LOADERS[eng](spec)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "stage": "load", "error": f"{type(e).__name__}: {e}"[:900], "trace": traceback.format_exc()[-1500:]}
    load_s = time.time() - t0
    t1, rows, errors = time.time(), [], 0
    for batch in _batches(items, int(spec.get("batch") or DEFAULT_BATCH.get(eng, 8))):
        try:
            raws = fn(batch)
            rows += [{"id": x["id"], "raw": r, "err": ""} for x, r in zip(batch, raws)]
        except Exception as e:  # noqa: BLE001  (try the batch one by one, so one bad input costs one answer)
            for x in batch:
                try:
                    rows.append({"id": x["id"], "raw": fn([x])[0], "err": ""})
                except Exception as e2:  # noqa: BLE001
                    errors += 1
                    rows.append({"id": x["id"], "raw": None, "err": f"{type(e2).__name__}: {e2}"[:300]})
            if errors >= max(3, len(items) // 2):
                break
            del e
    run_s = time.time() - t1
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    peak = torch.cuda.max_memory_allocated() / 2**20 if torch.cuda.is_available() else 0
    info = {k: v for k, v in info.items()}
    first_err = next((r["err"] for r in rows if r["err"]), "")
    return {"ok": errors < max(1, len(items)), "load_s": round(load_s, 1), "run_s": round(run_s, 2), "n": len(rows), "errors": errors,
            "first_error": first_err, "device": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
            "peak_mb": round(peak), "per_item_s": round(run_s / max(1, len(rows)), 4), "info": info}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sabha.bay")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--spec", required=True)
    r.add_argument("--inputs", required=True)
    r.add_argument("--out", default="")
    r.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)
    spec = json.load(open(a.spec, encoding="utf-8"))
    items = [json.loads(ln) for ln in open(a.inputs, encoding="utf-8") if ln.strip()]
    if a.limit:
        items = items[:a.limit]
    res = run(spec, items, a.out or None)
    print(json.dumps(res, ensure_ascii=False, default=str), flush=True)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
