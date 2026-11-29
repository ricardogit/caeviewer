"""Built-in job handlers. Imported lazily by handlers.get_handler()."""
import platform
import socket
import time

from app.jobs.handlers import handler, JobCancelled, SocketIOProxy


@handler('dummy', queue='default', api_enqueueable=True)
def dummy(ctx, payload):
    """Fase 0 smoke test: N steps of sleep with progress, optional forced failure."""
    steps = max(1, min(int(payload.get('steps', 10)), 600))
    delay = max(0.0, min(float(payload.get('delay_s', 0.5)), 10.0))
    for i in range(steps):
        ctx.check_cancel()
        time.sleep(delay)
        ctx.progress(100.0 * (i + 1) / steps, f"Paso {i + 1}/{steps}", force=True)
        if payload.get('fail_at') == i + 1:
            raise RuntimeError(f"Fallo forzado en el paso {i + 1}")
    return {
        'steps': steps,
        'host': socket.gethostname(),
        'platform': platform.platform(),
        'python': platform.python_version(),
    }


@handler('fem.solve', queue='solve')
def fem_solve(ctx, payload):
    """Native FEMKernel solve for a SimulationRun (replaces the in-process thread)."""
    from flask import current_app
    from app.design.services.fem.kernel import FEMKernel
    from app.design.models.simulation import SimulationRun
    from app.extensions import db

    run_id = payload['run_id']
    spec = payload['spec']
    kernel = FEMKernel()
    proxy = SocketIOProxy(ctx)
    kernel.solve_async(app=current_app._get_current_object(), run_id=run_id,
                       solver_spec=spec, socketio=proxy)

    db.session.expire_all()
    run = db.session.get(SimulationRun, run_id)
    if ctx.cancelled:
        if run is not None:
            run.status = 'cancelled'
            db.session.commit()
        raise JobCancelled()
    if run is None:
        raise RuntimeError(f"SimulationRun {run_id} disappeared during solve")
    if run.status != 'done':
        # solve_async swallows exceptions after emitting solver_error; surface them on the job.
        raise RuntimeError(proxy.last_error or f"Solver terminó con estado '{run.status}'")
    return {'run_id': run_id, 'status': run.status, 'wall_time': run.wall_time,
            'converged': run.converged, 'n_iterations': run.n_iterations}


@handler('fem.adaptive', queue='solve')
def fem_adaptive(ctx, payload):
    """FASE 3 adaptive loop (solve -> ZZ/SPR estimate -> refine) for a SimulationRun(purpose='adaptive')."""
    from flask import current_app
    from app.design.services.fem.kernel import FEMKernel
    from app.design.models.simulation import SimulationRun
    from app.extensions import db

    run_id = payload['run_id']
    proxy = SocketIOProxy(ctx)
    FEMKernel().solve_adaptive_async(app=current_app._get_current_object(), run_id=run_id,
                                     solver_spec=payload['spec'], socketio=proxy)
    db.session.expire_all()
    run = db.session.get(SimulationRun, run_id)
    if ctx.cancelled:
        if run is not None:
            run.status = 'cancelled'
            db.session.commit()
        raise JobCancelled()
    if run is None or run.status != 'done':
        raise RuntimeError(proxy.last_error or f"Adaptativo terminó con estado '{getattr(run, 'status', None)}'")
    return {'run_id': run_id, 'status': run.status, 'cycles': len(run.adaptive_log or []),
            'final_error': (run.summary or {}).get('adaptive', {}).get('final_error')}


@handler('topology.simp', queue='solve')
def topology_simp(ctx, payload):
    """FASE 4: SIMP topology optimization for a SimulationRun (purpose='topology')."""
    from app.design.services.topology.runner import run_topology
    return run_topology(ctx, payload['run_id'], payload['spec'])


@handler('rom.build', queue='solve')
def rom_build(ctx, payload):
    """FASE 5: POD-Galerkin ROM for a SimulationRun (purpose='rom')."""
    from app.design.services.rom.runner import run_rom_build
    return run_rom_build(ctx, payload['run_id'], payload['spec'])


@handler('env.scenarios', queue='solve')
def env_scenarios(ctx, payload):
    """FASE 10.7: outfall scenario ROM (unit-response tracers per wind scenario) for a SimulationRun (env_rom)."""
    from app.design.services.env.runner import run_env_rom
    return run_env_rom(ctx, payload['run_id'], payload['spec'])


@handler('env.mc', queue='solve')
def env_mc(ctx, payload):
    """FASE 10.7: exceedance-probability Monte Carlo on a scenario ROM (SimulationRun env_mc)."""
    from app.design.services.env.runner import run_env_mc
    return run_env_mc(ctx, payload['run_id'], payload['spec'])


@handler('env.calibrate', queue='solve')
def env_calibrate(ctx, payload):
    """FASE 10.7 ↔ FASE 8: Manning n from field levels / currents by reruns (SimulationRun env_cal)."""
    from app.design.services.env.runner import run_env_calibrate
    return run_env_calibrate(ctx, payload['run_id'], payload['spec'])


@handler('explore.doe', queue='solve')
def explore_doe(ctx, payload):
    """FASE 11.3: design of experiments over the study's parameters (SimulationRun purpose='explore')."""
    from app.design.services.explore.runner import run_explore
    return run_explore(ctx, payload['run_id'], payload['spec'])


@handler('learn.train', queue='solve')
def learn_train(ctx, payload):
    """FASE 11.8: Kriging / POD field surrogate from the study's runs (SimulationRun purpose='learn')."""
    from app.design.services.learn.service import run_learn
    return run_learn(ctx, payload['run_id'], payload['spec'])


@handler('explore.optimize', queue='solve')
def explore_optimize(ctx, payload):
    """FASE 11.3: constrained / multi-objective optimization (SimulationRun purpose='explore')."""
    from app.design.services.explore.runner import run_explore
    return run_explore(ctx, payload['run_id'], payload['spec'])


@handler('uncertainty.mc', queue='solve')
def uncertainty_mc(ctx, payload):
    """FASE 6: Monte Carlo uncertainty propagation for a SimulationRun (purpose='uncertainty')."""
    from app.design.services.material.runner import run_uncertainty
    return run_uncertainty(ctx, payload['run_id'], payload['spec'])


@handler('frame.to_solid', queue='default')
def frame_to_solid(ctx, payload):
    """FASE 11.9: frame study → STEP (Gmsh OCC) → Geometry + new study version with the solid."""
    from app.design.services.frame_service import to_solid
    return to_solid(payload['graph_id'], payload.get('settings') or {},
                    progress=lambda p, m: ctx.progress(p, m, force=True))


@handler('ccx.solve', queue='solve')
def ccx_solve(ctx, payload):
    """FASE 11.11: CalculiX contrast of a kernel run (deck from the exporter, ccx local or Docker, .frd → run)."""
    from app.design.services.ccx.service import solve
    return solve(payload['run_id'], progress=lambda p, m: ctx.progress(p, m, force=True))


@handler('aster.solve', queue='solve')
def aster_solve(ctx, payload):
    """FASE 11.11: Code_Aster contrast of a kernel run (.mail + .comm, run_aster local or Docker, MED → run)."""
    from app.design.services.aster.service import solve
    return solve(payload['run_id'], progress=lambda p, m: ctx.progress(p, m, force=True))


@handler('mf6.solve', queue='solve')
def mf6_solve(ctx, payload):
    """FASE 10.8: MODFLOW 6 contrast of a groundwater kernel run (DIS grid on the study box, mf6 local or Docker)."""
    from app.design.services.mf6.service import solve
    return solve(payload['run_id'], progress=lambda p, m: ctx.progress(p, m, force=True))


@handler('foam.solve', queue='solve')
def foam_solve(ctx, payload):
    """FASE 10.8: OpenFOAM scalarTransportFoam contrast of a species-transport kernel run (local or Docker)."""
    from app.design.services.foam.service import solve
    return solve(payload['run_id'], progress=lambda p, m: ctx.progress(p, m, force=True))


@handler('telemac.solve', queue='solve')
def telemac_solve(ctx, payload):
    """FASE 10.8: TELEMAC-2D (+ WAQTEL decay) contrast of a shallow-water kernel run (same 2-D mesh, local or Docker)."""
    from app.design.services.telemac.service import solve
    return solve(payload['run_id'], progress=lambda p, m: ctx.progress(p, m, force=True))


@handler('dflowfm.solve', queue='solve')
def dflowfm_solve(ctx, payload):
    """FASE 10.8: D-Flow FM (Delft3D FM) contrast of a 2-D shallow-water kernel run (same triangles, local or Docker)."""
    from app.design.services.dflowfm.service import solve
    return solve(payload['run_id'], progress=lambda p, m: ctx.progress(p, m, force=True))


@handler('twin.deviation', queue='solve')
def twin_deviation(ctx, payload):
    """FASE 11.6: align a scan with the nominal study mesh and measure the deviation per face (may mesh CAD)."""
    from app.design.services.twin.service import measure_deviation
    return measure_deviation(payload['scan_id'], payload['graph_id'], payload.get('settings') or {},
                             progress=lambda p, m, force=False: ctx.progress(p, m, force=force))


@handler('writeback.prepare', queue='solve')
def writeback_prepare(ctx, payload):
    """CAD write-back, step 1 (no OCC): nominal + deformed mesh of the run (mesh cache) → per-face displacement
    fields → enqueue ``geometry.writeback`` (OCC worker). Returns the child job id."""
    from flask import current_app
    from app.extensions import db
    from app.design.models.simulation import SimulationRun
    from app.design.services import writeback as wb
    from app.jobs.queue import enqueue
    run = db.session.get(SimulationRun, payload['run_id'])
    if run is None:
        raise RuntimeError('Run not found')
    ctx.progress(10, 'Reconstruyendo la malla nominal y la deformada', force=True)
    info = wb.prepare(run, current_app.config['DATA_DIR'])
    child = enqueue('geometry.writeback', {'run_id': str(run.id), 'geometry_id': run.solver_config['geometry_id'],
                                           'fields': info['path'], 'what': info['what'],
                                           'graph_id': payload.get('graph_id')},
                    parent_job_id=ctx.job.id, commit=True)
    ctx.progress(100, 'Campos listos; deformando el CAD en el worker de geometría', force=True)
    return {**info, 'job_id': str(child.id)}
