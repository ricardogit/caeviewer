"""Failure criteria other than von Mises (post/failure.py) + the stress tensor stored by the kernel."""
import math

import numpy as np
import pytest

from app.design.services.post import failure as fl

MPA = 1e6


def voigt(sxx=0, syy=0, szz=0, sxy=0, syz=0, sxz=0):
    return np.array([[sxx, syy, szz, sxy, syz, sxz]], float)


def test_invariants():
    rng = np.random.default_rng(0)
    s = rng.standard_normal((200, 6)) * 100 * MPA
    p = fl.principal(s)
    assert np.allclose(p.sum(1), s[:, :3].sum(1)) and np.all(np.diff(p, axis=1) <= 1e-6)
    from app.design.services.fem import tet_batch as tb
    vm = fl.von_mises(s)
    assert np.allclose(vm, tb.von_mises_v(s))
    tr = p[:, 0] - p[:, 2]
    assert np.all(tr >= vm * (1 - 1e-12)) and np.all(tr <= 2 / math.sqrt(3) * vm * (1 + 1e-12))
    shear = voigt(sxy=50 * MPA)                                    # pure shear: Tresca / vM = 2/√3
    out = fl.static_criterion(shear, 'tresca', {'sy': 250 * MPA})
    assert out['eq'][0] == pytest.approx(100 * MPA) and fl.von_mises(shear)[0] == pytest.approx(math.sqrt(3) * 50 * MPA)
    assert fl.signed_von_mises(voigt(sxx=-10 * MPA))[0] == pytest.approx(-10 * MPA)


def test_brittle_criteria():
    st = {'su': 100 * MPA, 'sc': 400 * MPA}
    comp = voigt(sxx=-200 * MPA)
    assert fl.static_criterion(comp, 'coulomb_mohr', st)['eq'][0] == pytest.approx(50 * MPA)   # 200/400 × σut
    assert fl.static_criterion(comp, 'max_principal', st)['eq'][0] == pytest.approx(50 * MPA)
    ten = voigt(sxx=60 * MPA, syy=-100 * MPA)
    assert fl.static_criterion(ten, 'coulomb_mohr', st)['eq'][0] == pytest.approx((0.6 + 0.25) * 100 * MPA)
    assert fl.static_criterion(ten, 'max_principal', st)['eq'][0] == pytest.approx(60 * MPA)
    assert fl.static_criterion(ten, 'max_principal', {'su': 100 * MPA})['eq'][0] == pytest.approx(60 * MPA)
    with pytest.raises(fl.FailureError, match='compresión'):
        fl.static_criterion(ten, 'coulomb_mohr', {'su': 100 * MPA})
    with pytest.raises(fl.FailureError, match='tracción'):
        fl.static_criterion(ten, 'max_principal', {})


def test_mean_stress_lines_and_marin():
    sa, sm = np.array([100.0, 100.0, 100.0, 0.0]), np.array([100.0, 0.0, -100.0, 200.0])
    se, su, sy = 200.0, 400.0, 300.0
    g = fl.mean_stress_factor(sa, sm, se, su, sy, 'goodman')
    assert g[0] == pytest.approx(1 / (0.5 + 0.25)) and g[1] == pytest.approx(2) and g[2] == pytest.approx(2)
    assert g[3] == pytest.approx(2)                                 # σa = 0: Su/σm
    ge = fl.mean_stress_factor(sa, sm, se, su, sy, 'gerber')
    n = ge[0]
    assert n * 100 / se + (n * 100 / su) ** 2 == pytest.approx(1) and ge[1] == pytest.approx(2)
    so = fl.mean_stress_factor(sa, sm, se, su, sy, 'soderberg')
    assert so[0] == pytest.approx(1 / (0.5 + 1 / 3))
    asme = fl.mean_stress_factor(sa, sm, se, su, sy, 'asme')
    assert asme[0] == pytest.approx(1 / math.hypot(0.5, 1 / 3))
    m = fl.marin(600 * MPA, {'surface': 'machined', 'load': 'axial', 'reliability': 99})
    assert m['ka'] == pytest.approx(4.51 * 600 ** -0.265) and m['kc'] == 0.85 and m['ke'] == pytest.approx(0.814)
    en = fl.endurance({'su': 600 * MPA}, {'surface': 'polished'}, 'steel')
    assert en['se'] == pytest.approx(300 * MPA) and en['estimated']
    with pytest.raises(fl.FailureError, match='Se'):
        fl.endurance({'su': 300 * MPA}, {}, 'aluminium')
    assert fl.endurance({'su': 300 * MPA}, {'se_prime': 100 * MPA, 'surface': 'polished'}, 'aluminium')['se'] == 100 * MPA


def test_sn_line_and_cycle():
    se, su = 300.0, 600.0
    assert fl.sn_life(np.array([0.9 * su]), se, su)[0] == pytest.approx(1e3)
    assert fl.sn_life(np.array([se * 1.0000001]), se, su)[0] == pytest.approx(1e6, rel=1e-4)
    assert np.isinf(fl.sn_life(np.array([0.99 * se]), se, su)[0])
    s = np.vstack([voigt(sxx=200 * MPA), voigt(sxx=-200 * MPA)])
    out = fl.fatigue_cycle(s, {'su': 600 * MPA, 'sy': 400 * MPA}, {'R': 0, 'surface': 'polished'}, 'steel')
    # R = 0: σa = σm = 100 MPa (tension) → Goodman 1/(100/300 + 100/600) = 2; compression mean is not credited: 3
    assert out['eq'][0] == pytest.approx(300 * MPA / 2) and out['eq'][1] == pytest.approx(100 * MPA)
    assert out['fatigue']['yield_factor'] == pytest.approx(2.0)
    rev = fl.fatigue_cycle(voigt(sxx=400 * MPA), {'su': 600 * MPA}, {'R': -1, 'surface': 'polished'}, 'steel')
    b = -math.log10(540 / 300) / 3
    assert rev['life'][0] == pytest.approx((400 / (540 / 1e3 ** b)) ** (1 / b))


def test_dirlik_narrow_band_and_rayleigh():
    f0, sig = 100.0, 50 * MPA
    for eps in (0.02, 0.05):                                        # band-limited white noise f0 (1 ± ε)
        f = np.linspace(f0 * (1 - eps), f0 * (1 + eps), 2001)
        G = np.full_like(f, sig ** 2 / (f[-1] - f[0]))
        m = np.array([[np.trapz(G * f ** k, f) for k in (0, 1, 2, 4)]])
        a, k = 1e9, 6.0
        d, c = fl.dirlik_damage_rate(m, a, k)
        r = fl.rayleigh_damage_rate(m, a, k)
        assert c['gamma'][0] > 0.99 and d[0] == pytest.approx(r[0], rel=0.03)
    out = fl.fatigue_random(m, {'su': 600 * MPA}, {'duration_h': 2, 'surface': 'polished'}, 'steel')
    assert out['damage'][0] == pytest.approx(out['fatigue']['max_damage'])
    k = out['fatigue']['sn_exponent_k']
    n = out['limit'] / out['eq'][0]
    assert n ** -k == pytest.approx(out['damage'][0], rel=1e-9)     # n = D^(−1/k)


def test_kernel_stores_stress_tensor():
    from app.design.services.fem.kernel import FEMKernel
    r = FEMKernel().solve_sync({'mesh_source': 'cantilever', 'mesh_params': {'length': .2, 'width': .02,
                                'height': .02, 'n_along_length': 6, 'order': 2},
                                'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': .3},
                                'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                                'loads': [{'face_set': 'tip', 'force': [2000.0, 0, 0]}]})
    s = np.asarray(r['stress_nodal'])
    assert s.shape == (len(r['nodes']), 6)
    assert np.allclose(fl.von_mises(s), r['von_mises_nodal'])
    p = fl.principal(s)
    mid = np.abs(np.asarray(r['nodes'])[:, 0] - 0.1) < 1e-9          # uniaxial tension away from the clamp
    assert np.allclose(p[mid, 0], 2000 / 4e-4, rtol=2e-3)


def test_schema_result_fields():
    from app.design.services.inputs import schema
    assert not schema.validate('RESULT', {'failure_criterion': 'tresca', 'fatigue_R': -1}, 'save')
    assert schema.validate('RESULT', {'failure_criterion': 'rankine'}, 'save')
    assert schema.validate('RESULT', {'fatigue_R': 2}, 'save')
    assert schema.validate('RESULT', {'fatigue_reliability': 100}, 'save')
    assert 'failure_criterion' not in schema.TARGET_KEYS
