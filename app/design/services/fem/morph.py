"""RBF mesh morphing: change the geometry of a meshed study without re-meshing.

Handles = groups of boundary faces (CAD faces ``F_<i>`` or named parametric faces) moved by
``translate`` (amount × unit direction) or ``normal`` (offset along the outward normal; positive adds material: a
plate face moves out, a hole shrinks). Anchors = faces held fixed; by default, per handle, every face set that
shares no node with it (faces touching the handle are free and stretch). Interior and free-boundary nodes follow a
cubic polyharmonic RBF φ(r) = r³ with a linear polynomial tail: it reproduces linear fields exactly (stretching a
beam by moving its end face is an exact affine map) and is smooth elsewhere.

Spec (``spec['morph']``, lengths in m):
    {'handles': [{'kind': 'translate' | 'normal', 'face_set': [names], 'direction': [x, y, z], 'amount': a}],
     'anchors': [names] | None}

The displacement is linear in the amounts: d = Σ aᵢ Uᵢ with Uᵢ the unit field of handle i (all handles share one
factorised RBF system), so a parametric study can precompute the Uᵢ once (``unit_fields``).

Normal offset of several faces in one handle: at a node shared by faces with normals n_k the displacement d solves
n_k·d = a for every k in the least-squares sense (pseudo-inverse of Σ n_k n_kᵀ): a convex box edge moves by
a(n₁ + n₂) (both faces stay planar), tangent faces (fillet + plane) by a·n. Each handle has its own anchors
(default: faces sharing no node with *that* handle) and leaves the other handles' faces free, so perpendicular
offsets in two parameters superpose to the same edge motion as one handle with both faces.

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


def _auto_anchors(mesh, moved: np.ndarray) -> list:
    mv = np.zeros(mesh.n_nodes, bool)
    mv[moved] = True
    return sorted(n for n, t in mesh.face_sets.items() if not mv[t].any())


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


def unit_fields(mesh, morph: dict) -> tuple[np.ndarray, dict]:
    """Displacement per unit amount of every handle: (n_handles, n_nodes, 3) + info. Each handle has its own RBF
    system: its nodes carry the handle value, its anchors zero, the other handles' faces are free (so two
    parameters superpose exactly on affine changes: stretching a beam and thickening it)."""
    handles = morph.get('handles') or []
    if not handles:
        raise MorphError('Morphing sin parámetros.')
    explicit = _names(morph.get('anchors')) if morph.get('anchors') not in (None, [], '') else None
    corner = np.zeros(mesh.n_nodes, bool)
    corner[np.unique(mesh.elements[:, :4])] = True
    U = np.zeros((len(handles), mesh.n_nodes, 3))
    info = {'handles': []}
    for j, h in enumerate(handles):
        ids, d = _handle_values(mesh, h)
        anchors = explicit if explicit is not None else _auto_anchors(mesh, ids)
        fixed = (np.unique(np.concatenate([_tris(mesh, n).ravel() for n in anchors])) if anchors
                 else np.zeros(0, np.int64))
        fixed = np.setdiff1d(fixed, ids)
        if not len(fixed):
            raise MorphError(f'Morphing, parámetro {j + 1}: no queda ninguna cara anclada (todas tocan las caras '
                             'movidas); indica las caras fijas.')
        pres = np.concatenate([ids, fixed])
        val = np.vstack([d, np.zeros((len(fixed), 3))])
        cm, cf = np.flatnonzero(corner[ids]), len(ids) + np.flatnonzero(corner[fixed])
        share = len(cm) / max(len(cm) + len(cf), 1)
        n_m = min(len(cm), max(int(MAX_CENTERS * max(share, 0.3)), 4))
        sel = np.concatenate([_subsample(mesh.nodes, pres[cm], n_m),
                              _subsample(mesh.nodes, pres[cf], MAX_CENTERS - n_m)])
        row = {int(i): k for k, i in enumerate(pres)}
        rbf = RBF(mesh.nodes[sel])
        Uj = rbf.evaluate(mesh.nodes, rbf.fit(val[[row[int(i)] for i in sel]]))
        Uj[pres] = val                                       # exact on the handle and its anchors
        U[j] = Uj
        info['handles'].append({'anchors': anchors, 'n_centers': int(len(sel)), 'n_moved_nodes': int(len(ids)),
                                'n_fixed_nodes': int(len(fixed))})
    return U, info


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
    vol0, vol1 = float(v0.sum()), float(_corner_volumes(nodes, mesh.elements).sum())
    report = {**(info or {}),
              'amounts_m': a.tolist(),
              'max_displacement_m': float(np.linalg.norm(disp, axis=1).max()),
              'volume_change': vol1 / vol0 - 1 if vol0 else None,
              'min_volume_ratio': float(ratio.min()), 'max_volume_ratio': float(ratio.max()),
              'straightened_t10': int(n_str),
              'quality': tet_quality(nodes, mesh.elements)}
    return out, report
