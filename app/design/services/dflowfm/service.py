"""D-Flow FM (Delft3D FM Suite, Deltares) as a solver run from the job queue (FASE 10.8): contrast of a 2-D
shallow-water run.

``POST /api/design/solver/<run_id>/dflowfm`` [{settings: {dt_max | cfl}}] → SimulationRun ``purpose='dflowfm'``
(parent = the kernel run) + job ``dflowfm.solve`` (queue solve). The job reads the study's 2-D mesh (``sw_run.setup``:
the same boundaries, Manning, Coriolis, wind, tracers, outfalls and probes as the kernel), writes the D-Flow FM case
(``case.build``: same nodes and triangles), runs ``dflowfm`` (``command()``: ``DFLOWFM_COMMAND``, else ``dflowfm`` on
PATH, else Docker image ``DFLOWFM_DOCKER_IMAGE`` = caeviewer-dflowfm, built from Deltares' sources:
``docker/dflowfm.Dockerfile``) and reads the map file. D-Flow FM keeps one water level per triangle like the kernel:
both codes' cell values go to the nodes the same way (area-weighted average, η over wet cells, as ``sw_run``) and the
contrast is the TELEMAC one (``telemac.service.contrast``: η relative to the kernel's range, speed relative to its
maximum, species relative to their range, probes), plus the exact cell volumes / tracer masses of both codes.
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

from . import case as dc

DFLOWFM_ADAPTER_VERSION = 1
DEFAULT_IMAGE = 'caeviewer-dflowfm'
DEFAULT_TIMEOUT_S = 3600


class DflowfmError(RuntimeError):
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


def command(work: str) -> list:
    explicit = _cfg('DFLOWFM_COMMAND')
    if explicit:
        return str(explicit).split() + ['--autostartstop', 'fm.mdu']
    exe = shutil.which('dflowfm')
    if exe:
        return [exe, '--autostartstop', 'fm.mdu']
    docker = shutil.which('docker')
    if docker:
        return [docker, 'run', '--rm', '-v', f'{os.path.abspath(work)}:/work', '-w', '/work',
                _cfg('DFLOWFM_DOCKER_IMAGE', DEFAULT_IMAGE), 'dflowfm', '--autostartstop', 'fm.mdu']
    raise DflowfmError('D-Flow FM no está disponible en este worker: instala Delft3D FM (dflowfm en el PATH), define '
                       'DFLOWFM_COMMAND o construye la imagen Docker caeviewer-dflowfm (docker/dflowfm.Dockerfile).')


def available() -> dict:
    try:
        cmd = command(tempfile.gettempdir())
    except DflowfmError as e:
        return {'available': False, 'reason': str(e)}
    via_docker = os.path.splitext(os.path.basename(cmd[0]))[0].lower() == 'docker'
    if via_docker:
        img = _cfg('DFLOWFM_DOCKER_IMAGE', DEFAULT_IMAGE)
        try:                                         # `docker image inspect <name>` misses images on Docker 29
            r = subprocess.run([cmd[0], 'images', '-q', img], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return {'available': False, 'reason': 'docker no responde'}
        if r.returncode != 0 or not r.stdout.strip():
            return {'available': False, 'reason': f'imagen {img} no construida'}
    return {'available': True, 'via': 'docker' if via_docker else 'local', 'command': cmd[0]}


def check(spec: dict) -> None:
    """What the contrast cannot represent, without building the mesh (→ 422 ``dflowfm_unsupported``)."""
    mat = spec.get('material') or {}
    if spec.get('mesh_source') != 'domain_2d' or mat.get('type') != 'shallow_water':
        raise DflowfmError('D-Flow FM contrasta estudios de aguas someras sobre un dominio 2D del modo Mapa.')
    if int(mat.get('layers') or 1) > 1:
        from .service3d import check3d
        check3d(spec)                                  # σ layers → Kmx layers (service3d)
    trs = mat.get('tracers') or []
    if len({round(float(t.get('D') or 0.0), 12) for t in trs}) > 1:
        raise DflowfmError('D-Flow FM usa una sola difusividad horizontal para todos los trazadores: las especies '
                           'tienen D distintas.')
    if (mat.get('dispersion') or {}).get('model', 'constant') != 'constant':
        raise DflowfmError('D-Flow FM: la dispersión de Elder no tiene equivalente en el contraste (difusividad constante).')
    for ld in spec.get('loads') or []:
        if 'outfall' in ld and (ld['outfall'] or {}).get('near_field'):
            raise DflowfmError(f'D-Flow FM: el vertido «{ld.get("label")}» usa el modelo de campo cercano: no soportado en el '
                        'contraste.')
        if 'wind' in ld and (ld['wind'] or {}).get('forcing_dataset'):
            raise DflowfmError('D-Flow FM: el contraste solo admite viento constante (sin serie temporal).')
        if 'outfall' in ld:
            o = ld['outfall'] or {}
            if o.get('t_off_s') is not None:
                raise DflowfmError(f'D-Flow FM: vertido «{ld.get("label")}» con apagado: no soportado en el contraste.')
            if not float(o.get('Q') or 0) > 0:
                raise DflowfmError(f'D-Flow FM: el vertido «{ld.get("label")}» necesita caudal > 0.')
            if o.get('mass_rate') is not None:
                raise DflowfmError('D-Flow FM: vertido con caudal másico explícito: no soportado en el contraste.')


def run_case(work: str, timeout: float | None = None) -> dict:
    cmd = command(work)
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=work, capture_output=True, text=True, errors='replace',
                           timeout=float(timeout or _cfg('DFLOWFM_TIMEOUT_S', DEFAULT_TIMEOUT_S)))
    except subprocess.TimeoutExpired:
        raise DflowfmError('D-Flow FM superó el tiempo máximo.') from None
    except OSError as e:
        raise DflowfmError(f'D-Flow FM: no se pudo lanzar {cmd[0]} ({e}); PATH del worker: '
                           f'{os.environ.get("PATH", "")[:600]}') from None
    wall = time.perf_counter() - t0
    out = (r.stdout or '') + (r.stderr or '')
    dia = ''
    for name in ('output/fm.dia', 'fm.dia'):
        p = os.path.join(work, name)
        if os.path.exists(p):
            dia = open(p, errors='replace').read()
            break
    open(os.path.join(work, 'listing.txt'), 'w', encoding='utf-8').write(out + '\n' + dia)
    mapf = os.path.join(work, 'output', 'fm_map.nc')
    errs = re.findall(r'\*\* (?:ERROR|FATAL)\s*:.*', dia + out)
    if r.returncode != 0 or not os.path.exists(mapf) or errs:
        msg = ' | '.join(' '.join(e.split()) for e in errs[:3]) or ' '.join((out + dia)[-900:].split())
        raise DflowfmError(f'D-Flow FM terminó con código {r.returncode}: {msg[:900]}')
    return {'wall_s': wall, 'command': cmd[0], **parse_dia(dia)}


def parse_dia(dia: str) -> dict:
    v = re.search(r'^Version\s*=\s*(\S+)', dia, re.M) or re.search(r'^\*\s*(\d+\.\d+\.\S+)', dia, re.M)
    steps = re.findall(r'nr of timesteps\s*\(\s*\)\s*:\s*([\d.Ee+]+)', dia)
    dta = re.findall(r'average timestep\s*\(\s*s\s*\)\s*:\s*([\d.Ee+\-]+)', dia)
    warn = len(re.findall(r'\*\* WARNING', dia))
    return {'version': v.group(1) if v else None, 'n_steps': int(float(steps[-1])) if steps else None,
            'dt_mean': float(dta[-1]) if dta else None, 'n_warnings': warn}


def _var(f, *names):
    for n in names:
        if n in f:
            return np.asarray(f[n][()])
    raise DflowfmError(f'El fichero de mapas de D-Flow FM no tiene {names[0]} ({", ".join(list(f)[:40])}).')


def face_inverse(f, nodes, tris) -> np.ndarray:
    """inv[k] = index in the map file (open h5py ``f``) of the study's triangle k. D-Flow FM may renumber nodes /
    faces: its faces are matched to the study's triangles through the node coordinates."""
    from scipy.spatial import cKDTree
    nx, ny = _var(f, 'mesh2d_node_x'), _var(f, 'mesh2d_node_y')
    fn = _var(f, 'mesh2d_face_nodes').astype(np.int64)
    start = int(f['mesh2d_face_nodes'].attrs.get('start_index', 0))
    tree = cKDTree(np.asarray(nodes, float)[:, :2])
    d, idx = tree.query(np.column_stack([nx, ny]))
    scale = float(np.ptp(np.asarray(nodes, float)[:, :2], axis=0).max()) or 1.0
    if d.max() > 1e-6 * scale:
        raise DflowfmError('D-Flow FM: los nodos de la red de salida no coinciden con los de la malla del estudio.')
    fn3 = fn[:, :3] - start
    if fn.shape[1] > 3 and (fn[:, 3:] >= 0).any() and (fn[:, 3:] - start >= 0).any():
        raise DflowfmError('D-Flow FM creó celdas que no son triángulos.')
    key_t = {tuple(sorted(map(int, t))): i for i, t in enumerate(np.asarray(tris))}
    order = np.empty(len(fn3), np.int64)
    for j, t in enumerate(fn3):
        k = key_t.get(tuple(sorted(int(idx[a]) for a in t)))
        if k is None:
            raise DflowfmError('D-Flow FM: una celda de la salida no es un triángulo del estudio.')
        order[j] = k
    if len(set(order.tolist())) != len(tris):
        raise DflowfmError(f'D-Flow FM: {len(fn3)} celdas en la salida y {len(tris)} triángulos en el estudio.')
    inv = np.empty_like(order)
    inv[order] = np.arange(len(order))
    return inv


def read_map(work: str, nodes, tris, ns: int) -> dict:
    """Map file (UGRID, NetCDF-4) → per-cell series on the study's triangles {times, s1, H, ucx, ucy, c [ns]}."""
    import h5py
    path = os.path.join(work, 'output', 'fm_map.nc')
    with h5py.File(path, 'r') as f:
        times = _var(f, 'time').astype(float)
        s1 = _var(f, 'mesh2d_s1')
        H = _var(f, 'mesh2d_waterdepth')
        ucx, ucy = _var(f, 'mesh2d_ucx'), _var(f, 'mesh2d_ucy')
        cs = [_var(f, f'mesh2d_{n}', n) for n in [dc.tracer_name(s) for s in range(ns)]]
        inv = face_inverse(f, nodes, tris)

    def cells(a):
        return np.asarray(a, float)[:, inv]
    return {'times': times, 's1': cells(s1), 'H': cells(H), 'ucx': cells(ucx), 'ucy': cells(ucy),
            'c': [cells(c) for c in cs]}


def read_balance(work: str) -> dict:
    """D-Flow FM's own water balance (his file, ``Wrihis_balance``) at the final time [m³]."""
    import h5py
    path = os.path.join(work, 'output', 'fm_his.nc')
    out = {}
    if not os.path.exists(path):
        return out
    with h5py.File(path, 'r') as f:
        for k, key in (('water_balance_volume_error', 'volume_error_m3'), ('water_balance_boundaries_in', 'boundary_in_m3'),
                       ('water_balance_boundaries_out', 'boundary_out_m3'), ('water_balance_storage', 'storage_m3'),
                       ('water_balance_source_sink', 'source_sink_m3'), ('water_balance_total_volume', 'total_volume_m3')):
            if k in f:
                out[key] = float(np.ravel(f[k][()])[-1])
    return out


def node_average(tris, A, n_nodes, v, weight=None):
    """As ``SWGrid.node_average`` (area-weighted, ``weight`` masks cells) for (nt, ncell) arrays."""
    v = np.atleast_2d(v)
    w = A[None, :] * (np.ones_like(v) if weight is None else weight)
    num = np.zeros((v.shape[0], n_nodes))
    den = np.zeros((v.shape[0], n_nodes))
    for k in range(3):
        for i in range(v.shape[0]):
            num[i] += np.bincount(tris[:, k], w[i] * v[i], n_nodes)
            den[i] += np.bincount(tris[:, k], w[i], n_nodes)
    with np.errstate(invalid='ignore', divide='ignore'):
        return num / den, den


def nodal(cellres: dict, nodes, tris, depth, h_dry: float) -> dict:
    """Cell series → the kernel's nodal fields (``sw_run.run.nodal``): η over wet cells (dry → ground), H, u, v,
    speed of all cells, c over wet cells."""
    tris = np.asarray(tris, np.int64)
    n = len(nodes)
    P = np.asarray(nodes, float)[:, :2]
    A = 0.5 * np.abs((P[tris[:, 1], 0] - P[tris[:, 0], 0]) * (P[tris[:, 2], 1] - P[tris[:, 0], 1])
                     - (P[tris[:, 1], 1] - P[tris[:, 0], 1]) * (P[tris[:, 2], 0] - P[tris[:, 0], 0]))
    H = cellres['H']
    wet = (H > h_dry).astype(float)
    eta, den = node_average(tris, A, n, cellres['s1'], wet)
    eta = np.where(den > 0, eta, -np.asarray(depth, float)[None, :])
    Hn, _ = node_average(tris, A, n, H)
    u = np.where(wet > 0, cellres['ucx'], 0.0)
    v = np.where(wet > 0, cellres['ucy'], 0.0)
    un, _ = node_average(tris, A, n, u)
    vn, _ = node_average(tris, A, n, v)
    sp, _ = node_average(tris, A, n, np.hypot(u, v))
    cs = []
    for c in cellres['c']:
        cn, dc_ = node_average(tris, A, n, np.where(wet > 0, c, 0.0), wet)
        cs.append(np.where(dc_ > 0, cn, 0.0))
    return {'times': list(map(float, cellres['times'])), 'eta': eta, 'H': Hn, 'u': un, 'v': vn, 'speed': sp,
            'c': cs, 'A': A}


def cell_budget(cellres: dict, A, ns: int) -> dict:
    """Exact finite-volume volume / tracer mass of D-Flow FM at the final time (Σ A H, Σ A H c)."""
    H = cellres['H'][-1]
    return {'volume_m3': float(np.sum(A * H)),
            'mass': [float(np.sum(A * H * cellres['c'][s][-1])) for s in range(ns)],
            'mass_initial': [float(np.sum(A * cellres['H'][0] * cellres['c'][s][0])) for s in range(ns)]}


def build_result(mesh, model: dict, cellres: dict, ker: dict | None, ctx: dict, info: dict, outfalls: list,
                 ker_summary: dict | None = None) -> dict:
    from app.design.services.telemac.service import contrast
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    nodes, tris = mesh.nodes, np.asarray(mesh.tris, np.int64)
    ns = model['ns']
    tracers = ctx['tracers']
    h_dry = ctx['params']['h_dry']
    dfm = nodal(cellres, nodes, tris, mesh.depth, h_dry)
    budget = cell_budget(cellres, dfm['A'], ns)
    k_times = ker['times'] if ker else dfm['times']
    tt = np.asarray(dfm['times'])
    pick = [int(np.argmin(np.abs(tt - t))) for t in k_times]
    fields = [{'key': 'eta', 'label': 'Nivel η (D-Flow FM)', 'unit': 'm', 'series': True},
              {'key': 'speed', 'label': 'Velocidad |u| (D-Flow FM)', 'unit': 'm/s', 'series': True},
              {'key': 'H', 'label': 'Calado H (D-Flow FM)', 'unit': 'm', 'series': True},
              {'key': 'u', 'label': 'u (este)', 'unit': 'm/s', 'series': True},
              {'key': 'v', 'label': 'v (norte)', 'unit': 'm/s', 'series': True},
              {'key': 'depth', 'label': 'Profundidad (batimetría)', 'unit': 'm'}]
    extra = {'eta': dfm['eta'][-1], 'speed': dfm['speed'][-1], 'H': dfm['H'][-1], 'u': dfm['u'][-1],
             'v': dfm['v'][-1], 'depth': mesh.depth}
    ts = {'times': [float(tt[i]) for i in pick],
          'fields': {k: dfm[k][pick] for k in ('eta', 'speed', 'H', 'u', 'v')}}
    for s in range(ns):
        nm = tracers[s].get('name') or f'Especie {s + 1}'
        fields.append({'key': f'c{s}', 'label': f'{nm} (D-Flow FM)', 'unit': tracers[s].get('unit') or 'mg/L',
                       'series': True})
        extra[f'c{s}'] = dfm['c'][s][-1]
        ts['fields'][f'c{s}'] = dfm['c'][s][pick]
    con = None
    if ker:
        con = contrast(nodes, tris, dfm, ker, h_dry, probes=ctx['probes'], species=tracers, outfalls=outfalls)
        _rename(con)
        con['volume_dflowfm_cells_m3'] = budget['volume_m3']
        sw = (ker_summary or {}).get('shallow_water') or {}
        for s, row in enumerate(con.get('species') or []):
            row['mass_dflowfm_cells'] = budget['mass'][s]
            kt = (sw.get('tracers') or [])
            if s < len(kt) and kt[s].get('mass_final') is not None:
                row['mass_kernel_cells'] = float(kt[s]['mass_final'])
                row['rel_mass_cells'] = (budget['mass'][s] / row['mass_kernel_cells'] - 1
                                         if abs(row['mass_kernel_cells']) > 0 else None)
        wetf = (ker['H'][-1] > h_dry) & (dfm['H'][-1] > h_dry)
        extra['deta'] = np.where(wetf, dfm['eta'][-1] - ker['eta'][-1], 0.0)
        extra['dspeed'] = np.where(wetf, dfm['speed'][-1] - np.hypot(ker['u'][-1], ker['v'][-1]), 0.0)
        fields += [{'key': 'deta', 'label': 'η: D-Flow FM − kernel', 'unit': 'm'},
                   {'key': 'dspeed', 'label': '|u|: D-Flow FM − kernel', 'unit': 'm/s'}]
        for s in range(ns):
            extra[f'dc{s}'] = np.where(wetf, dfm['c'][s][-1] - ker['c'][s][-1], 0.0)
            fields.append({'key': f'dc{s}', 'label': f'{tracers[s].get("name") or s + 1}: D-Flow FM − kernel',
                           'unit': tracers[s].get('unit') or 'mg/L'})
    tm = {'version': info.get('version'), 'wall_s': info['wall_s'], 'command': info.get('command'),
          'solver': 'dflowfm', 'dt_max_s': model['dt_max'], 'n_steps': info.get('n_steps'),
          'dt_mean_s': info.get('dt_mean'), 'nodes': len(nodes), 'elements': len(tris), 'liquid': model['liquid'],
          'notes': model['notes'], 'volume_final_m3': budget['volume_m3'], 'tracer_mass_final': budget['mass'],
          'tracer_mass_initial': budget['mass_initial'], 'warnings': info.get('n_warnings'),
          'orthogonality': model.get('orthogonality'),
          'water_balance': info.get('balance'),
          'scheme': 'VF escalonado (nivel en el circuncentro, velocidad normal en las aristas), θ semi-implícito, '
                    'paso automático por CFL', 'adapter_version': DFLOWFM_ADAPTER_VERSION}
    nodes3 = np.column_stack([nodes, np.zeros(len(nodes))])
    s_ = {'physics': ['shallow_water'], 'n_nodes': len(nodes), 'n_elements': len(tris), 'n_dof': (3 + ns) * len(tris),
          'element_type': 'TRI3', 'converged': True, 'n_iterations': info.get('n_steps') or 0,
          'final_residual': None, 'solver_method': 'dflowfm', 'wall_time_s': round(info['wall_s'], 3),
          'material_model': 'shallow_water', 'mesh_hash': mesh_hash(nodes, tris),
          'result_hash': array_hash(np.concatenate([cellres['H'][-1], cellres['ucx'][-1]])),
          'shallow_water': {'times': ts['times'], 'frame': mesh.frame.to_dict() if mesh.frame else None,
                            'mesh_key': mesh.key, 'boundary_info': mesh.boundary_info},
          'dflowfm': tm, 'extra_fields': fields}
    if con:
        s_['contrast'] = con
    return {'extra_fields': extra, 'time_series': ts, 'surface_triangles': tris.tolist(), 'nodes': nodes3.tolist(),
            'elements': tris.tolist(), 'summary': s_,
            'solve_info': {'method': 'dflowfm', 'converged': True, 'final_residual': None}}


def _rename(con: dict):
    """The TELEMAC contrast's ``*_telemac`` keys → ``*_dflowfm``."""
    def fix(d):
        for k in list(d):
            if 'telemac' in k:
                d[k.replace('telemac', 'dflowfm')] = d.pop(k)
    fix(con)
    for row in con.get('species') or []:
        fix(row)
    for row in con.get('probes') or []:
        fix(row)


def run_hash(parent_hash: str, settings: dict | None = None) -> str:
    extra = ''
    if settings:
        import json
        extra = ':' + json.dumps(settings, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(f'{parent_hash}:dflowfm:{DFLOWFM_ADAPTER_VERSION}{extra}'.encode()).hexdigest()


def model_from_context(ctx: dict, settings: dict | None = None) -> tuple[dict, list]:
    """``sw_run.setup`` context → (case model, outfalls [{xy, Q, c, label}])."""
    from app.design.services.fem.shallow_water import G
    mesh = ctx['mesh']
    outf = []
    for o in ctx['outfalls']:
        raw = o['raw']
        x, y = mesh.frame.from_lonlat([raw['lon']], [raw['lat']])
        outf.append({'xy': [float(x[0]), float(y[0])], 'Q': o['Q'], 'c': list(np.asarray(raw.get('c') or [], float)),
                     'label': o['label'], 't_off': raw.get('t_off_s')})
    params = {**ctx['params'], 'manning': ctx['manning'], 'g': G}
    model = dc.build(mesh.nodes, mesh.tris, mesh.depth, mesh.boundary, ctx['bnd'], params, t_end=ctx['t_end'],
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
    from app.design.services.telemac.service import _kernel_series
    from app.design.services.traceability.hasher import mesh_hash
    emit = progress or (lambda p, m: None)
    run = db.session.get(SimulationRun, run_id)
    if run is None:
        raise DflowfmError(f'Run {run_id} no encontrado.')
    parent = db.session.get(SimulationRun, run.parent_run_id) if run.parent_run_id else None
    if parent is None or parent.status != 'done':
        raise DflowfmError('El run del kernel de referencia no existe o no ha terminado.')
    kernel = FEMKernel()
    kernel._update_run(run_id, 'running')
    try:
        spec = dict(parent.solver_config or {})
        settings = ((run.solver_config or {}).get('external') or {}).get('dflowfm')
        check(spec)
        emit(5, 'malla 2D del estudio')
        ctx = sw_run.setup(spec, lambda p, m: emit(5 + p * 0.1, m), run.tier or 0, lambda *a: None,
                           lambda ns: 3 + ns)
        mesh = ctx['mesh']
        if parent.mesh_hash and mesh_hash(mesh.nodes, mesh.tris) != parent.mesh_hash:
            raise DflowfmError('La malla 2D no coincide con la del run del kernel: vuelve a simular el estudio.')
        three_d = int((spec.get('material') or {}).get('layers') or 1) > 1
        emit(15, f'escribiendo el caso D-Flow FM{" (capas σ)" if three_d else ""}')
        try:
            if three_d:
                from . import service3d as s3
                model, outf = s3.model3d_from_context(ctx, spec, settings)
            else:
                model, outf = model_from_context(ctx, settings)
        except dc.ModelError as e:
            raise DflowfmError(str(e)) from None
        work = tempfile.mkdtemp(prefix='dflowfm_')
        try:
            lay = f' × {model["layers"]} capas' if three_d else ''
            emit(25, f'D-Flow FM en marcha ({mesh.n_elements:,} celdas{lay}, Δt ≤ {model["dt_max"]:.3g} s)')
            if three_d:
                info = s3.run3d(model, work, mesh.nodes, mesh.tris, run_case)
                cellres = s3.read_map3d(work, model, mesh.nodes, mesh.tris)
            else:
                dc.write(model, work)
                info = run_case(work)
                cellres = read_map(work, mesh.nodes, mesh.tris, model['ns'])
            info['balance'] = read_balance(work)
        finally:
            if not _cfg('DFLOWFM_KEEP_WORKDIR'):
                shutil.rmtree(work, ignore_errors=True)
            else:
                emit(80, f'carpeta de trabajo conservada: {work}')
        emit(85, 'contraste con el kernel')
        if three_d:
            from app.design.services.telemac.service3d import _kernel_series3d
            try:
                ker = _kernel_series3d(run_path(parent), s3.kernel_keys(model))
            except Exception:                              # noqa: BLE001
                ker = None
            result = s3.build_result3d(mesh, model, cellres, ker, ctx, info, outf, ker_summary=parent.summary)
        else:
            try:
                ker = _kernel_series(run_path(parent), model['ns'])
            except Exception:                              # noqa: BLE001
                ker = None
            result = build_result(mesh, model, cellres, ker, ctx, info, outf, ker_summary=parent.summary)
        result['summary']['contrast_of'] = str(parent.id)
        kernel._save_results(run_id, result, current_app)
        kernel._update_run(run_id, 'done', result)
        emit(100, 'hecho')
        return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
    except Exception as e:
        kernel._update_run(run_id, 'failed', error=str(e))
        raise
