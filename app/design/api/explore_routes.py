"""Design exploration and optimization API (FASE 11.3), prefix ``/api/design/explore``.

- ``GET  /<graph_id>/setup``          candidate parameters, metrics, suggested constraints, ROMs and DOEs
- ``POST /<graph_id>/doe``            DOE (factorial | lhs | sobol) → job ``explore.doe``
- ``POST /<graph_id>/optimize``       sizing | shape (SLSQP / COBYLA) | pareto (NSGA-II) → job ``explore.optimize``
- ``GET  /<graph_id>/list``           explorations of the study
- ``GET  /run/<run_id>``              status + summary (points, sensitivities, optimum / front, verification)
- ``POST /run/<run_id>/promote``      {point} → new study version with the point's values
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from app.extensions import db

logger = logging.getLogger(__name__)
bp = Blueprint('design_explore', __name__)


@bp.route('/status', methods=['GET'])
def status():
    return jsonify({'module': 'design.explore', 'status': 'ok', 'doe': ['factorial', 'lhs', 'sobol'],
                    'optimize': ['sizing', 'shape', 'pareto'], 'algorithms': ['slsqp', 'cobyla', 'nsga2'],
                    'evaluators': ['full', 'rom', 'surrogate']}), 200


@bp.route('/<string:graph_id>/setup', methods=['GET'])
def setup(graph_id):
    from app.design.models.graph import DesignGraph
    from app.design.services.explore import service
    if db.session.get(DesignGraph, graph_id) is None:
        return jsonify({'error': 'Graph not found'}), 404
    return jsonify(service.setup(graph_id)), 200


def _launch(graph_id, kind):
    from app.design.models.graph import DesignGraph
    from app.design.api.solver_routes import prepare_spec, _create_and_enqueue
    from app.design.services.explore import service
    graph = db.session.get(DesignGraph, graph_id)
    if graph is None:
        return jsonify({'error': 'Graph not found'}), 404
    body = request.get_json(silent=True) or {}
    ek = (body.get('evaluator') or {}).get('kind', 'full')
    data = {k: body[k] for k in ('tier',) if k in body}
    data, err = prepare_spec(graph_id, data, full_kernel=ek != 'rom', isotropic_only=ek == 'rom',
                             workflow='rom' if ek == 'rom' else 'run')
    if err:
        return err
    try:
        cfg = service.build_config(graph_id, kind, body, int(data.get('tier', 1)))
    except service.LaunchError as e:
        return jsonify({'error': str(e), 'kind': 'explore', **e.extra}), e.code
    data['explore'] = cfg
    data['graph_id'] = graph_id
    service.save_node(graph_id, cfg)
    run, job = _create_and_enqueue(graph, data, purpose='explore')
    return jsonify({'run_id': str(run.id), 'job_id': str(job.id), 'hash': run.hash, 'status': 'queued',
                    'n_evals_max': cfg['n_evals_max']}), 202


@bp.route('/<string:graph_id>/doe', methods=['POST'])
def run_doe(graph_id):
    """Body: {parameters [{id, range [lo, hi], levels?}], method factorial|lhs|sobol, settings {n_samples, levels,
    seed, include_nominal}, evaluator {kind full|rom, rom_id}, objectives?, constraints?, tier?}."""
    return _launch(graph_id, 'doe')


@bp.route('/<string:graph_id>/optimize', methods=['POST'])
def run_optimize(graph_id):
    """Body: {parameters, method sizing|shape|pareto, objectives [{metric, sense}], constraints [{metric, op le|ge,
    value}], evaluator {kind full|rom|surrogate, rom_id, doe_id}, settings {algorithm slsqp|cobyla, max_iter, n_starts,
    fd_step, population, generations, seed, verify_points}}."""
    return _launch(graph_id, 'optimize')


def _row(r) -> dict:
    s = r.summary or {}
    cfg = (r.solver_config or {}).get('explore') or {}
    return {'run_id': str(r.id), 'status': r.status, 'kind': cfg.get('kind'), 'method': cfg.get('method'),
            'evaluator': (cfg.get('evaluator') or {}).get('kind'), 'parameters': [p['label'] for p in cfg.get(
                'parameters') or []], 'n_points': s.get('n_points'), 'n_ok': s.get('n_ok'),
            'created_at': r.created_at.isoformat() if r.created_at else None, 'hash': r.hash,
            'error': (r.mesh_stats or {}).get('error')}


@bp.route('/<string:graph_id>/list', methods=['GET'])
def list_explorations(graph_id):
    from app.design.models.simulation import SimulationRun
    runs = (SimulationRun.query.filter(SimulationRun.graph_id == graph_id, SimulationRun.purpose == 'explore')
            .order_by(SimulationRun.created_at.desc()).limit(50).all())
    return jsonify({'explorations': [_row(r) for r in runs]}), 200


@bp.route('/run/<string:run_id>', methods=['GET'])
def get_exploration(run_id):
    from app.design.models.simulation import SimulationRun
    from app.jobs.models import Job
    r = db.session.get(SimulationRun, run_id)
    if r is None or r.purpose != 'explore':
        return jsonify({'error': 'Exploration not found'}), 404
    job = Job.query.filter_by(simulation_run_id=r.id).order_by(Job.created_at.desc()).first()
    return jsonify({**_row(r), 'graph_id': str(r.graph_id), 'config': (r.solver_config or {}).get('explore'),
                    'summary': r.summary or {},
                    'job': {'id': str(job.id), 'status': job.status, 'progress': job.progress,
                            'message': job.message} if job else None}), 200


@bp.route('/run/<string:run_id>/promote', methods=['POST'])
def promote(run_id):
    from app.design.models.simulation import SimulationRun
    from app.design.services.explore import service
    r = db.session.get(SimulationRun, run_id)
    if r is None or r.purpose != 'explore':
        return jsonify({'error': 'Exploration not found'}), 404
    body = request.get_json(silent=True) or {}
    s = r.summary or {}
    pt = body.get('point', 'optimum')
    if pt == 'optimum':
        pt = s.get('optimum_verified', s.get('optimum'))
    if pt is None:
        return jsonify({'error': 'La exploración no tiene óptimo: indica el punto.'}), 422
    try:
        g = service.promote(r, int(pt), body.get('note'))
    except service.LaunchError as e:
        return jsonify({'error': str(e)}), e.code
    return jsonify({'graph_id': str(g.id), 'version': g.version, 'point': int(pt)}), 201
