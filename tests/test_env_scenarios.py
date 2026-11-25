"""FASE 10.7: outfall scenario ROM (superposition of unit responses) and the exceedance Monte Carlo."""
import copy
import math

import numpy as np
import pytest

from app.design.services.env import scenarios as sc
from app.design.services.fem import shallow_water as sw


@pytest.fixture
def estuary(monkeypatch):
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
    monkeypatch.setattr(service, 'get_or_build_mesh', lambda spec, progress=None: (mesh, True))
    lon, lat = mesh.frame.to_lonlat([1000.0, 1600.0, 600.0], [500.0, 300.0, 500.0])
    spec = {'mesh_source': 'domain_2d', 'domain_2d': {}, 'physics': ['shallow_water'],
            'material': {'type': 'shallow_water', 'manning': 0.025, 'coriolis': True, 'h_dry': 0.01, 'order': 2,
                         'tracers': [{'name': 'Sal', 'unit': 'psu', 'D': 1.0, 'c0': 35.0},
                                     {'name': 'E. coli', 'unit': 'UFC', 'D': 2.0, 'decay': math.log(10) / (12 * 3600),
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


def _run(spec):
    from app.design.services.fem import sw_run
    from app.design.services.fem.solver import check_tier_limits
    return sw_run.run(spec, lambda p, m: None, 1, check_tier_limits)


def _rom(spec, settings):
    lay = sc.layout(spec, settings)
    G, times = None, None
    for w in range(len(lay['winds'])):
        r = _run(sc.run_spec(spec, lay, w))
        f = r['time_series']['fields']
        if G is None:
            times = r['time_series']['times']
            G = np.zeros((len(lay['winds']), lay['n_tracers'], len(times), len(r['nodes'])), np.float32)
        for i in range(lay['n_tracers']):
            G[w, i] = f[sc.field_key(lay, i)]
    return sc.ScenarioROM(G, times, lay)


def _rel(a, b):
    return float(np.abs(a - b).max() / np.abs(b).max())


def test_layout_and_spec(estuary):
    spec, cand = estuary
    lay = sc.layout(spec, {'candidates': {'Emisario': [list(cand)]}, 't90_h': [6, 24], 'n_t90': 3})
    assert lay['species_index'] == 1 and lay['background']            # river carries E. coli → background set
    assert lay['n_positions'] == 2 and lay['n_tracers'] == 3 * 3
    assert lay['outfalls'][0]['mass_rate'] == pytest.approx(2e5)
    assert np.allclose(sorted(sc.LN10 / np.array(lay['lam']) / 3600), [6, 12, 24])
    rs = sc.run_spec(spec, lay, 0)
    outs = [ld['outfall'] for ld in rs['loads'] if 'outfall' in ld]
    assert [o['Q'] for o in outs] == [2.0, 0.0]                         # water only at the nominal position
    assert sum(outs[1]['mass_rate']) == 3 and outs[0]['t_off_s'] == 7200.0
    river = next(b for b in rs['bcs'] if b['label'] == 'Río')
    assert river['c_in'][sc.tracer_index(lay, 2, 1, 0)] == 50.0 and sum(river['c_in']) == 150.0
    assert any('wind' in ld for ld in rs['loads'])                      # the study wind is kept
    assert sc.layout(spec, {'winds': [{'speed': 0, 'weight': 1}, {'speed': 10, 'direction': 90, 'weight': 3}]}
                     )['winds'][1]['weight'] == 0.75
    with pytest.raises(sc.ScenarioError):
        sc.layout(spec, {'species': 'Hg'})
    with pytest.raises(sc.ScenarioError):
        sc.layout(spec, {'t90_h': [1, 100], 'n_t90': 40})              # too many tracers


def test_superposition_exact_and_interpolation(estuary):
    """Single λ / D node: the ROM reproduces the full run (float32 storage); scaling Q·c is exact; off-node T90 by
    geometric interpolation; a candidate position vs a full run with the outfall moved there."""
    spec, cand = estuary
    ref = _run(spec)
    c_ref = ref['time_series']['fields']['c1']
    rom = _rom(spec, {'candidates': {'Emisario': [list(cand)]}})
    c = rom.series({})
    assert _rel(c, c_ref) < 1e-3          # 1.7e-4: the MUSCL slope limiter is not linear in c (first order: exact)
    ev = rom.evaluate({'outfalls': [{'Q': 2.0, 'c': 2e5}]})
    assert _rel(ev['cmax'] - rom.evaluate({})['cmax'], rom.evaluate({'outfalls': [{'mass_rate': 2e5}]})['cmax']
                - rom.response(0, 2, rom.lam[0], rom.D[0]).max(0) * 0) < 1.0      # sanity: runs
    bg = rom.response(0, rom.lay['n_positions'], rom.lam[0], rom.D[0])
    two = rom.series({'outfalls': [{'Q': 2.0, 'c': 2e5}]})
    assert _rel(two - bg, 2 * (c - bg)) < 1e-6                         # the ROM itself is linear in the mass rate
    # moved outfall: water stays at the nominal point in the ROM → small difference
    moved = copy.deepcopy(spec)
    moved['loads'][1]['outfall'].update(lon=cand[0], lat=cand[1])
    c_mv = _run(moved)['time_series']['fields']['c1']
    e_mv = _rel(rom.series({'outfalls': [{'candidate': 1}]}).max(0), c_mv.max(0))
    assert e_mv < 0.03, e_mv                                    # 1.8 %
    # T90 grid 6 / 24 h, evaluate at 12 h (the study value) vs the exact run
    rom2 = _rom(spec, {'t90_h': [6, 24], 'n_t90': 2})
    e_t = _rel(rom2.series({'t90_h': 12.0}).max(0), c_ref.max(0))
    assert e_t < 0.01, e_t
    print(f'moved outfall {e_mv:.2e}, T90 interpolation {e_t:.2e}')


def test_monte_carlo_fixed_and_random(estuary):
    spec, cand = estuary
    rom = _rom(spec, {'t90_h': [6, 24], 'n_t90': 2})
    ev = rom.evaluate({})
    thr = 100.0
    pts = [{'label': 'n0', 'idx': np.array([5, 5, 5]), 'w': np.array([1.0, 0, 0])}]
    fixed = sc.monte_carlo(rom, {'n_samples': 50}, pts)                 # no random variable: P ∈ {0, 1}
    assert np.array_equal(fixed['prob'], (ev['cmax'] > thr).astype(float))
    assert fixed['points'][0]['prob'] in (0.0, 1.0)
    r = sc.monte_carlo(rom, {'n_samples': 400, 'seed': 1,
                             'outfalls': [{'c': {'dist': 'lognormal', 'median': 1e5, 'cv': 1.0}}],
                             't90_h': {'dist': 'uniform', 'min': 6, 'max': 24}}, pts)
    assert ((r['prob'] >= 0) & (r['prob'] <= 1)).all()
    assert 0 < r['prob'].max() <= 1 and set(r['variables']) == {'T90 [h]', 'c Emisario'}
    lo, hi = r['points'][0]['prob_ci95']
    assert lo <= r['points'][0]['prob'] <= hi
    assert (r['cmax_p95'] >= r['cmax_mean'] * 0.999 - 1e-9).mean() > 0.9
    sens = r['points'][0]['sensitivity']
    if sens['c Emisario'] is not None:
        assert sens['c Emisario'] > 0                                   # more bacteria → higher maximum
    w = sc.time_weights([0, 10, 30])
    assert np.allclose(w, [5, 15, 10])
    assert sc.wilson(0, 100)[0] == 0 and sc.wilson(100, 100)[1] == pytest.approx(1)
    with pytest.raises(sc.ScenarioError):
        sc.monte_carlo(rom, {'n_samples': 5})


# ── field data (FASE 8) ──────────────────────────────────────────────────────

def test_parse_field_csv():
    from app.design.services.env import field_data as fd
    text = ('punto;lon;lat;fecha;magnitud;valor;std\n'
            'Playa;-3,70;43,40;2026-07-01T02:00;E. coli;350;35\n'
            'Mareógrafo;-3,71;43,41;2026-07-01T01:30;nivel;0,42;\n'
            'Mareógrafo;-3,71;43,41;2026-07-01T00:00;eta;0,10;\n'
            'X;-3,7;43,4;mañana;eta;1\n'
            'Y;-3,7;43,4;2026-07-01T00:00;Hg;1\n')
    r = fd.parse_field_csv(text, ['Sal', 'E. coli'], start='2026-07-01T00:00')
    o = r['observations']
    assert len(o) == 3 and r['quantities'] == {'E. coli': 1, 'eta': 2}
    assert o[0]['quantity'] == 'c' and o[0]['species'] == 1 and o[0]['t_s'] == 7200 and o[0]['std'] == 35
    assert o[1]['quantity'] == 'eta' and o[1]['value'] == 0.42 and o[1]['t_s'] == 5400
    assert len(r['warnings']) == 2                                      # bad time, unknown species
    r = fd.parse_field_csv('label,lon,lat,time [min],quantity,value\nA,1,2,90,speed,0.3\nB,1,2,30,E. coli@bottom,5\n',
                           ['E. coli'], three_d=True)
    assert r['observations'][0]['t_s'] == 5400 and r['observations'][1]['level'] == 'bottom'
    assert r['observations'][0]['level'] == 'surface'
    with pytest.raises(fd.FieldDataError):
        fd.parse_field_csv('a,b\n1,2\n', [])


def test_correlate_and_calibrate_t90(estuary):
    """Synthetic samples from a run at T90 = 12 h: correlation of the same run is exact; a ROM over 6–24 h recovers
    T90 from 2 %-noisy samples; levels of the run correlate exactly."""
    from app.design.services.env import field_data as fd
    from app.geodata.crs import LocalFrame
    spec, _ = estuary
    res = _run(spec)
    rf = fd.ResultFields(res)
    fr = LocalFrame(rf.frame.epsg, rf.frame.origin)
    rng = np.random.default_rng(3)
    xy = np.array([[900.0, 500.0], [1300.0, 450.0], [700.0, 600.0], [1600.0, 500.0]])
    lon, lat = fr.to_lonlat(xy[:, 0], xy[:, 1])
    times = [3600.0, 5400.0, 7200.0, 9000.0, 10800.0]
    obs = []
    for j in range(len(xy)):
        for t in times:
            for q, sp in (('c', 1), ('eta', None)):
                obs.append({'label': f'P{j}', 'lon': float(lon[j]), 'lat': float(lat[j]), 't_s': t, 'quantity': q,
                            'species': sp, 'level': 'mean', 'value': 0.0})
    loc = fd.Locator(rf.nodes, rf.tris, rf.frame, rf.times, obs)
    for i, o in enumerate(obs):
        key = 'c1' if o['quantity'] == 'c' else 'eta'
        o['value'] = float(loc.sample(rf.data[key], np.array([i]))[0])
    r = fd.correlate_run(rf, obs)
    assert r['n_compared'] == len(obs)
    assert r['metrics']['eta']['rmse'] < 1e-12 and r['metrics']['E. coli']['log10_rmse'] < 1e-12
    noisy = [{**o, 'value': o['value'] * (1 + 0.02 * rng.standard_normal())} for o in obs]
    rom = _rom(spec, {'t90_h': [6, 24], 'n_t90': 3})
    rom.nodes, rom.tris = rf.nodes, rf.tris
    rom.frame = rf.sw['frame']
    cal = fd.calibrate_on_rom(rom, noisy, ('t90',), {'t90_h': 20.0})
    assert abs(cal['t90_h'] / 12.0 - 1) < 0.05, cal['t90_h']
    assert cal['log10_rmse_after'] < cal['log10_rmse_before'] and not cal['at_range_edge']
    with pytest.raises(fd.FieldDataError):
        fd.calibrate_on_rom(rom, [o for o in obs if o['quantity'] == 'eta'])


def test_golden_log_finds_minimum():
    from app.design.services.env.runner import golden_log
    ev = golden_log(lambda n: (math.log(n / 0.031)) ** 2, 0.01, 0.06, 12)
    best = min(ev, key=lambda e: e[1])[0]
    assert abs(best / 0.031 - 1) < 0.01 and len(ev) == 12
