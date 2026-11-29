"""'geometry.import' job — runs in the geometry worker (needs pythonOCC).

STEP → XDE shape (mm) → per-face/solid signatures → BREP → geometry_entities,
then, if the geometry has a parent version, signature remap parent → child.
OCC modules are imported inside the handler so registering it is OCC-free.
"""
import logging
import time
from collections import Counter

from app.jobs.handlers import handler, JobCancelled

logger = logging.getLogger(__name__)

# Version-to-version remap: pass 1 = Fase 1a defaults, pass 2 = relaxed on the remainder.
TIGHT = {}
LOOSE = {'pos_tol': 1e-3, 'measure_tol': 1e-2}


@handler('geometry.import', queue='geometry')
def geometry_import(ctx, payload):
    from app.extensions import db
    from app.geometry.models import Geometry
    from app.geometry.storage import abs_path

    geo = db.session.get(Geometry, payload['geometry_id'])
    if geo is None:
        raise RuntimeError(f"Geometry {payload['geometry_id']} not found")
    geo.status, geo.error = 'processing', None
    db.session.commit()
    try:
        result = _import(ctx, geo, abs_path(geo.file_uri))
        geo.status = 'ready'
        db.session.commit()
        return result
    except JobCancelled:
        db.session.rollback()
        geo.status, geo.error = 'failed', 'Importación cancelada'
        db.session.commit()
        raise
    except Exception as e:
        db.session.rollback()
        geo.status, geo.error = 'failed', f'{type(e).__name__}: {e}'[:2000]
        db.session.commit()
        raise


def _import(ctx, geo, step_path):
    from app.extensions import db
    from app.geometry.occ_import import read_step, compute_signatures, write_brep
    from app.geometry.signature import digest_of
    from app.geometry.storage import abs_path

    timings = {}
    t = time.perf_counter()
    ctx.progress(5, 'Leyendo STEP (XDE, mm)', force=True)
    shape = read_step(step_path)
    timings['read_s'] = round(time.perf_counter() - t, 3)
    ctx.check_cancel()

    t = time.perf_counter()
    ctx.progress(35, f'Calculando firmas de {shape.n_faces} caras', force=True)
    sigs = compute_signatures(shape)
    timings['signatures_s'] = round(time.perf_counter() - t, 3)
    ctx.check_cancel()

    ctx.progress(70, 'Escribiendo BREP', force=True)
    brep_rel = f'geometry/{geo.id}/shape.brep'
    dest = abs_path(brep_rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_brep(shape, dest)

    ctx.progress(75, 'Teselando caras para el visor', force=True)
    glb_rel, tess_meta = _write_view_glb(geo, shape, sigs)
    ctx.check_cancel()

    ctx.progress(85, 'Guardando entidades', force=True)
    stats = _upsert_entities(geo, sigs)
    new_digest = digest_of(f['hash'] for f in sigs['faces'])

    prev_digest = geo.digest
    geo.brep_uri = brep_rel
    geo.glb_uri = glb_rel
    geo.bbox = [round(v, 6) for v in sigs['bbox']]
    geo.scale = sigs['scale']
    geo.n_faces = len(sigs['faces'])
    geo.n_solids = len(sigs['solids'])
    geo.is_assembly = shape.is_assembly
    geo.digest = new_digest
    meta = dict(geo.meta or {})
    meta.update({
        'surface_types': dict(Counter(f['surface_type'] for f in sigs['faces'])),
        'n_free_shapes': shape.n_free_shapes,
        'n_named_faces': len(shape.face_names),
        'timings': timings,
        'entity_upsert': stats,
        'tessellation': tess_meta,
    })
    if prev_digest and prev_digest != new_digest:
        # Re-import of the same file must be deterministic; flag loudly if not.
        meta['digest_changed_on_reimport'] = {'previous': prev_digest, 'new': new_digest}
        logger.warning("Geometry %s: face digest changed on re-import", geo.id)
    geo.meta = meta
    db.session.flush()

    remap = None
    if geo.parent_id:
        ctx.progress(90, 'Emparejando caras con la versión anterior', force=True)
        remap = remap_from_parent(geo)
        meta = dict(geo.meta)
        if 'error' in remap:
            # Parent not ready (e.g. queued behind us): keep the previous links and summary.
            meta['remap_warning'] = remap['error']
        else:
            meta['remap'] = remap
            meta.pop('remap_warning', None)
        geo.meta = meta
    db.session.commit()
    ctx.progress(100, 'Geometría lista', force=True)
    return {'geometry_id': str(geo.id), 'n_faces': geo.n_faces, 'n_solids': geo.n_solids,
            'digest': new_digest, 'deterministic': prev_digest in (None, new_digest),
            'remap': {k: v for k, v in (remap or {}).items() if not isinstance(v, list)} or None,
            'timings': timings}


def _write_view_glb(geo, shape, sigs) -> tuple[str, dict]:
    """Per-face tessellation -> geometry/<id>/view.glb with the _FACE_ID vertex attribute."""
    from app.geometry.glb import write_glb
    from app.geometry.storage import abs_path
    from app.geometry.tessellate import tessellate

    tess = tessellate(shape, sigs['scale'])
    rel = f'geometry/{geo.id}/view.glb'
    info = write_glb(
        abs_path(rel), tess['positions'], tess['normals'], tess['face_ids'], tess['indices'],
        extras={'geometry_id': str(geo.id), 'units': 'mm', 'face_id_attribute': '_FACE_ID',
                'face_index_base': 1,
                'face_triangle_ranges': {str(k): v for k, v in tess['face_triangle_ranges'].items()}},
    )
    meta = {**info, 'linear_deflection_mm': tess['linear_deflection'],
            'angular_deflection_rad': tess['angular_deflection'], 'seconds': tess['seconds'],
            'missing_faces': tess['missing_faces']}
    if tess['missing_faces']:
        logger.warning("Geometry %s: %d face(s) without triangulation: %s", geo.id,
                       len(tess['missing_faces']), tess['missing_faces'][:20])
    return rel, meta


def _upsert_entities(geo, sigs) -> dict:
    """Insert/update rows keyed by (type, index) so entity UUIDs survive re-imports."""
    from app.extensions import db
    from app.geometry.models import GeometryEntity

    existing = {(e.entity_type, e.entity_index): e for e in geo.entities}
    seen = set()
    created = updated = 0
    for etype, items in (('face', sigs['faces']), ('solid', sigs['solids'])):
        for s in items:
            key = (etype, s['index'])
            seen.add(key)
            row = existing.get(key)
            if row is None:
                row = GeometryEntity(geometry_id=geo.id, entity_type=etype, entity_index=s['index'])
                db.session.add(row)
                created += 1
            else:
                updated += 1
            row.solid_index = s.get('solid') if etype == 'face' else None
            row.surface_type = s.get('surface_type')
            row.measure = s.get('area')
            row.centroid = s.get('centroid')
            row.normal = s.get('normal')
            row.radius = s.get('radius')
            row.bbox = s.get('bbox')
            row.sig_hash = s.get('hash')
            row.name = s.get('name')
    removed = 0
    for key, row in existing.items():
        if key not in seen:
            db.session.delete(row)
            removed += 1
    return {'created': created, 'updated': updated, 'removed': removed}


def remap_from_parent(geo) -> dict:
    """Link each face of ``geo`` to its match in the parent version (two-pass signature match).

    Ambiguous faces are left unmatched on purpose: never carry a BC onto the wrong face.
    """
    from app.extensions import db
    from app.geometry.models import Geometry, GeometryEntity
    from app.geometry.signature import match_signatures

    parent = db.session.get(Geometry, geo.parent_id)
    if parent is None or parent.status != 'ready':
        return {'error': 'La versión anterior no está lista; sin remapeo'}

    def faces(g):
        return (GeometryEntity.query.filter_by(geometry_id=g.id, entity_type='face')
                .order_by(GeometryEntity.entity_index).all())

    old, new = faces(parent), faces(geo)
    for e in new:
        e.parent_entity_id, e.match_kind = None, None
    scale = max(parent.scale or 0, geo.scale or 0) or 1.0

    remaining_old, remaining_new = list(range(len(old))), list(range(len(new)))
    counts = {'exact': 0, 'tight': 0, 'loose': 0}
    n_ambiguous = 0
    for label, tol in (('tight', TIGHT), ('loose', LOOSE)):
        if not remaining_old or not remaining_new:
            break
        a = [old[i].as_signature() for i in remaining_old]
        b = [new[j].as_signature() for j in remaining_new]
        m = match_signatures(a, b, scale, **tol)
        n_ambiguous = len(m['ambiguous'])
        used_a, used_b = set(), set()
        for ia, ib, _cost in m['pairs']:
            po, ne = old[remaining_old[ia]], new[remaining_new[ib]]
            kind = 'exact' if po.sig_hash == ne.sig_hash else label
            ne.parent_entity_id, ne.match_kind = po.id, kind
            counts[kind] += 1
            used_a.add(ia)
            used_b.add(ib)
        remaining_old = [x for k, x in enumerate(remaining_old) if k not in used_a]
        remaining_new = [x for k, x in enumerate(remaining_new) if k not in used_b]

    old_index = {o.id: o.entity_index for o in old}
    return {
        'parent_id': str(parent.id),
        'parent_version': parent.version,
        'matched_exact': counts['exact'],
        'matched_tight': counts['tight'],
        'matched_loose': counts['loose'],
        'index_preserved': sum(1 for e in new if e.parent_entity_id is not None
                               and old_index.get(e.parent_entity_id) == e.entity_index),
        'new_faces': [new[j].entity_index for j in remaining_new],
        'removed_parent_faces': [old[i].entity_index for i in remaining_old],
        'ambiguous_last_pass': n_ambiguous,
    }


@handler('geometry.writeback', queue='geometry')
def geometry_writeback(ctx, payload):
    """Deformed shape of a run (morph / as built / compensated) → STEP → new version of the run's geometry (faces
    linked to the source by index) → study version that uses it (``app.design.services.writeback``)."""
    import hashlib
    import tempfile
    from pathlib import Path
    from app.extensions import db
    from app.geometry import occ_morph as om
    from app.geometry.models import Geometry
    from app.geometry.storage import abs_path, data_dir
    from app.design.services import writeback as wb

    src = db.session.get(Geometry, payload['geometry_id'])
    if src is None or src.status != 'ready' or not src.brep_uri:
        raise RuntimeError('La geometría de origen no está lista')
    ctx.progress(5, 'Leyendo campos de desplazamiento', force=True)
    fields = wb.load_fields(abs_path(payload['fields']))
    brep = abs_path(src.brep_uri)
    ctx.progress(15, f'Deformando el B-rep ({len(fields)} caras con nodos)', force=True)
    shape, rep = om.deform_checked(brep, fields)
    ctx.check_cancel()
    ctx.progress(55, 'Midiendo la desviación respecto a la malla deformada', force=True)
    dev = om.deviation(shape, fields, rep['match'])
    v0, v1 = om.volume(om.read_brep(brep)), om.volume(shape)
    rep['match'] = {str(k): v for k, v in rep['match'].items()}
    summary = {'run_id': payload['run_id'], 'what': payload.get('what'), 'source_geometry_id': str(src.id),
               'report': rep, 'deviation': {k: v for k, v in dev.items() if k != 'faces'},
               'deviation_faces': {str(k): v for k, v in dev['faces'].items()},
               'volume_source_mm3': v0, 'volume_mm3': v1}

    ctx.progress(65, 'Escribiendo STEP', force=True)
    tmp_dir = data_dir() / 'geometry' / 'tmp'
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkstemp(dir=tmp_dir, suffix='.step')[1])
    om.write_step(shape, tmp)
    raw = tmp.read_bytes()
    tmp.unlink()
    sha = hashlib.sha256(raw).hexdigest()
    rel = f'geometry/files/{sha[:2]}/{sha}.step'
    dest = data_dir() / rel
    if not dest.exists():               # write, not rename: a Docker Desktop bind mount does not stat a renamed file
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)

    geo = Geometry.query.filter_by(lineage_id=src.lineage_id, sha256=sha, status='ready').first()
    reused = geo is not None
    if geo is None:
        latest = (Geometry.query.filter_by(lineage_id=src.lineage_id).order_by(Geometry.version.desc()).first())
        label = wb.WHAT_LABELS.get(payload.get('what'), 'forma deformada')
        geo = Geometry(lineage_id=src.lineage_id, version=latest.version + 1, parent_id=src.id,
                       project_id=src.project_id, name=src.name,
                       original_filename=f'{src.name} ({label}).step', file_uri=rel, sha256=sha,
                       size_bytes=len(raw), units='mm', status='processing',
                       meta={'writeback': summary})
        db.session.add(geo)
        db.session.flush()
        ctx.progress(70, 'Importando la nueva versión', force=True)
        _import(ctx, geo, dest)
        geo.status = 'ready'
        meta = dict(geo.meta or {})
        meta['remap'] = _link_by_index(geo, src, shape, rep['match'])
        meta['writeback'] = summary
        geo.meta = meta
        db.session.commit()
    ctx.progress(95, 'Creando la versión del estudio', force=True)
    study = None
    if payload.get('graph_id'):
        study = wb.create_study_version(payload['graph_id'], geo.id, payload.get('what'), payload['run_id'])
    ctx.progress(100, 'CAD actualizado', force=True)
    return {'geometry_id': str(geo.id), 'geometry_version': geo.version, 'reused': reused, 'study': study,
            'face_kinds': rep['face_kinds'], 'edge_kinds': rep['edge_kinds'],
            'deviation_max_mm': dev['max_mm'], 'deviation_rms_mm': dev['rms_mm'],
            'max_displacement_mm': rep['max_displacement_mm'], 'volume_source_mm3': v0, 'volume_mm3': v1,
            'max_tolerance_mm': rep['max_tolerance_mm'], 'seconds': rep['seconds']}


def _link_by_index(geo, src, shape, match) -> dict:
    """The deformed shape keeps the source topology (face i of the deformation = face i of the source); the STEP
    round trip may renumber, so each imported face is matched to the deformed face with the nearest centroid; the
    deformed face is the source entity whose mesh face set was matched to it (``match``: entity index → OCC index;
    sample geometries number their faces by Gmsh tag), else the entity with the same index."""
    import numpy as np
    from app.geometry.models import GeometryEntity
    from app.geometry.occ_import import ImportedGeometry, compute_signatures
    from app.geometry.occ_morph import _maps
    fmap = _maps(shape)[0]
    from OCC.Core.TopAbs import TopAbs_SOLID
    from OCC.Core.TopTools import TopTools_IndexedMapOfShape
    smap = TopTools_IndexedMapOfShape()
    from app.geometry.occ_import import _map_shapes
    _map_shapes(shape, TopAbs_SOLID, smap)
    sig = compute_signatures(ImportedGeometry(path='', shape=shape, face_map=fmap, solid_map=smap,
                                              is_assembly=False, n_free_shapes=1))
    C = np.array([f['centroid'] for f in sig['faces']])
    old = {e.entity_index: e for e in GeometryEntity.query.filter_by(geometry_id=src.id, entity_type='face')}
    new = GeometryEntity.query.filter_by(geometry_id=geo.id, entity_type='face').all()
    back = {int(ci): int(fi) for fi, ci in match.items()}
    linked, worst = 0, 0.0
    for e in new:
        d = np.linalg.norm(C - np.array(e.centroid), axis=1)
        k = int(np.argmin(d)) + 1
        k = back.get(k, k)
        worst = max(worst, float(d.min()))
        if k in old:
            e.parent_entity_id, e.match_kind = old[k].id, 'morph'
            linked += 1
    return {'parent_id': str(src.id), 'parent_version': src.version, 'writeback': True, 'linked': linked,
            'n_faces': len(new), 'index_preserved': sum(1 for e in new if e.parent_entity_id is not None
                                                        and old.get(e.entity_index) is not None
                                                        and old[e.entity_index].id == e.parent_entity_id),
            'max_centroid_mismatch_mm': worst}
