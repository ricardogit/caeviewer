"""FASE 11.2: hot spots, comparison (exact / interpolated), dashboard, history, HTML report.

API tests need a local PostgreSQL (scratch DB fixture of test_step_files_api); skipped otherwise.
"""
import struct
import json
import uuid

import numpy as np
import pytest

from app.design.services.fem.mesh import FEMMesh
from app.design.services.post import compare as cmp, hotspots as hsp, service
from app.design.services.post.data import RunData
from test_step_files_api import app  # noqa: F401  (module-scoped scratch-DB fixture)

E, NU, RHO = 210e9, 0.3, 7850.0


def beam_spec(n=8, order=2, load=-1000.0, sy=None):
    m = FEMMesh.generate_grid(np.linspace(0, .2, n + 1), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=order)
    mat = {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO}
    if sy:
        mat = {'type': 'elastoplastic_vonmises', 'E': E, 'nu': NU, 'rho': RHO, 'sigma_y': sy,
               'hardening': {'type': 'perfect'}}
    return {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
            'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()},
            'physics': ['structural'], 'material': mat, 'tier': 2,
            'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': [{'face_set': 'x1', 'force': [0, 0, load]}]}


def make_run(app, graph_id, spec, purpose='run'):  # noqa: F811
    """Create a finished run the way the worker does (solve, HDF5, summary)."""
    from app.design.models.simulation import SimulationRun
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.traceability.hasher import fingerprint
    from app.extensions import db
    with app.app_context():
        fp = fingerprint(spec)
        run = SimulationRun(id=uuid.uuid4(), graph_id=graph_id, graph_version=1, hash=fp['hash'], purpose=purpose,
                            status='running', tier=2, solver_config=spec, inputs=fp['inputs'])
        db.session.add(run)
        db.session.commit()
        k = FEMKernel()
        res = k.solve_sync(spec)
        k._save_results(str(run.id), res, app)
        k._update_run(str(run.id), 'done', res)
        return str(run.id)


# ── units ────────────────────────────────────────────────────────────────────

def test_interpolation_reproduces_its_space():
    """T4 interpolates linear fields exactly, T10 quadratic ones; points outside are flagged."""
    for order, f in ((1, lambda X: 1 + 2 * X[:, 0] - X[:, 1] + 3 * X[:, 2]),
                     (2, lambda X: X[:, 0] ** 2 - 2 * X[:, 1] * X[:, 2] + X[:, 2])):
        m = FEMMesh.generate_grid(np.linspace(0, 1, 4), np.linspace(0, .5, 3), np.linspace(0, .5, 3), order=order)
        rd = type('R', (), {'nodes': m.nodes, 'elements': m.elements})()
        rng = np.random.default_rng(0)
        pts = rng.uniform([0, 0, 0], [1, .5, .5], (500, 3))
        vals, dist = cmp.interpolate(rd, pts, {'f': f(m.nodes)})
        assert np.abs(vals['f'] - f(pts)).max() < 1e-12 and dist.max() == 0
        _, dist = cmp.interpolate(rd, np.array([[1.2, .2, .2]]), {'f': f(m.nodes)})
        assert 0.2 - 1e-9 <= dist[0] < 0.25          # clipped barycentric projection: an upper bound


def test_lights():
    assert service.light(9.5, 10, 'max') == 'warn' and service.light(8, 10, 'max') == 'ok'
    assert service.light(11, 10, 'max') == 'fail' and service.light(2.5, 2, 'min') == 'ok'
    assert service.light(2.1, 2, 'min') == 'warn' and service.light(None, 2, 'min') == 'none'


# ── API ──────────────────────────────────────────────────────────────────────

def parse_pack(buf):
    n = struct.unpack('<I', buf[:4])[0]
    return json.loads(buf[4:4 + n])


def test_post_api(app):  # noqa: F811
    c = app.test_client()
    gid = c.post('/api/design/graph/', json={'name': 'post test', 'tier': 2}).get_json()['id']
    try:
        c.post(f'/api/design/graph/{gid}/nodes', json={'node_type': 'MATERIAL', 'label': 'Acero',
                                                      'properties': {'E': E, 'nu': NU, 'rho': RHO,
                                                                     'yield_strength': 250e6}})
        c.post(f'/api/design/graph/{gid}/nodes', json={'node_type': 'RESULT', 'label': 'Objetivos',
                                                      'properties': {'target_max_u_mm': 1.0,
                                                                     'target_min_sf': 1.5}})
        coarse = make_run(app, gid, beam_spec(n=8))
        fine = make_run(app, gid, beam_spec(n=16))
        heavy = make_run(app, gid, beam_spec(n=16, load=-4000.0))

        # hot spots: at the clamp, margin vs σy of the study's MATERIAL node, convergence vs the coarse run
        h = c.get(f'/api/design/post/runs/{fine}/hotspots').get_json()
        assert h['hotspots'] and h['limit_mpa'] == pytest.approx(250) and 'MATERIAL' not in h['limit_source']
        top = h['hotspots'][0]
        # near the clamp (the full clamp restrains the lateral strain: the nodal peak is one layer in)
        assert top['point_mm'][0] < 0.1 * 200 and top['face'] in ('z0', 'z1', 'y0', 'y1')
        assert top['safety_factor'] == pytest.approx(250 / top['value_mpa'])
        assert h['convergence_ref']['run_id'] == coarse and top['convergence'] is not None
        # 4 kN: no convergence reference (other load), larger stress
        h4 = c.get(f'/api/design/post/runs/{heavy}/hotspots').get_json()
        assert h4.get('convergence_ref') is None
        assert h4['hotspots'][0]['value_mpa'] == pytest.approx(4 * top['value_mpa'], rel=1e-9)

        # comparison: same mesh = exact difference (linear in the load), other mesh = interpolated
        r = c.get(f'/api/design/post/runs/{heavy}/compare/{fine}').get_json()
        assert r['mode'] == 'exact' and r['max_vm_a_mpa'] == pytest.approx(4 * r['max_vm_b_mpa'], rel=1e-9)
        assert r['parameter_delta']
        r = c.get(f'/api/design/post/runs/{fine}/compare/{coarse}').get_json()
        assert r['mode'] == 'interpolated' and r['outside_fraction'] == 0
        assert r['max_d_u_mm'] < 0.05 * r['a']['max_u_mm']
        pack = parse_pack(c.get(f'/api/design/solver/{fine}/surface?against={coarse}').data)
        assert pack['compare']['mode'] == 'interpolated' and 'd_vm' in pack['units']

        # dashboard: lights vs the RESULT targets; history: the load varies
        d = c.get(f'/api/design/post/{gid}/dashboard').get_json()
        row = d['versions'][0]
        assert row['run']['run_id'] == heavy and row['run']['mass_kg'] == pytest.approx(0.2 * 0.02 ** 2 * RHO)
        assert row['lights']['safety_factor'] in ('ok', 'warn', 'fail') and row['lights']['f1_hz'] == 'none'
        hist = c.get(f'/api/design/post/{gid}/history').get_json()
        assert len(hist['runs']) == 3 and hist['inputs']

        # HTML report: one file, no external resource, the surface embedded
        html = c.get(f'/api/design/solver/{fine}/report?format=html').get_data(as_text=True)
        assert html.startswith('<!doctype html>') and 'const D=' in html and 'http' not in html.split('<script>')[1]
        assert 'Puntos calientes' in html and '250' in html
    finally:
        c.delete(f'/api/design/graph/{gid}?cascade=1')


def test_hotspots_regions_on_a_beam():
    """Clamped beam under tip load: the peak is at the clamp; NMS keeps one hot spot per region."""
    from app.design.services.fem.kernel import FEMKernel
    import os
    import tempfile
    spec = beam_spec(n=10)
    res = FEMKernel().solve_sync(spec)
    with tempfile.TemporaryDirectory() as d:
        app_ = type('A', (), {'config': {'SOLVER_DATA_DIR': d}})()
        FEMKernel()._save_results('x', res, app_)
        rd = RunData(os.path.join(d, 'x.h5'))
    out = hsp.find(rd, face_sets={k: np.asarray(v) for k, v in spec['face_sets'].items()})
    hs = out['hotspots']
    assert hs[0]['point_mm'][0] <= 200 / 10 + 1e-9                # first node layer in from the clamp
    assert hs[0]['value_pa'] == pytest.approx(rd.vm[rd.surface_nodes].max())
    pts = np.array([h['point_mm'] for h in hs])
    d = np.linalg.norm(pts[:, None] - pts[None], axis=2) + np.eye(len(pts)) * 1e9
    assert d.min() >= out['radius_m'] * 1000 - 1e-9
    assert all(h['value_pa'] >= hsp.MIN_FRACTION * out['peak_pa'] for h in hs)
