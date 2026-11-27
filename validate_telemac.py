"""Hito FASE 10.8 — TELEMAC-2D (+ WAQTEL) as the contrast of the shallow-water module (FASE 10.3 / 10.4).

The kernel is a cell-centred finite-volume code (HLL, MUSCL, SSP-RK2); TELEMAC-2D a finite-element code (semi-implicit
wave equation, characteristics, NERD for tracers) on the same nodes and triangles. Each case: both against the
analytic solution, and kernel ↔ TELEMAC at the nodes (the kernel's nodal fields = area-weighted cell averages).

Local (``case.build`` + ``service.run_case`` + ``sw.solve``):
  1. lake at rest around an emerging island: |u|, |η − η0| in both
  2. standing M2 wave in a closed channel (exact initial state): amplitude / phase vs cos k(L−x)/cos kL
  3. Manning uniform flow: river discharge in a sloping channel, downstream level = normal depth
  4. wind set-up in a closed basin vs g d(H²/2)/dx = τ/ρ
  5. Gaussian tracer pulse in still water, diffusion + decay (WAQTEL law 2): L2 vs exact, mass e^(−λT)
  6. tide + river over a tidal flat with a tracer: kernel ↔ TELEMAC η / |u| / c, volume budgets, wetting
  7. refusals (3-D layers, wind series, outfall switch-off, …)
Server (``--server``: app in process + worker): bay study (shapefile, GeoTIFF, tide harmonics, salinity, outfall)
→ kernel run → «Contrastar con TELEMAC-2D» through the queue → contrast in the summary, fields in the surface pack.

    python validate_telemac.py [--no-server] [--server-only] [--quick]
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import sys
import tempfile
import time

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import numpy as np                                                    # noqa: E402

from app.design.services.fem import shallow_water as sw              # noqa: E402
from app.design.services.telemac import case as tc                   # noqa: E402
from app.design.services.telemac import service as ts                # noqa: E402
from app.geodata.forcing import period_s                             # noqa: E402

G = sw.G


def telemac(nodes, tris, depth, bnd_, bnd, params, **kw):
    m = tc.build(nodes, tris, depth, bnd_, bnd, params, **kw)
    work = tempfile.mkdtemp(prefix='tel_hito_')
    try:
        tc.write(m, work)
        info = ts.run_case(work)
        ts.check_liquid(m, info)
        res = ts.read_results(work, m['ns'])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return m, info, res


def nodal(grid, r, depth, ns=0, h_dry=0.01):
    """Kernel snapshots → nodal series as sw_run (area-weighted cell averages; dry → ground)."""
    out = {'times': [], 'eta': [], 'H': [], 'u': [], 'v': [], 'c': [[] for _ in range(ns)]}
    for t, U in r['snaps']:
        u, v, wet = r['solver'].velocity(U)
        eta, den = grid.node_average(U[0] + grid.zb, wet.astype(float))
        out['times'].append(t)
        out['eta'].append(np.where(den > 0, eta, -depth))
        out['H'].append(grid.node_average(U[0])[0])
        out['u'].append(grid.node_average(u)[0])
        out['v'].append(grid.node_average(v)[0])
        for k in range(ns):
            ck = np.where(wet, U[3 + k] / np.where(wet, U[0], 1.0), 0.0)
            cn, dc = grid.node_average(ck, wet.astype(float))
            out['c'][k].append(np.where(dc > 0, cn, 0.0))
    for k in ('eta', 'H', 'u', 'v'):
        out[k] = np.stack(out[k])
    out['c'] = [np.stack(c) for c in out['c']]
    return out


def p1_eval(nodes, tris, f, pts):
    return np.array([f[tris[e]] @ lam for e, lam in ts._p1_at(nodes, tris, pts)])


def local(check, quick):
    t0 = time.time()
    print('1. Lago en reposo con isla emergida')
    bed = lambda x, y: 2.0 - 3.0 * np.exp(-((x - 50) ** 2 + (y - 25) ** 2) / 100) + 0.3 * np.sin(x / 7)  # noqa: E731
    nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, 100, 41), np.linspace(0, 50, 21), bed)
    walls = {k: {'kind': 'wall', 'label': k} for k in bnd_}
    m, info, tel = telemac(nodes, tris, depth, bnd_, walls, {'manning': 0.02}, t_end=50.0, n_out=1, eta0=0.0)
    wet = tel['H'][-1] > 1e-6
    q = float(np.hypot(tel['u'][-1], tel['v'][-1])[wet].max())
    de = float(np.abs(tel['eta'][-1][wet]).max())
    check(q < 1e-8 and de < 1e-8 and (~wet).sum() > 5,
          f'TELEMAC: |u| máx {q:.1e} m/s, |η| máx {de:.1e} m, {(~wet).sum()} nodos secos (isla); balance de volumen '
          f'{info["volume_error"]:.1e} (el kernel: 1e-14, hito 10.3)')

    print('2. Onda de marea estacionaria (canal cerrado, M2 en x = 0, estado inicial exacto)')
    L, d, A = 50e3, 5.0, 0.05
    T = period_s('M2')
    w = 2 * math.pi / T
    k = w / math.sqrt(G * d)
    ex = lambda x: A * np.cos(k * (L - x)) / math.cos(k * L)                    # noqa: E731
    for nx in ((25,) if quick else (25, 50)):
        W = 2 * L / nx
        nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, L, nx + 1), np.linspace(0, W, 3), lambda x, y: d + 0 * x)
        g = sw.SWGrid(nodes, tris, depth, bnd_)
        sig = sw.make_signal({'constituents': [{'name': 'M2', 'amplitude': A, 'phase': 0}]})
        bnd = {'x0': {'kind': 'tide', 'signal': sig, 'label': 'mar'}, **{s: {'kind': 'wall', 'label': s}
                                                                       for s in ('x1', 'y0', 'y1')}}
        U0 = np.zeros((3, g.nc))
        U0[0] = d + ex(g.cen[:, 0])
        n_out = 72
        r = sw.solve(g, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0}, bnd, t_end=3 * T, U0=U0, n_output=n_out)
        ker = nodal(g, r, depth)
        m, info, tel = telemac(nodes, tris, depth, bnd_, bnd, {'manning': 0.0}, t_end=3 * T, n_out=n_out, eta0=0.0,
                               initial={'eta': ex(nodes[:, 0])}, settings={'courant': 1.0})
        pts = [[L * 0.999, W / 2], [L / 2, W / 2]]
        res = {}
        for name, s in (('kernel', ker), ('TELEMAC', tel)):
            tt = np.asarray(s['times'])
            msk = tt > T
            X = np.column_stack([np.ones(msk.sum()), np.cos(w * tt[msk]), np.sin(w * tt[msk])])
            rr = []
            for p in pts:
                eta_p = np.array([p1_eval(nodes, tris, s['eta'][i], [p])[0] for i in np.where(msk)[0]])
                c = np.linalg.lstsq(X, eta_p, rcond=None)[0]
                rr.append((math.hypot(c[1], c[2]) / abs(ex(p[0])) - 1, math.degrees(math.atan2(c[2], c[1]))))
            res[name] = rr
        con = ts.contrast(nodes, tris, tel, ker, 0.01)
        print(f'   nx {nx}: Δt TELEMAC {m["dt"]:.0f} s ({m["n_steps"]} pasos, {info["wall_s"]:.1f} s)')
        for name, rr in res.items():
            print(f'      {name:8s}: amplitud extremo {rr[0][0] * 100:+.3f} %, centro {rr[1][0] * 100:+.3f} %, '
                  f'fase {rr[0][1]:+.2f}°')
        check(all(abs(a) < 0.01 and abs(p) < 2 for rr in res.values() for a, p in rr),
              f'nx {nx}: ambos dentro del 1 % de amplitud y 2° de fase; kernel ↔ TELEMAC η máx {con["eta"]["rel_max"]:.1e}'
              f' / RMS {con["eta"]["rel_rms"]:.1e} del rango')

    print('3. Flujo uniforme de Manning (caudal de río en un canal con pendiente, nivel normal aguas abajo)')
    S, n, B, Q, Lc = 1e-3, 0.03, 40.0, 40.0, 2000.0
    hn = (n * Q / B / math.sqrt(S)) ** 0.6
    nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, Lc, 41), np.linspace(0, B, 3), lambda x, y: 5.0 + S * x)
    g = sw.SWGrid(nodes, tris, depth, bnd_)
    lev = -(5.0 + S * Lc) + hn
    bnd = {'x0': {'kind': 'river', 'signal': lambda t: Q, 'label': 'río'},
           'x1': {'kind': 'level', 'signal': lambda t: lev, 'label': 'nivel'},
           'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
    U0 = np.zeros((3, g.nc))
    U0[0], U0[1] = hn, Q / B
    r = sw.solve(g, {'order': 2, 'manning': n, 'coriolis_f': 0.0}, bnd, t_end=3000.0, U0=U0, n_output=1)
    ker = nodal(g, r, depth)
    m, info, tel = telemac(nodes, tris, depth, bnd_, bnd, {'manning': n}, t_end=3000.0, n_out=1, eta0=0.0,
                           initial={'eta': -depth + hn, 'u': np.full(len(nodes), Q / B / hn)})
    mid = (nodes[:, 0] > 0.2 * Lc) & (nodes[:, 0] < 0.9 * Lc)
    eh_k = ker['H'][-1][mid].mean() / hn - 1
    eh_t = tel['H'][-1][mid].mean() / hn - 1
    eq_t = (tel['H'][-1] * tel['u'][-1])[mid].mean() * B / Q - 1
    con = ts.contrast(nodes, tris, tel, ker, 0.01)
    check(abs(eh_k) < 0.005 and abs(eh_t) < 0.005 and abs(eq_t) < 0.005,
          f'calado vs normal (h_n {hn:.4f} m): kernel {eh_k * 100:+.3f} %, TELEMAC {eh_t * 100:+.3f} % (caudal '
          f'{eq_t * 100:+.3f} %); kernel ↔ TELEMAC |Δu| máx {con["speed"]["rel_max"]:.1e} de la velocidad')

    print('4. Sobreelevación por viento en una cuenca cerrada')
    from scipy.optimize import brentq
    Lw, dw, Wv = 2000.0, 2.0, 15.0
    nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, Lw, 41), np.linspace(0, 100, 3), lambda x, y: dw + 0 * x)
    g = sw.SWGrid(nodes, tris, depth, bnd_)
    kw_ = sw.RHO_AIR / 1025.0 * sw.wind_drag(Wv) * Wv * Wv
    xs_ = np.linspace(0, Lw, 4001)
    C = brentq(lambda c: np.mean(np.sqrt(c + 2 * kw_ * xs_ / G)) - dw, 0.5 * dw * dw, 2 * dw * dw)
    He = lambda x: np.sqrt(C + 2 * kw_ * x / G)                                    # noqa: E731
    walls = {k: {'kind': 'wall', 'label': k} for k in bnd_}
    wind = sw.wind_vector({'speed': Wv, 'direction': 270.0})
    U0 = np.zeros((3, g.nc))
    U0[0] = He(g.cen[:, 0])
    r = sw.solve(g, {'order': 2, 'manning': 0.05, 'coriolis_f': 0.0}, walls, t_end=3600.0, U0=U0, wind=wind,
                 n_output=1)
    m, info, tel = telemac(nodes, tris, depth, bnd_, walls, {'manning': 0.05, 'rho': 1025.0}, t_end=3600.0, n_out=1,
                           eta0=0.0, wind=wind, initial={'eta': He(nodes[:, 0]) - dw})
    x = nodes[:, 0]
    se = He(Lw) - He(0.0)
    U = r['snaps'][-1][1]
    su_k = U[0][g.cen[:, 0] > Lw - 60].mean() - U[0][g.cen[:, 0] < 60].mean()
    se_k = He(g.cen[:, 0])[g.cen[:, 0] > Lw - 60].mean() - He(g.cen[:, 0])[g.cen[:, 0] < 60].mean()
    su_t = tel['H'][-1][x == Lw].mean() - tel['H'][-1][x == 0].mean()
    check(abs(su_k / se_k - 1) < 0.01 and abs(su_t / se - 1) < 0.01,
          f'sobreelevación {se * 100:.3f} cm: kernel {(su_k / se_k - 1) * 100:+.2f} %, TELEMAC {(su_t / se - 1) * 100:+.2f}'
          f' % (coeficiente ρ_aire/ρ · C_d(W) = {sw.RHO_AIR / 1025.0 * sw.wind_drag(Wv):.3e})')

    print('5. Pulso gaussiano de trazador en agua quieta: difusión + decaimiento (WAQTEL, ley 2)')
    s0, D, lam, T5, H0 = 500.0, 20.0, 1e-4, 5000.0, 10.0
    sp = [{'name': 'trazador', 'unit': 'mg/L', 'D': D, 'decay': lam}]
    errs = {'kernel': [], 'TELEMAC': []}
    for nn in ((32,) if quick else (32, 64)):
        xs = np.linspace(-5000, 5000, nn + 1)
        nodes, tris, depth, bnd_ = sw.rect_grid(xs, xs, lambda x, y: H0 + 0 * x)
        g = sw.SWGrid(nodes, tris, depth, bnd_)
        walls = {k: {'kind': 'wall', 'label': k} for k in bnd_}
        s2 = s0 ** 2 + 2 * D * T5
        exact = lambda X: s0 ** 2 / s2 * np.exp(-(X ** 2).sum(1) / (2 * s2)) * math.exp(-lam * T5)  # noqa: E731
        c0c = np.exp(-(g.cen ** 2).sum(1) / (2 * s0 ** 2))
        r = sw.solve(g, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0, 'tracers': sp}, {}, t_end=T5, eta0=0.0,
                     n_output=1, c0=c0c[None])
        Uk = r['snaps'][-1][1]
        ck = Uk[3] / Uk[0]
        errs['kernel'].append(np.sqrt(np.sum(g.area * (ck - exact(g.cen)) ** 2) / np.sum(g.area * exact(g.cen) ** 2)))
        c0n = np.exp(-(nodes ** 2).sum(1) / (2 * s0 ** 2))
        m, info, tel = telemac(nodes, tris, depth, bnd_, walls, {'manning': 0.0}, t_end=T5, n_out=1, eta0=0.0,
                               tracers=sp, initial={'eta': np.zeros(len(nodes)), 'c': c0n[None]},
                               settings={'dt': T5 / 100})
        ct = tel['c'][0][-1]
        A_ = 0.5 * np.abs(np.cross(nodes[tris[:, 1]] - nodes[tris[:, 0]], nodes[tris[:, 2]] - nodes[tris[:, 0]]))
        ex_n = exact(nodes)
        errs['TELEMAC'].append(math.sqrt(ts.p1_mass(tris, A_, (ct - ex_n) ** 2) / ts.p1_mass(tris, A_, ex_n ** 2)))
        m0 = ts.p1_mass(tris, A_, tel['H'][0], tel['c'][0][0])
        dm_t = ts.p1_mass(tris, A_, tel['H'][-1], ct) / (m0 * math.exp(-lam * T5)) - 1
        dm_k = np.sum(g.area * Uk[3]) / (np.sum(g.area * H0 * c0c) * math.exp(-lam * T5)) - 1
        print(f'   n {nn}: L2 kernel {errs["kernel"][-1] * 100:.3f} %, TELEMAC {errs["TELEMAC"][-1] * 100:.3f} %; masa / '
              f'(m0 e^(−λT)) − 1: kernel {dm_k:+.1e}, TELEMAC {dm_t:+.1e} ({info["wall_s"]:.1f} s)')
    check(errs['TELEMAC'][-1] < 0.03 and abs(dm_t) < 2e-3 and errs['kernel'][-1] < 0.01,
          f'L2 kernel {errs["kernel"][-1] * 100:.3f} % / TELEMAC {errs["TELEMAC"][-1] * 100:.3f} %, masa con '
          f'decaimiento TELEMAC {dm_t:+.1e}')

    print('6. Marea + río sobre una llanura intermareal con salinidad (contraste kernel ↔ TELEMAC)')
    # flats along y (the river side must stay partly wet: TELEMAC cannot spread a discharge over a dry side)
    nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, 2000, 41), np.linspace(0, 400, 9),
                                            lambda x, y: 2.0 - 3.0 * y / 400.0 + 0 * x)
    g = sw.SWGrid(nodes, tris, depth, bnd_)
    T6 = period_s('M2')
    sig = sw.make_signal({'constituents': [{'name': 'M2', 'amplitude': 1.0, 'phase': 0}], 'ramp': 3600.0})
    sp6 = [{'name': 'salinidad', 'unit': 'psu', 'D': 1.0, 'c0': 35.0}]
    bnd = {'x0': {'kind': 'tide', 'signal': sig, 'label': 'mar', 'c_in': [35.0]},
           'x1': {'kind': 'river', 'signal': lambda t: 5.0, 'label': 'río', 'c_in': [0.0]},
           'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
    r = sw.solve(g, {'order': 2, 'manning': 0.025, 'h_dry': 0.01, 'coriolis_f': 0.0, 'tracers': sp6}, bnd,
                 t_end=T6, eta0=0.0, n_output=24, c0=[35.0])
    ker = nodal(g, r, depth, ns=1)
    m, info, tel = telemac(nodes, tris, depth, bnd_, bnd, {'manning': 0.025, 'h_dry': 0.01}, t_end=T6, n_out=24,
                           eta0=0.0, tracers=sp6)
    con = ts.contrast(nodes, tris, tel, ker, 0.05, species=sp6)
    vk = r['mass1'] - r['mass0']
    vt = info['volume_final'] - info['volume_initial']
    flooded = int(((tel['H'] > 0.01).any(0) & ~(tel['H'][0] > 0.01)).sum())
    c6 = con['species'][0]
    print(f'   TELEMAC {m["n_steps"]} pasos de {m["dt"]:.1f} s, {info["wall_s"]:.1f} s; contornos líquidos '
          f'{[(lb["number"], lb["kind"]) for lb in m["liquid"]]}')
    check(con['eta']['rel_rms'] < 0.03 and con['speed']['rel_rms'] < 0.1 and abs(info['volume_error']) < 1e-8
          and flooded > 0 and c6['rel_rms'] < 0.12,      # sharp intrusion front: each scheme's own smearing
          f'η RMS {con["eta"]["rel_rms"]:.1e} / máx {con["eta"]["rel_max"]:.1e} del rango; |u| RMS '
          f'{con["speed"]["rel_rms"]:.1e} de la velocidad máxima; salinidad RMS {c6["rel_rms"]:.1e} del rango (frente '
          f'de intrusión, D 1 m²/s: difusión numérica de cada esquema); '
          f'volumen ganado kernel {vk:.4g} / TELEMAC {vt:.4g} m³, balance TELEMAC {info["volume_error"]:.1e}, '
          f'{flooded} nodos que se mojan')

    print('7. Penacho estacionario de un emisario en corriente uniforme (solución K0)')
    from scipy.special import k0e
    H7, U7, D7, Qs, cs, xs7 = 10.0, 0.5, 5.0, 1.0, 100.0, 4000.0
    res = {}
    for nx in ((100,) if quick else (50, 100)):
        Lx, W7 = 20000.0, 4000.0
        nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, Lx, nx + 1), np.linspace(-W7 / 2, W7 / 2, nx // 5 + 1),
                                                lambda x, y: H7 + 0 * x)
        g = sw.SWGrid(nodes, tris, depth, bnd_)
        sp7 = [{'name': 'trazador', 'unit': 'mg/L', 'D': D7}]
        bnd = {'x0': {'kind': 'river', 'signal': lambda t: U7 * H7 * W7, 'label': 'entrada', 'c_in': [0.0]},
               'x1': {'kind': 'level', 'signal': lambda t: 0.0, 'label': 'salida'},
               'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
        U0 = np.vstack([np.full(g.nc, H7), np.full(g.nc, H7 * U7), np.zeros(g.nc), np.zeros(g.nc)])
        r = sw.solve(g, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0, 'tracers': sp7,
                         'sources': [{'xy': [xs7, 0.0], 'Q': Qs, 'mass': [Qs * cs]}]},
                     bnd, t_end=30000.0, U0=U0, n_output=1)
        m, info, tel = telemac(nodes, tris, depth, bnd_, bnd, {'manning': 0.0}, t_end=30000.0, n_out=1, eta0=0.0,
                               tracers=sp7, outfalls=[{'xy': [xs7, 0.0], 'Q': Qs, 'c': [cs], 'label': 'emisario'}],
                               initial={'eta': np.zeros(len(nodes)), 'u': np.full(len(nodes), U7)})
        a7 = U7 / (2 * D7)
        mdot = Qs * cs

        def exact7(X):
            rr = np.hypot(X[:, 0] - xs7, X[:, 1])
            return mdot / (2 * math.pi * H7 * D7) * np.exp(a7 * (X[:, 0] - xs7) - a7 * rr) * k0e(a7 * rr)
        row = {}
        Uk = r['snaps'][-1][1]
        for name, X, c in (('kernel', g.cen, Uk[3] / Uk[0]), ('TELEMAC', nodes, tel['c'][0][-1])):
            vals = []
            for xq in (4800, 10000):                     # sections through nodes of both grids
                jc = (np.abs(X[:, 0] - xs7 - xq) < 150) & (np.abs(X[:, 1]) < 300)
                vals.append(c[jc].mean() / exact7(X[jc]).mean() - 1)
            row[name] = vals
        res[nx] = row
        print(f'   celda {Lx / nx:.0f} m: eje a +4.8 / +10 km kernel {row["kernel"][0] * 100:+.2f} / '
              f'{row["kernel"][1] * 100:+.2f} %, TELEMAC {row["TELEMAC"][0] * 100:+.2f} / {row["TELEMAC"][1] * 100:+.2f} % '
              f'({info["wall_s"]:.1f} s)')
    last = res[max(res)]
    check(abs(last['TELEMAC'][1]) < 0.05 and abs(last['kernel'][1]) < 0.05,
          f'eje a 10 km: kernel {last["kernel"][1] * 100:+.2f} %, TELEMAC {last["TELEMAC"][1] * 100:+.2f} % vs K0')

    print('8. Rechazados')
    base = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water'}}
    cases = {'capas σ (3-D)': {**base, 'material': {'type': 'shallow_water', 'layers': 4}},
             'viento en serie': {**base, 'loads': [{'wind': {'forcing_dataset': 'x'}, 'label': 'v'}]},
             'vertido con apagado': {**base, 'loads': [{'outfall': {'Q': 1.0, 't_off_s': 3600}, 'label': 'e'}]},
             'vertido sin caudal': {**base, 'loads': [{'outfall': {'Q': 0.0}, 'label': 'e'}]},
             'estudio no 2-D': {'mesh_source': 'beam', 'material': {'type': 'scalar_transport'}}}
    out = []
    for k_, spec in cases.items():
        try:
            ts.check(spec)
            out.append(f'{k_} ✗')
        except ts.TelemacError:
            out.append(f'{k_} ✓')
    nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, 100, 5), np.linspace(0, 50, 3), lambda x, y: 2 + 0 * x)
    try:
        tc.build(nodes, tris, depth, bnd_, {k: {'kind': 'wall', 'label': k} for k in bnd_}, {}, t_end=10.0, n_out=1,
                 eta0=0.0, wind=lambda t: (t, 0.0))
        out.append('viento variable ✗')
    except tc.ModelError:
        out.append('viento variable ✓')
    check(all(o.endswith('✓') for o in out), 'rechazados: ' + ', '.join(out))
    print(f'   ({time.time() - t0:.0f} s)')


def server(check):
    import io
    import logging
    import struct
    import json
    from app import create_app
    from app.extensions import db
    from app.geodata import synthetic as S
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    A, Gr, V = '/api/geodata', '/api/design/graph', '/api/design/solver'
    made, graphs = [], []
    print('9. Servidor: bahía (costa, batimetría, marea) con salinidad, vertido de E. coli y viento → kernel → '
          '«Contrastar con TELEMAC-2D»')

    def wait(rid, limit=1800):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    def up(data, fn, kind):
        r = c.post(A, data={'file': (io.BytesIO(data), fn), 'kind': kind}, content_type='multipart/form-data')
        assert r.status_code in (200, 201), r.get_json()
        ds = r.get_json()['dataset']
        if r.status_code == 201:
            made.append(ds['id'])
        return ds
    try:
        land = up(S.shapefile_zip_land(), 'costa_hito_tel.zip', 'coastline')
        bat = up(S.geotiff_bathy(), 'gebco_hito_tel.tif', 'bathymetry')
        tid = up(S.tide_harmonics_csv(), 'marea_hito_tel.csv', 'forcing')
        dom = {'shape': 'domain_2d', 'domain': S.DOMAIN, 'segments': ['open', 'coast', 'coast', 'open'],
               'segment_labels': ['Mar abierto oeste', None, 'Costa norte', 'Mar abierto sur'],
               'mesh': {'h_min': 300, 'h_max': 1500, 'wavelength_points': 300, 'growth': 0.25},
               'points': [{**S.POINT, 'size': 300}], 'land_datasets': [land['id']], 'bathymetry_datasets': [bat['id']]}
        gid = c.post(f'{Gr}/', json={'name': 'HITO 10.8 TELEMAC · bahía', 'tier': 1}).get_json()['id']
        graphs.append(gid)

        def add(t, label, props):
            r = c.post(f'{Gr}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Bahía', dom)
        mat = add('MATERIAL', 'Agua de mar', {
            'model_type': 'shallow_water', 'manning_n': 0.025, 't_end': 6, 'time_unit': 'h', 'n_output': 12,
            'probes': [{'label': 'Emisario', 'lon': S.POINT['lon'], 'lat': S.POINT['lat']},
                       {'label': 'Centro', 'lon': S.DOMAIN[0][0] + 0.06, 'lat': S.DOMAIN[0][1] + 0.05}],
            'species': [{'name': 'E. coli', 'unit': 'UFC/100 mL', 'decay': 24, 'decay_unit': 'T90_h', 'D': 2},
                        {'name': 'Salinidad', 'unit': 'psu', 'D': 2, 'c0': 35}]})
        bc = add('BC', 'Marea', {'bc_type': 'tide', 'forcing_dataset': tid['id'], 'ramp_h': 2,
                                 'concentrations': {'Salinidad': 35}})
        ld = add('LOAD', 'Emisario', {'load_type': 'outfall', 'lon': S.POINT['lon'], 'lat': S.POINT['lat'],
                                      'discharge': 2, 'unit': 'm3/s', 'concentrations': {'E. coli': 1e6}})
        wd = add('LOAD', 'Viento', {'load_type': 'wind', 'speed': 8, 'direction': 250})
        for s_, kind in ((mat, 'CONSTRAINS_MATERIAL'), (bc, 'CONSTRAINS_BC'), (ld, 'APPLIED_TO'), (wd, 'APPLIED_TO')):
            assert c.post(f'{Gr}/{gid}/edges', json={'source_id': s_, 'target_id': geo,
                                                     'edge_type': kind}).status_code == 201
        r = c.post(f'{V}/{gid}/run', json={})
        rid = r.get_json().get('run_id')
        t1 = time.time()
        st = wait(rid)
        check(st == 'done', f'run del kernel por la cola: {st} ({time.time() - t1:.0f} s)')
        if st != 'done':
            return
        lst = c.get(f'{V}/runs', query_string={'graph_id': gid}).get_json()
        rows = lst.get('runs', lst) if isinstance(lst, dict) else lst
        me = next((x for x in rows if x['run_id'] == rid), {})
        bad = c.post(f'{V}/{rid}/telemac', json={'settings': {'dt': -1}})
        r = c.post(f'{V}/{rid}/telemac', json={})
        check(r.status_code == 202 and bad.status_code == 422 and 'shallow_water' in me.get('physics', [])
              and me.get('sw_layers') == 1,
              f'POST /telemac → {r.status_code}, settings dt −1 → {bad.status_code}, run 2-D en la lista '
              f'(sw_layers {me.get("sw_layers")})')
        tid_run = r.get_json()['run_id']
        t1 = time.time()
        st = wait(tid_run)
        res = c.get(f'{V}/{tid_run}/results').get_json()
        s = res.get('summary') or {}
        check(st == 'done', f'TELEMAC por la cola: {st} {res.get("error_message") or ""} ({time.time() - t1:.0f} s)')
        if st != 'done':
            return
        t, k = s['telemac'], s.get('contrast') or {}
        sp = {x['species']: x for x in k.get('species', [])}
        ec, sal = sp.get('E. coli', {}), sp.get('Salinidad', {})
        print(f'   TELEMAC {t["version"]}: {t["nodes"]} nodos, {t["n_steps"]} pasos de {t["dt_s"]:.1f} s, '
              f'{t["wall_s"]:.1f} s, WAQTEL {t["waqtel"]}; contornos {[(lb["number"], lb["kind"]) for lb in t["liquid"]]}')
        for n in t['notes']:
            print(f'   nota: {n}')
        check(k.get('eta', {}).get('rel_rms', 1) < 0.03 and abs(t['volume_error'] or 1) < 1e-8,
              f'η: máx {k["eta"]["max_abs_m"]:.3g} m ({k["eta"]["rel_max"]:.1e} del rango {k["eta"]["scale_m"]:.3g} m), '
              f'RMS {k["eta"]["rel_rms"]:.1e}; |u| máx {k["speed"]["rel_max"]:.1e} / RMS {k["speed"]["rel_rms"]:.1e} de '
              f'{k["speed"]["scale_m_s"]:.3g} m/s; volumen final {k["rel_volume"]:+.1e}; balance TELEMAC '
              f'{t["volume_error"]:.1e}')
        check(sal.get('rel_rms', 1) < 0.05 and ec.get('rel_mass') is not None and abs(ec['rel_mass']) < 0.2,
              f'salinidad RMS {sal.get("rel_rms", 0):.1e} / máx {sal.get("rel_max", 0):.1e} del rango; E. coli RMS '
              f'{ec.get("rel_rms", 0):.1e} del rango (fuera de {ec.get("excluded_near_sources")} nodos junto al '
              f'vertido), masa {ec.get("rel_mass", 0):+.1e}')
        for p in k.get('probes', []):
            print(f'   sonda {p["label"]}: rango de η kernel {p["eta_range_kernel_m"]:.4f} / TELEMAC '
                  f'{p["eta_range_telemac_m"]:.4f} m, máx |Δη| {p["max_abs_deta_m"]:.4f} m, |u| máx '
                  f'{p["max_speed_kernel_m_s"]:.3f} / {p["max_speed_telemac_m_s"]:.3f} m/s')
        spk = c.get(f'{V}/{tid_run}/surface', query_string={'step': 4})
        hdr = {}
        if spk.status_code == 200:
            hl = struct.unpack('<I', spk.data[:4])[0]
            hdr = json.loads(spk.data[4:4 + hl].decode())
        keys = [e['key'] for e in hdr.get('extra_fields') or []]
        check(spk.status_code == 200 and {'eta', 'speed', 'deta', 'c0', 'dc1'} <= set(keys) and hdr.get('step') == 4,
              f'superficie de Resultados del run TELEMAC: paso {hdr.get("step")}, campos {keys}')
        # refusals through the API
        gid2 = c.post(f'{Gr}/', json={'name': 'HITO 10.8 TELEMAC · viga', 'tier': 1}).get_json()['id']
        graphs.append(gid2)
        g2 = c.post(f'{Gr}/{gid2}/nodes', json={'node_type': 'GEOMETRY', 'label': 'Viga', 'properties': {
            'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20, 'n_div': 4}}).get_json()['node_id']
        m2 = c.post(f'{Gr}/{gid2}/nodes', json={'node_type': 'MATERIAL', 'label': 'Acero', 'properties': {
            'E': 210e9, 'nu': 0.3, 'rho': 7850}}).get_json()['node_id']
        b2 = c.post(f'{Gr}/{gid2}/nodes', json={'node_type': 'BC', 'label': 'Empotre', 'properties': {
            'bc_type': 'fixed'}}).get_json()['node_id']
        l2_ = c.post(f'{Gr}/{gid2}/nodes', json={'node_type': 'LOAD', 'label': 'F', 'properties': {
            'load_type': 'force', 'magnitude': 100, 'unit': 'N', 'direction': [0, 0, -1]}}).get_json()['node_id']
        for s_, kind in ((m2, 'CONSTRAINS_MATERIAL'), (b2, 'CONSTRAINS_BC'), (l2_, 'APPLIED_TO')):
            c.post(f'{Gr}/{gid2}/edges', json={'source_id': s_, 'target_id': g2, 'edge_type': kind})
        brun = c.post(f'{V}/{gid2}/run', json={}).get_json()['run_id']
        wait(brun)
        rb = c.post(f'{V}/{brun}/telemac', json={})
        rc = c.post(f'{V}/{tid_run}/telemac', json={})
        check(rb.status_code == 422 and rc.status_code == 422,
              f'TELEMAC sobre una viga → {rb.status_code} «{(rb.get_json() or {}).get("error", "")[:70]}…», sobre un run '
              f'TELEMAC → {rc.status_code}')
    finally:
        for g in graphs:
            c.delete(f'{Gr}/{g}', query_string={'cascade': 1})
        for i in made:
            c.delete(f'{A}/{i}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    fails = []

    def check(ok, msg):
        print(('   ✓ ' if ok else '   ✗ ') + msg)
        if not ok:
            fails.append(msg)
    t0 = time.time()
    if not a.server_only:
        local(check, a.quick)
    if not a.no_server:
        server(check)
    print(f'({time.time() - t0:.0f} s)')
    print('HITO OK' if not fails else 'HITO FALLA')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
