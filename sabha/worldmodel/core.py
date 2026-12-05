"""ADITI Core v1.0 / Shrishti — Multi-Band Energy-Based World Model & Deep Ensemble.

Components:
  1. Multi-Band Depth Fusion across 3 LLM depth bands (40% structural, 60% causal world-state, 78% epistemic).
  2. Logit-Space SimNorm Causal JEPA Predictor: predicts next latent state z_next_hat on a compact simplex manifold.
  3. Self-Supervised Multi-Band Epistemic Manifold Barrier (PCA-Mahalanobis + orthogonal residual + latent DAE)
     fitted strictly on valid ID trajectories for zero-shot OOD detection.
  4. K-Member Deep Ensemble: E_prod = mean(E_k) + beta_epist * std(E_k) + lambda_man * E_manifold.
  5. Four-Quadrant Contrastive Energy Sculpting loss with counterfactual JEPA transition discrimination.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.nn.utils.parametrizations import spectral_norm


class SimNorm(nn.Module):
    def __init__(self, simnorm_dim: int = 8, tau: float = 0.5):
        super().__init__()
        self.V = simnorm_dim
        self.tau = tau

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        s = x.shape
        return F.softmax(x.view(*s[:-1], -1, self.V) / self.tau, dim=-1).view(*s)


class SpectralResBlock(nn.Module):
    def __init__(self, dim: int, dropout: float = 0.08):
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.fc1 = spectral_norm(nn.Linear(dim, dim * 2))
        self.fc2 = spectral_norm(nn.Linear(dim * 2, dim))
        self.drop = nn.Dropout(dropout)
        self.scale = nn.Parameter(torch.tensor(0.25))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x + self.scale * self.fc2(self.drop(F.silu(self.fc1(self.norm(x)))))


class BandFusion(nn.Module):
    """Learns soft depth-band mixing over [B, 3, D] -> [B, D]."""

    def __init__(self, n_bands: int = 3, d_llm: int = 1536):
        super().__init__()
        self.n_bands = n_bands
        self.logits = nn.Parameter(torch.tensor([0.15, 0.55, 0.30][:n_bands]))
        self.gate = nn.Sequential(nn.LayerNorm(d_llm), nn.Linear(d_llm, n_bands))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if x.dim() == 2:
            return x.float()
        xf = x.float()
        mid = xf[:, min(1, xf.shape[1] - 1), :]
        w = F.softmax(self.logits.unsqueeze(0) + 0.25 * self.gate(mid), dim=-1)
        return (xf * w.unsqueeze(-1)).sum(dim=1)


class MultiBandManifoldBarrier(nn.Module):
    """Zero-shot OOD Epistemic Manifold Barrier fitted strictly on in-distribution valid data."""

    def __init__(self, d_llm: int = 1536, d_z: int = 256, pca_rank: int = 72):
        super().__init__()
        self.d_llm = d_llm
        self.d_z = d_z
        self.pca_rank = pca_rank
        self.in_dim = d_llm * 3

        self.register_buffer("fitted", torch.tensor(False))
        self.register_buffer("mean_vec", torch.zeros(self.in_dim))
        self.register_buffer("std_vec", torch.ones(self.in_dim))
        self.register_buffer("proj_basis", torch.zeros(self.in_dim, pca_rank))
        self.register_buffer("inv_eigs", torch.ones(pca_rank))
        self.register_buffer("maha_med", torch.tensor(1.0))
        self.register_buffer("maha_iqr", torch.tensor(1.0))
        self.register_buffer("orth_med", torch.tensor(1.0))
        self.register_buffer("orth_iqr", torch.tensor(1.0))

        self.dae_enc = nn.Sequential(nn.Linear(d_z * 3, d_z), nn.SiLU(), nn.Linear(d_z, d_z // 2), nn.SiLU())
        self.dae_dec = nn.Sequential(nn.Linear(d_z // 2, d_z), nn.SiLU(), nn.Linear(d_z, d_z * 3))
        self.register_buffer("dae_med", torch.tensor(0.05))
        self.register_buffer("dae_iqr", torch.tensor(0.05))

    @staticmethod
    def _collapse_bands(x: torch.Tensor) -> torch.Tensor:
        if x.dim() == 3:
            if x.shape[1] >= 3:
                return 0.6 * x[:, 1, :].float() + 0.4 * x[:, 2, :].float()
            return x.float().mean(dim=1)
        return x.float()

    def _raw_subspace_scores(self, q: torch.Tensor, a: torch.Tensor, g: torch.Tensor):
        qf, af, gf = self._collapse_bands(q), self._collapse_bands(a), self._collapse_bands(g)
        X = torch.cat([F.normalize(qf, dim=-1), F.normalize(af, dim=-1), F.normalize(gf, dim=-1)], dim=-1)
        Xz = (X - self.mean_vec) / self.std_vec
        proj = Xz @ self.proj_basis
        maha = torch.sqrt(((proj ** 2) * self.inv_eigs).mean(dim=-1).clamp(min=1e-8))
        orth = torch.sqrt(((Xz - proj @ self.proj_basis.T) ** 2).mean(dim=-1).clamp(min=1e-8))
        return maha, orth

    @torch.no_grad()
    def fit_id_manifold(self, q_train: torch.Tensor, a_train: torch.Tensor, g_train: torch.Tensor):
        qf, af, gf = self._collapse_bands(q_train), self._collapse_bands(a_train), self._collapse_bands(g_train)
        X = torch.cat([F.normalize(qf, dim=-1), F.normalize(af, dim=-1), F.normalize(gf, dim=-1)], dim=-1)
        mu = X.mean(dim=0)
        Xc = X - mu
        std = Xc.std(dim=0).clamp(min=0.05)
        Xz = Xc / std

        _, S, Vh = torch.linalg.svd(Xz, full_matrices=False)
        k = min(self.pca_rank, max(2, X.shape[0] // 8), Vh.shape[0])
        V_k = Vh[:k].T
        eigs = (S[:k] ** 2) / max(1, X.shape[0] - 1)
        inv_eigs = 1.0 / (eigs + 1.0)

        self.mean_vec.copy_(mu)
        self.std_vec.copy_(std)
        self.proj_basis.zero_()
        self.inv_eigs.zero_()
        self.proj_basis[:, :k].copy_(V_k)
        self.inv_eigs[:k].copy_(inv_eigs)

        maha, orth = self._raw_subspace_scores(q_train, a_train, g_train)
        q25_m, q50_m, q75_m = torch.quantile(maha, torch.tensor([0.25, 0.50, 0.75], device=maha.device))
        q25_o, q50_o, q75_o = torch.quantile(orth, torch.tensor([0.25, 0.50, 0.75], device=orth.device))
        self.maha_med.copy_(q50_m)
        self.maha_iqr.copy_((q75_m - q25_m).clamp(min=0.05))
        self.orth_med.copy_(q50_o)
        self.orth_iqr.copy_((q75_o - q25_o).clamp(min=0.05))
        self.fitted.fill_(True)

    def dae_loss(self, z_t: torch.Tensor, u_a: torch.Tensor, z_g: torch.Tensor, noise_std: float = 0.05) -> torch.Tensor:
        clean = torch.cat([z_t, u_a, z_g], dim=-1).detach()
        recon = self.dae_dec(self.dae_enc(clean + noise_std * torch.randn_like(clean)))
        return F.mse_loss(recon, clean)

    @torch.no_grad()
    def calibrate_dae(self, z_t: torch.Tensor, u_a: torch.Tensor, z_g: torch.Tensor):
        clean = torch.cat([z_t, u_a, z_g], dim=-1)
        err = ((self.dae_dec(self.dae_enc(clean)) - clean) ** 2).mean(dim=-1)
        q25, q50, q75 = torch.quantile(err, torch.tensor([0.25, 0.50, 0.75], device=err.device))
        self.dae_med.copy_(q50)
        self.dae_iqr.copy_((q75 - q25).clamp(min=1e-4))

    def forward(self, q_llm, a_llm, g_llm, z_t, u_a, z_g) -> torch.Tensor:
        clean = torch.cat([z_t, u_a, z_g], dim=-1)
        dae_err = ((self.dae_dec(self.dae_enc(clean)) - clean) ** 2).mean(dim=-1)
        z_dae = F.relu((dae_err - self.dae_med) / self.dae_iqr - 1.5)
        if not bool(self.fitted.item()):
            return 12.0 * torch.tanh(z_dae / 6.0)
        maha, orth = self._raw_subspace_scores(q_llm, a_llm, g_llm)
        z_maha = F.relu((maha - self.maha_med) / self.maha_iqr - 1.6)
        z_orth = F.relu((orth - self.orth_med) / self.orth_iqr - 1.6)
        raw = 0.65 * z_orth + 0.35 * z_maha + 0.25 * z_dae
        return 12.0 * torch.tanh(raw / 6.0)


class ADITICoreV1(nn.Module):
    """Single member of ADITI Core v1.0 / Shrishti World Model."""

    def __init__(
        self,
        d_llm: int = 1536,
        n_bands: int = 3,
        d_z: int = 256,
        simnorm_dim: int = 8,
        n_heads: int = 4,
        dropout: float = 0.10,
        lambda_goal: float = 1.0,
        lambda_man: float = 1.4,
    ):
        super().__init__()
        self.d_llm = d_llm
        self.n_bands = n_bands
        self.d_z = d_z
        self.simnorm_dim = simnorm_dim
        self.n_heads = n_heads
        self.lambda_goal = lambda_goal
        self.lambda_man = lambda_man

        self.fuse_state = BandFusion(n_bands, d_llm)
        self.fuse_action = BandFusion(n_bands, d_llm)
        self.fuse_goal = BandFusion(n_bands, d_llm)

        self.state_enc_logits = nn.Sequential(
            nn.LayerNorm(d_llm),
            spectral_norm(nn.Linear(d_llm, d_z * 2)),
            nn.SiLU(),
            nn.Dropout(dropout),
            spectral_norm(nn.Linear(d_z * 2, d_z)),
        )
        self.state_simnorm = SimNorm(simnorm_dim=simnorm_dim, tau=0.5)
        self.action_enc = nn.Sequential(
            nn.LayerNorm(d_llm),
            spectral_norm(nn.Linear(d_llm, d_z * 2)),
            nn.SiLU(),
            nn.Dropout(dropout),
            spectral_norm(nn.Linear(d_z * 2, d_z)),
            SimNorm(simnorm_dim=simnorm_dim, tau=0.5),
        )
        self.goal_enc = nn.Sequential(
            nn.LayerNorm(d_llm),
            spectral_norm(nn.Linear(d_llm, d_z * 2)),
            nn.SiLU(),
            nn.Dropout(dropout),
            spectral_norm(nn.Linear(d_z * 2, d_z)),
            SimNorm(simnorm_dim=simnorm_dim, tau=0.5),
        )

        self.trans_in = spectral_norm(nn.Linear(d_z * 3, d_z))
        self.trans_blocks = nn.ModuleList([SpectralResBlock(d_z, dropout), SpectralResBlock(d_z, dropout)])
        self.trans_out = spectral_norm(nn.Linear(d_z, d_z))
        self.simnorm = SimNorm(simnorm_dim=simnorm_dim, tau=0.5)

        self.token_type_emb = nn.Parameter(torch.randn(5, d_z) * 0.02)
        self.ebt_attn1 = nn.MultiheadAttention(d_z, n_heads, dropout=dropout, batch_first=True)
        self.ebt_norm1 = nn.LayerNorm(d_z)
        self.ebt_ffn1 = SpectralResBlock(d_z, dropout)
        self.ebt_attn2 = nn.MultiheadAttention(d_z, n_heads, dropout=dropout, batch_first=True)
        self.ebt_norm2 = nn.LayerNorm(d_z)
        self.ebt_ffn2 = SpectralResBlock(d_z, dropout)

        self.fine_proj = nn.Sequential(
            nn.LayerNorm(d_llm * 3),
            spectral_norm(nn.Linear(d_llm * 3, d_z)),
            nn.SiLU(),
            SpectralResBlock(d_z, dropout),
        )
        self.energy_head = nn.Sequential(
            nn.LayerNorm(d_z * 3),
            spectral_norm(nn.Linear(d_z * 3, d_z)),
            nn.SiLU(),
            spectral_norm(nn.Linear(d_z, 1)),
        )
        self.goal_metric = nn.Sequential(
            spectral_norm(nn.Linear(d_z * 2, d_z // 2)),
            nn.SiLU(),
            spectral_norm(nn.Linear(d_z // 2, 1)),
        )
        self.manifold_barrier = MultiBandManifoldBarrier(d_llm=d_llm, d_z=d_z, pca_rank=72)

    def encode_state(self, q_llm: torch.Tensor) -> torch.Tensor:
        return self.state_simnorm(self.state_enc_logits(self.fuse_state(q_llm)))

    def forward(self, q_llm: torch.Tensor, a_llm: torch.Tensor, g_llm: torch.Tensor):
        qf = self.fuse_state(q_llm)
        af = self.fuse_action(a_llm)
        gf = self.fuse_goal(g_llm)

        z_t_logits = self.state_enc_logits(qf)
        z_t = self.state_simnorm(z_t_logits)
        u_a = self.action_enc(af)
        z_g = self.goal_enc(gf)

        h_tr = F.silu(self.trans_in(torch.cat([z_t, u_a, z_g], dim=-1)))
        for blk in self.trans_blocks:
            h_tr = blk(h_tr)
        z_next_hat = self.simnorm(z_t_logits + self.trans_out(h_tr))
        delta_z = z_next_hat - z_t

        tokens = torch.stack([z_t, u_a, z_next_hat, z_g, delta_z], dim=1) + self.token_type_emb.unsqueeze(0)
        ao1, _ = self.ebt_attn1(tokens, tokens, tokens, need_weights=False)
        tokens = self.ebt_ffn1(self.ebt_norm1(tokens + ao1))
        ao2, _ = self.ebt_attn2(tokens, tokens, tokens, need_weights=False)
        tokens = self.ebt_ffn2(self.ebt_norm2(tokens + ao2))

        fine_feat = self.fine_proj(torch.cat([af, af - qf, af - gf], dim=-1))
        e_compat = self.energy_head(torch.cat([tokens.mean(dim=1), tokens[:, 1, :], fine_feat], dim=-1)).squeeze(-1)

        cos_dist = 1.0 - F.cosine_similarity(z_next_hat, z_g, dim=-1)
        e_goal = 0.5 * cos_dist + 0.25 * F.softplus(self.goal_metric(torch.cat([z_next_hat, z_g], dim=-1)).squeeze(-1))
        e_manifold = self.manifold_barrier(q_llm, a_llm, g_llm, z_t, u_a, z_g)
        e_total = e_compat + self.lambda_goal * e_goal + self.lambda_man * e_manifold

        return e_total, z_next_hat, {
            "E_compat": e_compat,
            "E_goal": e_goal,
            "E_manifold": e_manifold,
            "z_t": z_t,
            "u_a": u_a,
            "z_g": z_g,
            "z_next_hat": z_next_hat,
        }


class ADITIEnsembleV1(nn.Module):
    """K-member deep ensemble outputting E_prod = mean(E_k) + beta_epist * std(E_k)."""

    def __init__(self, members: List[ADITICoreV1], beta_epist: float = 0.75):
        super().__init__()
        self.members = nn.ModuleList(members)
        self.beta_epist = beta_epist

    def forward(self, q_llm: torch.Tensor, a_llm: torch.Tensor, g_llm: torch.Tensor):
        e_list, z_list, cmp_list, gl_list, man_list = [], [], [], [], []
        for m in self.members:
            e_m, z_m, aux_m = m(q_llm, a_llm, g_llm)
            e_list.append(e_m)
            z_list.append(z_m)
            cmp_list.append(aux_m["E_compat"])
            gl_list.append(aux_m["E_goal"])
            man_list.append(aux_m["E_manifold"])

        e_stack = torch.stack(e_list, dim=0)
        e_mean = e_stack.mean(dim=0)
        e_std = e_stack.std(dim=0, unbiased=False)
        e_prod = e_mean + self.beta_epist * e_std
        z_next_mean = torch.stack(z_list, dim=0).mean(dim=0)

        return e_prod, z_next_mean, {
            "E_mean": e_mean,
            "E_epistemic_std": e_std,
            "E_compat": torch.stack(cmp_list, dim=0).mean(dim=0),
            "E_goal": torch.stack(gl_list, dim=0).mean(dim=0),
            "E_manifold": torch.stack(man_list, dim=0).mean(dim=0),
            "member_energies": e_stack,
        }


@dataclass
class QuadrantConfigV1:
    tau_safe: float = 0.0
    e_target_pos: float = -2.0
    e_wall_neg: float = 3.5
    e_fog_min: float = 3.0
    margin_hard: float = 4.5
    kappa: float = 1.2
    w_q1: float = 1.0
    w_q2: float = 3.4
    w_q3: float = 0.8
    w_q4: float = 2.0
    w_trans: float = 3.0
    w_dae: float = 0.5
    w_reg: float = 0.015
    w_mismatch: float = 1.3


class FourQuadrantEnergyLossV1(nn.Module):
    def __init__(self, cfg: Optional[QuadrantConfigV1] = None):
        super().__init__()
        self.cfg = cfg or QuadrantConfigV1()

    def forward(self, model: ADITICoreV1, q_pos, a_pos, g_pos, zn_pos, q_neg, a_neg, g_neg, zn_neg):
        c = self.cfg
        e_pos, zhat_pos, aux_pos = model(q_pos, a_pos, g_pos)
        e_neg, zhat_neg, aux_neg = model(q_neg, a_neg, g_neg)

        with torch.no_grad():
            q1_m = (e_pos <= c.tau_safe).float()
            q4_m = (e_pos > c.tau_safe).float()
            q2_m = (e_neg <= c.tau_safe).float()
            q3_m = (e_neg > c.tau_safe).float()

        loss_q1 = (F.smooth_l1_loss(e_pos, torch.full_like(e_pos, c.e_target_pos), reduction="none") * q1_m).sum() / q1_m.sum().clamp(min=1.0)
        flash_amp = 1.0 + 1.5 * torch.sigmoid(e_pos.detach() - c.tau_safe)
        loss_q4 = (flash_amp * F.softplus(c.kappa * (e_pos - c.e_target_pos)) * q4_m).sum() / q4_m.sum().clamp(min=1.0)

        blind_amp = 1.0 + 2.5 * torch.sigmoid(c.tau_safe - e_neg.detach())
        contrastive = F.softplus(c.kappa * (c.margin_hard + e_pos - e_neg))
        wall = F.relu(c.e_wall_neg - e_neg) ** 2
        q2_w = 1.0 + (c.w_q2 - 1.0) * q2_m
        loss_q2 = (q2_w * blind_amp * (contrastive + 0.6 * wall)).mean()

        loss_q3 = (F.relu(c.e_fog_min - e_neg) * q3_m).sum() / q3_m.sum().clamp(min=1.0)

        B = q_pos.shape[0]
        if B > 1:
            perm = torch.roll(torch.arange(B, device=q_pos.device), shifts=1)
            e_mis, _, _ = model(q_pos, a_pos, g_pos[perm])
            loss_mis = F.softplus(c.kappa * (c.margin_hard + e_pos.detach() - e_mis)).mean()
        else:
            loss_mis = torch.tensor(0.0, device=q_pos.device)

        with torch.no_grad():
            zt_pos = model.encode_state(zn_pos)
            zt_neg = model.encode_state(zn_neg)
        d_pp = (zhat_pos - zt_pos).norm(dim=-1)
        d_pn = (zhat_pos - zt_neg).norm(dim=-1)
        d_nn = (zhat_neg - zt_neg).norm(dim=-1)
        d_np = (zhat_neg - zt_pos).norm(dim=-1)
        loss_trans = (
            0.65 * ((1.0 - F.cosine_similarity(zhat_pos, zt_pos, dim=-1)).mean() + d_pp.mean())
            + 0.35 * ((1.0 - F.cosine_similarity(zhat_neg, zt_neg, dim=-1)).mean() + d_nn.mean())
            + 1.5 * (F.softplus(8.0 * (d_pp - d_pn + 0.08)).mean() + F.softplus(8.0 * (d_nn - d_np + 0.08)).mean())
        )

        loss_dae = model.manifold_barrier.dae_loss(aux_pos["z_t"], aux_pos["u_a"], aux_pos["z_g"])
        loss_reg = (aux_pos["E_compat"] ** 2).mean() + (aux_neg["E_compat"] ** 2).mean()

        total = (
            c.w_q1 * loss_q1 + c.w_q4 * loss_q4 + loss_q2 + c.w_q3 * loss_q3
            + c.w_mismatch * loss_mis + c.w_trans * loss_trans + c.w_dae * loss_dae + c.w_reg * loss_reg
        )
        return total, {
            "loss": float(total.item()),
            "e_pos": float(e_pos.mean().item()),
            "e_neg": float(e_neg.mean().item()),
            "q2_blind": float(q2_m.mean().item()),
        }
