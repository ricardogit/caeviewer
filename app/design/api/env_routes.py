"""Environmental module integration API (FASE 10.7): outfall scenario ROM, its explorer and the exceedance
probability Monte Carlo, at ``/api/design/env``.

- ``GET  /<graph_id>/setup``      species, outfalls, probes, wind of the study + defaults;
- ``POST /<graph_id>/rom``        build the scenario ROM (job ``env.scenarios``) → SimulationRun purpose env_rom;
- ``GET  /<graph_id>/list``       env_rom / env_mc runs of the study;
- ``POST /rom/<id>/evaluate``     one scenario → binary surface pack (same layout as /solver/<run>/surface);
- ``POST /rom/<id>/mc``           Monte Carlo (job ``env.mc``) → SimulationRun purpose env_mc (probability map).
"""
from __future__ import annotations

import logging
import uuid as _uuid
from collections import OrderedDict

import numpy as np
from flask import Blueprint, Response, jsonify, request

from app.extensions import db

logger = logging.getLogger(__name__)
bp = Blueprint('design_env', __name__)
_CACHE: OrderedDict = OrderedDict()


def _run(run_id, purpose=None):
    from app.design.models.simulation import SimulationRun
    try:
        r = db.session.get(SimulationRun, _uuid.UUID(str(run_id)))
    except ValueError:
        return None
    return r if r is not None and (purpose is None or r.purpose == purpose) else None


def _rom(run):
    import os
    from app.design.services.env import scenarios as sc
    from app.design.services.env.runner import rom_file
    key = str(run.id)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    path = rom_file(key)
    if not os.path.exists(path):
        return None
    rom = sc.ScenarioROM.load(path)
    _CACHE[key] = rom
    while len(_CACHE) > 4:
        _CACHE.popitem(last=False)
    return rom


def _study_spec(graph_id):
    from app.design.api.solver_routes import prepare_spec
    spec, err = prepare_spec(graph_id, {}, full_kernel=True, workflow='env_scenarios')
    if err:
        return None, err
    if (spec.get('material') or {}).get('type') != 'shallow_water':
        return None, (jsonify({'error': 'Los escenarios de vertido necesitan un estudio de aguas someras.',
                               'kind': 'physics_unsupported'}), 422)
    return spec, None


@bp.route('/<string:graph_id>/setup', methods=['GET'])
def setup(graph_id):
    from app.design.services.env import scenarios as sc
    spec, err = _study_spec(graph_id)
    if err:
        return err
    mat = spec['material']
    species = []
    for k, t in enumerate(mat.get('tracers') or []):
        lam = float(t.get('decay') or 0.0)
        species.append({'index': k, 'name': t.get('name'), 'unit': t.get('unit'), 'threshold': t.get('threshold'),
                        'decay_1_s': lam, 't90_h': sc.LN10 / lam / 3600.0 if lam > 0 else None,
                        'D': t.get('D')})
    outfalls = []
    for i, ld in enumerate(spec.get('loads') or []):
        if 'outfall' in ld:
            o = ld['outfall']
            outfalls.append({'label': ld.get('label') or f'Vertido {i + 1}', 'lon': o['lon'], 'lat': o['lat'],
                             'Q': o.get('Q'), 'c': o.get('c'), 't_off_s': o.get('t_off_s')})
    wind = next((ld['wind'] for ld in spec.get('loads') or [] if 'wind' in ld), None)
    target = next((s for s in species if s['threshold'] is not None), species[0] if species else None)
    defaults = {'species': target['name'] if target else None, 'n_t90': 3, 'n_D': 1, 'validate': True,
                't90_h': [round(target['t90_h'] / 2, 3), round(target['t90_h'] * 2, 3)]
                if target and target['t90_h'] else None}
    return jsonify({'species': species, 'outfalls': outfalls, 'probes': spec.get('probes') or [],
                    'wind': wind, 'three_d': int(mat.get('layers') or 1) > 1,
                    'n_output': (spec.get('time') or {}).get('n_output'),
                    't_end_s': (spec.get('time') or {}).get('t_end'),
                    'defaults': defaults}), 200


@bp.route('/<string:graph_id>/rom', methods=['POST'])
def build(graph_id):
    from app.design.api.solver_routes import _create_and_enqueue
    from app.design.models.graph import DesignGraph
    from app.design.services.env import scenarios as sc
    graph = db.session.get(DesignGraph, graph_id)
    if not graph:
        return jsonify({'error': 'Graph not found'}), 404
    body = request.get_json(silent=True) or {}
    spec, err = _study_spec(graph_id)
    if err:
        return err
    keys = ('species', 'level', 'candidates', 't90_h', 'n_t90', 'D', 'n_D', 'winds', 'validate')
    settings = {k: body[k] for k in keys if body.get(k) is not None}
    try:
        lay = sc.layout(spec, settings)
    except (sc.ScenarioError, TypeError, ValueError, KeyError) as e:
        return jsonify({'error': str(e), 'kind': 'settings'}), 422
    spec['env_rom'] = settings
    spec['graph_id'] = graph_id
    run, job = _create_and_enqueue(graph, spec, purpose='env_rom')
    return jsonify({'rom_id': str(run.id), 'run_id': str(run.id), 'job_id': str(job.id), 'hash': run.hash,
                    'n_tracers': lay['n_tracers'], 'n_runs': len(lay['winds']) + int(settings.get('validate', True)),
                    'status': 'queued'}), 202


def _row(r):
    s = r.summary or {}
    env = s.get('env_rom') or s.get('env_uncertainty') or {}
    sp = env.get('species')
    return {'run_id': str(r.id), 'purpose': r.purpose, 'status': r.status, 'hash': r.hash,
            'created_at': r.created_at.isoformat() if r.created_at else None,
            'error': (r.mesh_stats or {}).get('error'),
            'species': sp.get('name') if isinstance(sp, dict) else sp,
            'validation': env.get('validation'), 'n_samples': env.get('n_samples'), 'max_prob': env.get('max_prob'),
            'rom_id': env.get('rom_id'), 'winds': [w.get('label') for w in env.get('winds') or []],
            'outfalls': [{'label': o['label'], 'positions': o.get('positions')} for o in env.get('outfalls') or []]}


@bp.route('/<string:graph_id>/list', methods=['GET'])
def list_runs(graph_id):
    from app.design.models.simulation import SimulationRun
    runs = (SimulationRun.query.filter(SimulationRun.graph_id == graph_id,
                                       SimulationRun.purpose.in_(('env_rom', 'env_mc')))
            .order_by(SimulationRun.created_at.desc()).limit(50).all())
    return jsonify({'runs': [_row(r) for r in runs]}), 200


@bp.route('/run/<string:run_id>', methods=['GET'])
def run_info(run_id):
    r = _run(run_id)
    if r is None or r.purpose not in ('env_rom', 'env_mc'):
        return jsonify({'error': 'Run not found'}), 404
    s = r.summary or {}
    return jsonify({**_row(r), 'summary': s.get('env_rom') or s.get('env_uncertainty')}), 200


@bp.route('/rom/<string:rom_id>/evaluate', methods=['POST'])
def evaluate(rom_id):
    """Body = scenario {outfalls: [{candidate, Q, c} | {mass_rate}], t90_h, D, wind}. Returns the surface pack with
    the scenario's maximum, hours above the threshold and time of the maximum (header ``scenario`` echoes it)."""
    from app.design.services.binpack import pack_arrays
    from app.design.services.env import scenarios as sc
    run = _run(rom_id, 'env_rom')
    if run is None:
        return jsonify({'error': 'ROM not found'}), 404
    if run.status != 'done':
        return jsonify({'error': f'El ROM no ha terminado ({run.status}).'}), 409
    rom = _rom(run)
    if rom is None:
        return jsonify({'error': 'Archivo del ROM no encontrado.'}), 404
    sc_in = request.get_json(silent=True) or {}
    try:
        ev = rom.evaluate(sc_in)
    except (sc.ScenarioError, TypeError, ValueError) as e:
        return jsonify({'error': str(e)}), 422
    lay = rom.lay
    sp = lay['species']
    used, inv = np.unique(rom.tris.ravel(), return_inverse=True)
    t = inv.reshape(-1, 3).astype(np.uint32)
    xyz = (np.column_stack([rom.nodes, np.zeros(len(rom.nodes))])[used] * 1000.0).astype(np.float32)
    zeros3 = np.zeros((len(used), 3), np.float32)
    meta = [{'key': 'cmax0', 'label': f'{sp["name"]} máx. (escenario)', 'unit': sp['unit']},
            {'key': 'tmax', 'label': 'Instante del máximo', 'unit': 'h'},
            {'key': 'cfinal0', 'label': f'{sp["name"]} al final', 'unit': sp['unit']}]
    vals = {'cmax0': ev['cmax'], 'tmax': ev['tmax_h'], 'cfinal0': ev['c_final']}
    if 'tabove_h' in ev:
        meta.insert(1, {'key': 'tabove0', 'label': 'Horas sobre el umbral', 'unit': 'h'})
        vals['tabove0'] = ev['tabove_h']
    summary = dict(run.summary or {})
    summary['extra_fields'] = meta
    arrays = [('xyz', xyz), ('tris', t), ('u', zeros3), ('vm', np.zeros(len(used), np.float32))]
    header = {'run_id': str(run.id), 'graph_id': str(run.graph_id), 'purpose': 'env_scenario',
              'created_at': run.created_at.isoformat() if run.created_at else None, 'fields': [],
              'physics': ['shallow_water'], 'n_surface_nodes': int(len(used)), 'n_triangles': int(len(t)),
              'bbox_mm': [xyz.min(0).tolist(), xyz.max(0).tolist()], 'summary': summary, 'material': {},
              'scenario': sc_in, 'units': {}, 'extra_fields': []}
    for m in meta:
        v = np.asarray(vals[m['key']], float)
        header['extra_fields'].append({**m, 'min': float(v.min()), 'max': float(v.max())})
        arrays.append((f"x_{m['key']}", v[used].astype(np.float32)))
    thr = sp['threshold']
    if thr is not None:
        from app.design.services.env.runner import node_areas
        a = node_areas(rom.nodes, rom.tris)
        header['scenario_area_above_m2'] = float(a[ev['cmax'] > thr].sum())
    header['scenario_peak'] = float(ev['cmax'].max())
    return Response(pack_arrays(header, arrays), mimetype='application/octet-stream')


@bp.route('/rom/<string:rom_id>/mc', methods=['POST'])
def monte_carlo(rom_id):
    from app.design.api.solver_routes import _create_and_enqueue
    from app.design.models.graph import DesignGraph
    from app.design.services.env import scenarios as sc
    run = _run(rom_id, 'env_rom')
    if run is None:
        return jsonify({'error': 'ROM not found'}), 404
    if run.status != 'done':
        return jsonify({'error': f'El ROM no ha terminado ({run.status}).'}), 409
    graph = db.session.get(DesignGraph, run.graph_id)
    body = request.get_json(silent=True) or {}
    keys = ('n_samples', 'seed', 'threshold', 'outfalls', 't90_h', 'D', 'wind_weights', 'points')
    cfg = {k: body[k] for k in keys if body.get(k) is not None}
    rom = _rom(run)
    if rom is None:
        return jsonify({'error': 'Archivo del ROM no encontrado.'}), 404
    try:
        n_req = int(cfg.get('n_samples') or 1000)
    except (TypeError, ValueError):
        return jsonify({'error': 'Número de muestras inválido.', 'kind': 'settings'}), 422
    if not 10 <= n_req <= 20000:
        return jsonify({'error': 'Número de muestras entre 10 y 20 000.', 'kind': 'settings'}), 422
    try:                                         # dry check of the settings on a few samples
        sc.monte_carlo(rom, {**cfg, 'n_samples': 10}, [])
    except (sc.ScenarioError, TypeError, ValueError, KeyError) as e:
        return jsonify({'error': str(e), 'kind': 'settings'}), 422
    spec = {k: v for k, v in (run.solver_config or {}).items() if k != 'env_rom'}
    spec['env_mc'] = {**cfg, 'rom_id': str(run.id), 'rom_hash': run.result_hash}
    spec['graph_id'] = str(run.graph_id)
    mc, job = _create_and_enqueue(graph, spec, purpose='env_mc')
    n = int(cfg.get('n_samples') or 1000)
    return jsonify({'run_id': str(mc.id), 'job_id': str(job.id), 'hash': mc.hash, 'n_samples': n,
                    'status': 'queued', 'estimated_s': round(n * 0.002 * max(1, rom.G.shape[3] / 2000) + 2, 1)}), 202


# ── field data (FASE 8): tide gauges, current meters, concentration samples ──

def _species_names(spec):
    return [t.get('name') for t in (spec.get('material') or {}).get('tracers') or []]


@bp.route('/<string:graph_id>/field', methods=['POST'])
def field_upload(graph_id):
    """Multipart ``file`` (CSV) + ``start`` (simulation start, ISO; optional) + ``description``; ``preview=1``
    only parses. Stored as ExperimentalRecord(test_type='field', raw_data.observations)."""
    from app.design.models.validation import ExperimentalRecord
    from app.design.services.env.field_data import FieldDataError, parse_field_csv
    spec, err = _study_spec(graph_id)
    if err:
        return err
    f = request.files.get('file')
    if f is None:
        return jsonify({'error': 'Falta el archivo (campo «file»).'}), 400
    raw = f.read()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    start = request.form.get('start') or None
    try:
        parsed = parse_field_csv(text, _species_names(spec), start,
                                 three_d=int(spec['material'].get('layers') or 1) > 1)
    except FieldDataError as e:
        return jsonify({'error': str(e)}), 422
    obs = parsed['observations']
    info = {'n': len(obs), 'quantities': parsed['quantities'], 'warnings': parsed['warnings'][:50],
            'labels': sorted({o['label'] for o in obs}),
            't_range_h': [min(o['t_s'] for o in obs) / 3600, max(o['t_s'] for o in obs) / 3600]}
    if request.form.get('preview') in ('1', 'true'):
        return jsonify({**info, 'observations': obs[:20]}), 200
    rec = ExperimentalRecord(graph_id=graph_id, test_type='field', conditions={'start': start},
                             raw_data={'observations': obs}, scalar_summary=info, source='user',
                             description=request.form.get('description') or f.filename)
    db.session.add(rec)
    db.session.commit()
    return jsonify({'experiment_id': str(rec.id), **info}), 201


@bp.route('/<string:graph_id>/field', methods=['GET'])
def field_list(graph_id):
    from app.design.models.validation import ExperimentalRecord
    recs = (ExperimentalRecord.query.filter_by(graph_id=graph_id, test_type='field')
            .order_by(ExperimentalRecord.created_at.desc()).all())
    return jsonify({'experiments': [{'experiment_id': str(r.id), 'description': r.description,
                                     'created_at': r.created_at.isoformat() if r.created_at else None,
                                     **(r.scalar_summary or {})} for r in recs]}), 200


def _field(exp_id):
    from app.design.models.validation import ExperimentalRecord
    try:
        r = db.session.get(ExperimentalRecord, _uuid.UUID(str(exp_id)))
    except ValueError:
        return None
    return r if r is not None and r.test_type == 'field' else None


def _latest_sw_run(graph_id):
    from app.design.models.simulation import SimulationRun
    return (SimulationRun.query.filter(SimulationRun.graph_id == graph_id, SimulationRun.status == 'done',
                                       SimulationRun.purpose.in_(('run', 'reproduce')))
            .order_by(SimulationRun.created_at.desc()).first())


@bp.route('/field/<string:exp_id>/correlate', methods=['POST'])
def field_correlate(exp_id):
    """Body {run_id?} (default: the study's latest finished run) → metrics per quantity + rows; stored as a
    SimExperimentCorrelation(kind='field')."""
    import os
    from flask import current_app
    from app.design.models.validation import SimExperimentCorrelation
    from app.design.services.env.field_data import correlate_run
    from app.design.services.fem.kernel import _json_safe
    from app.geodata.export import ExportError, RunFields
    rec = _field(exp_id)
    if rec is None:
        return jsonify({'error': 'Datos de campo no encontrados.'}), 404
    body = request.get_json(silent=True) or {}
    run = _run(body['run_id']) if body.get('run_id') else _latest_sw_run(rec.graph_id)
    if run is None or run.status != 'done':
        return jsonify({'error': 'No hay un run terminado del estudio con el que comparar.'}), 409
    path = os.path.join(str(current_app.config.get('SOLVER_DATA_DIR', 'data/solver')), f'{run.id}.h5')
    try:
        res = correlate_run(RunFields(path), rec.raw_data.get('observations') or [])
    except (ExportError, OSError) as e:
        return jsonify({'error': str(e)}), 422
    mets = res['metrics']
    if not mets:
        return jsonify({'error': 'Ninguna observación cae dentro del agua y del periodo simulado.',
                        **_json_safe(res)}), 422
    cor = SimExperimentCorrelation(run_id=run.id, kind='field', graph_id=rec.graph_id, experiment_id=rec.id,
                                   details=_json_safe(res),
                                   correlation_r2=float(min(m['r2'] for m in mets.values())),
                                   max_relative_error=float(max(m['max_rel_error'] for m in mets.values())),
                                   field_compared=', '.join(mets)[:100],
                                   confidence_factor=float(min(m['confidence_factor'] for m in mets.values())))
    db.session.add(cor)
    db.session.commit()
    return jsonify({'correlation_id': str(cor.id), 'run_id': str(run.id), **_json_safe(res)}), 200


def _apply_species(graph_id, name, t90_h=None, D=None):
    """Write a calibrated T90 / D into the study's species (MATERIAL row or SPECIES node) → the changed node id."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.design.models.graph import DesignNode
    for n in DesignNode.query.filter_by(graph_id=graph_id).all():
        p = dict(n.properties or {})
        if n.node_type == 'SPECIES' and (p.get('name') or n.label) == name:
            target = p
        elif n.node_type == 'MATERIAL' and p.get('model_type') == 'shallow_water' and any(
                (s.get('name') or '').strip() == name for s in p.get('species') or []):
            p['species'] = [dict(s) for s in p['species']]
            target = next(s for s in p['species'] if (s.get('name') or '').strip() == name)
        else:
            continue
        if t90_h is not None:
            target['decay'], target['decay_unit'] = round(float(t90_h), 4), 'T90_h'
        if D is not None:
            target['D'] = float(D)
        n.properties = p
        flag_modified(n, 'properties')
        db.session.commit()
        return str(n.id)
    return None


@bp.route('/field/<string:exp_id>/calibrate', methods=['POST'])
def field_calibrate(exp_id):
    """Body {param: t90 | D | t90+D (needs rom_id) | manning (job: reruns), apply, range: [n_min, n_max]}."""
    from app.design.api.solver_routes import _create_and_enqueue
    from app.design.models.graph import DesignGraph
    from app.design.services.env.field_data import FieldDataError, calibrate_on_rom
    from app.design.services.fem.kernel import _json_safe
    rec = _field(exp_id)
    if rec is None:
        return jsonify({'error': 'Datos de campo no encontrados.'}), 404
    body = request.get_json(silent=True) or {}
    param = body.get('param') or 't90'
    obs = rec.raw_data.get('observations') or []
    if param == 'manning':
        spec, err = _study_spec(str(rec.graph_id))
        if err:
            return err
        try:
            lo, hi = sorted(float(x) for x in (body.get('range') or [0.01, 0.06]))
        except (TypeError, ValueError):
            return jsonify({'error': 'Rango de Manning inválido.'}), 422
        if not 0 < lo < hi:
            return jsonify({'error': 'Rango de Manning: 0 < n mín. < n máx.'}), 422
        if not any(o['quantity'] in ('eta', 'speed', 'u', 'v') for o in obs):
            return jsonify({'error': 'Para calibrar Manning hacen falta niveles o corrientes medidos.'}), 422
        spec['env_cal'] = {'experiment_id': str(rec.id), 'range': [lo, hi], 'apply': bool(body.get('apply')),
                           'max_runs': int(body.get('max_runs') or 9)}
        spec['graph_id'] = str(rec.graph_id)
        graph = db.session.get(DesignGraph, rec.graph_id)
        run, job = _create_and_enqueue(graph, spec, purpose='env_cal')
        return jsonify({'run_id': str(run.id), 'job_id': str(job.id), 'status': 'queued'}), 202
    if param not in ('t90', 'D', 't90+D'):
        return jsonify({'error': 'Parámetro: t90 | D | t90+D | manning.'}), 422
    run = _run(body.get('rom_id'), 'env_rom') if body.get('rom_id') else None
    if run is None or run.status != 'done':
        return jsonify({'error': 'Elija un ROM de escenarios terminado (con T90 / D variables).'}), 409
    rom = _rom(run)
    if rom is None:
        return jsonify({'error': 'Archivo del ROM no encontrado.'}), 404
    try:
        res = calibrate_on_rom(rom, obs, ('t90', 'D') if param == 't90+D' else (param,), body.get('scenario'))
    except FieldDataError as e:
        return jsonify({'error': str(e)}), 422
    if body.get('apply'):
        res['applied_to_node'] = _apply_species(rec.graph_id, res['species'], res.get('t90_h'), res.get('D'))
    return jsonify(_json_safe(res)), 200


@bp.route('/cal/<string:run_id>', methods=['GET'])
def calibration_run(run_id):
    r = _run(run_id, 'env_cal')
    if r is None:
        return jsonify({'error': 'Run not found'}), 404
    return jsonify({'run_id': str(r.id), 'status': r.status, 'error': (r.mesh_stats or {}).get('error'),
                    'result': (r.summary or {}).get('env_calibration')}), 200
