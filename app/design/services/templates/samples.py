"""Sample CAD parts for templates / batches (FASE 11.10 tests and hito): Gmsh OCC plates with holes registered as
**ready** geometries without pythonOCC — the face signatures come from Gmsh itself (the same bridge the mesher uses,
so the mapping is the identity). Not used by the app at run time.
"""
from __future__ import annotations

import hashlib
import uuid
from pathlib import Path


def build_plate(path, L=200.0, W=60.0, T=10.0, holes=((100.0, 30.0, 10.0),)):
    """Plate [0, L] × [0, W] × [0, T] mm with through holes (x, y, d). Writes a BREP; caller holds no Gmsh session."""
    import gmsh
    from app.design.services.fem.cad_mesh import _gmsh_lock
    from app.geometry.gmsh_bridge import gmsh_session
    with _gmsh_lock, gmsh_session('plate'):
        occ = gmsh.model.occ
        box = occ.addBox(0, 0, 0, L, W, T)
        tools = [(3, occ.addCylinder(x, y, -1, 0, 0, T + 2, d / 2)) for x, y, d in holes]
        if tools:
            occ.cut([(3, box)], tools)
        occ.synchronize()
        gmsh.write(str(path))
    return str(path)


def signatures(brep_path) -> dict:
    """Face / solid signatures of a BREP with outward normals of planar faces and cylinder radii."""
    import gmsh
    import numpy as np
    from app.design.services.fem.cad_mesh import _gmsh_lock
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    with _gmsh_lock, gmsh_session('sig'):
        import_brep(brep_path)
        sig = gmsh_signatures()
        for s in sig['surfaces']:
            tag = s['index']
            lo, hi = gmsh.model.getParametrizationBounds(2, tag)
            uv = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2]
            if s['surface_type'] == 'plane':
                n = np.array(gmsh.model.getNormal(tag, uv))
                c = np.array(s['centroid'])
                if not _outside(tag, c, n):
                    n = -n
                s['normal'] = [float(v) for v in n / np.linalg.norm(n)]
            elif s['surface_type'] == 'cylinder':
                k = gmsh.model.getCurvature(2, tag, uv)
                s['radius'] = float(1.0 / abs(k[0])) if k and abs(k[0]) > 0 else None
    return sig


def _outside(tag, c, n, eps=1e-3):
    """True when c + eps·n is outside the solid (n points out)."""
    import gmsh
    vols = [v for _, v in gmsh.model.getEntities(3)]
    p = [float(c[i] + eps * n[i]) for i in range(3)]
    return not any(gmsh.model.isInside(3, v, p) for v in vols)


def register(brep_path, name: str, project_id=None):
    """Geometry row (status ready, brep under DATA_DIR/geometry/samples/) + one GeometryEntity per face / solid."""
    import shutil
    from app.extensions import db
    from app.geometry import storage
    from app.geometry.models import Geometry, GeometryEntity
    from app.geometry.signature import bbox_diagonal, digest_of, signature_hash
    raw = Path(brep_path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    rel = f'geometry/samples/{sha}.brep'
    dst = storage.data_dir() / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(brep_path, dst)
    sig = signatures(str(dst))
    bbox = [float(v) for v in sig['bbox']]
    g = Geometry(id=uuid.uuid4(), lineage_id=uuid.uuid4(), version=1, name=name, original_filename=f'{name}.brep',
                 file_uri=rel, sha256=sha, size_bytes=len(raw), units='mm', status='ready', brep_uri=rel,
                 bbox=bbox, scale=bbox_diagonal(bbox), n_faces=len(sig['surfaces']), n_solids=len(sig['volumes']),
                 is_assembly=len(sig['volumes']) > 1, project_id=project_id, meta={'sample': True})
    db.session.add(g)
    db.session.flush()
    hashes = []
    for s in sig['surfaces']:
        h = signature_hash({**s, 'normal': s.get('normal')})
        hashes.append(h)
        db.session.add(GeometryEntity(geometry_id=g.id, entity_type='face', entity_index=int(s['index']),
                                      solid_index=int(s.get('volume_tag') or 0), surface_type=s['surface_type'],
                                      measure=float(s['area']), centroid=[float(v) for v in s['centroid']],
                                      normal=s.get('normal'), radius=s.get('radius'),
                                      bbox=[float(v) for v in s['bbox']], sig_hash=h))
    for v in sig['volumes']:
        db.session.add(GeometryEntity(geometry_id=g.id, entity_type='solid', entity_index=int(v['index']),
                                      measure=float(v['area']), centroid=[float(x) for x in v['centroid']],
                                      bbox=[float(x) for x in v['bbox']],
                                      sig_hash=signature_hash({**v, 'surface_type': None})))
    g.digest = digest_of(hashes)
    db.session.commit()
    return g


def face_id(geometry_id, pick) -> list:
    """Entity ids of the faces for which ``pick(entity)`` is true."""
    from app.geometry.models import GeometryEntity
    rows = (GeometryEntity.query.filter_by(geometry_id=geometry_id, entity_type='face')
            .order_by(GeometryEntity.entity_index).all())
    return [str(r.id) for r in rows if pick(r)]
