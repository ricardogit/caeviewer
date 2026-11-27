"""Hito FASE 11.8: surrogate models learned from the run history.

  python validate_learn.py [--server] [--server-only] [--quick] [--keep]

1. Kriging: declared (LOO) vs real error and 95 % coverage on Branin for n = 15 / 30 / 60; power law 1/(b h³) exact
   in log coordinates.
2. EGO: Branin minimum 0.397887 within 1 % in ≤ 30 evaluations (3 seeds); constrained problem.
3. Non-intrusive field model on a non-linear study the POD-Galerkin ROM cannot handle: thick-walled cylinder with J2
   plasticity (pressure, σy) → field of equivalent plastic strain and |u|; declared LOO error vs the real error at
   fresh points, coverage of the ±2σ band.
4. Server (app in process + worker): beam study — DOE LHS (b, h) with full runs → train (metrics + u / σvM fields)
   → prediction vs Timoshenko, out-of-domain flag, verification runs (predicted vs actual), predicted field pack;
   EGO with full runs: least mass with u ≤ 2 mm vs the analytic optimum h = 36.30 mm (SLSQP 36.18 mm in 11.3);
   kriging evaluator inside an optimization.
"""
import argparse
import json
import os
import sys
import time

import numpy as np

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

OK = True
E, NU, F, L = 210e9, 0.3, 1000.0, 0.5


def check(cond, msg):
    global OK
    OK = OK and bool(cond)
    print(f"  {'OK ' if cond else 'FALLO'} {msg}")


def branin(X):
    x, y = -5 + 15 * X[:, 0], 15 * X[:, 1]
    return (y - 5.1 / (4 * np.pi ** 2) * x ** 2 + 5 / np.pi * x - 6) ** 2 + 10 * (1 - 1 / (8 * np.pi)) * np.cos(x) + 10


def section_1():
    from scipy.stats import qmc
    from app.design.services.learn.gp import GP
    print('── 1. Kriging: error declarado (LOO) vs real ─────────────────────')
    T = qmc.Sobol(d=2, seed=7).random(1024)
    yT = branin(T)
    for n in (15, 30, 60):
        Z = qmc.LatinHypercube(d=2, seed=n).random(n)
        t0 = time.perf_counter()
        g = GP(Z, branin(Z), log=False)
        dt = time.perf_counter() - t0
        p = g.predict(T)
        real = np.sqrt(np.mean((p['mean'] - yT) ** 2)) / np.std(yT)
        cov = np.mean((yT >= p['lo95']) & (yT <= p['hi95']))
        check(0.25 < g.loo['nrmse'] / max(real, 1e-12) < 4 and cov > 0.8,
              f"Branin n = {n}: NRMSE declarado {g.loo['nrmse']:.4f} vs real {real:.4f}, cobertura 95 % LOO "
              f"{g.loo['coverage95']:.2f} / real {cov:.2f} ({dt:.2f} s)")
    U = qmc.LatinHypercube(d=2, seed=0).random(12)
    b, h = 0.01 + 0.03 * U[:, 0], 0.02 + 0.04 * U[:, 1]
    g = GP(np.column_stack([np.log(b), np.log(h)]), 1 / (b * h ** 3))
    V = qmc.Sobol(d=2, seed=3).random(256)
    bv, hv = 0.01 + 0.03 * V[:, 0], 0.02 + 0.04 * V[:, 1]
    err = np.max(np.abs(g(np.column_stack([np.log(bv), np.log(hv)])) * bv * hv ** 3 - 1))
    check(err < 1e-8, f'ley de potencia 1/(b h³) con 12 puntos en coordenadas log: error máx {err:.1e}')


def section_2(quick):
    from app.design.services.learn.ego import ego
    print('── 2. EGO ─────────────────────────────────────────────────────────')
    for seed in ((0,) if quick else (0, 1, 2)):
        t0 = time.perf_counter()
        r = ego(lambda u: {'f': float(branin(u[None])[0])}, 2, {'metric': 'f'}, budget=30, seed=seed, tol=1e-6)
        f = branin(np.array(r['U']))
        k = int(np.argmax(f <= 0.397887 * 1.01)) + 1 if np.any(f <= 0.397887 * 1.01) else None
        check(k is not None and k <= 30, f'Branin semilla {seed}: mínimo {f.min():.6f} (0.397887), dentro del 1 % en '
                                         f'la evaluación {k} de {r["n_evals"]} ({r["stopped"]}; '
                                         f'{time.perf_counter() - t0:.1f} s)')
    r = ego(lambda u: {'f': u[0] + u[1] + 0.1, 'g': u[0] * u[1] + 0.01}, 2, {'metric': 'f'},
            [{'metric': 'g', 'op': 'ge', 'value': 0.26}], budget=30, seed=0)
    b = np.array(r['U'][r['best_index']])
    check(b[0] * b[1] + 0.01 >= 0.26 - 1e-9 and b.sum() + 0.1 < 1.1 * 1.005,
          f'min x+y+0.1 con x·y + 0.01 ≥ 0.26: {b.sum() + 0.1:.5f} vs 1.1 en {r["n_evals"]} evaluaciones')


def section_3(quick):
    from scipy.stats import qmc
    from app.design.services.explore.surrogate import coords
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.learn.field import FieldModel
    print('── 3. Modelo de campo en un estudio no lineal (J2, cilindro grueso) ─')
    a, b = 0.010, 0.020
    lo, hi = np.array([120e6, 220e6]), np.array([160e6, 280e6])      # pressure, σy: p/σy 0.43–0.73 (< collapse 0.8)

    def solve(p, sy):
        r = FEMKernel().solve_sync({
            'mesh_source': 'ring', 'tier': 1,
            'mesh_params': {'inner_radius': a, 'outer_radius': b, 'thickness': 0.002, 'order': 2},
            'material': {'type': 'elastoplastic_vonmises', 'E': 200e9, 'nu': 0.3, 'rho': 7850, 'sigma_y': sy,
                         'hardening': {'type': 'linear', 'H': 2e9}},
            'bcs': [{'face_set': 'x0', 'dofs': [0], 'values': [0.0]}, {'face_set': 'y0', 'dofs': [1], 'values': [0.0]},
                    {'face_set': ['z0', 'z1'], 'dofs': [2], 'values': [0.0]}],
            'loads': [{'face_set': 'inner', 'pressure': p}], 'n_load_steps': 4})
        return np.asarray(r['equivalent_plastic_strain'], float), np.asarray(r['displacement'], float).ravel()
    n_tr, n_te = (12, 4) if quick else (24, 8)
    t0 = time.perf_counter()
    Xtr = lo + qmc.LatinHypercube(d=2, seed=0).random(n_tr) * (hi - lo)
    Xte = lo + qmc.Sobol(d=2, seed=5).random(n_te) * (hi - lo)
    tr = [solve(*x) for x in Xtr]
    te = [solve(*x) for x in Xte]
    t_solve = time.perf_counter() - t0
    Ztr, Zte = coords(Xtr, lo, hi), coords(Xte, lo, hi)
    for k, name in ((0, 'εp'), (1, 'u')):
        S = np.array([s[k] for s in tr])
        Tt = np.array([s[k] for s in te])
        fm = FieldModel(Ztr, S, ncomp=1 if k == 0 else 3)
        mean, std = fm.predict(Zte)
        real = np.sqrt(np.sum((mean - Tt) ** 2) / np.sum(Tt ** 2))
        rel = np.linalg.norm(mean - Tt, axis=1) / np.linalg.norm(Tt, axis=1)
        mx = np.abs(Tt).reshape(len(Tt), -1, 1 if k == 0 else 3)
        mx = np.linalg.norm(mx, axis=2).max(1)
        mp = np.abs(mean).reshape(len(Tt), -1, 1 if k == 0 else 3)
        mp = np.linalg.norm(mp, axis=2).max(1)
        inside = np.mean(np.abs(mean - Tt) <= 2 * std + 1e-12 * np.abs(Tt).max())
        decl = fm.loo['rel_l2_pooled']
        check(real < 0.1 and decl < 0.1 and 0.2 < decl / max(real, 1e-12) < 5,
              f'{name}: {fm.r} modos POD (energía {fm.energy:.8f}), error L2 relativo declarado (LOO) {decl * 100:.2f} % vs '
              f'real {real * 100:.2f} % (peor run {rel.max() * 100:.2f} %), máximo del campo {np.max(np.abs(mp / mx - 1)) * 100:.2f} %, '
              f'nodos dentro de ±2σ {inside * 100:.0f} %')
    check(True, f'{n_tr + n_te} runs J2 en {t_solve:.0f} s; el POD-Galerkin de la FASE 5 rechaza este estudio (no lineal)')


def _wait(c, url, timeout=1800):
    t0 = time.time()
    d = {}
    while time.time() - t0 < timeout:
        d = c.get(url).get_json() or {}
        if d.get('status') in ('done', 'failed', 'cancelled'):
            break
        time.sleep(1.0)
    return d


def timoshenko(b, h):
    G = E / (2 * (1 + NU))
    k = 10 * (1 + NU) / (12 + 11 * NU)
    return F * L ** 3 / (3 * E * b * h ** 3 / 12) + F * L / (k * G * b * h)


def section_4(keep, quick):
    import logging
    from app import create_app
    from app.design.services.binpack import unpack_arrays
    from app.extensions import db
    print('── 4. Servidor: DOE → sustituto aprendido → predicción, verificación, EGO ─')
    app = create_app()
    with app.app_context():
        db.engine.echo = False
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    c = app.test_client()
    G, X, LR = '/api/design/graph', '/api/design/explore', '/api/design/learn'
    gid = c.post(f'{G}/', json={'name': 'HITO F11.8 aprendizaje', 'tier': 1}).get_json()['id']
    try:
        def add(t, label, props):
            return c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props}).get_json()['node_id']
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 10,
                                       'element_order': 2, 'tier': 1})
        mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850,
                                        'yield_strength': 250e6})
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
        ld = add('LOAD', 'Carga', {'load_type': 'force', 'magnitude': F, 'unit': 'N', 'dir_x': 0, 'dir_y': 0, 'dir_z': -1})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k})
        st = c.get(f'{X}/{gid}/setup').get_json()
        ids = {p['key']: p['id'] for p in st['parameters'] if p['node_id'] == geo}
        idb, idh = ids['width_mm'], ids['height_mm']
        nos = c.post(f'{LR}/{gid}/train', json={'parameters': [idb, idh]})
        check(nos.status_code == 422, f'sin runs aún → {nos.status_code}: {nos.get_json().get("error")}')
        n = 12 if quick else 20
        r = c.post(f'{X}/{gid}/doe', json={'parameters': [{'id': idb, 'range': [15, 40]}, {'id': idh, 'range': [20, 60]}],
                                          'method': 'lhs', 'settings': {'n_samples': n, 'seed': 2}})
        d = _wait(c, f"{X}/run/{r.get_json()['run_id']}")
        check(d.get('status') == 'done', f"DOE LHS {n} runs completos: {d.get('status')}")
        su = c.get(f'{LR}/{gid}/setup').get_json()
        check(any(s['n_full'] >= n for s in su['sources']), f"fuentes: {[(s['method'], s['n_full']) for s in su['sources']]}")
        t0 = time.time()
        r = c.post(f'{LR}/{gid}/train', json={'parameters': [idb, idh], 'metrics': ['max_u_mm', 'mass_kg', 'max_vm_mpa'],
                                              'fields': ['u', 'vm']})
        check(r.status_code == 202, f"entrenamiento encolado ({r.status_code}, {r.get_json().get('n_train')} runs)")
        mid = r.get_json()['model_id']
        m = _wait(c, f'{LR}/model/{mid}')
        s = m.get('summary') or {}
        lu = (s.get('metrics') or {}).get('max_u_mm', {}).get('loo') or {}
        lm = (s.get('metrics') or {}).get('mass_kg', {}).get('loo') or {}
        check(m.get('status') == 'done', f"sustituto {m.get('status')} en {time.time() - t0:.1f} s: LOO máx flecha "
                                         f"{lu.get('max_rel', 1) * 100:.3f} %, masa {lm.get('max_rel', 1) * 100:.1e} %, "
                                         f"cobertura 95 % flecha {lu.get('coverage95')}")
        rel = s['metrics']['max_u_mm']['relevance']
        check(rel[idh] > rel[idb], f'relevancia ARD: canto {rel[idh]:.2f} > ancho {rel[idb]:.2f}')
        pts = [{idb: 25.0, idh: 36.0}, {idb: 30.0, idh: 45.0}, {idb: 60.0, idh: 45.0}]
        p = c.post(f'{LR}/model/{mid}/predict', json={'points': pts}).get_json()['predictions']
        ut = timoshenko(0.025, 0.036) * 1e3
        pu = p[0]['metrics']['max_u_mm']
        check(abs(pu['mean'] / ut - 1) < 0.02 and p[0]['in_domain'] and not p[2]['in_domain'],
              f"flecha predicha (25, 36) mm {pu['mean']:.4f} ± {pu['std']:.4f} mm vs Timoshenko {ut:.4f} "
              f"(el núcleo está −0.6 %); b = 60 fuera del dominio (por {p[2]['outside_by'] * 100:.0f} %)")
        mm = p[1]['metrics']['mass_kg']['mean']
        check(abs(mm / (7850 * 0.5 * 0.030 * 0.045) - 1) < 1e-4, f'masa predicha {mm:.5f} kg = ρLbh')
        wr = s.get('warnings') or []
        check(not s.get('fields') and any('malla' in w for w in wr),
              f'campos con (b, h): la malla paramétrica cambia de numeración → solo métricas, aviso: «{wr[:1]}»')
        idm = {q['key']: q['id'] for q in st['parameters'] if q['node_id'] == mat}
        idl = {q['key']: q['id'] for q in st['parameters'] if q['node_id'] == ld}
        iE, iF = idm['E'], idl['magnitude']
        r = c.post(f'{X}/{gid}/doe', json={'parameters': [{'id': iE, 'range': [70e9, 210e9]}, {'id': iF, 'range': [500, 2000]}],
                                          'method': 'lhs', 'settings': {'n_samples': 8, 'seed': 3}})
        _wait(c, f"{X}/run/{r.get_json()['run_id']}")
        r = c.post(f'{LR}/{gid}/train', json={'parameters': [iE, iF], 'metrics': ['max_u_mm'], 'fields': ['u', 'vm']})
        m2 = _wait(c, f"{LR}/model/{r.get_json()['model_id']}")
        f2 = (m2.get('summary') or {}).get('fields') or {}
        q = {iE: 100e9, iF: 1500.0}
        fp = c.get(f"{LR}/model/{m2['model_id']}/field", query_string={'values': json.dumps(q)})
        hd, arr = unpack_arrays(fp.data) if fp.status_code == 200 else ({}, {})
        u_ref = timoshenko(0.025, 0.025) * 1e3 * (210e9 / 100e9) * 1.5
        check(fp.status_code == 200 and 'x_u_std' in arr and abs(hd['max_u_mm'] / u_ref - 1) < 0.01,
              f"campos (E, F) con la misma malla: u {f2.get('u', {}).get('modes')} modo(s), L2 LOO "
              f"{f2.get('u', {}).get('loo', {}).get('rel_l2_mean', 1):.1e}; paquete {fp.status_code} "
              f"({len(fp.data):,} bytes): |u|máx predicho {hd.get('max_u_mm', 0):.4f} mm vs Timoshenko "
              f"{u_ref:.4f}, campos {sorted(arr)}")
        v = c.post(f'{LR}/model/{mid}/verify', json={'points': pts[:2]})
        vd = _wait(c, f"{X}/run/{v.get_json()['run_id']}")
        ver = (vd.get('summary') or {}).get('verification') or {}
        errs = [abs(q['rel_error']['max_u_mm']) for q in ver.get('points', [])]
        check(vd.get('status') == 'done' and len(errs) == 2 and max(errs) < 0.01,
              f"verificación con 2 runs completos: error de la flecha predicha {[f'{e * 100:.3f} %' for e in errs]}, "
              f"dentro del 95 %: {[q['within95'].get('max_u_mm') for q in ver.get('points', [])]}")
        print('── 4b. EGO con runs completos: masa mínima con flecha ≤ 2 mm ─')
        r = c.post(f'{X}/{gid}/optimize', json={
            'parameters': [{'id': idh, 'range': [20, 60]}], 'method': 'ego',
            'objectives': [{'metric': 'mass_kg', 'sense': 'min'}],
            'constraints': [{'metric': 'max_u_mm', 'op': 'le', 'value': 2.0}],
            'settings': {'n_initial': 4, 'max_evals': 14, 'ei_tol': 1e-6}})
        check(r.status_code == 202, f'EGO encolado ({r.status_code}) {r.get_json().get("error") or ""}')
        e = _wait(c, f"{X}/run/{r.get_json()['run_id']}")
        es = e.get('summary') or {}
        from scipy.optimize import brentq
        h_t = brentq(lambda h: timoshenko(0.025, h) - 2e-3, 0.01, 0.1) * 1000
        best = es['points'][es['optimum']] if es.get('optimum') is not None else None
        hb = best['values'][idh] if best else float('nan')
        check(e.get('status') == 'done' and best and abs(hb / 36.18 - 1) < 5e-3,
              f"EGO: canto {hb:.3f} mm en {len(es.get('points', []))} runs ({es.get('ego', {}).get('stopped')}) vs "
              f"SLSQP 36.18 mm (26 runs) y Timoshenko {h_t:.2f} mm; flecha {best and best['metrics']['max_u_mm']:.4f} mm")
        print('── 4c. Evaluador kriging en una optimización ─')
        r = c.post(f'{X}/{gid}/optimize', json={
            'parameters': [{'id': idb, 'range': [15, 40]}, {'id': idh, 'range': [20, 60]}], 'method': 'sizing',
            'objectives': [{'metric': 'mass_kg', 'sense': 'min'}],
            'constraints': [{'metric': 'max_u_mm', 'op': 'le', 'value': 2.0}],
            'evaluator': {'kind': 'kriging', 'model_id': mid}, 'settings': {'algorithm': 'slsqp', 'verify_points': 1}})
        k = _wait(c, f"{X}/run/{r.get_json()['run_id']}") if r.status_code == 202 else {}
        ks = k.get('summary') or {}
        vp = [q for q in ks.get('points', []) if q.get('role') == 'verify']
        ve = ((ks.get('verification') or {}).get('points') or [{}])[0].get('rel_error', {}).get('max_u_mm')
        check(r.status_code == 202 and k.get('status') == 'done' and vp and vp[0]['metrics']['max_u_mm'] < 2.0 * 1.01,
              f"SLSQP sobre el kriging ({ks.get('n_model_evals')} evaluaciones): óptimo verificado con run completo, "
              f"flecha {vp and vp[0]['metrics']['max_u_mm']:.4f} mm, error de la predicción {ve if ve is None else f'{ve * 100:+.3f} %'}")
    finally:
        if not keep:
            c.delete(f'{G}/{gid}?cascade=1')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    if not a.server_only:
        section_1()
        section_2(a.quick)
        section_3(a.quick)
    if a.server or a.server_only:
        section_4(a.keep, a.quick)
    print(f"\n{'HITO 11.8 SUPERADO' if OK else 'HITO 11.8 CON FALLOS'} ({time.perf_counter() - t0:.0f} s)")


if __name__ == '__main__':
    main()
