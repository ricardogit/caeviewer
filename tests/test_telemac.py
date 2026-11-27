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
                 {**base, 'material': {'type': 'shallow_water', 'layers': 3}},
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
