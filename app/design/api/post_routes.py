"""FASE 11.2 — decision-oriented post-processing API (/api/design/post).

GET /runs/<run_id>/hotspots[?step=&n=]     local σvM maxima per region, face, safety factor, mesh convergence
GET /runs/<run_id>/failure[?step=&criterion=&settings=<json>]  failure criterion of the study (Tresca, principal,
                                           Coulomb–Mohr, fatigue): summary + surface fields in /surface pack order
GET /runs/<run_id>/compare/<other_id>      comparison summary (fields: /api/design/solver/<run>/surface?against=)
GET /runs/<run_id>/report.html[?download=1] self-contained HTML report with the 3-D surface
GET /<graph_id>/dashboard                  latest run per version of the study tree + traffic lights vs targets
GET /<graph_id>/history                    runs with their varying numeric inputs and results (charts)
GET /<graph_id>/requirements[?run_id=]     REQUIREMENT nodes vs the latest (or given) run: verification matrix
"""
from flask import Blueprint, Response, jsonify, request

bp = Blueprint('design_post', __name__)


def _run_or_404(run_id):
    from app.design.services.post.service import get_run
    run = get_run(run_id)
    if run is None:
        return None, (jsonify({'error': 'Run not found'}), 404)
    if run.status != 'done':
        return None, (jsonify({'error': f'El run no ha terminado ({run.status}).'}), 409)
    return run, None


@bp.route('/runs/<string:run_id>/hotspots', methods=['GET'])
def hotspots(run_id):
    from app.design.services.post import service
    from app.design.services.post.data import PostError
    run, err = _run_or_404(run_id)
    if err:
        return err
    try:
        res = service.hotspots(run, request.args.get('step', type=int), max(1, min(request.args.get('n', 8, type=int), 30)))
    except PostError as e:
        return jsonify({'error': str(e)}), 422
    return jsonify({'run_id': str(run.id), **res}), 200


@bp.route('/runs/<string:run_id>/failure', methods=['GET'])
def failure(run_id):
    import json
    import numpy as np
    from app.design.services.post import service
    from app.design.services.post.data import PostError
    run, err = _run_or_404(run_id)
    if err:
        return err
    try:
        settings = json.loads(request.args.get('settings') or '{}')
        if not isinstance(settings, dict):
            raise ValueError
    except ValueError:
        return jsonify({'error': 'settings debe ser un objeto JSON.'}), 422
    try:
        rd, res = service.failure(run, step=request.args.get('step', type=int),
                                  criterion=request.args.get('criterion') or None, settings=settings)
    except PostError as e:
        return jsonify({'error': str(e)}), 422
    if res is None:
        return jsonify({'run_id': str(run.id), 'criterion': 'von_mises', 'default': True}), 200
    surf = rd.surface_nodes

    def clean(a, cap=None):                   # JSON: ∞ → null (infinite life / unloaded node)
        a = np.asarray(a, float)[surf]
        if cap is not None:
            a = np.minimum(a, cap)
        return [None if not np.isfinite(x) else float(x) for x in a]
    arr = res['arrays']
    surface = {'eq_mpa': clean(arr['eq'] / 1e6), 'sf': clean(arr['sf'], 1e3)}
    if 'life' in arr:
        surface['log10_life'] = clean(np.log10(np.maximum(arr['life'], 1.0)))
    if 'life_h' in arr:
        surface['log10_life_h'] = clean(np.log10(np.maximum(arr['life_h'], 1e-6)))
    return jsonify({'run_id': str(run.id), 'step': rd.step, **res['summary'], 'surface': surface}), 200


@bp.route('/runs/<string:run_id>/compare/<string:other_id>', methods=['GET'])
def compare(run_id, other_id):
    from app.design.services.post import compare as cmp, service
    from app.design.services.post.data import PostError
    run, err = _run_or_404(run_id)
    if err:
        return err
    other, err = _run_or_404(other_id)
    if err:
        return err
    try:
        a, b = service.load(run, request.args.get('step', type=int)), service.load(other)
        same = bool(run.mesh_hash) and run.mesh_hash == other.mesh_hash
        res = cmp.compare(a, b, same)
    except PostError as e:
        return jsonify({'error': str(e)}), 422
    from app.design.services.traceability.hasher import parameter_delta
    return jsonify({'run_id': str(run.id), 'against': str(other.id), **res['info'],
                    'parameter_delta': parameter_delta(other.inputs or {}, run.inputs or {}),
                    'a': service.run_metrics(run, a), 'b': service.run_metrics(other, b)}), 200


@bp.route('/runs/<string:run_id>/report.html', methods=['GET'])
def report_html(run_id):
    from app.design.models.graph import DesignGraph
    from app.design.services.post import report_html as rh, service
    from app.design.services.post.data import PostError
    from app.extensions import db
    run, err = _run_or_404(run_id)
    if err:
        return err
    try:
        rd = service.load(run)
        hot = service.hotspots(run)
    except PostError as e:
        return jsonify({'error': str(e)}), 422
    graph = db.session.get(DesignGraph, run.graph_id)
    from app.design.services.post import requirements as rq
    met = service.run_metrics(run, rd)
    reqs = rq.evaluate(rq.for_graph(run.graph_id), met)
    body = rh.build(run, rd, graph, met, hot, service.targets(run.graph_id), reqs)
    headers = {}
    if request.args.get('download') in ('1', 'true'):
        headers['Content-Disposition'] = f'attachment; filename="informe_{run.hash[:12]}.html"'
    return Response(body, mimetype='text/html; charset=utf-8', headers=headers)


@bp.route('/<string:graph_id>/dashboard', methods=['GET'])
def dashboard(graph_id):
    from app.design.services.post import service
    from app.design.services.post.data import PostError
    try:
        return jsonify(service.dashboard(graph_id)), 200
    except PostError as e:
        return jsonify({'error': str(e)}), 404


@bp.route('/<string:graph_id>/requirements', methods=['GET'])
def requirements(graph_id):
    from app.design.services.post import requirements as rq
    run = None
    if request.args.get('run_id'):
        run, err = _run_or_404(request.args['run_id'])
        if err:
            return err
        if str(run.graph_id) != str(graph_id):
            return jsonify({'error': 'El run no es de este estudio.'}), 422
    return jsonify(rq.compliance(graph_id, run)), 200


@bp.route('/<string:graph_id>/history', methods=['GET'])
def history(graph_id):
    from app.design.services.post import service
    return jsonify(service.history(graph_id)), 200
