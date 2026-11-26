"""Digital twin service (FASE 11.6, DB): scan storage, the deviation job and the «as built» study version.

Scan files are content-addressed under DATA_DIR/twin/files/<sha[:2]>/<sha><ext>; points (m) under
DATA_DIR/twin/<id>/points.npz (URIs relative to DATA_DIR). Same sha + units + study → deduplicated.
The deviation is measured in the worker (job ``twin.deviation``: the study mesh may need Gmsh) on the **nominal**
study (no as-built), and stored in ``scan.summary['deviation']`` with face labels of CAD faces."""
from __future__ import annotations

import hashlib
import io
import time
import uuid
from pathlib import Path

import numpy as np
from flask import current_app

from app.extensions import db
from app.design.models.twin import TwinScan
from app.design.services.twin import asbuilt, readers

SETTING_KEYS = ('datum_faces', 'landmarks', 'trim', 'tolerance', 'max_distance', 'radius')
POINTS_PREVIEW = 20_000


class TwinServiceError(ValueError):
    pass


def data_dir() -> Path:
    return Path(current_app.config['DATA_DIR'])


def _write(rel: str, data: bytes) -> str:
    p = data_dir() / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return rel.replace('\\', '/')


def import_scan(file_storage, graph_id, units: str = 'mm', name: str | None = None) -> tuple[TwinScan, bool]:
    data = file_storage.read()
    filename = file_storage.filename or 'scan'
    sha = hashlib.sha256(data).hexdigest()
    gid = uuid.UUID(str(graph_id)) if graph_id else None
    old = TwinScan.query.filter_by(sha256=sha, units=units, graph_id=gid).first()
    if old is not None:
        return old, False
    try:
        scan = readers.read_scan(data, filename, units)
    except readers.ScanReadError as e:
        raise TwinServiceError(str(e)) from e
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'bin'
    rel = _write(f'twin/files/{sha[:2]}/{sha}.{ext}', data)
    sid = uuid.uuid4()
    buf = io.BytesIO()
    np.savez(buf, points=scan['points'], **({'normals': scan['normals']} if scan['normals'] is not None else {}))
    prel = _write(f'twin/{sid}/points.npz', buf.getvalue())
    row = TwinScan(id=sid, graph_id=gid, name=(name or filename.rsplit('.', 1)[0])[:255], fmt=scan['kind'],
                   original_filename=filename[:500], units=units, sha256=sha, size_bytes=len(data),
                   n_points=scan['n_points'], bbox=scan['bbox_m'], file_uri=rel, points_uri=prel,
                   summary={'has_triangles': scan['triangles'] is not None})
    db.session.add(row)
    db.session.commit()
    return row, True


def points(scan: TwinScan) -> np.ndarray:
    with np.load(data_dir() / scan.points_uri) as z:
        return np.asarray(z['points'], float)


def preview(scan: TwinScan, n: int = POINTS_PREVIEW) -> np.ndarray:
    P = points(scan)
    return P[asbuilt._subsample(P, n, 3)]


def references(scan: TwinScan) -> list:
    """Study nodes that use the scan (delete → 409)."""
    from app.design.models.graph import DesignNode
    from sqlalchemy import String, cast
    rows = DesignNode.query.filter(DesignNode.node_type == 'GEOMETRY',
                                   cast(DesignNode.properties['as_built_scan_id'], String) == f'"{scan.id}"').all()
    return [{'graph_id': str(r.graph_id), 'node_id': str(r.id), 'label': r.label} for r in rows]


def delete(scan: TwinScan) -> None:
    import shutil
    shutil.rmtree(data_dir() / 'twin' / str(scan.id), ignore_errors=True)
    if TwinScan.query.filter(TwinScan.sha256 == scan.sha256, TwinScan.id != scan.id).count() == 0:
        (data_dir() / scan.file_uri).unlink(missing_ok=True)
    db.session.delete(scan)
    db.session.commit()


def settings_from(body: dict, ctx_graph_id) -> dict:
    """API body (mm, CAD face ids) → as_built settings (m, face set names) through the graph mapping."""
    from app.design.models.graph import DesignNode
    from app.design.services.graph_to_solver_spec import graph_to_solver_spec
    geo = (DesignNode.query.filter_by(graph_id=ctx_graph_id, node_type='GEOMETRY')
           .order_by(DesignNode.created_at).first())
    if geo is None:
        raise TwinServiceError('El estudio no tiene nodo GEOMETRY.')
    props = {'as_built_scan_id': body['scan_id'], **{k: v for k, v in body.items() if k.startswith('as_built_')}}
    spec = graph_to_solver_spec(ctx_graph_id, overrides={str(geo.id): props})
    return spec.get('as_built') or {}


def nominal_spec(graph_id) -> dict:
    from app.design.services.graph_to_solver_spec import graph_to_solver_spec
    spec = graph_to_solver_spec(graph_id)
    spec.pop('as_built', None)
    spec.pop('compensation', None)
    return spec


def measure_deviation(scan_id, graph_id, settings: dict, progress=None) -> dict:
    """Job body: nominal study mesh → alignment + deviation → ``scan.summary['deviation']``."""
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.traceability.hasher import mesh_hash
    scan = db.session.get(TwinScan, uuid.UUID(str(scan_id)))
    if scan is None:
        raise TwinServiceError('El escaneo no existe.')
    t0 = time.perf_counter()
    spec = nominal_spec(graph_id)
    if progress:
        progress(10, 'malla nominal del estudio')
    mesh, _ = FEMKernel()._build_mesh(spec)
    if progress:
        progress(35, 'alineación del escaneo (ICP)')
    ab = {k: v for k, v in settings.items() if k in SETTING_KEYS + ('constraints', 'factor', 'nominal_faces')}
    surf, Q, dev, summ, (ids, u, dn) = asbuilt.measure(mesh, ab, points(scan))
    labels = {}
    if spec.get('mesh_source') == 'geometry':
        from app.design.services.post.service import _cad_labels
        labels = _cad_labels(spec['geometry_id'], dict(mesh.face_sets))
    for f in summ['faces']:
        lab = labels.get(f['face'])
        if lab:
            f.update(label=lab['label'], entity_id=lab['entity_id'])
    sel = asbuilt._subsample(Q, POINTS_PREVIEW, 4)
    rel = f'twin/{scan.id}/deviation.npz'
    buf = io.BytesIO()
    np.savez(buf, points=Q[sel], d=dev['d'][sel], inlier=dev['inlier'][sel])
    _write(rel, buf.getvalue())
    summ.update(graph_id=str(graph_id), mesh_hash=mesh_hash(mesh.nodes, mesh.elements), settings=_jsonable(ab),
                wall_time_s=time.perf_counter() - t0, measured_at=time.strftime('%Y-%m-%dT%H:%M:%S'))
    scan.summary = {**(scan.summary or {}), 'deviation': _jsonable(summ)}
    db.session.commit()
    if progress:
        progress(100, f'desviación medida: {summ["n_points"]:,} puntos, RMS alineación '
                      f'{(summ["alignment"]["rms_m"] or 0) * 1e3:.3f} mm', force=True)
    return {'scan_id': str(scan.id), 'faces': len(summ['faces']), 'p95_abs_mm': (summ['p95_abs_m'] or 0) * 1e3}


def _jsonable(x):
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, np.ndarray):
        return x.tolist()
    if isinstance(x, (np.floating, np.integer, np.bool_)):
        return x.item()
    return x


def create_as_built_version(graph_id, scan: TwinScan, props: dict, note: str = '') -> dict:
    """New study version whose GEOMETRY node uses the scan (``as_built_factor`` 1 = as built, −1 = compensated)."""
    from app.design.models.graph import DesignNode
    from app.design.services.graph_service import create_version
    factor = int(float(props.get('as_built_factor', 1) or 1))
    what = 'tal como se fabricó' if factor == 1 else 'forma compensada (espejo de la desviación)'
    g = create_version(graph_id, note=note or f'Geometría {what}: escaneo «{scan.name}»')
    geo = (DesignNode.query.filter_by(graph_id=g.id, node_type='GEOMETRY')
           .order_by(DesignNode.created_at).first())
    if geo is None:
        raise TwinServiceError('El estudio no tiene nodo GEOMETRY.')
    geo.properties = {**(geo.properties or {}), **props, 'as_built_scan_id': str(scan.id),
                      'as_built_factor': factor}
    db.session.commit()
    return {'id': str(g.id), 'version': g.version, 'name': g.name, 'parent_id': str(g.parent_id),
            'note': (g.meta or {}).get('version_note')}
