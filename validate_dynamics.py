"""Hito FASE 11.1: structural dynamics — modal, harmonic and transient vs theory, CalculiX and the server.

    python validate_dynamics.py [--server http://127.0.0.1:8080] [--no-ccx] [--image caeviewer-ccx]

1. Modal: T10 cantilever (L/h = 20) bending vs Timoshenko, axial and torsion (Saint-Venant) vs theory; free-free bar: 6 rigid modes, effective
   masses summing to the total mass and inertia, first elastic mode vs Timoshenko (1-D reference FE); mass-spring oscillator built
   from a rigid coupling + spring + point mass = √(k/m); MAC of the two bending planes; determinism.
2. Harmonic: oscillator FRF (modal and direct) vs the exact |H(ω)|; beam modal superposition + static residual vs the
   direct complex solve with the same Rayleigh damping; ω → 0 = static solution.
3. Transient: oscillator under a step — Newmark order 2, dynamic amplification 2; HHT-α damps the response;
   damped beam settles on the static deflection.
4. CalculiX *FREQUENCY on the exported deck (Docker image caeviewer-ccx): with the 4-point mass rule that CalculiX
   uses for C3D10 the frequencies agree to its print precision; with the kernel's exact mass the difference is the
   under-integration of CalculiX (grows with the mode).
5. Server: graph study (beam + steel + clamp + ANALYSIS modal node) → queue → /surface?step=k (modes in the pack).
"""
import argparse
import json
import os
import struct
import subprocess
import sys
import tempfile
import time

import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
E, NU, RHO = 210e9, 0.3, 7850.0
OK = [True]


def check(cond, msg):
    OK[0] &= bool(cond)
    print(f"   {'OK   ' if cond else 'FALLA'} {msg}")


def inline(mesh, **kw):
    s = {'mesh_source': 'inline', 'nodes': mesh.nodes.tolist(), 'elements': mesh.elements.tolist(),
         'face_sets': {k: np.asarray(v).tolist() for k, v in mesh.face_sets.items()},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO},
         'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], 'loads': [], 'tier': 2}
    s.update(kw)
    return s


def timoshenko(L, a, n_modes, free=False, n_el=400):
    """Reference beam frequencies [Hz]: 1-D Timoshenko FE (exact two-node stiffness, consistent translational +
    rotary mass), square section a × a, κ = 10(1 + ν)/(12 + 11ν); clamped at x = 0 or free-free."""
    import scipy.linalg as sla
    A, I = a * a, a ** 4 / 12
    G = E / (2 * (1 + NU))
    kap = 10 * (1 + NU) / (12 + 11 * NU)
    h = L / n_el
    ph = 12 * E * I / (kap * G * A * h * h)
    c = E * I / ((1 + ph) * h ** 3)
    ke = c * np.array([[12, 6 * h, -12, 6 * h], [6 * h, (4 + ph) * h * h, -6 * h, (2 - ph) * h * h],
                       [-12, -6 * h, 12, -6 * h], [6 * h, (2 - ph) * h * h, -6 * h, (4 + ph) * h * h]])
    mt = RHO * A * h / 420 * np.array([[156, 22 * h, 54, -13 * h], [22 * h, 4 * h * h, 13 * h, -3 * h * h],
                                       [54, 13 * h, 156, -22 * h], [-13 * h, -3 * h * h, -22 * h, 4 * h * h]])
    mr = RHO * I / (30 * h) * np.array([[36, 3 * h, -36, 3 * h], [3 * h, 4 * h * h, -3 * h, -h * h],
                                        [-36, -3 * h, 36, -3 * h], [3 * h, -h * h, -3 * h, 4 * h * h]])
    n = 2 * (n_el + 1)
    K, M = np.zeros((n, n)), np.zeros((n, n))
    for e in range(n_el):
        d = slice(2 * e, 2 * e + 4)
        K[d, d] += ke
        M[d, d] += mt + mr
    keep = slice(0, n) if free else slice(2, n)
    lam = sla.eigh(K[keep, keep], M[keep, keep], eigvals_only=True)
    f = np.sqrt(np.maximum(lam, 0)) / (2 * np.pi)
    return f[2:2 + n_modes] if free else f[:n_modes]


def solve(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel().solve_sync(spec)


def oscillator(analysis, m=2.0, k=1e6):
    """Light stiff steel block 20 mm, rigid coupling on x1 + spring to ground + point mass (z motion)."""
    from app.design.services.fem.mesh import FEMMesh
    blk = FEMMesh.generate_grid(np.linspace(0, .02, 3), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=2)
    return inline(blk, bcs=[], loads=[{'reference': 'rp', 'force': [0, 0, 100.0]}],
                  couplings=[{'ref': 'rp', 'face_set': 'x1', 'kind': 'rigid'}],
                  connectors=[{'kind': 'spring', 'a': 'rp', 'b': None, 'stiffness': [1e9, 1e9, k, 1e9, 1e9, 1e9]},
                              {'kind': 'mass', 'a': 'rp', 'mass': m, 'inertia': [1e-6] * 3}],
                  analysis=analysis), m + RHO * 0.02 ** 3, k


def modal():
    from app.design.services.fem.mesh import FEMMesh
    print('── 1. Modal ───────────────────────────────────────────────────────────')
    L, a = 0.4, 0.02
    bm = FEMMesh.generate_grid(np.linspace(0, L, 41), np.linspace(0, a, 3), np.linspace(0, a, 3), order=2)
    t = time.perf_counter()
    r = solve(inline(bm, analysis={'type': 'modal', 'n_modes': 12}))
    md = r['summary']['modal']
    f = np.array(md['frequencies_hz'])
    I, A = a ** 4 / 12, a * a
    tim = timoshenko(L, a, 2)
    f_ax = np.sqrt(E / RHO) / (4 * L)
    frac = np.array([m['mass_fraction'] for m in md['modes']])
    ax = int(np.argmax(frac[:, 0]))
    print(f'   {bm.n_nodes:,} nodos, {r["summary"]["modal"]["eigen"]["method"]}, {time.perf_counter() - t:.2f} s')
    for name, fk, ref, tol in (('flexión 1', f[0], tim[0], 5e-3), ('flexión 1 (plano 2)', f[1], tim[0], 5e-3),
                               ('flexión 2', f[2], tim[1], 5e-3), ('axial 1', f[ax], f_ax, 5e-3)):
        e = fk / ref - 1
        check(abs(e) < tol, f'{name}: {fk:.2f} Hz vs viga {ref:.2f} Hz ({100 * e:+.2f} %, tolerancia {100 * tol:.1f} %)')
    print('   (+0.4 % = empotramiento 3-D sin contracción de Poisson en la raíz, como la flecha −0.64 % del hito FASE 2; '
          'libre-libre abajo: +0.02 %)')
    eb2 = 4.694091 ** 2 / (2 * np.pi) * np.sqrt(E * I / (RHO * A * L ** 4))
    print(f'   (Euler–Bernoulli da {eb2:.2f} Hz para la 2.ª: cortante + inercia rotacional −{100 * (1 - tim[1] / eb2):.1f} %)')
    # torsion: Saint-Venant J = 0.1406 a⁴ needs a finer section (2 × 2 T10 across is 2 % too stiff)
    tb_ = FEMMesh.generate_grid(np.linspace(0, L, 21), np.linspace(0, a, 7), np.linspace(0, a, 7), order=2)
    rt = solve(inline(tb_, analysis={'type': 'modal', 'n_modes': 8}))
    ft = rt['summary']['modal']['modes']
    tor = max(ft, key=lambda m: m['mass_fraction'][3])
    G = E / (2 * (1 + NU))
    f_tor = np.sqrt(G * 0.1406 * a ** 4 / (RHO * a ** 4 / 6)) / (4 * L)
    e = tor['f_hz'] / f_tor - 1
    check(abs(e) < 5e-3, f'torsión 1 (sección 6 × 6): {tor["f_hz"]:.2f} Hz vs Saint-Venant {f_tor:.2f} Hz ({100 * e:+.2f} %)')
    from app.design.services.fem import dynamics as dy
    U = np.array([np.asarray(d).ravel() for d in r['dynamic']['displacement'][:2]]).T
    M = dy.mac(U, U)
    check(M[0, 1] < 1e-6, f'MAC entre las dos flexiones de igual frecuencia: {M[0, 1]:.1e} (ortogonales)')
    r2 = solve(inline(bm, analysis={'type': 'modal', 'n_modes': 12}))
    check(r2['summary']['result_hash'] == r['summary']['result_hash'], 'determinista (mismo result_hash)')

    fb = FEMMesh.generate_grid(np.linspace(0, L, 41), np.linspace(0, a, 3), np.linspace(0, a, 3), order=2)
    r = solve(inline(fb, bcs=[], analysis={'type': 'modal', 'n_modes': 10}))
    md = r['summary']['modal']
    cum = np.array(md['cumulative_fraction'])
    m_exact = RHO * L * a * a
    check(md['n_rigid'] == 6, f'libre-libre: {md["n_rigid"]} modos rígidos')
    check(abs(md['total_mass_kg'] / m_exact - 1) < 1e-12, f'masa total {md["total_mass_kg"]:.6f} kg (exacta)')
    check(np.abs(cum - 1).max() < 1e-9, f'masas efectivas acumuladas (x y z θx θy θz) = 1 − {np.abs(cum - 1).max():.1e}')
    ff = timoshenko(L, a, 1, free=True)[0]
    f7 = md['modes'][6]['f_hz']
    check(abs(f7 / ff - 1) < 3e-3, f'1.er modo elástico libre-libre {f7:.2f} Hz vs viga {ff:.2f} Hz '
                                   f'({100 * (f7 / ff - 1):+.2f} %)')
    spec, m, k = oscillator({'type': 'modal', 'n_modes': 3})
    r = solve(spec)
    f1 = r['summary']['modal']['modes'][0]['f_hz']
    fn = np.sqrt(k / m) / (2 * np.pi)
    check(abs(f1 / fn - 1) < 1e-5, f'masa puntual + muelle sobre acoplamiento rígido: {f1:.5f} vs √(k/m)/2π '
                                   f'{fn:.5f} Hz ({abs(f1 / fn - 1):.1e}; bloque de acero de 20 mm)')


def harmonic():
    from app.design.services.fem.mesh import FEMMesh
    print('── 2. Armónico ────────────────────────────────────────────────────────')
    for method in ('modal', 'direct'):
        spec, m, k = oscillator({'type': 'harmonic', 'f_start': 10, 'f_end': 300, 'n_freq': 59, 'method': method,
                                 'n_modes': 6, 'damping': {'zeta': 0.05}, 'probes': [[0.02, 0.01, 0.01]]})
        h = solve(spec)['summary']['harmonic']
        w = 2 * np.pi * np.array(h['freqs_hz'])
        wn = np.sqrt(k / m)
        if method == 'modal':
            ex = 100 / m / np.sqrt((wn ** 2 - w ** 2) ** 2 + (2 * 0.05 * wn * w) ** 2)
        else:                                            # hysteretic K(1 + 2iζ)
            ex = 100 / np.sqrt((k - m * w ** 2) ** 2 + (2 * 0.05 * k) ** 2)
        pr = np.array(h['probes'][0]['amplitude_mm'])[:, 2] * 1e-3
        e = np.abs(pr - ex).max() / ex.max()
        check(e < 1e-4, f'oscilador, método {method}: |H(ω)| vs exacta {e:.1e} (pico {ex.max() * 1e3:.4f} mm)')
    L, a = 0.4, 0.02
    bm = FEMMesh.generate_grid(np.linspace(0, L, 21), np.linspace(0, a, 3), np.linspace(0, a, 3), order=2)
    base = dict(f_start=0, f_end=2000, n_freq=81, damping={'alpha': 20.0, 'beta': 2e-6}, probes=[[L, a / 2, a / 2]])
    loads = [{'face_set': 'x1', 'force': [0, 0, -100.0]}]
    t = time.perf_counter()
    hm = solve(inline(bm, loads=loads, analysis={'type': 'harmonic', 'method': 'modal', 'n_modes': 20, **base}))
    tm = time.perf_counter() - t
    t = time.perf_counter()
    hd = solve(inline(bm, loads=loads, analysis={'type': 'harmonic', 'method': 'direct', **base}))
    td = time.perf_counter() - t
    a_m = np.array(hm['summary']['harmonic']['probes'][0]['magnitude_mm'])
    a_d = np.array(hd['summary']['harmonic']['probes'][0]['magnitude_mm'])
    e = np.abs(a_m - a_d).max() / a_d.max()
    check(e < 2e-3, f'viga 0–2000 Hz, Rayleigh: 20 modos + residuo estático vs directo {e:.1e} '
                    f'(modal {tm:.1f} s, directo {td:.1f} s)')
    st = solve(inline(bm, loads=loads))
    u_st = np.abs(np.asarray(st['displacement'])).max()
    hs = hm['dynamic']['displacement'][0]                # stored step 0 = 0 Hz
    e0 = np.abs(np.abs(np.asarray(hs)).max() / u_st - 1)
    check(e0 < 1e-9, f'ω → 0 = solución estática ({e0:.1e}, corrección de modo truncado)')
    pk = hm['summary']['harmonic']['peaks'][0]['f_hz']
    print(f'   pico principal {pk:.1f} Hz (barrido de 25 Hz)')


def transient():
    from app.design.services.fem.mesh import FEMMesh
    print('── 3. Transitorio ─────────────────────────────────────────────────────')
    errs = []
    for n in (50, 100, 200):
        spec, m, k = oscillator({})
        fn = np.sqrt(k / m) / (2 * np.pi)
        spec['analysis'] = {'type': 'transient', 't_end': 2 / fn, 'n_steps': n, 'damping': {'zeta': 0},
                            'probes': [[0.02, 0.01, 0.01]]}
        tr = solve(spec)['summary']['transient']
        tt = np.array(tr['curve']['t'])
        uz = np.array([p[2] for p in tr['probes'][0]['u_mm']]) * 1e-3
        ex = 100 / k * (1 - np.cos(2 * np.pi * fn * tt))
        errs.append(np.abs(uz - ex).max() / ex.max())
        daf = tr['dynamic_amplification']
    order = np.log2(errs[0] / errs[1]), np.log2(errs[1] / errs[2])
    check(min(order) > 1.9, f'escalón, Newmark: errores {", ".join(f"{e:.1e}" for e in errs)} → orden '
                            f'{order[0]:.2f} / {order[1]:.2f}')
    check(abs(daf - 2) < 1e-3, f'amplificación dinámica del escalón {daf:.5f} (teoría 2)')
    spec['analysis'] = {**spec['analysis'], 'scheme': 'hht', 'hht_alpha': -0.3, 'n_steps': 20, 't_end': 20 / fn}
    tr = solve(spec)['summary']['transient']
    u = np.array(tr['curve']['max_u_mm'])
    late = np.ptp(u[-5:]) / np.ptp(u[:5])
    check(late < 0.5, f'HHT α −0.3 con Δt = T/1: oscilación final / inicial {late:.2f} (amortigua las altas '
                      'frecuencias)')
    L, a = 0.4, 0.02
    bm = FEMMesh.generate_grid(np.linspace(0, L, 21), np.linspace(0, a, 3), np.linspace(0, a, 3), order=2)
    loads = [{'face_set': 'x1', 'force': [0, 0, -100.0]}]
    tr = solve(inline(bm, loads=loads, analysis={'type': 'transient', 't_end': 0.5, 'n_steps': 500,
                                                 'damping': {'zeta': 0.05}}))['summary']['transient']
    u_end = tr['curve']['max_u_mm'][-1]
    check(abs(u_end / tr['static_u_mm'] - 1) < 5e-3,
          f'viga con ζ 5 %: {u_end:.4f} mm al final vs estático {tr["static_u_mm"]:.4f} mm, pico '
          f'{tr["max_u_mm"]:.4f} mm (DAF {tr["dynamic_amplification"]:.3f})')


def read_freqs(dat):
    out, on = [], False
    for line in open(dat, errors='replace'):
        if 'E I G E N V A L U E   O U T P U T' in line:
            on = True
            continue
        if on and 'P A R T I C I P' in line:
            break
        f = line.split()
        if on and len(f) == 5 and f[0].isdigit():
            out.append(float(f[3]))
    return np.array(out)


def calculix(image):
    from app.design.services.fem import dynamics as dy
    from app.design.services.fem.export_deck import write_deck
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.fem.mesh import FEMMesh
    print('── 4. CalculiX *FREQUENCY ─────────────────────────────────────────────')
    bm = FEMMesh.generate_grid(np.linspace(0, .2, 11), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=2)
    cases = [('voladizo T10', inline(bm, analysis={'type': 'modal', 'n_modes': 8})),
             ('acoplamiento rígido + masa puntual', inline(
                 bm, couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid'}],
                 connectors=[{'kind': 'mass', 'a': 'tip', 'mass': 0.5, 'inertia': [0, 0, 0]}],
                 analysis={'type': 'modal', 'n_modes': 8}))]
    d = tempfile.mkdtemp(prefix='ccx_modal_')
    orig = dy.mass_matrix
    for i, (name, spec) in enumerate(cases):
        k = FEMKernel()
        mesh, _ = k._build_mesh(spec)
        f_exact = np.array(solve(spec)['summary']['modal']['frequencies_hz'])
        dy.mass_matrix = lambda m, rho, _o=orig: _o(m, rho, 'gauss4')
        try:
            f_g4 = np.array(solve(spec)['summary']['modal']['frequencies_hz'])
        finally:
            dy.mass_matrix = orig
        key = f'm{i}'
        open(os.path.join(d, key + '.inp'), 'w', encoding='utf-8', newline='\n').write(
            write_deck(mesh, spec, 'inp', name))
        p = subprocess.run(['docker', 'run', '--rm', '-v', f'{d}:/work', '-e', 'OMP_NUM_THREADS=1', image,
                            '/opt/conda/bin/ccx', '-i', key], capture_output=True, text=True,
                           env=dict(os.environ, MSYS_NO_PATHCONV='1'))
        fc = read_freqs(os.path.join(d, key + '.dat')) if p.returncode == 0 else np.array([])
        if len(fc) != len(f_exact):
            check(False, f'{name}: ccx exit {p.returncode}, {len(fc)} frecuencias')
            continue
        e4 = np.abs(fc / f_g4 - 1).max()
        ee = np.abs(fc / f_exact - 1)
        check(e4 < 2e-6, f'{name}: CalculiX vs kernel con la masa de 4 puntos {e4:.1e} (precisión impresa)')
        check(ee.max() < 5e-4, f'{name}: CalculiX vs kernel con masa exacta {ee[0]:.1e} (modo 1) … {ee.max():.1e} '
                               f'(modo {int(np.argmax(ee)) + 1}; subintegración de la masa C3D10 de CalculiX)')


def parse_pack(buf):
    n = struct.unpack('<I', buf[:4])[0]
    return json.loads(buf[4:4 + n])


def server(S):
    import requests
    print('── 5. Servidor (grafo → cola → /surface) ──────────────────────────────')
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    gid = requests.post(f'{G}/', json={'name': 'HITO 11.1 modal', 'tier': 1}).json()['id']
    try:
        add = lambda t, label, props: requests.post(f'{G}/{gid}/nodes', json={  # noqa: E731
            'node_type': t, 'label': label, 'properties': props}).json()['node_id']
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 400, 'width_mm': 20, 'height_mm': 20,
                                       'n_div': 20, 'element_order': 2})
        mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO})
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
        an = add('ANALYSIS', 'Modal', {'analysis_type': 'modal', 'n_modes': 6})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (an, geo, 'DEPENDS_ON')):
            requests.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k})
        p = requests.get(f'{V}/{gid}/preflight').json()
        check(p.get('analysis') == 'modal' and p.get('ready'), f'preflight: {p.get("physics_label")}')
        r = requests.post(f'{V}/{gid}/run', json={})
        run_id = r.json().get('run_id')
        t0 = time.perf_counter()
        st = 'queued'
        while time.perf_counter() - t0 < 300:
            st = requests.get(f'{V}/{run_id}/status').json().get('status')
            if st in ('done', 'failed', 'cancelled'):
                break
            time.sleep(1)
        check(st == 'done', f'run {str(run_id)[:8]}: {st} en {time.perf_counter() - t0:.1f} s')
        if st != 'done':
            return
        h1 = parse_pack(requests.get(f'{V}/{run_id}/surface').content)
        h3 = parse_pack(requests.get(f'{V}/{run_id}/surface', params={'step': 2}).content)
        dyn = h1.get('dynamic') or {}
        f = dyn.get('values') or []
        check(dyn.get('kind') == 'modes' and len(f) == 6 and h3['dynamic']['step'] == 2,
              f'pack con {len(f)} modos ({", ".join(f"{x:.1f}" for x in f)} Hz), ?step=2 → {h3["dynamic"]["step"]}')
        ref = 1.875104 ** 2 / (2 * np.pi) * np.sqrt(E * 0.02 ** 4 / 12 / (RHO * 0.02 ** 2 * 0.4 ** 4))
        check(abs(f[0] / ref - 1) < 5e-3, f'1.ª flexión {f[0]:.2f} Hz vs viga {ref:.2f} Hz')
    finally:
        requests.delete(f'{G}/{gid}', params={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--no-ccx', action='store_true')
    ap.add_argument('--image', default='caeviewer-ccx')
    a = ap.parse_args()
    t = time.perf_counter()
    modal()
    harmonic()
    transient()
    if not a.no_ccx:
        calculix(a.image)
    if a.server:
        server(a.server.rstrip('/'))
    print(f'{"HITO OK" if OK[0] else "HITO FALLA"} ({time.perf_counter() - t:.0f} s)')
    return 0 if OK[0] else 1


if __name__ == '__main__':
    sys.exit(main())
