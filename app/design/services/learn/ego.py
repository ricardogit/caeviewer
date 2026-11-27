"""Efficient global optimization (FASE 11.8; Jones, Schonlau & Welch 1998), DB-free.

``ego(F, d, objective, constraints, ...)``: F(u) for u ∈ [0, 1]^d returns the metrics dict of one (expensive)
evaluation, or None when it failed. Initial design = ``init`` points (the nominal one) + an LHS up to ``n_initial``;
then per iteration Kriging models (``gp.GP``, warm-started hyperparameters) of the objective and of every constrained
metric on the feasible-or-not evaluated points, acquisition = expected improvement (in the objective model's
standardised space; ``sense`` max is a minimisation of −t) × Π probability of feasibility (t ≤ limit for ``le``,
≥ for ``ge``, limits mapped into each model's space — log responses included), maximised over a Sobol set (2048)
with L-BFGS-B polishing of the 5 best. Without a feasible point yet, the acquisition is the probability of
feasibility alone. Stops at ``budget`` evaluations, when the best acquisition < ``tol`` (only once a feasible point
exists) or when its maximiser coincides with an evaluated point. ``coords`` maps unit points to the models' input
coordinates (the exploration's log scaling). Responses are modelled as they are (``log`` False): a log response
flattens the region near a minimum — Branin within 1 % in ≤ 30 evaluations for 2 of 5 seeds with log, 5 of 5 without.
"""
from __future__ import annotations

import numpy as np

from app.design.services.learn.gp import GP, GPError, expected_improvement, prob_le


class EGOError(ValueError):
    pass


def _feasible(m: dict, constraints: list) -> bool:
    for c in constraints:
        v = m.get(c['metric'])
        if v is None:
            return False
        if (c.get('op', 'le') == 'le' and v > c['value'] * (1 + 1e-9) + 1e-300) or \
                (c.get('op') == 'ge' and v < c['value'] * (1 - 1e-9) - 1e-300):
            return False
    return True


def ego(F, d: int, objective: dict, constraints: list | None = None, n_initial: int | None = None, budget: int = 30,
        tol: float = 1e-4, seed: int = 0, init=None, coords=None, progress=None, log: bool | None = False) -> dict:
    from scipy.optimize import minimize
    from scipy.stats import qmc
    cons = constraints or []
    coords = coords or (lambda U: U)
    n0 = int(n_initial or max(2 * d + 2, 6))
    if budget <= n0:
        raise EGOError('El presupuesto de EGO debe superar el diseño inicial.')
    sign = 1.0 if objective.get('sense', 'min') == 'min' else -1.0
    U0 = [np.asarray(u, float) for u in (init or [])]
    U0 += list(qmc.LatinHypercube(d=d, seed=seed).random(max(n0 - len(U0), 1)))
    U, M = [], []

    def run(u, role):
        u = np.clip(np.asarray(u, float), 0, 1)
        m = F(u)
        U.append(u)
        M.append((m, role))
        return m
    for u in U0:
        run(u, 'initial')
    history, warm, stop = [], {}, 'presupuesto agotado'
    it, gs = 0, {}
    while len(U) < budget:
        it += 1
        ok = [(u, m) for u, (m, _) in zip(U, M) if m is not None and m.get(objective['metric']) is not None
              and all(m.get(c['metric']) is not None for c in cons)]
        if len(ok) < 3:
            stop = 'menos de 3 evaluaciones válidas'
            break
        Uo = np.array([u for u, _ in ok])
        Z = coords(Uo)
        try:
            gs = {}
            for k in [objective['metric']] + [c['metric'] for c in cons]:
                if k not in gs:
                    gs[k] = GP(Z, np.array([m[k] for _, m in ok], float), log=log, seed=seed, n_starts=4,
                               warm=warm.get(k))
                    warm[k] = {'ell': gs[k].ell.tolist(), 'eta': gs[k].eta}
        except GPError as e:
            stop = f'kriging: {e}'
            break
        g0 = gs[objective['metric']]
        feas = np.array([_feasible(m, cons) for _, m in ok])
        tobs = sign * g0.to_t(np.array([m[objective['metric']] for _, m in ok], float))
        best_t = float(tobs[feas].min()) if feas.any() else None

        def acq(Uc):
            Zc = coords(np.clip(np.atleast_2d(Uc), 0, 1))
            mu, s = g0.predict_t(Zc)
            a = expected_improvement(sign * mu, s, best_t) if best_t is not None else np.ones(len(Zc))
            for c in cons:
                gc = gs[c['metric']]
                mc, sc = gc.predict_t(Zc)
                pf = prob_le(mc, sc, float(gc.to_t(c['value'])))
                a = a * (pf if c.get('op', 'le') == 'le' else 1.0 - pf)
            return a
        C = qmc.Sobol(d=d, seed=seed + it).random(2048)
        A = acq(C)
        cands = []
        for j in np.argsort(-A)[:5]:
            r = minimize(lambda u: -float(acq(u)[0]), C[j], method='L-BFGS-B', bounds=[(0, 1)] * d,
                         options={'maxiter': 60})
            x = np.clip(r.x, 0, 1)
            cands.append((float(acq(x)[0]), x))
        cands.sort(key=lambda c: -c[0])
        pick = next(((a, u) for a, u in cands if np.min(np.linalg.norm(Uo - u, axis=1)) > 1e-6), None)
        best = None
        if feas.any():
            vals = np.array([m[objective['metric']] for (_, m), f in zip(ok, feas) if f])
            best = float(vals.min() if sign > 0 else vals.max())
        history.append({'iteration': it, 'n_evals': len(U), 'acquisition': cands[0][0], 'best': best,
                        'feasible_found': bool(feas.any())})
        if progress:
            progress(it, len(U), best)
        if pick is None:
            stop = 'el máximo de la mejora esperada coincide con un punto ya evaluado'
            break
        if best_t is not None and pick[0] < tol:
            stop = f'mejora esperada {pick[0]:.1e} < {tol:g}'
            break
        run(pick[1], 'search')
    ok = [(i, m) for i, (m, _) in enumerate(M) if m is not None and m.get(objective['metric']) is not None
          and _feasible(m, cons)]
    best_i = (min(ok, key=lambda t: sign * t[1][objective['metric']])[0]) if ok else None
    return {'history': history, 'n_initial': len(U0), 'n_evals': len(U), 'stopped': stop, 'best_index': best_i,
            'U': [u.tolist() for u in U], 'roles': [r for _, r in M],
            'models': {k: {'loo': g.loo, 'state': g.state()} for k, g in gs.items()}}
