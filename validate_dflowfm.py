"""Hito FASE 10.8 — D-Flow FM (Delft3D FM Suite) as the contrast of the shallow-water module (FASE 10.3 / 10.4).

The kernel is a cell-centred finite-volume code (HLL, MUSCL, SSP-RK2, explicit); D-Flow FM a staggered finite-volume
code (water level at the circumcentre, normal velocity on the edges, θ semi-implicit, automatic Δt) on the same
triangles. Each case: both against the analytic solution (D-Flow FM cell values at the circumcentres, the kernel's at
the centroids), and kernel ↔ D-Flow FM at the nodes (both mapped like ``sw_run``: area-weighted cell averages).

Local (``case.build`` + ``service.run_case`` + ``sw.solve``):
  1. lake at rest around an emerging island
  2. standing M2 wave in a closed channel (exact initial state): amplitude / phase
  3. Manning uniform flow: river discharge in a sloping channel, downstream level = normal depth
  4. wind set-up in a closed basin
  5. Gaussian tracer pulse in still water, diffusion + decay: L2 vs exact, mass e^(−λT)
  6. tide + river over a tidal flat with a tracer: kernel ↔ D-Flow FM η / |u| / c, volumes, wetting
  7. steady outfall plume in a uniform current vs the K0 solution
  8. refusals
Server (``--server``: app in process + worker): the bay study → kernel run → «Contrastar con D-Flow FM» through the
queue → contrast in the summary, fields in the surface pack.

    python validate_dflowfm.py [--no-server] [--server-only] [--quick] [--cases 1,2]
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

from app.design.services.dflowfm import case as dc                   # noqa: E402
from app.design.services.dflowfm import service as ds                # noqa: E402
from app.design.services.fem import shallow_water as sw              # noqa: E402
from app.design.services.telemac import service as ts                # noqa: E402
from app.geodata.forcing import period_s                             # noqa: E402

G = sw.G
KEEP = os.environ.get('DFLOWFM_KEEP_WORKDIR')


def dflowfm(nodes, tris, depth, bnd_, bnd, params, h_dry=0.01, **kw):
    """Build + run → (model, info, cell results, nodal results)."""
    m = dc.build(nodes, tris, depth, bnd_, bnd, {'h_dry': h_dry, **params}, **kw)
    work = tempfile.mkdtemp(prefix='dfm_hito_')
    try:
        dc.write(m, work)
        info = ds.run_case(work)
        cell = ds.read_map(work, nodes, tris, m['ns'])
        info['balance'] = ds.read_balance(work)
    finally:
        if KEEP:
            print(f'   (caso en {work})')
        else:
            shutil.rmtree(work, ignore_errors=True)
    return m, info, cell, ds.nodal(cell, nodes, tris, depth, h_dry)


def grid(xs, ys, bed):
    """``rect_grid``-like call: x range of xs with len(xs) − 1 elements per row, rows every ≈ dx·√3/2 over ys."""
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    dx = (xs[-1] - xs[0]) / (len(xs) - 1)
    W = ys[-1] - ys[0]
    ny = max(2, int(round(W / (dx * math.sqrt(3) / 2))))
    nx = max(1, int(round((xs[-1] - xs[0]) / (W / ny * 2 / math.sqrt(3)))))   # narrow channels: finer along x
    return sw.tri_grid(xs[0], xs[-1], nx, np.linspace(ys[0], ys[-1], ny + 1), bed)



def circumcentres(nodes, tris):
    """Where D-Flow FM keeps each cell's water level (circumcentre, clipped into obtuse triangles)."""
    return dc.cell_centres(nodes, tris)

def nodal(grid, r, depth, ns=0):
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
            cn, dc_ = grid.node_average(ck, wet.astype(float))
            out['c'][k].append(np.where(dc_ > 0, cn, 0.0))
    for k in ('eta', 'H', 'u', 'v'):
        out[k] = np.stack(out[k])
    out['c'] = [np.stack(c) for c in out['c']]
    return out


def harmonic(tt, series, w, T):
    msk = tt > T
    X = np.column_stack([np.ones(msk.sum()), np.cos(w * tt[msk]), np.sin(w * tt[msk])])
    c = np.linalg.lstsq(X, series[msk], rcond=None)[0]
    return math.hypot(c[1], c[2]), math.degrees(math.atan2(c[2], c[1]))


def local(check, quick, cases):
    t0 = time.time()
    on = lambda i: not cases or i in cases                                          # noqa: E731
    if on(1):
        print('1. Lago en reposo con isla emergida')
        bed = lambda x, y: 2.0 - 3.0 * np.exp(-((x - 50) ** 2 + (y - 25) ** 2) / 100) + 0.3 * np.sin(x / 7)  # noqa
        nodes, tris, depth, bnd_ = grid(np.linspace(0, 100, 41), np.linspace(0, 50, 21), bed)
        walls = {k: {'kind': 'wall', 'label': k} for k in bnd_}
        m, info, cell, dfm = dflowfm(nodes, tris, depth, bnd_, walls, {'manning': 0.02}, t_end=50.0, n_out=1, eta0=0.0)
        wet = cell['H'][-1] > 1e-6
        q = float(np.hypot(cell['ucx'][-1], cell['ucy'][-1])[wet].max())
        de = float(np.abs(cell['s1'][-1][wet]).max())
        check(q < 1e-8 and de < 1e-8 and (~wet).sum() > 5,
              f'D-Flow FM: |u| máx {q:.1e} m/s, |η| máx {de:.1e} m, {(~wet).sum()} celdas secas (isla) '
              f'({info["n_steps"]} pasos, {info["wall_s"]:.1f} s; el kernel: 1e-14, hito 10.3)')

    if on(2):
        print('2. Onda de marea estacionaria (canal cerrado, M2 en x = 0, estado inicial exacto)')
        L, d, A = 50e3, 5.0, 0.05
        T = period_s('M2')
        w = 2 * math.pi / T
        k = w / math.sqrt(G * d)
        ex = lambda x: A * np.cos(k * (L - x)) / math.cos(k * L)                    # noqa: E731
        dtm = float(os.environ.get('DFM_DTM') or 0) or None           # None = the adapter default (60 s)
        for nx in ((25,) if quick else (25, 50)):
            W = 2 * L / nx
            nodes, tris, depth, bnd_ = grid(np.linspace(0, L, nx + 1), np.linspace(0, W, 3),
                                                    lambda x, y: d + 0 * x)
            g = sw.SWGrid(nodes, tris, depth, bnd_)
            sig = sw.make_signal({'constituents': [{'name': 'M2', 'amplitude': A, 'phase': 0}]})
            bnd = {'x0': {'kind': 'tide', 'signal': sig, 'label': 'mar'},
                   **{s: {'kind': 'wall', 'label': s} for s in ('x1', 'y0', 'y1')}}
            U0 = np.zeros((3, g.nc))
            U0[0] = d + ex(g.cen[:, 0])
            n_out = 72
            r = sw.solve(g, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0}, bnd, t_end=3 * T, U0=U0, n_output=n_out)
            ker = nodal(g, r, depth)
            m, info, cell, dfm = dflowfm(nodes, tris, depth, bnd_, bnd, {'manning': 0.0}, t_end=3 * T, n_out=n_out,
                                         eta0=0.0, initial={'eta': ex(nodes[:, 0])}, settings={'dt_max': dtm})
            cc = circumcentres(nodes, g.tris)
            res = {}
            for name, X, ser, tt in (('kernel', g.cen, np.stack([U[0] - d for _, U in r['snaps']]),
                                      np.array([t for t, _ in r['snaps']])),
                                     ('D-Flow FM', cc, cell['s1'], np.asarray(cell['times']))):
                rr = []
                for xq in (L, L / 2):
                    j = int(np.argmin(np.abs(X[:, 0] - xq) + 1e-3 * np.abs(X[:, 1] - W / 2)))
                    amp, ph = harmonic(tt, ser[:, j], w, T)
                    rr.append((amp / abs(ex(X[j, 0])) - 1, ph))
                res[name] = rr
            con = ts.contrast(nodes, tris, dfm, ker, 0.01)
            print(f'   nx {nx}: D-Flow FM {info["n_steps"]} pasos (Δt medio {info["dt_mean"] or 0:.1f} s), '
                  f'{info["wall_s"]:.1f} s')
            for name, rr in res.items():
                print(f'      {name:9s}: amplitud extremo {rr[0][0] * 100:+.3f} %, centro {rr[1][0] * 100:+.3f} %, '
                      f'fase {rr[0][1]:+.2f}°')
            check(all(abs(a) < 0.01 and abs(p) < 2 for rr in res.values() for a, p in rr),
                  f'nx {nx}: ambos dentro del 1 % de amplitud y 2° de fase; kernel ↔ D-Flow FM η máx '
                  f'{con["eta"]["rel_max"]:.1e} / RMS {con["eta"]["rel_rms"]:.1e} del rango')

    if on(3):
        print('3. Flujo uniforme de Manning (caudal de río en un canal con pendiente, nivel normal aguas abajo)')
        S, n, B, Q, Lc = 1e-3, 0.03, 40.0, 40.0, 2000.0
        hn = (n * Q / B / math.sqrt(S)) ** 0.6
        nodes, tris, depth, bnd_ = grid(np.linspace(0, Lc, 41), np.linspace(0, B, 3), lambda x, y: 5.0 + S * x)
        g = sw.SWGrid(nodes, tris, depth, bnd_)
        lev = -(5.0 + S * Lc) + hn
        bnd = {'x0': {'kind': 'river', 'signal': lambda t: Q, 'label': 'río'},
               'x1': {'kind': 'level', 'signal': lambda t: lev, 'label': 'nivel'},
               'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
        U0 = np.zeros((3, g.nc))
        U0[0], U0[1] = hn, Q / B
        r = sw.solve(g, {'order': 2, 'manning': n, 'coriolis_f': 0.0}, bnd, t_end=3000.0, U0=U0, n_output=1)
        ker = nodal(g, r, depth)
        m, info, cell, dfm = dflowfm(nodes, tris, depth, bnd_, bnd, {'manning': n}, t_end=3000.0, n_out=1, eta0=0.0,
                                     initial={'eta': -depth + hn, 'u': Q / B / hn})
        cc = circumcentres(nodes, g.tris)
        mid_k = (g.cen[:, 0] > 0.2 * Lc) & (g.cen[:, 0] < 0.9 * Lc)
        mid_d = (cc[:, 0] > 0.2 * Lc) & (cc[:, 0] < 0.9 * Lc)
        eh_k = r['snaps'][-1][1][0][mid_k].mean() / hn - 1
        eh_d = cell['H'][-1][mid_d].mean() / hn - 1
        eq_d = (cell['H'][-1] * cell['ucx'][-1])[mid_d].mean() * B / Q - 1
        con = ts.contrast(nodes, tris, dfm, ker, 0.01)
        check(abs(eh_k) < 0.005 and abs(eh_d) < 0.005 and abs(eq_d) < 0.005,
              f'calado vs normal (h_n {hn:.4f} m): kernel {eh_k * 100:+.3f} %, D-Flow FM {eh_d * 100:+.3f} % (caudal '
              f'{eq_d * 100:+.3f} %); kernel ↔ D-Flow FM |Δu| máx {con["speed"]["rel_max"]:.1e} de la velocidad')

    if on(4):
        print('4. Sobreelevación por viento en una cuenca cerrada')
        from scipy.optimize import brentq
        Lw, dw, Wv = 2000.0, 2.0, 15.0
        nodes, tris, depth, bnd_ = grid(np.linspace(0, Lw, 41), np.linspace(0, 100, 3), lambda x, y: dw + 0 * x)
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
        m, info, cell, dfm = dflowfm(nodes, tris, depth, bnd_, walls, {'manning': 0.05, 'rho': 1025.0}, t_end=3600.0,
                                     n_out=1, eta0=0.0, wind=wind, initial={'eta': He(nodes[:, 0]) - dw})
        cc = circumcentres(nodes, g.tris)
        U = r['snaps'][-1][1]
        res = {}
        for name, X, H in (('kernel', g.cen, U[0]), ('D-Flow FM', cc, cell['H'][-1])):
            e, b_ = X[:, 0] > Lw - 60, X[:, 0] < 60
            res[name] = (H[e].mean() - H[b_].mean()) / (He(X[e, 0]).mean() - He(X[b_, 0]).mean()) - 1
        check(all(abs(v) < 0.01 for v in res.values()),
              f'sobreelevación {(He(Lw) - He(0)) * 100:.3f} cm: kernel {res["kernel"] * 100:+.2f} %, D-Flow FM '
              f'{res["D-Flow FM"] * 100:+.2f} % (coeficiente ρ_aire/ρ · C_d(W) = '
              f'{sw.RHO_AIR / 1025.0 * sw.wind_drag(Wv):.3e})')

    if on(5):
        print('5. Pulso gaussiano de trazador en agua quieta: difusión + decaimiento')
        s0, D, lam, T5, H0 = 500.0, 20.0, 1e-4, 5000.0, 10.0
        sp = [{'name': 'trazador', 'unit': 'mg/L', 'D': D, 'decay': lam}]
        errs = {'kernel': [], 'D-Flow FM': []}
        for nn in ((32,) if quick else (32, 64)):
            xs = np.linspace(-5000, 5000, nn + 1)
            nodes, tris, depth, bnd_ = grid(xs, xs, lambda x, y: H0 + 0 * x)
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
            c0n = np.exp(-(nodes[:, :2] ** 2).sum(1) / (2 * s0 ** 2))
            m, info, cell, dfm = dflowfm(nodes, tris, depth, bnd_, walls, {'manning': 0.0}, t_end=T5, n_out=1,
                                         eta0=0.0, tracers=sp, initial={'c': [c0n]}, settings={'dt_max': T5 / 100})
            cc = circumcentres(nodes, g.tris)
            cd_ = cell['c'][0][-1]
            errs['D-Flow FM'].append(np.sqrt(np.sum(g.area * (cd_ - exact(cc)) ** 2) / np.sum(g.area * exact(cc) ** 2)))
            m0 = np.sum(g.area * cell['H'][0] * cell['c'][0][0])
            dm_d = np.sum(g.area * cell['H'][-1] * cd_) / (m0 * math.exp(-lam * T5)) - 1
            dm_k = np.sum(g.area * Uk[3]) / (np.sum(g.area * H0 * c0c) * math.exp(-lam * T5)) - 1
            nst = info['n_steps'] or 1
            dm_ie = (1 + lam * T5 / nst) ** (-nst) / math.exp(-lam * T5) - 1
            print(f'   n {nn}: L2 kernel {errs["kernel"][-1] * 100:.3f} %, D-Flow FM {errs["D-Flow FM"][-1] * 100:.3f} %; '
                  f'masa / (m0 e^(−λT)) − 1: kernel {dm_k:+.1e}, D-Flow FM {dm_d:+.1e} (Euler implícito con '
                  f'{nst} pasos: {dm_ie:+.1e}; {info["wall_s"]:.1f} s)')
        check(errs['D-Flow FM'][-1] < 0.03 and abs(dm_d) < 2e-3 and errs['kernel'][-1] < 0.01,
              f'L2 kernel {errs["kernel"][-1] * 100:.3f} % / D-Flow FM {errs["D-Flow FM"][-1] * 100:.3f} %, masa con '
              f'decaimiento D-Flow FM {dm_d:+.1e}')

    if on(6):
        print('6. Marea + río sobre una llanura intermareal con salinidad (contraste kernel ↔ D-Flow FM)')
        nodes, tris, depth, bnd_ = grid(np.linspace(0, 2000, 41), np.linspace(0, 400, 9),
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
        m, info, cell, dfm = dflowfm(nodes, tris, depth, bnd_, bnd, {'manning': 0.025}, t_end=T6, n_out=24, eta0=0.0,
                                     tracers=sp6)
        con = ts.contrast(nodes, tris, dfm, ker, 0.05, species=sp6)
        vk = r['mass1'] - r['mass0']
        vin = 5.0 * T6
        vd = float(np.sum(g.area * cell['H'][-1]) - np.sum(g.area * cell['H'][0]))
        bal = info.get('balance') or {}
        flooded = int(((cell['H'] > 0.01).any(0) & ~(cell['H'][0] > 0.01)).sum())
        c6 = con['species'][0]
        print(f'   D-Flow FM {info["n_steps"]} pasos (Δt medio {info["dt_mean"] or 0:.1f} s), {info["wall_s"]:.1f} s; '
              f'contornos {[(lb["name"], lb["kind"], lb["n_edges"]) for lb in m["liquid"]]}')
        check(con['eta']['rel_rms'] < 0.03 and con['speed']['rel_rms'] < 0.1 and flooded > 0 and c6['rel_rms'] < 0.12,
              f'η RMS {con["eta"]["rel_rms"]:.1e} / máx {con["eta"]["rel_max"]:.1e} del rango; |u| RMS '
              f'{con["speed"]["rel_rms"]:.1e} de la velocidad máxima; salinidad RMS {c6["rel_rms"]:.1e} del rango; '
              f'volumen ganado kernel {vk:.4g} / D-Flow FM {vd:.4g} m³ (río {vin:.4g} m³; D-Flow FM: entrada bruta por '
              f'los contornos {bal.get("boundary_in_m3", 0):.4g} m³, error de balance {bal.get("volume_error_m3")} m³), '
              f'{flooded} celdas que se mojan')

    if on(7):
        print('7. Penacho estacionario de un emisario en corriente uniforme (solución K0)')
        from scipy.special import k0e
        H7, U7, D7, Qs, cs, xs7 = 10.0, 0.5, 5.0, 1.0, 100.0, 4000.0
        res = {}
        for nx in ((100,) if quick else (50, 100)):
            Lx, W7 = 20000.0, 4000.0
            nodes, tris, depth, bnd_ = grid(np.linspace(0, Lx, nx + 1),
                                                    np.linspace(-W7 / 2, W7 / 2, nx // 5 + 1), lambda x, y: H7 + 0 * x)
            g = sw.SWGrid(nodes, tris, depth, bnd_)
            sp7 = [{'name': 'trazador', 'unit': 'mg/L', 'D': D7}]
            bnd = {'x0': {'kind': 'river', 'signal': lambda t: U7 * H7 * W7, 'label': 'entrada', 'c_in': [0.0]},
                   'x1': {'kind': 'level', 'signal': lambda t: 0.0, 'label': 'salida'},
                   'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
            U0 = np.vstack([np.full(g.nc, H7), np.full(g.nc, H7 * U7), np.zeros(g.nc), np.zeros(g.nc)])
            r = sw.solve(g, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0, 'tracers': sp7,
                             'sources': [{'xy': [xs7, 0.0], 'Q': Qs, 'mass': [Qs * cs]}]},
                         bnd, t_end=30000.0, U0=U0, n_output=1)
            m, info, cell, dfm = dflowfm(nodes, tris, depth, bnd_, bnd, {'manning': 0.0}, t_end=30000.0, n_out=1,
                                         eta0=0.0, tracers=sp7,
                                         outfalls=[{'xy': [xs7, 0.0], 'Q': Qs, 'c': [cs], 'label': 'emisario'}],
                                         initial={'u': U7})
            a7 = U7 / (2 * D7)
            mdot = Qs * cs

            def exact7(X):
                rr = np.hypot(X[:, 0] - xs7, X[:, 1])
                return mdot / (2 * math.pi * H7 * D7) * np.exp(a7 * (X[:, 0] - xs7) - a7 * rr) * k0e(a7 * rr)
            Uk = r['snaps'][-1][1]
            row = {}
            for name, X, c in (('kernel', g.cen, Uk[3] / Uk[0]),
                               ('D-Flow FM', circumcentres(nodes, g.tris), cell['c'][0][-1])):
                vals = []
                for xq in (4800, 10000):
                    jc = (np.abs(X[:, 0] - xs7 - xq) < 150) & (np.abs(X[:, 1]) < 300)
                    vals.append(c[jc].mean() / exact7(X[jc]).mean() - 1)
                row[name] = vals
            res[nx] = row
            print(f'   celda {Lx / nx:.0f} m: eje a +4.8 / +10 km kernel {row["kernel"][0] * 100:+.2f} / '
                  f'{row["kernel"][1] * 100:+.2f} %, D-Flow FM {row["D-Flow FM"][0] * 100:+.2f} / '
                  f'{row["D-Flow FM"][1] * 100:+.2f} % ({info["wall_s"]:.1f} s)')
        last = res[max(res)]
        check(abs(last['D-Flow FM'][1]) < 0.05 and abs(last['kernel'][1]) < 0.05,
              f'eje a 10 km: kernel {last["kernel"][1] * 100:+.2f} %, D-Flow FM {last["D-Flow FM"][1] * 100:+.2f} % vs K0')

    if on(8):
        print('8. Rechazados')
        base = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water'}}
        cases_ = {'capas σ (3-D)': {**base, 'material': {'type': 'shallow_water', 'layers': 4}},
                  'viento en serie': {**base, 'loads': [{'wind': {'forcing_dataset': 'x'}, 'label': 'v'}]},
                  'vertido con apagado': {**base, 'loads': [{'outfall': {'Q': 1.0, 't_off_s': 3600}, 'label': 'e'}]},
                  'vertido sin caudal': {**base, 'loads': [{'outfall': {'Q': 0.0}, 'label': 'e'}]},
                  'especies con D distintas': {**base, 'material': {'type': 'shallow_water',
                                                                     'tracers': [{'D': 1}, {'D': 2}]}},
                  'estudio no 2-D': {'mesh_source': 'beam', 'material': {'type': 'scalar_transport'}}}
        out = []
        for k_, spec in cases_.items():
            try:
                ds.check(spec)
                out.append(f'{k_} ✗')
            except ds.DflowfmError:
                out.append(f'{k_} ✓')
        check(all(o.endswith('✓') for o in out), 'rechazados: ' + ', '.join(out))
    print(f'   ({time.time() - t0:.0f} s)')


def server(check):
    import io
    import json
    import logging
    import struct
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
          '«Contrastar con D-Flow FM»')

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
        d_ = r.get_json()['dataset']
        if r.status_code == 201:
            made.append(d_['id'])
        return d_
    try:
        st_ = c.get(f'{V}/dflowfm/status').get_json()
        check(st_.get('available'), f'/dflowfm/status: {st_}')
        land = up(S.shapefile_zip_land(), 'costa_hito_dfm.zip', 'coastline')
        bat = up(S.geotiff_bathy(), 'gebco_hito_dfm.tif', 'bathymetry')
        tid = up(S.tide_harmonics_csv(), 'marea_hito_dfm.csv', 'forcing')
        dom = {'shape': 'domain_2d', 'domain': S.DOMAIN, 'segments': ['open', 'coast', 'coast', 'open'],
               'segment_labels': ['Mar abierto oeste', None, 'Costa norte', 'Mar abierto sur'],
               'mesh': {'h_min': 300, 'h_max': 1500, 'wavelength_points': 300, 'growth': 0.25},
               'points': [{**S.POINT, 'size': 300}], 'land_datasets': [land['id']], 'bathymetry_datasets': [bat['id']]}
        gid = c.post(f'{Gr}/', json={'name': 'HITO 10.8 D-Flow FM · bahía', 'tier': 1}).get_json()['id']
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
        rid = c.post(f'{V}/{gid}/run', json={}).get_json().get('run_id')
        t1 = time.time()
        st = wait(rid)
        check(st == 'done', f'run del kernel por la cola: {st} ({time.time() - t1:.0f} s)')
        if st != 'done':
            return
        bad = c.post(f'{V}/{rid}/dflowfm', json={'settings': {'dt_max': -1}})
        r = c.post(f'{V}/{rid}/dflowfm', json={})
        check(r.status_code == 202 and bad.status_code == 422,
              f'POST /dflowfm → {r.status_code}, settings dt_max −1 → {bad.status_code}')
        did = r.get_json()['run_id']
        t1 = time.time()
        st = wait(did)
        res = c.get(f'{V}/{did}/results').get_json()
        s = res.get('summary') or {}
        check(st == 'done', f'D-Flow FM por la cola: {st} {res.get("error_message") or ""} ({time.time() - t1:.0f} s)')
        if st != 'done':
            return
        d, k = s['dflowfm'], s.get('contrast') or {}
        sp = {x['species']: x for x in k.get('species', [])}
        ec, sal = sp.get('E. coli', {}), sp.get('Salinidad', {})
        print(f'   D-Flow FM {d["version"]}: {d["elements"]} celdas, {d["n_steps"]} pasos (Δt medio '
              f'{d["dt_mean_s"] or 0:.1f} s), {d["wall_s"]:.1f} s; contornos '
              f'{[(lb["name"], lb["kind"], lb["n_edges"]) for lb in d["liquid"]]}')
        for n in d['notes']:
            print(f'   nota: {n}')
        wb = d.get('water_balance') or {}
        check(wb.get('volume_error_m3') is not None and abs(wb['volume_error_m3']) < 1e-6 * wb.get('boundary_in_m3', 1),
              f'balance de agua de D-Flow FM: entra {wb.get("boundary_in_m3", 0):.4g} / sale {wb.get("boundary_out_m3", 0):.4g}'
              f' m³, almacenado {wb.get("storage_m3", 0):.4g} m³, error {wb.get("volume_error_m3")} m³')
        check(k.get('eta', {}).get('rel_rms', 1) < 0.03,
              f'η: máx {k["eta"]["max_abs_m"]:.3g} m ({k["eta"]["rel_max"]:.1e} del rango {k["eta"]["scale_m"]:.3g} m), '
              f'RMS {k["eta"]["rel_rms"]:.1e}; |u| máx {k["speed"]["rel_max"]:.1e} / RMS {k["speed"]["rel_rms"]:.1e} de '
              f'{k["speed"]["scale_m_s"]:.3g} m/s; volumen final {k["rel_volume"]:+.1e}')
        check(sal.get('rel_rms', 1) < 0.05 and ec.get('rel_mass_cells') is not None and abs(ec['rel_mass_cells']) < 0.2,
              f'salinidad RMS {sal.get("rel_rms", 0):.1e} / máx {sal.get("rel_max", 0):.1e} del rango; E. coli RMS '
              f'{ec.get("rel_rms", 0):.1e} del rango, masa en celdas {ec.get("rel_mass_cells", 0):+.1e}')
        for p in k.get('probes', []):
            print(f'   sonda {p["label"]}: rango de η kernel {p["eta_range_kernel_m"]:.4f} / D-Flow FM '
                  f'{p["eta_range_dflowfm_m"]:.4f} m, máx |Δη| {p["max_abs_deta_m"]:.4f} m')
        spk = c.get(f'{V}/{did}/surface', query_string={'step': 4})
        hdr = {}
        if spk.status_code == 200:
            hl = struct.unpack('<I', spk.data[:4])[0]
            hdr = json.loads(spk.data[4:4 + hl].decode())
        keys = [e['key'] for e in hdr.get('extra_fields') or []]
        check(spk.status_code == 200 and {'eta', 'speed', 'deta', 'c0', 'dc1'} <= set(keys) and hdr.get('step') == 4,
              f'superficie de Resultados del run D-Flow FM: paso {hdr.get("step")}, campos {keys}')
        rc = c.post(f'{V}/{did}/dflowfm', json={})
        check(rc.status_code == 422, f'D-Flow FM sobre un run D-Flow FM → {rc.status_code}')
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
    ap.add_argument('--cases', default='')
    a = ap.parse_args()
    cases = {int(x) for x in a.cases.split(',') if x.strip()}
    fails = []

    def check(ok, msg):
        print(('   ✓ ' if ok else '   ✗ ') + msg)
        if not ok:
            fails.append(msg)
    t0 = time.time()
    if not a.server_only:
        local(check, a.quick, cases)
    if not a.no_server and not cases:
        server(check)
    print(f'({time.time() - t0:.0f} s)')
    print('HITO OK' if not fails else 'HITO FALLA')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
