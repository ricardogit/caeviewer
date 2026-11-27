"""Hito FASE 11.9 (reducción estructural y modelos conceptuales): pórticos de vigas Timoshenko y superelementos.

    python validate_frames.py [--server] [--server-only] [--keep]

1. Biblioteca de secciones: IPE 200 / 400, HEB 200 frente a las tablas (A, Iy, Iz, J).
2. Vigas: voladizo Timoshenko exacto (flecha con cortante, momento, σ de fibra), biapoyada con carga uniforme
   (5qL⁴/384EI + qL²/8GAs, qL²/8), rótula en un empotramiento = biapoyada, unión semirrígida (+ PL²/k).
3. Pórtico empotrado con carga horizontal frente al método de pendiente-deflexión (dintel con rigidez finita),
   equilibrio con peso propio, pórtico espacial con barras inclinadas (equilibrio de fuerzas y momentos).
4. Modal: voladizo frente a Euler–Bernoulli (tres modos), convergencia con las divisiones por barra.
5. Superelementos: Guyan de un bloque T10 = el modelo completo con acoplamientos rígidos (desplazamientos y campo
   recuperado, con gravedad interior), colocación girada en 3-D, Craig–Bampton modal frente al sólido completo según
   el número de modos, modelo conceptual (barra 50 × 50) frente al superelemento del sólido.
6. Kernel: pórtico con superelemento dos veces → la reducción se reutiliza (caché) y el resultado es idéntico.
7. Paso a sólido: volumen del STEP = A·L (tubos, perfil IPE con redondeos), pórtico fusionado en un sólido, mallable.
8. ``--server``: estudio del grafo (pórtico IPE + carga lineal + superelemento de otro estudio) por la cola = la
   solución local bit a bit; sección como parámetro de exploración; topología → 422; «paso a sólido» → nueva versión.
"""
import argparse
import os
import sys
import tempfile
import time

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from app.design.services.fem import frame as fr  # noqa: E402
from app.design.services.fem import superelement as se  # noqa: E402

E, NU, RHO = 210e9, 0.3, 7850.0
G = E / (2 * (1 + NU))
MAT = {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO}
EB = {'type': 'generic', 'A': 1e3, 'Iy': 1e-6, 'Iz': 1e-6, 'J': 1e-6, 'Asy': 1e6, 'Asz': 1e6}
FAILS = []


def check(ok, msg):
    print(('  OK   ' if ok else '  FAIL ') + msg)
    if not ok:
        FAILS.append(msg)


def rel(a, b):
    return float(abs(a / b - 1))


def beam(sec, L=2.0, **mb):
    return {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': L, 'y': 0, 'z': 0}],
            'members': [{'id': 'm', 'a': 'A', 'b': 'B', 'section': sec, **mb}]}


def section_1():
    print('── 1. Biblioteca de secciones ──')
    tab = {'IPE200': (28.5, 1943, 142.4, 6.98), 'IPE400': (84.5, 23130, 1318, 51.08), 'HEB200': (78.1, 5696, 2003, 59.28)}
    for name, t in tab.items():
        p = fr.section({'name': name})
        got = (p['A'] * 1e4, p['Iy'] * 1e8, p['Iz'] * 1e8, p['J'] * 1e8)
        errs = [rel(g, v) for g, v in zip(got, t)]
        check(max(errs[:3]) < 3e-3 and errs[3] < 1.5e-2,
              f'{name}: A {got[0]:.2f} cm² ({t[0]}), Iy {got[1]:.0f} ({t[1]}), Iz {got[2]:.1f} ({t[2]}), '
              f'J {got[3]:.2f} cm⁴ ({t[3]}) — máx. {max(errs[:3]):.1e} / J {errs[3]:.1e}')


def section_2():
    print('── 2. Vigas ──')
    sec = {'type': 'rect', 'b': 0.05, 'h': 0.1}
    p, L, P, q = fr.section(sec, NU), 2.0, 1e4, 5e3
    r = fr.solve(beam(sec), MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': [0, 0, -P]}])
    w = P * L ** 3 / (3 * E * p['Iy']) + P * L / (G * p['Asz'])
    _, _, _, V, _ = fr.surface(r['model'], r['U'], r['diagrams'])
    e1, e2, e3 = rel(-r['U'][8], w), rel(r['diagrams'][0]['My'][0], P * L), rel(V.max(), P * L * 0.05 / p['Iy'])
    check(max(e1, e2, e3) < 1e-10, f'voladizo: flecha {e1:.1e}, momento {e2:.1e}, σ de fibra {e3:.1e} (1 elemento)')
    ss = [{'frame_nodes': ['A'], 'dofs': [0, 1, 2, 3]}, {'frame_nodes': ['B'], 'dofs': [1, 2]}]
    r = fr.solve(beam(sec, n_div=2), MAT, ss, [{'line_load': [0, 0, -q]}])
    w = 5 * q * L ** 4 / (384 * E * p['Iy']) + q * L ** 2 / (8 * G * p['Asz'])
    e1, e2 = rel(-r['U'][14], w), rel(abs(r['diagrams'][0]['My'][-1]), q * L ** 2 / 8)
    h = fr.solve(beam(sec, n_div=2, release_a={'my': 0}), MAT,
                 [{'frame_nodes': ['A']}, {'frame_nodes': ['B'], 'dofs': [1, 2]}], [{'line_load': [0, 0, -q]}])
    e3, mh = rel(-h['U'][14], w), abs(h['diagrams'][0]['My'][0])
    check(max(e1, e2, e3) < 1e-10 and mh < 1e-6,
          f'biapoyada q: flecha {e1:.1e}, M centro {e2:.1e}; empotrada con rótula = biapoyada {e3:.1e}, '
          f'M en la rótula {mh:.1e} N·m')
    errs = []
    for k in (1e4, 1e5, 1e6, 1e7):
        s = fr.solve(beam({**EB, 'A': 1e-3}, release_a={'my': k}), MAT, [{'frame_nodes': ['A']}],
                     [{'frame_nodes': ['B'], 'force': [0, 0, -1e3]}])
        errs.append(rel(-s['U'][8], 1e3 * L ** 3 / (3 * E * 1e-6) + 1e3 * L ** 2 / k))
    check(max(errs) < 1e-9, f'unión semirrígida k = 1e4…1e7 N·m/rad: flecha = PL³/3EI + PL²/k, máx. {max(errs):.1e}')


def _slope_deflection(h, L, Ic, Ib, H):
    """Fixed-base portal, sway under H at the beam (antisymmetric: θB = θC = θ), axially rigid, no shear."""
    a, b = 2 * E * Ic / h, 2 * E * Ib / L
    # unknowns θ, ψ = Δ/h: joint B: a(2θ − 3ψ) + 3bθ = 0; shear: 2 [a(θ − 3ψ) + a(2θ − 3ψ)] / h = −H
    A = np.array([[2 * a + 3 * b, -3 * a], [6 * a / h, -12 * a / h]])
    th, psi = np.linalg.solve(A, [0.0, -H])
    return psi * h, abs(a * (th - 3 * psi))            # sway, base moment


def section_3():
    print('── 3. Pórticos ──')
    h, L, H = 3.0, 4.0, 1e4
    out = []
    for ratio in (0.1, 1.0, 10.0):
        col = {**EB, 'Iy': 1e-6, 'Iz': 1e-6}
        bm = {**EB, 'Iy': ratio * 1e-6, 'Iz': 1e-6}
        P = {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 0, 'y': 0, 'z': h},
                       {'id': 'C', 'x': L, 'y': 0, 'z': h}, {'id': 'D', 'x': L, 'y': 0, 'z': 0}],
             'members': [{'id': 'c1', 'a': 'A', 'b': 'B', 'section': col, 'orient': [1, 0, 0]},
                         {'id': 'b', 'a': 'B', 'b': 'C', 'section': bm},
                         {'id': 'c2', 'a': 'D', 'b': 'C', 'section': col, 'orient': [1, 0, 0]}]}
        r = fr.solve(P, MAT, [{'frame_nodes': ['A', 'D']}], [{'frame_nodes': ['B'], 'force': [H, 0, 0]}])
        d, mb = _slope_deflection(h, L, 1e-6, ratio * 1e-6, H)
        out.append((ratio, rel(r['U'][6], d), rel(abs(r['R'][4]), mb)))
    check(max(max(o[1], o[2]) for o in out) < 1e-6,
          'pórtico empotrado, carga horizontal, Ib/Ic = 0,1 / 1 / 10 vs pendiente-deflexión: '
          + ', '.join(f'Δ {o[1]:.1e} M_base {o[2]:.1e}' for o in out))
    sec = {'name': 'IPE200'}
    P = {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 0, 'y': 0, 'z': h},
                   {'id': 'C', 'x': L, 'y': 0, 'z': h}, {'id': 'D', 'x': L, 'y': 0, 'z': 0}],
         'members': [{'id': 'c1', 'a': 'A', 'b': 'B', 'section': sec, 'orient': [1, 0, 0]},
                     {'id': 'b', 'a': 'B', 'b': 'C', 'section': sec},
                     {'id': 'c2', 'a': 'D', 'b': 'C', 'section': sec, 'orient': [1, 0, 0]}], 'n_div': 4}
    g = fr.solve(P, MAT, [{'frame_nodes': ['A', 'D']}], [{'gravity': [0, 0, -9.81]}, {'line_load': [0, 0, -1e4],
                                                                                         'members': ['b']}])
    W = RHO * 9.81 * fr.section(sec)['A'] * (2 * h + L) + 1e4 * L
    check(rel(g['R'][2::6].sum(), W) < 1e-12, f'peso propio IPE 200 + 10 kN/m: reacción vertical {g["R"][2::6].sum():.2f}'
                                              f' N = {W:.2f} N ({rel(g["R"][2::6].sum(), W):.1e})')
    # space frame: tripod with inclined legs, force + moment at the apex
    X = {'T': [0, 0, 2.0], 'a': [1.2, 0, 0], 'b': [-0.6, 1.0, 0], 'c': [-0.6, -1.0, 0]}
    S = {'nodes': [{'id': k, 'x': v[0], 'y': v[1], 'z': v[2]} for k, v in X.items()],
         'members': [{'id': k, 'a': k, 'b': 'T', 'section': {'type': 'chs', 'd': 0.06, 't': 0.004}, 'roll': 17 * i}
                     for i, k in enumerate('abc')], 'n_div': 3}
    F, M = np.array([3e3, -2e3, -5e3]), np.array([400.0, -250.0, 900.0])
    r = fr.solve(S, MAT, [{'frame_nodes': ['a', 'b', 'c']}],
                 [{'frame_nodes': ['T'], 'force': F.tolist(), 'moment': M.tolist()}])
    m = r['model']
    R6 = r['R'][:6 * m.N].reshape(-1, 6)
    Rf = R6[:, :3].sum(0)
    Rm = sum(np.cross(m.X[i], R6[i, :3]) + R6[i, 3:] for i in range(m.N)) + np.cross(m.X[m.index['T']], F) + M
    check(np.linalg.norm(Rf + F) < 1e-8 * np.linalg.norm(F) and np.linalg.norm(Rm) < 1e-8 * np.linalg.norm(M),
          f'trípode espacial con barras inclinadas y giro de sección: ΣF {np.linalg.norm(Rf + F):.1e} N, '
          f'ΣM {np.linalg.norm(Rm):.1e} N·m')


def section_4():
    print('── 4. Modal ──')
    sec = {**EB, 'A': 1e-3, 'Iz': 1e-6}
    L, lam_n = 2.0, [1.87510407, 4.69409113, 7.85475744]
    fe = [b ** 2 / (2 * np.pi) * np.sqrt(E * 1e-6 / (RHO * 1e-3 * L ** 4)) for b in lam_n]
    rows = []
    for nd in (2, 5, 20):
        _, lam, _, _ = fr.modal(beam(sec, n_div=nd), MAT, [{'frame_nodes': ['A']}], 10)
        f = np.sqrt(lam) / (2 * np.pi)                # pairs of equal bending modes (Iy = Iz), torsion between
        rows.append((nd, [rel(f[np.argmin(np.abs(f - b))], b) for b in fe]))
    order = np.log(rows[1][1][2] / rows[2][1][2]) / np.log(4)
    check(max(rows[-1][1]) < 1e-4 and rows[0][1][2] > rows[1][1][2] > rows[2][1][2] and order > 3.5,
          'voladizo Euler–Bernoulli, 3 modos: ' + '; '.join(f'n {nd}: ' + ' / '.join(f'{e:.1e}' for e in es)
                                                         for nd, es in rows) + f' (orden {order:.2f})')


def _block(n=6):
    from app.design.services.fem.constitutive import build_material
    from app.design.services.fem.mesh import FEMMesh
    mesh = FEMMesh.generate_cantilever(length=0.5, width=0.05, height=0.05, n_along_length=n, order=2)
    return mesh, build_material(MAT).get_D_matrix()


def _full(extra, n=6):
    from app.design.services.fem.kernel import FEMKernel
    spec = {'mesh_source': 'cantilever', 'tier': 1, 'material': MAT,
            'mesh_params': {'length': 0.5, 'width': 0.05, 'height': 0.05, 'n_along_length': n, 'order': 2},
            'couplings': [{'ref': 'a', 'face_set': 'fixed', 'kind': 'rigid'},
                          {'ref': 'b', 'face_set': 'tip', 'kind': 'rigid'}],
            'bcs': [{'reference': 'a', 'dofs': [0, 1, 2, 3, 4, 5]}], **extra}
    return FEMKernel().solve_sync(spec)


def _se_frame(r, pts, modal=False, R=None, Fb=None):
    pa, pb = pts
    return {'nodes': [{'id': 'A', 'x': pa[0], 'y': pa[1], 'z': pa[2]}, {'id': 'B', 'x': pb[0], 'y': pb[1], 'z': pb[2]}],
            'members': [], 'superelements': [{'nodes': ['A', 'B'], **se.place(r, np.eye(3) if R is None else R, modal,
                                                                             Fb)}]}


def section_5():
    print('── 5. Superelementos ──')
    mesh, D = _block(10)
    t0 = time.perf_counter()
    r = se.reduce(mesh, D, RHO, [{'face_set': 'fixed'}, {'face_set': 'tip'}])
    tg = time.perf_counter() - t0
    full = _full({'loads': [{'reference': 'b', 'force': [200.0, 300.0, -1e3]}, {'gravity': [0, 0, -9.81]}]}, 10)
    ub = np.asarray(full['summary']['connections']['couplings'][1]['displacement_m'])
    Fb, ui0 = se.interior_load(r, mesh, [{'gravity': [0, 0, -9.81], 'density': RHO}])
    s = fr.solve(_se_frame(r, r['points'], Fb=Fb), MAT, [{'frame_nodes': ['A']}],
                 [{'frame_nodes': ['B'], 'force': [200.0, 300.0, -1e3]}])
    u = se.recover(r, s['U'][:12], None, ui0)
    uf = np.asarray(full['displacement'])
    e1 = float(np.linalg.norm(s['U'][6:9] - ub) / np.linalg.norm(ub))
    e2 = float(np.abs(u - uf).max() / np.abs(uf).max())
    check(e1 < 1e-9 and e2 < 1e-9, f'Guyan (bloque T10, {mesh.n_nodes} nodos → 12 GDL, {tg:.2f} s) = modelo completo: '
                                   f'interfaz {e1:.1e}, campo recuperado con gravedad interior {e2:.1e}')
    c, s_ = np.cos(0.6), np.sin(0.6)
    Rq = np.array([[1, 0, 0], [0, c, -s_], [0, s_, c]]) @ np.array([[c, -s_, 0], [s_, c, 0], [0, 0, 1.0]])
    pa, pb = r['points']
    Q = np.array([Rq @ pa + [1, 2, 3], Rq @ pb + [1, 2, 3]])
    R, _, res = se.rigid_fit(np.array([pa, pb]), Q, 1e-9, roll_deg=np.degrees(0.6))   # Rq = Rz Rx: roll 0.6 rad
    f = np.array([200.0, 300.0, -1e3])
    s1 = fr.solve(_se_frame(r, Q, R=R), MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': (Rq @ f).tolist()}])
    s0 = fr.solve(_se_frame(r, r['points']), MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': f.tolist()}])
    e3 = float(np.linalg.norm(s1['U'][6:9] - Rq @ s0['U'][6:9]) / np.linalg.norm(s0['U'][6:9]))
    R0, _, _ = se.rigid_fit(np.array([pa, pb]), Q, 1e-9)
    check(e3 < 1e-9 and res < 1e-12 and np.abs(R - Rq).max() < 1e-12 and np.abs(R0 - Rq).max() > 0.1,
          f'colocación girada en 3-D con dos interfaces + giro alrededor de su eje (ajuste {res:.0e} m): u = R u₀, '
          f'{e3:.1e} (sin el giro la rotación mínima es otra: |R − Rq| {np.abs(R0 - Rq).max():.2f})')
    fullm = _full({'loads': [], 'analysis': {'type': 'modal', 'n_modes': 6}}, 10)
    ff = np.array(fullm['summary']['modal']['frequencies_hz'])
    rows = []
    for nm in (0, 4, 12, 30):
        rc = se.reduce(mesh, D, RHO, [{'face_set': 'fixed'}, {'face_set': 'tip'}], n_modes=nm) if nm else None
        if rc is None:                                 # Guyan mass: CB with no fixed-interface modes
            rc = se.reduce(mesh, D, RHO, [{'face_set': 'fixed'}, {'face_set': 'tip'}], n_modes=1)
            rc = {**rc, 'K_cb': rc['K_cb'][:12, :12], 'M_cb': rc['M_cb'][:12, :12], 'n_modal': np.array(0)}
            Fm = _se_frame(rc, rc['points'])
            Fm['superelements'][0].update({'K': rc['K_cb'], 'M': rc['M_cb'], 'n_modal': 0})
        else:
            Fm = _se_frame(rc, rc['points'], modal=True)
        _, lam, _, _ = fr.modal(Fm, MAT, [{'frame_nodes': ['A']}], 6)
        k = min(len(lam), 6)
        rows.append((nm, np.abs(np.sqrt(lam[:k]) / (2 * np.pi) / ff[:k] - 1)))
    check(rows[3][1].max() < 1e-3 and rows[0][1].max() > rows[1][1].max() > rows[2][1].max() > rows[3][1].max(),
          'Craig–Bampton modal vs sólido completo (6 primeras frecuencias, error máx.): '
          + ', '.join(f'{nm} modos {e.max():.1e}' for nm, e in rows))
    # concept vs solid: the T10 beam as a superelement vs a 50 × 50 Timoshenko member
    s_c = fr.solve(beam({'type': 'rect', 'b': 0.05, 'h': 0.05}, L=0.5), MAT, [{'frame_nodes': ['A']}],
                   [{'frame_nodes': ['B'], 'force': [0, 0, -1e3]}])
    s_s = fr.solve(_se_frame(r, r['points']), MAT, [{'frame_nodes': ['A']}], [{'frame_nodes': ['B'], 'force': [0, 0, -1e3]}])
    e4 = rel(s_c['U'][8], s_s['U'][8])
    check(e4 < 0.02, f'modelo conceptual (barra Timoshenko 50 × 50, L/h 10) vs superelemento del sólido T10 con caras '
                     f'rígidas: flecha {s_c["U"][8] * 1e3:.4f} vs {s_s["U"][8] * 1e3:.4f} mm ({e4 * 100:.2f} %)')


def section_6():
    print('── 6. Kernel: superelemento con caché ──')
    import shutil
    from app.design.services.fem import frame_run
    from app.design.services.fem.kernel import FEMKernel
    comp = {'mesh_source': 'cantilever', 'material': MAT,
            'mesh_params': {'length': 0.5, 'width': 0.05, 'height': 0.05, 'n_along_length': 8, 'order': 2}}
    spec = {'mesh_source': 'frame', 'tier': 1, 'material': MAT,
            'frame': {'nodes': [{'id': 'A', 'x': 0, 'y': 0.025, 'z': -2.0}, {'id': 'B', 'x': 0, 'y': 0.025, 'z': 0.025},
                                {'id': 'C', 'x': 0.5, 'y': 0.025, 'z': 0.025}],
                      'members': [{'id': 'col', 'a': 'A', 'b': 'B', 'section': {'type': 'chs', 'd': 0.1, 't': 0.006}}],
                      'n_div': 4},
            'superelements': [{'label': 'brazo', 'component': comp,
                               'interfaces': [{'face_set': 'fixed', 'frame_node': 'B'}, {'face_set': 'tip', 'frame_node': 'C'}]}],
            'bcs': [{'frame_nodes': ['A']}], 'loads': [{'frame_nodes': ['C'], 'force': [0, 0, -2e3]}, {'gravity': [0, 0, -9.81]}]}
    cache = frame_run._cache_dir()
    key = frame_run._component_key(comp, spec['superelements'][0]['interfaces'], 0)
    if (cache / f'{key}.npz').exists():
        os.unlink(cache / f'{key}.npz')
    t0 = time.perf_counter()
    a = FEMKernel().solve_sync(spec)
    t1 = time.perf_counter()
    b = FEMKernel().solve_sync(spec)
    t2 = time.perf_counter()
    sa, sb = a['summary']['frame']['superelements'][0], b['summary']['frame']['superelements'][0]
    W = RHO * 9.81 * (fr.section({'type': 'chs', 'd': 0.1, 't': 0.006})['A'] * 2.025 + 0.5 * 0.05 * 0.05) + 2e3
    Rz = a['summary']['frame']['reaction_N'][2]
    check(not sa['cache_hit'] and sb['cache_hit'] and a['summary']['result_hash'] == b['summary']['result_hash']
          and rel(Rz, W) < 1e-9 and a['summary']['equilibrium_error'] < 1e-9,
          f'reducción nueva {t1 - t0:.2f} s → reutilizada {t2 - t1:.2f} s, resultado idéntico; reacción {Rz:.2f} N = peso + '
          f'carga {W:.2f} N; superficie {len(a["surface_triangles"])} triángulos')
    del shutil


def section_7():
    print('── 7. Paso a sólido ──')
    from app.design.services.fem.frame_solid import build
    import gmsh
    L = (4 + 0.25 + 1) ** 0.5
    errs = []
    for sec in ({'type': 'chs', 'd': 0.1, 't': 0.005}, {'type': 'rhs', 'b': 0.1, 'h': 0.15, 't': 0.006},
                {'type': 'circle', 'd': 0.05}, {'name': 'IPE200'}):
        F = {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 2, 'y': 0.5, 'z': 1}],
             'members': [{'id': 'm', 'a': 'A', 'b': 'B', 'section': sec}]}
        errs.append(rel(build(F)['volume_m3'], fr.section(sec)['A'] * L))
    check(max(errs[:3]) < 1e-9 and errs[3] < 2e-3, 'volumen del sólido vs A·L: tubo circular / rectangular / redondo '
                                                    + ' / '.join(f'{e:.0e}' for e in errs[:3])
                                                    + f', IPE 200 (redondeos en 8 tramos) {errs[3]:.1e}')
    sec = {'name': 'HEB200'}
    P = {'nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 0, 'y': 0, 'z': 3}, {'id': 'C', 'x': 4, 'y': 0, 'z': 3},
                   {'id': 'D', 'x': 4, 'y': 0, 'z': 0}],
         'members': [{'id': 'c1', 'a': 'A', 'b': 'B', 'section': sec, 'orient': [1, 0, 0]},
                     {'id': 'b', 'a': 'B', 'b': 'C', 'section': sec},
                     {'id': 'c2', 'a': 'D', 'b': 'C', 'section': sec, 'orient': [1, 0, 0]}]}
    path = os.path.join(tempfile.mkdtemp(), 'portico.step')
    rep = build(P, None, path)
    from app.geometry.step_check import step_problem
    gmsh.initialize(['-noenv'])
    gmsh.option.setNumber('General.Terminal', 0)
    try:
        gmsh.open(path)
        gmsh.option.setNumber('Mesh.MeshSizeMax', 40.0)
        gmsh.model.mesh.generate(3)
        _, tags, _ = gmsh.model.mesh.getElements(3)
        n_tets = sum(len(t) for t in tags)
    finally:
        gmsh.finalize()
    A = fr.section(sec)['A']
    check(rep['n_solids'] == 1 and step_problem(path) is None and n_tets > 1000 and A * 10 < rep['volume_m3'] < A * 10.4,
          f'pórtico HEB 200 fusionado: {rep["n_solids"]} sólido, volumen {rep["volume_m3"] * 1e3:.3f} dm³ (ΣA·L '
          f'{A * 10 * 1e3:.3f} + nudos), STEP {os.path.getsize(path) // 1024} kB válido, mallado con Gmsh {n_tets:,} tetraedros')


def section_8(keep):
    print('── 8. Estudio del grafo por la cola (app en proceso + worker) ──')
    import logging
    from app import create_app
    from app.extensions import db
    app = create_app()
    with app.app_context():
        db.engine.echo = False
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    c = app.test_client()
    G, V = '/api/design/graph', '/api/design/solver'
    comp = c.post(f'{G}/', json={'name': 'HITO 11.9 componente', 'tier': 1}).get_json()['id']
    gid = c.post(f'{G}/', json={'name': 'HITO 11.9 pórtico', 'tier': 1}).get_json()['id']
    made = [gid, comp]

    def wait_job(job):
        t0 = time.time()
        while time.time() - t0 < 180:
            j = c.get(f'/api/jobs/{job}').get_json() or {}
            if j.get('status') in ('done', 'failed', 'cancelled'):
                return j
            time.sleep(0.5)
        return {}
    try:
        def node(g, t, label, props):
            r = c.post(f'{G}/{g}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        node(comp, 'GEOMETRY', 'ménsula', {'shape': 'beam', 'length_mm': 500, 'width_mm': 50, 'height_mm': 50,
                                            'n_div': 8, 'element_order': 2})
        node(comp, 'MATERIAL', 'acero', {'E': E, 'nu': NU, 'rho': RHO})
        geo = node(gid, 'GEOMETRY', 'pórtico', {
            'shape': 'frame', 'n_div': 4,
            'frame_nodes': [{'id': 'A', 'x': 0, 'y': 0, 'z': 0}, {'id': 'B', 'x': 0, 'y': 0, 'z': 3000},
                            {'id': 'C', 'x': 4000, 'y': 0, 'z': 3000}, {'id': 'D', 'x': 4000, 'y': 0, 'z': 0},
                            {'id': 'E', 'x': 4500, 'y': 0, 'z': 3000}],
            'frame_sections': [{'id': 'S1', 'type': 'catalog', 'name': 'IPE200'},
                               {'id': 'S2', 'type': 'rhs', 'b': 100, 'h': 150, 't': 6}],
            'frame_members': [{'id': 'c1', 'a': 'A', 'b': 'B', 'section': 'S2'},
                              {'id': 'v', 'a': 'B', 'b': 'C', 'section': 'S1', 'end_a': 'semi_rigid', 'k_a': 2000},
                              {'id': 'c2', 'a': 'D', 'b': 'C', 'section': 'S2'}],
            'frame_superelements': [{'label': 'ménsula', 'graph_id': comp, 'interfaces': [
                {'frame_node': 'C', 'face_set': 'fixed'}, {'frame_node': 'E', 'face_set': 'tip'}]}]})
        node(gid, 'MATERIAL', 'S275', {'E': E, 'nu': NU, 'rho': RHO, 'yield_strength': 275e6})
        node(gid, 'BC', 'bases', {'bc_type': 'fixed', 'frame_nodes': ['A', 'D']})
        node(gid, 'LOAD', 'viento', {'load_type': 'force', 'magnitude': 5, 'unit': 'kN', 'dir_x': 1, 'dir_y': 0,
                                      'dir_z': 0, 'frame_nodes': ['B']})
        node(gid, 'LOAD', 'cubierta', {'load_type': 'line_load', 'magnitude': 8, 'unit': 'kN/m', 'dir_x': 0, 'dir_y': 0,
                                        'dir_z': -1, 'members': ['v']})
        node(gid, 'LOAD', 'punta', {'load_type': 'force', 'magnitude': 2, 'unit': 'kN', 'dir_x': 0, 'dir_y': 0,
                                     'dir_z': -1, 'frame_nodes': ['E']})
        node(gid, 'LOAD', 'peso', {'load_type': 'gravity', 'magnitude': 9.81, 'dir_x': 0, 'dir_y': 0, 'dir_z': -1})
        bad = c.post(f'{G}/{gid}/nodes', json={'node_type': 'LOAD', 'label': 'mal',
                                                'properties': {'load_type': 'line_load', 'unit': 'kN/km'}})
        pf = c.get(f'{V}/{gid}/preflight').get_json()
        r = c.post(f'{V}/{gid}/run', json={})
        run_id = (r.get_json() or {}).get('run_id')
        t0 = time.time()
        st = {}
        while run_id and time.time() - t0 < 180:
            st = c.get(f'{V}/{run_id}/status').get_json()
            if st.get('status') in ('done', 'failed', 'error'):
                break
            time.sleep(0.5)
        local = None
        if st.get('status') == 'done':
            from app.design.services.fem.kernel import FEMKernel
            from app.design.services.graph_to_solver_spec import graph_to_solver_spec
            with app.app_context():
                spec = graph_to_solver_spec(gid)
            local = FEMKernel().solve_sync(spec)['summary']
        fs = (local or {}).get('frame') or {}
        check(r.status_code in (200, 201, 202) and st.get('status') == 'done' and local is not None and pf.get('ready')
              and local['result_hash'] == st.get('result_hash') and bad.status_code == 422,
              f"preflight listo {pf.get('ready')}, run {st.get('status')} = solución local bit a bit "
              f"{bool(local) and local['result_hash'] == st.get('result_hash')} (|u|máx "
              f"{local and local['max_displacement_mm']:.2f} mm, aprovechamiento {fs.get('max_utilisation', 0) * 100:.1f} %, "
              f"superelemento {len(fs.get('superelements') or [])}); unidad inválida → {bad.status_code}")
        surf = c.get(f'{V}/{run_id}/surface')
        setup = c.get(f'/api/design/explore/{gid}/setup').get_json() or {}
        ids = [p.get('id', '') for p in setup.get('candidates') or setup.get('parameters') or []]
        top = c.post(f'/api/design/topology/{gid}/run-simp', json={})
        cat = c.get('/api/design/frame/sections').get_json()
        check(surf.status_code == 200 and len(surf.data) > 1000 and any(i.endswith(':frame_sections.1.h') for i in ids)
              and top.status_code == 422 and len(cat['catalog']) == len(fr.CATALOG),
              f'paquete de superficie {len(surf.data):,} bytes; canto del tubo como parámetro de exploración '
              f"{any(i.endswith(':frame_sections.1.h') for i in ids)}; topología → {top.status_code} "
              f"({(top.get_json() or {}).get('kind')}); catálogo {len(cat['catalog'])} perfiles")
        ts = c.post(f'/api/design/frame/{gid}/to-solid', json={'mesh_size_mm': 25})
        j = wait_job((ts.get_json() or {}).get('job_id')) if ts.status_code == 202 else {}
        res = j.get('result') or {}
        if res.get('graph_id'):
            made.append(res['graph_id'])
        ok_v = False
        if res.get('graph_id'):
            nodes = c.get(f"{G}/{res['graph_id']}").get_json().get('nodes') or []
            gp = next((n['data'].get('properties') or {} for n in nodes if n['data'].get('node_type') == 'GEOMETRY'), {})
            ok_v = gp.get('geometry_id') == res.get('geometry_id') and 'frame_origin' in gp and gp.get('mesh_size_mm') == 25
        geo_row = c.get(f"/api/geometry/{res.get('geometry_id')}").get_json() if res.get('geometry_id') else {}
        check(ts.status_code == 202 and j.get('status') == 'done' and ok_v,
              f"paso a sólido → trabajo {j.get('status')}, nueva versión v{res.get('version')} con la geometría CAD "
              f"{ok_v} (volumen {res.get('volume_m3', 0) * 1e3:.2f} dm³; importación OCC {geo_row.get('status')})")
        del geo
    finally:
        if not keep:
            for g in made:
                c.delete(f'{G}/{g}', query_string={'cascade': 1})


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--server', action='store_true')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    if not a.server_only:
        section_1()
        section_2()
        section_3()
        section_4()
        section_5()
        section_6()
        section_7()
    if a.server or a.server_only:
        section_8(a.keep)
    print(f'\n{"HITO OK" if not FAILS else f"{len(FAILS)} FALLO(S)"} ({time.perf_counter() - t0:.0f} s)')
    sys.exit(1 if FAILS else 0)


if __name__ == '__main__':
    main()
