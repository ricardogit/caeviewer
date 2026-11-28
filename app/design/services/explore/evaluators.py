"""Evaluators of an exploration point (FASE 11.3): {parameter id: value} → metrics.

- ``FullEvaluator`` — the plain kernel run (any physics the run supports): the point's spec is the graph with the
  values applied in memory; every distinct point is a SimulationRun(purpose='explore_point') with hash, canonical
  inputs, ``parameter_delta`` against the exploration's base inputs and its HDF5 (openable in Results). A point whose
  hash already has a finished run (any earlier exploration / run) reuses it (``cached``).
- ``ROMEvaluator`` — a finished POD ROM of the study (FASE 5) when every parameter is one the ROM varies (E, ν, ρ,
  load magnitudes, morph amounts): checked at setup by building the spec at both ends of each range and comparing it
  with the ROM's base spec with only those values changed. Mass from the (morphed) base mesh volume.
- ``SurrogateEvaluator`` — RBF of a finished DOE exploration with the same parameters (``surrogate.py``), extrapolation
  flagged; its declared error = the leave-one-out error.
- ``KrigingEvaluator`` — a trained learned surrogate (FASE 11.8, ``learn.service``) with the same parameters: mean +
  std per metric, outside the training box flagged.

Metrics (all evaluators): max_u_mm, max_vm_mpa, mass_kg, volume_cm3, safety_factor, f1_hz, buckling_factor,
wall_time_s.
"""
from __future__ import annotations

import json
import math
import time
import uuid as _uuid

import numpy as np

METRICS = {   # key: (label, unit)
    'mass_kg': ('Masa', 'kg'),
    'max_u_mm': ('Desplazamiento máx.', 'mm'),
    'max_vm_mpa': ('σvM máx.', 'MPa'),
    'safety_factor': ('Factor de seguridad', ''),
    'f1_hz': ('1.ª frecuencia', 'Hz'),
    'buckling_factor': ('Factor de pandeo λ₁', ''),
    'volume_cm3': ('Volumen', 'cm³'),
    'wall_time_s': ('Tiempo de cálculo', 's'),
}
# RESULT targets → constraints (FASE 11.2 objectives)
TARGET_CONSTRAINTS = {'target_max_u_mm': ('max_u_mm', 'le'), 'target_max_vm_mpa': ('max_vm_mpa', 'le'),
                      'target_min_sf': ('safety_factor', 'ge'), 'target_max_mass_kg': ('mass_kg', 'le'),
                      'target_min_f1_hz': ('f1_hz', 'ge'), 'target_max_wall_s': ('wall_time_s', 'le'),
                      'target_min_buckling_factor': ('buckling_factor', 'ge')}
REUSE_PURPOSES = ('run', 'reproduce', 'explore_point')


class EvaluatorError(ValueError):
    pass


def point_limit(graph_id: str, spec: dict, mat_props: dict | None) -> float | None:
    """Stress limit [Pa] of a point: RESULT allowable, else σy of the point's material / MATERIAL node."""
    from app.design.services.post.data import material_limit
    from app.design.services.post.service import targets
    t = targets(graph_id)
    if t.get('target_max_vm_mpa'):
        return t['target_max_vm_mpa'] * 1e6
    return material_limit(spec.get('material')) or material_limit(mat_props)


def metrics_from_rd(rd, summary: dict, rho, limit: float | None) -> dict:
    m = {'wall_time_s': summary.get('wall_time_s'), 'n_dof': summary.get('n_dof')}
    if not rd.dynamic:
        m['max_u_mm'] = float(np.linalg.norm(rd.u, axis=1).max() * 1000.0)
        m['max_vm_mpa'] = float(rd.vm.max() / 1e6)
    elif rd.dynamic.get('kind') == 'buckling':           # the static state of the loads, not the mode shapes
        pre = (summary.get('buckling') or {}).get('prestate') or {}
        m['max_u_mm'], m['max_vm_mpa'] = pre.get('max_u_mm'), pre.get('max_vm_mpa')
    else:
        m['max_u_mm'] = summary.get('max_displacement_mm') if rd.dynamic.get('kind') != 'modes' else None
        m['max_vm_mpa'] = summary.get('max_von_mises_mpa') if rd.dynamic.get('kind') != 'modes' else None
    V = rd.volume_m3()
    m['volume_cm3'] = V * 1e6
    if rho:
        m['mass_kg'] = V * float(rho)
    if limit and m.get('max_vm_mpa'):
        m['safety_factor'] = limit / (m['max_vm_mpa'] * 1e6)
    el = [md for md in ((summary.get('modal') or {}).get('modes') or []) if not md.get('rigid')]
    if el:
        m['f1_hz'] = el[0]['f_hz']
    bf = (summary.get('buckling') or {}).get('load_factors')
    if bf:
        m['buckling_factor'] = bf[0]
    return {k: (float(v) if v is not None and math.isfinite(float(v)) else None) for k, v in m.items()}


def _first_material_props(graph_id: str, overrides: dict) -> dict | None:
    from app.design.models.graph import DesignNode
    n = DesignNode.query.filter_by(graph_id=graph_id, node_type='MATERIAL').order_by(
        DesignNode.created_at, DesignNode.id).first()
    if n is None:
        return None
    return {**(n.properties or {}), **(overrides.get(str(n.id)) or {})}


class FullEvaluator:
    kind = 'full'

    def __init__(self, space, explore_run, base_spec: dict, check_cancel=None):
        from app.design.services.traceability.hasher import canonical_inputs
        self.space, self.run = space, explore_run
        self.graph_id = str(explore_run.graph_id)
        self.base = {k: v for k, v in base_spec.items() if k not in ('explore', 'graph_id')}
        self.base_inputs = canonical_inputs(self.base)
        self.check_cancel = check_cancel
        self.n_solved = self.n_cached = 0

    def spec_for(self, values: dict) -> tuple[dict, dict]:
        from app.design.services.graph_to_solver_spec import graph_to_solver_spec
        ov = self.space.overrides(values)
        spec = graph_to_solver_spec(self.graph_id, ov)
        for k in ('tier', 'tolerance', 'max_iterations'):
            if k in self.base:
                spec[k] = self.base[k]
        return spec, ov

    def evaluate(self, values: dict) -> dict:
        from flask import current_app
        from app.extensions import db
        from app.design.models.simulation import SimulationRun
        from app.design.services.graph_to_solver_spec import GraphSpecError
        from app.design.services.explore.params import validate_overrides
        from app.design.services.inputs import compat
        from app.design.services.post.data import RunData, run_path
        from app.design.services.traceability.hasher import fingerprint, parameter_delta, provenance
        from app.design.services.fem.kernel import FEMKernel
        if self.check_cancel:
            self.check_cancel()
        try:
            spec, ov = self.spec_for(values)
        except GraphSpecError as e:
            return {'status': 'invalid', 'error': str(e)}
        errs = validate_overrides(self.graph_id, ov)
        reasons = compat.check(spec, 'run')
        if errs or reasons:
            return {'status': 'invalid', 'error': '; '.join(errs + [r['message'] for r in reasons])}
        spec['graph_id'] = self.graph_id
        fp = fingerprint(spec)
        mat_props = _first_material_props(self.graph_id, ov)
        limit = point_limit(self.graph_id, spec, mat_props)
        rho = (spec.get('material') or {}).get('rho')
        solver_dir = str(current_app.config.get('SOLVER_DATA_DIR', 'data/solver'))
        prev = (SimulationRun.query.filter(SimulationRun.hash == fp['hash'], SimulationRun.status == 'done',
                                           SimulationRun.purpose.in_(REUSE_PURPOSES))
                .order_by(SimulationRun.created_at.desc()).first())
        if prev is not None:
            try:
                rd = RunData(run_path(prev, solver_dir))
                self.n_cached += 1
                return {'status': 'ok', 'run_id': str(prev.id), 'cached': True,
                        'metrics': metrics_from_rd(rd, prev.summary or {}, rho, limit)}
            except Exception:
                pass
        graph = self.run.graph if hasattr(self.run, 'graph') and self.run.graph is not None else None
        pr = SimulationRun(id=_uuid.uuid4(), graph_id=self.run.graph_id,
                           graph_version=getattr(graph, 'version', None) or self.run.graph_version,
                           hash=fp['hash'], purpose='explore_point', inputs=fp['inputs'],
                           environment=fp['environment'], provenance=provenance(), status='running',
                           tier=int(spec.get('tier', 1)), physics=spec.get('physics', ['structural']),
                           solver_config={k: v for k, v in spec.items() if k not in ('nodes', 'elements', 'graph_id')},
                           parent_run_id=self.run.id, parameter_delta=parameter_delta(self.base_inputs, fp['inputs']))
        db.session.add(pr)
        db.session.commit()
        kernel = FEMKernel()
        t0 = time.perf_counter()
        try:
            result = kernel._solve(None, spec, None)
            kernel._save_results(str(pr.id), result, current_app)
            kernel._update_run(str(pr.id), 'done', result)
        except Exception as e:
            db.session.rollback()
            kernel._update_run(str(pr.id), 'failed', error=str(e))
            return {'status': 'failed', 'run_id': str(pr.id), 'error': str(e)[:500]}
        self.n_solved += 1
        rd = RunData(run_path(pr, solver_dir))
        summary = dict(result.get('summary') or {})
        summary.setdefault('wall_time_s', time.perf_counter() - t0)
        return {'status': 'ok', 'run_id': str(pr.id), 'cached': False, 'metrics': metrics_from_rd(rd, summary, rho, limit)}


# ── ROM ──────────────────────────────────────────────────────────────────────

def _approx_equal(a, b, rtol=1e-9) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_approx_equal(a[k], b[k], rtol) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_approx_equal(x, y, rtol) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) <= rtol * max(abs(float(a)), abs(float(b)), 1e-300)
    return a == b


ROM_SPEC_KEYS_IGNORED = ('rom', 'graph_id', 'tier', 'tolerance', 'max_iterations')


def rom_q(spec: dict, rom_params: list) -> dict:
    """The ROM's parameter values read from a point's spec (same rule as rom_routes.compare)."""
    keys = {p['key'] for p in rom_params}
    mat = spec.get('material') or {}
    q = {k: float(mat[k]) for k in ('E', 'nu', 'rho') if k in keys and mat.get(k) is not None}
    for i, ld in enumerate(spec.get('loads') or []):
        k = f'load_{i}'
        if k not in keys:
            continue
        if 'pressure' in ld:
            q[k] = abs(float(ld['pressure']))
        else:
            vec = ld.get('force', ld.get('force_per_node', ld.get('gravity')))
            if vec is not None:
                q[k] = float(np.linalg.norm(vec))
    for i, h in enumerate(((spec.get('morph') or {}).get('handles')) or []):
        if f'geo_{i}' in keys:
            q[f'geo_{i}'] = float(h.get('amount') or 0.0)
    return q


def _apply_q(base: dict, q: dict, rom_params: list) -> dict:
    """The ROM's base spec moved to q (what the ROM can represent)."""
    import copy
    s = copy.deepcopy({k: v for k, v in base.items() if k not in ROM_SPEC_KEYS_IGNORED})
    nominal = {p['key']: p['nominal'] for p in rom_params}
    for k in ('E', 'nu', 'rho'):
        if k in q:
            s['material'][k] = q[k]
    for i, ld in enumerate(s.get('loads') or []):
        k = f'load_{i}'
        if k in q and nominal.get(k):
            f = q[k] / nominal[k]
            for kk in ('force', 'force_per_node', 'gravity'):
                if kk in ld:
                    ld[kk] = [f * float(c) for c in ld[kk]]
            if 'pressure' in ld:
                ld['pressure'] = f * float(ld['pressure'])
    for i, h in enumerate(((s.get('morph') or {}).get('handles')) or []):
        if f'geo_{i}' in q:
            h['amount'] = q[f'geo_{i}']
    return s


class ROMEvaluator:
    kind = 'rom'

    def __init__(self, space, rom_run, base_spec: dict):
        from app.design.services.rom.online_solver import online_solver
        from app.design.services.rom.runner import rom_path
        from app.design.services.fem.kernel import FEMKernel
        from app.design.services.post.data import tet_volumes
        if rom_run is None or rom_run.status != 'done' or 'rom' not in (rom_run.solver_config or {}):
            raise EvaluatorError('El ROM indicado no existe o no ha terminado.')
        self.space, self.rom_run = space, rom_run
        self.graph_id = space.graph_id
        self.rom_id = str(rom_run.id)
        self.rom = online_solver().load_rom(self.rom_id, rom_path(self.rom_id))
        self.params = self.rom['params']
        self.base = rom_run.solver_config
        self.space_rom = self.rom['space']
        self.base_spec = base_spec
        # setup check: each parameter at both ends must be representable by the ROM
        nominal = space.values(space.nominal_unit())
        for i, p in enumerate(space.params):
            for u in (0.0, 1.0):
                vals = dict(nominal)
                vals[p['id']] = space.value(i, u)
                spec = self._spec(vals)
                q = rom_q(spec, self.params)
                moved = {k: v for k, v in spec.items() if k not in ROM_SPEC_KEYS_IGNORED}
                if not _approx_equal(moved, _apply_q(self.base, q, self.params), 1e-9):
                    raise EvaluatorError(f"El ROM no representa «{p['label']}» ({p['node_label']}): solo varía E, ν, ρ, "
                                         'las magnitudes de las cargas y los morphs con los que se construyó. Usa '
                                         'simulaciones completas o un sustituto.')
                for k, v in q.items():
                    if k in self.space_rom:
                        lo, hi = self.space_rom[k]
                        tol = 1e-9 * max(abs(hi - lo), 1e-300)
                        if not lo - tol <= v <= hi + tol:
                            raise EvaluatorError(f"«{p['label']}» = {vals[p['id']]:g} queda fuera del rango con el que "
                                                 f"se entrenó el ROM ({k} ∈ [{lo:g}, {hi:g}]).")
        mesh, _ = FEMKernel()._build_mesh({**self.base, 'morph': None})
        self.mesh = mesh
        self.V0 = float(np.sum(tet_volumes(mesh.nodes, mesh.elements)))
        self.U = None
        handles = (self.base.get('morph') or {}).get('handles') or []
        if handles and any(p.get('geometric') for p in space.params):
            from app.design.services.fem.morph import unit_fields
            self.U, _ = unit_fields(mesh, self.base['morph'])
        self.n_evals = 0

    def _spec(self, values: dict) -> dict:
        from app.design.services.graph_to_solver_spec import graph_to_solver_spec
        return graph_to_solver_spec(self.graph_id, self.space.overrides(values))

    def evaluate(self, values: dict) -> dict:
        from app.design.services.rom.online_solver import online_solver
        from app.design.services.post.data import tet_volumes
        spec = self._spec(values)
        q = rom_q(spec, self.params)
        t0 = time.perf_counter()
        ev = online_solver().evaluate(self.rom_id, q)
        V = self.V0
        if self.U is not None:
            a = np.array([q.get(f'geo_{i}', 0.0) for i in range(len(self.U))])
            V = float(np.sum(tet_volumes(self.mesh.nodes + np.einsum('h,hnk->nk', a, self.U), self.mesh.elements)))
        rho = (spec.get('material') or {}).get('rho')
        limit = point_limit(self.graph_id, spec, _first_material_props(self.graph_id, self.space.overrides(values)))
        m = {'max_u_mm': float(ev['max_displacement_mm']), 'max_vm_mpa': float(ev['max_von_mises_mpa']),
             'volume_cm3': V * 1e6, 'mass_kg': V * float(rho) if rho else None,
             'wall_time_s': time.perf_counter() - t0}
        if limit and m['max_vm_mpa']:
            m['safety_factor'] = limit / (m['max_vm_mpa'] * 1e6)
        self.n_evals += 1
        return {'status': 'ok', 'metrics': m, 'within_range': bool(ev.get('within_range', True))}


# ── learned surrogate (FASE 11.8) ────────────────────────────────────────────

class KrigingEvaluator:
    kind = 'kriging'

    def __init__(self, space, model_run):
        from app.design.services.learn.service import LearnError, load
        try:
            self.model = load(model_run)
        except LearnError as e:
            raise EvaluatorError(str(e)) from e
        if sorted(self.model.ids) != sorted(space.ids):
            raise EvaluatorError('El sustituto aprendido tiene otros parámetros: elige exactamente los mismos.')
        if not self.model.metrics:
            raise EvaluatorError('El sustituto aprendido no tiene métricas (solo campos).')
        self.space = space
        self.model_id = str(model_run.id)
        self.loo = {m: info['loo'] for m, info in self.model.summary['metrics'].items()}
        self.n_evals = 0

    def evaluate(self, values: dict) -> dict:
        r = self.model.predict([values])[0]
        self.n_evals += 1
        return {'status': 'ok', 'metrics': {m: v['mean'] for m, v in r['metrics'].items()},
                'std': {m: v['std'] for m, v in r['metrics'].items()}, 'within_range': r['in_domain']}


# ── surrogate ────────────────────────────────────────────────────────────────

class SurrogateEvaluator:
    kind = 'surrogate'

    def __init__(self, space, doe_run):
        from app.design.services.explore.surrogate import coords, fit_all
        s = (doe_run.summary or {}) if doe_run is not None else {}
        cfg = ((doe_run.solver_config or {}).get('explore') or {}) if doe_run is not None else {}
        if doe_run is None or doe_run.status != 'done' or cfg.get('kind') != 'doe':
            raise EvaluatorError('El sustituto necesita un DOE terminado del estudio.')
        doe_ids = [p['id'] for p in s.get('parameters') or []]
        if sorted(doe_ids) != sorted(space.ids):
            raise EvaluatorError('El DOE elegido tiene otros parámetros: el sustituto necesita exactamente los mismos.')
        self.space = space
        self.doe_ranges = {p['id']: p['range'] for p in s['parameters']}
        pts = [p for p in s.get('points') or [] if p.get('status') == 'ok']
        lo = np.array([self.doe_ranges[i][0] for i in space.ids])
        hi = np.array([self.doe_ranges[i][1] for i in space.ids])
        X = np.array([[p['values'][i] for i in space.ids] for p in pts], float)
        self.lo, self.hi = lo, hi
        U = coords(X, lo, hi)
        Y = {k: np.array([np.nan if p['metrics'].get(k) is None else p['metrics'][k] for p in pts], float)
             for k in METRICS}
        self.models = fit_all(U, Y)
        if not self.models:
            raise EvaluatorError('El DOE no tiene puntos suficientes para ajustar un sustituto.')
        self.loo = {k: m.loo for k, m in self.models.items()}
        self.doe_id = str(doe_run.id)
        self.n_evals = 0

    def evaluate(self, values: dict) -> dict:
        from app.design.services.explore.surrogate import coords
        x = np.array([values[i] for i in self.space.ids], float)
        u = (x - self.lo) / (self.hi - self.lo)
        z = coords(x, self.lo, self.hi)
        out = {k: float(m(z)[0]) for k, m in self.models.items()}
        self.n_evals += 1
        return {'status': 'ok', 'metrics': out, 'within_range': bool(np.all(u >= -1e-9) and np.all(u <= 1 + 1e-9))}
