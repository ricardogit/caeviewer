"""Base excitation, response spectrum and random vibration (fem/base_excitation.py, dyn_run)."""
import numpy as np
import pytest

from app.design.services.fem import base_excitation as be
from app.design.services.fem.mesh import FEMMesh

E, NU, RHO = 210e9, 0.3, 7850.0
TIP = [0.5, 0.0125, 0.0125]


def beam(n=8, ny=1):
    return FEMMesh.generate_grid(np.linspace(0, .5, n + 1), np.linspace(0, .025, ny + 1), np.linspace(0, .025, ny + 1),
                                 order=2)


def inline(mesh, **kw):
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO},
         'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], 'loads': [], 'tier': 2}
    s.update(kw)
    return s


def solve(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel().solve_sync(spec)


def test_cqc_combine_psd_helpers():
    w = np.array([10.0, 10.001, 30.0])
    rho = be.cqc_rho(w, np.full(3, 0.05))
    assert np.allclose(np.diag(rho), 1) and np.allclose(rho, rho.T)
    assert rho[0, 1] > 0.999 and rho[0, 2] < 0.02
    assert np.allclose(be.cqc_rho(w, np.zeros(3)), np.eye(3))
    R = np.array([[3.0, -1.0], [4.0, 0.5]])
    assert np.allclose(be.combine(R, None), [5.0, -np.hypot(1, .5)])
    assert np.allclose(be.combine(R, np.ones((2, 2))), [7.0, -0.5])           # fully correlated = algebraic sum
    ft, gt = np.array([10.0, 100.0, 1000.0]), np.array([0.01, 0.04, 0.0])
    f = np.array([5.0, 10.0, np.sqrt(1000.0), 100.0, 550.0, 2000.0])
    g = be.psd_eval(ft, gt, f)
    assert g[0] == 0 and g[-1] == 0 and g[1] == pytest.approx(0.01) and g[3] == pytest.approx(0.04)
    assert g[2] == pytest.approx(0.02)                                          # log-log: geometric mean
    assert g[4] == pytest.approx(0.02)                                          # zero end: linear
    s = np.random.default_rng(0).standard_normal((50, 6))
    from app.design.services.fem import tet_batch as tb
    assert np.allclose(be.vm_quadratic(s), tb.von_mises_v(s))
    S = np.random.default_rng(1).standard_normal((1, 50, 6))
    assert np.allclose(be.vm_rms(S, np.array([[4.0]])), 2 * tb.von_mises_v(S[0]))   # one mode: |vM| × q_rms
    with pytest.raises(be.BaseExcitationError):
        be.direction({'direction': [0, 0, 0]})


def test_base_excitation_equals_body_force():
    """With consistent mass, −M r a is exactly the body force −ρ a d."""
    m = beam()
    for a in ({'type': 'harmonic', 'f_start': 50, 'f_end': 300, 'n_freq': 6, 'method': 'direct',
               'damping': {'zeta': 0.02}, 'probes': [TIP]},
              {'type': 'transient', 't_end': 0.02, 'n_steps': 40, 'load_time': {'type': 'half_sine', 't1': 0.005},
               'damping': {'zeta': 0.02}, 'probes': [TIP]}):
        rb = solve(inline(m, analysis={**a, 'base': {'direction': [0, 0, 1], 'accel': 9.80665}}))
        rf = solve(inline(m, loads=[{'body_force': [0, 0, -RHO * 9.80665]}], analysis=a))
        kb = rb['summary'][a['type']]
        kf = rf['summary'][a['type']]
        if a['type'] == 'harmonic':
            assert np.allclose(kb['probes'][0]['magnitude_mm'], kf['probes'][0]['magnitude_mm'], rtol=1e-10)
            assert kb['base']['moving_mass_kg'] == pytest.approx(RHO * 0.5 * 0.025 ** 2, rel=1e-12)
            tr = kb['probes'][0]['transmissibility']
            assert tr[0] > 1                                                  # below resonance: > 1
        else:
            ub, uf = np.array(kb['probes'][0]['u_mm']), np.array(kf['probes'][0]['u_mm'])
            assert np.abs(ub - uf).max() < 1e-10 * np.abs(uf).max()
            assert 'abs_accel_m_s2' in kb['probes'][0] and len(kb['base']['base_force_N']) == len(kb['curve']['t'])


def test_spectrum_single_mode_and_missing_mass():
    m = beam()
    sp = {'points': [[0.0, 2.0], [0.2, 5.0], [1.0, 5.0]], 'abscissa': 'period'}
    r = solve(inline(m, analysis={'type': 'spectrum', 'n_modes': 1, 'spectrum': sp, 'base': {'direction': [0, 1, 0]},
                                  'probes': [TIP]}))
    s = r['summary']['spectrum']
    md = s['modes'][0]
    T = 1 / md['f_hz']
    assert md['sa_m_s2'] == pytest.approx(np.interp(T, [0, .2, 1], [2, 5, 5]))
    assert md['q_peak'] == pytest.approx(md['participation'] * md['sa_m_s2'] / (2 * np.pi * md['f_hz']) ** 2)
    assert s['base_shear_N'] == pytest.approx(md['participation'] ** 2 * md['sa_m_s2'])
    assert s['max_u_mm'] == pytest.approx(md['max_u_mm'])
    assert r['dynamic']['kind'] == 'spectrum' and len(r['dynamic']['displacement']) == 2
    assert any('masa' in w for w in r['summary']['warnings'])
    r2 = solve(inline(m, analysis={'type': 'spectrum', 'n_modes': 1, 'spectrum': sp, 'missing_mass': True,
                                   'base': {'direction': [0, 1, 0]}}))
    s2 = r2['summary']['spectrum']
    mm = s2['missing_mass']
    assert mm['zpa_m_s2'] == 2.0 and mm['mass_fraction'] == pytest.approx(1 - md['mass_fraction'])
    assert s2['base_shear_N'] == pytest.approx(np.hypot(s['base_shear_N'], mm['mass_fraction'] * s['moving_mass_kg'] * 2))
    assert s2['max_u_mm'] > s['max_u_mm']
    assert r2['summary']['max_von_mises_mpa'] == pytest.approx(s2['max_von_mises_mpa'], rel=1e-3)


def test_random_single_mode_vs_miles():
    m = beam()
    zeta = 0.02
    G0 = 0.04 * be.G0 ** 2
    r = solve(inline(m, analysis={'type': 'random', 'n_modes': 1, 'psd': {'points': [[5, G0], [5000, G0]]},
                                  'damping': {'zeta': zeta}, 'base': {'direction': [0, 1, 0]}, 'probes': [TIP]}))
    s = r['summary']['random']
    md = s['modes'][0]
    w = 2 * np.pi * md['f_hz']
    miles = abs(md['participation']) * np.sqrt(G0 / (8 * zeta * w ** 3))   # ∫|H|²dω = π/(4ζω³), df = dω/2π
    assert md['q_rms'] == pytest.approx(miles, rel=5e-3)
    assert r['dynamic']['kind'] == 'random' and r['dynamic']['default_step'] == 1
    assert r['summary']['max_displacement_mm'] == pytest.approx(3 * s['max_u_rms_mm'], rel=1e-6)
    assert s['probes'][0]['u_nu0_hz'] == pytest.approx(md['f_hz'], rel=0.02)
    assert s['input_rms_m_s2'] == pytest.approx(np.sqrt(G0 * 4995), rel=1e-3)


def test_free_body_and_errors():
    m = beam(4)
    with pytest.raises(ValueError, match='rígido'):
        solve(inline(m, bcs=[], analysis={'type': 'spectrum', 'spectrum': {'points': [[0, 1], [1, 1]]},
                                          'base': {'direction': [1, 0, 0]}}))
    with pytest.raises(ValueError, match='Espectro'):
        solve(inline(m, analysis={'type': 'spectrum', 'spectrum': {'points': [[1, 1]]},
                                  'base': {'direction': [1, 0, 0]}}))
    with pytest.raises(ValueError, match='cargas o una excitación'):
        solve(inline(m, analysis={'type': 'harmonic', 'f_start': 1, 'f_end': 10}))


def test_graph_schema_compat_export():
    from types import SimpleNamespace as N
    from app.design.services.graph_to_solver_spec import _analysis
    from app.design.services.inputs import compat, schema
    spec = {}
    _analysis(spec, [N(label='S', properties={'analysis_type': 'spectrum', 'base_dir': 'y', 'spectrum_unit': 'g',
                                              'spectrum_table': [[0, 0.2], [0.5, 0.5]], 'combination': 'srss'})])
    a = spec['analysis']
    assert a['base'] == {'direction': [0, 1, 0]} and a['spectrum']['points'][1] == [0.5, 0.5 * be.G0]
    assert a['damping'] == {'zeta': 0.05} and a['combination'] == 'srss'
    spec = {}
    _analysis(spec, [N(label='R', properties={'analysis_type': 'random', 'base_dir': 'custom', 'base_dx': 1,
                                              'base_dz': 1, 'psd_table': [{'x': 20, 'y': 0.01}, {'x': 2000, 'y': 0.01}]})])
    assert spec['analysis']['base']['direction'] == [1.0, 0.0, 1.0]
    assert spec['analysis']['psd']['points'][0][1] == pytest.approx(0.01 * be.G0 ** 2)
    spec = {}
    _analysis(spec, [N(label='H', properties={'analysis_type': 'harmonic', 'f_end': 100, 'base_excitation': True,
                                              'base_dir': 'z', 'base_accel': 0.5, 'base_accel_unit': 'g'})])
    assert spec['analysis']['base'] == {'direction': [0, 0, 1], 'accel': pytest.approx(0.5 * be.G0)}
    assert schema.validate('ANALYSIS', {'analysis_type': 'spectrum', 'combination': 'abs'}, 'save')
    assert schema.validate('ANALYSIS', {'analysis_type': 'random'}, 'complete')            # PSD table required
    assert not schema.validate('ANALYSIS', {'analysis_type': 'random', 'psd_table': [[1, 1], [2, 1]]}, 'complete')
    s = inline(beam(2), analysis={'type': 'spectrum', 'spectrum': {'points': [[0, 1], [1, 1]]},
                                  'base': {'direction': [1, 0, 0]}})
    assert compat.check(s, 'run') == []
    assert 'dynamic_unsupported' in [r['kind'] for r in compat.check(s, 'topology')]
    from app.design.services.fem.export_deck import ExportError, check_spec
    with pytest.raises(ExportError, match='espectro'):
        check_spec(s)
