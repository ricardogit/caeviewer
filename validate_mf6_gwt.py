"""Hito FASE 10.8 (MODFLOW 6 GWT): contrast of the aquifer transport (FASE 10.6) with MODFLOW 6's transport model.

1. Local (adapter, kernel and mf6 in this process / Docker):
   a. Column, water entering at c = 1 (inflow inlet): MODFLOW vs the flux-type Ogata–Banks solution, the kernel vs the
      fixed-concentration one, and the difference between the codes = the difference between the two solutions.
   b. Same column with ``inlet: 'fixed'`` (CNC in the face cells): kernel ↔ MODFLOW converge (order ~1: half a cell).
   c. Gaussian pulse with retardation R = 2 and decay (dissolved + sorbed): both vs the exact solution, kernel ↔ MODFLOW,
      mass vs e^(−λT).
   d. 2-D plume from a point source in the Darcy flow (α_L, α_T): kernel ↔ MODFLOW away from the source, injected mass.
   e. Refusals (uniform velocity, reactions, flux on faces, injection well, variable steps).
2. Server (app in process + worker): Darcy study → transport study on its velocity → «Contrastar con MODFLOW 6 GWT»
   (job mf6.solve), 422 for OpenFOAM on that run and for MODFLOW on a uniform-velocity transport.

    python validate_mf6_gwt.py [--no-server] [--server-only] [--quick]
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time

import numpy as np
from scipy.special import erfc, erfcx

from app.design.services.fem.kernel import FEMKernel
from app.design.services.fem.mesh import FEMMesh
from app.design.services.mf6 import gwt, model as mm, service as svc

OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")


def inline(m, **kw):
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'tier': 2, 'bcs': [], 'loads': []}
    s.update(kw)
    return s


def chain(m, flow, mat, settings=None, **kw):
    """Kernel Darcy run → kernel transport on its velocity → MODFLOW 6 (GWF + GWT) → build_gwt_result."""
    k = FEMKernel()
    rf = k.solve_sync(flow)
    v = np.column_stack([rf['extra_fields'][c] for c in ('vx', 'vy', 'vz')]) / 86400.0
    tr = inline(m, physics=['transport'], material=mat, velocity_field=v.tolist(), **kw)
    rt = k.solve_sync(tr)
    mesh, _ = k._build_mesh(tr)
    trs = dict(tr)
    trs['material'] = {**mat, 'velocity': {'run_id': 'local'}}
    model = gwt.build(mesh, flow, trs, flow['material'].get('porosity'), settings)
    work = tempfile.mkdtemp(prefix='gwt_')
    info = svc.run_mf6(model, work)
    conc = [mm.read_heads(os.path.join(work, f'{n}.ucn'), model['grid'], b'CONCENTRATION') for n in model['gwt_names']]
    ts = rt['time_series']
    kc = (ts['times'], [list(ts['fields'][f'c{s}']) for s in range(len(model['species']))])
    res = svc.build_gwt_result(mesh, model, conc, kc, trs, info)
    return rt, mesh, model, conc, res, info


def column(L=100.0, nx=50, w=2.0):
    return FEMMesh.generate_grid(np.linspace(0, L, nx + 1), np.linspace(0, w, 2), np.linspace(0, w, 2), order=2)


def ob_fixed(x, t, v, D):
    a, b = (x - v * t) / (2 * np.sqrt(D * t)), (x + v * t) / (2 * np.sqrt(D * t))
    return 0.5 * (erfc(a) + np.exp(v * x / D - b * b) * erfcx(b))


def ob_flux(x, t, v, D):
    """Third-type (flux) inlet, van Genuchten & Alves 1982 A2."""
    a, b = (x - v * t) / (2 * np.sqrt(D * t)), (x + v * t) / (2 * np.sqrt(D * t))
    return (0.5 * erfc(a) + np.sqrt(v * v * t / (np.pi * D)) * np.exp(-a * a)
            - 0.5 * (1 + v * x / D + v * v * t / D) * np.exp(v * x / D - b * b) * erfcx(b))


def local(quick):
    print('1. Adaptador: acuífero de un run de Darcy → MODFLOW 6 (GWF + GWT), transporte del kernel sobre su velocidad')
    L, K, ne = 100.0, 1e-4, 0.25
    vp = K * 1.0 / L / ne

    def flow(m, h1=10.0):
        return inline(m, physics=['darcy'], material={'type': 'porous_medium', 'K': K, 'porosity': ne},
                      bcs=[{'face_set': 'x0', 'hydraulic_head': 11.0}, {'face_set': 'x1', 'hydraulic_head': h1}])
    aL = 1.0
    Dl = aL * vp + 1e-9
    T = 0.5 * L / vp
    mat = {'type': 'scalar_transport', 'porous': {'porosity': ne, 'alpha_L': aL, 'alpha_T': 0.1},
           'species': [{'name': 'c', 'D': 1e-9}]}
    steps = 1000 if quick else 2000

    # a. inflow inlet
    eM, eK, eD, ver = [], [], [], None
    for nx in ((100,) if quick else (100, 200)):
        m = column(L, nx)
        rt, mesh, model, conc, res, info = chain(m, flow(m), mat, bcs=[{'face_set': 'x0', 'concentration': 1.0}],
                                                 time={'t_end': T, 'n_steps': steps, 'scheme': 'be', 'n_output': 4})
        ver = info['version']
        x = model['grid'].c[0]
        cm = conc[0][-1][1][:, 0, 0]
        ck = np.asarray(rt['extra_fields']['c0'])
        o = np.argsort(mesh.nodes[:, 0])
        ckx = np.interp(x, mesh.nodes[o, 0], ck[o])
        eM.append(np.abs(cm - ob_flux(x, T, vp, Dl)).max())
        eK.append(np.abs(ck - ob_fixed(mesh.nodes[:, 0], T, vp, Dl)).max())
        eD.append(np.abs((cm - ckx) - (ob_flux(x, T, vp, Dl) - ob_fixed(x, T, vp, Dl))).max())
    gap = np.abs(ob_flux(x, T, vp, Dl) - ob_fixed(x, T, vp, Dl)).max()
    check(eM[-1] < 5e-3 and eK[-1] < 5e-3 and eD[-1] < 6e-3,
          f'columna, agua que entra con c = 1 (α_L/L {aL / L:g}, BE {steps} pasos): MODFLOW vs Ogata–Banks de flujo '
          + ' → '.join(f'{e:.1e}' for e in eM) + ', kernel vs Ogata–Banks de concentración fija '
          + ' → '.join(f'{e:.1e}' for e in eK) + f'; las dos soluciones difieren {gap:.1e} y la diferencia entre '
          'códigos sigue a esa diferencia a ' + ' → '.join(f'{e:.1e}' for e in eD) + f' (MODFLOW {ver})')

    # b. fixed inlet (CNC)
    eF = []
    for nx in ((50, 100) if quick else (50, 100, 200)):
        m = column(L, nx)
        rt, mesh, model, conc, res, info = chain(m, flow(m), mat, {'inlet': 'fixed'},
                                                 bcs=[{'face_set': 'x0', 'concentration': 1.0}],
                                                 time={'t_end': T, 'n_steps': steps, 'scheme': 'be', 'n_output': 4})
        eF.append(res['summary']['contrast']['rel_max'])
    order = np.log2(eF[-2] / eF[-1])
    check(eF[-1] < eF[0] and order > 0.8 and eF[-1] < 0.035,
          'misma columna con inlet «fixed» (CNC en las celdas de la cara): kernel ↔ MODFLOW '
          + ' → '.join(f'{e:.1e}' for e in eF) + f' del rango (orden {order:.2f}: media celda) — '
          + ' / '.join(str(n) for n in ((50, 100) if quick else (50, 100, 200))) + ' celdas')

    # c. pulse with retardation and decay
    R, lam, s0, x0 = 2.0, 2e-8, 4.0, 25.0
    Tp = 0.4 * L / vp * R
    pm = {'type': 'scalar_transport', 'porous': {'porosity': ne, 'alpha_L': 0.5, 'alpha_T': 0.05},
          'species': [{'name': 'c', 'D': 1e-9, 'decay': lam, 'retardation': R}],
          'initial': [{'gaussian': {'center': [x0, 0.1, 0.1], 'sigma': s0, 'peak': 1.0}}]}
    Dp = 0.5 * vp + 1e-9

    def g(x, t):
        s2 = s0 ** 2 + 2 * Dp * t / R
        return s0 / np.sqrt(s2) * np.exp(-(x - x0 - vp * t / R) ** 2 / (2 * s2)) * np.exp(-lam * t)
    rows = []
    for nx, n in (((100, 800),) if quick else ((100, 800), (200, 1600))):
        m = column(L, nx, 0.2)     # thin section: the 3-D Gaussian varies 3e-4 across it (MODFLOW: one cell)
        rt, mesh, model, conc, res, info = chain(m, flow(m), pm, time={'t_end': Tp, 'n_steps': n, 'scheme': 'be',
                                                                        'n_output': 4})
        x = model['grid'].c[0]
        cm = conc[0][-1][1][:, 0, 0]
        on = (np.abs(mesh.nodes[:, 1] - 0.1) < 1e-9) & (np.abs(mesh.nodes[:, 2] - 0.1) < 1e-9)
        ck = np.asarray(rt['extra_fields']['c0'])
        sp = res['summary']['contrast']['species'][0]
        rows.append((np.abs(ck[on] - g(mesh.nodes[on, 0], Tp)).max(), np.abs(cm - g(x, Tp)).max(), sp['rel_max'],
                     sp['mass_ratio_kernel'] / np.exp(-lam * Tp) - 1, sp['mass_ratio_mf6'] / np.exp(-lam * Tp) - 1))
    r = rows[-1]
    check(r[2] < 1e-2 and abs(r[3]) < 1e-3 and abs(r[4]) < 1e-3 and (len(rows) == 1 or rows[-1][2] < rows[0][2]),
          f'pulso gaussiano con R = {R:g} y decaimiento (disuelto + adsorbido): kernel '
          + ' → '.join(f'{x[0]:.1e}' for x in rows) + ', MODFLOW ' + ' → '.join(f'{x[1]:.1e}' for x in rows)
          + ' vs la exacta (BE: error en el tiempo); kernel ↔ MODFLOW ' + ' → '.join(f'{x[2]:.1e}' for x in rows)
          + f'; masa / e^(−λT) − 1 kernel {r[3]:+.1e}, MODFLOW {r[4]:+.1e}')

    # d. 2-D plume from a point source
    q = 1e-6
    out = []
    for nx, ny in (((50, 20),) if quick else ((50, 20), (100, 40))):
        m = FEMMesh.generate_grid(np.linspace(0, 100, nx + 1), np.linspace(0, 40, ny + 1), np.linspace(0, 1, 2),
                                  order=2)
        mat2 = {'type': 'scalar_transport', 'porous': {'porosity': ne, 'alpha_L': 2.0, 'alpha_T': 0.4},
                'species': [{'name': 'trazador', 'D': 1e-9, 'unit': 'kg/m³'}]}
        t2 = 30 / vp                # plume inside the box: nothing has left yet
        rt, mesh, model, conc, res, info = chain(
            m, flow(m), mat2, loads=[{'point_source': {'point': [20.0, 20.0, 0.5], 'rate': q}}],
            time={'t_end': t2, 'n_steps': 400, 'scheme': 'be', 'n_output': 4},
            probes=[{'label': 'x60', 'point': [60.0, 20.0, 0.5]}])
        sp = res['summary']['contrast']['species'][0]
        out.append((sp['rel_max'], sp['rel_rms'], sp['mass_mf6'] / (q * t2) - 1, sp['mass_kernel'] / (q * t2) - 1,
                    sp['probes'][0], sp['excluded_near_points'], model['grid'].n))
    o = out[-1]
    check(o[0] < 0.1 and o[1] < 1e-2 and abs(o[2]) < 1e-6 and abs(o[3]) < 2e-3
          and (len(out) == 1 or out[-1][1] < out[0][1]),
          'pluma 2-D de una fuente puntual en el flujo de Darcy (α_L 2 m, α_T 0.4 m): kernel ↔ MODFLOW máx '
          + ' → '.join(f'{x[0]:.1e}' for x in out) + ', RMS ' + ' → '.join(f'{x[1]:.1e}' for x in out)
          + f' del rango (fuera de 2 celdas de la fuente, {o[5]} celdas excluidas); masa inyectada q·t: MODFLOW '
          f'{o[2]:+.0e}, kernel {o[3]:+.1e}; sonda x60 '
          f'{o[4]["c_kernel"]:.4g} / {o[4]["c_mf6"]:.4g}')

    # e. refusals
    m = column(L, 10)
    base = inline(m, physics=['transport'], material={**mat, 'velocity': {'run_id': 'r'}},
                  time={'t_end': 1e5, 'n_steps': 10})
    bad = {
        'velocidad uniforme': {'material': {**mat, 'velocity': [1e-5, 0, 0]}},
        'reacciones': {'material': {**mat, 'velocity': {'run_id': 'r'}, 'reactions': [{'from': 0, 'to': 0, 'rate': 1}]}},
        'flujo en caras': {'loads': [{'species_flux': 1e-6, 'face_set': 'x1'}]},
        'paso variable': {'time': {'t_end': 1e5, 'n_steps': 10, 'dt_growth': 1.2}},
    }
    res_ = []
    for k, kw in bad.items():
        try:
            gwt.build(m, flow(m), {**base, **kw})
            res_.append(f'{k} ✗')
        except mm.ModelError:
            res_.append(f'{k} ✓')
    try:
        gwt.build(m, {**flow(m), 'loads': [{'well': {'rate': -1e-4, 'point': [50.0, 1.0, 1.0]}}]}, base)
        res_.append('pozo de inyección ✗')
    except mm.ModelError:
        res_.append('pozo de inyección ✓')
    check(all(x.endswith('✓') for x in res_), 'rechazados: ' + ', '.join(res_))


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
    print('2. Servidor: run de Darcy → transporte del kernel sobre su velocidad → «Contrastar con MODFLOW 6 GWT»')

    def wait(rid, limit=900):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    def study(name):
        gid = c.post(f'{G}/', json={'name': name, 'tier': 1}).get_json()['id']
        created.append(gid)

        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']

        def link(geo, mat, bcs, loads=()):
            for s, k in [(mat, 'CONSTRAINS_MATERIAL')] + [(b, 'CONSTRAINS_BC') for b in bcs] + \
                    [(ld, 'APPLIED_TO') for ld in loads]:
                assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': geo,
                                                        'edge_type': k}).status_code == 201
        return gid, add, link
    beam = {'shape': 'beam', 'length_mm': 200_000, 'width_mm': 20_000, 'height_mm': 10_000, 'n_div': 40,
            'element_order': 2}
    try:
        gid, add, link = study('HITO 10.8 GWT · acuífero')
        geo = add('GEOMETRY', 'Acuífero 200 × 20 × 10 m', beam)
        mat = add('MATERIAL', 'Grava arenosa', {'model_type': 'porous_medium', 'K': 5e-4, 'K_unit': 'm/s',
                                                'porosity': 0.3})
        link(geo, mat, [add('BC', 'Río h = 12 m', {'bc_type': 'hydraulic_head', 'head': 12.0, 'face_set': 'fixed'}),
                        add('BC', 'Dren h = 10 m', {'bc_type': 'hydraulic_head', 'head': 10.0, 'face_set': 'tip'})],
             [add('LOAD', 'Pozo de bombeo', {'load_type': 'well', 'magnitude': 0.5, 'unit': 'L/s', 'at_point': True,
                                             'x': 150_000, 'y': 10_000, 'z': 5_000})])
        drun = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st = wait(drun)
        gid2, add, link = study('HITO 10.8 GWT · nitrato')
        geo = add('GEOMETRY', 'Acuífero 200 × 20 × 10 m', beam)
        mat = add('MATERIAL', 'Nitrato', {
            'model_type': 'scalar_transport', 'velocity_source': 'run', 'velocity_run_id': drun, 'porous': True,
            'alpha_L': 2.0, 'alpha_T': 0.2, 'transient': True, 't_end': 60, 'time_unit': 'd', 'time_steps': 120,
            'n_output': 6, 'scheme': 'be',
            'species': [{'name': 'Nitrato', 'D': 1e-9, 'retardation': 1.5, 'decay': 0.01, 'decay_unit': '1/d',
                         'unit': 'mg/L'}],
            'probes': [{'label': 'x50', 'x': 50_000, 'y': 10_000, 'z': 5_000},
                       {'label': 'x100', 'x': 100_000, 'y': 10_000, 'z': 5_000}]})
        link(geo, mat, [add('BC', 'Río con nitrato 50 mg/L', {'bc_type': 'concentration', 'concentration': 50.0,
                                                               'face_set': 'fixed'})])
        trun = c.post(f'{V}/{gid2}/run', json={}).get_json()['run_id']
        st2 = wait(trun)
        runs = c.get(f'{V}/runs?graph_id={gid2}').get_json()['runs']
        tr = next(x for x in runs if x['run_id'] == trun)
        r = c.post(f'{V}/{trun}/modflow')
        check(st == 'done' and st2 == 'done' and tr.get('porous_transport') and r.status_code == 202,
              f'run de Darcy {st}, transporte {st2} (porous_transport {tr.get("porous_transport")}); '
              f'POST /modflow → {r.status_code}')
        if r.status_code == 202:
            mid = r.get_json()['run_id']
            st = wait(mid)
            res = c.get(f'{V}/{mid}/results').get_json()
            s = res.get('summary') or {}
            k = s.get('contrast') or {}
            mf = s.get('modflow') or {}
            sp = (k.get('species') or [{}])[0]
            pr = ', '.join(f'{p["label"]} {p["c_kernel"]:.3f}/{p["c_mf6"]:.3f}' for p in sp.get('probes', []))
            check(st == 'done' and mf.get('model') == 'gwt' and sp.get('rel_max') is not None and sp['rel_max'] < 0.1,
                  f'por la cola: MODFLOW {mf.get("version")} GWT {mf.get("cells")} celdas {mf.get("wall_s", 0):.1f} s, '
                  f'entrada «{mf.get("inlet")}», |Δc| máx {sp.get("rel_max", float("nan")):.1e} / RMS '
                  f'{sp.get("rel_rms", float("nan")):.1e} del rango, masa {sp.get("rel_mass", float("nan")):+.1e}, '
                  f'sondas {pr} mg/L, balance {mf.get("budget_discrepancy_pct")} %'
                  + ('' if st == 'done' else f' — {st}: {res.get("error_message")}'))
            keys = [f['key'] for f in s.get('extra_fields') or []]
            sf = c.get(f'{V}/{mid}/surface')
            ts = (s.get('transport') or {}).get('times') or []
            check('c0' in keys and 'dc0' in keys and sf.status_code == 200 and len(ts) == 7,
                  f'campos {keys}, {len(ts)} instantes, /surface {sf.status_code}')
            r = c.post(f'{V}/{trun}/modflow', json={'settings': {'inlet': 'fixed'}})
            if r.status_code == 202:
                st = wait(r.get_json()['run_id'])
                s2 = c.get(f'{V}/{r.get_json()["run_id"]}/results').get_json().get('summary') or {}
                sp2 = ((s2.get('contrast') or {}).get('species') or [{}])[0]
                check(st == 'done' and s2.get('modflow', {}).get('inlet') == 'fixed'
                      and sp2.get('rel_max', 1) < sp.get('rel_max', 0),
                      f'con inlet «fixed» (CNC): |Δc| máx {sp2.get("rel_max", float("nan")):.1e} '
                      f'(antes {sp.get("rel_max", float("nan")):.1e}), masa {sp2.get("rel_mass", float("nan")):+.1e}')
            else:
                check(False, f'POST /modflow inlet fixed → {r.status_code}')
            r = c.post(f'{V}/{trun}/modflow', json={'settings': {'inlet': 'otro'}})
            check(r.status_code == 422, f'inlet desconocido → {r.status_code}')
        r = c.post(f'{V}/{trun}/openfoam')
        check(r.status_code == 422, f'OpenFOAM sobre el transporte en el acuífero → {r.status_code} '
                                    f'«{(r.get_json() or {}).get("error", "")[:60]}…»')
        gid3, add, link = study('HITO 10.8 GWT · canal (velocidad uniforme)')
        geo = add('GEOMETRY', 'Canal', {'shape': 'beam', 'length_mm': 1000, 'width_mm': 50, 'height_mm': 50,
                                        'n_div': 10, 'element_order': 2})
        mat = add('MATERIAL', 'Trazador', {'model_type': 'scalar_transport', 'velocity_source': 'uniform', 'vx': 0.01,
                                           'species': [{'name': 'T', 'D': 1e-4}]})
        link(geo, mat, [add('BC', 'Entrada', {'bc_type': 'concentration', 'concentration': 1.0, 'face_set': 'fixed'})])
        urun = c.post(f'{V}/{gid3}/run', json={}).get_json()['run_id']
        wait(urun)
        r = c.post(f'{V}/{urun}/modflow')
        check(r.status_code == 422, f'MODFLOW sobre un transporte con velocidad uniforme → {r.status_code} '
                                    f'«{(r.get_json() or {}).get("error", "")[:70]}…»')
    finally:
        for g in reversed(created):
            c.delete(f'{G}/{g}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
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
