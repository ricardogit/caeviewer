"""RBF mesh morphing: change the geometry of a meshed study without re-meshing.

Handles = groups of boundary faces (CAD faces ``F_<i>`` or named parametric faces) moved by
``translate`` (amount × unit direction) or ``normal`` (offset along the outward normal; positive adds material: a
plate face moves out, a hole shrinks). Anchors = faces held fixed; by default, per handle, every face set that
shares no node with it (faces touching the handle are free and stretch). Interior and free-boundary nodes follow a
cubic polyharmonic RBF φ(r) = r³ with a linear polynomial tail: it reproduces linear fields exactly (stretching a
beam by moving its end face is an exact affine map) and is smooth elsewhere.

Spec (``spec['morph']``, lengths in m):
    {'handles': [{'kind': 'translate' | 'normal' | 'ffd' | 'curve', 'face_set': [names], 'direction': [x, y, z],
                  'amount': a, …}],
     'anchors': [names] | None, 'constraints': [...], 'keep_clearances': bool}

The displacement is linear in the amounts: d = Σ aᵢ Uᵢ with Uᵢ the unit field of handle i (all handles share one
factorised RBF system), so a parametric study can precompute the Uᵢ once (``unit_fields``).

Normal offset of several faces in one handle: at a node shared by faces with normals n_k the displacement d solves
n_k·d = a for every k in the least-squares sense (pseudo-inverse of Σ n_k n_kᵀ): a convex box edge moves by
a(n₁ + n₂) (both faces stay planar), tangent faces (fillet + plane) by a·n. Each handle has its own anchors
(default: faces sharing no node with *that* handle) and leaves the other handles' faces free, so perpendicular
offsets in two parameters superpose to the same edge motion as one handle with both faces.

FASE 11.5 adds two handle kinds — ``ffd`` (free-form deformation: Bernstein control box, ``box`` [[lo], [hi]] m |
None = the mesh box, ``degree`` l | [l, m, n], ``moves`` [{index [i, j, k], direction [x, y, z]}]) and ``curve``
(feature curve: ``points`` polyline, ``radius``, ``face_set``, optional ``direction`` / ``weights``) — and, on the morph,
``constraints`` [{kind hole | flat | straight | rigid, face_set, label}] (the feature nodes take the closest motion
that keeps the feature, to first order, spread by a second RBF) and ``keep_clearances`` (+ ``clearance_tol``):
in an assembly the bodies resting on a moved body follow it rigidly (stack-up), bodies held by anchors deform with
their contact face following, the rest stay. Joint points of the spec follow the mesh (``follow_points``).

After morphing: no corner tetrahedron may invert (MorphError, with the smallest volume ratio); T10 elements whose
moved mid nodes fold are straightened locally (mesh_repair.straighten_invalid_t10).
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem import tet_batch as tb

MAX_CENTERS = 2500          # dense RBF system size (LU ~0.3 s); more centres add little for smooth fields
EVAL_CHUNK = 4000
MIN_VOLUME_RATIO = 0.02     # below this a corner tet is considered collapsed


class MorphError(ValueError):
    pass


def _names(fs) -> list:
    if fs is None:
        return []
    return list(fs) if isinstance(fs, (list, tuple)) else [fs]


def _tris(mesh, name: str) -> np.ndarray:
    if name not in mesh.face_sets:
        raise MorphError(f'Morphing: la cara "{name}" no existe en la malla del estudio.')
    return mesh.face_sets[name]


_TRI6_NODES = ((0, 0), (1, 0), (0, 1), (0.5, 0), (0.5, 0.5), (0, 0.5))
_DTRI6 = np.array([tb.dshape_tri(2, r, s_) for r, s_ in _TRI6_NODES])          # (6 nodes, 2, 6)


def _face_node_normals(mesh, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(nodes, unit outward normal per node) of one face, averaged over its triangles with Jacobian weights. T10
    faces use the quadratic triangle geometry at each node: flat chord triangles on a cylinder tilt by O(h/R) out
    of the radial direction, and at the rim of a hole that tilt lifts the adjacent plane face."""
    sign = tb.outward_sign(mesh.nodes, mesh.elements, tris)[:, None, None]
    X = mesh.nodes[tris]                                                      # (k, 3|6, 3)
    if tris.shape[1] == 6:
        T = np.einsum('jdn,knc->kjdc', _DTRI6, X)                             # (k, 6, 2, 3)
        n = np.cross(T[:, :, 0], T[:, :, 1]) * sign
    else:
        n = np.repeat(np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0])[:, None], 3, axis=1) * sign
    ids, loc = np.unique(tris, return_inverse=True)
    acc = np.zeros((len(ids), 3))
    np.add.at(acc, loc.reshape(tris.shape).ravel(), n.reshape(-1, 3))
    acc /= np.linalg.norm(acc, axis=1, keepdims=True) + 1e-300
    return ids, acc


TANGENT_COS = np.cos(np.radians(30))      # an adjacent face this close to tangent is not used as a slide plane


def _handle_values(mesh, h: dict) -> tuple[np.ndarray, np.ndarray]:
    """(node ids, (k, 3) displacement per unit amount) of one handle. Normal offset: at every node the
    displacement solves n_k·d = 1 for the handle faces through it and n_f·d = 0 for the other (non-tangent) faces
    through it, in the least-squares sense — edge nodes slide along the adjacent faces, which stay in place."""
    names = _names(h.get('face_set'))
    if not names:
        raise MorphError('Morphing: cada parámetro geométrico necesita al menos una cara.')
    kind = h.get('kind', 'translate')
    if kind == 'translate':
        d = np.asarray(h.get('direction') or [0, 0, 0], float)
        if d.shape != (3,) or np.linalg.norm(d) == 0:
            raise MorphError('Morphing: la traslación necesita una dirección no nula [x, y, z].')
        ids = np.unique(np.concatenate([_tris(mesh, n) for n in names]))
        return ids, np.tile(d / np.linalg.norm(d), (len(ids), 1))
    if kind != 'normal':
        raise MorphError(f'Morphing: tipo "{kind}" desconocido (translate | normal).')
    ids = np.unique(np.concatenate([_tris(mesh, n) for n in names]))
    row = np.full(mesh.n_nodes, -1, np.int64)
    row[ids] = np.arange(len(ids))
    A = np.zeros((len(ids), 3, 3))
    b = np.zeros((len(ids), 3))
    nh = np.zeros((len(ids), 3))                                  # mean handle normal (tangency test)
    for name in names:
        fi, nrm = _face_node_normals(mesh, _tris(mesh, name))
        r = row[fi]
        np.add.at(A, r, np.einsum('ki,kj->kij', nrm, nrm))
        np.add.at(b, r, nrm)
        np.add.at(nh, r, nrm)
    nh /= np.linalg.norm(nh, axis=1, keepdims=True) + 1e-300
    for name, t in mesh.face_sets.items():
        if name in names or not (row[t] >= 0).any():
            continue
        fi, nrm = _face_node_normals(mesh, t)
        r = row[fi]
        keep = (r >= 0)
        r, nrm = r[keep], nrm[keep]
        keep = np.abs(np.einsum('ki,ki->k', nrm, nh[r])) < TANGENT_COS
        np.add.at(A, r[keep], np.einsum('ki,kj->kij', nrm[keep], nrm[keep]))
    w, V = np.linalg.eigh(A)                                      # pseudo-inverse, relative cut-off
    winv = np.where(w > 1e-3 * w[:, -1:], 1.0 / np.where(w > 0, w, 1), 0.0)
    return ids, np.einsum('kij,kj,klj,kl->ki', V, winv, V, b)


def _subsample(X: np.ndarray, idx: np.ndarray, n_max: int) -> np.ndarray:
    """Spatially uniform subset (one node per voxel), deterministic."""
    if len(idx) <= n_max:
        return idx
    P = X[idx]
    lo, span = P.min(0), np.ptp(P, 0).max() + 1e-300
    cell = span / max(n_max ** (1 / 2.2), 1)                # boundary points ~ 2-D: start near √n per side
    for _ in range(40):
        key = np.floor((P - lo) / cell).astype(np.int64)
        _, first = np.unique(key, axis=0, return_index=True)
        if len(first) <= n_max:
            return idx[np.sort(first)]
        cell *= 1.25
    return idx[np.sort(first[:n_max])]


def _phi_pairs(Y: np.ndarray, C: np.ndarray, c2: np.ndarray) -> np.ndarray:
    """φ(|y − c|) = |y − c|³ for all pairs, distances through one GEMM (‖y‖² + ‖c‖² − 2 y·c)."""
    r2 = np.maximum((Y * Y).sum(1)[:, None] + c2[None, :] - 2.0 * (Y @ C.T), 0.0)
    return r2 * np.sqrt(r2)


class RBF:
    """Cubic polyharmonic interpolant with linear tail, factorised once for several right-hand sides."""

    def __init__(self, centers: np.ndarray):
        from scipy.linalg import lu_factor
        self.c0 = centers.mean(0)
        self.s = np.ptp(centers, 0).max() or 1.0
        self.C = (centers - self.c0) / self.s
        n = len(self.C)
        A = np.zeros((n + 4, n + 4))
        self.c2 = (self.C * self.C).sum(1)
        A[:n, :n] = _phi_pairs(self.C, self.C, self.c2)
        np.fill_diagonal(A[:n, :n], 0.0)
        P = np.hstack([np.ones((n, 1)), self.C])
        A[:n, n:], A[n:, :n] = P, P.T
        self.lu = lu_factor(A)

    def fit(self, values: np.ndarray) -> np.ndarray:
        from scipy.linalg import lu_solve
        rhs = np.zeros((len(self.C) + 4,) + values.shape[1:])
        rhs[:len(self.C)] = values
        return lu_solve(self.lu, rhs.reshape(len(rhs), -1)).reshape(rhs.shape)

    def evaluate(self, X: np.ndarray, coef: np.ndarray) -> np.ndarray:
        n = len(self.C)
        cf = coef.reshape(len(coef), -1)
        out = np.empty((len(X), cf.shape[1]))
        for a in range(0, len(X), EVAL_CHUNK):
            Y = (X[a:a + EVAL_CHUNK] - self.c0) / self.s
            K = _phi_pairs(Y, self.C, self.c2)
            out[a:a + EVAL_CHUNK] = K @ cf[:n] + cf[n] + Y @ cf[n + 1:]
        return out.reshape((len(X),) + coef.shape[1:])


HANDLE_KINDS = ('translate', 'normal', 'ffd', 'curve')
CONSTRAINT_KINDS = ('hole', 'flat', 'straight', 'rigid')
CONSTRAINT_LABELS = {'hole': 'diámetro de agujero', 'flat': 'planitud', 'straight': 'rectitud', 'rigid': 'forma rígida'}
FFD_MAX_DEGREE = 6
SHAPE_TOL = 0.02            # eigenvalue ratio of Σ n nᵀ: cylinder (one null direction) / plane (two)


# ── handle kinds ─────────────────────────────────────────────────────────────

def _bernstein(n: int, t: np.ndarray) -> np.ndarray:
    from math import comb
    i = np.arange(n + 1)
    c = np.array([comb(n, j) for j in i], float)
    t = t[:, None]
    return c * t ** i * (1 - t) ** (n - i)


def ffd_box(mesh, h: dict) -> tuple[np.ndarray, np.ndarray, list]:
    """(lower corner, upper corner, degree per axis) of an FFD handle; no box = the mesh bounding box (+0.1 %)."""
    box = h.get('box')
    if box is None:
        lo, hi = mesh.nodes.min(0), mesh.nodes.max(0)
        pad = 1e-3 * float((hi - lo).max())
        lo, hi = lo - pad, hi + pad
    else:
        lo, hi = (np.asarray(v, float) for v in box)
        if lo.shape != (3,) or hi.shape != (3,) or not (hi > lo).all():
            raise MorphError('Morphing FFD: la caja de control necesita esquinas [x0, y0, z0] < [x1, y1, z1].')
    deg = h.get('degree', 2)
    deg = [int(deg)] * 3 if np.isscalar(deg) else [int(v) for v in deg]
    if len(deg) != 3 or not all(1 <= d <= FFD_MAX_DEGREE for d in deg):
        raise MorphError(f'Morphing FFD: el grado de la caja va de 1 a {FFD_MAX_DEGREE} por dirección.')
    return lo, hi, deg


def _ffd_field(mesh, h: dict) -> np.ndarray:
    """Free-form deformation (Sederberg–Parry): a Bernstein volume of degree (l, m, n) over the control box,
    d(x) = Σ B_i(s) B_j(t) B_k(u) ΔP_ijk per unit amount (ΔP = ``moves`` [{index [i, j, k], direction}]). Nodes
    outside the box do not move, so if any node lies outside only interior control points may move (the field is
    then zero on the box faces: continuous)."""
    lo, hi, deg = ffd_box(mesh, h)
    dP = np.zeros((deg[0] + 1, deg[1] + 1, deg[2] + 1, 3))
    moves = h.get('moves') or []
    if not moves:
        raise MorphError('Morphing FFD: mueve al menos un punto de control.')
    for mv in moves:
        idx = [int(v) for v in (mv.get('index') or [])]
        d = np.asarray(mv.get('direction') or [0, 0, 0], float)
        if len(idx) != 3 or any(not 0 <= idx[k] <= deg[k] for k in range(3)):
            raise MorphError(f'Morphing FFD: el punto de control {idx} no existe (índices 0…{deg}).')
        if d.shape != (3,):
            raise MorphError('Morphing FFD: cada punto de control necesita un desplazamiento [dx, dy, dz].')
        dP[tuple(idx)] += d
    s = (mesh.nodes - lo) / (hi - lo)
    inside = ((s >= 0) & (s <= 1)).all(1)
    if not inside.all():
        moved = np.argwhere(np.abs(dP).sum(-1) > 0)
        if ((moved == 0) | (moved == np.asarray(deg))).any():
            raise MorphError('Morphing FFD: la caja no contiene toda la malla, así que solo pueden moverse los puntos '
                             'de control interiores (los del borde de la caja deben quedar fijos; usa grado ≥ 2).')
    U = np.zeros((mesh.n_nodes, 3))
    si = s[inside]
    U[inside] = np.einsum('ki,kj,kl,ijlc->kc', _bernstein(deg[0], si[:, 0]), _bernstein(deg[1], si[:, 1]),
                          _bernstein(deg[2], si[:, 2]), dP)
    return U


def _curve_values(mesh, h: dict) -> tuple[np.ndarray, np.ndarray]:
    """Feature curve: the nodes of the faces ``face_set`` within ``radius`` of the polyline ``points`` move along
    ``direction`` (none = the face normal) by w(s)·(1 − ρ²)³, ρ = distance / radius, w = ``weights`` per curve
    point interpolated along it (default 1); the other nodes of those faces stay (a bead, a crease, a rib line)."""
    names = _names(h.get('face_set'))
    if not names:
        raise MorphError('Morphing por curva: indica las caras sobre las que actúa la curva.')
    P = np.asarray(h.get('points') or [], float).reshape(-1, 3)
    r = float(h.get('radius') or 0)
    if len(P) < 2 or r <= 0:
        raise MorphError('Morphing por curva: necesita al menos dos puntos y un radio de influencia > 0.')
    w = np.asarray(h.get('weights') if h.get('weights') is not None else np.ones(len(P)), float)
    if w.shape != (len(P),):
        raise MorphError('Morphing por curva: un peso por punto de la curva.')
    ids = np.unique(np.concatenate([_tris(mesh, n).ravel() for n in names]))
    X = mesh.nodes[ids]
    best, wc = np.full(len(X), np.inf), np.zeros(len(X))
    for a, b, wa, wb in zip(P[:-1], P[1:], w[:-1], w[1:]):
        e = b - a
        L2 = float(e @ e)
        if L2 == 0:
            raise MorphError('Morphing por curva: dos puntos consecutivos coinciden.')
        t = np.clip((X - a) @ e / L2, 0, 1)
        d = np.linalg.norm(X - a - t[:, None] * e, axis=1)
        better = d < best
        best[better], wc[better] = d[better], ((1 - t) * wa + t * wb)[better]
    rho2 = (best / r) ** 2
    f = np.where(rho2 < 1, (1 - np.minimum(rho2, 1)) ** 3, 0.0) * wc
    dvec = np.asarray(h.get('direction') or [0, 0, 0], float)
    if np.linalg.norm(dvec) > 0:
        dirs = np.tile(dvec / np.linalg.norm(dvec), (len(ids), 1))
    else:
        row = np.full(mesh.n_nodes, -1, np.int64)
        row[ids] = np.arange(len(ids))
        dirs = np.zeros((len(ids), 3))
        for name in names:
            fi, nrm = _face_node_normals(mesh, _tris(mesh, name))
            np.add.at(dirs, row[fi], nrm)
        dirs /= np.linalg.norm(dirs, axis=1, keepdims=True) + 1e-300
    if not (f > 0).any():
        raise MorphError('Morphing por curva: ningún nodo de las caras está dentro del radio de la curva.')
    return ids, f[:, None] * dirs


# ── feature constraints ──────────────────────────────────────────────────────

def _skew(R: np.ndarray) -> np.ndarray:
    """(k, 3, 3) with S @ w = R × w."""
    S = np.zeros((len(R), 3, 3))
    S[:, 0, 1], S[:, 0, 2] = -R[:, 2], R[:, 1]
    S[:, 1, 0], S[:, 1, 2] = R[:, 2], -R[:, 0]
    S[:, 2, 0], S[:, 2, 1] = -R[:, 1], R[:, 0]
    return S


def _rigid_basis(X: np.ndarray, c: np.ndarray | None = None) -> np.ndarray:
    """(k, 3, 6): small rigid motion t + ω × (x − c) = A [t; ω]."""
    R = X - (X.mean(0) if c is None else c)
    A = np.zeros((len(X), 3, 6))
    A[:, :, :3] = np.eye(3)
    A[:, :, 3:] = -_skew(R)
    return A


def _lsq(A: np.ndarray, b: np.ndarray, w: np.ndarray | None = None) -> np.ndarray:
    """Least squares; ``w`` = weight per row (rows of A / entries of b, square-rooted inside)."""
    if w is not None:
        sw = np.sqrt(w)
        A, b = A * sw.reshape((-1,) + (1,) * (A.ndim - 1)), b * sw.reshape((-1,) + (1,) * (b.ndim - 1))
    return np.linalg.lstsq(A, b, rcond=1e-10)[0]


def _node_areas(mesh, names, ids: np.ndarray) -> np.ndarray:
    """Tributary area of every node of ``ids`` on the faces ``names`` (triangle area shared by its nodes): the
    feature fits are integrals over the face, not sums over a non-uniform node sampling (a hole of an unsymmetric
    mesh otherwise picked up a spurious tilt from a pure stretch)."""
    row = np.full(mesh.n_nodes, -1, np.int64)
    row[ids] = np.arange(len(ids))
    w = np.zeros(len(ids))
    for name in names:
        t = _tris(mesh, name)
        X = mesh.nodes[t[:, :3]]
        a = 0.5 * np.linalg.norm(np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]), axis=1)
        np.add.at(w, row[t].ravel(), np.repeat(a / t.shape[1], t.shape[1]))
    return w / w.mean()


def _normal_tensor(mesh, names) -> tuple[np.ndarray, np.ndarray]:
    M = np.zeros((3, 3))
    for name in names:
        _, n = _face_node_normals(mesh, _tris(mesh, name))
        M += n.T @ n
    return np.linalg.eigh(M)


def feature(mesh, c: dict, k: int) -> dict:
    """A constraint of the spec resolved on the mesh: {kind, label, names, ids, axis | normal}."""
    kind = c.get('kind')
    label = c.get('label') or f'r{k + 1}'
    if kind not in CONSTRAINT_KINDS:
        raise MorphError(f'Restricción del morphing «{label}»: tipo "{kind}" desconocido ({" | ".join(CONSTRAINT_KINDS)}).')
    names = _names(c.get('face_set'))
    if not names:
        raise MorphError(f'Restricción del morphing «{label}»: selecciona sus caras.')
    ids = np.unique(np.concatenate([_tris(mesh, n).ravel() for n in names]))
    f = {'kind': kind, 'label': label, 'names': names, 'ids': ids, 'w': _node_areas(mesh, names, ids)}
    if kind in ('hole', 'flat'):
        w, V = _normal_tensor(mesh, names)
        if kind == 'hole':
            if not (w[0] < SHAPE_TOL * w[2] and w[1] > SHAPE_TOL * w[2]):
                raise MorphError(f'Restricción «{label}»: las caras no son un agujero (cilindro o cono) — conservar '
                                 'el diámetro necesita una cara de revolución.')
            f['axis'] = V[:, 0]
        else:
            if w[1] > SHAPE_TOL * w[2]:
                raise MorphError(f'Restricción «{label}»: las caras no son planas.')
            f['normal'], f['e1'], f['e2'] = V[:, 2], V[:, 0], V[:, 1]
    return f


def project_feature(mesh, f: dict, D: np.ndarray) -> np.ndarray:
    """Displacement of the feature's nodes closest (least squares) to D that keeps the feature, to first order in
    the amounts (linear in D, so the unit fields of several parameters still superpose):
    rigid = best rigid motion; hole = rigid motion across the axis + any motion along it (the radius stays, the hole
    may lengthen or slide); flat = the normal component affine (shift + tilt of the plane), tangential free;
    straight = best affine map (straight lines stay straight, planes plane)."""
    X = mesh.nodes[f['ids']]
    kind, w = f['kind'], f['w']
    c = np.average(X, axis=0, weights=w)
    w3 = np.repeat(w, 3)
    if kind == 'rigid':
        A = _rigid_basis(X, c)
        return np.einsum('kil,l->ki', A, _lsq(A.reshape(-1, 6), D.ravel(), w3))
    if kind == 'hole':
        a = f['axis']
        Pp = np.eye(3) - np.outer(a, a)
        PA = np.einsum('ij,kjl->kil', Pp, _rigid_basis(X, c))
        s = _lsq(PA.reshape(-1, 6), (D @ Pp).ravel(), w3)
        return np.einsum('kil,l->ki', PA, s) + (D @ a)[:, None] * a
    R = X - c
    if kind == 'flat':
        n = f['normal']
        M = np.column_stack([np.ones(len(X)), R @ f['e1'], R @ f['e2']])
        dn = D @ n
        return D - dn[:, None] * n + (M @ _lsq(M, dn, w))[:, None] * n
    M = np.column_stack([np.ones(len(X)), R])
    return M @ _lsq(M, D, w)


# ── assembly: bodies follow the parts they rest on ───────────────────────────

def _assembly(mesh, morph: dict):
    """Bodies + touching pairs for ``keep_clearances`` (None for a one-body mesh)."""
    from app.design.services.fem import connectors as cn
    labels, nb = cn.body_labels(mesh.elements, mesh.n_nodes)
    if nb < 2:
        return None
    bf = tb.boundary_faces(mesh.elements)
    tol = float(morph.get('clearance_tol') or cn.AUTO_TIE_TOL * cn.median_edge(mesh.nodes, bf))
    adj = {b: set() for b in range(nb)}
    for a, b, _, _ in cn.touching_pairs(mesh, labels, nb, tol):
        adj[a].add(b)
        adj[b].add(a)
    return {'labels': labels, 'n': nb, 'bf': bf, 'fb': labels[bf[:, 0]], 'tol': tol,
            'adj': {k: sorted(v) for k, v in adj.items()}}


def _contact(mesh, asm: dict, a: int, b: int, val: np.ndarray):
    """(nodes of body b's boundary within tol of body a, a's field there, nodes of a's boundary near b)."""
    from app.design.services.fem import connectors as cn
    bf, fb, tol = asm['bf'], asm['fb'], asm['tol']
    ta, tb_ = bf[fb == a], bf[fb == b]
    nb_ = np.unique(tb_)
    tri, r, s, dist = cn.project(mesh.nodes, ta, mesh.nodes[nb_])
    close = dist <= tol
    N = cn._shape_tri(2 if ta.shape[1] == 6 else 1, r[close], s[close])[0]
    fv = np.einsum('kn,knc->kc', N, val[ta[tri[close]]])
    na = np.unique(ta)
    dist_a = cn.project(mesh.nodes, tb_, mesh.nodes[na])[3]
    return nb_[close], fv, na[dist_a <= tol]


def _dedupe(X: np.ndarray, idx: np.ndarray, tol: float) -> np.ndarray:
    """Drop centres closer than tol to an earlier one (two touching bodies: coincident nodes)."""
    from scipy.spatial import cKDTree
    if len(idx) < 2 or tol <= 0:
        return idx
    drop = {j for i, j in cKDTree(X[idx]).query_pairs(tol)}
    return idx[[k for k in range(len(idx)) if k not in drop]]


PRI_FEATURE, PRI_FOLLOW, PRI_BODY, PRI_ANCHOR, PRI_HANDLE = 1, 2, 3, 4, 5
MAX_SWEEPS = 200            # alternating projections between constraints that share nodes


def _constrained(mesh, U0, hid, fixed, feats, asm, corner, label):
    """Prescribe the extra conditions on top of the first-pass field U0 and spread the correction U − U0 with one
    more RBF: handle nodes > anchors > bodies that follow rigidly / stay > contact faces that follow > features.
    The correction is zero on the handle, the anchors, the contact faces of the moving bodies and the faces of the
    deforming bodies that touch neither a feature nor a following contact face."""
    n = mesh.n_nodes
    val = U0.copy()
    pri = np.zeros(n, np.int8)

    def put(ids, v, level):
        ids = np.asarray(ids, np.int64)
        m = pri[ids] < level
        val[ids[m]] = v[m] if np.ndim(v) == 2 else v
        pri[ids[m]] = level

    put(hid, U0[hid], PRI_HANDLE)
    put(fixed, np.zeros((len(fixed), 3)), PRI_ANCHOR)
    deforming = np.ones(n, bool)
    rep = {}
    if asm is not None:
        labels = asm['labels']
        src = hid if len(hid) else np.flatnonzero(np.linalg.norm(U0, axis=1) > 0)
        driven = sorted(set(labels[src].tolist()))
        anchored = set(labels[fixed].tolist())
        state = {b: 'driven' for b in driven}
        queue, follow = list(driven), []
        while queue:
            a = queue.pop(0)
            for b in asm['adj'][a]:
                if b in state:
                    continue
                fn, fv, mn = _contact(mesh, asm, a, b, val)
                if not len(fn):
                    continue
                put(mn, val[mn], PRI_FOLLOW)
                if b in anchored:                          # the body is held: its contact face follows, it deforms
                    state[b] = 'deforms'
                    put(fn, fv, PRI_FOLLOW)
                else:                                       # it rests on body a: it moves rigidly with it
                    state[b] = 'rigid'
                    c = mesh.nodes[fn].mean(0)
                    A = _rigid_basis(mesh.nodes[fn], c)
                    sol = _lsq(A.reshape(-1, 6), fv.ravel())
                    bn = np.flatnonzero(labels == b)
                    put(bn, np.einsum('kil,l->ki', _rigid_basis(mesh.nodes[bn], c), sol), PRI_BODY)
                    deforming[bn] = False
                    queue.append(b)
                follow.append({'from_body': int(a) + 1, 'body': int(b) + 1, 'mode': state[b],
                               'n_contact_nodes': int(len(fn))})
        for b in range(asm['n']):
            if b not in state:
                bn = np.flatnonzero(labels == b)
                put(bn, np.zeros((len(bn), 3)), PRI_BODY)
                deforming[bn] = False
                state[b] = 'fixed'
        rep['bodies'] = {str(b + 1): state[b] for b in range(asm['n'])}
        rep['follow'] = follow
    hmask = np.zeros(n, bool)
    hmask[hid] = True
    for f in feats:
        if hmask[f['ids']].mean() > 0.5:
            raise MorphError(f'«{f["label"]}» ({CONSTRAINT_LABELS[f["kind"]]}) está sobre las caras que mueve el '
                             f'parámetro «{label}»: una cara no puede ser a la vez parámetro y restricción.')
    if feats:            # alternating projections: features sharing an edge both hold where they are compatible
        locked = pri > 0
        scale = float(np.abs(U0).max()) or 1.0
        for sweep in range(1, MAX_SWEEPS + 1):
            change = 0.0
            for f in feats:
                ids = f['ids']
                free = ids[~locked[ids]]
                new = project_feature(mesh, f, val[ids])[~locked[ids]]
                change = max(change, float(np.abs(new - val[free]).max()) if len(free) else 0.0)
                val[free] = new
                pri[free] = PRI_FEATURE
            if change <= 1e-12 * scale:
                break
        rep['feature_sweeps'] = sweep
        if change > 1e-12 * scale:
            rep['feature_conflict'] = float(change)
    pres = np.flatnonzero(pri > 0)
    delta = val - U0
    big = np.abs(delta).max() if len(pres) else 0.0
    if big == 0:
        return val, rep
    touched = np.zeros(n, bool)
    touched[pri == PRI_FEATURE] = True
    touched[pri == PRI_FOLLOW] = True
    far = []
    for name, t in mesh.face_sets.items():
        fi = np.unique(t)
        if not touched[fi].any() and deforming[fi].all():
            far.append(fi[pri[fi] == 0])
    far = np.unique(np.concatenate(far)) if far else np.zeros(0, np.int64)
    cen = np.union1d(pres[deforming[pres]], far)
    cen = cen[corner[cen]]
    nz = cen[np.abs(delta[cen]).max(1) > 1e-12 * big]
    zz = np.setdiff1d(cen, nz)
    n_nz = min(len(nz), max(MAX_CENTERS // 2, MAX_CENTERS - len(zz)))
    sel = np.concatenate([_subsample(mesh.nodes, nz, n_nz), _subsample(mesh.nodes, zz, MAX_CENTERS - n_nz)])
    sel = _dedupe(mesh.nodes, sel, asm['tol'] if asm is not None else 0.0)
    if len(sel) < 5:
        return val, rep
    rbf = RBF(mesh.nodes[sel])
    U = U0 + rbf.evaluate(mesh.nodes, rbf.fit(delta[sel]))
    U[pres] = val[pres]
    rep['n_correction_centers'] = int(len(sel))
    return U, rep


def _check_touching(mesh, ids, d, fixed, j):
    """A moved node coincident with an anchored one (two bodies in contact, the other body's face anchored) makes
    the RBF system singular: say so instead of returning garbage."""
    from scipy.spatial import cKDTree
    mv = ids[np.abs(d).max(1) > 0]
    if not len(mv) or not len(fixed):
        return
    tol = 1e-7 * float(np.ptp(mesh.nodes, 0).max())
    dist = cKDTree(mesh.nodes[fixed]).query(mesh.nodes[mv])[0]
    if (dist <= tol).any():
        raise MorphError(f'Morphing, parámetro {j + 1}: las caras movidas coinciden con caras ancladas de otro cuerpo '
                         '(piezas en contacto). Activa «conservar holguras» para que las piezas apoyadas sigan al '
                         'movimiento, o indica las caras fijas.')


def _auto_anchors(mesh, moved: np.ndarray, bodies=None) -> list:
    mv = np.zeros(mesh.n_nodes, bool)
    mv[moved] = True
    out = []
    for n, t in mesh.face_sets.items():
        if mv[t].any():
            continue
        if bodies is not None and bodies[0][int(t.flat[0])] not in bodies[1]:
            continue                       # assembly: only faces of the moved bodies anchor (the rest follow)
        out.append(n)
    return sorted(out)


def unit_fields(mesh, morph: dict) -> tuple[np.ndarray, dict]:
    """Displacement per unit amount of every handle: (n_handles, n_nodes, 3) + info. Each handle has its own RBF
    system: its nodes carry the handle value, its anchors zero, the other handles' faces are free (so two
    parameters superpose exactly on affine changes: stretching a beam and thickening it). FFD handles are their
    own field (no RBF). Feature constraints (``constraints``) and ``keep_clearances`` (assemblies: bodies resting
    on a moved body follow it rigidly, the others stay) are prescribed on top and spread by a second RBF
    (``_constrained``); every step is linear in the handle value, so the fields stay linear in the amounts."""
    handles = morph.get('handles') or []
    if not handles:
        raise MorphError('Morphing sin parámetros.')
    explicit = _names(morph.get('anchors')) if morph.get('anchors') not in (None, [], '') else None
    feats = [feature(mesh, c, k) for k, c in enumerate(morph.get('constraints') or [])]
    asm = _assembly(mesh, morph) if morph.get('keep_clearances') else None
    corner = np.zeros(mesh.n_nodes, bool)
    corner[np.unique(mesh.elements[:, :4])] = True
    U = np.zeros((len(handles), mesh.n_nodes, 3))
    info = {'handles': []}
    for j, h in enumerate(handles):
        label = h.get('label') or f'p{j + 1}'
        kind = h.get('kind', 'translate')
        if kind not in HANDLE_KINDS:
            raise MorphError(f'Morphing: tipo "{kind}" desconocido ({" | ".join(HANDLE_KINDS)}).')
        if kind == 'ffd':
            U0 = _ffd_field(mesh, h)
            ids = np.zeros(0, np.int64)
            anchors = explicit or []
            fixed = (np.unique(np.concatenate([_tris(mesh, n).ravel() for n in anchors])) if anchors
                     else np.zeros(0, np.int64))
            hinfo = {'kind': 'ffd', 'anchors': anchors, 'degree': ffd_box(mesh, h)[2],
                     'n_moved_nodes': int((np.abs(U0).sum(1) > 0).sum()), 'n_fixed_nodes': int(len(fixed))}
        else:
            ids, d = _curve_values(mesh, h) if kind == 'curve' else _handle_values(mesh, h)
            bodies = None
            if asm is not None:
                bodies = (asm['labels'], set(asm['labels'][ids].tolist()))
            anchors = explicit if explicit is not None else _auto_anchors(mesh, ids, bodies)
            fixed = (np.unique(np.concatenate([_tris(mesh, n).ravel() for n in anchors])) if anchors
                     else np.zeros(0, np.int64))
            fixed = np.setdiff1d(fixed, ids)
            if not len(fixed):
                raise MorphError(f'Morphing, parámetro {j + 1}: no queda ninguna cara anclada (todas tocan las caras '
                                 'movidas); indica las caras fijas.')
            _check_touching(mesh, ids, d, fixed, j)
            pres = np.concatenate([ids, fixed])
            val = np.vstack([d, np.zeros((len(fixed), 3))])
            cm, cf = np.flatnonzero(corner[ids]), len(ids) + np.flatnonzero(corner[fixed])
            share = len(cm) / max(len(cm) + len(cf), 1)
            n_m = min(len(cm), max(int(MAX_CENTERS * max(share, 0.3)), 4))
            sel = np.concatenate([_subsample(mesh.nodes, pres[cm], n_m),
                                  _subsample(mesh.nodes, pres[cf], MAX_CENTERS - n_m)])
            row = {int(i): k for k, i in enumerate(pres)}
            rbf = RBF(mesh.nodes[sel])
            U0 = rbf.evaluate(mesh.nodes, rbf.fit(val[[row[int(i)] for i in sel]]))
            U0[pres] = val                                       # exact on the handle and its anchors
            hinfo = {'kind': kind, 'anchors': anchors, 'n_centers': int(len(sel)), 'n_moved_nodes': int(len(ids)),
                     'n_fixed_nodes': int(len(fixed))}
        if feats or asm is not None or (kind == 'ffd' and len(fixed)):
            U0, rep = _constrained(mesh, U0, ids, fixed, feats, asm, corner, label)
            hinfo.update(rep)
        U[j] = U0
        info['handles'].append(hinfo)
    return U, info


def field_fields(mesh, ids: np.ndarray, values: np.ndarray, fixed=None, constraints=None,
                 label: str = 'campo') -> tuple[np.ndarray, dict]:
    """Unit field of a displacement prescribed node by node (FASE 11.6: the study mesh morphed to a scan): the nodes
    ``ids`` take ``values``, the nodes ``fixed`` zero, the rest follows the cubic RBF (no auto anchors — a measured
    part deviates everywhere); 11.5 constraints on top. → ((1, n_nodes, 3), info) for ``apply(..., U=)``."""
    ids = np.asarray(ids, np.int64)
    fixed = np.setdiff1d(np.asarray(fixed if fixed is not None else [], np.int64), ids)
    corner = np.zeros(mesh.n_nodes, bool)
    corner[np.unique(mesh.elements[:, :4])] = True
    pres = np.concatenate([ids, fixed])
    val = np.vstack([np.asarray(values, float).reshape(-1, 3), np.zeros((len(fixed), 3))])
    cp = np.flatnonzero(corner[pres])
    if len(cp) < 5:
        raise MorphError(f'Morphing «{label}»: muy pocos nodos con valor ({len(cp)}).')
    sel = _subsample(mesh.nodes, pres[cp], MAX_CENTERS)
    row = {int(i): k for k, i in enumerate(pres)}
    rbf = RBF(mesh.nodes[sel])
    U0 = rbf.evaluate(mesh.nodes, rbf.fit(val[[row[int(i)] for i in sel]]))
    U0[pres] = val
    info = {'handles': [{'kind': 'field', 'label': label, 'n_centers': int(len(sel)), 'n_moved_nodes': int(len(ids)),
                         'n_fixed_nodes': int(len(fixed))}]}
    feats = [feature(mesh, c, k) for k, c in enumerate(constraints or [])]
    if feats:
        hid = np.zeros(0, np.int64)                       # measured values are data, not a parameter face
        U0, rep = _constrained(mesh, U0, hid, fixed, feats, None, corner, label)
        info['handles'][0].update(rep)
    return U0[None], info


# ── after the morph ─────────────────────────────────────────────────────────

def _circle_radii(X: np.ndarray, a: np.ndarray) -> np.ndarray:
    """Distance of every point to the best-fit axis line of direction a (algebraic circle fit across a)."""
    e1 = np.cross(a, [1.0, 0, 0] if abs(a[0]) < 0.9 else [0, 1.0, 0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(a, e1)
    q = np.column_stack([X @ e1, X @ e2])
    sol = _lsq(np.column_stack([2 * q, np.ones(len(q))]), (q * q).sum(1))
    return np.linalg.norm(q - sol[:2], axis=1)


def measure_features(mesh0, mesh1, morph: dict) -> list:
    """How well each constraint held on the morphed mesh (second-order effects of the linearised constraints):
    hole radius change per node, plane / affine / rigid residuals [m]; with keep_clearances, the largest change of
    the gap between touching bodies."""
    out = []
    for k, c in enumerate(morph.get('constraints') or []):
        f = feature(mesh0, c, k)
        X0, X1 = mesh0.nodes[f['ids']], mesh1.nodes[f['ids']]
        r = {'label': f['label'], 'kind': f['kind'], 'n_nodes': int(len(f['ids']))}
        if f['kind'] == 'hole':
            a1 = np.linalg.eigh(_normal_tensor(mesh1, f['names'])[1][:, :1] @ np.ones((1, 1)))[1][:, 0] \
                if False else _normal_tensor(mesh1, f['names'])[1][:, 0]
            r0, r1 = _circle_radii(X0, f['axis']), _circle_radii(X1, a1)
            r.update(radius_m=float(r0.mean()), radius_after_m=float(r1.mean()),
                     max_radius_change_m=float(np.abs(r1 - r0).max()))
        elif f['kind'] == 'flat':
            def flatness(X):
                Y = X - X.mean(0)
                n = np.linalg.svd(Y, full_matrices=False)[2][-1]
                return float(np.abs(Y @ n).max())
            r.update(flatness_before_m=flatness(X0), flatness_m=flatness(X1))
        elif f['kind'] == 'straight':
            M = np.column_stack([np.ones(len(X0)), X0 - X0.mean(0)])
            r['affine_residual_m'] = float(np.linalg.norm(M @ _lsq(M, X1) - X1, axis=1).max())
        else:
            A, B = X0 - X0.mean(0), X1 - X1.mean(0)
            Uu, _, Vt = np.linalg.svd(A.T @ B)
            Dg = np.diag([1, 1, np.sign(np.linalg.det(Uu @ Vt))])
            Rm = Uu @ Dg @ Vt
            r['rigid_residual_m'] = float(np.linalg.norm(A @ Rm - B, axis=1).max())
        out.append(r)
    if morph.get('keep_clearances'):
        from app.design.services.fem import connectors as cn
        asm = _assembly(mesh0, morph)
        if asm is not None:
            bf, fb = asm['bf'], asm['fb']
            worst = 0.0
            for a in range(asm['n']):
                for b in asm['adj'][a]:
                    if b < a:
                        continue
                    nb_ = np.unique(bf[fb == b])
                    d0 = cn.project(mesh0.nodes, bf[fb == a], mesh0.nodes[nb_])[3]
                    near = nb_[d0 <= asm['tol']]
                    d1 = cn.project(mesh1.nodes, bf[fb == a], mesh1.nodes[near])[3]
                    worst = max(worst, float(np.abs(d1 - d0[d0 <= asm['tol']]).max()) if len(near) else 0.0)
            out.append({'label': 'holguras', 'kind': 'clearance', 'max_gap_change_m': worst})
    return out


def follow_points(spec: dict, base_nodes: np.ndarray, elements: np.ndarray, disp: np.ndarray) -> tuple[dict, int]:
    """Joint points of the spec moved with the morph (FASE 11.5): coupling reference points, spot / seam weld points
    and solid-bolt section points get the mesh displacement at their location (linear interpolation in the tet that
    holds them, or the closest one). Returns (new spec, number of points moved)."""
    import copy
    from app.design.services.post.compare import locate
    spec = copy.deepcopy(spec)
    slots = []                                   # (container, key, index | None)
    for c in spec.get('couplings') or []:
        if c.get('point') is not None:
            slots.append((c, 'point', None))
    for w in spec.get('welds') or []:
        for i, _ in enumerate(w.get('points') or []):
            slots.append((w, 'points', i))
    for c in spec.get('connectors') or []:
        if c.get('kind') == 'solid_bolt' and c.get('point') is not None:
            slots.append((c, 'point', None))
    if not slots:
        return spec, 0
    P = np.array([s[0][s[1]] if s[2] is None else s[0][s[1]][s[2]] for s in slots], float)
    el, L, _ = locate(base_nodes, elements[:, :4], P)
    d = np.einsum('kn,knc->kc', L, disp[elements[el, :4]])
    for (cont, key, i), p in zip(slots, P + d):
        if i is None:
            cont[key] = [float(v) for v in p]
        else:
            cont[key][i] = [float(v) for v in p]
    return spec, len(slots)


def _corner_volumes(X: np.ndarray, el: np.ndarray) -> np.ndarray:
    P = X[el[:, :4]]
    return np.einsum('ki,ki->k', np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), P[:, 3] - P[:, 0]) / 6


def apply(mesh, morph: dict, U: np.ndarray | None = None, info: dict | None = None):
    """Morphed copy of ``mesh`` + report. ``U`` = precomputed unit fields (parametric studies)."""
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.fem.mesh_repair import straighten_invalid_t10, tet_quality
    if U is None:
        U, info = unit_fields(mesh, morph)
    a = np.array([float(h.get('amount') or 0.0) for h in morph['handles']])
    disp = np.einsum('h,hnk->nk', a, U)
    nodes = mesh.nodes + disp
    v0 = _corner_volumes(mesh.nodes, mesh.elements)
    v1 = _corner_volumes(nodes, mesh.elements)
    ratio = v1 / np.where(v0 > 0, v0, 1)
    if ratio.min() <= MIN_VOLUME_RATIO:
        raise MorphError(f'El morphing colapsa o invierte {int((ratio <= MIN_VOLUME_RATIO).sum())} elementos '
                         f'(relación de volumen mínima {ratio.min():.3g}): reduce el valor del parámetro o ancla '
                         'más caras.')
    n_str = 0
    if mesh.elements.shape[1] == 10:
        try:
            nodes, n_str = straighten_invalid_t10(nodes, mesh.elements)
        except ValueError as e:
            raise MorphError(f'El morphing deja elementos T10 inválidos: {e}') from e
    out = FEMMesh(nodes, mesh.elements, element_type=mesh.element_type, node_sets=mesh.node_sets,
                  element_sets=mesh.element_sets, face_sets=mesh.face_sets, canonical=True)
    out.morph_base_nodes = mesh.nodes                       # joints follow the morph (follow_points)
    vol0, vol1 = float(v0.sum()), float(_corner_volumes(nodes, mesh.elements).sum())
    if morph.get('constraints') or morph.get('keep_clearances'):
        info = {**(info or {}), 'constraints': measure_features(mesh, out, morph)}
    report = {**(info or {}),
              'amounts_m': a.tolist(),
              'max_displacement_m': float(np.linalg.norm(disp, axis=1).max()),
              'volume_change': vol1 / vol0 - 1 if vol0 else None,
              'min_volume_ratio': float(ratio.min()), 'max_volume_ratio': float(ratio.max()),
              'straightened_t10': int(n_str),
              'quality': tet_quality(nodes, mesh.elements)}
    return out, report
