"""Shell–solid coupling (FASE 11.7): one linear static system with T4/T10 solids (3 DOF/node) and MITC3 shells
(6 DOF/node), DB-free.

**Interface** (automatic): the boundary segments of the shell (edges of one triangle only) and the solid boundary
nodes whose distance to that polyline is ≤ ½ t_local (1 + 2 %) — the band of the solid face the wall's edge abuts.
Each such solid node s is tied to its closest point on the closest segment (a, b) with weight ξ:
u_s = Σ_k w_k (u_k + θ_k × (x_s − p)), w = (1 − ξ, ξ), p = Σ w_k x_k — a rigid link to the linearly interpolated shell
edge (plane sections across the wall, as an RBE2 / Abaqus shell-to-solid coupling per node; linear along the edge so
that a uniformly stretched / bent edge drives the solid face exactly). The offset is measured from the edge point p:
a lever x_s − x_k along the edge put spurious drilling moments on the end nodes (patch test 3 % off). Supported solid nodes keep their support (the link
is dropped there).

**Elimination**: z = [u_solid (3 Ns), u_shell (6 Nsh)] = T q with the coupled solid DOFs eliminated; K_q = Tᵀ K T,
F_q = Tᵀ F; prescribed DOFs removed from q; direct sparse solve. Reactions K z − F.
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp

from app.design.services.fem import shell as sh


class CouplingError(ValueError):
    pass


def shell_boundary_segments(tris: np.ndarray) -> np.ndarray:
    E = np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    u, c = np.unique(E, axis=0, return_counts=True)
    return u[c == 1]


def find_interface(Xs, solid_bnd, Xsh, tris, t_node, rel=0.02):
    """→ (solid nodes, segment end nodes (k, 2), ξ (k,)) of the coupled solid boundary nodes."""
    from scipy.spatial import cKDTree
    seg = shell_boundary_segments(tris)
    if not len(seg):
        return np.zeros(0, np.int64), np.zeros((0, 2), np.int64), np.zeros(0)
    A, B = Xsh[seg[:, 0]], Xsh[seg[:, 1]]
    mid = 0.5 * (A + B)
    half = 0.5 * np.linalg.norm(B - A, axis=1)
    tmax = float(t_node.max())
    tree = cKDTree(mid)
    P = Xs[solid_bnd]
    cand = tree.query_ball_point(P, r=float(half.max()) + 0.6 * tmax)
    out_s, out_seg, out_xi = [], [], []
    for i, segs in enumerate(cand):
        if not segs:
            continue
        segs = np.asarray(segs)
        a, b = A[segs], B[segs]
        ab = b - a
        xi = np.clip(((P[i] - a) * ab).sum(1) / ((ab * ab).sum(1) + 1e-300), 0.0, 1.0)
        q = a + xi[:, None] * ab
        d = np.linalg.norm(P[i] - q, axis=1)
        tl = (1 - xi) * t_node[seg[segs, 0]] + xi * t_node[seg[segs, 1]]
        ok = d <= 0.5 * tl * (1 + rel) + 1e-12
        if not ok.any():
            continue
        j = int(np.argmin(np.where(ok, d, np.inf)))
        out_s.append(solid_bnd[i])
        out_seg.append(seg[segs[j]])
        out_xi.append(xi[j])
    if not out_s:
        return np.zeros(0, np.int64), np.zeros((0, 2), np.int64), np.zeros(0)
    return np.asarray(out_s, np.int64), np.asarray(out_seg, np.int64), np.asarray(out_xi, float)


def node_thickness(tris, t_el, n):
    t = np.zeros(n)
    w = np.zeros(n)
    for k in range(3):
        np.add.at(t, tris[:, k], t_el)
        np.add.at(w, tris[:, k], 1.0)
    return t / np.maximum(w, 1)


def coupling_matrix(Xs, Xsh, ns, nsh, s_nodes, seg, xi, skip_dofs=()):
    """T (3 Ns + 6 Nsh) × n_q and the kept-DOF index of q, with the coupled solid DOFs dependent."""
    nz = 3 * ns + 6 * nsh
    dep = np.zeros(nz, bool)
    skip = set(int(d) for d in skip_dofs)
    rows, cols, vals = [], [], []
    for s, (a, b), x in zip(s_nodes, seg, xi):
        r = Xs[s] - ((1 - x) * Xsh[a] + x * Xsh[b])       # offset from the point on the edge (no lever along it)
        for c in range(3):
            d = 3 * int(s) + c
            if d in skip:
                continue
            dep[d] = True
            for k, w in ((a, 1 - x), (b, x)):
                if w == 0:
                    continue
                base = 3 * ns + 6 * int(k)
                rows.append(d); cols.append(base + c); vals.append(w)
                # (θ × r)_c: c=0: θy rz − θz ry; c=1: θz rx − θx rz; c=2: θx ry − θy rx
                i1, i2 = (c + 1) % 3, (c + 2) % 3
                rows += [d, d]; cols += [base + 3 + i1, base + 3 + i2]; vals += [w * r[i2], -w * r[i1]]
    indep = np.flatnonzero(~dep)
    qi = np.full(nz, -1, np.int64)
    qi[indep] = np.arange(len(indep))
    Ti = sp.coo_matrix((np.ones(len(indep)), (indep, np.arange(len(indep)))), shape=(nz, len(indep)))
    if rows:
        Td = sp.coo_matrix((vals, (rows, qi[np.asarray(cols)])), shape=(nz, len(indep)))
        if (qi[np.asarray(cols)] < 0).any():
            raise CouplingError('Acoplamiento lámina–sólido: un nodo de lámina depende de otro acoplamiento.')
        T = (Ti + Td).tocsr()
    else:
        T = Ti.tocsr()
    return T, qi, int(dep.sum() // 3)


def solve(solid_mesh, D, solid_F, solid_presc, Xsh, tris, t_el, mat, shell_bcs, shell_loads, shell_sets):
    """``solid_presc`` = (dofs, values) in the solid's 3-DOF numbering (``assembler.dirichlet``)."""
    from scipy.sparse.linalg import spsolve
    from app.design.services.fem.assembler import assemble_K
    from app.design.services.fem import tet_batch as tb
    Xs = solid_mesh.nodes
    ns, nsh = len(Xs), len(Xsh)
    Ks = assemble_K(solid_mesh, D)
    Ksh, data = sh.assemble(Xsh, tris, t_el, float(mat['E']), float(mat['nu']))
    Fsh = sh.loads(Xsh, tris, data, t_el, float(mat.get('rho') or 0.0), shell_loads, shell_sets)
    bnd = np.unique(tb.boundary_faces(solid_mesh.elements))          # T10: mid nodes too
    tn = node_thickness(tris, t_el if np.ndim(t_el) else np.full(len(tris), float(t_el)), nsh)
    s_nodes, seg, xi = find_interface(Xs, bnd, Xsh, tris, tn)
    if not len(s_nodes):
        raise CouplingError('No hay interfaz lámina–sólido: ningún borde de la lámina toca una cara del sólido '
                            '(a menos de medio espesor).')
    sdofs, svals = solid_presc
    T, qi, n_coupled = coupling_matrix(Xs, Xsh, ns, nsh, s_nodes, seg, xi, skip_dofs=sdofs)
    K = sp.block_diag([Ks, Ksh], format='csr')
    F = np.concatenate([solid_F, Fsh])
    presc = {int(d): float(v) for d, v in zip(sdofs, svals)}
    for bc in shell_bcs:
        nodes = np.asarray(shell_sets[bc['node_set']], np.int64)
        for d, v in zip(bc['dofs'], bc.get('values') or [0.0] * len(bc['dofs'])):
            for n in nodes:
                presc[3 * ns + 6 * int(n) + int(d)] = float(v)
    Kq = (T.T @ K @ T).tocsr()
    Fq = T.T @ F
    nq = Kq.shape[0]
    fixed = np.zeros(nq, bool)
    val = np.zeros(nq)
    for d, v in presc.items():
        if qi[d] >= 0:
            fixed[qi[d]] = True
            val[qi[d]] = v
    used = np.zeros(nsh, bool)
    used[tris.ravel()] = True
    for n in np.flatnonzero(~used):
        fixed[qi[3 * ns + 6 * n: 3 * ns + 6 * n + 6]] = True
    free = ~fixed
    q = val.copy()
    q[free] = spsolve(Kq[free][:, free].tocsc(), Fq[free] - Kq[free][:, fixed] @ val[fixed])
    if not np.all(np.isfinite(q)):
        raise CouplingError('Sistema lámina–sólido singular: faltan apoyos (mecanismo).')
    z = T @ q
    R = K @ z - F
    us = z[:3 * ns].reshape(-1, 3)
    u6 = z[3 * ns:].reshape(-1, 6)
    el_sig, nod_sig = tb.nodal_stress(Xs, solid_mesh.elements, us.ravel(), D)
    vm_s = tb.von_mises_v(nod_sig)
    vm_el, Nm, Mm = sh.stresses(Xsh, tris, data, z[3 * ns:], t_el, float(mat['E']), float(mat['nu']))
    res = Kq[free][:, free] @ q[free] - (Fq[free] - Kq[free][:, fixed] @ val[fixed])
    return {'u_solid': us, 'u6': u6, 'vm_solid': vm_s, 'vm_solid_el': tb.von_mises_v(el_sig),
            'vm_shell_el': vm_el, 'vm_shell': sh.nodal_average(tris, data['A'], vm_el, nsh), 'N': Nm, 'M': Mm,
            'reactions_solid': R[:3 * ns].reshape(-1, 3), 'reactions_shell': R[3 * ns:].reshape(-1, 6),
            'F': F, 'area': data['A'], 'n_coupled': n_coupled,
            'residual': float(np.abs(res).max() / max(np.abs(Fq).max(), 1e-300))}
