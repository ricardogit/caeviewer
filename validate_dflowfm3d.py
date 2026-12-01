"""Hito FASE 10.8 — D-Flow FM in σ layers as the contrast of the stratified model (FASE 10.4, ``sw3d``).

Each case is solved by both codes on the same triangles (``sw.tri_grid``: D-Flow FM needs orthogonal cells) with the
same L uniform σ layers; D-Flow FM starts from the kernel's own initial state cell by cell and layer by layer (restart
from an edited map file, ``service3d.run3d``). Equation of state UNESCO 1981 at p = 0 in both (D-Flow FM has no linear
law). Cell / layer values are compared directly where the cases measure something (fronts, modal amplitudes, masses).
  1. pressure-gradient error over a seamount (stratified rest): spurious |u| in both
  2. internal seiche (closed basin, temperature stratification): ω / (N H / L) of the hydrostatic mode 1 in both
  3. lock exchange (salinity): front Froude numbers vs Benjamin (0.5) / experiments (0.43–0.48), kernel ↔ D-Flow FM
  4. estuary: M2 tide at 35 psu, fresh river at the head, constant mixing, Manning bed (log law at the bottom layer):
     η, ū, layer velocities, S surface / bottom, Δρ; D-Flow FM's water balance
  5. outfalls released at the bed, at the surface and over the whole column (TELEMAC-3D cannot do the last one): mass
     = Q c t in both, and where it goes in the source cell's column
  6. refusals (linear equation of state, unknown closure, D_h ≠ species D, inflow without S)
  9. server (``--server-only`` / default): bay with 6 σ layers (tide 12 °C / 35 psu, warm fresh outfall at the bed with
     E. coli, wind, k-ε) → kernel run → «Contrastar con D-Flow FM» through the job queue.

Usage: ``python validate_dflowfm3d.py [--no-server] [--server-only] [--quick] [--cases 1,2]``.
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import sys
import tempfile
import time

import numpy as np

from app.design.services.dflowfm import case as dc
from app.design.services.dflowfm import case3d as d3
from app.design.services.dflowfm import service as ds
from app.design.services.dflowfm import service3d as s3m
from app.design.services.fem import shallow_water as sw
from app.design.services.fem import sw3d
from app.design.services.fem.sw3d import make_eos
from app.design.services.telemac.service3d import contrast3d
from validate_telemac3d import series

G = 9.81
KEEP = os.environ.get('DFLOWFM_KEEP_WORKDIR')
UNESCO = {'model': 'unesco'}


def tri(x0, x1, nx, W, bed, rows=None):
    """``tri_grid`` with rows every ≈ dx·√3/2 (or ``rows`` rows) → (SWGrid, nodes, tris, depth, boundaries)."""
    dx = (x1 - x0) / nx
    ny = rows or max(1, int(round(W / (dx * math.sqrt(3) / 2))))
    nodes, tris, depth, bnd = sw.tri_grid(x0, x1, nx, np.linspace(0, W, ny + 1), bed)
    return sw.SWGrid(nodes, tris, depth, bnd), nodes, tris, depth, bnd


def dflowfm3(nodes, tris, depth, bnd_, bnd, params, *, s3=None, U0=None, **kw):
    """Build + run (initial state = the kernel's ``U0`` when given) → (model, info, cell results, kernel-like)."""
    ini = None
    if U0 is not None:
        ini = {'c': s3.primitive(U0)[2], 'eta': U0[0] + s3.g.zb}
    m = d3.build3d(nodes, tris, depth, bnd_, bnd, {'h_dry': 0.01, **params}, initial=ini, **kw)
    work = tempfile.mkdtemp(prefix='dfm3_hito_')
    try:
        info = s3m.run3d(m, work, nodes, tris, ds.run_case)
        cell = s3m.read_map3d(work, m, nodes, tris)
        info['balance'] = ds.read_balance(work)
    finally:
        if KEEP:
            print(f'   (caso en {work})')
        else:
            shutil.rmtree(work, ignore_errors=True)
    return m, info, cell, s3m.kernel_like(cell, m, nodes, tris, depth, params.get('h_dry', 0.01))


def walls(bnd_):
    return {k: {'kind': 'wall', 'label': k} for k in bnd_}


def fit(tt, aa, w):
    best = None
    for om in np.linspace(0.7 * w, 1.3 * w, 6001):
        M = np.column_stack([np.cos(om * tt), np.sin(om * tt)])
        co = np.linalg.lstsq(M, aa, rcond=None)[0]
        res = float(np.sum((M @ co - aa) ** 2))
        if best is None or res < best[0]:
            best = (res, om, float(np.hypot(*co)))
    return best


def local(check, quick, cases=None):
    t_all = time.time()
    want = (lambda k: cases is None or k in cases)
    if want(1):
        print('1. Error de gradiente de presión (monte submarino, reposo estratificado, UNESCO)')
        W = 20000.0
        bed = lambda x, y: 100 - 50 * np.exp(-((x - W / 2) ** 2 + (y - W / 2) ** 2) / 4000.0 ** 2)   # noqa: E731
        g, nodes, tris, depth, bnd_ = tri(0, W, 20, W, bed)
        Tp = lambda d: 10 + 8 * np.exp(-d / 30.0)                                                  # noqa: E731
        L = 10
        p = {'layers': L, 'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5, 'bottom_drag': False, 'eos': UNESCO,
             'temperature': Tp, 'salinity': 35.0}
        s3 = sw3d.Stratified3D(g, p, {})
        U0 = s3.initial_state(0.0)
        t0 = time.time()
        r = sw3d.solve(g, p, {}, t_end=6 * 3600, n_output=2, U0=U0.copy())
        vk = float(np.hypot(*r['solver'].primitive(r['snaps'][-1][1])[:2]).max())
        tk = time.time() - t0
        m, info, cell, _ = dflowfm3(nodes, tris, depth, bnd_, walls(bnd_),
                                    {'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5, 'bottom_drag': False,
                                     'eos': UNESCO}, s3=s3, U0=U0, t_end=6 * 3600, n_out=2, eta0=0.0, layers=L,
                                    active={'T': 10.0, 'S': 35.0})
        vd = float(np.hypot(cell['lay']['u'][-1], cell['lay']['v'][-1]).max())
        print(f'   {len(tris)} celdas × {L} capas; kernel {tk:.0f} s, D-Flow FM {info["wall_s"]:.1f} s '
              f'({info["n_steps"]} pasos)')
        check(vk < 1e-3 and vd < 0.05,
              f'|u| espuria tras 6 h: kernel {vk * 1000:.3f} mm/s (ρ_ref(z)), D-Flow FM {vd * 1000:.2f} mm/s '
              '(σ con su gradiente de presión baroclínico propio)')

    if want(2):
        print('2. Seiche interno (estratificación de temperatura, cuenca cerrada, modo 1 hidrostático)')
        Lx, Hs, N = 1000.0, 20.0, 0.02
        nx, L = (12, 6) if quick else (25, 10)
        g, nodes, tris, depth, bnd_ = tri(0, Lx, nx, Lx / nx * math.sqrt(3), lambda x, y: Hs + 0 * x, rows=2)
        eos = make_eos(UNESCO, 1025.0)
        al = float(-(eos(10.5, 0.0) - eos(9.5, 0.0)) / 1025.0)          # thermal expansion at 10 °C, S 0
        dT = N ** 2 / (G * al)
        p = {'layers': L, 'closure': 'constant', 'nu_v': 1e-6, 'kappa_v': 1e-6, 'bottom_drag': False, 'rho': 1025.0,
             'eos': UNESCO, 'temperature': 10.0}
        s3 = sw3d.Stratified3D(g, p, {})
        U = s3.initial_state(0.0)
        zp = s3.sc[:, None] * Hs
        basis = np.cos(math.pi * g.cen[:, 0] / Lx)[None] * np.sin(math.pi * zp / Hs)
        bg = 10 + dT * (zp - Hs / 2)
        U[1 + 2 * L:] = s3.frac[:, None] * U[0][None] * (bg + 0.2 * basis)
        rho_bg = eos(bg[:, :1], 0.0)[:, 0]
        Ne = math.sqrt(G / 1025.0 * (rho_bg[0] - rho_bg[-1]) / (zp[-1, 0] - zp[0, 0]))
        w = Ne * Hs / Lx
        t_end = 1.5 * 2 * math.pi / w
        r = sw3d.solve(g, p, {}, t_end=t_end, n_output=150, U0=U.copy())

        def amp(Tc):
            return float(np.sum((Tc - bg) * basis * g.area) / np.sum(basis ** 2 * g.area) / 0.2)
        ak = [amp(s3.primitive(Ux)[2][0]) for _, Ux in r['snaps']]
        tk = np.array([t for t, _ in r['snaps']])
        m, info, cell, _ = dflowfm3(nodes, tris, depth, bnd_, walls(bnd_),
                                    {'closure': 'constant', 'nu_v': 1e-6, 'kappa_v': 1e-6, 'bottom_drag': False,
                                     'eos': UNESCO, 'rho': 1025.0}, s3=s3, U0=U, t_end=t_end, n_out=150, eta0=0.0,
                                    layers=L, active={'T': 10.0})
        ad = [amp(Tc) for Tc in cell['lay']['T']]
        bk, bd = fit(tk, np.array(ak), w), fit(np.asarray(cell['times']), np.array(ad), w)
        check(abs(bk[1] / w - 1) < 0.07 and abs(bd[1] / bk[1] - 1) < 0.03 and bd[2] > 0.8,
              f'{len(tris)} celdas × {L} capas, N {Ne:.4f} 1/s, 1.5 periodos: ω/(NH/L) kernel {bk[1] / w:.4f} '
              f'(amplitud {bk[2]:.3f}), D-Flow FM {bd[1] / w:.4f} (amplitud {bd[2]:.3f}; {info["n_steps"]} pasos, '
              f'{info["wall_s"]:.1f} s)')

    if want(3):
        print('3. Intercambio por compuerta (lock exchange, salinidad)')
        Lx, Hl = 3000.0, 20.0
        nx, L = (50, 10) if quick else (100, 20)
        eos = make_eos(UNESCO, 1025.0)
        be = float((eos(10.0, 1.0) - eos(10.0, 0.0)) / 1025.0)
        dS = 1.0 / (1025.0 * be)                                         # Δρ ≈ 1 kg/m³
        g, nodes, tris, depth, bnd_ = tri(0, Lx, nx, Lx / nx * math.sqrt(3), lambda x, y: Hl + 0 * x, rows=2)
        p = {'layers': L, 'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5, 'bottom_drag': False, 'rho': 1025.0,
             'eos': UNESCO, 'salinity': 0.0}
        s3 = sw3d.Stratified3D(g, p, {})
        U = s3.initial_state(0.0)
        U[1 + 2 * L:] = s3.frac[:, None] * U[0][None] * np.where(g.cen[:, 0] < Lx / 2, dS, 0.0)[None]
        drho = float(eos(10.0, dS) - eos(10.0, 0.0))
        gp = G * drho / 1025.0
        t_end = 1100 / (0.5 * math.sqrt(gp * Hl))
        n_out = 40
        r = sw3d.solve(g, p, {}, t_end=t_end, n_output=n_out, U0=U.copy())
        ker = series(g, s3, r, depth)
        row = g.cen[:, 1] < Lx / nx * math.sqrt(3) / 2                                          # lower row of triangles
        o = np.argsort(g.cen[row, 0])
        xc = g.cen[row, 0][o]

        def fronts(times, Sseq):
            out = []
            for tt, S in zip(times[1:], Sseq[1:]):
                out.append((tt, xc[np.flatnonzero(S[0][row][o] > dS / 2).max()],
                            xc[np.flatnonzero(S[-1][row][o] < dS / 2).min()]))
            return out
        fk = fronts([t for t, _ in r['snaps']], [s3.primitive(Ux)[2][0] for _, Ux in r['snaps']])
        m, info, cell, dk = dflowfm3(nodes, tris, depth, bnd_, walls(bnd_),
                                     {'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5, 'bottom_drag': False,
                                      'eos': UNESCO, 'rho': 1025.0}, s3=s3, U0=U, t_end=t_end, n_out=n_out,
                                     eta0=0.0, layers=L, active={'S': 0.0})
        fd = fronts(list(cell['times']), list(cell['lay']['S']))

        def froude(rows):
            a = np.array(rows)
            mm = a[:, 0] > 0.3 * t_end
            return (np.polyfit(a[mm, 0], a[mm, 1], 1)[0] / math.sqrt(gp * Hl),
                    -np.polyfit(a[mm, 0], a[mm, 2], 1)[0] / math.sqrt(gp * Hl))
        frk, frd = froude(fk), froude(fd)
        con = contrast3d(nodes, tris, dk, ker, 0.01, {'layers': L, 'ns': 0})
        lay = {x['key']: x for x in con['layers']}
        # Both codes inside the physical band, code ↔ code within 15 %: the kernel's own front speed moves 7 % with the
        # mesh (0.427 on the TELEMAC hito's strip, 0.459 here); D-Flow FM's surface front is the slowest (0.404).
        check(all(0.36 < f_ < 0.52 for f_ in (*frk, *frd)) and all(abs(a_ / b_ - 1) < 0.15 for a_, b_ in zip(frd, frk)),
              f'Δρ {drho:.3f} kg/m³, {len(tris)} celdas × {L} capas: Fr fondo / superficie kernel {frk[0]:.3f} / '
              f'{frk[1]:.3f}, D-Flow FM {frd[0]:.3f} / {frd[1]:.3f} (Benjamin 0.5; experimentos 0.43–0.48); S fondo '
              f'kernel ↔ D-Flow FM RMS {lay["S_b"]["rel_rms"]:.1e} / máx {lay["S_b"]["rel_max"]:.1e} del rango '
              f'({info["wall_s"]:.0f} s, {info["n_steps"]} pasos)')

    if want(4):
        print('4. Estuario: marea M2 a 35 psu, río dulce en la cabecera, mezcla vertical constante, fondo de Manning')
        from app.geodata.forcing import period_s
        nx = 40 if quick else 60
        L = 6
        g, nodes, tris, depth, bnd_ = tri(0, 6000, nx, 600, lambda x, y: 10.0 - 6.0 * x / 6000.0)
        T6 = period_s('M2')
        sig = sw.make_signal({'constituents': [{'name': 'M2', 'amplitude': 1.0, 'phase': 0}], 'ramp': 3600.0})
        Q = 20.0
        bnd3 = {'x0': {'kind': 'tide', 'signal': sig, 'label': 'mar', 'c_in': [35.0]},
                'x1': {'kind': 'river', 'signal': lambda t: Q * min(1.0, t / 3600.0), 'label': 'río', 'c_in': [0.0]},
                'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
        mix = {'closure': 'constant', 'nu_v': 1e-3, 'kappa_v': 1e-4}
        p = {'layers': L, **mix, 'manning': 0.025, 'h_dry': 0.01, 'eos': UNESCO, 'salinity': 30.0, 'coriolis_f': 0.0}
        s3 = sw3d.Stratified3D(g, p, bnd3)
        U0 = s3.initial_state(0.0)
        t0 = time.time()
        r = sw3d.solve(g, p, bnd3, t_end=T6, eta0=0.0, n_output=12, U0=U0.copy())
        ker = series(g, r['solver'], r, depth)
        tk = time.time() - t0
        m, info, cell, dk = dflowfm3(nodes, tris, depth, bnd_, bnd3, {**mix, 'manning': 0.025, 'eos': UNESCO},
                                     s3=s3, U0=U0, t_end=T6, n_out=12, eta0=0.0, layers=L, active={'S': 30.0})
        con = contrast3d(nodes, tris, dk, ker, 0.05, {'layers': L, 'ns': 0})
        lay = {x['key']: x for x in con['layers']}
        print(f'   {len(tris)} celdas × {L} capas; kernel {tk:.0f} s, D-Flow FM {info["wall_s"]:.0f} s '
              f'({info["n_steps"]} pasos); contornos {[(lb["name"], lb["kind"]) for lb in m["liquid"]]}')
        for n in m['notes']:
            print(f'   nota: {n}')
        for x in con['layers']:
            print(f'   {x["label"]}: |Δ| máx {x["max_abs"]:.3g} {x["unit"]} ({x["rel_max"]:.1e} de la escala '
                  f'{x["scale"]:.3g}), RMS {x["rel_rms"]:.1e}')
        wb = info['balance']
        vol_err = abs(wb.get('volume_error_m3', float('nan'))) / max(wb.get('total_volume_m3', 1.0), 1.0)
        # ū is informative (as in the TELEMAC-3D hito): the flow is dominated by the start-up seiche and the lateral
        # eddies of the seaward 1.5 km (35 psu entering a 30 psu basin), which each code damps / places differently;
        # the kernel's section flux = its volume change (checked), D-Flow FM's ū = the tidal-prism estimate.
        check(con['eta']['rel_rms'] < 0.05 and lay['S_b']['rel_rms'] < 0.2 and vol_err < 1e-8,
              f'η RMS {con["eta"]["rel_rms"]:.1e} / máx {con["eta"]["rel_max"]:.1e} del rango; ū RMS '
              f'{con["speed"]["rel_rms"]:.1e}; S fondo RMS {lay["S_b"]["rel_rms"]:.1e}, superficie '
              f'{lay["S_s"]["rel_rms"]:.1e}; Δρ RMS {lay["strat"]["rel_rms"]:.1e}; balance de agua de D-Flow FM '
              f'{vol_err:.1e} del volumen; balance de sal del kernel {r["tracers"][0]["balance_error"]:.1e}')

    if want(5):
        print('5. Vertidos en el fondo, en la superficie y en toda la columna (masa = Q c t, reparto vertical)')
        Lb, Wb, Hb, L = 2000.0, 1000.0, 10.0, 5
        g, nodes, tris, depth, bnd_ = tri(0, Lb, 16, Wb, lambda x, y: Hb + 0 * x)
        Q, cv, T5 = 1.0, 100.0, 3600.0
        rel = ('bottom', 'surface', 'column')
        pts = [(500.0, 500.0), (1000.0, 500.0), (1500.0, 500.0)]
        trs = [{'name': f'c_{x}', 'unit': 'mg/L', 'D': 1.0} for x in rel]
        srcs = [{'xy': list(xy), 'Q': Q, 'mass': [Q * cv if j == i else 0.0 for j in range(3)],
                 'sigma': sw3d_sigma(rel[i]), 'label': rel[i]} for i, xy in enumerate(pts)]
        p = {'layers': L, 'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-6, 'manning': 0.025, 'eos': UNESCO,
             'tracers': trs, 'sources': srcs, 'D_h': 1.0}
        r = sw3d.solve(g, p, {}, t_end=T5, n_output=4)
        s3 = r['solver']
        ck = s3.primitive(r['snaps'][-1][1])[2]
        Hk = r['snaps'][-1][1][0]
        outf = [{'xy': list(xy), 'Q': Q, 'c': [cv if j == i else 0.0 for j in range(3)], 'release': rel[i],
                 'label': rel[i]} for i, xy in enumerate(pts)]
        m, info, cell, _ = dflowfm3(nodes, tris, depth, bnd_, walls(bnd_),
                                    {'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-6, 'manning': 0.025,
                                     'eos': UNESCO}, t_end=T5, n_out=4, eta0=0.0, layers=L, active={},
                                    tracers=trs, outfalls=outf)
        cells = g.locate(np.array(pts))
        rows = []
        ok = True
        for i, nm in enumerate(rel):
            mk = float(np.sum(g.area * Hk * ck[i].mean(0)))
            md = float(np.sum(g.area * cell['H'][-1] * cell['lay'][f'c{i}'][-1].mean(0)))
            exact = Q * cv * T5
            e = int(cells[i])
            prof_k = ck[i][:, e] / max(ck[i][:, e].max(), 1e-30)
            prof_d = cell['lay'][f'c{i}'][-1][:, e] / max(cell['lay'][f'c{i}'][-1][:, e].max(), 1e-30)
            ok &= abs(mk / exact - 1) < 1e-6 and abs(md / exact - 1) < 2e-3 and \
                int(np.argmax(prof_k)) == int(np.argmax(prof_d))
            rows.append(f'{nm}: masa kernel {mk / exact - 1:+.1e}, D-Flow FM {md / exact - 1:+.1e}; columna de la '
                        f'celda (fondo → superficie, /máx) kernel {np.round(prof_k, 2).tolist()}, D-Flow FM '
                        f'{np.round(prof_d, 2).tolist()}')
        for x in rows:
            print(f'   {x}')
        check(ok, f'{len(tris)} celdas × {L} capas, Q {Q} m³/s × {T5 / 3600:.0f} h: masa = Q c t en ambos y el máximo '
                  f'en la misma capa ({info["wall_s"]:.1f} s)')

    if want(6):
        print('6. Rechazados')
        out = []
        base = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water', 'layers': 4, 'salinity': 35.0}}
        cases = {'ecuación de estado lineal': {**base, 'material': {**base['material'], 'eos': 'linear'}},
                 'cierre desconocido': {**base, 'material': {**base['material'], 'closure': 'mellor_yamada'}},
                 'D_h ≠ D de la especie': {**base, 'material': {
                     **base['material'], 'D_h': 1.0, 'tracers': [{'name': 'x', 'D': 2.0}]}}}
        for k_, spec in cases.items():
            try:
                ds.check(spec)
                out.append(f'{k_} ✗')
            except ds.DflowfmError:
                out.append(f'{k_} ✓')
        ds.check(base)
        nodes, tris, depth, bnd_ = sw.tri_grid(0, 100, 4, np.linspace(0, 50, 3), lambda x, y: 2 + 0 * x)
        bnd = walls(bnd_)
        bnd['x0'] = {'kind': 'tide', 'signal': lambda t: 0.0, 'label': 'mar', 'c_in': [None]}
        try:
            d3.build3d(nodes, tris, depth, bnd_, bnd, {}, t_end=10.0, n_out=1, eta0=0.0, layers=3,
                       active={'S': [[0, 30], [2, 35]]})
            out.append('entrada sin S ✗')
        except dc.ModelError:
            out.append('entrada sin S ✓')
        check(all(o.endswith('✓') for o in out), 'rechazados: ' + ', '.join(out))
    print(f'   ({time.time() - t_all:.0f} s)')


def sw3d_sigma(rel):
    from app.design.services.fem.sw3d_run import RELEASE_SIGMA
    return RELEASE_SIGMA[rel]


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
    print('9. Servidor: bahía estratificada (6 capas σ: marea 12 °C / 35 psu, vertido caliente y dulce en el fondo con '
          'E. coli, viento, k-ε) → kernel → «Contrastar con D-Flow FM»')

    def wait(rid, limit=3600):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    def up(data, fn, kind):
        r = c.post(A, data={'file': (io.BytesIO(data), fn), 'kind': kind}, content_type='multipart/form-data')
        assert r.status_code in (200, 201), r.get_json()
        ds_ = r.get_json()['dataset']
        if r.status_code == 201:
            made.append(ds_['id'])
        return ds_
    try:
        land = up(S.shapefile_zip_land(), 'costa_hito_dfm3.zip', 'coastline')
        bat = up(S.geotiff_bathy(), 'gebco_hito_dfm3.tif', 'bathymetry')
        tid = up(S.tide_harmonics_csv(), 'marea_hito_dfm3.csv', 'forcing')
        dom = {'shape': 'domain_2d', 'domain': S.DOMAIN, 'segments': ['open', 'coast', 'coast', 'open'],
               'segment_labels': ['Mar abierto oeste', None, 'Costa norte', 'Mar abierto sur'],
               'mesh': {'h_min': 300, 'h_max': 1500, 'wavelength_points': 300, 'growth': 0.25},
               'points': [{**S.POINT, 'size': 300}], 'land_datasets': [land['id']], 'bathymetry_datasets': [bat['id']]}
        gid = c.post(f'{Gr}/', json={'name': 'HITO 10.8 D-Flow FM · bahía estratificada', 'tier': 1}).get_json()['id']
        graphs.append(gid)

        def add(t, label, props):
            r = c.post(f'{Gr}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Bahía', dom)
        mat = add('MATERIAL', 'Agua de mar estratificada', {
            'model_type': 'shallow_water', 'manning_n': 0.025, 't_end': 3, 'time_unit': 'h', 'n_output': 6,
            'vertical_layers': 6, 'closure': 'k_epsilon', 'eos': 'unesco', 'T_surface': 12, 'T_bottom': 12,
            'S_surface': 35, 'S_bottom': 35, 'D_h': 2,
            'probes': [{'label': 'Emisario', 'lon': S.POINT['lon'], 'lat': S.POINT['lat']}],
            'species': [{'name': 'E. coli', 'unit': 'UFC/100 mL', 'decay': 24, 'decay_unit': 'T90_h', 'D': 2}]})
        bc = add('BC', 'Marea', {'bc_type': 'tide', 'forcing_dataset': tid['id'], 'ramp_h': 1,
                                 'temperature': 12, 'salinity': 35})
        ld = add('LOAD', 'Emisario caliente', {'load_type': 'outfall', 'lon': S.POINT['lon'], 'lat': S.POINT['lat'],
                                               'discharge': 2, 'unit': 'm3/s', 'temperature': 25, 'salinity': 0,
                                               'release': 'bottom', 'concentrations': {'E. coli': 1e6}})
        wd = add('LOAD', 'Viento', {'load_type': 'wind', 'speed': 8, 'direction': 250})
        for s_, kind in ((mat, 'CONSTRAINS_MATERIAL'), (bc, 'CONSTRAINS_BC'), (ld, 'APPLIED_TO'), (wd, 'APPLIED_TO')):
            assert c.post(f'{Gr}/{gid}/edges', json={'source_id': s_, 'target_id': geo,
                                                     'edge_type': kind}).status_code == 201
        r = c.post(f'{V}/{gid}/run', json={})
        check(r.status_code in (200, 202), f'lanzar run: {r.status_code} {r.get_data(as_text=True)[:200]}')
        rid = r.get_json()['run_id']
        t1 = time.time()
        st = wait(rid)
        check(st == 'done', f'run del kernel por la cola: {st} ({time.time() - t1:.0f} s)')
        if st != 'done':
            return
        lst = c.get(f'{V}/runs', query_string={'graph_id': gid}).get_json()
        rows = lst.get('runs', lst) if isinstance(lst, dict) else lst
        me = next((x for x in rows if x['run_id'] == rid), {})
        r = c.post(f'{V}/{rid}/dflowfm', json={})
        check(r.status_code == 202 and me.get('sw_layers') == 6, f'POST /dflowfm → {r.status_code} '
              f'(sw_layers {me.get("sw_layers")}) {r.get_data(as_text=True)[:200] if r.status_code != 202 else ""}')
        if r.status_code != 202:
            return
        did = r.get_json()['run_id']
        t1 = time.time()
        st = wait(did)
        res = c.get(f'{V}/{did}/results').get_json()
        s = res.get('summary') or {}
        check(st == 'done', f'D-Flow FM por la cola: {st} {res.get("error_message") or ""} ({time.time() - t1:.0f} s)')
        if st != 'done':
            return
        d, k = s['dflowfm'], s.get('contrast') or {}
        print(f'   D-Flow FM {d["version"]}: {d["elements"]} celdas × {d["layers"]} capas, {d["n_steps"]} pasos (Δt '
              f'medio {d["dt_mean_s"] or 0:.1f} s), {d["wall_s"]:.1f} s; trazadores {d["tracers"]}; contornos '
              f'{[(lb["name"], lb["kind"]) for lb in d["liquid"]]}')
        for n in d['notes']:
            print(f'   nota: {n}')
        for x in k.get('layers', []):
            print(f'   {x["label"]}: |Δ| máx {x["max_abs"]:.3g} {x["unit"]} ({x["rel_max"]:.1e} de {x["scale"]:.3g}), '
                  f'RMS {x["rel_rms"]:.1e}')
        lay = {x['key']: x for x in k.get('layers', [])}
        wb = d.get('water_balance') or {}
        check(k.get('eta', {}).get('rel_rms', 1) < 0.05 and lay.get('T_s', {}).get('rel_rms', 1) < 0.3
              and wb.get('volume_error_m3') is not None
              and abs(wb['volume_error_m3']) < 1e-6 * max(wb.get('boundary_in_m3', 1.0), 1.0),
              f'η máx {k["eta"]["rel_max"]:.1e} / RMS {k["eta"]["rel_rms"]:.1e} del rango; ū RMS '
              f'{k["speed"]["rel_rms"]:.1e}; balance de agua de D-Flow FM {wb.get("volume_error_m3")} m³ '
              f'(entra {wb.get("boundary_in_m3", 0):.4g} m³)')
        cts = {x['key']: x for x in k.get('contents', [])}
        for x in k.get('contents', []):
            what = 'cambio del contenido' if x['kind'] == 'change' else 'masa final'
            print(f'   {x["name"]}: {what} Σ V c kernel {x["kernel"]:.6g} / D-Flow FM {x["dflowfm"]:.6g} '
                  f'({(x["rel"] or 0):+.2e})')
        ec = cts.get('c0') or {}
        check(ec.get('rel') is not None and abs(ec['rel']) < 0.05,
              f'masa de E. coli (todo el penacho) D-Flow FM vs kernel {(ec.get("rel") or 0):+.2e}')
        for p in k.get('profiles', []):
            print(f'   perfil {p["label"]} (t {p["t"] / 3600:.1f} h): '
                  + ', '.join(f'{q} máx |Δ| {p[q]["max_abs"]:.3g}' for q in ('u', 'v', 'T', 'S') if q in p))
        spk = c.get(f'{V}/{did}/surface', query_string={'step': 3})
        hdr = {}
        if spk.status_code == 200:
            hl = struct.unpack('<I', spk.data[:4])[0]
            hdr = json.loads(spk.data[4:4 + hl].decode())
        keys = [e['key'] for e in hdr.get('extra_fields') or []]
        check(spk.status_code == 200 and {'eta', 'speed_s', 'T_s', 'T_b', 'S_b', 'strat', 'dT_b', 'c0_b'} <= set(keys),
              f'superficie de Resultados del run D-Flow FM: paso {hdr.get("step")}, campos {keys}')
        rc = c.post(f'{V}/{did}/dflowfm', json={})
        check(rc.status_code == 422, f'D-Flow FM sobre un run D-Flow FM → {rc.status_code}')
    finally:
        for g_ in graphs:
            c.delete(f'{Gr}/{g_}', query_string={'cascade': 1})
        for i in made:
            c.delete(f'{A}/{i}')


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    a = argparse.ArgumentParser()
    a.add_argument('--no-server', action='store_true')
    a.add_argument('--server-only', action='store_true')
    a.add_argument('--quick', action='store_true')
    a.add_argument('--cases', help='local cases to run, e.g. 3,4')
    a = a.parse_args()
    fails = []

    def check(cond, msg):
        print(f"   {'✓' if cond else '✗'} {msg}", flush=True)
        if not cond:
            fails.append(msg)
    if not a.server_only:
        local(check, a.quick, set(map(int, a.cases.split(','))) if a.cases else None)
    if not a.no_server:
        server(check)
    print('HITO OK' if not fails else 'HITO FALLA')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    main()
