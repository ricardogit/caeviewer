"""Jobs of the outfall scenario ROM ('env.scenarios') and its Monte Carlo ('env.mc') — FASE 10.7.

Both are SimulationRuns with an HDF5 like a shallow-water run (nodes, triangles, nodal fields, summary with the
``shallow_water`` frame), so the Results viewer and the GIS export work on them unchanged:
- env_rom: nominal scenario (c series, max, hours above the threshold, time of the maximum); ROM file
  ``SOLVER_DATA_DIR/env_rom/<run_id>/rom.npz``;
- env_mc: probability of exceeding the threshold, mean / p95 of the maximum, mean hours above.
"""
from __future__ import annotations

import copy
import logging
import math
import time
from pathlib import Path

import numpy as np

from app.design.services.env import scenarios as sc

logger = logging.getLogger(__name__)


def env_dir(run_id) -> Path:
    from flask import current_app
    return Path(str(current_app.config.get('SOLVER_DATA_DIR', 'data/solver'))) / 'env_rom' / str(run_id)


def rom_file(run_id) -> str:
    return str(env_dir(run_id) / 'rom.npz')


def node_areas(nodes: np.ndarray, tris: np.ndarray) -> np.ndarray:
    P = nodes[tris]
    a = 0.5 * np.abs((P[:, 1, 0] - P[:, 0, 0]) * (P[:, 2, 1] - P[:, 0, 1])
                     - (P[:, 2, 0] - P[:, 0, 0]) * (P[:, 1, 1] - P[:, 0, 1]))
    out = np.zeros(len(nodes))
    np.add.at(out, tris.ravel(), np.repeat(a / 3.0, 3))
    return out


def validation_spec(spec: dict, lay: dict, lam: float, D: float) -> dict:
    """Full run of the study's own species at (λ, D) and the first wind scenario (nominal outfalls)."""
    s = copy.deepcopy({k: v for k, v in spec.items() if k not in ('env_rom', 'env_mc', 'graph_id')})
    t = s['material']['tracers'][lay['species_index']]
    t['decay'], t['D'] = float(lam), float(D)
    w = lay['winds'][0]
    if not w.get('study'):
        s['loads'] = [ld for ld in s.get('loads') or [] if 'wind' not in ld]
        if w['speed'] > 0:
            s['loads'].append({'label': w['label'], 'wind': {'speed': w['speed'], 'direction': w['direction']}})
    return s


def _sw_summary(base: dict, lay: dict, fields: list, times=None) -> dict:
    sw = {'frame': base['frame'], 'mesh_key': base.get('mesh_key'), 'area_m2': base.get('area_m2'),
          'tracers': [{'name': lay['species']['name'], 'unit': lay['species']['unit'],
                       'threshold': lay['species']['threshold']}],
          'probes': [{'label': p['label'], 'lon': p['lon'], 'lat': p['lat']} for p in base.get('probes') or []],
          'outfalls': [{'label': o['label'], 'lon': o['positions'][0][0], 'lat': o['positions'][0][1],
                        'Q_m3_s': o['Q']} for o in lay['outfalls']]}
    if times is not None:
        sw['times'] = list(times)
    return sw


def run_env_rom(ctx, run_id: str, spec: dict) -> dict:
    from flask import current_app
    from app.design.services.fem import sw_run
    from app.design.services.fem.kernel import FEMKernel, _json_safe
    from app.design.services.fem.solver import check_tier_limits
    from app.design.services.traceability.hasher import array_hash, mesh_hash

    kernel = FEMKernel()
    t0 = time.perf_counter()
    room = str(run_id)
    kernel._update_run(run_id, 'running')
    kernel._record_fingerprint(run_id, spec)
    try:
        cfg = spec.get('env_rom') or {}
        lay = sc.layout(spec, cfg)
        W, T = len(lay['winds']), lay['n_tracers']
        validate = cfg.get('validate', True)
        n_runs = W + int(bool(validate))
        tier = int(spec.get('tier', 1))
        G = None
        base = None
        times = None
        for w in range(W):
            ctx.check_cancel()

            def emit(pct, msg, w=w):
                ctx.progress((100.0 * w + pct) / n_runs, f'escenario {w + 1}/{W} ({lay["winds"][w]["label"]}): {msg}')
            res = sw_run.run(sc.run_spec(spec, lay, w), emit, tier, check_tier_limits)
            ts = res['time_series']
            if G is None:
                S, N = len(ts['times']), len(res['nodes'])
                if W * T * S * N * 4 > sc.MAX_BYTES:
                    raise sc.ScenarioError(f'ROM de {W * T * S * N * 4 / 1e6:.0f} MB (máx. {sc.MAX_BYTES / 1e6:.0f}): '
                                           'reduzca n_output, los nodos de T90 / D o las posiciones.')
                G = np.zeros((W, T, S, N), np.float32)
                times = ts['times']
                base = res
            for i in range(T):
                G[w, i] = ts['fields'][sc.field_key(lay, i)]
        nodes = np.asarray(base['nodes'], float)[:, :2]
        tris = np.asarray(base['surface_triangles'], np.int64)
        bsw = base['summary']['shallow_water']
        rom = sc.ScenarioROM(G, times, lay, nodes, tris, bsw['frame'])
        validation = None
        if validate:
            lam = rom.lam
            lam_v = math.sqrt(lam[len(lam) // 2 - 1] * lam[len(lam) // 2]) if len(lam) > 1 else float(lam[0])
            D_v = float(0.5 * (rom.D[0] + rom.D[1])) if len(rom.D) > 1 else float(rom.D[0])

            def emit_v(pct, msg):
                ctx.progress((100.0 * W + pct) / n_runs, f'validación (run completo): {msg}')
            ref = sw_run.run(validation_spec(spec, lay, lam_v, D_v), emit_v, tier, check_tier_limits)
            k = lay['species_index']
            key = {'mean': f'c{k}', 'surface': f'c{k}_s', 'bottom': f'c{k}_b'}[lay['level']]
            c_ref = np.asarray(ref['time_series']['fields'][key], float)
            c_rom = rom.series({'decay': lam_v, 'D': D_v, 'wind': 0})
            m_ref, m_rom = c_ref.max(0), c_rom.max(0)
            peak = float(m_ref.max()) or 1.0
            validation = {'decay_1_s': lam_v, 't90_h': sc.LN10 / lam_v / 3600 if lam_v > 0 else None, 'D_m2_s': D_v,
                          'wind': lay['winds'][0]['label'],
                          'max_error_rel': float(np.abs(m_rom - m_ref).max() / peak),
                          'peak_ref': peak, 'peak_rom': float(m_rom.max()),
                          'peak_error_rel': float(abs(m_rom.max() - peak) / peak),
                          'series_l2_rel': float(np.linalg.norm(c_rom - c_ref) / (np.linalg.norm(c_ref) or 1.0))}
            thr = lay['species']['threshold']
            if thr is not None:
                a = node_areas(nodes, tris)
                A_ref, A_rom = float(a[m_ref > thr].sum()), float(a[m_rom > thr].sum())
                validation.update({'area_above_ref_m2': A_ref, 'area_above_rom_m2': A_rom})
        d = env_dir(run_id)
        d.mkdir(parents=True, exist_ok=True)
        rom.save(str(d / 'rom.npz'))
        ev = rom.evaluate({})
        sp = lay['species']
        fields = [{'key': 'c0', 'label': f'{sp["name"]} (escenario nominal)', 'unit': sp['unit'], 'series': True},
                  {'key': 'cmax0', 'label': f'{sp["name"]} máx.', 'unit': sp['unit']},
                  {'key': 'tmax', 'label': 'Instante del máximo', 'unit': 'h'}]
        extra = {'cmax0': ev['cmax'], 'tmax': ev['tmax_h']}
        if 'tabove_h' in ev:
            fields.append({'key': 'tabove0', 'label': 'Horas sobre el umbral', 'unit': 'h'})
            extra['tabove0'] = ev['tabove_h']
        fields.append({'key': 'depth', 'label': 'Profundidad (batimetría)', 'unit': 'm'})
        extra['depth'] = np.asarray(base['extra_fields']['depth'], float)
        sw = _sw_summary(bsw, lay, fields, times)
        # keys c0 / cmax0 / tabove0 = species 0 of the summary: threshold iso-line and log scale in the viewer
        lay_out = {k: v for k, v in lay.items() if k not in ('species_index',)}
        summary = {'physics': ['shallow_water'], 'n_nodes': int(len(nodes)), 'n_elements': int(len(tris)),
                   'n_dof': int(W * T * len(tris)), 'element_type': 'TRI3', 'tier': tier, 'converged': True,
                   'n_iterations': n_runs, 'final_residual': validation['max_error_rel'] if validation else 0.0,
                   'solver_method': 'superposición de respuestas unitarias (trazadores pasivos), interpolación λ, D',
                   'material_model': 'env_rom', 'shallow_water': sw, 'extra_fields': fields,
                   'env_rom': {**lay_out, 'validation': validation, 'n_runs': n_runs, 'n_steps_output': len(times),
                               'file_mb': round((d / 'rom.npz').stat().st_size / 1e6, 2),
                               'build_s': round(time.perf_counter() - t0, 1)},
                   'mesh_hash': mesh_hash(nodes, tris), 'result_hash': array_hash(G),
                   'wall_time_s': round(time.perf_counter() - t0, 2)}
        result = {'nodes': np.column_stack([nodes, np.zeros(len(nodes))]).tolist(), 'elements': tris.tolist(),
                  'surface_triangles': tris.tolist(), 'extra_fields': extra,
                  'time_series': {'times': list(times), 'fields': {'c0': ev['series']}}, 'summary': summary,
                  'solve_info': {'method': summary['solver_method'], 'converged': True}}
        kernel._save_results(run_id, result, current_app._get_current_object())
        kernel._update_run(run_id, 'done', result)
        ctx.emit_socket('env_rom_done', {'run_id': room, **_json_safe({'validation': validation})}, room)
        ctx.progress(100, 'ROM de escenarios listo', force=True)
        return {'run_id': room, 'n_runs': n_runs, 'validation': _json_safe(validation)}
    except Exception as e:
        _fail(kernel, run_id, e)
        raise


def _fail(kernel, run_id, e):
    from app.extensions import db
    from app.jobs.handlers import JobCancelled
    db.session.rollback()
    status = 'cancelled' if isinstance(e, JobCancelled) else 'failed'
    kernel._update_run(run_id, status, error=None if status == 'cancelled' else str(e))


def point_weights(rom: sc.ScenarioROM, points: list) -> list:
    """Barycentric weights of lon/lat points in the ROM mesh (outside → nearest node, flagged)."""
    from app.geodata.crs import LocalFrame
    from app.geodata.export import TriLocator
    fr = LocalFrame(rom.frame['epsg'], rom.frame['origin'])
    out = []
    loc = TriLocator(rom.nodes, rom.tris)
    for i, p in enumerate(points):
        x, y = fr.from_lonlat([float(p['lon'])], [float(p['lat'])])
        idx, w, inside = loc.weights(np.array([[x[0], y[0]]]))
        if not inside[0]:
            j = int(np.argmin(np.hypot(rom.nodes[:, 0] - x[0], rom.nodes[:, 1] - y[0])))
            idx, w = np.array([[j, j, j]]), np.array([[1.0, 0.0, 0.0]])
        out.append({'label': p.get('label') or f'P{i + 1}', 'lon': float(p['lon']), 'lat': float(p['lat']),
                    'idx': idx[0], 'w': w[0], 'inside': bool(inside[0])})
    return out


def run_env_mc(ctx, run_id: str, spec: dict) -> dict:
    from flask import current_app
    from app.design.services.fem.kernel import FEMKernel, _json_safe
    from app.design.services.traceability.hasher import array_hash, mesh_hash

    kernel = FEMKernel()
    t0 = time.perf_counter()
    kernel._update_run(run_id, 'running')
    kernel._record_fingerprint(run_id, spec)
    try:
        cfg = spec.get('env_mc') or {}
        rom = sc.ScenarioROM.load(rom_file(cfg['rom_id']))
        pts = cfg.get('points') or spec.get('probes') or []
        pw = point_weights(rom, pts)
        res = sc.monte_carlo(rom, cfg, pw, progress=lambda p, m: ctx.progress(p * 0.97, m),
                             check_cancel=ctx.check_cancel)
        lay = rom.lay
        a = node_areas(rom.nodes, rom.tris)
        prob = res['prob']
        sp = lay['species']
        fields = [{'key': 'prob', 'label': f'P({sp["name"]} > {res["threshold"]:g})', 'unit': ''},
                  {'key': 'cmax_mean', 'label': f'{sp["name"]} máx. (media)', 'unit': sp['unit']},
                  {'key': 'cmax_p95', 'label': f'{sp["name"]} máx. (percentil 95)', 'unit': sp['unit']},
                  {'key': 'tabove_mean', 'label': 'Horas sobre el umbral (media)', 'unit': 'h'}]
        extra = {'prob': prob, 'cmax_mean': res['cmax_mean'], 'cmax_p95': res['cmax_p95'],
                 'tabove_mean': res['tabove_mean_h']}
        sw = {'frame': rom.frame, 'tracers': [{'name': sp['name'], 'unit': sp['unit'], 'threshold': res['threshold']}],
              'probes': [{'label': p['label'], 'lon': p['lon'], 'lat': p['lat']} for p in pw],
              'outfalls': [{'label': o['label'], 'lon': o['positions'][0][0], 'lat': o['positions'][0][1]}
                           for o in lay['outfalls']]}
        env = {k: v for k, v in res.items() if k not in ('prob', 'cmax_mean', 'cmax_p95', 'tabove_mean_h')}
        env.update({'rom_id': cfg['rom_id'], 'species': sp['name'], 'unit': sp['unit'],
                    'area_m2': float(a.sum()),
                    'area_prob_m2': {f'{q:g}': float(a[prob > q].sum()) for q in (0.01, 0.05, 0.1, 0.5, 0.9)},
                    'max_prob': float(prob.max()), 'winds': lay['winds']})
        nodes, tris = rom.nodes, rom.tris
        summary = {'physics': ['shallow_water'], 'n_nodes': int(len(nodes)), 'n_elements': int(len(tris)),
                   'element_type': 'TRI3', 'converged': True, 'n_iterations': res['n_samples'],
                   'final_residual': 0.0, 'solver_method': 'Monte Carlo sobre el ROM de escenarios',
                   'material_model': 'env_mc', 'shallow_water': sw, 'extra_fields': fields, 'env_uncertainty': env,
                   'mesh_hash': mesh_hash(nodes, tris), 'result_hash': array_hash(np.asarray(prob)),
                   'wall_time_s': round(time.perf_counter() - t0, 2)}
        result = {'nodes': np.column_stack([nodes, np.zeros(len(nodes))]).tolist(), 'elements': tris.tolist(),
                  'surface_triangles': tris.tolist(), 'extra_fields': extra, 'summary': summary,
                  'solve_info': {'method': summary['solver_method'], 'converged': True}}
        kernel._save_results(run_id, result, current_app._get_current_object())
        kernel._update_run(run_id, 'done', result)
        ctx.emit_socket('env_mc_done', {'run_id': str(run_id), 'points': _json_safe(env['points'])}, str(run_id))
        ctx.progress(100, f'Monte Carlo: {res["n_samples"]} muestras', force=True)
        return {'run_id': str(run_id), 'n_samples': res['n_samples'], 'max_prob': env['max_prob']}
    except Exception as e:
        _fail(kernel, run_id, e)
        raise


def golden_log(f, lo: float, hi: float, n_max: int) -> list:
    """Golden-section search of f(x) on log x in [lo, hi] with n_max evaluations → [(x, f(x))…]."""
    g = (math.sqrt(5) - 1) / 2
    a, b = math.log(lo), math.log(hi)
    evals = []

    def ev(z):
        v = f(math.exp(z))
        evals.append((math.exp(z), v))
        return v
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = ev(c), ev(d)
    while len(evals) < n_max:
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = ev(c)
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = ev(d)
    return evals


def run_env_calibrate(ctx, run_id: str, spec: dict) -> dict:
    """Manning n from field levels / currents: golden-section on log n with reruns of the study (FASE 8)."""
    from app.extensions import db
    from app.design.models.validation import ExperimentalRecord
    from app.design.services.env import field_data as fd
    from app.design.services.fem import sw_run
    from app.design.services.fem.kernel import FEMKernel, _json_safe
    from app.design.services.fem.solver import check_tier_limits

    kernel = FEMKernel()
    t0 = time.perf_counter()
    kernel._update_run(run_id, 'running')
    kernel._record_fingerprint(run_id, spec)
    try:
        cfg = spec['env_cal']
        rec = db.session.get(ExperimentalRecord, cfg['experiment_id'])
        obs = (rec.raw_data or {}).get('observations') or []
        lo, hi = cfg['range']
        tier = int(spec.get('tier', 1))
        n_max = max(4, int(cfg.get('max_runs') or 9))
        rows = []

        def misfit(n):
            s = copy.deepcopy({k: v for k, v in spec.items() if k not in ('env_cal', 'graph_id')})
            s['material']['manning'] = n
            k = len(rows)
            ctx.check_cancel()
            res = sw_run.run(s, lambda p, m: ctx.progress((100.0 * k + p) / n_max, f'n = {n:.4f}: {m}'), tier,
                             check_tier_limits)
            val, mets = fd.obs_misfit(fd.ResultFields(res), obs)
            rows.append({'manning': n, 'misfit': val, 'metrics': mets})
            return val
        golden_log(misfit, lo, hi, n_max)
        best = min(rows, key=lambda e: e['misfit'])
        edge = min(abs(math.log(best['manning'] / lo)), abs(math.log(best['manning'] / hi))) < 0.05
        res = {'manning_study': float((spec.get('material') or {}).get('manning', 0.025)),
               'manning': best['manning'], 'misfit': best['misfit'], 'range': [lo, hi], 'at_range_edge': edge,
               'evaluations': sorted(rows, key=lambda e: e['manning'])}
        if cfg.get('apply'):
            from sqlalchemy.orm.attributes import flag_modified
            from app.design.models.graph import DesignNode
            node = next((n for n in DesignNode.query.filter_by(graph_id=spec['graph_id'], node_type='MATERIAL').all()
                         if (n.properties or {}).get('model_type') == 'shallow_water'), None)
            if node is not None:
                p = dict(node.properties or {})
                p['manning_n'] = round(best['manning'], 5)
                node.properties = p
                flag_modified(node, 'properties')
                db.session.commit()
                res['applied_to_node'] = str(node.id)
        summary = {'physics': ['shallow_water'], 'converged': True, 'n_iterations': len(rows),
                   'final_residual': best['misfit'], 'material_model': 'env_cal',
                   'solver_method': 'sección áurea en log n con reruns', 'env_calibration': _json_safe(res),
                   'wall_time_s': round(time.perf_counter() - t0, 2)}
        kernel._update_run(run_id, 'done', {'summary': summary, 'solve_info': {}})
        ctx.progress(100, f'Manning calibrado: n = {best["manning"]:.4f}', force=True)
        return _json_safe({'run_id': str(run_id), 'manning': best['manning'], 'misfit': best['misfit']})
    except Exception as e:
        _fail(kernel, run_id, e)
        raise
