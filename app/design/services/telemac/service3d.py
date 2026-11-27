"""TELEMAC-3D contrast of a stratified σ-layer shallow-water run (FASE 10.8 ↔ FASE 10.4 ``sw3d``).

Same queue job and route as TELEMAC-2D (``service.solve`` dispatches here when the material has ``layers`` > 1).
TELEMAC-3D runs with L + 1 planes, so kernel layer α ↔ the element layer between planes α and α + 1: its mean is
the mean of the two planes (linear in σ). The contrast uses the kernel's own nodal outputs (area-weighted cell
averages): η, depth mean ū, top / bottom layer u, T, S, passive species (column mean, top, bottom), Δρ bottom −
surface (both with the kernel's equation of state), on nodes wet in both; probe profiles at the layer centres.
"""
from __future__ import annotations

import os

import numpy as np

from . import case3d as t3
from . import selafin
from .case import ModelError
from .service import TELEMAC_ADAPTER_VERSION, TelemacError, contrast, p1_mass, _p1_at

LAYER_KEYS = ('us', 'vs', 'ub', 'vb', 'T_s', 'T_b', 'S_s', 'S_b', 'strat')


def check3d(spec: dict) -> None:
    mat = spec.get('material') or {}
    for nm, key in (('temperatura', 'temperature'), ('salinidad', 'salinity')):
        v = mat.get(key)
        if v is not None and not isinstance(v, (int, float)):
            raise TelemacError(f'TELEMAC-3D: perfil inicial de {nm}: el contraste solo transfiere valores uniformes.')
    if (mat.get('closure') or 'k_epsilon') not in ('constant', 'k_epsilon'):
        raise TelemacError('TELEMAC-3D: cierre vertical no soportado (constant | k_epsilon).')
    for ld in spec.get('loads') or []:
        if 'outfall' in ld and ((ld['outfall'] or {}).get('release') or 'bottom') not in t3.RELEASES:
            raise TelemacError(f'TELEMAC-3D: vertido «{ld.get("label")}» repartido en toda la columna: TELEMAC-3D pone '
                               'cada fuente en un plano (use bottom | surface).')


def model3d_from_context(ctx: dict, spec: dict, settings: dict | None = None) -> tuple[dict, list]:
    """``sw_run.setup`` context + the study spec → (TELEMAC-3D case, outfalls)."""
    from app.design.services.fem import sw3d_run
    mesh = ctx['mesh']
    mat = spec.get('material') or {}
    L = int(mat.get('layers') or 1)
    T0, S0 = mat.get('temperature'), mat.get('salinity')
    names_act = (['T'] if T0 is not None else []) + (['S'] if S0 is not None else [])
    ns = ctx['ns']
    bnd3 = sw3d_run.inflow_rows(ctx['bnd'], names_act, T0, S0, ns)
    outf = []
    depth_node = mesh.depth
    for o in ctx['outfalls']:
        raw = o['raw']
        x, y = mesh.frame.from_lonlat([raw['lon']], [raw['lat']])
        act, rel = sw3d_run.outfall_values(o, names_act, T0, S0)
        xy = np.array([float(x[0]), float(y[0])])
        k = int(np.argmin(np.linalg.norm(mesh.nodes[:, :2] - xy, axis=1)))
        outf.append({'xy': list(map(float, xy)), 'Q': o['Q'], 'c': act + list(np.asarray(raw.get('c') or [], float)),
                     'label': o['label'], 'release': rel, 'z': float(-depth_node[k])})
    z0 = mat.get('bottom_roughness')
    params = {**ctx['params'], 'manning': ctx['manning'], 'z0': None if z0 is None else float(z0),
              'closure': mat.get('closure') or 'k_epsilon', 'nu_v': mat.get('nu_v'), 'kappa_v': mat.get('kappa_v'),
              'D_h': float(mat.get('D_h') or 0.0),
              'eos': {'model': mat['eos']} if isinstance(mat.get('eos'), str) else (mat.get('eos') or {'model': 'unesco'})}
    active = {}
    if T0 is not None:
        active['T'] = T0
    if S0 is not None:
        active['S'] = S0
    try:
        model = t3.build3d(mesh.nodes, mesh.tris, mesh.depth, mesh.boundary, bnd3, params, t_end=ctx['t_end'],
                           n_out=ctx['n_out'], eta0=ctx['eta0'], layers=L, active=active, tracers=ctx['tracers'],
                           wind=ctx['wind'], outfalls=outf, settings=settings)
    except ModelError as e:
        raise TelemacError(str(e)) from None
    model['eos'] = params['eos']
    model['rho'] = float(params.get('rho') or 1025.0)
    return model, outf


def read_results3d(work: str, model: dict) -> dict:
    """→ {times, eta, H, u, v (depth mean, 2-D file), lay {'u', 'v', names…: (nt, L, npoin) layer means},
    planes {'z', 'u', 'v', names…: (nt, nplan, npoin)}}."""
    r2 = selafin.read(os.path.join(work, 'res2d.slf'))
    r3 = selafin.read(os.path.join(work, 'res3d.slf'))
    n2 = [n.upper() for n, _ in r2['names']]
    n3 = [n.upper() for n, _ in r3['names']]
    nplan = r3['nplan'] or model['nplan']
    npoin = len(r2['x'])

    def v2(name):
        if name not in n2:
            raise TelemacError(f'El fichero 2D de TELEMAC-3D no tiene {name} ({", ".join(n2)}).')
        return r2['values'][:, n2.index(name)]

    def v3(name):
        if name not in n3:
            raise TelemacError(f'El fichero 3D de TELEMAC-3D no tiene {name} ({", ".join(n3)}).')
        return r3['values'][:, n3.index(name)].reshape(len(r3['times']), nplan, npoin)
    planes = {'z': v3('ELEVATION Z'), 'u': v3('VELOCITY U'), 'v': v3('VELOCITY V')}
    for nm in model['names']:
        planes[nm] = v3(nm)
    lay = {k: 0.5 * (a[:, :-1] + a[:, 1:]) for k, a in planes.items() if k != 'z'}
    return {'times': r2['times'], 'eta': v2('FREE SURFACE'), 'H': v2('WATER DEPTH'), 'u': v2('VELOCITY U'),
            'v': v2('VELOCITY V'), 'lay': lay, 'planes': planes}


def kernel_like(tel: dict, model: dict) -> dict:
    """TELEMAC-3D layer means → the kernel's nodal output keys (us, vs, ub, vb, T_s/b, S_s/b, c<k>[_s|_b], strat)."""
    from app.design.services.fem.sw3d import make_eos
    lay = tel['lay']
    out = {k: tel[k] for k in ('times', 'eta', 'H', 'u', 'v')}
    out.update({'us': lay['u'][:, -1], 'vs': lay['v'][:, -1], 'ub': lay['u'][:, 0], 'vb': lay['v'][:, 0]})
    names = model['names']
    n_act = model['n_active']
    T = S = None
    for j, nm in enumerate(names):
        a = lay[nm]
        if nm == 'TEMPERATURE':
            out['T_s'], out['T_b'], T = a[:, -1], a[:, 0], a
        elif nm == 'SALINITY':
            out['S_s'], out['S_b'], S = a[:, -1], a[:, 0], a
        else:
            k = j - n_act
            out[f'c{k}'] = a.mean(1)                       # uniform σ layers: column mean = mean of the layers
            out[f'c{k}_s'], out[f'c{k}_b'] = a[:, -1], a[:, 0]
    if n_act:
        eos = make_eos(model.get('eos'), model.get('rho', 1025.0))
        Tq = T if T is not None else 10.0
        Sq = S if S is not None else 0.0
        rho = eos(Tq, Sq)
        out['strat'] = rho[:, 0] - rho[:, -1]
    return out


def _rel_rows(nodes, wet, ker, tel, keys, scale_mask=None) -> list:
    """Differences on ``wet`` (nodes next to an outfall left out), relative to the kernel's range over
    ``scale_mask`` (all wet nodes: away from a plume the field hardly varies, its own range would be ~0)."""
    rows = []
    sm = wet if scale_mask is None else scale_mask
    for key, label, unit in keys:
        if key not in ker or key not in tel:
            continue
        a, b = np.asarray(ker[key]), np.asarray(tel[key])
        d = (b - a)[wet]
        scale = float(np.ptp(a[sm])) if sm.any() else 0.0
        if scale <= 0:
            scale = float(np.abs(a[sm]).max()) if sm.any() else 1.0
        scale = scale or 1.0
        rows.append({'key': key, 'label': label, 'unit': unit, 'scale': scale,
                     'max_abs': float(np.abs(d).max()) if d.size else 0.0,
                     'rms': float(np.sqrt(np.mean(d ** 2))) if d.size else 0.0,
                     'rel_max': float(np.abs(d).max() / scale) if d.size else 0.0,
                     'rel_rms': float(np.sqrt(np.mean(d ** 2)) / scale) if d.size else 0.0})
    return rows


def contrast3d(nodes, tris, telk: dict, ker: dict, h_dry: float, model: dict, probes=None, species=None,
               outfalls=None, tel_raw=None, ker_profiles=None) -> dict:
    """``telk`` = ``kernel_like`` (TELEMAC picked at the kernel times inside), ``ker`` the kernel series."""
    base_t = {'times': telk['times'], 'eta': telk['eta'], 'H': telk['H'], 'u': telk['u'], 'v': telk['v'],
              'c': [telk[f'c{k}'] for k in range(model['ns'])]}
    out = contrast(nodes, tris, base_t, {**ker, 'c': [ker[f'c{k}'] for k in range(model['ns'])]}, h_dry,
                   probes=probes, species=species, outfalls=outfalls)
    tt, kt = np.asarray(telk['times']), np.asarray(ker['times'])
    pick = [int(np.argmin(np.abs(tt - t))) for t in kt]
    T_ = {k: (np.asarray(v)[pick] if k != 'times' else v) for k, v in telk.items()}
    wet = (np.asarray(ker['H']) > h_dry) & (T_['H'] > h_dry)
    if outfalls:
        E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
        h_mean = float(np.linalg.norm(nodes[E[:, 0]] - nodes[E[:, 1]], axis=1).mean())
        keep = np.ones(len(nodes), bool)
        for o in outfalls:
            keep &= np.linalg.norm(nodes - np.asarray(o['xy'], float), axis=1) > 2.0 * h_mean
        wet_t = wet & keep[None, :]
    else:
        wet_t = wet
    ker2 = dict(ker)
    T_['speed_s'] = np.hypot(T_['us'], T_['vs'])
    T_['speed_b'] = np.hypot(T_['ub'], T_['vb'])
    ker2['speed_s'] = np.hypot(ker['us'], ker['vs'])
    ker2['speed_b'] = np.hypot(ker['ub'], ker['vb'])
    rows = _rel_rows(nodes, wet, ker2, T_, [('speed_s', 'Velocidad en la capa de superficie', 'm/s'),
                                           ('speed_b', 'Velocidad en la capa de fondo', 'm/s')])
    rows += _rel_rows(nodes, wet_t, ker2, T_, [('T_s', 'Temperatura (superficie)', '°C'),
                                              ('T_b', 'Temperatura (fondo)', '°C'),
                                              ('S_s', 'Salinidad (superficie)', 'psu'),
                                              ('S_b', 'Salinidad (fondo)', 'psu'),
                                              ('strat', 'Estratificación Δρ', 'kg/m³')], scale_mask=wet)
    for k, sp in enumerate(species or []):
        nm = sp.get('name') or f'Especie {k + 1}'
        rows += _rel_rows(nodes, wet_t, ker2, T_, [(f'c{k}_s', f'{nm} (superficie)', sp.get('unit') or 'mg/L'),
                                                  (f'c{k}_b', f'{nm} (fondo)', sp.get('unit') or 'mg/L')],
                         scale_mask=wet)
    out['layers'] = rows
    out['n_layers'] = model['layers']
    # probe profiles at the final time: kernel layer centres (cell) vs TELEMAC interpolated at the point
    if probes and tel_raw is not None and ker_profiles:
        loc = _p1_at(nodes, tris, [p['xy'] for p in probes])
        prows = []
        for j, (p, (e, lam)) in enumerate(zip(probes, loc)):
            kp = (ker_profiles[j] or {}).get('profiles') or []
            if not kp:
                continue
            last = kp[-1]
            ti = int(np.argmin(np.abs(np.asarray(tel_raw['times']) - last['t'])))
            conn = tris[e]
            row = {'label': p.get('label'), 't': float(last['t']), 'z_kernel': last['z']}
            lay = tel_raw['lay']
            for key, kname in (('u', 'u'), ('v', 'v'), ('TEMPERATURE', 'T'), ('SALINITY', 'S')):
                if key not in lay or kname not in last:
                    continue
                tv = lay[key][ti][:, conn] @ lam
                kv = np.asarray(last[kname], float)
                row[kname] = {'kernel': kv.tolist(), 'telemac': tv.tolist(),
                              'max_abs': float(np.abs(tv - kv).max())}
            prows.append(row)
        out['profiles'] = prows
    return out


def _kernel_series3d(path: str, keys) -> dict:
    import h5py
    out = {}
    with h5py.File(path, 'r') as f:
        for key in keys:
            name = f'fields/x_{key}'
            if name not in f:
                continue
            g = f[name]
            steps = sorted(int(k.split('_')[1]) for k in g.keys())
            out[key] = np.stack([np.asarray(g[f'step_{k}'][:], float) for k in steps])
            if 'times' in g.attrs:
                out['times'] = list(map(float, g.attrs['times']))
    return out


def kernel_keys(model: dict) -> list:
    keys = ['eta', 'H', 'u', 'v', 'us', 'vs', 'ub', 'vb', 'strat']
    if 'TEMPERATURE' in model['names']:
        keys += ['T_s', 'T_b']
    if 'SALINITY' in model['names']:
        keys += ['S_s', 'S_b']
    for k in range(model['ns']):
        keys += [f'c{k}', f'c{k}_s', f'c{k}_b']
    return keys


def build_result3d(mesh, model: dict, tel: dict, ker: dict | None, ctx: dict, info: dict, outfalls: list,
                   ker_probes=None) -> dict:
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    nodes, tris = mesh.nodes, mesh.tris
    h_dry = ctx['params']['h_dry']
    telk = kernel_like(tel, model)
    k_times = ker['times'] if ker else list(map(float, tel['times']))
    tt = np.asarray(tel['times'])
    pick = [int(np.argmin(np.abs(tt - t))) for t in k_times]
    wetT = telk['H'] > h_dry
    eta_disp = np.where(wetT, telk['eta'], -mesh.depth[None, :])
    series = {'eta': eta_disp, 'H': telk['H'], 'u': telk['u'], 'v': telk['v'],
              'speed': np.hypot(telk['u'], telk['v']), 'speed_s': np.hypot(telk['us'], telk['vs']),
              'us': telk['us'], 'vs': telk['vs'], 'ub': telk['ub'], 'vb': telk['vb']}
    labels = {'eta': ('Nivel η (TELEMAC-3D)', 'm'), 'speed': ('Velocidad media |ū| (TELEMAC-3D)', 'm/s'),
              'speed_s': ('Velocidad en superficie (TELEMAC-3D)', 'm/s'), 'H': ('Calado H', 'm'),
              'u': ('ū (este)', 'm/s'), 'v': ('v̄ (norte)', 'm/s'), 'us': ('u superficie (este)', 'm/s'),
              'vs': ('v superficie (norte)', 'm/s'), 'ub': ('u fondo (este)', 'm/s'), 'vb': ('v fondo (norte)', 'm/s'),
              'T_s': ('Temperatura (superficie, TELEMAC-3D)', '°C'), 'T_b': ('Temperatura (fondo, TELEMAC-3D)', '°C'),
              'S_s': ('Salinidad (superficie, TELEMAC-3D)', 'psu'), 'S_b': ('Salinidad (fondo, TELEMAC-3D)', 'psu'),
              'strat': ('Estratificación Δρ fondo − superficie (TELEMAC-3D)', 'kg/m³')}
    for key in ('T_s', 'T_b', 'S_s', 'S_b', 'strat'):
        if key in telk:
            series[key] = np.where(wetT, telk[key], 0.0)
    for k, sp in enumerate(ctx['tracers']):
        nm = sp.get('name') or f'Especie {k + 1}'
        for suf, lv in (('', 'media en la columna'), ('_s', 'superficie'), ('_b', 'fondo')):
            series[f'c{k}{suf}'] = np.where(wetT, telk[f'c{k}{suf}'], 0.0)
            labels[f'c{k}{suf}'] = (f'{nm} ({lv}, TELEMAC-3D)', sp.get('unit') or 'mg/L')
    fields = [{'key': k, 'label': labels[k][0], 'unit': labels[k][1], 'series': True} for k in series]
    fields.append({'key': 'depth', 'label': 'Profundidad (batimetría)', 'unit': 'm'})
    extra = {k: v[-1] for k, v in series.items()}
    extra['depth'] = mesh.depth
    ts = {'times': [float(tt[i]) for i in pick], 'fields': {k: v[pick] for k, v in series.items()}}
    con = None
    if ker:
        con = contrast3d(nodes, tris, telk, ker, h_dry, model, probes=ctx['probes'], species=ctx['tracers'],
                         outfalls=outfalls, tel_raw=tel, ker_profiles=ker_probes)
        wetf = (np.asarray(ker['H'])[-1] > h_dry) & (telk['H'][-1] > h_dry)
        for key, lab in (('eta', 'η'), ('S_s', 'S superficie'), ('S_b', 'S fondo'), ('T_s', 'T superficie'),
                         ('T_b', 'T fondo'), ('strat', 'Δρ')):
            if key in ker and key in telk:
                extra[f'd{key}'] = np.where(wetf, telk[key][-1] - np.asarray(ker[key])[-1], 0.0)
                fields.append({'key': f'd{key}', 'label': f'{lab}: TELEMAC-3D − kernel', 'unit': labels[key][1]})
        for k, sp in enumerate(ctx['tracers']):
            if f'c{k}' in ker:
                extra[f'dc{k}'] = np.where(wetf, telk[f'c{k}'][-1] - np.asarray(ker[f'c{k}'])[-1], 0.0)
                fields.append({'key': f'dc{k}', 'label': f'{sp.get("name") or k + 1} (columna): TELEMAC-3D − kernel',
                               'unit': sp.get('unit') or 'mg/L'})
    A = 0.5 * np.abs((nodes[tris[:, 1], 0] - nodes[tris[:, 0], 0]) * (nodes[tris[:, 2], 1] - nodes[tris[:, 0], 1])
                     - (nodes[tris[:, 1], 1] - nodes[tris[:, 0], 1]) * (nodes[tris[:, 2], 0] - nodes[tris[:, 0], 0]))
    vol0 = info.get('volume_initial')
    tm = {'version': info.get('version'), 'wall_s': info['wall_s'], 'command': info.get('command'),
          'solver': 'telemac3d', 'dt_s': model['dt'], 'n_steps': model['n_steps'], 'nodes': len(nodes),
          'elements': len(tris), 'layers': model['layers'], 'planes': model['nplan'], 'liquid': model['liquid'],
          'notes': model['notes'],
          'volume_error': (info['volume_lost'] / vol0) if info.get('volume_lost') is not None and vol0 else None,
          'volume_initial_m3': vol0, 'volume_final_m3': info.get('volume_final'),
          'tracer_lost': info.get('tracer_lost'), 'tracers': model['names'],
          'tracer_lost_rel': [lo / ini if ini else None for lo, ini in
                              zip(info.get('tracer_lost') or [], info.get('tracer_initial') or [])],
          'volume_final_p1_m3': p1_mass(tris, A, telk['H'][-1]),
          'waqtel': 'waq.cas' in model['files'], 'scheme': 'EF prismas σ, hidrostático, ecuación de ondas '
          'semi-implícita, características (velocidades), MURD PSI (trazadores)', 'three_d': True,
          'adapter_version': TELEMAC_ADAPTER_VERSION}
    nodes3 = np.column_stack([nodes, np.zeros(len(nodes))])
    s_ = {'physics': ['shallow_water'], 'n_nodes': len(nodes), 'n_elements': len(tris) * model['layers'],
          'n_dof': (1 + 2 * model['layers'] + len(model['names']) * model['layers']) * len(nodes),
          'element_type': 'PRISM6', 'converged': True, 'n_iterations': model['n_steps'],
          'final_residual': tm['volume_error'], 'solver_method': 'telemac3d',
          'wall_time_s': round(info['wall_s'], 3), 'material_model': 'shallow_water_3d',
          'mesh_hash': mesh_hash(nodes, tris),
          'result_hash': array_hash(np.concatenate([telk['H'][-1], telk['us'][-1]])),
          'shallow_water': {'times': ts['times'], 'frame': mesh.frame.to_dict() if mesh.frame else None,
                            'mesh_key': mesh.key, 'boundary_info': mesh.boundary_info},
          'telemac': tm, 'extra_fields': fields}
    if con:
        s_['contrast'] = con
    return {'extra_fields': extra, 'time_series': ts, 'surface_triangles': tris.tolist(), 'nodes': nodes3.tolist(),
            'elements': tris.tolist(), 'summary': s_,
            'solve_info': {'method': 'telemac3d', 'converged': True, 'final_residual': tm['volume_error']}}
