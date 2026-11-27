"""/api/design/templates — study templates, face mapping onto other parts and batches (FASE 11.10)."""
from flask import Blueprint, jsonify, request

from app.design.services.templates import service as ts
from app.design.services.templates.service import TemplateError

bp = Blueprint('design_templates', __name__)


def _err(e: TemplateError, code: int = 422):
    return jsonify({'error': str(e), **(e.details or {})}), code


@bp.route('/', methods=['GET'])
def list_templates():
    from app.design.models.templates import StudyTemplate
    q = StudyTemplate.query
    if request.args.get('graph_id'):
        q = q.filter_by(source_graph_id=request.args['graph_id'])
    return jsonify({'templates': [ts.template_dict(t) for t in q.order_by(StudyTemplate.created_at.desc()).all()]})


@bp.route('/', methods=['POST'])
def create():
    """{graph_id, name, description?, parameters [{id '<node_id>:<path>', range?, label?}]} → 201."""
    b = request.get_json(silent=True) or {}
    if not b.get('graph_id'):
        return jsonify({'error': 'Falta graph_id.'}), 422
    try:
        t = ts.create_template(b['graph_id'], (b.get('name') or '').strip(), b.get('description') or '',
                               b.get('parameters') or [])
    except TemplateError as e:
        return _err(e, 404 if 'no encontrado' in str(e) else 422)
    return jsonify(ts.template_dict(t)), 201


@bp.route('/<uuid:template_id>', methods=['GET'])
def get(template_id):
    try:
        return jsonify(ts.template_dict(ts.get_template(template_id), full=request.args.get('full') == '1'))
    except TemplateError as e:
        return _err(e, 404)


@bp.route('/<uuid:template_id>', methods=['DELETE'])
def delete(template_id):
    from app.extensions import db
    try:
        t = ts.get_template(template_id)
    except TemplateError as e:
        return _err(e, 404)
    db.session.delete(t)
    db.session.commit()
    return jsonify({'deleted': str(template_id)})


@bp.route('/<uuid:template_id>/match', methods=['POST'])
def match(template_id):
    """{geometry_id, face_map?} → slot-by-slot mapping onto that part (nothing created)."""
    b = request.get_json(silent=True) or {}
    try:
        t = ts.get_template(template_id)
        if not b.get('geometry_id'):
            return jsonify({'error': 'Falta geometry_id.'}), 422
        return jsonify(ts.match_geometry(t, b['geometry_id'], b.get('face_map')))
    except TemplateError as e:
        return _err(e, 404 if 'no encontrada' in str(e) else 422)


@bp.route('/<uuid:template_id>/instantiate', methods=['POST'])
def instantiate(template_id):
    """{geometry_id?, values? {param id: value}, name?, face_map?, run?} → 201 {graph_id, report, run_id?}."""
    b = request.get_json(silent=True) or {}
    try:
        t = ts.get_template(template_id)
    except TemplateError as e:
        return _err(e, 404)
    try:
        g, rep = ts.instantiate(t, b.get('geometry_id'), b.get('values'), b.get('name'), b.get('face_map'))
    except TemplateError as e:
        return _err(e)
    out = {'graph_id': str(g.id), 'name': g.name, 'report': rep}
    if b.get('run'):
        run, err = ts._launch(g)
        out.update({'run_id': str(run.id)} if run else {'run_error': err})
    return jsonify(out), 201


@bp.route('/<uuid:template_id>/batch', methods=['POST'])
def batch(template_id):
    """{name?, items [{label, geometry_id?, values?, face_map?}], launch? (default true)} → 201 batch."""
    b = request.get_json(silent=True) or {}
    try:
        t = ts.get_template(template_id)
    except TemplateError as e:
        return _err(e, 404)
    try:
        bt = ts.run_batch(t, b.get('items') or [], b.get('name'), b.get('launch', True) is not False)
    except TemplateError as e:
        return _err(e)
    return jsonify(ts.batch_dict(bt)), 201


@bp.route('/batches', methods=['GET'])
def list_batches():
    from app.design.models.templates import StudyBatch
    q = StudyBatch.query
    if request.args.get('template_id'):
        q = q.filter_by(template_id=request.args['template_id'])
    return jsonify({'batches': [ts.batch_dict(b) for b in q.order_by(StudyBatch.created_at.desc()).limit(50)]})


@bp.route('/batches/<uuid:batch_id>', methods=['GET'])
def get_batch(batch_id):
    from app.extensions import db
    from app.design.models.templates import StudyBatch
    b = db.session.get(StudyBatch, batch_id)
    if b is None:
        return jsonify({'error': 'Lote no encontrado.'}), 404
    return jsonify(ts.refresh(b))
