"""Response surrogate of a DOE (FASE 11.3; the learned surrogates of 11.8 will extend it).

Cubic polyharmonic RBF r³ + linear tail on the unit-cube coordinates (the same interpolant as the morphing, fem/morph.py:
it reproduces linear responses exactly), one per response. Positive responses are fitted in log space (u ∝ h⁻³,
m ∝ h: power laws become nearly linear). Leave-one-out error in closed form (Rippa 1999: e_i = c_i / (M⁻¹)_ii on the
augmented system), reported per response as the surrogate's declared error; duplicate points (integer rounding) are
averaged first.
"""
from __future__ import annotations

import numpy as np


class SurrogateError(ValueError):
    pass


def _phi(X: np.ndarray, C: np.ndarray) -> np.ndarray:
    D = np.sqrt(np.maximum(np.sum(X ** 2, 1)[:, None] + np.sum(C ** 2, 1)[None, :] - 2 * X @ C.T, 0.0))
    return D ** 3


class RBFSurrogate:
    def __init__(self, X: np.ndarray, y: np.ndarray, log: bool | None = None):
        X = np.asarray(X, float)
        y = np.asarray(y, float)
        ok = np.isfinite(y)
        X, y = X[ok], y[ok]
        # duplicates → mean
        keys, inv = np.unique(np.round(X, 12), axis=0, return_inverse=True)
        inv = inv.ravel()
        if len(keys) < len(X):
            y = np.bincount(inv, weights=y) / np.bincount(inv)
            X = keys
        n, d = X.shape
        if n < d + 2:
            raise SurrogateError(f'El sustituto necesita al menos {d + 2} puntos distintos válidos ({n}).')
        self.log = bool(np.all(y > 0)) if log is None else bool(log)
        t = np.log(y) if self.log else y.copy()
        self.mu, self.sd = float(t.mean()), float(t.std()) or 1.0
        t = (t - self.mu) / self.sd
        self.X = X
        P = np.column_stack([np.ones(n), X])
        M = np.zeros((n + d + 1, n + d + 1))
        M[:n, :n] = _phi(X, X)
        M[:n, n:] = P
        M[n:, :n] = P.T
        try:
            Minv = np.linalg.inv(M)
        except np.linalg.LinAlgError:
            Minv = np.linalg.pinv(M)
        rhs = np.concatenate([t, np.zeros(d + 1)])
        sol = Minv @ rhs
        self.c, self.a = sol[:n], sol[n:]
        diag = np.diag(Minv)[:n]
        e = np.where(np.abs(diag) > 1e-300, self.c / diag, 0.0)          # LOO residual in the scaled space
        loo = (t - e) * self.sd + self.mu
        y_loo = np.exp(loo) if self.log else loo
        self.y = np.exp(t * self.sd + self.mu) if self.log else t * self.sd + self.mu
        scale = max(float(np.max(np.abs(self.y))), 1e-300)
        rel = np.abs(y_loo - self.y) / np.maximum(np.abs(self.y), 1e-12 * scale)
        self.loo = {'rms_rel': float(np.sqrt(np.mean(rel ** 2))), 'max_rel': float(rel.max()),
                    'rmse': float(np.sqrt(np.mean((y_loo - self.y) ** 2))), 'n': int(n), 'log': self.log}
        sd = float(np.std(self.y))
        self.loo['nrmse'] = self.loo['rmse'] / sd if sd > 0 else 0.0     # RMSE / std of the response

    def __call__(self, U) -> np.ndarray:
        U = np.atleast_2d(np.asarray(U, float))
        t = _phi(U, self.X) @ self.c + self.a[0] + U @ self.a[1:]
        t = t * self.sd + self.mu
        return np.exp(t) if self.log else t


def coords(X: np.ndarray, lo, hi) -> np.ndarray:
    """Surrogate coordinates of parameter values: log-scaled in [0, 1] for strictly positive ranges (b, h, E, F: power
    laws y = c·Π xᵢ^pᵢ become linear in log x and log y, which the linear tail reproduces exactly), linear otherwise."""
    X = np.atleast_2d(np.asarray(X, float))
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    Z = (X - lo) / (hi - lo)
    pos = (lo > 0) & (hi > lo)
    if np.any(pos):
        Xp = np.maximum(X[:, pos], 1e-300)
        Z[:, pos] = np.log(Xp / lo[pos]) / np.log(hi[pos] / lo[pos])
    return Z


def fit_all(U: np.ndarray, Y: dict) -> dict:
    """{metric: RBFSurrogate} for every response with enough finite values (others skipped)."""
    out = {}
    for k, y in Y.items():
        y = np.asarray(y, float)
        if np.sum(np.isfinite(y)) < U.shape[1] + 2 or np.nanstd(y) == 0:
            continue
        try:
            out[k] = RBFSurrogate(U, y)
        except SurrogateError:
            continue
    return out
