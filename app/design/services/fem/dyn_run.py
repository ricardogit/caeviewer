"""Kernel side of the structural dynamics (FASE 11.1): spec['analysis'] → modal / harmonic / transient results.

The result carries the usual static keys (displacement / von Mises of the default step, so every consumer keeps
working) plus ``dynamic`` = {kind modes|frequency|time, values, labels, default_step, displacement [per step],
von_mises [per step]} → HDF5 ``fields/displacement/step_k`` (+ von_mises_nodal) with attrs dyn_kind / dyn_values →
``/surface?step=k``.
"""
from __future__ import annotations

import time

import numpy as np

from app.design.services.fem import buckling as bk
from app.design.services.fem import dynamics as dy
from app.design.services.fem import tet_batch as tb
from app.design.services.traceability.hasher import array_hash, mesh_hash

DYNAMIC_TYPES = ('modal', 'harmonic', 'transient', 'buckling')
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
    else:
        if not np.any(red.Fr):
            raise dy.DynamicsError('El análisis armónico / transitorio necesita cargas (amplitud de la excitación).')
        out = (_harmonic if kind == 'harmonic' else _transient)(mesh, D, red, a, emit, warnings)
    dyn = out['dynamic']
    k0 = dyn['default_step']
    u0 = dyn['displacement'][k0]
    res = kernel._postprocess(mesh, D, u0.ravel(), {'method': out['method'], 'converged': True}, t_start)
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
    for i in np.linspace(0, n - 1, n_out - len(picks)).round().astype(int):
        picks.add(int(i))
    return sorted(picks)[:max(n_out, len(forced))]


def _harmonic(mesh, D, red, a, emit, warnings):
    emit(40, 'respuesta en frecuencia')
    h = dy.harmonic(red, a, progress=lambda j, n: emit(40 + int(40 * j / n), f'frecuencia {j + 1}/{n}'))
    fs = h['freqs']
    U = red.expand(h['Q'])[:red.N3]                       # complex (3N, nf)
    amp_nodes = np.sqrt((np.abs(U) ** 2).reshape(-1, 3, len(fs)).sum(1))          # (N, nf)
    curve = amp_nodes.max(0)
    probes, Pm = _probes(mesh, a.get('probes'))
    frf = []
    if Pm is not None:
        Up = Pm @ U                                       # (3P, nf)
        for i, p in enumerate(probes):
            blk = Up[3 * i:3 * i + 3]
            frf.append({**p, 'amplitude_mm': (np.abs(blk) * 1e3).T.tolist(),
                        'phase_deg': np.degrees(np.angle(blk)).T.tolist(),
                        'magnitude_mm': (np.sqrt((np.abs(blk) ** 2).sum(0)) * 1e3).tolist()})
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
    rec = {'t': [], 'umax': [], 'probe': [], 'Ek': [], 'Es': []}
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

    info = dy.transient(red, a, observe, progress=lambda k, n, t: emit(40 + int(45 * k / n),
                                                                       f'paso {k}/{n}, t = {t:.4g} s'))
    # static response to the full load: dynamic amplification
    from app.design.services.fem.dynamics import _lu, _pcg, DIRECT_MAX
    q_st = _lu(Kr).solve(red.Fr) if red.n <= DIRECT_MAX else _pcg(Kr, red.Fr)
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
        'probes': [{**p, 'u_mm': [r[3 * i:3 * i + 3] for r in rec['probe']]} for i, p in enumerate(probes)],
        'max_u_mm': best['u'] * 1e3, 't_max_u_s': best['t'], 'static_u_mm': u_st * 1e3,
        'dynamic_amplification': best['u'] / u_st if u_st > 0 else None,
        'max_von_mises_mpa': max(vmax_all) / 1e6, 'output_times_s': times,
        'damped': C is not None}}
    labels = [f't = {t:.4g} s' for t in times]
    return {'method': f"transient_{info['scheme']}", 'summary': summary,
            'result_hash': array_hash(np.concatenate([np.asarray(rec['umax']), disp[-1].ravel()])),
            'dynamic': {'kind': 'time', 'values': times, 'labels': labels,
                        'default_step': ks.index(best['k']), 'displacement': disp, 'von_mises': vms, 'unit': 's'}}

