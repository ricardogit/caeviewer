"""CalculiX as a solver run from the job queue (FASE 11.11): contrast of a kernel run.

``POST /api/design/solver/<run_id>/calculix`` creates a SimulationRun ``purpose='ccx'`` (parent = the kernel run) and
enqueues ``ccx.solve`` (queue ``solve``). The handler (``solve``):
  1. rebuilds the kernel run's mesh from its spec (CAD from the mesh cache or Gmsh in the worker; the mesh hash must be
     the run's), writes the Abaqus / CalculiX deck (``export_deck.write_deck``: the same exporter as «Exportar»; modal
     steps get ``*EL FILE S`` too) and refuses models CalculiX does not reproduce (``_calculix_limits``: bolts,
     rotational springs, loads / supports on a *DISTRIBUTING reference);
  2. runs ``ccx`` (``command()``: config / env ``CCX_COMMAND``, else ``ccx`` on PATH, else Docker image
     ``CCX_DOCKER_IMAGE`` = caeviewer-ccx with the work directory mounted), one thread, timeout ``CCX_TIMEOUT_S``;
  3. reads the .frd (``frd.read``): nodal displacements and CalculiX's nodal stresses (extrapolated and averaged by
     ccx itself) → the kernel's result format (HDF5 via ``FEMKernel._save_results``; modal → ``dynamic`` modes
     normalised like the kernel's: max |u| = 1 mm, largest component positive), so Results, hot spots and the
     comparison (`/surface?against=`, same mesh hash → node by node) work unchanged;
  4. summary ``calculix`` {version, wall_s, deck_lines, command} + ``contrast`` vs the kernel run: static — max |Δu|
     / max |u|, peak σvM (ccx nodal vs kernel nodal), nodal σvM difference at the 1 % most stressed nodes; modal —
     frequency error per mode, MAC with the kernel's mode (|φᵀψ|² / (φᵀφ ψᵀψ) on the nodal displacements).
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

from . import frd, nonlinear

CCX_ADAPTER_VERSION = 1
DEFAULT_IMAGE = 'caeviewer-ccx'
DEFAULT_TIMEOUT_S = 3600
CLUSTER_TOL = 1e-3          # relative frequency gap below which modes are treated as repeated (MAC on the subspace)
BENIGN = ('reading *STEP', 'Card image')       # «*STEP, NAME=…» is Abaqus syntax ccx ignores


class CCXError(RuntimeError):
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


def command(workdir: str, job: str) -> list:
    """Command line that runs ccx on ``<workdir>/<job>.inp``."""
    explicit = _cfg('CCX_COMMAND')
    if explicit:
        return [*str(explicit).split(), '-i', job]
    exe = shutil.which('ccx') or shutil.which('ccx_2.24') or shutil.which('ccx.exe')
    if exe:
        return [exe, '-i', job]
    if shutil.which('docker'):
        return ['docker', 'run', '--rm', '-v', f'{os.path.abspath(workdir)}:/work', '-w', '/work',
                '-e', 'OMP_NUM_THREADS=1', _cfg('CCX_DOCKER_IMAGE', DEFAULT_IMAGE), '/opt/conda/bin/ccx', '-i', job]
    raise CCXError('CalculiX no está disponible en este worker: instala ccx (conda-forge «calculix»), define '
                   'CCX_COMMAND o construye la imagen Docker caeviewer-ccx (docker/calculix.Dockerfile).')


def available() -> dict:
    try:
        cmd = command(tempfile.gettempdir(), 'x')
    except CCXError as e:
        return {'available': False, 'reason': str(e)}
    return {'available': True, 'via': 'docker' if cmd[0] == 'docker' else 'local', 'command': cmd[0]}


def _mesh_check(spec: dict) -> None:
    src = spec.get('mesh_source', 'inline')
    if src in ('graph', 'domain_2d', 'frame', 'shell'):
        raise CCXError(f'Malla «{src}»: CalculiX necesita la malla de tetraedros del estudio.')
    if src == 'inline' and not spec.get('nodes'):
        raise CCXError('Malla en línea no guardada con el run: el trabajo no puede reconstruirla para CalculiX.')


def check(spec: dict) -> None:
    """Spec-level checks (web process, before enqueueing). Raises ExportError / CCXError. Thermal, thermo-mechanical,
    J2, Neo-Hookean and orthotropic runs go to ``nonlinear`` (their own deck writer)."""
    from app.design.services.fem.export_deck import check_spec
    if nonlinear.kind_of(spec):
        nonlinear.check(spec)
        _mesh_check(spec)
        return
    check_spec(spec)
    a = (spec.get('analysis') or {}).get('type') or 'static'
    if a not in ('static', 'modal', 'buckling'):
        raise CCXError(f'Análisis «{a}»: el contraste con CalculiX cubre estático lineal, modal y pandeo lineal.')
    if spec.get('adhesives') and a in ('modal', 'buckling'):
        raise CCXError('El adhesivo va a CalculiX como contacto TIED, que necesita un paso estático: el contraste '
                       'modal / de pandeo con adhesivo no está disponible.')
    _mesh_check(spec)


FATAL = ('rejects', 'ignores', 'elements on', 'has no ROTARYI', 'softens')   # _calculix_limits lines that refuse


def limits(mesh, spec: dict) -> tuple[list, list]:
    """(fatal, notes) of ``export_deck._calculix_limits``: fatal = CalculiX gives another model (bolts, rotational
    springs, BCs / elements on a *DISTRIBUTING reference, rotary inertia); notes = known small differences
    (distributing weights, node-to-surface tie / penalty contact) reported with the contrast."""
    from app.design.services.fem.export_deck import _assembly, _calculix_limits
    lim = _calculix_limits(_assembly(mesh, spec))
    return [x for x in lim if x.startswith(FATAL)], [x for x in lim if not x.startswith(FATAL)]


def deck_for(mesh, spec: dict, title: str) -> str:
    from app.design.services.fem.export_deck import write_deck
    fatal, _ = limits(mesh, spec)
    if fatal:
        raise CCXError('CalculiX no reproduce este modelo: ' + '; '.join(fatal))
    text = write_deck(mesh, spec, 'inp', title)
    if (spec.get('analysis') or {}).get('type') in ('modal', 'buckling'):
        text = text.replace('*NODE FILE\nU\n*END STEP', '*NODE FILE\nU\n*EL FILE\nS\n*END STEP')
    return text


def run_ccx(text: str, workdir: str, job: str = 'job', timeout: float | None = None) -> dict:
    with open(os.path.join(workdir, f'{job}.inp'), 'w', encoding='ascii', errors='replace', newline='\n') as f:
        f.write(text)
    cmd = command(workdir, job)
    env = {**os.environ, 'OMP_NUM_THREADS': '1'}
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, env=env,
                           timeout=float(timeout or _cfg('CCX_TIMEOUT_S', DEFAULT_TIMEOUT_S)))
    except subprocess.TimeoutExpired:
        raise CCXError('CalculiX superó el tiempo máximo.') from None
    wall = time.perf_counter() - t0
    out = (r.stdout or '') + (r.stderr or '')
    frd_path = os.path.join(workdir, f'{job}.frd')
    if r.returncode != 0 or not os.path.exists(frd_path) or os.path.getsize(frd_path) == 0:
        errs = [ln.strip() for ln in out.splitlines() if '*ERROR' in ln or 'error' in ln.lower()][:4]
        raise CCXError(f'ccx terminó con código {r.returncode}: ' + (' | '.join(errs) or out[-400:]))
    m = re.search(r'Version\s+([\d.]+)', out)
    return {'frd': frd_path, 'wall_s': wall, 'version': m.group(1) if m else None, 'command': cmd[0],
            'warnings': [ln.strip() for ln in out.splitlines()
                         if '*WARNING' in ln and not any(b in ln for b in BENIGN)][:10]}


def _mac(a, b) -> float:
    a, b = a.ravel(), b.ravel()
    den = float(a @ a) * float(b @ b)
    return float((a @ b) ** 2 / den) if den > 0 else 0.0


def subspace_mac(psi, phis) -> float:
    """‖P ψ‖² / ‖ψ‖² with P the projection on span(φ): the MAC of a mode against a cluster of repeated
    frequencies (any rotation of a degenerate pair is as good as another)."""
    Q, _ = np.linalg.qr(np.column_stack([p.ravel() for p in phis]))
    v = psi.ravel()
    n = float(v @ v)
    return float(np.sum((Q.T @ v) ** 2) / n) if n > 0 else 0.0


TAGS = {'calculix': 'ccx', 'code_aster': 'aster'}     # suffix of the contrast keys per external solver


def build_result(mesh, res: dict, kernel_rd, spec: dict, info: dict, solver: str = 'calculix') -> dict:
    """Kernel-format result dict from the parsed .frd (or Code_Aster's MED in the same layout: ``aster.service``).
    ``res['static_first']`` (default True): the first step of a buckling result is the reference state (*BUCKLE)."""
    tag = TAGS[solver]
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    N = mesh.n_nodes
    steps = res['steps']
    if not steps:
        raise CCXError(f'El resultado de {solver} no tiene pasos.')
    an = (spec.get('analysis') or {}).get('type')
    modal = an in ('modal', 'buckling')
    buck = an == 'buckling'
    base = {'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
            'surface_triangles': mesh.extract_surface_triangles()}
    s = {'n_nodes': N, 'n_elements': int(len(mesh.elements)), 'n_dof': 3 * N, 'element_type': mesh.element_type,
         'converged': True, 'n_iterations': None, 'final_residual': None, 'solver_method': solver,
         'wall_time_s': round(info['wall_s'], 3), 'mesh_hash': mesh_hash(mesh.nodes, mesh.elements),
         solver: {'version': info['version'], 'wall_s': info['wall_s'], 'command': info['command'],
                  'deck_lines': info.get('deck_lines'), 'warnings': info['warnings'],
                  'notes': info.get('notes') or [],
                  'adapter_version': info.get('adapter_version', CCX_ADAPTER_VERSION)}}
    if not modal:
        st = steps[-1]
        if 'DISP' not in st['fields']:
            raise CCXError(f'El resultado de {solver} no tiene desplazamientos.')
        u = frd.nodal(*st['fields']['DISP'], N, 3)
        sig = frd.nodal(*st['fields']['STRESS'], N, 6) if 'STRESS' in st['fields'] else np.zeros((N, 6))
        vm = frd.von_mises(sig)
        el_vm = vm[mesh.elements].mean(axis=1)
        dmag = np.linalg.norm(u, axis=1)
        s.update({'max_displacement_m': float(dmag.max()), 'max_displacement_mm': round(float(dmag.max()) * 1e3, 6),
                  'max_von_mises_pa': float(vm.max()), 'max_von_mises_mpa': round(float(vm.max()) / 1e6, 4),
                  'max_von_mises_nodal_mpa': round(float(vm.max()) / 1e6, 4), 'result_hash': array_hash(u)})
        if kernel_rd is not None:
            uk = kernel_rd.u
            vk = kernel_rd.vm
            umax = float(np.linalg.norm(uk, axis=1).max()) or 1.0
            du = float(np.linalg.norm(u - uk, axis=1).max())
            top = np.argsort(-vk)[:max(1, len(vk) // 100)]
            s['contrast'] = {
                'kind': 'static', 'max_abs_du_m': du, 'rel_du': du / umax,
                'max_u_kernel_m': umax, f'max_u_{tag}_m': float(dmag.max()),
                'peak_vm_kernel_pa': float(vk.max()), f'peak_vm_{tag}_pa': float(vm.max()),
                'rel_peak_vm': float(vm.max() / vk.max() - 1) if vk.max() > 0 else None,
                'rel_vm_top1pct': float(np.abs(vm[top] - vk[top]).max() / vk.max()) if vk.max() > 0 else None}
        return {**base, 'displacement': u.tolist(), 'displacement_magnitude': dmag.tolist(),
                'von_mises_nodal': vm.tolist(), 'von_mises_elemental': el_vm.tolist(), 'summary': s}
    # *FREQUENCY: steps flagged MODAL (value = f [Hz]); *BUCKLE: step 1 = the static reference state (value 0), then
    # one step per mode (value = buckling factor)
    modes = ([st for st in steps[1 if res.get('static_first', True) else 0:] if 'DISP' in st['fields']] if buck else
             [st for st in steps if st['modal'] and 'DISP' in st['fields']])
    disp, vms, freqs = [], [], []
    for st in modes:
        u = frd.nodal(*st['fields']['DISP'], N, 3)
        peak = float(np.linalg.norm(u, axis=1).max()) or 1.0
        scale = 1e-3 / peak
        u = u * scale
        j = int(np.argmax(np.abs(u)))
        if u.ravel()[j] < 0:
            u, scale = -u, -scale
        sig = frd.nodal(*st['fields']['STRESS'], N, 6) * abs(scale) if 'STRESS' in st['fields'] else np.zeros((N, 6))
        disp.append(u)
        vms.append(frd.von_mises(sig))
        freqs.append(float(st['value']))
    # rigid modes come out at round-off frequencies (ccx ~1e-4 Hz, Code_Aster ~1e-3 Hz): relative to the highest
    rigid_f = max(1e-3, 1e-4 * max((abs(f) for f in freqs), default=0.0))
    if buck:
        labels = [f'Modo {i + 1} · λ = {f:.4g}' for i, f in enumerate(freqs)]
        s['buckling'] = {'load_factors': freqs, 'modes': [{'n': i + 1, 'load_factor': f, 'critical_force_N': None}
                                                          for i, f in enumerate(freqs)],
                         'prestate': {'max_u_mm': None, 'max_vm_mpa': None},
                         'note': f'Factores de pandeo de {info.get("name", "CalculiX (*BUCKLE)")}.'}
    else:
        labels = [f'Modo {i + 1} · {f:.4g} Hz' for i, f in enumerate(freqs)]
        s['modal'] = {'frequencies_hz': freqs, 'modes': [{'n': i + 1, 'f_hz': f, 'rigid': abs(f) < rigid_f}
                                                         for i, f in enumerate(freqs)],
                      'normalisation': 'max |u| = 1 mm (amplitud arbitraria; tensiones relativas)'}
    s['result_hash'] = array_hash(np.concatenate([np.asarray(freqs), np.abs(np.asarray(disp)).ravel()]))
    s['max_displacement_mm'] = 1.0
    if kernel_rd is not None and kernel_rd.dynamic:
        import h5py
        kf = list(kernel_rd.dynamic.get('values') or [])
        rows = []
        with h5py.File(kernel_rd.path, 'r') as f:
            phis = [np.asarray(f[f'fields/displacement/step_{j}']) for j in range(len(kf))
                    if f'fields/displacement/step_{j}' in f]
        for i, fc in enumerate(freqs[:len(phis)]):
            cl = [j for j in range(len(phis)) if kf[j] and abs(kf[j] / kf[i] - 1) < CLUSTER_TOL]
            rows.append({'n': i + 1, 'f_kernel_hz': kf[i], f'f_{tag}_hz': fc,
                         'rel_f': fc / kf[i] - 1 if kf[i] else None,
                         'mac': _mac(phis[i], disp[i]), 'mac_cluster': subspace_mac(disp[i], [phis[j] for j in cl]),
                         'cluster': [j + 1 for j in cl]})
        if buck:
            for r in rows:
                r['lambda_kernel'] = r.pop('f_kernel_hz')
                r[f'lambda_{tag}'] = r.pop(f'f_{tag}_hz')
                r['rel_lambda'] = r.pop('rel_f')
        rel = 'rel_lambda' if buck else 'rel_f'
        s['contrast'] = {'kind': 'buckling' if buck else 'modal', 'modes': rows,
                         'max_rel_f': max((abs(r[rel]) for r in rows if r[rel] is not None), default=None),
                         'min_mac': min((r['mac_cluster'] for r in rows), default=None)}
    default = 0 if buck else next((i for i, f in enumerate(freqs) if abs(f) >= rigid_f), 0)
    return {**base, 'displacement': disp[default].tolist(), 'von_mises_nodal': vms[default].tolist(),
            'summary': s, 'dynamic': {'kind': 'buckling' if buck else 'modes', 'values': freqs, 'labels': labels, 'default_step': default,
                                      'displacement': disp, 'von_mises': vms}}


def run_hash(parent_hash: str) -> str:
    return hashlib.sha256(f'{parent_hash}:calculix:{CCX_ADAPTER_VERSION}'.encode()).hexdigest()


def solve(run_id: str, progress=None) -> dict:
    """Job body: the ccx run ``run_id`` (purpose ccx) of its parent kernel run."""
    from flask import current_app
    from app.extensions import db
    from app.design.models.graph import DesignGraph
    from app.design.models.simulation import SimulationRun
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.post.data import RunData, run_path
    from app.design.services.traceability.hasher import mesh_hash
    emit = progress or (lambda p, m: None)
    run = db.session.get(SimulationRun, run_id)
    if run is None:
        raise CCXError(f'Run {run_id} no encontrado.')
    parent = db.session.get(SimulationRun, run.parent_run_id) if run.parent_run_id else None
    if parent is None or parent.status != 'done':
        raise CCXError('El run del kernel de referencia no existe o no ha terminado.')
    kernel = FEMKernel()
    kernel._update_run(run_id, 'running')
    try:
        spec = dict(parent.solver_config or {})
        check(spec)
        emit(10, 'reconstruyendo la malla del run')
        mesh, spec = kernel.deck_mesh(spec)
        if parent.mesh_hash and mesh_hash(mesh.nodes, mesh.elements) != parent.mesh_hash:
            raise CCXError('La malla reconstruida no coincide con la del run del kernel (cambió el mallador o la '
                           'geometría): vuelve a simular el estudio.')
        graph = db.session.get(DesignGraph, parent.graph_id)
        title = f'{graph.name if graph else "Estudio"} run {parent.hash[:12]}'
        emit(25, 'escribiendo el mazo .inp')
        kind = nonlinear.kind_of(spec)
        if kind == 'plastic' and ((parent.summary or {}).get('plasticity') or {}).get('limit_load_reached'):
            raise CCXError('El run del kernel se detuvo en la carga límite: CalculiX no llegaría a la misma carga '
                           '(contrasta un run que alcance λ = 1).')
        if kind:
            text, nl_info = nonlinear.write(mesh, spec, title)
        else:
            text, nl_info = deck_for(mesh, spec, title), None
        work = tempfile.mkdtemp(prefix='ccx_')
        try:
            emit(35, 'CalculiX en marcha')
            info = run_ccx(text, work)
            info['deck_lines'] = text.count('\n') + 1
            info['notes'] = nl_info['notes'] if nl_info else limits(mesh, spec)[1]
            emit(85, 'leyendo el .frd')
            res = frd.read(info['frd'])
            if nl_info:
                try:
                    kf = nonlinear.kernel_fields(run_path(parent))
                except Exception:                                  # noqa: BLE001
                    kf = None
                result = nonlinear.build_result(mesh, res, kf, spec, info, kind)
            else:
                try:
                    krd = RunData(run_path(parent))
                    krd.path = run_path(parent)
                except Exception:                                  # noqa: BLE001
                    krd = None
                result = build_result(mesh, res, krd, spec, info)
        finally:
            if not current_app.config.get('CCX_KEEP_WORKDIR'):
                shutil.rmtree(work, ignore_errors=True)
        result['summary']['contrast_of'] = str(parent.id)
        kernel._save_results(run_id, result, current_app)
        kernel._update_run(run_id, 'done', result)
        emit(100, 'hecho')
        return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
    except Exception as e:
        kernel._update_run(run_id, 'failed', error=str(e))
        raise
