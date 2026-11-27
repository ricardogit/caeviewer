"""Exploration jobs (FASE 11.3): ``explore.doe`` and ``explore.optimize`` on the queue (worker, queue ``solve``).

The exploration is a SimulationRun(purpose='explore') with its setup under ``spec['explore']`` (hashed):
{kind doe|optimize, method, parameters [{id, range, levels}], evaluator {kind full|rom|surrogate, rom_id, doe_id},
objectives [{metric, sense min|max}], constraints [{metric, op le|ge, value}], settings {...}}. Its summary holds the
points table (values, metrics, run ids, feasibility), sensitivities (DOE), the optimum / Pareto front and, when the
search ran on the ROM or a surrogate, the full-run verification of the optimum and of up to ``verify_points`` front
points (predicted vs full). The summary is written after every point so the UI can follow the progress.
"""
from __future__ import annotations

import logging
import math
import time

import numpy as np

from app.design.services.explore import doe as doe_mod
from app.design.services.explore import optimize as opt
from app.design.services.explore.evaluators import (METRICS, EvaluatorError, FullEvaluator, KrigingEvaluator,
                                                    ROMEvaluator, SurrogateEvaluator)
from app.design.services.explore.params import ParamError, Space

logger = logging.getLogger(__name__)

FEAS_TOL = 1e-6
SAVE_EVERY_S = 1.5


class ExploreError(ValueError):
    pass


def constraint_values(metrics: dict, constraints: list) -> list | None:
    """g ≥ 0 feasible, normalised by |limit|; None when a constrained metric is missing."""
    g = []
    for c in constraints:
        v = metrics.get(c['metric'])
        if v is None:
            return None
        lim = float(c['value'])
        s = max(abs(lim), 1e-300)
        g.append((lim - v) / s if c.get('op', 'le') == 'le' else (v - lim) / s)
    return g


def objective_values(metrics: dict, objectives: list) -> list | None:
    out = []
    for o in objectives:
        v = metrics.get(o['metric'])
        if v is None:
            return None
        out.append(float(v) if o.get('sense', 'min') == 'min' else -float(v))
    return out


def make_evaluator(space, cfg: dict, run, spec: dict, ctx=None):
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    ev = cfg.get('evaluator') or {'kind': 'full'}
    kind = ev.get('kind', 'full')
    if kind == 'full':
        return FullEvaluator(space, run, spec, check_cancel=ctx.check_cancel if ctx else None)
    if kind == 'rom':
        return ROMEvaluator(space, db.session.get(SimulationRun, ev.get('rom_id')), spec)
    if kind == 'surrogate':
        return SurrogateEvaluator(space, db.session.get(SimulationRun, ev.get('doe_id')))
    if kind == 'kriging':
        return KrigingEvaluator(space, db.session.get(SimulationRun, ev.get('model_id')))
    raise ExploreError(f'Evaluador desconocido «{kind}» (full | rom | surrogate | kriging).')


class Recorder:
    """Points table + periodic summary writes."""

    def __init__(self, run_id, space, cfg, evaluator, progress=None):
        self.run_id, self.space, self.cfg, self.ev = run_id, space, cfg, evaluator
        self.points: list = []
        self.progress = progress
        self.t0 = time.perf_counter()
        self._last = 0.0
        self.extra: dict = {}

    def add(self, values: dict, res: dict, role: str = 'search', predicted: dict | None = None) -> dict:
        m = res.get('metrics') or {}
        g = constraint_values(m, self.cfg.get('constraints') or []) if res.get('status') == 'ok' else None
        p = {'i': len(self.points), 'values': values, 'status': res.get('status'), 'metrics': m,
             'run_id': res.get('run_id'), 'cached': res.get('cached', False), 'error': res.get('error'),
             'role': role, 'feasible': bool(g is not None and all(x >= -FEAS_TOL for x in g))}
        if res.get('within_range') is False:
            p['extrapolated'] = True
        if res.get('std'):
            p['std'] = res['std']
        if predicted is not None:
            p['predicted'] = predicted
        self.points.append(p)
        self.save()
        return p

    def summary(self, final: bool = False) -> dict:
        ok = [p for p in self.points if p['status'] == 'ok']
        return {'kind': 'explore', 'explore_kind': self.cfg['kind'], 'method': self.cfg.get('method'),
                'evaluator': getattr(self.ev, 'kind', None), 'parameters': self.space.to_dict(),
                'objectives': self.cfg.get('objectives') or [], 'constraints': self.cfg.get('constraints') or [],
                'metrics': {k: {'label': v[0], 'unit': v[1]} for k, v in METRICS.items()},
                'points': self.points, 'n_points': len(self.points), 'n_ok': len(ok),
                'n_failed': sum(p['status'] == 'failed' for p in self.points),
                'n_invalid': sum(p['status'] == 'invalid' for p in self.points),
                'n_feasible': sum(p['feasible'] for p in ok),
                'n_solved': getattr(self.ev, 'n_solved', 0) + self.extra.get('verification', {}).get('n_solved', 0),
                'n_cached': getattr(self.ev, 'n_cached', 0) + self.extra.get('verification', {}).get('n_cached', 0),
                'n_model_evals': getattr(self.ev, 'n_evals', 0),
                'wall_time_s': round(time.perf_counter() - self.t0, 2), 'final': final, **self.extra}

    def save(self, force: bool = False, final: bool = False):
        now = time.perf_counter()
        if not force and now - self._last < SAVE_EVERY_S:
            return
        self._last = now
        from app.extensions import db
        from app.design.models.simulation import SimulationRun
        from app.design.services.fem.kernel import _json_safe
        run = db.session.get(SimulationRun, self.run_id)
        if run is not None:
            run.summary = _json_safe(self.summary(final))
            db.session.commit()


def _clean(x):
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


# ── DOE ──────────────────────────────────────────────────────────────────────

def sensitivities(space, points: list) -> dict:
    """Per response: Spearman, SRC + R², and Sobol S1 / ST on the DOE's surrogate (with its LOO error)."""
    from app.design.services.explore.surrogate import fit_all
    ok = [p for p in points if p['status'] == 'ok']
    if len(ok) < 3:
        return {}
    from app.design.services.explore.surrogate import coords
    X = np.array([[p['values'][i] for i in space.ids] for p in ok], float)
    lo, hi = np.array(space.lo), np.array(space.hi)
    U = coords(X, lo, hi)
    out = {}
    Y = {k: np.array([np.nan if p['metrics'].get(k) is None else p['metrics'][k] for p in ok], float) for k in METRICS}
    models = fit_all(U, Y) if len(ok) >= space.d + 2 else {}
    for k, y in Y.items():
        fin = np.isfinite(y)
        if fin.sum() < 3 or np.nanstd(y) == 0 or k == 'wall_time_s':
            continue
        rho = doe_mod.spearman(X[fin], y[fin])
        coef, r2 = doe_mod.src(X[fin], y[fin])
        s2 = sum(r * r for r in rho) or 1.0
        entry = {'spearman': dict(zip(space.ids, rho)), 'share': dict(zip(space.ids, [r * r / s2 for r in rho])),
                 'src': dict(zip(space.ids, coef)), 'r2_linear': r2}
        if k in models:
            si = doe_mod.sobol_indices(lambda W, mk=models[k]: mk(coords(lo + W * (hi - lo), lo, hi)), space.d, 4096,
                                       seed=0)
            entry['sobol'] = {'S1': dict(zip(space.ids, si['S1'])), 'ST': dict(zip(space.ids, si['ST'])),
                              'n_evaluations': si['n'], 'surrogate_loo': models[k].loo}
        out[k] = entry
    return out


def run_points(rec: Recorder, space, cfg: dict, ctx):
    """Explicit points (FASE 11.8 verification of a learned surrogate): full runs at ``settings.points``; with
    ``settings.predict_model`` each point carries the model's prediction and the summary the predicted-vs-actual
    errors, standardised errors (actual − mean)/std and whether the actual value fell in the 95 % interval."""
    st = cfg.get('settings') or {}
    model = None
    if st.get('predict_model'):
        from app.design.models.simulation import SimulationRun
        from app.extensions import db
        from app.design.services.learn.service import load
        model = load(db.session.get(SimulationRun, st['predict_model']))
    pts = st.get('points') or []
    out = []
    for k, vals in enumerate(pts):
        if ctx:
            ctx.check_cancel()
            ctx.progress(100 * k / max(len(pts), 1), f'Run completo {k + 1}/{len(pts)}', force=True)
        vals = {i: float(vals[i]) for i in space.ids}
        pred = model.predict([vals])[0] if model is not None else None
        p = rec.add(vals, rec.ev.evaluate(vals), role='verify',
                    predicted={m: v['mean'] for m, v in pred['metrics'].items()} if pred else None)
        if pred is None:
            continue
        err, zs, inside = {}, {}, {}
        for m, v in pred['metrics'].items():
            a = (p['metrics'] or {}).get(m)
            if a is None:
                continue
            err[m] = (v['mean'] - a) / abs(a) if a != 0 else None
            zs[m] = (a - v['mean']) / v['std'] if v['std'] > 0 else None
            inside[m] = bool(v['lo95'] <= a <= v['hi95'])
        out.append({'point': p['i'], 'status': p['status'], 'in_domain': pred['in_domain'], 'rel_error': err,
                    'z': zs, 'within95': inside, 'predicted': pred['metrics']})
    if model is not None:
        rec.extra['verification'] = {'model_id': st['predict_model'], 'points': out,
                                     'declared': {m: i['loo'] for m, i in model.summary['metrics'].items()}}


def run_ego(rec: Recorder, space, cfg: dict, ctx):
    """Efficient global optimization with full runs (FASE 11.8, ``learn.ego``): each evaluation is a recorded point
    (role ``initial`` / ``search``); settings n_initial, max_evals, ei_tol, seed."""
    from app.design.services.explore.surrogate import coords
    from app.design.services.learn.ego import EGOError, ego
    st = cfg.get('settings') or {}
    objs, cons = cfg.get('objectives') or [], cfg.get('constraints') or []
    if len(objs) != 1:
        raise ExploreError('EGO optimiza un único objetivo.')
    lo, hi = np.array(space.lo), np.array(space.hi)
    budget = int(st.get('max_evals') or 30)
    seen = {}

    def F(u):
        vals = space.values(u)
        key = tuple(vals[i] for i in space.ids)
        if key not in seen:
            if ctx:
                ctx.check_cancel()
            seen[key] = rec.add(vals, rec.ev.evaluate(vals), role='initial' if len(seen) < n0 else 'search')
        p = seen[key]
        return p['metrics'] if p['status'] == 'ok' else None

    def prog(it, n, best):
        if ctx:
            ctx.progress(100 * n / budget, f"EGO iteración {it}: {n} runs, mejor {'—' if best is None else f'{best:.6g}'}",
                         force=True)
    n0 = int(st.get('n_initial') or max(2 * space.d + 2, 6))
    try:
        res = ego(F, space.d, objs[0], cons, n_initial=n0, budget=budget, tol=float(st.get('ei_tol') or 1e-4),
                  seed=int(st.get('seed') or 0), init=[space.nominal_unit()],
                  coords=lambda U: coords(lo + np.asarray(U) * (hi - lo), lo, hi), progress=prog)
    except EGOError as e:
        raise ExploreError(str(e)) from e
    rec.extra['ego'] = {k: res[k] for k in ('history', 'n_initial', 'n_evals', 'stopped', 'models')}


def run_doe(rec: Recorder, space, cfg: dict, ctx):
    st = cfg.get('settings') or {}
    method = cfg.get('method') or 'lhs'
    if method == 'points':
        return run_points(rec, space, cfg, ctx)
    levels = [p.get('levels') or int(st.get('levels') or 3) for p in space.params]
    U = doe_mod.sample(method, space.d, st.get('n_samples'), levels, int(st.get('seed') or 0))
    if st.get('include_nominal'):
        U = np.vstack([space.nominal_unit(), U])
    n = len(U)
    for k, u in enumerate(U):
        if ctx:
            ctx.check_cancel()
            ctx.progress(100 * k / n, f'Punto {k + 1}/{n}', force=True)
        vals = space.values(u)
        rec.add(vals, rec.ev.evaluate(vals), role='doe')
    rec.extra['sensitivity'] = sensitivities(space, rec.points)
    objs = cfg.get('objectives') or []
    if objs:
        rec.extra.update(_best(rec, objs))


def _best(rec: Recorder, objs: list) -> dict:
    """Best feasible point (one objective) or the feasible Pareto set (several) among the recorded points."""
    ok = [p for p in rec.points if p['status'] == 'ok' and p['feasible'] and p['role'] != 'verify'
          and objective_values(p['metrics'], objs) is not None]
    if not ok:
        return {'optimum': None}
    F = np.array([objective_values(p['metrics'], objs) for p in ok])
    if len(objs) == 1:
        return {'optimum': ok[int(np.argmin(F[:, 0]))]['i']}
    mask = opt.pareto_mask(F)
    front = sorted([ok[i]['i'] for i in np.flatnonzero(mask)], key=lambda i: rec.points[i]['metrics'][objs[0]['metric']])
    return {'pareto': front}


# ── optimization ─────────────────────────────────────────────────────────────

def run_optimize(rec: Recorder, space, cfg: dict, ctx):
    st = cfg.get('settings') or {}
    objs = cfg.get('objectives') or []
    cons = cfg.get('constraints') or []
    method = cfg.get('method') or 'sizing'
    if not objs:
        raise ExploreError('La optimización necesita al menos un objetivo.')
    pareto = method == 'pareto'
    if pareto and len(objs) < 2:
        raise ExploreError('El frente de Pareto necesita dos o más objetivos.')
    if not pareto and len(objs) != 1:
        raise ExploreError('El dimensionado / la forma optimizan un único objetivo (usa Pareto para varios).')
    if method == 'ego':
        if rec.ev.kind != 'full':
            raise ExploreError('EGO trabaja con runs completos (su propio kriging decide dónde calcular).')
        return _ego_dispatch(rec, space, cfg, ctx)
    BIG = 1e30
    by_key: dict = {}

    def F(u):
        vals = space.values(u)
        key = tuple(vals[i] for i in space.ids)
        if key not in by_key:
            if ctx:
                ctx.check_cancel()
            by_key[key] = rec.add(vals, rec.ev.evaluate(vals), role='search')
        p = by_key[key]
        f = objective_values(p['metrics'], objs) if p['status'] == 'ok' else None
        g = constraint_values(p['metrics'], cons) if p['status'] == 'ok' else None
        if f is None:
            return [BIG] * len(objs), [-1.0] * max(len(cons), 1)
        return f, (g if cons else [])

    if pareto:
        pop = int(st.get('population') or 40)
        gens = int(st.get('generations') or 30)

        def cb(gen, h):
            if ctx:
                ctx.progress(100 * gen / gens * (0.8 if rec.ev.kind != 'full' else 1.0),
                             f"Generación {gen}/{gens}: frente {h['front']}", force=True)
        res = opt.nsga2(F, space.d, pop=pop, generations=gens, seed=int(st.get('seed') or 0),
                        init=[space.nominal_unit()], callback=cb)
        rec.extra['generations'] = res['history']
    else:
        algo = (st.get('algorithm') or 'slsqp').lower()
        if algo == 'slsqp' and any(p['integer'] for p in space.params):
            raise ExploreError('SLSQP necesita parámetros continuos: usa COBYLA o Pareto con parámetros enteros.')
        from scipy.stats import qmc
        n_starts = max(0, int(st.get('n_starts') or 0))
        starts = qmc.LatinHypercube(d=space.d, seed=int(st.get('seed') or 0)).random(n_starts) if n_starts else None
        x0 = st.get('x0_unit') or space.nominal_unit()
        if ctx:
            ctx.progress(1, f'Optimizando ({algo.upper()})', force=True)
        res = opt.minimize(F, space.d, x0, method=algo, max_iter=int(st.get('max_iter') or 60),
                           fd_step=float(st.get('fd_step') or 1e-3), starts=starts)
        rec.extra['optimizer'] = {k: res[k] for k in ('message', 'iterations', 'n_evals', 'feasible', 'violation')}
    rec.extra.update(_best(rec, objs))
    if rec.ev.kind != 'full':
        verify(rec, space, cfg, ctx)


def _ego_dispatch(rec, space, cfg, ctx):
    run_ego(rec, space, cfg, ctx)
    rec.extra.update(_best(rec, cfg.get('objectives') or []))


def verify(rec: Recorder, space, cfg: dict, ctx):
    """Full runs at the optimum / Pareto points found on the ROM or surrogate: predicted vs full metrics."""
    from app.design.models.simulation import SimulationRun
    from app.extensions import db
    n_verify = int((cfg.get('settings') or {}).get('verify_points') or 6)
    picks = []
    if rec.extra.get('optimum') is not None:
        picks = [rec.extra['optimum']]
    elif rec.extra.get('pareto'):
        fr = rec.extra['pareto']
        idx = np.unique(np.round(np.linspace(0, len(fr) - 1, min(n_verify, len(fr)))).astype(int))
        picks = [fr[i] for i in idx]
    if not picks:
        rec.extra['verification'] = {'points': [], 'note': 'No hay punto factible que verificar.'}
        return
    run = db.session.get(SimulationRun, rec.run_id)
    base = dict(run.solver_config or {})
    full = FullEvaluator(space, run, base, check_cancel=ctx.check_cancel if ctx else None)
    out = []
    for k, i in enumerate(picks):
        if ctx:
            ctx.progress(80 + 20 * k / len(picks), f'Verificación con run completo {k + 1}/{len(picks)}', force=True)
        src = rec.points[i]
        res = full.evaluate(src['values'])
        p = rec.add(src['values'], res, role='verify', predicted=src['metrics'])
        err = {}
        for m, v in (p['metrics'] or {}).items():
            pv = src['metrics'].get(m)
            if v is not None and pv is not None and m != 'wall_time_s' and v != 0:
                err[m] = (pv - v) / abs(v)
        out.append({'of': i, 'point': p['i'], 'status': p['status'], 'feasible': p['feasible'], 'rel_error': err})
    rec.extra['verification'] = {'points': out, 'n_solved': full.n_solved, 'n_cached': full.n_cached}
    if rec.extra.get('optimum') is not None and out:
        rec.extra['optimum_verified'] = out[0]['point']
        if not out[0]['feasible']:
            rec.extra.setdefault('warnings', []).append(
                'El óptimo del modelo reducido no cumple las restricciones con el run completo: estrecha el rango '
                'o reoptimiza con runs completos desde este punto.')


# ── job entry ────────────────────────────────────────────────────────────────

def run_explore(ctx, run_id: str, spec: dict) -> dict:
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    from app.design.services.fem.kernel import FEMKernel
    kernel = FEMKernel()
    cfg = spec.get('explore') or {}
    kernel._update_run(run_id, 'running')
    kernel._record_fingerprint(run_id, spec)
    rec = None
    try:
        run = db.session.get(SimulationRun, run_id)
        space = Space(str(run.graph_id), cfg.get('parameters') or [])
        ev = make_evaluator(space, cfg, run, spec, ctx)
        rec = Recorder(run_id, space, cfg, ev)
        if getattr(ev, 'loo', None):
            rec.extra['surrogate'] = {'doe_id': getattr(ev, 'doe_id', None), 'model_id': getattr(ev, 'model_id', None),
                                      'loo': ev.loo}
        if cfg.get('kind') == 'doe':
            run_doe(rec, space, cfg, ctx)
        elif cfg.get('kind') == 'optimize':
            run_optimize(rec, space, cfg, ctx)
        else:
            raise ExploreError(f"Tipo de exploración desconocido «{cfg.get('kind')}».")
        rec.save(force=True, final=True)
        run = db.session.get(SimulationRun, run_id)
        run.status = 'done'
        run.converged = True
        run.wall_time = rec.summary()['wall_time_s']
        db.session.commit()
        ctx.progress(100, f'Exploración terminada: {len(rec.points)} puntos', force=True)
        return {'run_id': run_id, 'n_points': len(rec.points)}
    except Exception as e:
        from app.jobs.handlers import JobCancelled
        db.session.rollback()
        if rec is not None:
            try:
                rec.save(force=True)
            except Exception:
                db.session.rollback()
        status = 'cancelled' if isinstance(e, JobCancelled) else 'failed'
        msg = str(e) if isinstance(e, (ExploreError, EvaluatorError, ParamError, doe_mod.DOEError,
                                       opt.OptimizeError)) else f'{type(e).__name__}: {e}'
        kernel._update_run(run_id, status, error=None if status == 'cancelled' else msg)
        raise
