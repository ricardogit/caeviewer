"""Frames (FASE 11.9), DB side: section catalog for the UI and the «paso a sólido» job."""
from __future__ import annotations

import os
import tempfile

from app.design.services.fem import frame as fr

FRAME_KEYS = ('frame_nodes', 'frame_members', 'frame_sections', 'frame_superelements', 'n_div')


def section_row(spec: dict, name: str | None = None, rho: float = 7850.0) -> dict:
    p = fr.section(spec)
    return {'name': name or p.get('name') or p['type'], 'type': p['type'], 'A_cm2': p['A'] * 1e4,
            'Iy_cm4': p['Iy'] * 1e8, 'Iz_cm4': p['Iz'] * 1e8, 'J_cm4': p['J'] * 1e8,
            'Asy_cm2': p['Asy'] * 1e4, 'Asz_cm2': p['Asz'] * 1e4, 'mass_kg_m': p['A'] * rho,
            'Wy_cm3': p['Iy'] / p['cz'] * 1e6, 'Wz_cm3': p['Iz'] / p['cy'] * 1e6,
            'outline_mm': [(loop * 1000.0).round(3).tolist() for loop in p['outline']]}


def catalog() -> list:
    rows = []
    for name, (h, b, tw, tf, r) in fr.CATALOG.items():
        row = section_row({'type': 'catalog', 'name': name})
        row.update({'h_mm': h, 'b_mm': b, 'tw_mm': tw, 'tf_mm': tf, 'r_mm': r})
        rows.append(row)
    return rows


def to_solid(graph_id: str, settings: dict, progress=None) -> dict:
    """Frame study → STEP (Gmsh OCC) → Geometry (+ geometry.import job) → new study version whose GEOMETRY is that
    CAD part (T10, ``mesh_size_mm``). Supports / loads keep their nodes but need faces on the solid."""
    from werkzeug.datastructures import FileStorage

    from app.design.models.graph import DesignNode
    from app.design.services.fem.cad_mesh import _gmsh_lock
    from app.design.services.fem.frame_solid import build
    from app.design.services.graph_service import create_version
    from app.design.services.graph_to_solver_spec import graph_to_solver_spec
    from app.extensions import db
    from app.geometry.api import _enqueue_import
    from app.geometry.models import Geometry
    from app.geometry.storage import data_dir, store_step_upload
    import uuid
    spec = graph_to_solver_spec(graph_id)
    if spec.get('mesh_source') != 'frame':
        raise ValueError('El estudio no es un pórtico (GEOMETRY con forma «frame»).')
    if progress:
        progress(10, 'generando el sólido (Gmsh OCC)')
    tmp_dir = data_dir() / 'geometry' / 'tmp'
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=tmp_dir, suffix='.step')
    os.close(fd)
    try:
        with _gmsh_lock:
            rep = build(spec['frame'], spec.get('material'), path)
        if progress:
            progress(60, 'registrando la geometría')
        with open(path, 'rb') as fh:
            rel, sha, size = store_step_upload(FileStorage(stream=fh, filename='portico.step'))
    finally:
        if os.path.exists(path):
            os.unlink(path)
    from app.design.models.graph import DesignGraph
    g = db.session.get(DesignGraph, graph_id)
    geo = Geometry(lineage_id=uuid.uuid4(), version=1, project_id=g.project_id, name=f'{g.name} (sólido)',
                   original_filename='portico.step', file_uri=rel, sha256=sha, size_bytes=size, units='mm',
                   status='pending', meta={'source': 'frame', 'graph_id': str(graph_id)})
    db.session.add(geo)
    db.session.flush()
    job = _enqueue_import(geo)
    if progress:
        progress(80, 'nueva versión del estudio')
    new = create_version(graph_id, note=settings.get('note') or 'Paso a sólido del pórtico')
    nodes = DesignNode.query.filter_by(graph_id=new.id).all()
    for n in nodes:
        p = dict(n.properties or {})
        if n.node_type == 'GEOMETRY' and p.get('shape') == 'frame':
            p = {k: v for k, v in p.items() if k not in FRAME_KEYS and k != 'shape'}
            p.update({'geometry_id': str(geo.id), 'element_order': 2, 'frame_origin': {
                k: (n.properties or {}).get(k) for k in FRAME_KEYS if (n.properties or {}).get(k) is not None}})
            if settings.get('mesh_size_mm'):
                p['mesh_size_mm'] = float(settings['mesh_size_mm'])
        elif n.node_type in ('BC', 'LOAD') and (p.get('frame_nodes') or p.get('members')):
            p['frame_nodes_origin'] = p.pop('frame_nodes', None)
            p.pop('members', None)
            p['entity_ids'] = []
            if p.get('load_type') == 'line_load':        # no line loads on a solid: a force on faces
                p['load_type'] = 'force'
        else:
            continue
        n.properties = p
    db.session.commit()
    return {'geometry_id': str(geo.id), 'import_job_id': str(job.id), 'graph_id': str(new.id),
            'version': new.version, 'volume_m3': rep['volume_m3'], 'n_members': rep['n_members'],
            'message': 'Nueva versión con el pórtico como sólido CAD: asigna las caras de apoyos y cargas.'}
