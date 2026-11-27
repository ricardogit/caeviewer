"""Shell elements (FASE 11.7): flat MITC3 triangle, 6 DOF per node (u, v, w, θx, θy, θz), DB-free.

Each triangle works in its own flat frame (e1 along edge 1→2, e3 = the normal, e2 = e3 × e1):

- **membrane**: constant strain (CST) on (u', v');
- **bending**: Reissner–Mindlin, linear rotations β = (βx, βy) = (θy', −θx') (u = z βx, v = z βy), constant
  curvatures κ = (∂βx/∂x, ∂βy/∂y, ∂βx/∂y + ∂βy/∂x);
- **transverse shear, MITC3** (Lee & Bathe 2004): the covariant shear strains e_r = γ·x_r, e_s = γ·x_s of the
  displacement interpolation lock in thin shells; they are replaced by the assumed field ẽ_r = e_r^A + c·s,
  ẽ_s = e_s^B − c·r tied to the tangential shear at the three edge mid-points A (½, 0), B (0, ½), C (½, ½):
  c = (e_r^C − e_s^C) − e_r^A + e_s^B (the tangential strain along edge 2-3 is (e_s − e_r)/√2). γ = J⁻¹ [ẽ_r, ẽ_s],
  integrated with the 3-point rule (the field is linear);
- **drilling**: θz' has no physical stiffness; a small penalty `DRILL` · G t A on θz' − ω (ω = membrane rotation
  ½(∂v/∂x − ∂u/∂y)) at each node keeps flat assemblies regular and leaves rigid rotations free.

Stresses: N = D_m ε, M = D_b κ per element, σ_top/bottom = N/t ∓ 6M/t² (z = ±t/2, top = +e3) → von Mises at both
faces, max of the two; nodal values = area-weighted average. Loads: pressure (along the element normal, positive
along −n = pushes onto the side the normal points from, like the solid kernel's "positive into the body" when the
normal points out), gravity (ρ t A g / 3 per node), nodal forces / moments on node sets.
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp

DRILL = 1e-3            # drilling stiffness factor × G t A
KAPPA = 5.0 / 6.0
G3 = (np.array([[1 / 6, 1 / 6], [2 / 3, 1 / 6], [1 / 6, 2 / 3]]), np.full(3, 1 / 6))   # (r, s), weights (Σ = ½)


class ShellError(ValueError):
    pass


def frames(X: np.ndarray, tris: np.ndarray):
    """Per triangle: R (m, 3, 3) rows e1, e2, e3; local 2-D coords xy (m, 3, 2); area (m,)."""
    P = X[tris]
    e1 = P[:, 1] - P[:, 0]
    n = np.cross(e1, P[:, 2] - P[:, 0])
    A2 = np.linalg.norm(n, axis=1)
    if (A2 <= 1e-300).any():
        raise ShellError(f'{int((A2 <= 1e-300).sum())} triángulos de lámina degenerados (área nula).')
    e3 = n / A2[:, None]
    e1 = e1 / np.linalg.norm(e1, axis=1, keepdims=True)
    e2 = np.cross(e3, e1)
    R = np.stack([e1, e2, e3], axis=1)
    d = P - P[:, :1]
    xy = np.einsum('mij,mkj->mki', R[:, :2], d)
    return R, xy, 0.5 * A2


def _local_k(xy, A, t, E, nu):
    """Local 18×18 stiffness of each triangle (DOF order per node u v w θx θy θz)."""
    m = len(xy)
    x, y = xy[..., 0], xy[..., 1]
    # CST shape-function derivatives
    b = np.stack([y[:, 1] - y[:, 2], y[:, 2] - y[:, 0], y[:, 0] - y[:, 1]], 1) / (2 * A[:, None])
    c = np.stack([x[:, 2] - x[:, 1], x[:, 0] - x[:, 2], x[:, 1] - x[:, 0]], 1) / (2 * A[:, None])
    K = np.zeros((m, 18, 18))
    tt = t if np.ndim(t) else np.full(m, float(t))
    Dm0 = np.array([[1, nu, 0], [nu, 1, 0], [0, 0, (1 - nu) / 2]]) * E / (1 - nu ** 2)
    G = E / (2 * (1 + nu))
    # membrane
    Bm = np.zeros((m, 3, 18))
    for i in range(3):
        Bm[:, 0, 6 * i] = b[:, i]
        Bm[:, 1, 6 * i + 1] = c[:, i]
        Bm[:, 2, 6 * i] = c[:, i]
        Bm[:, 2, 6 * i + 1] = b[:, i]
    K += np.einsum('mai,ab,mbj->mij', Bm, Dm0, Bm) * (tt * A)[:, None, None]
    # bending: βx = θy (dof 4), βy = −θx (dof 3)
    Bb = np.zeros((m, 3, 18))
    for i in range(3):
        Bb[:, 0, 6 * i + 4] = b[:, i]
        Bb[:, 1, 6 * i + 3] = -c[:, i]
        Bb[:, 2, 6 * i + 4] = c[:, i]
        Bb[:, 2, 6 * i + 3] = -b[:, i]
    K += np.einsum('mai,ab,mbj->mij', Bb, Dm0, Bb) * (tt ** 3 / 12 * A)[:, None, None]
    # transverse shear (MITC3)
    xr = np.stack([x[:, 1] - x[:, 0], y[:, 1] - y[:, 0]], 1)        # ∂x/∂r
    xs = np.stack([x[:, 2] - x[:, 0], y[:, 2] - y[:, 0]], 1)        # ∂x/∂s

    def cov(r, s, which):
        """Row (m, 18) of the displacement-based covariant shear e_r (which 0) or e_s (1) at (r, s)."""
        N = (1 - r - s, r, s)
        row = np.zeros((m, 18))
        g = xr if which == 0 else xs
        j = 1 if which == 0 else 2
        row[:, 2] -= 1.0                                           # ∂w/∂r = w2 − w1, ∂w/∂s = w3 − w1
        row[:, 6 * j + 2] += 1.0
        for i in range(3):                                         # + β·x_r with β = (θy, −θx)
            row[:, 6 * i + 4] += N[i] * g[:, 0]
            row[:, 6 * i + 3] -= N[i] * g[:, 1]
        return row
    erA, esB = cov(0.5, 0.0, 0), cov(0.0, 0.5, 1)
    erC, esC = cov(0.5, 0.5, 0), cov(0.5, 0.5, 1)
    cc = (erC - esC) - erA + esB
    J = np.stack([xr, xs], axis=1)                                 # rows x_r, x_s → [e_r, e_s] = J γ
    Ji = np.linalg.inv(J)
    Ds = KAPPA * G * tt
    for (r, s), w in zip(*G3):
        Er = erA + cc * s
        Es = esB - cc * r
        Bs = np.einsum('mab,mbj->maj', Ji, np.stack([Er, Es], 1))   # γ = J⁻¹ e
        K += np.einsum('mai,maj->mij', Bs, Bs) * (Ds * 2 * A * w)[:, None, None]
    # drilling: penalty on θz' − ω at each node, ω = ½(∂v/∂x − ∂u/∂y) the (constant) membrane rotation → rigid
    # rotations about the normal cost nothing (a plain spring on θz' did not)
    om = np.zeros((m, 18))
    for i in range(3):
        om[:, 6 * i + 1] += 0.5 * b[:, i]
        om[:, 6 * i] -= 0.5 * c[:, i]
    kd = DRILL * G * tt * A / 3.0
    for i in range(3):
        Bd = -om.copy()
        Bd[:, 6 * i + 5] += 1.0
        K += np.einsum('mi,mj->mij', Bd, Bd) * kd[:, None, None]
    return K, Bm, Bb


def _T(R):
    """18×18 global → local transformation per triangle (blocks of R for translations and rotations)."""
    m = len(R)
    T = np.zeros((m, 18, 18))
    for k in range(6):
        T[:, 3 * k:3 * k + 3, 3 * k:3 * k + 3] = R
    return T


def assemble(X, tris, t, E, nu):
    """Global K (6N × 6N CSR) + the per-element data needed for stresses."""
    R, xy, A = frames(X, tris)
    Kl, Bm, Bb = _local_k(xy, A, t, E, nu)
    T = _T(R)
    Kg = np.einsum('mai,mab,mbj->mij', T, Kl, T)
    dofs = (6 * tris[:, :, None] + np.arange(6)).reshape(len(tris), 18)
    rows = np.repeat(dofs, 18, axis=1).ravel()
    cols = np.tile(dofs, (1, 18)).ravel()
    n = 6 * len(X)
    K = sp.coo_matrix((Kg.ravel(), (rows, cols)), shape=(n, n)).tocsr()
    return K, {'R': R, 'A': A, 'T': T, 'Bm': Bm, 'Bb': Bb, 'dofs': dofs}


def loads(X, tris, data, t, rho, spec_loads, node_sets) -> np.ndarray:
    F = np.zeros(6 * len(X))
    R, A = data['R'], data['A']
    tt = t if np.ndim(t) else np.full(len(tris), float(t))
    for ld in spec_loads or []:
        sel = _element_mask(ld, tris, node_sets)
        if 'pressure' in ld:                                       # along −e3 (pushes against the normal)
            f = -float(ld['pressure']) * A[sel, None] * R[sel, 2] / 3.0
            for i in range(3):
                np.add.at(F, (6 * tris[sel, i][:, None] + np.arange(3)).ravel(), f.ravel())
        elif 'gravity' in ld or 'body_force' in ld:
            g = np.asarray(ld.get('gravity') or ld.get('body_force'), float)
            dens = rho if 'gravity' in ld else 1.0
            f = (dens * tt[sel] * A[sel])[:, None] * g[None] / 3.0
            for i in range(3):
                np.add.at(F, (6 * tris[sel, i][:, None] + np.arange(3)).ravel(), f.ravel())
        elif 'force' in ld or 'moment' in ld:
            nodes = _nodes(ld, node_sets)
            w = edge_weights(X, tris, nodes) if ld.get('total', True) else np.ones(len(nodes))
            for key, off in (('force', 0), ('moment', 3)):
                if key in ld:
                    F[(6 * nodes[:, None] + off + np.arange(3)).ravel()] += (w[:, None] * np.asarray(ld[key], float)).ravel()
        else:
            raise ShellError(f'Carga de lámina no soportada: {sorted(ld)}')
    return F


def edge_weights(X, tris, nodes) -> np.ndarray:
    """Share of a total edge load per node of a set: half of each triangle edge with both ends in the set
    (consistent for a uniform line load); equal shares when the set has no such edge (points)."""
    nodes = np.asarray(nodes, np.int64)
    if len(nodes) == 1:
        return np.ones(1)
    on = np.zeros(len(X), bool)
    on[nodes] = True
    E = np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    E = np.unique(E[on[E].all(1)], axis=0)
    if not len(E):
        return np.full(len(nodes), 1.0 / len(nodes))
    L = np.linalg.norm(X[E[:, 1]] - X[E[:, 0]], axis=1)
    acc = np.zeros(len(X))
    np.add.at(acc, E[:, 0], L / 2)
    np.add.at(acc, E[:, 1], L / 2)
    w = acc[nodes]
    return w / w.sum() if w.sum() > 0 else np.full(len(nodes), 1.0 / len(nodes))


def _nodes(entry, node_sets):
    name = entry.get('node_set')
    if name is None:
        raise ShellError('Las fuerzas y momentos en láminas se aplican a un conjunto de nodos (node_set).')
    if name not in node_sets:
        raise ShellError(f'Conjunto de nodos «{name}» no existe en la malla de lámina.')
    return np.asarray(node_sets[name], np.int64)


def _element_mask(entry, tris, node_sets):
    name = entry.get('element_set') or entry.get('node_set')
    if not name:
        return np.ones(len(tris), bool)
    if name not in node_sets:
        raise ShellError(f'Conjunto «{name}» no existe en la malla de lámina.')
    on = np.zeros(int(tris.max()) + 1, bool)
    on[node_sets[name]] = True
    return on[tris].all(1)


def stresses(X, tris, data, u6, t, E, nu):
    """→ (σvM per element max of top / bottom [Pa], membrane N (m, 3), moments M (m, 3))."""
    ul = np.einsum('mij,mj->mi', data['T'], u6[data['dofs']])
    Dm0 = np.array([[1, nu, 0], [nu, 1, 0], [0, 0, (1 - nu) / 2]]) * E / (1 - nu ** 2)
    tt = t if np.ndim(t) else np.full(len(tris), float(t))
    N = np.einsum('ab,mbj,mj->ma', Dm0, data['Bm'], ul) * tt[:, None]
    M = np.einsum('ab,mbj,mj->ma', Dm0, data['Bb'], ul) * (tt ** 3 / 12)[:, None]
    vm = np.zeros(len(tris))
    for sg in (1.0, -1.0):
        s = N / tt[:, None] - sg * 6 * M / tt[:, None] ** 2
        vm = np.maximum(vm, np.sqrt(s[:, 0] ** 2 - s[:, 0] * s[:, 1] + s[:, 1] ** 2 + 3 * s[:, 2] ** 2))
    return vm, N, M


def nodal_average(tris, A, values, n_nodes):
    w = np.zeros(n_nodes)
    acc = np.zeros(n_nodes)
    for i in range(3):
        np.add.at(w, tris[:, i], A)
        np.add.at(acc, tris[:, i], A * values)
    return acc / np.maximum(w, 1e-300)


def solve(X, tris, t, mat, bcs, spec_loads, node_sets):
    """Linear static shell solve → dict(u6 (N, 6), vm_el, vm_nodal, N, M, reactions)."""
    E, nu, rho = float(mat['E']), float(mat['nu']), float(mat.get('rho') or 0.0)
    X = np.asarray(X, float)
    tris = np.asarray(tris, np.int64)
    K, data = assemble(X, tris, t, E, nu)
    F = loads(X, tris, data, t, rho, spec_loads, node_sets)
    n = 6 * len(X)
    fixed = np.zeros(n, bool)
    val = np.zeros(n)
    for bc in bcs or []:
        nodes = _nodes(bc, node_sets)
        vals = bc.get('values') or [0.0] * len(bc['dofs'])
        for d, v in zip(bc['dofs'], vals):
            if not 0 <= int(d) <= 5:
                raise ShellError(f'GDL de lámina {d} fuera de 0…5 (u v w θx θy θz).')
            fixed[6 * nodes + int(d)] = True
            val[6 * nodes + int(d)] = float(v)
    used = np.zeros(len(X), bool)
    used[tris.ravel()] = True
    for k in range(6):                                            # nodes outside the shell: fix all DOFs
        fixed[6 * np.where(~used)[0] + k] = True
    free = ~fixed
    u = val.copy()
    Kff = K[free][:, free]
    rhs = F[free] - K[free][:, fixed] @ val[fixed]
    from scipy.sparse.linalg import spsolve
    u[free] = spsolve(Kff.tocsc(), rhs)
    if not np.all(np.isfinite(u)):
        raise ShellError('Sistema de lámina singular: faltan apoyos (mecanismo).')
    r = K @ u - F
    vm, Nm, Mm = stresses(X, tris, data, u, t, E, nu)
    return {'u6': u.reshape(-1, 6), 'vm_el': vm, 'vm_nodal': nodal_average(tris, data['A'], vm, len(X)),
            'N': Nm, 'M': Mm, 'reactions': r.reshape(-1, 6), 'F': F, 'area': data['A'],
            'free_residual': float(np.abs(r[free]).max() / max(np.abs(F).max(), 1e-300))}


# ── parametric meshes ─────────────────────────────────────────────────────────

def _grid_tris(nx, ny, pattern='cross'):
    """Triangles of an (nx+1)×(ny+1) node grid; 'cross' alternates the diagonal (no directional bias)."""
    idx = np.arange((nx + 1) * (ny + 1)).reshape(ny + 1, nx + 1)
    out = []
    for j in range(ny):
        for i in range(nx):
            a, b, c, d = idx[j, i], idx[j, i + 1], idx[j + 1, i + 1], idx[j + 1, i]
            if pattern == 'cross' and (i + j) % 2:
                out += [(a, b, d), (b, c, d)]
            else:
                out += [(a, b, c), (a, c, d)]
    return np.array(out, np.int64), idx


def plate(Lx, Ly, nx, ny, pattern='cross'):
    """Flat plate z = 0 → (X, tris, node_sets x0 x1 y0 y1 all + 'center' when the grid has one)."""
    xs, ys = np.linspace(0, Lx, nx + 1), np.linspace(0, Ly, ny + 1)
    XX, YY = np.meshgrid(xs, ys)
    X = np.column_stack([XX.ravel(), YY.ravel(), np.zeros(XX.size)])
    tris, idx = _grid_tris(nx, ny, pattern)
    ns = {'x0': idx[:, 0], 'x1': idx[:, -1], 'y0': idx[0, :], 'y1': idx[-1, :], 'all': idx.ravel()}
    if nx % 2 == 0 and ny % 2 == 0:
        ns['center'] = np.array([idx[ny // 2, nx // 2]])
    return X, tris, ns


def cylinder(R, L, phi0, phi1, nphi, nl, pattern='cross'):
    """Cylindrical panel x = R sin φ, z = R cos φ, y along the axis (0…L), φ ∈ [phi0, phi1] rad → node sets
    phi0, phi1 (straight edges), y0, y1 (curved ends), all; the normal points away from the axis."""
    ph = np.linspace(phi0, phi1, nphi + 1)
    ys = np.linspace(0, L, nl + 1)
    PP, YY = np.meshgrid(ph, ys)
    X = np.column_stack([R * np.sin(PP.ravel()), YY.ravel(), R * np.cos(PP.ravel())])
    tris, idx = _grid_tris(nphi, nl, pattern)
    ns = {'phi0': idx[:, 0], 'phi1': idx[:, -1], 'y0': idx[0, :], 'y1': idx[-1, :], 'all': idx.ravel()}
    return X, tris, ns
