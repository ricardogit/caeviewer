"""MODFLOW 6 as a solver run from the job queue (FASE 10.8): contrast of a groundwater (Darcy) kernel run.

``POST /api/design/solver/<run_id>/modflow`` → SimulationRun ``purpose='mf6'`` (parent = the kernel run) + job
``mf6.solve`` (queue solve). The job rebuilds the run's mesh (hash checked), writes the MODFLOW 6 model
(``model.build``: DIS grid on the study box, NPF, IC, STO, GHB, WEL, OC), runs ``mf6`` (``command()``: ``MF6_COMMAND``,
else ``mf6`` on PATH, else Docker image ``MF6_DOCKER_IMAGE`` = caeviewer-mf6) and reads the head file. Results on the
kernel's mesh (heads interpolated trilinearly from the cell centres: same mesh hash, so Results and «Comparar con» work)
+ field ``dh`` = MODFLOW − kernel [m]; summary ``modflow`` {version, wall_s, cells, grid, n_ghb, n_wel,
budget_discrepancy_pct} and ``contrast`` at the cell centres (kernel field interpolated with its shape functions):
max |Δh| and RMS relative to the kernel's head range, cells within ``WELL_EXCLUSION`` cells of a point well left out
(log singularity: a cell-centred sink and a point sink differ there by construction), wells and piezometers compared
separately (final head / drawdown, max difference along the curve).

Aquifer transport (FASE 10.6 transport run on the velocity of a Darcy run) → GWT (``gwt.build``): the Darcy run's flow
model + one GWT model per species in the same simulation; concentrations read from ``gwt<s>.ucn``, nodal by trilinear
interpolation, contrast per species at the cell centres (max / RMS of the kernel range, mass Σ n_e R c V vs the
kernel's exact ∫, each code's mass ratio vs its own initial mass, probes), cells within ``WELL_EXCLUSION`` cells of a
point source or a point well left out.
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

from . import model as mm

MF6_ADAPTER_VERSION = 1
DEFAULT_IMAGE = 'caeviewer-mf6'
DEFAULT_TIMEOUT_S = 3600
WELL_EXCLUSION = 2.0        # cell sizes around a point well left out of the field contrast


class MF6Error(RuntimeError):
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


def command(workdir: str) -> list:
    explicit = _cfg('MF6_COMMAND')
    if explicit:
        return str(explicit).split()
    exe = shutil.which('mf6') or shutil.which('mf6.exe')
    if exe:
        return [exe]
    docker = shutil.which('docker')
    if docker:                       # absolute path: a bare 'docker' failed once in CreateProcess (WinError 2)
        return [docker, 'run', '--rm', '-v', f'{os.path.abspath(workdir)}:/work', '-w', '/work',
                _cfg('MF6_DOCKER_IMAGE', DEFAULT_IMAGE), '/opt/conda/bin/mf6']
    raise MF6Error('MODFLOW 6 no está disponible en este worker: instala mf6 (conda-forge «modflow6»), define '
                   'MF6_COMMAND o construye la imagen Docker caeviewer-mf6 (docker/modflow.Dockerfile).')


def available() -> dict:
    try:
        cmd = command(tempfile.gettempdir())
    except MF6Error as e:
        return {'available': False, 'reason': str(e)}
    via = 'docker' if os.path.splitext(os.path.basename(cmd[0]))[0].lower() == 'docker' else 'local'
    return {'available': True, 'via': via, 'command': cmd[0]}


def is_transport(spec: dict) -> bool:
    return (spec.get('material') or {}).get('type') == 'scalar_transport'


def check(spec: dict) -> None:
    """Spec-level checks in the web process (the box / face checks need the mesh: in the job)."""
    mat = spec.get('material') or {}
    if is_transport(spec):
        from .gwt import check_transport
        if spec.get('mesh_source') in ('domain_2d', 'frame', 'shell'):
            raise MF6Error('MODFLOW 6 necesita el acuífero 3-D del estudio.')
        try:
            check_transport(spec)
        except mm.ModelError as e:
            raise MF6Error(str(e)) from None
        return
    if mat.get('type') != 'porous_medium' or 'darcy' not in (spec.get('physics') or []):
        raise MF6Error('MODFLOW 6 contrasta estudios de flujo subterráneo (Darcy, material medio poroso).')
    if spec.get('mesh_source') in ('domain_2d', 'frame', 'shell'):
        raise MF6Error('MODFLOW 6 necesita el acuífero 3-D del estudio.')
    for c in list(spec.get('bcs') or []) + list(spec.get('loads') or []):
        if c.get('history'):
            raise MF6Error('MODFLOW 6: condiciones variables en el tiempo (history) no incluidas en el contraste.')
    if isinstance(mat.get('initial_head'), (list, tuple)):
        raise MF6Error('MODFLOW 6: carga inicial por nodo no incluida (use un valor).')


def run_mf6(model: dict, workdir: str, timeout: float | None = None) -> dict:
    mm.write(model, workdir)
    cmd = command(workdir)
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True,
                           timeout=float(timeout or _cfg('MF6_TIMEOUT_S', DEFAULT_TIMEOUT_S)))
    except subprocess.TimeoutExpired:
        raise MF6Error('MODFLOW 6 superó el tiempo máximo.') from None
    except OSError as e:
        raise MF6Error(f'No se pudo lanzar MODFLOW 6 ({cmd[0]}): {e}') from None
    wall = time.perf_counter() - t0
    out = (r.stdout or '') + (r.stderr or '')
    hds = os.path.join(workdir, 'gwf.hds')
    if r.returncode != 0 or 'Normal termination' not in out or not os.path.exists(hds):
        errs = [ln.strip() for ln in out.splitlines() if 'ERROR' in ln.upper() or 'failure' in ln.lower()][:4]
        raise MF6Error(f'mf6 terminó con código {r.returncode}: ' + (' | '.join(errs) or out[-400:]))
    m = re.search(r'MODFLOW 6\s*\n?\s*.*?VERSION\s+([\d.]+)', out, re.S) or re.search(r'VERSION\s+([\d.]+)', out)
    return {'hds': hds, 'lst': os.path.join(workdir, 'gwf.lst'), 'wall_s': wall, 'command': cmd[0],
            'version': m.group(1) if m else None}


def _kernel_heads(path: str) -> tuple:
    """(times or None, [h per stored step]) of the kernel run's ``x_h`` field."""
    import h5py
    with h5py.File(path, 'r') as f:
        g = f['fields/x_h']
        steps = sorted((int(k.split('_')[1]) for k in g.keys()), key=int)
        H = [np.asarray(g[f'step_{k}'][:], float) for k in steps]
        times = list(map(float, g.attrs['times'])) if 'times' in g.attrs else None
    return times, H


def build_result(mesh, model: dict, heads: list, kernel: tuple | None, spec: dict, info: dict) -> dict:
    """Kernel-format Darcy result from the MODFLOW heads (on the kernel's mesh) + the contrast."""
    from app.design.services.post.compare import locate, shape_values
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    grid = model['grid']
    if not heads:
        raise MF6Error('El fichero de cargas de MODFLOW 6 está vacío.')
    k_times, k_H = kernel if kernel else (None, None)
    transient = model['transient']
    if transient and k_times:
        tt = np.array([t for t, _ in heads])
        picks = [int(np.argmin(np.abs(tt - t))) for t in k_times]
        out_times = [float(heads[i][0]) for i in picks]
    else:
        picks = [len(heads) - 1]
        out_times = None
    nodal = [mm.interpolate(grid, heads[i][1], mesh.nodes) for i in picks]
    h = nodal[-1]
    C = grid.centres()
    el, L, _ = locate(mesh.nodes, mesh.elements, C)
    N = shape_values(L, mesh.elements.shape[1])
    hmf = heads[-1][1].reshape(-1)
    s = {'physics': ['darcy'], 'n_nodes': mesh.n_nodes, 'n_elements': mesh.n_elements, 'n_dof': int(np.prod(grid.n)),
         'element_type': mesh.element_type, 'converged': True, 'n_iterations': len(heads), 'final_residual': None,
         'solver_method': 'modflow6', 'wall_time_s': round(info['wall_s'], 3), 'material_model': 'porous_medium',
         'mesh_hash': mesh_hash(mesh.nodes, mesh.elements), 'result_hash': array_hash(hmf),
         'darcy': {'steady': not transient, 'min_head_m': float(hmf.min()), 'max_head_m': float(hmf.max())},
         'modflow': {'version': info['version'], 'wall_s': info['wall_s'], 'command': info['command'],
                     'cells': int(np.prod(grid.n)), 'grid': list(grid.n), 'discretization': grid.kind,
                     'notes': model.get('notes') or [], 'n_ghb': model['n_ghb'],
                     'n_wel': model['n_wel'], 'budget_discrepancy_pct': info.get('discrepancy'),
                     'scheme': 'backward Euler' if transient else 'steady', 'adapter_version': MF6_ADAPTER_VERSION}}
    fields = [{'key': 'h', 'label': 'Carga hidráulica (MODFLOW 6)', 'unit': 'm', 'series': bool(out_times)}]
    extra = {'h': h}
    series = None
    if transient:
        s0 = model['h0'] - h
        extra['s'] = s0
        s['darcy']['max_drawdown_m'] = float(np.max(model['h0'] - hmf))
        fields.append({'key': 's', 'label': 'Descenso', 'unit': 'm', 'series': bool(out_times)})
        if out_times:
            series = {'times': out_times, 'fields': {'h': np.stack(nodal), 's': model['h0'] - np.stack(nodal)}}
            s['darcy']['times'] = out_times
    if k_H is not None:
        hk = k_H[-1]
        hk_c = np.einsum('nj,nj->n', N, hk[mesh.elements[el]])
        keep = np.ones(len(C), bool)
        hmax = grid.hmax
        for w in model['wells']:
            p = C[np.ravel_multi_index(w, grid.n)]
            keep &= np.linalg.norm(C - p, axis=1) > WELL_EXCLUSION * hmax
        rng = float(np.ptp(hk)) or 1.0
        diff = hmf - hk_c
        c = {'kind': 'darcy', 'head_range_m': rng, 'n_cells': int(len(C)), 'n_compared': int(keep.sum()),
             'max_abs_dh_m': float(np.abs(diff[keep]).max()) if keep.any() else None,
             'rms_dh_m': float(np.sqrt(np.mean(diff[keep] ** 2))) if keep.any() else None}
        c['rel_max'] = c['max_abs_dh_m'] / rng if c['max_abs_dh_m'] is not None else None
        c['rel_rms'] = c['rms_dh_m'] / rng if c['rms_dh_m'] is not None else None
        probes = []
        for p in spec.get('probes') or []:
            pt = np.asarray(p['point'], float)[None]
            e1, L1, _ = locate(mesh.nodes, mesh.elements, pt)
            N1 = shape_values(L1, mesh.elements.shape[1])[0]
            conn = mesh.elements[e1[0]]
            row = {'label': p.get('label'), 'point': p['point'],
                   'head_kernel_m': float(N1 @ hk[conn]), 'head_mf6_m': float(mm.interpolate(grid, heads[-1][1], pt)[0])}
            if transient and k_times:
                dk = [float(N1 @ H[conn]) for H in k_H]
                dm = [float(mm.interpolate(grid, heads[i][1], pt)[0]) for i in picks]
                row['max_abs_dh_curve_m'] = float(np.max(np.abs(np.subtract(dm, dk))))
                row['drawdown_kernel_m'] = model['h0'] - dk[-1]
                row['drawdown_mf6_m'] = model['h0'] - dm[-1]
            probes.append(row)
        if probes:
            c['probes'] = probes
        c['excluded_near_wells'] = int((~keep).sum())
        s['contrast'] = c
        dh = h - hk
        extra['dh'] = dh
        fields.append({'key': 'dh', 'label': 'MODFLOW − kernel', 'unit': 'm'})
    s['extra_fields'] = fields
    return {'head': h, 'extra_fields': extra, 'time_series': series, 'surface_triangles': mesh.extract_surface_triangles(),
            'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(), 'summary': s,
            'solve_info': {'method': 'modflow6', 'converged': True, 'final_residual': None}}


def _cell_volumes(mesh) -> np.ndarray:
    X = mesh.nodes[mesh.elements[:, :4]]
    return np.abs(np.einsum('ij,ij->i', X[:, 1] - X[:, 0], np.cross(X[:, 2] - X[:, 0], X[:, 3] - X[:, 0]))) / 6.0


def kernel_integral(mesh, c: np.ndarray) -> float:
    """Exact ∫c dV of the kernel field (T4: mean of the corners; T10: corners −1/20, mids 1/5 of the volume)."""
    V = _cell_volumes(mesh)
    E = mesh.elements
    if E.shape[1] == 10:
        return float(np.sum(V * (-0.05 * c[E[:, :4]].sum(1) + 0.2 * c[E[:, 4:]].sum(1))))
    return float(np.sum(V * 0.25 * c[E].sum(1)))


def _kernel_conc(path: str, ns: int) -> tuple:
    import h5py
    with h5py.File(path, 'r') as f:
        res, times = [], None
        for s in range(ns):
            g = f[f'fields/x_c{s}']
            steps = sorted(int(k.split('_')[1]) for k in g.keys())
            res.append([np.asarray(g[f'step_{k}'][:], float) for k in steps])
            if 'times' in g.attrs:
                times = list(map(float, g.attrs['times']))
    return times, res


def build_gwt_result(mesh, model: dict, conc: list, kernel: tuple | None, spec: dict, info: dict) -> dict:
    """Kernel-format transport result from the GWT concentrations (``conc`` = per species [(totim, C (nx, ny, nz))])
    + the contrast with the kernel run."""
    from app.design.services.post.compare import locate, shape_values
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    grid = model['grid']
    tm = model['model']
    species = tm.species
    k_times, k_C = kernel if kernel else (None, None)
    C = grid.centres()
    Vc = np.einsum('i,j,k->ijk', *grid.d).reshape(-1)
    el, L, _ = locate(mesh.nodes, mesh.elements, C)
    N = shape_values(L, mesh.elements.shape[1])
    hmax = max(float(d.max()) for d in grid.d)
    keep = np.ones(len(C), bool)
    pts = [C[np.ravel_multi_index(w, grid.n)] for w in model['wells']]
    pts += [np.asarray(ld['point_source']['point'], float) for ld in spec.get('loads') or [] if 'point_source' in ld]
    for p in pts:
        keep &= np.linalg.norm(C - p, axis=1) > WELL_EXCLUSION * hmax
    ne = model['porosity']
    extra, fields, sp_out, contrast, series_fields = {}, [], [], [], {}
    out_times = None
    for s, spc in enumerate(species):
        rec = conc[s]
        if not rec:
            raise MF6Error(f'MODFLOW 6 no escribió concentraciones de «{spc["name"]}».')
        tt = np.array([t for t, _ in rec])
        picks = [int(np.argmin(np.abs(tt - t))) for t in k_times if t > 0] if k_times else list(range(len(rec)))
        cmf = rec[-1][1].reshape(-1)
        cn = mm.interpolate(grid, rec[-1][1], mesh.nodes)
        key = f'c{s}'
        extra[key] = cn
        fields.append({'key': key, 'label': f'{spc["name"]} (MODFLOW 6 GWT)', 'unit': spc['unit'], 'series': True})
        c0 = model['initial'][s]
        snaps = [c0.reshape(grid.n)] if k_times and k_times[0] == 0 else []
        snaps += [rec[i][1] for i in picks]
        out_times = ([0.0] if snaps and k_times and k_times[0] == 0 else []) + [float(rec[i][0]) for i in picks]
        series_fields[key] = np.stack([mm.interpolate(grid, X, mesh.nodes) for X in snaps])
        Rs = float(spc['retardation'])
        mass = float(ne * Rs * np.sum(cmf * Vc))
        d = {'name': spc['name'], 'unit': spc['unit'], 'max_c': float(cmf.max()), 'min_c': float(cmf.min()),
             'mass': mass}
        sp_out.append(d)
        if k_C is not None:
            ck = k_C[s][-1]
            ck_c = np.einsum('nj,nj->n', N, ck[mesh.elements[el]])
            rng = float(np.ptp(ck)) or 1.0
            diff = cmf - ck_c
            row = {'species': spc['name'], 'unit': spc['unit'], 'range': rng, 'n_cells': int(len(C)),
                   'n_compared': int(keep.sum()),
                   'max_abs_dc': float(np.abs(diff[keep]).max()) if keep.any() else None,
                   'rms_dc': float(np.sqrt(np.mean(diff[keep] ** 2))) if keep.any() else None,
                   'mass_kernel': ne * Rs * kernel_integral(mesh, ck), 'mass_mf6': mass}
            row['rel_max'] = row['max_abs_dc'] / rng if row['max_abs_dc'] is not None else None
            row['rel_rms'] = row['rms_dc'] / rng if row['rms_dc'] is not None else None
            mk = row['mass_kernel']
            row['rel_mass'] = (mass - mk) / abs(mk) if abs(mk) > 1e-300 else None
            m0k = ne * Rs * kernel_integral(mesh, k_C[s][0])
            m0m = float(ne * Rs * np.sum(c0 * Vc))
            row['mass_ratio_kernel'] = mk / m0k if abs(m0k) > 1e-300 else None
            row['mass_ratio_mf6'] = mass / m0m if abs(m0m) > 1e-300 else None
            row['excluded_near_points'] = int((~keep).sum())
            probes = []
            for i, p in enumerate((spec.get('material') or {}).get('probes') or spec.get('probes') or []):
                pt = np.asarray(p['point'], float)[None]
                e1, L1, _ = locate(mesh.nodes, mesh.elements, pt)
                N1 = shape_values(L1, mesh.elements.shape[1])[0]
                conn = mesh.elements[e1[0]]
                pr = {'label': p.get('label') or f'P{i + 1}', 'point': p['point'],
                      'c_kernel': float(N1 @ ck[conn]), 'c_mf6': float(mm.interpolate(grid, rec[-1][1], pt)[0])}
                if k_times:
                    ckc = [float(N1 @ X[conn]) for X in k_C[s]]
                    cmc = [float(mm.interpolate(grid, X, pt)[0]) for X in snaps]
                    n_ = min(len(ckc), len(cmc))
                    pr['max_abs_dc_curve'] = float(np.max(np.abs(np.subtract(cmc[:n_], ckc[:n_]))))
                    pr['peak_kernel'], pr['peak_mf6'] = float(max(ckc)), float(max(cmc))
                probes.append(pr)
            if probes:
                row['probes'] = probes
            contrast.append(row)
            extra[f'dc{s}'] = cn - ck
            fields.append({'key': f'dc{s}', 'label': f'{spc["name"]}: MODFLOW − kernel', 'unit': spc['unit']})
    s_ = {'physics': ['transport'], 'n_nodes': mesh.n_nodes, 'n_elements': mesh.n_elements,
          'n_dof': int(np.prod(grid.n)) * len(species), 'element_type': mesh.element_type, 'converged': True,
          'n_iterations': model['n_steps'], 'final_residual': None, 'solver_method': 'modflow6',
          'wall_time_s': round(info['wall_s'], 3), 'material_model': 'scalar_transport',
          'mesh_hash': mesh_hash(mesh.nodes, mesh.elements),
          'result_hash': array_hash(np.concatenate([conc[s][-1][1].reshape(-1) for s in range(len(species))])),
          'transport': {'steady': False, 'n_species': len(species), 'species': sp_out, 'times': out_times},
          'modflow': {'version': info['version'], 'wall_s': info['wall_s'], 'command': info['command'],
                      'model': 'gwt', 'cells': int(np.prod(grid.n)), 'grid': list(grid.n), 'n_ghb': model['n_ghb'],
                      'n_wel': model['n_wel'], 'n_cnc': model['n_cnc'], 'n_src': model['n_src'],
                      'budget_discrepancy_pct': info.get('discrepancy'), 'scheme': 'backward Euler',
                      'dt': model['dt'], 'advection': 'TVD', 'porosity': ne, 'alpha_L': model['alpha_L'],
                      'alpha_T': model['alpha_T'], 'inlet': model.get('inlet'), 'notes': model['notes'],
                      'adapter_version': MF6_ADAPTER_VERSION},
          'extra_fields': fields}
    if contrast:
        s_['contrast'] = {'kind': 'transport', 'species': contrast,
                          'rel_max': max((r['rel_max'] or 0) for r in contrast),
                          'rel_rms': max((r['rel_rms'] or 0) for r in contrast)}
    x = np.concatenate([extra[f'c{s}'] for s in range(len(species))])
    return {'concentration': x, 'extra_fields': extra,
            'time_series': {'times': out_times, 'fields': series_fields} if out_times else None,
            'surface_triangles': mesh.extract_surface_triangles(), 'nodes': mesh.nodes.tolist(),
            'elements': mesh.elements.tolist(), 'summary': s_,
            'solve_info': {'method': 'modflow6', 'converged': True, 'final_residual': None}}


def _solve_gwt(run, parent, spec, mesh, kernel, emit, settings):
    from flask import current_app
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    from app.design.services.post.data import run_path
    from app.design.services.traceability.hasher import mesh_hash
    from . import gwt
    vrun = db.session.get(SimulationRun, spec['material']['velocity']['run_id'])
    if vrun is None or vrun.status != 'done':
        raise MF6Error('El run de Darcy que da la velocidad no existe o no ha terminado.')
    flow_spec = dict(vrun.solver_config or {})
    if (flow_spec.get('material') or {}).get('type') != 'porous_medium':
        raise MF6Error('MODFLOW 6 (GWT): la velocidad debe venir de un run de Darcy.')
    if vrun.mesh_hash and vrun.mesh_hash != mesh_hash(mesh.nodes, mesh.elements):
        raise MF6Error('MODFLOW 6 (GWT): el run de Darcy usa otra malla.')
    emit(20, 'escribiendo el modelo MODFLOW 6 (flujo + transporte GWT)')
    try:
        model = gwt.build(mesh, flow_spec, spec, (flow_spec.get('material') or {}).get('porosity'),
                          settings)
    except mm.ModelError as e:
        raise MF6Error(str(e)) from None
    work = tempfile.mkdtemp(prefix='mf6_')
    try:
        emit(35, f'MODFLOW 6 GWT en marcha ({int(np.prod(model["grid"].n)):,} celdas, '
                 f'{len(model["species"])} especie(s), {model["n_steps"]} pasos)')
        info = run_mf6(model, work)
        info['discrepancy'] = mm.read_budget_discrepancy(os.path.join(work, 'gwt0.lst'))
        conc = [mm.read_heads(os.path.join(work, f'{m}.ucn'), model['grid'], b'CONCENTRATION')
                for m in model['gwt_names']]
    finally:
        if not current_app.config.get('MF6_KEEP_WORKDIR'):
            shutil.rmtree(work, ignore_errors=True)
    emit(85, 'interpolando las concentraciones a la malla')
    try:
        kc = _kernel_conc(run_path(parent), len(model['species']))
    except Exception:                                      # noqa: BLE001
        kc = None
    return build_gwt_result(mesh, model, conc, kc, spec, info)


def run_hash(parent_hash: str, settings: dict | None = None) -> str:
    """Hash of the contrast run: the kernel run's + the adapter version (+ the grid / inlet settings when given)."""
    extra = ''
    if settings:
        import json
        extra = ':' + json.dumps(settings, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(f'{parent_hash}:modflow6:{MF6_ADAPTER_VERSION}{extra}'.encode()).hexdigest()


def solve(run_id: str, progress=None) -> dict:
    from flask import current_app
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.post.data import run_path
    from app.design.services.traceability.hasher import mesh_hash
    emit = progress or (lambda p, m: None)
    run = db.session.get(SimulationRun, run_id)
    if run is None:
        raise MF6Error(f'Run {run_id} no encontrado.')
    parent = db.session.get(SimulationRun, run.parent_run_id) if run.parent_run_id else None
    if parent is None or parent.status != 'done':
        raise MF6Error('El run del kernel de referencia no existe o no ha terminado.')
    kernel = FEMKernel()
    kernel._update_run(run_id, 'running')
    try:
        spec = dict(parent.solver_config or {})
        # the contrast run carries the settings (grid / inlet) of its POST; the kernel run's spec has none
        settings = ((run.solver_config or {}).get('external') or {}).get('modflow')
        check(spec)
        emit(10, 'reconstruyendo la malla del run')
        mesh, _ = kernel._build_mesh(spec)
        if parent.mesh_hash and mesh_hash(mesh.nodes, mesh.elements) != parent.mesh_hash:
            raise MF6Error('La malla reconstruida no coincide con la del run del kernel: vuelve a simular el estudio.')
        if is_transport(spec):
            result = _solve_gwt(run, parent, spec, mesh, kernel, emit, settings)
            result['summary']['contrast_of'] = str(parent.id)
            kernel._save_results(run_id, result, current_app)
            kernel._update_run(run_id, 'done', result)
            emit(100, 'hecho')
            return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
        emit(20, 'escribiendo el modelo MODFLOW 6')
        model = mm.build(mesh, spec, settings)
        work = tempfile.mkdtemp(prefix='mf6_')
        try:
            emit(35, f'MODFLOW 6 en marcha ({int(np.prod(model["grid"].n)):,} celdas)')
            info = run_mf6(model, work)
            info['discrepancy'] = mm.read_budget_discrepancy(info['lst'])
            heads = mm.read_heads(info['hds'], model['grid'])
        finally:
            if not current_app.config.get('MF6_KEEP_WORKDIR'):
                shutil.rmtree(work, ignore_errors=True)
        emit(85, 'interpolando las cargas a la malla')
        try:
            kh = _kernel_heads(run_path(parent))
        except Exception:                                      # noqa: BLE001
            kh = None
        result = build_result(mesh, model, heads, kh, spec, info)
        result['summary']['contrast_of'] = str(parent.id)
        kernel._save_results(run_id, result, current_app)
        kernel._update_run(run_id, 'done', result)
        emit(100, 'hecho')
        return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
    except Exception as e:
        kernel._update_run(run_id, 'failed', error=str(e))
        raise
