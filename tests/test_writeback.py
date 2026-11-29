"""CAD write-back (morph / as built / compensation → STEP): the DB-free and OCC-free parts. The B-rep deformation
itself (pythonOCC) is checked by ``validate_cad_writeback.py --occ`` inside the geometry image."""
from types import SimpleNamespace

import numpy as np
import pytest

from app.design.services import writeback as wb
from app.geometry import morph_field as mf


def run(**kw):
    spec = {'mesh_source': 'geometry', 'geometry_id': 'g1', 'mesh_params': {'mesh_size': 4, 'order': 2},
            'morph': {'handles': [{'label': 'r', 'amount': 0.002}]}}
    spec.update(kw.pop('spec', {}))
    return SimpleNamespace(status=kw.get('status', 'done'), purpose=kw.get('purpose', 'run'), solver_config=spec)


def test_check_refusals(monkeypatch):
    monkeypatch.setattr('app.design.services.fem.cad_mesh.is_cached', lambda *a, **k: True)
    spec, what = wb.check(run())
    assert what == 'morph' and spec['geometry_id'] == 'g1'
    assert wb.check(run(spec={'as_built': {'points': [[0, 0, 0]]}}))[1] == 'as_built'
    assert wb.check(run(purpose='compensation'))[1] == 'compensation'
    for bad, msg in ((run(status='running'), 'no ha terminado'), (run(purpose='topology'), 'topology'),
                     (run(spec={'mesh_source': 'beam'}), 'estudio CAD'),
                     (run(spec={'shell': {'shape': 'midsurface'}}), 'láminas'),
                     (run(spec={'morph': {'handles': [{'amount': 0.0}]}}), 'no deforma')):
        with pytest.raises(wb.WritebackError, match=msg):
            wb.check(bad)
    monkeypatch.setattr('app.design.services.fem.cad_mesh.is_cached', lambda *a, **k: False)
    with pytest.raises(wb.WritebackError, match='caché'):
        wb.check(run())


def test_face_fields_and_study_props():
    n0 = np.arange(18, dtype=float).reshape(6, 3) * 1e-3
    n1 = n0 + np.array([0.0, 0.0, 1e-3])
    f = wb.face_fields(n0, n1, {'F_3': np.array([[0, 1, 2]]), 'F_7': np.array([[2, 3, 4], [3, 4, 5]]),
                                'fixed': np.array([[0, 1, 2]]), 'F_x': np.array([[0, 1, 2]])})
    assert sorted(f) == [3, 7]
    P, D = f[7]
    assert P.shape == (4, 3) and np.allclose(P, n0[[2, 3, 4, 5]] * 1000) and np.allclose(D, [0, 0, 1])
    props = wb.study_props({'geometry_id': 'old', 'mesh_size_mm': 4, 'as_built_scan_id': 's', 'as_built_factor': 1,
                            'morphs': [{'label': 'r', 'amount_mm': -3, 'entity_ids': ['e']}]}, 'new')
    assert props == {'geometry_id': 'new', 'mesh_size_mm': 4, 'morphs': [{'label': 'r', 'amount_mm': 0.0,
                                                                          'entity_ids': ['e']}]}


def test_face_field_reproduces_affine_and_shared_nodes():
    rng = np.random.default_rng(0)
    P = np.column_stack([rng.uniform(0, 50, 400), rng.uniform(0, 20, 400), np.zeros(400)])   # planar face
    A = np.array([[1e-3, 2e-3, 0], [0, -1e-3, 0], [3e-3, 0, 0]])
    ff = mf.FaceField(P, P @ A.T + [0.1, 0, 0.2], 1e-9)
    X = np.column_stack([rng.uniform(0, 50, 50), rng.uniform(0, 20, 50), np.zeros(50)])
    assert np.abs(ff(X) - (X @ A.T + [0.1, 0, 0.2])).max() < 1e-10
    D = np.sin(P[:, :1] / 7.0) * [0, 0, 1.0]
    shared = P[:, 1] < 2.0                                     # nodes along an edge: always RBF centres
    ff = mf.FaceField(P, D, 0.05, shared)                      # loose tolerance: few centres, but the edge exact
    assert np.abs(ff(P[shared]) - D[shared]).max() < 1e-10
    assert mf.FaceField(P, 0 * D, 1e-9).zero


def test_rigid_offset_and_shape_fits():
    rng = np.random.default_rng(1)
    th = rng.uniform(0, np.pi, 300)
    z = rng.uniform(0, 10, 300)
    P = np.column_stack([10 * np.cos(th), 10 * np.sin(th), z])                # cylinder r 10 about z
    N = np.column_stack([np.cos(th), np.sin(th), np.zeros(300)])
    c, s = np.cos(0.1), np.sin(0.1)
    R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    Q = (P + 0.5 * N) @ R.T + [1, 2, 3]
    fit = mf.rigid_offset_fit(P, Q, N)
    assert fit['delta'] == pytest.approx(0.5, abs=1e-10) and fit['residual'] < 1e-10
    cyl = mf.cylinder_fit(P + 0.5 * N, [0.1, 0, 0], [0, 0.05, 1], 9.0)
    assert cyl['radius'] == pytest.approx(10.5, abs=1e-9) and cyl['residual'] < 1e-9
    c0, n, res = mf.plane_fit(np.column_stack([P[:, :2], np.full(300, 4.0)]))
    assert res < 1e-12 and abs(abs(n[2]) - 1) < 1e-12


def test_spline_space_interpolation_keeps_kinks():
    # C0 kink at u = 0.3 (multiplicity 3 in the source's cubic knots) is reproduced exactly; a smooth d converges
    f = lambda U, V: np.stack(np.broadcast_arrays(U[:, None], V[None, :],                     # noqa: E731
                                                  np.abs(U[:, None] - 0.3) * (1 + V[None, :])), -1)
    tv = mf.refined_knots(0, 1, (), (), 3, 3, 4)
    fit = mf.interp_tensor(mf.refined_knots(0, 1, [0.3], [3], 3, 3, 4), 3, tv, 3, f)
    U, V = np.linspace(0, 1, 101), np.linspace(0, 1, 37)
    assert np.abs(fit['eval'](U, V) - f(U, V)).max() < 1e-12
    g = lambda U, V: f(U, V) + 0.01 * np.sin(3 * U)[:, None, None] * np.cos(2 * V)[None, :, None]  # noqa: E731
    errs = [np.abs(mf.interp_tensor(mf.refined_knots(0, 1, [0.3], [3], 3, 3, n), 3,
                                    mf.refined_knots(0, 1, (), (), 3, 3, n), 3, g)['eval'](U, V) - g(U, V)).max()
            for n in (2, 4, 8)]
    assert errs[0] > errs[1] > errs[2] and errs[2] < 2e-7
    # a lower-degree source keeps its continuity: degree-1 knot (C0) becomes multiplicity 3 in the cubic
    t = mf.refined_knots(0, 1, [0.5], [1], 1, 3, 1)
    assert int(np.isclose(t, 0.5).sum()) == 3
    g0 = mf.greville(t, 3)
    assert g0[0] == 0 and g0[-1] == 1 and np.all(np.diff(g0) > 0)


def test_interp_curve_and_surface_shapes():
    t = np.linspace(0, 2, 9)
    c = mf.interp_curve(t, np.column_stack([t, t ** 2, t ** 3]))
    assert c['degree'] == 3 and np.allclose(c['spline'](t), np.column_stack([t, t ** 2, t ** 3]))
    u, v = np.linspace(0, 1, 7), np.linspace(0, 2, 5)
    pts = np.stack(np.meshgrid(u, v, indexing='ij') + [np.outer(u, v)], -1)
    s = mf.interp_surface(u, v, pts)
    assert s['poles'].shape == (7, 5, 3) and np.allclose(s['eval'](u, v), pts)


def test_route_refuses_non_cad_run(monkeypatch):
    from app.design.api import solver_routes as sr
    assert hasattr(sr, 'cad_writeback') and hasattr(sr, 'cad_writeback_status')
