"""Failure criteria other than von Mises (DB-free): Tresca, maximum principal stress, Coulomb–Mohr, fatigue.

Every criterion maps the nodal stress state to an **equivalent stress** σ_eq [Pa] and a **limit** [Pa] so that the
safety factor is n = limit / σ_eq everywhere (hot spots, dashboard, targets keep working on σ_eq like on σvM):

- ``von_mises``     σvM vs σy (or the declared allowable).
- ``tresca``        σ1 − σ3 vs σy (maximum shear, ductile; ≤ 15.5 % more conservative than von Mises).
- ``max_principal`` Rankine (brittle): utilisation max(σ1⁺/σut, −σ3⁻/σuc) → σ_eq = σut · utilisation vs σut.
- ``coulomb_mohr``  brittle Coulomb–Mohr: σ1⁺/σut − σ3⁻/σuc (σ1 ≥ σ2 ≥ σ3, ⁺ / ⁻ = positive / negative part).
- ``fatigue``       constant-amplitude cycle between R·load and load (proportional): amplitude σa = |1 − R|/2 · σvM,
                    mean σm = (1 + R)/2 · signed σvM (sign of the first invariant); mean-stress line goodman |
                    gerber | soderberg | asme (elliptic) scaled proportionally (n·σa, n·σm on the line), Se from the
                    specimen endurance limit Se' × Marin factors (surface ka = a·Su^b, size kb, load kc,
                    temperature kd, reliability ke); Se' = 0.5 Su (≤ 1400 MPa, else 700 MPa) for steels / cast iron
                    when not given. σ_eq = Se / n vs Se; life from the S–N line through (10³, f·Su) and (10⁶, Se)
                    (Basquin; infinite below Se) with the Goodman fully-reversed equivalent σar = σa / (1 − σm/Su).
                    First-cycle yield (Langer) n_y = Sy / σmax is reported as well.
- ``fatigue`` on a random-vibration run: **Dirlik** on the von Mises stress PSD (Preumont–Pitoiset equivalent,
                    moments m0 m1 m2 m4 per node stored by the run), Basquin S–N continued below Se (no
                    endurance limit under random loading, Miner), exposure ``duration_h`` → damage D, life, and
                    the stress factor n = D^(−1/k) that makes D = 1 (σ_eq = Se / n).
"""
from __future__ import annotations

import math

import numpy as np
from scipy.special import gammaln

from app.design.services.post.data import PostError

CRITERIA = ('von_mises', 'tresca', 'max_principal', 'coulomb_mohr', 'fatigue')
LABELS = {'von_mises': 'von Mises', 'tresca': 'Tresca (cortante máximo)', 'max_principal': 'Tensión principal máxima',
          'coulomb_mohr': 'Coulomb–Mohr (frágil)', 'fatigue': 'Fatiga'}
MEAN_METHODS = ('goodman', 'gerber', 'soderberg', 'asme')
SURFACE = {'polished': (1.0, 0.0), 'ground': (1.58, -0.085), 'machined': (4.51, -0.265), 'cold_drawn': (4.51, -0.265),
           'hot_rolled': (57.7, -0.718), 'forged': (272.0, -0.995)}            # Shigley, Su in MPa
LOAD_KC = {'bending': 1.0, 'axial': 0.85, 'torsion': 0.59}
RELIABILITY_KE = {50: 1.0, 90: 0.897, 95: 0.868, 99: 0.814, 99.9: 0.753, 99.99: 0.702, 99.999: 0.659}
FERROUS = ('steel', 'stainless', 'cast_iron')
N_LOW, N_E = 1e3, 1e6                                   # S–N knee points (cycles)


class FailureError(PostError):
    pass


# ── stress invariants ─────────────────────────────────────────────────────────

def tensors(s: np.ndarray) -> np.ndarray:
    """Voigt (xx yy zz xy yz xz) → (N, 3, 3)."""
    s = np.asarray(s, float)
    T = np.empty((len(s), 3, 3))
    T[:, 0, 0], T[:, 1, 1], T[:, 2, 2] = s[:, 0], s[:, 1], s[:, 2]
    T[:, 0, 1] = T[:, 1, 0] = s[:, 3]
    T[:, 1, 2] = T[:, 2, 1] = s[:, 4]
    T[:, 0, 2] = T[:, 2, 0] = s[:, 5]
    return T


def principal(s: np.ndarray) -> np.ndarray:
    """Principal stresses σ1 ≥ σ2 ≥ σ3 per row."""
    return np.linalg.eigvalsh(tensors(s))[:, ::-1]


def von_mises(s: np.ndarray) -> np.ndarray:
    s = np.asarray(s, float)
    a, b, c = s[:, 0], s[:, 1], s[:, 2]
    return np.sqrt(np.maximum(0.5 * ((a - b) ** 2 + (b - c) ** 2 + (c - a) ** 2)
                              + 3 * (s[:, 3] ** 2 + s[:, 4] ** 2 + s[:, 5] ** 2), 0.0))


def signed_von_mises(s: np.ndarray) -> np.ndarray:
    tr = np.asarray(s, float)[:, :3].sum(1)
    return np.where(tr < 0, -1.0, 1.0) * von_mises(s)


# ── settings ──────────────────────────────────────────────────────────────────

def _f(v):
    try:
        return None if v is None or v == '' else float(v)
    except (TypeError, ValueError):
        return None


def marin(su: float, settings: dict) -> dict:
    surf = settings.get('surface') or 'machined'
    if surf not in SURFACE:
        raise FailureError(f'Acabado superficial «{surf}» desconocido ({" | ".join(SURFACE)}).')
    a, b = SURFACE[surf]
    ka = min(1.0, a * (su / 1e6) ** b) if b else 1.0
    load = settings.get('load') or 'bending'
    if load not in LOAD_KC:
        raise FailureError(f'Tipo de carga de fatiga «{load}» desconocido (bending | axial | torsion).')
    rel = _f(settings.get('reliability')) or 50.0
    keys = sorted(RELIABILITY_KE)
    ke = float(np.interp(rel, keys, [RELIABILITY_KE[k] for k in keys]))
    kb = _f(settings.get('kb')) or 1.0
    kd = _f(settings.get('kd')) or 1.0
    return {'ka': ka, 'kb': kb, 'kc': LOAD_KC[load], 'kd': kd, 'ke': ke, 'surface': surf, 'load': load,
            'reliability': rel, 'product': ka * kb * LOAD_KC[load] * kd * ke}


def endurance(strength: dict, settings: dict, family: str | None) -> dict:
    """Corrected endurance limit Se [Pa] (Marin) from Se' (given or estimated for ferrous materials)."""
    su = strength.get('su')
    if not su:
        raise FailureError('La fatiga necesita la resistencia a tracción σu del material (asígnalo desde la '
                           'biblioteca o indícalo en el nodo RESULT).')
    se_prime = _f(settings.get('se_prime'))
    estimated = se_prime is None
    if estimated:
        if family not in FERROUS:
            raise FailureError('Sin límite de fatiga Se\' del material: la estimación 0.5·σu solo vale para aceros '
                               f'y fundiciones (material {family or "sin familia"}); indica Se\' en el nodo RESULT.')
        se_prime = 0.5 * su if su <= 1400e6 else 700e6
    m = marin(su, settings)
    return {'se_prime': se_prime, 'se': se_prime * m['product'], 'estimated': estimated, 'marin': m}


# ── criteria ──────────────────────────────────────────────────────────────────

def static_criterion(s: np.ndarray, criterion: str, strength: dict) -> dict:
    """σ_eq [Pa] and limit [Pa] for the static criteria."""
    if criterion == 'von_mises':
        lim = strength.get('sy')
        if not lim:
            raise FailureError('von Mises necesita σy (o la σ admisible del estudio).')
        return {'eq': von_mises(s), 'limit': lim, 'limit_label': strength.get('sy_label') or 'σy'}
    p = principal(s)
    if criterion == 'tresca':
        lim = strength.get('sy')
        if not lim:
            raise FailureError('Tresca necesita σy (o la σ admisible del estudio).')
        return {'eq': p[:, 0] - p[:, 2], 'limit': lim, 'limit_label': strength.get('sy_label') or 'σy',
                'principal': p}
    sut = strength.get('su')
    if not sut:
        raise FailureError(f'{LABELS[criterion]} necesita la resistencia a tracción σut del material.')
    suc = strength.get('sc')
    s1, s3 = np.maximum(p[:, 0], 0.0), np.minimum(p[:, 2], 0.0)
    if criterion == 'max_principal':
        util = s1 / sut if not suc else np.maximum(s1 / sut, -s3 / suc)
    elif criterion == 'coulomb_mohr':
        if not suc:
            raise FailureError('Coulomb–Mohr necesita la resistencia a compresión σuc del material.')
        util = s1 / sut - s3 / suc
    else:
        raise FailureError(f'Criterio «{criterion}» desconocido ({" | ".join(CRITERIA)}).')
    return {'eq': sut * util, 'limit': sut, 'limit_label': 'σut', 'principal': p}


def mean_stress_factor(sa: np.ndarray, sm: np.ndarray, se: float, su: float, sy: float | None,
                       method: str) -> np.ndarray:
    """Proportional safety factor n on the mean-stress line (σm ≤ 0 → Se / σa: a compressive mean is not credited)."""
    sa = np.asarray(sa, float)
    smp = np.maximum(np.asarray(sm, float), 0.0)
    with np.errstate(divide='ignore', invalid='ignore'):
        if method == 'goodman':
            inv = sa / se + smp / su
        elif method == 'soderberg':
            if not sy:
                raise FailureError('Soderberg necesita σy.')
            inv = sa / se + smp / sy
        elif method == 'asme':
            if not sy:
                raise FailureError('La elipse ASME necesita σy.')
            inv = np.sqrt((sa / se) ** 2 + (smp / sy) ** 2)
        elif method == 'gerber':                 # n σa/Se + (n σm/Su)² = 1
            n = np.full(sa.shape, np.inf)
            both = (sa > 0) & (smp > 0)
            only_a = (sa > 0) & ~both
            only_m = (smp > 0) & ~both
            A, M = sa[both], smp[both]
            n[both] = (su ** 2 / (2 * M ** 2)) * (A / se) * (-1 + np.sqrt(1 + (2 * M * se / (su * A)) ** 2))
            n[only_a] = se / sa[only_a]
            n[only_m] = su / smp[only_m]
            return n
        else:
            raise FailureError(f'Línea de tensión media «{method}» desconocida ({" | ".join(MEAN_METHODS)}).')
        return np.where(inv > 0, 1.0 / inv, np.inf)


def sn_life(sar: np.ndarray, se: float, su: float, f: float = 0.9, endurance_limit: bool = True) -> np.ndarray:
    """Cycles to failure on the Basquin line through (10³, f·Su) and (10⁶, Se); ∞ below Se if endurance_limit."""
    sar = np.asarray(sar, float)
    b = -math.log10(f * su / se) / math.log10(N_E / N_LOW)          # Sa = a N^b
    a = (f * su) / N_LOW ** b
    with np.errstate(divide='ignore'):
        N = np.where(sar > 0, (np.where(sar > 0, sar, 1.0) / a) ** (1.0 / b), np.inf)
    if endurance_limit:
        N = np.where(sar <= se, np.inf, N)
    return np.minimum(N, np.inf)


def fatigue_cycle(s: np.ndarray, strength: dict, settings: dict, family: str | None) -> dict:
    su, sy = strength.get('su'), strength.get('sy_material') or strength.get('sy')
    en = endurance(strength, settings, family)
    se = en['se']
    R = _f(settings.get('R'))
    R = 0.0 if R is None else R
    if not -1e9 < R <= 1.0:
        raise FailureError('La relación de carga R = mín/máx debe ser ≤ 1 (−1 = alternada pura, 0 = de 0 a máx).')
    method = settings.get('method') or 'goodman'
    svm = signed_von_mises(s)
    vm = np.abs(svm)
    sa = abs(1 - R) / 2 * vm
    sm = (1 + R) / 2 * svm
    n = mean_stress_factor(sa, sm, se, su, sy, method)
    sar = np.where(sm > 0, sa / np.maximum(1 - sm / su, 1e-12), sa)
    sar = np.where(sm >= su, np.inf, sar)
    life = sn_life(sar, se, su, _f(settings.get('f')) or 0.9)
    smax = np.maximum(np.abs(sa + sm), np.abs(sm - sa))
    ny = (sy / smax.max()) if sy and smax.max() > 0 else None
    with np.errstate(divide='ignore'):
        eq = np.where(np.isfinite(n), se / n, 0.0)
    return {'eq': eq, 'limit': se, 'limit_label': 'Se (corregido)', 'life': life, 'sa': sa, 'sm': sm,
            'fatigue': {'mode': 'cycle', 'R': R, 'method': method, 'endurance': en, 'yield_factor': ny,
                        'min_life_cycles': float(np.min(life)), 'infinite_life': bool(np.all(np.isinf(life)))}}


def dirlik(m: np.ndarray) -> dict:
    """Dirlik coefficients per row of moments [m0, m1, m2, m4] (Hz)."""
    m = np.asarray(m, float)
    m0, m1, m2, m4 = (np.maximum(m[:, i], 1e-300) for i in range(4))
    xm = m1 / m0 * np.sqrt(m2 / m4)
    g = m2 / np.sqrt(m0 * m4)
    D1 = 2 * (xm - g ** 2) / (1 + g ** 2)
    R = (g - xm - D1 ** 2) / (1 - g - D1 + D1 ** 2)
    D2 = (1 - g - D1 + D1 ** 2) / (1 - R)
    D3 = 1 - D1 - D2
    Q = 1.25 * (g - D3 - D2 * R) / D1
    return {'xm': xm, 'gamma': g, 'D1': D1, 'D2': D2, 'D3': D3, 'R': R, 'Q': Q, 'nu_p': np.sqrt(m4 / m2),
            'nu_0': np.sqrt(m2 / m0)}


def dirlik_damage_rate(m: np.ndarray, a: float, k: float) -> tuple[np.ndarray, dict]:
    """Miner damage per second with N(Sa) = (Sa / a)^(−k) (Sa = amplitude = range / 2 = √m0 · Z)."""
    c = dirlik(m)
    lg = lambda x: np.exp(np.minimum(x, 700.0))                    # noqa: E731
    ez = (c['D1'] * lg(k * np.log(np.abs(c['Q'])) + gammaln(1 + k))
          + lg(0.5 * k * np.log(2.0) + gammaln(1 + k / 2)) * (c['D2'] * np.abs(c['R']) ** k + c['D3']))
    rate = c['nu_p'] * (np.sqrt(np.maximum(m[:, 0], 0)) / a) ** k * ez
    return rate, c


def rayleigh_damage_rate(m: np.ndarray, a: float, k: float) -> np.ndarray:
    """Narrow-band reference: ν0 (√2 σ / a)^k Γ(1 + k/2)."""
    m0, m2 = m[:, 0], m[:, 2]
    return np.sqrt(m2 / np.maximum(m0, 1e-300)) * (np.sqrt(2 * m0) / a) ** k * np.exp(gammaln(1 + k / 2))


def fatigue_random(moments: np.ndarray, strength: dict, settings: dict, family: str | None) -> dict:
    su = strength.get('su')
    en = endurance(strength, settings, family)
    se, f = en['se'], _f(settings.get('f')) or 0.9
    T = (_f(settings.get('duration_h')) or 1.0) * 3600.0
    b = -math.log10(f * su / se) / math.log10(N_E / N_LOW)
    a = (f * su) / N_LOW ** b
    k = -1.0 / b
    rate, c = dirlik_damage_rate(moments, a, k)
    rate = np.where(moments[:, 0] > 0, rate, 0.0)
    D = rate * T
    with np.errstate(divide='ignore'):
        n = np.where(D > 0, D ** (-1.0 / k), np.inf)
        life_h = np.where(rate > 0, 1.0 / rate / 3600.0, np.inf)
        eq = np.where(np.isfinite(n), se / n, 0.0)
    i = int(np.argmax(D))
    return {'eq': eq, 'limit': se, 'limit_label': 'Se (corregido)', 'life_h': life_h, 'damage': D,
            'fatigue': {'mode': 'random', 'method': 'dirlik', 'endurance': en, 'duration_h': T / 3600.0,
                        'sn_exponent_k': k, 'max_damage': float(D[i]), 'min_life_h': float(life_h[i]),
                        'node': i, 'nu_p_hz': float(c['nu_p'][i]), 'gamma': float(c['gamma'][i]),
                        'rayleigh_damage': float(rayleigh_damage_rate(moments[i:i + 1], a, k)[0] * T)}}


def evaluate(criterion: str, strength: dict, settings: dict | None = None, *, stress: np.ndarray | None = None,
             moments: np.ndarray | None = None, family: str | None = None) -> dict:
    settings = settings or {}
    if criterion not in CRITERIA:
        raise FailureError(f'Criterio «{criterion}» desconocido ({" | ".join(CRITERIA)}).')
    if criterion == 'fatigue' and moments is not None:
        out = fatigue_random(np.asarray(moments, float), strength, settings, family)
    else:
        if stress is None:
            raise FailureError(f'El run no guarda el tensor de tensiones: el criterio {LABELS[criterion]} necesita '
                               'repetir el cálculo (los runs anteriores a esta versión solo guardan σvM).')
        out = (fatigue_cycle(stress, strength, settings, family) if criterion == 'fatigue'
               else static_criterion(stress, criterion, strength))
    out['criterion'] = criterion
    out['label'] = LABELS[criterion]
    return out
