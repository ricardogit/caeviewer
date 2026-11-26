"""FASE 11.5: extended morphing — FFD control box, feature curves, feature constraints, assembly clearances and
joints that follow the morph (fem/morph.py)."""
from types import SimpleNamespace

import numpy as np
import pytest

from app.design.services import graph_to_solver_spec as g2s
from app.design.services.fem import connectors as cn
from app.design.services.fem import morph as mo
from app.design.services.fem.mesh import FEMMesh


@pytest.fixture(scope='module')
def beam():
    return FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=10, order=2)


@pytest.fixture(scope='module')
def plate():
    return FEMMesh.generate_plate(length=0.2, height=0.1, thickness=0.01, mesh_size=0.008, hole_radius=0.02, order=2)


def _bump(amount=0.003, k=1):
    return {'kind': 'ffd', 'box': [[0.2, -0.01, -0.01], [0.3, 0.035, 0.035]], 'degree': 2,
            'moves': [{'index': [1, 1, k], 'direction': [0, 0, 1]}], 'amount': amount}


def test_ffd_degree_one_reproduces_affine_maps(beam):
    A = np.array([[0.1, 0.02, 0], [0, 0.05, 0.01], [0.03, 0, -0.02]])
    b = np.array([1e-3, 2e-3, 0])
    lo, hi, _ = mo.ffd_box(beam, {})
    moves = [{'index': [i, j, k], 'direction': (A @ (lo + (hi - lo) * np.array([i, j, k])) + b).tolist()}
             for i in range(2) for j in range(2) for k in range(2)]
    U, _ = mo.unit_fields(beam, {'handles': [{'kind': 'ffd', 'degree': 1, 'moves': moves}]})
    assert np.abs(U[0] - (beam.nodes @ A.T + b)).max() < 1e-15


def test_ffd_local_box_is_continuous_and_linear(beam):
    U, _ = mo.unit_fields(beam, {'handles': [_bump(1.0)]})
    outside = (beam.nodes[:, 0] < 0.2) | (beam.nodes[:, 0] > 0.3)
    assert np.abs(U[0][outside]).max() == 0 and np.abs(U[0]).max() > 0.1
    m1, r1 = mo.apply(beam, {'handles': [_bump(0.002)]})
    m2, _ = mo.apply(beam, {'handles': [_bump(0.004)]})
    assert np.abs((m2.nodes - beam.nodes) - 2 * (m1.nodes - beam.nodes)).max() < 1e-15
    assert r1['handles'][0]['kind'] == 'ffd' and r1['min_volume_ratio'] > 0.9
    with pytest.raises(mo.MorphError, match='puntos de control interiores'):
        mo.unit_fields(beam, {'handles': [_bump(1.0, k=2)]})           # a boundary control point of a partial box


def test_feature_curve_profile(beam):
    h = {'kind': 'curve', 'face_set': ['z1'], 'points': [[0.1, 0.0125, 0.025], [0.4, 0.0125, 0.025]],
         'radius': 0.01, 'amount': 0.002}
    ids, d = mo._curve_values(beam, h)
    X = beam.nodes[ids]
    on = (np.abs(X[:, 1] - 0.0125) < 1e-12) & (X[:, 0] >= 0.1) & (X[:, 0] <= 0.4)
    assert np.allclose(d[on], [0, 0, 1])                                # outward normal of z1, full weight on the line
    far = np.abs(X[:, 1] - 0.0125) >= 0.01
    assert np.abs(d[far]).max() == 0
    rho = np.abs(X[:, 1] - 0.0125) / 0.01
    mid = on | ((X[:, 0] > 0.1) & (X[:, 0] < 0.4) & (rho < 1))
    assert np.allclose(d[mid, 2], (1 - rho[mid] ** 2) ** 3)
    out, rep = mo.apply(beam, {'handles': [h]})
    assert rep['max_displacement_m'] == pytest.approx(0.002)


def test_hole_constraint_keeps_the_diameter(plate):
    stretch = {'handles': [{'kind': 'translate', 'face_set': ['right'], 'direction': [1, 0, 0], 'amount': 0.05}],
               'anchors': ['left']}
    free, _ = mo.apply(plate, stretch)
    held, rep = mo.apply(plate, {**stretch, 'constraints': [{'kind': 'hole', 'face_set': ['hole']}]})
    f = mo.feature(plate, {'kind': 'hole', 'face_set': ['hole']}, 0)
    assert np.ptp(mo._circle_radii(free.nodes[f['ids']], f['axis'])) > 4e-3          # without it: an ellipse
    c = rep['constraints'][0]
    assert c['kind'] == 'hole' and c['max_radius_change_m'] < 1e-10 and abs(c['radius_m'] - 0.02) < 1e-8
    with pytest.raises(mo.MorphError, match='a la vez parámetro y restricción'):
        mo.unit_fields(plate, {'handles': [{'kind': 'normal', 'face_set': ['hole'], 'amount': 1}],
                               'constraints': [{'kind': 'hole', 'face_set': ['hole']}]})
    with pytest.raises(mo.MorphError, match='no son un agujero'):
        mo.feature(plate, {'kind': 'hole', 'face_set': ['top']}, 0)


def test_flat_straight_rigid_constraints(beam):
    m, rep = mo.apply(beam, {'handles': [_bump(0.003)],
                             'constraints': [{'kind': 'flat', 'face_set': ['z1'], 'label': 'cara'},
                                             {'kind': 'straight', 'face_set': ['fixed']}]})
    flat, straight = rep['constraints']
    assert flat['label'] == 'cara' and flat['flatness_m'] < 1e-9
    assert straight['affine_residual_m'] < 1e-9
    m0, _ = mo.apply(beam, {'handles': [_bump(0.003)]})
    z1 = np.unique(beam.face_sets['z1'])
    assert np.ptp(m0.nodes[z1, 2]) > 1e-4                                 # the bump alone bulges z1
    bend = {'kind': 'ffd', 'degree': 2, 'amount': 0.002,
            'moves': [{'index': [2, j, k], 'direction': [0, 0, 1]} for j in range(3) for k in range(3)]}
    _, rep = mo.apply(beam, {'handles': [bend], 'constraints': [{'kind': 'rigid', 'face_set': ['tip']}]})
    assert rep['constraints'][0]['rigid_residual_m'] < 1e-7               # second order in the rotation
    with pytest.raises(mo.MorphError, match='no son planas'):
        mo.feature(FEMMesh.generate_plate(mesh_size=0.02, hole_radius=0.02), {'kind': 'flat', 'face_set': ['hole']}, 0)
    with pytest.raises(mo.MorphError, match='desconocido'):
        mo.feature(beam, {'kind': 'round', 'face_set': ['z1']}, 0)


def _stack(n=3):
    parts = []
    for i in range(n):
        b = FEMMesh.generate_cantilever(length=0.02, width=0.02, height=0.01, n_along_length=4, order=2)
        parts.append((FEMMesh(b.nodes + [0, 0, 0.01 * i], b.elements, face_sets=b.face_sets,
                              node_sets=b.node_sets), f'b{i}_'))
    return cn.merge_meshes(parts)


def test_stack_up_follows_rigidly():
    S = _stack()
    thicken = {'handles': [{'kind': 'normal', 'face_set': ['b0_z1'], 'amount': 0.002}]}
    with pytest.raises(mo.MorphError, match='conservar holguras'):
        mo.unit_fields(S, thicken)
    m, rep = mo.apply(S, {**thicken, 'keep_clearances': True})
    for i, (z0, z1) in enumerate(((0, 0.012), (0.012, 0.022), (0.022, 0.032))):
        assert np.allclose(m.nodes[np.unique(S.face_sets[f'b{i}_z0']), 2], z0, atol=1e-15)
        assert np.allclose(m.nodes[np.unique(S.face_sets[f'b{i}_z1']), 2], z1, atol=1e-15)
    assert rep['handles'][0]['bodies'] == {'1': 'driven', '2': 'rigid', '3': 'rigid'}
    assert rep['constraints'][-1]['kind'] == 'clearance' and rep['constraints'][-1]['max_gap_change_m'] < 1e-15
    # a body held by an anchor deforms instead: its bottom follows, its top stays
    m, rep = mo.apply(S, {**thicken, 'keep_clearances': True, 'anchors': ['b0_z0', 'b1_z1']})
    assert rep['handles'][0]['bodies']['2'] == 'deforms'
    assert np.allclose(m.nodes[np.unique(S.face_sets['b1_z0']), 2], 0.012, atol=1e-12)
    assert np.allclose(m.nodes[np.unique(S.face_sets['b1_z1']), 2], 0.02, atol=1e-15)


def test_joint_points_follow_the_morph():
    from app.design.services.fem.kernel import FEMKernel

    def spec(L, morph=None):
        s = {'mesh_source': 'cantilever', 'tier': 1,
             'mesh_params': {'length': L, 'width': 0.025, 'height': 0.025, 'n_along_length': 12, 'order': 2},
             'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
             'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
             'couplings': [{'ref': 'r', 'face_set': 'tip', 'kind': 'rigid', 'point': [L + 0.05, 0.0125, 0.0125]}],
             'loads': [{'reference': 'r', 'force': [0, 0, -1000.0]}]}
        if morph:
            s['morph'] = {'handles': morph}
        return s
    k = FEMKernel()
    a = k.solve_sync(spec(0.5, [{'kind': 'translate', 'face_set': ['tip'], 'direction': [1, 0, 0], 'amount': 0.1}]))
    b = k.solve_sync(spec(0.6))
    assert a['summary']['mesh']['morph']['followed_points'] == 1
    assert a['summary']['connections']['couplings'][0]['point_m'] == pytest.approx([0.65, 0.0125, 0.0125])
    ua, ub = (np.asarray(r['displacement'])[:, 2].min() for r in (a, b))
    assert ua / ub - 1 == pytest.approx(0, abs=2e-4)
    spec2 = {'welds': [{'points': [[0.25, 0.0125, 0.025]]}], 'connectors': [{'kind': 'solid_bolt', 'point': [0.1, 0, 0]}]}
    m = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=4, order=1)
    disp = np.tile([0.001, 0, 0], (m.n_nodes, 1))
    out, n = mo.follow_points(spec2, m.nodes, m.elements, disp)
    assert n == 2 and out['welds'][0]['points'][0] == pytest.approx([0.251, 0.0125, 0.025])
    assert spec2['welds'][0]['points'][0] == [0.25, 0.0125, 0.025]          # the input spec is not modified


def test_unit_fields_stay_linear_with_constraints(plate):
    morph = {'handles': [{'kind': 'translate', 'face_set': ['right'], 'direction': [1, 0, 0], 'amount': 0.01},
                         {'kind': 'normal', 'face_set': ['front'], 'amount': 0.002}],
             'anchors': ['left'], 'constraints': [{'kind': 'hole', 'face_set': ['hole']}]}
    U, _ = mo.unit_fields(plate, morph)
    m, _ = mo.apply(plate, morph, U=U)
    assert np.abs(m.nodes - plate.nodes - (0.01 * U[0] + 0.002 * U[1])).max() < 1e-15


def _geo(**props):
    return SimpleNamespace(label='G', node_type='GEOMETRY', properties=props)


def test_graph_morph_kinds_and_constraints():
    ctx = {'geometry_id': None}
    spec = {}
    g2s._morph(spec, ctx, _geo(
        morphs=[{'label': 'bulto', 'kind': 'ffd', 'amount_mm': 3, 'ffd_degree': 2,
                 'box_x0': 200, 'box_y0': -10, 'box_z0': -10, 'box_x1': 300, 'box_y1': 35, 'box_z1': 35,
                 'ffd_points': [{'i': 1, 'j': 1, 'k': 1, 'dx': 0, 'dy': 0, 'dz': 1}, {'i': 1, 'j': 1}]},
                {'label': 'nervio', 'kind': 'curve', 'amount_mm': 2, 'face_set': ['z1'], 'radius_mm': 10,
                 'curve_points': [{'x': 100, 'y': 12.5, 'z': 25}, {'x': 400, 'y': 12.5, 'z': 25}]}],
        morph_constraints=[{'kind': 'flat', 'face_set': 'y0'}], morph_keep_clearances=True,
        morph_clearance_tol_mm=0.5))
    ffd, curve = spec['morph']['handles']
    assert ffd == {'label': 'bulto', 'kind': 'ffd', 'amount': 0.003, 'degree': 2,
                   'box': [[0.2, -0.01, -0.01], [0.3, 0.035, 0.035]],
                   'moves': [{'index': [1, 1, 1], 'direction': [0.0, 0.0, 1.0]}]}
    assert curve['points'] == [[0.1, 0.0125, 0.025], [0.4, 0.0125, 0.025]] and curve['radius'] == pytest.approx(0.01)
    assert 'direction' not in curve
    assert spec['morph']['constraints'] == [{'label': 'r1', 'kind': 'flat', 'face_set': ['y0']}]
    assert spec['morph']['keep_clearances'] is True and spec['morph']['clearance_tol'] == pytest.approx(5e-4)
    for bad in ({'kind': 'ffd', 'amount_mm': 1, 'box_x0': 1, 'ffd_points': [{'i': 1, 'j': 1, 'k': 1, 'dz': 1}]},
                {'kind': 'ffd', 'amount_mm': 1},
                {'kind': 'curve', 'amount_mm': 1, 'face_set': ['z1'], 'curve_points': [{'x': 1, 'y': 2, 'z': 3}]}):
        with pytest.raises(g2s.GraphSpecError):
            g2s._morph({}, ctx, _geo(morphs=[bad]))
    with pytest.raises(g2s.GraphSpecError, match='desconocido'):
        g2s._morph({}, ctx, _geo(morphs=[{'kind': 'normal', 'amount_mm': 1, 'face_set': ['z1']}],
                                 morph_constraints=[{'kind': 'round', 'face_set': ['z1']}]))
