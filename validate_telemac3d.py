"""Hito FASE 10.8 — TELEMAC-3D as the contrast of the stratified σ-layer model (FASE 10.4, ``sw3d``).

Same cases as ``validate_sw3d.py`` where TELEMAC-3D can run them, each solved by both codes on the same nodes /
triangles with L layers (TELEMAC: L + 1 σ planes, hydrostatic):
  1. pressure-gradient error over a seamount (stratified rest, UNESCO / law 6): spurious |u| in both
  2. internal seiche (linear stratification, closed basin): ω = N H / L (hydrostatic mode 1)
  3. lock exchange: front Froude numbers (Benjamin 0.5; experiments 0.43–0.48) + kernel ↔ TELEMAC salinity
  4. closed estuary at 30 psu, M2 tide at 35 psu (salt intrusion), constant mixing, Manning bed: η, layer
     velocities, S surface / bottom, Δρ, salt budgets (a fresh river is left out: TELEMAC-3D 9.1 loses salt
     there, ~18 %, see CLAUDE.md)
  5. refusals (whole-column outfall, profile initial state, unknown closure, inflow without T / S)
  9. server (``--server-only`` / default): bay study with 6 σ layers (tide 12 °C / 35 psu, warm fresh outfall at
     the bed, wind) → kernel run → «Contrastar con TELEMAC-3D» through the job queue (worker + Docker image).

Usage: ``python validate_telemac3d.py [--no-server] [--server-only] [--quick]``.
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

from app.design.services.fem import shallow_water as sw
from app.design.services.fem import sw3d
from app.design.services.telemac import case as tc
from app.design.services.telemac import case3d as t3
from app.design.services.telemac import service as ts
from app.design.services.telemac import service3d as s3m

G = 9.81


def telemac3(nodes, tris, depth, boundary, bnd, params, **kw):
    m = t3.build3d(nodes, tris, depth, boundary, bnd, params, **kw)
    work = tempfile.mkdtemp(prefix='hito_t3d_')
    try:
        tc.write(m, work)
        info = ts.run_case(work, code='telemac3d')
        ts.check_liquid(m, info)
        tel = s3m.read_results3d(work, m)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return m, info, tel


def grid(xs, ys, bed):
    nodes, tris, depth, bnd = sw.rect_grid(xs, ys, bed)
    return sw.SWGrid(nodes, tris, depth, bnd), nodes, tris, depth, bnd


def kernel_nodal(g, s3, U, depth):
    """As ``sw3d_run.run.nodal``: area-weighted cell averages at the nodes."""
    u, v, c, wet = s3.primitive(U)
    wf = wet.astype(float)
    eta, den = g.node_average(U[0] + g.zb, wf)
    out = {'eta': np.where(den > 0, eta, -depth), 'H': g.node_average(U[0])[0]}
    um, vm = (s3.frac[:, None] * u).sum(0), (s3.frac[:, None] * v).sum(0)
    out.update({'u': g.node_average(um)[0], 'v': g.node_average(vm)[0], 'us': g.node_average(u[-1])[0],
                'vs': g.node_average(v[-1])[0], 'ub': g.node_average(u[0])[0], 'vb': g.node_average(v[0])[0]})

    def nav(x):
        val, d_ = g.node_average(x, wf)
        return np.where(d_ > 0, val, 0.0)
    for k in range(s3.nt):
        nm = s3.names[k] if k in (s3.iT, s3.iS) else f'c{k - (s3.iT is not None) - (s3.iS is not None)}'
        out[nm + '_s'] = nav(c[k, -1])
        out[nm + '_b'] = nav(c[k, 0])
    if s3.active:
        rho = s3.density(c)
        out['strat'] = nav(rho[0] - rho[-1])
    return out


def series(g, s3, r, depth):
    rows = [kernel_nodal(g, s3, U, depth) for _, U in r['snaps']]
    out = {k: np.stack([x[k] for x in rows]) for k in rows[0]}
    out['times'] = [float(t) for t, _ in r['snaps']]
    return out


def local(check, quick, cases=None):
    t_all = time.time()
    want = (lambda k: cases is None or k in cases)
    rr = 1000.0
    if want(1):
        print('1. Error de gradiente de presión (monte submarino, reposo estratificado, UNESCO / ley 6)')
        W = 20000.0
        xs = np.linspace(0, W, 21)
        bed = lambda x, y: 100 - 50 * np.exp(-((x - W / 2) ** 2 + (y - W / 2) ** 2) / 4000.0 ** 2)   # noqa: E731
        g, nodes, tris, depth, bnd_ = grid(xs, xs, bed)
        Tp = lambda d: 10 + 8 * np.exp(-d / 30.0)                                                  # noqa: E731
        L = 10
        p = {'layers': L, 'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5, 'bottom_drag': False,
             'eos': {'model': 'unesco'}, 'temperature': Tp, 'salinity': 35.0}
        t0 = time.time()
        r = sw3d.solve(g, p, {}, t_end=6 * 3600, n_output=2)
        vk = float(np.hypot(*r['solver'].primitive(r['snaps'][-1][1])[:2]).max())
        sig = np.linspace(0, 1, L + 1)
        Tn = Tp((1 - sig)[:, None] * depth[None, :])
        walls = {k: {'kind': 'wall', 'label': k} for k in bnd_}
        m, info, tel = telemac3(nodes, tris, depth, bnd_, walls, {'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5,
                                                                   'bottom_drag': False, 'eos': {'model': 'unesco'}},
                                t_end=6 * 3600, n_out=2, eta0=0.0, layers=L, active={'T': None, 'S': 35.0},
                                initial={'eta': np.zeros(len(nodes)), 'c': np.stack([Tn, np.full_like(Tn, 35.0)])})
        vt = float(np.hypot(tel['planes']['u'][-1], tel['planes']['v'][-1]).max())
        print(f'   kernel {time.time() - t0 - info["wall_s"]:.0f} s, TELEMAC-3D {info["wall_s"]:.1f} s ({m["n_steps"]} pasos)')
        check(vk < 1e-3 and vt < 0.05,
              f'|u| espuria tras 6 h: kernel {vk * 1000:.3f} mm/s (ρ_ref(z)), TELEMAC-3D {vt * 1000:.2f} mm/s '
              f'(σ sin corrección; notas: {"; ".join(m["notes"])[:90]}…)')

    if want(2):
        print('2. Seiche interno (estratificación lineal, cuenca cerrada, modo 1 hidrostático)')
        Lx, Hs, N, rr, al = 1000.0, 20.0, 0.02, 1000.0, 2e-4
        nx, L = (12, 6) if quick else (25, 10)
        g, nodes, tris, depth, bnd_ = grid(np.linspace(0, Lx, nx + 1), np.linspace(0, 2 * Lx / nx, 3),
                                           lambda x, y: Hs + 0 * x)
        eos = {'model': 'linear', 'alpha': al, 'beta': 0, 'T_ref': 10, 'rho_ref': rr}
        p = {'layers': L, 'closure': 'constant', 'nu_v': 0.0, 'kappa_v': 0.0, 'bottom_drag': False, 'rho': rr,
             'eos': eos, 'temperature': 10.0}
        s3 = sw3d.Stratified3D(g, p, {})
        U = s3.initial_state(0.0)
        zp = s3.sc[:, None] * Hs
        basis = np.cos(math.pi * g.cen[:, 0] / Lx)[None] * np.sin(math.pi * zp / Hs)
        dT = N ** 2 / (G * al)
        U[1 + 2 * L:] = s3.frac[:, None] * U[0][None] * (10 + dT * (zp - Hs / 2) + 0.2 * basis)
        w = N * Hs / Lx
        t_end = 1.5 * 2 * math.pi / w
        r = sw3d.solve(g, p, {}, t_end=t_end, n_output=150, U0=U)
        amp_k = [np.sum((s3.primitive(Ux)[2][0] - (10 + dT * (zp - Hs / 2))) * basis * g.area) /
                 np.sum(basis ** 2 * g.area) / 0.2 for _, Ux in r['snaps']]
        ts_k = np.array([t for t, _ in r['snaps']])
        zpl = np.linspace(0, 1, L + 1)[:, None] * Hs
        bpl = np.cos(math.pi * nodes[:, 0] / Lx)[None] * np.sin(math.pi * zpl / Hs)
        Tn = 10 + dT * (zpl - Hs / 2) + 0.2 * bpl
        walls = {k: {'kind': 'wall', 'label': k} for k in bnd_}
        m, info, tel = telemac3(nodes, tris, depth, bnd_, walls, {'closure': 'constant', 'nu_v': 1e-6, 'kappa_v': 1e-6,
                                                                   'bottom_drag': False, 'eos': eos, 'rho': rr},
                                t_end=t_end, n_out=150, eta0=0.0, layers=L, active={'T': 10.0},
                                initial={'eta': np.zeros(len(nodes)), 'c': Tn[None]}, settings={'dt': t_end / 1500})
        Ap = 0.5 * np.abs(np.cross(nodes[tris[:, 1]] - nodes[tris[:, 0]], nodes[tris[:, 2]] - nodes[tris[:, 0]]))
        wn = np.bincount(tris.ravel(), np.repeat(Ap / 3, 3), len(nodes))
        wz = np.full(L + 1, 1.0)
        wz[[0, -1]] = 0.5
        W_ = wz[:, None] * wn[None, :]
        bgn = 10 + dT * (zpl - Hs / 2)
        amp_t = [np.sum((T - bgn) * bpl * W_) / np.sum(bpl ** 2 * W_) / 0.2 for T in tel['planes']['TEMPERATURE']]
        ts_t = np.asarray(tel['times'])

        def fit(tt, aa):
            best = None
            for om in np.linspace(0.8 * w, 1.2 * w, 4001):
                M = np.column_stack([np.cos(om * tt), np.sin(om * tt)])
                co = np.linalg.lstsq(M, aa, rcond=None)[0]
                res = float(np.sum((M @ co - aa) ** 2))
                if best is None or res < best[0]:
                    best = (res, om, float(np.hypot(*co)))
            return best
        bk, bt = fit(ts_k, np.array(amp_k)), fit(ts_t, np.array(amp_t))
        check(abs(bk[1] / w - 1) < 0.07 and abs(bt[1] / bk[1] - 1) < 0.03 and bt[2] > 0.8,
              f'{nx} celdas × {L} capas, 1.5 periodos: ω/(NH/L) kernel {bk[1] / w:.4f} (amplitud {bk[2]:.3f}), '
              f'TELEMAC-3D {bt[1] / w:.4f} (amplitud {bt[2]:.3f}; {m["n_steps"]} pasos, {info["wall_s"]:.1f} s)')

    if want(3):
        print('3. Intercambio por compuerta (lock exchange)')
        Lx, Hl, be = 3000.0, 20.0, 7.6e-4
        nx, L = (50, 10) if quick else (100, 20)
        dS = 1.0 / (rr * be)
        g, nodes, tris, depth, bnd_ = grid(np.linspace(0, Lx, nx + 1), np.linspace(0, 2 * Lx / nx, 3),
                                           lambda x, y: Hl + 0 * x)
        eos = {'model': 'linear', 'alpha': 0, 'beta': be, 'S_ref': 0, 'rho_ref': rr}
        p = {'layers': L, 'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5, 'bottom_drag': False, 'rho': rr,
             'eos': eos, 'salinity': 0.0}
        s3 = sw3d.Stratified3D(g, p, {})
        U = s3.initial_state(0.0)
        U[1 + 2 * L:] = s3.frac[:, None] * U[0][None] * np.where(g.cen[:, 0] < Lx / 2, dS, 0.0)[None]
        gp = G / rr
        t_end = 1100 / (0.5 * math.sqrt(gp * Hl))
        n_out = 40
        r = sw3d.solve(g, p, {}, t_end=t_end, n_output=n_out, U0=U)
        ker = series(g, s3, r, depth)
        row = g.cen[:, 1] < Lx / nx
        o = np.argsort(g.cen[row, 0])
        xc = g.cen[row, 0][o]
        fk = []
        for tt, Ux in r['snaps'][1:]:
            cS = s3.primitive(Ux)[2][0]
            fk.append((tt, xc[np.flatnonzero(cS[0][row][o] > dS / 2).max()], xc[np.flatnonzero(cS[-1][row][o] < dS / 2).min()]))
        Sn = np.where(nodes[:, 0] < Lx / 2, dS, np.where(nodes[:, 0] == Lx / 2, dS / 2, 0.0))
        walls = {k: {'kind': 'wall', 'label': k} for k in bnd_}
        m, info, tel = telemac3(nodes, tris, depth, bnd_, walls, {'closure': 'constant', 'nu_v': 1e-4, 'kappa_v': 1e-5,
                                                                   'bottom_drag': False, 'eos': eos, 'rho': rr},
                                t_end=t_end, n_out=n_out, eta0=0.0, layers=L, active={'S': 0.0},
                                initial={'eta': np.zeros(len(nodes)), 'c': np.broadcast_to(Sn, (L + 1, len(nodes)))[None]})
        rown = nodes[:, 1] == 0
        on = np.argsort(nodes[rown, 0])
        xn = nodes[rown, 0][on]
        ft = []
        for tt, Sp in zip(tel['times'][1:], tel['lay']['SALINITY'][1:]):
            ft.append((tt, xn[np.flatnonzero(Sp[0][rown][on] > dS / 2).max()], xn[np.flatnonzero(Sp[-1][rown][on] < dS / 2).min()]))

        def froude(rows):
            a = np.array(rows)
            mm = a[:, 0] > 0.3 * t_end
            return (np.polyfit(a[mm, 0], a[mm, 1], 1)[0] / math.sqrt(gp * Hl),
                    -np.polyfit(a[mm, 0], a[mm, 2], 1)[0] / math.sqrt(gp * Hl))
        frk, frt = froude(fk), froude(ft)
        telk = s3m.kernel_like(tel, m)
        con = s3m.contrast3d(nodes, tris, telk, ker, 0.01, m)
        lay = {x['key']: x for x in con['layers']}
        check(0.36 < frk[0] < 0.52 and all(abs(a_ / b_ - 1) < 0.05 for a_, b_ in zip(frt, frk)),
              f'Δρ 1 kg/m³, {nx} celdas × {L} capas: Fr fondo / superficie kernel {frk[0]:.3f} / {frk[1]:.3f}, '
              f'TELEMAC-3D {frt[0]:.3f} / {frt[1]:.3f} (Benjamin 0.5; experimentos 0.43–0.48); S fondo kernel ↔ TELEMAC '
              f'RMS {lay["S_b"]["rel_rms"]:.1e} / máx {lay["S_b"]["rel_max"]:.1e} del rango ({info["wall_s"]:.0f} s; sal '
              f'perdida {info["tracer_lost"][0] if info["tracer_lost"] else float("nan"):.1e} psu·m³)')

    if want(4):
        print('4. Estuario cerrado (30 psu): intrusión salina por la marea M2 (35 psu), mezcla vertical constante, Manning')
        from app.geodata.forcing import period_s
        nx = 40 if quick else 60
        L = 6
        g, nodes, tris, depth, bnd_ = grid(np.linspace(0, 6000, nx + 1), np.linspace(0, 600, 7),
                                           lambda x, y: 10.0 - 6.0 * x / 6000.0)
        T6 = period_s('M2')
        sig = sw.make_signal({'constituents': [{'name': 'M2', 'amplitude': 1.0, 'phase': 0}], 'ramp': 3600.0})
        bnd3 = {'x0': {'kind': 'tide', 'signal': sig, 'label': 'mar', 'c_in': [35.0]},
                'x1': {'kind': 'wall', 'label': 'cabecera'},
                'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
        eos = {'model': 'linear', 'alpha': 0, 'beta': 7.6e-4, 'S_ref': 35.0}
        mix = {'closure': 'constant', 'nu_v': 1e-3, 'kappa_v': 1e-4}
        p = {'layers': L, **mix, 'manning': 0.025, 'h_dry': 0.01, 'eos': eos, 'salinity': 30.0, 'coriolis_f': 0.0}
        t0 = time.time()
        r = sw3d.solve(g, p, bnd3, t_end=T6, eta0=0.0, n_output=12)
        ker = series(g, r['solver'], r, depth)
        tk = time.time() - t0
        m, info, tel = telemac3(nodes, tris, depth, bnd_, bnd3, {**mix, 'manning': 0.025,
                                                                 'h_dry': 0.01, 'eos': eos, 'rho': 1025.0},
                                t_end=T6, n_out=12, eta0=0.0, layers=L, active={'S': 30.0})
        telk = s3m.kernel_like(tel, m)
        if os.environ.get('T3D_DUMP'):
            np.savez(os.environ['T3D_DUMP'], nodes=nodes, **{'k_' + k_: np.asarray(v) for k_, v in ker.items()},
                     **{'t_' + k_: np.asarray(v) for k_, v in telk.items()})
        con = s3m.contrast3d(nodes, tris, telk, ker, 0.05, m)
        lay = {x['key']: x for x in con['layers']}
        vol = info['volume_lost'] / info['volume_initial'] if info.get('volume_lost') is not None else float('nan')
        print(f'   kernel {tk:.0f} s, TELEMAC-3D {info["wall_s"]:.0f} s ({m["n_steps"]} pasos de {m["dt"]:.1f} s); '
              f'contornos {[(lb["number"], lb["kind"]) for lb in m["liquid"]]}')
        for x in con['layers']:
            print(f'   {x["label"]}: |Δ| máx {x["max_abs"]:.3g} {x["unit"]} ({x["rel_max"]:.1e} de la escala '
                  f'{x["scale"]:.3g}), RMS {x["rel_rms"]:.1e}')
        salt = (info['tracer_lost'] or [float('nan')])[0] / (30.0 * info['volume_initial'])
        print(f'   sal: kernel balance {r["tracers"][0]["balance_error"]:.1e}, TELEMAC-3D perdida {salt:.1e} del '
              f'contenido inicial')
        check(con['eta']['rel_rms'] < 0.05 and abs(vol) < 1e-8 and lay['S_b']['rel_rms'] < 0.2 and abs(salt) < 1e-2,
              f'η RMS {con["eta"]["rel_rms"]:.1e} / máx {con["eta"]["rel_max"]:.1e} del rango; ū RMS '
              f'{con["speed"]["rel_rms"]:.1e}; S fondo RMS {lay["S_b"]["rel_rms"]:.1e}, superficie '
              f'{lay["S_s"]["rel_rms"]:.1e}; Δρ RMS {lay["strat"]["rel_rms"]:.1e}; volumen perdido TELEMAC {vol:.1e}')

    if want(5):
        print('5. Rechazados')
        out = []
        base = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water', 'layers': 4}}
        cases = {'vertido en toda la columna': {**base, 'loads': [{'outfall': {'Q': 1.0, 'release': 'column'},
                                                                   'label': 'e'}]},
                 'perfil inicial de T': {**base, 'material': {**base['material'], 'temperature': [[0, 15], [20, 10]]}},
                 'cierre desconocido': {**base, 'material': {**base['material'], 'closure': 'mellor_yamada'}}}
        for k_, spec in cases.items():
            try:
                ts.check(spec)
                out.append(f'{k_} ✗')
            except ts.TelemacError:
                out.append(f'{k_} ✓')
        ts.check(base)
        nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, 100, 5), np.linspace(0, 50, 3), lambda x, y: 2 + 0 * x)
        bnd = {k: {'kind': 'wall', 'label': k} for k in bnd_}
        bnd['x0'] = {'kind': 'tide', 'signal': lambda t: 0.0, 'label': 'mar', 'c_in': [None]}
        try:
            t3.build3d(nodes, tris, depth, bnd_, bnd, {}, t_end=10.0, n_out=1, eta0=0.0, layers=3, active={'S': 35.0})
            out.append('entrada sin S ✗')
        except tc.ModelError:
            out.append('entrada sin S ✓')
        check(all(o.endswith('✓') for o in out), 'rechazados: ' + ', '.join(out))
    print(f'   ({time.time() - t_all:.0f} s)')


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
    print('9. Servidor: bahía estratificada (6 capas σ: marea 12 °C / 35 psu, vertido caliente y dulce en el fondo, '
          'viento) → kernel → «Contrastar con TELEMAC-3D»')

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
        ds = r.get_json()['dataset']
        if r.status_code == 201:
            made.append(ds['id'])
        return ds
    try:
        land = up(S.shapefile_zip_land(), 'costa_hito_t3d.zip', 'coastline')
        bat = up(S.geotiff_bathy(), 'gebco_hito_t3d.tif', 'bathymetry')
        tid = up(S.tide_harmonics_csv(), 'marea_hito_t3d.csv', 'forcing')
        dom = {'shape': 'domain_2d', 'domain': S.DOMAIN, 'segments': ['open', 'coast', 'coast', 'open'],
               'segment_labels': ['Mar abierto oeste', None, 'Costa norte', 'Mar abierto sur'],
               'mesh': {'h_min': 300, 'h_max': 1500, 'wavelength_points': 300, 'growth': 0.25},
               'points': [{**S.POINT, 'size': 300}], 'land_datasets': [land['id']], 'bathymetry_datasets': [bat['id']]}
        gid = c.post(f'{Gr}/', json={'name': 'HITO 10.8 TELEMAC-3D · bahía estratificada', 'tier': 1}).get_json()['id']
        graphs.append(gid)

        def add(t, label, props):
            r = c.post(f'{Gr}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Bahía', dom)
        mat = add('MATERIAL', 'Agua de mar estratificada', {
            'model_type': 'shallow_water', 'manning_n': 0.025, 't_end': 3, 'time_unit': 'h', 'n_output': 6,
            'vertical_layers': 6, 'closure': 'k_epsilon', 'eos': 'unesco', 'T_surface': 12, 'T_bottom': 12,
            'S_surface': 35, 'S_bottom': 35,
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
        r = c.post(f'{V}/{rid}/telemac', json={})
        check(r.status_code == 202 and me.get('sw_layers') == 6, f'POST /telemac → {r.status_code} '
              f'(sw_layers {me.get("sw_layers")}) {r.get_data(as_text=True)[:200] if r.status_code != 202 else ""}')
        if r.status_code != 202:
            return
        trun = r.get_json()['run_id']
        t1 = time.time()
        st = wait(trun)
        res = c.get(f'{V}/{trun}/results').get_json()
        s = res.get('summary') or {}
        check(st == 'done', f'TELEMAC-3D por la cola: {st} {res.get("error_message") or ""} ({time.time() - t1:.0f} s)')
        if st != 'done':
            return
        t, k = s['telemac'], s.get('contrast') or {}
        print(f'   TELEMAC-3D {t["version"]}: {t["nodes"]} nodos × {t["planes"]} planos, {t["n_steps"]} pasos de '
              f'{t["dt_s"]:.1f} s, {t["wall_s"]:.1f} s; trazadores {t["tracers"]}; contornos '
              f'{[(lb["number"], lb["kind"]) for lb in t["liquid"]]}')
        for n in t['notes']:
            print(f'   nota: {n}')
        for x in k.get('layers', []):
            print(f'   {x["label"]}: |Δ| máx {x["max_abs"]:.3g} {x["unit"]} ({x["rel_max"]:.1e} de {x["scale"]:.3g}), '
                  f'RMS {x["rel_rms"]:.1e}')
        lay = {x['key']: x for x in k.get('layers', [])}
        check(k.get('eta', {}).get('rel_rms', 1) < 0.05 and abs(t['volume_error'] or 1) < 1e-8
              and lay.get('T_s', {}).get('rel_rms', 1) < 0.3,
              f'η máx {k["eta"]["rel_max"]:.1e} / RMS {k["eta"]["rel_rms"]:.1e} del rango; ū RMS '
              f'{k["speed"]["rel_rms"]:.1e}; volumen perdido {t["volume_error"]:.1e}')
        for p in k.get('profiles', []):
            print(f'   perfil {p["label"]} (t {p["t"] / 3600:.1f} h): '
                  + ', '.join(f'{q} máx |Δ| {p[q]["max_abs"]:.3g}' for q in ('u', 'v', 'T', 'S') if q in p))
        spk = c.get(f'{V}/{trun}/surface', query_string={'step': 3})
        hdr = {}
        if spk.status_code == 200:
            hl = struct.unpack('<I', spk.data[:4])[0]
            hdr = json.loads(spk.data[4:4 + hl].decode())
        keys = [e['key'] for e in hdr.get('extra_fields') or []]
        check(spk.status_code == 200 and {'eta', 'speed_s', 'T_s', 'T_b', 'S_b', 'strat', 'dT_b'} <= set(keys),
              f'superficie de Resultados del run TELEMAC-3D: paso {hdr.get("step")}, campos {keys}')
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
