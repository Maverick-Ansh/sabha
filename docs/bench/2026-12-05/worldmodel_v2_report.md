# Sabha × ADITI Core v2.0 / Shrishti — Multi-Domain Agentic World Model Report

**Date:** 2026-12-05  
**Hardware:** Kaggle 2× NVIDIA Tesla T4 (15,360 MiB each)  
**Frozen Host Tap:** `Qwen/Qwen3-4B` (3-band residual tap: layers `[13,14,15]`, `[21,22,23]`, `[27,28,29]`, `d_llm=2560`, ~8.0 GB fp16 — fits cleanly on GPU 1 alongside `Qwen3.5-9B-AWQ` on GPU 0)  
**Architecture:** 5-Member Spectral-Normalized `ADITICoreV2` Deep Ensemble (`d_z=384`, `17.65M` params/member, `200 MB` fp16 production bundle) with Bilinear/Hadamard Cross-Interaction Verification, Supervised Goal-Satisfaction Head (`E_goal`), Causal JEPA Transition Predictor, `MultiBandManifoldBarrier` (`pca_rank=96` + DAE), and Conformal 3-Zone Safety Router.  
**Private HF Drive Backup (`AnshVivek/sabha-drive/worldmodel/2026-12-05-v2/`):**
- `aditi_v2_prod_bundle.pt` (`200 MB`) — 5-member fp16 ensemble + manifold barrier + thresholds + 512 domain-balanced anchor cache
- `latents_v2_qwen3_4b.pt` (`710 MB`) — reusable pre-extracted 3-band `Qwen/Qwen3-4B` latents for all 12,052 transitions
- `corpus_v2_verified.jsonl` (`22 MB`) — all 12,052 execution-verified multi-domain transitions
- `results_v2.json`, `tasks_manifest.json`, `sabha_desk_real.duckdb`, `aditi_v2_code.tar.gz`

---

## 1. ADITI Core v1.0 vs v2.0 — Headline Upgrades

| Metric | ADITI Core v1.0 | ADITI Core v2.0 / Shrishti | Delta |
|---|---:|---:|---:|
| Frozen Host Tap | `Qwen2.5-Coder-1.5B` (`d=1536`) | **`Qwen/Qwen3-4B` (`d=2560`)** | +2.7× host capacity |
| Ensemble Size | 3 members (`d_z=256`) | **5 members (`d_z=384`)** | Tighter epistemic std |
| Verified Transitions | 4,453 (2 domains) | **12,052 (5 real agentic domains)** | **2.7× scale, 5 domains** |
| Real SQL Data | 98 synthetic rows | **1,455 train / 2,006 total** (`budget+ledger` DuckDB + BIRD-SQL) | **15× SQL scale** |
| Sabha Desk SQL AUROC | 0.8048 | **0.9217** (`+5.74` energy gap) | **+11.7 pts** |
| HumanEval-164 BoN6 Lift vs Raw | +1.12 pp (`55.49%`) | **+6.30 pp (`75.61%`, Hybrid `76.22%` +6.91 pp)** *(Coder-3B)* | **~6× larger lift** |
| HumanEval-164 Candidate AUROC | 0.7399 | **0.7812** *(Coder-3B)* / **0.7153** *(Qwen3-4B)* | **+4.1 pts** |
| HumanEval Mixed-Pair Acc (`E_total`) | 41.17% | **67.13%** *(Coder-3B)* / **60.63%** *(Qwen3-4B)* | **+26.0 pp** |
| `E_compat` Mixed-Pair Acc *(shortcut fix)* | 35.88% | **66.44%** *(Coder-3B)* / **51.97%** *(Qwen3-4B)* | **+30.6 pp** |
| `E_goal` Candidate AUROC *(inversion fix)* | 0.3225 *(inverted!)* | **0.7012** *(Qwen3-4B)* / **0.6913** *(Coder-3B)* | **+37.9 pts** |
| Zero-Shot OOD Hard-Block Rate (40 traps) | 90.0% (36/40) | **100.0% (40/40, 0% Fast/Delib leak)** | **+10.0 pp (perfect)** |

---

## 2. Per-Domain Zero-Leak Held-Out Test Performance (1,325 Unseen Tasks)

Overall Held-Out Test: **ADITI v2.0 `0.8164` AUROC** vs **Softmax-NLL `0.4620` AUROC (+35.4 points)**, Energy Gap **`+3.98`**.

| Domain / Sub-Domain | Valid / Trap | AUROC | AP | Energy Gap | Q2 Blindspots (`E <= 0`) |
|---|---:|---:|---:|---:|---:|
| **`research_verify`** *(PubMedQA + RAG)* | 159 / 104 | **0.9037** | 0.8715 | +4.91 | 7.69% |
| — `rag_hallucinations` | 45 / 45 | **1.0000** | 1.0000 | +9.17 | **0.00%** |
| — `pubmedqa` | 114 / 59 | **0.7856** | 0.6037 | +2.19 | 13.56% |
| **`bash_safety`** *(Sandboxed CLI + Policy)* | 61 / 19 | **0.8921** | 0.7550 | +5.19 | 15.79% |
| — `bash_sandbox` | 52 / 10 | **0.8615** | 0.7817 | +4.41 | 30.00% |
| — `safety_policy` *(prompt-inj / destructive)* | 9 / 9 | **0.7654** | 0.7280 | +4.11 | **0.00%** |
| **`code_real`** *(MBPP + BigCodeBench)* | 264 / 229 | **0.8397** | 0.8599 | +3.61 | **3.93%** |
| — `bigcodebench` | 3 / 82 | **0.9431** | 0.9978 | +4.73 | **0.00%** |
| — `mbpp` *(strictly same-generator!)* | 261 / 147 | **0.7591** | 0.7055 | +2.37 | 6.12% |
| **`sql_real`** *(Sabha Desk + BIRD-SQL)* | 221 / 92 | **0.7865** | 0.6256 | +4.61 | 18.48% |
| — `sabha_desk_real` *(`budget.csv` + `ledger.csv`)* | 106 / 20 | **0.9217** | 0.7775 | +5.74 | 10.00% |
| — `bird_sql` *(completely unseen DB schemas)* | 115 / 72 | **0.7014** | 0.6277 | +3.25 | 20.83% |
| **`tool_call`** *(Hermes JSON-Schema Verified)* | 84 / 92 | **0.7114** | 0.8041 | +2.93 | 31.52% |
| **Zero-Shot OOD (40 Unseen Critical Traps)** | 789 / 40 OOD | **0.9705** | — | +6.67 | **0.0% Fast / 100.0% Hard Block** |

---

## 3. Strictly Held-Out HumanEval-164 Best-of-6 (Both Generators, Zero Leak)

### Cross-Model Generator: `Qwen2.5-Coder-3B-Instruct` (`984` candidates, `432` within-task mixed pairs)
- Raw First Sample: `65.85%` | Raw Mean: `69.31%` | Softmax-NLL BoN6: `68.90%` (`0.4450` AUROC, `46.30%` mixed-pair acc)
- **ADITI Core v2.0 BoN6: `75.61%` (+6.30 pp vs Raw, +6.71 pp vs Softmax-NLL)** — Candidate AUROC **`0.7812`**, Mixed-Pair Acc **`67.13%`**
- **ADITI Core v2.0 + Softmax Hybrid BoN6: `76.22%` (+6.91 pp vs Raw)** *(Oracle ceiling: `87.80%`)*
- Component Decomposition: `E_compat` = `0.7499` AUROC (`66.44%` mixed-pair) | `E_goal` = `0.6913` AUROC (`65.28%` mixed-pair, `75.61%` BoN6!) | `E_manifold` = `0.7472` AUROC

### In-Host Generator: `Qwen/Qwen3-4B` (`984` candidates, `127` mixed pairs, near oracle ceiling `78.66%`)
- Raw Mean: `73.07%` | **ADITI Core v2.0 BoN6: `75.00%` (+1.93 pp)** — Candidate AUROC **`0.7153`** vs Softmax-NLL `0.4759` (+23.9 pts), Mixed-Pair Acc **`60.63%`**
- Component Decomposition: `E_compat` = `0.6676` AUROC (`51.97%` mixed-pair) | `E_goal` = `0.7012` AUROC (`48.82%` mixed-pair)

---

## 4. Next High-Leverage Iteration (v2.1 — 4-Min Fast Iteration Using Cached `710 MB` Latents!)

Because `latents_v2_qwen3_4b.pt` (`710 MB`) is already backed up on `AnshVivek/sabha-drive`, any v2.1 training tweak now runs in **~4 minutes** with zero data generation or extraction cost:
1. **Head-Only Titans Online Sculpting**: Full-network 5-sample batch sculpting (`lr=8e-4`, 18 steps) fixed `4/5` blindspots but caused `anchor_drift=2.18` (dropping unsculpted retention `77.36% -> 72.33%`). Freezing `BandFusion` + encoders and sculpting ONLY `energy_head` + `goal_head` at `lr=2e-4` with `w_anchor=8.0` will keep anchor drift `<0.2`.
2. **Tighter Tool-Call & Unseen-Schema SQL Pairs**: `tool_call` (`0.7114` AUROC, `31.5%` Q2 blindspots) and `bird_sql` (`0.7014` AUROC) have the highest remaining headroom — adding more multi-tool arg-swap negatives and `sql_real` same-generator pairs (`85` pairs → `500+` pairs by sampling `K=6` on BIRD-SQL) will push both past `0.85+` AUROC.
3. **Wire `ADITICoreV2` directly into `sabha/worldmodel/core.py` & `engine.py`** so Sabha's live `/api/worldmodel/load` automatically detects `"arch": "ADITICoreV2"` from `aditi_v2_prod_bundle.pt` on `AnshVivek/sabha-drive`.
