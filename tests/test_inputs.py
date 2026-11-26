"""FASE 11.15: unified input validation — node schema, parity fixture, workflow compatibility matrix, guards.

The API tests need a local PostgreSQL (scratch DB fixture of test_step_files_api); skipped otherwise.
"""
import json

import pytest

from app.design.services.inputs import compat, fixture, guard, schema
from test_step_files_api import app  # noqa: F401  (module-scoped scratch-DB fixture)


# ── schema ───────────────────────────────────────────────────────────────────

def test_fixture_is_current():
    """The frontend evaluates the same cases: regenerate with `python -m app.design.services.inputs.fixture`."""
    with open(fixture.PATH, encoding='utf-8') as f:
        on_disk = json.load(f)
    assert on_disk == json.loads(json.dumps(fixture.build())), 'run: python -m app.design.services.inputs.fixture'


def test_every_generated_bad_value_is_rejected():
    """Hito 11.15 (schema part): every out-of-range / wrong-type / unknown value of every field of every variant,
    every missing required field and every broken cross rule → exactly that field rejected."""
    g = fixture.generated()
    assert len(g) > 900
    for t, p, m, k in g:
        keys = [e['key'] for e in schema.validate(t, p, m)]
        assert (k in keys) if m == 'complete' else keys == [k], (t, p, m, k, keys)


def test_schema_rules():
    v = schema.validate
    assert v('MATERIAL', {'E': 210e9, 'nu': 0.3, 'rho': 7850}, 'complete') == []
    assert v('MATERIAL', {'E': '2.1e11', 'nu': '0.3'}) == []                 # forms send text
    keys = {e['key'] for e in v('MATERIAL', {'E': 0, 'nu': 0.5, 'rho': -1})}
    assert keys == {'E', 'nu', 'rho'}
    assert v('MATERIAL', {'E': '1_000'})[0]['message'] == 'debe ser un número'     # strict like the JS side
    assert v('MATERIAL', {'E': 'nan'})[0]['message'] == 'debe ser un número'
    assert v('MATERIAL', {'E': ''}) == [] and v('MATERIAL', {'E': None}) == []      # empty = not given
    # required fields only in 'complete' (a node can be saved half filled)
    assert v('CONNECTOR', {'connector_type': 'bolt'}) == []
    assert [e['key'] for e in v('CONNECTOR', {'connector_type': 'bolt'}, 'complete')] == ['diameter_mm']
    # discriminator: unknown type, variant fields, cross rules
    assert v('LOAD', {'load_type': 'teleport'})[0]['key'] == 'load_type'
    assert v('ANALYSIS', {'analysis_type': 'harmonic', 'f_start': 10, 'f_end': 10})[0]['key'] == 'f_end'
    assert v('ANALYSIS', {'analysis_type': 'harmonic', 'f_start': 'x', 'f_end': 10})[0]['key'] == 'f_start'  # no cross
    assert v('ANALYSIS', {'analysis_type': 'transient', 'hht_alpha': -1 / 3}) == []          # bound included
    assert v('ANALYSIS', {'analysis_type': 'modal', 'n_modes': 6.0}) == []                  # integral float ok
    assert v('BC', {'bc_type': 'temperature', 'temperature': -273.15})[0]['message'] == 'debe ser > -273.15'
    assert v('MATERIAL', {'model_type': 'linear_elastic_orthotropic', 'axis_1': [0, 0, 1e-3]}) == []
    assert schema.message(v('MATERIAL', {'E': -1}), 'Acero') == '"Acero": E debe ser > 0'


def test_schema_accepts_what_the_spec_builder_solves():
    """Defaults of the node forms and of the hitos' graphs pass the schema."""
    ok = [('GEOMETRY', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 20,
                        'element_order': 2}),
          ('MATERIAL', {'model_type': 'newtonian_fluid', 'mu': 1e-3, 'rho': 1000, 'flow_model': 'rans_k_epsilon',
                        'inlet_intensity': 5, 'transient': True, 't_end': 2, 'time_unit': 's', 'time_steps': 40}),
          ('MATERIAL', {'model_type': 'shallow_water', 'manning_n': 0.025, 't_end': 6, 'time_unit': 'h',
                        'vertical_layers': 6, 'closure': 'k_epsilon', 'eos': 'unesco'}),
          ('MATERIAL', {'model_type': 'porous_medium', 'K': 1e-4, 'K_unit': 'm/s', 'Ss': 1e-5, 'porosity': 0.25,
                        'transient': True, 'dt_growth': 1.2}),
          ('BC', {'bc_type': 'velocity', 'vx': 1, 'unit': 'm/s', 'turbulence_intensity': 5}),
          ('LOAD', {'load_type': 'force', 'magnitude': 1, 'unit': 'kN', 'dir_x': 0, 'dir_y': 0, 'dir_z': -1}),
          ('CONNECTOR', {'connector_type': 'contact', 'tie_mode': 'auto', 'friction': 0.3, 'load_steps': 2}),
          ('ANALYSIS', {'analysis_type': 'transient', 't_end': 10, 'time_unit': 'ms', 'n_steps': 200,
                        'scheme': 'hht', 'hht_alpha': -0.1, 'load_time': 'half_sine', 't1': 1, 'damping_kind': 'modal',
                        'zeta': 2})]
    for t, p in ok:
        assert schema.validate(t, p, 'complete') == [], (t, p)


# ── compatibility matrix ─────────────────────────────────────────────────────

def _beam(**kw):
    s = {'mesh_source': 'beam', 'mesh_params': {'order': 2}, 'physics': ['structural'],
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
         'bcs': [{'dofs': [0, 1, 2], 'values': [0, 0, 0], 'face_set': 'fixed'}],
         'loads': [{'force': [0, 0, -1000], 'face_set': 'tip'}]}
    s.update(kw)
    return s


def kinds(spec, wf):
    return [r['kind'] for r in compat.check(spec, wf)]


def test_compat_matrix():
    m = compat.matrix(_beam())
    assert all(m[w]['ok'] for w in ('run', 'adaptive', 'topology', 'rom', 'uncertainty', 'export'))
    assert not m['env_scenarios']['ok']
    # the old prepare_spec rules (same kinds)
    th = _beam(physics=['structural', 'thermal'])
    assert kinds(th, 'rom')[0] == 'physics_unsupported' and kinds(th, 'run') == []
    fluid = _beam(material={'type': 'newtonian_fluid', 'mu': 1e-3, 'rho': 1000}, physics=['fluid'])
    assert 'nonlinear_unsupported' in kinds(fluid, 'topology')
    assert 'un fluido' in compat.check(fluid, 'topology')[0]['message']             # not «material no lineal»
    assert kinds(_beam(ties=[{'auto': True}]), 'adaptive') == ['connections_unsupported']
    assert kinds(_beam(analysis={'type': 'modal'}), 'uncertainty') == ['dynamic_unsupported']
    ortho = _beam(material={'type': 'linear_elastic_orthotropic', 'rho': 1})
    assert kinds(ortho, 'rom') == ['anisotropic_unsupported'] and kinds(ortho, 'topology') == []
    # gaps closed (used to fail in the worker)
    pres = _beam(bcs=[{'dofs': [0], 'values': [1e-3], 'face_set': 'tip'}, _beam()['bcs'][0]])
    assert kinds(pres, 'topology') == kinds(pres, 'rom') == ['prescribed_unsupported']
    assert kinds(pres, 'adaptive') == [] and kinds(pres, 'run') == []
    grav = _beam(loads=[{'gravity': [0, 0, -9.81]}])
    assert kinds(grav, 'topology') == ['body_load_unsupported'] and kinds(grav, 'rom') == []
    assert kinds(_beam(loads=[]), 'topology') == ['loads_missing']
    assert kinds(_beam(mesh_params={'order': 1}, material={'type': 'newtonian_fluid', 'mu': 1}, physics=['fluid']),
                 'run') == ['element_order']
    assert kinds(_beam(analysis={'type': 'modal'}, physics=['structural', 'thermal']), 'run') == ['dynamic_unsupported']
    assert kinds(_beam(analysis={'type': 'modal'}, material={'type': 'linear_elastic_isotropic', 'E': 1, 'nu': 0.3,
                                                             'rho': 0}), 'run') == ['density_missing']
    assert kinds(_beam(contacts=[{'auto': True}], physics=['structural', 'thermal']), 'run') == \
        ['connections_unsupported']
    assert kinds(_beam(time={'t_end': 1}), 'export') == ['export_unsupported']
    with pytest.raises(guard.IncompatibleStudy) as e:
        guard.assert_compatible(pres, 'topology')
    assert e.value.to_dict()['kind'] == 'prescribed_unsupported'
    guard.assert_compatible(pres, 'reproduce')                      # = run: fine


# ── API ──────────────────────────────────────────────────────────────────────

def _study(c, bc_value=0.0, order=2, material=None):
    gid = c.post('/api/design/graph/', json={'name': 'inputs test', 'tier': 1}).get_json()['id']
    nodes = [('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 200, 'width_mm': 20, 'height_mm': 20, 'n_div': 4,
                                    'element_order': order}),
             ('MATERIAL', 'Acero', material or {'E': 210e9, 'nu': 0.3, 'rho': 7850}),
             ('BC', 'Empotre', {'bc_type': 'fixed', 'face_set': 'fixed'}),
             ('LOAD', 'Punta', {'load_type': 'force', 'magnitude': 100, 'unit': 'N'})]
    if bc_value:
        nodes.append(('BC', 'Desplazado', {'bc_type': 'roller_z', 'face_set': 'tip', 'value': bc_value}))
    ids = {}
    for t, label, props in nodes:
        r = c.post(f'/api/design/graph/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
        assert r.status_code == 201, r.get_json()
        ids[label] = r.get_json()['node_id']
    return gid, ids


def test_api_guards(app):  # noqa: F811
    from app.jobs.models import Job
    c = app.test_client()
    s = c.get('/api/design/graph/input-schema').get_json()
    assert s['version'] == schema.VERSION and 'MATERIAL' in s['nodes'] and 'topology' in s['workflows']

    gid, ids = _study(c)
    # node save: types / ranges → 422 with the fields
    r = c.post(f'/api/design/graph/{gid}/nodes', json={'node_type': 'MATERIAL', 'label': 'Malo',
                                                      'properties': {'E': -5, 'nu': 0.7}})
    assert r.status_code == 422 and r.get_json()['kind'] == 'input_schema'
    assert {f['key'] for f in r.get_json()['fields']} == {'E', 'nu'}
    r = c.put(f'/api/design/graph/{gid}/nodes/{ids["Acero"]}', json={'properties': {'E': 'mucho', 'nu': 0.3}})
    assert r.status_code == 422 and '"Acero": E debe ser un número' in r.get_json()['error']
    assert c.put(f'/api/design/graph/{gid}/nodes/{ids["Acero"]}',
                 json={'label': 'Acero', 'pos_x': 10}).status_code == 200           # no properties: not checked

    # preflight: matrix + ready
    p = c.get(f'/api/design/solver/{gid}/preflight').get_json()
    assert p['ready'] and p['workflows']['topology']['ok'] and not p['workflows']['env_scenarios']['ok']

    # a node saved before the schema existed (bypassing the API) blocks the run with its fields
    from app.design.models.graph import DesignNode
    from app.extensions import db
    with app.app_context():
        n = db.session.get(DesignNode, ids['Acero'])
        n.properties = {'E': 210e9, 'nu': 0.3, 'rho': 7850, 'model_type': 'elastoplastic_vonmises'}  # σy missing
        db.session.commit()
    p = c.get(f'/api/design/solver/{gid}/preflight').get_json()
    assert not p['ready'] and any(i.get('kind') == 'input_schema' for i in p['issues'])
    n_jobs = _count(app, Job)
    r = c.post(f'/api/design/solver/{gid}/run', json={})
    assert r.status_code == 422 and r.get_json()['kind'] == 'input_schema'
    assert r.get_json()['issues'][0]['fields'][0]['key'] == 'yield_strength'
    assert _count(app, Job) == n_jobs
    assert c.delete(f'/api/design/graph/{gid}?cascade=1').status_code in (200, 204)

    # prescribed displacement: topology / ROM refused at the door (it used to fail in the worker)
    gid, _ = _study(c, bc_value=0.1)
    p = c.get(f'/api/design/solver/{gid}/preflight').get_json()
    assert p['workflows']['topology']['reasons'][0]['kind'] == 'prescribed_unsupported'
    assert p['workflows']['adaptive']['ok'] and p['workflows']['run']['ok']
    for url in (f'/api/design/topology/{gid}/run-simp', f'/api/design/rom/{gid}/build'):
        r = c.post(url, json={})
        assert r.status_code == 422 and r.get_json()['kind'] == 'prescribed_unsupported', (url, r.get_json())
    assert _count(app, Job) == n_jobs
    assert c.delete(f'/api/design/graph/{gid}?cascade=1').status_code in (200, 204)

    # fluid on linear elements: refused before the queue
    gid, _ = _study(c, order=1, material={'model_type': 'newtonian_fluid', 'mu': 1e-3, 'rho': 1000})
    r = c.post(f'/api/design/solver/{gid}/run', json={})
    assert r.status_code == 422 and r.get_json()["kind"] == "element_order", r.get_json()
    assert _count(app, Job) == n_jobs
    assert c.delete(f'/api/design/graph/{gid}?cascade=1').status_code in (200, 204)


def _count(app, model):
    with app.app_context():
        return model.query.count()
