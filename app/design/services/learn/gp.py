"""Gaussian-process regression = universal Kriging (FASE 11.8), DB-free.

Inputs z ∈ [0, 1]^d (the exploration coordinates: log-scaled for positive ranges, ``explore.surrogate.coords``);
response t = log y when every y > 0 (``log`` auto: power laws become linear), then standardised. Model
t(z) = h(z)ᵀβ + Z(z), h = [1, z] (linear trend; constant when there are too few points), Z a zero-mean GP with
covariance σ² (R(z, z') + η δ), R = Matérn 5/2 with one length scale per input (ARD) or squared exponential, η a
relative nugget (numerical noise of the runs: mesh changes, iterative tolerances). β and σ² are profiled out; the
length scales and η maximise the **restricted** likelihood (REML: the trend's degrees of freedom are not counted as
data), L-BFGS-B from deterministic starts (an isotropic grid + seeded LHS), so a refit is bit for bit.

Prediction (latent, noise-free) mean = hᵀβ̂ + rᵀR⁻¹(t − Hβ̂), variance σ̂² (1 − rᵀR⁻¹r + uᵀ(HᵀR⁻¹H)⁻¹u),
u = h − HᵀR⁻¹r (the trend's uncertainty included). Leave-one-out in closed form (Dubrule 1983; Rasmussen & Williams
5.12 with a trend): with P = R⁻¹ − R⁻¹H(HᵀR⁻¹H)⁻¹HᵀR⁻¹, e_i = (P t)_i / P_ii and var_i = σ̂²/P_ii (hyperparameters
kept) — the declared error and the calibration of the intervals (fraction of LOO residuals within ±1.96 σ_i,
mean of the squared standardised residuals ≈ 1). Log responses: the prediction is the median exp(μ), the interval
exp(μ ± 1.96σ), the std exp(μ)·σ (delta method).

``expected_improvement`` / ``prob_le`` for EGO (Jones, Schonlau & Welch 1998) and constraint feasibility.
"""
from __future__ import annotations

import math

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.special import ndtr

KERNELS = ('matern52', 'sqexp')
ELL_BOUNDS = (1e-2, 1e2)
ETA_BOUNDS = (1e-12, 1e-1)
Z95 = 1.959963984540054


class GPError(ValueError):
    pass


def corr(A: np.ndarray, B: np.ndarray, ell: np.ndarray, kernel: str = 'matern52') -> np.ndarray:
    D = (A[:, None, :] - B[None, :, :]) / ell
    r2 = np.einsum('ijk,ijk->ij', D, D)
    if kernel == 'sqexp':
        return np.exp(-0.5 * r2)
    r = np.sqrt(5.0 * r2)
    return (1.0 + r + r * r / 3.0) * np.exp(-r)


def _basis(Z: np.ndarray, trend: str) -> np.ndarray:
    return np.ones((len(Z), 1)) if trend == 'constant' else np.column_stack([np.ones(len(Z)), Z])


class _Fit:
    """Factorisations for one set of hyperparameters."""

    def __init__(self, Z, t, H, ell, eta, kernel):
        n = len(Z)
        R = corr(Z, Z, ell, kernel) + (eta + 1e-12) * np.eye(n)
        self.cf = cho_factor(R, lower=True)
        Ri_H = cho_solve(self.cf, H)
        Ri_t = cho_solve(self.cf, t)
        self.A = H.T @ Ri_H
        self.Acf = cho_factor(self.A + 1e-14 * np.trace(self.A) * np.eye(len(self.A)), lower=True)
        self.beta = cho_solve(self.Acf, H.T @ Ri_t)
        res = t - H @ self.beta
        self.alpha = cho_solve(self.cf, res)
        p = H.shape[1]
        self.sigma2 = max(float(res @ self.alpha) / max(n - p, 1), 1e-300)
        self.logdet = 2.0 * np.sum(np.log(np.diag(self.cf[0])))
        self.logdetA = 2.0 * np.sum(np.log(np.diag(self.Acf[0])))
        self.reml = -0.5 * ((n - p) * math.log(self.sigma2) + self.logdet + self.logdetA)
        self.Ri_H = Ri_H


class GP:
    def __init__(self, Z, y, log: bool | None = None, kernel: str = 'matern52', trend: str | None = None,
                 nugget: bool = True, seed: int = 0, n_starts: int = 6, hyper: dict | None = None,
                 warm: dict | None = None):
        Z = np.atleast_2d(np.asarray(Z, float))
        y = np.asarray(y, float)
        ok = np.isfinite(y)
        Z, y = Z[ok], y[ok]
        keys, inv = np.unique(np.round(Z, 12), axis=0, return_inverse=True)
        inv = inv.ravel()
        if len(keys) < len(Z):                                   # repeated points → their mean (nugget sees the rest)
            y = np.bincount(inv, weights=y) / np.bincount(inv)
            Z = keys
        n, d = Z.shape
        if kernel not in KERNELS:
            raise GPError(f'Núcleo desconocido «{kernel}» ({" | ".join(KERNELS)}).')
        if n < 3:
            raise GPError(f'El kriging necesita al menos 3 puntos distintos válidos ({n}).')
        self.kernel = kernel
        self.trend = trend or ('linear' if n >= 2 * (d + 1) + 2 else 'constant')
        self.log = bool(np.all(y > 0)) if log is None else bool(log and np.all(y > 0))
        t = np.log(y) if self.log else y.copy()
        self.mu, self.sd = float(t.mean()), float(t.std()) or 1.0
        self.Z, self.y, self.d, self.n = Z, y, d, n
        self.t = (t - self.mu) / self.sd
        self.H = _basis(Z, self.trend)
        if hyper is not None:
            self.ell = np.asarray(hyper['ell'], float)
            self.eta = float(hyper['eta'])
        else:
            self.ell, self.eta = self._optimise(nugget, seed, n_starts, warm)
        self.fit = _Fit(Z, self.t, self.H, self.ell, self.eta, kernel)
        self._loo()

    # ── hyperparameters ─────────────────────────────────────────────────────
    def _optimise(self, nugget, seed, n_starts, warm=None):
        from scipy.optimize import minimize
        from scipy.stats import qmc
        d = self.d
        lo = np.log(ELL_BOUNDS[0]) * np.ones(d)
        hi = np.log(ELL_BOUNDS[1]) * np.ones(d)
        if nugget:
            lo = np.append(lo, np.log(ETA_BOUNDS[0]))
            hi = np.append(hi, np.log(ETA_BOUNDS[1]))

        def unpack(th):
            return np.exp(th[:d]), (float(np.exp(th[d])) if nugget else 1e-10)

        def nll(th):
            ell, eta = unpack(th)
            try:
                return -_Fit(self.Z, self.t, self.H, ell, eta, self.kernel).reml
            except (np.linalg.LinAlgError, ValueError):
                return 1e30
        starts = [np.concatenate([np.full(d, np.log(s)), [np.log(1e-6)] if nugget else []]) for s in (0.2, 0.6, 2.0)]
        if warm is not None and len(warm.get('ell') or []) == d:           # EGO: previous optimum first
            starts.insert(0, np.concatenate([np.log(warm['ell']), [np.log(max(warm['eta'], ETA_BOUNDS[0]))]
                                             if nugget else []]))
        if n_starts > 3:
            W = qmc.LatinHypercube(d=len(lo), seed=seed).random(n_starts - 3)
            starts += [lo + w * (hi - lo) for w in W]
        best = None
        for s in starts:
            s = np.clip(s, lo, hi)
            r = minimize(nll, s, method='L-BFGS-B', bounds=list(zip(lo, hi)), options={'maxiter': 200})
            if best is None or r.fun < best.fun - 1e-12:
                best = r
        return unpack(best.x)

    # ── cross-validation ───────────────────────────────────────────────────
    def _loo(self):
        f = self.fit
        n = self.n
        Ri = cho_solve(f.cf, np.eye(n))
        P = Ri - f.Ri_H @ cho_solve(f.Acf, f.Ri_H.T)
        Pt = P @ self.t
        diag = np.maximum(np.diag(P), 1e-300)
        e = Pt / diag                                        # t_i − μ_{−i}
        s = np.sqrt(f.sigma2 / diag)
        mu_t = self.t - e
        z = e / s
        self.loo_t = (mu_t, s)
        y_loo = self._back(mu_t)
        scale = max(float(np.max(np.abs(self.y))), 1e-300)
        rel = np.abs(y_loo - self.y) / np.maximum(np.abs(self.y), 1e-12 * scale)
        sd = float(np.std(self.y))
        rmse = float(np.sqrt(np.mean((y_loo - self.y) ** 2)))
        self.loo = {'n': int(n), 'rms_rel': float(np.sqrt(np.mean(rel ** 2))), 'max_rel': float(rel.max()),
                    'rmse': rmse, 'nrmse': rmse / sd if sd > 0 else 0.0,
                    'coverage95': float(np.mean(np.abs(z) <= Z95)), 'msse': float(np.mean(z ** 2)),
                    'log': self.log}
        self.loo_points = {'predicted': y_loo.tolist(), 'actual': self.y.tolist(),
                           'lo95': self._back(mu_t - Z95 * s).tolist(), 'hi95': self._back(mu_t + Z95 * s).tolist()}

    def _back(self, t):
        v = np.asarray(t) * self.sd + self.mu
        return np.exp(v) if self.log else v

    # ── prediction ─────────────────────────────────────────────────────────
    def predict_t(self, Zs) -> tuple[np.ndarray, np.ndarray]:
        """Standardised latent mean and std at Zs (k, d)."""
        Zs = np.atleast_2d(np.asarray(Zs, float))
        f = self.fit
        r = corr(Zs, self.Z, self.ell, self.kernel)
        h = _basis(Zs, self.trend)
        mu = h @ f.beta + r @ f.alpha
        Ri_r = cho_solve(f.cf, r.T)                          # (n, k)
        u = h.T - self.H.T @ Ri_r                            # (p, k)
        var = 1.0 - np.einsum('ij,ji->i', r, Ri_r) + np.einsum('ij,ij->j', u, cho_solve(f.Acf, u))
        return mu, np.sqrt(np.maximum(var, 0.0) * f.sigma2)

    def predict(self, Zs) -> dict:
        mu, s = self.predict_t(Zs)
        m = mu * self.sd + self.mu
        ss = s * self.sd
        if self.log:
            mean = np.exp(m)
            return {'mean': mean, 'std': mean * ss, 'lo95': np.exp(m - Z95 * ss), 'hi95': np.exp(m + Z95 * ss)}
        return {'mean': m, 'std': ss, 'lo95': m - Z95 * ss, 'hi95': m + Z95 * ss}

    def __call__(self, Zs) -> np.ndarray:
        return self.predict(Zs)['mean']

    def to_t(self, y) -> np.ndarray:
        """A response value in the standardised (log) space — for thresholds of constraints / improvement."""
        y = np.asarray(y, float)
        v = np.log(np.maximum(y, 1e-300)) if self.log else y
        return (v - self.mu) / self.sd

    def relevance(self) -> np.ndarray:
        """Share of each input in the predictor's variation: mean |∂μ/∂z_i| × the training span of z_i over a Sobol
        sample of the training box (central differences), normalised to sum 1. Includes the trend (1/ℓ alone does
        not: a power law in log coordinates is all trend and its length scales say nothing)."""
        from scipy.stats import qmc
        lo, hi = self.Z.min(0), self.Z.max(0)
        span = np.where(hi > lo, hi - lo, 1.0)
        P = lo + qmc.Sobol(d=self.d, seed=0).random(256) * span
        g = np.empty(self.d)
        for i in range(self.d):
            dz = np.zeros(self.d)
            dz[i] = 1e-4 * span[i]
            g[i] = np.mean(np.abs(self.predict_t(P + dz)[0] - self.predict_t(P - dz)[0])) / 2e-4
        tot = g.sum()
        return g / tot if tot > 0 else np.full(self.d, 1.0 / self.d)

    def state(self) -> dict:
        return {'kernel': self.kernel, 'trend': self.trend, 'log': self.log, 'ell': self.ell.tolist(),
                'eta': self.eta, 'sigma2': self.fit.sigma2, 'n': self.n}


def expected_improvement(mu, s, best):
    """EI of a minimisation in the model's (standardised) space."""
    s = np.maximum(np.asarray(s, float), 1e-300)
    z = (best - mu) / s
    return (best - mu) * ndtr(z) + s * np.exp(-0.5 * z * z) / math.sqrt(2 * math.pi)


def prob_le(mu, s, limit):
    """P(t ≤ limit)."""
    s = np.maximum(np.asarray(s, float), 1e-300)
    return ndtr((limit - mu) / s)
