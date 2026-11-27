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
