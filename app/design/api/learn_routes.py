"""Learned surrogates API (FASE 11.8), prefix ``/api/design/learn``.

- ``GET  /<graph_id>/setup``          training sources (explorations with full runs), metrics, fields, models
- ``POST /<graph_id>/train``          {parameters [ids], sources?, metrics?, fields?, settings {kernel, max_modes}}
                                      → job ``learn.train`` (SimulationRun purpose='learn')
- ``GET  /<graph_id>/list``           trained / training models of the study
- ``GET  /model/<id>``                status + summary (LOO errors, calibration, relevance, domain) + job
- ``POST /model/<id>/predict``        {points [{param: value}]} → mean, std, 95 % interval per metric, in_domain
- ``GET  /model/<id>/field``          ?values=<json>&fields=u,vm → surface pack of the predicted fields (+ std)
- ``POST /model/<id>/verify``         {points} → full runs at the points (exploration ``doe/points``) whose summary
                                      compares predicted and actual metrics
"""
from __future__ import annotations

import json
import logging

from flask import Blueprint, Response, jsonify, request

from app.extensions import db

logger = logging.getLogger(__name__)
bp = Blueprint('design_learn', __name__)


def _err(e):
    return jsonify({'error': str(e), 'kind': 'learn'}), getattr(e, 'code', 422)


@bp.route('/<string:graph_id>/setup', methods=['GET'])
def setup(graph_id):
    from app.design.models.graph import DesignGraph
    from app.design.services.explore.evaluators import METRICS
    from app.design.services.learn import service
    if db.session.get(DesignGraph, graph_id) is None:
        return jsonify({'error': 'Graph not found'}), 404
    return jsonify({'graph_id': graph_id, 'sources': service.sources(graph_id),
                    'metrics': [{'key': k, 'label': v[0], 'unit': v[1]} for k, v in METRICS.items()
                                if k != 'wall_time_s'],
                    'fields': [{'key': k, 'label': v[2], 'unit': v[3]} for k, v in service.FIELDS.items()],
                    'models': [_row(r) for r in _models(graph_id)]}), 200


def _models(graph_id):
    from app.design.models.simulation import SimulationRun
    from app.design.services.learn.service import _tree_ids
    return (SimulationRun.query.filter(SimulationRun.graph_id.in_(_tree_ids(graph_id)), SimulationRun.purpose == 'learn')
            .order_by(SimulationRun.created_at.desc()).limit(50).all())


def _row(r) -> dict:
    s = r.summary or {}
    cfg = (r.solver_config or {}).get('learn') or {}
    return {'model_id': str(r.id), 'status': r.status, 'graph_id': str(r.graph_id),
            'parameters': [{'id': p['id'], 'label': p.get('label'), 'unit': p.get('display_unit') or p.get('unit'),
                            'display_scale': p.get('display_scale', 1.0), 'range': p.get('range')}
                           for p in cfg.get('parameters') or []],
            'metrics': cfg.get('metrics') or [], 'fields': cfg.get('fields') or [],
            'n_train': len(cfg.get('training') or []), 'hash': r.hash,
            'loo': {m: i.get('loo') for m, i in (s.get('metrics') or {}).items()},
            'created_at': r.created_at.isoformat() if r.created_at else None,
            'error': (r.mesh_stats or {}).get('error')}


@bp.route('/<string:graph_id>/train', methods=['POST'])
def train(graph_id):
    from app.design.models.graph import DesignGraph
    from app.design.api.solver_routes import prepare_spec, _create_and_enqueue
    from app.design.services.learn import service
    graph = db.session.get(DesignGraph, graph_id)
    if graph is None:
        return jsonify({'error': 'Graph not found'}), 404
    body = request.get_json(silent=True) or {}
    try:
        cfg = service.build_config(graph_id, body)
    except service.LearnError as e:
        return _err(e)
    data, err = prepare_spec(graph_id, {k: body[k] for k in ('tier',) if k in body}, full_kernel=True,
                             workflow='run')
    if err:
        return err
    data['learn'] = cfg
    data['graph_id'] = graph_id
    run, job = _create_and_enqueue(graph, data, purpose='learn')
    return jsonify({'model_id': str(run.id), 'job_id': str(job.id), 'hash': run.hash, 'status': 'queued',
                    'n_train': len(cfg['training'])}), 202


@bp.route('/<string:graph_id>/list', methods=['GET'])
def list_models(graph_id):
    return jsonify({'models': [_row(r) for r in _models(graph_id)]}), 200


def _get(model_id):
    from app.design.models.simulation import SimulationRun
    import uuid as _u
    try:
        r = db.session.get(SimulationRun, _u.UUID(model_id))
    except ValueError:
        r = None
    return r if r is not None and r.purpose == 'learn' else None


@bp.route('/model/<string:model_id>', methods=['GET'])
def get_model(model_id):
    from app.jobs.models import Job
    r = _get(model_id)
    if r is None:
        return jsonify({'error': 'Model not found'}), 404
    job = Job.query.filter_by(simulation_run_id=r.id).order_by(Job.created_at.desc()).first()
    cfg = (r.solver_config or {}).get('learn') or {}
    return jsonify({**_row(r), 'summary': r.summary or {}, 'sources': cfg.get('sources') or [],
                    'settings': cfg.get('settings') or {},
                    'job': {'id': str(job.id), 'status': job.status, 'progress': job.progress,
                            'message': job.message} if job else None}), 200


@bp.route('/model/<string:model_id>/predict', methods=['POST'])
def predict(model_id):
    from app.design.services.learn import service
    r = _get(model_id)
    if r is None:
        return jsonify({'error': 'Model not found'}), 404
    body = request.get_json(silent=True) or {}
    try:
        m = service.load(r)
        return jsonify({'model_id': model_id, 'predictions': m.predict(body.get('points') or [])}), 200
    except service.LearnError as e:
        return _err(e)


@bp.route('/model/<string:model_id>/field', methods=['GET'])
def field(model_id):
    from app.design.services.learn import service
    r = _get(model_id)
    if r is None:
        return jsonify({'error': 'Model not found'}), 404
    try:
        values = json.loads(request.args.get('values') or '{}')
    except ValueError:
        return jsonify({'error': 'values: JSON no válido.'}), 400
    keys = [k for k in (request.args.get('fields') or '').split(',') if k] or None
    try:
        m = service.load(r)
        body = service.field_pack(m, values, keys)
    except service.LearnError as e:
        return _err(e)
    return Response(body, mimetype='application/octet-stream')


@bp.route('/model/<string:model_id>/verify', methods=['POST'])
def verify(model_id):
    """Full runs at the given points (≤ 50), compared with the model's predictions in the exploration summary."""
    from app.design.models.graph import DesignGraph
    from app.design.api.solver_routes import prepare_spec, _create_and_enqueue
    from app.design.services.explore import service as xs
    from app.design.services.learn import service
    r = _get(model_id)
    if r is None:
        return jsonify({'error': 'Model not found'}), 404
    if r.status != 'done':
        return jsonify({'error': f'El sustituto no está entrenado ({r.status}).'}), 409
    body = request.get_json(silent=True) or {}
    cfg_l = (r.solver_config or {}).get('learn') or {}
    graph_id = str(body.get('graph_id') or r.graph_id)
    graph = db.session.get(DesignGraph, graph_id)
    if graph is None:
        return jsonify({'error': 'Graph not found'}), 404
    params = [{'id': p['id'], 'range': p['range']} for p in cfg_l.get('parameters') or []]
    pts = body.get('points') or []
    for p in pts:                                     # the verification range covers the points (schema bounds hold)
        for q in params:
            v = p.get(q['id']) if isinstance(p, dict) else None
            if isinstance(v, (int, float)):
                q['range'] = [min(q['range'][0], float(v)), max(q['range'][1], float(v))]
    try:
        cfg = xs.build_config(graph_id, 'doe', {'parameters': params, 'method': 'points',
                                                'settings': {'points': pts, 'predict_model': model_id},
                                                'evaluator': {'kind': 'full'}}, int(body.get('tier') or 1))
        service.load(r)
    except (xs.LaunchError, service.LearnError) as e:
        return jsonify({'error': str(e), 'kind': 'learn'}), getattr(e, 'code', 422)
    data, err = prepare_spec(graph_id, {k: body[k] for k in ('tier',) if k in body}, full_kernel=True,
                             workflow='run')
    if err:
        return err
    data['explore'] = cfg
    data['graph_id'] = graph_id
    run, job = _create_and_enqueue(graph, data, purpose='explore')
    return jsonify({'run_id': str(run.id), 'job_id': str(job.id), 'status': 'queued', 'n_points': len(pts)}), 202
