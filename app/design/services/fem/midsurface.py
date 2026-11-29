"""Mid-surface of a thin-walled CAD part (FASE 11.7) — the shell mesh of a solid, DB-free (Gmsh in the caller's lock).

The user picks the CAD faces of **one side** of each wall (the reference side). Gmsh meshes the whole surface of the
solid in 2-D (order 1, or 2 for MITC6: mid nodes on the CAD surface), so the reference faces share their boundary nodes
with the side faces; the reference triangles are oriented outward (``mesh_repair._face_orientation``), the wall
thickness is measured per triangle by a ray along the inward normal to the opposite side (``mesh_repair._ray_hits``)
unless a thickness is given; a ray that runs on into a rib standing on the wall (more than ``OUTLIER`` × the median of
its CAD face) takes that median.

**Walls** (v2): the reference triangles are split into walls = connected groups whose normals turn by less than
``WALL_DEG`` across a shared edge (a curved wall stays one wall; a fold, a rib, a box corner separate them). Each wall
is offset by its own t/2 along its own area-weighted node normals (nodes shared by two walls are copied).
**Junctions**: a boundary node of a wall W whose distance to the mid-surface of another wall V is
≤ ½(t_V + t_W) (+ 10 %)
is moved within W's tangent plane (normal to its own normal) onto V's mid-surface — a rib picked on one side reaches the
plate's mid-surface, the two walls of an L corner both reach the intersection of their mid-planes. Moved nodes that
coincide (L corner, the shared node of a rib and a plate face picked on the same side) are **merged**; the others are
**tied** to the V element under them (u and θ = the element's interpolation at the foot: rigid motions exact) →
``ties`` {nodes, masters (k, nm), weights (k, nm)} for ``shell.solve``.

Node sets of the shell: ``F_<i>`` for every CAD face touching the patch — a side face (the wall's edge: supports and
edge loads are put on it as on a solid) or a reference face (its nodes: pressure on that face). Triangles are wound
with the normal towards the reference side, so a positive pressure (along −n) pushes on the reference side into the
wall like a solid's "positive into the body".
"""
from __future__ import annotations

import numpy as np

MIDSURFACE_VERSION = 2          # 2: walls, junctions (extension + merge + ties), thickness outliers, order 2
WALL_DEG = 30.0
OUTLIER = 2.0
TRIM_BAND = 3.0
_FLIP6 = [0, 2, 1, 5, 4, 3]


class MidSurfaceError(ValueError):
    pass


def mid_surface(brep: str, occ: dict, faces: list, h: float, scale_m: float, thickness: float | None = None,
                isolate: bool = False, order_curvature: int = 12, order: int = 1) -> dict:
    """``faces`` = CAD face indices of the reference sides, ``h`` mesh size and ``thickness`` in model units (None =
    measured); ``isolate`` = assembly: keep only the solid of ``occ['solids'][0]`` (``occ`` holds its faces); ``order``
    2 = 6-node triangles. → {nodes (m), tris, node_sets, thickness (per triangle, m), ties, report}."""
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep, match_faces
    if not faces:
        raise MidSurfaceError('Elige las caras de un lado de la pared (cara de referencia de la lámina).')
    etype = 9 if order == 2 else 2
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
        if order == 2:
            gmsh.model.mesh.setOrder(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        X = xyz.reshape(-1, 3)
        lk = np.full(int(tags.max()) + 1, -1, np.int64)
        lk[tags.astype(np.int64)] = np.arange(len(tags))
        tri_of = {}
        nper = 6 if order == 2 else 3
        for _, sf in gmsh.model.getEntities(2):
            _, en = gmsh.model.mesh.getElementsByType(etype, sf)
            if len(en):
                tri_of[int(sf)] = lk[en.astype(np.int64)].reshape(-1, nper)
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
    diag = float(np.linalg.norm(np.subtract(bbox[3:], bbox[:3])))
    out = build(X, T, own, ref, h, diag, thickness)
    Xm, tris, t_el, report, keep = out['nodes'], out['tris'], out['thickness'], out['report'], out['copies']
    node_sets = {'all': np.arange(len(Xm))}
    for s in surfs:
        nodes = np.unique(tri_of[s])
        sel = np.unique(np.concatenate([keep[n] for n in nodes if n in keep] or [np.zeros(0, np.int64)]))
        if len(sel):
            node_sets[f'F_{t2f.get(s, -s)}'] = sel.astype(np.int64)
    report.update(faces=sorted(int(f) for f in faces), area_m2=report['area_m2'] * scale_m ** 2,
                  thickness_min_m=float(t_el.min() * scale_m), thickness_median_m=float(np.median(t_el) * scale_m),
                  thickness_max_m=float(t_el.max() * scale_m), order=order,
                  edges=sorted(k for k in node_sets if k.startswith('F_') and int(k[2:]) not in set(map(int, faces))),
                  version=MIDSURFACE_VERSION)
    for w in report['walls']:
        w['thickness_median_m'] *= scale_m
    report['junction']['max_extension_m'] *= scale_m
    return {'nodes': Xm * scale_m, 'tris': tris, 'node_sets': node_sets, 'thickness': t_el * scale_m,
            'ties': out['ties'], 'report': report}


def _normals(X, T):
    P = X[T[:, :3]]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    A = 0.5 * np.linalg.norm(n, axis=1)
    return n / (2 * A[:, None] + 1e-300), A


def _walls(T3, nr, cos_wall):
    """Connected components of the reference triangles across edges where the normals turn < WALL_DEG."""
    m = len(T3)
    e = np.vstack([T3[:, [0, 1]], T3[:, [1, 2]], T3[:, [2, 0]]])
    tri = np.tile(np.arange(m), 3)
    key = np.sort(e, axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    key, tri = key[order], tri[order]
    same = (key[1:] == key[:-1]).all(1)
    a, b = tri[:-1][same], tri[1:][same]
    ok = (nr[a] * nr[b]).sum(1) > cos_wall
    parent = np.arange(m)

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j in zip(a[ok], b[ok]):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)
    roots = np.array([find(i) for i in range(m)])
    _, lab = np.unique(roots, return_inverse=True)
    return lab


def _boundary_nodes(T):
    """All nodes (corners + mids) on edges used by one triangle only."""
    if T.shape[1] == 6:
        E = T[:, [[0, 3, 1], [1, 4, 2], [2, 5, 0]]].reshape(-1, 3)
        key = np.sort(E[:, [0, 2]], axis=1)
    else:
        E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
        key = np.sort(E, axis=1)
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    return np.unique(E[cnt[inv.ravel()] == 1])


def _boundary_normals(X, T):
    """Boundary nodes of a wall and their in-plane outward normals (mean of the normals of the boundary edges at
    the node: a wall corner gets the diagonal)."""
    if T.shape[1] == 6:
        E = T[:, [[0, 3, 1], [1, 4, 2], [2, 5, 0]]]                   # (m, 3 edges, a m b)
    else:
        E = T[:, [[0, 1], [1, 2], [2, 0]]]
    m = len(T)
    Ef = E.reshape(m * 3, -1)
    el = np.repeat(np.arange(m), 3)
    key = np.sort(Ef[:, [0, -1]], axis=1)
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    bnd = cnt[inv.ravel()] == 1
    Ef, el = Ef[bnd], el[bnd]
    n, _ = _normals(X, T)
    a, b = X[Ef[:, 0]], X[Ef[:, -1]]
    nu = np.cross(b - a, n[el])
    cen = X[T[el, :3]].mean(1)
    nu *= np.where(((cen - 0.5 * (a + b)) * nu).sum(1) > 0, -1.0, 1.0)[:, None]
    nu /= np.linalg.norm(nu, axis=1, keepdims=True) + 1e-300
    acc = np.zeros_like(X)
    for k in range(Ef.shape[1]):
        np.add.at(acc, Ef[:, k], nu)
    nodes = np.unique(Ef)
    return nodes, acc[nodes] / (np.linalg.norm(acc[nodes], axis=1, keepdims=True) + 1e-300)


def _foot(p, P3, n):
    """Projection of p on the planes of triangles P3 (k, 3, 3) with normals n → (signed distance, (r, s), distance
    from the projection to the triangle)."""
    dist = ((p - P3[:, 0]) * n).sum(1)
    q = p - dist[:, None] * n
    e1, e2 = P3[:, 1] - P3[:, 0], P3[:, 2] - P3[:, 0]
    d = q - P3[:, 0]
    a11, a12, a22 = (e1 * e1).sum(1), (e1 * e2).sum(1), (e2 * e2).sum(1)
    b1, b2 = (d * e1).sum(1), (d * e2).sum(1)
    det = a11 * a22 - a12 ** 2
    r = (a22 * b1 - a12 * b2) / det
    s = (a11 * b2 - a12 * b1) / det
    rc, sc = np.clip(r, 0, 1), np.clip(s, 0, 1)
    over = rc + sc > 1
    tot = np.where(over, rc + sc, 1.0)
    rc, sc = rc / tot, sc / tot
    out = np.linalg.norm(q - (P3[:, 0] + rc[:, None] * e1 + sc[:, None] * e2), axis=1)
    return dist, np.column_stack([rc, sc]), out


def _weights(rs, nper):
    r, s = rs
    if nper == 3:
        return np.array([1 - r - s, r, s])
    from app.design.services.fem.shell6 import shape
    return shape(r, s)[0]


def build(X, T, own, ref, h, diag, thickness=None):
    """DB-free core (model units): Gmsh surface mesh of the solid (X, T 3 | 6 columns, own = surface tag per
    triangle) + reference surface tags → walls, offsets, junctions. → {nodes, tris, thickness, ties, copies (orig →
    new ids), report}."""
    from app.design.services.fem.mesh_repair import _face_orientation, _ray_hits
    T3 = T[:, :3]
    n, A = _normals(X, T)
    sign = _face_orientation(T3, own, X[T3])[own]
    n_out = sign[:, None] * n
    is_ref = np.isin(own, ref)
    Tr, nr, Ar, own_r = T[is_ref], n_out[is_ref], A[is_ref], own[is_ref]
    n_outlier = 0
    if thickness is None:
        L = min(diag, 20.0 * h)
        P = X[T3]
        tr = _ray_hits(P, T3, P.mean(1), -n_out, L, own, n_out)[is_ref]
        ok = np.isfinite(tr)
        if ok.mean() < 0.5:
            raise MidSurfaceError(f'Solo {ok.mean():.0%} de los rayos encuentran la otra cara de la pared: comprueba '
                                  'que las caras elegidas son un lado de una pared delgada, o da el espesor.')
        tr = np.where(ok, tr, np.median(tr[ok]))
        for f in np.unique(own_r):                                 # a ray running on into a rib on the other side
            sel = own_r == f
            med = np.median(tr[sel])
            bad = sel & (tr > OUTLIER * med)
            n_outlier += int(bad.sum())
            tr[bad] = med
        hits = float(ok.mean())
    else:
        tr = np.full(len(Tr), float(thickness))
        hits = 1.0
    wall = _walls(Tr[:, :3], nr, np.cos(np.radians(WALL_DEG)))
    nw = int(wall.max()) + 1
    nper = T.shape[1]
    # one copy of each node per wall
    Xn, tn, nn, wall_of, orig_of = [], [], [], [], []
    tris = np.zeros_like(Tr)
    copies: dict = {}
    base = 0
    walls_rep = []
    for w in range(nw):
        sel = wall == w
        Tw = Tr[sel]
        used = np.unique(Tw)
        loc = np.full(len(X), -1, np.int64)
        loc[used] = np.arange(len(used))
        acc_n, acc_t, acc_w = np.zeros((len(used), 3)), np.zeros(len(used)), np.zeros(len(used))
        for k in range(nper):
            np.add.at(acc_n, loc[Tw[:, k]], Ar[sel, None] * nr[sel])
            np.add.at(acc_t, loc[Tw[:, k]], Ar[sel] * tr[sel])
            np.add.at(acc_w, loc[Tw[:, k]], Ar[sel])
        nnode = acc_n / (np.linalg.norm(acc_n, axis=1, keepdims=True) + 1e-300)
        tnode = acc_t / acc_w
        Xn.append(X[used] - 0.5 * tnode[:, None] * nnode)
        tn.append(tnode)
        nn.append(nnode)
        wall_of.append(np.full(len(used), w))
        orig_of.append(used)
        tris[sel] = base + loc[Tw]
        for o, i in zip(used, base + np.arange(len(used))):
            copies.setdefault(int(o), []).append(int(i))
        walls_rep.append({'wall': w, 'n_elements': int(sel.sum()), 'faces': sorted({int(f) for f in own_r[sel]}),
                          'thickness_median_m': float(np.median(tr[sel]))})
        base += len(used)
    Xm, tnode, nnode = np.vstack(Xn), np.concatenate(tn), np.vstack(nn)
    wall_n = np.concatenate(wall_of)
    flip = (np.cross(X[Tr[:, 1]] - X[Tr[:, 0]], X[Tr[:, 2]] - X[Tr[:, 0]]) * nr).sum(1) < 0
    tris[flip] = tris[flip][:, _FLIP6 if nper == 6 else [0, 2, 1]]   # normal towards the reference side
    t_el = tr.copy()
    junction = {'walls': nw, 'moved': 0, 'merged': 0, 'tied': 0, 'max_extension_m': 0.0}
    ties = {'nodes': np.zeros(0, np.int64), 'masters': np.zeros((0, nper), np.int64), 'weights': np.zeros((0, nper))}
    if nw > 1:
        Xm, tris, ties, junction, remap = _junctions(Xm, tris, wall, wall_n, tnode, nnode, t_el, h)
        copies = {o: sorted({int(remap[i]) for i in c}) for o, c in copies.items()}
    report = {'n_nodes': int(len(Xm)), 'n_elements': int(len(tris)), 'measured': thickness is None,
              'ray_hits': hits, 'thickness_outliers': n_outlier, 'area_m2': float(Ar.sum()), 'walls': walls_rep,
              'junction': junction}
    return {'nodes': Xm, 'tris': tris, 'thickness': t_el, 'ties': ties,
            'copies': {o: np.asarray(c, np.int64) for o, c in copies.items()}, 'report': report}


def _junctions(Xm, tris, wall, wall_n, tnode, nnode, t_el, h):
    """Extend wall boundaries onto neighbouring mid-surfaces, merge coincident ends, tie the rest."""
    from scipy.spatial import cKDTree
    nper = tris.shape[1]
    cos_par = np.cos(np.radians(WALL_DEG))
    n_el, _ = _normals(Xm, tris)
    cen = Xm[tris[:, :3]].mean(1)
    tree = cKDTree(cen)
    reach = 1.5 * h + float(t_el.max())
    moved = {}
    for w in np.unique(wall):
        for b, ob in zip(*_boundary_normals(Xm, tris[wall == w])):
            p, nw_ = Xm[b], nnode[b]
            cand = np.asarray(tree.query_ball_point(p, reach), np.int64)
            cand = cand[wall[cand] != w]
            if not len(cand):
                continue
            nv = n_el[cand]
            par = np.abs((nv * nw_).sum(1)) > cos_par
            dist, _, off = _foot(p, Xm[tris[cand, :3]], nv)
            lim = 0.55 * (t_el[cand] + tnode[b]) + 1e-12
            ok = ~par & (np.abs(dist) <= lim) & (off <= lim + 0.5 * h)
            if not ok.any():
                continue
            d = -dist[:, None] * (nv - (nv * nw_).sum(1)[:, None] * nw_)
            dn = np.linalg.norm(d, axis=1)
            ok &= dn > 1e-300
            if not ok.any():
                continue
            dh = d / np.maximum(dn, 1e-300)[:, None]
            ok &= np.abs(dh @ ob) > 0.5               # across the wall's end (extend or trim), never along it
            alpha = -dist / np.where(ok, (nv * dh).sum(1), 1.0)
            alpha = np.where(ok & (alpha >= -1e-12), alpha, np.inf)
            j = int(np.argmin(alpha))
            if np.isfinite(alpha[j]):
                moved[int(b)] = (p + alpha[j] * dh[j], int(wall[cand[j]]), float(alpha[j]),
                                 bool(dh[j] @ ob < 0))
    junction = {'walls': int(wall.max()) + 1, 'moved': len(moved), 'merged': 0, 'tied': 0,
                'max_extension_m': max([m[2] for m in moved.values()], default=0.0)}
    X2 = Xm.copy()
    for b, (q, _, _, _) in moved.items():
        X2[b] = q
    # a trim (the mid-planes meet inside the wall's footprint) is spread over a band TRIM_BAND × its length, so the
    # boundary rows are compressed instead of folded when the elements are smaller than the trim
    trims = np.asarray([b for b, mv_ in moved.items() if mv_[3]], np.int64)
    if len(trims):
        for w in np.unique(wall_n[trims]):
            tb = trims[wall_n[trims] == w]
            dl = X2[tb] - Xm[tb]
            nodes = np.flatnonzero((wall_n == w))
            nodes = nodes[~np.isin(nodes, list(moved))]
            if not len(nodes):
                continue
            r, k = cKDTree(Xm[tb]).query(Xm[nodes])
            R = TRIM_BAND * np.linalg.norm(dl[k], axis=1)
            f = np.clip(1 - r / np.maximum(R, 1e-300), 0, 1)
            X2[nodes] += f[:, None] * dl[k]
    # merge coincident nodes of different walls (L corners, shared junction nodes)
    tol = 1e-3 * h
    parent = np.arange(len(X2))
    mv = np.asarray(sorted(moved), np.int64)
    if len(mv):
        tr2 = cKDTree(X2)
        for b in mv:
            for k in tr2.query_ball_point(X2[b], tol):
                if k != b and wall_n[k] != wall_n[b]:
                    ra, rb = parent[b], parent[k]
                    while parent[ra] != ra:
                        ra = parent[ra]
                    while parent[rb] != rb:
                        rb = parent[rb]
                    if ra != rb:
                        parent[max(ra, rb)] = min(ra, rb)
    root = parent.copy()
    for i in range(len(root)):
        r = i
        while parent[r] != r:
            r = parent[r]
        root[i] = r
    merged_nodes = {int(b) for b in mv if (root == root[b]).sum() > 1}
    junction['merged'] = len(merged_nodes)
    keep, remap = np.unique(root, return_inverse=True)
    Xc = X2[keep]
    tris_c = remap[tris]
    n_c, _ = _normals(Xc, tris_c)
    tree_c = cKDTree(Xc[tris_c[:, :3]].mean(1))
    t_nodes, t_mast, t_w = [], [], []
    for b, (q, v, _, _) in moved.items():
        if b in merged_nodes:
            continue
        nb = int(remap[b])
        cand = np.asarray(tree_c.query_ball_point(q, 1.5 * h), np.int64)
        cand = cand[wall[cand] == v]
        cand = cand[~(tris_c[cand] == nb).any(1)]
        if not len(cand):
            continue
        dist, rs, off = _foot(q, Xc[tris_c[cand, :3]], n_c[cand])
        j = int(np.argmin(np.abs(dist) + off))
        t_nodes.append(nb)
        t_mast.append(tris_c[cand[j]])
        t_w.append(_weights(rs[j], nper))
    junction['tied'] = len(t_nodes)
    ties = {'nodes': np.asarray(t_nodes, np.int64), 'masters': np.asarray(t_mast, np.int64).reshape(-1, nper),
            'weights': np.asarray(t_w, float).reshape(-1, nper)}
    return Xc, tris_c, ties, junction, remap
