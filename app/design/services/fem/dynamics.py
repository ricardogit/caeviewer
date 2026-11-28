"""Linear structural dynamics (FASE 11.1): modal, harmonic and transient analysis on T4 / T10.

Spec key ``analysis`` (absent or type 'static' → the static kernel; hashes of static studies unchanged):

- ``{'type': 'modal', 'n_modes': 10, 'shift_hz': None}`` — K φ = ω² M φ, consistent mass (degree-5 rule: exact for
  T10), eigsh in shift-invert about σ (slightly negative: free bodies have 6 zero eigenvalues per body, the shifted
  operator stays non-singular) with a sparse LU up to ``DIRECT_MAX`` reduced DOF, LOBPCG + AMG above. Modes are
  mass-normalised; participation factors Γ = φᵀ M r (r = rigid translations / rotations about the centre of mass) and
  effective masses Γ² as fractions of the total mass / inertia; rigid-body modes (λ ≈ 0) are flagged.
- ``{'type': 'harmonic', 'f_start', 'f_end', 'n_freq' 60, 'spacing' linear|log, 'method' modal|direct, 'n_modes',
  'damping': {'zeta'} | {'alpha', 'beta'}, 'output_freqs': [Hz], 'probes': [[x, y, z] m]}`` — K u − ω² M u + iω C u
  = F (the study's loads = amplitudes, all in phase). Modal superposition with modal damping c_i = 2ζω_i or α + βω_i²
  plus the static residual of the truncated modes (mode acceleration: exact at ω → 0); direct = one complex LU per
  frequency with C = αM + βK or, for a modal ζ, hysteretic K(1 + 2iζ) (equal to the viscous ζ at resonance).
- ``{'type': 'transient', 't_end', 'n_steps' | 'dt', 'scheme' newmark|hht, 'hht_alpha' −0.05, 'damping',
  'load_time': {'type': step|ramp|half_sine|sine|table, 't1', 'f', 'points'}, 'n_output' 20, 'probes'}`` —
  M ü + C u̇ + K u = λ(t) F from rest; Newmark average acceleration (β ¼, γ ½: unconditionally stable, 2nd order, no
  numerical damping) or HHT-α (α ∈ [−⅓, 0]: damps the high frequencies, still 2nd order). Constant Δt → the effective
  matrix is factorised once (LU) or AMG-PCG per step above ``DIRECT_MAX``. A modal ζ is turned into Rayleigh α, β
  through the first elastic frequency f1 and 4 f1 (one small eigen solve), or through the given ``f1``, ``f2``.

Constraints: supports (zero only: a non-zero prescribed displacement would be a base excitation, not done), and the
assembly constraints of ``connectors.ConstrainedSystem`` (ties, couplings, springs, bolts, point masses
``{kind: 'mass', a, mass, inertia}`` on reference points; no contact; bolt preload has no effect without geometric
stiffness → warning). The reduced operators are Kq = TᵀKT, Mq = TᵀMT (reference points carry only point masses).
"""
from __future__ import annotations

import logging
import time

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

from app.design.services.fem import tet_batch as tb
from app.design.services.fem.mesh import FEMMesh

logger = logging.getLogger(__name__)

DIRECT_MAX = 150_000      # reduced DOF: sparse LU (shift-invert, Newmark, harmonic direct); above → AMG iterations
DENSE_MAX = 1500          # reduced DOF: dense eigh
MAX_MODES = 200
MAX_FREQ = 400
MAX_STEPS = 20_000
MAX_OUTPUT = 60


class DynamicsError(ValueError):
    pass


# ── mass ─────────────────────────────────────────────────────────────────────

def mass_matrix(mesh: FEMMesh, rho: float, rule: str = 'exact') -> sp.csr_matrix:
    """Consistent mass ∫ ρ NᵀN dV (3N × 3N), 14-point degree-5 rule (the T10 integrand is degree 4).
    ``rule='gauss4'``: the 4-point degree-2 rule CalculiX uses for C3D10 (only for the cross-check in the hito)."""
    from app.design.services.fem.error_estimator import QUAD_PTS, QUAD_W
    if rule == 'gauss4':
        QUAD_PTS, QUAD_W = tb.GAUSS_TET4, tb.W_TET4
    et = mesh.element_type
    el = mesh.elements
    nn = el.shape[1]
    n = mesh.n_nodes
    rows, cols, vals = [], [], []
    for a in range(0, len(el), 20000):
        e = el[a:a + 20000]
        X = mesh.nodes[e]
        Me = np.zeros((len(e), nn, nn))
        for p, w in zip(QUAD_PTS, QUAD_W):
            det, _ = tb._jac(X, tb.dshape(et, p))
            N = tb.shape(et, p)
            Me += (rho * w * det)[:, None, None] * np.outer(N, N)[None]
        rows.append(np.repeat(e, nn, axis=1).ravel())
        cols.append(np.tile(e, (1, nn)).ravel())
        vals.append(Me.ravel())
    Ms = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n))
    return sp.kron(Ms, sp.identity(3), format='csr')


def rigid_vectors(points: np.ndarray, centre: np.ndarray) -> np.ndarray:
    """(3n, 6): unit translations x, y, z and rotations θx, θy, θz about ``centre`` (u = θ × (x − c))."""
    r = points - centre
    n = len(points)
    R = np.zeros((3 * n, 6))
    for c in range(3):
        R[c::3, c] = 1.0
    x, y, z = r.T
    R[1::3, 3], R[2::3, 3] = -z, y                       # θx: (0, −z, y)
    R[0::3, 4], R[2::3, 4] = z, -x                       # θy: (z, 0, −x)
    R[0::3, 5], R[1::3, 5] = -y, x                       # θz: (−y, x, 0)
    return R


# ── reduced system (supports or assembly constraints) ─────────────────────────

class Reduced:
    """Kr, Mr, Fr on the independent DOFs and the map back to the extended vector (solid 3N + 6 per reference)."""

    def __init__(self, mesh: FEMMesh, spec: dict, K, M, F, bcs, ref_bcs, ref_loads, mat_spec: dict):
        from app.design.services.fem import connectors as cn
        from app.design.services.fem.assembler import dirichlet
        self.mesh = mesh
        self.N3 = 3 * mesh.n_nodes
        self.warnings: list[str] = []
        dofs, vals = dirichlet(mesh, bcs)
        if len(vals) and np.any(np.asarray(vals) != 0):
            raise DynamicsError('Desplazamiento impuesto no nulo en un análisis dinámico: aquí los apoyos son fijos '
                                '(para mover los apoyos usa la excitación de base del nodo de análisis).')
        self.csys = None
        if cn.has_connections(spec):
            if spec.get('contacts'):
                raise DynamicsError('El contacto no es lineal: el análisis dinámico no lo admite (usa un tie para '
                                    'una unión pegada).')
            if any(np.any(np.asarray(b.get('values') or [0]) != 0) for b in ref_bcs):
                raise DynamicsError('Desplazamiento remoto no nulo en un análisis dinámico: solo apoyos fijos.')
            cs = cn.ConstrainedSystem(mesh, spec, K, F, (dofs, vals), ref_bcs, ref_loads, mat_spec, dynamic=True)
            if cs.preload:
                self.warnings.append('El pretensado de los tornillos no cambia la dinámica lineal (sin rigidez '
                                     'geométrica): se ignora.')
            self.csys = cs
            n = cs.n
            Mext = sp.block_diag((M, sp.csr_matrix((n - self.N3, n - self.N3)))).tolil()
            for pm in cs.point_masses:
                d = pm['dofs']
                for k in range(3):
                    Mext[d[k], d[k]] += pm['mass_kg']
                    Mext[d[3 + k], d[3 + k]] += pm['inertia_kgm2'][k]
            self.Mext = Mext.tocsr()
            self.T = cs.T
            self.Kr = cs.Kq
            self.Mr = (self.T.T @ self.Mext @ self.T).tocsr()
            self.Fr = np.asarray(cs.rhs[0])
            self.ref_points = cs.ref_point
            self.n_ext = n
        else:
            mask = np.ones(self.N3, bool)
            mask[dofs] = False
            free = np.flatnonzero(mask)
            self.T = sp.csr_matrix((np.ones(len(free)), (free, np.arange(len(free)))), shape=(self.N3, len(free)))
            self.Kr = K[free][:, free].tocsr()
            self.Mr = M[free][:, free].tocsr()
            self.Fr = np.asarray(F)[free]
            self.Mext = M
            self.ref_points = np.zeros((0, 3))
            self.n_ext = self.N3
        self.n = self.Kr.shape[0]
        if self.n == 0:
            raise DynamicsError('Todos los grados de libertad están fijos: no hay nada que vibre.')
        d = self.Mr.diagonal()
        self.lam_scale = float(np.median(self.Kr.diagonal()[d > 0] / d[d > 0])) if (d > 0).any() else 1.0

    def expand(self, q: np.ndarray) -> np.ndarray:
        """Reduced vector(s) → extended (n_ext[, k])."""
        return self.T @ q

    def rigid_ext(self, centre: np.ndarray) -> np.ndarray:
        R = np.zeros((self.n_ext, 6))
        R[:self.N3] = rigid_vectors(self.mesh.nodes, centre)
        for r, x in enumerate(self.ref_points):
            b = self.N3 + 6 * r
            R[b:b + 3] = rigid_vectors(x[None], centre)
            R[b + 3:b + 6, 3:] = np.eye(3)
        return R


def _lu(A):
    return spla.splu(sp.csc_matrix(A), permc_spec='MMD_AT_PLUS_A')


def _amg(A, B=None):
    from app.design.services.fem.solver import _amg_preconditioner
    prec, _ = _amg_preconditioner(sp.csr_matrix(A), B)
    return prec


# ── modal ────────────────────────────────────────────────────────────────────

def eigen(red: Reduced, n_modes: int, shift_hz: float | None = None, progress=None) -> tuple[np.ndarray, np.ndarray, dict]:
    """→ (λ = ω² ascending (k,), Φ (n, k) mass-normalised, info)."""
    t0 = time.perf_counter()
    K, M, n = red.Kr, red.Mr, red.n
    k = int(min(max(1, n_modes), MAX_MODES, n))
    sigma = (2 * np.pi * shift_hz) ** 2 if shift_hz else -1e-11 * red.lam_scale
    if n <= DENSE_MAX or k >= n - 1:
        import scipy.linalg as sla
        Kd, Md = K.toarray(), M.toarray()
        lam, Phi = sla.eigh(Kd, Md)
        if shift_hz:
            order = np.argsort(np.abs(lam - sigma))[:k]
            order = order[np.argsort(lam[order])]
        else:
            order = np.arange(k)
        lam, Phi, method = lam[order], Phi[:, order], 'dense'
    elif n <= DIRECT_MAX:
        lu = _lu(K - sigma * M)
        op = spla.LinearOperator((n, n), matvec=lu.solve, dtype=float)
        v0 = np.random.default_rng(0).standard_normal(n)          # deterministic start (FASE 7)
        lam, Phi = spla.eigsh(K, k=k, M=M, sigma=sigma, which='LM', OPinv=op, v0=v0, tol=1e-12)
        order = np.argsort(lam)
        lam, Phi, method = lam[order], Phi[:, order], 'shift_invert_lu'
    else:
        A = (K - sigma * M).tocsr()
        prec = _amg(A)
        X = np.random.default_rng(0).standard_normal((n, k + max(4, k // 4)))
        lam, Phi = spla.lobpcg(A, X, B=M, M=prec, largest=False, tol=1e-8, maxiter=400)
        lam = lam + sigma
        order = np.argsort(lam)[:k]
        lam, Phi, method = lam[order], Phi[:, order], 'lobpcg_amg'
    mn = np.sqrt(np.einsum('ik,ik->k', Phi, M @ Phi))
    Phi = Phi / mn
    lam = np.where(np.abs(lam) < 1e-12 * red.lam_scale, 0.0, lam)   # rigid: ~1e-17 × scale
    info = {'method': method, 'n_dof_reduced': int(n), 'shift': float(sigma), 'wall_time_s': time.perf_counter() - t0}
    if progress:
        progress(f'{k} modos ({method}) en {info["wall_time_s"]:.1f} s')
    return lam, Phi, info


def modal_table(red: Reduced, lam, Phi) -> dict:
    """Frequencies, rigid flags, participation factors and effective mass fractions."""
    Mext = red.Mext if red.Mext.shape[0] == red.n_ext else sp.block_diag(
        (red.Mext, sp.csr_matrix((red.n_ext - red.N3,) * 2))).tocsr()
    # centre of mass and the total mass / inertia from the full (unconstrained) mass
    R0 = np.zeros((red.n_ext, 3))
    for c in range(3):
        R0[c:red.N3:3, c] = 1.0
        for r in range(len(red.ref_points)):
            R0[red.N3 + 6 * r + c, c] = 1.0
    MR0 = Mext @ R0
    m_tot = float(R0[:, 0] @ MR0[:, 0])
    pos = np.zeros((red.n_ext, 3))
    pos[:red.N3] = np.repeat(red.mesh.nodes, 3, axis=0) * R0[:red.N3]
    for r, x in enumerate(red.ref_points):
        pos[red.N3 + 6 * r: red.N3 + 6 * r + 3] = x * np.eye(3)
    centre = np.array([(pos[:, c] @ MR0[:, c]) for c in range(3)]) / m_tot if m_tot > 0 else np.zeros(3)
    R = red.rigid_ext(centre)
    MR = Mext @ R
    tot = np.einsum('ij,ij->j', R, MR)                  # m, m, m, Ixx, Iyy, Izz about the centre of mass
    U = red.expand(Phi)
    G = U.T @ MR                                        # (k, 6) participation factors
    meff = G ** 2
    frac = meff / np.where(tot > 0, tot, 1.0)
    f = np.sqrt(np.maximum(lam, 0)) / (2 * np.pi)
    rigid = lam == 0
    modes = []
    cum = np.zeros(6)
    for i in range(len(lam)):
        cum = cum + frac[i]
        modes.append({'n': i + 1, 'f_hz': float(f[i]), 'omega_rad_s': float(np.sqrt(max(lam[i], 0))),
                      'rigid': bool(rigid[i]), 'participation': G[i].tolist(),
                      'mass_fraction': frac[i].tolist(), 'cumulative_fraction': cum.tolist()})
    return {'modes': modes, 'total_mass_kg': m_tot, 'inertia_kgm2': tot[3:].tolist(),
            'centre_of_mass_m': centre.tolist(), 'n_rigid': int(rigid.sum()),
            'cumulative_fraction': cum.tolist()}


def mac(A: np.ndarray, B: np.ndarray) -> np.ndarray:
    """Modal assurance criterion (columns = modes): |aᵀb|² / (aᵀa · bᵀb)."""
    num = (A.T @ B) ** 2
    return num / np.outer(np.einsum('ij,ij->j', A, A), np.einsum('ij,ij->j', B, B))


# ── damping ──────────────────────────────────────────────────────────────────

def damping_settings(d: dict | None) -> dict:
    d = dict(d or {'zeta': 0.02})
    if d.get('alpha') is not None or d.get('beta') is not None:
        a, b = float(d.get('alpha') or 0), float(d.get('beta') or 0)
        if a < 0 or b < 0:
            raise DynamicsError('Amortiguamiento de Rayleigh: α y β deben ser ≥ 0.')
        return {'kind': 'rayleigh', 'alpha': a, 'beta': b}
    z = float(d.get('zeta') if d.get('zeta') is not None else 0.02)
    if not 0 <= z < 1:
        raise DynamicsError('Amortiguamiento modal ζ fuera de [0, 1).')
    out = {'kind': 'modal', 'zeta': z}
    for k in ('f1', 'f2'):
        if d.get(k):
            out[k] = float(d[k])
    return out


def _modal_c(dmp: dict, lam: np.ndarray) -> np.ndarray:
    """c_i of q̈ + c_i q̇ + λ_i q = p (mass-normalised modes)."""
    if dmp['kind'] == 'rayleigh':
        return dmp['alpha'] + dmp['beta'] * lam
    return 2 * dmp['zeta'] * np.sqrt(np.maximum(lam, 0))


# ── harmonic ─────────────────────────────────────────────────────────────────

def frequencies(a: dict) -> np.ndarray:
    f0, f1 = float(a.get('f_start') or 0), float(a.get('f_end') or 0)
    n = int(a.get('n_freq') or 60)
    if not 0 <= f0 < f1:
        raise DynamicsError('Barrido armónico: hace falta 0 ≤ f inicial < f final (Hz).')
    if not 2 <= n <= MAX_FREQ:
        raise DynamicsError(f'Barrido armónico: entre 2 y {MAX_FREQ} frecuencias.')
    if a.get('spacing') == 'log':
        if f0 <= 0:
            raise DynamicsError('Barrido logarítmico: la frecuencia inicial debe ser > 0.')
        return np.geomspace(f0, f1, n)
    return np.linspace(f0, f1, n)


def harmonic(red: Reduced, a: dict, progress=None, F=None) -> dict:
    """Complex reduced responses Q (n, nf) and the modal data used; ``F`` = reduced load amplitude (default the
    study's loads; base excitation adds −Tᵀ M r · a_g)."""
    F = red.Fr if F is None else np.asarray(F, float)
    fs = frequencies(a)
    if 'output_freqs' in a:
        extra = [float(x) for x in a.get('output_freqs') or [] if fs[0] <= float(x) <= fs[-1]]
        fs = np.unique(np.concatenate([fs, extra]))
    w = 2 * np.pi * fs
    dmp = damping_settings(a.get('damping'))
    method = a.get('method') or 'modal'
    out = {'freqs': fs, 'damping': dmp, 'method': method}
    if method == 'direct':
        if red.n > DIRECT_MAX:
            raise DynamicsError(f'Método directo hasta {DIRECT_MAX:,} GDL: usa superposición modal.')
        K, M = red.Kr.astype(complex), red.Mr.astype(complex)
        Q = np.zeros((red.n, len(fs)), complex)
        for j, wj in enumerate(w):
            if dmp['kind'] == 'rayleigh':
                A = K - wj ** 2 * M + 1j * wj * (dmp['alpha'] * M + dmp['beta'] * K)
            else:
                A = K * (1 + 2j * dmp['zeta']) - wj ** 2 * M
            Q[:, j] = _lu(A).solve(F.astype(complex))
            if progress and j % 10 == 0:
                progress(j, len(fs))
        out['Q'] = Q
        return out
    n_modes = int(a.get('n_modes') or 30)
    lam, Phi, info = eigen(red, n_modes)
    c = _modal_c(dmp, lam)
    p = Phi.T @ F
    H = 1.0 / (lam[:, None] - w[None, :] ** 2 + 1j * c[:, None] * w[None, :])       # (k, nf)
    Q = Phi @ (H * p[:, None])
    residual = None
    if not (lam == 0).any():                             # static residual of the truncated modes
        lu = _lu(red.Kr) if red.n <= DIRECT_MAX else None
        u_st = lu.solve(F) if lu is not None else _pcg(red.Kr, F)
        residual = u_st - Phi @ (p / lam)
        Q = Q + residual[:, None]
    f_top = float(np.sqrt(max(lam[-1], 0)) / (2 * np.pi))
    out.update({'Q': Q, 'lam': lam, 'Phi': Phi, 'eigen': info, 'c': c, 'f_highest_mode': f_top,
                'residual_correction': residual is not None})
    if f_top < 1.5 * fs[-1]:
        out['warning'] = (f'El modo más alto calculado ({f_top:.4g} Hz) no llega a 1.5 × la frecuencia final '
                          f'({fs[-1]:.4g} Hz): aumenta el número de modos.')
    return out


def _pcg(A, b, x0=None, tol=1e-10):
    x, info = spla.cg(A, b, x0=x0, M=_amg(A), rtol=tol, atol=0.0, maxiter=2000)
    if info:
        raise DynamicsError('El solver iterativo no convergió en el paso dinámico.')
    return x


def peak_phase(u: np.ndarray) -> np.ndarray:
    """Re(u e^{iθ}) at the phase θ that maximises its norm (the deformed shape drawn for a complex response)."""
    a, b = u.real, u.imag
    th = 0.5 * np.arctan2(-2 * a @ b, a @ a - b @ b)
    return a * np.cos(th) - b * np.sin(th)


# ── transient ────────────────────────────────────────────────────────────────

def load_factor(lt: dict | None):
    """λ(t) for the load-time function."""
    lt = dict(lt or {'type': 'step'})
    kind = lt.get('type', 'step')
    t1 = float(lt.get('t1') or 0)
    if kind == 'step':
        return lambda t: 1.0
    if kind == 'ramp':
        if t1 <= 0:
            raise DynamicsError('Rampa: el tiempo de subida debe ser > 0.')
        return lambda t: min(1.0, t / t1)
    if kind == 'half_sine':
        if t1 <= 0:
            raise DynamicsError('Pulso semisenoidal: la duración debe ser > 0.')
        return lambda t: float(np.sin(np.pi * t / t1)) if t < t1 else 0.0
    if kind == 'sine':
        f = float(lt.get('f') or 0)
        if f <= 0:
            raise DynamicsError('Carga senoidal: la frecuencia debe ser > 0 Hz.')
        return lambda t: float(np.sin(2 * np.pi * f * t))
    if kind == 'table':
        pts = np.asarray(lt.get('points') or [], float)
        if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 2 or np.any(np.diff(pts[:, 0]) <= 0):
            raise DynamicsError('Tabla de carga: pares [t, λ] con t creciente (al menos 2).')
        return lambda t: float(np.interp(t, pts[:, 0], pts[:, 1]))
    raise DynamicsError(f'Función temporal de carga «{kind}» desconocida (step | ramp | half_sine | sine | table).')


def transient(red: Reduced, a: dict, observe, progress=None, F=None) -> dict:
    """Newmark / HHT-α from rest. ``observe(k, t, q)`` is called at every step (probes, outputs). ``F`` = reduced
    load vector scaled by λ(t) (default the study's loads; base excitation adds −Tᵀ M r · a_g)."""
    t_end = float(a.get('t_end') or 0)
    if t_end <= 0:
        raise DynamicsError('Transitorio: el tiempo final debe ser > 0.')
    if a.get('dt'):
        dt = float(a['dt'])
        n_steps = int(np.ceil(t_end / dt - 1e-9))
        dt = t_end / n_steps
    else:
        n_steps = int(a.get('n_steps') or 200)
        dt = t_end / n_steps
    if not 1 <= n_steps <= MAX_STEPS:
        raise DynamicsError(f'Transitorio: entre 1 y {MAX_STEPS:,} pasos.')
    scheme = a.get('scheme') or 'newmark'
    alpha = float(a.get('hht_alpha') if a.get('hht_alpha') is not None else -0.05) if scheme == 'hht' else 0.0
    if not -1 / 3 <= alpha <= 0:
        raise DynamicsError('HHT-α: α debe estar en [−1/3, 0].')
    beta, gamma = (1 - alpha) ** 2 / 4, 0.5 - alpha
    lf = load_factor(a.get('load_time'))
    dmp = damping_settings(a.get('damping'))
    K, M = red.Kr, red.Mr
    F = red.Fr if F is None else np.asarray(F, float)
    info = {'scheme': scheme, 'hht_alpha': alpha, 'beta': beta, 'gamma': gamma, 'dt': dt, 'n_steps': n_steps}
    if dmp['kind'] == 'modal':                          # Rayleigh through f1 (first elastic mode) and f2 (4 f1)
        if dmp['zeta'] == 0:
            ra, rb = 0.0, 0.0
        else:
            f1 = dmp.get('f1')
            if not f1:
                lam, _, _ = eigen(red, 7)
                el = lam[lam > 0]
                if not len(el):
                    raise DynamicsError('No hay modos elásticos para fijar el amortiguamiento: da α y β.')
                f1 = float(np.sqrt(el[0]) / (2 * np.pi))
            f2 = dmp.get('f2') or 4 * f1
            w1, w2 = 2 * np.pi * f1, 2 * np.pi * f2
            z = dmp['zeta']
            ra, rb = 2 * z * w1 * w2 / (w1 + w2), 2 * z / (w1 + w2)
            info['rayleigh_from'] = [f1, f2]
    else:
        ra, rb = dmp['alpha'], dmp['beta']
    info['rayleigh_alpha'], info['rayleigh_beta'] = ra, rb
    C = (ra * M + rb * K).tocsr() if (ra or rb) else None
    Khat = ((1 + alpha) * K + (1 / (beta * dt ** 2)) * M).tocsr()
    if C is not None:
        Khat = (Khat + ((1 + alpha) * gamma / (beta * dt)) * C).tocsr()
    direct = red.n <= DIRECT_MAX
    if direct:
        lu = _lu(Khat)
        solve = lu.solve
        aM = _lu(M).solve
    else:
        prec = _amg(Khat)
        solve = lambda r, x0=None: spla.cg(Khat, r, x0=x0, M=prec, rtol=1e-10, atol=0.0, maxiter=500)[0]  # noqa
        Mprec = _amg(M)
        aM = lambda r: spla.cg(M, r, M=Mprec, rtol=1e-12, atol=0.0, maxiter=500)[0]  # noqa: E731
    info['solver'] = 'lu' if direct else 'cg_amg'
    u = np.zeros(red.n)
    v = np.zeros(red.n)
    f_prev = lf(0.0) * F
    acc = aM(f_prev)                                    # M a0 = F(0) (rest)
    observe(0, 0.0, u, v, acc)
    t0 = time.perf_counter()
    for k in range(1, n_steps + 1):
        t = k * dt
        f_new = lf(t) * F
        fa = (1 + alpha) * f_new - alpha * f_prev
        ut = u + dt * v + dt ** 2 * (0.5 - beta) * acc
        vt = v + dt * (1 - gamma) * acc
        rhs = fa + M @ ut / (beta * dt ** 2)
        if alpha:
            rhs = rhs + alpha * (K @ u)
        if C is not None:
            rhs = rhs - (1 + alpha) * (C @ (vt - gamma / (beta * dt) * ut)) + alpha * (C @ v)
        u_new = solve(rhs) if direct else solve(rhs, u)
        acc = (u_new - ut) / (beta * dt ** 2)
        v = vt + gamma * dt * acc
        u = u_new
        f_prev = f_new
        observe(k, t, u, v, acc)
        if progress and (k % max(1, n_steps // 50) == 0):
            progress(k, n_steps, t)
    info['wall_time_s'] = time.perf_counter() - t0
    info['C'] = C
    return info
