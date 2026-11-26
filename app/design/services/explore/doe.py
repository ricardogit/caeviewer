"""Designs of experiments in the unit cube and sensitivity indices (FASE 11.3).

- ``factorial`` (levels per parameter, ≤ MAX_FACTORIAL points), ``lhs`` (Latin hypercube), ``sobol`` (scrambled Sobol
  sequence; a power of two keeps its balance properties). All seeded: the same request gives the same points.
- ``spearman`` (rank correlation, FASE 6 style), ``src`` (standardised regression coefficients + R² of the linear
  fit) on the evaluated points; ``sobol_indices`` = first-order (Saltelli 2010) and total (Jansen 1999) indices of a
  cheap function — the DOE's surrogate (11.3) — on N (d + 2) quasi-random evaluations.
"""
from __future__ import annotations

import itertools

import numpy as np

MAX_FACTORIAL = 2000
METHODS = ('factorial', 'lhs', 'sobol')


class DOEError(ValueError):
    pass


def sample(method: str, d: int, n: int | None = None, levels: list | None = None, seed: int = 0) -> np.ndarray:
    """(n, d) points in [0, 1]^d."""
    from scipy.stats import qmc
    if method == 'factorial':
        lv = [int(x) for x in (levels or [3] * d)]
        total = int(np.prod(lv))
        if total > MAX_FACTORIAL:
            raise DOEError(f'El factorial completo tendría {total} puntos (máximo {MAX_FACTORIAL}): reduce los niveles '
                           'o usa LHS / Sobol.')
        axes = [np.linspace(0.0, 1.0, k) for k in lv]
        return np.array(list(itertools.product(*axes)), float).reshape(-1, d)
    n = int(n or 0)
    if n < 2:
        raise DOEError('El DOE necesita al menos 2 puntos.')
    if method == 'lhs':
        return qmc.LatinHypercube(d=d, seed=seed).random(n)
    if method == 'sobol':
        s = qmc.Sobol(d=d, scramble=True, seed=seed)
        m = int(np.log2(n))
        return s.random_base2(m) if 2 ** m == n else s.random(n)
    raise DOEError(f'Método de DOE desconocido «{method}» (factorial | lhs | sobol).')


def spearman(X: np.ndarray, y: np.ndarray) -> list:
    from scipy.stats import spearmanr
    out = []
    for j in range(X.shape[1]):
        if np.ptp(X[:, j]) == 0 or np.ptp(y) == 0:
            out.append(0.0)
            continue
        r = spearmanr(X[:, j], y)[0]
        out.append(float(r) if np.isfinite(r) else 0.0)
    return out


def src(X: np.ndarray, y: np.ndarray) -> tuple[list, float | None]:
    """Standardised regression coefficients and R² (None when there are too few points)."""
    n, d = X.shape
    if n < d + 2 or np.std(y) == 0:
        return [0.0] * d, None
    sx = X.std(axis=0)
    sx[sx == 0] = 1.0
    Z = (X - X.mean(axis=0)) / sx
    t = (y - y.mean()) / y.std()
    A = np.column_stack([np.ones(n), Z])
    beta, *_ = np.linalg.lstsq(A, t, rcond=None)
    r2 = 1.0 - float(np.sum((A @ beta - t) ** 2) / np.sum(t ** 2))
    return [float(b) for b in beta[1:]], r2


def sobol_indices(f, d: int, n: int = 4096, seed: int = 0) -> dict:
    """First-order S1 and total ST indices of f: (m, d) unit-cube points → (m,) values, independent uniform inputs.

    Saltelli et al. 2010 (S1 = mean(f_B (f_ABi − f_A)) / V) and Jansen (ST = mean((f_A − f_ABi)²) / 2V)."""
    from scipy.stats import qmc
    m = int(np.log2(max(n, 16)))
    P = qmc.Sobol(d=2 * d, scramble=True, seed=seed).random_base2(m)
    A, B = P[:, :d], P[:, d:]
    fA, fB = np.asarray(f(A), float), np.asarray(f(B), float)
    V = float(np.var(np.concatenate([fA, fB])))
    if V <= 0:
        return {'S1': [0.0] * d, 'ST': [0.0] * d, 'variance': 0.0, 'n': int(len(A) * (d + 2))}
    S1, ST = [], []
    for i in range(d):
        ABi = A.copy()
        ABi[:, i] = B[:, i]
        fABi = np.asarray(f(ABi), float)
        S1.append(float(np.mean(fB * (fABi - fA)) / V))
        ST.append(float(0.5 * np.mean((fA - fABi) ** 2) / V))
    return {'S1': S1, 'ST': ST, 'variance': V, 'n': int(len(A) * (d + 2))}
