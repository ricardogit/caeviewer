"""CAD write-back of a run's deformed geometry (morph FASE 11.5, as built / compensated FASE 11.6).

Web part (no Gmsh, no OCC): ``check`` + ``prepare`` build the run's **nominal** CAD mesh from the mesh cache
(spec without ``morph`` / ``as_built``) and the **deformed** one (the morph / as-built applied by ``_build_mesh``,
or the compensated nodes the compensation run stored), and write per CAD face index the face nodes (mm) and their
displacement (mm) to ``DATA_DIR/writeback/<run>/fields.npz``. Job ``geometry.writeback`` (OCC worker,
``app.geometry.handlers``) deforms the B-rep (``app.geometry.occ_morph``), stores the STEP as a new version of the
geometry (faces linked to the source by index: same topology) and creates a study version that uses it with the
morph amounts at 0 and without the scan.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

PURPOSES = ('run', 'reproduce', 'compensation', 'explore_point')
MIN_DISPLACEMENT_M = 1e-9


class WritebackError(ValueError):
    pass


def _what(spec, run) -> str | None:
    if run.purpose == 'compensation':
        return 'compensation'
    if spec.get('as_built'):
        return 'as_built'
    handles = (spec.get('morph') or {}).get('handles') or []
    if any(abs(float(h.get('amount') or 0)) > 0 for h in handles):
        return 'morph'
    return None


def check(run) -> tuple[dict, str]:
    """(spec, what) or WritebackError (→ 422 / 409 in the route)."""
    if run.status != 'done':
        raise WritebackError('El run no ha terminado.')
    if run.purpose not in PURPOSES:
        raise WritebackError(f'Los runs «{run.purpose}» no se devuelven al CAD.')
    spec = dict(run.solver_config or {})
    if spec.get('mesh_source') != 'geometry' or not spec.get('geometry_id'):
        raise WritebackError('Solo se devuelve al CAD la geometría de un estudio CAD (GEOMETRY con geometría).')
    if spec.get('shell') or spec.get('frame'):
        raise WritebackError('Las láminas y los pórticos no tienen una forma deformada que devolver al CAD.')
    what = _what(spec, run)
    if what is None:
        raise WritebackError('El run no deforma la geometría (sin morphing con valores ≠ 0, sin escaneo ni '
                             'compensación): no hay nada que devolver al CAD.')
    from app.design.services.fem.cad_mesh import is_cached, mesh_options
    p = spec.get('mesh_params') or {}
    if not is_cached(spec['geometry_id'], p.get('mesh_size'), int(p.get('order', 2)), **mesh_options(p)):
        raise WritebackError('La malla CAD de este run ya no está en caché: vuelve a simular el estudio.')
    return spec, what


def face_fields(nodes0: np.ndarray, nodes1: np.ndarray, face_sets: dict, scale: float = 1000.0) -> dict:
    """{CAD face index: (P, D)} in mm from the nominal and deformed node arrays (m) and the mesh face sets."""
    out = {}
    for name, tris in face_sets.items():
        if not name.startswith('F_'):
            continue
        try:
            i = int(name[2:])
        except ValueError:
            continue
        ids = np.unique(np.asarray(tris).ravel())
        if len(ids):
            out[i] = (nodes0[ids] * scale, (nodes1[ids] - nodes0[ids]) * scale)
    return out


def prepare(run, data_dir) -> dict:
    """Write the per-face fields of the run and return {path (relative), what, n_faces, max_displacement_mm}."""
    from app.design.services.fem.kernel import FEMKernel
    spec, what = check(run)
    kernel = FEMKernel()
    nominal = {k: v for k, v in spec.items() if k not in ('morph', 'as_built', 'compensation')}
    mesh0, _ = kernel._build_mesh(nominal)
    if what == 'compensation':
        from app.design.services.post import service as post
        rd = post.load(run)
        if len(rd.nodes) < mesh0.n_nodes:
            raise WritebackError('Los nodos guardados del run no corresponden a la malla nominal.')
        nodes1 = rd.nodes[:mesh0.n_nodes]
    else:
        mesh1, _ = kernel._build_mesh(spec)
        if mesh1.n_nodes != mesh0.n_nodes or not np.array_equal(mesh1.elements, mesh0.elements):
            raise WritebackError('La malla deformada no tiene la numeración de la nominal.')
        nodes1 = mesh1.nodes
    fields = face_fields(mesh0.nodes, nodes1, mesh0.face_sets)
    if not fields:
        raise WritebackError('La malla del run no tiene caras CAD (F_<i>).')
    dmax = max(float(np.linalg.norm(D, axis=1).max()) for _P, D in fields.values())
    if dmax <= MIN_DISPLACEMENT_M * 1000:
        raise WritebackError('La geometría deformada coincide con la nominal: nada que devolver al CAD.')
    rel = f'writeback/{run.id}/fields.npz'
    dest = Path(data_dir) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    arrays = {}
    for i, (P, D) in fields.items():
        arrays[f'P_{i}'], arrays[f'D_{i}'] = P, D
    np.savez_compressed(dest, **arrays)
    return {'path': rel, 'what': what, 'n_faces': len(fields), 'max_displacement_mm': dmax}


def load_fields(path) -> dict:
    z = np.load(path)
    idx = sorted(int(k[2:]) for k in z.files if k.startswith('P_'))
    return {i: (z[f'P_{i}'], z[f'D_{i}']) for i in idx}


def study_props(props: dict, geometry_id: str) -> dict:
    """GEOMETRY properties of the write-back version: the new CAD, morph amounts at 0, no scan."""
    out = {k: v for k, v in (props or {}).items() if not k.startswith('as_built_')}
    out['geometry_id'] = geometry_id
    if out.get('morphs'):
        out['morphs'] = [{**m, 'amount_mm': 0.0} for m in out['morphs']]
    return out


WHAT_LABELS = {'morph': 'forma del morphing', 'as_built': 'geometría tal como se fabricó',
               'compensation': 'forma compensada'}


def create_study_version(graph_id, geometry_id, what, run_id) -> dict:
    """New study version whose GEOMETRY uses the written-back CAD."""
    from app.extensions import db
    from app.design.models.graph import DesignNode
    from app.design.services.graph_service import create_version
    g = create_version(graph_id, note=f'CAD con la {WHAT_LABELS.get(what, what)} del run {str(run_id)[:8]}')
    geo = (DesignNode.query.filter_by(graph_id=g.id, node_type='GEOMETRY')
           .order_by(DesignNode.created_at).first())
    if geo is None:
        raise WritebackError('El estudio no tiene nodo GEOMETRY.')
    geo.properties = study_props(geo.properties, str(geometry_id))
    db.session.commit()
    return {'id': str(g.id), 'version': g.version, 'name': g.name, 'parent_id': str(g.parent_id)}
