"""FASE 11.11: CalculiX adapter (.frd reader, command selection, model checks, contrast).

The reader / checks are DB-free; the solve tests need ccx (local or the caeviewer-ccx Docker image) and are skipped
otherwise; the route test needs a local PostgreSQL (TEST_DATABASE_URL, default caedb_test).
"""
import numpy as np
import pytest

from app.design.services.ccx import frd, service as ccx

FRD = """    1C                                                                   1
    2C                 3                                     1
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2 1.00000E+00 0.00000E+00 0.00000E+00
 -1        99 1.00000E+00 1.00000E+00 0.00000E+00
 -3
    1PSTEP                         1           1           1
  100CL  101 1.000000000           3                     0    1           1
 -4  DISP        4    1
 -5  D1          1    2    1    0
 -5  D2          1    2    2    0
 -5  D3          1    2    3    0
 -5  ALL         1    2    0    0    1ALL
 -1         1 1.00000E-03-2.00000E-03 3.00000E-03
 -1         2-4.00000E-03-5.00000E-03-6.00000E-03
 -1        99 9.00000E+00 9.00000E+00 9.00000E+00
 -3
  100CL  101 1.000000000           3                     0    1           1
 -4  STRESS      6    1
 -1         1 1.00000E+06 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2-1.00000E+06-1.00000E+06-1.00000E+06 2.00000E+06 0.00000E+00 0.00000E+00
 -3
    1PSTEP                         2           1           2
  100CL  102 83.89359250           3                     2    1MODAL      1
 -4  DISP        4    1
 -1         1 0.00000E+00 0.00000E+00 1.00000E+00
 -1         2 0.00000E+00 0.00000E+00 2.00000E+00
 -3
 9999
"""


def test_frd_reader_fixed_width_and_steps(tmp_path):
    p = tmp_path / 'job.frd'
    p.write_text(FRD)
    r = frd.read(p)
    assert r['n_nodes'] == 3 and len(r['steps']) == 2
    st = r['steps'][0]
    ids, u = st['fields']['DISP']
    assert list(ids) == [1, 2, 99]
    assert np.allclose(u[1], [-4e-3, -5e-3, -6e-3])                 # negative values run together
    assert np.allclose(u[0], [1e-3, -2e-3, 3e-3])
    U = frd.nodal(ids, u, 2, 3)                                      # reference node 99 dropped
    assert U.shape == (2, 3) and np.allclose(U[1], [-4e-3, -5e-3, -6e-3])
    S = frd.nodal(*st['fields']['STRESS'], 2, 6)
    vm = frd.von_mises(S)
    assert np.isclose(vm[0], 1e6) and np.isclose(vm[1], np.sqrt(3) * 2e6)   # hydrostatic part drops out
    m = r['steps'][1]
    assert m['modal'] and m['mode'] == 1 and np.isclose(m['value'], 83.8935925)


def test_command_selection(monkeypatch, tmp_path):
    monkeypatch.setenv('CCX_COMMAND', 'myccx --flag')
    assert ccx.command(str(tmp_path), 'job') == ['myccx', '--flag', '-i', 'job']
    monkeypatch.delenv('CCX_COMMAND')
    monkeypatch.setattr(ccx.shutil, 'which', lambda n: 'docker' if n == 'docker' else None)
    cmd = ccx.command(str(tmp_path), 'job')
    assert cmd[:3] == ['docker', 'run', '--rm'] and cmd[-3:] == ['/opt/conda/bin/ccx', '-i', 'job']
    monkeypatch.setattr(ccx.shutil, 'which', lambda n: None)
    with pytest.raises(ccx.CCXError):
        ccx.command(str(tmp_path), 'job')
    assert ccx.available()['available'] is False


def _beam(**kw):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': 0.2, 'width': 0.02, 'height': 0.02, 'n_along_length': 6, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'tip', 'force': [0, 0, -1000]}]}
    s.update(kw)
    return s


def test_model_checks():
    ccx.check(_beam())
    ccx.check(_beam(analysis={'type': 'modal', 'n_modes': 4}, loads=[]))
    from app.design.services.fem.export_deck import ExportError
    with pytest.raises((ccx.CCXError, ExportError)):
        ccx.check(_beam(analysis={'type': 'transient', 't_end': 1}))
    j2 = {'type': 'elastoplastic_vonmises', 'E': 210e9, 'nu': 0.3, 'sigma_y': 2e8}
    ccx.check(_beam(material=j2))                                    # non-linear decks: ccx/nonlinear.py
    with pytest.raises(Exception):                                   # … for one body only
        ccx.check(_beam(material=j2, ties=[{'auto': True}]))


def test_limits_split_refusals_from_notes():
    from app.design.services.fem.kernel import FEMKernel
    from validate_export import assembly_cases
    cases = dict(assembly_cases())
    bolt = next(s for n, s in cases.items() if 'tornillo' in n)
    mesh, _ = FEMKernel()._build_mesh(bolt)
    fatal, _ = ccx.limits(mesh, bolt)
    assert fatal and fatal[0].startswith('rejects')
    with pytest.raises(ccx.CCXError):
        ccx.deck_for(mesh, bolt, 'b')
    mesh, _ = FEMKernel()._build_mesh(_beam())
    assert ccx.limits(mesh, _beam()) == ([], [])
    text = ccx.deck_for(mesh, _beam(analysis={'type': 'modal', 'n_modes': 3}, loads=[]), 'm')
    assert '*FREQUENCY' in text and '*EL FILE\nS\n*END STEP' in text


def test_subspace_mac_is_rotation_invariant():
    rng = np.random.default_rng(0)
    a, b = rng.normal(size=(50, 3)), rng.normal(size=(50, 3))
    c, s = np.cos(0.7), np.sin(0.7)
    psi = c * a + s * b                                              # a rotated mode of a degenerate pair
    assert ccx._mac(psi, a) < 0.9
    assert np.isclose(ccx.subspace_mac(psi, [a, b]), 1.0)


ccx_missing = not ccx.available()['available']


@pytest.mark.skipif(ccx_missing, reason='CalculiX not available (ccx / Docker image caeviewer-ccx)')
def test_static_and_modal_contrast_with_the_kernel(tmp_path):
    from app.design.services.fem.kernel import FEMKernel

    class KRD:
        def __init__(self, res):
            self.u = np.asarray(res['displacement']).reshape(-1, 3)
            self.vm = np.asarray(res['von_mises_nodal'])
            self.dynamic = None
    spec = _beam()
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    info = ccx.run_ccx(ccx.deck_for(mesh, spec, 't'), str(tmp_path))
    out = ccx.build_result(mesh, frd.read(info['frd']), KRD(res), spec, info)
    c = out['summary']['contrast']
    assert c['rel_du'] < 5e-6 and abs(c['rel_peak_vm']) < 1e-4
    assert out['summary']['mesh_hash'] == res['summary']['mesh_hash']
    spec = _beam(analysis={'type': 'modal', 'n_modes': 4}, loads=[])
    res = k.solve_sync(spec)
    (tmp_path / 'm').mkdir()
    info = ccx.run_ccx(ccx.deck_for(mesh, spec, 'm'), str(tmp_path / 'm'))
    out = ccx.build_result(mesh, frd.read(info['frd']), None, spec, info)
    kf = res['dynamic']['values']
    # 6 T10 along the beam: CalculiX's C3D10 mass (4-point rule) vs the kernel's exact mass, ~3e-5 here
    assert np.allclose(out['dynamic']['values'], kf, rtol=1e-4)
    assert out['dynamic']['kind'] == 'modes' and len(out['dynamic']['von_mises']) == 4
