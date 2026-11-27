"""Superelements (FASE 11.9): static (Guyan) and Craig–Bampton reduction of a solid component, DB-free.

The component = a tet mesh + linear elastic material (any study the kernel meshes). Its interface = reference points
joined to faces by **rigid** couplings (RBE2, the FASE 11.4 constraint machinery: ``ConstrainedSystem`` with no
supports), 6 DOF each. With q = [interior; boundary] (the eliminated system's free DOFs, boundary = the reference
DOFs):

- Guyan: K_b = K_bb − K_bi K_ii⁻¹ K_ib (exact for static loads on the interface), constraint modes
  Ψ = −K_ii⁻¹ K_ib; interior loads (gravity on the component) → F_b + Ψᵀ F_i and, on recovery, + K_ii⁻¹ F_i
  (exact static solution of the component inside the host).
- Craig–Bampton (``n_modes`` > 0): + the fixed-interface modes Φ (K_ii φ = ω² M_ii φ, mass-normalised):
  K = diag(K_b, ω²), M = Bᵀ M_q B with B = [[Ψ, Φ], [I, 0]] (dynamics: modes of the assembly).

Recovery: u = T (B [u_b; η] (+ K_ii⁻¹ F_i)) → nodal u of the component, σvM from its D. ``place`` maps the
component's interface points onto host points by a rigid motion (Kabsch for ≥ 3 non-collinear points, the minimal
rotation of the segment for 2 + ``roll_deg`` about it, a translation for 1; mismatched distances → error) and rotates the matrices
(Q K Qᵀ, Q = block-diag(R)). Reduction files are cached by a component hash (mesh + material + interface + modes +
``SUPERELEMENT_VERSION``): repeated components and other studies reuse them.
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

SUPERELEMENT_VERSION = 1
MAX_INTERIOR_DOF = 600_000
MAX_INTERFACES = 12


class SuperelementError(ValueError):
    pass


def reduce(mesh, D, rho: float, interfaces: list, n_modes: int = 0, progress=None) -> dict:
    """→ dict of arrays (savable with np.savez) describing the reduced component."""
    from app.design.services.fem import connectors as cn
    from app.design.services.fem.assembler import assemble_K
    if not interfaces:
        raise SuperelementError('El superelemento necesita al menos un punto de interfaz.')
    if len(interfaces) > MAX_INTERFACES:
        raise SuperelementError(f'Como mucho {MAX_INTERFACES} puntos de interfaz por superelemento.')
    if progress:
        progress('ensamblando el componente')
    K = assemble_K(mesh, D)
    couplings = [{'ref': f'se{i}', 'label': it.get('label') or f'interfaz {i + 1}', 'face_set': it['face_set'],
                  'kind': 'rigid', **({'point': it['point']} if it.get('point') is not None else {})}
                 for i, it in enumerate(interfaces)]
    try:
        cs = cn.ConstrainedSystem(mesh, {'couplings': couplings}, K, np.zeros(3 * mesh.n_nodes),
                                  (np.zeros(0, np.int64), np.zeros(0)), [], [], {}, dynamic=True)
    except cn.ConnectorError as e:
        raise SuperelementError(str(e)) from e
    N3, m = cs.N3, len(interfaces)
    free = cs.free
    bpos = np.flatnonzero((free >= N3) & (free < N3 + 6 * m))
    if len(bpos) != 6 * m:
        raise SuperelementError('Algún punto de interfaz quedó dependiente de otro (caras compartidas por dos '
                                'interfaces): usa caras distintas para cada punto.')
    bpos = bpos[np.argsort(free[bpos])]                       # se0 dofs 0..5, se1 …
    ipos = np.setdiff1d(np.arange(len(free)), bpos)
    if len(ipos) > MAX_INTERIOR_DOF:
        raise SuperelementError(f'Componente demasiado grande para reducir ({len(ipos):,} GDL interiores).')
    Kq = cs.Kq.tocsr()
    Kii = Kq[ipos][:, ipos].tocsc()
    Kib = Kq[ipos][:, bpos].toarray()
    Kbb = Kq[bpos][:, bpos].toarray()
    if progress:
        progress(f'condensación de Guyan ({len(ipos):,} GDL interiores, {6 * m} de interfaz)')
    try:
        lu = spla.splu(Kii)
    except RuntimeError as e:
        raise SuperelementError('El componente no queda fijo al bloquear sus interfaces (hay piezas sueltas).') from e
    Psi = -lu.solve(Kib)
    Kb = Kbb + Kib.T @ Psi
    Kb = 0.5 * (Kb + Kb.T)
    out = {'points': cs.ref_point.copy(), 'K_guyan': Kb, 'Psi': Psi, 'ipos': ipos, 'bpos': bpos,
           'T_data': cs.T.data, 'T_indices': cs.T.indices, 'T_indptr': cs.T.indptr,
           'T_shape': np.array(cs.T.shape), 'N3': np.array(N3),
           'Kii_data': Kii.data, 'Kii_indices': Kii.indices, 'Kii_indptr': Kii.indptr,
           'n_modal': np.array(int(n_modes))}
    if n_modes:
        from app.design.services.fem.dynamics import mass_matrix
        if rho <= 0:
            raise SuperelementError('Craig–Bampton necesita la densidad del componente.')
        if progress:
            progress(f'Craig–Bampton: {n_modes} modos de interfaz fija')
        Mfull = mass_matrix(mesh, rho)
        Mx = sp.block_diag((Mfull, sp.csr_matrix((cs.n - N3, cs.n - N3)))).tocsr()
        Mq = (cs.T.T @ Mx @ cs.T).tocsr()
        Mii = Mq[ipos][:, ipos].tocsc()
        k = min(int(n_modes), len(ipos) - 2)
        sig = -1e-6 * float(Kii.diagonal().mean() / max(Mii.diagonal().mean(), 1e-300))
        lam, Phi = spla.eigsh(Kii, k=k, M=Mii, sigma=sig, which='LM', v0=np.ones(len(ipos)))
        o = np.argsort(lam)
        lam, Phi = lam[o], Phi[:, o]
        Phi = Phi / np.sqrt(np.einsum('ij,ij->j', Phi, Mii @ Phi))
        Bm = np.zeros((len(free), 6 * m + k))
        Bm[ipos, :6 * m] = Psi
        Bm[ipos, 6 * m:] = Phi
        Bm[bpos, :6 * m] = np.eye(6 * m)
        Mcb = Bm.T @ (Mq @ Bm)
        Kcb = np.zeros((6 * m + k, 6 * m + k))
        Kcb[:6 * m, :6 * m] = Kb
        Kcb[6 * m:, 6 * m:] = np.diag(lam)
        out.update({'Phi': Phi, 'lam': lam, 'K_cb': Kcb, 'M_cb': 0.5 * (Mcb + Mcb.T), 'n_modal': np.array(k)})
    return out


def _T(r):
    return sp.csr_matrix((r['T_data'], r['T_indices'], r['T_indptr']), shape=tuple(int(v) for v in r['T_shape']))


def interior_load(r, mesh, loads: list):
    """Body loads on the component (gravity / body force, consistent) → (F_b correction, interior static
    displacement K_ii⁻¹ F_i)."""
    from app.design.services.fem.assembler import assemble_F
    if not loads:
        return None, None
    F = assemble_F(mesh, loads)
    T = _T(r)
    Fq = T.T @ np.concatenate([F, np.zeros(T.shape[0] - len(F))])
    Fi, Fb = Fq[r['ipos']], Fq[r['bpos']]
    Kii = sp.csc_matrix((r['Kii_data'], r['Kii_indices'], r['Kii_indptr']), shape=(len(Fi), len(Fi)))
    ui0 = spla.splu(Kii).solve(Fi)
    return Fb + r['Psi'].T @ Fi, ui0


def recover(r, ub: np.ndarray, eta: np.ndarray | None = None, ui0: np.ndarray | None = None) -> np.ndarray:
    """Interface motion (component axes, 6 per point) (+ modal coordinates) → nodal displacement (N, 3)."""
    T = _T(r)
    q = np.zeros(T.shape[1])
    q[r['bpos']] = ub
    ui = r['Psi'] @ ub
    if eta is not None and len(eta):
        ui = ui + r['Phi'] @ eta
    if ui0 is not None:
        ui = ui + ui0
    q[r['ipos']] = ui
    return (T @ q)[:int(r['N3'])].reshape(-1, 3)


def rigid_fit(P: np.ndarray, Q: np.ndarray, tol: float, roll_deg: float = 0.0):
    """Rotation R, translation t with Q ≈ R P + t (see module docstring) → (R, t, max residual). With fewer than
    three non-collinear points the turn about the line of the points is free: ``roll_deg`` sets it (right hand about
    the host direction first → last point; 0 = the minimal rotation)."""
    P, Q = np.asarray(P, float), np.asarray(Q, float)
    cp, cq = P.mean(0), Q.mean(0)
    A, B = P - cp, Q - cq
    if len(P) >= 3 and np.linalg.matrix_rank(A, tol=1e-9 * max(np.abs(A).max(), 1e-300)) >= 2:
        U, _, Vt = np.linalg.svd(B.T @ A)
        Dg = np.diag([1, 1, np.sign(np.linalg.det(U @ Vt))])
        R = U @ Dg @ Vt
    elif len(P) >= 2:
        a, b = A[-1] - A[0], B[-1] - B[0]
        if np.linalg.norm(a) == 0 or np.linalg.norm(b) == 0:
            R = np.eye(3)
        else:
            a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
            v, c = np.cross(a, b), float(a @ b)
            if np.linalg.norm(v) < 1e-12:
                R = np.eye(3) if c > 0 else _flip(a)
            else:
                vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
                R = np.eye(3) + vx + vx @ vx / (1 + c)
    else:
        R = np.eye(3)
    if roll_deg and len(P) == 2 and np.linalg.norm(B[-1] - B[0]) > 0:
        ax = (B[-1] - B[0]) / np.linalg.norm(B[-1] - B[0])
        th = np.radians(float(roll_deg))
        K = np.array([[0, -ax[2], ax[1]], [ax[2], 0, -ax[0]], [-ax[1], ax[0], 0]])
        R = (np.eye(3) + np.sin(th) * K + (1 - np.cos(th)) * K @ K) @ R
    t = cq - R @ cp
    res = float(np.linalg.norm(Q - (P @ R.T + t), axis=1).max())
    if res > tol:
        raise SuperelementError(f'Los puntos de interfaz del componente no encajan en los nudos asignados (desvío '
                                f'{res * 1e3:.3g} mm): revisa el orden de los nudos o la geometría.')
    return R, t, res


def _flip(a):
    p = np.eye(3)[np.argmin(np.abs(a))]
    v = np.cross(a, p)
    v /= np.linalg.norm(v)
    return 2 * np.outer(v, v) - np.eye(3)


def place(r: dict, R: np.ndarray, modal: bool, Fb=None) -> dict:
    """Reduced matrices in host axes: K, M (CB) and F for the frame assembly."""
    m = len(r['points'])
    nm = int(r['n_modal']) if modal else 0
    Q = np.eye(6 * m + nm)
    for k in range(2 * m):
        Q[3 * k: 3 * k + 3, 3 * k: 3 * k + 3] = R
    K = r['K_cb'] if nm else r['K_guyan']
    out = {'K': Q @ K @ Q.T, 'n_modal': nm}
    if nm:
        out['M'] = Q @ r['M_cb'] @ Q.T
    if Fb is not None:
        F = np.zeros(6 * m + nm)
        F[:6 * m] = Fb
        out['F'] = Q @ F
    return out
