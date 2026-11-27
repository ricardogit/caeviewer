"""Assembly review for a study (FASE 11.4): automatic bolt proposals and the contact pairs between bodies.

* ``bolt_proposals(graph_id)`` — coaxial holes of the study's CAD geometry (``view.glb`` tessellation +
  ``geometry_entities``) → proposals (holes.propose_bolts); a proposal whose head face is already used by a bolt
  CONNECTOR is flagged ``exists``.
* ``apply_bolts(graph_id, proposals)`` — creates one CONNECTOR (beam bolt, rigid washer couplings) per proposal.
* ``assembly_pairs(graph_id)`` — the body pairs whose boundaries touch in the study mesh (CAD: only from the mesh
  cache; never Gmsh in the web process), with contact area, gap and one CAD face per body, so the UI can choose tie /
  contact / nothing per pair (CONNECTOR tie / contact with ``pairs``).
"""
from __future__ import annotations

import os

import numpy as np

from app.design.services.assembly.holes import connector_props, propose_bolts


class AssemblyError(Exception):
    def __init__(self, message: str, code: int = 422):
        super().__init__(message)
        self.message, self.code = message, code


def _geometry_id(graph_id):
    from app.design.models.graph import DesignNode
    for n in DesignNode.query.filter_by(graph_id=graph_id, node_type='GEOMETRY').all():
        gid = (n.properties or {}).get('geometry_id')
        if gid:
            return gid
    return None


def cad_faces(geometry_id) -> list:
    """Per-face triangles (mm, outward winding) from the H1c view.glb + the face entities."""
    from flask import current_app
    from app.geometry.glb import accessor_array, read_glb
    from app.geometry.models import Geometry, GeometryEntity
    from app.extensions import db
    geo = db.session.get(Geometry, geometry_id)
    if geo is None or not geo.glb_uri:
        raise AssemblyError('La geometría del estudio no tiene teselación (importación sin terminar).', 409)
    path = os.path.join(current_app.config.get('DATA_DIR') or 'data', geo.glb_uri)
    if not os.path.exists(path):
        raise AssemblyError('No se encuentra la teselación de la geometría (view.glb).', 409)
    js, binary = read_glb(path)
    prim = js['meshes'][0]['primitives'][0]
    pos = accessor_array(js, binary, prim['attributes']['POSITION']).astype(float)
    fid = accessor_array(js, binary, prim['attributes']['_FACE_ID']).astype(np.int64)
    idx = accessor_array(js, binary, prim['indices']).astype(np.int64).reshape(-1, 3)
    tri_face = fid[idx[:, 0]]
    ents = {e.entity_index: e for e in GeometryEntity.query.filter_by(geometry_id=geometry_id,
                                                                     entity_type='face').all()}
    out = []
    order = np.argsort(tri_face, kind='stable')
    bounds = np.searchsorted(tri_face[order], np.unique(tri_face))
    for f, a, b in zip(np.unique(tri_face), bounds, list(bounds[1:]) + [len(order)]):
        e = ents.get(int(f))
        if e is None:
            continue
        out.append({'id': str(e.id), 'index': int(f), 'solid': e.solid_index, 'surface_type': e.surface_type,
                    'X': pos[idx[order[a:b]]]})
    return out


def bolt_proposals(graph_id) -> dict:
    from app.design.models.graph import DesignNode
    geometry_id = _geometry_id(graph_id)
    if not geometry_id:
        raise AssemblyError('La detección de tornillos necesita una geometría CAD en el nodo GEOMETRY.')
    props = propose_bolts(cad_faces(geometry_id))
    used = set()
    for n in DesignNode.query.filter_by(graph_id=graph_id, node_type='CONNECTOR').all():
        p = n.properties or {}
        if p.get('connector_type') in ('bolt', 'solid_bolt'):
            used.update(str(x) for x in (p.get('entity_ids') or []) + (p.get('entity_ids_b') or []))
    for p in props:
        p['exists'] = bool(set(p['head_faces']) & used)
    return {'graph_id': str(graph_id), 'geometry_id': str(geometry_id), 'proposals': props}


def apply_bolts(graph_id, proposals: list) -> list:
    from app.design.services.graph_service import DesignGraphService
    svc = DesignGraphService()
    made = []
    for k, p in enumerate(proposals):
        for key in ('head_faces', 'head_point_mm', 'nut_point_mm', 'diameter_mm', 'kind'):
            if key not in p:
                raise AssemblyError(f'Propuesta {k + 1}: falta «{key}».')
        props = connector_props(p)
        if p.get('preload_kN') is not None:
            props['preload'] = float(p['preload_kN'])
        node = svc.add_node(graph_id, 'CONNECTOR', p.get('label') or f'Tornillo {k + 1}', props,
                            pos_x=600.0, pos_y=80.0 * (k + 1))
        made.append(str(node.id))
    return made


# ── contact pairs ────────────────────────────────────────────────────────────

def _study_mesh(graph_id):
    from app.design.services.graph_to_solver_spec import graph_to_solver_spec
    from app.design.services.fem.kernel import FEMKernel
    spec = graph_to_solver_spec(graph_id)
    src = spec.get('mesh_source') or ('inline' if 'nodes' in spec else 'cantilever')
    if src == 'geometry':
        from app.design.services.fem.cad_mesh import is_cached, mesh_options
        p = spec.get('mesh_params') or {}
        if not is_cached(spec['geometry_id'], p.get('mesh_size'), int(p.get('order', 2)), **mesh_options(p)):
            raise AssemblyError('La malla de la geometría todavía no existe: simula el estudio una vez (o genera la '
                                'malla) y vuelve a revisar las parejas.', 409)
    if src == 'domain_2d':
        raise AssemblyError('Los dominios 2-D no tienen cuerpos que unir.')
    mesh, _ = FEMKernel()._build_mesh({**spec, 'morph': None})
    return spec, mesh


def mesh_pairs(mesh, tol: float | None = None) -> list:
    """DB-free: touching body pairs of a mesh with contact area / gap / centroid and the face sets on each side."""
    from app.design.services.fem import connectors as cn
    from app.design.services.fem import tet_batch as tb
    labels, nb = cn.body_labels(mesh.elements, mesh.n_nodes)
    if nb < 2:
        return []
    bf = tb.boundary_faces(mesh.elements)
    tol = tol or cn.AUTO_TIE_TOL * cn.median_edge(mesh.nodes, bf)
    pairs = cn.touching_pairs(mesh, labels, nb, tol)
    fs_keys = {k: {tuple(sorted(t)) for t in np.asarray(v)[:, :3].tolist()} for k, v in mesh.face_sets.items()}
    out = []
    for slave, master, st, mt in pairs:
        X = mesh.nodes[st[:, :3]]
        a = 0.5 * np.linalg.norm(np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]), axis=1)
        dist = cn.project(mesh.nodes, mt, X.mean(1))[3]
        keys = {tuple(sorted(t)) for t in st[:, :3].tolist()}
        cand_s = sorted(((len(keys & v), k) for k, v in fs_keys.items() if keys & v), reverse=True)
        near_m = cn.project(mesh.nodes, mt, X.mean(1))[0]
        nk = {tuple(sorted(t)) for t in mt[np.unique(near_m)][:, :3].tolist()}
        cand_m = sorted(((len(nk & v), k) for k, v in fs_keys.items() if nk & v), reverse=True)
        out.append({'bodies': [int(slave) + 1, int(master) + 1], 'area_mm2': float(a.sum() * 1e6),
                    'centroid_mm': (np.average(X.mean(1), axis=0, weights=a) * 1e3).tolist(),
                    'max_gap_mm': float(dist.max() * 1e3), 'n_faces': int(len(st)),
                    'face_sets': [[k for _, k in cand_s[:3]], [k for _, k in cand_m[:3]]]})
    return out


def assembly_pairs(graph_id) -> dict:
    spec, mesh = _study_mesh(graph_id)
    pairs = mesh_pairs(mesh)
    gid = spec.get('geometry_id')
    if gid:                                              # CAD: one persistent face id per body (stable across meshes)
        from app.geometry.models import GeometryEntity
        idx = {int(n[2:]) for p in pairs for side in p['face_sets'] for n in side if n.startswith('F_')}
        ents = {e.entity_index: e for e in GeometryEntity.query.filter(
            GeometryEntity.geometry_id == gid, GeometryEntity.entity_type == 'face',
            GeometryEntity.entity_index.in_(list(idx) or [-1])).all()}
        for p in pairs:
            p['entity_ids'] = [[str(ents[int(n[2:])].id) for n in side if n.startswith('F_') and int(n[2:]) in ents][:1]
                               for side in p['face_sets']]
            p['solids'] = [next((ents[int(n[2:])].solid_index for n in side
                                 if n.startswith('F_') and int(n[2:]) in ents), None) for side in p['face_sets']]
    from app.design.services.fem.connectors import body_labels
    return {'graph_id': str(graph_id), 'n_bodies': int(body_labels(mesh.elements, mesh.n_nodes)[1]), 'pairs': pairs}
