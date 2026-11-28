"""FASE 11.4 joints: adhesive, spot / seam welds, solid bolt with pretension section, pair review, bolt detection."""
from types import SimpleNamespace

import numpy as np
import pytest

from app.design.services import graph_to_solver_spec as g2s
from app.design.services.fem import connectors as cn
from app.design.services.fem.kernel import FEMKernel
from app.design.services.fem.mesh import FEMMesh

E, NU = 70e9, 0.3
MAT = {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 2700}


def grid(x, y, z, n, order=2):
    return FEMMesh.generate_grid(np.linspace(*x, n[0] + 1), np.linspace(*y, n[1] + 1), np.linspace(*z, n[2] + 1),
                                 order=order)


def inline(m, **kw):
    return {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
            'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()},
            'physics': ['structural'], 'material': MAT, 'tier': 2, **kw}


ROLLERS = [{'face_set': 'a_x0', 'dofs': [0], 'values': [0]}, {'face_set': 'a_y0', 'dofs': [1], 'values': [0]},
           {'face_set': 'b_x0', 'dofs': [0], 'values': [0]}, {'face_set': 'b_y0', 'dofs': [1], 'values': [0]}]


def _butt():
    a = grid((0, .02), (0, .02), (0, .04), (3, 3, 4))
    b = grid((0, .02), (0, .02), (.04, .08), (4, 4, 5))
    return cn.merge_meshes([(a, 'a_'), (b, 'b_')])


def test_adhesive_butt_joint_exact():
    m = _butt()
    F, t, Ea = 1000.0, 2e-4, 3e9
    spec = inline(m, bcs=[{'face_set': 'a_z0', 'dofs': [2], 'values': [0]}] + ROLLERS,
                  loads=[{'face_set': 'b_z1', 'force': [0, 0, F]}],
                  adhesives=[{'label': 'cola', 'a': ['b_z0'], 'b': ['a_z1'], 'thickness': t, 'E': Ea, 'nu': 0.4}])
    r = FEMKernel().solve_sync(spec)
    u = np.asarray(r['displacement']).reshape(-1, 3)
    A = 0.02 ** 2
    top = np.unique(np.asarray(m.face_sets['b_z1']))
    exact = 2 * F * 0.04 / (E * A) + F * t / (Ea * A)        # two bars + the layer in series
    assert u[top, 2].mean() == pytest.approx(exact, rel=1e-7)
    ad = r['summary']['connections']['adhesives'][0]
    assert ad['force_N'][2] == pytest.approx(-F, rel=1e-9)  # force on A (pulled back by B)
    assert ad['max_normal_stress_Pa'] == pytest.approx(F / A, rel=1e-3)
    assert ad['min_normal_stress_Pa'] == pytest.approx(F / A, rel=1e-3)
    assert ad['area_m2'] == pytest.approx(A, rel=1e-12)
    assert ad['kn_Pa_m'] == pytest.approx(Ea / t)
    assert r['summary']['equilibrium_error'] < 1e-9
    assert {'adh_sn', 'adh_tau'} <= {f['key'] for f in r['summary']['extra_fields']}


def test_adhesive_shear_translation():
    """B translated rigidly in x against A held: layer shear force = kt · δ · A."""
    m = _butt()
    t, Ea, nu, d = 2e-4, 3e9, 0.4, 1e-6
    spec = inline(m, bcs=[{'face_set': 'a_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                          {'face_set': 'b_z1', 'dofs': [0, 1, 2], 'values': [d, 0, 0]}],
                  loads=[], adhesives=[{'label': 'cola', 'a': ['b_z0'], 'b': ['a_z1'], 'thickness': t, 'E': Ea,
                                        'nu': nu}])
    spec['material'] = {**MAT, 'E': 1e17}                  # (almost) rigid blocks: the whole δ goes into the layer
    r = FEMKernel().solve_sync(spec)
    ad = r['summary']['connections']['adhesives'][0]
    kt = Ea / (2 * (1 + nu)) / t
    assert abs(ad['force_N'][0]) == pytest.approx(kt * d * 0.02 ** 2, rel=1e-3)
    assert ad['max_shear_stress_Pa'] == pytest.approx(kt * d, rel=1e-3)
    assert abs(ad['normal_force_N']) < 1e-3 * abs(ad['force_N'][0])


def _lap():
    p1 = grid((0, .04), (0, .02), (0, .002), (16, 8, 1))
    p2 = grid((.02, .06), (0, .02), (.002, .004), (12, 6, 1))
    return cn.merge_meshes([(p1, 'a_'), (p2, 'b_')])


def test_spot_weld_transmits_the_load():
    m = _lap()
    spec = inline(m, bcs=[{'face_set': 'a_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'b_x1', 'force': [500, 0, 0]}],
                  welds=[{'label': 'P', 'kind': 'spot', 'a': ['b_z0'], 'b': ['a_z1'], 'diameter': .005,
                          'points': [[.03, .01, .002]]}])
    r = FEMKernel().solve_sync(spec)
    w = r['summary']['connections']['welds'][0]
    assert w['force_N'][0] == pytest.approx(-500, rel=1e-8)   # all of the load goes through the one weld
    assert w['shear_force_N'] == pytest.approx(500, rel=1e-6)
    assert w['nugget_area_m2'] == pytest.approx(np.pi * 0.0025 ** 2)
    assert w['shear_stress_Pa'] == pytest.approx(500 / w['nugget_area_m2'])
    assert r['summary']['equilibrium_error'] < 1e-9


def test_two_spot_welds_share_the_load():
    m = _lap()
    spec = inline(m, bcs=[{'face_set': 'a_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'b_x1', 'force': [500, 0, 0]}],
                  welds=[{'label': 'P', 'kind': 'spot', 'a': ['b_z0'], 'b': ['a_z1'], 'diameter': .005,
                          'points': [[.03, .005, .002], [.03, .015, .002]]}])
    r = FEMKernel().solve_sync(spec)
    ws = r['summary']['connections']['welds']
    assert len(ws) == 2
    assert sum(w['force_N'][0] for w in ws) == pytest.approx(-500, rel=1e-8)
    assert ws[0]['shear_force_N'] == pytest.approx(ws[1]['shear_force_N'], rel=1e-2)   # symmetric about y = 10 mm


def test_seam_weld_line_load():
    m = _lap()
    spec = inline(m, bcs=[{'face_set': 'a_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'b_x1', 'force': [500, 0, 0]}],
                  welds=[{'label': 'C', 'kind': 'seam', 'a': ['b_z0'], 'b': ['a_z1'], 'width': .004,
                          'points': [[.03, 0, .002], [.03, .02, .002]]}])
    r = FEMKernel().solve_sync(spec)
    w = r['summary']['connections']['welds'][0]
    assert w['length_m'] == pytest.approx(0.02)
    assert w['line_load_N_m'] == pytest.approx(500 / 0.02, rel=1e-8)
    assert w['max_line_load_N_m'] >= w['line_load_N_m']
    assert len(w['profile']) >= 2


def test_full_size_weld_equals_tie():
    """A seam covering the whole overlap = the tie of the same faces."""
    m = _lap()
    base = inline(m, bcs=[{'face_set': 'a_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'b_x1', 'force': [500, 0, 300]}])
    rt = FEMKernel().solve_sync({**base, 'ties': [{'label': 't', 'master': ['a_z1'], 'slave': ['b_z0']}]})
    rw = FEMKernel().solve_sync({**base, 'welds': [{'label': 'C', 'kind': 'seam', 'a': ['b_z0'], 'b': ['a_z1'],
                                                    'width': .05, 'points': [[.03, -.01, .002], [.03, .03, .002]]}]})
    ut, uw = np.asarray(rt['displacement']), np.asarray(rw['displacement'])
    assert np.abs(uw - ut).max() <= 1e-10 * np.abs(ut).max()


def test_weld_without_faces_in_the_nugget_is_an_error():
    m = _lap()
    spec = inline(m, bcs=[{'face_set': 'a_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'b_x1', 'force': [500, 0, 0]}],
                  welds=[{'label': 'P', 'kind': 'spot', 'a': ['b_z0'], 'b': ['a_z1'], 'diameter': .005,
                          'points': [[.005, .01, .002]]}])        # outside the overlap: no B face below
    with pytest.raises(cn.ConnectorError, match='está a'):
        FEMKernel().solve_sync(spec)


def test_solid_bolt_clamped_bar():
    bar = grid((0, .01), (0, .01), (0, .1), (2, 2, 10))
    P = 5000.0
    spec = inline(bar, bcs=[{'face_set': 'z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                            {'face_set': 'z1', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[], connectors=[{'label': 'M10', 'kind': 'solid_bolt', 'point': [.005, .005, .052],
                                         'axis': [0, 0, 1], 'preload': P}])
    r = FEMKernel().solve_sync(spec)
    c = r['summary']['connections']['connectors'][0]
    assert c['axial_force_N'] == pytest.approx(P, rel=1e-9)
    assert c['area_m2'] == pytest.approx(1e-4, rel=1e-9)
    assert c['axial_stress_Pa'] == pytest.approx(P / 1e-4, rel=1e-9)
    assert c['bending_moment_Nm'] < 1e-5 * P * 0.01        # jagged element-face cut
    # both halves stretched, cut opens by δ = P L / (E A) (lateral clamps make it slightly stiffer)
    assert c['shortening_m'] == pytest.approx(P * 0.1 / (E * 1e-4), rel=0.05)
    assert r['summary']['equilibrium_error'] < 1e-9


def test_solid_bolt_axis_from_shank_face():
    import gmsh  # noqa: F401  (pytest.importorskip below covers the Gmsh-only tests)
    from app.design.services.assembly.samples import bolted_plates, face_at
    mesh, _, info = bolted_plates(h=5.0, order=1, bolt=True)
    shank = face_at(info, 'bolt', 'cylinder', [30, 20, 8], tol=1.5)
    g = cn.bolt_axis(mesh, shank)
    assert abs(abs(g['axis'][2]) - 1) < 1e-6
    assert g['radius'] == pytest.approx(0.005, rel=2e-3)
    assert np.linalg.norm(g['origin'][:2] - [0.03, 0.02]) < 1e-5


def test_preload_without_clamped_parts_is_an_error():
    bar = grid((0, .01), (0, .01), (0, .1), (2, 2, 10))
    spec = inline(bar, bcs=[{'face_set': 'z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'z1', 'force': [0, 0, 1.0]}],
                  connectors=[{'label': 'M10', 'kind': 'solid_bolt', 'point': [.005, .005, .052],
                               'axis': [0, 0, 1], 'preload': 5000.0}])
    with pytest.raises(cn.ConnectorError):
        FEMKernel().solve_sync(spec)


def test_pairs_select_body_pairs():
    a = grid((0, .02), (0, .02), (0, .02), (2, 2, 2))
    b = grid((0, .02), (0, .02), (.02, .04), (3, 3, 2))
    c = grid((0, .02), (0, .02), (.04, .06), (2, 2, 2))
    m = cn.merge_meshes([(a, 'a_'), (b, 'b_'), (c, 'c_')])
    from app.design.services.assembly.service import mesh_pairs
    pairs = mesh_pairs(m)
    assert len(pairs) == 2
    assert all(p['area_mm2'] == pytest.approx(400, rel=1e-9) for p in pairs)
    assert all(p['max_gap_mm'] < 1e-9 for p in pairs)
    base = inline(m, bcs=[{'face_set': 'a_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'c_z1', 'force': [0, 0, 100]}])
    r = FEMKernel().solve_sync({**base, 'ties': [{'label': 't', 'auto': True,
                                                  'pairs': [[['a_z1'], ['b_z0']], [['b_z1'], ['c_z0']]]}]})
    assert r['summary']['connections']['n_bodies'] == 3
    with pytest.raises(cn.ConnectorError):           # c is left unattached → unsupported body
        FEMKernel().solve_sync({**base, 'ties': [{'label': 't', 'auto': True, 'pairs': [[['a_z1'], ['b_z0']]]}]})
    with pytest.raises(cn.ConnectorError):           # a and c do not touch
        FEMKernel().solve_sync({**base, 'ties': [{'label': 't', 'auto': True, 'pairs': [[['a_z0'], ['c_z1']]]}]})


# ── bolt detection (Gmsh OCC plates) ─────────────────────────────────────────

gmsh = pytest.importorskip('gmsh')


@pytest.fixture(scope='module')
def through():
    from app.design.services.assembly.samples import bolted_plates
    return bolted_plates(h=5.0, order=1)


def test_detect_through_bolt(through):
    from app.design.services.assembly.holes import connector_props, propose_bolts
    mesh, faces, info = through
    (p,) = propose_bolts(faces)
    assert p['kind'] == 'through' and p['bolt'] == 'M10' and p['hole_diameter_mm'] == pytest.approx(11.0, abs=0.05)
    assert p['grip_mm'] == pytest.approx(16.0, abs=0.05)
    assert sorted(p['solids']) == [1, 2]
    assert abs(abs(p['axis'][2]) - 1) < 1e-6
    assert p['preload_kN'] == pytest.approx(0.7 * 640 * 58 / 1000, rel=1e-3)
    assert info['surfaces'][p['head_faces'][0]][1] == 'plane' and info['surfaces'][p['nut_faces'][0]][1] == 'plane'
    zs = sorted([info['surfaces'][p['head_faces'][0]][2][2], info['surfaces'][p['nut_faces'][0]][2][2]])
    assert zs == pytest.approx([0.0, 16.0], abs=0.05)
    props = connector_props(p)
    assert props['connector_type'] == 'bolt' and props['diameter_mm'] == 10 and props['washer_d_mm'] == 20


def test_detect_tapped_bolt():
    from app.design.services.assembly.holes import propose_bolts
    from app.design.services.assembly.samples import bolted_plates
    mesh, faces, info = bolted_plates(h=5.0, order=1, tapped=True)
    (p,) = propose_bolts(faces)
    assert p['kind'] == 'tapped' and p['bolt'] == 'M10' and p['nut_faces'] == []
    assert info['surfaces'][p['thread_faces'][0]][:2] == ('B', 'cylinder')


def test_no_bolt_in_a_single_part(through):
    from app.design.services.assembly.holes import propose_bolts
    mesh, faces, info = through
    assert propose_bolts([f for f in faces if f['solid'] == 1]) == []


def test_mesh_pairs_on_plates(through):
    from app.design.services.assembly.service import mesh_pairs
    mesh, faces, info = through
    (p,) = mesh_pairs(mesh)
    assert p['area_mm2'] == pytest.approx(60 * 40 - np.pi * 5.5 ** 2, rel=0.01)
    names = {info['surfaces'][k][0] + str(info['surfaces'][k][2][2]) for side in p['face_sets'] for k in side[:1]}
    assert names == {'A8.0', 'B8.0'}


# ── graph mapping ───────────────────────────────────────────────────────────

def _node(label, node_type='CONNECTOR', **props):
    return SimpleNamespace(label=label, node_type=node_type, properties=props)


def test_graph_joint_nodes():
    ctx = {'geometry_id': None, 'normals': None, 'n_refs': 0, 'couplings': []}
    spec = {}
    g2s._connector_node(ctx, _node('P', connector_type='spot_weld', face_set='b_z0', face_set_b='a_z1',
                                   diameter_mm=5, weld_points=[{'x': 30, 'y': 10, 'z': 2}]), spec)
    g2s._connector_node(ctx, _node('C', connector_type='seam_weld', face_set='b_z0', face_set_b='a_z1', width_mm=4,
                                   path_points=[{'x': 30, 'y': 0, 'z': 2}, {'x': 30, 'y': 20, 'z': 2}]), spec)
    g2s._connector_node(ctx, _node('Cola', connector_type='adhesive', face_set='b_z0', face_set_b='a_z1',
                                   thickness_mm=0.2, E_GPa=3, nu=0.4), spec)
    g2s._connector_node(ctx, _node('M10', connector_type='solid_bolt', face_set='S16', preload=20,
                                   preload_unit='kN'), spec)
    g2s._connector_node(ctx, _node('T', connector_type='tie', pairs=[[['a_z1'], ['b_z0']]]), spec)
    spot, seam = spec['welds']
    assert spot == {'label': 'P', 'a': ['b_z0'], 'b': ['a_z1'], 'kind': 'spot', 'points': [[0.03, 0.01, 0.002]],
                    'diameter': pytest.approx(0.005)}
    assert seam['kind'] == 'seam' and seam['width'] == pytest.approx(0.004) and len(seam['points']) == 2
    assert spec['adhesives'][0]['thickness'] == pytest.approx(2e-4) and spec['adhesives'][0]['E'] == 3e9
    assert spec['connectors'][0] == {'label': 'M10', 'kind': 'solid_bolt', 'shank': ['S16'], 'preload': 20000.0}
    assert spec['ties'][0]['pairs'] == [[['a_z1'], ['b_z0']]]
    with pytest.raises(g2s.GraphSpecError):
        g2s._connector_node(ctx, _node('x', connector_type='spot_weld', face_set='a', face_set_b='b',
                                       diameter_mm=5), spec)
    with pytest.raises(g2s.GraphSpecError):
        g2s._connector_node(ctx, _node('x', connector_type='seam_weld', face_set='a', face_set_b='b', width_mm=4,
                                       path_points=[{'x': 1, 'y': 2, 'z': 3}]), spec)


def test_graph_bolt_washer():
    ctx = {'geometry_id': None, 'normals': None, 'n_refs': 0, 'couplings': []}
    spec = {}
    g2s._connector_node(ctx, _node('M10', connector_type='bolt', face_set='A_z0', face_set_b='B_z1', diameter_mm=10,
                                   washer_d_mm=20, washer_side='a', point_x=30, point_y=20, point_z=0,
                                   b_point_x=30, b_point_y=20, b_point_z=16), spec)
    a, b = ctx['couplings']
    assert a['radius'] == pytest.approx(0.01) and 'radius' not in b
    with pytest.raises(g2s.GraphSpecError):          # a washer needs the bolt axis point
        g2s._connector_node(ctx, _node('M10', connector_type='bolt', face_set='A_z0', face_set_b='B_z1',
                                       diameter_mm=10, washer_d_mm=20), spec)


def test_joints_are_exported_and_block_other_tools():
    from app.design.services.fem.export_deck import check_spec
    from app.design.services.inputs import compat
    spec = inline(_lap(), bcs=[{'face_set': 'a_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'b_x1', 'force': [500, 0, 0]}],
                  adhesives=[{'label': 'c', 'a': ['b_z0'], 'b': ['a_z1'], 'thickness': 2e-4, 'E': 3e9}])
    check_spec(spec)                                   # exported since the joint mapping (validate_export_joints)
    assert any(i['kind'] == 'connections_unsupported' for i in compat.check(spec, 'topology'))
    assert compat.check(spec, 'run') == []
