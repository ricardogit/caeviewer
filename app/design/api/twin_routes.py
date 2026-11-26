"""Manufacturing digital twin API (FASE 11.6), prefix ``/api/design/twin``.

- ``POST   /scans``                     multipart file (.stl .ply .xyz .csv .txt), graph_id, units mm|m|cm|in|um, name
                                        → 201 (new) | 200 (same file already there)
- ``GET    /scans?graph_id=``           scans (of a study or all)
- ``GET    /scans/<id>``                scan + last deviation
- ``GET    /scans/<id>/points``         {points [[x, y, z] mm], d [mm] | null} subsample (aligned + deviation once
                                        measured)
- ``DELETE /scans/<id>``                409 when a GEOMETRY node uses it
- ``POST   /scans/<id>/deviation``      {graph_id, as_built_* settings} → 202 job ``twin.deviation``
- ``POST   /<graph_id>/as-built``       {scan_id, as_built_factor 1|-1, as_built_*…, note} → 201 new study version
- ``POST   /<graph_id>/compensate``     {max_iter, tol, relax, tier} → 202 run (purpose compensation)
- ``GET    /run/<run_id>/stl``          compensated (or as-built) surface of a run, binary STL in mm
"""
from __future__ import annotations

import uuid

from flask import Blueprint, Response, jsonify, request

from app.extensions import db

bp = Blueprint('design_twin', __name__)


def _scan(scan_id):
    from app.design.models.twin import TwinScan
    try:
        return db.session.get(TwinScan, uuid.UUID(str(scan_id)))
    except ValueError:
        return None


def _graph(graph_id):
    from app.design.models.graph import DesignGraph
    try:
        return db.session.get(DesignGraph, uuid.UUID(str(graph_id)))
    except ValueError:
        return None


def _settings_body(body: dict) -> dict:
    return {k: v for k, v in body.items() if k.startswith('as_built_') and k != 'as_built_scan_id'}


@bp.route('/scans', methods=['POST'])
def upload():
    from app.design.services.twin import service
    from app.design.services.twin.readers import UNITS
    f = request.files.get('file')
    if f is None:
        return jsonify({'error': 'Falta el fichero del escaneo (campo «file»).'}), 400
    units = request.form.get('units', 'mm')
    if units not in UNITS:
        return jsonify({'error': f'Unidad «{units}» desconocida ({", ".join(UNITS)}).'}), 422
    gid = request.form.get('graph_id') or None
    if gid and _graph(gid) is None:
        return jsonify({'error': 'Graph not found'}), 404
    try:
        scan, created = service.import_scan(f, gid, units, request.form.get('name'))
    except service.TwinServiceError as e:
        return jsonify({'error': str(e)}), 422
    return jsonify({**scan.to_dict(), 'created': created}), 201 if created else 200


@bp.route('/scans', methods=['GET'])
def list_scans():
    from app.design.models.twin import TwinScan
    q = TwinScan.query
    if request.args.get('graph_id'):
        q = q.filter(TwinScan.graph_id == request.args['graph_id'])
    return jsonify([s.to_dict() for s in q.order_by(TwinScan.created_at.desc()).limit(200).all()]), 200


@bp.route('/scans/<string:scan_id>', methods=['GET'])
def get_scan(scan_id):
    from app.design.services.twin import service
    scan = _scan(scan_id)
    if scan is None:
        return jsonify({'error': 'Scan not found'}), 404
    return jsonify({**scan.to_dict(), 'used_by': service.references(scan)}), 200


@bp.route('/scans/<string:scan_id>/points', methods=['GET'])
def scan_points(scan_id):
    import numpy as np
    from app.design.services.twin import service
    scan = _scan(scan_id)
    if scan is None:
        return jsonify({'error': 'Scan not found'}), 404
    p = service.data_dir() / 'twin' / str(scan.id) / 'deviation.npz'
    if p.exists() and (scan.summary or {}).get('deviation'):
        with np.load(p) as z:
            P, d, inl = z['points'], z['d'], z['inlier']
        return jsonify({'aligned': True, 'points': np.round(P * 1e3, 4).tolist(),
                        'd': [float(x) if ok else None for x, ok in zip(np.round(d * 1e3, 5), inl)]}), 200
    P = service.preview(scan)
    return jsonify({'aligned': False, 'points': np.round(P * 1e3, 4).tolist(), 'd': None}), 200


@bp.route('/scans/<string:scan_id>', methods=['DELETE'])
def delete_scan(scan_id):
    from app.design.services.twin import service
    scan = _scan(scan_id)
    if scan is None:
        return jsonify({'error': 'Scan not found'}), 404
    used = service.references(scan)
    if used:
        return jsonify({'error': 'El escaneo lo usa un estudio (geometría tal como se fabricó).', 'used_by': used}), 409
    service.delete(scan)
    return jsonify({'deleted': scan_id}), 200


@bp.route('/scans/<string:scan_id>/deviation', methods=['POST'])
def deviation(scan_id):
    from app.design.services.graph_to_solver_spec import GraphSpecError
    from app.design.services.twin import service
    from app.jobs import enqueue
    scan = _scan(scan_id)
    if scan is None:
        return jsonify({'error': 'Scan not found'}), 404
    body = request.get_json(silent=True) or {}
    gid = body.get('graph_id') or (str(scan.graph_id) if scan.graph_id else None)
    if not gid or _graph(gid) is None:
        return jsonify({'error': 'Graph not found'}), 404
    try:
        settings = service.settings_from({'scan_id': str(scan.id), **_settings_body(body)}, gid)
    except (GraphSpecError, service.TwinServiceError) as e:
        return jsonify({'error': str(e)}), 422
    settings.pop('scan', None)
    job = enqueue('twin.deviation', {'scan_id': str(scan.id), 'graph_id': gid, 'settings': settings})
    db.session.commit()
    return jsonify({'job_id': str(job.id), 'scan_id': str(scan.id), 'status': 'queued'}), 202


@bp.route('/<string:graph_id>/as-built', methods=['POST'])
def as_built(graph_id):
    from app.design.services.graph_to_solver_spec import GraphSpecError
    from app.design.services.twin import service
    if _graph(graph_id) is None:
        return jsonify({'error': 'Graph not found'}), 404
    body = request.get_json(silent=True) or {}
    scan = _scan(body.get('scan_id'))
    if scan is None:
        return jsonify({'error': 'Scan not found'}), 404
    props = _settings_body(body)
    try:
        service.settings_from({'scan_id': str(scan.id), **props}, graph_id)       # validate before copying
        out = service.create_as_built_version(graph_id, scan, props, body.get('note') or '')
    except (GraphSpecError, service.TwinServiceError) as e:
        return jsonify({'error': str(e)}), 422
    return jsonify(out), 201


@bp.route('/<string:graph_id>/compensate', methods=['POST'])
def compensate(graph_id):
    from app.design.api.solver_routes import _create_and_enqueue, prepare_spec
    graph = _graph(graph_id)
    if graph is None:
        return jsonify({'error': 'Graph not found'}), 404
    body = request.get_json(silent=True) or {}
    data = {k: body[k] for k in ('tier',) if k in body}
    data, err = prepare_spec(graph_id, data, full_kernel=True, workflow='compensation')
    if err:
        return err
    cfg = {k: body[k] for k in ('max_iter', 'tol', 'relax') if body.get(k) not in (None, '')}
    try:
        cfg = {k: (int(v) if k == 'max_iter' else float(v)) for k, v in cfg.items()}
    except (TypeError, ValueError):
        return jsonify({'error': 'max_iter, tol y relax deben ser números.'}), 422
    if not (1 <= cfg.get('max_iter', 8) <= 50 and 0 < cfg.get('tol', 1e-3) < 1 and 0 < cfg.get('relax', 1) <= 1.5):
        return jsonify({'error': 'Compensación: max_iter 1–50, tol en (0, 1), relajación en (0, 1.5].'}), 422
    data['compensation'] = cfg
    data['graph_id'] = graph_id
    run, job = _create_and_enqueue(graph, data, purpose='compensation')
    return jsonify({'run_id': str(run.id), 'job_id': str(job.id), 'hash': run.hash, 'status': 'queued'}), 202


@bp.route('/run/<string:run_id>/stl', methods=['GET'])
def run_stl(run_id):
    from app.design.models.simulation import SimulationRun
    from app.design.services.post import service as post
    from app.design.services.twin.readers import write_stl
    run = db.session.get(SimulationRun, run_id)
    if run is None:
        return jsonify({'error': 'Run not found'}), 404
    try:
        rd = post.load(run)
    except post.PostError as e:
        return jsonify({'error': str(e)}), 409
    data = write_stl(rd.nodes, rd.tris)
    name = 'compensada' if run.purpose == 'compensation' else 'fabricada'
    return Response(data, mimetype='model/stl',
                    headers={'Content-Disposition': f'attachment; filename="geometria_{name}_{run_id[:8]}.stl"'})
