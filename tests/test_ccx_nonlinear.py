"""FASE 11.11: CalculiX contrast of thermal, thermo-mechanical, J2, Neo-Hookean and orthotropic runs (ccx/nonlinear.py).

Deck writer, .frd blocks and checks are DB-free; the solve tests need CalculiX (ccx or the caeviewer-ccx image).
"""
import json

import numpy as np
import pytest

from app.design.services.ccx import frd, nonlinear as nl, service as ccx
from app.design.services.fem.export_deck import ExportError

STEEL = {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850, 'k': 45.0, 'alpha': 1.2e-5,
         'T_ref': 20.0}


def _beam(**kw):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': 0.2, 'width': 0.02, 'height': 0.02, 'n_along_length': 6, 'order': 2},
         'material': dict(STEEL),
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'tip', 'force': [0, 0, -1000]}]}
    s.update(kw)
    return json.loads(json.dumps(s))


def _thermal():
    return _beam(physics=['thermal'], bcs=[{'face_set': 'fixed', 'temperature': 100.0}],
                 loads=[{'face_set': 'tip', 'heat_flux': 5e4}, {'heat_source': 2e6},
                        {'face_set': '@free', 'convection': {'h': 50.0, 'T_inf': 20.0}}])


def _plastic():
    return _beam(material={'type': 'elastoplastic_vonmises', 'E': 210e9, 'nu': 0.3, 'sigma_y': 250e6,
                           'hardening': {'type': 'voce', 'Q': 1e8, 'b': 20.0, 'H': 1e9}},
                 loads=[{'face_set': 'tip', 'force': [0, 0, -2200]}], load_path=[1.0, 0.0], n_load_steps=8)


def _mesh(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel()._build_mesh(json.loads(json.dumps(spec)))[0]


def test_kinds_and_checks():
    assert nl.kind_of(_beam()) is None
    assert nl.kind_of(_thermal()) == 'thermal'
    assert nl.kind_of(_beam(physics=['structural', 'thermal'])) == 'thermo_mechanical'
    assert nl.kind_of(_plastic()) == 'plastic'
    assert nl.kind_of(_beam(material={'type': 'hyperelastic_neohookean', 'E': 5e6, 'nu': 0.45})) == 'hyperelastic'
    ccx.check(_thermal())
    ccx.check(_plastic())
    for bad in (_beam(physics=['thermal'], ties=[{'auto': True}]),
                _beam(physics=['thermal'], analysis={'type': 'modal'}),
                _beam(physics=['structural', 'thermal'],
                      material={'type': 'elastoplastic_vonmises', 'E': 2e11, 'nu': 0.3, 'sigma_y': 2e8, 'k': 40}),
                _beam(material={'type': 'hyperelastic_neohookean', 'E': 5e6, 'nu': 0.45},
                      loads=[{'reference': 'rp1', 'force': [0, 0, 1]}]),
                {**_thermal(), 'mesh_source': 'shell'}):
        with pytest.raises((ExportError, ccx.CCXError)):
            ccx.check(bad)


def test_thermal_deck_uses_the_kernels_heat_loads():
    from app.design.services.fem import thermal as th
    spec = _thermal()
    m = _mesh(spec)
    text, info = nl.write(m, spec, 't')
    assert '*HEAT TRANSFER, STEADY STATE' in text and info['kind'] == 'thermal' and info['notes']
    assert '*CONDUCTIVITY\n45.0' in text and 'NT' in text and 'HFL' in text
    Q = {}
    blk = text.split('*CFLUX\n')[1].split('*')[0].strip().splitlines()
    for ln in blk:
        n, d, v = ln.split(', ')
        assert d == '11'
        Q[int(n) - 1] = float(v)
    _, F, _ = th.assemble_thermal(m, 45.0, [ld for ld in spec['loads'] if 'convection' not in ld])
    assert np.isclose(sum(Q.values()), F.sum(), rtol=1e-12)                 # Σ heat = flux · A + Q · V
    films = text.split('*FILM\n')[1].split('*')[0].strip().splitlines()
    assert len(films) == len(m.face_sets['@free']) and films[0].split(', ')[1][0] == 'F'


def test_plastic_deck_steps_and_hardening():
    spec = _plastic()
    text, info = nl.write(_mesh(spec), spec, 'p')
    assert info['n_steps'] == 2 and text.count('*STEP') == 2 and '*CLOAD, OP=NEW' in text
    rows = text.split('*PLASTIC\n')[1].split('*')[0].strip().splitlines()
    sy = np.array([float(r.split(', ')[0]) for r in rows])
    ep = np.array([float(r.split(', ')[1]) for r in rows])
    assert np.all(np.diff(ep) > 0) and ep[-1] == nl.EP_FAR and np.isclose(sy[0], 250e6)
    assert np.isclose(np.interp(0.05, ep, sy), 250e6 + 1e8 * (1 - np.exp(-1.0)) + 1e9 * 0.05, rtol=1e-4)
    nh = _beam(material={'type': 'hyperelastic_neohookean', 'E': 6e6, 'nu': 0.4})
    text, _ = nl.write(_mesh(nh), nh, 'h')
    c10, d1 = map(float, text.split('*HYPERELASTIC, NEO HOOKE\n')[1].splitlines()[0].split(', '))
    mu, lam = 6e6 / 2.8, 6e6 * 0.4 / (1.4 * 0.2)
    assert np.isclose(c10, mu / 2) and np.isclose(d1, 2 / (lam + 2 * mu / 3)) and 'NLGEOM' in text


def test_frd_reads_temperature_flux_and_plastic_strain(tmp_path):
    def row(n, vals):
        return ' -1' + f'{n:10d}' + ''.join(f'{v:12.5E}' for v in vals) + '\n'
    txt = '    1PSTEP                         1           1           1\n'
    txt += '  100CL  101 1.000000000           2                     0    1           1\n'
    for name, nc, vals in (('NDTEMP', 1, [[20.0], [-35.5]]), ('FLUX', 4, [[1.0, -2.0, 3.0], [4.0, 5.0, -6.0]]),
                           ('PE', 1, [[0.0], [1e-3]])):
        txt += f' -4  {name:8s}{nc:4d}    1\n' + ''.join(row(i + 1, v) for i, v in enumerate(vals)) + ' -3\n'
    p = tmp_path / 'r.frd'
    p.write_text(txt)
    st = frd.read(str(p))['steps'][0]['fields']
    assert np.allclose(frd.nodal(*st['NDTEMP'], 2, 1)[:, 0], [20.0, -35.5])
    assert np.allclose(st['FLUX'][1][1], [4.0, 5.0, -6.0]) and np.isclose(st['PE'][1][1, 0], 1e-3)


ccx_missing = not ccx.available()['available']


def _kernel(spec):
    from app.design.services.fem.kernel import FEMKernel
    k = FEMKernel()
    res = k.solve_sync(json.loads(json.dumps(spec)))
    get = (lambda key, shape=None: None if res.get(key) is None else
           np.asarray(res[key], float).reshape(shape or (-1,)))
    kf = {'u': get('displacement', (-1, 3)), 'vm': get('von_mises_nodal'), 'T': get('temperature'),
          'q': get('heat_flux_nodal', (-1, 3)), 'ep': get('equivalent_plastic_strain')}
    return res, kf, k._build_mesh(json.loads(json.dumps(spec)))[0]


@pytest.mark.skipif(ccx_missing, reason='CalculiX not available (ccx / Docker image caeviewer-ccx)')
@pytest.mark.parametrize('case', ['thermal', 'thermo', 'plastic'])
def test_contrast_with_the_kernel(tmp_path, case):
    spec = {'thermal': _thermal(), 'plastic': _plastic(),
            'thermo': _beam(physics=['structural', 'thermal'],
                            bcs=[{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                                 {'face_set': 'fixed', 'temperature': 20.0},
                                 {'face_set': 'tip', 'temperature': 220.0}])}[case]
    res, kf, mesh = _kernel(spec)
    text, ni = nl.write(mesh, json.loads(json.dumps(spec)), case)
    info = ccx.run_ccx(text, str(tmp_path))
    out = nl.build_result(mesh, frd.read(info['frd']), kf, spec, {**info, **ni}, ni['kind'])
    c = out['summary']['contrast']
    assert out['summary']['mesh_hash'] == res['summary']['mesh_hash']
    if case != 'plastic':
        assert c['rel_dT'] < 1e-4 and abs(c['rel_peak_q']) < 1e-3
        assert 'dT' in out['extra_fields']
    if case != 'thermal':
        assert c['rel_du'] < 1e-3 and abs(c['rel_peak_vm']) < 1e-3
    if case == 'plastic':
        assert c['max_ep_kernel'] > 1e-5 and abs(c['rel_max_ep']) < 1e-4 and c['rel_dep'] < 1e-4
