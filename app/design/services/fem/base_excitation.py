"""Base excitation, response spectrum and random vibration (FASE 11.1, DB-free).

Relative formulation: the supports move together with a rigid base acceleration a_g(t)·d. With u = u_r + r u_g
(r = rigid translation along d on the solid nodes and the reference points, rotations 0) and K r = 0 (supports and
assembly constraints move with the base, springs to ground included: the ground is part of the base), the relative
motion obeys M ü_r + C u̇_r + K u_r = −M r a_g → reduced force Fb = −Tᵀ M r per unit acceleration. Damping acts on
the relative velocities (the usual convention). Absolute acceleration = ü_r + d a_g; force at the base = inertia of
the whole structure = rᵀ M (T q̈ + r a_g) = −Fb·q̈ + m_d a_g.

* Response spectrum: modal peaks q_i = Γ_i S_a(f_i) / ω_i² (Γ_i = φ_iᵀ Tᵀ M r), combined by SRSS or CQC (Der
  Kiureghian 1981, per-mode ζ), optional missing-mass correction (the modes' missing mass responds rigidly to the
  zero-period acceleration: static solve of the residual load, combined by SRSS). Fields = combined components with
  the sign of the dominant mode; stresses combined component by component, then σvM.
* Random vibration: one-sided base-acceleration PSD G(f) [(m/s²)²/Hz] (log-log between the table points, 0 outside);
  modal covariance C_ij = ∫ G Γ_iΓ_j Re(H_i H_j*) df on a grid refined at every resonance (±6 half-power bandwidths);
  RMS of every displacement / stress component = √diag(R C Rᵀ); **RMS of von Mises exact** (σvM² is a quadratic form
  sᵀQs, so E[σvM²] = tr(Q Σ_s), Segalman 2000); probe ASD of the relative displacement and absolute acceleration.
"""
from __future__ import annotations

import numpy as np

G0 = 9.80665
MAX_SPECTRUM_POINTS = 2000
BAND_POINTS = 41                 # grid points across ±6 half-power bandwidths of each resonance
BASE_GRID = 400


class BaseExcitationError(ValueError):
    pass


def direction(base: dict | None) -> np.ndarray:
    d = np.asarray((base or {}).get('direction') or [0, 0, 0], float).ravel()
    if d.shape != (3,) or not np.all(np.isfinite(d)) or np.linalg.norm(d) == 0:
        raise BaseExcitationError('Excitación de base: hace falta una dirección (x, y, z) no nula.')
    return d / np.linalg.norm(d)


def influence(red, d: np.ndarray) -> np.ndarray:
    """Rigid translation along d on the extended vector (solid 3N + 6 per reference point)."""
    r = np.zeros(red.n_ext)
    r[:red.N3] = np.tile(d, red.N3 // 3)
    for k in range(len(red.ref_points)):
        b = red.N3 + 6 * k
        r[b:b + 3] = d
    return r


def _Mext(red):
    import scipy.sparse as sp
    M = red.Mext
    if M.shape[0] != red.n_ext:
        M = sp.block_diag((M, sp.csr_matrix((red.n_ext - M.shape[0],) * 2))).tocsr()
    return M


def base_force(red, d: np.ndarray) -> tuple[np.ndarray, float]:
    """(Fb reduced per unit base acceleration, m_d = rᵀ M r = mass moving along d)."""
    r = influence(red, d)
    Mr = _Mext(red) @ r
    return -np.asarray(red.T.T @ Mr).ravel(), float(r @ Mr)


def require_supported(lam: np.ndarray):
    if np.any(lam <= 0):
        raise BaseExcitationError('Hay modos de sólido rígido: la excitación de base necesita la estructura apoyada '
                                  '(los apoyos son la base que se mueve).')


# ── response spectrum ────────────────────────────────────────────────────────

def spectrum_table(sp_: dict) -> tuple[np.ndarray, np.ndarray, str]:
    pts = np.asarray((sp_ or {}).get('points') or [], float)
    absc = (sp_ or {}).get('abscissa') or 'period'
    if absc not in ('period', 'frequency'):
        raise BaseExcitationError('Espectro: la abscisa es «period» (s) o «frequency» (Hz).')
    if pts.ndim != 2 or pts.shape[1] != 2 or not 2 <= len(pts) <= MAX_SPECTRUM_POINTS:
        raise BaseExcitationError('Espectro de respuesta: tabla de pares (abscisa, S_a) con al menos 2 puntos.')
    if np.any(np.diff(pts[:, 0]) <= 0) or pts[0, 0] < 0 or np.any(pts[:, 1] < 0):
        raise BaseExcitationError('Espectro de respuesta: abscisas crecientes ≥ 0 y aceleraciones S_a ≥ 0.')
    return pts[:, 0], pts[:, 1], absc


def spectral_accel(sp_: dict, f: np.ndarray) -> tuple[np.ndarray, list[int], float]:
    """S_a at the modal frequencies (linear in the table abscissa, clamped outside), the modes outside the table and
    the zero-period acceleration (S_a at the highest frequency of the table)."""
    x, y, absc = spectrum_table(sp_)
    q = 1.0 / f if absc == 'period' else f
    out = [i for i, v in enumerate(q) if v < x[0] - 1e-12 or v > x[-1] + 1e-12]
    zpa = float(y[0] if absc == 'period' else y[-1])
    return np.interp(q, x, y), out, zpa


def cqc_rho(w: np.ndarray, z: np.ndarray) -> np.ndarray:
    """Der Kiureghian's correlation coefficients (ρ_ii = 1; ζ = 0 → identity)."""
    wi, wj = w[:, None], w[None, :]
    zi, zj = z[:, None], z[None, :]
    r = wj / wi
    num = 8 * np.sqrt(zi * zj) * (zi + r * zj) * r ** 1.5
    den = (1 - r ** 2) ** 2 + 4 * zi * zj * r * (1 + r ** 2) + 4 * (zi ** 2 + zj ** 2) * r ** 2
    rho = np.divide(num, den, out=np.zeros_like(num), where=den > 0)
    np.fill_diagonal(rho, 1.0)
    return rho


def combine(R: np.ndarray, rho: np.ndarray | None) -> np.ndarray:
    """R (k modes, nq) → combined peak (nq,): SRSS (rho None) or CQC, with the sign of the dominant mode."""
    if rho is None:
        mag = np.sqrt((R ** 2).sum(0))
    else:
        mag = np.sqrt(np.maximum(np.einsum('iq,ij,jq->q', R, rho, R), 0.0))
    if not len(R):
        return mag
    dom = R[np.abs(R).argmax(0), np.arange(R.shape[1])]
    return np.where(dom < 0, -mag, mag)


# ── random vibration ─────────────────────────────────────────────────────────

def psd_table(psd: dict) -> tuple[np.ndarray, np.ndarray]:
    pts = np.asarray((psd or {}).get('points') or [], float)
    if pts.ndim != 2 or pts.shape[1] != 2 or not 2 <= len(pts) <= MAX_SPECTRUM_POINTS:
        raise BaseExcitationError('PSD: tabla de pares (f [Hz], G) con al menos 2 puntos.')
    if pts[0, 0] <= 0 or np.any(np.diff(pts[:, 0]) <= 0) or np.any(pts[:, 1] < 0) or not np.any(pts[:, 1] > 0):
        raise BaseExcitationError('PSD: frecuencias crecientes > 0 y densidades G ≥ 0 (alguna > 0).')
    return pts[:, 0], pts[:, 1]


def psd_eval(f_t: np.ndarray, g_t: np.ndarray, f: np.ndarray) -> np.ndarray:
    """Log-log interpolation between the table points (straight lines in dB/octave), 0 outside the table; a zero
    density at an end of a segment → linear on that segment."""
    out = np.zeros_like(f, dtype=float)
    inside = (f >= f_t[0]) & (f <= f_t[-1])
    fi = f[inside]
    k = np.clip(np.searchsorted(f_t, fi, side='right') - 1, 0, len(f_t) - 2)
    f0, f1, g0, g1 = f_t[k], f_t[k + 1], g_t[k], g_t[k + 1]
    t = (fi - f0) / (f1 - f0)
    pos = (g0 > 0) & (g1 > 0)
    with np.errstate(divide='ignore', invalid='ignore'):
        s = np.where(pos, np.log(np.where(pos, g1, 1) / np.where(pos, g0, 1)) / np.log(f1 / f0), 0.0)
        loglog = g0 * (fi / f0) ** s
    out[inside] = np.where(pos, loglog, g0 + t * (g1 - g0))
    return out


def psd_grid(f_t: np.ndarray, f_modes: np.ndarray, zeta: np.ndarray) -> np.ndarray:
    g = [np.geomspace(f_t[0], f_t[-1], BASE_GRID), f_t]
    for f, z in zip(f_modes, zeta):
        bw = max(float(z), 1e-4) * f
        band = f + bw * np.linspace(-6, 6, BAND_POINTS)
        g.append(band[(band >= f_t[0]) & (band <= f_t[-1])])
    return np.unique(np.concatenate(g))


def modal_frf(lam: np.ndarray, c: np.ndarray, gamma: np.ndarray, f: np.ndarray) -> np.ndarray:
    """Relative modal coordinates per unit base acceleration: q_i(ω) = −Γ_i / (λ_i − ω² + i c_i ω) → (k, nf)."""
    w = 2 * np.pi * f
    return -gamma[:, None] / (lam[:, None] - w[None, :] ** 2 + 1j * c[:, None] * w[None, :])


def covariance(Hq: np.ndarray, G: np.ndarray, f: np.ndarray) -> np.ndarray:
    """C_ij = ∫ G Re(q_i q_j*) df (trapezoid)."""
    wts = np.zeros_like(f)
    df = np.diff(f)
    wts[:-1] += df / 2
    wts[1:] += df / 2
    A = Hq * np.sqrt(G * wts)[None, :]
    return np.real(A @ A.conj().T)


def rms(R: np.ndarray, C: np.ndarray) -> np.ndarray:
    """R (k, nq) modal values per unit modal coordinate → RMS of each quantity."""
    return np.sqrt(np.maximum(np.einsum('iq,ij,jq->q', R, C, R), 0.0))


# von Mises quadratic form in tet_batch's Voigt order (xx yy zz xy yz xz)
QVM = np.zeros((6, 6))
QVM[:3, :3] = [[1, -0.5, -0.5], [-0.5, 1, -0.5], [-0.5, -0.5, 1]]
QVM[3:, 3:] = 3 * np.eye(3)


def vm_rms(S: np.ndarray, C: np.ndarray) -> np.ndarray:
    """S (k, N, 6) modal nodal stresses → exact RMS of von Mises per node, √tr(Q Σ_s)."""
    A = np.einsum('ij,jnb->inb', C, S)                    # (k, N, 6)
    cov = np.einsum('ina,inb->nab', S, A)                 # (N, 6, 6)
    return np.sqrt(np.maximum(np.einsum('nab,ab->n', cov, QVM), 0.0))


def vm_quadratic(s: np.ndarray) -> np.ndarray:
    """σvM from components through the same quadratic form (check)."""
    return np.sqrt(np.maximum(np.einsum('na,ab,nb->n', s, QVM, s), 0.0))


def spectral_moments(asd: np.ndarray, f: np.ndarray) -> dict:
    """m0, m2, m4 of a one-sided ASD (per Hz) → RMS, zero up-crossing rate ν0⁺ and peak rate (Rice)."""
    w2 = (2 * np.pi * f) ** 2
    m0 = float(np.trapezoid(asd, f)) if hasattr(np, 'trapezoid') else float(np.trapz(asd, f))
    tr = np.trapezoid if hasattr(np, 'trapezoid') else np.trapz
    m2 = float(tr(asd * w2, f))
    m4 = float(tr(asd * w2 ** 2, f))
    return {'rms': float(np.sqrt(max(m0, 0))),
            'nu0_hz': float(np.sqrt(m2 / m0) / (2 * np.pi)) if m0 > 0 else None,
            'peak_rate_hz': float(np.sqrt(m4 / m2) / (2 * np.pi)) if m2 > 0 else None}
