"""D-Flow FM contrast (FASE 10.8): case files, boundary polylines, map reader and refusals (DB-free, no D-Flow FM)."""
import io
import os

import numpy as np
import pytest

from app.design.services.dflowfm import case as dc
from app.design.services.dflowfm import service as ds
from app.design.services.fem import shallow_water as sw


def _channel(nx=20, ny=3):
    return sw.tri_grid(0.0, 6000.0, nx, np.linspace(0, 600, ny + 1), lambda x, y: 10.0 - 6.0 * x / 6000.0)


def _bnd(c_in=True):
    sig = sw.make_signal({'constituents': [{'name': 'M2', 'amplitude': 1.0, 'phase': 0}], 'ramp': 3600.0})
    return {'x0': {'kind': 'tide', 'signal': sig, 'label': 'mar', 'c_in': [35.0] if c_in else None},
            'x1': {'kind': 'river', 'signal': lambda t: 30.0, 'label': 'río', 'c_in': [0.0] if c_in else None},
            'y0': {'kind': 'wall', 'label': 'y0'}, 'y1': {'kind': 'wall', 'label': 'y1'}}


def _build(**kw):
    nodes, tris, depth, b = _channel()
    args = dict(t_end=12 * 3600.0, n_out=12, eta0=0.0)
    args.update(kw)
    return nodes, tris, depth, b, dc.build(nodes, tris, depth, b, kw.pop('bnd', _bnd()),
                                           {'manning': 0.025, 'h_dry': 0.01, 'nu_t': 1.0, 'coriolis_f': 1e-4},
                                           **{k: v for k, v in args.items() if k != 'bnd'})


def test_net_file_roundtrip():
    from scipy.io import netcdf_file
    nodes, tris, depth, _ = _channel()
    data = dc.net_bytes(nodes[:, :2], tris, -depth)
    f = netcdf_file(io.BytesIO(data), 'r', mmap=False)
    assert np.allclose(f.variables['NetNode_x'][:], nodes[:, 0])
    assert np.allclose(f.variables['NetNode_z'][:], -depth)
    el = f.variables['NetElemNode'][:] - 1
    assert sorted(map(tuple, np.sort(el, 1))) == sorted(map(tuple, np.sort(tris, 1)))
    links = f.variables['NetLink'][:] - 1
    assert len(links) == len(nodes) + len(tris) - 1                  # Euler: V − E + F = 1 for a disc
    assert len(f.variables['BndLink'][:]) == 20 + 21 + 3 + 3      # y0 even row, y1 odd row, sides
    f.close()


def test_boundary_polylines_are_outside_their_side():
    nodes, tris, depth, b, m = _build()
    assert [lb['kind'] for lb in m['liquid']] == ['tide', 'river']
    assert all(lb['n_edges'] == 3 and lb['share'] == 1.0 for lb in m['liquid'])
    lines = m['files']['x0_1.pli'].splitlines()
    assert lines[0] == 'x0_1' and lines[1].split() == ['4', '2']
    xy = np.array([[float(v) for v in ln.split()[:2]] for ln in lines[2:]])
    assert np.allclose(xy[:, 0], -50.0)                             # x = 0 side shifted out by ¼ of a 200 m edge
    assert sorted(xy[:, 1]) == [0.0, 200.0, 400.0, 600.0]
    xr = np.array([[float(v) for v in ln.split()[:2]] for ln in m['files']['x1_1.pli'].splitlines()[2:]])
    assert np.allclose(xr[:, 0], 6050.0)


def test_steering_and_forcing():
    nodes, tris, depth, b, m = _build(tracers=[{'name': 'S', 'D': 1.0, 'decay': 1e-5, 'c0': 30.0}],
                                      wind=lambda t: (5.0, 0.0),
                                      outfalls=[{'xy': [3000, 300], 'Q': 1.0, 'c': [2.0], 'label': 'o'}])
    mdu = m['files']['fm.mdu']
    assert 'NetFile                    = net.nc' in mdu and 'UnifFrictType              = 1' in mdu
    assert 'Izbndpos                   = 1' in mdu and 'Dicouv                     = 1' in mdu
    assert 'TStop                      = 43200' in mdu and 'MapInterval                = 3600' in mdu
    ext = m['files']['fm.ext']
    assert ext.count('quantity = tracerbndc1') == 2 and ext.count('tracerDecayTime = 100000') == 3
    assert 'quantity = initialtracerc1' in ext and 'dataValue = 30' in ext
    assert '[SourceSink]' in ext and 'tracerc1Delta = 2' in ext and 'discharge = 1' in ext
    bc = m['files']['bnd.bc']
    assert 'quantity = waterlevelbnd' in bc and 'quantity = dischargebnd' in bc
    blk = bc.split('quantity = waterlevelbnd')[1].split('[Forcing]')[0].split('\n')[2:]
    rows = np.array([[float(v) for v in r.split()] for r in blk if r.strip()])
    sig = _bnd()['x0']['signal']
    assert rows[0, 0] == 0.0 and rows[-1, 0] > 43200.0 and np.diff(rows[:, 0]).max() <= 60.0
    assert np.allclose(rows[:, 1], [sig(t) for t in rows[:, 0]])
    wnd = np.array([[float(v) for v in r.split()] for r in m['files']['wind.wnd'].splitlines()])
    assert np.allclose(wnd[:, 1], 5.0) and np.allclose(wnd[:, 2], 270.0)   # blowing east = from the west
    assert abs(m['wind_cd'] - sw.wind_drag(5.0)) < 1e-15
    assert abs(m['anglat'] - np.degrees(np.arcsin(1e-4 / (2 * sw.OMEGA)))) < 1e-9


def test_free_side_and_river_split():
    nodes, tris, depth, b = _channel()
    # the river side x1 cut in two pieces by a wall edge in the middle
    x1 = np.asarray(b['x1']).reshape(-1, 2)
    b2 = dict(b)
    b2['x1'] = np.array([x1[0], x1[2]])
    b2['wall_mid'] = np.array([x1[1]])
    bnd = _bnd(c_in=False)
    bnd['x0'] = {'kind': 'free', 'signal': None, 'label': 'libre', 'c_in': None}
    bnd['wall_mid'] = {'kind': 'wall', 'label': 'w'}
    m = dc.build(nodes, tris, depth, b2, bnd, {'manning': 0.03, 'h_dry': 0.01}, t_end=3600.0, n_out=4, eta0=1.0,
                 tracers=[{'name': 'c', 'D': 0.5}])
    kinds = [(lb['side'], lb['kind'], lb['n_edges']) for lb in m['liquid']]
    assert kinds == [('x0', 'free', 3), ('x1', 'river', 1), ('x1', 'river', 1)]
    assert abs(sum(lb['share'] for lb in m['liquid'] if lb['kind'] == 'river') - 1.0) < 1e-12
    assert any('tramos' in n for n in m['notes']) and any('Contorno libre' in n for n in m['notes'])
    assert 'quantity = neumannbnd' in m['files']['fm.ext']
    assert m['files']['fm.ext'].count('tracerbndc1') == 2              # rivers only: the free side has no c_in


def test_refusals():
    nodes, tris, depth, b = _channel()
    with pytest.raises(dc.ModelError, match='difusividad'):
        dc.build(nodes, tris, depth, b, _bnd(), {}, t_end=10.0, n_out=1, eta0=0.0,
                 tracers=[{'D': 1.0}, {'D': 2.0}])
    with pytest.raises(dc.ModelError, match='caudal'):
        dc.build(nodes, tris, depth, b, _bnd(), {}, t_end=10.0, n_out=1, eta0=0.0,
                 outfalls=[{'xy': [0, 0], 'Q': 0.0, 'label': 'x'}])
    with pytest.raises(dc.ModelError, match='viento constante'):
        dc.build(nodes, tris, depth, b, _bnd(), {}, t_end=100.0, n_out=1, eta0=0.0, wind=lambda t: (t, 0.0))
    spec = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water'}}
    ds.check(spec)
    ds.check({**spec, 'material': {'type': 'shallow_water', 'layers': 4}})     # σ layers: service3d
    with pytest.raises(ds.DflowfmError, match='lineal'):
        ds.check({**spec, 'material': {'type': 'shallow_water', 'layers': 4, 'salinity': 35.0, 'eos': 'linear'}})
    with pytest.raises(ds.DflowfmError, match='aguas someras'):
        ds.check({'mesh_source': 'beam', 'material': {}})
    with pytest.raises(ds.DflowfmError, match='apagado'):
        ds.check({**spec, 'loads': [{'label': 'o', 'outfall': {'Q': 1.0, 't_off_s': 10.0}}]})


def test_map_reader_matches_permuted_faces(tmp_path):
    h5py = pytest.importorskip('h5py')
    nodes, tris, depth, _ = _channel(4, 2)
    rng = np.random.default_rng(0)
    pn = rng.permutation(len(nodes))                 # D-Flow FM node k = study node pn[k]
    inv_n = np.argsort(pn)
    pf = rng.permutation(len(tris))                  # D-Flow FM face j = study triangle pf[j]
    faces = inv_n[tris[pf]][:, [0, 2, 1]] + 1        # 1-based, other orientation
    nt = 3
    s1 = rng.normal(size=(nt, len(tris)))
    os.makedirs(tmp_path / 'output')
    with h5py.File(tmp_path / 'output' / 'fm_map.nc', 'w') as f:
        f['time'] = np.arange(nt) * 10.0
        f['mesh2d_node_x'] = nodes[pn, 0]
        f['mesh2d_node_y'] = nodes[pn, 1]
        d = f.create_dataset('mesh2d_face_nodes', data=faces)
        d.attrs['start_index'] = 1
        for k in ('mesh2d_s1', 'mesh2d_waterdepth', 'mesh2d_ucx', 'mesh2d_ucy', 'mesh2d_c1'):
            f[k] = s1[:, pf]
    r = ds.read_map(str(tmp_path), nodes, tris, 1)
    assert np.array_equal(r['s1'], s1) and np.array_equal(r['c'][0], s1)


def test_nodal_matches_the_kernel_average():
    nodes, tris, depth, b = _channel(6, 3)
    grid = sw.SWGrid(nodes, tris, depth, b)
    rng = np.random.default_rng(1)
    H = rng.uniform(0.0, 2.0, (2, len(tris)))
    H[:, :5] = 0.0                                    # dry cells
    s1 = H - depth[tris].mean(1)
    u = rng.normal(size=H.shape)
    cell = {'times': [0.0, 1.0], 's1': s1, 'H': H, 'ucx': u, 'ucy': -u, 'c': [rng.uniform(size=H.shape)]}
    n = ds.nodal(cell, nodes, grid.tris, depth, 0.01)
    wet = H[1] > 0.01
    eta_k, den = grid.node_average(s1[1], wet.astype(float))
    assert np.allclose(np.where(den > 0, eta_k, -depth), n['eta'][1])
    assert np.allclose(grid.node_average(H[1])[0], n['H'][1])
    assert np.allclose(grid.node_average(np.where(wet, u[1], 0.0))[0], n['u'][1])
    budget = ds.cell_budget(cell, n['A'], 1)
    assert abs(budget['volume_m3'] - np.sum(grid.area * H[1])) < 1e-9 * budget['volume_m3']


def test_initial_state_files():
    nodes, tris, depth, b = _channel()
    eta = 0.1 * nodes[:, 0] / 6000.0
    m = dc.build(nodes, tris, depth, b, _bnd(), {'manning': 0.02}, t_end=3600.0, n_out=2, eta0=0.0,
                 tracers=[{'name': 'c', 'D': 1.0}], initial={'eta': eta, 'u': 0.5, 'c': [nodes[:, 1] / 600.0]})
    assert 'IniFieldFile               = fm_ini.ini' in m['files']['fm.mdu']
    ini = m['files']['fm_ini.ini']
    assert 'quantity = waterlevel' in ini and 'quantity = initialvelocityx' in ini and 'initialvelocityy' not in ini
    xyz = np.array([[float(v) for v in r.split()] for r in m['files']['ini_eta.xyz'].splitlines()])
    assert np.allclose(xyz[:, :2], nodes[:, :2]) and np.allclose(xyz[:, 2], eta)
    assert 'dataFile = ini_c1.xyz' in m['files']['fm.ext'] and 'dataValue' not in m['files']['fm.ext']


def test_orthogonality_refuses_right_triangles():
    nodes, tris, depth, b = sw.rect_grid(np.linspace(0, 6000, 11), np.linspace(0, 600, 4))   # shared circumcentres
    o = dc.orthogonality(nodes, tris)
    assert o['max_cos'] == 1.0 and o['n_over_0_5'] > 0
    with pytest.raises(dc.ModelError, match='ortogonal'):
        dc.build(nodes, tris, depth, b, _bnd(), {}, t_end=10.0, n_out=1, eta0=0.0)
    # equilateral triangle pair: orthogonal; an obtuse one: its centre is clipped onto the cell
    P = np.array([[0, 0], [1, 0], [0.5, np.sqrt(3) / 2], [0.5, -np.sqrt(3) / 2]])
    T = np.array([[0, 1, 2], [0, 3, 1]])
    assert dc.orthogonality(P, T)['max_cos'] < 1e-12
    P2 = np.array([[0, 0], [1, 0], [0.5, 0.1]])
    c = dc.cell_centres(P2, np.array([[0, 1, 2]]))[0]
    assert abs(c[1]) < 1e-12 and abs(c[0] - 0.5) < 1e-12           # on the long edge, below the centroid


# ── σ layers (case3d / service3d) ─────────────────────────────────────────────

def _build3d(**kw):
    from app.design.services.dflowfm import case3d as d3
    nodes, tris, depth, b = _channel()
    bnd = kw.pop('bnd', _bnd())
    params = {'manning': 0.025, 'h_dry': 0.01, 'closure': 'constant', 'nu_v': 1e-3, 'kappa_v': 1e-4,
              **kw.pop('params', {})}
    args = dict(t_end=3600.0, n_out=4, eta0=0.0, layers=6, active={'S': 30.0})
    args.update(kw)
    return nodes, tris, depth, b, d3.build3d(nodes, tris, depth, b, bnd, params, **args)


def test_case3d_steering_boundaries_and_sources():
    _, _, _, _, m = _build3d(active={'T': [[0, 15], [10, 10]], 'S': 30.0},
                             bnd={**_bnd(False), 'x0': {**_bnd()['x0'], 'c_in': [12.0, 35.0]},
                                  'x1': {**_bnd()['x1'], 'c_in': [14.0, 0.0]}},
                             outfalls=[{'xy': [3000, 300], 'Q': 1.0, 'c': [25.0, 0.0], 'release': r, 'label': r}
                                       for r in ('bottom', 'column')])
    mdu, ext, bc = m['files']['fm.mdu'], m['files']['fm.ext'], m['files']['bnd.bc']
    for k, v in (('Kmx', '6'), ('Layertype', '1'), ('Idensform', '2'), ('Turbulencemodel', '1'), ('Salinity', '1'),
                 ('Temperature', '1'), ('UnifFrictType', '2'), ('NcMapDataPrecision', 'double')):
        assert any(ln.split('=')[0].strip() == k and ln.split('=')[1].split('#')[0].strip() == v
                   for ln in mdu.splitlines() if '=' in ln), k
    assert 'initialverticaltemperatureprofile' in ext and 'prof_temperature.pli' in m['files']
    assert ext.count('temperaturebnd') == 2 and ext.count('salinitybnd') == 2
    assert 'unit                    = degC' in bc.replace('\t', ' ') or 'degC' in bc
    assert ext.count('zSource') == 1 and '-10000' in ext                       # bottom release; the column has none
    assert m['layers'] == 6 and m['names'][:2] == ['T', 'S'] and m['names_act'] == ['T', 'S']


def test_case3d_refusals():
    with pytest.raises(dc.ModelError):
        _build3d(params={'eos': {'model': 'linear'}})
    with pytest.raises(dc.ModelError):
        _build3d(params={'closure': 'mellor_yamada'})
    with pytest.raises(dc.ModelError):
        _build3d(params={'D_h': 1.0}, tracers=[{'name': 'x', 'D': 2.0}])
    with pytest.raises(dc.ModelError):                                         # inflow without S, profile initial S
        _build3d(bnd={**_bnd(), 'x0': {**_bnd()['x0'], 'c_in': [None]}}, active={'S': [[0, 30], [10, 35]]})
    with pytest.raises(dc.ModelError):
        _build3d(layers=1)
    spec = {'mesh_source': 'domain_2d', 'material': {'type': 'shallow_water', 'layers': 4, 'salinity': 35.0}}
    ds.check(spec)
    with pytest.raises(ds.DflowfmError):
        ds.check({**spec, 'material': {**spec['material'], 'eos': 'linear'}})


def test_case3d_restart_state_shape():
    nodes, tris, depth, b = _channel()
    c = np.full((1, 6, len(tris)), 30.0)
    *_, m = _build3d(initial={'c': c, 'eta': np.zeros(len(tris))})
    assert m['restart']['names'] == ['sa1'] and m['restart']['c'].shape == (1, 6, len(tris))
    with pytest.raises(dc.ModelError):
        _build3d(initial={'c': c[:, :3], 'eta': np.zeros(len(tris))})


def test_flow_elem_inverse_and_kernel_like():
    h5py = pytest.importorskip('h5py')
    from app.design.services.dflowfm import service3d as s3
    nodes, tris, depth, _ = _channel(4, 2)
    rng = np.random.default_rng(1)
    pf = rng.permutation(len(tris))
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, 'm.nc')
        with h5py.File(p, 'w') as f:
            f['FlowElemContour_x'] = nodes[tris[pf][:, [1, 2, 0]], 0]
            f['FlowElemContour_y'] = nodes[tris[pf][:, [1, 2, 0]], 1]
            inv = s3.flow_elem_inverse(f, nodes, tris)
    assert np.array_equal(pf[inv], np.arange(len(tris)))
    nc, L = len(tris), 3
    S = np.broadcast_to(np.arange(L, dtype=float)[None, :, None], (2, L, nc)).copy()
    lay = {'u': np.ones((2, L, nc)), 'v': np.zeros((2, L, nc)), 'S': S}
    cell = {'times': [0.0, 1.0], 's1': np.zeros((2, nc)), 'H': np.full((2, nc), 5.0), 'lay': lay}
    model = {'names_act': ['S'], 'ns': 0, 'n_active': 1, 'eos': {'model': 'unesco'}, 'rho': 1025.0}
    k = s3.kernel_like(cell, model, nodes, tris, depth, 0.01)
    assert np.allclose(k['S_b'], 0.0) and np.allclose(k['S_s'], 2.0) and np.allclose(k['u'], 1.0)
    from app.design.services.fem.sw3d import make_eos
    eos = make_eos({'model': 'unesco'}, 1025.0)
    assert np.allclose(k['strat'], eos(10.0, 0.0) - eos(10.0, 2.0))          # fresher bed: Δρ bottom − surface < 0


def test_contents_compares_change_and_species_mass():
    from app.design.services.dflowfm import service3d as s3
    rows = s3.contents({'T': [100.0, 112.0], 'S': [350.0, 349.0], 'c0': [0.0, 9.9]},
                       [{'name': 'T', 'content_initial': 100.0, 'content_final': 110.0},
                        {'name': 'S', 'content_initial': 350.0, 'content_final': 349.0}],
                       [{'name': 'E', 'mass_final': 10.0}], {'names_act': ['T', 'S']}, [{'name': 'E'}])
    r = {x['key']: x for x in rows}
    assert r['T']['kind'] == 'change' and r['T']['rel'] == pytest.approx(0.2) and r['S']['rel'] == pytest.approx(0.0)
    assert r['c0']['kind'] == 'final' and r['c0']['rel'] == pytest.approx(-0.01)
