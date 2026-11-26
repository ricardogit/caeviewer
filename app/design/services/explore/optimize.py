"""Constrained single-objective and multi-objective optimization in the unit cube (FASE 11.3).

``F(u) → (objectives [m], constraints g [k])`` with g ≥ 0 feasible, u ∈ [0, 1]^d. Evaluations are cached by point
(SLSQP's finite-difference gradient and each constraint callback share one evaluation).
- ``minimize``: SLSQP (finite-difference gradients, step ``fd_step``) or COBYLA (derivative free; bounds as
  constraints), from the nominal point + optional LHS starts; best feasible result.
- ``nsga2``: Deb et al. 2002 — SBX crossover (η 15), polynomial mutation (η 20, p = 1/d), constrained domination
  (feasible first, then by total violation), crowding distance; returns the final population and its first front.
"""
from __future__ import annotations

import numpy as np


class OptimizeError(ValueError):
    pass


class Cached:
    """Memoised F with an evaluation log (every distinct point, in order)."""

    def __init__(self, F, decimals: int = 12):
        self.F, self.dec = F, decimals
        self.cache: dict = {}
        self.log: list = []

    def __call__(self, u):
        key = tuple(np.round(np.clip(np.asarray(u, float), 0.0, 1.0), self.dec))
        if key not in self.cache:
            f, g = self.F(np.array(key))
            self.cache[key] = (np.asarray(f, float), np.asarray(g, float))
            self.log.append(key)
        return self.cache[key]

    @property
    def n_evals(self) -> int:
        return len(self.log)


def _violation(g) -> float:
    g = np.asarray(g, float)
    return float(np.sum(np.maximum(-g, 0.0))) if g.size else 0.0


def minimize(F, d: int, x0, method: str = 'slsqp', max_iter: int = 60, fd_step: float = 1e-3, starts=None,
             ftol: float = 1e-7, cache: Cached | None = None) -> dict:
    """Single objective (F returns one objective). Returns {u, f, g, feasible, n_evals, history, message}."""
    from scipy.optimize import minimize as sp_min
    Fc = cache or Cached(F)
    method = (method or 'slsqp').lower()
    if method not in ('slsqp', 'cobyla'):
        raise OptimizeError(f'Algoritmo desconocido «{method}» (slsqp | cobyla).')
    n_g = len(Fc(np.asarray(x0, float))[1])
    history = []

    def obj(u):
        f, g = Fc(u)
        history.append({'f': float(f[0]), 'violation': _violation(g)})
        return float(f[0])

    cons = [{'type': 'ineq', 'fun': (lambda u, j=j: float(Fc(u)[1][j]))} for j in range(n_g)]
    best = None
    for s in [np.asarray(x0, float)] + [np.asarray(x, float) for x in (starts or [])]:
        if method == 'slsqp':
            r = sp_min(obj, s, method='SLSQP', bounds=[(0.0, 1.0)] * d, constraints=cons,
                       options={'maxiter': max_iter, 'ftol': ftol, 'eps': fd_step})
        else:
            box = [{'type': 'ineq', 'fun': (lambda u, i=i: float(u[i]))} for i in range(d)] + \
                  [{'type': 'ineq', 'fun': (lambda u, i=i: float(1.0 - u[i]))} for i in range(d)]
            r = sp_min(obj, s, method='COBYLA', constraints=cons + box,
                       options={'maxiter': max_iter * (d + 1), 'rhobeg': 0.25, 'tol': ftol})
        u = np.clip(r.x, 0.0, 1.0)
        f, g = Fc(u)
        cand = {'u': u.tolist(), 'f': float(f[0]), 'g': g.tolist(), 'violation': _violation(g),
                'feasible': _violation(g) <= 1e-6, 'message': str(r.message), 'iterations': int(getattr(r, 'nit', 0) or 0)}
        if best is None or (cand['feasible'], -cand['violation'], -cand['f']) > (best['feasible'], -best['violation'], -best['f']):
            best = cand
    best['n_evals'] = Fc.n_evals
    best['history'] = history
    return best


# ── NSGA-II ──────────────────────────────────────────────────────────────────

def dominates(fa, va, fb, vb) -> bool:
    """Constrained domination (Deb 2002)."""
    if va <= 0 and vb > 0:
        return True
    if va > 0 and vb > 0:
        return va < vb
    if va > 0:
        return False
    return bool(np.all(fa <= fb) and np.any(fa < fb))


def domination_matrix(F: np.ndarray, V: np.ndarray) -> np.ndarray:
    """D[p, q] = p constrained-dominates q (vectorised ``dominates``)."""
    F = np.asarray(F, float)
    V = np.asarray(V, float)
    le = np.all(F[:, None, :] <= F[None, :, :], axis=2)
    lt = np.any(F[:, None, :] < F[None, :, :], axis=2)
    feas = V <= 0
    fp, fq = feas[:, None], feas[None, :]
    D = (fp & fq & le & lt) | (fp & ~fq) | (~fp & ~fq & (V[:, None] < V[None, :]))
    np.fill_diagonal(D, False)
    return D


def nondominated_sort(F: np.ndarray, V: np.ndarray) -> list:
    D = domination_matrix(F, V)
    cnt = D.sum(axis=0)
    fronts = []
    current = np.flatnonzero(cnt == 0)
    done = np.zeros(len(F), bool)
    while len(current):
        fronts.append(current.tolist())
        done[current] = True
        cnt = cnt - D[current].sum(axis=0)
        current = np.flatnonzero((cnt == 0) & ~done)
    return fronts


def crowding(F: np.ndarray) -> np.ndarray:
    n, m = F.shape
    d = np.zeros(n)
    if n <= 2:
        return np.full(n, np.inf)
    for k in range(m):
        o = np.argsort(F[:, k])
        span = F[o[-1], k] - F[o[0], k]
        d[o[0]] = d[o[-1]] = np.inf
        if span > 0:
            d[o[1:-1]] += (F[o[2:], k] - F[o[:-2], k]) / span
    return d


def pareto_mask(F: np.ndarray, V: np.ndarray | None = None) -> np.ndarray:
    F = np.asarray(F, float)
    V = np.zeros(len(F)) if V is None else np.asarray(V, float)
    mask = np.zeros(len(F), bool)
    if len(F):
        mask[nondominated_sort(F, V)[0]] = True
    return mask & (V <= 0)


def _sbx(p1, p2, rng, eta=15.0, prob=0.9):
    c1, c2 = p1.copy(), p2.copy()
    if rng.random() > prob:
        return c1, c2
    for i in range(len(p1)):
        if rng.random() > 0.5 or abs(p1[i] - p2[i]) < 1e-14:
            continue
        y1, y2 = min(p1[i], p2[i]), max(p1[i], p2[i])
        r = rng.random()
        beta = 1.0 + 2.0 * min(y1, 1.0 - y2) / (y2 - y1)
        alpha = 2.0 - beta ** -(eta + 1)
        bq = (r * alpha) ** (1 / (eta + 1)) if r <= 1 / alpha else (1 / (2 - r * alpha)) ** (1 / (eta + 1))
        a = 0.5 * ((y1 + y2) - bq * (y2 - y1))
        b = 0.5 * ((y1 + y2) + bq * (y2 - y1))
        a, b = np.clip(a, 0, 1), np.clip(b, 0, 1)
        if rng.random() < 0.5:
            a, b = b, a
        c1[i], c2[i] = a, b
    return c1, c2


def _mutate(x, rng, eta=20.0, prob=None):
    d = len(x)
    prob = 1.0 / d if prob is None else prob
    y = x.copy()
    for i in range(d):
        if rng.random() >= prob:
            continue
        r = rng.random()
        if r < 0.5:
            dq = (2 * r + (1 - 2 * r) * (1 - y[i]) ** (eta + 1)) ** (1 / (eta + 1)) - 1
        else:
            dq = 1 - (2 * (1 - r) + 2 * (r - 0.5) * y[i] ** (eta + 1)) ** (1 / (eta + 1))
        y[i] = np.clip(y[i] + dq, 0, 1)
    return y


def nsga2(F, d: int, pop: int = 40, generations: int = 30, seed: int = 0, init=None, cache: Cached | None = None,
          callback=None) -> dict:
    """F(u) → (objectives (m,), constraints g (k,)), all minimised. Returns the final population, its first front
    (feasible non-dominated), per-generation front sizes and the evaluation count."""
    from scipy.stats import qmc
    Fc = cache or Cached(F)
    rng = np.random.default_rng(seed)
    pop = max(4, int(pop) + (int(pop) % 2))
    P = qmc.LatinHypercube(d=d, seed=seed).random(pop)
    if init is not None:
        init = np.atleast_2d(np.asarray(init, float))
        P[:len(init)] = init[:pop]

    def evaluate(X):
        out = [Fc(x) for x in X]
        return np.array([o[0] for o in out]), np.array([_violation(o[1]) for o in out])

    FP, VP = evaluate(P)
    hist = []
    for gen in range(int(generations)):
        fronts = nondominated_sort(FP, VP)
        rank = np.empty(len(P), int)
        crowd = np.empty(len(P))
        for r, fr in enumerate(fronts):
            rank[fr] = r
            crowd[fr] = crowding(FP[fr])

        def tour():
            a, b = rng.integers(len(P), size=2)
            return a if (rank[a], -crowd[a]) < (rank[b], -crowd[b]) else b
        kids = []
        while len(kids) < pop:
            c1, c2 = _sbx(P[tour()], P[tour()], rng)
            kids += [_mutate(c1, rng), _mutate(c2, rng)]
        Q = np.array(kids[:pop])
        FQ, VQ = evaluate(Q)
        R, FR, VR = np.vstack([P, Q]), np.vstack([FP, FQ]), np.concatenate([VP, VQ])
        sel = []
        for fr in nondominated_sort(FR, VR):
            if len(sel) + len(fr) <= pop:
                sel += fr
            else:
                cd = crowding(FR[fr])
                sel += [fr[i] for i in np.argsort(-cd)[:pop - len(sel)]]
                break
        P, FP, VP = R[sel], FR[sel], VR[sel]
        n_front = int(pareto_mask(FP, VP).sum())
        hist.append({'generation': gen + 1, 'front': n_front, 'feasible': int(np.sum(VP <= 0)), 'evals': Fc.n_evals})
        if callback:
            callback(gen + 1, hist[-1])
    mask = pareto_mask(FP, VP)
    return {'U': P, 'F': FP, 'V': VP, 'front': np.flatnonzero(mask).tolist(), 'history': hist, 'n_evals': Fc.n_evals}
