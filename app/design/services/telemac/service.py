"""TELEMAC-2D (+ WAQTEL decay) as a solver run from the job queue (FASE 10.8): contrast of a shallow-water run.

``POST /api/design/solver/<run_id>/telemac`` [{settings: {dt | courant}}] → SimulationRun ``purpose='telemac'``
(parent = the kernel run) + job ``telemac.solve`` (queue solve). The job reads the study's 2-D mesh from the cache
(``sw_run.setup``: the same boundaries, Manning per cell, Coriolis, wind, tracers, outfalls and probes as the kernel),
writes the TELEMAC case (``case.build``: same nodes and triangles, P1 bed), runs ``telemac2d.py`` (``command()``:
``TELEMAC_COMMAND``, else ``telemac2d.py`` on PATH, else Docker image ``TELEMAC_DOCKER_IMAGE`` = caeviewer-telemac) and
reads the results file. TELEMAC is a finite-element code (semi-implicit wave equation, characteristics for the
velocities, NERD for the tracers): its fields live on the mesh nodes, so the contrast is **at the nodes** against
the kernel's nodal fields (area-weighted cell averages), at every output time, wet nodes in both only.

Summary ``telemac`` {version, wall_s, command, dt, n_steps, liquid boundaries, notes, volume error} + ``contrast``
{kind shallow_water, eta {max_abs, rms, scale (kernel η range), rel_max, rel_rms}, speed {…, scale = kernel max
speed}, volume (final, both), wet area, species [max / rms vs the kernel's range, mass ∫H c both], probes (η and
|u| curves at the kernel's output times)}. Fields on the kernel's mesh: eta, speed, H, u, v (+ c<k>) series and
``deta`` / ``dspeed`` (/ ``dc<k>``) = TELEMAC − kernel at the final time.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time

import numpy as np

from . import case as tc
from . import selafin

TELEMAC_ADAPTER_VERSION = 1
DEFAULT_IMAGE = 'caeviewer-telemac'
DEFAULT_TIMEOUT_S = 3600
SOURCE_EXCLUSION = 2.0       # mesh edges around an outfall left out of the tracer contrast (node vs cell source)


class TelemacError(RuntimeError):
    pass


def _cfg(key, default=None):
    try:
        from flask import current_app
        v = current_app.config.get(key)
        if v:
            return v
    except RuntimeError:
        pass
    return os.environ.get(key, default)


CODES = {'telemac2d': ('TELEMAC_COMMAND', 't2d.cas', 'res.slf'),
         'telemac3d': ('TELEMAC3D_COMMAND', 't3d.cas', 'res3d.slf')}


def command(work: str, code: str = 'telemac2d') -> list:
    key, cas, _ = CODES[code]
    explicit = _cfg(key)
    if explicit:
        return str(explicit).split() + [cas]
    exe = shutil.which(f'{code}.py')
    if exe:
        return [exe, cas]
    if shutil.which('docker'):
        return ['docker', 'run', '--rm', '-v', f'{os.path.abspath(work)}:/work', _cfg('TELEMAC_DOCKER_IMAGE', DEFAULT_IMAGE),
                'bash', '-c', f'cd /work && {code}.py {cas}']
    raise TelemacError('TELEMAC no está disponible en este worker: instala OpenTELEMAC (telemac2d.py en el PATH), '
                       'define TELEMAC_COMMAND o construye la imagen Docker caeviewer-telemac '
                       '(docker/telemac.Dockerfile).')


def available() -> dict:
    try:
        cmd = command(tempfile.gettempdir())
    except TelemacError as e:
        return {'available': False, 'reason': str(e)}
    if cmd[0] == 'docker':
        img = _cfg('TELEMAC_DOCKER_IMAGE', DEFAULT_IMAGE)
        try:
            r = subprocess.run(['docker', 'image', 'inspect', img], capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return {'available': False, 'reason': 'docker no responde'}
        if r.returncode != 0:
            return {'available': False, 'reason': f'imagen {img} no construida'}
    return {'available': True, 'via': 'docker' if cmd[0] == 'docker' else 'local', 'command': cmd[0]}


def check(spec: dict) -> None:
    """What the contrast cannot represent, without building the mesh (→ 422 ``telemac_unsupported``)."""
    mat = spec.get('material') or {}
    if spec.get('mesh_source') != 'domain_2d' or mat.get('type') != 'shallow_water':
        raise TelemacError('TELEMAC-2D contrasta estudios de aguas someras sobre un dominio 2D del modo Mapa.')
    if int(mat.get('layers') or 1) > 1:
        from .service3d import check3d
        check3d(spec)                                  # σ layers → TELEMAC-3D
    if (mat.get('dispersion') or {}).get('model', 'constant') != 'constant':
        raise TelemacError('TELEMAC: la dispersión de Elder no tiene equivalente en el contraste (difusividad constante).')
    for ld in spec.get('loads') or []:
        if 'outfall' in ld and (ld['outfall'] or {}).get('near_field'):
            raise TelemacError(f'TELEMAC: el vertido «{ld.get("label")}» usa el modelo de campo cercano: no soportado en el '
                        'contraste.')
        if 'wind' in ld and (ld['wind'] or {}).get('forcing_dataset'):
            raise TelemacError('TELEMAC: el contraste solo admite viento constante (sin serie temporal).')
        if 'outfall' in ld:
            o = ld['outfall'] or {}
            if o.get('t_off_s') is not None:
                raise TelemacError(f'TELEMAC: vertido «{ld.get("label")}» con apagado: no soportado en el contraste.')
            if not float(o.get('Q') or 0) > 0:
                raise TelemacError(f'TELEMAC: el vertido «{ld.get("label")}» necesita caudal > 0.')
            if o.get('mass_rate') is not None:
                raise TelemacError('TELEMAC: vertido con caudal másico explícito: no soportado en el contraste.')


def run_case(work: str, timeout: float | None = None, code: str = 'telemac2d') -> dict:
    cmd = command(work, code)
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=work, capture_output=True, text=True, errors='replace',
                           timeout=float(timeout or _cfg('TELEMAC_TIMEOUT_S', DEFAULT_TIMEOUT_S)))
    except subprocess.TimeoutExpired:
        raise TelemacError('TELEMAC superó el tiempo máximo.') from None
    wall = time.perf_counter() - t0
    out = (r.stdout or '') + (r.stderr or '')
    open(os.path.join(work, 'listing.txt'), 'w', encoding='utf-8').write(out)
    if r.returncode != 0 or 'CORRECT END OF RUN' not in out or not os.path.exists(os.path.join(work, CODES[code][2])):
        i = max(out.rfind('PLANTE'), out.rfind('ERROR'), out.rfind('Error'))
        msg = ' '.join(out[max(i - 800, 0):i + 300].split()) if i >= 0 else ' '.join(out[-600:].split())
        first = re.search(r'LINE:\s*\d+\s+ERROR:.*', out)          # DAMOCLES: the cause, before its retries
        if first:
            msg = ' '.join(first.group(0).split()) + ' … ' + msg[-500:]
        raise TelemacError(f'{code} terminó con código {r.returncode}: {msg[-900:]}')
    return {'wall_s': wall, 'command': cmd[0], **parse_listing(out)}


def parse_listing(out: str) -> dict:
    v = re.search(r'[23]D\s+VERSION\s+([\d.]+)', out)
    nliq = re.search(r'THERE IS\s+(\d+)\s+LIQUID BOUNDARIES', out)
    begins = [int(x) for x in re.findall(r'BEGINS AT BOUNDARY POINT:\s*\d+\s*,\s*WITH GLOBAL NUMBER:\s*(\d+)', out)]
    ends = [int(x) for x in re.findall(r'ENDS AT BOUNDARY POINT:\s*\d+\s*,\s*WITH GLOBAL NUMBER:\s*(\d+)', out)]
    n = int(nliq.group(1)) if nliq else 0

    def num(pat):
        m = re.findall(pat, out)
        return float(m[-1].replace('D', 'E')) if m else None
    return {'version': v.group(1) if v else None, 'n_liquid': n,
            'liquid_begin_end': list(zip(begins[:n], ends[:n])),
            'volume_error': num(r'RELATIVE ERROR CUMULATED ON VOLUME:\s*([-\d.EeD+]+)'),
            'volume_initial': num(r'INITIAL VOLUME\s*:\s*([-\d.EeD+]+)'),
            'volume_final': num(r'FINAL VOLUME\s*:\s*([-\d.EeD+]+)'),
            'volume_entered': num(r'VOLUME THAT ENTERED THE DOMAIN:\s*([-\d.EeD+]+)'),
            'volume_lost': num(r'TOTAL VOLUME LOST\s*:\s*([-\d.EeD+]+)'),
            'tracer_initial': [float(x.replace('D', 'E')) for x in
                               re.findall(r'INITIAL QUANTITY OF TRACER\s*:\s*([-\d.EeD+]+)', out)],
            'tracer_lost': [float(x.replace('D', 'E')) for x in
                            re.findall(r'TOTAL QUANTITY OF TRACER LOST\s*:\s*([-\d.EeD+]+)', out)],
            'ill_posed_warnings': out.count('ILL-POSED PROBLEM')}


def check_liquid(model: dict, info: dict) -> None:
    """TELEMAC's own numbering of the liquid boundaries must be the one the files were written for."""
    if info['n_liquid'] != len(model['liquid']):
        raise TelemacError(f'TELEMAC encontró {info["n_liquid"]} contornos líquidos y el caso se escribió para '
                           f'{len(model["liquid"])}.')
    for j, ((b, e), lb) in enumerate(zip(info['liquid_begin_end'], model['liquid'])):
        if (b, e) != (lb['first'] + 1, lb['last'] + 1):
            raise TelemacError(f'Contorno líquido {j + 1}: TELEMAC lo numera de {b} a {e}, el caso de '
                               f'{lb["first"] + 1} a {lb["last"] + 1}.')


def read_results(work: str, ns: int) -> dict:
    r = selafin.read(os.path.join(work, 'res.slf'))
    names = [n.upper() for n, _ in r['names']]

    def var(*cands):
        for c in cands:
            if c in names:
                return r['values'][:, names.index(c)]
        raise TelemacError(f'El fichero de resultados de TELEMAC no tiene {cands[0]} ({", ".join(names)}).')
    out = {'times': r['times'], 'u': var('VELOCITY U', 'VITESSE U'), 'v': var('VELOCITY V', 'VITESSE V'),
           'H': var('WATER DEPTH', 'HAUTEUR D\'EAU'), 'eta': var('FREE SURFACE', 'SURFACE LIBRE')}
    out['c'] = [var(f'TRACER{s + 1}') for s in range(ns)]
    return out


def p1_mass(tris, A, H, c=None):
    """∫H (or ∫H c) of P1 fields: exact (mass matrix A/12 (1 + δij))."""
    if c is None:
        return float(np.sum(A * H[tris].mean(1)))
    Ht, ct = H[tris], c[tris]
    return float(np.sum(A / 12.0 * ((Ht * ct).sum(1) + Ht.sum(1) * ct.sum(1))))


def _p1_at(nodes, tris, pts):
    """(element, barycentric) of each point (clipped to the nearest triangle when outside)."""
    from scipy.spatial import cKDTree
    a, b, c = (nodes[tris[:, k]] for k in range(3))
    cen = (a + b + c) / 3.0
    tree = cKDTree(cen)
    out = []
    for p in np.asarray(pts, float):
        _, cand = tree.query(p, k=min(32, len(tris)))
        best = None
        for e in np.atleast_1d(cand):
            T = np.column_stack([b[e] - a[e], c[e] - a[e]])
            l12 = np.linalg.solve(T, p - a[e])
            lam = np.array([1 - l12.sum(), l12[0], l12[1]])
            if lam.min() >= -1e-9:
                best = (int(e), lam)
                break
            if best is None or lam.min() > best[1].min():
                best = (int(e), lam)
        e, lam = best
        lam = np.clip(lam, 0, None)
        out.append((e, lam / lam.sum()))
    return out


def contrast(nodes, tris, tel: dict, ker: dict, h_dry: float, probes=None, species=None, outfalls=None) -> dict:
    """``tel`` / ``ker`` {times, eta, H, u, v (nt, npoin), c [ns × (nt, npoin)]} (the kernel at its output times;
    TELEMAC picked at the nearest times) → contrast dict."""
    tt, kt = np.asarray(tel['times']), np.asarray(ker['times'])
    pick = [int(np.argmin(np.abs(tt - t))) for t in kt]
    A = 0.5 * np.abs((nodes[tris[:, 1], 0] - nodes[tris[:, 0], 0]) * (nodes[tris[:, 2], 1] - nodes[tris[:, 0], 1])
                     - (nodes[tris[:, 1], 1] - nodes[tris[:, 0], 1]) * (nodes[tris[:, 2], 0] - nodes[tris[:, 0], 0]))
    eK, eT = np.asarray(ker['eta']), tel['eta'][pick]
    HK, HT = np.asarray(ker['H']), tel['H'][pick]
    wet = (HK > h_dry) & (HT > h_dry)
    de = (eT - eK)[wet]
    rng = float(np.ptp(eK[HK > h_dry])) if (HK > h_dry).any() else 0.0
    depth_scale = float(np.mean(HK[HK > h_dry])) if (HK > h_dry).any() else 1.0
    scale = rng if rng > 1e-6 * depth_scale else depth_scale
    sK = np.hypot(ker['u'], ker['v'])
    du = np.hypot(tel['u'][pick] - ker['u'], tel['v'][pick] - ker['v'])[wet]
    sscale = float(sK[HK > h_dry].max()) if (HK > h_dry).any() else 0.0
    out = {'kind': 'shallow_water', 'n_nodes': len(nodes), 'n_times': len(kt), 'times_matched_max_dt_s':
           float(np.max(np.abs(tt[pick] - kt))),
           'eta': {'max_abs_m': float(np.abs(de).max()) if de.size else 0.0,
                   'rms_m': float(np.sqrt(np.mean(de ** 2))) if de.size else 0.0, 'scale_m': scale,
                   'scale_kind': 'range' if rng > 1e-6 * depth_scale else 'depth'},
           'speed': {'max_abs_m_s': float(du.max()) if du.size else 0.0,
                     'rms_m_s': float(np.sqrt(np.mean(du ** 2))) if du.size else 0.0, 'scale_m_s': sscale},
           'wet_mismatch_nodes_final': int(np.sum((HK[-1] > h_dry) != (HT[-1] > h_dry))),
           'volume_kernel_final_m3': p1_mass(tris, A, HK[-1]), 'volume_telemac_final_m3': p1_mass(tris, A, HT[-1])}
    out['eta']['rel_max'] = out['eta']['max_abs_m'] / scale
    out['eta']['rel_rms'] = out['eta']['rms_m'] / scale
    out['speed']['rel_max'] = out['speed']['max_abs_m_s'] / sscale if sscale > 0 else None
    out['speed']['rel_rms'] = out['speed']['rms_m_s'] / sscale if sscale > 0 else None
    out['rel_volume'] = (out['volume_telemac_final_m3'] / out['volume_kernel_final_m3'] - 1
                         if out['volume_kernel_final_m3'] > 0 else None)
    out['rel_max'] = out['eta']['rel_max']
    out['rel_rms'] = out['eta']['rel_rms']
    sp = []
    E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    h_mean = float(np.linalg.norm(nodes[E[:, 0]] - nodes[E[:, 1]], axis=1).mean())
    keep = np.ones(len(nodes), bool)
    for o in outfalls or []:
        keep &= np.linalg.norm(nodes - np.asarray(o['xy'], float), axis=1) > SOURCE_EXCLUSION * h_mean
    for s, spc in enumerate(species or []):
        cK, cT = np.asarray(ker['c'][s]), tel['c'][s][pick]
        m = wet & keep[None, :]
        dc = (cT - cK)[m]
        crng = float(np.ptp(cK[HK > h_dry])) or 1.0
        row = {'species': spc.get('name') or f'Especie {s + 1}', 'unit': spc.get('unit') or 'mg/L', 'range': crng,
               'max_abs_dc': float(np.abs(dc).max()) if dc.size else 0.0,
               'rms_dc': float(np.sqrt(np.mean(dc ** 2))) if dc.size else 0.0,
               'mass_kernel': p1_mass(tris, A, HK[-1], cK[-1]), 'mass_telemac': p1_mass(tris, A, HT[-1], cT[-1]),
               'excluded_near_sources': int((~keep).sum())}
        row['rel_max'] = row['max_abs_dc'] / crng
        row['rel_rms'] = row['rms_dc'] / crng
        row['rel_mass'] = row['mass_telemac'] / row['mass_kernel'] - 1 if abs(row['mass_kernel']) > 0 else None
        sp.append(row)
    if sp:
        out['species'] = sp
    if probes:
        loc = _p1_at(nodes, tris, [p['xy'] for p in probes])
        rows = []
        for p, (e, lam) in zip(probes, loc):
            conn = tris[e]
            ek, et_ = eK[:, conn] @ lam, eT[:, conn] @ lam
            sk = sK[:, conn] @ lam
            st_ = np.hypot(tel['u'][pick][:, conn] @ lam, tel['v'][pick][:, conn] @ lam)
            rows.append({'label': p.get('label'), 'xy': list(map(float, p['xy'])),
                         'max_abs_deta_m': float(np.abs(et_ - ek).max()),
                         'eta_range_kernel_m': float(np.ptp(ek)), 'eta_range_telemac_m': float(np.ptp(et_)),
                         'max_speed_kernel_m_s': float(sk.max()), 'max_speed_telemac_m_s': float(st_.max()),
                         'curve': [[float(t), float(a), float(b), float(c), float(d)]
                                   for t, a, b, c, d in zip(kt, ek, et_, sk, st_)]})
        out['probes'] = rows
    return out


def _kernel_series(path: str, ns: int) -> dict:
    import h5py
    out = {}
    with h5py.File(path, 'r') as f:
        for key in ['eta', 'H', 'u', 'v'] + [f'c{s}' for s in range(ns)]:
            g = f[f'fields/x_{key}']
            steps = sorted(int(k.split('_')[1]) for k in g.keys())
            out[key] = np.stack([np.asarray(g[f'step_{k}'][:], float) for k in steps])
            if 'times' in g.attrs:
                out['times'] = list(map(float, g.attrs['times']))
    out['c'] = [out.pop(f'c{s}') for s in range(ns)]
    return out


def build_result(mesh, model: dict, tel: dict, ker: dict | None, ctx: dict, info: dict, outfalls: list) -> dict:
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    nodes, tris = mesh.nodes, mesh.tris
    ns = model['ns']
    tracers = ctx['tracers']
    k_times = ker['times'] if ker else list(map(float, tel['times']))
    tt = np.asarray(tel['times'])
    pick = [int(np.argmin(np.abs(tt - t))) for t in k_times]
    sp = np.hypot(tel['u'], tel['v'])
    fields = [{'key': 'eta', 'label': 'Nivel η (TELEMAC)', 'unit': 'm', 'series': True},
              {'key': 'speed', 'label': 'Velocidad |u| (TELEMAC)', 'unit': 'm/s', 'series': True},
              {'key': 'H', 'label': 'Calado H (TELEMAC)', 'unit': 'm', 'series': True},
              {'key': 'u', 'label': 'u (este)', 'unit': 'm/s', 'series': True},
              {'key': 'v', 'label': 'v (norte)', 'unit': 'm/s', 'series': True},
              {'key': 'depth', 'label': 'Profundidad (batimetría)', 'unit': 'm'}]
    h_dry = ctx['params']['h_dry']
    eta_disp = np.where(tel['H'] > h_dry, tel['eta'], -mesh.depth[None, :])       # dry: ground level, as the kernel
    extra = {'eta': eta_disp[-1], 'speed': sp[-1], 'H': tel['H'][-1], 'u': tel['u'][-1], 'v': tel['v'][-1],
             'depth': mesh.depth}
    ts = {'times': [float(tt[i]) for i in pick],
          'fields': {'eta': eta_disp[pick], 'speed': sp[pick], 'H': tel['H'][pick], 'u': tel['u'][pick],
                     'v': tel['v'][pick]}}
    for s in range(ns):
        nm = tracers[s].get('name') or f'Especie {s + 1}'
        unit = tracers[s].get('unit') or 'mg/L'
        c = np.where(tel['H'] > h_dry, tel['c'][s], 0.0)
        fields.append({'key': f'c{s}', 'label': f'{nm} (TELEMAC)', 'unit': unit, 'series': True})
        extra[f'c{s}'] = c[-1]
        ts['fields'][f'c{s}'] = c[pick]
    con = None
    if ker:
        con = contrast(nodes, tris, tel, ker, h_dry, probes=ctx['probes'], species=tracers, outfalls=outfalls)
        wetf = (ker['H'][-1] > h_dry) & (tel['H'][-1] > h_dry)
        extra['deta'] = np.where(wetf, tel['eta'][-1] - ker['eta'][-1], 0.0)
        extra['dspeed'] = np.where(wetf, sp[-1] - np.hypot(ker['u'][-1], ker['v'][-1]), 0.0)
        fields += [{'key': 'deta', 'label': 'η: TELEMAC − kernel', 'unit': 'm'},
                   {'key': 'dspeed', 'label': '|u|: TELEMAC − kernel', 'unit': 'm/s'}]
        for s in range(ns):
            extra[f'dc{s}'] = np.where(wetf, tel['c'][s][-1] - ker['c'][s][-1], 0.0)
            fields.append({'key': f'dc{s}', 'label': f'{tracers[s].get("name") or s + 1}: TELEMAC − kernel',
                           'unit': tracers[s].get('unit') or 'mg/L'})
    tm = {'version': info.get('version'), 'wall_s': info['wall_s'], 'command': info.get('command'),
          'solver': 'telemac2d', 'dt_s': model['dt'], 'n_steps': model['n_steps'], 'nodes': len(nodes),
          'elements': len(tris), 'liquid': model['liquid'], 'notes': model['notes'],
          'volume_error': info.get('volume_error'), 'volume_initial_m3': info.get('volume_initial'),
          'volume_final_m3': info.get('volume_final'), 'ill_posed_warnings': info.get('ill_posed_warnings'),
          'waqtel': 'waq.cas' in model['files'], 'scheme': 'EF: ecuación de ondas semi-implícita, características '
          '(velocidades), NERD (trazadores)', 'adapter_version': TELEMAC_ADAPTER_VERSION}
    nodes3 = np.column_stack([nodes, np.zeros(len(nodes))])
    s_ = {'physics': ['shallow_water'], 'n_nodes': len(nodes), 'n_elements': len(tris), 'n_dof': (3 + ns) * len(nodes),
          'element_type': 'TRI3', 'converged': True, 'n_iterations': model['n_steps'],
          'final_residual': info.get('volume_error'), 'solver_method': 'telemac2d',
          'wall_time_s': round(info['wall_s'], 3), 'material_model': 'shallow_water',
          'mesh_hash': mesh_hash(nodes, tris), 'result_hash': array_hash(np.concatenate([tel['H'][-1], tel['u'][-1]])),
          'shallow_water': {'times': ts['times'], 'frame': mesh.frame.to_dict() if mesh.frame else None,
                            'mesh_key': mesh.key, 'boundary_info': mesh.boundary_info},
          'telemac': tm, 'extra_fields': fields}
    if con:
        s_['contrast'] = con
    return {'extra_fields': extra, 'time_series': ts, 'surface_triangles': tris.tolist(), 'nodes': nodes3.tolist(),
            'elements': tris.tolist(), 'summary': s_,
            'solve_info': {'method': 'telemac2d', 'converged': True, 'final_residual': info.get('volume_error')}}


def run_hash(parent_hash: str, settings: dict | None = None) -> str:
    extra = ''
    if settings:
        import json
        extra = ':' + json.dumps(settings, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(f'{parent_hash}:telemac:{TELEMAC_ADAPTER_VERSION}{extra}'.encode()).hexdigest()


def model_from_context(ctx: dict, settings: dict | None = None) -> tuple[dict, list]:
    """``sw_run.setup`` context → (case model, outfalls [{xy, Q, c, label}])."""
    mesh = ctx['mesh']
    outf = []
    for o in ctx['outfalls']:
        raw = o['raw']
        x, y = mesh.frame.from_lonlat([raw['lon']], [raw['lat']])
        outf.append({'xy': [float(x[0]), float(y[0])], 'Q': o['Q'], 'c': list(np.asarray(raw.get('c') or [], float)),
                     'label': o['label'], 't_off': raw.get('t_off_s')})
    params = {**ctx['params'], 'manning': ctx['manning']}
    model = tc.build(mesh.nodes, mesh.tris, mesh.depth, mesh.boundary, ctx['bnd'], params, t_end=ctx['t_end'],
                     n_out=ctx['n_out'], eta0=ctx['eta0'], wind=ctx['wind'], tracers=ctx['tracers'], outfalls=outf,
                     settings=settings)
    return model, outf


def solve(run_id: str, progress=None) -> dict:
    from flask import current_app
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    from app.design.services.fem import sw_run
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.post.data import run_path
    from app.design.services.traceability.hasher import mesh_hash
    emit = progress or (lambda p, m: None)
    run = db.session.get(SimulationRun, run_id)
    if run is None:
        raise TelemacError(f'Run {run_id} no encontrado.')
    parent = db.session.get(SimulationRun, run.parent_run_id) if run.parent_run_id else None
    if parent is None or parent.status != 'done':
        raise TelemacError('El run del kernel de referencia no existe o no ha terminado.')
    kernel = FEMKernel()
    kernel._update_run(run_id, 'running')
    try:
        spec = dict(parent.solver_config or {})
        settings = ((run.solver_config or {}).get('external') or {}).get('telemac')
        check(spec)
        emit(5, 'malla 2D del estudio')
        ctx = sw_run.setup(spec, lambda p, m: emit(5 + p * 0.1, m), run.tier or 0, lambda *a: None,
                           lambda ns: 3 + ns)
        mesh = ctx['mesh']
        if parent.mesh_hash and mesh_hash(mesh.nodes, mesh.tris) != parent.mesh_hash:
            raise TelemacError('La malla 2D no coincide con la del run del kernel: vuelve a simular el estudio.')
        three_d = int((spec.get('material') or {}).get('layers') or 1) > 1
        code = 'telemac3d' if three_d else 'telemac2d'
        emit(15, f'escribiendo el caso {"TELEMAC-3D" if three_d else "TELEMAC-2D"}')
        try:
            if three_d:
                from . import service3d as s3
                model, outf = s3.model3d_from_context(ctx, spec, settings)
            else:
                model, outf = model_from_context(ctx, settings)
        except tc.ModelError as e:
            raise TelemacError(str(e)) from None
        work = tempfile.mkdtemp(prefix='telemac_')
        try:
            tc.write(model, work)
            emit(25, f'{code} en marcha ({mesh.n_nodes:,} nodos, {model["n_steps"]:,} pasos de '
                     f'{model["dt"]:.3g} s)')
            info = run_case(work, code=code)
            check_liquid(model, info)
            tel = s3.read_results3d(work, model) if three_d else read_results(work, model['ns'])
        finally:
            if not _cfg('TELEMAC_KEEP_WORKDIR'):
                shutil.rmtree(work, ignore_errors=True)
            else:
                emit(80, f'carpeta de trabajo conservada: {work}')
        emit(85, 'contraste con el kernel')
        if three_d:
            try:
                ker = s3._kernel_series3d(run_path(parent), s3.kernel_keys(model))
            except Exception:                                  # noqa: BLE001
                ker = None
            kp = ((parent.summary or {}).get('shallow_water') or {}).get('probes')
            result = s3.build_result3d(mesh, model, tel, ker, ctx, info, outf, ker_probes=kp)
        else:
            try:
                ker = _kernel_series(run_path(parent), model['ns'])
            except Exception:                                  # noqa: BLE001
                ker = None
            result = build_result(mesh, model, tel, ker, ctx, info, outf)
        result['summary']['contrast_of'] = str(parent.id)
        kernel._save_results(run_id, result, current_app)
        kernel._update_run(run_id, 'done', result)
        emit(100, 'hecho')
        return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
    except Exception as e:
        kernel._update_run(run_id, 'failed', error=str(e))
        raise
