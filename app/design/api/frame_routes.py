"""/api/design/frame — frames of beams (FASE 11.9): section catalog / properties, «paso a sólido»."""
from flask import Blueprint, jsonify, request

from app.design.services import frame_service as fs
from app.design.services.fem.frame import FrameError
from app.design.services.frame_spec import section_spec

bp = Blueprint('design_frame', __name__)


@bp.route('/sections', methods=['GET'])
def sections():
    return jsonify({'catalog': fs.catalog(), 'types': ['rect', 'rhs', 'circle', 'chs', 'i', 'catalog', 'generic']})


@bp.route('/section', methods=['POST'])
def section_props():
    """Body = a section of ``frame_sections`` (mm / cm² / cm⁴) → properties + outline."""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(fs.section_row(section_spec(body, 'sección'), float(body.get('rho') or 7850.0)))
    except (FrameError, ValueError) as e:
        return jsonify({'error': str(e)}), 422


@bp.route('/<uuid:graph_id>/to-solid', methods=['POST'])
def to_solid(graph_id):
    """202 job ``frame.to_solid``: STEP of the frame → Geometry + new study version with it."""
    from app.design.models.graph import DesignGraph
    from app.extensions import db
    from app.jobs import enqueue
    g = db.session.get(DesignGraph, graph_id)
    if g is None:
        return jsonify({'error': 'Estudio no encontrado'}), 404
    props = next((n.properties or {} for n in g.nodes if n.node_type == 'GEOMETRY'), {})
    if props.get('shape') != 'frame':
        return jsonify({'error': 'El estudio no es un pórtico.'}), 422
    body = request.get_json(silent=True) or {}
    ms = body.get('mesh_size_mm')
    if ms not in (None, '') and float(ms) <= 0:
        return jsonify({'error': 'El tamaño de elemento debe ser > 0.'}), 422
    job = enqueue('frame.to_solid', {'graph_id': str(graph_id), 'settings': {'mesh_size_mm': ms,
                                                                          'note': body.get('note')}})
    return jsonify({'job_id': str(job.id)}), 202
