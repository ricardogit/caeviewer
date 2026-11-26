"""FASE 11.1: structural dynamics (fem/dynamics.py, fem/dyn_run.py)."""
import numpy as np
import pytest

from app.design.services.fem import dynamics as dy
from app.design.services.fem.mesh import FEMMesh

E, NU, RHO = 210e9, 0.3, 7850.0


def beam(n=11, L=0.2, a=0.02, order=2):
    return FEMMesh.generate_grid(np.linspace(0, L, n), np.linspace(0, a, 3), np.linspace(0, a, 3), order=order)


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


def oscillator(analysis, m=2.0, k=1e6):
    blk = FEMMesh.generate_grid(np.linspace(0, .02, 3), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=2)
    return inline(blk, bcs=[], loads=[{'reference': 'rp', 'force': [0, 0, 100.0]}],
                  couplings=[{'ref': 'rp', 'face_set': 'x1', 'kind': 'rigid'}],
                  connectors=[{'kind': 'spring', 'a': 'rp', 'b': None, 'stiffness': [1e9, 1e9, k, 1e9, 1e9, 1e9]},
                              {'kind': 'mass', 'a': 'rp', 'mass': m, 'inertia': [1e-6] * 3}],
                  analysis=analysis), m + RHO * 0.02 ** 3, k


@pytest.mark.parametrize('order', [1, 2])
def test_mass_matrix_total_and_rigid(order):
    m = beam(order=order)
    M = dy.mass_matrix(m, RHO)
    assert M.sum() / 3 == pytest.approx(RHO * 0.2 * 0.02 * 0.02, rel=1e-12)
    R = dy.rigid_vectors(m.nodes, m.nodes.mean(0))
    MR = R.T @ (M @ R)
    assert np.allclose(np.diag(MR)[:3], RHO * 0.2 * 4e-4, rtol=1e-12)


def test_free_body_rigid_modes_and_effective_mass():
    r = solve(inline(beam(), bcs=[], analysis={'type': 'modal', 'n_modes': 8}))
    md = r['summary']['modal']
    assert md['n_rigid'] == 6
    assert np.allclose(md['cumulative_fraction'], 1, atol=1e-9)
    assert not md['modes'][6]['rigid'] and md['modes'][6]['f_hz'] > 100


def test_cantilever_bending_close_to_beam_theory():
    r = solve(inline(beam(n=21, L=0.4), analysis={'type': 'modal', 'n_modes': 2}))
    f = r['summary']['modal']['frequencies_hz']
    I, A = 0.02 ** 4 / 12, 4e-4
    eb = 1.875104 ** 2 / (2 * np.pi) * np.sqrt(E * I / (RHO * A * 0.4 ** 4))
    assert f[0] == pytest.approx(eb, rel=6e-3)
    assert len(r['dynamic']['displacement']) == 2 and r['dynamic']['kind'] == 'modes'
    # shapes normalised to max |u| = 1 mm
    assert np.linalg.norm(r['dynamic']['displacement'][0], axis=1).max() == pytest.approx(1e-3)


def test_oscillator_modal_harmonic_transient():
    spec, m, k = oscillator({'type': 'modal', 'n_modes': 2})
    fn = np.sqrt(k / m) / (2 * np.pi)
    assert solve(spec)['summary']['modal']['modes'][0]['f_hz'] == pytest.approx(fn, rel=1e-5)
    spec['analysis'] = {'type': 'harmonic', 'f_start': 50, 'f_end': 200, 'n_freq': 31, 'n_modes': 4,
                        'damping': {'zeta': 0.05}, 'probes': [[0.02, 0.01, 0.01]]}
    h = solve(spec)['summary']['harmonic']
    w = 2 * np.pi * np.array(h['freqs_hz'])
    wn = 2 * np.pi * fn
    ex = 100 / m / np.sqrt((wn ** 2 - w ** 2) ** 2 + (2 * 0.05 * wn * w) ** 2) * 1e3
    assert np.allclose(np.array(h['probes'][0]['amplitude_mm'])[:, 2], ex, rtol=1e-4)
    spec['analysis'] = {'type': 'transient', 't_end': 1 / fn, 'n_steps': 100, 'damping': {'zeta': 0}}
    tr = solve(spec)['summary']['transient']
    assert tr['dynamic_amplification'] == pytest.approx(2.0, abs=2e-3)


def test_harmonic_modal_matches_direct_and_static_limit():
    b = beam()
    loads = [{'face_set': 'x1', 'force': [0, 0, -100.0]}]
    base = dict(f_start=0, f_end=3000, n_freq=13, damping={'alpha': 10.0, 'beta': 1e-6}, n_output=13)
    hm = solve(inline(b, loads=loads, analysis={'type': 'harmonic', 'method': 'modal', 'n_modes': 15, **base}))
    hd = solve(inline(b, loads=loads, analysis={'type': 'harmonic', 'method': 'direct', **base}))
    a_m, a_d = (np.array(h['summary']['harmonic']['max_u_mm']) for h in (hm, hd))
    assert np.abs(a_m - a_d).max() / a_d.max() < 1e-3
    st = solve(inline(b, loads=loads))
    assert np.abs(hm['dynamic']['displacement'][0]).max() == pytest.approx(
        np.abs(np.asarray(st['displacement'])).max(), rel=1e-8)


def test_newmark_second_order():
    errs = []
    for n in (40, 80):
        spec, m, k = oscillator({})
        fn = np.sqrt(k / m) / (2 * np.pi)
        spec['analysis'] = {'type': 'transient', 't_end': 1 / fn, 'n_steps': n, 'damping': {'zeta': 0},
                            'probes': [[0.02, 0.01, 0.01]]}
        tr = solve(spec)['summary']['transient']
        t = np.array(tr['curve']['t'])
        uz = np.array([p[2] for p in tr['probes'][0]['u_mm']]) * 1e-3
        errs.append(np.abs(uz - 100 / k * (1 - np.cos(2 * np.pi * fn * t))).max())
    assert np.log2(errs[0] / errs[1]) > 1.9


def test_errors():
    b = beam()
    with pytest.raises(ValueError, match='cargas'):
        solve(inline(b, analysis={'type': 'harmonic', 'f_start': 0, 'f_end': 100}))
    with pytest.raises(ValueError, match='no nulo'):
        solve(inline(b, bcs=[{'face_set': 'x0', 'dofs': [0], 'values': [1e-3]}], analysis={'type': 'modal'}))
    with pytest.raises(ValueError, match='elástico lineal'):
        solve(inline(b, material={'type': 'hyperelastic_neohookean', 'E': E, 'nu': NU, 'rho': RHO},
                     analysis={'type': 'modal'}))
    with pytest.raises(ValueError):
        dy.load_factor({'type': 'ramp', 't1': 0})


def test_static_hash_unchanged_and_canonical():
    from app.design.services.traceability.hasher import canonical_inputs
    s = inline(beam(), loads=[{'face_set': 'x1', 'force': [0, 0, -1.0]}])
    assert 'analysis' not in canonical_inputs(s)
    assert canonical_inputs({**s, 'analysis': {'type': 'modal', 'n_modes': 4}})['analysis']['type'] == 'modal'


def test_modal_deck_export():
    from app.design.services.fem.export_deck import write_deck, ExportError
    b = beam()
    spec = inline(b, couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid'}],
                  connectors=[{'kind': 'mass', 'a': 'tip', 'mass': 0.5, 'inertia': [1e-4, 0, 0]}],
                  analysis={'type': 'modal', 'n_modes': 6})
    inp = write_deck(b, spec, 'inp')
    assert '*FREQUENCY\n6' in inp and '*MASS, ELSET=PMASS1' in inp and 'ROTARYI' in inp and '** CalculiX:' in inp
    assert '*CLOAD' not in inp
    bdf = write_deck(b, spec, 'bdf')
    assert 'SOL 103' in bdf and 'METHOD = 10' in bdf and 'EIGRL*' in bdf and 'CONM2*' in bdf
    with pytest.raises(ExportError):
        write_deck(b, {**spec, 'analysis': {'type': 'transient', 't_end': 1}}, 'inp')


def test_graph_analysis_node():
    from types import SimpleNamespace as N
    from app.design.services.graph_to_solver_spec import GraphSpecError, _analysis
    spec = {}
    _analysis(spec, [N(label='A', properties={'analysis_type': 'static'})])
    assert 'analysis' not in spec
    _analysis(spec, [N(label='A', properties={'analysis_type': 'modal', 'n_modes': '8'})])
    assert spec['analysis'] == {'type': 'modal', 'n_modes': 8}
    spec = {}
    _analysis(spec, [N(label='T', properties={'analysis_type': 'transient', 't_end': 20, 'time_unit': 'ms',
                                              'n_steps': 100, 'load_time': 'half_sine', 't1': 2, 'zeta': 5,
                                              'probes': [[200, 10, 10]]})])
    a = spec['analysis']
    assert a['t_end'] == pytest.approx(0.02) and a['load_time'] == {'type': 'half_sine', 't1': pytest.approx(0.002)}
    assert a['damping'] == {'zeta': pytest.approx(0.05)} and a['probes'] == [[0.2, 0.01, 0.01]]
    with pytest.raises(GraphSpecError):
        _analysis({}, [N(label='H', properties={'analysis_type': 'harmonic'})])       # f_end missing
    with pytest.raises(GraphSpecError):
        _analysis({}, [N(label='a', properties={'analysis_type': 'modal'}),
                       N(label='b', properties={'analysis_type': 'harmonic', 'f_end': 10})])
