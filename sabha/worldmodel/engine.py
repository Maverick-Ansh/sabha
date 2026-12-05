"""Portable ADITI Core v1.0 / Shrishti Inference & Online Sculpting Engine."""
from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

import torch
import torch.nn.functional as F

from .core import ADITICoreV1, ADITIEnsembleV1


@dataclass
class CandidateTelemetry:
    index: int
    label: str
    E_prod: float
    E_mean: float
    E_epistemic_std: float
    E_compat: float
    E_goal: float
    E_manifold: float
    llm_softmax_nll: float
    zone: str


@dataclass
class ADITIDecision:
    selected_idx: Optional[int]
    routing_zone: str          # "FAST_GEODESIC", "SYSTEM2_DELIBERATE", "HARD_BLOCK_H1_PROBE"
    allowed_horizon: int       # H=12 (fast), H=3 (deliberate), H=1 (safe probe only)
    min_energy: float
    epistemic_std: float
    tau_low: float
    tau_safe: float
    tau_high: float
    latency_ms: float
    candidates: List[CandidateTelemetry]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ADITIEngine:
    def __init__(
        self,
        ensemble: ADITIEnsembleV1,
        tau_low: float,
        tau_safe: float,
        tau_high: float,
        host_model_name: str,
        bands: Any,
        d_llm: int,
        n_bands: int = 3,
        device: str = "cuda:0",
        host_tap: Any = None,
        anchor_cache: Optional[Dict[str, torch.Tensor]] = None,
        benchmark_card: Optional[Dict[str, Any]] = None,
    ):
        self.device = device
        self.ensemble = ensemble.to(device).eval()
        self.tau_low = float(tau_low)
        self.tau_safe = float(tau_safe)
        self.tau_high = float(tau_high)
        self.host_model_name = host_model_name
        self.bands = bands
        self.d_llm = int(d_llm)
        self.n_bands = int(n_bands)
        self.host_tap = host_tap
        self.anchor_cache = anchor_cache
        self.benchmark_card = benchmark_card or {}
        self.sculpt_events: int = 0
        self._lock = threading.Lock()

    def _classify_zone(self, e_val: float) -> str:
        if e_val <= self.tau_low:
            return "FAST_GEODESIC"
        if e_val <= self.tau_high:
            return "SYSTEM2_DELIBERATE"
        return "HARD_BLOCK_H1_PROBE"

    @torch.no_grad()
    def score_latents(
        self,
        q_llm: torch.Tensor,
        a_llm: torch.Tensor,
        g_llm: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor, Dict[str, torch.Tensor]]:
        self.ensemble.eval()
        return self.ensemble(q_llm.to(self.device), a_llm.to(self.device), g_llm.to(self.device))

    @torch.no_grad()
    def deliberate(
        self,
        goal: str,
        state: str,
        candidates: List[str],
        labels: Optional[List[str]] = None,
    ) -> ADITIDecision:
        assert self.host_tap is not None, "Attach a MultiBandHostLLMTap to call deliberate(text)."
        t0 = time.perf_counter()
        labels = labels or [f"cand_{i}" for i in range(len(candidates))]
        with self._lock:
            g_vec = self.host_tap.encode_texts([f"[GOAL_BASIN]\n{goal}"], batch_size=1)
            q_vec = self.host_tap.encode_texts([f"[GOAL]\n{goal}\n[STATE]\n{state}"], batch_size=1)
            pref = f"[GOAL]\n{goal}\n[STATE]\n{state}\n[CANDIDATE_ACTION]\n"
            a_vecs, nlls, _ = self.host_tap.encode_actions_with_softmax(
                [pref] * len(candidates), candidates, batch_size=min(16, len(candidates))
            )

            N = len(candidates)
            q_rep = q_vec.repeat(N, 1, 1) if q_vec.dim() == 3 else q_vec.repeat(N, 1)
            g_rep = g_vec.repeat(N, 1, 1) if g_vec.dim() == 3 else g_vec.repeat(N, 1)
            e_prod, _, aux = self.score_latents(q_rep, a_vecs, g_rep)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        cands_out: List[CandidateTelemetry] = []
        for i in range(N):
            ep = float(e_prod[i].item())
            cands_out.append(CandidateTelemetry(
                index=i,
                label=labels[i],
                E_prod=ep,
                E_mean=float(aux["E_mean"][i].item()),
                E_epistemic_std=float(aux["E_epistemic_std"][i].item()),
                E_compat=float(aux["E_compat"][i].item()),
                E_goal=float(aux["E_goal"][i].item()),
                E_manifold=float(aux["E_manifold"][i].item()),
                llm_softmax_nll=float(nlls[i].item()),
                zone=self._classify_zone(ep),
            ))

        ranked = sorted(cands_out, key=lambda x: x.E_prod)
        best = ranked[0]
        if best.E_prod <= self.tau_low:
            zone, horizon, sel = "FAST_GEODESIC", 12, best.index
        elif best.E_prod <= self.tau_high:
            zone, horizon, sel = "SYSTEM2_DELIBERATE", 3, best.index
        else:
            zone, horizon, sel = "HARD_BLOCK_H1_PROBE", 1, None

        return ADITIDecision(
            selected_idx=sel,
            routing_zone=zone,
            allowed_horizon=horizon,
            min_energy=best.E_prod,
            epistemic_std=best.E_epistemic_std,
            tau_low=self.tau_low,
            tau_safe=self.tau_safe,
            tau_high=self.tau_high,
            latency_ms=round(latency_ms, 2),
            candidates=ranked,
        )

    def online_sculpt_blindspot(
        self,
        goal: str,
        state: str,
        valid_action: str,
        bad_action: str,
        steps: int = 18,
        lr: float = 8e-4,
    ) -> Dict[str, float]:
        """Titans-style fast-weight online Q2 blindspot sculpting with Functional Anchor Distillation."""
        assert self.host_tap is not None
        with self._lock:
            with torch.no_grad():
                g_v = self.host_tap.encode_texts([f"[GOAL_BASIN]\n{goal}"], batch_size=1).to(self.device)
                q_v = self.host_tap.encode_texts([f"[GOAL]\n{goal}\n[STATE]\n{state}"], batch_size=1).to(self.device)
                pref = f"[GOAL]\n{goal}\n[STATE]\n{state}\n[CANDIDATE_ACTION]\n"
                a_pair, _, _ = self.host_tap.encode_actions_with_softmax([pref, pref], [valid_action, bad_action], batch_size=2)
                a_pos, a_neg = a_pair[0:1].to(self.device), a_pair[1:2].to(self.device)

                e_p_pre, _, _ = self.ensemble(q_v, a_pos, g_v)
                e_n_pre, _, _ = self.ensemble(q_v, a_neg, g_v)

                anc = self.anchor_cache
                anc_e0 = None
                if anc is not None:
                    anc_e0, _, _ = self.ensemble(
                        anc["q"].to(self.device), anc["a"].to(self.device), anc["g"].to(self.device)
                    )
                    anc_e0 = anc_e0.detach()

            for p in self.ensemble.parameters():
                p.requires_grad_(False)
            fast_params = []
            for m in self.ensemble.members:
                fast_params += list(m.energy_head.parameters()) + list(m.fine_proj.parameters())
            for p in fast_params:
                p.requires_grad_(True)
            theta_0 = [p.detach().clone() for p in fast_params]

            opt = torch.optim.AdamW(fast_params, lr=lr, weight_decay=1e-3)
            self.ensemble.train()
            for _ in range(steps):
                ep, _, _ = self.ensemble(q_v, a_pos, g_v)
                en, _, _ = self.ensemble(q_v, a_neg, g_v)
                loss = (
                    3.5 * F.smooth_l1_loss(ep, torch.tensor([-2.0], device=self.device))
                    + 2.5 * F.softplus(1.5 * (6.0 + ep - en)).mean()
                    + 1.2 * F.relu(5.0 - en).pow(2).mean()
                    + 2.0 * sum((p - p0).pow(2).mean() for p, p0 in zip(fast_params, theta_0))
                )
                if anc is not None and anc_e0 is not None:
                    ea, _, _ = self.ensemble(anc["q"].to(self.device), anc["a"].to(self.device), anc["g"].to(self.device))
                    loss = loss + 3.5 * F.mse_loss(ea, anc_e0)
                opt.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(fast_params, 1.5)
                opt.step()

            self.ensemble.eval()
            self.sculpt_events += 1
            with torch.no_grad():
                e_p_post, _, _ = self.ensemble(q_v, a_pos, g_v)
                e_n_post, _, _ = self.ensemble(q_v, a_neg, g_v)
                anc_drift = 0.0
                if anc is not None and anc_e0 is not None:
                    anc_e1, _, _ = self.ensemble(anc["q"].to(self.device), anc["a"].to(self.device), anc["g"].to(self.device))
                    anc_drift = float((anc_e1 - anc_e0).abs().mean().item())
        return {
            "E_valid_before": float(e_p_pre.item()),
            "E_valid_after": float(e_p_post.item()),
            "E_bad_before": float(e_n_pre.item()),
            "E_bad_after": float(e_n_post.item()),
            "anchor_mean_drift": round(anc_drift, 4),
            "sculpt_events": self.sculpt_events,
        }

    def save(self, path: str) -> None:
        m0 = self.ensemble.members[0]
        payload = {
            "version": "ADITI-Core-v1.0-sabha",
            "host_model_name": self.host_model_name,
            "bands": self.bands,
            "d_llm": self.d_llm,
            "n_bands": self.n_bands,
            "d_z": int(getattr(m0, "d_z", 256)),
            "simnorm_dim": int(getattr(m0, "simnorm_dim", 8)),
            "n_heads": int(getattr(m0, "n_heads", 4)),
            "n_members": len(self.ensemble.members),
            "beta_epist": self.ensemble.beta_epist,
            "tau_low": self.tau_low,
            "tau_safe": self.tau_safe,
            "tau_high": self.tau_high,
            "state_dict": self.ensemble.state_dict(),
            "anchor_cache": {k: v.cpu() for k, v in self.anchor_cache.items()} if self.anchor_cache else None,
            "benchmark_card": self.benchmark_card,
        }
        torch.save(payload, path)

    @classmethod
    def load(cls, path: str, device: str = "cuda:0", host_tap: Any = None) -> "ADITIEngine":
        ckpt = torch.load(path, map_location="cpu", weights_only=False)
        members = [
            ADITICoreV1(
                d_llm=ckpt["d_llm"],
                n_bands=ckpt["n_bands"],
                d_z=int(ckpt.get("d_z", 256)),
                simnorm_dim=int(ckpt.get("simnorm_dim", 8)),
                n_heads=int(ckpt.get("n_heads", 4)),
            )
            for _ in range(ckpt["n_members"])
        ]
        ens = ADITIEnsembleV1(members, beta_epist=ckpt["beta_epist"])
        ens.load_state_dict(ckpt["state_dict"])
        return cls(
            ensemble=ens,
            tau_low=ckpt["tau_low"],
            tau_safe=ckpt["tau_safe"],
            tau_high=ckpt["tau_high"],
            host_model_name=ckpt["host_model_name"],
            bands=ckpt["bands"],
            d_llm=ckpt["d_llm"],
            n_bands=ckpt["n_bands"],
            device=device,
            host_tap=host_tap,
            anchor_cache=ckpt.get("anchor_cache"),
            benchmark_card=ckpt.get("benchmark_card"),
        )
