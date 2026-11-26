"""FASE 11.6: manufacturing digital twin (readers, alignment, deviation, as-built mesh, compensation)."""
import struct

import numpy as np
import pytest

from app.design.services.fem.kernel import FEMKernel
from app.design.services.fem.mesh import FEMMesh
from app.design.services.fem import tet_batch as tb
from app.design.services.twin import asbuilt as ab
from app.design.services.twin.readers import ScanReadError, read_scan, write_stl

L, B, H = 0.2, 0.02, 0.02
DATUM = ['fixed', 'y0', 'y1', 'z0']


def beam(h=H, n=12, order=1):
    return FEMMesh.generate_cantilever(length=L, width=B, height=h, n_along_length=n, order=order)


def sample(mesh, n, seed=0, noise=0.0):
    tris = tb.boundary_faces(mesh.elements)
    X = mesh.nodes[tris[:, :3]]
    a = 0.5 * np.linalg.norm(np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]), axis=1)
    rng = np.random.default_rng(seed)
    k = rng.choice(len(tris), n, p=a / a.sum())
    r1, r2 = rng.random(n), rng.random(n)
    s = np.sqrt(r1)
    P = (1 - s)[:, None] * X[k, 0] + (s * (1 - r2))[:, None] * X[k, 1] + (s * r2)[:, None] * X[k, 2]
    return P + noise * rng.standard_normal(P.shape)


def rot(deg):
    t = np.radians(deg)
    return np.array([[np.cos(t), -np.sin(t), 0], [np.sin(t), np.cos(t), 0], [0, 0, 1]])


def spec(**kw):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': L, 'width': B, 'height': H, 'n_along_length': 8, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
         'bcs': [{'node_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'node_set': 'tip', 'force': [0, 0, -500.0]}]}
    s.update(kw)
    return s


def test_readers_round_trip():
    m = beam(n=4)
    tris = tb.boundary_faces(m.elements)
    r = read_scan(write_stl(m.nodes, tris), 'p.stl', 'mm')
    assert r['kind'] == 'stl' and r['triangles'] is not None
    assert r['n_points'] == len(np.unique(tris))
    np.testing.assert_allclose(np.sort(r['points'], 0), np.sort(m.nodes[np.unique(tris)], 0), atol=1e-8)
    V = m.nodes[:20] * 1e3
    csv = 'X;Y;Z\n' + ''.join(f'{a};{b};{c}\n' for a, b, c in V)
    np.testing.assert_allclose(read_scan(csv.encode(), 'p.csv', 'mm')['points'], m.nodes[:20], atol=1e-12)
    hdr = (f'ply\nformat binary_big_endian 1.0\nelement vertex {len(V)}\nproperty float x\nproperty float y\n'
           'property float z\nend_header\n').encode()
    r = read_scan(hdr + V.astype('>f4').tobytes(), 'p.ply', 'mm')
    np.testing.assert_allclose(r['points'], m.nodes[:20], atol=1e-7)
    with pytest.raises(ScanReadError):
        read_scan(b'solid nothing', 'x.stl')
    with pytest.raises(ScanReadError):
        read_scan(b'1 2 3\n', 'x.obj')
    with pytest.raises(ScanReadError):
        read_scan(struct.pack('<3f', 1, 2, 3) * 3, 'x.xyz', 'parsec')


def test_alignment_recovers_pose_and_trims_outliers():
    m = beam(n=8, order=2)
    Pt = sample(m, 8000, noise=2e-6)
    R, t = rot(10), np.array([0.02, -0.01, 0.003])
    Ps = Pt @ R.T + t
    surf = ab.Surface(m)
    R1, t1, info = ab.align(surf, Ps)
    assert np.abs(Ps @ R1.T + t1 - Pt).max() < 2e-6
    rng = np.random.default_rng(1)
    junk = np.column_stack([rng.uniform(0, L, 400), rng.uniform(0, B, 400), np.full(400, -0.003)]) @ R.T + t
    R2, t2, _ = ab.align(surf, np.vstack([Ps, junk]))
    assert np.abs(Ps @ R2.T + t2 - Pt).max() < 1e-5
    lm = [{'scan': np.asarray(q) @ R.T + t, 'nominal': np.asarray(q, float)} for q in ([0, 0, 0], [L, 0, 0], [0, B, H])]
    R3, t3, _ = ab.align(surf, Ps, landmarks=lm)
    assert np.abs(Ps @ R3.T + t3 - Pt).max() < 2e-6
    with pytest.raises(ab.TwinError):
        ab.align(surf, Ps, datum=['nope'])
    with pytest.raises(ab.TwinError):
        ab.align(surf, Ps, landmarks=lm[:2])


def test_deviation_per_face_with_datums():
    m = beam(n=8, order=2)
    real = beam(h=H + 3e-4, n=24)
    Ps = sample(real, 20000, 2) @ rot(5).T + [0.01, 0, 0]
    surf = ab.Surface(m)
    R, t, _ = ab.align(surf, Ps, datum=DATUM)
    dev, s = ab.deviations(surf, Ps @ R.T + t, tolerance=1e-4)
    f = {x['face']: x for x in s['faces']}
    assert f['z1']['mean_m'] == pytest.approx(3e-4, abs=5e-6)
    assert abs(f['z0']['mean_m']) < 2e-6 and abs(f['y0']['mean_m']) < 2e-6
    assert s['out_of_tolerance'] == ['z1'] and f['z1']['ok'] is False
    assert sum(s['histogram']['counts']) == int(dev['inlier'].sum())


def test_as_built_beam_matches_direct_mesh():
    k = FEMKernel()
    real = beam(h=H + 1e-3, n=30)
    Ps = sample(real, 30000, 3, 2e-6) @ rot(7).T + [0.03, 0.01, 0]
    r = k.solve_sync(spec(as_built={'points': Ps, 'datum_faces': DATUM}))
    ref = k.solve_sync(spec(mesh_params={'length': L, 'width': B, 'height': H + 1e-3, 'n_along_length': 8,
                                         'order': 2}))
    assert r['summary']['max_displacement_mm'] == pytest.approx(ref['summary']['max_displacement_mm'], rel=2e-3)
    assert 'dev' in r['extra_fields'] and r['summary']['mesh']['as_built']['node_coverage'] > 0.95
    top = r['mesh'].face_sets['z1']
    np.testing.assert_allclose(r['mesh'].nodes[np.unique(top), 2], H + 1e-3, atol=2e-5)
    assert any(e['key'] == 'dev' for e in r['summary']['extra_fields'])


def test_as_built_hash_uses_content_and_joint_points_follow():
    from app.design.services.traceability.hasher import canonical_inputs
    P = sample(beam(), 500)
    a = canonical_inputs(spec(as_built={'points': P, 'label': 'x'}))
    b = canonical_inputs(spec(as_built={'points': P, 'label': 'y'}))
    c = canonical_inputs(spec(as_built={'points': P + 1e-6}))
    assert a == b and a != c and 'points' not in a['as_built']
    d = canonical_inputs(spec(as_built={'scan': {'id': 'u1', 'path': 'twin/u1/points.npz', 'sha256': 'abc',
                                                 'units': 'mm'}}))
    assert d['as_built']['scan_sha256'] == 'abc' and 'scan' not in d['as_built']


def test_compensation_linear_and_mirror():
    k = FEMKernel()
    r = k.solve_sync(spec(compensation={'tol': 1e-7}))
    c = r['summary']['compensation']
    Xn = k._build_mesh(spec())[0].nodes
    assert c['converged'] and c['iterations'] <= 5
    np.testing.assert_allclose(r['mesh'].nodes + np.asarray(r['displacement']).reshape(-1, 3), Xn, atol=1e-9)
    assert {'comp', 'comp_mag'} <= set(r['extra_fields'])
    real = beam(n=30)
    X = real.nodes.copy()
    X[:, 2] += 2e-4 * (X[:, 0] / L) ** 2 * X[:, 2] / H          # top face higher towards the tip
    real = FEMMesh.from_inline(X, real.elements, node_sets=real.node_sets, face_sets=real.face_sets)
    out = k._build_mesh(spec(as_built={'points': sample(real, 30000, 4), 'datum_faces': DATUM,
                                       'factor': -1.0}))[0]
    np.testing.assert_allclose(out.nodes[:, 2], Xn[:, 2] - 2e-4 * (Xn[:, 0] / L) ** 2 * Xn[:, 2] / H, atol=5e-6)
    with pytest.raises(ValueError):
        k.solve_sync(spec(compensation={'relax': 5}))


def test_compat_and_export_refuse():
    from app.design.services.inputs import compat
    from app.design.services.fem.export_deck import ExportError, check_spec
    assert compat.check(spec(), 'compensation') == []
    fl = spec(material={'type': 'newtonian_fluid', 'mu': 1e-3, 'rho': 1000})
    assert any(r['kind'] == 'physics_unsupported' for r in compat.check(fl, 'compensation'))
    dyn = spec(analysis={'type': 'modal', 'n_modes': 3})
    assert any(r['kind'] == 'dynamic_unsupported' for r in compat.check(dyn, 'compensation'))
    with pytest.raises(ExportError):
        check_spec(spec(as_built={'points': [[0, 0, 0]]}))


def test_graph_mapping(monkeypatch):
    from app.design.services import graph_to_solver_spec as g2s

    class Scan:
        id, name, points_uri, sha256, units = 'a8f5f167-f44f-4964-ae9a-fbc3b2b1c4e1', 'pieza', 'twin/x/points.npz', 'f' * 64, 'mm'

    class Sess:
        @staticmethod
        def get(_model, _id):
            return Scan()
    monkeypatch.setattr('app.extensions.db.session', Sess(), raising=False)
    sp = {}
    g2s._as_built(sp, {}, {'as_built_scan_id': Scan.id, 'as_built_factor': -1, 'as_built_datum_faces': ['fixed'],
                           'as_built_tolerance_mm': 0.1, 'as_built_trim': 0.8,
                           'as_built_landmarks': [{'sx': 0, 'sy': 0, 'sz': 0, 'nx': 1, 'ny': 0, 'nz': 0}] * 3,
                           'as_built_constraints': [{'kind': 'hole', 'face_set': ['hole']}]})
    a = sp['as_built']
    assert a['factor'] == -1 and a['datum_faces'] == ['fixed'] and a['tolerance'] == pytest.approx(1e-4)
    assert a['landmarks'][0]['nominal'] == [0.001, 0.0, 0.0] and a['constraints'][0]['kind'] == 'hole'
    assert a['scan']['sha256'] == 'f' * 64
    with pytest.raises(g2s.GraphSpecError):
        g2s._as_built({}, {}, {'as_built_scan_id': Scan.id, 'as_built_factor': 2})
    with pytest.raises(g2s.GraphSpecError):
        g2s._as_built({}, {}, {'as_built_scan_id': Scan.id, 'as_built_landmarks': [{'sx': 0, 'sy': 0, 'sz': 0,
                                                                                    'nx': 0, 'ny': 0, 'nz': 0}]})
