"""Parity fixture between inputs/schema.py and frontend/src/utils/inputRules.js (FASE 11.15).

``python -m app.design.services.inputs.fixture`` writes tests/fixtures/input_rules_cases.json = the schema +
cases + the errors the Python evaluator gives. tests/test_inputs.py checks the file is current; the frontend test
(utils/inputRules.test.js) evaluates the same cases with the same schema and must give the same errors.
"""
import json
import os

from app.design.services.inputs import schema

PATH = os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'tests', 'fixtures', 'input_rules_cases.json')

CASES = [
    ('MATERIAL', {'E': 210e9, 'nu': 0.3, 'rho': 7850}, 'complete'),
    ('MATERIAL', {'E': '210e9', 'nu': '0.3'}, 'save'),
    ('MATERIAL', {'E': -1, 'nu': 0.5, 'rho': -2}, 'save'),
    ('MATERIAL', {'E': 'abc', 'nu': ''}, 'save'),
    ('MATERIAL', {'model_type': 'foo'}, 'save'),
    ('MATERIAL', {'model_type': 'linear_elastic_orthotropic', 'E1': 1e9}, 'save'),
    ('MATERIAL', {'model_type': 'linear_elastic_orthotropic', 'E1': 1e9}, 'complete'),
    ('MATERIAL', {'model_type': 'linear_elastic_orthotropic', 'axis_1': [0, 0, 0], 'axis_2': [1, 0]}, 'save'),
    ('MATERIAL', {'model_type': 'viscoelastic_maxwell', 't_end': 10, 't_unload': 20}, 'save'),
    ('MATERIAL', {'model_type': 'viscoelastic_maxwell', 'time_steps': 2.5}, 'save'),
    ('MATERIAL', {'model_type': 'newtonian_fluid', 'flow_model': 'les'}, 'complete'),
    ('MATERIAL', {'model_type': 'scalar_transport', 'alpha_L': 1, 'alpha_T': 2, 'porosity': 1.5}, 'save'),
    ('MATERIAL', {'model_type': 'elastoplastic_vonmises', 'unload': 'yes'}, 'complete'),
    ('BC', {'bc_type': 'temperature', 'temperature': -300}, 'save'),
    ('BC', {'bc_type': 'coil', 'turns': 0}, 'complete'),
    ('BC', {}, 'complete'),
    ('LOAD', {'load_type': 'pressure', 'magnitude': 1, 'unit': 'atm'}, 'save'),
    ('LOAD', {'load_type': 'convection', 'h': 0}, 'save'),
    ('LOAD', {'load_type': 'wind', 'direction': 400}, 'save'),
    ('CONNECTOR', {'connector_type': 'mass'}, 'complete'),
    ('CONNECTOR', {'connector_type': 'contact', 'friction': -0.1}, 'save'),
    ('ANALYSIS', {'analysis_type': 'harmonic', 'f_start': 100, 'f_end': 50}, 'complete'),
    ('ANALYSIS', {'analysis_type': 'transient', 't_end': 1, 't1': 2, 'hht_alpha': -0.5}, 'save'),
    ('ANALYSIS', {'analysis_type': 'modal', 'n_modes': 0}, 'save'),
    ('GEOMETRY', {'shape': 'beam', 'length_mm': 0, 'element_order': 3}, 'save'),
    ('GEOMETRY', {'shape': 'beam', 'element_order': '2', 'n_div': '20'}, 'save'),
    ('SPECIES', {'retardation': 0.5}, 'save'),
    ('RESULT', {'anything': 1}, 'complete'),
]


def _bad_values(rule: dict) -> list:
    """Values that break ``rule`` (each must give exactly one error on that key)."""
    t = rule['type']
    out = []
    if t in ('number', 'integer'):
        out.append('abc')
        if 'gt' in rule:
            out.append(rule['gt'])
        if 'ge' in rule:
            out.append(rule['ge'] - 1)
        if 'lt' in rule:
            out.append(rule['lt'])
        if 'le' in rule:
            out.append(rule['le'] + 1)
        if t == 'integer':
            lo = max(rule.get('ge', -1e9), rule.get('gt', -1e9) + 1)
            hi = min(rule.get('le', 1e9), rule.get('lt', 1e9) - 1)
            if lo + 1 <= hi:
                out.append(lo + 0.5)
    elif t == 'enum':
        out.append('__no_existe__')
    elif t == 'bool':
        out.append('si')
    elif t == 'vec3':
        out += [[0, 0, 0], [1, 0]]
    elif t == 'list':
        out.append('x')
    return out


def _variants(node: dict):
    disc = node.get('discriminator')
    if not disc:
        yield {}, dict(node.get('fields') or {}), list(node.get('cross') or [])
        return
    for name, var in node['variants'].items():
        fields = {**(node.get('fields') or {}), **(var.get('fields') or {})}
        yield {disc: name}, fields, list(node.get('cross') or []) + list(var.get('cross') or [])


def generated() -> list:
    """Every invalid value of every field of every variant, every missing required field and every broken
    cross rule: (node_type, props, mode, expected key)."""
    out = []
    for nt, node in schema.SCHEMA.items():
        for base, fields, crosses in _variants(node):
            for key, rule in fields.items():
                for bad in _bad_values(rule):
                    out.append((nt, {**base, key: bad}, 'save', key))
                if rule.get('required'):
                    out.append((nt, dict(base), 'complete', key))
            for c in crosses:
                if 'value' in c:
                    continue
                a, b = {'lt': (2, 1), 'le': (2, 1), 'gt': (1, 2), 'ge': (1, 2), 'ne': (1, 1)}[c['op']]
                out.append((nt, {**base, c['a']: a, c['b']: b}, 'save', c['a']))
        if node.get('discriminator'):
            out.append((nt, {node['discriminator']: '__no_existe__'}, 'save', node['discriminator']))
    return out


def build() -> dict:
    cases = [{'node_type': t, 'props': p, 'mode': m, 'errors': schema.validate(t, p, m)} for t, p, m in CASES]
    cases += [{'node_type': t, 'props': p, 'mode': m, 'expect_key': k, 'errors': schema.validate(t, p, m)}
              for t, p, m, k in generated()]
    return {'schema': schema.schema_json(), 'cases': cases}


def write(path: str = PATH) -> str:
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(build(), f, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
        f.write('\n')
    return path


if __name__ == '__main__':
    print(write())
