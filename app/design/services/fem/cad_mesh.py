"""CAD geometry → FEM mesh with one face set per CAD face (FASE 2).

The versioned geometry (app.geometry, Hub H1b) stores a BREP in mm plus one
signature per face in ``geometry_entities``. Meshing re-imports the BREP in
Gmsh, matches every Gmsh surface to its CAD face with the H1a bridge (signature
matching, strict: a load must never land on the wrong face) and returns a
``FEMMesh`` in metres whose ``face_sets['F_<index>']`` hold the boundary
triangles of CAD face ``index`` (1-based TopExp index = ``entity_index``).

Only Gmsh is needed (no pythonOCC), so this runs in the ``solve`` worker on any
platform. Meshes are cached under ``DATA_DIR/meshes/<geometry_id>/<key>.npz``,
keyed by the geometry digest and the mesh parameters.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time

import numpy as np

from app.design.services.fem.mesh import FEMMesh, _gmsh_lock, gmsh_extract

logger = logging.getLogger(__name__)

MESHER_VERSION = 8          # 8 = sliver removal (fem/sliver.py); 7 = assemblies (several solids, contact faces are not defects); bump when meshing options change (invalidates the cache); 5 = repair loop, HXT;
#                             6 = wall-thickness size limit
DEFAULT_TARGET_TETS = 15_000
REGULAR_TET = 1.0 / (6.0 * np.sqrt(2.0))   # volume of a regular tet of edge 1
UNIT_TO_M = {'mm': 1e-3, 'm': 1.0, 'cm': 1e-2, 'in': 0.0254}
ALGORITHMS_3D = (10, 1, 4)  # HXT (fewest slivers, deterministic with 1 thread), Delaunay, Frontal
MAX_REPAIR_ROUNDS = 10      # Gmsh sessions per mesh (repair rounds + algorithm fallbacks)
REPAIR_REFINE_ROUNDS = 2    # local refinements of a colliding face pair before it becomes a compound
MAX_SURFACE_TRIANGLES = 400_000


class CADMeshError(RuntimeError):
    pass


def _load(geometry_id):
    from app.extensions import db
    from app.geometry.models import Geometry, GeometryEntity
    geo = db.session.get(Geometry, geometry_id)
    if geo is None:
        raise CADMeshError(f'La geometría {geometry_id} no existe.')
    if geo.status != 'ready' or not geo.brep_uri:
        raise CADMeshError(f'La geometría "{geo.name}" v{geo.version} no está lista ({geo.status}).')
    ents = (GeometryEntity.query.filter_by(geometry_id=geo.id)
            .order_by(GeometryEntity.entity_type, GeometryEntity.entity_index).all())
    faces = [e.as_signature() for e in ents if e.entity_type == 'face']
    solids = [e.as_signature() for e in ents if e.entity_type == 'solid']
    return geo, faces, solids


def solid_volume(solids: list) -> float:
    return float(sum(abs(s['area'] or 0.0) for s in solids))


def default_mesh_size(geo, solids, target_tets: int = DEFAULT_TARGET_TETS) -> float:
    """Element size (geometry units) giving roughly ``target_tets`` tetrahedra."""
    vol = solid_volume(solids)
    if vol <= 0:
        return float(geo.scale or 1.0) / 20.0
    h = (vol / (REGULAR_TET * target_tets)) ** (1.0 / 3.0)
    return float(min(h, (geo.scale or h) / 8.0))


# Mesh.MeshSizeFromCurvature (elements per 2π) and MeshSizeMin / h, per element order.
# T10 mid-edge nodes follow the curved surface, so 6 elements per turn are enough; with
# 12 and min 0.05h small fillets blew the "15 000 tets" default up to 393 000 (pedestal).
# layers = elements across a wall: a face whose wall thickness t (mesh_repair.surface_thickness) is below
# layers × its element size gets size t / layers (floor h / THIN_FLOOR); T4 locks in bending → 3, T10 → 2
MESH_OPTS = {1: {'curvature': 10, 'min_factor': 0.10, 'layers': 3},
             2: {'curvature': 6, 'min_factor': 0.25, 'layers': 2}}
THIN_FLOOR = 8
THIN_BUDGET = 3.0           # thin-wall refinement may grow the mesh to ≤ 3 × the tets of the uniform size h


def thin_wall_sizes(th: dict, h: float, layers: int, volume: float) -> tuple[dict, dict]:
    """Element size per thin-walled face from ``mesh_repair.surface_thickness`` → ({surface: size}, info).
    Target t / layers (floor h / THIN_FLOOR) where the current triangles are coarser than that. Budget: the tets
    added in the walls, Σ A·(t/2) / (REGULAR_TET·s³) (each wall is seen from both of its faces), plus the uniform
    mesh volume / (REGULAR_TET·h³) must stay ≤ THIN_BUDGET × the uniform count; otherwise every wall size is scaled
    by the same factor k (≥ 1) that meets it, and the walls get fewer layers (``layers_min`` in the info)."""
    want = {sf: max(t / layers, h / THIN_FLOOR) for sf, (t, edge, _) in th.items() if edge > 1.3 * t / layers}
    if not want:
        return {}, {}
    n0 = volume / (REGULAR_TET * h ** 3)
    extra = lambda k: sum(th[sf][2] * th[sf][0] / 2 / (REGULAR_TET * (k * s) ** 3)  # noqa: E731
                          for sf, s in want.items() if k * s < h)
    k = 1.0
    room = max((THIN_BUDGET - 1.0) * n0, 0.0)
    while extra(k) > room and k < h / min(want.values()):
        k *= 1.1
    sizes = {sf: min(h, k * s) for sf, s in want.items()}
    sizes = {sf: s for sf, s in sizes.items() if s < h}
    info = {'layers': layers, 'faces': len(sizes), 'scale': round(k, 3), 'budget_limited': k > 1.0,
            'min_thickness': min(th[sf][0] for sf in want), 'min_size': min(sizes.values()) if sizes else h,
            'layers_min': round(min(th[sf][0] / sizes.get(sf, h) for sf in want), 2),
            'estimated_tets': int(n0 + extra(k))}
    return sizes, info


def estimate_size(geometry_id, mesh_size=None, order: int = 2, templates=None, solid_sizes=None) -> dict:
    """Pre-meshing estimate (for the tier check before enqueueing).

    Two regimes, take the larger: fine meshes are volume-driven; coarse meshes are
    driven by curvature refinement (local size 2πr/12 on curved faces). Factors
    calibrated on the example parts (±20 %); the worker re-checks the exact size. Assemblies: per solid with its own
    size (``solid_sizes``); feature templates are not estimated.
    """
    geo, faces, solids = _load(geometry_id)
    h0 = float(mesh_size) if mesh_size else default_mesh_size(geo, solids)
    opts = MESH_OPTS[order]
    hs = {s['index']: _solid_h(h0, solid_sizes, s['index']) for s in solids} if len(solids) > 1 else {}
    vol_tets = 1.8 * sum(abs(s['area'] or 0.0) / (REGULAR_TET * hs.get(s['index'], h0) ** 3) for s in solids)
    surf_tris = 0.0
    for f in faces:
        h = hs.get(f.get('solid'), h0)
        hf = max(h * opts['min_factor'], min(h, 2 * np.pi * f['radius'] / opts['curvature'])) \
            if f.get('radius') else h
        surf_tris += abs(f['area'] or 0.0) / (0.433 * hf * hf)     # equilateral triangles
    n_tets = int(max(vol_tets, 9.0 * surf_tris)) + 1
    n_nodes = int(n_tets * (1.6 if order == 2 else 0.22)) + 1
    return {'n_elements': n_tets, 'n_nodes': n_nodes, 'n_dof': 3 * n_nodes, 'mesh_size': h0, 'estimated': True}


def _solid_h(h: float, solid_sizes, index) -> float:
    """Element size of one solid of an assembly: ``solid_sizes`` {solid index: size} overrides the study size."""
    v = (solid_sizes or {}).get(str(index), (solid_sizes or {}).get(index))
    return float(v) if v else h


def _cache_path(geo, h: float, order: int, templates=None, solid=None):
    from app.design.services.fem.mesh_templates import normalise
    from app.geometry.storage import data_dir
    import gmsh
    key = {'digest': geo.digest, 'sha256': geo.sha256, 'h': round(h, 9), 'order': order,
           'gmsh': gmsh.GMSH_API_VERSION, 'mesher': MESHER_VERSION}
    tpl = normalise(templates, order)
    if tpl:
        key['templates'] = tpl
    if solid is not None:
        key['solid'] = int(solid)
    key = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]
    return data_dir() / 'meshes' / str(geo.id) / f'{key}.npz'


def _parts(geo, faces, solids, h: float, order: int, templates=None, solid_sizes=None) -> list[dict]:
    """Meshing units: the whole part, or (assembly, several solids) one batch item per solid — its own repair loop,
    size and cache entry, so changing one solid's size re-meshes only that solid."""
    if len(solids) <= 1:
        return [{'solid': None, 'h': h, 'path': _cache_path(geo, h, order, templates),
                 'occ': {'faces': faces, 'solids': solids, 'scale': geo.scale}}]
    out = []
    for s in sorted(solids, key=lambda s: s['index']):
        hs = _solid_h(h, solid_sizes, s['index'])
        out.append({'solid': int(s['index']), 'h': hs, 'path': _cache_path(geo, hs, order, templates, s['index']),
                    'occ': {'faces': [f for f in faces if f.get('solid') == s['index']], 'solids': [s],
                            'scale': geo.scale}})
    return out


def cached_stats(geometry_id, mesh_size=None, order: int = 2, templates=None, solid_sizes=None) -> dict | None:
    """Exact size of an already-cached mesh (every solid of an assembly cached), or None."""
    geo, faces, solids = _load(geometry_id)
    h = float(mesh_size) if mesh_size else default_mesh_size(geo, solids)
    parts = _parts(geo, faces, solids, h, order, templates, solid_sizes)
    if not all(p['path'].exists() for p in parts):
        return None
    tot = {'n_nodes': 0, 'n_elements': 0, 'n_dof': 0}
    for p in parts:
        with np.load(p['path'], allow_pickle=False) as z:
            meta = json.loads(str(z['meta']))
        for k in tot:
            tot[k] += meta[k]
    return {**tot, 'mesh_size': h, 'estimated': False}


def _save(path, mesh: FEMMesh, meta: dict):
    names = sorted(mesh.face_sets, key=lambda n: int(n[2:]))
    idx = np.array([int(n[2:]) for n in names], dtype=np.int64)
    counts = np.array([len(mesh.face_sets[n]) for n in names], dtype=np.int64)
    tris = np.concatenate([mesh.face_sets[n] for n in names]) if names else np.zeros((0, 3), np.int64)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp.npz')
    np.savez_compressed(tmp, nodes=mesh.nodes, elements=mesh.elements, face_index=idx,
                        face_count=counts, face_tris=tris, meta=json.dumps(meta))
    tmp.replace(path)


def _read(path) -> tuple[FEMMesh, dict]:
    with np.load(path, allow_pickle=False) as z:
        meta = json.loads(str(z['meta']))
        offs = np.concatenate([[0], np.cumsum(z['face_count'])])
        tris = z['face_tris']
        faces = {f'F_{i}': tris[offs[k]:offs[k + 1]] for k, i in enumerate(z['face_index'])}
        mesh = FEMMesh(z['nodes'], z['elements'], face_sets=faces, canonical=True)
    return mesh, meta


class _RepairNeeded(Exception):
    """The 2-D mesh must be repaired: self-intersecting face pairs {(a, b): curves to refine} and faces whose mesh
    does not follow the CAD surface [{surface, area_ratio, chord}]."""

    def __init__(self, pairs: dict, unfaithful: list | None = None, thin: bool = False):
        super().__init__(f'{len(pairs)} pares de caras que se cruzan, {len(unfaithful or [])} caras infieles'
                         + (', paredes delgadas' if thin else ''))
        self.pairs = pairs
        self.unfaithful = unfaithful or []
        self.thin = thin


def _apply_plan(gmsh, h: float, opts: dict, plan: dict):
    """Global sizes + the repair plan: local sizes on curves (Distance + Threshold), compounds, and — while local
    sizes are active — the curvature size per face as Constant fields clamped at the usual minimum (lowering
    MeshSizeMin for the repair must not refine every fillet of the part)."""
    from app.design.services.fem.mesh_repair import face_radius
    hmin = h * opts['min_factor']
    targets = plan['targets']
    thin = plan.get('thin') or {}
    feat = plan.get('features') or {}                    # feature templates (fem/mesh_templates.py)
    gmsh.option.setNumber('Mesh.MeshSizeMax', h)
    gmsh.option.setNumber('Mesh.MeshSizeMin', min([hmin] + list(targets.values()) + list(thin.values())
                                                  + list(feat.values())))
    gmsh.option.setNumber('Mesh.MeshSizeFromCurvature', 0 if (targets or thin) else opts['curvature'])
    for grp in plan['compounds']:
        gmsh.model.mesh.setCompound(2, sorted(grp))
    for sf in sorted(plan['meshadapt']):
        gmsh.model.mesh.setAlgorithm(2, sf, 1)          # MeshAdapt: meshes in 3-D, robust to bad pcurves
    if not (targets or thin or feat):
        return
    fld = gmsh.model.mesh.field
    fields = []
    for _, sf in gmsh.model.getEntities(2):
        if targets or thin:                              # curvature as per-face fields (see the docstring)
            r = face_radius(gmsh, sf)
            size = max(hmin, min(h, 2 * np.pi * r / opts['curvature'])) if r else h
        else:                                            # global curvature sizing still on
            size = h
        size = min(size, thin.get(sf, h), feat.get(sf, h))   # wall-thickness limit, feature template
        if size < h:
            c = fld.add('Constant')
            fld.setNumbers(c, 'SurfacesList', [sf])
            fld.setNumber(c, 'VIn', size)
            fld.setNumber(c, 'VOut', h)
            fld.setNumber(c, 'IncludeBoundary', 1)
            fields.append(c)
    for size in sorted(set(targets.values())):
        d = fld.add('Distance')
        fld.setNumbers(d, 'CurvesList', sorted(c for c, v in targets.items() if v == size))
        fld.setNumber(d, 'Sampling', 50)
        t = fld.add('Threshold')
        fld.setNumber(t, 'InField', d)
        for k, v in (('SizeMin', size), ('SizeMax', h), ('DistMin', size), ('DistMax', 4 * h)):
            fld.setNumber(t, k, v)
        fields.append(t)
    if not fields:
        return
    m = fld.add('Min')
    fld.setNumbers(m, 'FieldsList', fields)
    fld.setAsBackgroundMesh(m)


def _attempt(brep, occ, h: float, order: int, algo: int, scale_m: float, report: dict, plan: dict):
    from app.design.services.fem.mesh_repair import (straighten_invalid_t10, surface_fidelity,
                                                     surface_intersections, surface_thickness)
    from app.design.services.fem.sliver import narrow_faces, remove_slivers
    from app.design.services.fem.tet_batch import canonicalize
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep, match_faces
    with gmsh_session('fem', heal=False) as gmsh:
        import_brep(brep)
        if plan.get('solid') is not None:                # assembly batch: this solid only
            _isolate_solid(gmsh, occ['solids'][0])
        bridge = match_faces(occ, gmsh_signatures(), strict=True)
        report['bridge'] = {k: bridge[k] for k in ('matched', 'grouped_by_solid', 'max_dev')}
        report['tag_to_face'] = {int(t): int(f) for f, t in bridge['face_to_tag'].items()}
        if plan.get('templates') and plan.get('features') is None:
            from app.design.services.fem.mesh_templates import feature_sizes
            plan['features'], plan['features_info'] = feature_sizes(gmsh, h, plan['templates'])
        _apply_plan(gmsh, h, MESH_OPTS[order], plan)
        gmsh.option.setNumber('Mesh.Algorithm3D', algo)
        gmsh.option.setNumber('Mesh.Optimize', 1)
        gmsh.option.setNumber('General.NumThreads', 1)   # >1 thread gives a different mesh per run
        gmsh.model.mesh.generate(2)
        n_tri = len(gmsh.model.mesh.getElementsByType(2)[0])
        if n_tri > MAX_SURFACE_TRIANGLES:
            raise CADMeshError(f'La malla de superficie tiene {n_tri:,} triángulos (máximo '
                               f'{MAX_SURFACE_TRIANGLES:,}): aumenta el tamaño de elemento.')
        if plan.get('thin') is None:                     # first pass: measure walls, re-mesh if too coarse
            layers = MESH_OPTS[order]['layers']
            th = surface_thickness(gmsh, h, layers)
            vol = sum(gmsh.model.occ.getMass(3, t) for _, t in gmsh.model.getEntities(3))
            plan['thin'], plan['thin_info'] = thin_wall_sizes(th, h, layers, vol)
            plan['thin_faces'] = {sf: th[sf][0] for sf in plan['thin']}
            if plan['thin']:
                raise _RepairNeeded({}, [], thin=True)
        unfaithful = surface_fidelity(gmsh, h)
        pairs = surface_intersections(gmsh)
        if pairs or unfaithful:
            adj = {s: set(gmsh.model.getAdjacencies(2, s)[1]) for ab in pairs for s in ab}
            raise _RepairNeeded({ab: sorted((adj[ab[0]] & adj[ab[1]]) or (adj[ab[0]] | adj[ab[1]]))
                                 for ab in pairs}, unfaithful)
        gmsh.model.mesh.generate(3)
        if not len(gmsh.model.mesh.getElementsByType(4)[0]):
            raise RuntimeError('Gmsh no generó tetraedros.')
        if order == 2:
            gmsh.model.mesh.setOrder(2)
        surfaces = {f'F_{fi}': tag for fi, tag in bridge['face_to_tag'].items()}
        nodes, tets, faces = gmsh_extract(gmsh, surfaces, allow_empty=bool(plan['compounds']))
        report['absorbed_faces'] = sorted(int(n[2:]) for n in surfaces if n not in faces)
        nodes = nodes * scale_m
        tets = canonicalize(nodes, tets, reorder_mids=False)
        if order == 2:
            # curved mid nodes fold some boundary elements (4 corners on the surface): straighten those only
            nodes, report['straightened_t10'] = straighten_invalid_t10(nodes, tets)
        nodes, tets, faces, report['slivers'] = remove_slivers(nodes, tets, faces)
        report['narrow_faces'] = [{**f, 'face': int(f['face'][2:])} for f in narrow_faces(nodes, faces, h * scale_m)
                                  if f['face'].startswith('F_')][:20]
        return FEMMesh(nodes, tets, face_sets=faces, canonical=True)


def _isolate_solid(gmsh, sig: dict):
    """Keep only the Gmsh volume of the OCC solid ``sig`` (nearest centre of mass, then volume)."""
    c = np.asarray(sig['centroid'], float)
    vols = [v for _, v in gmsh.model.getEntities(3)]
    d = [np.linalg.norm(np.asarray(gmsh.model.occ.getCenterOfMass(3, v)) - c)
         + abs(gmsh.model.occ.getMass(3, v) - abs(sig['area'] or 0)) ** (1 / 3) for v in vols]
    keep = vols[int(np.argmin(d))]
    others = [(3, v) for v in vols if v != keep]
    if others:
        gmsh.model.occ.remove(others, recursive=True)
        gmsh.model.occ.synchronize()


def _add_compound(plan: dict, a: int, b: int):
    for grp in plan['compounds']:
        if a in grp or b in grp:
            grp.update((a, b))
            return
    plan['compounds'].append({a, b})


def _update_plan(plan: dict, pairs: dict, h: float, tries: dict, unfaithful: list = ()):
    """Local size h/2, halved per round down to h/8, on the curves shared by each colliding pair; a pair that
    collides again after REPAIR_REFINE_ROUNDS refinements is meshed as one compound (tangent faces never
    separate by refinement). A face whose mesh does not follow the CAD surface is meshed with MeshAdapt; if it
    still does not, the face is reported (CADMeshError)."""
    for f in unfaithful:
        sf = f['surface']
        if sf in plan['meshadapt']:
            plan['failed_faces'].append(f)
        plan['meshadapt'].add(sf)
    for ab, curves in pairs.items():
        tries[ab] = tries.get(ab, 0) + 1
        if tries[ab] > REPAIR_REFINE_ROUNDS:
            _add_compound(plan, *ab)
            continue
        for c in curves:
            t = plan['targets'].get(c)
            plan['targets'][c] = h * 0.5 if t is None else max(h / 8, t * 0.5)


def is_cached(geometry_id, mesh_size=None, order: int = 2, templates=None, solid_sizes=None) -> bool:
    """True when mesh_geometry would read the cache (no Gmsh run): the web process may then build the mesh."""
    geo, faces, solids = _load(geometry_id)
    h = float(mesh_size) if mesh_size else default_mesh_size(geo, solids)
    return all(p['path'].exists() for p in _parts(geo, faces, solids, h, order, templates, solid_sizes))


def mesh_options(mesh_params: dict) -> dict:
    """Keyword arguments of mesh_geometry / is_cached / cached_stats from a spec's ``mesh_params``."""
    p = mesh_params or {}
    return {k: p[k] for k in ('templates', 'solid_sizes') if p.get(k)}


def mesh_geometry(geometry_id, mesh_size=None, order: int = 2, progress=None, templates=None,
                  solid_sizes=None, only_solids=None) -> tuple[FEMMesh, dict]:
    """Mesh a ready geometry (cached). ``mesh_size`` in geometry units (mm), ``templates`` = feature size templates
    (mesh_templates), ``solid_sizes`` {solid index: size} for assemblies.

    Rounds in fresh Gmsh sessions (a failed 3-D pass leaves the session unusable): 2-D self-intersections and
    3-D errors naming two surfaces update the repair plan (local sizes, compounds — see mesh_repair); other
    3-D errors move to the next 3-D algorithm. Assemblies are meshed as a batch, solid by solid (``_parts``):
    non-matching interfaces (the study joins the bodies with ties / connectors, fem/connectors.py), one repair loop
    and cache entry per solid, every failing solid reported at once. ``only_solids`` = mesh only those solid
    indices of an assembly (FASE 11.7: the others are shells)."""
    if order not in (1, 2):
        raise CADMeshError('El orden de elemento debe ser 1 (T4) o 2 (T10).')
    geo, faces, solids = _load(geometry_id)
    if not solids:
        raise CADMeshError('La geometría no tiene sólidos que mallar.')
    h = float(mesh_size) if mesh_size else default_mesh_size(geo, solids)
    parts = _parts(geo, faces, solids, h, order, templates, solid_sizes)
    if only_solids is not None:
        keep = {int(i) for i in only_solids}
        parts = [p for p in parts if p['solid'] is not None and p['solid'] in keep]
        if not parts:
            raise CADMeshError('No queda ningún sólido que mallar con tetraedros.')
    from app.geometry.storage import abs_path
    scale_m = UNIT_TO_M.get(geo.units or 'mm', 1e-3)
    base = {'geometry_id': str(geo.id), 'geometry_name': geo.name, 'geometry_version': geo.version,
            'mesh_size': h, 'units': geo.units, 'order': order}
    done, errors = [], []
    for k, p in enumerate(parts):
        if p['path'].exists():
            mesh, meta = _read(p['path'])
            done.append((p, mesh, {**meta, 'cache_hit': True}))
            continue
        step = _solid_progress(progress, p['solid'], k, len(parts))
        try:
            with _gmsh_lock:
                mesh, report, secs = mesh_brep(str(abs_path(geo.brep_uri)), p['occ'], p['h'], order, scale_m,
                                               step or progress, label=f'{geo.id}', units=geo.units,
                                               templates=templates, solid=p['solid'])
        except CADMeshError as e:
            if p['solid'] is None:
                raise
            errors.append(f'sólido {p["solid"]}: {e}')
            continue
        meta = {**base, 'mesh_size': p['h'], 'solid': p['solid'], 'element_type': mesh.element_type,
                'n_nodes': mesh.n_nodes, 'n_elements': mesh.n_elements, 'n_dof': mesh.n_dof_structural,
                'n_face_sets': len(mesh.face_sets), 'mesh_seconds': secs, **report}
        _save(p['path'], mesh, meta)
        done.append((p, mesh, {**meta, 'cache_hit': False}))
    if errors:
        raise CADMeshError(f'{len(errors)} de {len(parts)} sólidos no se pudieron mallar — ' + ' | '.join(errors))
    if len(done) == 1:
        return done[0][1], done[0][2]
    return _merge_parts(done, base)


def _solid_progress(progress, solid, k: int, n: int):
    if not progress or solid is None:
        return None
    return lambda msg: progress(f'Sólido {solid} ({k + 1}/{n}): {msg}')


def _merge_parts(done: list, base: dict) -> tuple[FEMMesh, dict]:
    """One mesh + one report from the per-solid batch items (face sets keep their global CAD face numbers)."""
    from app.design.services.fem.connectors import body_labels, merge_meshes
    from app.design.services.fem.mesh_repair import tet_quality
    mesh = merge_meshes([(m, '') for _, m, _ in done])
    metas = [mt for _, _, mt in done]
    rep = [mt.get('repair') or {} for mt in metas]
    sl = [mt.get('slivers') or {} for mt in metas]

    def ssum(key, sub):
        return sum((s.get(key) or {}).get(sub, 0) for s in sl)
    slivers = {'before': {'lt_5': ssum('before', 'lt_5'), 'lt_10': ssum('before', 'lt_10')},
               'after': {'lt_5': ssum('after', 'lt_5'), 'lt_10': ssum('after', 'lt_10')},
               **{k: sum(s.get(k, 0) for s in sl) for k in ('flips_23', 'edge_removals', 'relocated')}}
    tpl = [mt['templates'] for mt in metas if mt.get('templates')]
    meta = {**base, 'element_type': mesh.element_type, 'n_nodes': mesh.n_nodes, 'n_elements': mesh.n_elements,
            'n_dof': mesh.n_dof_structural, 'n_face_sets': len(mesh.face_sets),
            'mesh_seconds': round(sum(mt.get('mesh_seconds', 0) for mt in metas if not mt['cache_hit']), 3),
            'cache_hit': all(mt['cache_hit'] for mt in metas),
            'solids': [{'solid': p['solid'], 'mesh_size': p['h'], 'n_elements': mt['n_elements'],
                        'n_nodes': mt['n_nodes'], 'cache_hit': mt['cache_hit'], 'mesh_seconds': mt.get('mesh_seconds'),
                        'rounds': (mt.get('repair') or {}).get('rounds'),
                        'dihedral_min_deg': (mt.get('quality') or {}).get('dihedral_min_deg')}
                       for p, _, mt in done],
            'repair': {'rounds': sum(r.get('rounds', 0) for r in rep),
                       'local_size_curves': sum(r.get('local_size_curves', 0) for r in rep),
                       'meshadapt_faces': sorted(f for r in rep for f in r.get('meshadapt_faces', [])),
                       'compounds': [c for r in rep for c in r.get('compounds', [])]},
            'absorbed_faces': sorted(f for mt in metas for f in mt.get('absorbed_faces', [])),
            'straightened_t10': sum(mt.get('straightened_t10', 0) for mt in metas),
            'slivers': slivers,
            'narrow_faces': [f for mt in metas for f in mt.get('narrow_faces', [])][:20],
            'quality': tet_quality(mesh.nodes, mesh.elements),
            'n_bodies': int(body_labels(mesh.elements, mesh.n_nodes)[1])}
    if tpl:
        meta['templates'] = {**{k: sum(t.get(k, 0) for t in tpl) for k in ('hole', 'fillet', 'chamfer', 'refined')},
                             'min_size': min((t['min_size'] for t in tpl if t.get('min_size')), default=None),
                             'templates': tpl[0].get('templates'),
                             'faces': [f for t in tpl for f in t.get('faces', [])][:200]}
    return mesh, meta


def mesh_brep(brep: str, occ: dict, h: float, order: int, scale_m: float, progress=None, label: str = '',
              units: str = 'mm', templates=None, solid: int | None = None) -> tuple[FEMMesh, dict, float]:
    """The meshing loop on a BREP + its OCC signatures (no DB): → (mesh, report, seconds). Caller holds the
    Gmsh lock. ``templates`` = feature size templates (mesh_templates.normalise), ``solid`` = mesh only that OCC
    solid index (``occ`` then holds its faces and solid only; see ``mesh_assembly``)."""
    from app.design.services.fem.mesh_repair import tet_quality
    from app.design.services.fem.mesh_templates import normalise
    from app.geometry.gmsh_bridge import FaceBridgeError
    report: dict = {'attempts': []}
    plan: dict = {'targets': {}, 'compounds': [], 'meshadapt': set(), 'failed_faces': [], 'thin': None,
                  'templates': normalise(templates, order), 'features': None, 'solid': solid}
    tries: dict = {}
    algos = list(ALGORITHMS_3D)
    t0 = time.perf_counter()
    mesh = None
    for rnd in range(MAX_REPAIR_ROUNDS):
        algo = algos[0]
        if progress:
            progress(f'Mallando con Gmsh (ronda {rnd + 1}, algoritmo {algo}, h={h:.3g} {units})')
        try:
            mesh = _attempt(brep, occ, h, order, algo, scale_m, report, plan)
            report['attempts'].append({'algorithm3d': algo, 'ok': True})
            break
        except FaceBridgeError as e:
            raise CADMeshError(f'Puente de caras CAD↔Gmsh falló: {e}') from e
        except CADMeshError:
            raise
        except _RepairNeeded as e:
            report['attempts'].append({'algorithm3d': algo, 'ok': False,
                                       'repair': 'thickness' if e.thin else 'surface',
                                       'pairs': [list(ab) for ab in e.pairs], 'unfaithful': e.unfaithful})
            _update_plan(plan, e.pairs, h, tries, e.unfaithful)
            if plan['failed_faces']:
                tf = report.get('tag_to_face', {})
                bad = ', '.join(f"#{tf.get(f['surface'], f['surface'])} (área ×{f['area_ratio']}, "
                                f"desviación {f['chord']:.3g} {units})" for f in plan['failed_faces'][:6])
                raise CADMeshError('La malla de superficie no sigue la geometría CAD en las caras ' + bad
                                   + ' ni con MeshAdapt: revisa esas caras (curvas de recorte) en el CAD.')
        except Exception as e:                       # meshing error: compound the named pair or next algorithm
            msg = str(e)
            named = [int(x) for x in re.findall(r'surface (\d+)', msg)]
            report['attempts'].append({'algorithm3d': algo, 'ok': False, 'error': msg[:300]})
            logger.warning('Meshing %s (round %d, algorithm %s) failed: %s', label, rnd, algo, msg)
            if len(named) >= 2 and not any(set(named[:2]) <= g for g in plan['compounds']):
                _add_compound(plan, named[0], named[1])
            elif len(algos) > 1:
                algos.pop(0)
            else:
                break
    tag_to_face = report.pop('tag_to_face', {})
    if mesh is None:
        raise CADMeshError(_explain_failure(report['attempts'], tag_to_face))
    report['repair'] = {'rounds': len(report['attempts']), 'local_size_curves': len(plan['targets']),
                        'meshadapt_faces': sorted(tag_to_face.get(t, -t) for t in plan['meshadapt']),
                        'min_local_size': min(plan['targets'].values()) if plan['targets'] else None,
                        'compounds': [sorted(tag_to_face.get(t, -t) for t in g) for g in plan['compounds']]}
    if plan.get('thin'):
        report['thickness'] = {**plan['thin_info'],
                               'thin_faces': sorted(tag_to_face.get(sf, -sf) for sf in plan['thin'])}
    if plan.get('features_info'):
        fi = plan['features_info']
        report['templates'] = {**{k: v for k, v in fi.items() if k != 'faces'},
                               'faces': [{**{k: v for k, v in f.items() if k != 'surface'},
                                          'face': tag_to_face.get(f['surface'], -f['surface'])}
                                         for f in fi['faces']][:200]}
    report['quality'] = tet_quality(mesh.nodes, mesh.elements)
    from app.design.services.fem.connectors import body_labels
    report['n_bodies'] = int(body_labels(mesh.elements, mesh.n_nodes)[1])
    return mesh, report, round(time.perf_counter() - t0, 3)


def _explain_failure(attempts: list, tag_to_face: dict) -> str:
    """User-facing reason, with Gmsh surface tags translated to CAD face numbers."""
    errs = [a.get('error', '') for a in attempts if not a.get('ok') and a.get('error')]
    if not errs:
        pairs = sorted({f for a in attempts for ab in a.get('pairs', []) for t in ab
                        for f in [tag_to_face.get(t)] if f})
        return ('La malla de superficie sigue autointersectándose tras refinar y fusionar caras'
                + (f' (caras {", ".join(f"#{f}" for f in pairs[:12])})' if pairs else '')
                + '. Prueba otro tamaño de elemento o repara la geometría en el CAD.')
    tags = sorted({int(t) for e in errs for t in re.findall(r'surface (\d+)', e)})
    faces = [tag_to_face[t] for t in tags if t in tag_to_face]
    text = ' '.join(errs)
    if 'PLC Error' in text or 'overlapping facets' in text or 'intersect' in text:
        msg = ('Gmsh no pudo mallar el volumen: la malla de superficie se autointersecta '
               '(caras muy delgadas, solapadas o tangentes en el CAD).')
        if faces:
            msg += ' Revisa las caras ' + ', '.join(f'#{f}' for f in faces) + '.'
        return msg + ' Prueba otro tamaño de elemento o repara la geometría en el CAD.'
    return 'Gmsh no pudo mallar la geometría: ' + '; '.join(e.splitlines()[0][:200] for e in errs)
