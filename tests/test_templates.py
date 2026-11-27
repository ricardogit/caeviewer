"""Study templates, face mapping onto other parts and batches (FASE 11.10).

Face matching is DB-free; the template / batch tests need a local PostgreSQL (TEST_DATABASE_URL, default caedb_test,
created if missing; skipped otherwise) and Gmsh (sample plates registered as ready geometries).
"""
import pytest

from app.design.services.templates import facematch
from app.design.services.templates.service import find_slots, set_path

U1 = '11111111-1111-1111-1111-111111111111'
U2 = '22222222-2222-2222-2222-222222222222'


def plate_faces(L, W, T, holes):
    f = [{'surface_type': 'plane', 'area': W * T, 'centroid': [0, W / 2, T / 2], 'normal': [-1, 0, 0]},
         {'surface_type': 'plane', 'area': W * T, 'centroid': [L, W / 2, T / 2], 'normal': [1, 0, 0]},
         {'surface_type': 'plane', 'area': L * T, 'centroid': [L / 2, 0, T / 2], 'normal': [0, -1, 0]},
         {'surface_type': 'plane', 'area': L * T, 'centroid': [L / 2, W, T / 2], 'normal': [0, 1, 0]},
         {'surface_type': 'plane', 'area': L * W, 'centroid': [L / 2, W / 2, 0], 'normal': [0, 0, -1]},
         {'surface_type': 'plane', 'area': L * W, 'centroid': [L / 2, W / 2, T], 'normal': [0, 0, 1]}]
    for x, y, d in holes:
        f.append({'surface_type': 'cylinder', 'area': 3.14159 * d * T, 'centroid': [x, y, T / 2], 'radius': d / 2})
    return f, [0, 0, 0, L, W, T]


def test_find_and_set_slots():
    props = {'entity_ids': [U1], 'morphs': [{'entity_ids': [U2], 'amount_mm': 1}], 'face_set': 'x',
             'slave_entity_ids': [U1, U2], 'notes': ['a'], 'morph_anchor_ids': [U2]}
    slots = dict(find_slots(props))
    assert set(slots) == {('entity_ids',), ('morphs', 0, 'entity_ids'), ('slave_entity_ids',),
                          ('morph_anchor_ids',)}
    set_path(props, ('morphs', 0, 'entity_ids'), ['new'])
    assert props['morphs'][0]['entity_ids'] == ['new']


def test_scaled_part_maps_ends_and_hole():
    src, sb = plate_faces(200, 60, 10, [(100, 30, 10)])
    tgt, tb = plate_faces(320, 80, 14, [(160, 40, 18)])
    tgt = tgt[::-1]                                   # another face order
    slots = [{'id': 'fix', 'faces': [src[0]]}, {'id': 'load', 'faces': [src[1]]}, {'id': 'hole', 'faces': [src[6]]},
             {'id': 'sides', 'faces': [src[2], src[3]]}]
    res = {r['id']: r for r in facematch.match(slots, sb, tgt, tb)}
    assert all(r['ok'] for r in res.values())
    assert tgt[res['fix']['targets'][0]]['normal'] == [-1, 0, 0]
    assert tgt[res['load']['targets'][0]]['normal'] == [1, 0, 0]
    assert tgt[res['hole']['targets'][0]]['surface_type'] == 'cylinder'
    assert [tgt[j]['normal'] for j in res['sides']['targets']] == [[0, -1, 0], [0, 1, 0]]
    assert res['fix']['confidence'] > 0.8


def test_two_similar_holes_are_ambiguous_unless_positions_differ():
    src, sb = plate_faces(200, 60, 10, [(100, 30, 10)])
    twin, tb = plate_faces(200, 60, 10, [(98, 30, 10), (102, 30, 10)])
    r = facematch.match([{'id': 'hole', 'faces': [src[6]]}], sb, twin, tb)[0]
    assert r['ambiguous'] and not r['ok']
    apart, ab = plate_faces(200, 60, 10, [(40, 30, 10), (160, 30, 10)])
    src2, sb2 = plate_faces(200, 60, 10, [(50, 30, 10)])
    r2 = facematch.match([{'id': 'hole', 'faces': [src2[6]]}], sb2, apart, ab)[0]
    assert r2['ok'] and apart[r2['targets'][0]]['centroid'][0] == 40


def test_missing_feature_has_low_confidence():
    src, sb = plate_faces(200, 60, 10, [(100, 30, 10)])
    plain, pb = plate_faces(200, 60, 10, [])
    r = facematch.match([{'id': 'hole', 'faces': [src[6]]}], sb, plain, pb)[0]
    assert not r['ok'] and r['confidence'] < facematch.MIN_CONFIDENCE


# ── DB ──────────────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture(scope='module')
def app(tmp_path_factory):
    psycopg2 = pytest.importorskip('psycopg2')
    pytest.importorskip('gmsh')
    from config.config import TestingConfig
    url = str(TestingConfig.SQLALCHEMY_DATABASE_URI)
    base, name = url.replace('postgresql+psycopg2://', 'postgresql://').rsplit('/', 1)
    try:
        conn = psycopg2.connect(base + '/postgres', connect_timeout=3)
    except Exception as e:
        pytest.skip(f'PostgreSQL not available: {e}')
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', (name,))
        if cur.fetchone() is None:
            cur.execute(f'CREATE DATABASE "{name}"')
    conn.close()
    from sqlalchemy import text
    from app import create_app
    from app.extensions import db
    app = create_app('testing')
    d = tmp_path_factory.mktemp('data')
    app.config.update(DATA_DIR=str(d), SOLVER_DATA_DIR=str(d / 'solver'))
    (d / 'solver').mkdir()
    with app.app_context():
        db.session.execute(text('DROP SCHEMA public CASCADE; CREATE SCHEMA public'))
        db.session.commit()
        db.create_all()
    yield app
    with app.app_context():
        db.session.remove()
        db.session.execute(text('DROP SCHEMA public CASCADE; CREATE SCHEMA public'))
        db.session.commit()


class _Sock:
    def emit(self, *a, **k):
        pass


def _solve_queued(app):
    from app.design.services.fem.kernel import FEMKernel
    from app.jobs.models import Job
    from app.extensions import db
    for j in Job.query.filter_by(kind='fem.solve', status='queued').all():
        FEMKernel().solve_async(app=app, run_id=j.payload['run_id'], solver_spec=j.payload['spec'], socketio=_Sock())
        j.status = 'succeeded'
        db.session.commit()


def _study(c, geo_id, fix_ids, load_ids):
    G = '/api/design/graph'
    gid = c.post(f'{G}/', json={'name': 'placa', 'tier': 1}).get_json()['id']

    def add(t, label, props):
        r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
        assert r.status_code == 201, r.get_json()
        return r.get_json()['node_id']
    geo = add('GEOMETRY', 'placa', {'geometry_id': geo_id, 'mesh_size_mm': 12, 'element_order': 1})
    mat = add('MATERIAL', 'acero', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850})
    bc = add('BC', 'empotrado', {'bc_type': 'fixed', 'entity_ids': fix_ids})
    ld = add('LOAD', 'tracción', {'load_type': 'force', 'magnitude': 10, 'unit': 'kN', 'dir_x': 1, 'dir_y': 0,
                                  'dir_z': 0, 'entity_ids': load_ids})
    for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
        assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code == 201
    return gid, ld


def test_template_instantiate_and_batch(app, tmp_path):
    from app.design.services.templates import samples
    c = app.test_client()
    with app.app_context():
        g1 = samples.register(samples.build_plate(tmp_path / 'a.brep', 200, 60, 10, [(100, 30, 10)]), 'A')
        g2 = samples.register(samples.build_plate(tmp_path / 'b.brep', 300, 80, 12, [(150, 40, 16)]), 'B')
        g3 = samples.register(samples.build_plate(tmp_path / 'c.brep', 200, 60, 10, [(98, 30, 10), (102, 30, 6)]),
                              'C')
        fix = samples.face_id(g1.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0]) < 1e-6)
        load = samples.face_id(g1.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0] - 200) < 1e-6)
        ids = (str(g1.id), str(g2.id), str(g3.id))
        b_fix = samples.face_id(g2.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0]) < 1e-6)
        b_load = samples.face_id(g2.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0] - 300) < 1e-6)
    gid, ld = _study(c, ids[0], fix, load)
    T = '/api/design/templates'
    bad = c.post(f'{T}/', json={'graph_id': gid, 'name': 'x', 'parameters': [{'id': 'nope'}]})
    assert bad.status_code == 422
    r = c.post(f'{T}/', json={'graph_id': gid, 'name': 'Placa a tracción',
                              'parameters': [{'id': f'{ld}:magnitude', 'range': [1, 50]}]})
    assert r.status_code == 201, r.get_json()
    t = r.get_json()
    assert t['kind'] == 'cad' and len(t['slots']) == 2 and t['parameters'][0]['id'] == 'n3:magnitude'
    m = c.post(f"{T}/{t['id']}/match", json={'geometry_id': ids[1]}).get_json()
    assert m['ok']
    got = {s['id']: s['entity_ids'] for s in m['slots']}
    assert got['n2:entity_ids'] == b_fix and got['n3:entity_ids'] == b_load
    # instantiate with a value
    r = c.post(f"{T}/{t['id']}/instantiate", json={'geometry_id': ids[1], 'values': {'n3:magnitude': 20}})
    assert r.status_code == 201, r.get_json()
    nodes = c.get(f"/api/design/graph/{r.get_json()['graph_id']}").get_json()['nodes']
    lp = next(n['data']['properties'] for n in nodes if n['data']['node_type'] == 'LOAD')
    gp = next(n['data']['properties'] for n in nodes if n['data']['node_type'] == 'GEOMETRY')
    assert lp['magnitude'] == 20 and lp['entity_ids'] == b_load and gp['geometry_id'] == ids[1]
    bad = c.post(f"{T}/{t['id']}/instantiate", json={'values': {'n3:magnitude': 'abc'}})
    assert bad.status_code == 422
    # batch: source part, scaled part, and a part where a slot is fine (ends) → all run
    r = c.post(f"{T}/{t['id']}/batch", json={'name': 'lote', 'items': [
        {'label': 'A 10 kN', 'geometry_id': ids[0]}, {'label': 'B 20 kN', 'geometry_id': ids[1],
                                                      'values': {'n3:magnitude': 20}},
        {'label': 'C', 'geometry_id': ids[2]}]})
    assert r.status_code == 201, r.get_json()
    b = r.get_json()
    assert [i['status'] for i in b['items']] == ['queued', 'queued', 'queued']
    with app.app_context():
        _solve_queued(app)
    b = c.get(f"{T}/batches/{b['id']}").get_json()
    assert b['status'] == 'done' and all(i['status'] == 'done' for i in b['items']), b
    mA, mB = b['items'][0]['metrics'], b['items'][1]['metrics']
    # axial bar: u = F L / (E A) (hole and clamp perturb it); B has 2× F, 1.5× L, (80·12)/(60·10) = 1.6× A
    ratio = mB['max_u_mm'] / mA['max_u_mm']
    assert 1.4 < ratio < 2.4
    assert mA['mass_kg'] > 0 and mB['mass_kg'] / mA['mass_kg'] > 2.2


def test_ambiguous_slot_needs_face_map(app, tmp_path):
    from app.design.services.templates import samples
    c = app.test_client()
    with app.app_context():
        g1 = samples.register(samples.build_plate(tmp_path / 'h.brep', 200, 60, 10, [(100, 30, 10)]), 'H')
        g2 = samples.register(samples.build_plate(tmp_path / 'hh.brep', 200, 60, 10,
                                                  [(90, 30, 10), (110, 30, 10)]), 'HH')
        hole = samples.face_id(g1.id, lambda e: e.surface_type == 'cylinder')
        fix = samples.face_id(g1.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0]) < 1e-6)
        h2 = samples.face_id(g2.id, lambda e: e.surface_type == 'cylinder')
        ids = str(g1.id), str(g2.id)
    gid, _ = _study(c, ids[0], fix, hole)
    t = c.post('/api/design/templates/', json={'graph_id': gid, 'name': 'agujero'}).get_json()
    m = c.post(f"/api/design/templates/{t['id']}/match", json={'geometry_id': ids[1]}).get_json()
    hs = next(s for s in m['slots'] if s['id'] == 'n3:entity_ids')
    assert not m['ok'] and hs['ambiguous']
    r = c.post(f"/api/design/templates/{t['id']}/instantiate", json={'geometry_id': ids[1]})
    assert r.status_code == 422 and 'match' in r.get_json()
    r = c.post(f"/api/design/templates/{t['id']}/instantiate",
               json={'geometry_id': ids[1], 'face_map': {'n3:entity_ids': [h2[0]]}})
    assert r.status_code == 201
    r = c.post(f"/api/design/templates/{t['id']}/batch", json={'items': [{'geometry_id': ids[1]}], 'launch': False})
    assert r.get_json()['items'][0]['status'] == 'mapping_failed'
