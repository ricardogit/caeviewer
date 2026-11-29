"""Displacement fields for CAD write-back (numpy / scipy only, no pythonOCC).

A morphed / as-built / compensated study mesh gives, for every CAD face, its mesh nodes before (``P``) and their
displacement (``D``), both in the CAD units (mm). ``FaceField`` interpolates D anywhere near the face (cubic RBF
with a linear tail: affine fields are reproduced exactly); ``rigid_offset_fit`` recognises the motions a CAD
kernel can represent exactly (rigid motion, plus a uniform offset along given normals); ``plane_fit`` /
``cylinder_fit`` say whether moved points still lie on a plane / a cylinder (a face that only slides within its own
surface). ``interp_surface`` / ``interp_curve`` = cubic B-spline interpolation on the *original* parameters
(knots + poles in the OCC convention), so the trimming curves of a face stay valid.
"""
from __future__ import annotations

import numpy as np

MAX_CENTERS = 1500          # dense cubic RBF per face (LU of 1500² is ~0.1 s)
GREEDY_ADD = 200            # nodes added per greedy round (largest residual first)


class FaceField:
    """Interpolant of the nodal displacement of one face: exact at the RBF centres, greedy refinement until every
    node is matched to ``tol`` (or ``MAX_CENTERS``)."""

    def __init__(self, P: np.ndarray, D: np.ndarray, tol: float, shared: np.ndarray | None = None):
        """``shared``: mask of the nodes that also belong to other faces (edges, vertices); they are always RBF
        centres, so two faces meeting at an edge agree exactly at its nodes (a capped greedy fit skipped some and
        the vertices of a big face opened by 6 µm: the touching wires of the next face became 'intersecting')."""
        from app.design.services.fem.morph import _subsample
        P, D = np.asarray(P, float), np.asarray(D, float)
        keep = _dedupe(P)
        P, D = P[keep], D[keep]
        must = np.flatnonzero(np.asarray(shared, bool)[keep]) if shared is not None else np.arange(0)
        self.P, self.D = P, D
        self.max_d = float(np.linalg.norm(D, axis=1).max()) if len(D) else 0.0
        self.zero = self.max_d <= tol
        self.residual = 0.0
        if self.zero or len(P) < 2:
            self.rbf = None
            self.const = D.mean(0) if len(D) else np.zeros(3)
            return
        idx = np.union1d(_subsample(P, np.arange(len(P)), min(MAX_CENTERS // 2, len(P))), must)
        cap = max(MAX_CENTERS, len(must) + GREEDY_ADD)
        while True:
            self.rbf = PlanarRBF(P[idx])
            self.coef = self.rbf.fit(D[idx])
            err = np.linalg.norm(self.rbf.evaluate(P, self.coef) - D, axis=1)
            self.residual = float(err.max())
            if self.residual <= tol or len(idx) >= min(cap, len(P)):
                break
            mask = np.ones(len(P), bool)
            mask[idx] = False
            cand = np.flatnonzero(mask)
            worst = cand[np.argsort(-err[cand])[:GREEDY_ADD]]
            idx = np.sort(np.concatenate([idx, worst]))

    def __call__(self, X: np.ndarray) -> np.ndarray:
        X = np.asarray(X, float).reshape(-1, 3)
        if self.zero:
            return np.zeros_like(X)
        if self.rbf is None:
            return np.repeat(self.const[None], len(X), 0)
        return self.rbf.evaluate(X, self.coef)


class PlanarRBF:
    """Cubic polyharmonic RBF whose linear tail spans only the directions the centres extend along (a plane face's
    nodes are coplanar: the full [1, x, y, z] tail is singular there; a straight edge's are collinear)."""

    def __init__(self, centers: np.ndarray):
        from scipy.linalg import lu_factor
        self.c0 = centers.mean(0)
        _, sv, Vt = np.linalg.svd(centers - self.c0, full_matrices=False)
        self.s = float(sv[0] / np.sqrt(len(centers))) or 1.0
        dims = int((sv > 1e-8 * sv[0]).sum())
        self.B = Vt[:dims].T / self.s                       # 3 × dims: scaled principal coordinates
        self.C = (centers - self.c0) / self.s
        n = len(self.C)
        self.c2 = (self.C * self.C).sum(1)
        Pm = np.hstack([np.ones((n, 1)), (centers - self.c0) @ self.B])
        A = np.zeros((n + Pm.shape[1], n + Pm.shape[1]))
        A[:n, :n] = _phi(self.C, self.C, self.c2)
        A[:n, n:], A[n:, :n] = Pm, Pm.T
        self.lu = lu_factor(A)
        self.n, self.m = n, Pm.shape[1]

    def fit(self, values: np.ndarray) -> np.ndarray:
        from scipy.linalg import lu_solve
        rhs = np.zeros((self.n + self.m, values.shape[1]))
        rhs[:self.n] = values
        return lu_solve(self.lu, rhs)

    def evaluate(self, X: np.ndarray, coef: np.ndarray) -> np.ndarray:
        out = np.empty((len(X), coef.shape[1]))
        for a in range(0, len(X), 4000):
            Xa = X[a:a + 4000]
            K = _phi((Xa - self.c0) / self.s, self.C, self.c2)
            out[a:a + 4000] = K @ coef[:self.n] + coef[self.n] + ((Xa - self.c0) @ self.B) @ coef[self.n + 1:]
        return out


def _phi(Y, C, c2):
    r2 = np.maximum((Y * Y).sum(1)[:, None] + c2[None, :] - 2.0 * (Y @ C.T), 0.0)
    return r2 * np.sqrt(r2)


def _dedupe(P: np.ndarray) -> np.ndarray:
    """First index of every distinct point (shared mesh nodes are listed once per face set anyway)."""
    if not len(P):
        return np.arange(0)
    key = np.round(P / (np.ptp(P, 0).max() * 1e-9 + 1e-300)).astype(np.int64)
    _, first = np.unique(key, axis=0, return_index=True)
    return np.sort(first)


def kabsch(A: np.ndarray, B: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Proper rotation R and translation t minimising Σ|R a + t − b|² (rank-deficient sets: minimal rotation)."""
    ca, cb = A.mean(0), B.mean(0)
    H = (A - ca).T @ (B - cb)
    U, _, Vt = np.linalg.svd(H)
    d = np.sign(np.linalg.det(Vt.T @ U.T)) or 1.0
    R = Vt.T @ np.diag([1.0, 1.0, d]) @ U.T
    return R, cb - R @ ca


def rigid_offset_fit(P: np.ndarray, Q: np.ndarray, N: np.ndarray | None = None, iters: int = 100) -> dict:
    """Q ≈ R (P + δ N) + t: rigid motion after a uniform offset δ along the unit normals N (None → rigid only).
    Alternating Kabsch / offset steps until δ settles (linear convergence: 6 steps left 0.4979 for δ = 0.5 under a
    0.1 rad rotation, ~50 reach round-off). Returns {R, t, delta, residual (max point error)}."""
    delta = 0.0
    scale = float(np.ptp(P, 0).max()) if len(P) else 1.0
    for _ in range(iters if N is not None else 1):
        A = P + delta * N if N is not None else P
        R, t = kabsch(A, Q)
        if N is None:
            break
        # offset that best explains what is left along the rotated normals
        r = Q - (P @ R.T + t)
        new = float(np.mean(np.einsum('ij,ij->i', r, N @ R.T)))
        done = abs(new - delta) <= 1e-14 * max(scale, 1.0)
        delta = new
        if done:
            break
    A = P + delta * N if N is not None else P
    R, t = kabsch(A, Q)
    res = float(np.linalg.norm(A @ R.T + t - Q, axis=1).max()) if len(P) else 0.0
    return {'R': R, 't': t, 'delta': delta, 'residual': res}


def plane_fit(Q: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Least-squares plane (point, unit normal, max distance) of the points Q."""
    c = Q.mean(0)
    _, _, Vt = np.linalg.svd(Q - c, full_matrices=False)
    n = Vt[-1]
    return c, n, float(np.abs((Q - c) @ n).max())


def cylinder_fit(Q: np.ndarray, a0: np.ndarray, w0: np.ndarray, r0: float, iters: int = 20) -> dict:
    """Cylinder through Q by Gauss–Newton on |(q − a) × w| − r from (a0, w0, r0). Returns {point, axis, radius,
    residual}. The axis point is kept the foot of the old one (a moves ⟂ w only)."""
    a, w, r = np.array(a0, float), np.array(w0, float) / np.linalg.norm(w0), float(r0)
    for _ in range(iters):
        e1 = np.cross(w, [1.0, 0, 0] if abs(w[0]) < 0.9 else [0, 1.0, 0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(w, e1)
        d = Q - a
        radial = d - np.outer(d @ w, w)
        rho = np.linalg.norm(radial, axis=1)
        u = radial / np.maximum(rho, 1e-300)[:, None]
        f = rho - r
        s = d @ w
        # parameters: shift of a along e1, e2; tilt of w towards e1, e2; radius
        J = np.column_stack([-(u @ e1), -(u @ e2), -s * (u @ e1), -s * (u @ e2), -np.ones(len(Q))])
        step, *_ = np.linalg.lstsq(J, -f, rcond=None)
        a = a + step[0] * e1 + step[1] * e2
        w = w + step[2] * e1 + step[3] * e2
        w /= np.linalg.norm(w)
        r += step[4]
        if np.abs(step).max() < 1e-14 * max(r, 1.0):
            break
    d = Q - a
    rho = np.linalg.norm(d - np.outer(d @ w, w), axis=1)
    return {'point': a, 'axis': w, 'radius': r, 'residual': float(np.abs(rho - r).max())}


# --- cubic B-spline interpolation on given (original) parameters -------------------------------------------------

def _occ_knots(t: np.ndarray, k: int) -> tuple[list, list]:
    """scipy full knot vector → (distinct knots, multiplicities) for OCC."""
    knots, mults = [], []
    for v in t:
        if knots and abs(v - knots[-1]) <= 1e-14 * max(1.0, abs(v)):
            mults[-1] += 1
        else:
            knots.append(float(v))
            mults.append(1)
    return knots, mults


def interp_curve(params: np.ndarray, pts: np.ndarray, k: int = 3) -> dict:
    """Not-a-knot cubic interpolation x(t) through pts at params → {poles, knots, mults, degree} (clamped)."""
    from scipy.interpolate import make_interp_spline
    k = min(k, len(params) - 1)
    sp = make_interp_spline(params, pts, k=k, axis=0)
    knots, mults = _occ_knots(sp.t, k)
    return {'poles': np.asarray(sp.c), 'knots': knots, 'mults': mults, 'degree': k, 'spline': sp}


def interp_surface(u: np.ndarray, v: np.ndarray, pts: np.ndarray, k: int = 3) -> dict:
    """Tensor-product interpolation of pts[i, j] at (u_i, v_j) → {poles (nu, nv, 3), uknots, umults, vknots, vmults,
    udeg, vdeg, eval(U, V)}."""
    from scipy.interpolate import make_interp_spline
    ku, kv = min(k, len(u) - 1), min(k, len(v) - 1)
    su = make_interp_spline(u, pts, k=ku, axis=0)          # coefficients along u for every v sample
    sv = make_interp_spline(v, su.c, k=kv, axis=1)          # then along v
    poles = np.moveaxis(np.asarray(sv.c), 0, 1)             # scipy keeps the interpolation axis first
    uk, um = _occ_knots(su.t, ku)
    vk, vm = _occ_knots(sv.t, kv)

    def evaluate(U, V):
        from scipy.interpolate import BSpline
        cu = BSpline(sv.t, poles, kv, axis=1)(np.asarray(V))            # (nu, len(V), 3)
        return BSpline(su.t, cu, ku, axis=0)(np.asarray(U))             # (len(U), len(V), 3)

    return {'poles': poles, 'uknots': uk, 'umults': um, 'vknots': vk, 'vmults': vm, 'udeg': ku, 'vdeg': kv,
            'eval': evaluate}


# --- interpolation in a refined copy of the source surface's own spline space -----------------------------------

def refined_knots(lo: float, hi: float, base_knots=(), base_mults=(), base_degree: int = 3, degree: int = 3,
                  per_span: int = 4) -> np.ndarray:
    """Full clamped knot vector on [lo, hi]: the source's interior knots (multiplicity raised by degree − base degree,
    so the continuity at a kink is kept) + ``per_span`` uniform knots inside every span. A refitted B-spline face
    with C1 knots (fillets blended into a strip) rang when interpolated on a uniform C2 grid: 1.4 % of d."""
    eps = 1e-12 * max(1.0, abs(hi - lo))
    inner = [(float(k), min(degree, int(m) + degree - base_degree))
             for k, m in zip(base_knots, base_mults) if lo + eps < k < hi - eps]
    breaks = [lo] + [k for k, _ in inner] + [hi]
    mult = dict(inner)
    t = [lo] * (degree + 1)
    for a, b in zip(breaks[:-1], breaks[1:]):
        if a != lo:
            t += [a] * mult[a]
        t += list(np.linspace(a, b, per_span + 2)[1:-1])
    t += [hi] * (degree + 1)
    return np.asarray(t)


def greville(t: np.ndarray, k: int) -> np.ndarray:
    n = len(t) - k - 1
    g = np.array([t[i + 1:i + k + 1].mean() for i in range(n)])
    return np.clip(g, t[k], t[n])          # the mean of k equal end knots may land one ulp outside


def interp_tensor(tu: np.ndarray, ku: int, tv: np.ndarray, kv: int, target) -> dict:
    """Interpolation at the Greville points of (tu, ku) × (tv, kv) of ``target(U, V)`` → (len U, len V, 3).
    Returns the same dict as ``interp_surface`` plus the Greville points."""
    from scipy.interpolate import BSpline
    gu, gv = greville(tu, ku), greville(tv, kv)
    T = np.asarray(target(gu, gv), float)
    Bu = BSpline.design_matrix(gu, tu, ku).toarray()
    Bv = BSpline.design_matrix(gv, tv, kv).toarray()
    C = np.linalg.solve(Bu, T.reshape(len(gu), -1)).reshape(T.shape)
    C = np.linalg.solve(Bv, np.moveaxis(C, 1, 0).reshape(len(gv), -1)).reshape(len(gv), len(gu), 3)
    poles = np.moveaxis(C, 0, 1)
    uk, um = _occ_knots(tu, ku)
    vk, vm = _occ_knots(tv, kv)

    def evaluate(U, V):
        cu = BSpline(tv, poles, kv, axis=1)(np.asarray(V))
        return BSpline(tu, cu, ku, axis=0)(np.asarray(U))

    return {'poles': poles, 'uknots': uk, 'umults': um, 'vknots': vk, 'vmults': vm, 'udeg': ku, 'vdeg': kv,
            'eval': evaluate, 'gu': gu, 'gv': gv}
