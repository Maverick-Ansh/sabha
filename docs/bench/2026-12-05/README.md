# Specialists bench, 2026-12-05

Sabha's orchestrator (Qwen3.5-9B AWQ 4-bit on vLLM, GPU 0) gets a task brief and its inputs. It searches Hugging Face,
reads model cards, shortlists three, writes a brief for each ("the successor"), runs it on the bay (GPU 1), reviews the
trial, then fixes the brief, switches model, or keeps it. The **generalist** is the same 9B answering the task itself.
Same inputs, same graders. Kaggle 2x Tesla T4. Raw numbers: [results.json](results.json).

## Final numbers (best run per task)

| task | metric | specialist | hired | 9B generalist | Qwen4-35B-A3B | specialist s/input | 9B s/input |
|---|---|---|---|---|---|---|---|
| Names in news (NER) | entity F1 | 0.857 | dbmdz/bert-large-cased-finetuned-conll03-english | **0.886** | 0.736 | 0.042 | 0.675 |
| Finance tweet mood | accuracy | **0.867** (v1) / 0.767 (v2) | mrm8488 distilroberta (v1), FinBERT (v2) | 0.767 | 0.700 | 0.012 | 0.316 |
| Prompt injection | accuracy | 0.733 | protectai/deberta-v3-base-prompt-injection-v2 | **0.833** | 0.767 | 0.036 | 0.348 |
| Emotion | accuracy | **0.767** | j-hartmann/emotion-english-distilroberta-base | 0.633 | 0.600 | 0.013 | 0.308 |
| Math word problems | exact answer | 0.767 | Fardan/Qwen2.5-1.5B-Instruct-Math-Reasoning-GRPO-Tuned | **1.000** | 0.967 | 3.23 | 2.66 |
| Python functions | pass@1 | 0.650 (v2) | Qwen/Qwen2.5-3B-Instruct | 0.800 | **0.850** | 3.15 | 3.16 |
| English to Hindi | chrF | 48.0 (v2b) | facebook/mbart-large-50-many-to-many-mmt | 49.8 | **51.2** | 0.23 | 0.58 |
| News summaries | ROUGE-L | 21.1 (v2b) | Qwen/Qwen2.5-7B-Instruct | 21.0 | **24.4** | 3.08 | 1.88 |
| Speech to text | WER (lower better) | **5.9** (v2b) | distil-whisper/distil-large-v3 | cannot | cannot | 0.39 | - |
| Handwriting | CER (lower better) | **4.1** | zai-org/GLM-OCR | cannot | cannot | 0.59 | - |

v2 and v2b give both sides the same 5 worked examples (the specialist trials are scored on them, the generalist gets
them few-shot). v1 had none.

## What it shows

1. **Specialists win where the 9B cannot go (audio, images) and on speed.** Classifiers answer 10 to 25 times faster
   than the 9B. On quality they win two text tasks (emotion, and finance in v1), tie or lose the rest.
2. **Five worked examples help the 9B more than they help model choice.** NER went 0.764 -> 0.886 for the 9B with
   5 examples. For choosing, 5 examples are coarse: the finance bake-off picked FinBERT 4/5 over mrm8488 3/5, and on
   the test mrm8488 is the better model (0.867 vs 0.767).
3. **The orchestrator's judgment was the weak link, not the search.** The search found the right model family almost
   every time (CoNLL NER, financial PhraseBank, j-hartmann, Whisper, NLLB/mBART, GLM-OCR). The losses came from the
   reviewer turning down good models without an answer key (v1), from bay bugs (language codes, decoder-only MT,
   case-sensitive scoring), and from code tasks where nothing checks the answers.
4. **Qwen4-35B-A3B fits on both T4s** (llama.cpp, UD-Q4_K_XL, per-layer embeddings on the CPU, 12.2 + 13.0 GB of
   15.4 GB) at 29.8 tok/s for one stream and 48.6 tok/s for four. It beats the 9B on writing (code, translation,
   summaries) and loses on labelling, at 2 to 3 times the time per input. It takes both GPUs, so there is no bay
   beside it.

## Bugs found by the bench (all fixed on feat/specialists)

| seen | fix |
|---|---|
| v1: 9B turns down good models over a few answers it dislikes | worked examples with known answers, scored every trial; switch only when plainly unable; bake-off picks the best that ran |
| v1 math: briefed to answer with the bare number; review claimed all correct at 23% | reasoning tasks keep step-by-step; the final review sees the example check or says it cannot be sure |
| answers cut off at max_new_tokens, model switched | bay counts cut-off answers; one forced cap raise before any switch |
| mBART given `en` (needs `en_XX`); NLLB codes stripped | bay probes the tokenizer's vocabulary for the right spelling |
| NLLB translated a text prefix | no prefix for language-token MT models; MADLAD gets `<2xx>` |
| Hy-MT2 (decoder-only) loaded as seq2seq | decoder-only "translation" models run as chat |
| fallback hired t5-base (German) for Hindi at 0.2% | a fallback under 30% on the examples is refused; a second shortlist round hires from the rest |
| Whisper scored 0% vs ALL-CAPS LibriSpeech | example agreement ignores case and punctuation |
| Kaggle froze the root disk after ~86 GB written | caches and temp on /kaggle/working; downloads must fit free disk; evict a model when the job moves on (huggingface_hub 1.x shared blob store) |

## The successor briefs

Each hire writes `brief.md` (task, why this model, plan, context, how it is called, what success looks like, changes
after each trial) and `report.md` (how it searched, every attempt and verdict, the review). Two real ones from this
run: [examples/ocr-brief.md](examples/ocr-brief.md), [examples/asr-report.md](examples/asr-report.md).
