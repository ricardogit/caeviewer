"""FASE 11.8: learned surrogates — Kriging, POD field model, EGO, training / loading from run files (DB-free)."""
import json
import os

import h5py
import numpy as np
import pytest

from app.design.services.learn.ego import EGOError, ego
from app.design.services.learn.field import FieldError, FieldModel
from app.design.services.learn.gp import GP, GPError, expected_improvement, prob_le


def branin(X):
    x, y = -5 + 15 * X[:, 0], 15 * X[:, 1]
    return (y - 5.1 / (4 * np.pi ** 2) * x ** 2 + 5 / np.pi * x - 6) ** 2 + 10 * (1 - 1 / (8 * np.pi)) * np.cos(x) + 10


def test_gp_interpolates_and_declares_its_error():
    from scipy.stats import qmc
    Z = qmc.LatinHypercube(d=2, seed=3).random(40)
    y = branin(Z)
    g = GP(Z, y, log=False)
    p = g.predict(Z)
    assert np.max(np.abs(p['mean'] - y)) < 1e-3 * np.ptp(y)
    T = qmc.Sobol(d=2, seed=1).random(512)
    real = np.sqrt(np.mean((g(T) - branin(T)) ** 2)) / np.std(branin(T))
    assert g.loo['nrmse'] < 0.1 and real < 0.1
    assert 0.2 < g.loo['nrmse'] / real < 5                       # declared error of the right order
    assert 0.7 <= g.loo['coverage95'] <= 1.0
    assert len(g.loo_points['predicted']) == 40


def test_gp_power_law_in_log_coordinates_is_exact():
    from scipy.stats import qmc
    U = qmc.LatinHypercube(d=2, seed=0).random(12)
    b, h = 0.01 + 0.03 * U[:, 0], 0.02 + 0.04 * U[:, 1]
    Z = np.column_stack([np.log(b), np.log(h)])
    g = GP(Z, 1.0 / (b * h ** 3))
    assert g.log and g.trend == 'linear'
    bt, ht = np.array([0.025]), np.array([0.033])
    v = g(np.column_stack([np.log(bt), np.log(ht)]))[0]
    assert abs(v * bt[0] * ht[0] ** 3 - 1) < 1e-8


def test_gp_restored_from_state_is_identical_and_errors():
    Z = np.random.default_rng(0).random((10, 2))
    y = np.sin(3 * Z[:, 0]) + Z[:, 1]
    g = GP(Z, y)
    st = g.state()
    g2 = GP(g.Z, g.y, log=st['log'], kernel=st['kernel'], trend=st['trend'], hyper={'ell': st['ell'], 'eta': st['eta']})
    T = np.random.default_rng(1).random((5, 2))
    assert np.array_equal(g.predict(T)['std'], g2.predict(T)['std'])
    with pytest.raises(GPError):
        GP(Z[:2], y[:2])
    with pytest.raises(GPError):
        GP(Z, y, kernel='rbf')
    assert expected_improvement(np.array([0.0]), np.array([1e-12]), 1.0)[0] == pytest.approx(1.0)
    assert prob_le(np.array([0.0]), np.array([1.0]), 0.0)[0] == pytest.approx(0.5)


def test_field_model_pod_regression_and_restore():
    x = np.linspace(0, 1, 200)
    rng = np.random.default_rng(0)
    Z = rng.random((25, 2))
    S = np.array([np.exp(-((x - 0.3 - 0.4 * a) / (0.15 + 0.1 * b)) ** 2) for a, b in Z])
    fm = FieldModel(Z, S)
    assert 1 <= fm.r <= 20 and fm.energy > 0.999
    T = rng.random((10, 2))
    truth = np.array([np.exp(-((x - 0.3 - 0.4 * a) / (0.15 + 0.1 * b)) ** 2) for a, b in T])
    mean, std = fm.predict(T)
    rel = np.linalg.norm(mean - truth, axis=1) / np.linalg.norm(truth, axis=1)
    assert rel.mean() < 0.05 and fm.loo['rel_l2_mean'] < 0.05
    assert std.shape == mean.shape and np.all(std >= 0)
    fr = FieldModel.restore(Z, fm.mean, fm.basis, fm.A, fm.state(), fm.loo)
    assert np.array_equal(fr.predict(T)[0], mean)
    with pytest.raises(FieldError):
        FieldModel(Z[:2], S[:2])


def test_ego_branin_and_constrained():
    r = ego(lambda u: {'f': float(branin(u[None])[0])}, 2, {'metric': 'f'}, budget=30, seed=0, tol=1e-6)
    f = branin(np.array(r['U']))
    assert f.min() < 0.397887 * 1.05 and r['n_evals'] <= 30 and r['history']
    r = ego(lambda u: {'f': u[0] + u[1] + 0.1, 'g': u[0] * u[1] + 0.01}, 2, {'metric': 'f'},
            [{'metric': 'g', 'op': 'ge', 'value': 0.26}], budget=30, seed=0)
    b = np.array(r['U'][r['best_index']])
    assert b[0] * b[1] + 0.01 >= 0.26 - 1e-9 and b.sum() + 0.1 < 1.1 * 1.02
    with pytest.raises(EGOError):
        ego(lambda u: {'f': 0.0}, 2, {'metric': 'f'}, n_initial=6, budget=6)


def _fake_runs(tmp, n=12, moving=False):
    """Runs of a 'bar': u_x = F x / (E A) on a line of nodes, two parameters (F, E)."""
    from scipy.stats import qmc
    U = qmc.LatinHypercube(d=2, seed=0).random(n)
    F, E = 100 + 900 * U[:, 0], 1e9 + 4e9 * U[:, 1]
    x = np.linspace(0, 1, 30)
    nodes = np.column_stack([x, 0 * x, 0 * x])
    el = np.array([[i, i + 1, i + 2, i + 3] for i in range(26)])
    tris = np.array([[i, i + 1, i + 2] for i in range(28)])
    pts = []
    for k in range(n):
        rid = f'run{k:02d}'
        u = np.zeros((30, 3))
        u[:, 0] = F[k] * x / (E[k] * 1e-4)
        X = nodes * (1 + 0.1 * U[k, 0]) if moving else nodes
        with h5py.File(os.path.join(tmp, f'{rid}.h5'), 'w') as f:
            f['nodes'], f['elements'], f['surface_triangles'] = X, el, tris
            f['fields/displacement/step_0'] = u
            f['fields/von_mises_nodal/step_0'] = np.full(30, F[k] / 1e-4)
        pts.append({'run_id': rid, 'values': {'a:F': F[k], 'b:E': E[k]}, 'result_hash': rid,
                    'metrics': {'max_u_mm': 1e3 * F[k] / (E[k] * 1e-4), 'max_vm_mpa': F[k] / 1e-4 / 1e6}})
    cfg = {'parameters': [{'id': 'a:F', 'range': [100, 1000]}, {'id': 'b:E', 'range': [1e9, 5e9]}],
           'training': pts, 'metrics': ['max_u_mm', 'max_vm_mpa'], 'fields': ['u', 'vm'],
           'settings': {'kernel': 'matern52', 'max_modes': 20, 'pod_tol': 1e-8, 'log': 'auto'}}
    return cfg


def test_train_load_predict_and_field_pack(tmp_path):
    from app.design.services.binpack import unpack_arrays
    from app.design.services.learn.service import Model, field_pack, train
    cfg = _fake_runs(str(tmp_path))
    out = tmp_path / 'model'
    s = train(cfg, str(tmp_path), str(out))
    assert s['n_train'] == 12 and set(s['metrics']) == {'max_u_mm', 'max_vm_mpa'}
    assert s['metrics']['max_u_mm']['loo']['max_rel'] < 1e-6      # F / E: exact in log coordinates
    assert s['fields']['u']['modes'] >= 1 and not s['mesh']['moving_nodes']
    json.dumps(s)
    m = Model('x', str(out))
    p = m.predict([{'a:F': 500, 'b:E': 2e9}, {'a:F': 2000, 'b:E': 2e9}])
    assert p[0]['metrics']['max_u_mm']['mean'] == pytest.approx(1e3 * 500 / (2e9 * 1e-4), rel=1e-6)
    assert p[0]['in_domain'] and not p[1]['in_domain'] and p[1]['outside_by'] > 0.5
    mean, std = m.field({'a:F': 500, 'b:E': 2e9}, 'u')
    assert np.max(np.abs(mean.reshape(-1, 3)[:, 0] - 500 * np.linspace(0, 1, 30) / (2e9 * 1e-4))) < 1e-3 * 2.5e-3
    header, arrays = unpack_arrays(field_pack(m, {'a:F': 500, 'b:E': 2e9}))
    assert header['predicted'] and {'xyz', 'tris', 'u', 'vm', 'x_u_std', 'x_vm_std'} <= set(arrays)
    assert header['max_vm_mpa'] == pytest.approx(5.0, rel=1e-3)      # linear in F on log inputs


def test_train_moving_nodes_learns_the_geometry(tmp_path):
    from app.design.services.learn.service import Model, train
    cfg = _fake_runs(str(tmp_path), moving=True)
    cfg['metrics'], cfg['fields'] = [], ['u']
    s = train(cfg, str(tmp_path), str(tmp_path / 'm'))
    assert s['mesh']['moving_nodes'] and 'coords' in s['fields']
    m = Model('x', str(tmp_path / 'm'))
    X = m.field({'a:F': 550, 'b:E': 2e9}, 'coords')[0].reshape(-1, 3)
    assert X[-1, 0] == pytest.approx(1 + 0.1 * 0.5, rel=1e-4)     # linear in F, log input: ~1e-5


def test_train_rejects_different_meshes(tmp_path):
    from app.design.services.learn.service import LearnError, train
    cfg = _fake_runs(str(tmp_path))
    with h5py.File(tmp_path / 'run03.h5', 'a') as f:
        del f['elements']
        f['elements'] = np.array([[0, 1, 2, 3]])
    s = train(cfg, str(tmp_path), str(tmp_path / 'm'))          # metrics still learned, fields dropped
    assert s['metrics'] and not s['fields'] and any('malla' in w for w in s['warnings'])
    with pytest.raises(LearnError):                              # fields only → error
        train({**cfg, 'metrics': []}, str(tmp_path), str(tmp_path / 'm2'))


def test_learn_hash_uses_result_hashes_not_run_ids():
    from app.design.services.traceability.hasher import canonical_inputs
    a = {'learn': {'parameters': [], 'metrics': ['max_u_mm'], 'sources': ['s1'],
                   'training': [{'run_id': 'r1', 'values': {'p': 1.0}, 'result_hash': 'h1', 'metrics': {}},
                                {'run_id': 'r2', 'values': {'p': 2.0}, 'result_hash': 'h2', 'metrics': {}}]}}
    b = json.loads(json.dumps(a))
    b['learn']['sources'] = ['other']
    b['learn']['training'] = [{**p, 'run_id': p['run_id'] + 'x'} for p in reversed(b['learn']['training'])]
    assert canonical_inputs(a)['learn'] == canonical_inputs(b)['learn']
    b['learn']['training'][0]['result_hash'] = 'h3'
    assert canonical_inputs(a)['learn'] != canonical_inputs(b)['learn']
