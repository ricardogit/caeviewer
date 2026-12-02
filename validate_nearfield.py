"""Hito FASE 10.4 (near field + Elder dispersion): outfall initial dilution by a buoyant-jet integral model coupled to
the far field (2-D shallow water / 3-D σ layers), and Elder shear dispersion of the 2-D tracers.

  1. Jet limits: pure jet b = b0 + 2α_j s (exact), pure plume = MTT top-hat power laws (Q ∝ z^(5/3), b = 6α_p z / 5)
  2. Stratified ambient: maximum rise with constant α = MTT (independent integration, 1.37 α^(−1/2) (B/N³)^(1/4));
     with the jet-plume entrainment law vs that value, scaling with B and N
  3. Crossflow: bent-over plume z = (3 / (2β²))^(1/3) F^(1/3) x^(2/3) / u (Briggs' 2/3 law, 1.6)
  4. Elder dispersion: steady plume of a continuous source in uniform flow vs the anisotropic K0 solution (D_L, D_T
     from kL H u*, kT H u*), mesh refinement; the same channel rotated 30° gives the same field (tensor rotation)
  5. 2-D coupling: outfall with near field in a current: the reported dilution = the stand-alone jet in the port
     cell's ambient, source spread over the plume's end, budgets round-off
  6. 3-D coupling: buoyant effluent at the bed of a stratified column: trapped at the stand-alone jet's neutral
     level, the tracer peaks in that layer (bottom release: in the bottom layer), budgets round-off
  Server: bay study (shapefile + GeoTIFF + harmonics) with an outfall with near field + Elder through the queue.

    python validate_nearfield.py [--no-server] [--server-only] [--server URL] [--quick]
"""
from __future__ import annotations

import argparse
import io
import math
import os
import sys
import time

import numpy as np
from scipy.integrate import solve_ivp
from scipy.special import k0e

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.design.services.fem import nearfield as nf                  # noqa: E402
from app.design.services.fem import shallow_water as sw              # noqa: E402
from app.design.services.fem import sw3d                             # noqa: E402

G = 9.81
LIN_T = staticmethod(lambda T, S: 1000.0 * (1 - 2e-4 * (np.asarray(T) - 10.0)))


def lin_t(T, S):
    return 1000.0 * (1 - 2e-4 * (np.asarray(T, float) - 10.0))


def lin_s(T, S):
    return 1000.0 * (1 + 7.6e-4 * (np.asarray(S, float) - 35.0))


def mtt_zmax(alpha, B, N):
    """Independent top-hat MTT integration (pure plume from a point source, constant α) → maximum rise."""
    def r(z, y):
        q, m, f = y
        return [2 * alpha * math.sqrt(m), f * q / m, -N * N * q]
    z0 = 1e-3
    beta = 6 * alpha / 5
    A = (3 * (B / math.pi) / (4 * beta ** 2)) ** (1 / 3)
    y0 = [beta ** 2 * z0 ** 2 * A * z0 ** (-1 / 3), beta ** 2 * z0 ** 2 * A ** 2 * z0 ** (-2 / 3), B / math.pi]
    ev = lambda z, y: y[1] - 1e-14 * y0[1] * 1e6                 # noqa: E731
    ev.terminal = True
    s = solve_ivp(r, (z0, 1e5), y0, events=ev, rtol=1e-11, atol=1e-18, max_step=0.5)
    return float(s.t[-1])


def jets(check):
    print('1. Chorro puro y penacho puro (perfiles top-hat)')
    Q0, d0 = 0.01, 0.1
    r = nf.jet(Q0, d0, depth=1000, eos=lin_t, ambient=nf.uniform_ambient(T=10), T0=10, S0=35, s_max=20)
    b_ex = d0 / 2 + 2 * nf.ALPHA_J * r['s']
    eb, es = r['b'] / b_ex - 1, r['dilution'] / (b_ex / (d0 / 2)) - 1
    r = nf.jet(1e-3, 0.2, depth=2000, eos=lin_t, ambient=nf.uniform_ambient(T=10), T0=30, S0=35, s_max=500)
    tr = r['trajectory']
    z = np.array([p['z'] for p in tr])
    Q = np.array([p['dilution'] for p in tr]) * 1e-3
    b = np.array([p['b'] for p in tr])
    F = G * (lin_t(10, 0) - lin_t(30, 0)) / lin_t(10, 0) * 1e-3
    beta = 6 * nf.ALPHA_P / 5
    A = (3 * F / (4 * math.pi * beta ** 2)) ** (1 / 3)
    i = z > 300
    p = np.polyfit(z[i], Q[i] ** 0.6, 1)
    ec = p[0] ** (5 / 3) / (math.pi * beta ** 2 * A) - 1
    edb = np.polyfit(z[i], b[i], 1)[0] / beta - 1
    check(max(abs(eb), abs(es)) < 1e-9 and max(abs(ec), abs(edb)) < 1e-5,
          f'chorro: b = b0 + 2α_j s {eb:.0e}, dilución b/b0 {es:.0e}; penacho: Q = π(6α_p/5)² A z^(5/3) {ec:.1e}, '
          f'db/dz = 6α_p/5 {edb:.1e} (origen virtual {-p[1] / p[0]:+.2f} m)')

    print('2. Penacho en un ambiente estratificado (N constante): altura máxima')
    N = 0.01
    dSdz = -N ** 2 / (G * 7.6e-4)
    rows = []
    for B in (0.01, 0.1):
        amb = lambda z_: (0.0, 0.0, 10.0, 35.0 + dSdz * z_)               # noqa: E731
        S0 = 35.0 - B / 1e-3 / G / 7.6e-4
        sc = (B / N ** 3) ** 0.25
        rc = nf.jet(1e-3, 0.3, depth=1e4, eos=lin_s, ambient=amb, T0=10, S0=S0, alpha_const=nf.ALPHA_P)
        rv = nf.jet(1e-3, 0.3, depth=1e4, eos=lin_s, ambient=amb, T0=10, S0=S0)
        rows.append((rc['z'] / mtt_zmax(nf.ALPHA_P, B, N) - 1, rv['z'] / sc, rv['z_neutral'] / sc, rv['reason']))
    lit = 1.37 / math.sqrt(nf.ALPHA_P)
    e_c = max(abs(r_[0]) for r_ in rows)
    check(e_c < 5e-3 and abs(rows[0][1] / lit - 1) < 0.06 and abs(rows[1][1] / rows[0][1] - 1) < 5e-3
          and rows[0][3] == 'trapped',
          f'α constante = MTT integrado aparte {e_c:.1e}; ley de entrada chorro-penacho: z_max = {rows[0][1]:.3f} '
          f'(B/N³)^¼ vs MTT 1.37 α_p^-½ = {lit:.3f} ({(rows[0][1] / lit - 1) * 100:+.1f} %: el arranque de chorro y la '
          f'transición), nivel neutro {rows[0][2]:.3f} ({rows[0][2] / rows[0][1]:.2f} z_max); B ×10 → '
          f'{(rows[1][1] / rows[0][1] - 1) * 100:+.2f} %')

    print('3. Penacho en corriente transversal: ley de 2/3 (Briggs)')
    ua = 0.5
    r = nf.jet(1e-3, 0.2, depth=1e4, eos=lin_t, ambient=nf.uniform_ambient(u=ua, T=10), T0=30, S0=35, s_max=3000)
    x = np.array([p['x'] for p in r['trajectory']])
    z = np.array([p['z'] for p in r['trajectory']])
    Fb = G * (lin_t(10, 0) - lin_t(30, 0)) / lin_t(10, 0) * 1e-3 / math.pi
    i = x > 200
    c = np.polyfit(x[i] ** (2 / 3), z[i], 1)[0] / (Fb ** (1 / 3) / ua)
    ex = (3 / (2 * nf.BETA_F ** 2)) ** (1 / 3)
    check(abs(c / ex - 1) < 2e-3, f'z = {c:.4f} F^⅓ x^⅔ / u vs (3/(2β²))^⅓ = {ex:.4f} (Briggs 1.6): '
                                  f'{(c / ex - 1) * 100:+.2f} %')


H0, U0V = 10.0, 0.5


def channel(nx, rot=0.0, Lx=20000.0, W=4000.0):
    nodes, tris, depth, bnd = sw.rect_grid(np.linspace(0, Lx, nx + 1), np.linspace(-W / 2, W / 2, nx // 5 + 1),
                                           lambda x, y: H0 + 0 * x)
    c, s = math.cos(rot), math.sin(rot)
    nodes = nodes.copy()
    x, y = nodes[:, 0].copy(), nodes[:, 1].copy()
    nodes[:, 0], nodes[:, 1] = c * x - s * y, s * x + c * y
    g = sw.SWGrid(nodes, tris, depth, {'in': bnd['x0'], 'out': bnd['x1']})
    bc = {'in': {'kind': 'river', 'signal': lambda t: U0V * H0 * W, 'c_in': [0.0]},
          'out': {'kind': 'level', 'signal': lambda t: 0.0}}
    return g, bc


def elder(check, quick):
    print('4. Dispersión de Elder: penacho estacionario de una fuente continua (solución K0 anisótropa)')
    n_, kL, kT = 0.03, 300.0, 60.0
    us = math.sqrt(sw.G) * n_ * U0V / H0 ** (1 / 6)
    DL, DT = kL * H0 * us, kT * H0 * us
    mdot, xs = 100.0, 4000.0
    res, fields = {}, {}
    for nx, rot in ((50, 0.0), (50, math.radians(30)), (100, 0.0))[: 2 if quick else 3]:
        g, bc = channel(nx, rot)
        c, s = math.cos(rot), math.sin(rot)
        x, y = c * g.cen[:, 0] + s * g.cen[:, 1], -s * g.cen[:, 0] + c * g.cen[:, 1]
        U0 = np.vstack([np.full(g.nc, H0), np.full(g.nc, H0 * U0V * c), np.full(g.nc, H0 * U0V * s), np.zeros(g.nc)])
        r = sw.solve(g, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0, 'tracers': [{'D': 0.0}],
                         'dispersion': {'model': 'elder', 'kL': kL, 'kT': kT, 'manning': n_},
                         'sources': [{'xy': [c * xs, s * xs], 'Q': 0.0, 'mass': [mdot]}]},
                     bc, t_end=30000.0, U0=U0, n_output=1)
        cc = r['snaps'][-1][1][3] / H0
        fields[(nx, rot)] = cc
        a = U0V / (2 * DL)
        rr = np.sqrt((x - xs) ** 2 + y ** 2 * DL / DT)
        ex = mdot / (2 * math.pi * H0 * math.sqrt(DL * DT)) * np.exp(a * (x - xs) - a * rr) * k0e(a * rr)
        row = []
        for xq in (5000, 10000):
            jc = (np.abs(x - xs - xq) < 150) & (np.abs(y) < 300)
            sel = np.abs(x - xs - xq) < 150
            w, we = cc[sel] * g.area[sel], ex[sel] * g.area[sel]
            row.append((cc[jc].mean() / ex[jc].mean() - 1, w.sum() / we.sum() - 1,
                        (np.sum(w * y[sel] ** 2) / w.sum()) / (np.sum(we * y[sel] ** 2) / we.sum()) - 1))
        res[(nx, rot)] = (row, r['tracers'][0]['balance_error'])
        print(f'   celda {20000 / nx:.0f} m, giro {math.degrees(rot):.0f}°: eje +5 km {row[0][0] * 100:+.2f} %, '
              f'+10 km {row[1][0] * 100:+.2f} %; varianza lateral {row[0][2] * 100:+.1f} / {row[1][2] * 100:+.1f} %; '
              f'masa en la sección {row[1][1] * 100:+.2f} %; balance {r["tracers"][0]["balance_error"]:.0e}')
    drot = float(np.abs(fields[(50, 0.0)] - fields[(50, math.radians(30))]).max() / fields[(50, 0.0)].max())
    r50 = res[(50, 0.0)][0]
    ok = drot < 1e-8 and abs(r50[1][1]) < 0.01 and res[(50, 0.0)][1] < 1e-12
    msg = (f'D_L {DL:.1f} / D_T {DT:.1f} m²/s (kL H u*, kT H u*); 400 m: eje a 10 km {r50[1][0] * 100:+.2f} %, varianza '
           f'lateral {r50[1][2] * 100:+.1f} %')
    if not quick:
        r100 = res[(100, 0.0)][0]
        ok = ok and abs(r100[1][0]) < abs(r50[1][0]) and abs(r100[1][2]) < abs(r50[1][2]) and abs(r100[1][0]) < 0.03
        msg += (f' → 200 m: {r100[1][0] * 100:+.2f} % / {r100[1][2] * 100:+.1f} % (difusión numérica lateral del '
                f'esquema)')
    check(ok, msg + f'; canal girado 30° = el mismo campo {drot:.0e}')


def coupling2d(check):
    print('5. Acoplamiento 2D: vertido con campo cercano en una corriente uniforme')
    g, bc = channel(50)
    U0 = np.vstack([np.full(g.nc, H0), np.full(g.nc, H0 * U0V), np.zeros(g.nc), np.zeros(g.nc)])
    cfg = {'diameter': 0.5, 'angle_deg': 0.0, 'azimuth_deg': 90.0, 'height': 1.0, 'update_s': 1800.0,
           'ambient_T': 15.0, 'ambient_S': 35.0, 'T0': 20.0, 'S0': 0.0}
    Q, c0 = 1.0, 1e6
    xy = [4000.0, 0.0]
    cell = int(g.locate([xy])[0])
    out = {}
    for use_nf in (False, True):
        src = nf.NearFieldSource(dict(cfg), cell, g.cen[cell], Q, sw3d.density_unesco, 'E') if use_nf else None
        r = sw.solve(g, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0, 'tracers': [{'D': 1.0}],
                         'sources': [{'cell': cell, 'Q': Q, 'mass': [Q * c0], 'nf': src}]},
                     bc, t_end=10800.0, U0=U0, n_output=1)
        Uf = r['snaps'][-1][1]
        out[use_nf] = (r, Uf, src)
    r, Uf, src = out[True]
    rs = nf.jet(Q, 0.5, depth=H0, eos=sw3d.density_unesco, ambient=nf.uniform_ambient(U0V, 0.0, 15.0, 35.0), T0=20.0,
                S0=0.0, angle_deg=0.0, azimuth_deg=90.0, height=1.0)
    h0 = src.history[0]
    sol = r['solver'].sources[0]
    tb = r['tracers'][0]
    cm0 = float((out[False][1][3] / out[False][1][0]).max())
    cm1 = float((Uf[3] / Uf[0]).max())
    end_cell = int(g.locate([g.cen[cell] + np.array([rs['x'], rs['y']])])[0])
    ce = c0 / h0['dilution']
    check(abs(h0['dilution'] / rs['dilution'] - 1) < 1e-6 and end_cell in sol['cells'].tolist()
          and tb['balance_error'] < 1e-12 and r['balance_error'] < 1e-12 and abs(cm1 / cm0 - 1) < 0.05,
          f'dilución {h0["dilution"]:.1f} (= chorro aislado {rs["dilution"]:.1f}, {h0["reason"]}, avance '
          f'{h0["offset_m"]:.0f} m, b {h0["b"]:.1f} m, {h0["travel_time_s"]:.0f} s): c al final del campo cercano '
          f'{ce:.3g} de {c0:.0e}, la celda de 400 m que contiene el final recibe la fuente; c máx lejano {cm1:.3g} '
          f'({(cm1 / cm0 - 1) * 100:+.1f} % vs el vertido puntual: el penacho cabe en una celda); balances '
          f'{tb["balance_error"]:.0e} / agua {r["balance_error"]:.0e}; {len(src.history)} actualizaciones')

    print('   … y en una malla fina (celdas de 10 m, 60 m de calado): el penacho ocupa varias celdas')
    nodes, tris, depth, bnd = sw.rect_grid(np.linspace(0, 400, 41), np.linspace(-100, 100, 21),
                                           lambda x, y: 60.0 + 0 * x)
    g2 = sw.SWGrid(nodes, tris, depth, {'in': bnd['x0'], 'out': bnd['x1']})
    bc2 = {'in': {'kind': 'river', 'signal': lambda t: 0.1 * 60 * 200, 'c_in': [0.0]},
           'out': {'kind': 'level', 'signal': lambda t: 0.0}}
    cell2 = int(g2.locate([[100.0, 0.0]])[0])
    cfg2 = dict(cfg, angle_deg=90.0, height=0.5, update_s=300.0)
    src2 = nf.NearFieldSource(cfg2, cell2, g2.cen[cell2], Q, sw3d.density_unesco, 'E')
    U02 = np.vstack([np.full(g2.nc, 60.0), np.full(g2.nc, 6.0), np.zeros(g2.nc), np.zeros(g2.nc)])
    r2 = sw.solve(g2, {'order': 2, 'manning': 0.0, 'coriolis_f': 0.0, 'tracers': [{'D': 0.1}],
                       'sources': [{'cell': cell2, 'Q': Q, 'mass': [Q * c0], 'nf': src2}]},
                  bc2, t_end=900.0, U0=U02, n_output=1)
    h2 = src2.history[-1]
    n2 = len(r2['solver'].sources[0]['cells'])
    check(n2 >= 3 and r2['tracers'][0]['balance_error'] < 1e-12,
          f'chorro vertical: {h2["reason"]}, dilución {h2["dilution"]:.0f}, b {h2["b"]:.1f} m, avance '
          f'{h2["offset_m"]:.0f} m → fuente repartida en {n2} celdas; balance {r2["tracers"][0]["balance_error"]:.0e}')


def coupling3d(check):
    print('6. Acoplamiento 3D: vertido boyante en el fondo de una columna estratificada (sin corriente)')
    L, Hd = 20, 40.0
    xs_ = np.linspace(0, 3000, 7)
    g = sw.SWGrid(*sw.rect_grid(xs_, xs_, lambda x, y: Hd + 0 * x)[:3], {})
    prof = [[0.0, 30.0], [Hd, 34.0]]                      # salinity 30 at the surface → 34 at the bed
    cell = int(g.locate([[1500.0, 1500.0]])[0])
    Q = 0.5
    cfg = {'diameter': 0.3, 'angle_deg': 90.0, 'azimuth_deg': 0.0, 'height': 0.0, 'update_s': 600.0,
           'T0': 15.0, 'S0': 20.0}
    out = {}
    for mode in ('bottom', 'nf'):
        src = nf.NearFieldSource(dict(cfg), cell, g.cen[cell], Q, sw3d.make_eos({'model': 'unesco'}, 1025.0), 'E') \
            if mode == 'nf' else None
        params = {'layers': L, 'closure': 'constant', 'nu_v': 1e-5, 'kappa_v': 1e-6, 'temperature': 15.0,
                  'salinity': prof, 'eos': {'model': 'unesco'}, 'tracers': [{'name': 'c', 'D': 0.0}],
                  'order': 1, 'manning': 0.0, 'coriolis_f': 0.0, 'bottom_drag': False,
                  'sources': [{'cell': cell, 'Q': Q, 'mass': [Q * 15.0, Q * 20.0, Q * 1.0], 'sigma': 0.0, 'nf': src}]}
        r = sw3d.solve(g, params, {}, t_end=1800.0, eta0=0.0, n_output=1)
        s3 = r['solver']
        U = r['snaps'][-1][1]
        _, _, c, _ = s3.primitive(U)
        out[mode] = (r, c[2][:, cell], src, s3)
    r, prof_c, src, s3 = out['nf']
    zc = s3.sc * Hd
    amb = nf.profile_ambient(zc, np.zeros(L), np.zeros(L), np.full(L, 15.0),
                             np.interp(Hd - zc, [0, Hd], [30.0, 34.0]))
    rs = nf.jet(Q, 0.3, depth=Hd, eos=sw3d.density_unesco, ambient=amb, T0=15.0, S0=20.0)
    h0 = src.history[0]
    kpk = int(np.argmax(prof_c))
    kb = int(np.argmax(out['bottom'][1]))
    lay = s3.sources[0]['w']
    bal = max(t['balance_error'] for t in r['tracers'])
    ok = (abs(h0['dilution'] / rs['dilution'] - 1) < 1e-3 and h0['reason'] == 'trapped' and
          abs(zc[kpk] - rs['z_layer']) <= Hd / L * 1.5 and kb == 0 and bal < 1e-12 and rs['z'] < Hd - 1)
    check(ok, f'atrapado a {rs["z_layer"]:.1f} m sobre el fondo (máx {rs["z"]:.1f} m, chorro aislado; en la columna '
              f'{h0["z"]:.1f} m), dilución {h0["dilution"]:.0f} (aislado {rs["dilution"]:.0f}); fuente en las capas '
              f'{np.flatnonzero(lay > 0).tolist()}; máximo del trazador en la capa a {zc[kpk]:.1f} m (liberación en el '
              f'fondo: capa a {zc[kb]:.1f} m); balances {bal:.0e}')


def local(check, quick):
    t0 = time.time()
    jets(check)
    elder(check, quick)
    coupling2d(check)
    coupling3d(check)
    print(f'   ({time.time() - t0:.0f} s)')


def server(check, base):
    import requests
    from app.geodata import synthetic as S
    A, Gr, Vs = f'{base}/api/geodata', f'{base}/api/design/graph', f'{base}/api/design/solver'
    made, gid = [], None

    def up(data, fn, kind):
        r = requests.post(A, files={'file': (fn, io.BytesIO(data))}, data={'kind': kind})
        check(r.status_code in (200, 201), f'subida {fn} ({kind}): {r.status_code}')
        ds = r.json()['dataset']
        if r.status_code == 201:
            made.append(ds['id'])
        return ds
    try:
        land = up(S.shapefile_zip_land(), 'costa_hito.zip', 'coastline')
        bat = up(S.geotiff_bathy(), 'gebco_hito.tif', 'bathymetry')
        tid = up(S.tide_harmonics_csv(), 'marea_hito.csv', 'forcing')
        dom = {'shape': 'domain_2d', 'domain': S.DOMAIN, 'segments': ['open', 'coast', 'coast', 'open'],
               'segment_labels': ['Mar abierto oeste', None, 'Costa norte', 'Mar abierto sur'],
               'mesh': {'h_min': 300, 'h_max': 1500, 'wavelength_points': 300, 'growth': 0.25},
               'points': [{**S.POINT, 'size': 300}],
               'land_datasets': [land['id']], 'bathymetry_datasets': [bat['id']]}
        gid = requests.post(f'{Gr}/', json={'name': 'HITO campo cercano + Elder', 'tier': 1,
                                             'description': 'validate_nearfield.py'}).json()['id']

        def add(t, label, props):
            r = requests.post(f'{Gr}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props,
                                                         'pos_x': 0, 'pos_y': 0})
            return r
        geo = add('GEOMETRY', 'Bahía', dom).json()['node_id']
        mat = add('MATERIAL', 'Agua de mar', {
            'model_type': 'shallow_water', 'manning_n': 0.025, 't_end': 3, 'time_unit': 'h', 'n_output': 6,
            'dispersion_model': 'elder',
            'species': [{'name': 'E. coli', 'unit': 'UFC/100 mL', 'decay': 24, 'decay_unit': 'T90_h', 'D': 0.1}]}
        ).json()['node_id']
        bc = add('BC', 'Marea', {'bc_type': 'tide', 'forcing_dataset': tid['id'], 'ramp_h': 1}).json()['node_id']
        bad = add('LOAD', 'Mal', {'load_type': 'outfall', 'lon': S.POINT['lon'], 'lat': S.POINT['lat'],
                                  'near_field': True, 'port_angle_deg': 120})
        check(bad.status_code == 422 and 'port_angle_deg' in [f.get('key') for f in bad.json().get('fields') or []],
              f'ángulo de boquilla 120° → {bad.status_code} en su campo')
        ld = add('LOAD', 'Emisario', {'load_type': 'outfall', 'lon': S.POINT['lon'], 'lat': S.POINT['lat'],
                                      'discharge': 1, 'unit': 'm3/s', 'concentrations': {'E. coli': 1e6},
                                      'near_field': True, 'port_diameter_mm': 400, 'port_angle_deg': 0,
                                      'port_azimuth_deg': 270, 'port_height_m': 1, 'nf_update_min': 20,
                                      'temperature': 18, 'salinity': 0}).json()['node_id']
        for s_, kind in ((mat, 'CONSTRAINS_MATERIAL'), (bc, 'CONSTRAINS_BC'), (ld, 'APPLIED_TO')):
            requests.post(f'{Gr}/{gid}/edges', json={'source_id': s_, 'target_id': geo, 'edge_type': kind})
        r = requests.post(f'{Vs}/{gid}/run', json={})
        check(r.status_code in (200, 202), f'lanzar run: {r.status_code} {r.text[:200]}')
        rid = r.json().get('run_id')
        t0, st = time.time(), {}
        while time.time() - t0 < 900:
            st = requests.get(f'{Vs}/{rid}/status').json()
            if st.get('status') in ('done', 'failed'):
                break
            time.sleep(1)
        check(st.get('status') == 'done', f"run en la cola: {st.get('status')} {st.get('error') or ''} "
                                          f"({time.time() - t0:.0f} s)")
        if st.get('status') != 'done':
            return
        d = ((requests.get(f'{Vs}/{rid}/results').json().get('summary') or {}).get('shallow_water')) or {}
        o = (d.get('outfalls') or [{}])[0]
        nfr = o.get('near_field') or {}
        ce = (nfr.get('c_end_min_dilution') or [{}])[0]
        check(nfr.get('updates', 0) >= 9 and nfr.get('dilution_min', 0) > 1 and d.get('tracer_balance_error', 1) < 1e-12
              and (d.get('dispersion') or {}).get('model') == 'elder',
              f"campo cercano: {nfr.get('updates')} actualizaciones, dilución {nfr.get('dilution_min', 0):.1f}…"
              f"{nfr.get('dilution_max', 0):.1f} ({nfr.get('reasons')}), E. coli al final del campo cercano "
              f"{ce.get('c_end', 0):.3g} de {ce.get('c0', 0):.3g}; Elder {d.get('dispersion')}; balance "
              f"{d.get('tracer_balance_error')}")
        tc = requests.post(f'{Vs}/{rid}/telemac', json={})
        check(tc.status_code == 422, f'contraste TELEMAC con campo cercano / Elder → {tc.status_code}')
    finally:
        if gid:
            requests.delete(f'{Gr}/{gid}', params={'cascade': 1})
        for i in made:
            requests.delete(f'{A}/{i}')


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--server', default='http://127.0.0.1:8080')
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--quick', action='store_true')
    args = ap.parse_args()
    fails = []

    def check(cond, msg):
        print(f"   {'✓' if cond else '✗'} {msg}", flush=True)
        if not cond:
            fails.append(msg)
    if not args.server_only:
        local(check, args.quick)
    if not args.no_server:
        print('Servidor', args.server)
        server(check, args.server.rstrip('/'))
    print('HITO OK' if not fails else f'HITO FALLA ({len(fails)})')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
