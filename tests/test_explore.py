"""FASE 11.3: design exploration — parameters from the graph, DOE + sensitivities, surrogate, optimization, promotion.

API tests need a local PostgreSQL (scratch DB fixture of test_step_files_api); skipped otherwise. The jobs are run
in-process (``run_explore`` with a stub context) instead of through a worker.
"""
import numpy as np
import pytest

from app.design.services.explore import doe, optimize, surrogate
from app.design.services.explore.params import clip_bounds, default_range
from test_step_files_api import app  # noqa: F401  (module-scoped scratch-DB fixture)


# ── units ────────────────────────────────────────────────────────────────────

def test_ranges_respect_schema_bounds():
    assert default_range(0.3, {'gt': -1, 'lt': 0.5}) == pytest.approx([0.24, 0.36])
    lo, hi = default_range(0.45, {'gt': -1, 'lt': 0.5})
    assert hi < 0.5 and lo == pytest.approx(0.36)
    assert default_range(4, {'ge': 1}, integer=True) == [3, 5]
    assert clip_bounds(-3, {'gt': 0}) > 0


def test_doe_designs_and_cap():
    F = doe.sample('factorial', 2, levels=[3, 4])
    assert F.shape == (12, 2) and set(np.round(F[:, 1], 6)) == {0, 0.333333, 0.666667, 1}
    L = doe.sample('lhs', 3, 10, seed=2)
    assert L.shape == (10, 3) and all(sorted(np.floor(L[:, j] * 10)) == list(range(10)) for j in range(3))
    assert np.array_equal(doe.sample('sobol', 2, 16, seed=1), doe.sample('sobol', 2, 16, seed=1))
    with pytest.raises(doe.DOEError):
        doe.sample('factorial', 4, levels=[8, 8, 8, 8])


def test_sobol_indices_of_an_additive_function():
    """f = Σ aᵢuᵢ: S1 = ST = aᵢ² / Σ a² exactly (uniform inputs)."""
    a = np.array([1.0, 2.0, 3.0])
    r = doe.sobol_indices(lambda U: U @ a, 3, 2 ** 12)
    ex = a ** 2 / np.sum(a ** 2)
    assert np.allclose(r['S1'], ex, atol=5e-3) and np.allclose(r['ST'], ex, atol=5e-3)


def test_surrogate_linear_exact_and_log_coordinates():
    U = doe.sample('lhs', 2, 10, seed=0)
    s = surrogate.RBFSurrogate(U, 1 + U[:, 0] - 2 * U[:, 1], log=False)
    T = np.random.default_rng(1).random((50, 2))
    assert np.abs(s(T) - (1 + T[:, 0] - 2 * T[:, 1])).max() < 1e-12 and s.loo['max_rel'] < 1e-10
    lo, hi = np.array([15.0, 20.0]), np.array([40.0, 60.0])
    X = lo + U * (hi - lo)
    law = lambda X: 3.0 / (X[:, 0] * X[:, 1] ** 3)            # u ∝ 1/(b h³)
    sp = surrogate.RBFSurrogate(surrogate.coords(X, lo, hi), law(X))
    XT = lo + T * (hi - lo)
    assert np.abs(sp(surrogate.coords(XT, lo, hi)) / law(XT) - 1).max() < 1e-10   # power law: exact
    dup = surrogate.RBFSurrogate(np.vstack([U, U[:2]]), np.concatenate([U[:, 0], U[:2, 0]]), log=False)
    assert dup.loo['n'] == 10                                   # duplicates averaged


def test_optimizers():
    def F(u):
        b, h = 0.5 + 1.5 * u[0], 0.5 + 1.5 * u[1]
        return [b * h], [b * h ** 3 - 1]
    for m in ('slsqp', 'cobyla'):
        r = optimize.minimize(F, 2, [0.5, 0.5], method=m)
        assert r['feasible'] and 0.5 + 1.5 * r['u'][1] == pytest.approx(2 ** (1 / 3), rel=1e-5)
    res = optimize.nsga2(lambda u: ([u[0], 1 - u[0] + u[1]], []), 2, pop=20, generations=20, seed=0)
    F2 = res['F'][res['front']]
    assert len(F2) >= 10 and np.abs(F2[:, 0] + F2[:, 1] - 1).max() < 0.05     # front f1 + f2 = 1 (u1 = 0)
    D = optimize.domination_matrix(np.array([[0, 0], [1, 1], [0, 0]]), np.array([0, 0, 1.0]))
    assert D[0, 1] and D[0, 2] and D[1, 2] and not D[1, 0]   # feasible beats infeasible


# ── API + jobs ───────────────────────────────────────────────────────────────

class Ctx:
    def progress(self, *a, **k):
        pass

    def check_cancel(self):
        pass

    def emit_socket(self, *a, **k):
        pass


def _run_job(app, run_id):  # noqa: F811
    from app.extensions import db
    from app.jobs.models import Job
    from app.design.services.explore.runner import run_explore
    with app.app_context():
        job = Job.query.filter_by(simulation_run_id=run_id).first()
        assert job.kind.startswith('explore.')
        run_explore(Ctx(), str(run_id), job.payload['spec'])
        db.session.remove()


def test_explore_api(app):  # noqa: F811
    c = app.test_client()
    G = '/api/design/graph'
    gid = c.post(f'{G}/', json={'name': 'explore test', 'tier': 1}).get_json()['id']
    made = [gid]
    try:
        def add(t, label, props):
            return c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props}).get_json()['node_id']
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20, 'n_div': 6,
                                       'element_order': 2, 'tier': 1})
        mat = add('MATERIAL', 'Acero', {'E': 210e9, 'nu': 0.3, 'rho': 7850, 'yield_strength': 250e6})
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
        ld = add('LOAD', 'Carga', {'load_type': 'force', 'magnitude': 1000, 'unit': 'N', 'dir_z': -1})
        add('RESULT', 'Objetivos', {'target_max_u_mm': 0.5})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k})

        # overrides are applied in memory only
        with app.app_context():
            from app.design.services.graph_to_solver_spec import graph_to_solver_spec
            from app.design.models.graph import DesignNode
            from app.extensions import db
            sp = graph_to_solver_spec(gid, {geo: {'height_mm': 30}})
            assert sp['mesh_params']['height'] == pytest.approx(0.03)
            assert db.session.get(DesignNode, geo).properties['height_mm'] == 20

        st = c.get(f'/api/design/explore/{gid}/setup').get_json()
        pid = {(p['node_id'], p['key']): p['id'] for p in st['parameters']}
        H, B = pid[(geo, 'height_mm')], pid[(geo, 'width_mm')]
        assert (mat, 'E') in pid and (ld, 'magnitude') in pid and (geo, 'n_div') in pid
        assert st['suggested_constraints'] == [{'metric': 'max_u_mm', 'op': 'le', 'value': 0.5,
                                                'from_target': 'target_max_u_mm'}]

        X = '/api/design/explore'
        assert c.post(f'{X}/{gid}/doe', json={'parameters': [{'id': 'nope:x'}],
                                              'settings': {'n_samples': 4}}).status_code == 422
        assert c.post(f'{X}/{gid}/doe', json={'parameters': [{'id': H}], 'settings': {'n_samples': 9999}}).status_code == 413
        assert c.post(f'{X}/{gid}/optimize', json={'parameters': [{'id': H}], 'method': 'pareto',
                                                   'objectives': [{'metric': 'mass_kg'}]}).status_code == 422

        # DOE (b, h) with full runs → sensitivities; the same DOE again reuses every run (same hash)
        body = {'parameters': [{'id': B, 'range': [15, 30]}, {'id': H, 'range': [15, 40]}], 'method': 'lhs',
                'settings': {'n_samples': 10, 'seed': 0}}
        r = c.post(f'{X}/{gid}/doe', json=body)
        assert r.status_code == 202
        doe_id = r.get_json()['run_id']
        _run_job(app, doe_id)
        d = c.get(f'{X}/run/{doe_id}').get_json()
        s = d['summary']
        assert d['status'] == 'done' and s['n_ok'] == 10 and s['n_solved'] == 10
        p0 = s['points'][0]
        assert p0['metrics']['mass_kg'] == pytest.approx(7850 * 0.2 * p0['values'][B] * p0['values'][H] * 1e-6)
        sens = s['sensitivity']['max_u_mm']
        assert sens['spearman'][H] < -0.6 and sens['sobol']['ST'][H] > sens['sobol']['ST'][B]
        r2 = c.post(f'{X}/{gid}/doe', json=body).get_json()['run_id']
        _run_job(app, r2)
        s2 = c.get(f'{X}/run/{r2}').get_json()['summary']
        assert s2['n_cached'] == 10 and s2['n_solved'] == 0
        assert [p['run_id'] for p in s2['points']] == [p['run_id'] for p in s['points']]
        with app.app_context():
            from app.design.models.simulation import SimulationRun
            pr = db.session.get(SimulationRun, p0['run_id'])
            assert pr.purpose == 'explore_point' and str(pr.parent_run_id) == doe_id
            assert any(k.startswith('mesh_params.') for k in pr.parameter_delta)

        # sizing: min mass with u ≤ 0.5 mm → the constraint is active at the optimum
        r = c.post(f'{X}/{gid}/optimize', json={
            'parameters': [{'id': H, 'range': [15, 40]}], 'method': 'sizing',
            'objectives': [{'metric': 'mass_kg', 'sense': 'min'}],
            'constraints': [{'metric': 'max_u_mm', 'op': 'le', 'value': 0.5}],
            'settings': {'algorithm': 'slsqp', 'max_iter': 20, 'fd_step': 1e-4}})
        opt_id = r.get_json()['run_id']
        _run_job(app, opt_id)
        so = c.get(f'{X}/run/{opt_id}').get_json()['summary']
        best = so['points'][so['optimum']]
        assert best['feasible'] and best['metrics']['max_u_mm'] == pytest.approx(0.5, rel=1e-3)
        with app.app_context():
            nodes = DesignNode.query.filter_by(graph_id=gid, node_type='OPTIMIZATION').all()
            assert [n.properties['method'] for n in nodes] == ['sizing']   # one exploration node, updated

        # promote → new version with the optimum height
        pr = c.post(f'{X}/run/{opt_id}/promote', json={'point': 'optimum'})
        assert pr.status_code == 201
        nv = pr.get_json()
        made.append(nv['graph_id'])
        g2 = next(n for n in c.get(f"{G}/{nv['graph_id']}").get_json()['nodes'] if n['data']['node_type'] == 'GEOMETRY')
        assert g2['data']['properties']['height_mm'] == pytest.approx(best['values'][H], rel=1e-12)
        assert c.get(f'{X}/run/{opt_id}').get_json()['summary']['promoted'][0]['version'] == nv['version']

        # Pareto on the DOE surrogate, verified with full runs
        r = c.post(f'{X}/{gid}/optimize', json={
            'parameters': body['parameters'], 'method': 'pareto',
            'objectives': [{'metric': 'mass_kg', 'sense': 'min'}, {'metric': 'max_u_mm', 'sense': 'min'}],
            'evaluator': {'kind': 'surrogate', 'doe_id': doe_id},
            'settings': {'population': 16, 'generations': 10, 'verify_points': 3}})
        par = r.get_json()['run_id']
        _run_job(app, par)
        sp_ = c.get(f'{X}/run/{par}').get_json()['summary']
        ver = sp_['verification']['points']
        assert len(sp_['pareto']) >= 5 and len(ver) == 3 and sp_['n_model_evals'] > 100
        assert all(abs(v['rel_error']['mass_kg']) < 1e-6 and abs(v['rel_error']['max_u_mm']) < 0.05 for v in ver)
        lst = c.get(f'{X}/{gid}/list').get_json()['explorations']
        assert {x['run_id'] for x in lst} >= {doe_id, opt_id, par}
    finally:
        for g in reversed(made):
            assert c.delete(f'{G}/{g}?cascade=1').status_code == 200
