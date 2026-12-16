"""TimeBase model (Huang et al., ICML 2025).

Adapted from the official implementation at https://github.com/hqh0728/TimeBase
(models/TimeBase.py, MIT License, Copyright (c) 2025 hqh0728; see
licenses/TimeBase-LICENSE). Changes: shared (non-individual) layers only,
typed config, and the forward pass always returns the orthogonal loss.

Pipeline for each channel (paper, Sec. 3.2):
    X (T)  -> Segment     -> X_his   (P x N)   N = ceil(T / P) segments of length P
           -> period norm -> subtract the mean of each in-period position over N
           -> BasisExtract   Linear(N -> R)    X_basis (P x R)
           -> SegmentForecast Linear(R -> N')  X_pred  (P x N')  N' = ceil(L / P)
           -> add mean back, flatten, keep the first L values -> Y (L)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import torch
import torch.nn as nn


@dataclass
class TimeBaseConfig:
    seq_len: int = 720      # T: look-back window (hours)
    pred_len: int = 24      # L: forecast horizon (hours)
    period_len: int = 24    # P: segment / basis length (daily period for hourly data)
    basis_num: int = 6      # R: number of basis components
    use_period_norm: bool = True  # official default (use_period_norm=1)

    def to_dict(self) -> dict:
        return asdict(self)


def orthogonal_loss(basis: torch.Tensor) -> torch.Tensor:
    """L_orth = || G - diag(G) ||_F with G = X_basis^T X_basis (paper Eq. 5-6).

    `basis` has shape (batch, P, R); G is the R x R Gram matrix of the basis
    components. Returns the batch mean, as in the official code.
    """
    gram = basis.transpose(-2, -1) @ basis
    off_diag = gram - torch.diag_embed(torch.diagonal(gram, dim1=-2, dim2=-1))
    return torch.linalg.matrix_norm(off_diag, ord="fro").mean()


class TimeBase(nn.Module):
    def __init__(self, cfg: TimeBaseConfig):
        super().__init__()
        self.cfg = cfg
        p = cfg.period_len
        self.seg_num_x = -(-cfg.seq_len // p)   # ceil
        self.seg_num_y = -(-cfg.pred_len // p)
        self.pad_seq_len = self.seg_num_x * p - cfg.seq_len

        self.ts2basis = nn.Linear(self.seg_num_x, cfg.basis_num)   # BasisExtract
        self.basis2ts = nn.Linear(cfg.basis_num, self.seg_num_y)   # SegmentForecast

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """x: (batch, seq_len, channels) -> (forecast (batch, pred_len, channels), L_orth)."""
        b, t, c = x.shape
        if t != self.cfg.seq_len:
            raise ValueError(f"expected seq_len={self.cfg.seq_len}, got {t}")
        p = self.cfg.period_len
        x = x.permute(0, 2, 1)  # (b, c, t)

        if self.pad_seq_len > 0:
            # Fill the incomplete last segment with values from the previous one (paper Sec. 3.2.1).
            pad_start = (self.seg_num_x - 1) * p
            x = torch.cat([x, x[:, :, pad_start - self.pad_seq_len:pad_start]], dim=-1)

        # (b, c, N, P) -> (b*c, P, N): each column is one segment
        x = x.reshape(b, c, self.seg_num_x, p).permute(0, 1, 3, 2).reshape(-1, p, self.seg_num_x)

        if self.cfg.use_period_norm:
            mean = x.mean(dim=-1, keepdim=True)          # per in-period position
        else:
            mean = x.reshape(b * c, -1).mean(dim=-1).reshape(-1, 1, 1)
        x = x - mean

        basis = self.ts2basis(x)        # (b*c, P, R)
        y = self.basis2ts(basis)        # (b*c, P, N')
        y = y + mean

        y = y.reshape(b, c, p, self.seg_num_y).permute(0, 1, 3, 2).reshape(b, c, -1)
        y = y.permute(0, 2, 1)[:, : self.cfg.pred_len, :]
        return y, orthogonal_loss(basis)


def count_parameters(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)
