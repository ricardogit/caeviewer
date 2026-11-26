"""Ties and connectors for assemblies: multipoint constraints eliminated by transformation, u = T q + g.

Every constraint makes one DOF *dependent* on others (plus a constant): the system is solved for the remaining free
DOFs q, K_q = Tᵀ K T, exactly like the Dirichlet elimination of the plain linear path (no penalty, no Lagrange
multipliers, K_q stays symmetric positive definite for AMG-PCG). Reference points carry 6 DOFs (ux uy uz rx ry rz)
after the 3N node DOFs.

Spec keys (SI; linear static structural studies only):
  ties        [{label, master: face sets, slave: face sets, tolerance? m}] — dual-mortar tie (``mortar_operator``):
              slave nodes whose faces lie within ``tolerance`` of the master surface follow u_s = G D⁻¹M u_m
              (biorthogonal multipliers, Popp's modified T6 basis), which passes the patch test on non-matching meshes;
              [{label, auto: True, tolerance?}] — every pair of mesh bodies (connected components) whose boundaries
              touch, the side with more contact nodes being the slave.
  contacts    see fem/contact.py (separation + Coulomb friction on the same mortar operator).
  couplings   [{ref, label, face_set, kind 'rigid' | 'distributing', point? m}] — reference point (default: the
              area-weighted centroid of the faces). rigid (RBE2): the face nodes move with the point as a rigid body;
              distributing (RBE3): the point moves with the weighted least-squares rigid fit of the face nodes, loads
              on it spread without stiffening the face.
  connectors  [{label, kind 'spring', a: ref, b: ref | None (= ground), stiffness [kx ky kz krx kry krz]} (global
              axes, N/m and N·m/rad) | {label, kind 'bolt', a, b, diameter m, E?, nu?, preload? N}] — a bolt is a
              Timoshenko beam from a to b; its preload is exact (Abaqus/Nastran semantics: the preload state alone
              gives axial force = preload, then the bolt length is locked and the external loads act).
  bcs         {reference: ref, dofs [0..5], values [m | rad]} — remote displacement / rotation.
  loads       {reference: ref, force [N], moment [N·m]} — remote load at the point.

Conflicts: a prescribed node DOF keeps its value (the tie / rigid row on it is dropped and counted); a node already
dependent keeps its first constraint. A prescribed DOF of a distributing reference becomes a constraint on the face
DOF with the largest weight.
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp

from app.design.services.fem import tet_batch as tb
from app.design.services.fem.assembler import _face_tris
from app.design.services.fem.mesh import FEMMesh

REF_DOFS = 6
TIE_TOL = 0.1           # default explicit tie tolerance × median master edge
AUTO_TIE_TOL = 0.05     # default auto-contact tolerance × median boundary edge
MAX_PRELOADED = 24      # each preloaded bolt costs one extra solve
SHEAR_K = 0.9           # Timoshenko shear coefficient of a solid circular section


class ConnectorError(ValueError):
    """Bad tie / coupling / connector definition (message is user-facing, Spanish)."""


def has_connections(spec: dict) -> bool:
    return bool(spec.get('ties') or spec.get('couplings') or spec.get('connectors') or spec.get('contacts')
                or any('reference' in e for e in (spec.get('bcs') or []) + (spec.get('loads') or [])))


LINEAR_TYPES = ('linear_elastic_isotropic', 'linear_elastic_orthotropic')


def check_supported(spec: dict) -> None:
    phys = sorted(spec.get('physics') or ['structural'])
    mat = (spec.get('material') or {}).get('type', 'linear_elastic_isotropic')
    if phys != ['structural'] or mat not in LINEAR_TYPES or spec.get('time'):
        raise ConnectorError('Las uniones (tie, acoplamientos, muelles, tornillos) solo están disponibles en estudios '
                             'estructurales estáticos lineales: material elástico lineal, sin física térmica ni '
                             'análisis transitorio.')


def split_entries(entries: list) -> tuple[list, list]:
    """(node entries, reference entries)."""
    return [e for e in entries if 'reference' not in e], [e for e in entries if 'reference' in e]


# ── geometry helpers ─────────────────────────────────────────────────────────

def body_labels(elements: np.ndarray, n_nodes: int) -> tuple[np.ndarray, int]:
    """Connected component of every node (elements sharing a node belong to one body)."""
    from scipy.sparse.csgraph import connected_components
    el = np.asarray(elements)
    k = el.shape[1]
    r = np.repeat(el[:, 0], k - 1)
    c = el[:, 1:].ravel()
    A = sp.coo_matrix((np.ones(len(r)), (r, c)), shape=(n_nodes, n_nodes))
    n, lab = connected_components(A, directed=False)
    return lab, n


def _shape_tri(order: int, r, s):
    """Vectorised triangle shape functions and derivatives: N (..., n), dN/dr, dN/ds."""
    L = [1 - r - s, r, s]
    dLr, dLs = (-1.0, 1.0, 0.0), (-1.0, 0.0, 1.0)
    if order == 1:
        one = np.ones_like(r)
        return (np.stack(L, -1), np.stack([one * v for v in dLr], -1), np.stack([one * v for v in dLs], -1))
    N = [L[i] * (2 * L[i] - 1) for i in range(3)]
    Nr = [(4 * L[i] - 1) * dLr[i] for i in range(3)]
    Ns = [(4 * L[i] - 1) * dLs[i] for i in range(3)]
    for a, b in ((0, 1), (1, 2), (2, 0)):
        N.append(4 * L[a] * L[b])
        Nr.append(4 * (L[a] * dLr[b] + L[b] * dLr[a]))
        Ns.append(4 * (L[a] * dLs[b] + L[b] * dLs[a]))
    return np.stack(N, -1), np.stack(Nr, -1), np.stack(Ns, -1)


def _clamp(r, s):
    r, s = np.maximum(r, 0.0), np.maximum(s, 0.0)
    t = r + s
    over = t > 1
    r = np.where(over, r / np.where(over, t, 1), r)
    s = np.where(over, s / np.where(over, t, 1), s)
    return r, s


def project(nodes: np.ndarray, tris: np.ndarray, P: np.ndarray, k: int = 8, chunk: int = 20_000):
    """Closest point of every point P on the surface triangles (T3 or curved T6): → (triangle, r, s, distance).
    Candidates: the k nearest triangles by centroid plus every triangle incident to the 2 nearest vertices (the
    centroids of long thin triangles can all be farther than a neighbouring face's); flat projection on the corner
    triangles, then Gauss–Newton on the quadratic surface (T6) for the 3 best; coordinates clamped to the triangle."""
    from scipy.spatial import cKDTree
    tris = np.asarray(tris)
    X = nodes[tris]                                            # (m, n, 3)
    tree = cKDTree(X[:, :3].mean(1))
    corners = tris[:, :3].ravel()
    uniq, inv = np.unique(corners, return_inverse=True)
    vtree = cKDTree(nodes[uniq])
    owner = np.repeat(np.arange(len(tris)), 3)
    order = np.argsort(inv, kind='stable')
    cnt = np.bincount(inv, minlength=len(uniq))
    start = np.concatenate([[0], np.cumsum(cnt)[:-1]])
    inc = np.full((len(uniq), int(cnt.max())), -1, np.int64)
    inc[inv[order], np.arange(len(order)) - start[inv[order]]] = owner[order]
    k, kv = min(k, len(tris)), min(2, len(uniq))
    out = [_project(X, tree, vtree, inc, P[a:a + chunk], k, kv) for a in range(0, len(P), chunk)]
    return tuple(np.concatenate([o[i] for o in out]) for i in range(4))


def _flat(Xc, P):
    """Clamped coordinates and distance of P on the corner triangles Xc (p, c, n, 3)."""
    a, e1, e2 = Xc[..., 0, :], Xc[..., 1, :] - Xc[..., 0, :], Xc[..., 2, :] - Xc[..., 0, :]
    d = P[:, None, :] - a
    g11, g12, g22 = (e1 * e1).sum(-1), (e1 * e2).sum(-1), (e2 * e2).sum(-1)
    b1, b2 = (d * e1).sum(-1), (d * e2).sum(-1)
    det = g11 * g22 - g12 ** 2
    det = np.where(np.abs(det) > 0, det, 1e-300)
    r, s = _clamp((g22 * b1 - g12 * b2) / det, (g11 * b2 - g12 * b1) / det)
    dist = np.linalg.norm(d - r[..., None] * e1 - s[..., None] * e2, axis=-1)
    return r, s, dist


def _project(X, tree, vtree, inc, P, k, kv):
    order = 1 if X.shape[1] == 3 else 2
    _, cand = tree.query(P, k=k)
    _, vn = vtree.query(P, k=kv)
    cand = np.concatenate([cand.reshape(len(P), -1), inc[vn.reshape(len(P), -1)].reshape(len(P), -1)], axis=1)
    cand = np.where(cand < 0, cand[:, :1], cand)
    i = np.arange(len(P))[:, None]
    r, s, dist = _flat(X[cand][..., :3, :], P)
    if order == 2:                                             # curved T6: refine the 3 best flat candidates
        top = np.argsort(dist, axis=1)[:, :3]
        cand, r, s = cand[i, top], r[i, top], s[i, top]
        Xc = X[cand]
        for _ in range(4):
            N, Nr, Ns = _shape_tri(2, r, s)
            x = np.einsum('pkn,pknj->pkj', N, Xc)
            tr, ts = np.einsum('pkn,pknj->pkj', Nr, Xc), np.einsum('pkn,pknj->pkj', Ns, Xc)
            res = P[:, None, :] - x
            h11, h12, h22 = (tr * tr).sum(-1), (tr * ts).sum(-1), (ts * ts).sum(-1)
            c1, c2 = (tr * res).sum(-1), (ts * res).sum(-1)
            dd = h11 * h22 - h12 ** 2
            dd = np.where(np.abs(dd) > 0, dd, 1e-300)
            r, s = _clamp(r + (h22 * c1 - h12 * c2) / dd, s + (h11 * c2 - h12 * c1) / dd)
        N, _, _ = _shape_tri(2, r, s)
        dist = np.linalg.norm(P[:, None, :] - np.einsum('pkn,pknj->pkj', N, Xc), axis=-1)
    best = dist.argmin(1)
    j = np.arange(len(P))
    return cand[j, best], r[j, best], s[j, best], dist[j, best]


def median_edge(nodes: np.ndarray, tris: np.ndarray) -> float:
    C = nodes[np.asarray(tris)[:, :3]]
    return float(np.median(np.linalg.norm(C - np.roll(C, 1, axis=1), axis=2)))


def face_weights(nodes: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(nodes, tributary area) of a face set: T6 split into 4 linear triangles (∫N dA of a quadratic corner is 0)."""
    t3 = tb.split_t6(np.asarray(tris))
    C = nodes[t3]
    a = 0.5 * np.linalg.norm(np.cross(C[:, 1] - C[:, 0], C[:, 2] - C[:, 0]), axis=1)
    uniq, inv = np.unique(t3, return_inverse=True)
    w = np.bincount(inv.ravel(), weights=np.repeat(a / 3, 3), minlength=len(uniq))
    return uniq, w


def _cross(r):
    """[r]× such that [r]× θ = r × θ, batched (m, 3, 3)."""
    z = np.zeros(len(r))
    return np.stack([np.stack([z, -r[:, 2], r[:, 1]], -1), np.stack([r[:, 2], z, -r[:, 0]], -1),
                     np.stack([-r[:, 1], r[:, 0], z], -1)], 1)


def beam_stiffness(xa, xb, E: float, nu: float, d: float) -> tuple[np.ndarray, dict]:
    """12×12 Timoshenko beam (solid circular section, diameter d) between two 6-DOF points, global axes."""
    xa, xb = np.asarray(xa, float), np.asarray(xb, float)
    L = float(np.linalg.norm(xb - xa))
    if L <= 0:
        raise ConnectorError('Los dos extremos del tornillo coinciden: elige caras separadas (cabeza y tuerca).')
    e1 = (xb - xa) / L
    t = np.eye(3)[np.argmin(np.abs(e1))]
    e2 = np.cross(e1, t)
    e2 /= np.linalg.norm(e2)
    e3 = np.cross(e1, e2)
    G = E / (2 * (1 + nu))
    A, I = np.pi * d ** 2 / 4, np.pi * d ** 4 / 64
    J = 2 * I
    phi = 12 * E * I / (SHEAR_K * G * A * L ** 2)
    k = np.zeros((12, 12))
    ka, kt = E * A / L, G * J / L
    for i, j, v in ((0, 0, ka), (0, 6, -ka), (6, 6, ka), (3, 3, kt), (3, 9, -kt), (9, 9, kt)):
        k[i, j] = k[j, i] = v
    c = E * I / ((1 + phi) * L ** 3)
    bend = c * np.array([[12, 6 * L, -12, 6 * L], [6 * L, (4 + phi) * L ** 2, -6 * L, (2 - phi) * L ** 2],
                         [-12, -6 * L, 12, -6 * L], [6 * L, (2 - phi) * L ** 2, -6 * L, (4 + phi) * L ** 2]])
    for idx, sgn in (([1, 5, 7, 11], 1.0), ([2, 4, 8, 10], -1.0)):   # v-θz plane; w-θy plane (θy = −w')
        S = np.diag([1.0, sgn, 1.0, sgn])
        k[np.ix_(idx, idx)] += S @ bend @ S
    R = np.vstack([e1, e2, e3])
    Tm = np.kron(np.eye(4), R)
    return Tm.T @ k @ Tm, {'length_m': L, 'axis': e1.tolist(), 'EA_L': ka, 'local': k, 'T': Tm}


# ── dual mortar tie ──────────────────────────────────────────────────────────

MORTAR_ALPHA = 0.2      # T6 slave basis modification (Popp et al. 2012): corners get ∫N̂ > 0
MORTAR_LEVEL = 2        # quadrature: each slave triangle split 4^level times, Dunavant 7 points per piece (patch
MORTAR_COARSE_ABOVE = 4000   # test: level 1 → 1e-3 local error at the interface, level 2 → 1e-4; 4× the time, so
                             # interfaces with more slave triangles use level 1 (2.4 s per 3200 T6 faces)
_D7 = (np.array([[1 / 3, 1 / 3], [0.059715871789770, 0.470142064105115], [0.470142064105115, 0.059715871789770],
                 [0.470142064105115, 0.470142064105115], [0.797426985353087, 0.101286507323456],
                 [0.101286507323456, 0.797426985353087], [0.101286507323456, 0.101286507323456]]),
       np.array([0.225] + [0.132394152788506] * 3 + [0.125939180544827] * 3) / 2)


def mortar_quadrature(level: int = MORTAR_LEVEL):
    """Points (r, s) and weights (sum ½) on the reference triangle, Dunavant degree 5 on 4^level sub-triangles."""
    tris = [np.array([[0, 0], [1, 0], [0, 1]], float)]
    for _ in range(level):
        nxt = []
        for a, b, c in tris:
            ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
            nxt += [np.array(t) for t in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))]
        tris = nxt
    pts = [t[0] + _D7[0][:, :1] * (t[1] - t[0]) + _D7[0][:, 1:] * (t[2] - t[0]) for t in tris]
    return np.vstack(pts), np.tile(_D7[1], len(tris)) / len(tris)


def _modified_basis(n: int) -> np.ndarray:
    """Q with N̂ = Q N: identity for T3; T6 corners N_c + α(N_m + N_m'), mids (1 − 2α) N_m."""
    if n == 3:
        return np.eye(3)
    a = MORTAR_ALPHA
    Q = np.diag([1, 1, 1, 1 - 2 * a, 1 - 2 * a, 1 - 2 * a])
    for c, mids in ((0, (3, 5)), (1, (3, 4)), (2, (4, 5))):
        Q[c, list(mids)] = a
    return Q


def mortar_operator(nodes: np.ndarray, stris: np.ndarray, mtris: np.ndarray, tol: float, chunk: int = 4000):
    """Dual mortar tie u_s = W u_m (Wohlmuth's biorthogonal multipliers; T6 slaves in the modified basis of Popp et
    al. 2012): ∫ψ_i (u_s − u_m) dA = 0 with ∫ψ_i N̂_j = δ_ij ∫N̂_j makes D diagonal, so û_s = D⁻¹ M u_m and u_s = G û_s
    stay sparse. W reproduces linear fields exactly (the master interpolant of a linear field is linear across master
    element boundaries, so the quadrature is exact) and transfers a uniform traction exactly up to the quadrature of
    the master kinks. Only slave triangles whose quadrature points all project within ``tol`` take part.
    → (W csr over all nodes, slave nodes, info)."""
    n_nodes = len(nodes)
    stris, mtris = np.asarray(stris), np.asarray(mtris)
    ns, nm = stris.shape[1], mtris.shape[1]
    Q = _modified_basis(ns)
    qp, qw = mortar_quadrature(MORTAR_LEVEL if len(stris) <= MORTAR_COARSE_ABOVE else 1)
    N, Nr, Ns = _shape_tri(1 if ns == 3 else 2, qp[:, 0], qp[:, 1])
    Nh = N @ Q.T
    Mrows, Mcols, Mvals, Dg = [], [], [], np.zeros(n_nodes)
    full_all, gap = np.zeros(len(stris), bool), 0.0
    nq = len(qp)
    for a in range(0, len(stris), chunk):
        el = stris[a:a + chunk]
        X = nodes[el]
        x = np.einsum('qn,enj->eqj', N, X)
        J = np.linalg.norm(np.cross(np.einsum('qn,enj->eqj', Nr, X), np.einsum('qn,enj->eqj', Ns, X)), axis=2)
        dA = J * qw
        De = np.einsum('eq,qn->en', dA, Nh)
        Me = np.einsum('eq,qn,qm->enm', dA, Nh, Nh)
        A = De[:, :, None] * np.linalg.inv(Me)
        psi = np.einsum('eik,qk->eqi', A, Nh)
        tri, r, s, dist = project(nodes, mtris, x.reshape(-1, 3))
        full = (dist.reshape(-1, nq) <= tol).all(1)
        full_all[a:a + chunk] = full
        if not full.any():
            continue
        gap = max(gap, float(dist.reshape(-1, nq)[full].max()))
        Nm = _shape_tri(1 if nm == 3 else 2, r, s)[0].reshape(len(el), nq, nm)[full]
        mn = mtris[tri].reshape(len(el), nq, nm)[full]
        v = dA[full][:, :, None, None] * psi[full][:, :, :, None] * Nm[:, :, None, :]     # (f, q, i, k)
        Mrows.append(np.broadcast_to(el[full][:, None, :, None], v.shape).ravel())
        Mcols.append(np.broadcast_to(mn[:, :, None, :], v.shape).ravel())
        Mvals.append(v.ravel())
        np.add.at(Dg, el[full].ravel(), De[full].ravel())
    if not full_all.any():
        return None, np.zeros(0, np.int64), {'n_faces': 0, 'n_partial': int(len(stris)), 'max_gap_m': None}
    M = sp.csr_matrix((np.concatenate(Mvals), (np.concatenate(Mrows), np.concatenate(Mcols))),
                      shape=(n_nodes, n_nodes))
    sl = np.unique(stris[full_all])
    Dinv = np.zeros(n_nodes)
    Dinv[sl] = 1.0 / Dg[sl]
    Uhat = sp.diags(Dinv) @ M
    gi = {}
    if ns == 6:                                    # u_c = û_c, u_m = (1 − 2α) û_m + α (û_c1 + û_c2)
        a_ = MORTAR_ALPHA
        g = {}
        for e in stris[full_all]:
            for c in e[:3]:
                g[(int(c), int(c))] = gi[(int(c), int(c))] = 1.0
            for k, (i, j) in zip((3, 4, 5), ((0, 1), (1, 2), (2, 0))):
                m = int(e[k])
                g[(m, m)], g[(m, int(e[i]))], g[(m, int(e[j]))] = 1 - 2 * a_, a_, a_
                gi[(m, m)] = 1 / (1 - 2 * a_)
                gi[(m, int(e[i]))] = gi[(m, int(e[j]))] = -a_ / (1 - 2 * a_)
        keys = np.array(list(g.keys()), np.int64)
        G = sp.csr_matrix((np.array(list(g.values())), (keys[:, 0], keys[:, 1])), shape=(n_nodes, n_nodes))
        W = (G @ Uhat).tocsr()
    else:
        G = sp.csr_matrix((np.ones(len(sl)), (sl, sl)), shape=(n_nodes, n_nodes))
        gi = {(int(j), int(j)): 1.0 for j in sl}
        W = Uhat.tocsr()
    keys = np.array(list(gi.keys()), np.int64)
    Ginv = sp.csr_matrix((np.array(list(gi.values())), (keys[:, 0], keys[:, 1])), shape=(n_nodes, n_nodes))
    # dual quantities (contact): û_s = G⁻¹ u_s, û_s = D⁻¹ M u_m when tied, D = ∫N̂_j (positive)
    return W, sl, {'n_faces': int(full_all.sum()), 'n_partial': int((~full_all).sum()), 'max_gap_m': gap,
                   'G': G.tocsr(), 'Ginv': Ginv, 'Uhat': Uhat.tocsr(), 'D': Dg}


# ── constraint system ────────────────────────────────────────────────────────

class ConstrainedSystem:
    """Builds T, g and the reduced system for a mesh + spec; ``finish`` maps the reduced solutions back and
    reports tie / coupling / connector forces and the global equilibrium."""

    def __init__(self, mesh: FEMMesh, spec: dict, K: sp.spmatrix, F: np.ndarray,
                 node_presc: tuple[np.ndarray, np.ndarray], ref_bcs: list, ref_loads: list, material: dict,
                 dynamic: bool = False):
        """``dynamic``: modal / harmonic / transient (FASE 11.1) — free bodies are allowed (rigid-body modes)."""
        self.mesh = mesh
        self.N3 = 3 * mesh.n_nodes
        couplings = list(spec.get('couplings') or [])
        self.refs = {}
        for c in couplings:
            ref = c.get('ref') or c.get('label')
            if not ref or ref in self.refs:
                raise ConnectorError(f'Acoplamiento sin nombre o repetido: «{ref}».')
            self.refs[ref] = len(self.refs)
        self.n = self.N3 + REF_DOFS * len(self.refs)
        self.ONE = self.n
        self.rows: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        self.presc = {int(d): float(v) for d, v in zip(*node_presc)}
        self.info = {'ties': [], 'couplings': [], 'connectors': [], 'dropped_by_bc': 0, 'duplicates': 0}
        self.ref_point = np.zeros((len(self.refs), 3))
        self.ref_kind = {}
        self.pivots: list = []
        self.labels, self.n_bodies = body_labels(mesh.elements, mesh.n_nodes)
        self._parent = list(range(self.n_bodies + len(self.refs) + 1))   # last = ground
        self.GROUND = len(self._parent) - 1

        for i, t in enumerate(spec.get('ties') or []):
            self._tie(t, i)
        for c in couplings:
            self._coupling(c)
        from app.design.services.fem import contact as ct
        self.contacts = ct.setup(self, spec.get('contacts') or [])
        for b in ref_bcs:
            r = self._ref(b['reference'], 'condición')
            offs = [int(d) for d in b.get('dofs', range(6))]
            vals = list(b.get('values') or [0.0] * len(offs))
            vals += [0.0] * (len(offs) - len(vals))
            for d, v in zip(offs, vals):
                if not 0 <= d < 6:
                    raise ConnectorError(f'Grado de libertad {d} fuera de 0..5 en «{b.get("label", "")}».')
                self.presc[self.N3 + 6 * r + d] = float(v)
            self._join(self.n_bodies + r, self.GROUND)
        self.F_ext = np.zeros(self.n)
        self.F_ext[:self.N3] = F
        self.ref_load_info = []
        for ld in ref_loads:
            r = self._ref(ld['reference'], 'carga')
            f = np.asarray(ld.get('force') or [0, 0, 0], float)
            m = np.asarray(ld.get('moment') or [0, 0, 0], float)
            self.F_ext[self.N3 + 6 * r: self.N3 + 6 * r + 6] += np.concatenate([f, m])
            self.ref_load_info.append({'label': ld.get('label'), 'reference': ld['reference'],
                                       'force_N': f.tolist(), 'moment_Nm': m.tolist()})
        self.material = material or {}
        self.locked = None                            # bolt shortenings fixed after a preload step (contact)
        Kc, self.preload = self._connectors(spec.get('connectors') or [], material)
        for ld in spec.get('loads') or []:            # weight of the point masses (connector kind 'mass')
            if 'gravity' in ld:
                for pm in self.point_masses:
                    self.F_ext[pm['dofs'][:3]] += pm['mass_kg'] * np.asarray(ld['gravity'], float)
        self.K_ext = sp.block_diag((K, sp.csr_matrix((self.n - self.N3, self.n - self.N3)))).tocsr() + Kc
        self.Kc = Kc
        node_fixed = np.asarray(node_presc[0], np.int64)
        for b in np.unique(self.labels[node_fixed // 3]) if len(node_fixed) else []:
            self._join(int(b), self.GROUND)
        if self.contacts:
            ct.join_frictional(self, self.contacts)
        if not dynamic:
            self._check_support()
        self._base = (dict(self.rows), dict(self.presc), self.F_ext.copy(), dict(self.info))
        self.assemble()

    def assemble(self, extra_rows: dict | None = None, extra_F: np.ndarray | None = None, factor: float = 1.0):
        """(Re)build the reduced system: the fixed constraints + ``extra_rows`` (contact: dep → (cols, vals), a row
        whose dependent DOF is already constrained is refused and returned), external loads and prescribed values
        × ``factor`` + ``extra_F`` (friction forces). → set of refused dependent DOFs."""
        rows, presc, F, info = self._base
        self.rows, self.presc = dict(rows), {d: v * factor for d, v in presc.items()}
        self.F_ext = F * factor if extra_F is None else F * factor + extra_F
        refused = set()
        for d, rv in (extra_rows or {}).items():
            if d in self.rows or d in self.presc:
                refused.add(d)
            else:
                self.rows[d] = rv
        self.pivots = []
        self._resolve()
        self._distributing_presc()
        self._reduce()
        return refused

    # ── bookkeeping ──
    def _find(self, a):
        while self._parent[a] != a:
            self._parent[a] = self._parent[self._parent[a]]
            a = self._parent[a]
        return a

    def _join(self, a, b):
        self._parent[self._find(a)] = self._find(b)

    def _ref(self, ref, what):
        if ref not in self.refs:
            raise ConnectorError(f'La {what} usa el punto de referencia «{ref}», que no existe.')
        return self.refs[ref]

    def _add(self, dep: int, cols, vals) -> bool:
        if dep in self.presc and dep < self.N3:
            self.info['dropped_by_bc'] += 1
            return False
        if dep in self.rows:
            self.info['duplicates'] += 1
            return False
        self.rows[dep] = (np.asarray(cols, np.int64), np.asarray(vals, float))
        return True

    # ── ties ──
    def _tie(self, t: dict, i: int):
        mesh = self.mesh
        label = t.get('label') or f'tie {i + 1}'
        if t.get('auto'):
            return self._auto_tie(t, label)
        if not t.get('master') or not t.get('slave'):
            raise ConnectorError(f'«{label}»: el tie necesita caras maestras y esclavas.')
        mt = _face_tris(mesh, t['master'])
        st = _face_tris(mesh, t['slave'])
        tol = float(t['tolerance']) if t.get('tolerance') else TIE_TOL * median_edge(mesh.nodes, mt)
        self.info['ties'].append(self._tie_faces(st, mt, tol, label))

    def _tie_faces(self, st, mt, tol, label, auto_pair=None) -> dict:
        W, sl, inf = mortar_operator(self.mesh.nodes, st, mt, tol)
        if W is None:
            raise ConnectorError(f'«{label}»: ninguna cara esclava está a menos de {tol * 1e3:.3g} mm de las caras '
                                 'maestras; revisa la selección o aumenta la tolerancia.')
        master_nodes = set(np.unique(mt).tolist())
        tied = []
        for node in sl:
            if int(node) in master_nodes:          # shared node (conforming faces): already continuous
                continue
            row = W[node]
            cols, w = row.indices, row.data
            added = False
            for c in range(3):
                added |= self._add(3 * int(node) + c, 3 * cols + c, w)
            if added:
                tied.append(int(node))
        for b in np.unique(self.labels[sl]):
            self._join(int(b), int(self.labels[mt[0, 0]]))
        rec = {'label': label, 'n_slave_faces': inf['n_faces'], 'n_slave_faces_outside': inf['n_partial'],
               'n_tied': len(tied), 'tolerance_m': tol, 'max_gap_m': inf['max_gap_m'],
               'slave_nodes': np.asarray(tied, np.int64)}
        if auto_pair:
            rec['bodies'] = [int(auto_pair[0]) + 1, int(auto_pair[1]) + 1]
        return rec

    def touching_pairs(self, tol: float, what: str = 'unir'):
        """Pairs of mesh bodies whose boundaries are within ``tol``: [(slave, master, slave tris, master tris)];
        the slave is the side with more contact nodes."""
        mesh = self.mesh
        if self.n_bodies < 2:
            raise ConnectorError(f'La malla tiene un solo cuerpo; no hay nada que {what}.')
        bf = tb.boundary_faces(mesh.elements)
        fb = self.labels[bf[:, 0]]
        near: dict[tuple, np.ndarray] = {}
        for b in range(self.n_bodies):
            own, oi = bf[fb == b], np.flatnonzero(fb != b)
            if not len(own) or not len(oi):
                continue
            nb = np.unique(own[:, :3])
            tri, _, _, dist = project(mesh.nodes, bf[oi], mesh.nodes[nb])
            close = dist <= tol
            ob = fb[oi][tri]
            for o in np.unique(ob[close]):
                near[(b, int(o))] = nb[close & (ob == o)]
        out = []
        for a, b in sorted({tuple(sorted(k)) for k in near}):
            na, nb = len(near.get((a, b), ())), len(near.get((b, a), ()))
            slave, master = (a, b) if na > nb or (na == nb and a > b) else (b, a)
            sf = bf[fb == slave]
            st = sf[np.isin(sf[:, :3], near[(slave, master)]).all(1)]
            if len(st):
                out.append((slave, master, st, bf[fb == master]))
        return out

    def _auto_tie(self, t: dict, label: str):
        tol = float(t['tolerance']) if t.get('tolerance') else AUTO_TIE_TOL * median_edge(
            self.mesh.nodes, tb.boundary_faces(self.mesh.elements))
        try:
            pairs = self.touching_pairs(tol)
        except ConnectorError:
            raise ConnectorError(f'«{label}»: la malla tiene un solo cuerpo; no hay nada que unir.')
        if not pairs:
            raise ConnectorError(f'«{label}»: no se encontraron cuerpos en contacto (tolerancia {tol * 1e3:.3g} mm).')
        for slave, master, st, mt in pairs:
            self.info['ties'].append(self._tie_faces(st, mt, tol, f'{label} ({slave + 1}↔{master + 1})',
                                                     (slave, master)))

    # ── couplings ──
    def _coupling(self, c: dict):
        mesh = self.mesh
        ref = c.get('ref') or c.get('label')
        r = self.refs[ref]
        kind = c.get('kind', 'distributing')
        if kind not in ('rigid', 'distributing'):
            raise ConnectorError(f'Acoplamiento «{c.get("label") or ref}»: tipo «{kind}» (rigid | distributing).')
        tris = _face_tris(mesh, c['face_set'])
        nodes, w = face_weights(mesh.nodes, tris)
        X = mesh.nodes[nodes]
        xr = np.asarray(c['point'], float) if c.get('point') is not None else (w[:, None] * X).sum(0) / w.sum()
        self.ref_point[r] = xr
        self.ref_kind[ref] = kind
        base = self.N3 + 6 * r
        rr = X - xr
        for b in np.unique(self.labels[nodes]):
            self._join(int(b), self.n_bodies + r)
        G = np.concatenate([np.broadcast_to(np.eye(3), (len(nodes), 3, 3)), -_cross(rr)], axis=2)  # (m,3,6)

        def fit(sel):                             # [u_r; θ] = M⁻¹ Σ w_i G_iᵀ u_i over the nodes `sel`
            M = np.einsum('m,mai,maj->ij', w[sel], G[sel], G[sel])
            if not sel.any() or np.linalg.cond(M) > 1e12:
                return None
            A = np.linalg.solve(M, np.einsum('m,maj->jma', w[sel], G[sel]).reshape(6, -1))   # (6, 3m)
            return A, (3 * nodes[sel][:, None] + np.arange(3)).ravel()

        info = {'label': c.get('label') or ref, 'ref': ref, 'kind': kind, 'point_m': xr.tolist(),
                'n_nodes': int(len(nodes)), 'area_m2': float(w.sum())}
        if kind == 'rigid':                       # u_i = u_r + θ × r_i
            # nodes already taken by an earlier rigid coupling / tie or by supports keep that constraint; if the
            # rest cannot fix the 6 DOF of the reference (two rigid couplings on the same faces, a coupling on a
            # supported face) the reference follows the rigid fit of the taken nodes instead — exact when they
            # already move rigidly — and the remaining nodes are rigid to it
            taken = np.array([any((3 * int(nd) + a) in self.rows or (3 * int(nd) + a) in self.presc
                                  for a in range(3)) for nd in nodes])
            if taken.any() and fit(~taken) is None:
                f = fit(taken)
                if f is None:
                    raise ConnectorError(f'Acoplamiento «{info["label"]}»: sus caras ya están sujetas por otra unión '
                                         'o apoyo en nodos alineados; elige otras caras o un acoplamiento distribuido.')
                for d in range(6):
                    self._add(base + d, f[1], f[0][d])
                info['follows_shared_nodes'] = int(taken.sum())
            rows = ((0, [(1, rr[:, 2]), (2, -rr[:, 1])]), (1, [(2, rr[:, 0]), (0, -rr[:, 2])]),
                    (2, [(0, rr[:, 1]), (1, -rr[:, 0])]))
            for k, node in enumerate(nodes):
                if taken[k] and 'follows_shared_nodes' in info:
                    continue
                for comp, rot in rows:
                    self._add(3 * int(node) + comp, [base + comp] + [base + 3 + a for a, _ in rot],
                              [1.0] + [v[k] for _, v in rot])
        else:
            f = fit(np.ones(len(nodes), bool))
            if f is None:
                raise ConnectorError(f'Acoplamiento «{info["label"]}»: las caras no fijan las rotaciones '
                                     '(nodos alineados); usa un acoplamiento rígido o más caras.')
            for d in range(6):
                self._add(base + d, f[1], f[0][d])
        self.info['couplings'].append(info)

    # ── springs and bolts ──
    def _connectors(self, conns: list, material: dict):
        n = self.n
        rows, cols, vals = [], [], []
        preload = []
        self.point_masses = []
        for i, c in enumerate(conns):
            label = c.get('label') or f'conector {i + 1}'
            kind = c.get('kind')
            a = self._ref(c.get('a'), f'unión «{label}»')
            b = self._ref(c['b'], f'unión «{label}»') if c.get('b') is not None else None
            da = self.N3 + 6 * a + np.arange(6)
            if kind == 'spring':
                k6 = np.asarray(c.get('stiffness') or [], float)
                if k6.shape != (6,) or (k6 < 0).any() or not k6.any():
                    raise ConnectorError(f'«{label}»: el muelle necesita 6 rigideces ≥ 0 (kx ky kz krx kry krz).')
                Kl = np.diag(k6)
                if b is None:
                    dofs, Km = da, Kl
                    self._join(self.n_bodies + a, self.GROUND)
                else:
                    dofs = np.concatenate([da, self.N3 + 6 * b + np.arange(6)])
                    Km = np.block([[Kl, -Kl], [-Kl, Kl]])
                    self._join(self.n_bodies + a, self.n_bodies + b)
                rec = {'label': label, 'kind': 'spring', 'a': c['a'], 'b': c.get('b'), 'stiffness': k6.tolist(),
                       'dofs': dofs, 'K': Km}
            elif kind == 'bolt':
                if b is None:
                    raise ConnectorError(f'«{label}»: el tornillo une dos puntos (cabeza y tuerca).')
                d = float(c.get('diameter') or 0)
                E = float(c.get('E') or material.get('E') or 0)
                nu = float(c.get('nu') if c.get('nu') is not None else material.get('nu', 0.3))
                if d <= 0 or E <= 0:
                    raise ConnectorError(f'«{label}»: el tornillo necesita diámetro y E > 0.')
                dofs = np.concatenate([da, self.N3 + 6 * b + np.arange(6)])
                Km, geo = beam_stiffness(self.ref_point[a], self.ref_point[b], E, nu, d)
                self._join(self.n_bodies + a, self.n_bodies + b)
                rec = {'label': label, 'kind': 'bolt', 'a': c['a'], 'b': c['b'], 'diameter_m': d, 'E': E,
                       'length_m': geo['length_m'], 'axis': geo['axis'], 'EA_L': geo['EA_L'],
                       'dofs': dofs, 'K': Km, 'local': geo['local'], 'T': geo['T']}
                P = float(c.get('preload') or 0)
                if P:
                    rec['preload_N'] = P
                    preload.append(len(self.info['connectors']))
            elif kind == 'mass':                      # point mass + rotary inertia on a reference (no stiffness)
                if b is not None:
                    raise ConnectorError(f'«{label}»: la masa puntual va en un solo punto de referencia.')
                m = float(c.get('mass') or 0)
                J = np.asarray(c.get('inertia') or [0, 0, 0], float)
                if m <= 0 or J.shape != (3,) or (J < 0).any():
                    raise ConnectorError(f'«{label}»: la masa puntual necesita masa > 0 kg e inercias ≥ 0 kg·m².')
                rec = {'label': label, 'kind': 'mass', 'a': c['a'], 'mass_kg': m, 'inertia_kgm2': J.tolist(),
                       'dofs': da, 'K': np.zeros((6, 6))}
                self.point_masses.append(rec)
            else:
                raise ConnectorError(f'«{label}»: tipo de unión «{kind}» desconocido (spring | bolt | mass).')
            self.info['connectors'].append(rec)
            ii, jj = np.meshgrid(rec['dofs'], rec['dofs'], indexing='ij')
            rows.append(ii.ravel())
            cols.append(jj.ravel())
            vals.append(rec['K'].ravel())
        if len(preload) > MAX_PRELOADED:
            raise ConnectorError(f'{len(preload)} tornillos con pretensado (máximo {MAX_PRELOADED}): cada uno '
                                 'cuesta una resolución adicional.')
        if not rows:
            return sp.csr_matrix((n, n)), preload
        return sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                             shape=(n, n)), preload

    def _check_support(self):
        g = self._find(self.GROUND)
        free = sorted({b + 1 for b in range(self.n_bodies) if self._find(b) != g})
        if free:
            raise ConnectorError(
                f'{"El cuerpo" if len(free) == 1 else "Los cuerpos"} {", ".join(map(str, free[:10]))} de '
                f'{self.n_bodies} no {"está" if len(free) == 1 else "están"} unido{"s" if len(free) > 1 else ""} '
                'a ningún apoyo (movimiento de sólido rígido): agrega un tie, un conector o una condición de apoyo.')

    # ── elimination ──
    def _matrix(self) -> sp.csr_matrix:
        n1 = self.n + 1
        dep = np.fromiter(self.rows.keys(), np.int64, len(self.rows))
        prim = np.setdiff1d(np.arange(n1), dep)
        r = [prim] + [np.full(len(c), d, np.int64) for d, (c, _) in self.rows.items()]
        c = [prim] + [c for c, _ in self.rows.values()]
        v = [np.ones(len(prim))] + [v for _, v in self.rows.values()]
        return sp.csr_matrix((np.concatenate(v), (np.concatenate(r), np.concatenate(c))), shape=(n1, n1))

    def _resolve(self):
        S0 = self._matrix()
        dep = np.zeros(self.n + 1, bool)
        dep[list(self.rows)] = True
        S = S0
        for _ in range(40):
            if not np.diff(S.tocsc().indptr)[dep].any():
                self.S = S.tocsr()
                self.dep = dep
                return
            S = (S @ S).tocsr()
            S.data[np.abs(S.data) < 1e-15] = 0.0
            S.eliminate_zeros()
        raise ConnectorError('Las restricciones forman un ciclo (un nodo esclavo depende de sí mismo a través de '
                             'varios ties): revisa qué caras son maestras y cuáles esclavas.')

    def _distributing_presc(self):
        """A prescribed DOF of a distributing reference (a combination of face DOFs) → the face DOF with the
        largest coefficient becomes dependent: u_p = (v − c₀ − Σ a_k u_k) / a_p."""
        todo = sorted(d for d in self.presc if d >= self.N3 and self.dep[d])
        if todo:
            self.S_before = self.S
        for d in todo:
            v = self.presc.pop(d)
            row = self.S[d]
            cols, a = row.indices, row.data
            fixed = np.array([j == self.ONE or j in self.presc for j in cols])
            if (~fixed).sum() == 0:
                raise ConnectorError('Un desplazamiento remoto prescrito sobre un acoplamiento distribuido no deja '
                                     'grados de libertad libres en sus caras.')
            p = cols[~fixed][np.argmax(np.abs(a[~fixed]))]
            ap = a[cols == p][0]
            keep = cols != p
            cc = np.concatenate([cols[keep & (cols != self.ONE)], [self.ONE]])
            c0 = a[cols == self.ONE].sum()
            vv = np.concatenate([-a[keep & (cols != self.ONE)] / ap, [(v - c0) / ap]])
            self.rows[int(p)] = (cc, vv)
            self.pivots.append((d, int(p)))
            self._resolve()

    def _reduce(self):
        prim = np.flatnonzero(~self.dep)
        presc_dofs = np.array(sorted(self.presc), np.int64)
        is_fixed = np.zeros(self.n + 1, bool)
        is_fixed[presc_dofs] = True
        is_fixed[self.ONE] = True
        self.free = prim[~is_fixed[prim]]
        self.fixed = prim[is_fixed[prim]]
        fv = np.array([1.0 if j == self.ONE else self.presc[int(j)] for j in self.fixed])
        S = self.S[:self.n]
        self.T = S[:, self.free].tocsr()
        self.g = S[:, self.fixed] @ fv
        self.Kq = (self.T.T @ self.K_ext @ self.T).tocsr()
        self.rhs = [self.T.T @ (self.F_ext - self.K_ext @ self.g)]
        for j in self.preload:                       # unit shortening of bolt j: ±EA/L along its axis
            c = self.info['connectors'][j]
            f = np.zeros(self.n)
            e = np.asarray(c['axis']) * c['EA_L']
            f[c['dofs'][:3]] += e
            f[c['dofs'][6:9]] -= e
            self.rhs.append(self.T.T @ f)

    def near_nullspace(self) -> np.ndarray:
        """Rigid-body modes in the reduced unknowns (constraints are consistent with rigid motion)."""
        from app.design.services.fem.solver import rigid_body_modes
        X = self.mesh.nodes
        c = X.mean(0)
        B = np.zeros((self.n, 6))
        B[:self.N3] = rigid_body_modes(X)
        for r in range(len(self.refs)):
            x, y, z = self.ref_point[r] - c
            blk = np.zeros((6, 6))
            blk[:3, :3] = np.eye(3)
            blk[0, 3], blk[1, 3] = -y, x          # modes 3/4/5 = rotations about z / x / y (rigid_body_modes)
            blk[1, 4], blk[2, 4] = -z, y
            blk[0, 5], blk[2, 5] = z, -x
            blk[5, 3] = blk[3, 4] = blk[4, 5] = 1.0
            B[self.N3 + 6 * r: self.N3 + 6 * r + 6] = blk
        return B[self.free]

    # ── back substitution and report ──
    def finish(self, q_list: list) -> tuple[np.ndarray, dict]:
        u = self.T @ q_list[0] + self.g
        bolts = [self.info['connectors'][j] for j in self.preload]
        if bolts:
            U = [self.T @ q for q in q_list[1:]]
            if self.locked is not None:              # length locked after the preload step
                delta = np.asarray(self.locked, float)
            else:
                C = np.array([[c['EA_L'] * (float(np.dot(Uj[c['dofs'][6:9]] - Uj[c['dofs'][:3]], c['axis']))
                                            + (1.0 if i == j else 0.0))
                               for j, Uj in enumerate(U)] for i, c in enumerate(bolts)])
                # C_ii / (EA/L) = k_clamped / (k_bolt + k_clamped): ~0 when the bolt clamps nothing (the parts just
                # follow its shortening: no contact / tie between them) → the preload has no reaction
                frac = np.diag(C) / np.array([c['EA_L'] for c in bolts])
                if (frac < 1e-7).any() or not np.isfinite(C).all():
                    bad = bolts[int(np.argmin(frac))]
                    raise ConnectorError(f'«{bad["label"]}»: el pretensado no aprieta ninguna pieza (las caras de '
                                         'cabeza y tuerca se acercan libremente: falta contacto o tie entre las '
                                         'piezas unidas).')
                delta = np.linalg.solve(C, np.array([c['preload_N'] for c in bolts]))
            for dj, Uj in zip(delta, U):
                u = u + dj * Uj
            for c, dj in zip(bolts, delta):
                c['shortening_m'] = float(dj)
        F = self.F_ext.copy()
        for j, c in enumerate(bolts):
            e = np.asarray(c['axis']) * c['EA_L'] * c['shortening_m']
            F[c['dofs'][:3]] += e
            F[c['dofs'][6:9]] -= e
        R = self.K_ext @ u - F                        # residual: zero at free DOFs, reactions where constrained
        self.u_ext, self.R = u, R
        Rp = self.S[:self.n].T @ R                    # constraint forces carried to the primary DOFs
        out = self._report(u, R, Rp)
        return u[:self.N3], out

    def _report(self, u, R, Rp) -> dict:
        N3 = self.N3
        node_fixed = self.fixed[self.fixed < N3]
        ref_fixed = self.fixed[(self.fixed >= N3) & (self.fixed < self.n)]
        ref_r = {int(d): float(Rp[d]) for d in ref_fixed}
        if self.pivots:                               # distributing refs with prescribed DOFs: R_b = Σ λ_d ∇c_d
            Rb = self.S_before[:self.n].T @ R
            A = np.array([[self.S_before[d, p] for d, _ in self.pivots] for _, p in self.pivots])
            lam = np.linalg.solve(A, np.array([Rb[p] for _, p in self.pivots]))
            ref_r.update({d: float(v) for (d, _), v in zip(self.pivots, lam)})
        reaction = np.zeros(3)
        for c in range(3):
            reaction[c] += Rp[node_fixed[node_fixed % 3 == c]].sum()
            reaction[c] += sum(v for d, v in ref_r.items() if (d - N3) % 6 == c)
        conns = []
        for c in self.info['connectors']:
            du = u[c['dofs']]
            f = c['K'] @ du                           # forces the connector applies to... minus = on the structure
            rec = {k: v for k, v in c.items() if k not in ('dofs', 'K', 'local', 'T')}
            if c['kind'] == 'mass':
                conns.append(rec)
                continue
            if c['kind'] == 'spring':
                if c.get('b') is None:
                    reaction -= f[:3]                 # ground spring: support force on the structure is −k u
                    rec['force_N'] = (-f[:3]).tolist()
                    rec['moment_Nm'] = (-f[3:]).tolist()
                else:
                    rec['force_N'] = f[6:9].tolist()  # k·(u_b − u_a): positive = stretched
                    rec['moment_Nm'] = f[9:].tolist()
                    rec['elongation_m'] = (du[6:9] - du[:3]).tolist()
            else:
                fl = c['local'] @ (c['T'] @ du)       # local end forces (axis 1 = a → b)
                pre = c.get('shortening_m', 0.0) * c['EA_L']
                rec['axial_force_N'] = float(fl[6] + pre)
                rec['shear_force_N'] = float(np.hypot(fl[7], fl[8]))
                rec['torque_Nm'] = float(fl[9])
                rec['bending_moment_Nm'] = float(max(np.hypot(fl[4], fl[5]), np.hypot(fl[10], fl[11])))
                d = c['diameter_m']
                A, Zb = np.pi * d ** 2 / 4, np.pi * d ** 3 / 32
                rec['axial_stress_Pa'] = rec['axial_force_N'] / A
                rec['max_stress_Pa'] = abs(rec['axial_force_N']) / A + rec['bending_moment_Nm'] / Zb
                rec['elongation_m'] = float(np.dot(du[6:9] - du[:3], c['axis']))
            conns.append(rec)
        ties = []
        for t in self.info['ties']:
            sn = t['slave_nodes']
            dofs = (3 * sn[:, None] + np.arange(3)).ravel()
            ties.append({k: v for k, v in t.items() if k != 'slave_nodes'}
                        | {'force_N': [float(R[dofs[c::3]].sum()) for c in range(3)]})
        cpl = []
        for c in self.info['couplings']:
            r = self.refs[c['ref']]
            b = N3 + 6 * r
            rec = dict(c) | {'displacement_m': u[b:b + 3].tolist(), 'rotation_rad': u[b + 3:b + 6].tolist()}
            fixed_here = sorted(d - b for d in ref_r if b <= d < b + 6)
            if fixed_here:
                rec['reaction'] = {'dofs': fixed_here, 'values': [ref_r[b + d] for d in fixed_here]}
            cpl.append(rec)
        applied = [float(self.F_ext[:N3][c::3].sum() + sum(self.F_ext[N3 + 6 * r + c] for r in range(len(self.refs))))
                   for c in range(3)]
        # size of the load path for the equilibrium check (a pure remote moment applies no net force)
        lc = float(np.linalg.norm(np.ptp(self.mesh.nodes, axis=0))) or 1.0
        Fr = self.F_ext[N3:].reshape(-1, 6) if self.refs else np.zeros((0, 6))
        scale = max([max(float(np.abs(self.F_ext[:N3][c::3]).sum()) for c in range(3)),
                     float(np.abs(Fr[:, :3]).sum()), float(np.abs(Fr[:, 3:]).sum()) / lc,
                     0.5 * max(float(np.abs(Rp[node_fixed[node_fixed % 3 == c]]).sum()) for c in range(3))]
                    + [abs(k.get('axial_force_N', 0.0)) + k.get('shear_force_N', 0.0)
                       + float(np.abs(k.get('force_N', [0.0])).max()) for k in conns])
        return {'reaction_N': reaction.tolist(), 'applied_N': applied, 'scale_N': scale,
                'connections': {'ties': ties, 'couplings': cpl, 'connectors': conns,
                                'ref_loads': self.ref_load_info, 'n_bodies': int(self.n_bodies),
                                'n_constraints': int(self.dep.sum()), 'n_reduced_dofs': int(len(self.free)),
                                'dropped_by_bc': self.info['dropped_by_bc'],
                                'duplicates': self.info['duplicates']}}


def merge_meshes(parts: list[tuple[FEMMesh, str]]) -> FEMMesh:
    """Disjoint union of meshes (an assembly of separately meshed parts); face/node sets prefixed '<prefix>'."""
    nodes, els, fs, ns, off = [], [], {}, {}, 0
    for m, pre in parts:
        nodes.append(m.nodes)
        els.append(m.elements + off)
        for k, v in m.face_sets.items():
            fs[pre + k] = np.asarray(v) + off
        for k, v in m.node_sets.items():
            if k not in m.face_sets:
                ns[pre + k] = np.asarray(v) + off
        off += m.n_nodes
    return FEMMesh(np.vstack(nodes), np.vstack(els), node_sets=ns, face_sets=fs, canonical=True)
