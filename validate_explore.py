"""Hito FASE 11.3 — exploración y optimización de diseño.

Local (sin servidor, referencias exactas):
  1. Sobol S1 / ST de la función de Ishigami (exactos) y a través del sustituto RBF de un LHS de 200 puntos.
  2. Sustituto: reproduce respuestas lineales y potencias (log) exactamente; error LOO declarado vs error real.
  3. NSGA-II en ZDT1 (30 variables): distancia al frente exacto f2 = 1 − √f1 y cobertura de f1.
  4. Mínimo con restricción (SLSQP / COBYLA): min b·h con b·h³ ≥ 1 → h = 2^(1/3).

Servidor (cola + worker, --server):
  5. Viga en voladizo 500 mm (T10): dimensionado del canto a masa mínima con flecha ≤ 2 mm (runs completos, SLSQP)
     = óptimo de Timoshenko; restricción activa; el óptimo como nueva versión → su run da la flecha límite.
  6. DOE LHS (b, h) con runs completos → sensibilidades (Sobol por sustituto) → frente de Pareto masa / flecha con
     NSGA-II sobre el sustituto → verificación con runs completos: los puntos del frente están en los bordes b = b_min
     o h = h_max (frente exacto) y el sustituto acierta.
  7. ROM (E, carga): dimensionado del módulo E a flecha límite sobre el ROM (u ∝ F/E exacto) + verificación completa.

    python validate_explore.py [--server http://127.0.0.1:8080] [--server-only] [--keep]
"""
from __future__ import annotations

import argparse
import math
import time

import numpy as np

OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f"  [{'OK' if cond else 'FALLO'}] {msg}")


def local():
    from app.design.services.explore import doe, optimize, surrogate
    print('── 1. Sobol: función de Ishigami ─────────────────────────────────────')

    def ishi(U):
        X = -np.pi + 2 * np.pi * np.atleast_2d(U)
        return np.sin(X[:, 0]) + 7 * np.sin(X[:, 1]) ** 2 + 0.1 * X[:, 2] ** 4 * np.sin(X[:, 0])
    a, b = 7.0, 0.1
    V = a ** 2 / 8 + b * np.pi ** 4 / 5 + b ** 2 * np.pi ** 8 / 18 + 0.5
    V1 = 0.5 * (1 + b * np.pi ** 4 / 5) ** 2
    V2 = a ** 2 / 8
    V13 = b ** 2 * np.pi ** 8 * (1 / 18 - 1 / 50)
    S1x = np.array([V1, V2, 0]) / V
    STx = np.array([V1 + V13, V2, V13]) / V
    r = doe.sobol_indices(ishi, 3, 2 ** 15, seed=1)
    e1, et = np.abs(np.array(r['S1']) - S1x).max(), np.abs(np.array(r['ST']) - STx).max()
    check(e1 < 5e-3 and et < 5e-3, f"exacta: S1 {np.round(r['S1'], 4)} vs {np.round(S1x, 4)}, ST {np.round(r['ST'], 4)} vs "
                                   f"{np.round(STx, 4)} (máx. error {max(e1, et):.1e}, {r['n']} evaluaciones)")
    U = doe.sample('lhs', 3, 200, seed=0)
    s = surrogate.RBFSurrogate(U, ishi(U), log=False)
    r2 = doe.sobol_indices(s, 3, 2 ** 13, seed=1)
    e2 = max(np.abs(np.array(r2['S1']) - S1x).max(), np.abs(np.array(r2['ST']) - STx).max())
    check(e2 < 0.03, f"vía sustituto (LHS 200, LOO NRMSE {s.loo['nrmse']:.3f}): máx. error de índice {e2:.3f}")

    print('── 2. Sustituto RBF ──────────────────────────────────────────────────')
    U = doe.sample('lhs', 2, 12, seed=3)
    lin = 3 + 2 * U[:, 0] - U[:, 1]
    sl = surrogate.RBFSurrogate(U, lin, log=False)
    T = np.random.default_rng(0).random((200, 2))
    err_l = np.abs(sl(T) - (3 + 2 * T[:, 0] - T[:, 1])).max()
    pw = lambda W: (0.5 + W[:, 0]) * (0.5 + W[:, 1]) ** -3          # m ∝ h, u ∝ h⁻³ in log space
    sp = surrogate.RBFSurrogate(U, pw(U))
    sq = surrogate.RBFSurrogate(U, pw(U), log=False)
    err_p = np.sqrt(np.mean((sp(T) / pw(T) - 1) ** 2))
    err_q = np.sqrt(np.mean((sq(T) / pw(T) - 1) ** 2))
    ex = lambda W: np.exp(1 + 2 * W[:, 0] - W[:, 1])
    err_e = np.abs(surrogate.RBFSurrogate(U, ex(U))(T) / ex(T) - 1).max()
    check(err_l < 1e-12 and sl.loo['max_rel'] < 1e-10, f'respuesta lineal exacta ({err_l:.1e}, LOO {sl.loo["max_rel"]:.1e})')
    check(err_e < 1e-12 and err_p < err_q / 3,
          f'espacio log: exponencial exacta ({err_e:.1e}); b·h⁻³ con 12 puntos {err_p * 100:.1f} % vs {err_q * 100:.1f} % '
          'ajustando en lineal')
    f = lambda W: np.sin(3 * W[:, 0]) * np.exp(W[:, 1]) + 2
    U = doe.sample('lhs', 2, 30, seed=1)
    sf = surrogate.RBFSurrogate(U, f(U))
    real = np.sqrt(np.mean((sf(T) / f(T) - 1) ** 2))
    check(0.3 < sf.loo['rms_rel'] / max(real, 1e-16) < 5,
          f"error LOO declarado {sf.loo['rms_rel']:.2e} vs real en 200 puntos nuevos {real:.2e} (mismo orden)")

    print('── 3. NSGA-II: ZDT1 (30 variables) ───────────────────────────────────')

    def zdt1(u):
        g = 1 + 9 * np.mean(u[1:])
        return [u[0], g * (1 - np.sqrt(u[0] / g))], []
    t0 = time.perf_counter()
    res = optimize.nsga2(zdt1, 30, pop=100, generations=250, seed=0)
    F = res['F'][res['front']]
    gd = float(np.mean(np.abs(F[:, 1] - (1 - np.sqrt(F[:, 0])))))
    gaps = np.diff(np.sort(F[:, 0]))
    check(gd < 5e-3 and F[:, 0].min() < 0.01 and F[:, 0].max() > 0.99 and gaps.max() < 0.05,
          f'{len(F)} puntos en el frente, distancia media al frente exacto {gd:.1e}, f1 ∈ [{F[:, 0].min():.3f}, '
          f'{F[:, 0].max():.3f}], hueco máx. {gaps.max():.3f} ({res["n_evals"]} evaluaciones, {time.perf_counter() - t0:.0f} s)')

    print('── 4. Mínimo con restricción ─────────────────────────────────────────')

    def F2(u):
        bb, hh = 0.5 + 1.5 * u[0], 0.5 + 1.5 * u[1]
        return [bb * hh], [bb * hh ** 3 - 1]
    for m in ('slsqp', 'cobyla'):
        r = optimize.minimize(F2, 2, [0.5, 0.5], method=m)
        hh = 0.5 + 1.5 * r['u'][1]
        check(abs(hh - 2 ** (1 / 3)) < 1e-5 and r['feasible'],
              f'{m.upper()}: h = {hh:.7f} (exacto {2 ** (1 / 3):.7f}), {r["n_evals"]} evaluaciones')


# ── server ───────────────────────────────────────────────────────────────────

L, F, E, NU = 0.5, 1000.0, 210e9, 0.3


def timoshenko(b, h):
    """Tip deflection [m] of the cantilever (Euler + shear, κ = 10(1+ν)/(12+11ν))."""
    G = E / (2 * (1 + NU))
    k = 10 * (1 + NU) / (12 + 11 * NU)
    return F * L ** 3 / (3 * E * b * h ** 3 / 12) + F * L / (k * G * b * h)


def wait(S, rid, timeout=1800, what='exploración'):
    import requests
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        d = requests.get(f'{S}/api/design/explore/run/{rid}').json()
        if d['status'] in ('done', 'failed', 'cancelled'):
            break
        time.sleep(1.0)
    check(d['status'] == 'done', f"{what} {rid[:8]}: {d['status']} en {time.perf_counter() - t0:.0f} s "
                                 f"({d['summary'].get('n_points')} puntos: {d['summary'].get('n_solved')} runs nuevos, "
                                 f"{d['summary'].get('n_cached')} reutilizados, {d['summary'].get('n_model_evals')} "
                                 f"evaluaciones del modelo reducido) {d.get('error') or ''}")
    return d


def server(S, keep):
    import requests
    G, X = f'{S}/api/design/graph', f'{S}/api/design/explore'
    print('── 5. Servidor: dimensionado del canto a masa mínima (runs completos) ─')
    gid = requests.post(f'{G}/', json={'name': 'HITO F11.3 exploración', 'tier': 1}).json()['id']
    made = [gid]
    try:
        def add(t, label, props):
            return requests.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props}).json()['node_id']
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 10,
                                       'element_order': 2, 'tier': 1})
        mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850,
                                        'yield_strength': 250e6})
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
        ld = add('LOAD', 'Carga', {'load_type': 'force', 'magnitude': F, 'unit': 'N', 'dir_x': 0, 'dir_y': 0, 'dir_z': -1})
        add('RESULT', 'Objetivos', {'target_max_u_mm': 2.0})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            requests.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k})
        st = requests.get(f'{X}/{gid}/setup').json()
        ids = {p['key']: p['id'] for p in st['parameters'] if p['node_id'] == geo}
        idm = {p['key']: p['id'] for p in st['parameters'] if p['node_id'] == mat}
        sug = st['suggested_constraints']
        check('height_mm' in ids and 'E' in idm and sug == [{'metric': 'max_u_mm', 'op': 'le', 'value': 2.0,
                                                             'from_target': 'target_max_u_mm'}],
              f"{len(st['parameters'])} parámetros candidatos del grafo; restricción sugerida del nodo RESULT: {sug}")
        bad = requests.post(f'{X}/{gid}/optimize', json={'parameters': [{'id': ids['height_mm'], 'range': [-5, 60]}],
                                                       'objectives': [{'metric': 'mass_kg'}]})
        check(bad.status_code == 422, f'rango fuera del esquema (h < 0) → {bad.status_code}: {bad.json().get("error")}')
        big = requests.post(f'{X}/{gid}/doe', json={'parameters': [{'id': ids['height_mm']}], 'method': 'lhs',
                                                  'settings': {'n_samples': 5000}})
        check(big.status_code == 413, f'5000 runs completos → {big.status_code}')

        body = {'parameters': [{'id': ids['height_mm'], 'range': [20, 60]}], 'method': 'sizing',
                'objectives': [{'metric': 'mass_kg', 'sense': 'min'}],
                'constraints': [{'metric': 'max_u_mm', 'op': 'le', 'value': 2.0}],
                'settings': {'algorithm': 'slsqp', 'max_iter': 30, 'fd_step': 1e-4}}
        r = requests.post(f'{X}/{gid}/optimize', json=body)
        check(r.status_code == 202, f'optimización encolada ({r.status_code}, hasta {r.json().get("n_evals_max")} runs)')
        d = wait(S, r.json()['run_id'], what='dimensionado')
        s = d['summary']
        best = s['points'][s['optimum']]
        h_opt = best['values'][ids['height_mm']]
        from scipy.optimize import brentq
        h_t = brentq(lambda h: timoshenko(0.025, h) - 2e-3, 0.01, 0.1) * 1000
        h_eb = (4 * F * L ** 3 / (E * 0.025 * 2e-3)) ** (1 / 3) * 1000
        check(abs(h_opt / h_t - 1) < 5e-3, f'canto óptimo {h_opt:.3f} mm vs Timoshenko {h_t:.3f} mm '
                                          f'({(h_opt / h_t - 1) * 100:+.2f} %; Euler {h_eb:.3f} mm)')
        u = best['metrics']['max_u_mm']
        check(best['feasible'] and abs(u - 2.0) < 2e-3, f'restricción activa: flecha {u:.5f} mm ≤ 2 mm')
        m_exact = 7850 * 0.5 * 0.025 * h_opt / 1000
        check(abs(best['metrics']['mass_kg'] / m_exact - 1) < 1e-9 and best['run_id'],
              f"masa {best['metrics']['mass_kg']:.5f} kg = ρ·L·b·h exacta; óptimo = run {best['run_id'][:8]}")
        pr = requests.post(f"{X}/run/{d['run_id']}/promote", json={'point': 'optimum'})
        nv = pr.json()
        made.append(nv['graph_id'])
        nodes = requests.get(f"{G}/{nv['graph_id']}").json()['nodes']
        g2 = next(n for n in nodes if n['data']['node_type'] == 'GEOMETRY')['data']['properties']
        check(pr.status_code == 201 and abs(g2['height_mm'] - h_opt) < 1e-12 and nv['version'] == 2,
              f"óptimo guardado como versión {nv['version']} (canto {g2['height_mm']:.3f} mm)")
        rid = requests.post(f"{S}/api/design/solver/{nv['graph_id']}/run", json={}).json()['run_id']
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 300:
            stt = requests.get(f'{S}/api/design/solver/{rid}/status').json()
            if stt.get('status') in ('done', 'failed'):
                break
            time.sleep(0.5)
        c = requests.get(f"{S}/api/design/post/runs/{rid}/compare/{best['run_id']}").json()
        check(stt.get('status') == 'done' and c.get('mode') == 'exact' and c.get('max_d_u_mm') == 0,
              f"run de la nueva versión = run del óptimo bit a bit (comparación {c.get('mode')}, "
              f"|Δu| máx {c.get('max_d_u_mm')})")

        print('── 6. DOE (b, h) → sensibilidades → Pareto masa / flecha con sustituto ─')
        pb = [{'id': ids['width_mm'], 'range': [15, 40]}, {'id': ids['height_mm'], 'range': [20, 60]}]
        r = requests.post(f'{X}/{gid}/doe', json={'parameters': pb, 'method': 'lhs', 'settings': {'n_samples': 24, 'seed': 1}})
        dd = wait(S, r.json()['run_id'], what='DOE LHS 24')
        sens = dd['summary']['sensitivity']['max_u_mm']
        sob = sens['sobol']
        # u ∝ 1/(b h³): in log space Var(log u) = Var(log b) + 9 Var(log h) → h dominates
        check(sob['ST'][ids['height_mm']] > sob['ST'][ids['width_mm']] and sens['spearman'][ids['height_mm']] < -0.8,
              f"flecha: Sobol ST h {sob['ST'][ids['height_mm']]:.2f} > b {sob['ST'][ids['width_mm']]:.2f}, Spearman h "
              f"{sens['spearman'][ids['height_mm']]:.2f}; LOO del sustituto {sob['surrogate_loo']['rms_rel'] * 100:.2f} %")
        ob = [{'metric': 'mass_kg', 'sense': 'min'}, {'metric': 'max_u_mm', 'sense': 'min'}]
        r = requests.post(f'{X}/{gid}/optimize', json={
            'parameters': pb, 'method': 'pareto', 'objectives': ob, 'evaluator': {'kind': 'surrogate', 'doe_id': dd['run_id']},
            'settings': {'population': 40, 'generations': 40, 'verify_points': 6}})
        dp = wait(S, r.json()['run_id'], what='Pareto NSGA-II sobre sustituto')
        sp = dp['summary']
        front = [sp['points'][i] for i in sp['pareto']]
        on_edge = [min(abs(p['values'][ids['width_mm']] - 15) / 25, abs(p['values'][ids['height_mm']] - 60) / 40) < 0.02
                   for p in front]
        check(len(front) >= 20 and np.mean(on_edge) > 0.9,
              f'{len(front)} puntos en el frente, {np.mean(on_edge) * 100:.0f} % sobre los bordes b = 15 / h = 60 mm '
              '(frente exacto: a masa fija, la flecha mínima tiene el canto máximo)')
        ver = sp['verification']['points']
        errs = [max(abs(v['rel_error'].get('mass_kg', 0)), abs(v['rel_error'].get('max_u_mm', 0))) for v in ver]
        check(len(ver) >= 4 and all(v['status'] == 'ok' for v in ver) and max(errs) < 0.03,
              f'{len(ver)} puntos del frente verificados con runs completos: error del sustituto ≤ {max(errs) * 100:.2f} %')
        timo = []
        for v in ver:
            p = sp['points'][v['point']]
            bb, hh = p['values'][ids['width_mm']] / 1000, p['values'][ids['height_mm']] / 1000
            timo.append(p['metrics']['max_u_mm'] / (timoshenko(bb, hh) * 1000) - 1)
        check(max(abs(t) for t in timo) < 0.02, f'flechas de los runs de verificación vs Timoshenko: '
                                                f'{min(timo) * 100:+.2f} … {max(timo) * 100:+.2f} %')

        print('── 7. ROM (E, carga): E mínimo con flecha ≤ 2 mm sobre el ROM ────────')
        # beam back to h = 25 mm: u0 ≈ 6 mm at E = 210 GPa → E* = E·u0/2 mm (u ∝ 1/E exactly)
        rb = requests.post(f'{S}/api/design/rom/{gid}/build', json={'parameter_space': {'E': [100e9, 800e9],
                                                                                          'load_0': [500, 1500]}})
        rom_id = rb.json()['rom_id']
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 600:
            ri = requests.get(f'{S}/api/design/rom/{rom_id}').json()
            if ri['status'] in ('done', 'failed'):
                break
            time.sleep(1)
        check(ri['status'] == 'done', f"ROM {rom_id[:8]} {ri['status']} ({ri['summary'].get('n_modes')} modos)")
        r = requests.post(f'{X}/{gid}/optimize', json={
            'parameters': [{'id': idm['E'], 'range': [150e9, 800e9]}], 'method': 'sizing',
            'objectives': [{'metric': 'max_u_mm', 'sense': 'max'}],   # use all the allowed deflection = least stiff
            'constraints': [{'metric': 'max_u_mm', 'op': 'le', 'value': 2.0}],
            'evaluator': {'kind': 'rom', 'rom_id': rom_id}, 'settings': {'algorithm': 'cobyla', 'max_iter': 40}})
        if r.status_code != 202:
            check(False, f'optimización sobre ROM: {r.status_code} {r.text[:300]}')
            return
        dr = wait(S, r.json()['run_id'], what='E sobre el ROM')
        sr = dr['summary']
        opt = sr['points'][sr['optimum']]
        ver = sr['points'][sr['optimum_verified']]
        nom = sr['points'][0]                                # x0 = the nominal E (210 GPa)
        E_star = nom['values'][idm['E']] * nom['metrics']['max_u_mm'] / 2.0   # u ∝ 1/E exactly
        E_opt = opt['values'][idm['E']]
        check(abs(E_opt / E_star - 1) < 1e-4, f"E mínimo {E_opt / 1e9:.3f} GPa vs exacto E·u0/u_adm "
                                              f"{E_star / 1e9:.3f} GPa ({(E_opt / E_star - 1) * 100:+.4f} %)")
        check(abs(ver['metrics']['max_u_mm'] - 2.0) < 1e-3 and ver['run_id'] and ver['role'] == 'verify',
              f"run completo de verificación: u = {ver['metrics']['max_u_mm']:.5f} mm, error del ROM "
              f"{sr['verification']['points'][0]['rel_error'].get('max_u_mm', 0):.1e}")
    finally:
        if not keep:
            for g in reversed(made):
                requests.delete(f'{G}/{g}', params={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    if not a.server_only:
        local()
    if a.server:
        server(a.server.rstrip('/'), a.keep)
    print(f"\n{'HITO 11.3 SUPERADO' if OK else 'HITO 11.3 CON FALLOS'} ({time.perf_counter() - t0:.0f} s)")


if __name__ == '__main__':
    main()
