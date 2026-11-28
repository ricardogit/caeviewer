"""Hito: base excitation, response spectrum and random vibration (fem/base_excitation.py) vs independent references.

    python validate_base_excitation.py [--no-server] [--server-only] [--quick]

1. Harmonic base excitation (cantilever 500 × 25 × 25 mm, T10): the kernel's relative formulation (−M r a) vs an
   independent absolute solve with the support DOFs prescribed (u_s = r·A/(−ω²)), hysteretic ζ = stiffness-proportional
   (K r = 0: same damping in both); transmissibility → 1 and base force → m·A as f → 0.
2. Transient base excitation with a step acceleration: Newmark integrates the support kinematics u_g = A t²/2 exactly,
   so the relative run must equal an absolute Newmark with the supports moving (β-Rayleigh damping, C r = 0) to
   round-off; dynamic amplification of the relative motion ≈ 2.
3. Response spectrum vs time history: slender column 3 m, section 100 × 102 mm (two close bending modes, 2 % apart),
   accelerogram along the diagonal; the spectrum is computed from the accelerogram (SDOF, ζ 5 %), the time history has
   ζ = 5 % exactly at both modes (Rayleigh through f1, f2). Tip displacement: SRSS / CQC vs the time-history peak;
   base force along the diagonal: CQC ≈ the history (modes in phase), SRSS underestimates — what CQC is for.
4. Random vibration: base-acceleration PSD (NAVMAT-like) vs an independent direct integration of the absolute-
   formulation FRF (β-Rayleigh, all DOFs, no modes) for the probe RMS displacement / acceleration and the **exact RMS of
   von Mises** at every node (∫ Re(s^H Q s) G df with s from the direct solves); one mode with white noise vs Miles.
5. Server: graph studies (spectrum from the EC8 table in g, random NAVMAT, harmonic with base excitation) through the
   queue = local bit for bit, dashboard values, schema 422.
"""
import argparse
import logging
import sys
import time

import numpy as np
import scipy.sparse.linalg as spla

sys.stdout.reconfigure(encoding='utf-8')
E, NU, RHO = 210e9, 0.3, 7850.0
G0 = 9.80665
OK = [True]


def check(cond, msg):
    OK[0] &= bool(cond)
    print(f"   {'✓' if cond else '✗'} {msg}")


def grid(L, b, h, nx, ny, nz):
    from app.design.services.fem.mesh import FEMMesh
    return FEMMesh.generate_grid(np.linspace(0, L, nx + 1), np.linspace(0, b, ny + 1), np.linspace(0, h, nz + 1),
                                 order=2)


def inline(mesh, **kw):
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO},
         'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], 'loads': [], 'tier': 3}
    s.update(kw)
    return s


def solve(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel().solve_sync(spec)


def system(m):
    """K, M, free / support DOFs, probe operator (independent of the kernel's dynamics code)."""
    from app.design.services.fem import dynamics as dy
    from app.design.services.fem.assembler import assemble_K, dirichlet
    from app.design.services.fem.constitutive import LinearElasticIsotropic
    D = LinearElasticIsotropic(E=E, nu=NU).get_D_matrix()
    K, M = assemble_K(m, D), dy.mass_matrix(m, RHO)
    s, _ = dirichlet(m, [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}])
    mask = np.ones(K.shape[0], bool)
    mask[s] = False
    return D, K.tocsr(), M.tocsr(), np.flatnonzero(mask), s


def probe_op(m, pts):
    from app.design.services.fem.dyn_run import _probes
    return _probes(m, pts)[1]


def harmonic():
    print('1. Excitación armónica de base: formulación relativa vs absoluta con los apoyos en movimiento')
    m = grid(0.5, 0.025, 0.025, 20, 2, 2)
    tip = [0.5, 0.0125, 0.0125]
    A = 0.5 * G0
    a = {'type': 'harmonic', 'f_start': 2, 'f_end': 400, 'n_freq': 60, 'method': 'direct', 'damping': {'zeta': 0.02},
         'base': {'direction': [0, 1, 0], 'accel': A}, 'probes': [tip]}
    t = time.perf_counter()
    h = solve(inline(m, analysis=a))['summary']['harmonic']
    dt = time.perf_counter() - t
    fs = np.array(h['freqs_hz'])
    uk = np.array([x[1] for x in h['probes'][0]['amplitude_mm']]) * 1e-3
    _, K, M, f_, s_ = system(m)
    Pm = probe_op(m, [tip])
    us = np.zeros(len(s_))
    us[(s_ % 3) == 1] = 1.0
    ref = []
    for fq in fs:
        w = 2 * np.pi * fq
        Ug = A / (-w ** 2)                                   # support displacement amplitude
        Aw = (K * (1 + 0.04j) - w ** 2 * M).tocsr()
        uf = spla.spsolve(Aw[f_][:, f_].tocsc(), -(Aw[f_][:, s_] @ (us * Ug)))
        u = np.zeros(K.shape[0], complex)
        u[f_], u[s_] = uf, us * Ug
        ref.append(abs((Pm @ (u - np.tile([0, Ug, 0], m.n_nodes)))[1]))
    ref = np.array(ref)
    e = np.abs(uk - ref).max() / ref.max()
    check(e < 1e-6, f'u_y relativo de la punta, {len(fs)} frecuencias: máx |Δ| / pico {e:.1e} (pico {1e3 * ref.max():.4f} mm '
                    f'a {fs[ref.argmax()]:.0f} Hz; kernel {dt:.1f} s)')
    tr, fb = h['probes'][0]['transmissibility'], h['base']['base_force_N']
    mtot = h['base']['moving_mass_kg']
    check(abs(tr[0] - 1) < 1e-3 and abs(fb[0] / (mtot * A) - 1) < 1e-3,
          f'f = 2 Hz: transmisibilidad {tr[0]:.5f}, fuerza en la base {fb[0]:.4f} N = m·A {mtot * A:.4f} N')
    j = int(np.argmax(tr))
    check(abs(tr[j] / (1.566 / 0.04) - 1) < 0.15, f'transmisibilidad de la punta en resonancia {tr[j]:.1f} ≈ Γφ(L)/(2ζ) = '
                                                  f'{1.566 / 0.04:.1f} (voladizo: Γφ(L) = 1.566; rejilla a {fs[j]:.0f} Hz)')


def transient():
    print('2. Transitorio con aceleración de base en escalón: relativo (kernel) = absoluto con apoyos móviles')
    m = grid(0.5, 0.025, 0.025, 12, 1, 1)
    tip = [0.5, 0.0125, 0.0125]
    A, T, n = G0, 0.03, 300
    beta = 2e-5
    r = solve(inline(m, analysis={'type': 'transient', 't_end': T, 'n_steps': n, 'damping': {'alpha': 0, 'beta': beta},
                                  'load_time': {'type': 'step'}, 'base': {'direction': [0, 1, 0], 'accel': A},
                                  'probes': [tip]}))
    tr = r['summary']['transient']
    uk = np.array([p[1] for p in tr['probes'][0]['u_mm']]) * 1e-3
    tk = np.array(tr['curve']['t'])
    _, K, M, f_, s_ = system(m)
    C = beta * K
    Pm = probe_op(m, [tip])
    dt = T / n
    ff = np.ix_(f_, f_)
    fs = np.ix_(f_, s_)
    Kf, Mf, Cf = K[ff], M[ff], C[ff]
    Khat = (Kf + 1 / (0.25 * dt ** 2) * Mf + 0.5 / (0.25 * dt) * Cf).tocsc()
    lu = spla.splu(Khat)
    rs = np.zeros(len(s_))
    rs[(s_ % 3) == 1] = 1.0
    full = np.zeros(K.shape[0])

    def sup(t):                                              # support u, v, a (quadratic: exact for Newmark)
        return rs * A * t * t / 2, rs * A * t, rs * A
    u = np.zeros(len(f_))
    v = np.zeros(len(f_))
    us0, vs0, as0 = sup(0.0)
    acc = spla.spsolve(Mf.tocsc(), -(M[fs] @ as0 + C[fs] @ vs0 + K[fs] @ us0))
    out = [0.0]
    for k in range(1, n + 1):
        t = k * dt
        us, vs, as_ = sup(t)
        ut = u + dt * v + dt ** 2 * 0.25 * acc
        vt = v + dt * 0.5 * acc
        rhs = -(K[fs] @ us + M[fs] @ as_ + C[fs] @ vs) + Mf @ ut / (0.25 * dt ** 2) - Cf @ (vt - 0.5 / (0.25 * dt) * ut)
        un = lu.solve(rhs)
        acc = (un - ut) / (0.25 * dt ** 2)
        v = vt + 0.5 * dt * acc
        u = un
        full[:] = 0
        full[f_], full[s_] = u, us
        out.append((Pm @ full)[1] - A * t * t / 2)
    ref = np.array(out)[:len(uk)]
    e = np.abs(uk - ref).max() / np.abs(ref).max()
    check(len(tk) == n + 1 and e < 1e-7, f'{n} pasos: u_y relativo de la punta máx |Δ| / pico {e:.1e} (pico '
                                          f'{1e3 * np.abs(ref).max():.4f} mm)')
    daf = tr['dynamic_amplification']
    check(1.85 < daf < 2.05, f'amplificación dinámica {daf:.3f} (escalón: 2 en un grado de libertad; amortiguado y '
                             'con varios modos, algo menos)')


def sdof_spectrum(ag, dt, fgrid, zeta):
    """Pseudo-acceleration spectrum ω² max|x| of x'' + 2ζωx' + ω²x = −a_g (Newmark average acceleration, dt/10
    sub-steps on the linearly interpolated accelerogram), all frequencies at once."""
    sub = 10
    h = dt / sub
    t = np.arange(len(ag)) * dt
    tt = np.arange((len(ag) - 1) * sub + 1) * h
    a = np.interp(tt, t, ag)
    w = 2 * np.pi * np.asarray(fgrid)
    x = np.zeros_like(w)
    v = np.zeros_like(w)
    acc = -a[0] - 0 * w
    kh = w ** 2 + 2 * zeta * w * 0.5 / (0.25 * h) + 1 / (0.25 * h * h)
    peak = np.zeros_like(w)
    for k in range(1, len(a)):
        xt = x + h * v + 0.25 * h * h * acc
        vt = v + 0.5 * h * acc
        rhs = -a[k] + xt / (0.25 * h * h) - 2 * zeta * w * (vt - 0.5 / (0.25 * h) * xt)
        xn = rhs / kh
        acc = (xn - xt) / (0.25 * h * h)
        v = vt + 0.5 * h * acc
        x = xn
        peak = np.maximum(peak, np.abs(x))
    return w ** 2 * peak


def spectrum(quick):
    print('3. Espectro de respuesta vs historia temporal (columna 3 m, 100 × 102 mm, dos modos próximos, base a 45°)')
    L, b, h = 3.0, 0.100, 0.102
    m = grid(L, b, h, 30 if quick else 40, 2, 2)
    tip = [L, b / 2, h / 2]
    d = [0.0, 1.0, 1.0]
    zeta = 0.05
    md = solve(inline(m, analysis={'type': 'modal', 'n_modes': 4}))['summary']['modal']
    f1, f2 = md['frequencies_hz'][:2]
    print(f'   modos de flexión {f1:.4f} / {f2:.4f} Hz ({100 * (f2 / f1 - 1):.2f} % aparte), 3.º {md["frequencies_hz"][2]:.2f} Hz')
    dt, T = 0.002, 6.0
    t = np.arange(int(T / dt) + 1) * dt
    rng = np.random.default_rng(7)
    env = np.where(t < 1, t, np.where(t < 4, 1.0, np.exp(-(t - 4) * 1.5)))
    fr = rng.uniform(0.5, 25, 60)
    ph = rng.uniform(0, 2 * np.pi, 60)
    ag = env * (np.sin(2 * np.pi * fr[:, None] * t[None, :] + ph[:, None]) / np.sqrt(fr[:, None])).sum(0)
    ag *= 0.3 * G0 / np.abs(ag).max()                       # PGA 0.3 g
    fgrid = np.unique(np.concatenate([np.geomspace(0.2, 60, 300), [f1, f2]]))
    t0 = time.perf_counter()
    Sa = sdof_spectrum(ag, dt, fgrid, zeta)
    print(f'   espectro SDOF ζ 5 % de un acelerograma sintético (PGA 0.3 g, {T:.0f} s): {len(fgrid)} frecuencias, '
          f'{time.perf_counter() - t0:.1f} s')
    table = [[float(f), float(s)] for f, s in zip(fgrid, Sa)]
    w1, w2 = 2 * np.pi * f1, 2 * np.pi * f2
    beta = 2 * zeta / (w1 + w2)
    alpha = 2 * zeta * w1 * w2 / (w1 + w2)                  # ζ = 5 % exactly at both bending modes
    def history(dirn):
        t0 = time.perf_counter()
        th = solve(inline(m, analysis={'type': 'transient', 't_end': T, 'n_steps': len(t) - 1,
                                       'damping': {'alpha': alpha, 'beta': beta},
                                       'load_time': {'type': 'table', 'points': np.c_[t, ag / G0].tolist()},
                                       'base': {'direction': dirn, 'accel': G0}, 'probes': [tip], 'n_output': 10}))
        tr = th['summary']['transient']
        return (np.abs(np.array(tr['probes'][0]['u_mm'])).max(0), float(np.abs(tr['base']['base_force_N']).max()),
                time.perf_counter() - t0)

    def rs(dirn, comb):
        return solve(inline(m, analysis={'type': 'spectrum', 'n_modes': 6, 'combination': comb,
                                         'damping': {'zeta': zeta}, 'missing_mass': True,
                                         'spectrum': {'points': table, 'abscissa': 'frequency'},
                                         'base': {'direction': dirn}, 'probes': [tip]}))['summary']['spectrum']
    up, fb_th, tth = history(d)
    _, fb_y, _ = history([0.0, 1.0, 0.0])
    print(f'   historias temporales {len(t) - 1} pasos (Newmark, Rayleigh ζ 5 % en f1 y f2): {tth:.0f} s cada una')
    ref_y = rs([0.0, 1.0, 0.0], 'cqc')['base_shear_N'] / fb_y
    print(f'   base solo en y (un modo por dirección): espectro / historia de la fuerza en la base {ref_y:.3f} (los '
          'modos altos casi rígidos responden en fase con el suelo: limitación del método, sin respuesta rígida tipo Gupta)')
    res = {c: rs(d, c) for c in ('srss', 'cqc')}
    for comb in ('srss', 'cqc'):
        s = res[comb]
        u = np.array(s['probes'][0]['u_mm'])
        print(f'   45° {comb.upper()}: punta u_y {u[1]:.4f} / u_z {u[2]:.4f} mm (historia {up[1]:.4f} / {up[2]:.4f}), '
              f'fuerza en la base {s["base_shear_N"] / 1e3:.3f} kN (historia {fb_th / 1e3:.3f} kN) → '
              f'{s["base_shear_N"] / fb_th:.3f}; masa {100 * s["mass_fraction_sum"]:.0f} % + masa omitida a la ZPA')
    u = np.array(res['cqc']['probes'][0]['u_mm'])
    eu = np.abs(u[1:] / up[1:] - 1).max()
    check(eu < 0.05, f'desplazamiento de la punta: espectro vs pico de la historia {100 * eu:.1f} % (un modo por '
                     'componente: SRSS = CQC)')
    rc, rsr = res['cqc']['base_shear_N'] / fb_th, res['srss']['base_shear_N'] / fb_th
    check(abs(rc / ref_y - 1) < 0.03 and rsr / ref_y < 0.8,
          f'fuerza en la base a 45°, relativa a la de una dirección: CQC {rc / ref_y:.3f}, SRSS {rsr / ref_y:.3f} '
          '(los dos modos próximos vibran en fase, ρ₁₂ ≈ 0.96: SRSS pierde ~1/√2 de la suma)')


def random_vibration(quick):
    print('4. Vibración aleatoria: PSD de la base vs integración directa de la FRF absoluta (sin modos)')
    from app.design.services.fem import base_excitation as be
    from app.design.services.fem import tet_batch as tb
    m = grid(0.5, 0.025, 0.025, 8 if quick else 10, 1, 1)
    tip = [0.5, 0.0125, 0.0125]
    ft = np.array([20.0, 80.0, 350.0, 2000.0])
    gt = np.array([0.01, 0.04, 0.04, 0.007]) * G0 ** 2
    D, K, M, f_, s_ = system(m)
    md = solve(inline(m, analysis={'type': 'modal', 'n_modes': 2}))['summary']['modal']
    f1 = md['frequencies_hz'][0]
    beta = 2 * 0.03 / (2 * np.pi * f1)                        # ζ 3 % at the first mode, stiffness-proportional
    t0 = time.perf_counter()
    r = solve(inline(m, analysis={'type': 'random', 'n_modes': 24, 'psd': {'points': np.c_[ft, gt].tolist()},
                                  'damping': {'alpha': 0, 'beta': beta}, 'base': {'direction': [0, 1, 0]},
                                  'probes': [tip]}))
    tk = time.perf_counter() - t0
    rs = r['summary']['random']
    vm_k = np.asarray(r['dynamic']['von_mises'][0])
    Pm = probe_op(m, [tip])
    ff, fs = np.ix_(f_, f_), np.ix_(f_, s_)
    rf = np.zeros(len(f_))
    rf[(f_ % 3) == 1] = 1.0
    rsv = np.zeros(len(s_))
    rsv[(s_ % 3) == 1] = 1.0
    fg = np.unique(np.concatenate([np.geomspace(20, 2000, 500 if quick else 900),
                                   f1 * (1 + 0.03 * np.linspace(-8, 8, 161))]))
    G = be.psd_eval(ft, gt, fg)
    amp, acc, evm = [], [], np.zeros((len(fg), m.n_nodes))
    t0 = time.perf_counter()
    for j, fq in enumerate(fg):
        w = 2 * np.pi * fq
        A = (K[ff] * (1 + 1j * w * beta) - w ** 2 * M[ff]).tocsc()
        ur = spla.spsolve(A, -(M[ff] @ rf + M[fs] @ rsv))     # relative motion per unit base acceleration
        u = np.zeros(K.shape[0], complex)
        u[f_] = ur
        p = Pm @ u
        amp.append(np.sum(np.abs(p) ** 2))
        acc.append(np.sum(np.abs(-w ** 2 * p + np.array([0, 1, 0])) ** 2))
        _, sr = tb.nodal_stress(m.nodes, m.elements, u.real, D)
        _, si = tb.nodal_stress(m.nodes, m.elements, u.imag, D)
        evm[j] = be.vm_quadratic(sr) ** 2 + be.vm_quadratic(si) ** 2
    td = time.perf_counter() - t0
    tr = np.trapz
    u_ref = np.sqrt(tr(np.array(amp) * G, fg))
    a_ref = np.sqrt(tr(np.array(acc) * G, fg))
    vm_ref = np.sqrt(tr(evm * G[:, None], fg, axis=0))
    p = rs['probes'][0]
    eu = abs(p['u_rms_total_mm'] * 1e-3 / u_ref - 1)
    ea = abs(p['accel_rms_m_s2'] / a_ref - 1)
    ev = np.abs(vm_k - vm_ref).max() / vm_ref.max()
    print(f'   kernel {len(rs["modes"])} modos, {rs["n_freq"]} frecuencias: {tk:.1f} s; directo {len(fg)} frecuencias × '
          f'{len(f_):,} GDL: {td:.0f} s; entrada {rs["input_rms_g"]:.3f} g RMS')
    check(eu < 1e-3 and ea < 1e-3, f'punta: |u| RMS {p["u_rms_total_mm"]:.5f} mm (directo {1e3 * u_ref:.5f}, {eu:.1e}), '
                                   f'aceleración absoluta {p["accel_rms_g"]:.4f} g RMS (directo {a_ref / G0:.4f}, '
                                   f'{ea:.1e})')
    check(ev < 2e-3, f'σvM RMS exacta en todos los nodos: máx |Δ| / máx {ev:.1e} (máx {vm_k.max() / 1e6:.3f} MPa)')
    check(abs(p['u_nu0_hz'] / f1 - 1) < 0.05, f'cruces por cero ν₀⁺ de la punta {p["u_nu0_hz"]:.2f} Hz ≈ f₁ '
                                              f'{f1:.2f} Hz (respuesta de banda estrecha)')
    G1 = 0.04 * G0 ** 2
    r1 = solve(inline(m, analysis={'type': 'random', 'n_modes': 1, 'psd': {'points': [[1, G1], [10000, G1]]},
                                   'damping': {'zeta': 0.02}, 'base': {'direction': [0, 1, 0]}}))
    mo = r1['summary']['random']['modes'][0]
    w = 2 * np.pi * mo['f_hz']
    miles = abs(mo['participation']) * np.sqrt(G1 / (8 * 0.02 * w ** 3))
    check(abs(mo['q_rms'] / miles - 1) < 1e-3, f'un modo con ruido blanco: q RMS = Miles √(G/(8ζω³))·Γ a '
                                                f'{abs(mo["q_rms"] / miles - 1):.1e}')


def server():
    from app import create_app
    from app.extensions import db
    app = create_app()
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    with app.app_context():
        db.engine.echo = False
    c = app.test_client()
    G, V, P = '/api/design/graph', '/api/design/solver', '/api/design/post'
    print('5. Servidor: estudios de grafo (espectro EC8 en g, PSD NAVMAT, armónico con base) por la cola')

    def wait(rid, limit=600):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    gid = c.post(f'{G}/', json={'name': 'HITO excitación de base', 'tier': 1}).get_json()['id']
    try:
        def add(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25,
                                       'n_div': 16, 'element_order': 2})
        mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO})
        bc = add('BC', 'Base', {'bc_type': 'fixed'})
        ec8 = [[0, 0.24], [0.15, 0.6], [0.5, 0.6], [1.0, 0.3], [2.0, 0.15], [4.0, 0.0375]]
        an = add('ANALYSIS', 'Sismo', {'analysis_type': 'spectrum', 'base_dir': 'y', 'spectrum_table': ec8,
                                       'spectrum_unit': 'g', 'n_modes': 8, 'missing_mass': True,
                                       'probes': [{'label': 'punta', 'x': 500, 'y': 12.5, 'z': 12.5}]})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (an, geo, 'DEPENDS_ON')):
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k}).status_code == 201
        bad = c.put(f'{G}/{gid}/nodes/{an}', json={'properties': {'analysis_type': 'spectrum', 'combination': 'abs',
                                                                  'spectrum_table': ec8}})
        check(bad.status_code == 422, f'combinación «abs» → {bad.status_code} (esquema)')
        pf = c.get(f'{V}/{gid}/preflight').get_json()
        check(pf.get('ready'), f'preflight listo sin cargas: {pf.get("physics_label")}')
        from app.design.services.graph_to_solver_spec import graph_to_solver_spec
        with app.app_context():
            spec = graph_to_solver_spec(gid)
        local = {}
        for kind, props in (('spectrum', None),
                            ('random', {'analysis_type': 'random', 'base_dir': 'y', 'psd_table':
                                        [[20, 0.01], [80, 0.04], [350, 0.04], [2000, 0.007]], 'n_modes': 12,
                                        'probes': [{'label': 'punta', 'x': 500, 'y': 12.5, 'z': 12.5}]}),
                            ('harmonic', {'analysis_type': 'harmonic', 'f_start': 10, 'f_end': 600, 'n_freq': 40,
                                          'base_excitation': True, 'base_dir': 'z', 'base_accel': 1,
                                          'base_accel_unit': 'g', 'n_modes': 10,
                                          'probes': [{'label': 'punta', 'x': 500, 'y': 12.5, 'z': 12.5}]})):
            if props:
                assert c.put(f'{G}/{gid}/nodes/{an}', json={'properties': props}).status_code == 200
                with app.app_context():
                    spec = graph_to_solver_spec(gid)
            loc = solve(spec)
            rid = c.post(f'{V}/{gid}/run', json={}).get_json()['run_id']
            st = wait(rid)
            s = c.get(f'{V}/{rid}/results').get_json().get('summary') or {}
            same = s.get('result_hash') == loc['summary']['result_hash']
            if kind == 'spectrum':
                sp = s.get('spectrum') or {}
                msg = (f'cortante en la base {sp.get("base_shear_N", 0):.3f} N (masa omitida '
                       f'{100 * sp.get("missing_mass", {}).get("mass_fraction", 0):.1f} %), |u| '
                       f'{sp.get("max_u_mm", 0):.4f} mm, σvM {sp.get("max_von_mises_mpa", 0):.3f} MPa')
                local['dash'] = (rid, sp.get('max_von_mises_mpa'))
            elif kind == 'random':
                rr = s.get('random') or {}
                msg = (f'entrada {rr.get("input_rms_g", 0):.3f} g RMS, punta {rr["probes"][0]["accel_rms_g"]:.3f} g RMS'
                       f', σvM 3σ {3 * rr.get("max_von_mises_rms_mpa", 0):.3f} MPa')
                local['r3'] = 3 * rr.get('max_von_mises_rms_mpa', 0)
                local['rid_r'] = rid
            else:
                hb = (s.get('harmonic') or {}).get('base') or {}
                tr = (s.get('harmonic') or {}).get('probes', [{}])[0].get('transmissibility') or [0]
                msg = f'masa {hb.get("moving_mass_kg", 0):.4f} kg, transmisibilidad máx {max(tr):.1f}'
            check(st == 'done' and same, f'{kind} por la cola {st}, hash = local {same}: {msg}')
        dash = c.get(f'{P}/{gid}/dashboard').get_json()
        row = dash['versions'][0]['run']
        check(row.get('max_vm_mpa') is not None,
              f'tablero (último run): σvM {row.get("max_vm_mpa")} MPa, |u| {row.get("max_u_mm")} mm')
        h = c.get(f'/api/design/post/runs/{local["rid_r"]}/hotspots').get_json()
        top = (h.get('hotspots') or [{}])[0].get('value_mpa') if isinstance(h, dict) else None
        check(top is not None and abs(top - local['r3']) / local['r3'] < 1e-3,
              f'puntos calientes de la aleatoria sobre 3σ: {top} MPa')
    finally:
        c.delete(f'{G}/{gid}', query_string={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    t = time.perf_counter()
    if not a.server_only:
        harmonic()
        transient()
        spectrum(a.quick)
        random_vibration(a.quick)
    if not a.no_server:
        server()
    print(f'{"HITO OK" if OK[0] else "HITO FALLA"} ({time.perf_counter() - t:.0f} s)')
    sys.exit(0 if OK[0] else 1)


if __name__ == '__main__':
    main()
