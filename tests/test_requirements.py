"""REQUIREMENT nodes (post/requirements.py): parsing, compliance, targets merge, validation warnings, schema."""
import math

from app.design.services.post import requirements as rq


def req(metric, limit, **kw):
    return rq.parse('n-' + metric, kw.pop('label', 'R'), {'metric': metric, 'limit': limit, **kw})


def test_parse_and_evaluate():
    r = [req('max_u_mm', 2, req_id='R-1'), req('safety_factor', 1.5, req_id='R-2'),
         req('f1_hz', 100, req_id='R-3'), req('mass_kg', 3, req_id='R-4', verification='test'),
         rq.parse('x', 'R-5', {'metric': 'max_u_mm'})]
    assert r[0]['sense'] == 'max' and r[1]['sense'] == 'min' and r[0]['priority'] == 'must'
    assert not r[4]['complete'] and r[4]['req_id'] == 'R-5'
    ev = rq.evaluate(r, {'max_u_mm': 1.95, 'safety_factor': 3.0, 'mass_kg': 2})
    st = [e['status'] for e in ev]
    assert st == ['warn', 'ok', 'unverified', 'other_method', 'incomplete']
    assert math.isclose(ev[0]['margin'], 0.025) and math.isclose(ev[1]['margin'], 1.0)
    assert 'modal' in ev[2]['why']
    assert rq.overall(ev) == 'warn'
    assert rq.evaluate(r[:1], {'max_u_mm': 2.5})[0]['status'] == 'fail'
    assert rq.evaluate(r[:1], None)[0]['status'] == 'unverified'


def test_overall_priorities():
    must = req('max_u_mm', 2)
    should = req('mass_kg', 1, priority='should')
    assert rq.overall(rq.evaluate([must, should], {'max_u_mm': 1, 'mass_kg': 2})) == 'warn'   # a should fails
    assert rq.overall(rq.evaluate([must, should], {'max_u_mm': 3, 'mass_kg': 0.5})) == 'fail'
    assert rq.overall(rq.evaluate([must, req('f1_hz', 10)], {'max_u_mm': 1})) == 'unverified'
    assert rq.overall(rq.evaluate([must], {'max_u_mm': 1})) == 'ok'
    assert rq.overall([]) == 'none'


def test_fatigue_infinite_life():
    r = [req('fatigue_life_cycles', 1e6)]
    ev = rq.evaluate(r, {'criterion': 'fatigue', 'safety_factor': 2})       # below Se: no finite life reported
    assert ev[0]['status'] == 'ok' and ev[0]['margin'] is None
    ev = rq.evaluate(r, {'criterion': 'fatigue', 'fatigue_life_cycles': 2e5})
    assert ev[0]['status'] == 'fail' and math.isclose(ev[0]['margin'], -0.8)
    assert rq.evaluate(r, {'criterion_error': 'falta σu'})[0]['why'] == 'falta σu'


def test_strictest_targets():
    r = [req('max_u_mm', 2), req('max_u_mm', 1.5), req('safety_factor', 2), req('mass_kg', 1, verification='test'),
         req('fatigue_life_cycles', 1e6)]
    t = rq.strictest(r, {'target_max_u_mm': 1.8, 'target_min_sf': 2.5})
    assert t == {'target_max_u_mm': 1.5, 'target_min_sf': 2.5}


def test_issues():
    r = [req('f1_hz', 50, req_id='A'), req('buckling_factor', 2, req_id='B'), req('fatigue_life_h', 100, req_id='C'),
         req('max_eq_mpa', 200, req_id='A'), req('mass_kg', 1, req_id='D'), req('f1_hz', 50, req_id='E',
                                                                              verification='test')]
    msgs = [i['message'] for i in rq.issues(r, {'analysis': None, 'criterion': None, 'has_density': False})]
    assert len([m for m in msgs if 'no se podrá verificar' in m]) == 5
    assert any('repetido' in m for m in msgs)
    ok = rq.issues(r[:1] + r[2:3], {'analysis': 'random', 'criterion': 'fatigue', 'has_density': True})
    assert [i['node_id'] for i in ok] == ['n-f1_hz']


def test_schema():
    from app.design.services.inputs import schema
    assert not schema.validate('REQUIREMENT', {'metric': 'max_u_mm', 'limit': 2}, 'complete')
    assert schema.validate('REQUIREMENT', {'metric': 'max_u_mm'}, 'complete')
    assert not schema.validate('REQUIREMENT', {'statement': 'texto libre'}, 'save')
    assert schema.validate('REQUIREMENT', {'metric': 'coste'}, 'save')
    assert schema.validate('REQUIREMENT', {'limit': -1}, 'save')
    assert set(schema.REQUIREMENT['fields']['metric']['values']) == set(rq.METRICS)
    from app.design.services.explore.params import SKIP_TYPES
    assert 'REQUIREMENT' in SKIP_TYPES                                      # limits are not design parameters
