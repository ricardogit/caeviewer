"""Study templates and batches (FASE 11.10).

**Template** = a snapshot of a study: its nodes (properties, labels, positions) and edges with node ids replaced by
the creation order (``n<i>``), the declared **parameters** (exploration candidates of the source study, ids
``n<i>:<path>``, with label / unit / default / optional range) and the CAD face **slots**: every list of persistent
face ids in a node's properties (BC / LOAD / CONNECTOR ``entity_ids``, ``slave_entity_ids``, ``entity_ids_b``,
``shell_face_ids``, morph handles / anchors / constraints, as-built datums…; found by walking the properties) with the
**signatures** of those faces and the source part's bounding box, so the template can be applied to another part.

**Instantiate** (``instantiate``): new study (version 1 of a new tree) with the template's nodes / edges, the GEOMETRY
pointed at the target geometry, every slot remapped by ``facematch`` (bbox-relative position, normal, type, area,
radius; ``face_map`` {slot id: [entity ids]} overrides a slot), and the parameter values written into the nodes
(input schema, mode save). A slot that does not map unambiguously → ``TemplateError`` with the match report (nothing
created) unless it is given in ``face_map``. Parametric templates (no CAD) just copy + set values.

**Batch** (``run_batch``): one item per variant {label, geometry_id?, values?, face_map?} → instantiate + run (the plain
run of the solver, same checks: input schema, compatibility matrix, tier). Items that cannot be built are recorded with
their error and the others still run. ``refresh`` reads the runs' state and, once done, their metrics (max |u|, σvM,
mass, safety factor, f1: the exploration's ``metrics_from_rd``).
"""
from __future__ import annotations

import copy
import re
import uuid

from . import facematch

TEMPLATE_VERSION = 1
ID_KEY = re.compile(r'(entity_ids(_b)?|_entity_ids|_face_ids|_anchor_ids)$')
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
MAX_BATCH = 50


class TemplateError(ValueError):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details or {}


# ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────────────
def find_slots(props, path=()) -> list:
    """[(path tuple, [entity ids])] of every face-id list in a node's properties."""
    out = []
    if isinstance(props, dict):
        for k, v in props.items():
            if isinstance(v, list) and ID_KEY.search(str(k)) and v and all(
                    isinstance(x, str) and UUID_RE.match(x) for x in v):
                out.append(((*path, k), list(v)))
            elif isinstance(v, (dict, list)):
                out += find_slots(v, (*path, k))
    elif isinstance(props, list):
        for i, v in enumerate(props):
            if isinstance(v, (dict, list)):
                out += find_slots(v, (*path, i))
    return out


def set_path(obj, path, value):
    for p in path[:-1]:
        obj = obj[p]
    obj[path[-1]] = value


def _ordered_nodes(graph_id):
    from app.design.models.graph import DesignNode
    return DesignNode.query.filter_by(graph_id=graph_id).order_by(DesignNode.created_at, DesignNode.id).all()


def _geometry_node(nodes):
    for n in nodes:
        if n.node_type == 'GEOMETRY' and (n.properties or {}).get('geometry_id'):
            return n
    return None


def face_signatures(geometry_id) -> tuple[list, list, dict]:
    """(signatures in face-index order, entity ids, geometry info) of a ready geometry."""
    from app.extensions import db
    from app.geometry.models import Geometry, GeometryEntity
    geo = db.session.get(Geometry, geometry_id)
    if geo is None:
        raise TemplateError(f'La geometría {geometry_id} no existe.')
    if geo.status != 'ready':
        raise TemplateError(f'La geometría «{geo.name}» v{geo.version} no está lista ({geo.status}).')
    ents = (GeometryEntity.query.filter_by(geometry_id=geo.id, entity_type='face')
            .order_by(GeometryEntity.entity_index).all())
    sigs = [{**e.as_signature(), 'name': e.name} for e in ents]
    return sigs, [str(e.id) for e in ents], {'id': str(geo.id), 'name': geo.name, 'version': geo.version,
                                             'bbox': geo.bbox, 'n_faces': len(ents)}


def _entity_signatures(ids) -> dict:
    from app.geometry.models import GeometryEntity
    rows = GeometryEntity.query.filter(GeometryEntity.id.in_([uuid.UUID(i) for i in ids])).all()
    return {str(r.id): {**r.as_signature(), 'name': r.name} for r in rows}


def _slot_label(node, path):
    return f"{node.label} · {'.'.join(str(p) for p in path)}"


# ── templates ───────────────────────────────────────────────────────────────────────────────────────────────────
def create_template(graph_id, name: str, description: str = '', parameters: list | None = None):
    """Snapshot the study ``graph_id`` as a template. ``parameters`` [{id '<node_id>:<path>', range?, label?}]."""
    from app.extensions import db
    from app.design.models.graph import DesignEdge, DesignGraph
    from app.design.models.templates import StudyTemplate
    from app.design.services.explore.params import candidates
    g = db.session.get(DesignGraph, graph_id)
    if g is None:
        raise TemplateError('Estudio no encontrado.')
    if not name:
        raise TemplateError('La plantilla necesita un nombre.')
    nodes = _ordered_nodes(g.id)
    if not nodes:
        raise TemplateError('El estudio está vacío.')
    index = {str(n.id): i for i, n in enumerate(nodes)}
    geo_node = _geometry_node(nodes)
    slots, src_bbox = [], None
    if geo_node is not None:
        from app.extensions import db as _db
        from app.geometry.models import Geometry
        geo = _db.session.get(Geometry, geo_node.properties['geometry_id'])
        src_bbox = geo.bbox if geo else None
        for i, n in enumerate(nodes):
            for path, ids in find_slots(n.properties or {}):
                sig = _entity_signatures(ids)
                missing = [x for x in ids if x not in sig]
                if missing:
                    raise TemplateError(f'«{_slot_label(n, path)}»: {len(missing)} cara(s) no existen.')
                slots.append({'id': f'n{i}:' + '.'.join(str(p) for p in path), 'node': i, 'path': list(path),
                              'label': _slot_label(n, path), 'faces': [sig[x] for x in ids]})
    cand = {c['id']: c for c in candidates(g.id)}
    params = []
    for p in parameters or []:
        c = cand.get(p.get('id'))
        if c is None:
            raise TemplateError(f"Parámetro desconocido o sin valor en el estudio: {p.get('id')}")
        tid = f"n{index[c['node_id']]}:{c['key']}"
        params.append({'id': tid, 'label': p.get('label') or f"{c['node_label']} · {c['label']}", 'unit': c['unit'],
                       'display_unit': c['display_unit'], 'display_scale': c['display_scale'],
                       'default': c['nominal'], 'integer': c['integer'], 'bounds': c['bounds'],
                       **({'range': [float(v) for v in p['range']]} if p.get('range') else {})})
    edges = DesignEdge.query.filter_by(graph_id=g.id).order_by(DesignEdge.created_at, DesignEdge.id).all()
    body = {'nodes': [{'node_type': n.node_type, 'label': n.label, 'level': n.level,
                       'properties': copy.deepcopy(n.properties or {}), 'pos_x': n.pos_x, 'pos_y': n.pos_y}
                      for n in nodes],
            'edges': [{'source': index[str(e.source_id)], 'target': index[str(e.target_id)], 'edge_type': e.edge_type,
                       'weight': e.weight, 'properties': dict(e.properties or {})} for e in edges],
            'tier': g.tier}
    t = StudyTemplate(name=name, description=description or '', kind='cad' if geo_node is not None else 'parametric',
                      source_graph_id=g.id, project_id=g.project_id, body=body, parameters=params, slots=slots,
                      meta={'source_bbox': src_bbox, 'template_version': TEMPLATE_VERSION,
                            'source_name': g.name, 'source_version': g.version,
                            'source_geometry_id': (geo_node.properties or {}).get('geometry_id') if geo_node else None})
    db.session.add(t)
    db.session.commit()
    return t


def template_dict(t, full: bool = False) -> dict:
    d = {'id': str(t.id), 'name': t.name, 'description': t.description, 'kind': t.kind,
         'source_graph_id': str(t.source_graph_id) if t.source_graph_id else None,
         'created_at': t.created_at.isoformat() if t.created_at else None, 'parameters': t.parameters or [],
         'slots': [{k: s[k] for k in ('id', 'node', 'path', 'label')} | {'n_faces': len(s['faces'])}
                   for s in t.slots or []],
         'n_nodes': len((t.body or {}).get('nodes') or []),
         'node_types': sorted({n['node_type'] for n in (t.body or {}).get('nodes') or []}),
         'meta': {k: v for k, v in (t.meta or {}).items() if k != 'source_bbox'}}
    if full:
        d['body'] = t.body
    return d


def get_template(template_id):
    from app.extensions import db
    from app.design.models.templates import StudyTemplate
    try:
        t = db.session.get(StudyTemplate, uuid.UUID(str(template_id)))
    except ValueError:
        t = None
    if t is None:
        raise TemplateError('Plantilla no encontrada.')
    return t


def match_geometry(t, geometry_id, face_map: dict | None = None) -> dict:
    """Map every slot of a CAD template onto ``geometry_id``: {ok, slots [{id, label, ok, confidence, ambiguous,
    entity_ids, faces (target index + name)}], geometry}."""
    if t.kind != 'cad':
        raise TemplateError('La plantilla no es de geometría CAD.')
    sigs, ids, info = face_signatures(geometry_id)
    src_bbox = (t.meta or {}).get('source_bbox')
    if not src_bbox or not info['bbox']:
        raise TemplateError('Falta la caja envolvente de la pieza de origen o de la nueva.')
    face_map = face_map or {}
    res = facematch.match(t.slots or [], src_bbox, sigs, info['bbox'])
    out = []
    for s, m in zip(t.slots or [], res):
        given = face_map.get(s['id'])
        if given:
            bad = [x for x in given if x not in ids]
            if bad:
                raise TemplateError(f"«{s['label']}»: caras indicadas que no son de la nueva pieza.")
            out.append({'id': s['id'], 'label': s['label'], 'ok': True, 'given': True, 'confidence': 1.0,
                        'ambiguous': False, 'entity_ids': list(given),
                        'faces': [ids.index(x) + 1 for x in given]})
            continue
        out.append({'id': s['id'], 'label': s['label'], 'ok': m['ok'], 'given': False,
                    'confidence': m['confidence'], 'ambiguous': m['ambiguous'], 'error': m.get('error'),
                    'entity_ids': [ids[j] for j in m['targets']],
                    'faces': [j + 1 for j in m['targets']]})
    return {'ok': all(s['ok'] for s in out), 'slots': out, 'geometry': info}


def instantiate(t, geometry_id=None, values: dict | None = None, name: str | None = None,
                face_map: dict | None = None, project_id=None):
    """New study from the template. Returns (graph, report)."""
    from app.extensions import db
    from app.design.models.graph import DesignEdge, DesignGraph, DesignNode
    from app.design.services.explore.params import overrides_for
    from app.design.services.graph_service import DesignGraphService
    from app.design.services.inputs.schema import message, validate
    from datetime import datetime, timedelta
    body = t.body or {}
    nodes = copy.deepcopy(body.get('nodes') or [])
    report = {'template_id': str(t.id), 'values': {}, 'slots': []}
    if t.kind == 'cad':
        if geometry_id is None:
            geometry_id = (t.meta or {}).get('source_geometry_id')
        m = match_geometry(t, geometry_id, face_map)
        report['slots'] = m['slots']
        report['geometry'] = m['geometry']
        if not m['ok']:
            bad = [s['label'] for s in m['slots'] if not s['ok']]
            raise TemplateError('Caras sin asignar con seguridad en la nueva pieza: ' + '; '.join(bad) +
                                '. Indícalas a mano (face_map).', {'match': m})
        for n in nodes:
            if n['node_type'] == 'GEOMETRY' and n['properties'].get('geometry_id'):
                n['properties']['geometry_id'] = str(geometry_id)
                for k in ('as_built_scan_id',):          # scans belong to the source part
                    n['properties'].pop(k, None)
        slot_def = {s['id']: s for s in t.slots or []}
        for s in m['slots']:
            d = slot_def[s['id']]
            set_path(nodes[d['node']]['properties'], d['path'], s['entity_ids'])
    elif geometry_id is not None:
        raise TemplateError('La plantilla es paramétrica: no se aplica sobre una geometría CAD.')
    pdef = {p['id']: p for p in t.parameters or []}
    vals = {}
    for pid, x in (values or {}).items():
        if pid not in pdef:
            raise TemplateError(f'Parámetro desconocido en la plantilla: {pid}')
        try:
            vals[pid] = float(x)
        except (TypeError, ValueError):
            raise TemplateError(f"«{pdef[pid]['label']}»: el valor no es un número.") from None
        if pdef[pid].get('integer'):
            vals[pid] = float(round(vals[pid]))
        rng = pdef[pid].get('range')
        if rng and not (float(rng[0]) <= vals[pid] <= float(rng[1])):
            raise TemplateError(f"«{pdef[pid]['label']}»: {vals[pid]:g} fuera del rango de la plantilla "
                                f"[{float(rng[0]):g}, {float(rng[1]):g}].")
    if vals:
        props = {f'n{i}': n['properties'] for i, n in enumerate(nodes)}
        ov = overrides_for(None, vals, props)
        for key, upd in ov.items():
            nodes[int(key[1:])]['properties'].update(upd)
        report['values'] = vals
    errs = []
    for n in nodes:
        e = validate(n['node_type'], n['properties'], mode='save')
        if e:
            errs.append(message(e, n['label']))
    if errs:
        raise TemplateError('Valores no válidos: ' + ' '.join(errs), {'issues': errs})
    g = DesignGraph(id=uuid.uuid4(), name=name or t.name, description=f'Desde la plantilla «{t.name}»',
                    version=1, tier=body.get('tier') or 1, status='draft', project_id=project_id or t.project_id,
                    meta={'template': {'id': str(t.id), 'name': t.name, 'values': vals,
                                       'geometry_id': str(geometry_id) if geometry_id else None,
                                       'slots': [{k: s[k] for k in ('id', 'confidence', 'given', 'faces')}
                                                 for s in report['slots']]}})
    db.session.add(g)
    db.session.flush()
    t0 = datetime.utcnow()
    ids = []
    for i, n in enumerate(nodes):
        nn = DesignNode(id=uuid.uuid4(), graph_id=g.id, node_type=n['node_type'], label=n['label'],
                        level=n.get('level'), properties=n['properties'], pos_x=n.get('pos_x'),
                        pos_y=n.get('pos_y'), created_at=t0 + timedelta(microseconds=i))
        db.session.add(nn)
        ids.append(nn.id)
    for i, e in enumerate(body.get('edges') or []):
        db.session.add(DesignEdge(id=uuid.uuid4(), graph_id=g.id, source_id=ids[e['source']],
                                  target_id=ids[e['target']], edge_type=e['edge_type'], weight=e.get('weight'),
                                  properties=e.get('properties') or {},
                                  created_at=t0 + timedelta(microseconds=len(nodes) + i)))
    db.session.flush()
    g.hash = DesignGraphService().compute_graph_hash(str(g.id))
    db.session.commit()
    return g, report


# ── batches ─────────────────────────────────────────────────────────────────────────────────────────────────────
def _launch(graph):
    """The plain run of the solver (same checks as POST /solver/<graph>/run). Returns (run, error)."""
    from app.design.api.solver_routes import _create_and_enqueue, prepare_spec
    spec, err = prepare_spec(str(graph.id), {}, full_kernel=True)
    if err:
        resp, code = err
        body = resp.get_json(silent=True) or {}
        return None, {'code': code, 'error': body.get('error') or body.get('message') or str(body)[:300],
                      'detail': body}
    spec = dict(spec)
    spec['graph_id'] = str(graph.id)
    run, _ = _create_and_enqueue(graph, spec, purpose='run')
    return run, None


def run_batch(t, items: list, name: str | None = None, launch: bool = True):
    from app.extensions import db
    from app.design.models.templates import StudyBatch
    if not items:
        raise TemplateError('El lote no tiene variantes.')
    if len(items) > MAX_BATCH:
        raise TemplateError(f'Como mucho {MAX_BATCH} variantes por lote.')
    b = StudyBatch(template_id=t.id, name=name or f'Lote · {t.name}', status='running', items=[],
                   settings={'launch': bool(launch)})
    db.session.add(b)
    db.session.commit()
    out = []
    for k, it in enumerate(items):
        label = str(it.get('label') or f'Variante {k + 1}')
        rec = {'label': label, 'geometry_id': it.get('geometry_id'), 'values': it.get('values') or {},
               'status': 'created'}
        try:
            g, rep = instantiate(t, it.get('geometry_id'), it.get('values'), name=f'{b.name} · {label}',
                                 face_map=it.get('face_map'))
            rec.update(graph_id=str(g.id), slots=[{k2: s[k2] for k2 in ('id', 'label', 'confidence', 'given')}
                                                   for s in rep['slots']])
            g.meta = {**(g.meta or {}), 'batch': {'id': str(b.id), 'label': label}}
            db.session.commit()
            if launch:
                run, err = _launch(g)
                if err:
                    rec.update(status='rejected', error=err['error'], code=err['code'])
                else:
                    rec.update(status='queued', run_id=str(run.id), hash=run.hash)
        except TemplateError as e:
            db.session.rollback()
            rec.update(status='mapping_failed' if (e.details or {}).get('match') else 'invalid', error=str(e),
                       match=(e.details or {}).get('match'))
        except Exception as e:                                     # noqa: BLE001 — recorded per item
            db.session.rollback()
            rec.update(status='invalid', error=str(e)[:500])
        out.append(rec)
    b.items = out
    b.status = 'running' if any(r['status'] == 'queued' for r in out) else 'done'
    db.session.commit()
    return b


FINAL = ('done', 'failed', 'rejected', 'mapping_failed', 'invalid', 'cancelled', 'created')


def refresh(b) -> dict:
    """Update run states / metrics of a batch; returns its dict."""
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    items = copy.deepcopy(b.items or [])
    changed = False
    for rec in items:
        if not rec.get('run_id') or rec.get('status') in ('done', 'failed'):
            continue
        run = db.session.get(SimulationRun, uuid.UUID(rec['run_id']))
        if run is None:
            continue
        st = run.status
        if st in ('completed', 'done'):
            rec['status'] = 'done'
            rec['metrics'] = run_metrics(run)
            changed = True
        elif st in ('failed', 'error', 'cancelled'):
            rec['status'] = 'failed'
            err = (run.mesh_stats or {}).get('error')
            if not err:
                from app.jobs.models import Job
                job = Job.query.filter_by(simulation_run_id=run.id).order_by(Job.created_at.desc()).first()
                err = job.error if job else None
            rec['error'] = err or st
            changed = True
        elif rec['status'] != st:
            rec['status'] = 'running' if st == 'running' else 'queued'
            changed = True
    status = 'done' if all(r['status'] in FINAL for r in items) else 'running'
    if changed or status != b.status:
        b.items = items
        b.status = status
        db.session.commit()
    return batch_dict(b)


def run_metrics(run) -> dict:
    from app.design.services.explore.evaluators import metrics_from_rd, point_limit
    from app.design.services.post.data import RunData, run_path
    summary = run.summary or {}
    try:
        rd = RunData(run_path(run))
    except Exception:                                              # noqa: BLE001
        return {'wall_time_s': summary.get('wall_time_s')}
    spec = run.solver_config or {}
    mat = spec.get('material') or {}
    try:
        return metrics_from_rd(rd, summary, mat.get('rho'), point_limit(str(run.graph_id), spec, None))
    except Exception:                                              # noqa: BLE001
        return {'max_u_mm': summary.get('max_displacement_mm'), 'max_vm_mpa': summary.get('max_von_mises_mpa')}


def batch_dict(b) -> dict:
    items = b.items or []
    counts = {}
    for r in items:
        counts[r['status']] = counts.get(r['status'], 0) + 1
    return {'id': str(b.id), 'name': b.name, 'status': b.status,
            'template_id': str(b.template_id) if b.template_id else None,
            'created_at': b.created_at.isoformat() if b.created_at else None, 'counts': counts, 'items': items}
