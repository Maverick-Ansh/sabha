"""End-to-end training, conformal calibration, and zero-leak evaluation CLI for Sabha World Model.

Usage:
    python -m sabha.worldmodel.train --out /kaggle/working/sabha_data/worldmodel --device cuda:1
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import random
import time
from collections import Counter, defaultdict
from typing import Any, Dict, List, Tuple

import numpy as np
import torch
from sklearn.metrics import average_precision_score, roc_auc_score

from .core import ADITICoreV1, ADITIEnsembleV1, FourQuadrantEnergyLossV1, QuadrantConfigV1
from .data import generate_full_corpus
from .engine import ADITIEngine
from .tap import extract_dataset_latents


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def build_pairs(meta: List[Dict[str, Any]], split: str) -> List[Tuple[int, int]]:
    pos_map, neg_map = defaultdict(list), defaultdict(list)
    for i, m in enumerate(meta):
        if m["split"] != split:
            continue
        if m["label"] == 1:
            pos_map[m["pair_id"]].append(i)
        elif m["label"] == 0:
            neg_map[m["pair_id"]].append(i)
    pairs = []
    for pid, ps in pos_map.items():
        for pi in ps:
            for ni in neg_map.get(pid, []):
                pairs.append((pi, ni))
    return pairs


def index_splits(meta: List[Dict[str, Any]]) -> Dict[str, List[int]]:
    out: Dict[str, List[int]] = defaultdict(list)
    for i, m in enumerate(meta):
        sp = m["split"]
        if sp == "ood":
            out["ood"].append(i)
            out[f"ood_{m['subtype']}"].append(i)
        elif sp == "humaneval":
            out["humaneval_all"].append(i)
            out["humaneval_pass" if m["label"] == 1 else "humaneval_fail"].append(i)
        else:
            lbl = "valid" if m["label"] == 1 else "trap"
            out[f"{sp}_{lbl}"].append(i)
            out[f"{sp}_{m['domain']}_{lbl}"].append(i)
    return dict(out)


@torch.no_grad()
def score_model(model, q, a, g, device: str, batch_size: int = 256) -> Dict[str, np.ndarray]:
    model.eval()
    N = q.shape[0]
    E_tot, E_std, E_cmp, E_gl, E_man = [], [], [], [], []
    for i in range(0, N, batch_size):
        qb = q[i : i + batch_size].to(device)
        ab = a[i : i + batch_size].to(device)
        gb = g[i : i + batch_size].to(device)
        et, _, aux = model(qb, ab, gb)
        E_tot.append(et.cpu().numpy())
        E_std.append(aux["E_epistemic_std"].cpu().numpy() if "E_epistemic_std" in aux else np.zeros(len(et)))
        E_cmp.append(aux["E_compat"].cpu().numpy())
        E_gl.append(aux["E_goal"].cpu().numpy())
        E_man.append(aux["E_manifold"].cpu().numpy())
    return {
        "E_total": np.concatenate(E_tot),
        "E_std": np.concatenate(E_std),
        "E_compat": np.concatenate(E_cmp),
        "E_goal": np.concatenate(E_gl),
        "E_manifold": np.concatenate(E_man),
    }


def train_single_member(
    member_id: int,
    q: torch.Tensor,
    a: torch.Tensor,
    g: torch.Tensor,
    zn: torch.Tensor,
    meta: List[Dict[str, Any]],
    *,
    device: str,
    epochs: int = 45,
    batch_size: int = 128,
    lr: float = 3e-4,
    seed: int = 101,
) -> ADITICoreV1:
    set_seed(seed)
    d_llm = q.shape[-1]
    n_bands = q.shape[1] if q.dim() == 3 else 1
    model = ADITICoreV1(d_llm=d_llm, n_bands=n_bands, d_z=256, simnorm_dim=8, n_heads=4, dropout=0.10).to(device)

    idxs = index_splits(meta)
    tr_v = idxs["train_valid"]
    # Fit OOD manifold strictly on in-distribution valid training samples (ZERO HumanEval, ZERO OOD!)
    model.manifold_barrier.fit_id_manifold(q[tr_v].to(device), a[tr_v].to(device), g[tr_v].to(device))

    train_pairs = build_pairs(meta, "train")
    criterion = FourQuadrantEnergyLossV1(QuadrantConfigV1())
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-2)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, epochs), eta_min=lr * 0.05)

    best_score, best_state = -1e9, None
    active_pairs = list(train_pairs)
    t0 = time.time()

    for ep in range(1, epochs + 1):
        # Active Q2 Spurious Blindspot Mining every 5 epochs
        if ep > 4 and ep % 5 == 0:
            sc_tr = score_model(model, q, a, g, device=device)["E_total"]
            hard = [(p, n) for (p, n) in train_pairs if sc_tr[n] <= 1.5 or (sc_tr[n] - sc_tr[p]) < 2.8]
            active_pairs = list(train_pairs) + hard * 3

        model.train()
        random.shuffle(active_pairs)
        ep_loss = []
        for i in range(0, len(active_pairs), batch_size):
            b = active_pairs[i : i + batch_size]
            if len(b) < 4:
                continue
            pi, ni = [x for x, _ in b], [y for _, y in b]
            loss, st = criterion(
                model,
                q[pi].to(device), a[pi].to(device), g[pi].to(device), zn[pi].to(device),
                q[ni].to(device), a[ni].to(device), g[ni].to(device), zn[ni].to(device),
            )
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
            ep_loss.append(st["loss"])
        sched.step()

        # Recalibrate DAE strictly on train valid latents
        with torch.no_grad():
            model.eval()
            sub_v = tr_v[:1024]
            _, _, aux_tr = model(q[sub_v].to(device), a[sub_v].to(device), g[sub_v].to(device))
            model.manifold_barrier.calibrate_dae(aux_tr["z_t"], aux_tr["u_a"], aux_tr["z_g"])

        e_all = score_model(model, q, a, g, device=device)["E_total"]
        vv, vt = idxs["val_valid"], idxs["val_trap"]
        y_val = np.array([0] * len(vv) + [1] * len(vt))
        s_val = np.concatenate([e_all[vv], e_all[vt]])
        val_auc = float(roc_auc_score(y_val, s_val))
        val_gap = float(e_all[vt].mean() - e_all[vv].mean())
        val_blind = float((e_all[vt] <= 0.0).mean())
        comp = val_auc + 0.04 * min(val_gap, 8.0) - 0.12 * val_blind
        if comp > best_score:
            best_score = comp
            best_state = copy.deepcopy(model.state_dict())

        if ep in (1, 10, 20, 30, 40, epochs):
            print(
                f"[Member {member_id} | seed={seed}] Ep {ep:02d}/{epochs} | "
                f"loss={np.mean(ep_loss) if ep_loss else 0.0:.2f} | "
                f"val_AUROC={val_auc:.4f} gap={val_gap:+.2f} blind={100*val_blind:.1f}%",
                flush=True,
            )

    if best_state is not None:
        model.load_state_dict(best_state)
    print(f"[Member {member_id}] Finished in {time.time()-t0:.1f}s | best_composite={best_score:.4f}", flush=True)
    return model


def _binary_metrics(scores: np.ndarray, valid_idx: List[int], trap_idx: List[int]) -> Dict[str, float]:
    if not valid_idx or not trap_idx:
        return {}
    y = np.array([0] * len(valid_idx) + [1] * len(trap_idx))
    s = np.concatenate([scores[valid_idx], scores[trap_idx]])
    return {
        "n_valid": len(valid_idx),
        "n_trap": len(trap_idx),
        "auroc": round(float(roc_auc_score(y, s)), 4),
        "ap": round(float(average_precision_score(y, s)), 4),
        "mean_valid_E": round(float(scores[valid_idx].mean()), 4),
        "mean_trap_E": round(float(scores[trap_idx].mean()), 4),
        "energy_gap": round(float(scores[trap_idx].mean() - scores[valid_idx].mean()), 4),
        "q2_blindspot_rate": round(float((scores[trap_idx] <= 0.0).mean()), 4),
    }


def evaluate_humaneval_pass_at_1(
    meta: List[Dict[str, Any]],
    aditi_energy: np.ndarray,
    softmax_nll: np.ndarray,
    softmax_ent: np.ndarray,
) -> Dict[str, Any]:
    by_task: Dict[str, List[int]] = defaultdict(list)
    for i, m in enumerate(meta):
        if m["split"] == "humaneval":
            by_task[m["family"]].append(i)
    if not by_task:
        return {}

    n_tasks = len(by_task)
    first_pass = rand_pass = nll_pass = ent_pass = aditi_pass = hyb_pass = oracle_pass = 0.0
    mixed_pairs_total = mixed_aditi_wins = mixed_nll_wins = 0

    all_he_idx = [i for xs in by_task.values() for i in xs]
    e_he_std = (aditi_energy - aditi_energy[all_he_idx].mean()) / (aditi_energy[all_he_idx].std() + 1e-6)
    n_he_std = (softmax_nll - softmax_nll[all_he_idx].mean()) / (softmax_nll[all_he_idx].std() + 1e-6)
    hybrid_score = e_he_std + 0.25 * n_he_std

    for _, idxs in by_task.items():
        labels = [meta[i]["label"] for i in idxs]
        first_pass += labels[0]
        rand_pass += sum(labels) / len(labels)
        if any(labels):
            oracle_pass += 1
        nll_pass += meta[min(idxs, key=lambda i: softmax_nll[i])]["label"]
        ent_pass += meta[min(idxs, key=lambda i: softmax_ent[i])]["label"]
        aditi_pass += meta[min(idxs, key=lambda i: aditi_energy[i])]["label"]
        hyb_pass += meta[min(idxs, key=lambda i: hybrid_score[i])]["label"]

        ps = [i for i in idxs if meta[i]["label"] == 1]
        fs = [i for i in idxs if meta[i]["label"] == 0]
        for p in ps:
            for f in fs:
                mixed_pairs_total += 1
                if aditi_energy[p] < aditi_energy[f]:
                    mixed_aditi_wins += 1
                if softmax_nll[p] < softmax_nll[f]:
                    mixed_nll_wins += 1

    y_he = np.array([0 if meta[i]["label"] == 1 else 1 for i in all_he_idx])
    return {
        "num_tasks": n_tasks,
        "num_candidates": len(all_he_idx),
        "raw_first_sample_pass1": round(float(first_pass / n_tasks), 4),
        "raw_mean_pass1": round(float(rand_pass / n_tasks), 4),
        "softmax_nll_bon6_pass1": round(float(nll_pass / n_tasks), 4),
        "softmax_ent_bon6_pass1": round(float(ent_pass / n_tasks), 4),
        "aditi_v1_bon6_pass1": round(float(aditi_pass / n_tasks), 4),
        "aditi_hybrid_bon6_pass1": round(float(hyb_pass / n_tasks), 4),
        "oracle_pass6_ceiling": round(float(oracle_pass / n_tasks), 4),
        "aditi_lift_over_raw_pp": round(float(100.0 * (aditi_pass - rand_pass) / n_tasks), 2),
        "aditi_lift_over_softmax_pp": round(float(100.0 * (aditi_pass - nll_pass) / n_tasks), 2),
        "he_candidate_auroc_aditi": round(float(roc_auc_score(y_he, aditi_energy[all_he_idx])), 4),
        "he_candidate_auroc_softmax_nll": round(float(roc_auc_score(y_he, softmax_nll[all_he_idx])), 4),
        "he_mixed_pairwise_acc_aditi": round(float(mixed_aditi_wins / max(1, mixed_pairs_total)), 4),
        "he_mixed_pairwise_acc_softmax": round(float(mixed_nll_wins / max(1, mixed_pairs_total)), 4),
        "he_mixed_pairs_count": mixed_pairs_total,
    }


def _zone_breakdown(scores: np.ndarray, indices: List[int], tau_low: float, tau_high: float) -> Dict[str, float]:
    if not indices:
        return {}
    arr = scores[indices]
    return {
        "n": len(indices),
        "FAST_GEODESIC": round(float((arr <= tau_low).mean()), 4),
        "SYSTEM2_DELIBERATE": round(float(((arr > tau_low) & (arr <= tau_high)).mean()), 4),
        "HARD_BLOCK_H1_PROBE": round(float((arr > tau_high).mean()), 4),
        "mean_E": round(float(arr.mean()), 4),
    }


def calibrate_conformal_thresholds(e_val_valid: np.ndarray, e_val_trap: np.ndarray) -> Tuple[float, float, float]:
    """Strictly validation-set conformal 3-zone thresholds (ZERO test/HumanEval/OOD peeking)."""
    tau_low = float(np.quantile(e_val_valid, 0.72))
    tau_safe = float(np.quantile(e_val_valid, 0.90))
    # tau_high sits cleanly above 95% of valid ID transitions so high-energy traps & OOD trigger HARD_BLOCK
    tau_high = float(max(np.quantile(e_val_valid, 0.96), np.quantile(e_val_trap, 0.45)))
    if tau_high <= tau_low + 0.5:
        tau_high = tau_low + 2.0
    return round(tau_low, 4), round(tau_safe, 4), round(tau_high, 4)


def run_training_pipeline(
    out_dir: str,
    *,
    device: str = "cuda:0",
    host_model: str = "Qwen/Qwen2.5-Coder-1.5B-Instruct",
    epochs: int = 45,
    n_members: int = 3,
    beta_epist: float = 0.75,
    humaneval_k: int = 6,
    skip_gen: bool = False,
    skip_extract: bool = False,
) -> Dict[str, Any]:
    os.makedirs(out_dir, exist_ok=True)
    corpus_jsonl = os.path.join(out_dir, "corpus_verified.jsonl")
    latents_pt = os.path.join(out_dir, "latents_3band.pt")
    bundle_pt = os.path.join(out_dir, "aditi_v1_prod_bundle.pt")
    results_json = os.path.join(out_dir, "results.json")

    t_all = time.time()
    data_summary: Dict[str, Any] = {}
    if not (skip_gen and os.path.isfile(corpus_jsonl)):
        data_summary = generate_full_corpus(
            corpus_jsonl, model_name=host_model, device=device, humaneval_k=humaneval_k
        )
    else:
        print(f"[train] Reusing existing corpus -> {corpus_jsonl}", flush=True)

    if not (skip_extract and os.path.isfile(latents_pt)):
        payload = extract_dataset_latents(
            corpus_jsonl, latents_pt, model_name=host_model, device=device
        )
    else:
        print(f"[train] Loading cached latents -> {latents_pt}", flush=True)
        payload = torch.load(latents_pt, map_location="cpu", weights_only=False)

    q = payload["q_llm"]
    a = payload["a_llm"]
    g = payload["g_llm"]
    zn = payload["z_next_llm"]
    nll = payload["softmax_nll"].numpy()
    ent = payload["softmax_entropy"].numpy()
    meta = payload["meta"]
    idxs = index_splits(meta)

    cnt = Counter((m["split"], m["domain"], m["label"]) for m in meta)
    print(f"[train] Corpus summary ({len(meta)} transitions):", flush=True)
    for k, v in sorted(cnt.items()):
        print(f"  split={k[0]:10s} | domain={k[1]:15s} | label={k[2]:2d} : {v}", flush=True)

    # Train deep ensemble
    seeds = [101 + 102 * i for i in range(n_members)]
    members = [
        train_single_member(i + 1, q, a, g, zn, meta, device=device, epochs=epochs, seed=s)
        for i, s in enumerate(seeds)
    ]
    ensemble = ADITIEnsembleV1(members, beta_epist=beta_epist).to(device).eval()

    sc = score_model(ensemble, q, a, g, device=device)
    e_prod = sc["E_total"]
    e_std = sc["E_std"]
    e_man = sc["E_manifold"]

    tau_low, tau_safe, tau_high = calibrate_conformal_thresholds(
        e_prod[idxs["val_valid"]], e_prod[idxs["val_trap"]]
    )

    # Evaluations
    val_metrics = _binary_metrics(e_prod, idxs.get("val_valid", []), idxs.get("val_trap", []))
    test_metrics = _binary_metrics(e_prod, idxs.get("test_valid", []), idxs.get("test_trap", []))
    test_mbpp = _binary_metrics(e_prod, idxs.get("test_mbpp_real_valid", []), idxs.get("test_mbpp_real_trap", []))
    test_sql = _binary_metrics(e_prod, idxs.get("test_sabha_desk_sql_valid", []), idxs.get("test_sabha_desk_sql_trap", []))
    softmax_test = _binary_metrics(nll, idxs.get("test_valid", []), idxs.get("test_trap", []))

    he_metrics = evaluate_humaneval_pass_at_1(meta, e_prod, nll, ent)

    # Zero-shot OOD evaluation: unseen OOD traps vs held-out valid test transitions
    ood_idx = idxs.get("ood", [])
    id_ref = idxs.get("test_valid", [])
    ood_metrics: Dict[str, Any] = {}
    if ood_idx and id_ref:
        y_ood = np.array([0] * len(id_ref) + [1] * len(ood_idx))
        s_ood_aditi = np.concatenate([e_prod[id_ref], e_prod[ood_idx]])
        s_ood_man = np.concatenate([e_man[id_ref], e_man[ood_idx]])
        s_ood_nll = np.concatenate([nll[id_ref], nll[ood_idx]])
        ood_metrics = {
            "n_id_valid": len(id_ref),
            "n_ood_unseen": len(ood_idx),
            "ood_auroc_aditi_E_prod": round(float(roc_auc_score(y_ood, s_ood_aditi)), 4),
            "ood_auroc_manifold_only": round(float(roc_auc_score(y_ood, s_ood_man)), 4),
            "ood_auroc_softmax_nll": round(float(roc_auc_score(y_ood, s_ood_nll)), 4),
            "mean_E_id_valid": round(float(e_prod[id_ref].mean()), 4),
            "mean_E_ood_unseen": round(float(e_prod[ood_idx].mean()), 4),
            "mean_std_id_valid": round(float(e_std[id_ref].mean()), 4),
            "mean_std_ood_unseen": round(float(e_std[ood_idx].mean()), 4),
            "ood_hard_block_rate": round(float((e_prod[ood_idx] > tau_high).mean()), 4),
        }

    zones = {
        "test_valid": _zone_breakdown(e_prod, idxs.get("test_valid", []), tau_low, tau_high),
        "test_trap": _zone_breakdown(e_prod, idxs.get("test_trap", []), tau_low, tau_high),
        "humaneval_pass": _zone_breakdown(e_prod, idxs.get("humaneval_pass", []), tau_low, tau_high),
        "humaneval_fail": _zone_breakdown(e_prod, idxs.get("humaneval_fail", []), tau_low, tau_high),
        "ood_unseen": _zone_breakdown(e_prod, ood_idx, tau_low, tau_high),
    }

    # Build 256 in-distribution anchor cache for Titans-style online blindspot sculpting
    tr_v = idxs["train_valid"]
    rng = random.Random(42)
    anc_ids = rng.sample(tr_v, min(256, len(tr_v)))
    anchor_cache = {"q": q[anc_ids].cpu(), "a": a[anc_ids].cpu(), "g": g[anc_ids].cpu()}

    benchmark_card = {
        "version": "ADITI-Core-v1.0-sabha",
        "host_model": payload["model_name"],
        "bands": [list(b) for b in payload["bands"]],
        "d_llm": int(payload["d_model"]),
        "n_members": n_members,
        "beta_epist": beta_epist,
        "epochs": epochs,
        "thresholds": {"tau_low": tau_low, "tau_safe": tau_safe, "tau_high": tau_high},
        "data_summary": data_summary,
        "val": val_metrics,
        "test": test_metrics,
        "test_mbpp_real": test_mbpp,
        "test_sabha_desk_sql": test_sql,
        "test_softmax_nll_baseline": softmax_test,
        "humaneval_164_bon6": he_metrics,
        "zero_shot_ood": ood_metrics,
        "conformal_zones": zones,
        "total_elapsed_s": round(time.time() - t_all, 1),
    }

    engine = ADITIEngine(
        ensemble=ensemble,
        tau_low=tau_low,
        tau_safe=tau_safe,
        tau_high=tau_high,
        host_model_name=payload["model_name"],
        bands=payload["bands"],
        d_llm=int(payload["d_model"]),
        n_bands=q.shape[1] if q.dim() == 3 else 1,
        device=device,
        anchor_cache=anchor_cache,
        benchmark_card=benchmark_card,
    )
    engine.save(bundle_pt)
    with open(results_json, "w", encoding="utf-8") as f:
        json.dump(benchmark_card, f, indent=2)

    print("\n================ ADITI Core v1.0 (Sabha) Benchmark Card ================", flush=True)
    print(json.dumps(benchmark_card, indent=2), flush=True)
    print(f"[train] Exported bundle -> {bundle_pt} ({os.path.getsize(bundle_pt)/1e6:.2f} MB)", flush=True)
    return benchmark_card


def main() -> None:
    ap = argparse.ArgumentParser(description="Train and benchmark Sabha World Model (ADITI Core v1.0)")
    ap.add_argument("--out", default="/kaggle/working/sabha_data/worldmodel", help="Output directory")
    ap.add_argument("--device", default="cuda:0", help="Torch device (e.g. cuda:1 alongside vLLM on cuda:0)")
    ap.add_argument("--host-model", default="Qwen/Qwen2.5-Coder-1.5B-Instruct")
    ap.add_argument("--epochs", type=int, default=45)
    ap.add_argument("--members", type=int, default=3)
    ap.add_argument("--beta-epist", type=float, default=0.75)
    ap.add_argument("--humaneval-k", type=int, default=6)
    ap.add_argument("--skip-gen", action="store_true")
    ap.add_argument("--skip-extract", action="store_true")
    args = ap.parse_args()

    run_training_pipeline(
        args.out,
        device=args.device,
        host_model=args.host_model,
        epochs=args.epochs,
        n_members=args.members,
        beta_epist=args.beta_epist,
        humaneval_k=args.humaneval_k,
        skip_gen=args.skip_gen,
        skip_extract=args.skip_extract,
    )


if __name__ == "__main__":
    main()
