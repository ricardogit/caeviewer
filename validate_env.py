"""Hito FASE 10.7 / 10.10: environmental integration — outfall scenario ROM, exceedance probability, field data,
calibration, GIS export — and the end-to-end marine case (bay, M2 tide, outfall with bacterial T90 → probability map of
exceeding the bathing threshold, contrast with TELEMAC on the same mesh).

    python validate_env.py [--no-server] [--server-only] [--cases 1,2]

Local (DB-free, estuary 4 × 1 km, M2 tide + river + wind, E. coli outfall switched off at 2 h):
1. superposition: ROM = full run with another discharge (round-off at order 1; the MUSCL limiter at order 2), other
   candidate position (the outfall water stays at the nominal position);
2. T90 between the ROM's λ nodes (geometric interpolation) vs full runs, 2 / 3 / 5 nodes;
3. Monte Carlo vs the exact exceedance probability (max_t c is monotone in c and in T90 → exact P by bisection on the
   ROM's own responses): lognormal concentration, uniform T90, a beach point (Wilson interval);
4. field data: T90 recovered from noisy samples of a full run at T90 off the nodes; Manning n from tide gauge /
   current meter readings by golden-section reruns.
Server (app in process + job worker): 5. synthetic bay (shapefile coast + GeoTIFF bathymetry + harmonics) with an
E. coli outfall (threshold 100 UFC/100 mL, T90 24 h), salinity, wind → kernel run → scenario ROM (two winds, candidate
position, T90 12–48 h) = the study's run → Monte Carlo → P(beach) + map → GeoTIFF / NetCDF / KMZ → field data
(correlation, T90 calibration written to the study) → TELEMAC-2D contrast on the same mesh.
"""
from __future__ import annotations

import argparse
import copy
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np                                                    # noqa: E402

from app.design.services.env import field_data as fd                 # noqa: E402
from app.design.services.env import scenarios as sc                  # noqa: E402
from app.design.services.fem import shallow_water as sw              # noqa: E402

LN10 = math.log(10.0)


# ── local estuary (same as tests/test_env_scenarios.py) ───────────────────────

def estuary(order=2):
    from app.geodata import service
    from app.geodata.crs import LocalFrame
    from app.geodata.mesh2d import Mesh2D
    nodes, tris, depth, bnd = sw.rect_grid(np.linspace(0, 4000, 21), np.linspace(0, 1000, 6),
                                           lambda x, y: 4.0 - 6.0 * x / 4000.0)
    b = {'edge0': bnd['x0'], 'edge2': bnd['x1'], 'coast': np.vstack([bnd['y0'], bnd['y1']])}
    info = [{'id': 'edge0', 'kind': 'open', 'label': 'Mar', 'length_m': 1000.0},
            {'id': 'edge2', 'kind': 'river', 'label': 'Río', 'length_m': 1000.0},
            {'id': 'coast', 'kind': 'coast', 'label': 'Costa', 'length_m': 8000.0}]
    mesh = Mesh2D(nodes, tris, depth, LocalFrame(32630, (440000.0, 4800000.0)), b, info, np.full(len(tris), -1),
                  [], {'has_bathymetry': True}, 'k')
    service.get_or_build_mesh = lambda spec, progress=None: (mesh, True)
    lon, lat = mesh.frame.to_lonlat([1000.0, 1600.0, 600.0], [500.0, 300.0, 500.0])
    spec = {'mesh_source': 'domain_2d', 'domain_2d': {}, 'physics': ['shallow_water'],
            'material': {'type': 'shallow_water', 'manning': 0.025, 'coriolis': True, 'h_dry': 0.01, 'order': order,
                         'tracers': [{'name': 'Sal', 'unit': 'psu', 'D': 1.0, 'c0': 35.0},
                                     {'name': 'E. coli', 'unit': 'UFC', 'D': 2.0, 'decay': LN10 / (12 * 3600),
                                      'threshold': 100.0}]},
            'time': {'t_end': 3 * 3600.0, 'n_output': 12},
            'bcs': [{'sw_bc': 'tide', 'boundaries': ['edge0'], 'label': 'Marea', 'ramp_s': 3600.0,
                     'tide': {'constituents': [{'name': 'M2', 'amplitude': 1.0, 'phase': 0}], 'z0': 0.0}},
                    {'sw_bc': 'river', 'boundaries': ['edge2'], 'label': 'Río', 'discharge': 20.0,
                     'c_in': [0.0, 50.0]}],
            'loads': [{'wind': {'speed': 5, 'direction': 0}, 'label': 'Viento'},
                      {'outfall': {'lon': float(lon[0]), 'lat': float(lat[0]), 'Q': 2.0, 'c': [0.0, 1e5],
                                   't_off_s': 7200.0}, 'label': 'Emisario'}],
            'probes': [{'label': 'Playa', 'lon': float(lon[2]), 'lat': float(lat[2])}]}
    return spec, (float(lon[1]), float(lat[1]))


def run(spec):
    from app.design.services.fem import sw_run
    from app.design.services.fem.solver import check_tier_limits
    return sw_run.run(spec, lambda p, m: None, 1, check_tier_limits)


def build_rom(spec, settings):
    lay = sc.layout(spec, settings)
    G, times, res = None, None, None
    for w in range(len(lay['winds'])):
        res = run(sc.run_spec(spec, lay, w))
        f = res['time_series']['fields']
        if G is None:
            times = res['time_series']['times']
            G = np.zeros((len(lay['winds']), lay['n_tracers'], len(times), len(res['nodes'])), np.float32)
        for i in range(lay['n_tracers']):
            G[w, i] = f[sc.field_key(lay, i)]
    rom = sc.ScenarioROM(G, times, lay, np.asarray(res['nodes'], float)[:, :2],
                         np.asarray(res['surface_triangles'], np.int64), res['summary']['shallow_water']['frame'])
    return rom


def ecoli(res):
    return np.asarray(res['time_series']['fields']['c1'], float)


def with_species(spec, t90_h=None, c=None, pos=None):
    s = copy.deepcopy(spec)
    if t90_h is not None:
        s['material']['tracers'][1]['decay'] = LN10 / (t90_h * 3600.0)
    o = next(ld['outfall'] for ld in s['loads'] if 'outfall' in ld)
    if c is not None:
        o['c'] = [0.0, float(c)]
    if pos is not None:
        o['lon'], o['lat'] = pos
    return s


def local(check, cases):
    from scipy.special import erfc
    t_all = time.perf_counter()
    spec1, cand = estuary(order=1)
    spec2, _ = estuary(order=2)
    roms = {}

    def rom_for(order, n_t90=3, t90=(6, 24)):
        key = (order, n_t90, t90)
        if key not in roms:
            spec = spec1 if order == 1 else spec2
            roms[key] = build_rom(spec, {'t90_h': list(t90), 'n_t90': n_t90, 'candidates': {'Emisario': [list(cand)]}})
        return roms[key]

    if 1 in cases:
        print('1. Superposición: ROM de escenarios = run completo (estuario con marea, río y viento; vertido apagado a 2 h)')
        for order, spec in ((1, spec1), (2, spec2)):
            rom = rom_for(order)
            ref = ecoli(run(with_species(spec, c=3e5)))
            c = rom.series({'outfalls': [{'Q': 2.0, 'c': 3e5}], 't90_h': 12.0})
            peak = ref.max()
            e = float(np.abs(c - ref).max() / peak)
            lim = 1e-6 if order == 1 else 2e-3
            check(e < lim, f'orden {order}: c del vertido ×3 (T90 = nodo 12 h): máx |Δc| {e:.1e} del pico '
                           f'{peak:.4g} UFC ({"precisión float32 del ROM" if order == 1 else "limitador MUSCL, no lineal"})')
            if order == 2:
                refc = ecoli(run(with_species(spec, pos=cand)))
                cc = rom.series({'outfalls': [{'candidate': 1}], 't90_h': 12.0})
                ec = float(np.abs(cc - refc).max() / refc.max())
                check(ec < 2e-2, f'orden 2: posición candidata (el agua del vertido sigue en la nominal): '
                                 f'{ec:.1e} del pico')
    if 2 in cases:
        print('2. T90 entre nodos de λ (interpolación geométrica) frente a runs completos, rango 6–24 h')
        refs = {t: ecoli(run(with_species(spec2, t90_h=t))) for t in (8.0, 17.0)}
        errs = []
        for n in (2, 3, 5):
            rom = rom_for(2, n_t90=n)
            e = max(float(np.abs(rom.series({'t90_h': t}) - r).max() / r.max()) for t, r in refs.items())
            nodes_h = [round(LN10 / l_ / 3600, 2) for l_ in rom.lam]
            errs.append(e)
            print(f'   {n} nodos {nodes_h} h: máx |Δc| a T90 8 / 17 h {e:.1e} del pico')
        check(errs[-1] < 5e-3 and errs[-1] <= errs[0],
              f'error de la interpolación en T90 {errs[0]:.1e} → {errs[-1]:.1e} con 2 → 5 nodos')
    if 3 in cases:
        print('3. Monte Carlo sobre el ROM frente a la probabilidad exacta de superar el umbral (100 UFC)')
        from app.design.services.env.runner import point_weights
        rom = rom_for(2)
        thr, n = 100.0, 4000
        g = rom.response(0, 0, LN10 / (12 * 3600.0), rom.lay['species']['D'])
        bg = rom.response(0, rom.lay['n_positions'], LN10 / (12 * 3600.0), rom.lay['species']['D']) \
            if rom.lay['background'] else np.zeros_like(g)
        pw = point_weights(rom, [{'label': 'Playa', 'lon': spec2['probes'][0]['lon'],
                                  'lat': spec2['probes'][0]['lat']}])[0]

        def c_star(f):
            """smallest c with f(c) > thr (f increasing), per column; inf if never, 0 if always."""
            lo, hi = np.zeros(f(np.zeros(1)).shape), np.full(f(np.zeros(1)).shape, 1e12)
            always = f(lo) > thr
            never = f(hi) <= thr
            for _ in range(80):
                mid = np.sqrt(np.maximum(lo, 1e-6) * hi)
                up = f(mid) > thr
                hi, lo = np.where(up, mid, hi), np.where(up, lo, mid)
            return np.where(always, 0.0, np.where(never, np.inf, hi))
        Q = 2.0
        cs = c_star(lambda cc: (bg + Q * np.broadcast_to(cc, g.shape[1:])[None, :] * g).max(0))
        med, cv = 1e5, 0.5
        sg = math.sqrt(math.log1p(cv * cv))
        with np.errstate(divide='ignore'):
            p_ex = np.where(np.isinf(cs), 0.0, np.where(cs == 0, 1.0, 0.5 * erfc(np.log(np.maximum(cs, 1e-300) / med)
                                                                               / (sg * math.sqrt(2)))))
        res = sc.monte_carlo(rom, {'n_samples': n, 'seed': 7, 'outfalls': [{'c': {'dist': 'lognormal', 'median': med,
                                                                                  'cv': cv}}]}, [pw])
        se = np.sqrt(np.maximum(p_ex * (1 - p_ex), 1.0 / n) / n)
        z = np.abs(res['prob'] - p_ex) / se
        check(float(z.max()) < 4.5, f'c lognormal (mediana 1e5, cv 0.5), {n} muestras: mapa P máx |ΔP| '
                                     f'{np.abs(res["prob"] - p_ex).max():.3f}, máx |ΔP|/σ {z.max():.2f} en '
                                     f'{len(p_ex)} nodos ({int((p_ex > 0.01).sum())} con P > 1 %)')
        pt = res['points'][0]
        cp = c_star(lambda cc: np.array([np.dot((bg + Q * float(np.ravel(cc)[0]) * g).max(0)[pw['idx']], pw['w'])]))
        pe = float(0.5 * erfc(math.log(cp[0] / med) / (sg * math.sqrt(2)))) if np.isfinite(cp[0]) and cp[0] > 0 \
            else (1.0 if cp[0] == 0 else 0.0)
        lo_, hi_ = pt['prob_ci95']
        check(lo_ - 1e-9 <= pe <= hi_ + 1e-9, f'playa: P Monte Carlo {pt["prob"]:.4f} [{lo_:.4f}, {hi_:.4f}] '
                                               f'(Wilson 95 %), exacta {pe:.4f}')
        # uniform T90 6–24 h with the nominal concentration: max_t c increases with T90
        Ts = np.geomspace(6.0, 24.0, 600)
        cm = np.array([rom.series({'t90_h': t}).max(0) for t in Ts])               # (600, N)
        above = cm > thr
        p_t = np.zeros(cm.shape[1])
        for k in range(cm.shape[1]):
            if above[:, k].all():
                p_t[k] = 1.0
            elif above[:, k].any():
                j = int(np.argmax(above[:, k]))
                t_star = np.interp(thr, cm[j - 1:j + 1, k], Ts[j - 1:j + 1])
                p_t[k] = (24.0 - t_star) / 18.0
        res2 = sc.monte_carlo(rom, {'n_samples': n, 'seed': 11, 't90_h': {'dist': 'uniform', 'min': 6, 'max': 24}})
        se2 = np.sqrt(np.maximum(p_t * (1 - p_t), 1.0 / n) / n)
        z2 = np.abs(res2['prob'] - p_t) / se2
        check(float(z2.max()) < 4.5, f'T90 uniforme 6–24 h: máx |ΔP| {np.abs(res2["prob"] - p_t).max():.3f}, '
                                      f'máx |ΔP|/σ {z2.max():.2f}; {res2["eval_ms"]:.2f} ms por escenario')
    if 4 in cases:
        print('4. Datos de campo: T90 desde muestras de un run completo; Manning desde mareógrafo y correntímetro')
        from app.geodata.crs import LocalFrame
        rng = np.random.default_rng(5)
        truth = run(with_species(spec2, t90_h=9.0))
        rf = fd.ResultFields(truth)
        fr = LocalFrame(rf.frame.epsg, rf.frame.origin)
        xy = np.array([[900.0, 500.0], [1300.0, 450.0], [700.0, 600.0], [1600.0, 500.0], [1100.0, 700.0]])
        lon, lat = fr.to_lonlat(xy[:, 0], xy[:, 1])
        obs = [{'label': f'P{j}', 'lon': float(lon[j]), 'lat': float(lat[j]), 't_s': t, 'quantity': q,
                'species': sp, 'level': 'mean', 'value': 0.0}
               for j in range(len(xy)) for t in np.arange(1800.0, 10801.0, 1800.0)
               for q, sp in (('c', 1), ('eta', None), ('speed', None))]
        loc = fd.Locator(rf.nodes, rf.tris, rf.frame, rf.times, obs)
        for i, o in enumerate(obs):
            key = {'c': 'c1', 'eta': 'eta', 'speed': 'speed'}[o['quantity']]
            o['value'] = float(loc.sample(rf.data[key], np.array([i]))[0])
        rom = rom_for(2, n_t90=4, t90=(4, 24))
        cal = fd.calibrate_on_rom(rom, obs, ('t90',), {'t90_h': 20.0})
        check(abs(cal['t90_h'] / 9.0 - 1) < 5e-3 and not cal['at_range_edge'],
              f'T90 recuperado sin ruido {cal["t90_h"]:.3f} h (verdad 9 h entre nodos, ROM 4–24 h con 4 nodos, '
              f'{cal["n_observations"]} muestras en 3 h): sesgo de la interpolación {cal["t90_h"] / 9 - 1:+.2%}')
        got = []
        for seed in (5, 6, 7, 8, 9):
            g = np.random.default_rng(seed)
            noisy = [{**o, 'value': o['value'] * math.exp(0.05 * g.standard_normal())} if o['quantity'] == 'c'
                     else o for o in obs]
            got.append(fd.calibrate_on_rom(rom, noisy, ('t90',), {'t90_h': 20.0})['t90_h'])
        got = np.array(got)
        check(np.abs(got / 9 - 1).max() < 0.1,
              f'con ruido lognormal del 5 % (5 semillas): T90 {got.mean():.2f} ± {got.std():.2f} h '
              f'[{got.min():.2f}, {got.max():.2f}] (3 h de muestras: d ln c / d ln T90 = λ·edad ≤ 0.8)')
        for o in obs:
            if o['quantity'] != 'c':
                o['value'] += 0.002 * rng.standard_normal()
        from app.design.services.env.runner import golden_log
        n_true = 0.035
        s_true = copy.deepcopy(spec2)
        s_true['material']['manning'] = n_true
        rft = fd.ResultFields(run(s_true))
        hyd = [o for o in obs if o['quantity'] != 'c']
        loc = fd.Locator(rft.nodes, rft.tris, rft.frame, rft.times, hyd)
        for i, o in enumerate(hyd):
            o['value'] = float(loc.sample(rft.data[o['quantity']], np.array([i]))[0]) + 0.002 * rng.standard_normal()
        rows = []

        def misfit(nm):
            s = copy.deepcopy(spec2)
            s['material']['manning'] = nm
            v, _ = fd.obs_misfit(fd.ResultFields(run(s)), hyd)
            rows.append((nm, v))
            return v
        golden_log(misfit, 0.015, 0.07, 10)
        best = min(rows, key=lambda r: r[1])
        check(abs(best[0] / n_true - 1) < 0.05, f'Manning recuperado n = {best[0]:.4f} (verdad {n_true}, {len(rows)} '
                                                f'reruns por sección áurea, ruido 2 mm / 2 mm/s): desajuste {best[1]:.3f}')
    print(f'   ({time.perf_counter() - t_all:.0f} s)')


# ── server: the end-to-end marine case ────────────────────────────────────────

def server(check):
    import io
    import json
    import logging
    import struct
    import zipfile
    from app import create_app
    from app.extensions import db
    from app.geodata import synthetic as S
    from app.geodata.readers import read_geotiff
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    A, Gr, V, E = '/api/geodata', '/api/design/graph', '/api/design/solver', '/api/design/env'
    made, graphs = [], []
    print('5. Servidor, caso marino de punta a punta: bahía con marea, emisario de E. coli (T90 24 h, umbral 100) →'
          ' ROM de escenarios → probabilidad en la playa → SIG → datos de campo → TELEMAC')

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
        d_ = r.get_json()['dataset']
        if r.status_code == 201:
            made.append(d_['id'])
        return d_

    def pack_header(data):
        hl = struct.unpack('<I', data[:4])[0]
        return json.loads(data[4:4 + hl].decode())
    L0, B0 = S.DOMAIN[0]
    beach = {'label': 'Playa', 'lon': L0 + 0.17, 'lat': B0 + 0.08}
    bath = {'label': 'Zona de baño', 'lon': S.POINT['lon'] + 0.02, 'lat': S.POINT['lat'] + 0.005}
    cand = [L0 + 0.07, B0 + 0.04]
    try:
        land = up(S.shapefile_zip_land(), 'costa_hito_env.zip', 'coastline')
        bat = up(S.geotiff_bathy(), 'gebco_hito_env.tif', 'bathymetry')
        tid = up(S.tide_harmonics_csv(), 'marea_hito_env.csv', 'forcing')
        dom = {'shape': 'domain_2d', 'domain': S.DOMAIN, 'segments': ['open', 'coast', 'coast', 'open'],
               'segment_labels': ['Mar abierto oeste', None, 'Costa norte', 'Mar abierto sur'],
               'mesh': {'h_min': 300, 'h_max': 1500, 'wavelength_points': 300, 'growth': 0.25},
               'points': [{**S.POINT, 'size': 300}], 'land_datasets': [land['id']], 'bathymetry_datasets': [bat['id']]}
        gid = c.post(f'{Gr}/', json={'name': 'HITO 10.10 caso marino', 'tier': 1}).get_json()['id']
        graphs.append(gid)

        def add(t, label, props):
            r = c.post(f'{Gr}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Bahía', dom)
        mat = add('MATERIAL', 'Agua de mar', {
            'model_type': 'shallow_water', 'manning_n': 0.025, 't_end': 6, 'time_unit': 'h', 'n_output': 12,
            'probes': [bath, beach, {'label': 'Emisario', 'lon': S.POINT['lon'], 'lat': S.POINT['lat']}],
            'species': [{'name': 'E. coli', 'unit': 'UFC/100 mL', 'decay': 24, 'decay_unit': 'T90_h', 'D': 2,
                         'threshold': 100},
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
        rs = c.get(f'{V}/{rid}/results').get_json()['summary']['shallow_water']
        tr0 = rs['tracers'][0]
        from app.geodata.export import RunFields
        with app.app_context():
            rf = RunFields(os.path.join(str(app.config.get('SOLVER_DATA_DIR', 'data/solver')), f'{rid}.h5'))
        cmax_run = float(rf.data['c0'].max())        # the ROM's maximum is over the output steps
        cm0 = rf.data['c0'].max(0)
        ox, oy = rf.frame.from_lonlat([S.POINT['lon']], [S.POINT['lat']])
        dist = np.hypot(rf.nodes[:, 0] - ox[0], rf.nodes[:, 1] - oy[0])
        band = np.flatnonzero((cm0 > 150) & (cm0 < 400))
        j = int(band[np.argmax(dist[band])]) if len(band) else int(np.argmax(cm0))
        blon, blat = rf.frame.to_lonlat([rf.nodes[j, 0]], [rf.nodes[j, 1]])
        plume = {'label': 'Baño (pluma)', 'lon': float(blon[0]), 'lat': float(blat[0])}
        print(f'   run: E. coli máx {tr0.get("max"):.4g} en celdas (cada paso) / {cmax_run:.4g} en nodos (pasos de '
              f'salida), área sobre el umbral {(tr0.get("area_above_max_m2") or 0) / 1e6:.2f} km²; punto de baño en la '
              f'pluma a {dist[j] / 1e3:.2f} km del emisario (c_max {cm0[j]:.0f})')
        stp = c.get(f'{E}/{gid}/setup').get_json()
        check(stp['species'][0]['threshold'] == 100 and abs(stp['species'][0]['t90_h'] - 24) < 1e-9
              and stp['outfalls'] and stp['defaults']['species'] == 'E. coli',
              f'/env/setup: especie objetivo {stp["defaults"]["species"]}, T90 {stp["species"][0]["t90_h"]:.1f} h, '
              f'{len(stp["outfalls"])} vertido, sondas {[p["label"] for p in stp["probes"]]}')
        bad = c.post(f'{E}/{gid}/rom', json={'t90_h': [0, 10]})
        r = c.post(f'{E}/{gid}/rom', json={'t90_h': [12, 48], 'n_t90': 3, 'candidates': {'Emisario': [cand]},
                                          'winds': [{'label': 'Calma', 'speed': 0, 'weight': 0.4},
                                                    {'label': 'OSO 8 m/s', 'speed': 8, 'direction': 250,
                                                     'weight': 0.6}]})
        check(r.status_code == 202 and bad.status_code == 422,
              f'POST /env/rom → {r.status_code} ({r.get_json().get("n_tracers")} trazadores, '
              f'{r.get_json().get("n_runs")} runs); T90 0–10 h → {bad.status_code}')
        rom_id = r.get_json()['rom_id']
        t1 = time.time()
        st = wait(rom_id)
        info = c.get(f'{E}/run/{rom_id}').get_json()
        val = (info.get('summary') or {}).get('validation') or {}
        check(st == 'done' and val.get('max_error_rel', 1) < 1e-2,
              f'ROM por la cola: {st} ({time.time() - t1:.0f} s); validación con un run completo a T90 '
              f'{val.get("t90_h") or 0:.1f} h: máx |Δc_max| {val.get("max_error_rel", 1):.1e} del pico, área sobre el '
              f'umbral {val.get("area_above_rom_m2", 0) / 1e6:.3f} / {val.get("area_above_ref_m2", 0) / 1e6:.3f} km²')
        if st != 'done':
            return
        ev = c.post(f'{E}/rom/{rom_id}/evaluate', json={'wind': 1, 't90_h': 24})
        h = pack_header(ev.data) if ev.status_code == 200 else {}
        pk = h.get('scenario_peak', 0)
        check(ev.status_code == 200 and abs(pk / cmax_run - 1) < 1e-2,
              f'escenario OSO 8 m/s, T90 24 h, posición nominal = el run del estudio: pico nodal {pk:.5g} vs '
              f'{cmax_run:.5g} ({pk / cmax_run - 1:+.1e}), área sobre el umbral '
              f'{h.get("scenario_area_above_m2", 0) / 1e6:.3f} km²')
        evb = c.post(f'{E}/rom/{rom_id}/evaluate', json={'outfalls': [{'candidate': 5}]})
        check(evb.status_code == 422, f'posición candidata inexistente → {evb.status_code}')
        mc_cfg = {'n_samples': 2000, 'seed': 3, 'threshold': 100,
                  'outfalls': [{'c': {'dist': 'lognormal', 'median': 1e6, 'cv': 0.6},
                                'Q': {'dist': 'normal', 'mean': 2, 'cv': 0.1}, 'candidate_weights': [0.5, 0.5]}],
                  't90_h': {'dist': 'uniform', 'min': 12, 'max': 48}, 'points': [plume, beach]}
        r = c.post(f'{E}/rom/{rom_id}/mc', json=mc_cfg)
        rb = c.post(f'{E}/rom/{rom_id}/mc', json={**mc_cfg, 'n_samples': 5})
        check(r.status_code == 202 and rb.status_code == 422, f'POST /mc → {r.status_code}; 5 muestras → '
                                                              f'{rb.status_code}')
        mc_id = r.get_json()['run_id']
        t1 = time.time()
        st = wait(mc_id)
        mi = c.get(f'{E}/run/{mc_id}').get_json()
        ms = mi.get('summary') or {}
        pts_mc = ms.get('points') or [{}, {}]
        pt = pts_mc[0]
        sens = {k: round(v, 2) for k, v in (pt.get('sensitivity') or {}).items() if v is not None}
        check(st == 'done' and pt.get('inside') and 0.02 < pt['prob'] < 0.98
              and pt['prob_ci95'][0] <= pt['prob'] <= pt['prob_ci95'][1],
              f'Monte Carlo por la cola: {st} ({time.time() - t1:.0f} s, {ms.get("eval_ms", 0):.2f} ms por escenario):'
              f' P(baño en la pluma > 100) = {pt.get("prob", 0):.3f} [{pt["prob_ci95"][0]:.3f}, {pt["prob_ci95"][1]:.3f}],'
              f' c_max p50 / p95 {pt.get("cmax_p50", 0):.3g} / {pt.get("cmax_p95", 0):.3g}; playa a 5.8 km P = '
              f'{pts_mc[1].get("prob", 0):.3f} ({"en el agua" if pts_mc[1].get("inside") else "fuera de la malla: nodo más cercano"}); P máx del mapa {ms.get("max_prob", 0):.3f}, área con P > 5 % '
              f'{ms["area_prob_m2"]["0.05"] / 1e6:.2f} km²')
        print(f'   sensibilidades (Spearman) en el punto de baño: {sens}')
        spk = c.get(f'{V}/{mc_id}/surface')
        keys = [e['key'] for e in pack_header(spk.data).get('extra_fields') or []] if spk.status_code == 200 else []
        check({'prob', 'cmax_p95', 'tabove_mean'} <= set(keys), f'superficie del run de probabilidad: {keys}')
        # GIS export of the probability map
        tif = c.get(f'{V}/{mc_id}/export', query_string={'format': 'geotiff', 'field': 'prob', 'res_m': 200})
        g = read_geotiff(tif.data) if tif.status_code == 200 else {}
        z = np.asarray(g.get('values', g.get('z', [])), float) if g else np.array([])
        zf = z[np.isfinite(z)] if z.size else z
        ncr = c.get(f'{V}/{mc_id}/export', query_string={'format': 'netcdf', 'res_m': 200})
        kmz = c.get(f'{V}/{mc_id}/export', query_string={'format': 'kmz', 'field': 'prob', 'level': 0.05})
        names = zipfile.ZipFile(io.BytesIO(kmz.data)).namelist() if kmz.status_code == 200 else []
        ok_nc = ncr.status_code == 200 and ncr.data[:3] == b'CDF'
        check(tif.status_code == 200 and zf.size and zf.min() >= 0 and zf.max() <= ms['max_prob'] + 1e-6
              and ok_nc and 'doc.kml' in names,
              f'SIG: GeoTIFF {z.shape} píxeles, P en [{zf.min() if zf.size else 0:.3f}, '
              f'{zf.max() if zf.size else 0:.3f}] (≤ P máx nodal), NetCDF {len(ncr.data) / 1e3:.0f} kB, KMZ '
              f'{len(names)} archivos')
        # field data: samples of the study's own run (tide gauge + E. coli), T90 calibration from 40 h
        fr = rf.frame
        pts = [bath, {'label': 'Boya', 'lon': S.POINT['lon'] + 0.02, 'lat': S.POINT['lat']},
               {'label': 'Muelle', 'lon': S.POINT['lon'] + 0.04, 'lat': S.POINT['lat'] + 0.02}]
        obs = [{'label': p['label'], 'lon': p['lon'], 'lat': p['lat'], 't_s': t, 'quantity': q, 'species': sp,
                'level': 'mean', 'value': 0.0} for p in pts for t in np.arange(3600.0, 21601.0, 1800.0)
               for q, sp in (('c', 0), ('eta', None))]
        loc = fd.Locator(rf.nodes, rf.tris, fr, rf.times, obs)
        lines = ['punto;lon;lat;tiempo [h];magnitud;valor']
        for i, o in enumerate(obs):
            v = float(loc.sample(rf.data['c0' if o['quantity'] == 'c' else 'eta'], np.array([i]))[0])
            if not np.isfinite(v) or not loc.ok[i]:
                continue
            q = 'E. coli' if o['quantity'] == 'c' else 'nivel'
            lines.append(f'{o["label"]};{o["lon"]:.6f};{o["lat"]:.6f};{o["t_s"] / 3600:.2f};{q};'
                         + f'{v:.6g}'.replace('.', ','))
        r = c.post(f'{E}/{gid}/field', data={'file': (io.BytesIO('\n'.join(lines).encode()), 'muestreo.csv'),
                                            'description': 'muestreo sintético'}, content_type='multipart/form-data')
        check(r.status_code == 201, f'datos de campo: {r.status_code}, {r.get_json().get("n")} observaciones '
                                    f'{r.get_json().get("quantities")}')
        exp = r.get_json()['experiment_id']
        cr = c.post(f'{E}/field/{exp}/correlate', json={'run_id': rid}).get_json()
        m = cr.get('metrics') or {}
        check(m.get('eta', {}).get('rmse', 1) < 1e-5 and m.get('E. coli', {}).get('log10_rmse', 1) < 1e-3,
              f'correlación con el run: η RMSE {m.get("eta", {}).get("rmse", 1):.1e} m, E. coli log10 RMSE '
              f'{m.get("E. coli", {}).get("log10_rmse", 1):.1e} (muestras del propio run), factor 2: '
              f'{m.get("E. coli", {}).get("factor2_fraction", 0):.2f}')
        cal = c.post(f'{E}/field/{exp}/calibrate', json={'param': 't90', 'rom_id': rom_id, 'apply': True,
                                                        'scenario': {'wind': 1, 't90_h': 40}}).get_json()
        node = c.get(f'{Gr}/{gid}').get_json()
        nm = next((n_ for n_ in node.get('nodes', []) if n_.get('id') == mat), {})
        dd = nm.get('data') or {}
        sp0 = ((dd.get('properties') or dd).get('species') or [{}])[0]
        check(abs((cal.get('t90_h') or 0) / 24 - 1) < 0.01 and cal.get('applied_to_node') == mat
              and abs(float(sp0.get('decay', 0)) - cal['t90_h']) < 1e-3,
              f'T90 calibrado sobre el ROM desde 40 h: {cal.get("t90_h", 0):.2f} h (verdad 24 h), log10 RMSE '
              f'{cal.get("log10_rmse_before", 0):.3f} → {cal.get("log10_rmse_after", 0):.4f}; escrito en el nodo: '
              f'{sp0.get("decay")} {sp0.get("decay_unit")}')
        nb = c.post(f'{E}/field/{exp}/calibrate', json={'param': 't90'})
        check(nb.status_code == 409, f'calibrar T90 sin ROM → {nb.status_code}')
        # TELEMAC-2D on the same mesh
        ts = c.get(f'{V}/telemac/status').get_json()
        if not ts.get('available'):
            print(f'   (TELEMAC no disponible: {ts}; se omite el contraste)')
        else:
            r = c.post(f'{V}/{rid}/telemac', json={})
            tid_ = r.get_json().get('run_id')
            st = wait(tid_)
            k = (c.get(f'{V}/{tid_}/results').get_json().get('summary') or {}).get('contrast') or {}
            sp = {x['species']: x for x in k.get('species', [])}
            ec = sp.get('E. coli', {})
            check(st == 'done' and k.get('eta', {}).get('rel_rms', 1) < 0.03,
                  f'TELEMAC-2D sobre la misma malla: {st}; η RMS {k.get("eta", {}).get("rel_rms", 1):.1e} del rango, '
                  f'E. coli RMS {ec.get("rel_rms", 0):.1e} del rango, masa {ec.get("rel_mass", 0):+.1e}')
    finally:
        for g_ in graphs:
            c.delete(f'{Gr}/{g_}', query_string={'cascade': 1})
        for i in made:
            c.delete(f'{A}/{i}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--cases', default='1,2,3,4')
    a = ap.parse_args()
    fails = []

    def check(ok, msg):
        print(f'   {"✓" if ok else "✗"} {msg}')
        if not ok:
            fails.append(msg)
    t0 = time.perf_counter()
    if not a.server_only:
        local(check, {int(x) for x in a.cases.split(',') if x})
    if not a.no_server:
        server(check)
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if not fails else f'HITO FALLA ({len(fails)})')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
