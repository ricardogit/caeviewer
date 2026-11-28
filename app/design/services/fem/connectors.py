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
                or spec.get('welds') or spec.get('adhesives')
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
    return W, sl, {'n_faces': int(full_all.sum()), 'n_partial': int((~full_all).sum()), 'max_gap_m': gap, 'full': full_all,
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
        # solid bolts: the mesh was cut at the pretension section (split_pretension); one shortening DOF each
        self.sections = list(getattr(mesh, 'pretension', None) or [])
        self.SDOF0 = self.N3 + REF_DOFS * len(self.refs)
        self.n = self.SDOF0 + len(self.sections)
        self.ONE = self.n
        self.rows: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        self.presc = {int(d): float(v) for d, v in zip(*node_presc)}
        self.info = {'ties': [], 'couplings': [], 'connectors': [], 'welds': [], 'dropped_by_bc': 0, 'duplicates': 0}
        self.ref_point = np.zeros((len(self.refs), 3))
        self.ref_kind = {}
        self.pivots: list = []
        self.labels, self.n_bodies = body_labels(mesh.elements, mesh.n_nodes)
        self._parent = list(range(self.n_bodies + len(self.refs) + 1))   # last = ground
        self.GROUND = len(self._parent) - 1
        self.cut_nodes = np.concatenate([np.concatenate([s['minus'], s['plus']]) for s in self.sections]) \
            if self.sections else np.zeros(0, np.int64)
        self._pretension()                            # before the ties: the section rows win on the cut nodes

        for i, t in enumerate(spec.get('ties') or []):
            self._tie(t, i)
        for c in couplings:
            self._coupling(c)
        self._welds(spec.get('welds') or [])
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
        Kc = Kc + self._adhesives(spec.get('adhesives') or [])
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
        if self.n_bodies < 2:
            raise ConnectorError(f'La malla tiene un solo cuerpo; no hay nada que {what}.')
        return touching_pairs(self.mesh, self.labels, self.n_bodies, tol, getattr(self, 'cut_nodes', None))

    def _auto_tie(self, t: dict, label: str):
        tol = float(t['tolerance']) if t.get('tolerance') else AUTO_TIE_TOL * median_edge(
            self.mesh.nodes, tb.boundary_faces(self.mesh.elements))
        try:
            pairs = self.touching_pairs(tol)
        except ConnectorError:
            raise ConnectorError(f'«{label}»: la malla tiene un solo cuerpo; no hay nada que unir.')
        if not pairs:
            raise ConnectorError(f'«{label}»: no se encontraron cuerpos en contacto (tolerancia {tol * 1e3:.3g} mm).')
        pairs = self.select_pairs(t, pairs, label, tol)
        for slave, master, st, mt in pairs:
            self.info['ties'].append(self._tie_faces(st, mt, tol, f'{label} ({slave + 1}↔{master + 1})',
                                                     (slave, master)))

    def body_of(self, faces, label: str = '') -> int:
        """Mesh body (connected component) holding the face set(s) ``faces``."""
        tris = _face_tris(self.mesh, faces)
        b = np.unique(self.labels[np.asarray(tris)[:, :3].ravel()])
        if len(b) != 1:
            raise ConnectorError(f'«{label}»: las caras {faces} pertenecen a {len(b)} cuerpos; usa una cara de cada '
                                 'cuerpo para identificar la pareja.')
        return int(b[0])

    def select_pairs(self, c: dict, pairs: list, label: str, tol: float) -> list:
        """``pairs`` of the spec entry [[faces of body a, faces of body b], …] (a face set name or a list) keep only
        those body pairs of the automatic search (UI review of the assembly contacts); absent → all."""
        if not c.get('pairs'):
            return pairs
        want = {frozenset((self.body_of(a, label), self.body_of(b, label))) for a, b in c['pairs']}
        out = [p for p in pairs if frozenset(p[:2]) in want]
        found = {frozenset(p[:2]) for p in pairs}
        miss = [sorted(int(x) + 1 for x in w) for w in want if w not in found]
        if miss:
            raise ConnectorError(f'«{label}»: los cuerpos {", ".join("↔".join(map(str, m)) for m in miss)} no están '
                                 f'en contacto (distancia {tol * 1e3:.3g} mm).')
        return out

    # ── solid bolt pretension section ──
    def _pretension(self):
        """Cut k (split_pretension): u⁺ = u⁻ − s n for every duplicated node pair, s = the bolt shortening DOF
        (prescribed 0 → the bolt is continuous; the preload solve prescribes 1 → unit shortening)."""
        for k, sec in enumerate(self.sections):
            sd = self.SDOF0 + k
            sec['sdof'] = sd
            self.presc[sd] = 0.0
            n = np.asarray(sec['axis'], float)
            for jm, jp in zip(sec['minus'], sec['plus']):
                for c in range(3):
                    self._add(3 * int(jp) + c, [3 * int(jm) + c, sd], [1.0, -n[c]])
            for b in np.unique(self.labels[sec['plus']]):
                self._join(int(b), int(self.labels[sec['minus'][0]]))

    # ── spot / seam welds: dual-mortar tie of the nugget / the seam strip ──
    def _welds(self, welds: list):
        for p in weld_patches(self.mesh, welds):
            rec = self._tie_faces(p['st'], p['mt'], p['tol'], p['name'])
            rec.update(p['meta'])
            if p['meta']['kind'] == 'spot' and not 0.25 <= rec['patch_area_m2'] / rec['nugget_area_m2'] <= 4:
                d, nug = rec['diameter_m'], rec['nugget_area_m2']
                rec['warning'] = (f'la pepita (Ø {d * 1e3:.3g} mm) une {rec["patch_area_m2"] * 1e6:.3g} mm² '
                                  f'de cara en vez de {nug * 1e6:.3g} mm²: ajusta la malla a la pepita')
            self.info['welds'].append(rec)

    # ── adhesive layer: normal / tangential stiffness per area between two faces ──
    def _adhesives(self, ads: list) -> sp.csr_matrix:
        """Energy ½ Σ_k a_k jₖᵀ C_k jₖ, jump jₖ = u_k − (W u)_k at the slave nodes (W = the tie's dual-mortar
        projection: exact for linear fields on non-matching meshes), C = kn n nᵀ + kt (I − n nᵀ), kn = E/t,
        kt = G/t. Tractions are reported per slave node (positive normal stress = the layer is pulled apart)."""
        n = self.n
        self.adh = []
        K = sp.csr_matrix((n, n))
        for lay in adhesive_layers(self.mesh, ads, n):
            K = K + (lay['B'].T @ lay['Cb'] @ lay['B']).tocsr()
            for ba in np.unique(self.labels[lay['nodes']]):
                self._join(int(ba), int(self.labels[np.asarray(lay['mt'])[0, 0]]))
            self.adh.append(lay)
        return K

    # ── couplings ──
    def _coupling(self, c: dict):
        mesh = self.mesh
        ref = c.get('ref') or c.get('label')
        r = self.refs[ref]
        kind = c.get('kind', 'distributing')
        if kind not in ('rigid', 'distributing'):
            raise ConnectorError(f'Acoplamiento «{c.get("label") or ref}»: tipo «{kind}» (rigid | distributing).')
        tris = coupling_faces(mesh, c)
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
        n_solid = 0
        for i, c in enumerate(conns):
            label = c.get('label') or f'conector {i + 1}'
            kind = c.get('kind')
            if kind == 'solid_bolt':                  # meshed bolt: the section was cut by split_pretension
                if n_solid >= len(self.sections):
                    raise ConnectorError(f'«{label}»: la malla no tiene la sección de pretensado del tornillo.')
                sec = self.sections[n_solid]
                n_solid += 1
                rec = {'label': label, 'kind': 'solid_bolt', 'section': sec, 'sdof': sec['sdof'],
                       'axis': list(sec['axis']), 'area_m2': sec['area_m2'], 'diameter_m': sec['diameter_m'],
                       'k_ref': float(material.get('E') or material.get('E1') or 2e11) * sec['area_m2']
                       / max(sec['length_m'], 1e-12), 'dofs': np.zeros(0, np.int64), 'K': np.zeros((0, 0))}
                P = float(c.get('preload') or 0)
                if P:
                    rec['preload_N'] = P
                    preload.append(len(self.info['connectors']))
                self.info['connectors'].append(rec)
                continue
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
                raise ConnectorError(f'«{label}»: tipo de unión «{kind}» desconocido (spring | bolt | solid_bolt | mass).')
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
        for j in self.preload:                       # unit shortening of bolt j
            c = self.info['connectors'][j]
            if c['kind'] == 'solid_bolt':            # prescribed s = 1 on the section DOF
                self.rhs.append(-(self.T.T @ (self.K_ext @ self._gcol(c['sdof']))))
            else:                                    # beam: ±EA/L along its axis
                self.rhs.append(self.T.T @ self._unit_force(c))

    def _gcol(self, d: int) -> np.ndarray:
        """Displacements produced by a unit value of the prescribed primary DOF ``d`` (the column of S)."""
        return np.asarray(self.S[:self.n, d].todense()).ravel()

    def _unit_force(self, c: dict) -> np.ndarray:
        f = np.zeros(self.n)
        if c['kind'] == 'bolt':
            e = np.asarray(c['axis']) * c['EA_L']
            f[c['dofs'][:3]] += e
            f[c['dofs'][6:9]] -= e
        return f

    def _bolt_force(self, ci: dict, U: np.ndarray, Rp: np.ndarray, own: bool) -> float:
        """Axial force of bolt ``ci`` in the state U (Rp = Sᵀ(K U − f)); ``own``: U is ci's own unit shortening."""
        if ci['kind'] == 'solid_bolt':                # generalized reaction of the section DOF = the tension
            return float(Rp[ci['sdof']])
        return ci['EA_L'] * (float(np.dot(U[ci['dofs'][6:9]] - U[ci['dofs'][:3]], ci['axis'])) + (1.0 if own else 0.0))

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
            U = [self.T @ q + (self._gcol(c['sdof']) if c['kind'] == 'solid_bolt' else 0.0)
                 for q, c in zip(q_list[1:], bolts)]
            if self.locked is not None:              # length locked after the preload step
                delta = np.asarray(self.locked, float)
            else:
                Rps = [self.S[:self.n].T @ (self.K_ext @ Uj - self._unit_force(cj)) for Uj, cj in zip(U, bolts)]
                C = np.array([[self._bolt_force(c, Uj, Rpj, i == j) for j, (Uj, Rpj) in enumerate(zip(U, Rps))]
                              for i, c in enumerate(bolts)])
                # C_ii / (EA/L) = k_clamped / (k_bolt + k_clamped): ~0 when the bolt clamps nothing (the parts just
                # follow its shortening: no contact / tie between them) → the preload has no reaction
                frac = np.diag(C) / np.array([c['EA_L'] if c['kind'] == 'bolt' else c['k_ref'] for c in bolts])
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
        for c in bolts:
            F += self._unit_force(c) * c['shortening_m']
        R = self.K_ext @ u - F                        # residual: zero at free DOFs, reactions where constrained
        self.u_ext, self.R = u, R
        Rp = self.S[:self.n].T @ R                    # constraint forces carried to the primary DOFs
        out = self._report(u, R, Rp)
        return u[:self.N3], out

    def _report(self, u, R, Rp) -> dict:
        N3 = self.N3
        node_fixed = self.fixed[self.fixed < N3]
        ref_fixed = self.fixed[(self.fixed >= N3) & (self.fixed < self.SDOF0)]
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
            rec = {k: v for k, v in c.items() if k not in ('dofs', 'K', 'local', 'T', 'section')}
            if c['kind'] == 'mass':
                conns.append(rec)
                continue
            if c['kind'] == 'solid_bolt':
                conns.append(self._solid_report(rec, c, R, Rp))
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
        welds = [self._weld_report(w, R) for w in self.info['welds']]
        adhesives = [self._adhesive_report(a, u) for a in self.adh]
        applied = [float(self.F_ext[:N3][c::3].sum() + sum(self.F_ext[N3 + 6 * r + c] for r in range(len(self.refs))))
                   for c in range(3)]
        # size of the load path for the equilibrium check (a pure remote moment applies no net force)
        lc = float(np.linalg.norm(np.ptp(self.mesh.nodes, axis=0))) or 1.0
        Fr = self.F_ext[N3:self.SDOF0].reshape(-1, 6) if self.refs else np.zeros((0, 6))
        scale = max([max(float(np.abs(self.F_ext[:N3][c::3]).sum()) for c in range(3)),
                     float(np.abs(Fr[:, :3]).sum()), float(np.abs(Fr[:, 3:]).sum()) / lc,
                     0.5 * max(float(np.abs(Rp[node_fixed[node_fixed % 3 == c]]).sum()) for c in range(3))]
                    + [abs(k.get('axial_force_N', 0.0)) + k.get('shear_force_N', 0.0)
                       + float(np.abs(k.get('force_N', [0.0])).max()) for k in conns]
                    + [float(np.linalg.norm(k['force_N'])) for k in welds + adhesives])
        return {'reaction_N': reaction.tolist(), 'applied_N': applied, 'scale_N': scale,
                'fields': self._joint_fields(),
                'connections': {'ties': ties, 'couplings': cpl, 'connectors': conns, 'welds': welds,
                                'adhesives': adhesives,
                                'ref_loads': self.ref_load_info, 'n_bodies': int(self.n_bodies),
                                'n_constraints': int(self.dep.sum()), 'n_reduced_dofs': int(len(self.free)),
                                'dropped_by_bc': self.info['dropped_by_bc'],
                                'duplicates': self.info['duplicates']}}

    def _weld_report(self, w: dict, R: np.ndarray) -> dict:
        """Force the weld transmits to side A (+ normal = A pulled away from B), shear; seam: line load profile."""
        sn = w['slave_nodes']
        Rn = R[(3 * sn[:, None] + np.arange(3))]               # (k, 3) constraint force on each slave node
        F = Rn.sum(0)
        n = np.asarray(w['normal'])
        fn = float(F @ n)
        rec = {k: v for k, v in w.items() if k != 'slave_nodes'} | {
            'force_N': F.tolist(), 'normal_force_N': fn, 'shear_force_N': float(np.linalg.norm(F - fn * n))}
        if w['kind'] == 'spot':
            rec['shear_stress_Pa'] = rec['shear_force_N'] / w['nugget_area_m2']
            rec['normal_stress_Pa'] = fn / w['nugget_area_m2']
        else:
            pts = np.asarray(w['points_m'])
            _, sarc = _polyline_distance(self.mesh.nodes[sn], pts)
            L = w['length_m']
            nb = int(min(20, max(1, len(sn) // 4)))
            edges = np.linspace(0, L, nb + 1)
            b = np.clip(np.searchsorted(edges, sarc, side='right') - 1, 0, nb - 1)
            Fb = np.zeros((nb, 3))
            np.add.at(Fb, b, Rn)
            q = np.linalg.norm(Fb, axis=1) / (L / nb)
            rec.update(line_load_N_m=float(np.linalg.norm(F)) / L, max_line_load_N_m=float(q.max()),
                       profile=[[float(0.5 * (edges[i] + edges[i + 1])), float(q[i])] for i in range(nb)])
        return rec

    def _adhesive_report(self, a: dict, u: np.ndarray) -> dict:
        j = (a['B'] @ u).reshape(-1, 3)                          # jump u_A - W u_B at the slave nodes
        t = -np.einsum('kij,kj->ki', a['C'], j)                  # traction on A [Pa]
        n = a['n']
        sn = np.einsum('ki,ki->k', t, n)                         # + = the layer is pulled apart
        tau = np.linalg.norm(t - sn[:, None] * n, axis=1)
        F = -(a['Cb'] @ j.ravel()).reshape(-1, 3).sum(0)          # consistent nodal forces on A
        nm = _unit((a['w'][:, None] * n).sum(0))
        a['sn'], a['tau'] = sn, tau
        fnorm = float(F @ nm)
        return {'label': a['label'], 'area_m2': float(a['w'].sum()), 'thickness_m': a['thickness_m'], 'E': a['E'],
                'kn_Pa_m': a['kn'], 'kt_Pa_m': a['kt'], 'n_nodes': int(len(a['nodes'])), 'n_faces': a['n_faces'],
                'n_faces_outside': a['n_faces_outside'], 'max_gap_m': a['max_gap_m'], 'force_N': F.tolist(),
                'normal_force_N': fnorm, 'shear_force_N': float(np.linalg.norm(F - fnorm * nm)),
                'max_normal_stress_Pa': float(sn.max()), 'min_normal_stress_Pa': float(sn.min()),
                'max_shear_stress_Pa': float(tau.max()),
                'mean_shear_stress_Pa': float((a['w'] * tau).sum() / a['w'].sum())}

    def _solid_report(self, rec: dict, c: dict, R: np.ndarray, Rp: np.ndarray) -> dict:
        """Section forces of a meshed bolt from the constraint forces on the + side of the cut."""
        sec = c['section']
        n = np.asarray(sec['axis'])
        Rn = R[(3 * sec['plus'][:, None] + np.arange(3))]
        X = self.mesh.nodes[sec['plus']]
        F = Rn.sum(0)
        T = float(Rp[c['sdof']])
        M = np.cross(X - np.asarray(sec['point']), Rn).sum(0)
        mb = float(np.linalg.norm(M - (M @ n) * n))
        d = sec['diameter_m']
        rec.update(axial_force_N=T, shear_force_N=float(np.linalg.norm(F - (F @ n) * n)), torque_Nm=float(M @ n),
                   bending_moment_Nm=mb, axial_stress_Pa=T / sec['area_m2'],
                   max_stress_Pa=abs(T) / sec['area_m2'] + mb / (np.pi * d ** 3 / 32),
                   point_m=list(sec['point']), length_m=sec['length_m'], n_section_nodes=int(len(sec['plus'])))
        return rec

    def _joint_fields(self) -> dict:
        """Nodal adhesive stresses [MPa] (extra result fields) when the study has an adhesive layer."""
        if not self.adh:
            return {}
        sn, tau = np.zeros(self.mesh.n_nodes), np.zeros(self.mesh.n_nodes)
        for a in self.adh:
            sn[a['nodes']] = a['sn'] / 1e6
            tau[a['nodes']] = a['tau'] / 1e6
        return {'adh_sn': sn, 'adh_tau': tau}


def weld_patches(mesh: FEMMesh, welds: list) -> list[dict]:
    """Spot / seam welds → the tie patches the kernel builds: [{name, st (A triangles of the nugget / strip), mt (B),
    tol, meta (report keys)}] — one per spot point (shared by the kernel and the deck export)."""
    out = []
    for i, w in enumerate(welds or []):
        kind = w.get('kind', 'spot')
        label = w.get('label') or f'soldadura {i + 1}'
        if kind not in ('spot', 'seam'):
            raise ConnectorError(f'«{label}»: tipo de soldadura «{kind}» (spot | seam).')
        if not w.get('a') or not w.get('b'):
            raise ConnectorError(f'«{label}»: la soldadura necesita las caras de las dos piezas (A y B).')
        A, B = _face_tris(mesh, w['a']), _face_tris(mesh, w['b'])
        tol = float(w['tolerance']) if w.get('tolerance') else TIE_TOL * median_edge(mesh.nodes, B)
        Xc = mesh.nodes[A[:, :3]]
        cen = Xc.mean(1)
        nrm = np.cross(Xc[:, 1] - Xc[:, 0], Xc[:, 2] - Xc[:, 0]) * \
            tb.outward_sign(mesh.nodes, mesh.elements, A)[:, None]
        area = 0.5 * np.linalg.norm(nrm, axis=1)
        pts = np.asarray(w.get('points') or [], float).reshape(-1, 3)
        if kind == 'spot':
            d = float(w.get('diameter') or 0)
            if d <= 0 or not len(pts):
                raise ConnectorError(f'«{label}»: el punto de soldadura necesita su posición y el diámetro de '
                                     'la pepita > 0.')
            tri, r, s, _ = project(mesh.nodes, A, pts)
            for k, p in enumerate(pts):
                t = int(tri[k])
                foot = (1 - r[k] - s[k]) * Xc[t, 0] + r[k] * Xc[t, 1] + s[k] * Xc[t, 2]
                if np.linalg.norm(foot - p) > d / 2 + tol:
                    raise ConnectorError(f'«{label}»: el punto {k + 1} ({", ".join(f"{v * 1e3:.4g}" for v in p)} '
                                         f'mm) está a {np.linalg.norm(foot - p) * 1e3:.3g} mm de las caras de A.')
                sel = np.linalg.norm(cen - foot, axis=1) <= d / 2
                sel[t] = True
                out.append({'name': f'{label} #{k + 1}' if len(pts) > 1 else label, 'st': A[sel], 'mt': B, 'tol': tol,
                            'meta': dict(kind='spot', group=label, point_m=foot.tolist(), diameter_m=d,
                                         nugget_area_m2=np.pi * d ** 2 / 4, patch_area_m2=float(area[sel].sum()),
                                         normal=_unit(nrm[sel].sum(0)).tolist())})
        else:
            wd = float(w.get('width') or 0)
            if wd <= 0 or len(pts) < 2:
                raise ConnectorError(f'«{label}»: el cordón necesita al menos dos puntos de su recorrido y un '
                                     'ancho > 0.')
            dist, _ = _polyline_distance(cen, pts)
            sel = dist <= wd / 2
            if not sel.any():
                raise ConnectorError(f'«{label}»: ninguna cara de A está a menos de {wd / 2 * 1e3:.3g} mm del '
                                     'recorrido del cordón.')
            L = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
            out.append({'name': label, 'st': A[sel], 'mt': B, 'tol': tol,
                        'meta': dict(kind='seam', group=label, points_m=pts.tolist(), width_m=wd, length_m=L,
                                     seam_area_m2=L * wd, patch_area_m2=float(area[sel].sum()),
                                     normal=_unit(nrm[sel].sum(0)).tolist())})
    return out


def adhesive_layers(mesh: FEMMesh, ads: list, n_cols: int | None = None) -> list[dict]:
    """Adhesive layers → per layer the kernel's operator: energy ½ Σ_k a_k jₖᵀ C_k jₖ, jump jₖ = u_k − (W u)_k at the
    slave nodes (W = the tie's dual-mortar projection), C = kn n nᵀ + kt (I − n nᵀ); ``B`` (3m × n_cols, default
    3N) maps u to the jumps, ``Cb`` = consistent surface mass ⊗ C̄ → stiffness Bᵀ Cb B (kernel and deck export)."""
    out = []
    n = 3 * mesh.n_nodes if n_cols is None else n_cols
    for i, a in enumerate(ads or []):
        label = a.get('label') or f'adhesivo {i + 1}'
        if not a.get('a') or not a.get('b'):
            raise ConnectorError(f'«{label}»: el adhesivo necesita las caras de las dos piezas (A y B).')
        t = float(a.get('thickness') or 0)
        E = float(a.get('E') or 0)
        nu = float(a.get('nu') if a.get('nu') is not None else 0.35)
        kn = float(a.get('kn') or (E / t if t > 0 else 0))
        kt = float(a.get('kt') or (E / (2 * (1 + nu)) / t if t > 0 else 0))
        if kn <= 0 or kt <= 0:
            raise ConnectorError(f'«{label}»: el adhesivo necesita espesor > 0 y módulo E > 0 (o rigideces kn, '
                                 'kt > 0).')
        A, B = _face_tris(mesh, a['a']), _face_tris(mesh, a['b'])
        tol = float(a['tolerance']) if a.get('tolerance') else max(1.5 * t, TIE_TOL * median_edge(mesh.nodes, B))
        W, _, inf = mortar_operator(mesh.nodes, A, B, tol)
        if W is None:
            raise ConnectorError(f'«{label}»: ninguna cara de A está a menos de {tol * 1e3:.3g} mm de las caras '
                                 'de B; revisa la selección o el espesor.')
        used = A[inf['full']]
        nodes, w = face_weights(mesh.nodes, used)
        Xc = mesh.nodes[used[:, :3]]
        fn = np.cross(Xc[:, 1] - Xc[:, 0], Xc[:, 2] - Xc[:, 0]) * \
            tb.outward_sign(mesh.nodes, mesh.elements, used)[:, None]
        acc = np.zeros((mesh.n_nodes, 3))
        for k in range(used.shape[1]):
            np.add.at(acc, used[:, k], fn)
        nv = acc[nodes] / np.linalg.norm(acc[nodes], axis=1, keepdims=True)
        m = len(nodes)
        Wc = W[nodes].tocoo()
        rows = [3 * np.arange(m) + c for c in range(3)] + [3 * Wc.row + c for c in range(3)]
        cols = [3 * nodes + c for c in range(3)] + [3 * Wc.col + c for c in range(3)]
        vals = [np.ones(m)] * 3 + [-Wc.data] * 3
        Bm = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(3 * m, n))
        nn = nv[:, :, None] * nv[:, None, :]
        Cl = kn * nn + kt * (np.eye(3) - nn)                      # (m, 3, 3) per unit area
        # consistent surface mass ∫N_k N_l dA ⊗ C̄_kl (lumped areas are not the consistent load of a uniform
        # traction on T6: +0.3 % on a butt joint and a non-uniform layer stress)
        from app.design.services.fem.thermal import convection_batch
        Me, _ = convection_batch(mesh.nodes, used, 1.0)
        loc = np.searchsorted(nodes, used)                         # (f, n) positions in `nodes`
        ka = np.repeat(loc, used.shape[1], axis=1).ravel()
        kb = np.tile(loc, (1, used.shape[1])).ravel()
        blk = Me.reshape(-1)[:, None, None] * 0.5 * (Cl[ka] + Cl[kb])          # (f·n·n, 3, 3)
        ii = (3 * ka[:, None, None] + np.arange(3)[None, :, None]) + 0 * np.arange(3)[None, None, :]
        jj = (3 * kb[:, None, None] + np.arange(3)[None, None, :]) + 0 * np.arange(3)[None, :, None]
        Cb = sp.csr_matrix((blk.ravel(), (ii.ravel(), jj.ravel())), shape=(3 * m, 3 * m))
        out.append({'label': label, 'B': Bm, 'n': nv, 'w': w, 'C': Cl, 'Cb': Cb, 'kn': kn, 'kt': kt, 'nodes': nodes,
                    'thickness_m': t, 'E': E, 'nu': nu, 'n_faces': inf['n_faces'],
                    'n_faces_outside': inf['n_partial'], 'max_gap_m': inf['max_gap_m'],
                    'st': used, 'mt': B, 'tol': tol})
    return out


def coupling_faces(mesh: FEMMesh, c: dict) -> np.ndarray:
    """Triangles of a coupling: its face set, limited to the washer / head radius around the point when given."""
    ref = c.get('ref') or c.get('label')
    tris = _face_tris(mesh, c['face_set'])
    if c.get('radius'):                       # washer / head: only the faces within the radius of the point
        if c.get('point') is None:
            raise ConnectorError(f'Acoplamiento «{c.get("label") or ref}»: el radio de arandela necesita el '
                                 'punto de referencia.')
        dc = np.linalg.norm(mesh.nodes[np.asarray(tris)[:, :3]] - np.asarray(c['point'], float), axis=2)
        sel = dc.max(1) <= float(c['radius'])
        if not sel.any():
            sel = dc.min(1) <= float(c['radius'])
        if not sel.any():
            raise ConnectorError(f'Acoplamiento «{c.get("label") or ref}»: ninguna cara está a menos de '
                                 f'{float(c["radius"]) * 1e3:.3g} mm del punto.')
        tris = np.asarray(tris)[sel]
    return tris


def touching_pairs(mesh: FEMMesh, labels: np.ndarray, n_bodies: int, tol: float, exclude_nodes=None) -> list:
    """Pairs of mesh bodies whose boundaries are within ``tol``: [(slave, master, slave tris, master tris)] (the
    slave is the side with more contact nodes). Faces with every corner in ``exclude_nodes`` are ignored (the two
    faces of a pretension cut)."""
    bf = tb.boundary_faces(mesh.elements)
    if exclude_nodes is not None and len(exclude_nodes):
        bf = bf[~np.isin(bf[:, :3], exclude_nodes).all(1)]
    fb = labels[bf[:, 0]]
    near: dict = {}
    for b in range(n_bodies):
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
        na, nb_ = len(near.get((a, b), ())), len(near.get((b, a), ()))
        slave, master = (a, b) if na > nb_ or (na == nb_ and a > b) else (b, a)
        sf = bf[fb == slave]
        st = sf[np.isin(sf[:, :3], near[(slave, master)]).all(1)]
        if len(st):
            out.append((slave, master, st, bf[fb == master]))
    return out


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    nv = float(np.linalg.norm(v))
    return v / nv if nv > 0 else v


def _polyline_distance(P: np.ndarray, pts: np.ndarray) -> tuple:
    """(distance of every point P to the polyline pts, arc length of its closest point)."""
    best, arc = np.full(len(P), np.inf), np.zeros(len(P))
    s0 = 0.0
    for a, b in zip(pts[:-1], pts[1:]):
        e = b - a
        L = float(np.linalg.norm(e))
        t = np.clip((P - a) @ e / max(L * L, 1e-300), 0, 1)
        d = np.linalg.norm(P - a - t[:, None] * e, axis=1)
        better = d < best
        best[better], arc[better] = d[better], s0 + t[better] * L
        s0 += L
    return best, arc


def bolt_axis(mesh: FEMMesh, faces) -> dict:
    """Axis of a cylindrical face set (bolt shank): direction = least-squares null direction of the face normals,
    centre = circle fit in the normal plane, extent along the axis."""
    tris = np.asarray(_face_tris(mesh, faces))
    X = mesh.nodes[tris[:, :3]]
    nr = np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0])
    a = np.linalg.norm(nr, axis=1)
    M = np.einsum('k,ki,kj->ij', 1.0 / np.maximum(a, 1e-300), nr, nr)
    ev, V = np.linalg.eigh(M)
    if ev[0] > 0.05 * ev[1]:
        raise ConnectorError(f'Las caras {faces} del vástago no son cilíndricas (no definen un eje).')
    ax = V[:, 0]
    ax = ax * (1 if ax[np.argmax(np.abs(ax))] > 0 else -1)
    P = mesh.nodes[np.unique(tris)]
    e1 = _unit(np.cross(ax, np.eye(3)[np.argmin(np.abs(ax))]))
    e2 = np.cross(ax, e1)
    x, y = P @ e1, P @ e2
    sol = np.linalg.lstsq(np.c_[2 * x, 2 * y, np.ones(len(x))], x * x + y * y, rcond=None)[0]
    r = float(np.sqrt(max(sol[2] + sol[0] ** 2 + sol[1] ** 2, 0)))
    t = P @ ax
    c0 = sol[0] * e1 + sol[1] * e2
    return {'axis': ax, 'origin': c0, 't_min': float(t.min()), 't_max': float(t.max()), 'radius': r,
            'nodes': np.unique(tris)}


def split_pretension(mesh: FEMMesh, conns: list) -> FEMMesh:
    """Cut every meshed bolt (connector ``solid_bolt``) at its pretension section: the elements of the bolt body on
    the + side of the plane (point, axis) get copies of the nodes they share with the - side. The cut follows element
    faces (a jagged surface through the shank, as Abaqus' element-based pretension surface). -> new mesh with
    ``pretension`` [{label, minus, plus, axis, point, area_m2, diameter_m, length_m}]; face sets of + side boundary
    faces are renumbered, other node sets keep the - nodes."""
    bolts = [c for c in conns or [] if c.get('kind') == 'solid_bolt']
    if not bolts:
        return mesh
    labels, _ = body_labels(mesh.elements, mesh.n_nodes)
    nodes, els = mesh.nodes.copy(), mesh.elements.copy()
    fs = {k: np.asarray(v).copy() for k, v in mesh.face_sets.items()}
    local = tb.TET_FACES_T4 if els.shape[1] == 4 else tb.TET_FACES_T10
    secs = []
    for c in bolts:
        label = c.get('label') or 'tornillo'
        if c.get('shank'):
            g = bolt_axis(mesh, c['shank'])
            ax = g['axis'] if c.get('axis') is None else _unit(c['axis'])
            body = np.unique(labels[g['nodes']])
            if len(body) != 1:
                raise ConnectorError(f'«{label}»: las caras del vástago pertenecen a varios cuerpos.')
            body = int(body[0])
            tm = 0.5 * (g['t_min'] + g['t_max'])
            if c.get('point') is not None:
                tm = float(np.asarray(c['point'], float) @ ax)
            point = g['origin'] - (g['origin'] @ ax) * ax + tm * ax
        else:
            if c.get('point') is None or c.get('axis') is None:
                raise ConnectorError(f'«{label}»: el tornillo sólido necesita la cara del vástago o el punto y el eje '
                                     'de la sección de pretensado.')
            ax, point = _unit(c['axis']), np.asarray(c['point'], float)
            body = int(labels[np.argmin(np.linalg.norm(mesh.nodes - point, axis=1))])
        in_body = labels[els[:, 0]] == body
        cen = nodes[els[:, :4]].mean(1)
        plus = in_body & ((cen - point) @ ax > 0)
        minus = in_body & ~plus
        if not plus.any() or not minus.any():
            raise ConnectorError(f'«{label}»: la sección de pretensado no corta el tornillo (punto fuera del cuerpo).')
        cut = np.intersect1d(np.unique(els[plus]), np.unique(els[minus]))
        # section faces (shared by a + and a - element) -> area normal to the axis
        fp = np.unique(np.sort(els[plus][:, local[:, :3]].reshape(-1, 3), axis=1), axis=0)
        fm = np.unique(np.sort(els[minus][:, local[:, :3]].reshape(-1, 3), axis=1), axis=0)
        u_, cnt = np.unique(np.vstack([fp, fm]), axis=0, return_counts=True)
        shared = u_[cnt == 2]
        Xs = nodes[shared]
        area = float(np.abs(np.cross(Xs[:, 1] - Xs[:, 0], Xs[:, 2] - Xs[:, 0]) @ ax).sum() / 2)
        new = np.arange(len(nodes), len(nodes) + len(cut))
        remap = np.full(len(nodes), -1, np.int64)
        remap[cut] = new
        nodes = np.vstack([nodes, nodes[cut]])
        e = els[plus]
        hit = remap[e] >= 0
        e[hit] = remap[e[hit]]
        els[plus] = e
        pkeys = {tuple(k) for k in fp.tolist()}           # boundary faces of + elements take the copies
        for k, tri in fs.items():
            if not len(tri):
                continue
            for i in np.flatnonzero(np.isin(tri[:, :3], cut).any(1)):
                if tuple(sorted(tri[i, :3].tolist())) in pkeys:
                    t = tri[i]
                    m = remap[t] >= 0
                    t[m] = remap[t[m]]
        L = float(np.ptp(mesh.nodes[labels[:mesh.n_nodes] == body] @ ax))
        secs.append({'label': label, 'minus': cut, 'plus': new, 'axis': [float(v) for v in ax],
                     'point': [float(v) for v in point], 'area_m2': area,
                     'diameter_m': float(np.sqrt(4 * area / np.pi)), 'length_m': L})
        labels = np.concatenate([labels, labels[cut]])
    ns = {k: v for k, v in mesh.node_sets.items() if k not in mesh.face_sets}
    out = FEMMesh(nodes, els, node_sets=ns, face_sets=fs, canonical=True)
    out.pretension = secs
    return out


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
