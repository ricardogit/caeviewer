"""Linear buckling and pre-stressed modal analysis (fem/buckling.py, dyn_run)."""
import numpy as np
import pytest

from app.design.services.fem import buckling as bk
from app.design.services.fem.mesh import FEMMesh

E, NU, RHO = 210e9, 0.3, 7850.0
L, A = 0.5, 0.025


def beam(n=10, ny=2, order=2):
    return FEMMesh.generate_grid(np.linspace(0, L, n + 1), np.linspace(0, A, ny + 1), np.linspace(0, A, ny + 1),
                                 order=order)


def inline(mesh, **kw):
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO},
         'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'x1', 'force': [-1000.0, 0, 0]}], 'tier': 2}
    s.update(kw)
    return s


def solve(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel().solve_sync(spec)


def euler_timoshenko():
    I = A ** 4 / 12
    Pe = np.pi ** 2 * E * I / (4 * L ** 2)
    kap = 10 * (1 + NU) / (12 + 11 * NU)
    return Pe / (1 + Pe / (kap * E / (2 * (1 + NU)) * A * A))


def test_geometric_stiffness_symmetric_linear_and_uniform_stress():
    from app.design.services.fem.assembler import assemble_K  # noqa: F401  (import check)
    from app.design.services.fem.constitutive import LinearElasticIsotropic
    m = FEMMesh.generate_grid(np.linspace(0, .02, 3), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=2)
    D = LinearElasticIsotropic(E=E, nu=NU).get_D_matrix()
    u = np.random.default_rng(1).standard_normal(3 * m.n_nodes) * 1e-6
    KG = bk.geometric_stiffness(m, D, u)
    assert abs(KG - KG.T).max() < 1e-9 * abs(KG).max()
    assert abs(bk.geometric_stiffness(m, D, 2 * u) - 2 * KG).max() < 1e-9 * abs(KG).max()
    # uniform σxx = σ (u = ε x): vᵀ K_G v = σ ∫ |∂v/∂x|² dV; for v = (0, y·x, 0): ∂v_y/∂x = y → σ ∫ y² dV
    eps = 1e-4
    ux = np.zeros((m.n_nodes, 3))
    ux[:, 0] = eps * m.nodes[:, 0]
    ux[:, 1] = -NU * eps * m.nodes[:, 1]
    ux[:, 2] = -NU * eps * m.nodes[:, 2]
    KG = bk.geometric_stiffness(m, D, ux.ravel())
    v = np.zeros((m.n_nodes, 3))
    v[:, 1] = m.nodes[:, 0] * m.nodes[:, 1]
    sig = E * eps
    exact = sig * 0.02 * 0.02 * 0.02 ** 3 / 3
    assert v.ravel() @ (KG @ v.ravel()) == pytest.approx(exact, rel=1e-10)


def test_euler_cantilever_and_second_mode():
    r = solve(inline(beam(20, 2), analysis={'type': 'buckling', 'n_modes': 4}))
    b = r['summary']['buckling']
    lam = b['load_factors']
    assert lam[0] * 1000 / euler_timoshenko() - 1 == pytest.approx(0.005, abs=0.004)
    assert abs(lam[1] / lam[0] - 1) < 1e-3                       # square section: two planes
    assert 8.5 < lam[2] / lam[0] < 9.0                           # cantilever: P2 / P1 = 9 (shear lowers it)
    assert b['modes'][0]['critical_force_N'] == pytest.approx(lam[0] * 1000)
    assert r['dynamic']['kind'] == 'buckling' and len(r['dynamic']['displacement']) == 4
    assert b['eigen']['method'] == 'lanczos_lu'
    assert r['summary']['result_hash'] == solve(inline(beam(20, 2), analysis={'type': 'buckling', 'n_modes': 4})
                                                )['summary']['result_hash']


def test_dense_path_and_no_density_needed():
    spec = inline(beam(6, 1), analysis={'type': 'buckling', 'n_modes': 2})
    spec['material'] = {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU}
    b = solve(spec)['summary']['buckling']
    assert b['eigen']['method'] == 'dense' and b['load_factors'][0] > 0


def test_tension_has_no_buckling_and_overload_warns():
    r = solve(inline(beam(6, 1), loads=[{'face_set': 'x1', 'force': [1000.0, 0, 0]}],
                     analysis={'type': 'buckling', 'n_modes': 2}))     # tension: only local compressions at the clamp
    b = r['summary']['buckling']
    assert b['load_factors'][0] > 1e3 * b['eigen']['reversed_first_factor']
    assert any('invertida' in w for w in r['summary']['warnings'])
    with pytest.raises(ValueError, match='no comprimen'):                 # pure uniaxial tension, free Poisson
        solve(inline(beam(6, 1), bcs=[{'face_set': 'x0', 'dofs': [0], 'values': [0]},       # rollers: uniform σxx
                                      {'face_set': 'y0', 'dofs': [1], 'values': [0]},
                                      {'face_set': 'z0', 'dofs': [2], 'values': [0]}],
                     loads=[{'face_set': 'x1', 'force': [1000.0, 0, 0]}], analysis={'type': 'buckling'}))
    with pytest.raises(ValueError, match='cargas'):
        solve(inline(beam(6, 1), loads=[], analysis={'type': 'buckling'}))
    r = solve(inline(beam(6, 1), loads=[{'face_set': 'x1', 'force': [-2e6, 0, 0]}],
                     analysis={'type': 'buckling', 'n_modes': 1}))
    assert any('supera' in w for w in r['summary']['warnings'])


def test_prestressed_modal():
    b = beam(10, 1)
    f0 = solve(inline(b, analysis={'type': 'modal', 'n_modes': 2}))['summary']['modal']['frequencies_hz'][0]
    lam = solve(inline(b, analysis={'type': 'buckling', 'n_modes': 1}))['summary']['buckling']['load_factors'][0]
    for fac, up in ((0.5 * lam, False), (-0.5 * lam, True)):
        md = solve(inline(b, analysis={'type': 'modal', 'n_modes': 2, 'prestress': True,
                                       'prestress_factor': fac}))['summary']['modal']
        f = md['frequencies_hz'][0]
        assert (f > f0) == up
        assert (f / f0) ** 2 == pytest.approx(1 - fac / lam, abs=0.06)     # cantilever: approximate (exact for pinned)
        assert md['prestress']['factor'] == fac
    with pytest.raises(ValueError, match='pandeo'):
        solve(inline(b, analysis={'type': 'modal', 'n_modes': 2, 'prestress': True, 'prestress_factor': 1.5 * lam}))


def test_deck_export_buckle_and_sol105():
    from app.design.services.fem.export_deck import write_deck, ExportError
    b = beam(4, 1)
    spec = inline(b, analysis={'type': 'buckling', 'n_modes': 3})
    inp = write_deck(b, spec, 'inp')
    assert '*BUCKLE\n3' in inp and '*CLOAD' in inp and '*STATIC' not in inp
    bdf = write_deck(b, spec, 'bdf')
    assert 'SOL 105' in bdf and 'STATSUB = 1' in bdf and 'EIGRL*' in bdf and 'FORCE*' in bdf
    with pytest.raises(ExportError, match='pretensado'):
        write_deck(b, inline(b, analysis={'type': 'modal', 'prestress': True}), 'inp')


def test_graph_schema_and_compat():
    from types import SimpleNamespace as N
    from app.design.services.graph_to_solver_spec import _analysis
    from app.design.services.inputs import compat, schema
    spec = {}
    _analysis(spec, [N(label='P', properties={'analysis_type': 'buckling', 'n_modes': '6'})])
    assert spec['analysis'] == {'type': 'buckling', 'n_modes': 6}
    spec = {}
    _analysis(spec, [N(label='M', properties={'analysis_type': 'modal', 'prestress': True, 'prestress_factor': 2})])
    assert spec['analysis']['prestress'] is True and spec['analysis']['prestress_factor'] == 2
    assert schema.validate('ANALYSIS', {'analysis_type': 'buckling', 'n_modes': 60}, 'save')
    assert not schema.validate('ANALYSIS', {'analysis_type': 'buckling', 'n_modes': 4}, 'save')
    s = inline(beam(4, 1), analysis={'type': 'buckling'})
    s['material'] = {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU}
    assert compat.check(s, 'run') == []
    kinds = [r['kind'] for r in compat.check({**s, 'loads': []}, 'run')]
    assert 'loads_missing' in kinds
    assert [r['kind'] for r in compat.check(s, 'topology')] == ['dynamic_unsupported']


def test_metrics_buckling_factor():
    from types import SimpleNamespace as N
    from app.design.services.explore.evaluators import metrics_from_rd
    rd = N(dynamic={'kind': 'buckling'}, volume_m3=lambda: 1e-6, u=None, vm=None)
    m = metrics_from_rd(rd, {'buckling': {'load_factors': [3.5, 4.0], 'prestate': {'max_u_mm': 0.1,
                                                                                  'max_vm_mpa': 12}}}, 7850, None)
    assert m['buckling_factor'] == 3.5 and m['max_vm_mpa'] == 12 and m['mass_kg'] == pytest.approx(7.85e-3)
