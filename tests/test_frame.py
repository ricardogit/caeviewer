"""FASE 11.9: frames of Timoshenko beams, superelements (Guyan / Craig–Bampton), «paso a sólido»."""
import types

import numpy as np
import pytest

from app.design.services.fem import frame as fr
from app.design.services.fem import superelement as se

E, NU, RHO = 210e9, 0.3, 7850.0
MAT = {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO}
G = E / (2 * (1 + NU))
EB = {'type': 'generic', 'A': 1e-3, 'Iy': 1e-6, 'Iz': 2e-6, 'J': 1e-6, 'Asy': 1e6, 'Asz': 1e6}


def _beam(sec, L=2.0, **mb):
    return {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': L, 'y': 0, 'z': 0}],
            'members': [{'id': 'm', 'a': 'A', 'b': 'B', 'section': sec, **mb}]}


def test_sections_vs_tables():
    for name, (A, Iy, Iz, J) in {'IPE200': (28.5, 1943, 142.4, 6.98), 'IPE400': (84.5, 23130, 1318, 51.08),
                                 'HEB200': (78.1, 5696, 2003, 59.28)}.items():
        p = fr.section({'name': name})
        assert p['A'] * 1e4 == pytest.approx(A, rel=3e-3)
        assert p['Iy'] * 1e8 == pytest.approx(Iy, rel=2e-3)
        assert p['Iz'] * 1e8 == pytest.approx(Iz, rel=3e-3)
        assert p['J'] * 1e8 == pytest.approx(J, rel=1.5e-2)
    sq = fr.section({'type': 'rect', 'b': 0.1, 'h': 0.1})
    assert sq['J'] == pytest.approx(0.1406 * 0.1 ** 4, rel=2e-3)             # Roark, square
    c = fr.section({'type': 'chs', 'd': 0.1, 't': 0.005})
    assert c['J'] == pytest.approx(2 * c['Iy'])
    with pytest.raises(fr.FrameError):
        fr.section({'name': 'IPE999'})


def test_cantilever_timoshenko_exact_and_stress():
    sec = {'type': 'rect', 'b': 0.05, 'h': 0.1}
    p, L, P = fr.section(sec, NU), 2.0, 1e4
    r = fr.solve(_beam(sec), MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': [0, 0, -P]}])
    assert r['U'][8] == pytest.approx(-(P * L ** 3 / (3 * E * p['Iy']) + P * L / (G * p['Asz'])), rel=1e-12)
    assert r['diagrams'][0]['My'][0] == pytest.approx(P * L, rel=1e-12)
    _, _, _, V, _ = fr.surface(r['model'], r['U'], r['diagrams'])
    assert V.max() == pytest.approx(P * L * 0.05 / p['Iy'], rel=1e-9)


def test_uniform_load_hinge_and_spring():
    sec = {'type': 'rect', 'b': 0.05, 'h': 0.1}
    p, L, q = fr.section(sec, NU), 2.0, 5e3
    ss = [{'frame_nodes': ['A'], 'dofs': [0, 1, 2, 3]}, {'frame_nodes': ['B'], 'dofs': [1, 2]}]
    r = fr.solve(_beam(sec, n_div=2), MAT, ss, [{'line_load': [0, 0, -q]}])
    w = 5 * q * L ** 4 / (384 * E * p['Iy']) + q * L ** 2 / (8 * G * p['Asz'])
    assert r['U'][6 * 2 + 2] == pytest.approx(-w, rel=1e-12)
    assert abs(r['diagrams'][0]['My'][-1]) == pytest.approx(q * L ** 2 / 8, rel=1e-12)
    # clamped end with a hinge = simply supported
    h = fr.solve(_beam(sec, n_div=2, release_a={'my': 0}), MAT,
                 [{'frame_nodes': ['A']}, {'frame_nodes': ['B'], 'dofs': [1, 2]}], [{'line_load': [0, 0, -q]}])
    assert h['U'][6 * 2 + 2] == pytest.approx(-w, rel=1e-12)
    assert abs(h['diagrams'][0]['My'][0]) < 1e-6
    # semi-rigid root: + P L² / k
    k, P = 5e5, 1e3
    s = fr.solve(_beam(EB, release_a={'my': k}), MAT, [{'frame_nodes': ['A']}],
                 [{'frame_nodes': ['B'], 'force': [0, 0, -P]}])
    assert s['U'][8] == pytest.approx(-(P * 8 / (3 * E * 1e-6) + P * 4 / k), rel=1e-9)
    with pytest.raises(fr.FrameError):
        fr.Frame(_beam(EB, release_a={'mx': 0}, release_b={'mx': 0}), MAT)


def test_portal_sway_and_gravity_equilibrium():
    col = {**EB, 'A': 1.0, 'Iz': 1e-6}
    beam = {**EB, 'A': 1.0, 'Iy': 1e3, 'Iz': 1e3}
    h, H = 3.0, 1e4
    P = {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 0, 'y': 0, 'z': h},
                   {'id': 'C', 'x': 4, 'y': 0, 'z': h}, {'id': 'D', 'x': 4, 'y': 0, 'z': 0}],
         'members': [{'id': 'c1', 'a': 'A', 'b': 'B', 'section': col}, {'id': 'b', 'a': 'B', 'b': 'C', 'section': beam},
                     {'id': 'c2', 'a': 'D', 'b': 'C', 'section': col}]}
    r = fr.solve(P, MAT, [{'frame_nodes': ['A', 'D']}], [{'frame_nodes': ['B'], 'force': [H, 0, 0]}])
    assert r['U'][6] == pytest.approx(H * h ** 3 / (24 * E * 1e-6), rel=1e-5)
    g = fr.solve(P, MAT, [{'frame_nodes': ['A', 'D']}], [{'gravity': [0, 0, -9.81]}])
    W = RHO * 9.81 * (2 * h + 4) * 1.0
    assert g['R'][2::6].sum() == pytest.approx(W, rel=1e-12)
    with pytest.raises(fr.FrameError):                    # pinned bases + hinged beam ends = mechanism
        fr.solve({**P, 'members': [{**m, 'release_a': {'my': 0, 'mz': 0}} for m in P['members']]}, MAT,
                 [{'frame_nodes': ['A', 'D'], 'dofs': [0, 1, 2]}], [{'frame_nodes': ['B'], 'force': [H, 0, 0]}])


def test_modal_euler_cantilever():
    m, lam, _, _ = fr.modal(_beam(EB, n_div=20), MAT, [{'frame_nodes': ['A']}], 4)
    f = np.sqrt(lam) / (2 * np.pi)
    fe = 1.87510407 ** 2 / (2 * np.pi) * np.sqrt(E * 1e-6 / (RHO * 1e-3 * 2.0 ** 4))
    assert f[0] == pytest.approx(fe, rel=1e-6)
    assert f[1] == pytest.approx(fe * np.sqrt(2), rel=1e-6)          # Iz = 2 Iy


def _block():
    from app.design.services.fem.constitutive import build_material
    from app.design.services.fem.mesh import FEMMesh
    mesh = FEMMesh.generate_cantilever(length=0.5, width=0.05, height=0.05, n_along_length=6, order=2)
    return mesh, build_material(MAT).get_D_matrix()


def _full(extra):
    from app.design.services.fem.kernel import FEMKernel
    spec = {'mesh_source': 'cantilever', 'tier': 1, 'material': MAT,
            'mesh_params': {'length': 0.5, 'width': 0.05, 'height': 0.05, 'n_along_length': 6, 'order': 2},
            'couplings': [{'ref': 'a', 'face_set': 'fixed', 'kind': 'rigid'},
                          {'ref': 'b', 'face_set': 'tip', 'kind': 'rigid'}],
            'bcs': [{'reference': 'a', 'dofs': [0, 1, 2, 3, 4, 5]}], **extra}
    return FEMKernel().solve_sync(spec)


def test_guyan_superelement_equals_full_model():
    mesh, D = _block()
    r = se.reduce(mesh, D, RHO, [{'face_set': 'fixed'}, {'face_set': 'tip'}])
    pa, pb = r['points']
    full = _full({'loads': [{'reference': 'b', 'force': [0, 0, -1e3]}, {'gravity': [0, 0, -9.81]}]})
    ub = np.asarray(full['summary']['connections']['couplings'][1]['displacement_m'])
    Fb, ui0 = se.interior_load(r, mesh, [{'gravity': [0, 0, -9.81], 'density': RHO}])
    F = {'nodes': [{'id': 'A', 'x': pa[0], 'y': pa[1], 'z': pa[2]}, {'id': 'B', 'x': pb[0], 'y': pb[1], 'z': pb[2]}],
         'members': [], 'superelements': [{'nodes': ['A', 'B'], **se.place(r, np.eye(3), False, Fb)}]}
    s = fr.solve(F, MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': [0, 0, -1e3]}])
    assert np.allclose(s['U'][6:9], ub, rtol=1e-9, atol=1e-15)
    u = se.recover(r, s['U'][:12], None, ui0)
    assert np.allclose(u, np.asarray(full['displacement']), rtol=1e-8, atol=1e-13)


def test_placement_rotation_and_craig_bampton():
    mesh, D = _block()
    r = se.reduce(mesh, D, RHO, [{'face_set': 'fixed'}, {'face_set': 'tip'}], n_modes=12)
    pa, pb = r['points']
    c, s = np.cos(0.7), np.sin(0.7)
    Rz = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])
    qa, qb = Rz @ pa + 1.0, Rz @ pb + 1.0
    R, t, res = se.rigid_fit(np.array([pa, pb]), np.array([qa, qb]), 1e-9)
    assert res < 1e-12
    F = {'nodes': [{'id': 'A', 'x': qa[0], 'y': qa[1], 'z': qa[2]}, {'id': 'B', 'x': qb[0], 'y': qb[1], 'z': qb[2]}],
         'members': [], 'superelements': [{'nodes': ['A', 'B'], **se.place(r, R, False)}]}
    f = Rz @ np.array([0, 0.3, -1.0]) * 1e3
    s1 = fr.solve(F, MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': f.tolist()}])
    F0 = {**F, 'nodes': [{'id': 'A', 'x': pa[0], 'y': pa[1], 'z': pa[2]}, {'id': 'B', 'x': pb[0], 'y': pb[1], 'z': pb[2]}],
          'superelements': [{'nodes': ['A', 'B'], **se.place(r, np.eye(3), False)}]}
    s0 = fr.solve(F0, MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': [0, 300.0, -1e3]}])
    assert np.allclose(s1['U'][6:9], Rz @ s0['U'][6:9], rtol=1e-9, atol=1e-16)
    with pytest.raises(se.SuperelementError):
        se.rigid_fit(np.array([pa, pb]), np.array([qa, qa + [0.7, 0, 0]]), 1e-6)
    Fm = {**F0, 'superelements': [{'nodes': ['A', 'B'], **se.place(r, np.eye(3), True)}]}
    _, lam, _, _ = fr.modal(Fm, MAT, [{'frame_nodes': ['A']}], 4)
    full = _full({'loads': [], 'analysis': {'type': 'modal', 'n_modes': 4}})
    ff = np.array(full['summary']['modal']['frequencies_hz'])
    assert np.allclose(np.sqrt(lam) / (2 * np.pi), ff, rtol=5e-4)


def test_kernel_frame_result_and_hash():
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.traceability.hasher import canonical_inputs
    spec = {'mesh_source': 'frame', 'tier': 1, 'material': MAT,
            'frame': {**_beam({'name': 'IPE200'}), 'n_div': 3, 'sigma_y': 235e6},
            'bcs': [{'frame_nodes': ['A']}], 'loads': [{'frame_nodes': ['B'], 'force': [0, 0, -1e4]}]}
    r = FEMKernel().solve_sync(spec)
    s = r['summary']
    assert s['equilibrium_error'] < 1e-12
    assert s['frame']['members'][0]['max']['My'] == pytest.approx(2e4, rel=1e-12)
    assert s['frame']['max_utilisation'] == pytest.approx(s['max_von_mises_pa'] / 235e6)
    assert len(r['surface_triangles']) and len(r['displacement']) == len(r['nodes'])
    assert s['frame']['mass_kg'] == pytest.approx(fr.section({'name': 'IPE200'})['A'] * 2 * RHO)
    c1 = canonical_inputs(spec)
    spec2 = {**spec, 'frame': {**spec['frame'], 'members': [{**spec['frame']['members'][0],
                                                              'section': {'name': 'IPE220'}}]}}
    assert c1 == canonical_inputs(spec) and c1 != canonical_inputs(spec2) and c1['frame_kernel'] == fr.FRAME_VERSION
    m = FEMKernel().solve_sync({**spec, 'loads': [], 'analysis': {'type': 'modal', 'n_modes': 3}})
    assert m['dynamic']['kind'] == 'modes' and len(m['dynamic']['displacement']) == 3


def test_graph_props_to_spec_and_compat():
    from app.design.services import frame_spec as fs
    from app.design.services.inputs import compat
    node = types.SimpleNamespace(label='Pórtico', properties={
        'shape': 'frame', 'frame_nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 0, 'y': 0, 'z': 3000}],
        'frame_sections': [{'id': 's1', 'type': 'rhs', 'b': 100, 'h': 150, 't': 6}],
        'frame_members': [{'id': 'c', 'a': 'A', 'b': 'B', 'section': 's1', 'end_b': 'semi_rigid', 'k_b': 500}]})
    frame, supers = fs.frame_geometry(node)
    assert frame['nodes'][1]['z'] == 3.0 and frame['members'][0]['section'] == {'type': 'rhs', 'b': 0.1, 'h': 0.15,
                                                                                't': 0.006}
    assert frame['members'][0]['release_b'] == {'my': 5e5, 'mz': 5e5} and supers == []
    bc = fs.frame_bc(types.SimpleNamespace(label='apoyo', properties={'frame_nodes': ['A']}), 'pinned')
    ld = fs.frame_load(types.SimpleNamespace(label='q', properties={'unit': 'kN/m'}), 'line_load', 2.0, (0, 0, -1))
    assert bc['dofs'] == [0, 1, 2] and ld['line_load'] == [0, 0, -2000.0]
    spec = {'mesh_source': 'frame', 'material': MAT, 'physics': ['structural'], 'frame': frame,
            'bcs': [fs.frame_bc(types.SimpleNamespace(label='e', properties={'frame_nodes': ['A']}), 'fixed')],
            'loads': [ld]}
    assert compat.check(spec, 'run') == []
    assert compat.check(spec, 'topology')[0]['kind'] == 'frame_unsupported'
    assert compat.check({**spec, 'analysis': {'type': 'harmonic'}}, 'run')
    with pytest.raises(Exception):
        fs.frame_geometry(types.SimpleNamespace(label='x', properties={**node.properties, 'frame_members': [
            {'id': 'c', 'a': 'A', 'b': 'B', 'section': 'nope'}]}))


def test_frame_to_solid_volume():
    pytest.importorskip('gmsh')
    from app.design.services.fem.frame_solid import build
    L = (4 + 0.25 + 1) ** 0.5
    for sec in ({'type': 'chs', 'd': 0.1, 't': 0.005}, {'type': 'rhs', 'b': 0.1, 'h': 0.15, 't': 0.006},
                {'name': 'IPE200'}):
        F = {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 2, 'y': 0.5, 'z': 1}],
             'members': [{'id': 'm', 'a': 'A', 'b': 'B', 'section': sec}]}
        r = build(F)
        assert r['n_solids'] == 1
        assert r['volume_m3'] == pytest.approx(fr.section(sec)['A'] * L, rel=2e-3)
