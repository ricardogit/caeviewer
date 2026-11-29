"""MITC6 curved shell triangle (FASE 11.7), 6 nodes × 6 DOF (u v w θx θy θz, global), DB-free.

**Geometry / kinematics** (continuum-degenerated shell, Bathe): x(r, s, ζ) = Σ hᵢ xᵢ + ζ t/2 Σ hᵢ Vᵢ, with hᵢ the
quadratic triangle shape functions (corners 0 1 2, mids 3 (0-1) 4 (1-2) 5 (2-0)) and Vᵢ the **director** of node i in
that element (`directors`: the mean normal of the elements meeting at the node within `FOLD_DEG` of each other — at a
fold or a T-junction each wall keeps its own director, the global rotations tie them). u = Σ hᵢ uᵢ + ζ t/2 Σ hᵢ θᵢ × Vᵢ:
rigid motions u = Ω × x are reproduced exactly (zero strain whatever the directors).

**Strains**: covariant e_ab = ½(g_a·u,b + g_b·u,a) (e_ζζ dropped: plane stress), transformed to the local
Cartesian frame
at each point (e3 ∥ g_r × g_s, e1 ∥ g_r); D = plane-stress isotropic + κG on the transverse shear.

**MITC transverse shear**: the covariant (γ_rζ, γ_sζ) of the displacement field lock in thin shells; they are replaced
by the assumed field of the second-order tangential-continuous space (Nédélec, 8 terms):
γ_r = a₁ + b₁r + c₁s + s(d r + e s), γ_s = a₂ + b₂r + c₂s − r(d r + e s) — the MITC6a form (Lee & Bathe 2004) — tied
to the tangential shear at the two Gauss points of each edge and to both components at the centroid (the 8×8 tying
matrix is element-independent and inverted once). Integration 7-point (degree 5) × 2 through the thickness.

**Drilling**: penalty `DRILL` · G t on (θ·e3 − ω)², ω = ½(e2·u,1 − e1·u,2), at the in-plane points of the mid-surface:
zero for rigid rotations.

Stresses: in-plane σ at ζ = ±1 (top = +e3) at the element nodes and the centroid → von Mises max of the two faces;
N = t(σ_t + σ_b)/2, M = t²(σ_t − σ_b)/12 at the centroid in the frame (e1 ∥ g_r).
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp

DRILL = 1e-3
KAPPA = 5.0 / 6.0
FOLD_DEG = 20.0

_a1, _b1, _w1 = 0.059715871789770, 0.470142064105115, 0.132394152788506
_a2, _b2, _w2 = 0.797426985353087, 0.101286507323456, 0.125939180544827
_L = np.array([[1 / 3, 1 / 3, 1 / 3], [_a1, _b1, _b1], [_b1, _a1, _b1], [_b1, _b1, _a1],
               [_a2, _b2, _b2], [_b2, _a2, _b2], [_b2, _b2, _a2]])
G7 = (_L[:, 1:], 0.5 * np.array([0.225, _w1, _w1, _w1, _w2, _w2, _w2]))     # (r, s), weights (Σ = ½)
ZG = (np.array([-1.0, 1.0]) / np.sqrt(3.0), np.ones(2))
NODES_RS = np.array([[0, 0], [1, 0], [0, 1], [0.5, 0], [0.5, 0.5], [0, 0.5]], float)
SUB = np.array([[0, 3, 5], [3, 1, 4], [5, 4, 2], [3, 4, 5]])                  # 4 linear triangles (drawing)
EDGES = np.array([[0, 3, 1], [1, 4, 2], [2, 5, 0]])


def shape(r, s):
    """→ h (6,), h_r (6,), h_s (6,) at one point."""
    L1, L2, L3 = 1 - r - s, r, s
    h = np.array([L1 * (2 * L1 - 1), L2 * (2 * L2 - 1), L3 * (2 * L3 - 1), 4 * L1 * L2, 4 * L2 * L3, 4 * L3 * L1])
    hr = np.array([1 - 4 * L1, 4 * L2 - 1, 0.0, 4 * (L1 - L2), 4 * L3, -4 * L3])
    hs = np.array([1 - 4 * L1, 0.0, 4 * L3 - 1, -4 * L2, 4 * L2, 4 * (L1 - L3)])
    return h, hr, hs


# ── assumed shear: basis, tying functionals ──────────────────────────────────

def _basis(r, s):
    """(8, 2): the 8 vector fields (γ_r, γ_s) of the assumed space at (r, s)."""
    return np.array([[1, 0], [r, 0], [s, 0], [0, 1], [0, r], [0, s], [s * r, -r * r], [s * s, -r * s]], float)


_g = 0.5 - 0.5 / np.sqrt(3.0), 0.5 + 0.5 / np.sqrt(3.0)
# (r, s, weights on (γ_r, γ_s)): edge 0-1 (s = 0) tangential γ_r, edge 2-0 (r = 0) γ_s, edge 1-2 γ_s − γ_r, centroid
TYING = ([(g, 0.0, (1.0, 0.0)) for g in _g] + [(0.0, g, (0.0, 1.0)) for g in _g]
         + [(1 - g, g, (-1.0, 1.0)) for g in _g] + [(1 / 3, 1 / 3, (1.0, 0.0)), (1 / 3, 1 / 3, (0.0, 1.0))])
_M = np.array([[_basis(r, s)[c] @ np.asarray(w) for c in range(8)] for r, s, w in TYING])
MINV = np.linalg.inv(_M)                                         # coefficients = MINV @ tying values


def _S(V):
    """Cross-product matrices S(v) θ = v × θ, (…, 3) → (…, 3, 3)."""
    z = np.zeros(V.shape[:-1])
    return np.stack([np.stack([z, -V[..., 2], V[..., 1]], -1), np.stack([V[..., 2], z, -V[..., 0]], -1),
                     np.stack([-V[..., 1], V[..., 0], z], -1)], -2)


def directors(X, tris, fold_deg=FOLD_DEG):
    """Director per (element, node) (m, 6, 3): normals of the quadratic geometry at the node, averaged over the
    elements at that node whose normal is within ``fold_deg`` of this one."""
    m = len(tris)
    P = X[tris]
    n_slot = np.zeros((m, 6, 3))
    for i, (r, s) in enumerate(NODES_RS):
        _, hr, hs = shape(r, s)
        n = np.cross(np.einsum('i,mik->mk', hr, P), np.einsum('i,mik->mk', hs, P))
        n_slot[:, i] = n / np.linalg.norm(n, axis=1, keepdims=True)
    node = tris.ravel()
    ns = n_slot.reshape(-1, 3)
    acc = np.zeros((len(X), 3))
    np.add.at(acc, node, ns)
    avg = acc / (np.linalg.norm(acc, axis=1, keepdims=True) + 1e-300)
    c = np.cos(np.radians(fold_deg))
    smooth = np.ones(len(X), bool)
    np.logical_and.at(smooth, node, (ns * avg[node]).sum(1) > c)
    V = avg[node].copy()
    bad = ~smooth[node]
    if bad.any():                                                 # folds / junctions: group per slot
        order = np.argsort(node, kind='stable')
        starts = np.searchsorted(node[order], np.unique(node[bad]))
        for st in starts:
            k = int(node[order][st])
            idx = order[st: st + int(np.searchsorted(node[order], k, 'right') - st)]
            nn = ns[idx]
            close = (nn @ nn.T) > c
            v = close.astype(float) @ nn
            V[idx] = v / np.linalg.norm(v, axis=1, keepdims=True)
    return V.reshape(m, 6, 3)


def _point(P, V, t, r, s, z):
    """Kinematics at (r, s, ζ) for all elements → g (m, 3, 3) rows g_r g_s g_ζ, Gd (m, 3, 3, 36) u,a = Gd d, h."""
    m = len(P)
    h, hr, hs = shape(r, s)
    ht = 0.5 * t[:, None, None]
    Y = P + z * ht * V
    g = np.stack([np.einsum('i,mik->mk', hr, Y), np.einsum('i,mik->mk', hs, Y),
                  np.einsum('i,mik->mk', h, ht * V)], 1)
    SV = _S(V)                                                    # (m, 6, 3, 3)
    Gd = np.zeros((m, 3, 3, 36))
    for i in range(6):
        for a, c in ((0, hr[i]), (1, hs[i])):
            Gd[:, a, :, 6 * i:6 * i + 3] = c * np.eye(3)
            Gd[:, a, :, 6 * i + 3:6 * i + 6] = -c * z * ht[:, 0, 0, None, None] * SV[:, i]
        Gd[:, 2, :, 6 * i + 3:6 * i + 6] = -h[i] * ht[:, 0, 0, None, None] * SV[:, i]
    return g, Gd, h


def _cov(g, Gd):
    """Covariant rows (m, 5, 36): e_rr, e_ss, γ_rs, γ_rζ, γ_sζ (engineering)."""
    d = lambda a, b: np.einsum('mk,mkj->mj', g[:, a], Gd[:, b])        # noqa: E731
    return np.stack([d(0, 0), d(1, 1), d(0, 1) + d(1, 0), d(0, 2) + d(2, 0), d(1, 2) + d(2, 1)], 1)


def _frame(g):
    """Local frame rows e1 e2 e3 (m, 3, 3) and A_ka = g^a · e_k (m, 3, 3)."""
    e3 = np.cross(g[:, 0], g[:, 1])
    e3 /= np.linalg.norm(e3, axis=1, keepdims=True)
    e1 = g[:, 0] / np.linalg.norm(g[:, 0], axis=1, keepdims=True)
    e2 = np.cross(e3, e1)
    E = np.stack([e1, e2, e3], 1)
    Gcon = np.linalg.inv(np.transpose(g, (0, 2, 1)))              # rows = contravariant g^a
    return E, np.einsum('mak,mlk->mla', Gcon, E)                  # A[m, k, a] = g^a · e_k


def _local(cov, A):
    """Covariant engineering rows → local [ε11, ε22, γ12, γ13, γ23] rows (m, 5, 36)."""
    m, _, nd = cov.shape
    Et = np.zeros((m, 3, 3, nd))
    Et[:, 0, 0], Et[:, 1, 1] = cov[:, 0], cov[:, 1]
    Et[:, 0, 1] = Et[:, 1, 0] = 0.5 * cov[:, 2]
    Et[:, 0, 2] = Et[:, 2, 0] = 0.5 * cov[:, 3]
    Et[:, 1, 2] = Et[:, 2, 1] = 0.5 * cov[:, 4]
    eps = np.einsum('mka,mlb,mabj->mklj', A, A, Et)
    return np.stack([eps[:, 0, 0], eps[:, 1, 1], 2 * eps[:, 0, 1], 2 * eps[:, 0, 2], 2 * eps[:, 1, 2]], 1)


def _assumed_shear(P, V, t, z):
    """Coefficients (m, 8, 36) of the assumed (γ_r, γ_s) at thickness level ζ."""
    tv = []
    for r, s, w in TYING:
        g, Gd, _ = _point(P, V, t, r, s, z)
        c = _cov(g, Gd)
        tv.append(w[0] * c[:, 3] + w[1] * c[:, 4])
    return np.einsum('cq,mqj->mcj', MINV, np.stack(tv, 1))


def _Dm(E, nu):
    return np.array([[1, nu, 0], [nu, 1, 0], [0, 0, (1 - nu) / 2]]) * E / (1 - nu ** 2)


def assemble(X, tris, t, E, nu):
    """Global K (6N × 6N CSR) + element data."""
    X = np.asarray(X, float)
    tris = np.asarray(tris, np.int64)
    m = len(tris)
    tt = np.asarray(t, float) if np.ndim(t) else np.full(m, float(t))
    P = X[tris]
    V = directors(X, tris)
    G = E / (2 * (1 + nu))
    D = np.zeros((5, 5))
    D[:3, :3] = _Dm(E, nu)
    D[3, 3] = D[4, 4] = KAPPA * G
    K = np.zeros((m, 36, 36))
    area = np.zeros(m)
    for z, wz in zip(*ZG):
        C = _assumed_shear(P, V, tt, z)
        for (r, s), w in zip(*G7):
            g, Gd, _ = _point(P, V, tt, r, s, z)
            cov = _cov(g, Gd)
            bas = _basis(r, s)
            cov[:, 3] = np.einsum('c,mcj->mj', bas[:, 0], C)
            cov[:, 4] = np.einsum('c,mcj->mj', bas[:, 1], C)
            _, A = _frame(g)
            B = _local(cov, A)
            dV = np.abs(np.linalg.det(g)) * w * wz
            K += np.einsum('mai,ab,mbj->mij', B, D, B) * dV[:, None, None]
    for (r, s), w in zip(*G7):                                    # drilling + area on the mid-surface
        g, Gd, h = _point(P, V, tt, r, s, 0.0)
        Ef, A = _frame(g)
        dA = np.linalg.norm(np.cross(g[:, 0], g[:, 1]), axis=1) * w
        area += dA
        grad = np.einsum('mka,mapj->mkpj', A, Gd)                 # u,_k (along e_k) rows
        om = 0.5 * (np.einsum('mp,mpj->mj', Ef[:, 1], grad[:, 0]) - np.einsum('mp,mpj->mj', Ef[:, 0], grad[:, 1]))
        th = np.zeros((m, 36))
        for i in range(6):
            th[:, 6 * i + 3:6 * i + 6] = h[i] * Ef[:, 2]
        d = th - om
        K += np.einsum('mi,mj->mij', d, d) * (DRILL * G * tt * dA)[:, None, None]
    dofs = (6 * tris[:, :, None] + np.arange(6)).reshape(m, 36)
    n = 6 * len(X)
    Kg = sp.coo_matrix((K.ravel(), (np.repeat(dofs, 36, axis=1).ravel(), np.tile(dofs, (1, 36)).ravel())),
                       shape=(n, n)).tocsr()
    return Kg, {'A': area, 'V': V, 'dofs': dofs, 't': tt, 'order': 2}


def loads_surface(X, tris, data, sel, pressure=None, force_density=None):
    """Consistent nodal forces of a pressure (along −n) or a force per area [N/m²] on the elements ``sel``."""
    F = np.zeros(6 * len(X))
    P = X[tris[sel]]
    for (r, s), w in zip(*G7):
        h, hr, hs = shape(r, s)
        nA = np.cross(np.einsum('i,mik->mk', hr, P), np.einsum('i,mik->mk', hs, P)) * w
        if pressure is not None:
            f = -float(pressure) * nA
        else:
            f = np.linalg.norm(nA, axis=1)[:, None] * force_density
        for i in range(6):
            np.add.at(F, (6 * tris[sel, i][:, None] + np.arange(3)).ravel(), (h[i] * f).ravel())
    return F


def stresses(X, tris, data, u6, t, E, nu):
    """→ (σvM at the centroid (m,), N (m, 3), M (m, 3), σvM at the element nodes (m, 6))."""
    P = np.asarray(X, float)[tris]
    V, tt = data['V'], data['t']
    ue = np.asarray(u6).ravel()[data['dofs']]
    Dm = _Dm(E, nu)
    pts = [(1 / 3, 1 / 3)] + [tuple(p) for p in NODES_RS]
    vm = np.zeros((len(tris), len(pts)))
    sig = {}
    for z in (1.0, -1.0):
        for k, (r, s) in enumerate(pts):
            g, Gd, _ = _point(P, V, tt, r, s, z)
            eps = np.einsum('maj,mj->ma', _local(_cov(g, Gd), _frame(g)[1])[:, :3], ue)
            sg = eps @ Dm.T
            vm[:, k] = np.maximum(vm[:, k], np.sqrt(sg[:, 0] ** 2 - sg[:, 0] * sg[:, 1] + sg[:, 1] ** 2
                                                    + 3 * sg[:, 2] ** 2))
            if k == 0:
                sig[z] = sg
    N = tt[:, None] * 0.5 * (sig[1.0] + sig[-1.0])
    M = tt[:, None] ** 2 / 12 * (sig[1.0] - sig[-1.0])
    return vm[:, 0], N, M, vm[:, 1:]


def edge_weights(X, tris, nodes):
    """Consistent shares of a total edge load on quadratic edges (corners L/6, mid 2L/3) of a node set."""
    on = np.zeros(len(X), bool)
    on[nodes] = True
    E = tris[:, EDGES].reshape(-1, 3)
    key = np.sort(E[:, [0, 2]], axis=1)
    _, first = np.unique(key, axis=0, return_index=True)
    E = E[first]
    E = E[on[E].all(1)]
    acc = np.zeros(len(X))
    if len(E):
        L = np.linalg.norm(X[E[:, 1]] - X[E[:, 0]], axis=1) + np.linalg.norm(X[E[:, 2]] - X[E[:, 1]], axis=1)
        np.add.at(acc, E[:, 0], L / 6)
        np.add.at(acc, E[:, 1], 2 * L / 3)
        np.add.at(acc, E[:, 2], L / 6)
    w = acc[nodes]
    return w / w.sum() if w.sum() > 0 else np.full(len(nodes), 1.0 / len(nodes))


def boundary_edges(tris):
    """Quadratic boundary edges (k, 3) (corner, mid, corner) of a T6 shell mesh."""
    E = tris[:, EDGES].reshape(-1, 3)
    key = np.sort(E[:, [0, 2]], axis=1)
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    return E[cnt[inv.ravel()] == 1]


def quadratic(X, tris):
    """T3 mesh → T6 (mids at the straight edge midpoints) → (X6, tris6, index map of the old nodes = identity)."""
    E = np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    u, inv = np.unique(E, axis=0, return_inverse=True)
    mid = len(X) + inv.reshape(3, -1).T
    X6 = np.vstack([X, 0.5 * (X[u[:, 0]] + X[u[:, 1]])])
    return X6, np.column_stack([tris, mid])
