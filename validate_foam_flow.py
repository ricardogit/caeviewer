"""Hito FASE 10.8 (OpenFOAM flow) — contrast of the kernel's steady / transient laminar Navier–Stokes runs (Taylor–Hood
P2-P1) with simpleFoam / pimpleFoam on the same mesh.

The FV mesh is the **polyhedral dual** (``polyDualMesh``) of the T10 split into 8 sub-tets: one cell per kernel node.
FV on the tets themselves (non-orthogonality 50° mean, 77° max) was first order and +9.5 % off in a Poiseuille flow
rate at 21 × 9 nodes; on the dual it converges at second order.

1. Adapter without DB (OpenFOAM local or Docker image opencfd/openfoam-default:2406):
   a. plane Poiseuille flow driven by an inlet pressure (walls, slip sides, free outlet) on three meshes: the kernel is
      exact (quadratic), OpenFOAM's flow rate / wall force converge to the analytic ones;
   b. lid-driven cavity Re 100 (16 × 16 one element thick): both vs Ghia / Marchi on the centre lines;
   c. Schäfer–Turek 2D-1 (cylinder in a channel, Re 20, parabolic inflow given node by node, free outlet): c_D, c_L of
      both vs the DFG reference 5.5795 / 0.010619 — forces from the kernel's consistent reactions and OpenFOAM's
      ``forces`` function object;
   d. start-up of the Poiseuille flow from rest (BDF2 in both): centre velocity vs the series solution at four times;
   e. refusals: Stokes, turbulence, gravity, Crank–Nicolson.
2. Server (app in process + worker): Navier–Stokes graph study (channel 4 × 2 × 1 mm, water, inlet pressure) →
   «Contrastar con OpenFOAM» (POST /solver/<run>/openfoam → job foam.solve) → contrast + fields; a Stokes run → 422.

    python validate_foam_flow.py [--no-server] [--server-only] [--quick]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
import time

import numpy as np

OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f'   {"✓" if cond else "✗"} {msg}')


def info(msg):
    print(f'   · {msg}')


L, H, W, MU, RHO, UM = 0.1, 0.01, 0.002, 1e-3, 1000.0, 0.005
DP = 8 * MU * L * UM / H ** 2
GHIA = {'umin': -0.21090, 'vmax': 0.17527, 'vmin': -0.24533}
MARCHI = {'umin': -0.2140424, 'vmax': 0.1795728, 'vmin': -0.2538030}     # 1024², Marchi et al. 2009, Re 100
ST_CD, ST_CL = 5.57953523384, 0.010618948146                            # DFG 2D-1 (John 2004)


def kernel(mesh, spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel()._solve(None, json.loads(json.dumps({'tier': 2, **spec})), None, mesh=mesh)


def foam(mesh, spec, res):
    from app.design.services.foam import flow, service as fs
    model = flow.build(mesh, spec)
    with tempfile.TemporaryDirectory() as d:
        out = flow.run(model, d, fs.run_case)
    return flow.build_result(mesh, model, out, flow.kernel_from_result(res), fs.FOAM_ADAPTER_VERSION)


def channel(nx, ny, **kw):
    from app.design.services.fem.mesh import FEMMesh
    m = FEMMesh.generate_grid(np.linspace(0, L, nx), np.linspace(0, H, ny), np.linspace(0, W, 2), order=2)
    s = {'physics': ['fluid'], 'material': {'type': 'newtonian_fluid', 'mu': MU, 'rho': RHO, 'inertia': True},
         'bcs': [{'face_set': 'y0', 'dofs': [0, 1, 2], 'values': [0, 0, 0], 'label': 'pared inferior'},
                 {'face_set': 'y1', 'dofs': [0, 1, 2], 'values': [0, 0, 0], 'label': 'pared superior'},
                 {'face_set': 'z0', 'dofs': [2], 'values': [0]}, {'face_set': 'z1', 'dofs': [2], 'values': [0]}],
         'loads': [{'face_set': 'x0', 'pressure': DP}]}
    s.update(kw)
    return m, s


def flows(r, fs_):
    return next(abs(f['flow_m3_s']) for f in r['summary']['fluid']['flow_rates'] if f['face_set'] == fs_)


def poiseuille(quick):
    print('1a. Poiseuille plano (presión de entrada, paredes y, deslizamiento z, salida libre)')
    Q, F = 2 / 3 * UM * H * W, DP * H / 2 * W                         # flow rate, wall force (τ_w L W = ΔP H W / 2)
    errs = []
    for nx, ny in ((11, 5), (21, 9)) + (() if quick else ((41, 17),)):
        m, s = channel(nx, ny)
        t0 = time.perf_counter()
        rk = kernel(m, s)
        r = foam(m, s, rk)
        c, of = r['summary']['contrast'], r['summary']['openfoam']
        qk, qf = flows(rk, 'x0'), flows(r, 'x0')
        fw = next(f['force_foam_N'][0] for f in c['forces'] if f['label'] == 'pared inferior')
        errs.append(abs(qf / Q - 1))
        info(f'{nx} × {ny} nodos: {of["cells"]} celdas duales ({of["sub_tets"]} sub-tetraedros), SIMPLE '
             f'{of["steady_iterations"]} it.; Q kernel {qk / Q - 1:+.1e}, OpenFOAM {qf / Q - 1:+.2%}; fuerza en la '
             f'pared OpenFOAM {fw / F - 1:+.2%}; |Δv| RMS {c["rel_rms_dv"]:.1e}, '
             f'máx. interior {c["rel_dv_interior"]:.1e}; Δp RMS {c["rel_rms_dp"]:.1e}'
             f'  ({time.perf_counter() - t0:.0f} s)')
        check(abs(qk / Q - 1) < 1e-8 and of['steady_converged'] and of['cells'] == m.n_nodes,
              f'{nx} × {ny}: kernel exacto, SIMPLE convergido, una celda por nodo')
    order = np.log2(np.array(errs[:-1]) / np.array(errs[1:]))
    check(errs[-1] < 1e-2 and np.all(order > 1.5),
          f'caudal OpenFOAM vs analítico {", ".join(f"{e:.2%}" for e in errs)} (h/2 cada vez): orden '
          f'{", ".join(f"{o:.1f}" for o in order)}')


def cavity(n=16):
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.validation.sensors import MeshProbe
    print(f'1b. Cavidad con tapa móvil Re 100 ({n} × {n}, un elemento de espesor)')
    m = FEMMesh.generate_cantilever(1.0, 1.0, 1.0 / n, n, order=2)
    s = {'physics': ['fluid'], 'material': {'type': 'newtonian_fluid', 'mu': 0.01, 'rho': 1.0, 'inertia': True},
         'bcs': [{'face_set': 'y1', 'dofs': [0, 1, 2], 'values': [1.0, 0, 0], 'label': 'tapa'}]
         + [{'face_set': f, 'dofs': [0, 1, 2], 'label': f} for f in ('fixed', 'tip', 'y0')]
         + [{'face_set': f, 'dofs': [2]} for f in ('z0', 'z1')], 'loads': []}
    t0 = time.perf_counter()
    rk = kernel(m, s)
    r = foam(m, s, rk)
    c, of = r['summary']['contrast'], r['summary']['openfoam']
    probe = MeshProbe(m.nodes, m.elements)
    q = np.linspace(0, 1, 1601)
    zc = 0.5 / n

    def lines(v):
        def line(pts, k):
            el, nat, _ = probe.locate(pts)
            return probe.displacement(v, el, nat)[:, k]
        u = line(np.stack([0.5 + 0 * q, q, zc + 0 * q], 1), 0)
        w = line(np.stack([q, 0.5 + 0 * q, zc + 0 * q], 1), 1)
        return {'umin': u.min(), 'vmax': w.max(), 'vmin': w.min()}
    gk, gf = lines(rk['velocity']), lines(r['velocity'])
    info(f'{of["cells"]} celdas, SIMPLE {of["steady_iterations"]} it., cerrada (pRefCell): {of["enclosed"]}; '
         f'|Δv| RMS {c["rel_rms_dv"]:.1e} de la tapa, máx. interior {c["rel_dv_interior"]:.1e}  '
         f'({time.perf_counter() - t0:.0f} s)')
    for k, lbl in (('umin', 'u mín. (x = 0.5)'), ('vmax', 'v máx. (y = 0.5)'), ('vmin', 'v mín. (y = 0.5)')):
        ek, ef = gk[k] / MARCHI[k] - 1, gf[k] / MARCHI[k] - 1
        check(abs(ek) < 5e-3 and abs(ef) < 4e-2, f'{lbl}: kernel {gk[k]:.5f} ({ek:+.2%}), OpenFOAM {gf[k]:.5f} '
              f'({ef:+.2%}) vs 1024² {MARCHI[k]:.5f} (Ghia {GHIA[k]:.5f})')
    check(of['enclosed'] and c['rel_rms_dv'] < 2e-2,
          f'campo: |Δv| RMS {c["rel_rms_dv"]:.2%} de la velocidad de la tapa')


def cylinder(quick):
    sys.path.insert(0, '.')
    from validate_ns_transient import cylinder_mesh
    print('1c. Schäfer–Turek 2D-1: cilindro en un canal, Re 20 (perfil parabólico nodo a nodo, salida libre)')
    h = (0.02, 0.07) if quick else (0.012, 0.05)
    m, dz = cylinder_mesh(*h)
    Hc, Um, D = 0.41, 0.3, 0.1
    bcs = [{'face_set': 'walls', 'dofs': [0, 1, 2], 'label': 'paredes'},
           {'face_set': 'cylinder', 'dofs': [0, 1, 2], 'label': 'cilindro'},
           {'face_set': 'z0', 'dofs': [2]}, {'face_set': 'z1', 'dofs': [2]}]
    for i in np.unique(m.face_sets['inlet']):
        y = m.nodes[i, 1]
        m.node_sets[f'in{i}'] = np.array([i])
        bcs.append({'node_set': f'in{i}', 'dofs': [0, 1, 2], 'values': [4 * Um * y * (Hc - y) / Hc ** 2, 0, 0]})
    s = {'physics': ['fluid'], 'material': {'type': 'newtonian_fluid', 'mu': 1e-3, 'rho': 1.0, 'inertia': True},
         'bcs': bcs, 'loads': []}
    t0 = time.perf_counter()
    rk = kernel(m, s)
    tk = time.perf_counter() - t0
    r = foam(m, s, rk)
    c, of = r['summary']['contrast'], r['summary']['openfoam']
    scale = 2 / (1.0 * (2 * Um / 3) ** 2 * D * dz)
    fk = next(f['force_N'] for f in rk['summary']['fluid']['forces'] if f['face_set'] == 'cylinder')
    ff = next(f['force_foam_N'] for f in c['forces'] if f['face_set'] == 'cylinder')
    cdk, clk, cdf, clf = fk[0] * scale, fk[1] * scale, ff[0] * scale, ff[1] * scale
    info(f'{m.n_nodes} nodos ({tk:.0f} s kernel), {of["cells"]} celdas OpenFOAM, SIMPLE {of["steady_iterations"]} it. '
         f'({of["wall_s"]:.0f} s); |Δv| RMS {c["rel_rms_dv"]:.1e} de v máx., Δp RMS {c["rel_rms_dp"]:.1e} del rango')
    check(abs(cdk / ST_CD - 1) < 1e-2 and abs(cdf / ST_CD - 1) < 3e-2,
          f'c_D kernel {cdk:.4f} ({cdk / ST_CD - 1:+.2%}), OpenFOAM {cdf:.4f} ({cdf / ST_CD - 1:+.2%}) vs {ST_CD:.4f}')
    check(abs(clk - ST_CL) < 5e-3, f'c_L kernel {clk:.4f} vs {ST_CL:.4f}')
    info(f'c_L OpenFOAM {clf:.4f}: la sustentación es 0.2 % de la resistencia; Δc_L {clf - ST_CL:+.3f} = un giro de la '
         f'fuerza de {np.degrees(np.arctan2(clf, cdf) - np.arctan2(ST_CL, ST_CD)):+.2f}° (malla gruesa, sin comprobar)')
    check(of['steady_converged'] and c['rel_rms_dv'] < 3e-2 and len(c['forces']) >= 2,
          f'SIMPLE convergido, fuerzas por cara {[f["label"] for f in c["forces"]]}')


def startup(quick):
    print('1d. Arranque del Poiseuille desde el reposo (BDF2 en ambos, 40 pasos, 4 salidas) vs la serie')
    nu = MU / RHO
    T = 0.1 * H * H / nu
    G = DP / L

    def ue(t):
        return G / (2 * MU) * H * H / 4 - sum(
            4 * G * H * H / (MU * np.pi ** 3 * k ** 3) * np.sin(k * np.pi / 2)
            * np.exp(-(k * np.pi / H) ** 2 * nu * t) for k in range(1, 200, 2))
    last = []
    for nx, ny in ((21, 9),) + (() if quick else ((41, 17),)):
        m, s = channel(nx, ny, time={'t_end': T, 'n_steps': 40, 'scheme': 'bdf2', 'n_output': 4})
        t0 = time.perf_counter()
        rk = kernel(m, s)
        r = foam(m, s, rk)
        c, of = r['summary']['contrast'], r['summary']['openfoam']
        centre = np.flatnonzero((np.abs(m.nodes[:, 1] - H / 2) < 1e-9) & (m.nodes[:, 0] > 0.3 * L)
                                & (m.nodes[:, 0] < 0.7 * L))
        ks, fs_ = rk['time_series'], r['time_series']
        rows = []
        for i, t in enumerate(fs_['times']):
            j = int(np.argmin(np.abs(np.asarray(ks['times']) - t)))
            uk = ks['fields']['vx'][j][centre].mean() / 1e3
            uf = fs_['fields']['vx'][i][centre].mean() / 1e3
            rows.append((t, uk / ue(t) - 1, uf / ue(t) - 1))
        last.append(max(abs(b) for _, _, b in rows))
        info(f'{nx} × {ny}: pimpleFoam {of["cells"]} celdas, Δt {of["dt"]:.3g} s; u en el eje vs serie: '
             + '; '.join(f't = {t:.1f} s kernel {a:+.2%}, OpenFOAM {b:+.2%}' for t, a, b in rows)
             + f'; |Δv| máx. en las salidas {c.get("max_rel_dv_series", float("nan")):.1e}  '
             f'({time.perf_counter() - t0:.0f} s)')
        check(len(rows) == 4 and all(abs(a) < 5e-3 for _, a, _ in rows) and c.get('max_rel_dv_series', 1) < 8e-2,
              f'{nx} × {ny}: kernel ≤ 0.5 % de la serie en las 4 salidas, contraste en cada salida')
    ok = last[-1] < (4e-2 if quick else 1.5e-2) and (len(last) < 2 or last[1] < last[0] / 2)
    check(ok, f'OpenFOAM vs serie, error máx. {", ".join(f"{e:.2%}" for e in last)} (error espacial del FV: con 2 '
          'correcciones externas PIMPLE salía un 20 % tarde)')


def refusals():
    from app.design.services.foam import case as fc, flow
    print('1e. Rechazos')
    _, s = channel(5, 3)
    m = s['material']
    for lbl, bad in (('Stokes', {'material': {**m, 'inertia': False}}),
                     ('RANS k-ε', {'material': {**m, 'turbulence': {'model': 'k_epsilon'}}}),
                     ('gravedad', {'loads': [{'gravity': [0, -9.81, 0]}]}),
                     ('Crank–Nicolson', {'time': {'t_end': 1.0, 'n_steps': 10, 'scheme': 'cn'}})):
        try:
            flow.check({**s, **bad})
            check(False, f'{lbl}: aceptado')
        except fc.CaseError as e:
            check(True, f'{lbl} → «{str(e)[:80]}»')


def local(quick):
    from app.design.services.foam import service as fs
    av = fs.available()
    print(f'OpenFOAM: {av}')
    if not av['available']:
        check(False, 'OpenFOAM no disponible (simpleFoam en el PATH o la imagen Docker)')
        return
    poiseuille(quick)
    cavity()
    cylinder(quick)
    startup(quick)
    refusals()


def server():
    from app import create_app
    from app.extensions import db
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    G, V = '/api/design/graph', '/api/design/solver'
    created = []
    print('2. Servidor: run Navier–Stokes del kernel → «Contrastar con OpenFOAM» (job foam.solve en el worker)')

    def wait(rid, limit=900):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'
    Lc, Wc, Hc, dp, mu = 4e-3, 2e-3, 1e-3, 2.0, 1.002e-3
    try:
        gid = c.post(f'{G}/', json={'name': 'HITO 10.8 canal OpenFOAM', 'tier': 1}).get_json()['id']
        created.append(gid)

        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Canal 4×2×1', {'shape': 'beam', 'length_mm': 4, 'width_mm': 2, 'height_mm': 1,
                                              'n_div': 16, 'element_order': 2})
        mat = add('MATERIAL', 'Agua', {'model_type': 'newtonian_fluid', 'mu': mu, 'rho': 998,
                                       'flow_model': 'navier_stokes'})
        bcs = [add('BC', 'Pared inf.', {'bc_type': 'fixed', 'face_set': 'z0'}),
               add('BC', 'Pared sup.', {'bc_type': 'fixed', 'face_set': 'z1'}),
               add('BC', 'Lateral y0', {'bc_type': 'roller_y', 'face_set': 'y0'}),
               add('BC', 'Lateral y1', {'bc_type': 'roller_y', 'face_set': 'y1'})]
        ld = add('LOAD', 'Presión de entrada', {'load_type': 'pressure', 'magnitude': dp, 'unit': 'Pa',
                                                'face_set': 'fixed'})
        for s_, t, k in [(mat, geo, 'CONSTRAINS_MATERIAL'), (ld, geo, 'APPLIED_TO')] + \
                [(b, geo, 'CONSTRAINS_BC') for b in bcs]:
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s_, 'target_id': t, 'edge_type': k}).status_code == 201
        r = c.post(f'{V}/{gid}/run', json={})
        assert r.status_code == 202, r.get_json()
        rid = r.get_json()['run_id']
        st = wait(rid)
        runs = c.get(f'{V}/runs?graph_id={gid}').get_json()['runs']
        kr = next(x for x in runs if x['run_id'] == rid)
        r = c.post(f'{V}/{rid}/openfoam')
        check(st == 'done' and kr.get('flow_model') == 'navier_stokes' and r.status_code == 202,
              f'run Navier–Stokes {st} (flow_model {kr.get("flow_model")}); POST /openfoam → {r.status_code} '
              f'{"" if r.status_code == 202 else r.get_json()}')
        if r.status_code == 202:
            fid = r.get_json()['run_id']
            st = wait(fid)
            res = c.get(f'{V}/{fid}/results').get_json()
            s = res.get('summary') or {}
            k = s.get('contrast') or {}
            of = s.get('openfoam') or {}
            Q = dp * Wc * Hc ** 3 / (12 * mu * Lc)
            fl = {f['face_set']: abs(f['flow_m3_s']) for f in (s.get('fluid') or {}).get('flow_rates') or []}
            qf = fl.get('fixed', float('nan'))
            ok = st == 'done' and k.get('kind') == 'flow' and abs(qf / Q - 1) < 3e-2 and k['rel_rms_dv'] < 3e-2
            check(ok, f'por la cola: OpenFOAM {of.get("version")} {of.get("solver")} {of.get("cells")} celdas, '
                  f'{of.get("steady_iterations")} it., {of.get("wall_s", 0):.1f} s; caudal {qf / Q - 1:+.2%} vs '
                  f'teoría; |Δv| RMS {k.get("rel_rms_dv", float("nan")):.1e}, Δp RMS '
                  f'{k.get("rel_rms_dp", float("nan")):.1e}; '
                  f'caudales {[(x["face_set"], round(x["rel_dq"], 4)) for x in k.get("flows", [])]}, '
                  f'fuerzas {[(x["label"], round(x["rel_df"], 4)) for x in k.get("forces", [])]}'
                  + ('' if st == 'done' else f' — {st}: {res.get("error_message")}'))
            keys = [f['key'] for f in s.get('extra_fields') or []]
            sf = c.get(f'{V}/{fid}/surface')
            check({'vmag', 'p', 'dv', 'dp'} <= set(keys) and sf.status_code == 200,
                  f'campos del run OpenFOAM {keys}, /surface {sf.status_code}')
            runs = c.get(f'{V}/runs?graph_id={gid}').get_json()['runs']
            fr = next(x for x in runs if x['run_id'] == fid)
            check(fr['purpose'] == 'foam' and fr['parent_run_id'] == rid, 'el run OpenFOAM cuelga del run del kernel')
            r = c.post(f'{V}/{fid}/openfoam')
            check(r.status_code == 422, f'contrastar el run OpenFOAM otra vez → {r.status_code}')
        props = {'model_type': 'newtonian_fluid', 'mu': mu, 'rho': 998}
        c.put(f'{G}/{gid}/nodes/{mat}', json={'properties': props})
        r2 = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        wait(r2)
        r = c.post(f'{V}/{r2}/openfoam')
        check(r.status_code == 422,
              f'OpenFOAM sobre un run de Stokes → {r.status_code} «{r.get_json()["error"][:70]}…»')
    finally:
        for g in created:
            c.delete(f'{G}/{g}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    logging.basicConfig(level=logging.WARNING)
    t0 = time.perf_counter()
    if not a.server_only:
        local(a.quick)
    if not a.no_server:
        server()
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if OK else 'HITO FALLA')
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
