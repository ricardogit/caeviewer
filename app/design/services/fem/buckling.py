"""Linear buckling and pre-stressed modal analysis (FASE 11.1 extension) on T4 / T10.

Both start from the linear static state of the study's loads: K u₀ = F on the reduced system of ``dynamics.Reduced``
(supports or the assembly constraints of ``connectors.ConstrainedSystem``), stresses σ₀ = D B u₀ at the integration
points, and the **geometric (initial-stress) stiffness**

    K_G = ∫ Gᵀ S(σ₀) G dV,   S = [[σxx, σxy, σxz], [σxy, σyy, σyz], [σxz, σyz, σzz]] (one 3×3 block per component)

with G = ∇N; assembled as a scalar n × n matrix per element (∫ ∇Nᵀ S ∇N, the 14-point degree-5 rule: exact for
straight T10, whose integrand is cubic) and expanded with ⊗ I₃. Reduced like K and M: K_Gq = Tᵀ K_G T.

- **Buckling** ``analysis {type: 'buckling', n_modes}``: (K + λ K_G) φ = 0 → the load factors λ at which the loads
  of the study make the structure lose stability (critical load = λ × the applied loads). Solved as the symmetric
  problem −K_G φ = μ K φ, μ = 1/λ (K positive definite once supported): dense ``eigh`` ≤ ``DENSE_MAX`` reduced DOF,
  else Lanczos for the largest μ with K⁻¹ by sparse LU (≤ ``DIRECT_MAX``) or AMG-PCG. Only positive λ are buckling
  of the given load direction; whether the reversed load also buckles is reported (``reversed_load_buckles``). Mode shapes normalised to max
  |u| = 1 mm like the vibration modes.
- **Pre-stressed modal** ``analysis {type: 'modal', prestress: true, prestress_factor: 1}``: (K + f K_G) φ = ω² M φ
  — tension stiffens (strings, spinning / pre-loaded parts), compression softens; at f = λ₁ the first frequency is 0
  (f > λ₁ → the structure is beyond its buckling load: error).

Linear (eigenvalue) buckling: no imperfections, no pre-buckling non-linearity; bolt preload is not part of σ₀;
beams of bolts / springs carry no geometric stiffness.
"""
from __future__ import annotations

import time

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

from app.design.services.fem import dynamics as dy
from app.design.services.fem import tet_batch as tb
from app.design.services.fem.mesh import FEMMesh

MAX_BUCKLING_MODES = 50


def _rule(et: str):
    if et == 'T4':                                   # ∇N constant, σ constant: one point is exact
        return np.array([[0.25, 0.25, 0.25]]), np.array([1 / 6])
    from app.design.services.fem.error_estimator import QUAD_PTS, QUAD_W
    return QUAD_PTS, QUAD_W


def stress_tensor(sig: np.ndarray) -> np.ndarray:
    """Voigt (m, 6) [xx yy zz xy yz xz] → (m, 3, 3)."""
    S = np.empty((len(sig), 3, 3))
    S[:, 0, 0], S[:, 1, 1], S[:, 2, 2] = sig[:, 0], sig[:, 1], sig[:, 2]
    S[:, 0, 1] = S[:, 1, 0] = sig[:, 3]
    S[:, 1, 2] = S[:, 2, 1] = sig[:, 4]
    S[:, 0, 2] = S[:, 2, 0] = sig[:, 5]
    return S


def geometric_stiffness(mesh: FEMMesh, D: np.ndarray, u: np.ndarray) -> sp.csr_matrix:
    """K_G (3N × 3N) of the stress state of the displacement ``u`` (3N,)."""
    et = mesh.element_type
    el = mesh.elements
    nn = el.shape[1]
    n = mesh.n_nodes
    pts, wts = _rule(et)
    rows, cols, vals = [], [], []
    for a in range(0, len(el), 20000):
        e = el[a:a + 20000]
        X = mesh.nodes[e]
        ue = u[tb.element_dofs(e)]
        Kg = np.zeros((len(e), nn, nn))
        for p, w in zip(pts, wts):
            det, dN = tb._jac(X, tb.dshape(et, p))
            sig = np.einsum('mij,mj->mi', tb._B(dN), ue) @ D            # D symmetric
            S = stress_tensor(sig)
            Kg += (w * det)[:, None, None] * np.einsum('mai,mab,mbj->mij', dN, S, dN, optimize=True)
        rows.append(np.repeat(e, nn, axis=1).ravel())
        cols.append(np.tile(e, (1, nn)).ravel())
        vals.append(Kg.ravel())
    Ks = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n))
    return sp.kron(Ks, sp.identity(3), format='csr')


def _solve(K, b):
    if K.shape[0] <= dy.DIRECT_MAX:
        return dy._lu(K).solve(b)
    return dy._pcg(K, b)


def prestate(red: dy.Reduced, mesh: FEMMesh, D: np.ndarray) -> dict:
    """Static state of the study's loads on the reduced system → u₀ (3N), q₀, K_Gq (reduced)."""
    if not np.any(red.Fr):
        raise dy.DynamicsError('El pandeo / el pretensado necesitan cargas: el estado de tensiones sale de ellas.')
    q = _solve(red.Kr, red.Fr)
    if not np.all(np.isfinite(q)):
        raise dy.DynamicsError('El estado estático previo no tiene solución: falta apoyar el modelo.')
    u_ext = red.expand(q)
    g = getattr(red.csys, 'g', None) if red.csys is not None else None
    if g is not None and len(g) == len(u_ext):
        u_ext = u_ext + g
    u = np.asarray(u_ext[:red.N3]).ravel()
    KG = geometric_stiffness(mesh, D, u)
    if red.n_ext > red.N3:
        KG = sp.block_diag((KG, sp.csr_matrix((red.n_ext - red.N3,) * 2))).tocsr()
    KGq = (red.T.T @ KG @ red.T).tocsr()
    _, s = tb.nodal_stress(mesh.nodes, mesh.elements, u, D)
    return {'u': u, 'q': q, 'KGq': KGq, 'max_u_mm': float(np.linalg.norm(u.reshape(-1, 3), axis=1).max() * 1e3),
            'max_vm_mpa': float(tb.von_mises_v(s).max() / 1e6)}


def buckling_eigen(Kr, KGq, n_modes: int, progress=None) -> tuple[np.ndarray, np.ndarray, dict]:
    """→ (λ positive ascending (k,), Φ (n, k), info). −K_G φ = μ K φ, λ = 1/μ for μ > 0."""
    t0 = time.perf_counter()
    n = Kr.shape[0]
    k = int(min(max(1, n_modes), MAX_BUCKLING_MODES, n - 1))
    if n <= dy.DENSE_MAX:
        import scipy.linalg as sla
        mu, Phi = sla.eigh(-KGq.toarray(), Kr.toarray())
        method = 'dense'
        neg = bool(len(mu) and (mu < -1e-10 * np.abs(mu).max()).any())
        rev = float(1.0 / -mu.min()) if neg else None
    else:
        if n <= dy.DIRECT_MAX:
            lu = dy._lu(Kr)
            minv = spla.LinearOperator((n, n), matvec=lu.solve, dtype=float)
            method = 'lanczos_lu'
        else:
            minv = spla.LinearOperator((n, n), matvec=lambda b: dy._pcg(Kr, b), dtype=float)
            method = 'lanczos_amg'
        v0 = np.random.default_rng(0).standard_normal(n)              # deterministic (FASE 7)
        A = (-KGq).tocsr()
        mu, Phi = spla.eigsh(A, k=min(k + 4, n - 1), M=Kr, Minv=minv, which='LA', v0=v0, tol=1e-10)
        neg = bool((mu < 0).any())                     # only seen when the reversed load dominates
        rev = float(1.0 / -mu.min()) if neg else None
    scale = max(float(np.abs(mu).max()) if len(mu) else 0.0, 1e-300)
    pos = mu > 1e-10 * scale
    if not pos.any():
        raise dy.DynamicsError('Las cargas no comprimen ninguna parte del modelo: no hay pandeo para ese sentido '
                               'de la carga (invierte la carga si buscas el pandeo en el otro sentido).')
    mu, Phi = mu[pos], Phi[:, pos]
    order = np.argsort(-mu)[:k]
    mu, Phi = mu[order], Phi[:, order]
    lam = 1.0 / mu
    nrm = np.sqrt(np.einsum('ik,ik->k', Phi, Kr @ Phi))
    Phi = Phi / nrm
    info = {'method': method, 'n_dof_reduced': int(n), 'reversed_load_buckles': neg, 'reversed_first_factor': rev,
            'wall_time_s': time.perf_counter() - t0}
    if progress:
        progress(f'{len(lam)} modos de pandeo ({method}) en {info["wall_time_s"]:.1f} s')
    return lam, Phi, info
