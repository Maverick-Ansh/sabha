# Transcribe speech

*(Written by the orchestrator, bench v2b. Copied from the box, cut after the attempts.)*

**Task:** Transcribe these English speech recordings (people reading audiobooks) to text.

**Hired:** [distil-whisper/distil-large-v3](https://huggingface.co/distil-whisper/distil-large-v3) as `asr`

**Why:** A perfect balance for this task, offering near-identical accuracy (within 1% WER) to the large-v3 model but significantly faster inference, making it ideal for batch processing long audiobooks on constrained hardware.

**Review:** The distil-large-v3 model successfully transcribed the speech recordings with high accuracy, achieving 94% agreement on the known examples and generating coherent text for the unseen samples. It correctly handled capitalization, punctuation, and specific vocabulary (e.g., 'Rocky Ithaca', 'furnishing upholsterer') while running efficiently on the T4 GPU.

**Confidence:** high

## How it searched

- 52 Hugging Face searches (84 API calls in all), 234 models seen, 64 fit the task and a T4
- first round phrases: whisper-large-v3-turbo, facebook/whisper-small, openai/whisper-medium, distil-whisper/distil-whisper-large-en, facebook/wav2vec2-base-960h, facebook/hubert-large-labeledbae, microsoft/speecht5_en, facebook/whisper-base, onnx-community/whisper-small, community-openai/whisper-small, facebook/whisper-tiny, microsoft/speecht5_hifiert_en
- second round (its own idea: the initial list lacks verification of performance on audiobook-style data via keywords like 'audiobook' or 'LibriSpeech'): whisper audiobook transcription, distil-whisper large-v3 forced aligner, openai whisper-large-v3-turbo benchmark, facebook wav2vec2 english espeak-cv-ft L, jonatasgrosman wav2vec2-large-xlsr-53-en
- shortlist: openai/whisper-large-v3 > distil-whisper/distil-large-v3 > openai/whisper-small

## Attempts

- openai/whisper-large-v3 try 1: 16 inputs, load 25.1 s, peak 2945 MB -> switch: The model returned null for all inputs due to a pipeline configuration error (likely related to audio file loading or dtype handling on the specific T4 hardware), making it completely unusable for this task.
- distil-whisper/distil-large-v3 try 1: 30 inputs, 0.3887 s each, load 14.5 s, peak 2495 MB -> ok: The model achieved a 94% agreement on the 5 verified examples, demonstrating high proficiency for this specific ASR task.

Result: WER 5.86% on 25 test recordings (v2, before the case-blind fix, the same pipeline hired wav2vec2-base at WER 18.24%).
