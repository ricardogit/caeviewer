"""Hito FASE 10.8 (OpenFOAM) — species-transport contrast of the FASE 10.1 module with scalarTransportFoam.

1. Adapter without DB (OpenFOAM local or Docker image opencfd/openfoam-default:2406): the study tets as an OpenFOAM
   polyMesh, uniform velocity, fixedValue / zeroGradient faces, fvOptions sources, decay as a coded implicit sink:
   a. steady diffusion between two concentrations: the linear profile, exact in both;
   b. steady advection–diffusion–decay along a channel (inlet c = 1, free outlet) vs the exact exponential solution,
      two meshes (both second order, they converge to each other);
   c. uniform volumetric source between two clean faces: the parabola;
   d. closed box, point source + decay (steady): λ∫c dV = q exactly in both, field contrast away from the source;
   e. Ogata–Banks front (transient, BDF2 in both) vs the analytic solution, two meshes, probe curve;
   f. Gaussian pulse, diffusion + decay (transient): each code's mass vs e^(−λT), field contrast;
   g. refusals: velocity from a run, exchange, flux on a face crossed by the flow, histories.
2. Server (app in process + worker): transport graph study (channel 1000 × 50 × 50 mm, uniform velocity, inlet
   concentration, decay, transient with probes) → «Contrastar con OpenFOAM» (POST /solver/<run>/openfoam → job
   foam.solve) → contrast + fields in the run; a structural run → 422.

    python validate_openfoam.py [--no-server] [--quick]
"""
from __future__ import annotations

import argparse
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


def inline(m, **kw):
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'tier': 2,
         'physics': ['transport'], 'bcs': [], 'loads': []}
    s.update(kw)
    return s


def contrast(spec):
    """Kernel solve + OpenFOAM on the same mesh → (kernel result, foam result, mesh, case model, foam cell fields)."""
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.foam import case as fc, service as fs
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    model = fc.build(mesh, spec)
    foam, info = fs.run_all(model, tempfile.mkdtemp(prefix='foam_hito_'))
    ns = len(model['species'])
    ts = res.get('time_series')
    if ts:
        kc = (ts['times'], [list(ts['fields'][f'c{s}']) for s in range(ns)])
    else:
        kc = (None, [[np.asarray(res['extra_fields'][f'c{s}'])] for s in range(ns)])
    return res, fs.build_result(mesh, model, foam, kc, spec, info), mesh, model, foam


def material(v=(0.0, 0.0, 0.0), D=1e-3, decay=0.0, **kw):
    return {'type': 'scalar_transport', 'velocity': list(v), 'species': [{'name': 'c', 'D': D, 'decay': decay}], **kw}


def local(quick):
    from scipy.special import erfc, erfcx
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.foam import service as fs
    av = fs.available()
    print(f'1. Adaptador: malla del estudio → polyMesh, casos scalarTransportFoam ({av.get("via")}: {av.get("command")})')
    if not av['available']:
        check(False, f'OpenFOAM no disponible: {av.get("reason")}')
        return
    grid = FEMMesh.generate_grid

    # a. linear profile
    m = grid(np.linspace(0, 1, 11), np.linspace(0, 0.2, 3), np.linspace(0, 0.2, 3), order=2)
    res, out, mesh, model, foam = contrast(inline(m, material=material(), bcs=[
        {'face_set': 'x0', 'concentration': 1.0}, {'face_set': 'x1', 'concentration': 0.0}]))
    ek = float(np.abs(np.asarray(res['extra_fields']['c0']) - (1 - mesh.nodes[:, 0])).max())
    ef = float(np.abs(foam[0][1][-1] - (1 - model['pm']['centres'][:, 0])).max())
    cs = out['summary']['openfoam']['cases'][0]
    check(ek < 1e-12 and ef < 1e-9, f'difusión entre dos caras: perfil lineal, kernel {ek:.1e}, OpenFOAM {ef:.1e} '
          f'({model["pm"]["volumes"].size} celdas, {cs["steady_iterations"]} iteraciones, OpenFOAM {out["summary"]["openfoam"]["version"]})')

    # b. advection–diffusion–decay, c. volume source
    L, D, v, lam = 1.0, 1e-3, 0.01, 0.02
    r1 = (v + np.sqrt(v * v + 4 * D * lam)) / (2 * D)
    r2 = (v - np.sqrt(v * v + 4 * D * lam)) / (2 * D)
    A = -r2 * np.exp(r2 * L) / (r1 * np.exp(r1 * L) - r2 * np.exp(r2 * L))

    def adr(x):
        return A * np.exp(r1 * x) + (1 - A) * np.exp(r2 * x)
    rows_b, rows_c = [], []
    for nx in (20, 40):
        m = grid(np.linspace(0, L, nx + 1), np.linspace(0, 0.1, 3), np.linspace(0, 0.1, 3), order=2)
        res, out, mesh, model, foam = contrast(inline(m, material=material((v, 0, 0), D, lam),
                                                      bcs=[{'face_set': 'x0', 'concentration': 1.0}]))
        c = out['summary']['contrast']['species'][0]
        rows_b.append((nx, float(np.abs(np.asarray(res['extra_fields']['c0']) - adr(mesh.nodes[:, 0])).max()),
                       float(np.abs(foam[0][1][-1] - adr(model['pm']['centres'][:, 0])).max()), c['rel_max'],
                       c['rel_mass']))
        res, out, mesh, model, foam = contrast(inline(m, material=material(), bcs=[
            {'face_set': 'x0', 'concentration': 0.0}, {'face_set': 'x1', 'concentration': 0.0}],
            loads=[{'species_source': 1e-3}]))
        pk = 1e-3 / (2 * D) * 0.25

        def par(x):
            return 1e-3 / (2 * D) * x * (L - x)
        rows_c.append((nx, float(np.abs(np.asarray(res['extra_fields']['c0']) - par(mesh.nodes[:, 0])).max() / pk),
                       float(np.abs(foam[0][1][-1] - par(model['pm']['centres'][:, 0])).max() / pk),
                       out['summary']['contrast']['rel_max']))
    (n1, k1, f1, c1, m1), (n2, k2, f2, c2, m2) = rows_b
    check(k2 < 2e-5 and f2 < 2e-4 and c2 < c1 and c2 < 3e-4 and abs(m2) < 1e-4,
          f'advección–difusión–decaimiento (Pe_L {v * L / D:.0f}, λL/v {lam * L / v:.0f}) vs la exponencial exacta: '
          f'kernel {k1:.1e} → {k2:.1e}, OpenFOAM {f1:.1e} → {f2:.1e} (orden {np.log2(f1 / f2):.1f}), kernel ↔ '
          f'OpenFOAM {c1:.1e} → {c2:.1e} del rango, masa {m1:+.1e} → {m2:+.1e} ({n1} / {n2} elementos)')
    (n1, k1, f1, c1), (n2, k2, f2, c2) = rows_c
    check(k2 < 1e-12 and f2 < 3e-4 and f1 / f2 > 3, f'fuente volumétrica uniforme (parábola): kernel {k2:.0e} (exacto, '
          f'T10), OpenFOAM {f1:.1e} → {f2:.1e} del pico (orden {np.log2(f1 / f2):.1f})')

    # d. point source in a closed box with decay
    q, lam, D = 1e-6, 1e-3, 1e-3
    rows = []
    for n in ((8, 12) if quick else (10, 16)):
        g = np.linspace(0, 1, n + 1)
        m = grid(g, g, g, order=2)
        res, out, mesh, model, foam = contrast(inline(m, material=material(D=D, decay=lam), loads=[
            {'point_source': {'point': [0.52, 0.47, 0.5], 'rate': q}}]))
        c = out['summary']['contrast']['species'][0]
        rows.append((n, lam * c['mass_kernel'] / q - 1, lam * c['mass_foam'] / q - 1, c['rel_max'], c['rel_rms'],
                     c['excluded_near_sources'], c['n_cells'], out['summary']['openfoam']['wall_s']))
    (n1, bk1, bf1, r1_, s1, e1, nc1, w1), (n2, bk2, bf2, r2_, s2, e2, nc2, w2) = rows
    check(max(abs(bk1), abs(bf1), abs(bk2), abs(bf2)) < 1e-9 and r2_ < r1_,
          f'fuente puntual + decaimiento en caja cerrada: λ∫c dV / q − 1 kernel {bk2:+.0e}, OpenFOAM {bf2:+.0e}; '
          f'campo fuera de 3 h de la fuente {r1_:.1e} → {r2_:.1e} del rango (RMS {s1:.1e} → {s2:.1e}; {nc1} → {nc2} '
          f'celdas, OpenFOAM {w2:.0f} s con la compilación del sumidero)')

    # e. Ogata–Banks
    def ob(x, t, v, D):
        a = (x - v * t) / (2 * np.sqrt(D * t))
        b = (x + v * t) / (2 * np.sqrt(D * t))
        return 0.5 * (erfc(a) + np.exp(v * x / D - b * b) * erfcx(b))
    v, D, T = 0.01, 1e-4, 50.0
    rows = []
    for nx, nt in ((50, 100), (100, 200)):
        m = grid(np.linspace(0, 1, nx + 1), np.linspace(0, 0.04, 2), np.linspace(0, 0.04, 2), order=2)
        res, out, mesh, model, foam = contrast(inline(
            m, material=material((v, 0, 0), D), bcs=[{'face_set': 'x0', 'concentration': 1.0}],
            time={'t_end': T, 'n_steps': nt, 'n_output': 10}, probes=[{'point': [0.4, 0.02, 0.02], 'label': 'P'}]))
        x, xn = model['pm']['centres'][:, 0], mesh.nodes[:, 0]
        c = out['summary']['contrast']['species'][0]
        p = c['probes'][0]
        rows.append((nx, float(np.abs(np.asarray(res['extra_fields']['c0']) - ob(xn, T, v, D))[xn < 0.8].max()),
                     float(np.abs(foam[0][1][-1] - ob(x, T, v, D))[x < 0.8].max()), c['rel_max'], p,
                     len(out['summary']['transport']['times'])))
    (n1, k1, f1, c1, p1, _), (n2, k2, f2, c2, p2, nt_) = rows
    check(f2 < f1 / 2 and c2 < c1 and c2 < 2e-3 and p2['max_abs_dc_curve'] < 3e-3,
          f'frente de Ogata–Banks (Pe_h {v * 0.02 / D:.0f} → {v * 0.01 / D:.0f}, BDF2 en ambos): kernel {k1:.1e} → '
          f'{k2:.1e}, OpenFOAM {f1:.1e} → {f2:.1e} vs la analítica; kernel ↔ OpenFOAM {c1:.1e} → {c2:.1e}; sonda x 0.4 '
          f'm {p2["c_kernel"]:.4f} / {p2["c_foam"]:.4f} (analítica {ob(0.4, T, v, D):.4f}), máx |Δc| en la curva '
          f'{p2["max_abs_dc_curve"]:.1e} ({nt_} instantes)')

    # f. Gaussian pulse with decay
    lam, T = 1e-3, 200.0
    m = grid(np.linspace(-0.5, 0.5, 33), np.linspace(-0.5, 0.5, 33), np.linspace(-0.05, 0.05, 3), order=2)
    res, out, mesh, model, foam = contrast(inline(
        m, material=material(D=1e-4, decay=lam, initial=[{'gaussian': {'center': [0, 0, 0], 'sigma': 0.1,
                                                                        'peak': 1.0}}]),
        time={'t_end': T, 'n_steps': 40, 'n_output': 4}))
    c = out['summary']['contrast']['species'][0]
    ek, ef = c['mass_ratio_kernel'] / np.exp(-lam * T) - 1, c['mass_ratio_foam'] / np.exp(-lam * T) - 1
    check(abs(ek) < 1e-4 and abs(ef) < 1e-4 and c['rel_max'] < 1e-2,
          f'pulso gaussiano con decaimiento: m(T)/m(0) vs e^(−λT) kernel {ek:+.1e}, OpenFOAM {ef:+.1e} (BDF2, 40 '
          f'pasos); campo kernel ↔ OpenFOAM {c["rel_max"]:.1e} del rango (σ = {0.1 / (1 / 32):.1f} h)')

    # g. refusals
    from app.design.services.foam import case as fc
    m = grid(np.linspace(0, 1, 5), np.linspace(0, 0.1, 2), np.linspace(0, 0.1, 2), order=1)
    bad = [('velocidad de un run', inline(m, material={**material(), 'velocity': {'run_id': 'x'}})),
           ('intercambio', inline(m, material=material(), loads=[{'face_set': 'x1', 'exchange': {'k': 1e-5}}])),
           ('flujo en la entrada', inline(m, material=material((0.01, 0, 0)), loads=[
               {'face_set': 'x0', 'species_flux': 1e-3}])),
           ('history', inline(m, material=material(), bcs=[{'face_set': 'x0', 'concentration': 1.0,
                                                           'history': [[0, 0], [10, 1]]}]))]
    msgs = []
    for name, spec in bad:
        try:
            fc.build(m, spec)
            msgs.append(f'{name}: aceptado')
        except fc.CaseError:
            msgs.append(f'{name} ✓')
    check(all(s.endswith('✓') for s in msgs), 'rechazados: ' + ', '.join(msgs))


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
    print('2. Servidor: run de transporte del kernel → «Contrastar con OpenFOAM» (job foam.solve en el worker)')

    def wait(rid, limit=900):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'
    try:
        gid = c.post(f'{G}/', json={'name': 'HITO 10.8 trazador OpenFOAM', 'tier': 1}).get_json()['id']
        created.append(gid)

        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Canal', {'shape': 'beam', 'length_mm': 1000, 'width_mm': 50, 'height_mm': 50,
                                        'n_div': 40, 'element_order': 2})
        mat = add('MATERIAL', 'Trazador', {
            'model_type': 'scalar_transport', 'velocity_source': 'uniform', 'vx': 0.01, 'vy': 0, 'vz': 0,
            'species': [{'name': 'Trazador', 'D': 1e-4, 'decay': 2e-3, 'decay_unit': '1/s', 'unit': 'mg/L'}],
            'transient': True, 't_end': 60, 'time_steps': 120, 'scheme': 'bdf2', 'n_output': 6,
            'probes': [{'label': 'x300', 'x': 300, 'y': 25, 'z': 25}, {'label': 'x500', 'x': 500, 'y': 25, 'z': 25}]})
        bc = add('BC', 'Entrada c = 1', {'bc_type': 'concentration', 'concentration': 1.0, 'face_set': 'fixed'})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC')):
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code == 201
        r = c.post(f'{V}/{gid}/run', json={})
        assert r.status_code == 202, r.get_json()
        rid = r.get_json()['run_id']
        st = wait(rid)
        r = c.post(f'{V}/{rid}/openfoam')
        check(st == 'done' and r.status_code == 202, f'run de transporte {st}; POST /openfoam → {r.status_code}')
        if r.status_code == 202:
            fid = r.get_json()['run_id']
            st = wait(fid)
            res = c.get(f'{V}/{fid}/results').get_json()
            s = res.get('summary') or {}
            k = s.get('contrast') or {}
            sp = (k.get('species') or [{}])[0]
            of = s.get('openfoam') or {}
            pr = ', '.join(f'{p["label"]} {p["c_kernel"]:.4f}/{p["c_foam"]:.4f}' for p in sp.get('probes', []))
            ok = st == 'done' and k.get('rel_max') is not None and k['rel_max'] < 5e-3
            check(ok, f'por la cola: OpenFOAM {of.get("version")} {of.get("cells")} celdas {of.get("wall_s", 0):.1f} s '
                  f'({of.get("command")}), |Δc| máx {k.get("rel_max", float("nan")):.1e} / RMS '
                  f'{k.get("rel_rms", float("nan")):.1e} del rango, masa {sp.get("rel_mass", float("nan")):+.1e}, '
                  f'sondas {pr}' + ('' if st == 'done' else f' — {st}: {res.get("error_message")}'))
            keys = [f['key'] for f in s.get('extra_fields') or []]
            sf = c.get(f'{V}/{fid}/surface')
            check('dc0' in keys and sf.status_code == 200 and len(s.get('transport', {}).get('times') or []) == 7,
                  f'campos del run OpenFOAM {keys}, {len(s.get("transport", {}).get("times") or [])} instantes, '
                  f'/surface {sf.status_code}')
            runs = c.get(f'{V}/runs?graph_id={gid}').get_json()['runs']
            fr = next(x for x in runs if x['run_id'] == fid)
            check(fr['purpose'] == 'foam' and fr['parent_run_id'] == rid, 'el run OpenFOAM cuelga del run del kernel')
        r = c.post(f'{V}/{rid}/modflow')
        check(r.status_code == 422, f'MODFLOW sobre un run de transporte → {r.status_code}')
        g2 = c.post(f'{G}/', json={'name': 'HITO 10.8 viga', 'tier': 1}).get_json()['id']
        created.append(g2)
        n_geo = c.post(f'{G}/{g2}/nodes', json={'node_type': 'GEOMETRY', 'label': 'v', 'properties': {
            'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20, 'n_div': 4}}).get_json()['node_id']
        for t, p, e in (('MATERIAL', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
                         'CONSTRAINS_MATERIAL'), ('BC', {'bc_type': 'fixed'}, 'CONSTRAINS_BC'),
                        ('LOAD', {'load_type': 'force', 'magnitude': 100, 'unit': 'N', 'dir_x': 0, 'dir_y': 0,
                                  'dir_z': -1}, 'APPLIED_TO')):
            n = c.post(f'{G}/{g2}/nodes', json={'node_type': t, 'label': t, 'properties': p}).get_json()['node_id']
            c.post(f'{G}/{g2}/edges', json={'source_id': n, 'target_id': n_geo, 'edge_type': e})
        r2 = c.post(f'{V}/{g2}/run', json={}).get_json()['run_id']
        wait(r2)
        r = c.post(f'{V}/{r2}/openfoam')
        check(r.status_code == 422, f'OpenFOAM sobre un run estructural → {r.status_code} «{r.get_json()["error"][:60]}…»')
    finally:
        for g in created:
            c.delete(f'{G}/{g}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    t0 = time.perf_counter()
    local(a.quick)
    if not a.no_server:
        server()
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if OK else 'HITO FALLA')
    return 0 if OK else 1


if __name__ == '__main__':
    sys.exit(main())
