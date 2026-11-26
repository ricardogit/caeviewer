"""Scan ↔ nominal (DB-free): alignment, deviation map and the study mesh morphed to the scan.

Surface = the boundary triangles of the study mesh (T3 / curved T6), outward oriented, each with the name of the face
set it belongs to (CAD faces ``F_<i>``, parametric faces; others ``@surface``).

**Alignment** (``align``): initial pose from landmark pairs (Kabsch, ≥ 3 scan ↔ nominal points) or, without them,
the best of identity / centroid shift / the four proper principal-axis frames (each refined by a few ICP iterations
on a subsample; among the equally good ones — a symmetric part — the smallest rotation, ``ambiguous_poses`` reports
how many distinct poses tie: give landmarks then); then robust point-to-plane ICP (closest point on the curved surface, rotation about the moving
centroid, trimmed to the ``trim`` fraction of smallest residuals + Huber weights at 1.5 × the MAD scale). With
``datum`` faces only the scan points whose closest nominal face is a datum are used (machined reference faces: the
deviation of the other faces is then not absorbed by the fit).

**Deviation** (``deviations``): signed distance of every aligned point to the nominal surface along the outward
normal (+ = material outside the nominal surface: excess on an outer face, a smaller hole), points farther than
``max_distance`` are outliers (fixtures, background); points whose local normal (PCA of 12 neighbours) is
more than 30° from the normal of their closest nominal face are left out of the statistics and the nodal field: they
belong to another face beyond an edge (the side strip of a thicker part above the nominal edge projected onto the top
face and biased its offset by −1.4 %). Per face: n, mean, std, min, max, RMS, p95 |d|, covered area
fraction, tolerance check.

**Nodal displacement** (``nodal_field``): for every boundary node and every face through it, d_f = the value at the
node of a Gaussian-weighted (radius R) linear fit of that face's point deviations in the face's tangent plane; the node displacement solves n_f·u = d_f for its faces in the least-squares
sense (like the 11.5 normal morph: an edge between an offset face and an untouched one moves along the offset normal
only). Nodes without points nearby are left to the RBF.

``build(mesh, as_built)`` → (morphed mesh, report, nodal deviation [m]) — used by the kernel's mesh builder.
"""
from __future__ import annotations

import numpy as np

from app.design.services.fem import connectors as cn
from app.design.services.fem import tet_batch as tb

TWIN_VERSION = 1
ICP_MAX_POINTS = 40_000
NORMAL_COS = np.cos(np.radians(30))    # scan normal vs nominal face normal: a point of another face beyond an edge
NORMAL_K = 12
DEV_MAX_POINTS = 400_000
HIST_BINS = 41


class TwinError(ValueError):
    pass


# ── nominal surface ──────────────────────────────────────────────────────────

class Surface:
    def __init__(self, mesh):
        self.mesh = mesh
        self.nodes = mesh.nodes
        self.tris = tb.boundary_faces(mesh.elements)
        self.sign = tb.outward_sign(mesh.nodes, mesh.elements, self.tris).astype(float)
        key = {tuple(sorted(t[:3])): i for i, t in enumerate(self.tris.tolist())}
        names = sorted(mesh.face_sets)
        sizes = {n: len(mesh.face_sets[n]) for n in names}
        self.face = np.full(len(self.tris), -1, np.int64)
        for n in sorted(names, key=lambda n: -sizes[n]):             # the smallest set wins (a hole over a plate)
            k = names.index(n)
            for t in np.asarray(mesh.face_sets[n])[:, :3].tolist():
                i = key.get(tuple(sorted(t)))
                if i is not None:
                    self.face[i] = k
        self.names = names + ['@surface']
        self.face[self.face < 0] = len(names)
        X = self.nodes[self.tris[:, :3]]
        self.area = 0.5 * np.linalg.norm(np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]), axis=1)
        self.centroid = X.mean(1)
        self.h = float(np.median(np.linalg.norm(X[:, 1] - X[:, 0], axis=1)))

    def subset(self, faces) -> np.ndarray:
        want = {self.names.index(f) for f in faces if f in self.names}
        missing = [f for f in faces if f not in self.names]
        if missing:
            raise TwinError(f'Caras de referencia (datum) que no existen en la malla: {", ".join(missing)}.')
        return np.flatnonzero(np.isin(self.face, list(want)))

    def closest(self, P: np.ndarray, sel: np.ndarray | None = None):
        """(triangle, foot, outward unit normal, signed distance) of every point on the (sub)surface."""
        tris = self.tris if sel is None else self.tris[sel]
        tri, r, s, dist = cn.project(self.nodes, tris, P)
        order = 2 if tris.shape[1] == 6 else 1
        N, Nr, Ns = cn._shape_tri(order, r, s)
        X = self.nodes[tris[tri]]
        foot = np.einsum('kn,knc->kc', N, X)
        nrm = np.cross(np.einsum('kn,knc->kc', Nr, X), np.einsum('kn,knc->kc', Ns, X))
        sign = self.sign if sel is None else self.sign[sel]
        nrm *= sign[tri][:, None]
        nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-300
        d = np.sign(((P - foot) * nrm).sum(1)) * dist
        return (tri if sel is None else sel[tri]), foot, nrm, d


# ── alignment ────────────────────────────────────────────────────────────────

def _rot(w: np.ndarray) -> np.ndarray:
    th = float(np.linalg.norm(w))
    if th < 1e-16:
        return np.eye(3)
    k = w / th
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + np.sin(th) * K + (1 - np.cos(th)) * K @ K


def _angle(R: np.ndarray) -> float:
    return float(np.degrees(np.arccos(np.clip((np.trace(R) - 1) / 2, -1, 1))))


def kabsch(A: np.ndarray, B: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """R, t minimising Σ |R a + t − b|²."""
    ca, cb = A.mean(0), B.mean(0)
    U, _, Vt = np.linalg.svd((A - ca).T @ (B - cb))
    D = np.diag([1, 1, np.sign(np.linalg.det(Vt.T @ U.T))])
    R = Vt.T @ D @ U.T
    return R, cb - R @ ca


def _subsample(P: np.ndarray, n: int, seed: int = 0) -> np.ndarray:
    if len(P) <= n:
        return np.arange(len(P))
    return np.sort(np.random.default_rng(seed).choice(len(P), n, replace=False))


def _icp(surf: Surface, P, R, t, sel, trim, iters, tol):
    hist = []
    for it in range(iters):
        Q = P @ R.T + t
        _, foot, n, _ = surf.closest(Q, sel)
        r = ((Q - foot) * n).sum(1)
        a = np.abs(r)
        keep = a <= np.quantile(a, trim)
        scale = 1.4826 * np.median(a[keep]) + 1e-15
        w = np.minimum(1.0, 1.5 * scale / np.maximum(a, 1e-300))[keep]
        c = Q[keep].mean(0)
        J = np.hstack([np.cross(Q[keep] - c, n[keep]), n[keep]])
        sw = np.sqrt(w)
        x = np.linalg.lstsq(J * sw[:, None], -r[keep] * sw, rcond=1e-10)[0]
        dR = _rot(x[:3])
        R, t = dR @ R, dR @ (t - c) + c + x[3:]
        rms = float(np.sqrt(np.mean(r[keep] ** 2)))
        hist.append(rms)
        if np.linalg.norm(x[:3]) < tol and np.linalg.norm(x[3:]) < tol * surf.h * 100:
            break
    return R, t, hist


def align(surf: Surface, P: np.ndarray, landmarks=None, datum=None, trim: float = 0.9, max_iter: int = 60,
          tol: float = 1e-10) -> tuple[np.ndarray, np.ndarray, dict]:
    if not 0.5 <= trim <= 1.0:
        raise TwinError('La fracción de puntos usada en la alineación (trim) va de 0.5 a 1.')
    sel = surf.subset(datum) if datum else None
    sub = P[_subsample(P, ICP_MAX_POINTS)]
    small = P[_subsample(P, 4000, 1)]
    if landmarks:
        A = np.asarray([l['scan'] for l in landmarks], float)
        B = np.asarray([l['nominal'] for l in landmarks], float)
        if len(A) < 3:
            raise TwinError('La alineación por puntos necesita al menos 3 parejas escaneo ↔ nominal.')
        cands = [kabsch(A, B) + ('puntos de referencia',)]
    else:
        w = surf.area / surf.area.sum()
        cn_ = (surf.centroid * w[:, None]).sum(0)
        Cn = ((surf.centroid - cn_) * w[:, None]).T @ (surf.centroid - cn_)
        cs = P.mean(0)
        Cs = np.cov((P - cs).T)
        _, Vn = np.linalg.eigh(Cn)
        _, Vs = np.linalg.eigh(Cs)
        cands = [(np.eye(3), np.zeros(3), 'identidad'), (np.eye(3), cn_ - cs, 'centroides')]
        for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            D = np.diag([sx, sy, sx * sy])
            R = Vn @ D @ Vs.T
            if np.linalg.det(R) < 0:
                continue
            cands.append((R, cn_ - R @ cs, 'ejes principales'))
    fits = []
    for R0, t0, how in cands:
        R1, t1, h = _icp(surf, small, R0, t0, None, trim, 12, 1e-6)
        fits.append((h[-1], _angle(R1), R1, t1, how))
    rbest = min(f[0] for f in fits)
    # a symmetric part fits equally well in several poses: take the smallest rotation among the equally good ones
    # (the scan roughly as the part is drawn) and report how many distinct poses tie
    good = [f for f in fits if f[0] <= 1.5 * rbest + 1e-3 * surf.h]
    best = min(good, key=lambda f: f[1])
    R, t, how = best[2], best[3], best[4]
    distinct = []
    for f in good:
        if all(_angle(f[2] @ g.T) > 5.0 for g in distinct):
            distinct.append(f[2])
    if sel is not None:                         # datum: keep the points whose closest face is a datum face
        tri0 = surf.closest(sub @ R.T + t)[0]
        use = np.flatnonzero(np.isin(tri0, sel))
        if len(use) < 6:
            raise TwinError('Ningún punto del escaneo cae sobre las caras de referencia (datum).')
        sub = sub[use]
    R, t, hist = _icp(surf, sub, R, t, sel, trim, max_iter, tol)
    ang = _angle(R)
    info = {'method': how, 'ambiguous_poses': len(distinct), 'rotation': R.tolist(), 'translation_m': t.tolist(), 'rotation_deg': ang,
            'translation_mm': float(np.linalg.norm(t) * 1e3), 'rms_m': hist[-1] if hist else None,
            'iterations': len(hist), 'n_points': int(len(sub)), 'trim': trim, 'datum': list(datum or []),
            'history': hist}
    return R, t, info


# ── deviation ────────────────────────────────────────────────────────────────

def scan_normals(Q: np.ndarray, k: int = NORMAL_K) -> np.ndarray:
    """Unoriented normal of every scan point = smallest principal direction of its k nearest neighbours."""
    from scipy.spatial import cKDTree
    k = min(k, len(Q))
    _, nb = cKDTree(Q).query(Q, k)
    X = Q[nb] - Q[nb].mean(1, keepdims=True)
    return np.linalg.eigh(np.einsum('kni,knj->kij', X, X))[1][:, :, 0]


def deviations(surf: Surface, Q: np.ndarray, max_distance: float | None = None, tolerance: float | None = None):
    """Signed deviation of the aligned points + per-face statistics."""
    tri, foot, n, d = surf.closest(Q)
    beyond = np.abs((scan_normals(Q) * n).sum(1)) < NORMAL_COS
    diag = float(np.linalg.norm(np.ptp(surf.nodes, 0)))
    lim = max_distance if max_distance else 0.05 * diag
    inl = (np.abs(d) <= lim) & ~beyond
    face = surf.face[tri]
    faces = []
    for k, name in enumerate(surf.names):
        m = inl & (face == k)
        own = surf.face == k
        if not own.any():
            continue
        hit = np.zeros(len(surf.tris), bool)
        hit[tri[m]] = True
        cov = float(surf.area[hit & own].sum() / surf.area[own].sum())
        if not m.any():
            faces.append({'face': name, 'n_points': 0, 'coverage': 0.0})
            continue
        dv = d[m]
        f = {'face': name, 'n_points': int(m.sum()), 'mean_m': float(dv.mean()), 'std_m': float(dv.std()),
             'min_m': float(dv.min()), 'max_m': float(dv.max()), 'rms_m': float(np.sqrt(np.mean(dv ** 2))),
             'p95_abs_m': float(np.quantile(np.abs(dv), 0.95)), 'coverage': cov,
             'area_m2': float(surf.area[own].sum())}
        if tolerance:
            f['ok'] = bool(np.abs(dv).max() <= tolerance)
        faces.append(f)
    dv = d[inl]
    lo, hi = (float(np.quantile(dv, 0.005)), float(np.quantile(dv, 0.995))) if len(dv) else (0.0, 0.0)
    if hi <= lo:
        lo, hi = lo - 1e-6, hi + 1e-6
    cnt, edges = np.histogram(np.clip(dv, lo, hi), bins=HIST_BINS, range=(lo, hi))
    summary = {'n_points': int(len(Q)), 'n_outliers': int(((np.abs(d) > lim)).sum()),
               'n_beyond_edges': int((beyond & (np.abs(d) <= lim)).sum()), 'max_distance_m': lim,
               'mean_m': float(dv.mean()) if len(dv) else None, 'std_m': float(dv.std()) if len(dv) else None,
               'min_m': float(dv.min()) if len(dv) else None, 'max_m': float(dv.max()) if len(dv) else None,
               'p95_abs_m': float(np.quantile(np.abs(dv), 0.95)) if len(dv) else None,
               'histogram': {'edges_m': edges.tolist(), 'counts': cnt.tolist()},
               'faces': faces, 'tolerance_m': tolerance}
    if tolerance:
        summary['out_of_tolerance'] = [f['face'] for f in faces if f.get('ok') is False]
    return {'tri': tri, 'd': d, 'inlier': inl, 'face': face}, summary


def nodal_field(surf: Surface, Q: np.ndarray, dev: dict, radius: float | None = None, min_points: int = 3):
    """(node ids, (k, 3) displacement, (k,) signed normal deviation) of the boundary nodes with scan data nearby."""
    from scipy.spatial import cKDTree
    from app.design.services.fem.morph import _face_node_normals
    R = radius or 1.5 * surf.h
    n = surf.mesh.n_nodes
    A = np.zeros((n, 3, 3))
    b = np.zeros((n, 3))
    nsum = np.zeros((n, 3))
    got = np.zeros(n, bool)
    inl = dev['inlier']
    for k in range(len(surf.names)):
        tris = surf.tris[surf.face == k]
        m = inl & (dev['face'] == k)
        if not len(tris) or m.sum() < min_points:
            continue
        ids, nrm = _face_node_normals(surf.mesh, tris)
        tree = cKDTree(Q[m])
        dk = dev['d'][m]
        near = tree.query_ball_point(surf.nodes[ids], R)
        for i, (node, nn, lst) in enumerate(zip(ids, nrm, near)):
            if len(lst) < min_points:
                continue
            dx = Q[m][lst] - surf.nodes[node]
            w = np.exp(-2 * (dx ** 2).sum(1) / R ** 2)
            if len(lst) >= 6:              # local linear fit: no one-sided bias at face edges (a mean was −5 %)
                t1 = np.cross(nn, [1.0, 0, 0] if abs(nn[0]) < 0.9 else [0, 1.0, 0])
                t1 /= np.linalg.norm(t1)
                Aw = np.column_stack([np.ones(len(lst)), dx @ t1, dx @ np.cross(nn, t1)]) * np.sqrt(w)[:, None]
                df = float(np.linalg.lstsq(Aw, dk[lst] * np.sqrt(w), rcond=1e-8)[0][0])
            else:
                df = float((w * dk[lst]).sum() / w.sum())
            A[node] += np.outer(nn, nn)
            b[node] += nn * df
            nsum[node] += nn
            got[node] = True
    ids = np.flatnonzero(got)
    w, V = np.linalg.eigh(A[ids])
    full = w > 1e-3 * w[:, -1:]
    winv = np.where(full, 1.0 / np.where(w > 0, w, 1), 0.0)
    u = np.einsum('kij,kj,klj,kl->ki', V, winv, V, b[ids])
    u = _complete_tangential(surf.nodes[ids], u, V, full.sum(1))
    nn = nsum[ids] / (np.linalg.norm(nsum[ids], axis=1, keepdims=True) + 1e-300)
    return ids, u, (u * nn).sum(1)


def _complete_tangential(X: np.ndarray, u: np.ndarray, V: np.ndarray, rank: np.ndarray) -> np.ndarray:
    """A node on one face only sees its normal deviation, an edge node misses the direction along the edge: the
    missing components come from a cubic RBF of the nodes that see more (corners → edges → face interiors). Without
    it a face shifted sideways (the end face of a bowed beam) kept its nodes in place and tore from its edges."""
    from app.design.services.fem.morph import MAX_CENTERS, RBF, _subsample
    u = u.copy()
    for r in (2, 1):
        known = np.flatnonzero(rank > r)
        todo = np.flatnonzero(rank == r)
        if len(known) < 5 or not len(todo):
            continue
        sel = _subsample(X, known, MAX_CENTERS)
        rbf = RBF(X[sel])
        F = rbf.evaluate(X[todo], rbf.fit(u[sel]))
        N = V[todo][:, :, :3 - r]                       # null directions (smallest eigenvalues first)
        u[todo] += np.einsum('kin,kn->ki', N, np.einsum('kin,ki->kn', N, F))
        rank = rank.copy()
        rank[todo] = r + 1                              # completed: known for the next level
    return u


# ── as built ────────────────────────────────────────────────────────────────

def scan_points(ab: dict) -> np.ndarray:
    """Points [m] of an as-built spec: inline ``points`` (tests) or the stored npz of a scan (``scan.path``)."""
    if ab.get('points') is not None:
        return np.asarray(ab['points'], float).reshape(-1, 3)
    path = (ab.get('scan') or {}).get('path')
    if not path:
        raise TwinError('La geometría «tal como se fabricó» no tiene escaneo.')
    from pathlib import Path
    p = Path(path)
    if not p.is_absolute():                     # DB URIs are relative to DATA_DIR (web and worker)
        from flask import current_app
        p = Path(current_app.config['DATA_DIR']) / p
    if not p.exists():
        raise TwinError(f'No se encuentra el fichero de puntos del escaneo ({path}).')
    with np.load(p) as z:
        return np.asarray(z['points'], float)


def measure(mesh, ab: dict, P: np.ndarray | None = None):
    """Alignment + deviation + nodal field of the scan on ``mesh`` → (surf, Q aligned, dev, summary, nodal)."""
    P = scan_points(ab) if P is None else P
    surf = Surface(mesh)
    lms = [{'scan': np.asarray(l['scan'], float), 'nominal': np.asarray(l['nominal'], float)}
           for l in ab.get('landmarks') or []]
    R, t, ainfo = align(surf, P, lms or None, ab.get('datum_faces') or None, float(ab.get('trim') or 0.9))
    Q = P @ R.T + t
    if len(Q) > DEV_MAX_POINTS:
        Q = Q[_subsample(Q, DEV_MAX_POINTS, 2)]
    dev, summ = deviations(surf, Q, ab.get('max_distance'), ab.get('tolerance'))
    summ['alignment'] = {k: v for k, v in ainfo.items() if k != 'history'}
    summ['alignment']['history'] = ainfo['history'][-10:]
    nodal = nodal_field(surf, Q, dev, ab.get('radius'))
    boundary = np.unique(surf.tris)
    summ['node_coverage'] = float(len(nodal[0]) / max(len(boundary), 1))
    return surf, Q, dev, summ, nodal


def build(mesh, ab: dict):
    """Study mesh morphed to the scan: boundary nodes with data → their measured displacement × ``factor`` (1 = as
    built, −1 = mirror compensation), ``nominal_faces`` held at the nominal shape, 11.5 ``constraints`` on top.
    → (mesh, report, nodal signed deviation [m] per mesh node, NaN where uncovered)."""
    from app.design.services.fem import morph as mo
    factor = float(ab.get('factor', 1.0))
    surf, Q, dev, summ, (ids, u, dn) = measure(mesh, ab)
    fixed = None
    if ab.get('nominal_faces'):
        fixed = np.unique(np.concatenate([np.asarray(mesh.face_sets[f]).ravel() for f in ab['nominal_faces']
                                          if f in mesh.face_sets] or [np.zeros(0, np.int64)]))
    try:
        U, info = mo.field_fields(mesh, ids, factor * u, fixed, ab.get('constraints'), 'escaneo')
        out, rep = mo.apply(mesh, {'handles': [{'amount': 1.0}], 'constraints': ab.get('constraints') or []},
                            U=U, info=info)
    except mo.MorphError as e:
        raise TwinError(f'Geometría tal como se fabricó: {e}') from e
    field = np.full(mesh.n_nodes, np.nan)
    field[ids] = dn
    summ.update(factor=factor, morph={k: v for k, v in rep.items() if k not in ('handles',)})
    return out, summ, field
