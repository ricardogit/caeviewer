"""Non-intrusive field model (FASE 11.8): POD of result fields + one Kriging per mode, DB-free.

Snapshots = the same nodal field of n runs on the **same mesh numbering** (identical connectivity; node coordinates
may move — morph parameters — and are then a field of their own, ``coords``). Per field: mean s̄, centred snapshots
S = [s_i − s̄], thin SVD S = U Σ Vᵀ, modes kept until the captured energy reaches 1 − ``tol`` (default 1e-8) or
``max_modes``; coefficients a_i = Σ U_i (n × r) regressed on the inputs by an independent GP per mode
(``gp.GP``, linear trend, no log). Prediction s(z) = s̄ + Σ_j â_j(z) φ_j with a pointwise std √Σ_j σ_j²(z) φ_j²
(independent modes; the truncated energy is reported, not added). Unlike the POD-Galerkin ROM of FASE 5 no
operator is projected, so any physics the kernel solves is admissible (plasticity, contact, fluids, transients at a
fixed output step).

Declared error = leave-one-out per snapshot: ‖s_i − ŝ_i‖² = Σ_j (a_ij − â_ij^{LOO})² + ‖truncation_i‖² (closed-form
GP LOO per mode; the basis and the mean are those of all snapshots, slightly optimistic for small n), reported as
the relative L2 error ‖s_i − ŝ_i‖ / ‖s_i‖ (mean / max; ``rel_l2_pooled`` = √(Σ‖s_i − ŝ_i‖² / Σ‖s_i‖²), not inflated by
runs whose field is almost zero, e.g. barely plastic ones) and as the error of the field's maximum |·| (what the
metrics compare).
"""
from __future__ import annotations

import numpy as np

from app.design.services.learn.gp import GP, GPError


class FieldError(ValueError):
    pass


class FieldModel:
    def __init__(self, Z, S, ncomp: int = 1, tol: float = 1e-8, max_modes: int = 20, kernel: str = 'matern52',
                 seed: int = 0, state: dict | None = None):
        """``Z`` (n, d) coordinates, ``S`` (n, m) snapshots (m = n_nodes · ncomp, node-major)."""
        Z = np.atleast_2d(np.asarray(Z, float))
        S = np.asarray(S, float)
        n = len(S)
        if n < 3 or len(Z) != n:
            raise FieldError(f'El modelo de campo necesita al menos 3 runs ({n}).')
        if not np.all(np.isfinite(S)):
            raise FieldError('Hay valores no finitos en los campos de entrenamiento.')
        self.ncomp = int(ncomp)
        self.Z = Z
        self.mean = S.mean(0)
        C = S - self.mean
        U, sig, Vt = np.linalg.svd(C, full_matrices=False)
        en = sig ** 2
        tot = float(en.sum())
        if tot <= 0:                                            # constant field
            r = 0
        else:
            cum = np.cumsum(en) / tot
            r = int(np.searchsorted(cum, 1.0 - tol) + 1)
            r = max(1, min(r, max_modes, n - 1, int(np.sum(sig > 1e-12 * sig[0]))))
        self.r = r
        self.basis = Vt[:r].copy()                              # (r, m), orthonormal rows
        A = U[:, :r] * sig[:r]                                  # (n, r)
        self.energy = float(en[:r].sum() / tot) if tot > 0 else 1.0
        self.sig = sig
        self.A = A
        self.kernel, self.seed = kernel, seed
        self._gps(state)
        trunc2 = np.maximum(np.sum(C ** 2, 1) - np.sum(A ** 2, 1), 0.0)
        err2 = trunc2.copy()
        for j, g in enumerate(self.gps):
            mu_t, _ = g.loo_t
            a_loo = mu_t * g.sd + g.mu
            err2 += (A[:, j] - a_loo) ** 2
        norms = np.linalg.norm(S, axis=1)
        rel = np.sqrt(err2) / np.maximum(norms, 1e-300)
        mx = np.abs(S).reshape(n, -1, self.ncomp)
        mx = (np.linalg.norm(mx, axis=2) if self.ncomp > 1 else mx[..., 0]).max(1)
        rec = self._loo_fields(A, C)
        rmx = np.abs(rec).reshape(n, -1, self.ncomp)
        rmx = (np.linalg.norm(rmx, axis=2) if self.ncomp > 1 else rmx[..., 0]).max(1)
        self.loo = {'n': int(n), 'modes': int(r), 'energy': self.energy, 'rel_l2_mean': float(rel.mean()),
                    'rel_l2_max': float(rel.max()),
                    'rel_l2_pooled': float(np.sqrt(err2.sum() / max(float(np.sum(norms ** 2)), 1e-300))),
                    'truncation_rel_max': float(
                        np.sqrt(trunc2 / np.maximum(norms ** 2, 1e-300)).max()),
                    'max_rel_mean': float(np.mean(np.abs(rmx - mx) / np.maximum(mx, 1e-300))),
                    'max_rel_max': float(np.max(np.abs(rmx - mx) / np.maximum(mx, 1e-300)))}

    def _gps(self, state=None):
        self.gps = []
        modes = (state or {}).get('modes') or [None] * self.r
        for j in range(self.r):
            try:
                self.gps.append(GP(self.Z, self.A[:, j], log=False, kernel=self.kernel, seed=self.seed,
                                   hyper=modes[j]))
            except GPError as e:
                raise FieldError(str(e)) from e

    @classmethod
    def restore(cls, Z, mean, basis, A, state: dict, loo: dict, kernel: str = 'matern52'):
        """Rebuild a trained model from its stored parts (no snapshots, no SVD): the same GPs bit for bit."""
        self = cls.__new__(cls)
        self.Z = np.atleast_2d(np.asarray(Z, float))
        self.mean, self.basis, self.A = np.asarray(mean, float), np.asarray(basis, float), np.asarray(A, float)
        self.r, self.ncomp, self.energy = int(state['r']), int(state['ncomp']), float(state['energy'])
        self.kernel, self.seed, self.loo = kernel, 0, loo
        self._gps(state)
        return self

    def _loo_fields(self, A, C):
        """LOO reconstructions (n, m) — only for the error of the field maximum."""
        Ahat = np.column_stack([(g.loo_t[0] * g.sd + g.mu) for g in self.gps]) if self.gps else np.zeros((len(A), 0))
        return self.mean + Ahat @ self.basis

    def predict(self, Zs) -> tuple[np.ndarray, np.ndarray]:
        """→ (mean (k, m), std (k, m))."""
        Zs = np.atleast_2d(np.asarray(Zs, float))
        if not self.gps:
            return np.tile(self.mean, (len(Zs), 1)), np.zeros((len(Zs), len(self.mean)))
        mus, var = [], []
        for g in self.gps:
            p = g.predict(Zs)
            mus.append(p['mean'])
            var.append(p['std'] ** 2)
        M = np.column_stack(mus)
        V = np.column_stack(var)
        return self.mean + M @ self.basis, np.sqrt(V @ (self.basis ** 2))

    def state(self) -> dict:
        return {'modes': [{'ell': g.ell.tolist(), 'eta': g.eta} for g in self.gps], 'r': self.r,
                'ncomp': self.ncomp, 'energy': self.energy}
