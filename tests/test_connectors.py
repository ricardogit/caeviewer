"""Ties, couplings, springs and bolts (fem/connectors.py) + graph mapping and rejections."""
from types import SimpleNamespace

import numpy as np
import pytest

from app.design.services import graph_to_solver_spec as g2s
from app.design.services.fem import connectors as cn
from app.design.services.fem.kernel import FEMKernel
from app.design.services.fem.mesh import FEMMesh

E, NU = 210e9, 0.3
G = E / (2 * (1 + NU))


def grid(x, y, z, n, order=1):
    return FEMMesh.generate_grid(np.linspace(*x, n[0] + 1), np.linspace(*y, n[1] + 1), np.linspace(*z, n[2] + 1),
                                 order=order)


def inline(mesh, **spec):
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850.0},
         'bcs': [], 'loads': [], 'tier': 2}
    s.update(spec)
    return s


def solve(spec):
    return FEMKernel().solve_sync(spec)


def coupling(res, ref):
    return next(c for c in res['summary']['connections']['couplings'] if c['ref'] == ref)


# ── tie ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('order', [1, 2])
@pytest.mark.parametrize('tie', [{'master': 'A_x1', 'slave': 'B_x0'}, {'master': 'B_x0', 'slave': 'A_x1'},
                                 {'auto': True}])
def test_mortar_patch_test(order, tie):
    a = grid((0, .1), (0, .05), (0, .05), (4, 2, 3), order)
    b = grid((.1, .2), (0, .05), (0, .05), (3, 4, 1), order)
    m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
    P = 1e5
    exx = P / .05 ** 2 / E
    exact = np.c_[exx * m.nodes[:, 0], -NU * exx * m.nodes[:, 1], -NU * exx * m.nodes[:, 2]]
    res = solve(inline(m, bcs=[{'face_set': 'A_x0', 'dofs': [0], 'values': [0]},
                               {'face_set': ['A_y0', 'B_y0'], 'dofs': [1], 'values': [0]},
                               {'face_set': ['A_z0', 'B_z0'], 'dofs': [2], 'values': [0]}],
                       loads=[{'face_set': 'B_x1', 'force': [P, 0, 0]}], ties=[tie]))
    err = np.abs(np.asarray(res['displacement']) - exact).max() / (exx * .2)
    assert err < (3e-4 if order == 2 else 1e-4)
    t = res['summary']['connections']['ties'][0]
    assert abs(abs(t['force_N'][0]) - P) < 1e-6 * P
    assert res['summary']['connections']['n_bodies'] == 2


def test_unsupported_body_and_single_body_tie():
    a = grid((0, .1), (0, .05), (0, .05), (2, 1, 1))
    b = grid((.2, .3), (0, .05), (0, .05), (2, 1, 1))               # not touching: nothing ties it
    m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
    spec = inline(m, bcs=[{'face_set': 'A_x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                  loads=[{'face_set': 'B_x1', 'force': [1, 0, 0]}], ties=[{'auto': True}])
    with pytest.raises(ValueError, match='contacto'):
        solve(spec)
    spec['ties'] = []
    spec['couplings'] = [{'ref': 'r', 'face_set': 'A_x1', 'kind': 'rigid'}]
    with pytest.raises(ValueError, match='apoyo'):
        solve(spec)
    one = grid((0, .1), (0, .05), (0, .05), (2, 1, 1))
    with pytest.raises(ValueError, match='un solo cuerpo'):
        solve(inline(one, bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], ties=[{'auto': True}]))


# ── couplings, spring, bolt ─────────────────────────────────────────────────

L, B, H = 0.3, 0.02, 0.02
FIX = {'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}


def beam():
    return grid((0, L), (0, B), (0, H), (12, 2, 2), 2)


@pytest.mark.parametrize('kind', ['rigid', 'distributing'])
def test_remote_force_offset_equals_force_plus_moment(kind):
    m = beam()
    cpl = {'ref': 'tip', 'face_set': 'x1', 'kind': kind}
    c0 = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'force': [0, 0, -100.0]}], couplings=[cpl]))
    cen = np.asarray(coupling(c0, 'tip')['point_m'])
    p = cen + [0.0, 0.02, 0.0]
    r1 = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'force': [0, 0, -100.0]}],
                      couplings=[{**cpl, 'point': p.tolist()}]))
    r2 = solve(inline(m, bcs=[FIX], couplings=[cpl], loads=[{'reference': 'tip', 'force': [0, 0, -100.0],
                                                             'moment': np.cross(p - cen, [0, 0, -100.0]).tolist()}]))
    u1, u2 = np.asarray(r1['displacement']), np.asarray(r2['displacement'])
    assert np.abs(u1 - u2).max() < 1e-9 * np.abs(u2).max()
    s = r1['summary']
    assert np.abs(np.asarray(s['applied_load_N']) + np.asarray(s['reaction_N'])).max() < 1e-6


def test_pure_moment_and_prescribed_rotation():
    m = beam()
    I = B * H ** 3 / 12
    r = solve(inline(m, bcs=[FIX], loads=[{'reference': 'tip', 'moment': [0, 10.0, 0]}],
                     couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid'}]))
    th = coupling(r, 'tip')['rotation_rad'][1]
    assert abs(th / (10.0 * L / (E * I)) - 1) < 0.02
    r = solve(inline(m, bcs=[FIX, {'reference': 'tip', 'dofs': [4], 'values': [0.01]}],
                     couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': 'distributing'}]))
    c = coupling(r, 'tip')
    assert abs(c['rotation_rad'][1] - 0.01) < 1e-12
    assert abs(c['reaction']['values'][0] / (E * I * 0.01 / L) - 1) < 0.02


def test_spring_to_ground_exact():
    m = beam()
    cpl = [{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid'}]
    load = [{'reference': 'tip', 'force': [0, 0, -100.0]}]
    f = -coupling(solve(inline(m, bcs=[FIX], loads=load, couplings=cpl)), 'tip')['displacement_m'][2] / 100.0
    k = 1e5
    r = solve(inline(m, bcs=[FIX], loads=load, couplings=cpl,
                     connectors=[{'kind': 'spring', 'a': 'tip', 'stiffness': [0, 0, k, 0, 0, 0]}]))
    d = -coupling(r, 'tip')['displacement_m'][2]
    assert abs(d / (f * 100.0 / (1 + f * k)) - 1) < 1e-8
    assert abs(r['summary']['connections']['connectors'][0]['force_N'][2] - k * d) < 1e-6


@pytest.mark.parametrize('k1', ['rigid', 'distributing'])
@pytest.mark.parametrize('k2', ['rigid', 'distributing'])
def test_couplings_sharing_faces(k1, k2):
    """A remote load and a spring on the same faces (two reference points): finite, consistent, in equilibrium."""
    m = beam()
    r = solve(inline(m, bcs=[FIX], loads=[{'reference': 'p', 'moment': [0, 10.0, 0]}],
                     couplings=[{'ref': 'p', 'face_set': 'x1', 'kind': k1}, {'ref': 'q', 'face_set': 'x1', 'kind': k2}],
                     connectors=[{'kind': 'spring', 'a': 'q', 'stiffness': [0, 0, 1e5, 0, 0, 0]}]))
    p, q = coupling(r, 'p'), coupling(r, 'q')
    assert np.all(np.isfinite(r['displacement']))
    assert abs(p['rotation_rad'][1] - q['rotation_rad'][1]) < 1e-9 * abs(p['rotation_rad'][1])
    assert r['summary']['equilibrium_error'] < 1e-8
    # a rigid coupling on a fully supported face stays at rest
    r = solve(inline(m, bcs=[FIX], loads=[{'face_set': 'x1', 'force': [0, 0, -100.0]}],
                     couplings=[{'ref': 'g', 'face_set': 'x0', 'kind': k1}, {'ref': 't', 'face_set': 'x1', 'kind': k2}],
                     connectors=[{'kind': 'spring', 'a': 'g', 'b': 't', 'stiffness': [0, 0, 1e4, 0, 0, 0]}]))
    assert np.abs(coupling(r, 'g')['displacement_m']).max() == 0.0
    assert r['summary']['equilibrium_error'] < 1e-8


def _bolted_blocks():
    a = grid((0, .04), (0, .04), (0, .02), (2, 2, 1))
    b = grid((0, .04), (0, .04), (.08, .1), (2, 2, 1))
    m = cn.merge_meshes([(a, 'A_'), (b, 'B_')])
    cpl = [{'ref': 'a', 'face_set': 'A_z1', 'kind': 'rigid', 'point': [.02, .02, .02]},
           {'ref': 'b', 'face_set': 'B_z0', 'kind': 'rigid', 'point': [.02, .02, .08]}]
    return m, cpl


def test_bolt_stiffness_exact():
    m, cpl = _bolted_blocks()
    d, Lb = 0.012, 0.06
    A, I = np.pi * d ** 2 / 4, np.pi * d ** 4 / 64
    base = dict(bcs=[{'face_set': 'A_z0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                     {'reference': 'a', 'dofs': list(range(6)), 'values': [0] * 6}], couplings=cpl,
                connectors=[{'kind': 'bolt', 'a': 'a', 'b': 'b', 'diameter': d}])
    for load, k, ex in (({'force': [0, 0, 1e4]}, 2, 1e4 * Lb / (E * A)),
                        ({'force': [1e3, 0, 0]}, 0, 1e3 * Lb ** 3 / (3 * E * I) + 1e3 * Lb / (cn.SHEAR_K * G * A)),
                        ({'moment': [0, 0, 50.0]}, 5, 50.0 * Lb / (G * 2 * I))):
        c = coupling(solve(inline(m, **base, loads=[{'reference': 'b', **load}])), 'b')
        assert abs((c['displacement_m'] + c['rotation_rad'])[k] / ex - 1) < 1e-8


def test_bolt_preload_exact_and_self_equilibrated():
    top = grid((0, .04), (0, .04), (.01, .02), (3, 3, 1))
    bot = grid((0, .04), (0, .04), (0, .01), (2, 2, 1))
    m = cn.merge_meshes([(top, 'T_'), (bot, 'B_')])
    P = 1e4
    r = solve(inline(m, bcs=[{'reference': 'nut', 'dofs': list(range(6)), 'values': [0] * 6}], ties=[{'auto': True}],
                     couplings=[{'ref': 'head', 'face_set': 'T_z1', 'kind': 'rigid', 'point': [.02, .02, .02]},
                                {'ref': 'nut', 'face_set': 'B_z0', 'kind': 'rigid', 'point': [.02, .02, 0.0]}],
                     connectors=[{'kind': 'bolt', 'a': 'head', 'b': 'nut', 'diameter': 0.008, 'preload': P}]))
    b = r['summary']['connections']['connectors'][0]
    assert abs(b['axial_force_N'] / P - 1) < 1e-9
    assert np.abs(r['summary']['reaction_N']).max() < 1e-7 * P
    assert b['shortening_m'] > 0


def test_unsupported_physics_rejected():
    m = beam()
    spec = inline(m, bcs=[FIX], couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid'}],
                  loads=[{'reference': 'tip', 'force': [0, 0, -1.0]}])
    assert cn.has_connections(spec)
    spec['material'] = {**spec['material'], 'type': 'elastoplastic_vonmises', 'yield_strength': 2.5e8}
    with pytest.raises(cn.ConnectorError):
        cn.check_supported(spec)
    from app.design.services.fem.export_deck import ExportError, check_spec
    with pytest.raises(ExportError, match='isótropo'):
        check_spec(spec)
    spec['material']['type'] = 'linear_elastic_isotropic'
    check_spec(spec)                                   # assemblies are exported (tests/test_export_deck.py)


# ── graph mapping ───────────────────────────────────────────────────────────

def _node(label, node_type='BC', **props):
    return SimpleNamespace(label=label, node_type=node_type, properties=props)


def test_graph_remote_bc_and_load():
    ctx = {'geometry_id': None, 'normals': None, 'n_refs': 0, 'couplings': []}
    e = g2s._bc_node_to_entry(ctx, _node('Giro', bc_type='remote_displacement', face_set='tip',
                                         remote_dofs=[0, 4], ux_mm=2, ry_deg=90))
    assert e['reference'] == 'rp1' and e['dofs'] == [0, 4]
    assert e['values'] == pytest.approx([0.002, np.pi / 2])
    assert ctx['couplings'][0] == {'ref': 'rp1', 'label': 'Giro', 'face_set': ['tip'], 'kind': 'rigid'}
    ld = g2s._load_node_to_entry(ctx, _node('Remota', 'LOAD', load_type='remote_force', magnitude=2, unit='kN',
                                            dir_x=0, dir_y=0, dir_z=-1, moment_y=5, point_x=10, point_y=0,
                                            point_z=5))
    assert ld['reference'] == 'rp2' and ld['force'] == pytest.approx([0, 0, -2000.0])
    assert ld['moment'] == [0, 5.0, 0]
    assert ctx['couplings'][1]['kind'] == 'distributing'
    assert ctx['couplings'][1]['point'] == pytest.approx([0.01, 0.0, 0.005])


def test_graph_connector_nodes():
    ctx = {'geometry_id': None, 'normals': None, 'n_refs': 0, 'couplings': []}
    spec = {}
    g2s._connector_node(ctx, _node('Tie', 'CONNECTOR', connector_type='tie', tolerance_mm=0.5), spec)
    g2s._connector_node(ctx, _node('Tie 2', 'CONNECTOR', connector_type='tie', tie_mode='faces',
                                   face_set='A_x1', slave_face_set='B_x0'), spec)
    g2s._connector_node(ctx, _node('Muelle', 'CONNECTOR', connector_type='spring', face_set='tip',
                                   to_ground=True, kz=50), spec)
    g2s._connector_node(ctx, _node('M8', 'CONNECTOR', connector_type='bolt', face_set='T_z1',
                                   face_set_b='B_z0', diameter_mm=8, preload=12, preload_unit='kN'), spec)
    assert spec['ties'][0] == {'label': 'Tie', 'tolerance': pytest.approx(5e-4), 'auto': True}
    assert spec['ties'][1]['master'] == ['A_x1'] and spec['ties'][1]['slave'] == ['B_x0']
    spring, bolt = spec['connectors']
    assert spring['b'] is None and spring['stiffness'] == [0, 0, 5e4, 0, 0, 0]
    assert bolt['a'] == 'rp2' and bolt['b'] == 'rp3' and bolt['preload'] == 12e3
    assert bolt['diameter'] == pytest.approx(0.008)
    assert [c['ref'] for c in ctx['couplings']] == ['rp1', 'rp2', 'rp3']
    with pytest.raises(g2s.GraphSpecError):
        g2s._connector_node(ctx, _node('x', 'CONNECTOR', connector_type='spring', face_set='tip', to_ground=True),
                            spec)
    with pytest.raises(g2s.GraphSpecError):
        g2s._connector_node(ctx, _node('x', 'CONNECTOR', connector_type='tie', tie_mode='faces', face_set='a'), spec)
