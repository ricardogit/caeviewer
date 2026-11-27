"""Learned surrogates of a study (FASE 11.8): training data from the run history, the ``learn.train`` job, models
loaded for prediction (LRU) and the predicted-field surface pack.

**Training data** = the points of the study tree's explorations (FASE 11.3) that were solved with full runs (a
``run_id``: DOE / optimization with the full evaluator, verification points of ROM / surrogate searches) and whose
parameter set is exactly the chosen one — the "run history" in the study's own parameters (ids ``<node>:<path>``
map onto every version: ``version_of``). Points of ROM / surrogate searches are models, never training data.
Duplicated runs (cached points) count once.

**Model** = a SimulationRun(purpose='learn') with ``spec['learn']`` {parameters, training [{run_id, values, metrics,
result_hash}], metrics, fields, settings} (hashed: same data + settings → same hash), files
``SOLVER_DATA_DIR/learn/<run_id>/model.npz`` + ``model.json``; summary = per metric the Kriging state, LOO error
and calibration, relevance per parameter; per field the POD modes, energy and LOO error; the training box (validity
domain). A prediction outside the box is flagged ``extrapolation``; nothing replaces a run without verification
(``POST /model/<id>/verify`` = full runs at the points, predicted vs actual).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import OrderedDict

import numpy as np

from app.design.services.explore.evaluators import METRICS
from app.design.services.explore.surrogate import coords
from app.design.services.learn.field import FieldError, FieldModel
from app.design.services.learn.gp import GP, GPError

logger = logging.getLogger(__name__)

FIELDS = {   # key: (HDF5 field, components, label, unit, scale to display)
    'u': ('displacement', 3, 'Desplazamiento', 'mm', 1e3),
    'vm': ('von_mises_nodal', 1, 'σvM', 'MPa', 1e-6),
    'ep': ('equivalent_plastic_strain', 1, 'Deformación plástica equivalente', '', 1.0),
    'T': ('temperature', 1, 'Temperatura', '°C', 1.0),
}
LEARN_VERSION = 1                 # bump when GP / POD fitting changes the models for the same data
MAX_TRAIN = 500
MAX_FIELD_RUNS = 200
MAX_PREDICT = 2000


class LearnError(ValueError):
    def __init__(self, message, code=422):
        super().__init__(message)
        self.code = code


def _tree_ids(graph_id) -> list:
    from app.design.services.graph_service import lineage
    return [g.id for g in lineage(str(graph_id))] or [graph_id]


def sources(graph_id) -> list[dict]:
    """Explorations of the study tree with full-run points (usable as training data)."""
    from app.design.models.simulation import SimulationRun
    runs = (SimulationRun.query.filter(SimulationRun.graph_id.in_(_tree_ids(graph_id)),
                                       SimulationRun.purpose == 'explore',
                                       SimulationRun.status.in_(('done', 'failed', 'cancelled')))
            .order_by(SimulationRun.created_at.desc()).limit(200).all())
    out = []
    for r in runs:
        s = r.summary or {}
        pts = [p for p in s.get('points') or [] if p.get('status') == 'ok' and p.get('run_id')]
        if not pts:
            continue
        cfg = (r.solver_config or {}).get('explore') or {}
        out.append({'run_id': str(r.id), 'kind': cfg.get('kind'), 'method': cfg.get('method'),
                    'evaluator': (cfg.get('evaluator') or {}).get('kind'), 'status': r.status,
                    'parameters': [{'id': p['id'], 'label': p.get('label'), 'range': p.get('range')}
                                   for p in s.get('parameters') or []],
                    'n_full': len({p['run_id'] for p in pts}),
                    'created_at': r.created_at.isoformat() if r.created_at else None})
    return out


def collect(graph_id, parameter_ids: list, source_ids: list | None = None) -> dict:
    """Training points of the chosen parameter set → {parameters (union of ranges), points [{run_id, values,
    metrics}], sources}."""
    from app.design.models.simulation import SimulationRun
    want = sorted(parameter_ids)
    q = SimulationRun.query.filter(SimulationRun.graph_id.in_(_tree_ids(graph_id)), SimulationRun.purpose == 'explore')
    if source_ids:
        q = q.filter(SimulationRun.id.in_(source_ids))
    params, pts, used = {}, {}, []
    for r in q.order_by(SimulationRun.created_at).all():
        s = r.summary or {}
        ps = s.get('parameters') or []
        if sorted(p['id'] for p in ps) != want:
            continue
        got = 0
        for p in s.get('points') or []:
            if p.get('status') != 'ok' or not p.get('run_id') or p['run_id'] in pts:
                continue
            pts[p['run_id']] = {'run_id': p['run_id'], 'values': {k: float(p['values'][k]) for k in want},
                                'metrics': {k: v for k, v in (p.get('metrics') or {}).items() if k in METRICS}}
            got += 1
        if not got:
            continue
        used.append(str(r.id))
        for p in ps:
            if p['id'] not in params:
                params[p['id']] = dict(p)
            else:
                lo, hi = params[p['id']]['range']
                params[p['id']]['range'] = [min(lo, p['range'][0]), max(hi, p['range'][1])]
    if not pts:
        raise LearnError('No hay runs completos de exploraciones con exactamente esos parámetros: lanza antes un DOE '
                         'con el evaluador «runs completos».')
    if len(pts) > MAX_TRAIN:
        raise LearnError(f'Demasiados puntos de entrenamiento ({len(pts)} > {MAX_TRAIN}): elige menos fuentes.')
    runs = {str(r.id): r for r in SimulationRun.query.filter(SimulationRun.id.in_(list(pts))).all()}
    points = []
    for rid, p in pts.items():
        r = runs.get(rid)
        if r is None or r.status != 'done':
            continue
        points.append({**p, 'result_hash': r.result_hash})
    points.sort(key=lambda p: (p['result_hash'] or '', p['run_id']))
    return {'parameters': [params[k] for k in want], 'points': points, 'sources': used}


def build_config(graph_id, body: dict) -> dict:
    ids = [p['id'] if isinstance(p, dict) else p for p in body.get('parameters') or []]
    if not ids:
        raise LearnError('Elige los parámetros del sustituto.')
    data = collect(graph_id, ids, body.get('sources'))
    metrics = [m for m in body.get('metrics') or [k for k in METRICS if k != 'wall_time_s'] if m in METRICS]
    fields = [f for f in body.get('fields') or [] if f in FIELDS]
    if not metrics and not fields:
        raise LearnError('Elige al menos una métrica o un campo que aprender.')
    if len(data['points']) < 3:
        raise LearnError(f"Solo {len(data['points'])} runs completos con esos parámetros: hacen falta al menos 3 "
                         '(lanza un DOE).')
    if fields and len(data['points']) > MAX_FIELD_RUNS:
        raise LearnError(f'Un modelo de campo admite hasta {MAX_FIELD_RUNS} runs.')
    st = body.get('settings') or {}
    kernel = st.get('kernel') or 'matern52'
    if kernel not in ('matern52', 'sqexp'):
        raise LearnError('Núcleo no válido (matern52 | sqexp).')
    settings = {'kernel': kernel, 'max_modes': int(st.get('max_modes') or 20),
                'pod_tol': float(st.get('pod_tol') or 1e-8), 'log': st.get('log', 'auto')}
    return {'parameters': data['parameters'], 'training': data['points'], 'sources': data['sources'],
            'metrics': metrics, 'fields': fields, 'settings': settings}


# ── training (job learn.train) ───────────────────────────────────────────────

def learn_dir(run_id) -> str:
    from flask import current_app
    return os.path.join(str(current_app.config.get('SOLVER_DATA_DIR', 'data/solver')), 'learn', str(run_id))


def _bounds(cfg):
    lo = np.array([p['range'][0] for p in cfg['parameters']], float)
    hi = np.array([p['range'][1] for p in cfg['parameters']], float)
    return lo, hi


def _read_fields(run_ids, keys, solver_dir):
    import h5py
    from app.design.services.traceability.hasher import array_hash
    out = {k: [] for k in keys}
    nodes, conn, base = [], None, None
    for rid in run_ids:
        path = os.path.join(solver_dir, f'{rid}.h5')
        if not os.path.exists(path):
            raise LearnError(f'El run {rid[:8]} no tiene archivo de resultados.')
        with h5py.File(path, 'r') as f:
            el = np.asarray(f['elements'][:], np.int64)
            h = array_hash(el)
            if conn is None:
                conn = h
                base = {'nodes': np.asarray(f['nodes'][:], float),
                        'tris': np.asarray(f['surface_triangles'][:], np.int64)}
            elif h != conn:
                raise LearnError('Los runs de entrenamiento no comparten la malla (otra conectividad): el modelo de '
                                 'campo necesita la misma numeración — fija la malla o usa parámetros de morphing.')
            nodes.append(np.asarray(f['nodes'][:], float).ravel())
            for k in keys:
                name = FIELDS[k][0]
                g = f.get(f'fields/{name}')
                if g is None or 'step_0' not in g:
                    raise LearnError(f"El run {rid[:8]} no tiene el campo «{FIELDS[k][2]}».")
                step = int(g.attrs['final_step']) if 'final_step' in g.attrs else 0
                if 'dyn_kind' in g.attrs:
                    step = int(g.attrs['default_step'])
                out[k].append(np.asarray(g[f'step_{step}'][:], float).reshape(-1))
    N = np.array(nodes)
    moving = bool(np.ptp(N, axis=0).max() > 1e-12 * max(np.abs(N).max(), 1e-300))
    return {k: np.array(v) for k, v in out.items()}, (N if moving else None), base


def train(cfg: dict, solver_dir: str, out_dir: str, progress=None) -> dict:
    """DB-free given the HDF5 files: fit the models, write ``model.npz`` / ``model.json`` → summary."""
    t0 = time.perf_counter()
    lo, hi = _bounds(cfg)
    ids = [p['id'] for p in cfg['parameters']]
    pts = cfg['training']
    X = np.array([[p['values'][i] for i in ids] for p in pts], float)
    Z = coords(X, lo, hi)
    st = cfg.get('settings') or {}
    kernel = st.get('kernel', 'matern52')
    log = None if st.get('log', 'auto') == 'auto' else bool(st.get('log'))
    arrays = {'Z': Z, 'X': X, 'lo': lo, 'hi': hi}
    summary = {'kind': 'learn', 'parameters': cfg['parameters'], 'n_train': len(pts), 'metrics': {}, 'fields': {},
               'domain': {'lo': X.min(0).tolist(), 'hi': X.max(0).tolist()}, 'warnings': []}
    n_items = len(cfg['metrics']) + len(cfg['fields'])
    k = 0
    for m in cfg['metrics']:
        k += 1
        if progress:
            progress(100 * k / (n_items + 1), f'Kriging de {METRICS[m][0]}')
        y = np.array([np.nan if p['metrics'].get(m) is None else p['metrics'][m] for p in pts], float)
        fin = np.isfinite(y)
        if fin.sum() < 3 or np.nanstd(y) == 0:
            summary['warnings'].append(f'«{METRICS[m][0]}»: sin variación o sin datos en los runs; no se aprende.')
            continue
        try:
            g = GP(Z[fin], y[fin], log=log, kernel=kernel, seed=0)
        except GPError as e:
            summary['warnings'].append(f'«{METRICS[m][0]}»: {e}')
            continue
        arrays[f'm_{m}_Z'], arrays[f'm_{m}_y'] = g.Z, g.y
        summary['metrics'][m] = {'label': METRICS[m][0], 'unit': METRICS[m][1], 'state': g.state(), 'loo': g.loo,
                                 'loo_points': g.loo_points,
                                 'relevance': dict(zip(ids, g.relevance().tolist()))}
    if cfg['fields']:
        if progress:
            progress(100 * k / (n_items + 1), 'Leyendo los campos de los runs')
        try:
            snaps, N, base = _read_fields([p['run_id'] for p in pts], cfg['fields'], solver_dir)
        except LearnError as e:
            if not summary['metrics']:
                raise
            summary['warnings'].append(f'Campos no aprendidos: {e}')
            cfg = {**cfg, 'fields': []}
    if cfg['fields']:
        arrays['nodes'], arrays['tris'] = base['nodes'], base['tris']
        todo = [(f, snaps[f]) for f in cfg['fields']] + ([('coords', N)] if N is not None else [])
        for key, S in todo:
            k += 1
            if progress:
                progress(100 * k / (n_items + 1), f'Modelo de campo {key}')
            nc = 3 if key == 'coords' else FIELDS[key][1]
            try:
                fm = FieldModel(Z, S, ncomp=nc, tol=float(st.get('pod_tol', 1e-8)),
                                max_modes=int(st.get('max_modes', 20)), kernel=kernel)
            except FieldError as e:
                summary['warnings'].append(f'Campo «{key}»: {e}')
                continue
            big = fm.basis.size > 5_000_000
            arrays[f'f_{key}_mean'] = fm.mean
            arrays[f'f_{key}_basis'] = fm.basis.astype(np.float32) if big else fm.basis
            arrays[f'f_{key}_A'] = fm.A
            meta = FIELDS.get(key, ('coords', 3, 'Geometría', 'mm', 1e3))
            summary['fields'][key] = {'label': meta[2], 'unit': meta[3], 'ncomp': nc, 'modes': fm.r,
                                      'energy': fm.energy, 'loo': fm.loo, 'state': fm.state(), 'float32': big}
        summary['mesh'] = {'n_nodes': int(len(base['nodes'])), 'moving_nodes': N is not None}
    if not summary['metrics'] and not summary['fields']:
        raise LearnError('No se pudo aprender ninguna métrica ni campo: ' + '; '.join(summary['warnings']))
    os.makedirs(out_dir, exist_ok=True)
    np.savez(os.path.join(out_dir, 'model.npz'), **arrays)
    summary['wall_time_s'] = round(time.perf_counter() - t0, 3)
    with open(os.path.join(out_dir, 'model.json'), 'w', encoding='utf-8') as fh:
        json.dump({'config': {k: v for k, v in cfg.items() if k != 'training'}, 'summary': summary}, fh)
    return summary


def run_learn(ctx, run_id: str, spec: dict) -> dict:
    from flask import current_app
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    from app.design.services.fem.kernel import FEMKernel, _json_safe
    kernel = FEMKernel()
    kernel._update_run(run_id, 'running')
    kernel._record_fingerprint(run_id, spec)
    try:
        s = train(spec['learn'], str(current_app.config.get('SOLVER_DATA_DIR', 'data/solver')), learn_dir(run_id),
                  progress=lambda p, m: ctx.progress(p, m, force=True))
        run = db.session.get(SimulationRun, run_id)
        run.summary = _json_safe(s)
        run.status = 'done'
        run.converged = True
        run.wall_time = s['wall_time_s']
        db.session.commit()
        ctx.progress(100, f"Sustituto entrenado con {s['n_train']} runs", force=True)
        return {'run_id': run_id}
    except Exception as e:
        db.session.rollback()
        from app.jobs.handlers import JobCancelled
        status = 'cancelled' if isinstance(e, JobCancelled) else 'failed'
        msg = str(e) if isinstance(e, (LearnError, GPError, FieldError)) else f'{type(e).__name__}: {e}'
        kernel._update_run(run_id, status, error=None if status == 'cancelled' else msg)
        raise


# ── loaded models ────────────────────────────────────────────────────────────

class Model:
    """A trained surrogate rebuilt from its files (same GPs bit for bit: hyperparameters stored)."""

    def __init__(self, run_id: str, path: str):
        with open(os.path.join(path, 'model.json'), encoding='utf-8') as fh:
            meta = json.load(fh)
        self.run_id = run_id
        self.config, self.summary = meta['config'], meta['summary']
        z = np.load(os.path.join(path, 'model.npz'), allow_pickle=False)
        self.lo, self.hi = z['lo'], z['hi']
        self.ids = [p['id'] for p in self.config['parameters']]
        self.box_lo = np.array(self.summary['domain']['lo'], float)
        self.box_hi = np.array(self.summary['domain']['hi'], float)
        kernel = (self.config.get('settings') or {}).get('kernel', 'matern52')
        self.metrics = {}
        for m, info in self.summary['metrics'].items():
            st = info['state']
            self.metrics[m] = GP(z[f'm_{m}_Z'], z[f'm_{m}_y'], log=st['log'], kernel=st['kernel'], trend=st['trend'],
                                 hyper={'ell': st['ell'], 'eta': st['eta']})
        self.fields = {}
        for key, info in self.summary['fields'].items():
            self.fields[key] = FieldModel.restore(z['Z'], z[f'f_{key}_mean'], z[f'f_{key}_basis'].astype(float),
                                                  z[f'f_{key}_A'], info['state'], info['loo'], kernel=kernel)
        self.nodes = z['nodes'] if 'nodes' in z else None
        self.tris = z['tris'] if 'tris' in z else None

    def _x(self, points: list) -> np.ndarray:
        try:
            return np.array([[float(p[i]) for i in self.ids] for p in points], float)
        except (KeyError, TypeError, ValueError) as e:
            raise LearnError(f'Cada punto necesita un valor numérico para cada parámetro ({", ".join(self.ids)}).') \
                from e

    def predict(self, points: list) -> list[dict]:
        if len(points) > MAX_PREDICT:
            raise LearnError(f'Como mucho {MAX_PREDICT} puntos por petición.')
        X = self._x(points)
        Z = coords(X, self.lo, self.hi)
        span = np.maximum(self.box_hi - self.box_lo, 1e-300)
        out_by = np.maximum(np.maximum(self.box_lo - X, X - self.box_hi) / span, 0.0)
        res = [{'values': dict(zip(self.ids, x.tolist())), 'in_domain': bool(np.all(o <= 1e-9)),
                'outside_by': float(o.max()), 'metrics': {}} for x, o in zip(X, out_by)]
        for m, g in self.metrics.items():
            p = g.predict(Z)
            for i, r in enumerate(res):
                r['metrics'][m] = {k: float(p[k][i]) for k in ('mean', 'std', 'lo95', 'hi95')}
        return res

    def field(self, values: dict, key: str):
        if key not in self.fields:
            raise LearnError(f'El modelo no tiene el campo «{key}».')
        Z = coords(self._x([values]), self.lo, self.hi)
        mean, std = self.fields[key].predict(Z)
        return mean[0], std[0]


_cache: OrderedDict = OrderedDict()
_lock = threading.Lock()


def load(run) -> Model:
    if run is None or run.purpose != 'learn':
        raise LearnError('Sustituto no encontrado.', 404)
    if run.status != 'done':
        raise LearnError(f'El sustituto no está entrenado ({run.status}).', 409)
    key = (str(run.id), run.result_hash or '')
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    path = learn_dir(run.id)
    if not os.path.exists(os.path.join(path, 'model.json')):
        raise LearnError('Archivos del sustituto no encontrados.', 404)
    m = Model(str(run.id), path)
    with _lock:
        _cache[key] = m
        while len(_cache) > 4:
            _cache.popitem(last=False)
    return m


def field_pack(model: Model, values: dict, keys: list | None = None) -> bytes:
    """Surface pack (the Results viewer format, ``/surface``) of the predicted fields at ``values``: xyz (moved by the
    predicted geometry when the training morphed it), u, vm, plus extra fields ``x_<key>`` (predicted, scalars) and
    ``x_<key>_std`` (the model's pointwise std)."""
    from app.design.services.binpack import pack_arrays
    if model.nodes is None:
        raise LearnError('El modelo no tiene campos (entrénalo con al menos un campo).', 409)
    X = model.nodes
    if 'coords' in model.fields:
        X = model.field(values, 'coords')[0].reshape(-1, 3)
    tris = model.tris
    used, inv = np.unique(tris.ravel(), return_inverse=True)
    t = inv.reshape(-1, 3).astype(np.uint32)
    n = len(X)
    U = np.zeros((n, 3))
    vm = np.zeros(n)
    extras, units = [], {'xyz': 'mm', 'u': 'mm', 'vm': 'MPa'}
    fields = []
    for key in keys or [k for k in model.fields if k != 'coords']:
        mean, std = model.field(values, key)
        meta = FIELDS[key]
        if key == 'u':
            U = mean.reshape(-1, 3)
            s = np.linalg.norm(std.reshape(-1, 3), axis=1)
            fields.append('u')
            extras.append(({'key': 'u_std', 'label': 'Incertidumbre |u| (1σ)', 'unit': 'mm'}, s * 1e3))
        elif key == 'vm':
            vm = mean
            fields.append('vm')
            extras.append(({'key': 'vm_std', 'label': 'Incertidumbre σvM (1σ)', 'unit': 'MPa'}, std * 1e-6))
        else:
            extras.append(({'key': key, 'label': meta[2], 'unit': meta[3]}, mean * meta[4]))
            extras.append(({'key': f'{key}_std', 'label': f'Incertidumbre {meta[2]} (1σ)', 'unit': meta[3]},
                           std * meta[4]))
    if 'u' not in fields:
        fields.append('u')
    xyz = (X[used] * 1e3).astype(np.float32)
    header = {'run_id': f'learn:{model.run_id}', 'purpose': 'learn', 'predicted': True,
              'values': {k: float(values[k]) for k in model.ids}, 'units': units,
              'fields': fields + (['vm'] if 'vm' not in fields else []),
              'physics': ['structural'], 'n_surface_nodes': int(len(used)), 'n_triangles': int(len(t)),
              'max_u_mm': float(np.linalg.norm(U, axis=1).max() * 1e3), 'max_vm_mpa': float(vm.max() / 1e6),
              'bbox_mm': [xyz.min(0).tolist(), xyz.max(0).tolist()], 'summary': {}, 'material': {},
              'extra_fields': []}
    arrays = [('xyz', xyz), ('tris', t), ('u', (U[used] * 1e3).astype(np.float32)),
              ('vm', (vm[used] / 1e6).astype(np.float32))]
    for meta, data in extras:
        d = np.asarray(data, float)
        header['extra_fields'].append({**meta, 'min': float(d.min()), 'max': float(d.max())})
        header['units'][f"x_{meta['key']}"] = meta['unit']
        arrays.append((f"x_{meta['key']}", d[used].astype(np.float32)))
    return pack_arrays(header, arrays)
