"""Hito: failure criteria other than von Mises (post/failure.py) vs closed forms and time-domain fatigue.

    python validate_failure.py [--no-server] [--server-only] [--quick]

1. Invariants on random stress states: Σσi = trace, σvM ≤ Tresca ≤ 2/√3 σvM, pure shear Tresca/σvM = 2/√3 exactly.
2. Thick-walled cylinder (plane strain, T10) under internal pressure vs Lamé at the bore: Tresca 2pb²/(b² − a²),
   maximum principal σθ, Coulomb–Mohr σθ/σut + p/σuc (a brittle cylinder), von Mises with σz = 2νA p.
3. Fatigue of a cantilever (T10) at mid-span: the kernel's stress through the fatigue criterion vs the hand calculation
   with σ = Mc/I (Goodman / Gerber / ASME at R = 0.2, compressive mean on the bottom fibre not credited, Marin
   factors, S–N life at R = −1 in the finite-life range).
4. Dirlik vs time domain: Gaussian processes synthesised from a narrow-band and a bimodal PSD (2 × 10⁵ s), rainflow
   counted (ASTM E1049), Miner damage with Basquin k = 4 / 8 vs Dirlik from the four spectral moments; narrow band
   vs Rayleigh.
5. Random-vibration run: the von Mises PSD moments m0 m1 m2 m4 the kernel stores (modal covariances weighted by fᵏ)
   vs a direct integration of the absolute-formulation FRF stresses (no modes) at the hottest nodes.
6. Server: graph studies with the criterion on the RESULT node (Tresca, fatigue on a cycle and on a random run)
   through the queue: /failure, hot spots and dashboard use the criterion; schema 422.
"""
import argparse
import math
import sys
import time

import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
MPA = 1e6
E, NU = 210e9, 0.3
OK = [True]


def check(cond, msg):
    OK[0] &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")


def solve(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel().solve_sync(spec)


def invariants():
    from app.design.services.post import failure as fl
    print('1. Invariantes en estados de tensión aleatorios')
    s = np.random.default_rng(3).standard_normal((20000, 6)) * 80 * MPA
    p = fl.principal(s)
    vm = fl.von_mises(s)
    tr = p[:, 0] - p[:, 2]
    e1 = np.abs(p.sum(1) - s[:, :3].sum(1)).max() / np.abs(s).max()
    r = tr / vm
    check(e1 < 1e-13 and r.min() >= 1 - 1e-12 and r.max() <= 2 / math.sqrt(3) + 1e-12,
          f'Σσi = traza {e1:.1e}; Tresca/σvM en [{r.min():.4f}, {r.max():.4f}] ⊂ [1, 2/√3 = {2 / math.sqrt(3):.4f}]')
    sh = np.array([[0, 0, 0, 40 * MPA, 0, 0]])
    check(abs((fl.principal(sh)[0, 0] - fl.principal(sh)[0, 2]) / fl.von_mises(sh)[0] - 2 / math.sqrt(3)) < 1e-14,
          'cortante puro: Tresca / σvM = 2/√3 exacto')


def cylinder(quick):
    from app.design.services.post import failure as fl
    print('2. Cilindro de pared gruesa a presión interior (deformación plana, T10) vs Lamé en el taladro')
    a, b, t, p = 0.05, 0.10, 0.01, 100 * MPA
    out = {}
    for h in ((b - a) / 6, (b - a) / 12) if not quick else ((b - a) / 6,):
        r = solve({'mesh_source': 'ring', 'tier': 2,
                   'mesh_params': {'inner_radius': a, 'outer_radius': b, 'thickness': t, 'order': 2, 'mesh_size': h},
                   'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU},
                   'bcs': [{'face_set': 'x0', 'dofs': [0], 'values': [0.0]},
                           {'face_set': 'y0', 'dofs': [1], 'values': [0.0]},
                           {'face_set': ['z0', 'z1'], 'dofs': [2], 'values': [0.0]}],
                   'loads': [{'face_set': 'inner', 'pressure': p}]})
        X = np.asarray(r['nodes'])
        s = np.asarray(r['stress_nodal'])
        bore = np.abs(np.hypot(X[:, 0], X[:, 1]) - a) < 1e-6
        A = a * a / (b * b - a * a)
        st, sr, sz = p * A * (1 + b * b / (a * a)), -p, 2 * NU * A * p
        st_ = {'su': 400 * MPA, 'sc': 1200 * MPA, 'sy': 500 * MPA}
        ref = {'tresca': st - sr, 'max_principal': st,
               'coulomb_mohr': st_['su'] * (st / st_['su'] + p / st_['sc']),
               'von_mises': math.sqrt(0.5 * ((st - sr) ** 2 + (sr - sz) ** 2 + (sz - st) ** 2))}
        errs = {}
        for c in ('tresca', 'max_principal', 'coulomb_mohr', 'von_mises'):
            eq = fl.static_criterion(s, c, st_)['eq'][bore]
            errs[c] = (np.median(eq) / ref[c] - 1, np.abs(eq / ref[c] - 1).max())
        out[h] = errs
        print(f'   h = {1e3 * h:.2f} mm, {r["summary"]["n_nodes"]} nodos: ' + ', '.join(
            f'{c} {100 * e[0]:+.2f} % (máx {100 * e[1]:.2f} %)' for c, e in errs.items()))
    fine = out[min(out)]
    check(all(abs(e[0]) < 0.01 and e[1] < 0.03 for e in fine.values()),
          f'Tresca 2pb²/(b²−a²) = {ref["tresca"] / MPA:.2f} MPa, σθ {st / MPA:.2f}, Coulomb–Mohr '
          f'{ref["coulomb_mohr"] / MPA:.2f}, σvM {ref["von_mises"] / MPA:.2f} MPa: mediana en el taladro ≤ 1 %')
    if len(out) == 2:
        c0, c1 = (abs(out[h]['tresca'][1]) for h in sorted(out, reverse=True))
        check(c1 <= c0 + 1e-4, f'refinando, el error máximo de Tresca en el taladro {100 * c0:.2f} % → {100 * c1:.2f} %')


def beam_fatigue():
    from app.design.services.post import failure as fl
    print('3. Fatiga de un voladizo (T10) a media luz vs σ = Mc/I a mano')
    L, w, hh, F = 0.5, 0.025, 0.025, 1000.0
    r = solve({'mesh_source': 'cantilever', 'tier': 2,
               'mesh_params': {'length': L, 'width': w, 'height': hh, 'n_along_length': 40, 'order': 2},
               'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU},
               'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
               'loads': [{'face_set': 'tip', 'force': [0, -F, 0]}]})
    X = np.asarray(r['nodes'])
    s = np.asarray(r['stress_nodal'])
    xm = X[np.argmin(np.abs(X[:, 0] - L / 2)), 0]
    top = np.flatnonzero((np.abs(X[:, 0] - xm) < 1e-9) & (np.abs(X[:, 1] - X[:, 1].max()) < 1e-9))
    bot = np.flatnonzero((np.abs(X[:, 0] - xm) < 1e-9) & (np.abs(X[:, 1] - X[:, 1].min()) < 1e-9))
    I = w * hh ** 3 / 12
    sig = F * (L - xm) * (hh / 2) / I
    su, sy = 600 * MPA, 400 * MPA
    st = {'su': su, 'sy': sy, 'sy_material': sy}
    sett = {'R': 0.2, 'surface': 'machined', 'load': 'bending', 'reliability': 90}
    m = fl.marin(su, sett)
    se = 0.5 * su * m['product']
    sa, sm = 0.4 * sig, 0.6 * sig
    hand = {'goodman': 1 / (sa / se + sm / su),
            'gerber': (su ** 2 / (2 * sm ** 2)) * (sa / se) * (-1 + math.sqrt(1 + (2 * sm * se / (su * sa)) ** 2)),
            'asme': 1 / math.hypot(sa / se, sm / sy)}
    vm_top = fl.von_mises(s[top]).mean()
    print(f'   σ a media luz: kernel σvM {vm_top / MPA:.3f} MPa (fibra superior) vs Mc/I {sig / MPA:.3f} MPa '
          f'({100 * (vm_top / sig - 1):+.2f} %); Se = 0.5·σu × {m["product"]:.4f} = {se / MPA:.1f} MPa')
    for meth, ref in hand.items():
        out = fl.fatigue_cycle(s[top], st, {**sett, 'method': meth}, 'steel')
        n = (se / out['eq']).mean()
        check(abs(n / ref - 1) < 0.01, f'{meth}: n = {n:.4f} vs {ref:.4f} a mano ({100 * (n / ref - 1):+.2f} %)')
    ob = fl.fatigue_cycle(s[bot], st, {**sett, 'method': 'goodman'}, 'steel')
    nb = (se / ob['eq']).mean()
    check(abs(nb / (se / sa) - 1) < 0.01, f'fibra inferior (media de compresión, no se acredita): n = {nb:.4f} vs '
                                          f'Se/σa = {se / sa:.4f}')
    k = 3.2 * se / sig                                                # R = −1 between Se and 0.9 Su
    rev = fl.fatigue_cycle(s[top] * k, st, {**sett, 'R': -1}, 'steel')
    sar = k * sig
    bb = -math.log10(0.9 * su / se) / 3
    Nh = (sar / (0.9 * su / 1e3 ** bb)) ** (1 / bb)
    Nk = float(np.exp(np.log(rev['life']).mean()))
    check(abs(math.log10(Nk / Nh)) < 0.05, f'R = −1, σa = {sar / MPA:.0f} MPa: vida {Nk:.4g} ciclos vs {Nh:.4g} a mano '
                                           f'(S–N 10³ – 10⁶; Δ log₁₀ {math.log10(Nk / Nh):+.4f})')


def rainflow(x):
    """ASTM E1049 rainflow → (ranges, counts)."""
    d = np.diff(x)
    keep = np.flatnonzero(d[1:] * d[:-1] < 0) + 1
    rev = np.concatenate([[x[0]], x[keep], [x[-1]]]).tolist()
    stack, rng_, cnt = [], [], []
    for v in rev:
        stack.append(v)
        while len(stack) >= 3:
            X = abs(stack[-1] - stack[-2])
            Y = abs(stack[-2] - stack[-3])
            if X < Y:
                break
            if len(stack) == 3:
                rng_.append(Y)
                cnt.append(0.5)
                stack.pop(0)
            else:
                rng_.append(Y)
                cnt.append(1.0)
                last = stack.pop()
                stack.pop()
                stack.pop()
                stack.append(last)
    for i in range(len(stack) - 1):
        rng_.append(abs(stack[i + 1] - stack[i]))
        cnt.append(0.5)
    return np.asarray(rng_), np.asarray(cnt)


def synth(f, G, T, fs, seed):
    n = int(T * fs)
    fr = np.fft.rfftfreq(n, 1 / fs)
    g = np.interp(fr, f, G, left=0, right=0)
    df = fr[1] - fr[0]
    ph = np.random.default_rng(seed).uniform(0, 2 * np.pi, len(fr))
    X = n * np.sqrt(2 * g * df) / 2 * np.exp(1j * ph)
    return np.fft.irfft(X, n)


def dirlik_vs_rainflow(quick):
    from app.design.services.post import failure as fl
    print('4. Dirlik vs conteo rainflow en el tiempo (procesos gaussianos sintéticos)')
    T = 2e4 if quick else 2e5
    fs = 2000.0                                   # ≥ 40 samples per cycle (coarser sampling clips the peaks)
    a = 1e9
    cases = {'banda estrecha (20 Hz ± 3 %)': 'narrow',
             'bimodal (5 Hz + 35 Hz, 1:0.4)': [(5.0, 0.4, 1.0), (35.0, 2.0, 0.4)],
             'banda ancha (2–50 Hz)': 'wide'}
    f = np.linspace(0.05, 50, 10000)
    for name, peaks in cases.items():
        if peaks == 'wide':
            G = np.where((f > 2) & (f < 50), 1.0, 0.0)
        elif peaks == 'narrow':
            G = np.where(np.abs(f / 20 - 1) < 0.03, 1.0, 0.0)
        else:
            G = sum(A / (1 + ((f - f0) / bw) ** 2) for f0, bw, A in peaks) * (f < 48)
        G *= (60 * MPA) ** 2 / np.trapz(G, f)
        t0 = time.perf_counter()
        x = synth(f, G, T, fs, 11)
        rg, ct = rainflow(x)
        m = np.array([[np.trapz(G * f ** k, f) for k in (0, 1, 2, 4)]])
        line = []
        for k in (4.0, 8.0):
            Drf = float(np.sum(ct * (rg / 2 / a) ** k))
            Ddk = float(fl.dirlik_damage_rate(m, a, k)[0][0] * T)
            Dry = float(fl.rayleigh_damage_rate(m, a, k)[0] * T)
            line.append((k, Ddk / Drf, Dry / Drf))
        c = fl.dirlik(m)
        print(f'   {name}: γ = {c["gamma"][0]:.3f}, {len(rg):,} ciclos en {T:.0f} s ({time.perf_counter() - t0:.0f} s) — '
              + ', '.join(f'k {k:.0f}: Dirlik/rainflow {d:.3f}, Rayleigh/rainflow {r:.3f}' for k, d, r in line))
        # Dirlik's own error: exact for a narrow band, −11 % / −24 % (k 4 / 8) on this well-separated bimodal
        # spectrum (the closed form = numerical integration of its pdf, tests/test_failure.py)
        tol4, tol8 = ((0.15, 0.30) if peaks not in ('narrow', 'wide') else (0.08, 0.2)) if not quick else (0.15, 0.35)
        check(abs(line[0][1] - 1) < tol4 and abs(line[1][1] - 1) < tol8,
              f'{name}: Dirlik dentro de {100 * tol4:.0f} % (k 4) / {100 * tol8:.0f} % (k 8) del rainflow')
        if peaks == 'narrow':
            check(abs(line[0][2] - 1) < tol4, 'banda estrecha: Rayleigh = rainflow')
        elif peaks != 'wide':
            check(line[0][2] > 1.1, f'bimodal: Rayleigh conservador ×{line[0][2]:.2f} (por eso Dirlik)')


def random_moments(quick):
    print('5. Run aleatorio: momentos de la PSD de σvM guardados vs integración directa de la FRF (sin modos)')
    import scipy.sparse.linalg as spla
    from app.design.services.fem import base_excitation as be
    from app.design.services.fem import tet_batch as tb
    from validate_base_excitation import G0, grid, inline, system
    m = grid(0.5, 0.025, 0.025, 8 if quick else 10, 1, 1)
    ft = np.array([20.0, 80.0, 350.0, 2000.0])
    gt = np.array([0.01, 0.04, 0.04, 0.007]) * G0 ** 2
    D, K, M, f_, s_ = system(m)
    fm = np.asarray(solve(inline(m, analysis={'type': 'modal', 'n_modes': 24}))['summary']['modal']['frequencies_hz'])
    f1 = fm[0]
    beta = 2 * 0.03 / (2 * np.pi * f1)
    mks = {n: np.asarray(solve(inline(m, analysis={'type': 'random', 'n_modes': n, 'psd': {'points':
                                                     np.c_[ft, gt].tolist()}, 'damping': {'alpha': 0, 'beta': beta},
                                                     'base': {'direction': [0, 1, 0]}}))['vm_psd_moments'])
           for n in (24, 60)}
    mk = mks[60]
    hot = np.argsort(-mk[:, 0])[:20]
    ff, fs = np.ix_(f_, f_), np.ix_(f_, s_)
    rf = np.zeros(len(f_))
    rf[(f_ % 3) == 1] = 1.0
    rsv = np.zeros(len(s_))
    rsv[(s_ % 3) == 1] = 1.0
    zf = 0.03 * fm / f1                                    # stiffness-proportional ζ grows with f
    fg = np.unique(np.concatenate([np.geomspace(20, 2000, 500 if quick else 900)]
                                  + [fq * (1 + z * np.linspace(-8, 8, 161)) for fq, z in zip(fm, zf) if fq < 2100]))
    fg = fg[(fg >= 20) & (fg <= 2000)]
    G = be.psd_eval(ft, gt, fg)
    S = np.zeros((len(fg), len(hot)))
    for j, fq in enumerate(fg):
        w = 2 * np.pi * fq
        ur = spla.spsolve((K[ff] * (1 + 1j * w * beta) - w ** 2 * M[ff]).tocsc(), -(M[ff] @ rf + M[fs] @ rsv))
        u = np.zeros(K.shape[0], complex)
        u[f_] = ur
        _, sr = tb.nodal_stress(m.nodes, m.elements, u.real, D)
        _, si = tb.nodal_stress(m.nodes, m.elements, u.imag, D)
        S[j] = (be.vm_quadratic(sr[hot]) ** 2 + be.vm_quadratic(si[hot]) ** 2) * G[j]
    ref = np.stack([np.trapz(S * fg[:, None] ** k, fg, axis=0) for k in (0, 1, 2, 4)], 1)
    e = np.abs(mk[hot] / ref - 1).max(0)
    e24 = np.abs(mks[24][hot] / ref - 1).max(0)
    check(e.max() < 2e-3, f'20 nodos más cargados, 60 modos: |Δm0| {e[0]:.1e}, |Δm1| {e[1]:.1e}, |Δm2| {e[2]:.1e}, '
                          f'|Δm4| {e[3]:.1e} (máx relativo)')
    print(f'   con 24 modos (hasta {fm[23]:.0f} Hz): |Δm2| {e24[2]:.1e}, |Δm4| {e24[3]:.1e} — m4 (ritmo de picos de '
          'Dirlik) pesa f⁴: la tensión cuasiestática de los modos altos cuenta lejos del empotramiento')
    from app.design.services.post import failure as fl
    c = fl.dirlik(mk[hot[:1]])
    print(f'   nodo más cargado: σvM RMS {math.sqrt(mk[hot[0], 0]) / MPA:.3f} MPa, ν₀⁺ {c["nu_0"][0]:.1f} Hz, '
          f'picos {c["nu_p"][0]:.1f} Hz, γ {c["gamma"][0]:.3f}')


def server():
    from app import create_app
    app = create_app()
    c = app.test_client()
    G, V, P = '/api/design/graph', '/api/design/solver', '/api/design/post'
    print('6. Servidor: criterio en el nodo RESULT, estudios por la cola')

    def wait(rid, limit=600):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    gid = c.post(f'{G}/', json={'name': 'HITO criterios de fallo', 'tier': 1}).get_json()['id']
    try:
        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25,
                                       'n_div': 16, 'element_order': 2})
        mat = add('MATERIAL', 'Acero S355', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850,
                                             'yield_strength': 355e6, 'material_name': 'Acero S355'})
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
        ld = add('LOAD', 'Punta', {'load_type': 'force', 'magnitude': 1, 'unit': 'kN', 'dir_x': 0, 'dir_y': -1,
                                   'dir_z': 0})
        res = add('RESULT', 'Objetivos', {'target_min_sf': 1.5, 'failure_criterion': 'tresca'})
        for s_, t_, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s_, 'target_id': t_, 'edge_type': k}).status_code == 201
        bad = c.put(f'{G}/{gid}/nodes/{res}', json={'properties': {'failure_criterion': 'tresca', 'fatigue_R': 2}})
        check(bad.status_code == 422, f'R = 2 → {bad.status_code} (esquema)')
        rid = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st = wait(rid)
        fr = c.get(f'{P}/runs/{rid}/failure').get_json()
        hs = c.get(f'{P}/runs/{rid}/hotspots').get_json()
        vm = c.get(f'{P}/runs/{rid}/failure', query_string={'criterion': 'von_mises'}).get_json()
        dash = c.get(f'{P}/{gid}/dashboard').get_json()['versions'][0]['run']
        ratio = fr['max_eq_mpa'] / vm['max_eq_mpa']
        check(st == 'done' and fr['criterion'] == 'tresca' and 1 <= ratio <= 2 / math.sqrt(3) + 1e-9,
              f'Tresca por la cola: máx {fr["max_eq_mpa"]:.3f} MPa = {ratio:.4f} × σvM, FS {fr["safety_factor"]:.3f} '
              f'(σy {fr["limit_mpa"]:.0f} MPa)')
        check(abs(hs['hotspots'][0]['value_mpa'] - fr['max_eq_mpa']) / fr['max_eq_mpa'] < 1e-9
              and hs.get('criterion', {}).get('criterion') == 'tresca',
              f'puntos calientes sobre Tresca: pico {hs["hotspots"][0]["value_mpa"]:.3f} MPa, FS '
              f'{hs["hotspots"][0]["safety_factor"]:.3f}')
        check(dash.get('criterion') == 'tresca' and abs(dash['safety_factor'] - fr['safety_factor']) < 1e-9
              and len(fr['surface']['eq_mpa']) > 0,
              f'tablero: FS {dash["safety_factor"]:.3f} (criterio {dash.get("criterion")}), campos en el orden del pack '
              f'({len(fr["surface"]["eq_mpa"])} nodos)')
        assert c.put(f'{G}/{gid}/nodes/{res}', json={'properties': {
            'failure_criterion': 'fatigue', 'failure_sut_mpa': 510, 'fatigue_R': -1, 'fatigue_surface': 'machined',
            'fatigue_reliability': 90}}).status_code == 200
        ff = c.get(f'{P}/runs/{rid}/failure').get_json()
        fat = ff.get('fatigue') or {}
        en = fat.get('endurance') or {}
        check(en.get('estimated') and abs(en['se_prime'] / 255e6 - 1) < 1e-12 and fat.get('infinite_life'),
              f'fatiga R = −1 (acero S355, σu 510 MPa): Se\' = 0.5·σu estimado, Se {en.get("se", 0) / MPA:.1f} MPa, '
              f'FS {ff.get("safety_factor", 0):.2f}, vida infinita {fat.get("infinite_life")}')
        bad2 = c.get(f'{P}/runs/{rid}/failure', query_string={'criterion': 'coulomb_mohr'})
        check(bad2.status_code == 422, f'Coulomb–Mohr sin σuc → 422: {bad2.get_json().get("error", "")[:70]}')
        an = add('ANALYSIS', 'Vibración', {'analysis_type': 'random', 'base_dir': 'y', 'n_modes': 12,
                                           'psd_table': [[20, 0.01], [80, 0.04], [350, 0.04], [2000, 0.007]]})
        assert c.post(f'{G}/{gid}/edges', json={'source_id': an, 'target_id': geo, 'edge_type': 'DEPENDS_ON'}
                      ).status_code == 201
        assert c.put(f'{G}/{gid}/nodes/{res}', json={'properties': {
            'failure_criterion': 'fatigue', 'failure_sut_mpa': 510, 'fatigue_duration_h': 10}}).status_code == 200
        rr = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
        st2 = wait(rr)
        fr2 = c.get(f'{P}/runs/{rr}/failure').get_json()
        fat2 = fr2.get('fatigue') or {}
        check(st2 == 'done' and fat2.get('mode') == 'random' and fat2.get('max_damage', 0) > 0,
              f'aleatoria NAVMAT, 10 h: daño de Dirlik {fat2.get("max_damage", 0):.3g} (Rayleigh '
              f'{fat2.get("rayleigh_damage", 0):.3g}), vida {fat2.get("min_life_h", 0):.4g} h, FS '
              f'{fr2.get("safety_factor", 0):.3f}')
        tr = c.get(f'{P}/runs/{rr}/failure', query_string={'criterion': 'tresca'})
        check(tr.status_code == 422, 'Tresca en un run aleatorio → 422 (solo hay σvM RMS)')
    finally:
        c.delete(f'{G}/{gid}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    t = time.perf_counter()
    if not a.server_only:
        invariants()
        cylinder(a.quick)
        beam_fatigue()
        dirlik_vs_rainflow(a.quick)
        random_moments(a.quick)
    if not a.no_server:
        server()
    print(f'{"HITO OK" if OK[0] else "HITO FALLA"} ({time.perf_counter() - t:.0f} s)')
    sys.exit(0 if OK[0] else 1)


if __name__ == '__main__':
    main()
