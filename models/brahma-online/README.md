# BRAHMA Online — small model for Project BRAHMA

The model the **Online BRAHMA** option in the Project BRAHMA web app downloads from this repository and runs inside the browser.

| | |
|---|---|
| File | `brahma-online-v1.json` (~200 KB: weights + answer bank) |
| Type | fastText-style classifier: hashed word uni/bi-grams + character trigrams → 32-d embedding (mean) → linear → softmax |
| Size | 131,798 parameters (embedding table int8-quantised) |
| Classes | 21 BRAHMA topics (what, founder, labs, pipeline, runtime, modules, models, memory, install, docs, milestone, status, license, links, media, demos, ui, lifecycle, org, greet, thanks) + `oos` (outside BRAHMA) |
| Languages | English, Hinglish (Roman Hindi), Devanagari Hindi; every spelling of "BRAHMA" (Brahma / bramha / ब्रह्मा / ब्रम्हा …) is normalised to one token |
| Training | `train.py`, pure numpy, ~10 seconds on a CPU. Data = `kb.json` (keywords, answers) + generated and hand-written questions |

## What it is — and is not
It is a **small trained intent model with a curated answer bank**. It reads a question, decides which BRAHMA topic it is about (or that it is outside BRAHMA), and returns that topic's answer from `kb.json`. It does **not** generate new text, so it cannot answer details that are not in `kb.json`; for those the app says it has no solid source. It is a placeholder to be replaced by BRAHMA's own generative models later.

## Measured quality (classifier only, before the app's confidence rules)
* 54 hand-written questions used while tuning: 54/54 (optimistic — training phrasings were adjusted after the first run, which scored 49/54).
* 34 fresh questions written afterwards and never used for tuning: **28/34 (≈82%)**.

Typical mistakes: unusual phrasings ("is project ko kis ne shuru kiya") and general coding questions that share words with the install topic. The app adds two safety rules: low confidence → "no solid source" (if the question mentions BRAHMA) or "outside BRAHMA"; and a question that does not mention BRAHMA must be ≥90% sure.

## Update the knowledge or retrain
1. Edit `kb.json` (answers `hi` / `en`, keywords `k`, example questions `qh` / `qe`) and, if you like, `PARA` in `train.py`.
2. `python3 train.py` → writes a new `brahma-online-v1.json` and prints both test scores.
3. Commit the JSON. The app fetches it fresh each session — **no app release is needed**.

The app loads `https://raw.githubusercontent.com/ramendrarajput/Indian-AI-Research-Lab/main/models/brahma-online/brahma-online-v1.json`; keep that path (or change `ABO.URL` in `index.html`). `parity.json` holds reference outputs that prove the browser code and `train.py` compute identical features.
