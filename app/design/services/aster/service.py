"""Code_Aster as a solver run from the job queue (FASE 11.11): contrast of a kernel run, like CalculiX.

``POST /api/design/solver/<run_id>/code_aster`` creates a SimulationRun ``purpose='aster'`` (parent = the kernel run)
and enqueues ``aster.solve`` (queue ``solve``). The handler (``solve``) rebuilds the run's mesh (``deck_mesh``; the mesh
hash must be the run's), writes the case (``deck.write_case``: .mail + .comm), runs ``run_aster`` (``command()``:
config / env ``ASTER_COMMAND``, else ``run_aster`` on PATH, else Docker image ``ASTER_DOCKER_IMAGE`` = caeviewer-aster,
docker/code_aster.Dockerfile = conda-forge code-aster), reads the MED (``med.read_fields``) and turns it into the
kernel's result format through the CalculiX builder (``ccx.service.build_result(solver='code_aster')``: same contrast —
static max |Δu| / |u|, peak σvM, 1 % most stressed nodes; modal / buckling: Δf or Δλ per mode, MAC on clusters of
repeated eigenvalues), so Results, hot spots and `/surface?against=` (same mesh hash → node by node) work unchanged.
Summary ``code_aster`` {version, wall_s, command, deck_lines, warnings (<A> alarms), notes}.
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

from . import deck, med

ASTER_ADAPTER_VERSION = 1
DEFAULT_IMAGE = 'caeviewer-aster'
DEFAULT_TIMEOUT_S = 3600
VOIGT = [0, 1, 2, 3, 5, 4]       # SIXX SIYY SIZZ SIXY SIXZ SIYZ → xx yy zz xy yz zx (ccx / frd order)


class AsterError(RuntimeError):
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


def command(workdir: str, job: str = 'job') -> list:
    """Command line that runs ``<workdir>/<job>.export``."""
    explicit = _cfg('ASTER_COMMAND')
    if explicit:
        return [*str(explicit).split(), f'{job}.export']
    exe = shutil.which('run_aster')
    if exe:
        return [exe, f'{job}.export']
    if shutil.which('docker'):
        return ['docker', 'run', '--rm', '-v', f'{os.path.abspath(workdir)}:/work', '-w', '/work',
                '-e', 'OMP_NUM_THREADS=1', _cfg('ASTER_DOCKER_IMAGE', DEFAULT_IMAGE), 'run_aster', f'{job}.export']
    raise AsterError('Code_Aster no está disponible en este worker: instala run_aster (conda-forge «code-aster»), '
                     'define ASTER_COMMAND o construye la imagen Docker caeviewer-aster '
                     '(docker/code_aster.Dockerfile).')


def available() -> dict:
    try:
        cmd = command(tempfile.gettempdir())
    except AsterError as e:
        return {'available': False, 'reason': str(e)}
    if cmd[0] == 'docker':
        img = _cfg('ASTER_DOCKER_IMAGE', DEFAULT_IMAGE)
        r = subprocess.run(['docker', 'image', 'inspect', img], capture_output=True)
        if r.returncode != 0:
            return {'available': False, 'reason': f'La imagen Docker {img} no está construida.'}
    return {'available': True, 'via': 'docker' if cmd[0] == 'docker' else 'local', 'command': cmd[0]}


def check(spec: dict) -> None:
    """Spec-level checks (web process, before enqueueing). Raises ExportError / AsterDeckError."""
    deck.check(spec)


def run_case(case: dict, workdir: str, job: str = 'job', timeout: float | None = None) -> dict:
    for ext in ('mail', 'comm'):
        with open(os.path.join(workdir, f'{job}.{ext}'), 'w', encoding='utf-8', newline='\n') as f:
            f.write(case[ext])
    with open(os.path.join(workdir, f'{job}.export'), 'w', encoding='ascii', newline='\n') as f:
        f.write(deck.export_file(job))
    cmd = command(workdir, job)
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=workdir, capture_output=True, env={**os.environ, 'OMP_NUM_THREADS': '1'},
                           timeout=float(timeout or _cfg('ASTER_TIMEOUT_S', DEFAULT_TIMEOUT_S)))
    except subprocess.TimeoutExpired:
        raise AsterError('Code_Aster superó el tiempo máximo.') from None
    wall = time.perf_counter() - t0
    mess_path = os.path.join(workdir, f'{job}.mess')
    mess = open(mess_path, encoding='utf-8', errors='replace').read() if os.path.exists(mess_path) else ''
    rmed = os.path.join(workdir, f'{job}.rmed')
    if r.returncode != 0 or not os.path.exists(rmed) or os.path.getsize(rmed) == 0:
        raise AsterError(f'Code_Aster terminó con código {r.returncode}: ' + (first_error(mess) or
                         (r.stdout or b'').decode('utf-8', 'replace')[-400:]))
    m = re.search(r'Version\s+([\d.]+)', mess)
    return {'rmed': rmed, 'wall_s': wall, 'version': m.group(1) if m else None, 'command': cmd[0],
            'warnings': alarms(mess)}


def _boxes(mess: str, kind: str) -> list[str]:
    """Text of the message boxes «║ <kind> <ID> … ╚» of the .mess file."""
    out = []
    for blk in re.findall(r'<' + kind + r'>\s*<([A-Z0-9_]+)>(.*?)╚', mess, flags=re.S):
        body = ' '.join(ln.strip(' ║').strip() for ln in blk[1].splitlines())
        out.append(f'{blk[0]}: ' + re.sub(r'\s+', ' ', body).strip())
    return out


def first_error(mess: str) -> str | None:
    for k in ('EXCEPTION', 'F', 'S', 'E'):
        b = _boxes(mess, k)
        if b:
            return b[0][:500]
    return None


def alarms(mess: str) -> list[str]:
    seen, out = set(), []
    for b in _boxes(mess, 'A'):
        key = b.split(':')[0]
        if key not in seen:
            seen.add(key)
            out.append(b[:300])
    return out[:10]


def to_res(fields: dict, kind: str, n_modes: int) -> dict:
    """MED fields → the .frd reader's layout (``frd.read``) that ``ccx.service.build_result`` consumes."""
    disp = fields.get('DEPL') or []
    sig = {s[0]: s for s in fields.get('SIGM_NOEU') or []}
    steps = []
    for nor, pdt, u, _ in disp:
        if kind == 'buckling' and not pdt > 0:          # PLUS_PETITE sorts by |λ|: reversed-load modes left out
            continue
        ids = np.arange(1, len(u) + 1)
        fl = {'DISP': (ids, u)}
        if nor in sig:
            fl['STRESS'] = (ids, sig[nor][2][:, VOIGT])
        steps.append({'value': pdt, 'modal': kind == 'modal', 'mode': nor, 'fields': fl})
    if kind == 'buckling':
        steps = steps[:n_modes]
    return {'steps': steps, 'static_first': False}


def build_result(mesh, fields: dict, kernel_rd, spec: dict, info: dict, case: dict) -> dict:
    from app.design.services.ccx.service import build_result as ccx_build
    res = to_res(fields, case['kind'], case['n_modes'])
    if case['kind'] == 'buckling' and not res['steps']:
        raise AsterError('Code_Aster no encontró factores de pandeo positivos (las cargas no comprimen la pieza).')
    return ccx_build(mesh, res, kernel_rd, spec, {**info, 'adapter_version': ASTER_ADAPTER_VERSION,
                                                  'name': 'Code_Aster (MODE_FLAMB)'}, solver='code_aster')


def run_hash(parent_hash: str) -> str:
    return hashlib.sha256(f'{parent_hash}:code_aster:{ASTER_ADAPTER_VERSION}'.encode()).hexdigest()


def solve(run_id: str, progress=None) -> dict:
    """Job body: the Code_Aster run ``run_id`` (purpose aster) of its parent kernel run."""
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
        raise AsterError(f'Run {run_id} no encontrado.')
    parent = db.session.get(SimulationRun, run.parent_run_id) if run.parent_run_id else None
    if parent is None or parent.status != 'done':
        raise AsterError('El run del kernel de referencia no existe o no ha terminado.')
    kernel = FEMKernel()
    kernel._update_run(run_id, 'running')
    try:
        spec = dict(parent.solver_config or {})
        check(spec)
        emit(10, 'reconstruyendo la malla del run')
        mesh, spec = kernel.deck_mesh(spec)
        if parent.mesh_hash and mesh_hash(mesh.nodes, mesh.elements) != parent.mesh_hash:
            raise AsterError('La malla reconstruida no coincide con la del run del kernel (cambió el mallador o la '
                             'geometría): vuelve a simular el estudio.')
        graph = db.session.get(DesignGraph, parent.graph_id)
        emit(25, 'escribiendo la malla y el fichero de comandos')
        case = deck.write_case(mesh, spec, f'{graph.name if graph else "Estudio"} run {parent.hash[:12]}')
        work = tempfile.mkdtemp(prefix='aster_')
        try:
            emit(35, 'Code_Aster en marcha')
            info = run_case(case, work)
            info['deck_lines'] = case['comm'].count('\n') + 1
            info['notes'] = case['notes']
            emit(85, 'leyendo el MED')
            fields = med.read_fields(info['rmed'])
            try:
                krd = RunData(run_path(parent))
                krd.path = run_path(parent)
            except Exception:                                      # noqa: BLE001
                krd = None
            result = build_result(mesh, fields, krd, spec, info, case)
        finally:
            if not current_app.config.get('ASTER_KEEP_WORKDIR'):
                shutil.rmtree(work, ignore_errors=True)
        result['summary']['contrast_of'] = str(parent.id)
        kernel._save_results(run_id, result, current_app)
        kernel._update_run(run_id, 'done', result)
        emit(100, 'hecho')
        return {'run_id': run_id, 'contrast': result['summary'].get('contrast')}
    except Exception as e:
        kernel._update_run(run_id, 'failed', error=str(e))
        raise
