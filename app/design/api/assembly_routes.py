"""Assembly review API (FASE 11.4), prefix ``/api/design/assembly``.

- ``GET  /<graph_id>/bolts``        bolt proposals from coaxial holes of the study's CAD assembly
- ``POST /<graph_id>/bolts``        {proposals: [...]} → one CONNECTOR (bolt) per proposal → 201 {node_ids}
- ``GET  /<graph_id>/pairs``        body pairs in contact in the study mesh (area, gap, one face per body)
"""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from app.extensions import db

bp = Blueprint('design_assembly', __name__)


def _graph_or_404(graph_id):
    from app.design.models.graph import DesignGraph
    return db.session.get(DesignGraph, graph_id)


def _call(fn, *a):
    from app.design.services.assembly.service import AssemblyError
    from app.design.services.graph_to_solver_spec import GraphSpecError
    try:
        return fn(*a), None
    except AssemblyError as e:
        return None, (jsonify({'error': e.message}), e.code)
    except GraphSpecError as e:
        return None, (jsonify({'error': str(e)}), 422)


@bp.route('/<string:graph_id>/bolts', methods=['GET'])
def bolts(graph_id):
    from app.design.services.assembly import service
    if _graph_or_404(graph_id) is None:
        return jsonify({'error': 'Graph not found'}), 404
    out, err = _call(service.bolt_proposals, graph_id)
    return err or (jsonify(out), 200)


@bp.route('/<string:graph_id>/bolts', methods=['POST'])
def apply_bolts(graph_id):
    from app.design.services.assembly import service
    if _graph_or_404(graph_id) is None:
        return jsonify({'error': 'Graph not found'}), 404
    body = request.get_json(silent=True) or {}
    props = body.get('proposals') or []
    if not isinstance(props, list) or not props:
        return jsonify({'error': 'Elige al menos una propuesta de tornillo.'}), 422
    out, err = _call(service.apply_bolts, graph_id, props)
    if err:
        return err
    return jsonify({'node_ids': out}), 201


@bp.route('/<string:graph_id>/pairs', methods=['GET'])
def pairs(graph_id):
    from app.design.services.assembly import service
    if _graph_or_404(graph_id) is None:
        return jsonify({'error': 'Graph not found'}), 404
    out, err = _call(service.assembly_pairs, graph_id)
    return err or (jsonify(out), 200)
