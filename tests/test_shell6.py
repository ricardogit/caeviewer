"""MITC6 shells (6-node curved triangle) and mid-surface wall junctions (FASE 11.7)."""
import numpy as np
import pytest

from app.design.services.fem import shell as sh
from app.design.services.fem import shell6 as s6

ISO = {'E': 2.1e11, 'nu': 0.3}


def distorted6(L, B, n, amp, seed=1):
    X, T, ns = sh.plate(L, B, n, n, order=2)
    bnd = np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']])
    inner = np.setdiff1d(np.unique(T[:, :3]), bnd)
    X[inner, :2] += np.random.default_rng(seed).uniform(-amp, amp, (len(inner), 2)) * [L / n, B / n]
    for a, m, b in s6.EDGES:
        X[T[:, m]] = 0.5 * (X[T[:, a]] + X[T[:, b]])
    return X, T, ns


def test_tying_and_rigid_modes():
    assert abs(np.linalg.det(s6._M)) > 1e-3                        # tying points unisolvent
    X, T, ns = sh.cylinder(1.0, 1.0, 0, 1.0, 3, 3, order=2)
    assert T.shape[1] == 6 and len(np.unique(T)) == len(X)
    K, _ = sh.assemble(X, T, 0.01, 1e7, 0.3)
    ev = np.linalg.eigvalsh(K.toarray())
    assert np.all(np.abs(ev[:6]) < 1e-12 * ev[-1]) and ev[6] > 1e-9 * ev[-1]   # exactly 6 zero modes
    Om, c = np.array([0.3, -1.1, 0.7]), np.array([1.0, 2.0, -0.5])
    u = np.hstack([np.cross(Om, X) + c, np.tile(Om, (len(X), 1))]).ravel()
    assert abs(u @ K @ u) < 1e-12 * abs(K).max()


def test_patch_tests_distorted():
    def corner(ns, a, b):
        return np.intersect1d(ns[a], ns[b])
    L, B, t, P = 2.0, 1.0, 0.01, 1000.0
    X, T, ns = distorted6(L, B, 6, 0.3)
    ns['c00'], ns['c0B'], ns['cL0'] = corner(ns, 'x0', 'y0'), corner(ns, 'x0', 'y1'), corner(ns, 'x1', 'y0')
    r = sh.solve(X, T, t, ISO, [{'node_set': 'x0', 'dofs': [0]}, {'node_set': 'c00', 'dofs': [1]},
                                {'node_set': 'all', 'dofs': [2, 3, 4]}], [{'node_set': 'x1', 'force': [P, 0, 0]}], ns)
    eps = P / (B * t) / ISO['E']
    assert np.abs(r['u6'][:, 0] - eps * X[:, 0]).max() < 1e-10 * eps * L
    m = 50.0
    r = sh.solve(X, T, t, ISO, [{'node_set': 'c00', 'dofs': [0, 1, 2]}, {'node_set': 'c0B', 'dofs': [0, 2]},
                                {'node_set': 'cL0', 'dofs': [2]}],
                 [{'node_set': 'x1', 'moment': [0, m * B, 0]}, {'node_set': 'x0', 'moment': [0, -m * B, 0]}], ns)
    k = 12 * m / (ISO['E'] * t ** 3)
    th = r['u6']
    assert np.abs((th[:, 4] - th[ns['c00'][0], 4]) - k * X[:, 0]).max() < 1e-8 * k * L
    assert np.abs((-th[:, 3] + th[ns['c00'][0], 3]) + ISO['nu'] * k * X[:, 1]).max() < 1e-8 * k * L
    M = r['M']                                                     # element frames: use the invariants of (m, 0, 0)
    assert np.abs(M[:, 0] + M[:, 1] - m).max() < 1e-7 * m
    assert np.abs(M[:, 0] ** 2 + M[:, 1] ** 2 + 2 * M[:, 2] ** 2 - m * m).max() < 1e-7 * m * m


def plate_center(n, t, clamped):
    X, T, ns = sh.plate(1.0, 1.0, n, n, order=2)
    ns['edge'] = np.unique(np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']]))
    r = sh.solve(X, T, t, {'E': 1e7, 'nu': 0.3}, [{'node_set': 'edge', 'dofs': [0, 1, 2, 3, 4, 5] if clamped
                                                  else [0, 1, 2]}], [{'pressure': -1.0}], ns)
    D = 1e7 * t ** 3 / (12 * 0.91)
    return r['u6'][ns['center'][0], 2] * D


def test_thin_plate_accuracy_and_no_locking():
    ss = plate_center(8, 1e-3, False) / 0.00406235 - 1
    cl = plate_center(8, 1e-3, True) / 0.00126532 - 1
    assert abs(ss) < 0.01 and abs(cl) < 0.03
    assert plate_center(8, 1e-4, False) == pytest.approx(plate_center(8, 1e-3, False), rel=2e-3)


def test_scordelis_lo_coarse():
    X, T, ns = sh.cylinder(25.0, 25.0, 0, np.radians(40), 8, 8, order=2)
    bcs = [{'node_set': 'y0', 'dofs': [0, 2]}, {'node_set': 'y1', 'dofs': [1, 3, 5]},
           {'node_set': 'phi0', 'dofs': [0, 4, 5]}]
    r = sh.solve(X, T, 0.25, {'E': 4.32e8, 'nu': 0.0}, bcs, [{'body_force': [0, 0, -90 / 0.25]}], ns)
    w = r['u6'][np.intersect1d(ns['y1'], ns['phi1'])[0], 2]
    assert w / -0.3024 == pytest.approx(0.9735, abs=2e-3)          # MITC3 needs 16 × 16 for 0.960


def test_edge_weights_and_loads_quadratic():
    X, T, ns = sh.plate(2.0, 1.0, 4, 3, order=2)
    w = sh.edge_weights(X, T, ns['x1'])
    assert w.sum() == pytest.approx(1.0) and w[0] == pytest.approx(1 / 18) and w[1] == pytest.approx(4 / 18)
    K, data = sh.assemble(X, T, 0.01, 1e7, 0.3)
    F = sh.loads(X, T, data, 0.01, 7850.0, [{'pressure': 2.0}, {'gravity': [0, 0, -9.81]}], ns)
    assert F.reshape(-1, 6)[:, 2].sum() == pytest.approx(-2.0 * 2.0 - 7850 * 0.01 * 2.0 * 9.81)
    assert data['A'].sum() == pytest.approx(2.0)


def test_kernel_mitc6_and_graph_mapping():
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services import graph_to_solver_spec as g
    spec = {'mesh_source': 'shell', 'tier': 1, 'physics': ['structural'],
            'material': {'type': 'linear_elastic_isotropic', 'E': 2.1e11, 'nu': 0.3, 'rho': 7850.0},
            'shell': {'shape': 'plate', 'length': 1.0, 'width': 0.5, 'nx': 6, 'ny': 3, 'thickness': 0.005,
                      'element': 'MITC6'},
            'bcs': [{'node_set': 'x0', 'shell_dofs': [0, 1, 2, 3, 4, 5]}],
            'loads': [{'node_set': 'x1', 'force': [0, 0, -100]}]}
    r = FEMKernel().solve_sync(spec)
    s = r['summary']
    assert s['element_type'] == 'MITC6' and s['shell']['element'] == 'MITC6' and s['equilibrium_error'] < 1e-9
    assert len(r['surface_triangles']) == 4 * 36 and len(r['von_mises_elemental']) == 4 * 36
    w_eb = 100 * 1.0 ** 3 / (3 * 2.1e11 * 0.5 * 0.005 ** 3 / 12)      # beam; a plate strip is ≤ 1/(1 − ν²) stiffer
    assert 0.9 < -np.asarray(r['displacement'])[:, 2].min() / w_eb < 1.01
    with pytest.raises(sh.ShellError, match='Elemento'):
        FEMKernel().solve_sync({**spec, 'shell': {**spec['shell'], 'element': 'MITC9'}})

    class N:
        label = 'g'

        def __init__(self, p):
            self.properties = p
    base = {'shape': 'shell_plate', 'thickness_mm': 5, 'length_mm': 1000, 'width_mm': 500}
    assert 'element' not in g._shell_geometry(N(base))                    # MITC3 default: hashes unchanged
    assert g._shell_geometry(N({**base, 'shell_element': 'MITC6'}))['element'] == 'MITC6'


def test_tie_matrix_chains_and_tied_plates():
    T, keep = sh.tie_matrix(4, {'nodes': np.array([2, 3]), 'masters': np.array([[0, 1], [2, 1]]),
                                'weights': np.array([[0.5, 0.5], [0.5, 0.5]])})
    assert list(keep) == [0, 1] and T.shape == (24, 12)
    assert np.allclose(T.toarray()[6 * 3, [0, 6]], [0.25, 0.75])         # 3 → ½ (½ u0 + ½ u1) + ½ u1
    with pytest.raises(sh.ShellError, match='ciclo'):
        sh.tie_matrix(3, {'nodes': np.array([1, 2]), 'masters': np.array([[2, 0], [1, 0]]),
                          'weights': np.array([[1.0, 0.0], [1.0, 0.0]])})
    # two plates side by side, the second's x0 edge tied to the first's x1 edge (non-matching: 4 vs 3 elements)
    X1, T1, n1 = sh.plate(1.0, 0.6, 4, 4)
    X2, T2, n2 = sh.plate(1.0, 0.6, 4, 3)
    X2[:, 0] += 1.0
    off = len(X1)
    X, T = np.vstack([X1, X2]), np.vstack([T1, T2 + off])
    tn, tm, tw = [], [], []
    y1 = X1[n1['x1'], 1]
    for k in n2['x0']:
        y = X2[k, 1]
        j = int(np.clip(np.searchsorted(y1, y) - 1, 0, len(y1) - 2))
        a = (y - y1[j]) / (y1[j + 1] - y1[j])
        tn.append(off + k), tm.append([n1['x1'][j], n1['x1'][j + 1]]), tw.append([1 - a, a])
    ties = {'nodes': np.array(tn), 'masters': np.array(tm), 'weights': np.array(tw)}
    ns = {'x0': n1['x0'], 'tip': off + n2['x1']}
    r = sh.solve(X, T, 0.01, ISO, [{'node_set': 'x0', 'dofs': [0, 1, 2, 3, 4, 5]}],
                 [{'node_set': 'tip', 'force': [1000.0, 0, 0]}], ns, ties=ties)
    eps = 1000.0 / (0.6 * 0.01 * ISO['E'])
    u = r['u6'][ns['tip'], 0]
    assert np.allclose(u, eps * 2.0, rtol=0.02)                            # bar pulled: clamp Poisson effect only
    assert r['reactions'][:, 0].sum() == pytest.approx(-1000.0) and r['free_residual'] < 1e-9


@pytest.fixture(scope='module')
def tl_parts(tmp_path_factory):
    import gmsh
    from app.gmsh_init import initialize
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    d = tmp_path_factory.mktemp('tl')
    initialize()
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        occ = gmsh.model.occ
        gmsh.model.add('t')
        occ.fuse([(3, occ.addBox(0, 0, 0, 100, 60, 4))], [(3, occ.addBox(0, 28.5, 4, 100, 3, 30))])
        occ.synchronize()
        gmsh.write(str(d / 'T.brep'))
        gmsh.model.add('l')
        occ.fuse([(3, occ.addBox(0, 0, 0, 100, 40, 4))], [(3, occ.addBox(0, 0, 0, 100, 4, 40))])
        occ.synchronize()
        gmsh.write(str(d / 'L.brep'))
    finally:
        gmsh.finalize()
    out = {}
    for k in ('T', 'L'):
        with gmsh_session('sig'):
            import_brep(str(d / f'{k}.brep'))
            gm = gmsh_signatures()
        out[k] = (str(d / f'{k}.brep'), {'faces': [{**f, 'solid': f['volume_tag']} for f in gm['surfaces']],
                                         'solids': gm['volumes'], 'scale': gm['scale']})
    return out


def _plane(o, axis, value):
    return [f['index'] for f in o['faces'] if f['surface_type'] == 'plane' and abs(f['centroid'][axis] - value) < 1e-6
            and abs(f['bbox'][axis] - f['bbox'][axis + 3]) < 1e-6]


def _cantilever(m, o, P=100.0):
    x0, x1 = _plane(o, 0, 0.0)[0], _plane(o, 0, 100.0)[0]
    r = sh.solve(m['nodes'], m['tris'], m['thickness'], ISO, [{'node_set': f'F_{x0}', 'dofs': [0, 1, 2, 3, 4, 5]}],
                 [{'node_set': f'F_{x1}', 'force': [0, 0, -P]}], m['node_sets'], ties=m['ties'])
    return float(-(r['F'] @ r['u6'].ravel()) / P), r


def test_t_junction_rib_tied_or_merged(tl_parts):
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.midsurface import mid_surface
    brep, o = tl_parts['T']
    with cm._gmsh_lock:
        below = mid_surface(brep, o, _plane(o, 2, 0.0) + _plane(o, 1, 28.5), 5.0, 1e-3)
        above = mid_surface(brep, o, _plane(o, 2, 4.0) + _plane(o, 1, 28.5), 5.0, 1e-3)
    jb, ja = below['report']['junction'], above['report']['junction']
    assert jb['walls'] == 2 and jb['tied'] > 0 and jb['max_extension_m'] == pytest.approx(0.002)
    assert ja['walls'] == 3 and ja['merged'] == ja['moved'] > 0 and ja['tied'] == 0   # the gap under the rib closed
    rib = below['nodes'][:, 2] > 0.0021
    assert below['nodes'][rib, 1].min() == pytest.approx(0.03) and below['nodes'][:, 2].min() == pytest.approx(0.002)
    assert sorted(round(w['thickness_median_m'], 6) for w in below['report']['walls']) == [0.003, 0.004]
    wb, rb = _cantilever(below, o)
    wa, ra = _cantilever(above, o)
    assert rb['free_residual'] < 1e-8 and abs(rb['reactions'][:, 2].sum() - 100.0) < 1e-6
    assert wa == pytest.approx(wb, rel=0.02)                              # both picks model the same T


def test_l_corner_outer_and_inner_meet(tl_parts):
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.midsurface import mid_surface
    brep, o = tl_parts['L']
    with cm._gmsh_lock:
        outer = mid_surface(brep, o, _plane(o, 2, 0.0) + _plane(o, 1, 0.0), 4.0, 1e-3, order=2)
        inner = mid_surface(brep, o, _plane(o, 2, 4.0) + _plane(o, 1, 4.0), 4.0, 1e-3, order=2)
    for m in (outer, inner):
        X = m['nodes']
        j = m['report']['junction']
        assert m['tris'].shape[1] == 6 and j['walls'] == 2 and j['merged'] == j['moved'] and j['tied'] == 0
        corner = (np.abs(X[:, 1] - 0.002) < 1e-9) & (np.abs(X[:, 2] - 0.002) < 1e-9)
        assert corner.sum() > 40 and len(np.unique(np.round(X[corner, 0], 9))) == corner.sum()   # one shared line
        assert X[:, 1].min() == pytest.approx(0.002) and X[:, 2].min() == pytest.approx(0.002)
    assert outer['report']['thickness_outliers'] > 0          # rays from the outer face cross into the other leg
    wo, _ = _cantilever(outer, o)
    wi, _ = _cantilever(inner, o)
    assert wo == pytest.approx(wi, rel=0.01)
