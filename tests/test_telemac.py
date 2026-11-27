"""FASE 10.8 — TELEMAC-2D contrast of the shallow-water module: DB-free parts (no TELEMAC run here; the hito
``validate_telemac.py`` runs the Docker image)."""
import numpy as np
import pytest

from app.design.services.fem import shallow_water as sw
from app.design.services.telemac import case as tc
from app.design.services.telemac import selafin
from app.design.services.telemac import service as ts


def _rect(nx=5, ny=3, L=100.0, B=50.0, depth=2.0):
    return sw.rect_grid(np.linspace(0, L, nx), np.linspace(0, B, ny), lambda x, y: depth + 0 * x)


def _walls(bnd_):
    return {k: {'kind': 'wall', 'label': k} for k in bnd_}


def test_selafin_round_trip(tmp_path):
    nodes, tris, depth, _ = _rect()
    p = str(tmp_path / 'a.slf')
    vals = [np.arange(len(nodes), dtype=float), -depth]
    for double in (True, False):
        selafin.write(p, 'test', [('VELOCITY U', 'M/S'), ('BOTTOM', 'M')], nodes[:, 0], nodes[:, 1], tris,
                      np.zeros(len(nodes), int), frames=[(0.0, vals), (10.0, [v * 2 for v in vals])], double=double)
        r = selafin.read(p)
        assert r['double'] is double
        assert [n for n, _ in r['names']] == ['VELOCITY U', 'BOTTOM']
        assert np.array_equal(r['ikle'], tris)
        assert np.allclose(r['x'], nodes[:, 0]) and np.allclose(r['y'], nodes[:, 1])
        assert np.allclose(r['times'], [0.0, 10.0])
        assert np.allclose(r['values'][1, 0], 2 * vals[0])


def test_front2_numbering_two_liquid_sides():
    nodes, tris, depth, bnd_ = _rect(nx=9, ny=5)
    bnd = {**_walls(bnd_), 'x0': {'kind': 'tide', 'signal': lambda t: 0.0, 'label': 'mar'},
           'x1': {'kind': 'river', 'signal': lambda t: 1.0, 'label': 'río'}}
    m = tc.build(nodes, tris, depth, bnd_, bnd, {}, t_end=100.0, n_out=2, eta0=0.0)
    assert m['n_contours'] == 1 and m['n_boundary_nodes'] == 2 * (8 + 4)
    lq = sorted(m['liquid'], key=lambda b: b['number'])
    assert [b['kind'] for b in lq] == ['river', 'tide']        # FRONT2 starts at (0, 0) and walks CCW: x1 first
    assert all(b['n_nodes'] == 5 for b in lq)
    for b in lq:                                              # the boundary runs between the corners of its side
        xs = {float(nodes[b['first'], 0]), float(nodes[b['last'], 0])}
        assert xs == ({100.0} if b['kind'] == 'river' else {0.0})
    cli = m['files']['geo.cli'].splitlines()
    assert len(cli) == m['n_boundary_nodes']
    codes = {tuple(map(int, ln.split()[:3])) for ln in cli}
    assert codes == {(2, 2, 2), (5, 4, 4), (4, 5, 5)}
    cas = m['files']['t2d.cas']
    assert 'VELOCITY PROFILES = 4;1' in cas and "LIQUID BOUNDARIES FILE = 'liq.txt'" in cas
    heads = m['files']['liq.txt'].splitlines()[1].split()
    assert heads == ['T', 'Q(1)', 'SL(2)']
    assert m['n_steps'] == 2 * m['period_steps'] and abs(m['dt'] * m['n_steps'] - 100.0) < 1e-9


def test_front2_merges_liquid_across_start_node():
    nodes, tris, depth, bnd_ = _rect(nx=9, ny=5)
    sig = lambda t: 0.0                                       # noqa: E731
    bnd = {k: {'kind': 'free', 'label': k} for k in bnd_}
    bnd['y1'] = {'kind': 'wall', 'label': 'y1'}
    m = tc.build(nodes, tris, depth, bnd_, bnd, {}, t_end=10.0, n_out=1, eta0=0.0)
    assert len(m['liquid']) == 1 and m['liquid'][0]['sides'] == ['x0', 'x1', 'y0']
    bnd['x0'] = {'kind': 'level', 'signal': sig, 'label': 'x0'}       # other codes: TELEMAC splits it
    m = tc.build(nodes, tris, depth, bnd_, bnd, {}, t_end=10.0, n_out=1, eta0=0.0)
    assert len(m['liquid']) == 2
    bnd['y0'] = {'kind': 'level', 'signal': lambda t: 1.0, 'label': 'y0'}   # same codes, other signal, merged
    with pytest.raises(tc.ModelError, match='misma condición'):
        tc.build(nodes, tris, depth, bnd_, bnd, {}, t_end=10.0, n_out=1, eta0=0.0)


def test_isolated_liquid_node_refused():
    nodes, tris, depth, bnd_ = _rect(nx=2, ny=2)
    bnd = {**_walls(bnd_), 'x1': {'kind': 'free', 'label': 'x1'}}
    contours, edge_id = tc.boundary_contours(nodes, tris, bnd_)
    contours = tc.tel_order(nodes, contours)
    owner = tc.node_kinds(contours, edge_id, bnd)
    codes = {k: tc.CODES[(bnd.get(b) or {}).get('kind', 'wall') if b else 'wall'] for k, b in owner.items()}
    num, bounds = tc.liquid_numbers(contours, codes)
    assert len(bounds) == 1 and len(bounds[0]['nodes']) == 2


def test_steering_physics_keywords():
    nodes, tris, depth, bnd_ = _rect()
    sp = [{'name': 'E. coli', 'unit': 'UFC', 'D': 2.0, 'decay': 1e-4}, {'name': 'S', 'unit': 'psu', 'D': 1.0, 'c0': 35}]
    wind = sw.wind_vector({'speed': 10.0, 'direction': 270.0})
    m = tc.build(nodes, tris, depth, bnd_, _walls(bnd_), {'manning': 0.03, 'coriolis_f': 1e-4, 'rho': 1025.0},
                 t_end=60.0, n_out=1, eta0=0.0, wind=wind, tracers=sp,
                 outfalls=[{'xy': [50.0, 25.0], 'Q': 1.0, 'c': [1e6, 0.0], 'label': 'e'}],
                 initial={'eta': np.zeros(len(nodes))})
    cas = m['files']['t2d.cas']
    for kw in ("COUPLING WITH = 'WAQTEL'", 'WATER QUALITY PROCESS = 17', 'COEFFICIENT OF WIND INFLUENCE FORMULA = 0',
               'CORIOLIS = YES', 'NUMBER OF TRACERS = 2', "PREVIOUS COMPUTATION FILE = 'prev.slf'",
               'WATER DISCHARGE OF SOURCES = 1', 'LAW OF BOTTOM FRICTION = 4'):
        assert kw in cas, kw
    assert 'INITIAL ELEVATION' not in cas
    waq = m['files']['waq.cas']
    assert 'LAW OF TRACERS DEGRADATION = 2;0' in waq and '0.36' in waq     # 1e-4 1/s = 0.36 1/h
    assert any('Viscosidad' in n for n in m['notes']) and any('nodo más cercano' in n for n in m['notes'])
    with pytest.raises(tc.ModelError, match='viento constante'):
        tc.build(nodes, tris, depth, bnd_, _walls(bnd_), {}, t_end=10.0, n_out=1, eta0=0.0, wind=lambda t: (t, 0.0))
    with pytest.raises(tc.ModelError, match='caudal'):
        tc.build(nodes, tris, depth, bnd_, _walls(bnd_), {}, t_end=10.0, n_out=1, eta0=0.0,
                 outfalls=[{'xy': [1, 1], 'Q': 0.0, 'label': 'e'}])


def test_check_refusals():
    base = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water'}}
    ts.check(base)
    ts.check({**base, 'loads': [{'wind': {'speed': 5, 'direction': 0}}, {'outfall': {'Q': 1.0}}]})
    for spec in ({'mesh_source': 'beam', 'material': {'type': 'shallow_water'}},
                 {**base, 'loads': [{'wind': {'forcing_dataset': 'd'}}]},
                 {**base, 'loads': [{'outfall': {'Q': 1.0, 't_off_s': 10}}]},
                 {**base, 'loads': [{'outfall': {'Q': 0}}]},
                 {**base, 'loads': [{'outfall': {'Q': 1.0, 'mass_rate': [1.0]}}]}):
        with pytest.raises(ts.TelemacError):
            ts.check(spec)


def test_p1_mass_and_contrast_identity():
    nodes, tris, depth, _ = _rect(nx=7, ny=5)
    A = 0.5 * np.abs(np.cross(nodes[tris[:, 1]] - nodes[tris[:, 0]], nodes[tris[:, 2]] - nodes[tris[:, 0]]))
    H = 1.0 + nodes[:, 0] / 100.0
    c = 2.0 + nodes[:, 1] / 50.0
    assert abs(ts.p1_mass(tris, A, H) - 1.5 * 5000) < 1e-9
    exact = 5000 * 1.5 * 2.5                         # ∫(1 + x/L)(2 + y/B) = A·1.5·2.5 (separable linear)
    assert abs(ts.p1_mass(tris, A, H, c) - exact) < 1e-9
    nt = 3
    eta = np.sin(np.linspace(0, 1, nt))[:, None] + 0 * nodes[:, 0]
    f = {'times': np.arange(nt) * 10.0, 'eta': eta, 'H': eta + 2.0, 'u': 0.1 + 0 * eta, 'v': 0 * eta,
         'c': [5.0 + eta]}
    k = ts.contrast(nodes, tris, f, f, 0.01, probes=[{'label': 'p', 'xy': [50.0, 25.0]}],
                    species=[{'name': 's', 'unit': 'u'}], outfalls=[{'xy': [0.0, 0.0]}])
    assert k['eta']['max_abs_m'] == 0 and k['speed']['max_abs_m_s'] == 0 and k['rel_volume'] == 0
    assert k['species'][0]['max_abs_dc'] == 0 and k['species'][0]['rel_mass'] == 0
    assert k['species'][0]['excluded_near_sources'] >= 1
    assert k['probes'][0]['max_abs_deta_m'] == 0 and len(k['probes'][0]['curve']) == nt
    g = dict(f, eta=f['eta'] + 0.01, H=f['H'] + 0.01)
    k2 = ts.contrast(nodes, tris, g, f, 0.01)
    assert abs(k2['eta']['max_abs_m'] - 0.01) < 1e-12


def test_run_hash_depends_on_settings():
    a, b, c = ts.run_hash('h'), ts.run_hash('h', {'dt': 5.0}), ts.run_hash('h', {'dt': 5.0})
    assert a != b and b == c and ts.run_hash('g') != a


def test_steering_lines_fit_72_columns():
    assert tc.steering_lines('A', 1) == ['A = 1']
    names = ';'.join("'" + f'TRACER{s + 1}'.ljust(16) + 'UFC/100 mL'.ljust(16) + "'" for s in range(4))
    out = tc.steering_lines('NAMES OF TRACERS', names)
    assert out[0] == 'NAMES OF TRACERS =' and all(len(ln) <= 72 for ln in out)
    assert ''.join(out[1:]) == names
    with pytest.raises(tc.ModelError):
        tc.steering_lines('K', "'" + 'x' * 80 + "'")
    nodes, tris, depth, bnd_ = _rect()
    sp = [{'name': f's{i}', 'unit': 'UFC/100 mL', 'D': 1.0} for i in range(5)]
    m = tc.build(nodes, tris, depth, bnd_, _walls(bnd_), {}, t_end=10.0, n_out=1, eta0=0.0, tracers=sp)
    assert all(len(ln) <= 72 for ln in m['files']['t2d.cas'].splitlines())


# ---------------------------------------------------------------- TELEMAC-3D (σ layers)

def _estuary3d(**kw):
    from app.design.services.telemac import case3d as t3
    nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, 600, 7), np.linspace(0, 100, 3), lambda x, y: 5 + 0 * x)
    bnd = {'x0': {'kind': 'tide', 'signal': lambda t: 0.0, 'label': 'mar', 'c_in': [12.0, 35.0, 0.0]},
           'x1': {'kind': 'river', 'signal': lambda t: 5.0, 'label': 'río', 'c_in': [15.0, 0.0, 1.0]},
           'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}
    p = {'closure': 'k_epsilon', 'manning': 0.025, 'eos': {'model': 'linear', 'alpha': 2e-4, 'beta': 7.6e-4,
                                                            'T_ref': 10, 'S_ref': 35}}
    p.update(kw.pop('params', {}))
    args = dict(t_end=3600.0, n_out=2, eta0=0.0, layers=4, active={'T': 12.0, 'S': 35.0},
                tracers=[{'name': 'E. coli', 'unit': 'ufc', 'D': 1.0, 'decay': 1e-5}])
    args.update(kw)
    return nodes, tris, t3.build3d(nodes, tris, depth, bnd_, bnd, p, **args)


def test_telemac3d_steering():
    from app.design.services.telemac.case3d import _cas_value
    _, _, m = _estuary3d(outfalls=[{'xy': [300, 50], 'Q': 1.0, 'c': [25.0, 0.0, 1e6], 'release': 'bottom', 'z': -5.0,
                                    'label': 'e'}])
    cas = m['files']['t3d.cas']
    assert all(len(ln) <= 72 for ln in cas.splitlines())
    g = lambda k: _cas_value(cas, k)                                     # noqa: E731
    assert g('NUMBER OF HORIZONTAL LEVELS') == '5' and m['nplan'] == 5 and g('MESH TRANSFORMATION') == '1'
    assert m['names'][:2] == ['TEMPERATURE', 'SALINITY'] and m['n_active'] == 2 and m['ns'] == 1
    assert g('DENSITY LAW') == '4'
    assert g('BETA EXPANSION COEFFICIENT FOR TRACERS') == '0.0002;-0.00076;0'
    assert g('STANDARD VALUES FOR TRACERS') == '10;35;0'
    assert g('VERTICAL TURBULENCE MODEL') == '3' and g('LAW OF BOTTOM FRICTION') == '5'
    # TELEMAC-3D reads the liquid boundaries file only with these (one value per liquid boundary)
    assert len(g('PRESCRIBED ELEVATIONS').split(';')) == len(m['liquid']) == 2
    assert len(g('PRESCRIBED FLOWRATES').split(';')) == 2
    assert len(g('TRACERS VERTICAL PROFILES').split(';')) == 6
    assert g('ELEVATIONS OF SOURCES') == '-5' and g('VALUE OF THE TRACERS AT THE SOURCES') == '25;0;1000000'
    assert g('COUPLING WITH') == "'WAQTEL'" and 'waq.cas' in m['files']
    # bed roughness per node: Nikuradse k_s = 30 z0 (Strickler z0 from Manning)
    ks = m['files']['geo.slf'][1]['frames'][0][1][1]
    assert np.allclose(ks, 30 * (21.1 * 0.025) ** 6 / 30)
    _, _, m = _estuary3d(params={'eos': {'model': 'unesco'}, 'closure': 'constant', 'nu_v': 1e-3})
    cas = m['files']['t3d.cas']
    assert _cas_value(cas, 'DENSITY LAW') == '6' and _cas_value(cas, 'VERTICAL TURBULENCE MODEL') == '1'
    assert any('Jackett' in n for n in m['notes'])


def test_telemac3d_refusals():
    from app.design.services.telemac import case3d as t3
    with pytest.raises(tc.ModelError):
        _estuary3d(outfalls=[{'xy': [300, 50], 'Q': 1.0, 'release': 'column', 'z': -5.0, 'label': 'e'}])
    with pytest.raises(tc.ModelError):
        _estuary3d(active={'T': [[0, 15], [5, 10]], 'S': 35.0})
    with pytest.raises(tc.ModelError):
        _estuary3d(params={'closure': 'mellor_yamada'})
    nodes, tris, depth, bnd_ = sw.rect_grid(np.linspace(0, 100, 3), np.linspace(0, 50, 2), lambda x, y: 2 + 0 * x)
    bnd = {k: {'kind': 'wall', 'label': k} for k in bnd_}
    bnd['x0'] = {'kind': 'tide', 'signal': lambda t: 0.0, 'label': 'mar', 'c_in': [None]}
    with pytest.raises(tc.ModelError):
        t3.build3d(nodes, tris, depth, bnd_, bnd, {}, t_end=10.0, n_out=1, eta0=0.0, layers=3, active={'S': 35.0})
    base = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water', 'layers': 4}}
    ts.check(base)                                                       # σ layers are accepted now
    with pytest.raises(ts.TelemacError):
        ts.check({**base, 'material': {**base['material'], 'salinity': [[0, 30], [10, 35]]}})


def test_telemac3d_layer_means_and_kernel_keys(tmp_path):
    from app.design.services.telemac import case3d as t3
    from app.design.services.telemac import service3d as s3m
    nodes, tris, m = _estuary3d()
    npoin, nplan = len(nodes), m['nplan']
    P = t3.prisms(tris, npoin, nplan)
    assert P.shape == (len(tris) * (nplan - 1), 6) and P.max() == npoin * nplan - 1
    z = np.linspace(0, 1, nplan)[:, None] * np.ones(npoin)
    u = 2 * z                                                            # linear in σ: layer mean = centre value
    T = 10 + z
    S = 35 - z
    E = np.zeros_like(z)
    var = [('ELEVATION Z', 'M'), ('VELOCITY U', 'M/S'), ('VELOCITY V', 'M/S'), ('VELOCITY W', 'M/S'),
           ('TEMPERATURE', 'C'), ('SALINITY', 'PSU'), ('TRACER1', 'UFC')]
    x, y = np.tile(nodes[:, 0], nplan), np.tile(nodes[:, 1], nplan)
    selafin.write(str(tmp_path / 'res3d.slf'), 't', var, x, y, P, np.zeros(npoin * nplan, int),
                  frames=[(0.0, [a.ravel() for a in (z, u, E, E, T, S, E + 1)])], nplan=nplan)
    v2 = [('VELOCITY U', 'M/S'), ('VELOCITY V', 'M/S'), ('WATER DEPTH', 'M'), ('FREE SURFACE', 'M'), ('BOTTOM', 'M')]
    one = np.ones(npoin)
    selafin.write(str(tmp_path / 'res2d.slf'), 't', v2, nodes[:, 0], nodes[:, 1], tris, np.zeros(npoin, int),
                  frames=[(0.0, [one, 0 * one, 5 * one, 0 * one, -5 * one])])
    tel = s3m.read_results3d(str(tmp_path), m)
    k = s3m.kernel_like(tel, {**m, 'eos': {'model': 'linear', 'alpha': 2e-4, 'beta': 7.6e-4, 'T_ref': 10, 'S_ref': 35}})
    sc = (np.arange(4) + 0.5) / 4
    assert np.allclose(k['us'][0], 2 * sc[-1]) and np.allclose(k['ub'][0], 2 * sc[0])
    assert np.allclose(k['T_s'][0], 10 + sc[-1]) and np.allclose(k['S_b'][0], 35 - sc[0])
    assert np.allclose(k['c0'][0], 1.0)
    # Δρ bottom − surface with the kernel's linear EOS: ρ0(−α ΔT + β ΔS) between the layer centres
    d = sc[-1] - sc[0]
    assert np.allclose(k['strat'][0], 1025 * (2e-4 * d + 7.6e-4 * d))
