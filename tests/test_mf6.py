"""FASE 10.8: MODFLOW 6 adapter (grid on the study box, face conditions, head file, contrast).

Model building / reading are DB-free; the solve test needs mf6 (local or the caeviewer-mf6 Docker image) and is
skipped otherwise.
"""
import struct

import numpy as np
import pytest

from app.design.services.fem.mesh import FEMMesh
from app.design.services.mf6 import model as mm, service as svc


def _mesh(nx=6, ny=2, nz=2, L=60.0):
    return FEMMesh.generate_grid(np.linspace(0, L, nx + 1), np.linspace(0, 10, ny + 1), np.linspace(0, 10, nz + 1),
                                 order=2)


def _spec(m, **kw):
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'physics': ['darcy'],
         'material': {'type': 'porous_medium', 'K': 1e-4},
         'bcs': [{'face_set': 'x0', 'hydraulic_head': 10.0}, {'face_set': 'x1', 'hydraulic_head': 4.0}], 'loads': []}
    s.update(kw)
    return s


def test_grid_follows_the_study_mesh_and_mf_order():
    m = _mesh()
    g = mm.Grid(mm.grid_lines(m, mm.box_of(m)))
    assert g.n == (6, 2, 2)
    assert g.mf(0, 0, 0) == (2, 2, 1)                     # bottom-south-west cell: last layer, last row, column 1
    assert g.cell_of([59.9, 9.9, 9.9]) == (5, 1, 1)
    g2 = mm.Grid(mm.grid_lines(m, mm.box_of(m), refine=2))
    assert g2.n == (12, 4, 4)


def test_box_check_rejects_other_shapes():
    ring = FEMMesh.generate_ring(inner_radius=10.0, outer_radius=20.0, thickness=5.0, mesh_size=3.0, order=1)
    with pytest.raises(mm.ModelError):
        mm.box_of(ring)


def test_face_conditions_become_half_cell_ghb_and_wel():
    m = _mesh()
    spec = _spec(m, material={'type': 'porous_medium', 'K': [1e-4, 2e-4, 1e-5]},
                 loads=[{'face_set': 'z1', 'recharge': 1e-8},
                        {'face_set': 'z1', 'leakage': {'conductance': 1e-6, 'head': 12.0}},
                        {'well': {'rate': 1e-3, 'point': [35.0, 5.0, 5.0]}}])
    mod = mm.build(m, spec)
    ghb = mod['files']['gwf.ghb'].splitlines()
    heads = [ln for ln in ghb if ln.strip().endswith('head')]
    assert len(heads) == 2 * 2 * 2                         # 4 cell faces on x0 and on x1
    lay, row, col, h, cond = heads[0].split()[:5]
    assert float(cond) == pytest.approx(1e-4 * 25.0 / 5.0)  # K_x A / (Δx / 2): A = 5 × 5, Δx = 10
    leak = [ln for ln in ghb if ln.strip().endswith('leakage')]
    C = float(leak[0].split()[4])
    assert C == pytest.approx(1.0 / (1.0 / (1e-6 * 50.0) + 2.5 / (1e-5 * 50.0)))   # A = 10 × 5, Δz/2 = 2.5, K_z
    wel = mod['files']['gwf.wel']
    assert '-0.001 well' in wel and mod['wells'] == [(3, 1, 1)]
    rch = [ln for ln in wel.splitlines() if ln.strip().endswith('recharge')]
    assert len(rch) == 6 * 2 and float(rch[0].split()[3]) == pytest.approx(1e-8 * 50.0)
    assert 'STO6' not in mod['files']['gwf.nam']


def test_unsupported_inputs():
    m = _mesh()
    with pytest.raises(mm.ModelError):
        mm.build(m, _spec(m, bcs=[{'face_set': 'x0', 'hydraulic_head': 1.0, 'history': [[0, 1], [10, 2]]}]))
    with pytest.raises(mm.ModelError):                    # rotated material axes
        mm.build(m, _spec(m, material={'type': 'porous_medium', 'K': [1e-4, 1e-5, 1e-5], 'axis_1': [1, 1, 0],
                                       'axis_2': [-1, 1, 0]}))
    with pytest.raises(mm.ModelError):
        mm.build(m, _spec(m, time={'t_end': 100.0, 'n_steps': 4}))     # transient without S_s
    with pytest.raises(svc.MF6Error):
        svc.check({'material': {'type': 'linear_elastic_isotropic'}, 'physics': ['structural']})


def test_head_file_reader(tmp_path):
    m = _mesh(nx=3, ny=2, nz=2)
    g = mm.Grid(mm.grid_lines(m, mm.box_of(m)))
    H = np.arange(12, dtype=float).reshape(3, 2, 2)
    with open(tmp_path / 'gwf.hds', 'wb') as f:
        for kstp, t in ((1, 5.0), (2, 9.0)):
            for lay in (1, 2):
                k = 2 - lay
                vals = (H[:, :, k] * kstp)[:, ::-1].T          # (row, col), row 1 = max y
                f.write(struct.pack('<iidd16siii', kstp, 1, t, t, b'            HEAD', 3, 2, lay))
                f.write(vals.astype('<f8').tobytes())
    out = mm.read_heads(str(tmp_path / 'gwf.hds'), g)
    assert [t for t, _ in out] == [5.0, 9.0]
    assert np.array_equal(out[0][1], H) and np.array_equal(out[1][1], 2 * H)
    lin = mm.interpolate(g, out[0][1], g.centres())
    assert np.allclose(lin, H.ravel())


def test_command_selection(monkeypatch, tmp_path):
    monkeypatch.setenv('MF6_COMMAND', 'mymf6')
    assert svc.command(str(tmp_path)) == ['mymf6']
    monkeypatch.delenv('MF6_COMMAND')
    monkeypatch.setattr(svc.shutil, 'which', lambda n: 'docker' if n == 'docker' else None)
    assert svc.command(str(tmp_path))[-1] == '/opt/conda/bin/mf6'
    monkeypatch.setattr(svc.shutil, 'which', lambda n: None)
    assert svc.available()['available'] is False


@pytest.mark.skipif(not svc.available()['available'], reason='MODFLOW 6 not available (mf6 / caeviewer-mf6)')
def test_linear_head_is_exact_in_both_codes(tmp_path):
    from app.design.services.fem.kernel import FEMKernel
    m = _mesh()
    spec = _spec(m, material={'type': 'porous_medium', 'K': 1e-4,
                              'K_zones': [{'box': [[20, 0, 0], [40, 10, 10]], 'K': 1e-5}]})
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    model = mm.build(mesh, spec)
    info = svc.run_mf6(model, str(tmp_path))
    info['discrepancy'] = mm.read_budget_discrepancy(info['lst'])
    heads = mm.read_heads(info['hds'], model['grid'])
    h = np.asarray(res['extra_fields']['h'])
    out = svc.build_result(mesh, model, heads, (None, [h]), spec, info)
    c = out['summary']['contrast']
    assert c['rel_max'] < 1e-8
    assert out['summary']['mesh_hash'] == res['summary']['mesh_hash']
    # the nodal field is the trilinear interpolation of the cell heads: exact away from the K jumps (x 20, 40)
    x = mesh.nodes[:, 0]
    away = (np.abs(x - 20) > 5) & (np.abs(x - 40) > 5)
    assert 'dh' in out['extra_fields'] and np.abs(out['extra_fields']['dh'][away]).max() < 1e-6


# ── GWT (aquifer transport) ──────────────────────────────────────────────────────────────────────────────────────
def _tspec(m, **kw):
    s = {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'physics': ['transport'],
         'material': {'type': 'scalar_transport', 'velocity': {'run_id': 'r'},
                      'porous': {'porosity': 0.3, 'alpha_L': 2.0, 'alpha_T': 0.2},
                      'species': [{'name': 'A', 'D': 1e-9, 'decay': 1e-7, 'retardation': 2.0},
                                  {'name': 'B', 'D': 1e-9}]},
         'bcs': [{'face_set': 'x0', 'concentration': 5.0, 'species': 'A'}],
         'loads': [{'point_source': {'point': [30.0, 5.0, 5.0], 'rate': 1e-6}, 'species': 'B'}],
         'time': {'t_end': 1e6, 'n_steps': 20, 'scheme': 'be', 'n_output': 4}}
    s.update(kw)
    return s


def test_gwt_model_files_follow_the_transport_study():
    from app.design.services.mf6 import gwt
    m = _mesh()
    model = gwt.build(m, _spec(m), _tspec(m))
    f = model['files']
    assert 'gwt6 gwt0.nam gwt0' in f['mfsim.nam'] and 'GWF6-GWT6 gwf_gwt1.exg gwf gwt1' in f['mfsim.nam']
    assert 'ims6 gwt.ims gwt0 gwt1' in f['mfsim.nam']
    assert 'AUXILIARY conc0 conc1' in f['gwf.ghb']
    rows = [ln.split() for ln in f['gwf.ghb'].splitlines() if ln.strip()[:1].isdigit()]
    assert {(r[5], r[6]) for r in rows if r[2] == '1'} == {('5', '0')}          # x0 rows (column 1): A enters at 5
    assert {(r[5], r[6]) for r in rows if r[2] == '6'} == {('0', '0')}          # x1 outflow face
    assert 'ghb AUX conc0' in f['gwt0.ssm'] and 'ghb AUX conc1' in f['gwt1.ssm']
    mst = f['gwt0.mst']
    assert 'FIRST_ORDER_DECAY' in mst and 'SORPTION LINEAR' in mst and 'decay_sorbed' in mst
    assert 'distcoef\n    CONSTANT 0.3' in mst                                    # Kd = (R − 1) n_e with ρ_b 1
    assert 'SORPTION' not in f['gwt1.mst'] and 'porosity\n    CONSTANT 0.3' in f['gwt1.mst']
    assert 'alh\n    CONSTANT 2' in f['gwt0.dsp'] and 'ath1\n    CONSTANT 0.2' in f['gwt0.dsp']
    assert 'SCHEME TVD' in f['gwt0.adv']
    assert 'SRC6' in f['gwt1.nam'] and 'SRC6' not in f['gwt0.nam']
    src = [ln.split() for ln in f['gwt1.src'].splitlines() if ln.strip()[:1].isdigit()]
    assert len(src) == 1 and float(src[0][3]) == 1e-6
    assert '1000000 20 1.0' in f['sim.tdis'] and 'FREQUENCY 5' in f['gwt0.oc']
    fixed = gwt.build(m, _spec(m), _tspec(m), settings={'inlet': 'fixed'})
    assert 'CNC6' in fixed['files']['gwt0.nam'] and fixed['n_cnc'] == 4
    assert 'conc0' in fixed['files']['gwf.ghb'] and 'ghb AUX conc0' in fixed['files']['gwt0.ssm']


def test_gwt_unsupported_inputs():
    from app.design.services.mf6 import gwt
    m = _mesh()
    bad = [
        {'material': {**_tspec(m)['material'], 'velocity': [1e-5, 0, 0]}},
        {'material': {**_tspec(m)['material'], 'porous': None}},
        {'time': None},
        {'time': {'t_end': 1e6, 'n_steps': 20, 'dt_growth': 1.1}},
        {'loads': [{'species_flux': 1e-6, 'face_set': 'x1', 'species': 'A'}]},
        {'bcs': [{'face_set': 'x0', 'concentration': 1.0, 'history': [[0, 1], [1, 0]]}]},
    ]
    for kw in bad:
        with pytest.raises(mm.ModelError):
            gwt.build(m, _spec(m), _tspec(m, **kw))
    inj = _spec(m, loads=[{'well': {'rate': -1e-4, 'point': [30.0, 5.0, 5.0]}}])
    with pytest.raises(mm.ModelError, match='inyección'):
        gwt.build(m, inj, _tspec(m))
    with pytest.raises(svc.MF6Error):
        svc.check(_tspec(m, time=None))
    svc.check(_tspec(m))


def test_kernel_integral_is_exact_for_quadratic_fields():
    m = _mesh()
    x = m.nodes[:, 0]
    assert abs(svc.kernel_integral(m, x ** 2) - 60.0 ** 3 / 3 * 100.0) < 1e-6
    assert abs(svc.kernel_integral(FEMMesh.generate_grid(np.linspace(0, 60, 7), np.linspace(0, 10, 3),
                                                         np.linspace(0, 10, 3), order=1), np.ones(63)) - 6000.0) < 1e-9


@pytest.mark.skipif(not svc.available()['available'], reason='MODFLOW 6 not available (mf6 / caeviewer-mf6)')
def test_gwt_point_source_mass_is_exact(tmp_path):
    """Stagnant column (equal heads on x0 / x1: nothing leaves), conservative tracer from a point source:
    Σ n_e c V = q t in MODFLOW."""
    import os
    from app.design.services.mf6 import gwt
    m = _mesh(nx=12)
    sp = _tspec(m, bcs=[], loads=[{'point_source': {'point': [20.0, 5.0, 5.0], 'rate': 1e-6}, 'species': 'B'}],
                time={'t_end': 2e5, 'n_steps': 10, 'scheme': 'be', 'n_output': 2})
    sp['material']['species'] = [{'name': 'B', 'D': 1e-9}]
    flow = _spec(m, bcs=[{'face_set': 'x0', 'hydraulic_head': 10.0}, {'face_set': 'x1', 'hydraulic_head': 10.0}])
    model = gwt.build(m, flow, sp)
    info = svc.run_mf6(model, str(tmp_path))
    rec = mm.read_heads(os.path.join(str(tmp_path), 'gwt0.ucn'), model['grid'], b'CONCENTRATION')
    assert [round(t) for t, _ in rec] == [100000, 200000]
    V = np.einsum('i,j,k->ijk', *model['grid'].d)
    assert abs(0.3 * float(np.sum(rec[-1][1] * V)) / (1e-6 * 2e5) - 1) < 1e-8
    assert info['version']


def test_contrast_hash_includes_the_settings():
    assert svc.run_hash('abc') == svc.run_hash('abc', None) == svc.run_hash('abc', {})
    assert svc.run_hash('abc', {'inlet': 'fixed'}) != svc.run_hash('abc')
    assert svc.run_hash('abc', {'refine': 2, 'inlet': 'fixed'}) == svc.run_hash('abc', {'inlet': 'fixed', 'refine': 2})


# ── DISV (domains that are not a box) ────────────────────────────────────────────────────────────────────────────
def _l_mesh():
    from app.design.services.fem import tet_batch as tb
    m0 = FEMMesh.generate_grid(np.linspace(0, 30, 7), np.linspace(0, 30, 7), np.linspace(0, 4, 3), order=1)
    cen = m0.nodes[m0.elements].mean(1)
    E = m0.elements[~((cen[:, 0] > 10) & (cen[:, 1] > 10))]
    used = np.unique(E)
    remap = -np.ones(len(m0.nodes), int)
    remap[used] = np.arange(len(used))
    X, E = m0.nodes[used], remap[E]
    bf = tb.boundary_faces(E)
    P = X[bf[:, :3]]
    fs = {'lake': bf[np.all(np.abs(P[:, :, 0] - 30) < 1e-9, 1)], 'top': bf[np.all(np.abs(P[:, :, 2] - 4) < 1e-9, 1)]}
    return FEMMesh(X, E, face_sets=fs, canonical=True)


def _annulus(r1=5.0, r2=20.0, nr=8, nt=8, b=2.0):
    def sector(P):
        return np.column_stack([P[:, 0] * np.cos(P[:, 1]), P[:, 0] * np.sin(P[:, 1]), P[:, 2]])
    return FEMMesh.generate_grid(np.linspace(r1, r2, nr + 1), np.linspace(0, np.pi / 2, nt + 1), [0, b], order=2,
                                 transform=sector)


def test_disv_on_a_box_is_the_dis_grid():
    from scipy.spatial import cKDTree
    m = _mesh()
    spec = _spec(m, loads=[{'face_set': 'z1', 'recharge': 1e-8}])
    md = mm.build(m, spec)
    mv = mm.build(m, spec, {'grid': 'disv', 'cells': [6, 2, 2]})
    g = mv['grid']
    assert g.kind == 'DISV' and g.n == (12, 2)
    d, _ = cKDTree(md['grid'].centres()).query(g.centres())
    assert d.max() < 1e-6                                            # footprint union round-off (1e-8 m)
    assert np.allclose(g.area, 50.0) and np.allclose(g.volumes().sum(), 60 * 10 * 10)
    assert 'gwf.disv' in mv['files'] and 'DISV6' in mv['files']['gwf.nam'] and 'NCPL 12' in mv['files']['gwf.disv']
    assert (mv['n_ghb'], mv['n_wel']) == (md['n_ghb'], md['n_wel'])
    assert sorted(r[2] for r in mv['ghb']) == pytest.approx(sorted(r[2] for r in md['ghb']), rel=1e-7)
    assert mm._cid(g, (3, 1)) == '2 4'


def test_disv_l_shape_cells_cover_the_footprint():
    m = _l_mesh()
    g, box = mm.make_grid(m, {'cells': [6, 6, 2]})
    assert box is None and g.kind == 'DISV'
    assert g.area.sum() == pytest.approx(30 * 30 - 20 * 20, rel=1e-12)
    for ids in g.cells:                                              # clockwise rings
        P = g.verts[ids]
        assert 0.5 * np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]) < 0
    E = g.boundary_edges()
    L = sum(np.linalg.norm(g.verts[a] - g.verts[b]) for _, a, b in E)
    assert L == pytest.approx(4 * 30 - 2 * 20 + 2 * 20 - 0, rel=1e-12)    # the L's perimeter: 120 m
    model = mm.build(m, _spec(m, bcs=[{'face_set': 'lake', 'hydraulic_head': 3.0}],
                              loads=[{'face_set': 'top', 'recharge': 1e-8}]))
    A_lake = sum(r[2] for r in model['ghb']) / 1e-4 * 2.5               # Σ K A / (Δ/2) with Δ = 5 m
    assert A_lake == pytest.approx(10 * 4, rel=1e-12)
    assert sum(r[1] for r in model['wel']) == pytest.approx(1e-8 * 500, rel=1e-12)


def test_disv_sloping_base_and_linear_interpolation():
    def tr(P):
        return np.column_stack([P[:, 0], P[:, 1], 10.0 - (2.0 + 0.1 * P[:, 0]) * (1 - P[:, 2])])
    m = FEMMesh.generate_grid(np.linspace(0, 40, 9), np.linspace(0, 10, 3), np.linspace(0, 1, 3), order=2, transform=tr)
    g, _ = mm.make_grid(m, {'cells': [8, 2, 3]})
    assert g.kind == 'DISV'
    assert np.allclose(g.top, 10.0) and np.allclose(g.bot, 10.0 - (2.0 + 0.1 * g.cen[:, 0]), atol=1e-12)
    f = lambda P: 1.0 + 0.3 * P[:, 0] - 0.2 * P[:, 1] + 0.5 * P[:, 2]     # noqa: E731
    H = f(g.centres())
    assert np.abs(g.interpolate(H, m.nodes) - f(m.nodes)).max() < 1e-9   # linear incl. the outer half cells


def test_disv_curved_walls_and_refusals():
    m = _annulus()
    g, _ = mm.make_grid(m, {'cells': [10, 10, 1]})
    model = mm.build(m, _spec(m, bcs=[{'face_set': 'x0', 'hydraulic_head': 1.0},
                                      {'face_set': 'x1', 'hydraulic_head': 2.0}]))
    inner = [r for r in model['ghb'] if r[4] == 'x0']
    outer = [r for r in model['ghb'] if r[4] == 'x1']
    assert inner and outer and len(inner) + len(outer) == model['n_ghb']
    # a slab with a cavity: a vertical line crosses it twice
    s = FEMMesh.generate_grid(np.linspace(0, 10, 6), np.linspace(0, 2, 2), np.linspace(0, 6, 7), order=1)
    cen = s.nodes[s.elements].mean(1)
    cav = FEMMesh(s.nodes, s.elements[~((cen[:, 0] > 2) & (cen[:, 0] < 8) & (cen[:, 2] > 2) & (cen[:, 2] < 4))],
                  canonical=True)
    with pytest.raises(mm.ModelError, match='un solo valor'):
        mm.make_grid(cav, {})
    with pytest.raises(mm.ModelError, match='caja'):
        mm.make_grid(_annulus(), {'grid': 'dis'})


def test_gwt_refuses_disv_flow():
    from app.design.services.mf6 import gwt
    m = _annulus()
    fs = _spec(m, bcs=[{'face_set': 'x0', 'hydraulic_head': 1.0}, {'face_set': 'x1', 'hydraulic_head': 2.0}])
    ts = _tspec(m, bcs=[{'face_set': 'x0', 'concentration': 5.0, 'species': 'A'}], loads=[])
    with pytest.raises(mm.ModelError, match='DISV'):
        gwt.build(m, fs, ts, 0.3, None)


@pytest.mark.skipif(not svc.available()['available'], reason='MODFLOW 6 not available (mf6 / caeviewer-mf6)')
def test_disv_solve_matches_dis_on_a_box(tmp_path):
    m = _mesh()
    spec = _spec(m, loads=[{'face_set': 'z1', 'recharge': 1e-7}])
    out = []
    for i, st in enumerate(({}, {'grid': 'disv', 'cells': [6, 2, 2]})):
        model = mm.build(m, spec, st)
        w = tmp_path / str(i)
        w.mkdir()
        info = svc.run_mf6(model, str(w))
        out.append((model, mm.read_heads(info['hds'], model['grid'])[-1][1]))
    (md, hd), (mv, hv) = out
    nd = mm.interpolate(md['grid'], hd, m.nodes)
    nv = mm.interpolate(mv['grid'], hv, m.nodes)
    assert np.abs(nd - nv).max() < 1e-6 * np.ptp(nd)
