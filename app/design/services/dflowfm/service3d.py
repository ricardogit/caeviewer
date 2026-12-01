"""D-Flow FM contrast of a stratified σ-layer shallow-water run (FASE 10.8 ↔ FASE 10.4 ``sw3d``).

Same queue job and route as the 2-D contrast (``service.solve`` dispatches here when the material has ``layers`` > 1).
Both codes have one value per triangle and layer on the same triangles and σ fractions, so the cell values go to the
nodes the same way as the kernel's own outputs (area-weighted, tracers over wet cells): η, depth mean ū, top / bottom
layer u, T, S, passive species (column mean, top, bottom), Δρ bottom − surface (both with the kernel's equation of
state); the contrast is the TELEMAC-3D one (``telemac.service3d.contrast3d``) plus probe profiles compared cell by cell
(the probe's triangle, every layer centre) and the exact finite-volume masses of salt / heat / species of both codes.

Initial states for the hito (``initial`` of ``case3d.build3d``, any (layer × cell) field): a first run of one output
interval writes the map at t = 0, its ``s1`` / ``sa1`` / ``tem1`` / tracers at t = 0 are overwritten with the given
cell values (h5py, same face permutation as the reader) and the real run restarts from it (``RestartFile`` = that
map, ``RestartDateTime`` = the reference date).
"""
from __future__ import annotations

import os
import shutil

import numpy as np

from . import case as dc
from . import case3d as d3
from .service import DFLOWFM_ADAPTER_VERSION, DflowfmError, _rename, _var, face_inverse, node_average

LAYER_NAMES = {'T': 'tem1', 'S': 'sa1'}


def check3d(spec: dict) -> None:
    mat = spec.get('material') or {}
    if (mat.get('closure') or 'k_epsilon') not in ('constant', 'k_epsilon'):
        raise DflowfmError('D-Flow FM: cierre vertical no soportado (constant | k_epsilon).')
    eos = mat.get('eos') or 'unesco'
    model = eos if isinstance(eos, str) else (eos.get('model') or 'unesco')
    if (mat.get('temperature') is not None or mat.get('salinity') is not None) and model != 'unesco':
        raise DflowfmError('D-Flow FM no tiene ecuación de estado lineal: el contraste necesita la ecuación UNESCO.')
    if mat.get('temperature') is not None or mat.get('salinity') is not None:
        D_h = float(mat.get('D_h') or 0.0)
        for t in mat.get('tracers') or []:
            if abs(float(t.get('D') or 0.0) - D_h) > 1e-12 * max(1.0, D_h):
                raise DflowfmError('D-Flow FM usa una sola difusividad horizontal: D_h del estudio y la D de las '
                                   'especies deben coincidir.')
    for ld in spec.get('loads') or []:
        if 'outfall' in ld and ((ld['outfall'] or {}).get('release') or 'bottom') not in d3.RELEASES:
            raise DflowfmError(f'D-Flow FM: liberación del vertido «{ld.get("label")}» desconocida.')


def model3d_from_context(ctx: dict, spec: dict, settings: dict | None = None) -> tuple[dict, list]:
    """``sw_run.setup`` context + the study spec → (D-Flow FM 3-D case, outfalls [{xy, Q, c, release, label}])."""
    from app.design.services.fem import sw3d_run
    from app.design.services.fem.shallow_water import G
    mesh = ctx['mesh']
    mat = spec.get('material') or {}
    L = int(mat.get('layers') or 1)
    T0, S0 = mat.get('temperature'), mat.get('salinity')
    names_act = (['T'] if T0 is not None else []) + (['S'] if S0 is not None else [])
    bnd3 = sw3d_run.inflow_rows(ctx['bnd'], names_act, T0, S0, ctx['ns'])
    outf = []
    for o in ctx['outfalls']:
        raw = o['raw']
        x, y = mesh.frame.from_lonlat([raw['lon']], [raw['lat']])
        act, rel = sw3d_run.outfall_values(o, names_act, T0, S0)
        passive = list(np.asarray(raw.get('c') or [], float))
        outf.append({'xy': [float(x[0]), float(y[0])], 'Q': o['Q'], 'c': act + passive,
                     'label': o['label'], 'release': rel, 't_off': raw.get('t_off_s')})
    z0 = mat.get('bottom_roughness')
    eos = mat.get('eos') or 'unesco'
    params = {**ctx['params'], 'manning': ctx['manning'], 'g': G, 'z0': None if z0 is None else float(z0),
              'closure': mat.get('closure') or 'k_epsilon', 'nu_v': mat.get('nu_v'), 'kappa_v': mat.get('kappa_v'),
              'D_h': float(mat.get('D_h') or 0.0), 'eos': {'model': eos} if isinstance(eos, str) else eos}
    active = {}
    if T0 is not None:
        active['T'] = T0
    if S0 is not None:
        active['S'] = S0
    try:
        model = d3.build3d(mesh.nodes, mesh.tris, mesh.depth, mesh.boundary, bnd3, params, t_end=ctx['t_end'],
                           n_out=ctx['n_out'], eta0=ctx['eta0'], layers=L, active=active, tracers=ctx['tracers'],
                           wind=ctx['wind'], outfalls=outf, settings=settings)
    except dc.ModelError as e:
        raise DflowfmError(str(e)) from None
    return model, outf


# ── run (with an optional restart for the initial state) ─────────────────────

def flow_elem_inverse(f, nodes, tris) -> np.ndarray:
    """Old (non-UGRID) map format: inv[k] = flow element of the study's triangle k (matched by the corner
    coordinates ``FlowElemContour_x/y``)."""
    from scipy.spatial import cKDTree
    P = np.asarray(nodes, float)[:, :2]
    cx, cy = _var(f, 'FlowElemContour_x'), _var(f, 'FlowElemContour_y')
    d, idx = cKDTree(P).query(np.column_stack([cx.ravel(), cy.ravel()]))
    if d.max() > 1e-6 * (float(np.ptp(P, axis=0).max()) or 1.0):
        raise DflowfmError('D-Flow FM: las celdas del mapa inicial no coinciden con la malla del estudio.')
    idx = idx.reshape(cx.shape)
    key_t = {tuple(sorted(map(int, t))): i for i, t in enumerate(np.asarray(tris))}
    inv = np.full(len(tris), -1, np.int64)
    for j, t in enumerate(idx):
        k = key_t.get(tuple(sorted(map(int, t[:3]))))
        if k is None:
            raise DflowfmError('D-Flow FM: una celda del mapa inicial no es un triángulo del estudio.')
        inv[k] = j
    if (inv < 0).any():
        raise DflowfmError('D-Flow FM: el mapa inicial no contiene todos los triángulos del estudio.')
    return inv


def _write_initial(path: str, model: dict, nodes, tris):
    """Overwrite t = 0 of an old-format map (``MapFormat 1``) with the initial state."""
    import h5py
    r = model['restart']
    with h5py.File(path, 'r+') as f:
        inv = flow_elem_inverse(f, nodes, tris)
        if r.get('eta') is not None:
            for nm in ('s1', 's0'):
                if nm in f:
                    a = f[nm][0]
                    a[inv] = r['eta']
                    f[nm][0] = a
        if r.get('c') is not None:
            for j, nm in enumerate(r['names']):
                if nm not in f:
                    raise DflowfmError(f'D-Flow FM: el mapa inicial no tiene {nm} ({", ".join(list(f)[-30:])}).')
                a = f[nm][0]                                      # (flow elements, layers)
                a[inv, :] = r['c'][j].T
                f[nm][0] = a


def run3d(model: dict, work: str, nodes, tris, run_case) -> dict:
    """Write and run the case; with ``model['restart']`` first a run of one output interval whose map at t = 0 is
    overwritten with the initial state, then the real run restarting from it."""
    if not model.get('restart'):
        dc.write(model, work)
        return run_case(work)
    pre = os.path.join(work, 'pre')
    m0 = dict(model)
    mdu = {k: dict(v) for k, v in model['mdu'].items()}
    mdu['time'].update({'TStop': dc._f(model['dt_user'])})
    mdu['output'].update({'MapFormat': 1})            # D-Flow FM restarts only from the old (non-UGRID) map format
    m0['files'] = dict(model['files'])
    m0['ext'], m0['bc'], m0['mdu'], m0['keywords'] = None, None, mdu, {}
    m0['files']['fm.mdu'] = _render_mdu(mdu)
    dc.write(m0, pre)
    run_case(pre)
    src = os.path.join(pre, 'output', 'fm_map.nc')
    _write_initial(src, model, nodes, tris)
    files = dict(model['files'])
    mdu = {k: dict(v) for k, v in model['mdu'].items()}
    mdu['restart'] = {'RestartFile': 'ini_map.nc', 'RestartDateTime': dc.REF_DATE + '000000'}
    files['fm.mdu'] = _render_mdu(mdu)
    dc.write({'files': files}, work)
    shutil.copyfile(src, os.path.join(work, 'ini_map.nc'))
    shutil.rmtree(pre, ignore_errors=True)
    return run_case(work)


def _render_mdu(mdu: dict) -> str:
    lines = ['# CAE Viewer to D-Flow FM (shallow-water contrast)']
    for sec, kv in mdu.items():
        lines.append(f'[{sec}]')
        lines += [f'{k:<26} = {v}' for k, v in kv.items()]
        lines.append('')
    return '\n'.join(lines)


# ── results ──────────────────────────────────────────────────────────────────

def read_map3d(work: str, model: dict, nodes, tris) -> dict:
    """→ per cell {times, s1, H (nt, nc), lay {'u', 'v', 'T', 'S', 'c<k>': (nt, L, nc)}} on the study's triangles."""
    import h5py
    path = os.path.join(work, 'output', 'fm_map.nc')
    with h5py.File(path, 'r') as f:
        inv = face_inverse(f, nodes, tris)

        def cells(a):
            return np.asarray(a, float)[:, inv]

        def lay(name):
            a = _var(f, name)                                     # (nt, faces, layers), bottom → top
            if a.ndim != 3 or a.shape[2] != model['layers']:
                raise DflowfmError(f'D-Flow FM: {name} no tiene {model["layers"]} capas ({a.shape}).')
            return np.transpose(np.asarray(a, float)[:, inv, :], (0, 2, 1))
        s1, H = cells(_var(f, 'mesh2d_s1')), cells(_var(f, 'mesh2d_waterdepth'))
        bad = s1 < -900.0                                # after a restart D-Flow FM writes s1 = −999 at t = 0
        if bad.any():
            bl = np.asarray(_var(f, 'mesh2d_flowelem_bl'), float)[inv]
            s1 = np.where(bad, bl[None, :] + H, s1)
        out = {'times': _var(f, 'time').astype(float), 's1': s1, 'H': H}
        L_ = {'u': lay('mesh2d_ucx'), 'v': lay('mesh2d_ucy')}
        for k in model['names_act']:
            L_[k] = lay(f'mesh2d_{LAYER_NAMES[k]}')
        for s, nm in enumerate(model['tracer_names']):
            L_[f'c{s}'] = lay(f'mesh2d_{nm}')
        out['lay'] = L_
    return out


def kernel_like(cellres: dict, model: dict, nodes, tris, depth, h_dry: float) -> dict:
    """Cell / layer values → the kernel's nodal outputs (``sw3d_run``): η over wet cells (dry → ground), H, ū, v̄,
    us / vs / ub / vb, T_s / T_b, S_s / S_b, strat, c<k> (column mean) / _s / _b (tracers over wet cells)."""
    from app.design.services.fem.sw3d import make_eos
    tris = np.asarray(tris, np.int64)
    n = len(nodes)
    P = np.asarray(nodes, float)[:, :2]
    A = 0.5 * np.abs((P[tris[:, 1], 0] - P[tris[:, 0], 0]) * (P[tris[:, 2], 1] - P[tris[:, 0], 1])
                     - (P[tris[:, 1], 1] - P[tris[:, 0], 1]) * (P[tris[:, 2], 0] - P[tris[:, 0], 0]))
    H = cellres['H']
    wet = (H > h_dry).astype(float)

    def nav(v, w=None):
        val, den = node_average(tris, A, n, v, w)
        return val, den

    eta, den = nav(cellres['s1'], wet)
    out = {'times': list(map(float, cellres['times'])), 'eta': np.where(den > 0, eta, -np.asarray(depth)[None, :]),
           'H': nav(H)[0], 'A': A}
    lay = cellres['lay']
    um = np.where(wet > 0, lay['u'].mean(1), 0.0)
    vm = np.where(wet > 0, lay['v'].mean(1), 0.0)
    out['u'], out['v'] = nav(um)[0], nav(vm)[0]
    for key, arr, idx in (('us', lay['u'], -1), ('vs', lay['v'], -1), ('ub', lay['u'], 0), ('vb', lay['v'], 0)):
        out[key] = nav(np.where(wet > 0, arr[:, idx], 0.0))[0]

    def wet_nav(v):
        val, d_ = nav(np.where(wet > 0, v, 0.0), wet)
        return np.where(d_ > 0, val, 0.0)
    for k in model['names_act']:
        out[f'{k}_s'], out[f'{k}_b'] = wet_nav(lay[k][:, -1]), wet_nav(lay[k][:, 0])
    for s in range(model['ns']):
        a = lay[f'c{s}']
        out[f'c{s}'], out[f'c{s}_s'], out[f'c{s}_b'] = wet_nav(a.mean(1)), wet_nav(a[:, -1]), wet_nav(a[:, 0])
    if model['n_active']:
        eos = make_eos(model.get('eos'), model.get('rho', 1025.0))
        T = lay['T'] if 'T' in lay else 10.0
        S = lay['S'] if 'S' in lay else 0.0
        rho = np.broadcast_to(eos(T, S), lay['u'].shape)
        out['strat'] = wet_nav(rho[:, 0] - rho[:, -1])
    return out


def cell_budget3d(cellres: dict, A, model: dict) -> dict:
    """Exact finite-volume volume and Σ A h_α c (salt, heat content per ρc_p, species) at t = 0 and the final time
    (uniform σ: h_α = H / L)."""
    out = {'volume_m3': [float(np.sum(A * cellres['H'][i])) for i in (0, -1)]}
    for key in model['names_act'] + [f'c{s}' for s in range(model['ns'])]:
        a = cellres['lay'][key]
        out[key] = [float(np.sum(A * cellres['H'][i] * a[i].mean(0))) for i in (0, -1)]
    return out


def contents(budget: dict, ker_budgets: list, ker_tracers: list, model: dict, species: list) -> list:
    """Σ V c of each tracer in both codes (initial, final, change). T / S: the change over the run (heat / salt added
    by outfalls and exchanged at the open boundaries; the background content would hide it), species: the final mass
    (all of it comes from the outfalls)."""
    kb = {b.get('name'): b for b in ker_budgets or []}
    kt = {t.get('name'): t for t in ker_tracers or []}
    rows = []
    for key in model['names_act']:
        b = kb.get(key)
        if not b or key not in budget:
            continue
        d0, d1 = budget[key]
        k0, k1 = float(b['content_initial']), float(b['content_final'])
        dk, dd = k1 - k0, d1 - d0
        rows.append({'key': key, 'name': {'T': 'Temperatura', 'S': 'Salinidad'}[key], 'kind': 'change',
                     'kernel': dk, 'dflowfm': dd, 'kernel_final': k1, 'dflowfm_final': d1,
                     'rel': (dd - dk) / abs(dk) if dk else None})
    for s_, sp in enumerate(species or []):
        nm = sp.get('name') or f'Especie {s_ + 1}'
        t = kt.get(nm)
        if not t or f'c{s_}' not in budget:
            continue
        k1, d1 = float(t['mass_final']), budget[f'c{s_}'][1]
        rows.append({'key': f'c{s_}', 'name': nm, 'kind': 'final', 'kernel': k1, 'dflowfm': d1,
                     'rel': (d1 - k1) / abs(k1) if k1 else None})
    return rows


def profiles(nodes, tris, cellres: dict, ker_probes, probes, model: dict) -> list:
    """Probe profiles at the kernel's last profile time: the kernel's layer centres in the probe's cell vs D-Flow FM's
    values in the same triangle (both codes: one value per cell and layer)."""
    from app.design.services.telemac.service import _p1_at
    if not probes or not ker_probes:
        return []
    loc = _p1_at(nodes, tris, [p['xy'] for p in probes])
    rows = []
    lay = cellres['lay']
    for j, (p, (e, _)) in enumerate(zip(probes, loc)):
        kp = (ker_probes[j] if j < len(ker_probes) else {}) or {}
        kp = kp.get('profiles') or []
        if not kp:
            continue
        last = kp[-1]
        ti = int(np.argmin(np.abs(np.asarray(cellres['times']) - last['t'])))
        row = {'label': p.get('label'), 't': float(last['t']), 'z_kernel': last.get('z')}
        for key, kname in (('u', 'u'), ('v', 'v'), ('T', 'T'), ('S', 'S')):
            if key not in lay or kname not in last:
                continue
            dv = lay[key][ti][:, e]
            kv = np.asarray(last[kname], float)
            if len(kv) != len(dv):
                continue
            row[kname] = {'kernel': kv.tolist(), 'dflowfm': dv.tolist(), 'max_abs': float(np.abs(dv - kv).max())}
        rows.append(row)
    return rows


def kernel_keys(model: dict) -> list:
    keys = ['eta', 'H', 'u', 'v', 'us', 'vs', 'ub', 'vb', 'strat']
    keys += [f'{k}_{lv}' for k in model['names_act'] for lv in ('s', 'b')]
    for k in range(model['ns']):
        keys += [f'c{k}', f'c{k}_s', f'c{k}_b']
    return keys


def build_result3d(mesh, model: dict, cellres: dict, ker: dict | None, ctx: dict, info: dict, outfalls: list,
                   ker_summary: dict | None = None) -> dict:
    from app.design.services.telemac.service3d import contrast3d
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    nodes, tris = mesh.nodes, np.asarray(mesh.tris, np.int64)
    h_dry = ctx['params']['h_dry']
    dk = kernel_like(cellres, model, nodes, tris, mesh.depth, h_dry)
    budget = cell_budget3d(cellres, dk['A'], model)
    k_times = ker['times'] if ker else dk['times']
    tt = np.asarray(dk['times'])
    pick = [int(np.argmin(np.abs(tt - t))) for t in k_times]
    wetD = dk['H'] > h_dry
    series = {'eta': dk['eta'], 'H': dk['H'], 'u': dk['u'], 'v': dk['v'], 'speed': np.hypot(dk['u'], dk['v']),
              'speed_s': np.hypot(dk['us'], dk['vs']), 'us': dk['us'], 'vs': dk['vs'], 'ub': dk['ub'], 'vb': dk['vb']}
    labels = {'eta': ('Nivel η (D-Flow FM)', 'm'), 'speed': ('Velocidad media |ū| (D-Flow FM)', 'm/s'),
              'speed_s': ('Velocidad en superficie (D-Flow FM)', 'm/s'), 'H': ('Calado H', 'm'),
              'u': ('ū (este)', 'm/s'), 'v': ('v̄ (norte)', 'm/s'), 'us': ('u superficie (este)', 'm/s'),
              'vs': ('v superficie (norte)', 'm/s'), 'ub': ('u fondo (este)', 'm/s'), 'vb': ('v fondo (norte)', 'm/s'),
              'T_s': ('Temperatura (superficie, D-Flow FM)', '°C'), 'T_b': ('Temperatura (fondo, D-Flow FM)', '°C'),
              'S_s': ('Salinidad (superficie, D-Flow FM)', 'psu'), 'S_b': ('Salinidad (fondo, D-Flow FM)', 'psu'),
              'strat': ('Estratificación Δρ fondo − superficie (D-Flow FM)', 'kg/m³')}
    for key in ('T_s', 'T_b', 'S_s', 'S_b', 'strat'):
        if key in dk:
            series[key] = np.where(wetD, dk[key], 0.0)
    for k, sp in enumerate(ctx['tracers']):
        nm = sp.get('name') or f'Especie {k + 1}'
        for suf, lv in (('', 'media en la columna'), ('_s', 'superficie'), ('_b', 'fondo')):
            series[f'c{k}{suf}'] = dk[f'c{k}{suf}']
            labels[f'c{k}{suf}'] = (f'{nm} ({lv}, D-Flow FM)', sp.get('unit') or 'mg/L')
    fields = [{'key': k, 'label': labels[k][0], 'unit': labels[k][1], 'series': True} for k in series]
    fields.append({'key': 'depth', 'label': 'Profundidad (batimetría)', 'unit': 'm'})
    extra = {k: v[-1] for k, v in series.items()}
    extra['depth'] = mesh.depth
    ts = {'times': [float(tt[i]) for i in pick], 'fields': {k: v[pick] for k, v in series.items()}}
    con = None
    if ker:
        con = contrast3d(nodes, tris, dk, ker, h_dry, {'layers': model['layers'], 'ns': model['ns']},
                         probes=ctx['probes'], species=ctx['tracers'], outfalls=outfalls)
        _rename(con)
        kp = ((ker_summary or {}).get('shallow_water') or {}).get('probes')
        con['profiles'] = profiles(nodes, tris, cellres, kp, ctx['probes'], model)
        con['volume_dflowfm_cells_m3'] = budget['volume_m3'][-1]
        sw = (ker_summary or {}).get('shallow_water') or {}
        bud = (sw.get('stratified') or {}).get('budgets') or {}
        con['budgets'] = {'dflowfm': {k: v for k, v in budget.items()}, 'kernel': bud}
        con['contents'] = contents(budget, bud, sw.get('tracers') or [], model, ctx['tracers'])
        wetf = (np.asarray(ker['H'])[-1] > h_dry) & (dk['H'][-1] > h_dry)
        for key, lab in (('eta', 'η'), ('S_s', 'S superficie'), ('S_b', 'S fondo'), ('T_s', 'T superficie'),
                         ('T_b', 'T fondo'), ('strat', 'Δρ')):
            if key in ker and key in dk:
                extra[f'd{key}'] = np.where(wetf, dk[key][-1] - np.asarray(ker[key])[-1], 0.0)
                fields.append({'key': f'd{key}', 'label': f'{lab}: D-Flow FM − kernel', 'unit': labels[key][1]})
        for k, sp in enumerate(ctx['tracers']):
            if f'c{k}' in ker:
                extra[f'dc{k}'] = np.where(wetf, dk[f'c{k}'][-1] - np.asarray(ker[f'c{k}'])[-1], 0.0)
                fields.append({'key': f'dc{k}', 'label': f'{sp.get("name") or k + 1} (columna): D-Flow FM − kernel',
                               'unit': sp.get('unit') or 'mg/L'})
    L = model['layers']
    tm = {'version': info.get('version'), 'wall_s': info['wall_s'], 'command': info.get('command'),
          'solver': 'dflowfm', 'three_d': True, 'layers': L, 'closure': model['closure'],
          'dt_max_s': model['dt_max'], 'n_steps': info.get('n_steps'), 'dt_mean_s': info.get('dt_mean'),
          'nodes': len(nodes), 'elements': len(tris), 'liquid': model['liquid'], 'notes': model['notes'],
          'tracers': model['names'], 'volume_final_m3': budget['volume_m3'][-1], 'budget': budget,
          'warnings': info.get('n_warnings'), 'orthogonality': model.get('orthogonality'),
          'water_balance': info.get('balance'), 'restart_initial': bool(model.get('restart')),
          'scheme': 'VF escalonado en capas σ (nivel en el circuncentro, velocidad normal por arista y capa), θ '
                    'semi-implícito, vertical implícito, paso automático por CFL',
          'adapter_version': DFLOWFM_ADAPTER_VERSION}
    nt_all = len(model['names'])
    nodes3 = np.column_stack([nodes, np.zeros(len(nodes))])
    s_ = {'physics': ['shallow_water'], 'n_nodes': len(nodes), 'n_elements': len(tris) * L,
          'n_dof': (1 + 2 * L + nt_all * L) * len(tris), 'element_type': 'TRI3', 'converged': True,
          'n_iterations': info.get('n_steps') or 0, 'final_residual': None, 'solver_method': 'dflowfm',
          'wall_time_s': round(info['wall_s'], 3), 'material_model': 'shallow_water_3d',
          'mesh_hash': mesh_hash(nodes, tris),
          'result_hash': array_hash(np.concatenate([cellres['H'][-1], cellres['lay']['u'][-1].ravel()])),
          'shallow_water': {'times': ts['times'], 'frame': mesh.frame.to_dict() if mesh.frame else None,
                            'mesh_key': mesh.key, 'boundary_info': mesh.boundary_info},
          'dflowfm': tm, 'extra_fields': fields}
    if con:
        s_['contrast'] = con
    return {'extra_fields': extra, 'time_series': ts, 'surface_triangles': tris.tolist(), 'nodes': nodes3.tolist(),
            'elements': tris.tolist(), 'summary': s_,
            'solve_info': {'method': 'dflowfm', 'converged': True, 'final_residual': None}}
