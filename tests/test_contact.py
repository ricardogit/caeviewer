"""Contact with separation and Coulomb friction (fem/contact.py) + graph mapping and rejections."""
from types import SimpleNamespace

import numpy as np
import pytest

from app.design.services import graph_to_solver_spec as g2s
from app.design.services.fem import connectors as cn
from tests.test_connectors import E, NU, grid, inline, solve

P = 1e6


def blocks(order):
    a = grid((0, .05), (0, .05), (0, .02), (4, 4, 2), order)
    b = grid((0, .05), (0, .05), (.02, .04), (3, 5, 2), order)
    return cn.merge_meshes([(a, 'A_'), (b, 'B_')])


def contact(res):
    return res['summary']['connections']['contacts'][0]


def disp(res):
    return np.asarray(res['displacement'])


@pytest.mark.parametrize('order', [1, 2])
def test_patch_test_non_matching(order):
    m = blocks(order)
    ezz = -P / E
    exact = np.c_[-NU * ezz * m.nodes[:, 0], -NU * ezz * m.nodes[:, 1], ezz * m.nodes[:, 2]]
    r = solve(inline(m, bcs=[{'face_set': ['A_x0', 'B_x0'], 'dofs': [0], 'values': [0]},
                             {'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
                             {'face_set': 'A_z0', 'dofs': [2], 'values': [0]}],
                     loads=[{'face_set': 'B_z1', 'pressure': P}], contacts=[{'auto': True}]))
    k = contact(r)
    assert np.abs(disp(r) - exact).max() < 1e-3 * abs(ezz * .04)
    assert k['n_closed'] == k['n_slave_nodes']
    assert k['normal_force_N'] == pytest.approx(P * .05 ** 2, rel=1e-9)
    assert k['max_penetration_m'] < 1e-12
    assert r['summary']['equilibrium_error'] < 1e-9
    assert set(r['extra_fields']) >= {'cpress', 'cstatus'}


def test_friction_slip_and_stick():
    m, mu = blocks(1), 0.3
    N = P * .05 ** 2
    bcs = [{'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
           {'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
           {'face_set': 'B_z1', 'dofs': [0], 'values': [1e-4]}]
    r = solve(inline(m, bcs=bcs, loads=[{'face_set': 'B_z1', 'pressure': P}],
                     contacts=[{'master': 'A_z1', 'slave': 'B_z0', 'friction': mu}]))
    k = contact(r)
    assert r['summary']['connections']['contact_solution']['converged']
    assert k['n_slip'] == k['n_slave_nodes']
    assert -k['force_on_slave_N'][0] == pytest.approx(mu * N, rel=1e-6)
    pull = [{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
            {'face_set': 'B_z1', 'dofs': [0, 1], 'values': [2e-8, 0]}]
    r = solve(inline(m, bcs=pull, loads=[{'face_set': 'B_z1', 'pressure': P}],
                     contacts=[{'master': 'A_z1', 'slave': 'B_z0', 'friction': mu}]))
    t = solve(inline(m, bcs=pull, loads=[{'face_set': 'B_z1', 'pressure': P}],
                     ties=[{'master': 'A_z1', 'slave': 'B_z0'}]))
    k = contact(r)
    assert k['n_stick'] == k['n_slave_nodes'] and k['max_stick_utilisation'] < 1
    assert np.abs(disp(r) - disp(t)).max() < 1e-9 * np.abs(disp(t)).max()


def test_lift_off_equals_free_body():
    beam = grid((0, .2), (0, .02), (.02, .04), (10, 2, 2))
    base = grid((.05, .2), (0, .02), (0, .02), (6, 2, 2))
    m = cn.merge_meshes([(beam, 'V_'), (base, 'K_')])
    r = solve(inline(m, bcs=[{'face_set': 'V_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                             {'face_set': 'K_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                     loads=[{'face_set': 'V_x1', 'force': [0, 0, 500.0]}],
                     contacts=[{'master': 'K_z1', 'slave': 'V_z0', 'friction': 0.2}]))
    alone = solve(inline(beam, bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                         loads=[{'face_set': 'x1', 'force': [0, 0, 500.0]}]))
    assert contact(r)['n_closed'] == 0 and contact(r)['max_open_gap_m'] > 0
    assert np.abs(disp(r)[:beam.n_nodes] - disp(alone)).max() < 1e-10 * np.abs(disp(alone)).max()


def test_bolted_joint_preload_and_separation():
    top = grid((0, .04), (0, .04), (.01, .02), (3, 3, 2))
    bot = grid((0, .04), (0, .04), (0, .01), (2, 2, 2))
    m = cn.merge_meshes([(top, 'T_'), (bot, 'B_')])
    Pb = 1e4
    spec = dict(bcs=[{'reference': 'nut', 'dofs': list(range(6)), 'values': [0] * 6}],
                contacts=[{'master': 'B_z1', 'slave': 'T_z0', 'friction': 0.2}],
                couplings=[{'ref': 'head', 'face_set': 'T_z1', 'kind': 'rigid', 'point': [.02, .02, .02]},
                           {'ref': 'nut', 'face_set': 'B_z0', 'kind': 'rigid', 'point': [.02, .02, 0.0]}],
                connectors=[{'kind': 'bolt', 'a': 'head', 'b': 'nut', 'diameter': 0.008, 'preload': Pb}])

    def bolt(res):
        return res['summary']['connections']['connectors'][0]['axial_force_N']

    r = solve(inline(m, **spec))
    assert bolt(r) == pytest.approx(Pb, rel=1e-9)
    assert contact(r)['normal_force_N'] == pytest.approx(Pb, rel=1e-9)
    F = 0.5 * Pb
    r = solve(inline(m, **spec, loads=[{'face_set': 'T_z1', 'force': [0, 0, F]}]))
    assert Pb < bolt(r) < Pb + F                                   # stiffness ratio Φ in (0, 1)
    assert bolt(r) - contact(r)['normal_force_N'] == pytest.approx(F, rel=1e-6)
    F = 3 * Pb
    r = solve(inline(m, **spec, loads=[{'face_set': 'T_z1', 'force': [0, 0, F]}]))
    assert contact(r)['n_closed'] == 0 and bolt(r) == pytest.approx(F, rel=1e-9)


def test_frictionless_unsupported_body_is_an_error():
    m = blocks(1)
    with pytest.raises(cn.ConnectorError, match='apoyo'):
        solve(inline(m, bcs=[{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                     loads=[{'face_set': 'B_z1', 'pressure': P}],
                     contacts=[{'master': 'A_z1', 'slave': 'B_z0'}]))


def _node(label, node_type='CONNECTOR', **props):
    return SimpleNamespace(label=label, node_type=node_type, properties=props)


def test_graph_contact_node():
    ctx = {'geometry_id': None, 'normals': None, 'n_refs': 0, 'couplings': []}
    spec = {}
    g2s._connector_node(ctx, _node('C', connector_type='contact', friction=0.2, load_steps=3), spec)
    g2s._connector_node(ctx, _node('C2', connector_type='contact', tie_mode='faces', face_set='A_z1',
                                   slave_face_set='B_z0', search_mm=0.5, load_steps=2), spec)
    assert spec['contacts'][0] == {'label': 'C', 'friction': 0.2, 'auto': True}
    assert spec['contacts'][1]['master'] == ['A_z1'] and spec['contacts'][1]['slave'] == ['B_z0']
    assert spec['contacts'][1]['friction'] == 0.0 and spec['contacts'][1]['search'] == pytest.approx(5e-4)
    assert spec['contact_settings'] == {'load_steps': 3}
    with pytest.raises(g2s.GraphSpecError):
        g2s._connector_node(ctx, _node('x', connector_type='contact', friction=-1), spec)
    with pytest.raises(g2s.GraphSpecError):
        g2s._connector_node(ctx, _node('x', connector_type='contact', tie_mode='faces', face_set='a'), spec)


def test_contact_exported_but_rejected_by_tools():
    from app.design.services.fem.export_deck import write_deck
    from app.design.services.fem.kernel import FEMKernel
    spec = inline(blocks(1), contacts=[{'auto': True, 'friction': 0.25}])
    mesh, _ = FEMKernel()._build_mesh(spec)
    inp, bdf = write_deck(mesh, spec, 'inp'), write_deck(mesh, spec, 'bdf')
    assert '*CONTACT PAIR' in inp and '*FRICTION' + chr(10) + '0.25' in inp and 'BCSET = 1' in bdf and 'BCTSET*' in bdf
    assert cn.has_connections(spec)                    # topology / ROM / uncertainty / adaptive → 422
