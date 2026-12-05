# Brief for zai-org/GLM-OCR

*(Written by the orchestrator, bench v2, task "Read handwriting". Copied from the box; the last attempt note is cut.)*

**Task:** Each image is one line of handwritten English. Type out exactly what it says.

**What must come back:** text per input (the text in the image, exactly)

**Why this model:** next best by downloads, likes and search hits

## Plan

1. Construct a strict prompt instructing the model to transcribe the handwritten English text exactly, preserving punctuation and casing, without adding conversational filler. 2. Invoke the `zai-org/GLM-OCR` model using the 'vlm' engine with the image and the constructed prompt. 3. Extract the raw text from the model's response, stripping any JSON markers or conversational prefixes/suffixes. 4. Compare the extracted text against the provided ground truth examples for accuracy.

## Context

The task is Optical Character Recognition (OCR) on 30 images containing single lines of handwritten English. The target model is `zai-org/GLM-OCR`, a 1.33B parameter vision-language model fine-tuned for text recognition (including formulas and tables). It runs in fp16 on an NVIDIA T4. Accuracy is critical; hallucination or extra commentary must be avoided.

## How it is called

```json
{
 "template": "Transcribe the handwritten English text in this image exactly as it appears, including ALL punctuation, capitalization, and spacing. DO NOT correct ANY spelling, grammar, or typos. If a word looks like 'vector' but should be 'water', output what you see ('vector'). Output ONLY the raw transcribed text string with no quotes.",
 "max_new_tokens": 128,
 "model": "zai-org/GLM-OCR",
 "engine": "vlm",
 "params": 1330000000.0
}
```

## Success looks like

The extracted text matches the ground truth character-for-character (case-sensitive, punctuation-sensitive). No extra words like 'Here is the text:' are present.

## Changes after the trial

- attempt 1: The model shows strong overall performance (93% on knowns) but suffers from specific hallucinations ('vector' vs 'water', 'Land' vs 'Laud') and punctuation errors, likely due to the lack of a strict negative constraint in the prompt. Tightening the instruction to explicitly forbid correction or completion of text should reduce these errors without needing to switch models.
- attempt 2: (cut in the copy)

Result: CER 4.08% on 30 test lines, 0.59 s per line.
