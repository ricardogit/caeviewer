"""FASE 10.7: integration of the environmental module with the graph (SPECIES nodes, USES_FLOW edges)."""
from types import SimpleNamespace

import pytest

from app.design.services import graph_to_solver_spec as gs


def _n(nid, node_type, label, **props):
    return SimpleNamespace(id=nid, node_type=node_type, label=label, properties=props)


class _Edges:
    def __init__(self, edges):
        self.edges = edges

    @property
    def query(self):
        return self

    def filter_by(self, **kw):
        return SimpleNamespace(all=lambda: [e for e in self.edges if all(getattr(e, k, None) == v for k, v in kw.items()
                                                                         if k != 'graph_id')])


def _edge(src, dst, t='USES_FLOW'):
    return SimpleNamespace(source_id=src, target_id=dst, edge_type=t)


@pytest.fixture
def edges(monkeypatch):
    box = _Edges([])
    monkeypatch.setattr(gs, 'DesignEdge', box)
    return box


def test_no_species_or_flow_keeps_node(edges):
    m = _n('m', 'MATERIAL', 'Agua', model_type='shallow_water')
    assert gs._env_inputs('g', m, [m], {'m': m}) is m


def test_species_nodes_append_to_material(edges):
    m = _n('m', 'MATERIAL', 'Agua', model_type='shallow_water', t_end=6,
           species=[{'name': 'Sal', 'D': 2}])
    s1 = _n('s1', 'SPECIES', 'E. coli', unit='UFC/100 mL', decay=24, decay_unit='T90_h', threshold=500)
    s2 = _n('s2', 'SPECIES', 'Nodo', name='DBO', c0=2)
    v = gs._env_inputs('g', m, [m, s1, s2], {})
    assert [s['name'] for s in v.properties['species']] == ['Sal', 'E. coli', 'DBO']
    assert m.properties['species'] == [{'name': 'Sal', 'D': 2}]               # the stored node is untouched
    spec = {'material': {}, 'mesh_source': 'domain_2d', 'domain_2d': {'segments': []}}
    gs._sw_material(spec, v)
    assert [t['name'] for t in spec['material']['tracers']] == ['Sal', 'E. coli', 'DBO']
    assert spec['material']['tracers'][1]['threshold'] == 500
    # transport material without inline species: only the nodes (no default «Contaminante»)
    t = _n('t', 'MATERIAL', 'Tr', model_type='scalar_transport')
    v = gs._env_inputs('g', t, [t, s1], {})
    spec = {'material': {}}
    gs._transport_material(spec, v)
    assert [s['name'] for s in spec['material']['species']] == ['E. coli']
    with pytest.raises(gs.GraphSpecError):                    # species on a structural study
        e = _n('e', 'MATERIAL', 'Acero', model_type='linear_elastic_isotropic')
        gs._env_inputs('g', e, [e, s1], {})


def test_uses_flow_edge_sets_velocity_run(edges):
    t = _n('t', 'MATERIAL', 'Tr', model_type='scalar_transport', velocity_source='uniform')
    r = _n('r', 'RESULT', 'Flujo', linked_run_id='abc-123')
    edges.edges = [_edge('r', 't')]
    v = gs._env_inputs('g', t, [t, r], {'t': t, 'r': r})
    assert v.properties['velocity_source'] == 'run' and v.properties['velocity_run_id'] == 'abc-123'
    spec = {'material': {}}
    gs._transport_material(spec, v)
    assert spec['material']['velocity'] == {'run_id': 'abc-123'}
    edges.edges = [_edge('t', 'r')]                           # either direction
    assert gs._env_inputs('g', t, [t, r], {'t': t, 'r': r}).properties['velocity_run_id'] == 'abc-123'
    # errors: RESULT without a linked run, edge to a non-RESULT node, two sources, edge elsewhere, wrong material
    r0 = _n('r0', 'RESULT', 'Vacío')
    edges.edges = [_edge('r0', 't')]
    with pytest.raises(gs.GraphSpecError, match='elija el run'):
        gs._env_inputs('g', t, [t, r0], {'t': t, 'r0': r0})
    c = _n('c', 'CONCEPT', 'Idea')
    edges.edges = [_edge('c', 't')]
    with pytest.raises(gs.GraphSpecError):
        gs._env_inputs('g', t, [t, c], {'t': t, 'c': c})
    edges.edges = [_edge('r', 't'), _edge('r', 't')]
    with pytest.raises(gs.GraphSpecError, match='más de una'):
        gs._env_inputs('g', t, [t, r], {'t': t, 'r': r})
    edges.edges = [_edge('r', 'c')]
    with pytest.raises(gs.GraphSpecError):
        gs._env_inputs('g', t, [t, r, c], {'t': t, 'r': r, 'c': c})
    w = _n('w', 'MATERIAL', 'Agua', model_type='shallow_water')
    edges.edges = [_edge('r', 'w')]
    with pytest.raises(gs.GraphSpecError, match='solo se aplica'):
        gs._env_inputs('g', w, [w, r], {'w': w, 'r': r})


def test_graph_service_accepts_new_types():
    from app.design.services.graph_service import VALID_EDGE_TYPES, VALID_NODE_TYPES
    assert 'SPECIES' in VALID_NODE_TYPES and 'USES_FLOW' in VALID_EDGE_TYPES
