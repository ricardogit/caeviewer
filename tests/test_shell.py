"""FASE 11.7: MITC3 shell element, kernel adapter, graph mapping, workflow matrix."""
import numpy as np
import pytest

from app.design.services.fem import shell as sh
from app.design.services.fem import shell_run

ISO = {'E': 2.1e11, 'nu': 0.3}


def _distorted(n=6, amp=0.3):
    X, T, ns = sh.plate(2.0, 1.0, n, n)
    inner = np.setdiff1d(np.arange(len(X)), np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']]))
    X[inner, :2] += np.random.default_rng(0).uniform(-amp, amp, (len(inner), 2)) * [2.0 / n, 1.0 / n]
    return X, T, ns


def test_frames_and_cylinder_normal_outward():
    X, T, _ = sh.cylinder(2.0, 1.0, 0.0, 1.0, 4, 3)
    R, xy, A = sh.frames(X, T)
    c = X[T].mean(1)
    radial = c * [1, 0, 1] / np.linalg.norm(c * [1, 0, 1], axis=1, keepdims=True)
    assert np.all(np.einsum('mi,mi->m', R[:, 2], radial) > 0.99)
    assert np.allclose(np.einsum('mij,mkj->mik', R, R), np.eye(3))
    assert np.all(A > 0) and np.allclose(xy[:, 0], 0)


def test_stiffness_symmetric_with_six_rigid_modes():
    X, T, _ = sh.cylinder(1.0, 1.0, 0.0, 0.8, 3, 3)
    K, _ = sh.assemble(X, T, 0.01, 1e9, 0.3)
    Kd = K.toarray()
    assert np.allclose(Kd, Kd.T, atol=1e-6 * np.abs(Kd).max())
    for k in range(6):                                           # rigid translations / rotations give no force
        u = np.zeros((len(X), 6))
        if k < 3:
            u[:, k] = 1.0
        else:
            w = np.eye(3)[k - 3]
            u[:, :3] = np.cross(w, X)
            u[:, 3:] = w
        assert np.abs(Kd @ u.ravel()).max() < 1e-8 * np.abs(Kd).max()


def test_membrane_and_bending_patch_tests():
    X, T, ns = _distorted()
    ns['c00'] = np.intersect1d(ns['x0'], ns['y0'])
    r = sh.solve(X, T, 0.01, ISO, [{'node_set': 'x0', 'dofs': [0]}, {'node_set': 'c00', 'dofs': [1]},
                                   {'node_set': 'all', 'dofs': [2, 3, 4]}],
                 [{'node_set': 'x1', 'force': [1000.0, 0, 0]}], ns)
    eps = 1000.0 / (1.0 * 0.01) / ISO['E']
    assert np.abs(r['u6'][:, 0] - eps * X[:, 0]).max() < 1e-10 * eps
    assert np.allclose(r['vm_el'], 1000.0 / 0.01, rtol=1e-10)
    m, t = 10.0, 0.01
    ns['c0B'] = np.intersect1d(ns['x0'], ns['y1'])
    ns['cL0'] = np.intersect1d(ns['x1'], ns['y0'])
    r = sh.solve(X, T, t, ISO, [{'node_set': 'c00', 'dofs': [0, 1, 2]}, {'node_set': 'c0B', 'dofs': [0, 2]},
                                {'node_set': 'cL0', 'dofs': [2]}],
                 [{'node_set': 'x1', 'moment': [0, m, 0]}, {'node_set': 'x0', 'moment': [0, -m, 0]}], ns)
    k = 12 * m / (ISO['E'] * t ** 3)
    th = r['u6'][:, 4] - r['u6'][ns['c00'][0], 4]
    assert np.abs(th - k * X[:, 0]).max() < 1e-9 * k
    assert np.allclose(r['vm_el'], 6 * m / t ** 2, rtol=1e-9)    # pure bending: σ = 6M/t² at both faces


def test_thin_plate_no_shear_locking():
    def centre(t):
        X, T, ns = sh.plate(1.0, 1.0, 16, 16)
        ns['e'] = np.unique(np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']]))
        r = sh.solve(X, T, t, {'E': 1e7, 'nu': 0.3}, [{'node_set': 'e', 'dofs': [0, 1, 2]}], [{'pressure': 1.0}], ns)
        return -r['u6'][ns['center'][0], 2] * 1e7 * t ** 3 / (12 * 0.91)
    a, b = centre(1e-3), centre(1e-5)
    assert abs(a / 0.00406235 - 1) < 0.02 and abs(b / a - 1) < 1e-4


def test_edge_weights_consistent():
    X, T, ns = sh.plate(1.0, 1.0, 4, 4)
    w = sh.edge_weights(X, T, ns['x1'])
    assert np.isclose(w.sum(), 1.0) and np.allclose(w, [1, 2, 2, 2, 1] / np.float64(8))
    assert np.allclose(sh.edge_weights(X, T, ns['center']), [1.0])


def test_scordelis_lo_coarse():
    X, T, ns = sh.cylinder(25.0, 25.0, 0, np.radians(40), 8, 8)
    bcs = [{'node_set': 'y0', 'dofs': [0, 2]}, {'node_set': 'y1', 'dofs': [1, 3, 5]},
           {'node_set': 'phi0', 'dofs': [0, 4, 5]}]
    r = sh.solve(X, T, 0.25, {'E': 4.32e8, 'nu': 0.0}, bcs, [{'body_force': [0, 0, -360.0]}], ns)
    assert 0.85 < r['u6'][np.intersect1d(ns['y1'], ns['phi1'])[0], 2] / -0.3024 < 0.88


def _spec(**kw):
    s = {'mesh_source': 'shell', 'tier': 2, 'physics': ['structural'],
         'shell': {'shape': 'plate', 'length': 1.0, 'width': 0.5, 'nx': 8, 'ny': 4, 'thickness': 0.005},
         'material': {'type': 'linear_elastic_isotropic', 'E': 2.1e11, 'nu': 0.3, 'rho': 7850.0},
         'bcs': [{'shell_dofs': [0, 1, 2, 3, 4, 5], 'dofs': [0, 1, 2], 'node_set': 'x0'}],
         'loads': [{'force': [0, 0, -100.0], 'node_set': 'x1'}]}
    s.update(kw)
    return s


def test_kernel_dispatch_and_summary():
    from app.design.services.fem.kernel import FEMKernel
    r = FEMKernel().solve_sync(_spec())
    s = r['summary']
    assert s['element_type'] == 'MITC3' and s['n_dof'] == 6 * 45 and s['converged']
    I = 0.5 * 0.005 ** 3 / 12
    beam = 100.0 * 1.0 ** 3 / (3 * 2.1e11 * I)                   # free sides: between E and E/(1 − ν²)
    assert 0.91 * beam < s['max_displacement_m'] < 1.005 * beam
    assert np.isclose(s['shell']['mass_kg'], 7850 * 0.5 * 0.005)
    assert s['equilibrium_error'] < 1e-9
    assert len(r['surface_triangles']) == 64 and set(r['extra_fields']) == {'rot', 'nmem', 'mbend'}
    p = FEMKernel().solve_sync(_spec(loads=[{'force': [0, 0, -100.0], 'point': [1.0, 0.26, 0.0]}]))['summary']
    assert p['shell']['points'][0]['distance_m'] == pytest.approx(0.01)


def test_translate_errors():
    X, T, ns, t = shell_run.build(_spec())
    with pytest.raises(sh.ShellError, match='no existe'):
        shell_run.translate(_spec(bcs=[{'dofs': [0, 1, 2], 'node_set': 'tip'}]), X, ns)
    with pytest.raises(sh.ShellError, match='no aplica'):
        shell_run.translate(_spec(loads=[{'heat_flux': 1.0, 'face_set': 'x1'}]), X, ns)
    with pytest.raises(sh.ShellError, match='espesor'):
        shell_run.build(_spec(shell={'shape': 'plate', 'length': 1, 'width': 1, 'thickness': 0}))


def test_sizing_hasher_and_compat():
    from app.design.services.fem.sizing import estimate_problem_size
    from app.design.services.inputs import compat
    from app.design.services.traceability.hasher import canonical_inputs
    assert estimate_problem_size(_spec()) == {'n_nodes': 45, 'n_elements': 64, 'n_dof': 270, 'estimated': False}
    assert canonical_inputs(_spec())['shell_kernel'] == shell_run.SHELL_KERNEL_VERSION
    assert compat.check(_spec(), 'run') == []
    for wf in ('topology', 'rom', 'uncertainty', 'adaptive', 'export'):
        assert compat.check(_spec(), wf)[0]['kind'] == 'shell_unsupported'
    assert compat.check(_spec(analysis={'type': 'modal'}), 'run')[0]['kind'] == 'shell_unsupported'


class _Node:
    def __init__(self, props, label='n'):
        self.properties, self.label = props, label


def test_graph_mapping():
    from app.design.services import graph_to_solver_spec as g
    s = g._shell_geometry(_Node({'shape': 'shell_cylinder', 'radius_mm': 300, 'length_mm': 600, 'angle_deg': 90,
                                 'thickness_mm': 3, 'n_div': 10, 'n_div_y': 12}))
    assert s == {'thickness': 0.003, 'shape': 'cylinder', 'radius': 0.3, 'length': 0.6, 'angle_deg': 90.0,
                 'n_phi': 12, 'n_l': 10}
    with pytest.raises(g.GraphSpecError, match='espesor'):
        g._shell_geometry(_Node({'shape': 'shell_plate'}))
    ctx = {'shell': True}
    assert g._shell_bc(ctx, _Node({'bc_type': 'fixed', 'face_set': 'y0'}), 'fixed')['shell_dofs'] == [0, 1, 2, 3, 4, 5]
    e = g._shell_bc(ctx, _Node({'shell_support': 'symmetry_x', 'face_set': 'phi0'}), 'symmetry')
    assert e['shell_dofs'] == [0, 4, 5] and e['node_set'] == 'phi0' and e['dofs'] == [0]
    assert g._shell_bc(ctx, _Node({'bc_type': 'pinned'}), 'pinned')['shell_dofs'] == [0, 1, 2]
    load = g._load_node_to_entry(ctx, _Node({'load_type': 'force', 'magnitude': 1, 'unit': 'kN', 'at_point': True,
                                             'x': 0, 'y': 300, 'z': 300}))
    assert load['force'] == [0, 0, -1000.0] and load['point'] == [0.0, 0.3, 0.3]
    assert g._load_node_to_entry(ctx, _Node({'load_type': 'pressure', 'magnitude': 2, 'unit': 'kPa'})) == \
        {'label': 'n', 'pressure': 2000.0}


def test_schema_fields():
    from app.design.services.inputs.schema import validate
    assert validate('GEOMETRY', {'shape': 'shell_plate', 'thickness_mm': 2, 'n_div_y': 8}, 'save') == []
    assert validate('GEOMETRY', {'shape': 'shell_plate', 'thickness_mm': -2}, 'save')[0]['key'] == 'thickness_mm'
    assert validate('BC', {'bc_type': 'fixed', 'shell_support': 'bogus'}, 'save')[0]['key'] == 'shell_support'


# ── CAD mid-surface and shell–solid coupling ─────────────────────────────────

def _coupled_spec(nu=0.0):
    from app.design.services.fem.mesh import FEMMesh
    L, B, t = 0.1, 0.04, 0.004
    m = FEMMesh.generate_grid(np.linspace(0, L, 4), np.linspace(0, B, 3), np.linspace(0, t, 3), order=2)
    X, T, ns = sh.plate(L, B, 4, 2)
    X[:, 0] += L
    X[:, 2] = t / 2
    return {'mesh_source': 'shell', 'tier': 2, 'physics': ['structural'],
            'material': {'type': 'linear_elastic_isotropic', 'E': 2.1e11, 'nu': nu, 'rho': 7850.0},
            'shell': {'nodes': X, 'tris': T, 'node_sets': {f'e_{k}': v for k, v in ns.items()}, 'thickness': t,
                      'solid': {'nodes': m.nodes, 'elements': m.elements, 'face_sets': dict(m.face_sets)}},
            'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': [{'node_set': 'e_x1', 'force': [1000.0, 0, 0]}]}


def test_coupling_patch_test_exact():
    from app.design.services.fem.kernel import FEMKernel
    r = FEMKernel().solve_sync(_coupled_spec())
    s = r['summary']
    X = np.asarray(r['nodes'])
    u = np.asarray(r['displacement']).reshape(-1, 3)
    eps = 1000.0 / (0.04 * 0.004 * 2.1e11)
    assert np.abs(u[:, 0] - eps * X[:, 0]).max() < 1e-9 * eps * 0.2
    assert np.abs(u[:, 1:]).max() < 1e-8 * eps * 0.2
    assert np.allclose(r['von_mises_nodal'], 1000.0 / (0.04 * 0.004), rtol=1e-8)
    assert s['shell']['coupling']['solid_nodes'] == 5 * 5                       # whole x = L face, T10 mids too
    assert s['shell']['reaction_N'][0] == pytest.approx(-1000.0) and s['equilibrium_error'] < 1e-10
    assert s['shell']['volume_m3'] == pytest.approx(2 * 0.1 * 0.04 * 0.004)
    assert len(X) == s['shell']['node_offset'] + 15 and s['element_type'].startswith('MITC3 + ')


def test_coupling_bending_and_errors():
    from app.design.services.fem.kernel import FEMKernel
    spec = _coupled_spec(0.3)
    spec['loads'] = [{'node_set': 'e_x1', 'force': [0, 0, -10.0]}]
    s = FEMKernel().solve_sync(spec)['summary']
    I = 0.04 * 0.004 ** 3 / 12
    beam = 10.0 * 0.2 ** 3 / (3 * 2.1e11 * I)
    assert 0.9 * beam < s['max_displacement_m'] < 1.1 * beam and s['equilibrium_error'] < 1e-8
    X, T, ns, t = shell_run.build(spec)
    from app.design.services.fem.mesh import FEMMesh
    so = spec['shell']['solid']
    solid = FEMMesh(so['nodes'], so['elements'], face_sets=so['face_sets'])
    with pytest.raises(sh.ShellError, match='momentos'):
        shell_run.translate({**spec, 'loads': [{'face_set': 'z1', 'moment': [0, 1, 0]}]}, X, ns, solid)
    b, l, ns2, _, sb, sl = shell_run.translate({**spec, 'loads': [{'face_set': ['z1'], 'pressure': 1.0},
                                                                  {'node_set': ['e_x1', 'e_y0'], 'force': [1, 0, 0]}]},
                                               X, ns, solid)
    assert sb == [{'face_set': ['x0'], 'dofs': [0, 1, 2], 'values': [0, 0, 0]}] and not b
    assert sl == [{'pressure': 1.0, 'face_set': ['z1']}] and l[0]['node_set'] == '@e_x1+e_y0'
    assert set(ns2['@e_x1+e_y0']) == set(ns['e_x1']) | set(ns['e_y0'])
    far = dict(spec['shell'], nodes=spec['shell']['nodes'] + [0.01, 0, 0])
    with pytest.raises(sh.ShellError, match='interfaz'):
        FEMKernel().solve_sync({**spec, 'shell': far})


def test_midsurface_plate_measured_thickness(tmp_path):
    import gmsh
    from app.gmsh_init import initialize
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.midsurface import MidSurfaceError, mid_surface
    initialize()
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.model.add('p')
        gmsh.model.occ.addBox(0, 0, 0, 100, 30, 3)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / 'p.brep'))
    finally:
        gmsh.finalize()
    brep = str(tmp_path / 'p.brep')
    with gmsh_session('sig'):
        import_brep(brep)
        gm = gmsh_signatures()
    occ = {'faces': [{**f, 'solid': f['volume_tag']} for f in gm['surfaces']], 'solids': gm['volumes'],
           'scale': gm['scale']}
    top = [f['index'] for f in occ['faces'] if abs(f['centroid'][2] - 3) < 1e-9][0]
    with cm._gmsh_lock:
        m = mid_surface(brep, occ, [top], 6.0, 1e-3)
        with pytest.raises(MidSurfaceError):
            mid_surface(brep, occ, [], 6.0, 1e-3)
        given = mid_surface(brep, occ, [top], 6.0, 1e-3, thickness=2.0)
    assert np.allclose(m['nodes'][:, 2], 0.0015, atol=1e-12) and np.allclose(m['thickness'], 0.003)
    assert len(m['report']['edges']) == 4 and m['report']['measured'] and m['report']['area_m2'] == pytest.approx(3e-3)
    assert np.allclose(given['nodes'][:, 2], 0.002) and not given['report']['measured']
    R, _, _ = sh.frames(m['nodes'], m['tris'])
    assert np.all(R[:, 2, 2] > 0.999)                                   # normal towards the reference side


def test_graph_cad_shell_and_hash(monkeypatch):
    from app.design.services import graph_to_solver_spec as g
    from app.design.services.traceability import hasher
    monkeypatch.setattr(g, '_face_names', lambda ctx, ids, what: [f'F_{i}' for i in ids])
    assert g._cad_shell('geo', _Node({'shell_face_ids': [7, 3], 'thickness_mm': 2.5, 'mesh_size_mm': 4})) == \
        {'shape': 'midsurface', 'faces': [3, 7], 'thickness': 0.0025, 'mesh_size': 4.0}
    assert g._cad_shell('geo', _Node({'shell_face_ids': [3]}))['thickness'] is None
    with pytest.raises(g.GraphSpecError, match='espesor'):
        g._cad_shell('geo', _Node({'shell_face_ids': [3], 'thickness_mm': 0}))
    monkeypatch.setattr(hasher, '_geometry_identity', lambda gid: {'sha256': 'abc'})
    c = hasher.canonical_inputs({'mesh_source': 'shell', 'geometry_id': 'geo', 'material': {'E': 1.0, 'nu': 0.3},
                                 'shell': {'shape': 'midsurface', 'faces': [3], 'thickness': None}})
    from app.design.services.fem.midsurface import MIDSURFACE_VERSION
    assert c['geometry'] == {'sha256': 'abc'} and c['midsurface'] == MIDSURFACE_VERSION and 'geometry_id' not in c
    from app.design.services.fem.sizing import estimate_problem_size
    assert estimate_problem_size({'mesh_source': 'shell', 'shell': {'shape': 'midsurface'}}) is None
