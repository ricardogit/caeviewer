"""Mid-surface of a thin-walled CAD part (FASE 11.7) — the shell mesh of a solid, DB-free (Gmsh in the caller's lock).

The user picks the CAD faces of **one side** of the wall (the reference side). Gmsh meshes the whole surface of the
solid in 2-D (so the reference faces share their boundary nodes with the side faces); the reference triangles are
oriented outward (``mesh_repair._face_orientation``), the wall thickness is measured per triangle by a ray along the
inward normal to the opposite side (``mesh_repair._ray_hits``, same filters as the thin-wall sizing) unless a
thickness is given, smoothed to the nodes, and every node moves inward by t/2 along its area-weighted normal.

Node sets of the shell: ``F_<i>`` for every CAD face touching the patch — a side face (the wall's edge: supports and
edge loads are put on it as on a solid) or a reference face (its nodes: pressure on that face). Triangles are wound
with the normal towards the reference side, so a positive pressure (along −n) pushes on the reference side into the
wall like a solid's "positive into the body".
"""
from __future__ import annotations

import numpy as np

MIDSURFACE_VERSION = 1


class MidSurfaceError(ValueError):
    pass


def mid_surface(brep: str, occ: dict, faces: list, h: float, scale_m: float, thickness: float | None = None,
                isolate: bool = False, order_curvature: int = 12) -> dict:
    """``faces`` = CAD face indices of the reference side, ``h`` mesh size and ``thickness`` in model units (None =
    measured); ``isolate`` = assembly: keep only the solid of ``occ['solids'][0]`` (``occ`` holds its faces).
    → {nodes (m), tris, node_sets, thickness (per triangle, m), report}."""
    from app.design.services.fem.mesh_repair import _face_orientation, _ray_hits
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep, match_faces
    if not faces:
        raise MidSurfaceError('Elige las caras de un lado de la pared (cara de referencia de la lámina).')
    with gmsh_session('shell', heal=False) as gmsh:
        import_brep(brep)
        if isolate:
            from app.design.services.fem.cad_mesh import _isolate_solid
            _isolate_solid(gmsh, occ['solids'][0])
        bridge = match_faces(occ, gmsh_signatures(), strict=True)
        f2t = {int(f): int(t) for f, t in bridge['face_to_tag'].items()}
        t2f = {t: f for f, t in f2t.items()}
        missing = [f for f in faces if int(f) not in f2t]
        if missing:
            raise MidSurfaceError(f'Caras {missing} no existen en la geometría.')
        gmsh.option.setNumber('Mesh.MeshSizeMax', h)
        gmsh.option.setNumber('Mesh.MeshSizeMin', h / 20)
        gmsh.option.setNumber('Mesh.MeshSizeFromCurvature', order_curvature)
        gmsh.option.setNumber('Mesh.Algorithm', 6)
        gmsh.option.setNumber('General.NumThreads', 1)
        gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        X = xyz.reshape(-1, 3)
        lk = np.full(int(tags.max()) + 1, -1, np.int64)
        lk[tags.astype(np.int64)] = np.arange(len(tags))
        tri_of = {}
        for _, sf in gmsh.model.getEntities(2):
            _, en = gmsh.model.mesh.getElementsByType(2, sf)
            if len(en):
                tri_of[int(sf)] = lk[en.astype(np.int64)].reshape(-1, 3)
        ref = [f2t[int(f)] for f in faces]
        vol_of = {}
        for _, v in gmsh.model.getEntities(3):
            for s in gmsh.model.getAdjacencies(3, v)[1]:
                vol_of.setdefault(int(s), int(v))
        vols = {vol_of.get(s) for s in ref}
        if len(vols) != 1 or None in vols:
            raise MidSurfaceError('Las caras de referencia deben ser de un mismo sólido.')
        v = vols.pop()
        surfs = [int(s) for s in gmsh.model.getAdjacencies(3, v)[1] if int(s) in tri_of]
        bbox = gmsh.model.getBoundingBox(3, v)
    T = np.concatenate([tri_of[s] for s in surfs])
    own = np.concatenate([np.full(len(tri_of[s]), s) for s in surfs])
    P = X[T]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    A = 0.5 * np.linalg.norm(n, axis=1)
    n = n / (2 * A[:, None] + 1e-300)
    sign = _face_orientation(T, own, P)[own]
    n_out = sign[:, None] * n
    is_ref = np.isin(own, ref)
    diag = float(np.linalg.norm(np.subtract(bbox[3:], bbox[:3])))
    if thickness is None:
        L = min(diag, 20.0 * h)
        tr = _ray_hits(P, T, P.mean(1), -n_out, L, own, n_out)[is_ref]
        ok = np.isfinite(tr)
        if ok.mean() < 0.5:
            raise MidSurfaceError(f'Solo {ok.mean():.0%} de los rayos encuentran la otra cara de la pared: comprueba '
                                  'que las caras elegidas son un lado de una pared delgada, o da el espesor.')
        tr = np.where(ok, tr, np.median(tr[ok]))
    else:
        tr = np.full(int(is_ref.sum()), float(thickness))
        ok = np.ones(len(tr), bool)
    Tr = T[is_ref]
    nr, Ar = n_out[is_ref], A[is_ref]
    used = np.unique(Tr)
    new = np.full(len(X), -1, np.int64)
    new[used] = np.arange(len(used))
    acc_n = np.zeros((len(X), 3))
    acc_t = np.zeros(len(X))
    acc_w = np.zeros(len(X))
    for k in range(3):
        np.add.at(acc_n, Tr[:, k], Ar[:, None] * nr)
        np.add.at(acc_t, Tr[:, k], Ar * tr)
        np.add.at(acc_w, Tr[:, k], Ar)
    nn = acc_n[used] / (np.linalg.norm(acc_n[used], axis=1, keepdims=True) + 1e-300)
    tn = acc_t[used] / acc_w[used]
    Xm = (X[used] - 0.5 * tn[:, None] * nn) * scale_m
    tris = new[Tr]
    flip = (np.cross(X[Tr[:, 1]] - X[Tr[:, 0]], X[Tr[:, 2]] - X[Tr[:, 0]]) * nr).sum(1) < 0
    tris[flip] = tris[flip][:, [0, 2, 1]]                         # normal towards the reference side
    t_el = tn[new[Tr]].mean(1) * scale_m
    node_sets = {'all': np.arange(len(used))}
    in_patch = np.zeros(len(X), bool)
    in_patch[used] = True
    for s in surfs:
        nodes = np.unique(tri_of[s])
        nodes = nodes[in_patch[nodes]]
        if len(nodes):
            node_sets[f'F_{t2f.get(s, -s)}'] = new[nodes]
    report = {'faces': sorted(int(f) for f in faces), 'n_nodes': int(len(used)), 'n_elements': int(len(tris)),
              'measured': thickness is None, 'ray_hits': float(ok.mean()),
              'thickness_min_m': float(t_el.min()), 'thickness_median_m': float(np.median(t_el)),
              'thickness_max_m': float(t_el.max()), 'area_m2': float(Ar.sum() * scale_m ** 2),
              'edges': sorted(k for k in node_sets if k.startswith('F_') and int(k[2:]) not in set(map(int, faces))),
              'version': MIDSURFACE_VERSION}
    return {'nodes': Xm, 'tris': tris, 'node_sets': node_sets, 'thickness': t_el, 'report': report}
