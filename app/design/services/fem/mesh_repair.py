"""Robustness and quality tools of the CAD mesher (cad_mesh), no Gmsh import at module level.

Audit 2026-11-24 on the 7 example parts (default size, T10): 3 parts did not mesh with any 3-D algorithm
("PLC Error: a segment and a facet intersect" / "overlapping facets"), and all 4 that meshed lost their curved T10
(12–149 inverted elements → the whole mesh fell back to straight mid nodes). Findings:

- the self-intersections are **between neighbouring CAD faces that meet almost tangentially or in a cusp** (a
  B-spline against a cone, a cylinder against a plane): a coarse triangle of the curved face crosses the other face
  by its chordal error. Changing the 2-D or 3-D algorithm, OCC healing, Netgen or a finer global minimum size did
  not mesh any of them.
- **repair loop** (``surface_intersections`` → local size on the shared curves, then compound): mesh in 2-D, find
  the intersecting triangle pairs, put a Distance + Threshold size field on the curves both faces share (halved per
  round, ≥ h/8, ≤ 2 rounds per pair); if the pair still collides (tangent faces never separate by refinement) or
  the 3-D mesher names two surfaces ("overlapping facets on surface a surface b"), mesh them as one Gmsh compound
  (virtual topology: ``Mesh.CompoundClassify`` puts the triangles back on the original CAD faces, so face sets and
  the face bridge stay valid). While repair fields are active the global curvature size is replaced by per-face
  ``Constant`` fields clamped at the usual minimum, so lowering ``MeshSizeMin`` for the repair does not refine
  every fillet of the part (82K → 51K tets on "Cuerpo").
- **inverted T10** are almost only boundary tets with all 4 corners on the surface whose curved mid nodes fold the
  element: ``straighten_invalid_t10`` straightens the mid nodes of those elements only (iterated), the rest keeps
  the CAD curvature. Gmsh's HighOrderOptimize took > 500 s on a 50K-tet part.
- slivers (dihedral < 5°) are boundary "caps" over creases between near-tangent faces (all 4 corners on two CAD
  faces): no optimiser can move them (Gmsh Optimize, Netgen do not). HXT leaves the fewest; they are reported by
  ``tet_quality``.
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem import tet_batch as tb


# ── surface self-intersections ───────────────────────────────────────────────

def _seg_tri(p0, p1, a, b, c):
    """Proper segment–triangle intersection (Möller–Trumbore, interior points only), vectorised."""
    d = p1 - p0
    e1, e2 = b - a, c - a
    pv = np.cross(d, e2)
    det = (e1 * pv).sum(1)
    scale = np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1) * np.linalg.norm(d, axis=1) + 1e-300
    ok = np.abs(det) > 1e-12 * scale
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    tv = p0 - a
    u = (tv * pv).sum(1) * inv
    qv = np.cross(tv, e1)
    v = (d * qv).sum(1) * inv
    t = (e2 * qv).sum(1) * inv
    m = 1e-9
    return ok & (u > m) & (v > m) & (u + v < 1 - m) & (t > m) & (t < 1 - m)


def candidate_pairs(P: np.ndarray):
    """Triangle pairs (i < j) whose bounding boxes overlap: uniform grid of cell 2 × median triangle extent."""
    lo, hi = P.min(1), P.max(1)
    ext = (hi - lo).max(1)
    cell = 2.0 * float(np.median(ext)) or 1.0
    o = lo.min(0)
    c0 = np.floor((lo - o) / cell).astype(np.int64)
    n = np.floor((hi - o) / cell).astype(np.int64) - c0 + 1
    cnt = n.prod(1)
    tri = np.repeat(np.arange(len(P)), cnt)
    off = np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    nn = n[tri]
    ix = c0[tri, 0] + off % nn[:, 0]
    iy = c0[tri, 1] + (off // nn[:, 0]) % nn[:, 1]
    iz = c0[tri, 2] + off // (nn[:, 0] * nn[:, 1])
    key = (ix * 73856093) ^ (iy * 19349663) ^ (iz * 83492791)
    order = np.argsort(key, kind='stable')
    key, tri = key[order], tri[order]
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    sizes = np.diff(np.r_[starts, len(key)])
    I, J = [], []
    for k in np.unique(sizes[sizes > 1]):
        grp = tri[starts[sizes == k][:, None] + np.arange(k)]
        a, b = np.triu_indices(int(k), 1)
        I.append(grp[:, a].ravel())
        J.append(grp[:, b].ravel())
    if not I:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    I, J = np.concatenate(I), np.concatenate(J)
    pr = np.unique(np.minimum(I, J) * len(P) + np.maximum(I, J))
    i, j = pr // len(P), pr % len(P)
    ov = ((lo[i] <= hi[j]) & (lo[j] <= hi[i])).all(1)
    return i[ov], j[ov]


def triangle_intersections(X: np.ndarray, T: np.ndarray):
    """Pairs of triangles (not sharing a vertex) that cross each other → (i, j) index arrays."""
    P = X[T]
    i, j = candidate_pairs(P)
    share = (T[i][:, :, None] == T[j][:, None, :]).any((1, 2))
    i, j = i[~share], j[~share]
    hit = np.zeros(len(i), bool)
    for A, B in ((i, j), (j, i)):
        for k in range(3):
            hit |= _seg_tri(P[A, k], P[A, (k + 1) % 3], P[B, 0], P[B, 1], P[B, 2])
    return i[hit], j[hit]


def surface_intersections(gmsh) -> dict:
    """{(surface a, surface b): number of crossing triangle pairs} of the current Gmsh 2-D mesh."""
    tris, owner = [], []
    for _, s in gmsh.model.getEntities(2):
        _, en = gmsh.model.mesh.getElementsByType(2, s)
        if len(en):
            tris.append(en.reshape(-1, 3))
            owner.append(np.full(len(en) // 3, s))
    if not tris:
        return {}
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    lk = np.full(int(tags.max()) + 1, -1, np.int64)
    lk[tags.astype(np.int64)] = np.arange(len(tags))
    T = lk[np.concatenate(tris).astype(np.int64)]
    own = np.concatenate(owner)
    i, j = triangle_intersections(xyz.reshape(-1, 3), T)
    out: dict = {}
    vols = {}                      # assemblies: the contact faces of two solids touch, they are not a defect
    for a, b in zip(own[i], own[j]):
        k = (int(min(a, b)), int(max(a, b)))
        for s in k:
            if s not in vols:
                vols[s] = set(gmsh.model.getAdjacencies(2, s)[0].tolist())
        if vols[k[0]] and vols[k[1]] and not vols[k[0]] & vols[k[1]]:
            continue
        out[k] = out.get(k, 0) + 1
    return out


def surface_fidelity(gmsh, h: float, area_tol: float = 1.0, chord_tol: float = 0.5) -> list[dict]:
    """Faces whose 2-D mesh does not follow the CAD surface: mesh area > CAD area · (1 + area_tol) or a triangle
    centroid farther than chord_tol · h from the surface. Seen on "Cuerpo": two 90° cylinder bands whose B-spline
    trimming curves have a bad parametric image — Frontal-Delaunay / Delaunay (they mesh in (u, v)) produced
    triangles spanning the whole arc (edges 112 mm for h 9.7, 6.5× the face area, +1.3 % part volume); MeshAdapt
    (3-D) meshes them correctly. The chord is the criterion; the area (× 2) is only a backstop: small faces bounded by
    concave arcs (fillet traces) legitimately have a polygon area 3–23 % above the CAD area."""
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    if not len(tags):
        return []
    X = xyz.reshape(-1, 3)
    lk = np.full(int(tags.max()) + 1, -1, np.int64)
    lk[tags.astype(np.int64)] = np.arange(len(tags))
    bad = []
    for _, s in gmsh.model.getEntities(2):
        _, en = gmsh.model.mesh.getElementsByType(2, s)
        if not len(en):
            continue
        P = X[lk[en.astype(np.int64)].reshape(-1, 3)]
        area = 0.5 * float(np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1).sum())
        try:
            cad = float(gmsh.model.occ.getMass(2, s))
        except Exception:
            cad = 0.0
        c = P.mean(1)
        try:
            cp = np.asarray(gmsh.model.getClosestPoint(2, s, c.ravel().tolist())[0]).reshape(-1, 3)
            chord = float(np.linalg.norm(cp - c, axis=1).max())
        except Exception:
            chord = 0.0
        if (cad > 0 and area > cad * (1 + area_tol)) or chord > chord_tol * h:
            bad.append({'surface': int(s), 'area_ratio': round(area / cad, 3) if cad > 0 else None,
                        'chord': round(chord, 4)})
    return bad


def _ray_t(o, d, a, b, c):
    """Ray o + t d (unit d) against triangles (a, b, c): hit distance t > 0, inf if none (vectorised)."""
    e1, e2 = b - a, c - a
    pv = np.cross(d, e2)
    det = (e1 * pv).sum(1)
    ok = np.abs(det) > 1e-14 * (np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1) + 1e-300)
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    tv = o - a
    u = (tv * pv).sum(1) * inv
    qv = np.cross(tv, e1)
    v = (d * qv).sum(1) * inv
    t = (e2 * qv).sum(1) * inv
    hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > 1e-9)
    return np.where(hit, t, np.inf)


def _ray_hits(P, T, c, d, L, own, n_out, min_cos=0.3, chunk=2000):
    """First hit distance of rays c + t d (t ≤ L) on triangles P (k,3,3). Ignored: triangles sharing a vertex
    with the ray's own triangle (row i of T), triangles of the same CAD face (``own``: on a concave face the chord
    centroid lies outside the solid and the ray hits the neighbouring chords at about the sagitta) and grazing hits
    where the ray does not leave the solid through the triangle (outward normal ``n_out`` · d ≤ ``min_cos``: the
    adjacent face at a corner). Uniform grid of cell L: triangles in every cell their box touches,
    each ray tests the triangles of the ≤ 8 cells its box touches; rays in chunks (bounded memory)."""
    lo, hi = P.min(1), P.max(1)
    o = np.minimum(lo.min(0), (c - L).min(0)) - L
    cell = float(L)
    dims = np.floor((np.maximum(hi.max(0), (c + L).max(0)) - o) / cell).astype(np.int64) + 2

    def key(ix, iy, iz):
        return ix + dims[0] * (iy + dims[1] * iz)
    c0 = np.floor((lo - o) / cell).astype(np.int64)
    n = np.floor((hi - o) / cell).astype(np.int64) - c0 + 1
    cnt = n.prod(1)
    tri = np.repeat(np.arange(len(P)), cnt)
    off = np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    nn = n[tri]
    k = key(c0[tri, 0] + off % nn[:, 0], c0[tri, 1] + (off // nn[:, 0]) % nn[:, 1],
            c0[tri, 2] + off // (nn[:, 0] * nn[:, 1]))
    order = np.argsort(k, kind='stable')
    ks, ts = k[order], tri[order]
    t = np.full(len(c), np.inf)
    e = c + L * d
    rlo = np.floor((np.minimum(c, e) - o) / cell).astype(np.int64)
    rhi = np.floor((np.maximum(c, e) - o) / cell).astype(np.int64)
    corners = np.array([[i, j, m] for i in (0, 1) for j in (0, 1) for m in (0, 1)])
    for a in range(0, len(c), chunk):
        r = np.arange(a, min(a + chunk, len(c)))
        cells = np.minimum(rlo[r, None, :] + corners[None], rhi[r, None, :])          # (n,8,3), duplicates ok
        kk = key(cells[..., 0], cells[..., 1], cells[..., 2])
        kk = np.sort(kk, axis=1)
        keep = np.ones_like(kk, bool)
        keep[:, 1:] = kk[:, 1:] != kk[:, :-1]
        ray = np.repeat(r, keep.sum(1))
        kk = kk[keep]
        s0, s1 = np.searchsorted(ks, kk, 'left'), np.searchsorted(ks, kk, 'right')
        m = s1 - s0
        if not m.sum():
            continue
        ray = np.repeat(ray, m)
        idx = np.repeat(s0, m) + (np.arange(int(m.sum())) - np.repeat(np.cumsum(m) - m, m))
        tr = ts[idx]
        ok = (own[tr] != own[ray]) & ((n_out[tr] * d[ray]).sum(1) > min_cos)
        ray, tr = ray[ok], tr[ok]
        ok = ~(T[tr][:, :, None] == T[ray][:, None, :]).any((1, 2))
        ray, tr = ray[ok], tr[ok]
        hit = _ray_t(c[ray], d[ray], P[tr, 0], P[tr, 1], P[tr, 2])
        hit[hit > L] = np.inf
        np.minimum.at(t, ray, hit)
    return t


def _face_orientation(T, own, P) -> dict:
    """Per CAD face ±1 so that (winding normal × sign) points out of the solid, from the conforming 2-D mesh alone:
    two faces are oriented alike when they run their shared mesh edges in opposite directions (majority over the
    edges; edges with ≠ 2 triangles are skipped), propagated breadth-first, then the global sign from the signed
    volume. Gmsh's oriented boundary signs do not follow the mesh winding (signed volume 2.6× off on Cuerpo) and
    isInside votes cost ~0.05 s per point. → array indexed by surface tag."""
    a, b = np.concatenate([T[:, 0], T[:, 1], T[:, 2]]), np.concatenate([T[:, 1], T[:, 2], T[:, 0]])
    tri = np.tile(np.arange(len(T)), 3)
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    fwd = a < b
    order = np.lexsort((hi, lo))
    lo, hi, fwd, tri = lo[order], hi[order], fwd[order], tri[order]
    start = np.r_[True, (lo[1:] != lo[:-1]) | (hi[1:] != hi[:-1])]
    gid = np.cumsum(start) - 1
    cnt = np.bincount(gid)
    first = np.flatnonzero(start)
    two = cnt[gid[first]] == 2
    i, j = first[two], first[two] + 1
    fi, fj = own[tri[i]], own[tri[j]]
    cross = fi != fj
    fi, fj, rel = fi[cross], fj[cross], np.where(fwd[i][cross] == fwd[j][cross], -1, 1)
    votes: dict = {}
    for x, y, r in zip(fi.tolist(), fj.tolist(), rel.tolist()):
        votes.setdefault((x, y), 0)
        votes[(x, y)] += r
    nbr: dict = {}
    for (x, y), v in votes.items():
        r = 1 if v >= 0 else -1
        nbr.setdefault(x, []).append((y, r))
        nbr.setdefault(y, []).append((x, r))
    o = np.zeros(int(own.max()) + 1)
    for seed in np.unique(own):
        if o[seed]:
            continue
        o[seed] = 1
        stack = [int(seed)]
        while stack:
            f = stack.pop()
            for g, r in nbr.get(f, ()):
                if not o[g]:
                    o[g] = o[f] * r
                    stack.append(g)
    vol6 = np.einsum('ij,ij->i', P[:, 0], np.cross(P[:, 1], P[:, 2]))
    if (o[own] * vol6).sum() < 0:
        o = -o
    return o


def surface_thickness(gmsh, h: float, layers: int, q: float = 0.25) -> dict:
    """Wall thickness per CAD face of the current 2-D mesh: from every triangle centroid a ray along the inward
    normal to the first triangle it hits (not sharing a vertex with it), up to layers · h (thicker walls never need
    a smaller size); the face value is the ``q`` quantile of its rays (rays at concave corners hit the adjacent face
    early: a low quantile, not the minimum). Inward from the winding, oriented per face by ``_face_orientation``.
    → {surface: (thickness, median triangle edge, area)} for faces where at least 30 % of the rays hit.
    Assemblies: measured solid by solid (a ray must not cross into the neighbouring part); a face shared by two
    solids keeps the smaller value."""
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    vols = gmsh.model.getEntities(3)
    if not len(tags) or not vols:
        return {}
    X = xyz.reshape(-1, 3)
    lk = np.full(int(tags.max()) + 1, -1, np.int64)
    lk[tags.astype(np.int64)] = np.arange(len(tags))
    tri_of = {}
    for _, sf in gmsh.model.getEntities(2):
        _, en = gmsh.model.mesh.getElementsByType(2, sf)
        if len(en):
            tri_of[sf] = lk[en.astype(np.int64)].reshape(-1, 3)
    out: dict = {}
    for _, v in vols:
        surfs = [int(s) for s in gmsh.model.getAdjacencies(3, v)[1] if int(s) in tri_of]
        if not surfs:
            continue
        T = np.concatenate([tri_of[s] for s in surfs])
        own = np.concatenate([np.full(len(tri_of[s]), s) for s in surfs])
        for sf, val in _solid_thickness(X, T, own, h, layers, q).items():
            if sf not in out or val[0] < out[sf][0]:
                out[sf] = val
    return out


def _solid_thickness(X, T, own, h: float, layers: int, q: float) -> dict:
    P = X[T]
    c = P.mean(1)
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-300
    edge = np.linalg.norm(P - np.roll(P, 1, axis=1), axis=2).max(1)
    sign = _face_orientation(T, own, P)[own]                   # +1: winding normal points out of the solid
    n_out = sign[:, None] * n
    t = _ray_hits(P, T, c, -n_out, layers * h, own, n_out)
    area = 0.5 * np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1)
    out = {}
    for sf in np.unique(own):
        m = own == sf
        tt = t[m]
        if np.isfinite(tt).mean() >= 0.3:
            out[int(sf)] = (float(np.quantile(tt[np.isfinite(tt)], q)), float(np.median(edge[m])),
                            float(area[m].sum()))
    return out


def face_radius(gmsh, s: int):
    """Smallest principal radius of curvature of a surface, sampled on a 5×5 parametric grid (None if flat)."""
    try:
        (u0, v0), (u1, v1) = gmsh.model.getParametrizationBounds(2, s)
        a = np.linspace(0.1, 0.9, 5)
        uu, vv = np.meshgrid(u0 + a * (u1 - u0), v0 + a * (v1 - v0))
        uv = np.column_stack([uu.ravel(), vv.ravel()]).ravel().tolist()
        k1, k2, _, _ = gmsh.model.getPrincipalCurvatures(s, uv)
        k = float(np.nanmax(np.abs(np.r_[k1, k2])))
        return 1.0 / k if k > 1e-12 else None
    except Exception:
        return None


# ── T10 validity ─────────────────────────────────────────────────────────────

def _check_points():
    from app.design.services.fem.error_estimator import QUAD_PTS
    return np.vstack([tb.GAUSS_TET4, QUAD_PTS])


def invalid_t10(nodes: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """Mask of T10 elements with det J ≤ 0 (relative to the straight-sided volume) at any check point: the solver's
    4-point rule and the 14-point degree-5 rule of the error estimator."""
    X = nodes[tets]
    X0 = X[:, :4]
    v6 = np.abs(np.einsum('ij,ij->i', np.cross(X0[:, 1] - X0[:, 0], X0[:, 2] - X0[:, 0]), X0[:, 3] - X0[:, 0]))
    bad = np.zeros(len(tets), bool)
    for p in _check_points():
        J = np.einsum('kn,mnj->mkj', tb.dshape('T10', p), X)
        bad |= np.linalg.det(J) <= 1e-6 * v6
    return bad


def straighten_invalid_t10(nodes: np.ndarray, tets: np.ndarray, max_iter: int = 20) -> tuple[np.ndarray, int]:
    """Move the mid nodes of invalid T10 to their edge midpoints, element by element, until every element is valid.
    Shared mid nodes straighten the neighbour's edge too, which never makes a valid straight-ish element invalid in
    practice; iterate anyway. Returns (nodes, number of straightened elements). Raises if some stay invalid."""
    nodes = np.array(nodes, dtype=float, copy=True)
    done = np.zeros(len(tets), bool)
    for _ in range(max_iter):
        bad = invalid_t10(nodes, tets)
        if not bad.any():
            return nodes, int(done.sum())
        el = tets[bad]
        e = tb.T10_EDGES
        mids = el[:, 4:]
        nodes[mids.ravel()] = (0.5 * (nodes[el[:, e[:, 0]]] + nodes[el[:, e[:, 1]]])).reshape(-1, 3)
        done |= bad
    raise ValueError(f'{int(invalid_t10(nodes, tets).sum())} T10 elements stay inverted after straightening')


# ── quality report ───────────────────────────────────────────────────────────

def tet_quality(nodes: np.ndarray, tets: np.ndarray) -> dict:
    """Corner-tet quality: minimum dihedral angle and mean-ratio η = 12 (3V)^(2/3) / Σ l² (1 = regular)."""
    P = nodes[tets[:, :4]]
    dmin = np.full(len(P), np.pi)
    for a, b, c, d in ((0, 1, 2, 3), (0, 2, 1, 3), (0, 3, 1, 2), (1, 2, 0, 3), (1, 3, 0, 2), (2, 3, 0, 1)):
        e = P[:, b] - P[:, a]
        e = e / np.linalg.norm(e, axis=1, keepdims=True)
        u = P[:, c] - P[:, a]
        v = P[:, d] - P[:, a]
        u = u - (u * e).sum(1, keepdims=True) * e
        v = v - (v * e).sum(1, keepdims=True) * e
        cos = (u * v).sum(1) / (np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1) + 1e-300)
        dmin = np.minimum(dmin, np.arccos(np.clip(cos, -1, 1)))
    dmin = np.degrees(dmin)
    vol = np.abs(np.einsum('ij,ij->i', np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), P[:, 3] - P[:, 0])) / 6
    l2 = sum(((P[:, b] - P[:, a]) ** 2).sum(1) for a, b in tb.T10_EDGES)
    eta = 12 * (3 * vol) ** (2 / 3) / np.maximum(l2, 1e-300)
    return {'dihedral_min_deg': round(float(dmin.min()), 3), 'n_dihedral_lt_5': int((dmin < 5).sum()),
            'n_dihedral_lt_10': int((dmin < 10).sum()), 'mean_ratio_min': round(float(eta.min()), 4),
            'mean_ratio_mean': round(float(eta.mean()), 4), 'n_mean_ratio_lt_0_1': int((eta < 0.1).sum())}
