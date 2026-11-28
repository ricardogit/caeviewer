"""Kernel side of the structural dynamics (FASE 11.1): spec['analysis'] → modal / harmonic / transient / buckling /
response spectrum / random vibration results; ``analysis.base`` {direction, accel m/s²} adds a base excitation to the
harmonic and transient analyses (relative formulation, fem/base_excitation.py).

The result carries the usual static keys (displacement / von Mises of the default step, so every consumer keeps
working) plus ``dynamic`` = {kind modes|frequency|time, values, labels, default_step, displacement [per step],
von_mises [per step]} → HDF5 ``fields/displacement/step_k`` (+ von_mises_nodal) with attrs dyn_kind / dyn_values →
``/surface?step=k``.
"""
from __future__ import annotations

import time

import numpy as np

from app.design.services.fem import base_excitation as be
from app.design.services.fem import buckling as bk
from app.design.services.fem import dynamics as dy
from app.design.services.fem import tet_batch as tb
from app.design.services.traceability.hasher import array_hash, mesh_hash

DYNAMIC_TYPES = ('modal', 'harmonic', 'transient', 'buckling', 'spectrum', 'random')
MAX_PROBE_ROWS = 2000


def analysis_type(spec: dict) -> str | None:
    t = (spec.get('analysis') or {}).get('type')
    return t if t in DYNAMIC_TYPES else None


def _vm(mesh, D, u):
    _, s = tb.nodal_stress(mesh.nodes, mesh.elements, u, D)
    return tb.von_mises_v(s)


def _probes(mesh, pts):
    from app.design.services.fem.transport import locate
    if not pts:
        return [], None
    P = np.asarray(pts, float).reshape(-1, 3)
    locs = locate(mesh, P)
    rows, cols, vals = [], [], []
    for i, lc in enumerate(locs):
        N = tb.shape(mesh.element_type, lc['nat'])
        for a, nd in enumerate(mesh.elements[lc['element']]):
            for c in range(3):
                rows.append(3 * i + c)
                cols.append(3 * int(nd) + c)
                vals.append(N[a])
    import scipy.sparse as sp
    Pm = sp.csr_matrix((vals, (rows, cols)), shape=(3 * len(P), 3 * mesh.n_nodes))
    info = [{'point_m': P[i].tolist(), 'inside': lc['inside'], 'distance_m': lc['distance_m']}
            for i, lc in enumerate(locs)]
    return info, Pm


def run(kernel, mesh, mesh_meta, D, mat_spec, spec, K, F, bcs, ref_bcs, ref_loads, load_info, tier,
        emit, t_start) -> dict:
    a = dict(spec.get('analysis') or {})
    kind = a['type']
    if mat_spec.get('type', 'linear_elastic_isotropic') not in ('linear_elastic_isotropic',
                                                                 'linear_elastic_orthotropic'):
        raise dy.DynamicsError('El análisis dinámico necesita un material elástico lineal (isótropo u ortótropo).')
    rho = float(mat_spec.get('rho') or 0)
    if kind == 'buckling':                                # no mass: K and the geometric stiffness only
        import scipy.sparse as sp
        M = sp.csr_matrix((3 * mesh.n_nodes,) * 2)
    else:
        if rho <= 0:
            raise dy.DynamicsError('El análisis dinámico necesita la densidad ρ > 0 del material.')
        emit(30, 'matriz de masa consistente')
        M = dy.mass_matrix(mesh, rho)
    red = dy.Reduced(mesh, spec, K, M, F, bcs, ref_bcs, ref_loads, mat_spec)
    N3 = red.N3
    warnings = [w for w in red.warnings if not (kind == 'buckling' and 'dinámica' in w)]
    emit(35, f'{red.n:,} GDL libres')
    if kind == 'buckling':
        out = _buckling(mesh, D, red, a, F, emit, warnings)
    elif kind == 'modal':
        out = (_prestressed_modal if a.get('prestress') else _modal)(mesh, D, red, a, emit, warnings)
    elif kind in ('spectrum', 'random'):
        out = (_spectrum if kind == 'spectrum' else _random)(mesh, D, red, a, emit, warnings)
    else:
        if not np.any(red.Fr) and not a.get('base'):
            raise dy.DynamicsError('El análisis armónico / transitorio necesita cargas o una excitación de base '
                                   '(amplitud de la excitación).')
        out = (_harmonic if kind == 'harmonic' else _transient)(mesh, D, red, a, emit, warnings)
    dyn = out['dynamic']
    k0 = dyn['default_step']
    u0 = dyn['displacement'][k0]
    res = kernel._postprocess(mesh, D, u0.ravel(), {'method': out['method'], 'converged': True}, t_start)
    if out.get('combined_vm'):              # spectrum / random: σvM is combined from the modal stresses, not B·u
        vm = np.asarray(dyn['von_mises'][k0], float)
        el = vm[mesh.elements[:, :4]].max(1)
        res['von_mises_nodal'], res['von_mises_elemental'] = vm.tolist(), el.tolist()
        res['summary'].update({'max_von_mises_pa': float(vm.max()), 'max_von_mises_mpa': round(float(vm.max()) / 1e6, 4),
                               'max_von_mises_nodal_mpa': round(float(vm.max()) / 1e6, 4)})
    res.pop('stress_nodal', None)           # the static pre-state tensor is not the dynamic result
    if out.get('vm_psd_moments') is not None:
        res['vm_psd_moments'] = out['vm_psd_moments']
    res['mesh'] = mesh
    res['dynamic'] = dyn
    s = res['summary']
    s.update(out['summary'])
    s.update({'analysis': kind, 'element_type': mesh.element_type, 'tier': tier, 'loads': load_info,
              'n_constrained_dofs': int(N3 + (red.n_ext - N3) - red.n),
              'mesh_hash': mesh_hash(mesh.nodes, mesh.elements), 'result_hash': out['result_hash'],
              'converged': True})
    if red.csys is not None:
        s['connections'] = {'n_bodies': int(red.csys.n_bodies),
                            'connectors': [{k: v for k, v in c.items() if k not in ('dofs', 'K', 'local', 'T')}
                                           for c in red.csys.info['connectors']]}
    if warnings:
        s.setdefault('warnings', []).extend(warnings)
    if mesh_meta:
        s['mesh'] = {k: v for k, v in mesh_meta.items() if k not in ('attempts', 'bridge')}
    s['wall_time_s'] = round(time.perf_counter() - t_start, 3)
    return res


# ── modal ────────────────────────────────────────────────────────────────────

def _shapes(mesh, D, U, N3, emit):
    """Mode shapes (columns of the extended U) → displacements normalised to max |u| = 1 mm (largest component
    positive), their σvM and the scale factors."""
    disp, vms, scales = [], [], []
    k = U.shape[1]
    for i in range(k):
        u = U[:N3, i]
        um = np.abs(u).reshape(-1, 3)
        peak = float(np.linalg.norm(um, axis=1).max()) or 1.0
        u = u / peak * 1e-3                               # shape normalised to max |u| = 1 mm
        j = int(np.argmax(np.abs(u)))
        if u[j] < 0:                                      # deterministic sign: largest component positive
            u = -u
        disp.append(u.reshape(-1, 3))
        vms.append(_vm(mesh, D, u))
        scales.append(1e-3 / peak)
        if i % 5 == 0:
            emit(80 + int(15 * i / k), f'tensiones del modo {i + 1}')
    return disp, vms, scales


def _prestressed_modal(mesh, D, red, a, emit, warnings):
    """(K + f K_G(σ₀)) φ = ω² M φ, σ₀ = the static state of the study's loads (buckling.py)."""
    emit(40, 'estado estático previo (pretensado)')
    pre = bk.prestate(red, mesh, D)
    f = float(a.get('prestress_factor') if a.get('prestress_factor') not in (None, '') else 1.0)
    red.Kr = (red.Kr + f * pre['KGq']).tocsr()
    out = _modal(mesh, D, red, a, emit, warnings)
    lam = out['_lam']
    if len(lam) and lam[0] < 0:                          # rigid modes were set to exactly 0 by dy.eigen
        raise dy.DynamicsError(f'Con el pretensado × {f:g} la estructura está por encima de su carga de pandeo '
                               '(rigidez negativa): calcula el pandeo o reduce el factor.')
    out['summary']['modal']['prestress'] = {'factor': f, 'max_u_mm': pre['max_u_mm'] * abs(f),
                                            'max_vm_mpa': pre['max_vm_mpa'] * abs(f)}
    return out


def _buckling(mesh, D, red, a, F, emit, warnings):
    n_modes = int(a.get('n_modes') or 4)
    if n_modes > bk.MAX_BUCKLING_MODES:
        raise dy.DynamicsError(f'Como máximo {bk.MAX_BUCKLING_MODES} modos de pandeo.')
    emit(40, 'estado estático previo')
    pre = bk.prestate(red, mesh, D)
    emit(55, 'rigidez geométrica')
    lam, Phi, info = bk.buckling_eigen(red.Kr, pre['KGq'], n_modes, progress=lambda m: emit(75, m))
    U = red.expand(Phi)
    disp, vms, scales = _shapes(mesh, D, U, red.N3, emit)
    applied = np.asarray(F)[:red.N3].reshape(-1, 3).sum(0)
    fa = float(np.linalg.norm(applied))
    modes = [{'n': i + 1, 'load_factor': float(x), 'critical_force_N': float(x * fa) if fa > 0 else None,
              'shape_scale': scales[i]} for i, x in enumerate(lam)]
    rev = info.get('reversed_first_factor')
    if rev and lam[0] > 100 * rev:
        warnings.append(f'Las cargas apenas comprimen en este sentido: λ₁ = {lam[0]:.3g} sale de compresiones locales '
                        f'(apoyos, concentraciones). Con la carga invertida el pandeo llega a λ = {rev:.3g}.')
    if lam[0] < 1:
        warnings.append(f'Factor de pandeo λ₁ = {lam[0]:.3g} < 1: las cargas del estudio superan la carga crítica.')
    summary = {'buckling': {
        'load_factors': lam.tolist(), 'modes': modes, 'applied_force_N': applied.tolist(),
        'applied_force_magnitude_N': fa, 'prestate': {k: pre[k] for k in ('max_u_mm', 'max_vm_mpa')},
        'eigen': info,
        'note': 'Pandeo lineal (autovalores): carga crítica = λ × cargas del estudio; sin imperfecciones ni no '
                'linealidad previa. Formas normalizadas a |u| máx = 1 mm (amplitud arbitraria).'}}
    labels = [f'Modo {i + 1} · λ = {x:.4g}' for i, x in enumerate(lam)]
    return {'method': f"buckling_{info['method']}", 'summary': summary,
            'result_hash': array_hash(np.concatenate([lam, np.abs(U).ravel()])),
            'dynamic': {'kind': 'buckling', 'values': lam.tolist(), 'labels': labels, 'default_step': 0,
                        'displacement': disp, 'von_mises': vms, 'unit': '×', 'normalised': True}}


def _modal(mesh, D, red, a, emit, warnings):
    n_modes = int(a.get('n_modes') or 10)
    if n_modes > dy.MAX_MODES:
        raise dy.DynamicsError(f'Como máximo {dy.MAX_MODES} modos.')
    shift = a.get('shift_hz')
    lam, Phi, info = dy.eigen(red, n_modes, float(shift) if shift else None,
                              progress=lambda m: emit(70, m))
    tab = dy.modal_table(red, lam, Phi)
    U = red.expand(Phi)
    disp, vms, scales = _shapes(mesh, D, U, red.N3, emit)
    for i, sc in enumerate(scales):
        tab['modes'][i]['shape_scale'] = sc               # max|u| (m) per unit of the mass-normalised mode
    if tab['n_rigid']:
        warnings.append(f'{tab["n_rigid"]} modo(s) de sólido rígido (frecuencia 0): el modelo no está '
                        'completamente apoyado.')
    elastic = [m for m in tab['modes'] if not m['rigid']]
    default = elastic[0]['n'] - 1 if elastic else 0
    labels = [f"Modo {m['n']} · {m['f_hz']:.4g} Hz" + (' (rígido)' if m['rigid'] else '') for m in tab['modes']]
    summary = {'modal': {**tab, 'eigen': info, 'frequencies_hz': [m['f_hz'] for m in tab['modes']],
                         'normalisation': 'max |u| = 1 mm (amplitud arbitraria; tensiones relativas)'}}
    return {'method': info['method'], 'summary': summary, '_lam': lam,
            'result_hash': array_hash(np.concatenate([lam, np.abs(U).ravel()])),
            'dynamic': {'kind': 'modes', 'values': [m['f_hz'] for m in tab['modes']], 'labels': labels,
                        'default_step': default, 'displacement': disp, 'von_mises': vms,
                        'unit': 'Hz', 'normalised': True}}


# ── harmonic ─────────────────────────────────────────────────────────────────

def _pick_outputs(curve: np.ndarray, n_out: int, forced=()) -> list[int]:
    """Indices of the stored frequencies: the forced ones, the resonance peaks, then evenly spaced."""
    n = len(curve)
    if n <= n_out:
        return list(range(n))
    picks = set(forced)
    pk = [i for i in range(n) if (i == 0 or curve[i] >= curve[i - 1]) and (i == n - 1 or curve[i] >= curve[i + 1])]
    for i in sorted(pk, key=lambda i: -curve[i]):
        if len(picks) >= n_out // 2:
            break
        picks.add(i)
    for i in np.linspace(0, n - 1, max(0, n_out - len(picks))).round().astype(int):
        picks.add(int(i))
    return sorted(picks)[:max(n_out, len(forced))]


def _base(red, a):
    """analysis.base → {d, accel, Fb (per unit acceleration), m_d} or None."""
    b = a.get('base')
    if not b:
        return None
    d = be.direction(b)
    acc = float(b.get('accel') if b.get('accel') is not None else 1.0)
    if not np.isfinite(acc) or acc == 0:
        raise be.BaseExcitationError('Excitación de base: la aceleración debe ser ≠ 0.')
    Fb, m_d = be.base_force(red, d)
    return {'d': d, 'accel': acc, 'Fb': Fb, 'm_d': m_d}


def _base_summary(bs):
    return {'direction': bs['d'].tolist(), 'accel_m_s2': bs['accel'], 'accel_g': bs['accel'] / be.G0,
            'moving_mass_kg': bs['m_d'],
            'note': 'Desplazamientos y tensiones relativos a la base (los apoyos se mueven con ella).'}


def _harmonic(mesh, D, red, a, emit, warnings):
    emit(40, 'respuesta en frecuencia')
    bs = _base(red, a)
    Ftot = red.Fr + bs['Fb'] * bs['accel'] if bs else None
    h = dy.harmonic(red, a, progress=lambda j, n: emit(40 + int(40 * j / n), f'frecuencia {j + 1}/{n}'), F=Ftot)
    fs = h['freqs']
    w2 = (2 * np.pi * fs) ** 2
    U = red.expand(h['Q'])[:red.N3]                       # complex (3N, nf)
    amp_nodes = np.sqrt((np.abs(U) ** 2).reshape(-1, 3, len(fs)).sum(1))          # (N, nf)
    curve = amp_nodes.max(0)
    probes, Pm = _probes(mesh, a.get('probes'))
    frf = []
    if Pm is not None:
        Up = Pm @ U                                       # (3P, nf)
        for i, p in enumerate(probes):
            blk = Up[3 * i:3 * i + 3]
            row = {**p, 'amplitude_mm': (np.abs(blk) * 1e3).T.tolist(),
                   'phase_deg': np.degrees(np.angle(blk)).T.tolist(),
                   'magnitude_mm': (np.sqrt((np.abs(blk) ** 2).sum(0)) * 1e3).tolist()}
            if bs:                                        # absolute acceleration = −ω² u_rel + a_g d
                acc = -w2[None, :] * blk + bs['accel'] * bs['d'][:, None]
                mag = np.sqrt((np.abs(acc) ** 2).sum(0))
                row.update({'abs_accel_m_s2': mag.tolist(), 'transmissibility': (mag / abs(bs['accel'])).tolist()})
            frf.append(row)
    forced = [int(np.argmin(np.abs(fs - float(x)))) for x in a.get('output_freqs') or []]
    n_out = min(int(a.get('n_output') or 30), dy.MAX_OUTPUT)
    outs = _pick_outputs(curve, n_out, forced)
    disp, vms = [], []
    for j in outs:
        u = dy.peak_phase(U[:, j])
        disp.append(u.reshape(-1, 3))
        vms.append(_vm(mesh, D, u))
    peaks = [{'f_hz': float(fs[i]), 'max_u_mm': float(curve[i] * 1e3)} for i in range(len(fs))
             if 0 < i < len(fs) - 1 and curve[i] >= curve[i - 1] and curve[i] >= curve[i + 1]]
    peaks = sorted(peaks, key=lambda p: -p['max_u_mm'])[:10]
    default = int(np.argmax(curve[outs]))
    if h.get('warning'):
        warnings.append(h['warning'])
    summary = {'harmonic': {
        'method': h['method'], 'damping': h['damping'], 'freqs_hz': fs.tolist(),
        'max_u_mm': (curve * 1e3).tolist(), 'peaks': peaks, 'probes': frf,
        'stored_freqs_hz': [float(fs[j]) for j in outs],
        **({'modes_hz': (np.sqrt(np.maximum(h['lam'], 0)) / (2 * np.pi)).tolist(), 'eigen': h['eigen'],
            'residual_correction': h['residual_correction']} if 'lam' in h else {}),
        'note': 'Campos = forma real en la fase de máxima amplitud; σvM de esa forma.'}}
    if bs:                                                # force at the base = inertia of the whole structure
        fbase = w2 * (bs['Fb'] @ h['Q']) + bs['m_d'] * bs['accel']
        summary['harmonic']['base'] = {**_base_summary(bs), 'base_force_N': np.abs(fbase).tolist()}
    labels = [f'{fs[j]:.4g} Hz' for j in outs]
    return {'method': f"harmonic_{h['method']}", 'summary': summary,
            'result_hash': array_hash(np.concatenate([np.abs(U).ravel(), fs])),
            'dynamic': {'kind': 'frequency', 'values': [float(fs[j]) for j in outs], 'labels': labels,
                        'default_step': default, 'displacement': disp, 'von_mises': vms, 'unit': 'Hz'}}


# ── transient ────────────────────────────────────────────────────────────────

def _transient(mesh, D, red, a, emit, warnings):
    N3 = red.N3
    probes, Pm = _probes(mesh, a.get('probes'))
    t_end = float(a.get('t_end') or 0)
    n_steps = int(np.ceil(t_end / float(a['dt']) - 1e-9)) if a.get('dt') and t_end > 0 else int(a.get('n_steps') or 200)
    n_out = min(int(a.get('n_output') or 20), dy.MAX_OUTPUT)
    out_steps = set(np.linspace(0, n_steps, n_out + 1).round().astype(int).tolist())
    every = max(1, n_steps // MAX_PROBE_ROWS)
    rec = {'t': [], 'umax': [], 'probe': [], 'Ek': [], 'Es': [], 'pacc': [], 'fb': []}
    bs = _base(red, a)
    lf = dy.load_factor(a.get('load_time'))
    Ftot = red.Fr + bs['Fb'] * bs['accel'] if bs else None
    snaps = {}
    best = {'u': -1.0, 'k': 0, 'q': None, 't': 0.0}
    Kr, Mr = red.Kr, red.Mr

    def observe(k, t, q, v, acc):
        u = red.expand(q)[:N3]
        umax = float(np.linalg.norm(u.reshape(-1, 3), axis=1).max())
        if umax > best['u']:
            best.update(u=umax, k=k, q=q.copy(), t=t)
        if k in out_steps:
            snaps[k] = (t, q.copy())
        if k % every == 0 or k == n_steps:
            rec['t'].append(t)
            rec['umax'].append(umax * 1e3)
            rec['Ek'].append(0.5 * float(v @ (Mr @ v)))
            rec['Es'].append(0.5 * float(q @ (Kr @ q)))
            if Pm is not None:
                rec['probe'].append((Pm @ u * 1e3).tolist())
            if bs:
                ag = bs['accel'] * lf(t)
                rec['fb'].append(float(-(bs['Fb'] @ acc) + bs['m_d'] * ag))
                if Pm is not None:
                    pa = Pm @ red.expand(acc)[:N3] + np.tile(bs['d'] * ag, len(probes))
                    rec['pacc'].append(pa.tolist())

    info = dy.transient(red, a, observe, progress=lambda k, n, t: emit(40 + int(45 * k / n),
                                                                       f'paso {k}/{n}, t = {t:.4g} s'), F=Ftot)
    # static response to the full load: dynamic amplification
    from app.design.services.fem.dynamics import _lu, _pcg, DIRECT_MAX
    Fs = red.Fr if Ftot is None else Ftot
    q_st = _lu(Kr).solve(Fs) if red.n <= DIRECT_MAX else _pcg(Kr, Fs)
    u_st = float(np.linalg.norm(red.expand(q_st)[:N3].reshape(-1, 3), axis=1).max())
    if best['k'] not in snaps:
        snaps[best['k']] = (best['t'], best['q'])
    ks = sorted(snaps)
    disp, vms, times = [], [], []
    for k in ks:
        t, q = snaps[k]
        u = red.expand(q)[:N3]
        disp.append(u.reshape(-1, 3))
        vms.append(_vm(mesh, D, u))
        times.append(float(t))
    vmax_all = [float(v.max()) for v in vms]
    C = info.pop('C', None)
    summary = {'transient': {
        **info, 'damping': dy.damping_settings(a.get('damping')),
        'load_time': a.get('load_time') or {'type': 'step'},
        'curve': {'t': rec['t'], 'max_u_mm': rec['umax'], 'kinetic_J': rec['Ek'], 'strain_J': rec['Es']},
        'probes': [{**p, 'u_mm': [r[3 * i:3 * i + 3] for r in rec['probe']],
                    **({'abs_accel_m_s2': [r[3 * i:3 * i + 3] for r in rec['pacc']]} if rec['pacc'] else {})}
                   for i, p in enumerate(probes)],
        'max_u_mm': best['u'] * 1e3, 't_max_u_s': best['t'], 'static_u_mm': u_st * 1e3,
        'dynamic_amplification': best['u'] / u_st if u_st > 0 else None,
        'max_von_mises_mpa': max(vmax_all) / 1e6, 'output_times_s': times,
        'damped': C is not None}}
    if bs:
        fb = np.asarray(rec['fb'])
        summary['transient']['base'] = {**_base_summary(bs), 'base_force_N': rec['fb'],
                                        'max_base_force_N': float(np.abs(fb).max()) if len(fb) else 0.0}
    labels = [f't = {t:.4g} s' for t in times]
    return {'method': f"transient_{info['scheme']}", 'summary': summary,
            'result_hash': array_hash(np.concatenate([np.asarray(rec['umax']), disp[-1].ravel()])),
            'dynamic': {'kind': 'time', 'values': times, 'labels': labels,
                        'default_step': ks.index(best['k']), 'displacement': disp, 'von_mises': vms, 'unit': 's'}}



# ── response spectrum ────────────────────────────────────────────────────────

def _modal_base(red, a, emit, n_default):
    """Shared start of the spectrum / random analyses: modes, participation along the base direction, damping."""
    d = be.direction(a.get('base'))
    Fb, m_d = be.base_force(red, d)
    n_modes = int(a.get('n_modes') or n_default)
    if n_modes > dy.MAX_MODES:
        raise dy.DynamicsError(f'Como máximo {dy.MAX_MODES} modos.')
    lam, Phi, info = dy.eigen(red, n_modes, progress=lambda m: emit(55, m))
    be.require_supported(lam)
    w = np.sqrt(lam)
    gamma = -(Phi.T @ Fb)                                 # Γ_i = φ_iᵀ Tᵀ M r
    dmp = dy.damping_settings(a.get('damping') or {'zeta': 0.05})
    c = dy._modal_c(dmp, lam)
    zeta = c / (2 * w)
    frac = gamma ** 2 / m_d if m_d > 0 else np.zeros_like(gamma)
    return {'d': d, 'Fb': Fb, 'm_d': m_d, 'lam': lam, 'Phi': Phi, 'info': info, 'w': w, 'f': w / (2 * np.pi),
            'gamma': gamma, 'damping': dmp, 'c': c, 'zeta': zeta, 'frac': frac}


def _modal_stresses(mesh, D, U, emit, p0, p1):
    k = U.shape[1]
    S = np.zeros((k, mesh.n_nodes, 6))
    for i in range(k):
        _, s = tb.nodal_stress(mesh.nodes, mesh.elements, U[:, i], D)
        S[i] = s
        if i % 5 == 0:
            emit(p0 + int((p1 - p0) * i / k), f'tensiones del modo {i + 1}/{k}')
    return S


def _spectrum(mesh, D, red, a, emit, warnings):
    N3 = red.N3
    mb = _modal_base(red, a, emit, 20)
    lam, Phi, f, w, gamma = mb['lam'], mb['Phi'], mb['f'], mb['w'], mb['gamma']
    Sa, outside, zpa = be.spectral_accel(a.get('spectrum'), f)
    if outside:
        warnings.append(f'{len(outside)} modo(s) fuera de la tabla del espectro (modos '
                        f'{", ".join(str(i + 1) for i in outside[:6])}{"…" if len(outside) > 6 else ""}): se usa '
                        'el valor del extremo.')
    comb = a.get('combination') or 'cqc'
    if comb not in ('cqc', 'srss'):
        raise be.BaseExcitationError('Combinación modal «cqc» o «srss».')
    rho = be.cqc_rho(w, mb['zeta']) if comb == 'cqc' else None
    qpk = gamma * Sa / lam                                 # peak modal coordinates
    Uphi = red.expand(Phi)[:N3]
    U = Uphi * qpk[None, :]                                # (3N, k) peak contributions
    emit(65, 'tensiones modales')
    S = _modal_stresses(mesh, D, U, emit, 65, 88)
    k = len(lam)
    u_c = be.combine(U.T, rho)
    s_c = be.combine(S.reshape(k, -1), rho).reshape(-1, 6)
    V = gamma ** 2 * Sa                                    # modal base shears (along d)
    v_c = float(abs(be.combine(V[:, None], rho)[0]))
    msum = float(mb['frac'].sum())
    missing = {'applied': bool(a.get('missing_mass')), 'mass_fraction': max(0.0, 1.0 - msum)}
    if a.get('missing_mass'):                              # rigid response of the missing mass to the ZPA
        from app.design.services.fem.dynamics import DIRECT_MAX, _lu, _pcg
        pres = -mb['Fb'] - red.Mr @ (Phi @ gamma)          # Tᵀ M r − Σ M φ_i Γ_i
        qr = (_lu(red.Kr).solve(pres) if red.n <= DIRECT_MAX else _pcg(red.Kr, pres)) * zpa
        ur = red.expand(qr)[:N3]
        _, sr = tb.nodal_stress(mesh.nodes, mesh.elements, ur, D)
        u_c = np.sign(np.where(u_c == 0, 1, u_c)) * np.sqrt(u_c ** 2 + ur ** 2)
        s_c = np.sign(np.where(s_c == 0, 1, s_c)) * np.sqrt(s_c ** 2 + sr ** 2)
        vr = missing['mass_fraction'] * mb['m_d'] * zpa
        v_c = float(np.hypot(v_c, vr))
        missing.update({'zpa_m_s2': zpa, 'max_u_mm': float(np.linalg.norm(ur.reshape(-1, 3), axis=1).max() * 1e3),
                        'base_shear_N': vr})
    elif msum < 0.9:
        warnings.append(f'Los {k} modos solo reúnen el {100 * msum:.0f} % de la masa en la dirección de la base: '
                        'aumenta los modos o activa la corrección de masa omitida.')
    vm_c = tb.von_mises_v(s_c)
    probes, Pm = _probes(mesh, a.get('probes'))
    prow = []
    if Pm is not None:
        Up = Pm @ U                                        # (3P, k)
        Ap = Pm @ (Uphi * (gamma * Sa)[None, :])           # pseudo-accelerations φ_i Γ_i S_a,i
        uc, ac = be.combine(Up.T, rho), be.combine(Ap.T, rho)
        for i, p in enumerate(probes):
            prow.append({**p, 'u_mm': (np.abs(uc[3 * i:3 * i + 3]) * 1e3).tolist(),
                         'accel_m_s2': np.abs(ac[3 * i:3 * i + 3]).tolist()})
    modes = []
    for i in range(k):
        um = float(np.linalg.norm(U[:, i].reshape(-1, 3), axis=1).max())
        modes.append({'n': i + 1, 'f_hz': float(f[i]), 'period_s': float(1 / f[i]), 'sa_m_s2': float(Sa[i]),
                      'sa_g': float(Sa[i] / be.G0), 'zeta': float(mb['zeta'][i]), 'participation': float(gamma[i]),
                      'mass_fraction': float(mb['frac'][i]), 'q_peak': float(qpk[i]), 'base_shear_N': float(V[i]),
                      'max_u_mm': um * 1e3})
    disp = [u_c.reshape(-1, 3)] + [U[:, i].reshape(-1, 3) for i in range(k)]
    vms = [vm_c] + [tb.von_mises_v(S[i]) for i in range(k)]
    umax = float(np.linalg.norm(u_c.reshape(-1, 3), axis=1).max())
    summary = {'spectrum': {
        'direction': mb['d'].tolist(), 'combination': comb, 'damping': mb['damping'],
        'abscissa': (a.get('spectrum') or {}).get('abscissa') or 'period', 'zpa_m_s2': zpa,
        'moving_mass_kg': mb['m_d'], 'mass_fraction_sum': msum, 'missing_mass': missing, 'modes': modes,
        'base_shear_N': v_c, 'max_u_mm': umax * 1e3, 'max_von_mises_mpa': float(vm_c.max()) / 1e6, 'probes': prow,
        'eigen': mb['info'],
        'note': 'Picos combinados (sin signo ni simultaneidad: cada componente con el signo del modo dominante); '
                'σvM de las componentes de tensión combinadas. Relativos a la base.'}}
    labels = [f'Combinación {comb.upper()}'] + [f"Modo {m['n']} · {m['f_hz']:.4g} Hz (pico)" for m in modes]
    return {'method': f'spectrum_{comb}', 'summary': summary, 'combined_vm': True,
            'result_hash': array_hash(np.concatenate([u_c, vm_c, lam])),
            'dynamic': {'kind': 'spectrum', 'values': [0.0] + [float(x) for x in f], 'labels': labels,
                        'default_step': 0, 'displacement': disp, 'von_mises': vms, 'unit': 'Hz'}}


# ── random vibration (base acceleration PSD) ─────────────────────────────────

def _random(mesh, D, red, a, emit, warnings):
    N3 = red.N3
    mb = _modal_base(red, a, emit, 30)
    lam, Phi, f, gamma = mb['lam'], mb['Phi'], mb['f'], mb['gamma']
    f_t, g_t = be.psd_table(a.get('psd'))
    if f[-1] < f_t[-1]:
        warnings.append(f'El modo más alto calculado ({f[-1]:.4g} Hz) está por debajo de la frecuencia final de la '
                        f'PSD ({f_t[-1]:.4g} Hz): la respuesta de los modos que faltan no se cuenta.')
    if float(mb['frac'].sum()) < 0.9:
        warnings.append(f'Los modos reúnen el {100 * float(mb["frac"].sum()):.0f} % de la masa en la dirección de '
                        'la base.')
    fg = be.psd_grid(f_t, f, mb['zeta'])
    G = be.psd_eval(f_t, g_t, fg)
    Hq = be.modal_frf(lam, mb['c'], gamma, fg)             # (k, nf)
    C = be.covariance(Hq, G, fg)
    Uphi = red.expand(Phi)[:N3]                            # (3N, k)
    emit(65, 'tensiones modales')
    S = _modal_stresses(mesh, D, Uphi, emit, 65, 88)
    u_rms = be.rms(Uphi.T, C)
    vm_rms = be.vm_rms(S, C)
    # spectral moments m0 m1 m2 m4 [Hz] of the von Mises stress PSD (Preumont–Pitoiset): Dirlik fatigue (post)
    mom = np.stack([vm_rms ** 2] + [be.vm_rms(S, be.covariance(Hq, G * fg ** k, fg)) ** 2 for k in (1, 2, 4)], 1)
    w2 = (2 * np.pi * fg) ** 2
    probes, Pm = _probes(mesh, a.get('probes'))
    prow = []
    if Pm is not None:
        rel = (Pm @ Uphi) @ Hq                             # (3P, nf) relative displacement per unit a_g
        for i, p in enumerate(probes):
            ru = rel[3 * i:3 * i + 3]
            ra = -w2[None, :] * ru + mb['d'][:, None]
            asd_u = (np.abs(ru) ** 2).sum(0) * G
            asd_a = (np.abs(ra) ** 2).sum(0) * G
            mu, ma = be.spectral_moments(asd_u, fg), be.spectral_moments(asd_a, fg)
            prow.append({**p, 'u_rms_mm': (np.sqrt(np.maximum(np.einsum('ci,ij,cj->c', (Pm @ Uphi)[3 * i:3 * i + 3],
                                                                         C, (Pm @ Uphi)[3 * i:3 * i + 3]), 0))
                                           * 1e3).tolist(),
                         'u_rms_total_mm': mu['rms'] * 1e3, 'u_nu0_hz': mu['nu0_hz'],
                         'accel_rms_m_s2': ma['rms'], 'accel_rms_g': ma['rms'] / be.G0,
                         'asd_u_mm2_hz': (asd_u * 1e6).tolist(), 'asd_accel_g2_hz': (asd_a / be.G0 ** 2).tolist()})
    fb = mb['m_d'] + (-w2[None, :] * Hq * gamma[:, None]).sum(0)    # base force per unit base acceleration
    fbm = be.spectral_moments(np.abs(fb) ** 2 * G, fg)
    fin = np.geomspace(f_t[0], f_t[-1], 4000)
    in_rms = be.spectral_moments(be.psd_eval(f_t, g_t, fin), fin)['rms']
    umax = float(np.linalg.norm(u_rms.reshape(-1, 3), axis=1).max())
    modes = [{'n': i + 1, 'f_hz': float(f[i]), 'zeta': float(mb['zeta'][i]), 'participation': float(gamma[i]),
              'mass_fraction': float(mb['frac'][i]), 'q_rms': float(np.sqrt(max(C[i, i], 0)))} for i in range(len(f))]
    summary = {'random': {
        'direction': mb['d'].tolist(), 'damping': mb['damping'], 'psd_hz': [float(f_t[0]), float(f_t[-1])],
        'input_rms_m_s2': in_rms, 'input_rms_g': in_rms / be.G0, 'moving_mass_kg': mb['m_d'],
        'mass_fraction_sum': float(mb['frac'].sum()), 'modes': modes, 'n_freq': int(len(fg)),
        'max_u_rms_mm': umax * 1e3, 'max_von_mises_rms_mpa': float(vm_rms.max()) / 1e6,
        'base_force_rms_N': fbm['rms'], 'probes': prow, 'freqs_hz': fg.tolist() if Pm is not None else [],
        'eigen': mb['info'],
        'note': 'Campos = valores RMS (1σ) relativos a la base; σvM RMS exacta (Segalman), no la σvM de las '
                'componentes RMS. 3σ ≈ pico con probabilidad 99.7 % (gaussiano).'}}
    disp = [u_rms.reshape(-1, 3), 3 * u_rms.reshape(-1, 3)]
    vms = [vm_rms, 3 * vm_rms]
    return {'method': 'random_psd', 'summary': summary, 'combined_vm': True, 'vm_psd_moments': mom,
            'result_hash': array_hash(np.concatenate([u_rms, vm_rms, lam])),
            'dynamic': {'kind': 'random', 'values': [1.0, 3.0], 'labels': ['1σ (RMS)', '3σ'],
                        'default_step': 1,               # 3σ: the design value (dashboard, targets)
                        'displacement': disp, 'von_mises': vms, 'unit': 'σ'}}
