"""OpenFOAM (scalarTransportFoam) as a solver run from the job queue (FASE 10.8): contrast of a species-transport run.

``POST /api/design/solver/<run_id>/openfoam`` → SimulationRun ``purpose='foam'`` (parent = the kernel run) + job
``foam.solve`` (queue solve). The job rebuilds the run's mesh (hash checked), writes one OpenFOAM case per species
(``case.build``: polyMesh = the study tets, uniform U, fixedValue / fixedGradient / zeroGradient, fvOptions for decay,
volume and point sources), runs ``scalarTransportFoam`` (``command()``: ``FOAM_COMMAND`` (run in the case directory),
else ``scalarTransportFoam`` on PATH, else Docker image ``FOAM_DOCKER_IMAGE`` = opencfd/openfoam-default:2406) and
reads the cell fields. Results on the kernel's mesh (corner values = least-squares linear fit of the cells around the
node, mids = mean of their edge corners: a display field) + field ``dc<s>`` = OpenFOAM −
kernel; summary ``openfoam`` {version, wall_s, cells, scheme, cases} and ``contrast`` per species at the **cell
centroids** (kernel field by its shape functions): max |Δc| and RMS relative to the kernel's range, mass ∫c dV (FV:
Σ c V; kernel: the exact integral of its field; transient: also each against its own initial mass), probes (the
nodal fields at the point, final time and along the curve). Cells within ``SOURCE_EXCLUSION`` mean edges of a point source are left out (Dirac in a cell vs a nodal Dirac).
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

from . import case as fc, flow

FOAM_ADAPTER_VERSION = 1
DEFAULT_IMAGE = 'opencfd/openfoam-default:2406'
DEFAULT_TIMEOUT_S = 3600
# coded fvOptions (decay) are refused as root: copy the case to an unprivileged user's home, run there, copy back
DOCKER_SCRIPT = ('id foam >/dev/null 2>&1 || useradd -m foam; rm -rf /home/foam/case; cp -r /case /home/foam/case; '
                 'chown -R foam /home/foam/case; su - foam -c "cd ~/case && {app}" 2>&1; rc=$?; '
                 'cp -r /home/foam/case/. /case/; exit $rc')
SOURCE_EXCLUSION = 3.0       # mean edge lengths around a point source left out of the field contrast


class FoamError(RuntimeError):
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


def command(case_dir: str, app: str = 'scalarTransportFoam') -> list:
    """``FOAM_COMMAND`` (run in the case directory; the token scalarTransportFoam, if present, is replaced by the
    application) → the application on PATH → Docker."""
    parts = app.split()
    explicit = _cfg('FOAM_COMMAND')
    if explicit:
        out = []
        for tok in str(explicit).split():
            out += parts if tok == 'scalarTransportFoam' else [tok]
        return out
    exe = shutil.which(parts[0])
    if exe:
        return [exe, *parts[1:], '-case', case_dir]
    if shutil.which('docker'):
        return ['docker', 'run', '--rm', '-v', f'{os.path.abspath(case_dir)}:/case',
                _cfg('FOAM_DOCKER_IMAGE', DEFAULT_IMAGE), 'bash', '-c', DOCKER_SCRIPT.format(app=app)]
    raise FoamError('OpenFOAM no está disponible en este worker: instala OpenFOAM (scalarTransportFoam en el PATH), '
                    'define FOAM_COMMAND o usa la imagen Docker opencfd/openfoam-default:2406.')


def available() -> dict:
    try:
        cmd = command(tempfile.gettempdir())
    except FoamError as e:
        return {'available': False, 'reason': str(e)}
    if cmd[0] == 'docker':
        try:
            r = subprocess.run(['docker', 'image', 'inspect', _cfg('FOAM_DOCKER_IMAGE', DEFAULT_IMAGE)],
                               capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return {'available': False, 'reason': 'docker no responde'}
        if r.returncode != 0:
            return {'available': False, 'reason': f'imagen {_cfg("FOAM_DOCKER_IMAGE", DEFAULT_IMAGE)} no descargada'}
    return {'available': True, 'via': 'docker' if cmd[0] == 'docker' else 'local', 'command': cmd[0]}


def check(spec: dict) -> None:
    """Transport studies → scalarTransportFoam; Newtonian-fluid studies → simpleFoam / pimpleFoam (``flow``)."""
    try:
        (flow.check if flow.is_flow(spec) else fc.check)(spec)
    except fc.CaseError as e:
        raise FoamError(str(e)) from None


def run_case(case_dir: str, timeout: float | None = None, app: str = 'scalarTransportFoam') -> dict:
    """Runs ``app`` (an OpenFOAM application with arguments; ``a && b`` = one after the other: one container under
    Docker, separate processes otherwise) in the case."""
    cmd = command(case_dir, app)
    if '&&' in app and cmd[0] != 'docker':
        infos = [run_case(case_dir, timeout, a.strip()) for a in app.split('&&')]
        return {**infos[-1], 'wall_s': sum(i['wall_s'] for i in infos)}
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=case_dir, capture_output=True, text=True,
                           timeout=float(timeout or _cfg('FOAM_TIMEOUT_S', DEFAULT_TIMEOUT_S)))
    except subprocess.TimeoutExpired:
        raise FoamError('OpenFOAM superó el tiempo máximo.') from None
    except OSError as e:
        raise FoamError(f'No se pudo lanzar {cmd[0]!r} ({e}); PATH sin docker / OpenFOAM en este proceso.') from None
    wall = time.perf_counter() - t0
    out = (r.stdout or '') + (r.stderr or '')
    if r.returncode != 0 or 'FOAM FATAL' in out or not re.search(r'^End\s*$', out, re.M):
        i = out.find('FOAM FATAL')
        msg = ' '.join(out[i:i + 600].split()) if i >= 0 else out[-400:]
        raise FoamError(f'{app} terminó con código {r.returncode}: {msg}')
    m = re.search(r'OPENFOAM=(\d+)', out) or re.search(r'openfoam-?(\d{4})', out)
    c = re.search(r'SIMPLE solution converged in (\d+) iterations', out)
    nonorth_its = [int(x) for x in re.findall(r'No Iterations (\d+)', out)]
    return {'wall_s': wall, 'command': cmd[0], 'version': m.group(1) if m else None,
            'steady_iterations': int(c.group(1)) if c else None, 'steady_converged': bool(c),
            'linear_iterations': int(sum(nonorth_its)), 'log': out}


def run_all(model: dict, work: str) -> tuple[list, dict]:
    """Writes and runs one case per species → ([(times, [cell values per output]) per species], info)."""
    out, walls, info, cases = [], 0.0, {}, []
    nc = len(model['pm']['volumes'])
    for s, sp_ in enumerate(model['species']):
        d = os.path.join(work, f'species{s}')
        fc.write_case(model['pm'], sp_['files'], d)
        info = run_case(d)
        walls += info['wall_s']
        cases.append({k: info[k] for k in ('wall_s', 'steady_iterations', 'steady_converged', 'linear_iterations')})
        dirs = fc.time_dirs(d)                  # transient: 0 (the initial field) + the written steps
        if not model['transient']:
            dirs = dirs[-1:]
        if not dirs:
            raise FoamError('OpenFOAM no escribió ningún campo T.')
        out.append(([t for t, _ in dirs], [fc.read_scalar_field(os.path.join(d, n, 'T'), nc) for _, n in dirs]))
    info['wall_s'] = walls
    info['cases'] = cases
    return out, info


def _kernel_conc(path: str, ns: int) -> tuple:
    import h5py
    with h5py.File(path, 'r') as f:
        res = []
        times = None
        for s in range(ns):
            g = f[f'fields/x_c{s}']
            steps = sorted(int(k.split('_')[1]) for k in g.keys())
            res.append([np.asarray(g[f'step_{k}'][:], float) for k in steps])
            if 'times' in g.attrs:
                times = list(map(float, g.attrs['times']))
    return times, res


T10_EDGES = ((0, 1), (1, 2), (0, 2), (0, 3), (1, 3), (2, 3))


def nodal(mesh, pm: dict, vals: np.ndarray) -> np.ndarray:
    v = fc.to_nodes(pm, vals, mesh.n_nodes)
    if mesh.elements.shape[1] == 10:
        E = mesh.elements
        for j, (a, b) in enumerate(T10_EDGES):
            v[E[:, 4 + j]] = 0.5 * (v[E[:, a]] + v[E[:, b]])
    return v


def kernel_mass(mesh, c: np.ndarray, vol: np.ndarray) -> float:
    E = mesh.elements
    if E.shape[1] == 10:                          # ∫N_corner = −V/20, ∫N_mid = V/5 (straight T10)
        return float(np.sum(vol * (-c[E[:, :4]].sum(1) / 20.0 + c[E[:, 4:]].sum(1) / 5.0)))
    return float(np.sum(vol * c[E[:, :4]].mean(1)))


def build_result(mesh, model: dict, foam: list, kernel: tuple | None, spec: dict, info: dict) -> dict:
    from app.design.services.post.compare import locate, shape_values
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    pm = model['pm']
    nc = len(pm['volumes'])
    vol, cen = pm['volumes'], pm['centres']
    N_c = shape_values(np.full((nc, 4), 0.25), mesh.elements.shape[1])        # kernel field at the centroids
    k_times, k_C = kernel if kernel else (None, None)
    species = model['model'].species
    transient = model['transient']
    X = mesh.nodes[mesh.elements[:, :2]]
    h_mean = float(np.linalg.norm(X[:, 1] - X[:, 0], axis=1).mean())
    keep = np.ones(nc, bool)
    for ld in spec.get('loads') or []:
        if 'point_source' in ld:
            keep &= np.linalg.norm(cen - np.asarray(ld['point_source']['point'], float), axis=1) > SOURCE_EXCLUSION * h_mean
    extra, fields, sp_out, contrast = {}, [], [], []
    series_fields, out_times = {}, None
    for s, spc in enumerate(species):
        times, vals = foam[s]
        cf = vals[-1]
        cn = nodal(mesh, pm, cf)
        key = f'c{s}'
        extra[key] = cn
        fields.append({'key': key, 'label': f'{spc["name"]} (OpenFOAM)', 'unit': spc['unit'], 'series': transient})
        d = {'name': spc['name'], 'unit': spc['unit'], 'max_c': float(cf.max()), 'min_c': float(cf.min()),
             'mass': float(np.sum(cf * vol))}
        if transient:
            tt = np.array(times)
            picks = [int(np.argmin(np.abs(tt - t))) for t in k_times] if k_times else list(range(len(times)))
            out_times = [float(times[i]) for i in picks]
            series_fields[key] = np.stack([nodal(mesh, pm, vals[i]) for i in picks])
        sp_out.append(d)
        if k_C is not None:
            ck = k_C[s][-1]
            ck_c = np.einsum('nj,nj->n', N_c, ck[mesh.elements])
            rng = float(np.ptp(ck)) or 1.0
            diff = cf - ck_c
            row = {'species': spc['name'], 'unit': spc['unit'], 'range': rng, 'n_cells': nc,
                   'n_compared': int(keep.sum()),
                   'max_abs_dc': float(np.abs(diff[keep]).max()), 'rms_dc': float(np.sqrt(np.mean(diff[keep] ** 2))),
                   'mass_kernel': kernel_mass(mesh, ck, vol), 'mass_foam': d['mass']}
            row['rel_max'] = row['max_abs_dc'] / rng
            row['rel_rms'] = row['rms_dc'] / rng
            mk = row['mass_kernel']
            row['rel_mass'] = (row['mass_foam'] - mk) / abs(mk) if abs(mk) > 0 else None
            row['excluded_near_sources'] = int((~keep).sum())
            if transient:                        # each code against its own initial mass (sampling differs)
                m0k, m0f = kernel_mass(mesh, k_C[s][0], vol), float(np.sum(vals[0] * vol))
                row['mass_ratio_kernel'] = mk / m0k if m0k else None
                row['mass_ratio_foam'] = d['mass'] / m0f if m0f else None
            probes = []
            for i, p in enumerate(spec.get('probes') or []):
                pt = np.asarray(p['point'], float)[None]
                e1, L1, _ = locate(mesh.nodes, mesh.elements, pt)
                N1 = shape_values(L1, mesh.elements.shape[1])[0]
                conn = mesh.elements[e1[0]]
                pr = {'label': p.get('label') or f'P{i + 1}', 'point': p['point'],
                      'c_kernel': float(N1 @ ck[conn]), 'c_foam': float(N1 @ cn[conn])}
                if transient and k_times:
                    ckc = [float(N1 @ C_[conn]) for C_ in k_C[s]]
                    cfc = [float(series_fields[key][j][conn] @ N1) for j in range(len(k_times))]
                    pr['max_abs_dc_curve'] = float(np.max(np.abs(np.subtract(cfc, ckc))))
                    pr['peak_kernel'], pr['peak_foam'] = float(max(ckc)), float(max(cfc))
                probes.append(pr)
            if probes:
                row['probes'] = probes
            contrast.append(row)
            extra[f'dc{s}'] = cn - ck
            fields.append({'key': f'dc{s}', 'label': f'{spc["name"]}: OpenFOAM − kernel', 'unit': spc['unit']})
    x = np.concatenate([extra[f'c{s}'] for s in range(len(species))])
    s_ = {'physics': ['transport'], 'n_nodes': mesh.n_nodes, 'n_elements': mesh.n_elements,
          'n_dof': nc * len(species), 'element_type': mesh.element_type, 'converged': True,
          'n_iterations': len(foam[0][0]), 'final_residual': None, 'solver_method': 'openfoam',
          'wall_time_s': round(info['wall_s'], 3), 'material_model': 'scalar_transport',
          'mesh_hash': mesh_hash(mesh.nodes, mesh.elements), 'result_hash': array_hash(np.concatenate(
              [foam[s][1][-1] for s in range(len(species))])),
          'transport': {'steady': not transient, 'n_species': len(species), 'species': sp_out},
          'openfoam': {'version': info.get('version'), 'wall_s': info['wall_s'], 'command': info.get('command'),
                       'solver': 'scalarTransportFoam', 'cells': nc, 'cases': info.get('cases') or len(species),
                       'scheme': model['scheme'], 'dt': model['dt'] if transient else None,
                       'adapter_version': FOAM_ADAPTER_VERSION},
          'extra_fields': fields}
    if transient:
        s_['transport']['times'] = out_times
    else:
        bad = [species[i]['name'] for i, c in enumerate(info.get('cases') or []) if not c.get('steady_converged')]
        if bad:
            s_['converged'] = False
            s_['warnings'] = [f'OpenFOAM no alcanzó el residuo {fc.STEADY_RESIDUAL:g} en {fc.STEADY_MAX_ITER} '
                              f'iteraciones ({", ".join(bad)}): el contraste usa la última iteración.']
    if contrast:
        s_['contrast'] = {'kind': 'transport', 'species': contrast,
                          'rel_max': max(r['rel_max'] for r in contrast),
                          'rel_rms': max(r['rel_rms'] for r in contrast)}
    series = {'times': out_times, 'fields': series_fields} if transient and out_times else None
    return {'concentration': x, 'extra_fields': extra, 'time_series': series,
            'surface_triangles': mesh.extract_surface_triangles(), 'nodes': mesh.nodes.tolist(),
            'elements': mesh.elements.tolist(), 'summary': s_,
            'solve_info': {'method': 'openfoam', 'converged': True, 'final_residual': None}}


def _solve_flow(mesh, spec: dict, parent, emit) -> dict:
    from flask import current_app
    from app.design.services.post.data import run_path
    emit(20, 'escribiendo el caso OpenFOAM (sub-tetraedros → malla dual, una celda por nodo)')
    try:
        model = flow.build(mesh, spec)
    except fc.CaseError as e:
        raise FoamError(str(e)) from None
    work = tempfile.mkdtemp(prefix='foamflow_')
    try:
        emit(35, f'{model["application"]} en marcha ({len(model["pm"]["volumes"]):,} celdas)')
        try:
            out = flow.run(model, work, run_case)
        except fc.CaseError as e:
            raise FoamError(str(e)) from None
    finally:
        if not current_app.config.get('FOAM_KEEP_WORKDIR'):
            shutil.rmtree(work, ignore_errors=True)
    emit(85, 'pasando los campos a la malla')
    try:
        kf = flow.kernel_flow(run_path(parent))
    except Exception:                                          # noqa: BLE001
        kf = None
    return flow.build_result(mesh, model, out, kf, FOAM_ADAPTER_VERSION)


def run_hash(parent_hash: str) -> str:
    return hashlib.sha256(f'{parent_hash}:openfoam:{FOAM_ADAPTER_VERSION}'.encode()).hexdigest()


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
        raise FoamError(f'Run {run_id} no encontrado.')
    parent = db.session.get(SimulationRun, run.parent_run_id) if run.parent_run_id else None
    if parent is None or parent.status != 'done':
        raise FoamError('El run del kernel de referencia no existe o no ha terminado.')
    kernel = FEMKernel()
    kernel._update_run(run_id, 'running')
    try:
        spec = dict(parent.solver_config or {})
        check(spec)
        emit(10, 'reconstruyendo la malla del run')
        mesh, _ = kernel._build_mesh(spec)
        if parent.mesh_hash and mesh_hash(mesh.nodes, mesh.elements) != parent.mesh_hash:
            raise FoamError('La malla reconstruida no coincide con la del run del kernel: vuelve a simular el estudio.')
        if flow.is_flow(spec):
            result = _solve_flow(mesh, spec, parent, emit)
            result['summary']['contrast_of'] = str(parent.id)
            kernel._save_results(run_id, result, current_app)
            kernel._update_run(run_id, 'done', result)
            emit(100, 'hecho')
            return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
        emit(20, 'escribiendo los casos OpenFOAM')
        try:
            model = fc.build(mesh, spec)
        except fc.CaseError as e:
            raise FoamError(str(e)) from None
        work = tempfile.mkdtemp(prefix='foam_')
        try:
            emit(35, f'scalarTransportFoam en marcha ({len(model["pm"]["volumes"]):,} celdas, '
                     f'{len(model["species"])} especie(s))')
            foam, info = run_all(model, work)
        finally:
            if not current_app.config.get('FOAM_KEEP_WORKDIR'):
                shutil.rmtree(work, ignore_errors=True)
        emit(85, 'pasando los campos a la malla')
        try:
            kc = _kernel_conc(run_path(parent), len(model['species']))
        except Exception:                                      # noqa: BLE001
            kc = None
        result = build_result(mesh, model, foam, kc, spec, info)
        result['summary']['contrast_of'] = str(parent.id)
        kernel._save_results(run_id, result, current_app)
        kernel._update_run(run_id, 'done', result)
        emit(100, 'hecho')
        return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
    except Exception as e:
        kernel._update_run(run_id, 'failed', error=str(e))
        raise
