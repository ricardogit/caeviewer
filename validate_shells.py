"""Hito FASE 11.7 (láminas): elemento MITC3 plano, 6 GDL por nodo (fem/shell.py).

    python validate_shells.py [--quick] [--server] [--keep]

1. Patch tests en una malla distorsionada: membrana (tracción uniforme → σ constante) y flexión pura (momento
   uniforme → curvatura constante con su anticlástica −ν κ): exactos.
2. Placa de Kirchhoff cuadrada con presión uniforme, apoyada y empotrada: flecha central frente a Timoshenko
   (0,004062 / 0,001265 qa⁴/D), orden de convergencia, sin bloqueo por cortante (a/t = 100 … 10 000 igual).
3. Cubierta de Scordelis–Lo (MacNeal–Harder): flecha en el centro del borde libre frente a 0,3024.
4. Cilindro pellizcado con diafragmas (MacNeal–Harder): flecha bajo la carga frente a 1,8248e-5.
5. Espesor como parámetro: flecha ∝ t⁻³ en placa delgada, masa = ρ A t.
6. ``--server``: estudio del grafo (GEOMETRY ``shell_cylinder``, apoyos de lámina, gravedad) por la cola de trabajos
   (worker en marcha) = la solución local; el espesor aparece como parámetro de exploración; topología → 422.
7. Superficie media de piezas CAD (Gmsh OCC): placa 200 × 40 × 4 mm en voladizo (espesor medido) frente a la pieza
   mallada en T10; tubo Ø100 × 3 con presión interior frente a la membrana (σθ = pR/t, u = pR²(1 − ν²)/(E t)).
8. Acoplamiento lámina–sólido: patch test de la interfaz (tracción uniforme exacta); ensamblaje CAD bloque (T10) +
   chapa (lámina de su superficie media) con interfaz automática frente a todo sólido T10.
9. MITC6 (6 nodos, curvo): modos rígidos, patch tests en malla distorsionada, placa de Kirchhoff, Scordelis–Lo y
   cilindro pellizcado frente a MITC3 con el mismo número de nodos.
10. Uniones entre paredes de la superficie media: viga en T (chapa por abajo + un lado del nervio → atado; chapa por
   arriba → hueco bajo el nervio cerrado y fusionado) y angular en L (caras exteriores → recorte, interiores →
   prolongación) en voladizo frente a la pieza en T10 (flecha conjugada de la carga: Σ F·u / P).
"""
import argparse
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from app.design.services.fem import shell as sh  # noqa: E402

FAILS = []
ISO = {'E': 2.1e11, 'nu': 0.3}


def check(ok, msg):
    print(('  ✓ ' if ok else '  ✗ ') + msg)
    if not ok:
        FAILS.append(msg)


def distorted_plate(L, B, n, amp, seed=1):
    X, T, ns = sh.plate(L, B, n, n)
    inner = np.setdiff1d(np.arange(len(X)), np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']]))
    X[inner, :2] += np.random.default_rng(seed).uniform(-amp, amp, (len(inner), 2)) * [L / n, B / n]
    return X, T, ns


def to_global(X, T, V):
    """In-plane tensors (xx, yy, xy) of each element from its own frame (e1 = first edge) to the plate's x, y."""
    R, _, _ = sh.frames(X, T)
    c, s = R[:, 0, 0], R[:, 0, 1]
    xx, yy, xy = V[:, 0], V[:, 1], V[:, 2]
    return np.column_stack([c * c * xx + s * s * yy - 2 * c * s * xy, s * s * xx + c * c * yy + 2 * c * s * xy,
                            c * s * (xx - yy) + (c * c - s * s) * xy])


def corner(ns, a, b):
    return np.intersect1d(ns[a], ns[b])


def section_1():
    print('── 1. Patch tests (malla distorsionada ±30 % del elemento) ──')
    L, B, t, P = 2.0, 1.0, 0.01, 1000.0
    X, T, ns = distorted_plate(L, B, 8, 0.3)
    ns['c00'] = corner(ns, 'x0', 'y0')
    r = sh.solve(X, T, t, ISO, [{'node_set': 'x0', 'dofs': [0]}, {'node_set': 'c00', 'dofs': [1]},
                                {'node_set': 'all', 'dofs': [2, 3, 4]}],
                 [{'node_set': 'x1', 'force': [P, 0, 0]}], ns)
    N = to_global(X, T, r['N'])
    s0 = P / (B * t)
    err_m = max(np.abs(N[:, 0] / t / s0 - 1).max(), np.abs(N[:, 1:]).max() / (s0 * t))
    eps = s0 / ISO['E']
    err_u = np.abs(r['u6'][:, 0] - eps * X[:, 0]).max() / (eps * L)
    check(err_m < 1e-10 and err_u < 1e-10, f'membrana: σxx = P/(B t) en todos los elementos {err_m:.1e}, u lineal {err_u:.1e}')

    m = 50.0                                                     # moment per unit length [N·m/m] about +y on x1
    ns['c0B'] = corner(ns, 'x0', 'y1')
    ns['cL0'] = corner(ns, 'x1', 'y0')
    r = sh.solve(X, T, t, ISO, [{'node_set': 'c00', 'dofs': [0, 1, 2]}, {'node_set': 'c0B', 'dofs': [0, 2]},
                                {'node_set': 'cL0', 'dofs': [2]}],
                 [{'node_set': 'x1', 'moment': [0, m * B, 0]}, {'node_set': 'x0', 'moment': [0, -m * B, 0]}], ns)
    k = 12 * m / (ISO['E'] * t ** 3)                             # free sides: M_y = 0 → κx = m/(E t³/12), κy = −ν κx
    M = to_global(X, T, r['M'])
    err_M = max(np.abs(M[:, 0] / m - 1).max(), np.abs(M[:, 1:]).max() / m)
    th = r['u6']
    err_k = max(np.abs((th[:, 4] - th[ns['c00'][0], 4]) - k * X[:, 0]).max(),
                np.abs((-th[:, 3] + th[ns['c00'][0], 3]) + ISO['nu'] * k * X[:, 1]).max()) / (k * L)
    check(err_M < 1e-9 and err_k < 1e-9, f'flexión pura: M = m en todos los elementos {err_M:.1e}, curvaturas κx y '
                                         f'anticlástica −ν κx exactas {err_k:.1e}')


def plate_center(n, t, clamped, q=1.0, E=1e7, nu=0.3):
    X, T, ns = sh.plate(1.0, 1.0, n, n)
    ns['edge'] = np.unique(np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']]))
    bcs = [{'node_set': 'edge', 'dofs': [0, 1, 2, 3, 4, 5]}] if clamped else \
        [{'node_set': 'edge', 'dofs': [2]}, {'node_set': 'x0', 'dofs': [0, 1]}, {'node_set': 'y0', 'dofs': [0, 1]}]
    r = sh.solve(X, T, t, {'E': E, 'nu': nu}, bcs, [{'pressure': q}], ns)
    D = E * t ** 3 / (12 * (1 - nu ** 2))
    return -r['u6'][ns['center'][0], 2] * D / q


def section_2(quick):
    print('── 2. Placa de Kirchhoff (cuadrada, presión uniforme, a/t = 1000) ──')
    ns_ = (8, 16, 32) if quick else (8, 16, 32, 64)
    for clamped, ref, name in ((False, 0.00406235, 'apoyada'), (True, 0.00126532, 'empotrada')):
        vals = [plate_center(n, 1e-3, clamped) for n in ns_]
        errs = [abs(v / ref - 1) for v in vals]
        order = np.log2(errs[-2] / errs[-1])
        print('     ' + name + ': ' + ' · '.join(f'n {n} {v / ref - 1:+.2%}' for n, v in zip(ns_, vals)))
        check(errs[-1] < (0.015 if quick else 0.003) and order > 1.7,
              f'{name}: n {ns_[-1]} {vals[-1] / ref - 1:+.3%} vs Timoshenko, orden {order:.2f}')
    vt = [plate_center(16, t, False) for t in (1e-2, 1e-3, 1e-4)]
    spread = max(vt) / min(vt) - 1
    check(spread < 0.02, f'sin bloqueo: a/t 100 / 1000 / 10 000 → {" / ".join(f"{v:.6f}" for v in vt)} '
                         f'(dispersión {spread:.2%}; a/t 100 incluye el cortante de Mindlin)')


def scordelis(n):
    X, T, ns = sh.cylinder(25.0, 25.0, 0, np.radians(40), n, n)
    bcs = [{'node_set': 'y0', 'dofs': [0, 2]}, {'node_set': 'y1', 'dofs': [1, 3, 5]},
           {'node_set': 'phi0', 'dofs': [0, 4, 5]}]
    r = sh.solve(X, T, 0.25, {'E': 4.32e8, 'nu': 0.0}, bcs, [{'body_force': [0, 0, -90 / 0.25]}], ns)
    return r['u6'][np.intersect1d(ns['y1'], ns['phi1'])[0], 2]


def section_3(quick):
    print('── 3. Cubierta de Scordelis–Lo (cuarto de modelo, R 25, L 50, 40°, t 0,25, peso 90/área) ──')
    ref = -0.3024
    ns_ = (4, 8, 16) if quick else (4, 8, 16, 32)
    vals = [scordelis(n) for n in ns_]
    print('     ' + ' · '.join(f'n {n} {v / ref:.4f}' for n, v in zip(ns_, vals)))
    check(abs(vals[-1] / ref - 1) < (0.05 if quick else 0.012) and all(np.diff(np.abs(vals)) > 0),
          f'n {ns_[-1]}: uz {vals[-1]:.4f} vs {ref} ({vals[-1] / ref:.4f}), convergencia monótona')


def pinched(n):
    X, T, ns = sh.cylinder(300.0, 300.0, 0, np.pi / 2, n, n)
    ns['load'] = np.intersect1d(ns['y1'], ns['phi0'])
    bcs = [{'node_set': 'y0', 'dofs': [0, 2]}, {'node_set': 'y1', 'dofs': [1, 3, 5]},
           {'node_set': 'phi0', 'dofs': [0, 4, 5]}, {'node_set': 'phi1', 'dofs': [2, 3, 4]}]
    r = sh.solve(X, T, 3.0, {'E': 3e6, 'nu': 0.3}, bcs, [{'node_set': 'load', 'force': [0, 0, -0.25]}], ns)
    return r['u6'][ns['load'][0], 2]


def section_4(quick):
    print('── 4. Cilindro pellizcado con diafragmas (octante, R 300, L 600, t 3, P = 1) ──')
    ref = -1.8248e-5
    ns_ = (8, 16, 32) if quick else (8, 16, 32, 64)
    t0 = time.perf_counter()
    vals = [pinched(n) for n in ns_]
    print('     ' + ' · '.join(f'n {n} {v / ref:.4f}' for n, v in zip(ns_, vals)) + f' ({time.perf_counter() - t0:.1f} s)')
    check(abs(vals[-1] / ref - 1) < (0.06 if quick else 0.012) and all(np.diff(np.abs(vals)) > 0),
          f'n {ns_[-1]}: w {vals[-1]:.4e} vs {ref:.4e} ({vals[-1] / ref:.4f}), convergencia monótona')


def section_5():
    print('── 5. Espesor como parámetro (kernel, placa apoyada 1 × 1 m) ──')
    from app.design.services.fem.kernel import FEMKernel
    out = []
    for t in (2e-3, 4e-3, 8e-3):
        spec = {'mesh_source': 'shell', 'tier': 2, 'physics': ['structural'],
                'shell': {'shape': 'plate', 'length': 1.0, 'width': 1.0, 'nx': 16, 'ny': 16, 'thickness': t},
                'material': {'type': 'linear_elastic_isotropic', 'E': 2.1e11, 'nu': 0.3, 'rho': 7850.0},
                'bcs': [{'node_set': k, 'shell_dofs': [0, 1, 2], 'dofs': [0, 1, 2]} for k in ('x0', 'x1', 'y0', 'y1')],
                'loads': [{'pressure': 1000.0}]}
        s = FEMKernel().solve_sync(spec)['summary']
        out.append((t, s['max_displacement_m'], s['shell']['mass_kg']))
    r1 = out[0][1] / out[1][1] / 8 - 1
    r2 = out[1][1] / out[2][1] / 8 - 1
    mass_ok = all(abs(m / (7850 * t) - 1) < 1e-12 for t, _, m in out)
    check(abs(r1) < 2e-3 and abs(r2) < 5e-3 and mass_ok,
          f'flecha ×8 al dividir t por 2: {r1:+.2e} / {r2:+.2e} (cortante de Mindlin), masa = ρ A t exacta {mass_ok}')


def _cad(d):
    import gmsh
    from app.gmsh_init import initialize
    initialize()
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        occ = gmsh.model.occ
        gmsh.model.add('plate')
        occ.addBox(0, 0, 0, 200, 40, 4)
        occ.synchronize()
        gmsh.write(str(d / 'plate.brep'))
        gmsh.model.add('tube')
        a = occ.addCylinder(0, 0, 0, 0, 0, 200, 50)
        b = occ.addCylinder(0, 0, -1, 0, 0, 202, 47)
        occ.cut([(3, a)], [(3, b)])
        occ.synchronize()
        gmsh.write(str(d / 'tube.brep'))
        gmsh.model.add('asm')
        occ.addBox(0, 0, 0, 40, 40, 20)
        occ.addBox(40, 0, 8, 160, 40, 4)
        occ.synchronize()
        gmsh.write(str(d / 'asm.brep'))
        gmsh.model.add('fused')
        occ.fuse([(3, occ.addBox(0, 0, 0, 40, 40, 20))], [(3, occ.addBox(40, 0, 8, 160, 40, 4))])
        occ.synchronize()
        gmsh.write(str(d / 'fused.brep'))
    finally:
        gmsh.finalize()


def _sig(brep):
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    with gmsh_session('sig'):
        import_brep(brep)
        gm = gmsh_signatures()
    return {'faces': [{**f, 'solid': f['volume_tag']} for f in gm['surfaces']], 'solids': gm['volumes'],
            'scale': gm['scale']}


def _plane(o, axis, value, solid=None):
    return [f['index'] for f in o['faces'] if f['surface_type'] == 'plane' and abs(f['centroid'][axis] - value) < 1e-6
            and abs(f['bbox'][axis] - f['bbox'][axis + 3]) < 1e-6 and (solid is None or f['solid'] == solid)]


def _solid_tip(brep, o, h, clamp, tip, P):
    """All-solid T10 reference: clamp face fixed, total force −P z on the tip face → mean tip deflection."""
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.kernel import FEMKernel
    with cm._gmsh_lock:
        m, _, _ = cm.mesh_brep(brep, o, h, 2, 1e-3)
    spec = {'mesh_source': 'inline', 'nodes': m.nodes, 'elements': m.elements, 'face_sets': dict(m.face_sets),
            'physics': ['structural'], 'tier': 2, 'material': {'type': 'linear_elastic_isotropic', **ISO, 'rho': 7850.0},
            'bcs': [{'face_set': f'F_{clamp}', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': [{'face_set': f'F_{tip}', 'force': [0, 0, -P]}]}
    r = FEMKernel().solve_sync(spec)
    u = np.asarray(r['displacement']).reshape(-1, 3)
    return float(-u[np.unique(m.face_sets[f'F_{tip}']), 2].mean()), m.n_elements


def section_7(d, quick):
    print('── 7. Superficie media de piezas CAD ──')
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.midsurface import mid_surface
    brep = str(d / 'plate.brep')
    o = _sig(brep)
    top, x0, x1 = _plane(o, 2, 4.0)[0], _plane(o, 0, 0.0)[0], _plane(o, 0, 200.0)[0]
    with cm._gmsh_lock:
        m = mid_surface(brep, o, [top], 5.0, 1e-3)
    X, T, ns = m['nodes'], m['tris'], m['node_sets']
    P = 100.0
    r = sh.solve(X, T, m['thickness'], ISO, [{'node_set': f'F_{x0}', 'dofs': [0, 1, 2, 3, 4, 5]}],
                 [{'node_set': f'F_{x1}', 'force': [0, 0, -P]}], ns)
    w_sh = float(-r['u6'][ns[f'F_{x1}'], 2].mean())
    w_so, n_so = _solid_tip(brep, o, 4.0 if quick else 2.0, x0, x1, P)
    rep = m['report']
    check(np.abs(X[:, 2] - 0.002).max() < 1e-12 and abs(rep['thickness_median_m'] - 0.004) < 1e-9
          and abs(w_sh / w_so - 1) < 0.02,
          f"placa 200 × 40 × 4: superficie media en z = 2 mm, espesor medido {rep['thickness_median_m'] * 1e3:.4f} mm, "
          f"bordes {len(rep['edges'])}; flecha lámina {w_sh * 1e3:.4f} mm ({len(T)} triángulos) vs T10 "
          f"{w_so * 1e3:.4f} mm ({n_so:,} tets): {(w_sh / w_so - 1) * 100:+.2f} %")
    brep = str(d / 'tube.brep')
    o = _sig(brep)
    outer = [f['index'] for f in o['faces'] if f['surface_type'] == 'cylinder' and max(abs(f['bbox'][0]),
                                                                                       abs(f['bbox'][3])) > 49]
    with cm._gmsh_lock:
        m = mid_surface(brep, o, outer, 6.0, 1e-3)
    X, T, ns = m['nodes'], m['tris'], m['node_sets']
    ends = [k for k in ns if k.startswith('F_') and int(k[2:]) not in outer]
    ns['px'] = np.array([int(np.argmin(np.linalg.norm(X - [0.0485, 0, 0.1], axis=1)))])
    ns['py'] = np.array([int(np.argmin(np.linalg.norm(X - [0, 0.0485, 0.1], axis=1)))])
    ns['mx'] = np.array([int(np.argmin(np.linalg.norm(X - [-0.0485, 0, 0.1], axis=1)))])
    p = 1e6                                     # 3 in-plane point supports: no rigid rotation about any z-parallel axis
    r = sh.solve(X, T, m['thickness'], ISO, [{'node_set': e, 'dofs': [2, 3, 4]} for e in ends]
                 + [{'node_set': 'px', 'dofs': [1]}, {'node_set': 'mx', 'dofs': [1]}, {'node_set': 'py', 'dofs': [0]}],
                 [{'pressure': -p}], ns)
    rad = np.linalg.norm(X[:, :2], axis=1)
    Rm, t = float(np.median(rad)), float(np.median(m['thickness']))
    ur = (r['u6'][:, :2] * X[:, :2] / rad[:, None]).sum(1)
    mid = np.abs(X[:, 2] - 0.1) < 0.04                       # away from the clamped-end boundary layers
    u_th = p * Rm ** 2 * (1 - ISO['nu'] ** 2) / (ISO['E'] * t)
    s_th = p * Rm / t * np.sqrt(1 - ISO['nu'] + ISO['nu'] ** 2)       # σθ = pR/t, σz = νσθ (ends held)
    c = X[T].mean(1)
    vm = float(np.median(r['vm_el'][np.abs(c[:, 2] - 0.1) < 0.04]))
    eu, es = float(np.median(ur[mid]) / u_th - 1), vm / s_th - 1
    check(abs(eu) < 0.01 and abs(es) < 0.01 and abs(t - 0.003) < 3e-5,
          f'tubo Ø100 × 3 con presión interior: R medio {Rm * 1e3:.3f} mm, t medido {t * 1e3:.4f} mm; '
          f'u radial {eu:+.2%}, σvM {es:+.2%} vs membrana (extremos sin movimiento axial)')


def section_8(d, quick):
    print('── 8. Acoplamiento lámina–sólido ──')
    from types import SimpleNamespace
    import app.geometry.storage as storage
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.fem.mesh import FEMMesh
    # interface patch test (ν = 0): solid bar 100 × 40 × 4 + shell strip 100 × 40 at mid-thickness, pulled at the end
    L, B, t = 0.1, 0.04, 0.004
    m = FEMMesh.generate_grid(np.linspace(0, L, 6), np.linspace(0, B, 5), np.linspace(0, t, 3), order=2)
    Xs, T, ns = sh.plate(L, B, 6, 4)
    Xs[:, 0] += L
    Xs[:, 2] = t / 2
    mat0 = {'type': 'linear_elastic_isotropic', 'E': ISO['E'], 'nu': 0.0, 'rho': 7850.0}
    P = 1000.0
    spec = {'mesh_source': 'shell', 'tier': 2, 'physics': ['structural'], 'material': mat0,
            'shell': {'nodes': Xs, 'tris': T, 'node_sets': {f'e_{k}': v for k, v in ns.items()}, 'thickness': t,
                      'solid': {'nodes': m.nodes, 'elements': m.elements, 'face_sets': dict(m.face_sets)}},
            'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': [{'node_set': 'e_x1', 'force': [P, 0, 0]}]}
    r = FEMKernel().solve_sync(spec)
    s = r['summary']
    X = np.asarray(r['nodes'])
    u = np.asarray(r['displacement']).reshape(-1, 3)
    eps = P / (B * t * ISO['E'])
    err = float(np.abs(u - np.column_stack([eps * X[:, 0], 0 * X[:, :2]])).max() / (eps * 2 * L))
    vm = np.asarray(r['von_mises_nodal'])
    s_err = float(np.abs(vm / (P / (B * t)) - 1).max())
    check(err < 1e-8 and s_err < 1e-8 and s['equilibrium_error'] < 1e-10,
          f'patch test de la interfaz (tracción uniforme, ν = 0): u lineal {err:.1e}, σ uniforme {s_err:.1e} en '
          f"sólido y lámina, {s['shell']['coupling']['solid_nodes']} nodos del sólido acoplados, "
          f"reacción {s['shell']['reaction_N'][0]:.6f} N vs −{P:.0f}")
    brep = str(d / 'asm.brep')
    o = _sig(brep)
    s_block = [x for x in o['solids'] if abs(x['centroid'][0] - 20) < 1e-6][0]['index']
    s_plate = [x for x in o['solids'] if x['index'] != s_block][0]['index']
    top = _plane(o, 2, 12.0, s_plate)[0]
    clamp = _plane(o, 0, 0.0, s_block)[0]
    tip = _plane(o, 0, 200.0, s_plate)[0]
    geo = SimpleNamespace(id='asm', name='bloque+chapa', version=1, digest='e' * 64, sha256='f' * 64,
                          scale=o['scale'], units='mm', brep_uri='asm.brep')
    saved = cm._load, storage.data_dir, storage.abs_path
    cm._load = lambda gid: (geo, o['faces'], o['solids'])
    storage.data_dir = lambda: d
    storage.abs_path = lambda uri: d / uri
    P = 200.0
    try:
        spec = {'mesh_source': 'shell', 'geometry_id': 'asm', 'tier': 2, 'physics': ['structural'],
                'mesh_params': {'mesh_size': 4.0, 'order': 2},
                'shell': {'shape': 'midsurface', 'faces': [top], 'mesh_size': 5.0, 'thickness': None},
                'material': {'type': 'linear_elastic_isotropic', **ISO, 'rho': 7850.0},
                'bcs': [{'face_set': [f'F_{clamp}'], 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                'loads': [{'node_set': [f'F_{tip}'], 'force': [0, 0, -P]}]}
        t0 = time.perf_counter()
        res = FEMKernel().solve_sync(spec)
        secs = time.perf_counter() - t0
        res2 = FEMKernel().solve_sync(spec)                  # mid-surface + solid mesh from the cache
    finally:
        cm._load, storage.data_dir, storage.abs_path = saved
    s = res['summary']
    off = s['shell']['node_offset']
    X = np.asarray(res['nodes'])
    u = np.asarray(res['displacement']).reshape(-1, 3)
    tipn = off + np.flatnonzero(np.abs(X[off:, 0] - 0.2) < 1e-9)
    w_mix = float(-u[tipn, 2].mean())
    fb = str(d / 'fused.brep')
    of = _sig(fb)
    w_ref, n_ref = _solid_tip(fb, of, 3.0 if quick else 2.0, _plane(of, 0, 0.0)[0], _plane(of, 0, 200.0)[0], P)
    cp = s['shell']['coupling']
    same = res2['summary']['result_hash'] == s['result_hash'] and res2['summary']['mesh']['midsurface']['cache_hit']
    vol = s['shell']['volume_m3'] / (40 * 40 * 20 + 160 * 40 * 4) / 1e-9 - 1
    check(abs(w_mix / w_ref - 1) < 0.02 and s['equilibrium_error'] < 1e-8 and cp['solid_nodes'] > 0 and same
          and abs(vol) < 1e-3,
          f"ensamblaje bloque (T10, {cp['solid_n_elements']:,} tets) + chapa 4 mm (lámina, "
          f"{s['n_elements'] - cp['solid_n_elements']} triángulos), {cp['solid_nodes']} nodos acoplados: flecha "
          f"{w_mix * 1e3:.4f} mm vs todo sólido T10 {w_ref * 1e3:.4f} mm ({n_ref:,} tets) {(w_mix / w_ref - 1) * 100:+.2f} %, "
          f"equilibrio {s['equilibrium_error']:.1e}, volumen {vol:+.1e}, {secs:.1f} s; repetido desde la caché = "
          f'bit a bit {same}')


def _t6(n, o):
    X, T, ns = sh.plate(2.0, 1.0, n, n, order=2)
    bnd = np.concatenate([ns['x0'], ns['x1'], ns['y0'], ns['y1']])
    inner = np.setdiff1d(np.unique(T[:, :3]), bnd)
    X[inner, :2] += np.random.default_rng(1).uniform(-o, o, (len(inner), 2)) * [2.0 / n, 1.0 / n]
    for a, m, b in ((0, 3, 1), (1, 4, 2), (2, 5, 0)):
        X[T[:, m]] = 0.5 * (X[T[:, a]] + X[T[:, b]])
    return X, T, ns


def section_9(quick):
    print('── 9. MITC6: triángulo curvo de 6 nodos ──')
    X, T, ns = sh.cylinder(1.0, 1.0, 0, 1.0, 3, 3, order=2)
    K, _ = sh.assemble(X, T, 0.01, 1e7, 0.3)
    ev = np.linalg.eigvalsh(K.toarray())
    om = np.array([0.3, -1.1, 0.7])
    u = np.hstack([np.cross(om, X) + 1.0, np.tile(om, (len(X), 1))]).ravel()
    rig = abs(u @ K @ u) / abs(K).max()
    check(np.all(np.abs(ev[:6]) < 1e-12 * ev[-1]) and ev[6] > 1e-9 * ev[-1] and rig < 1e-12,
          f'panel cilíndrico 3 × 3: exactamente 6 modos de energía nula (7.º {ev[6] / ev[-1]:.1e}), movimiento rígido '
          f'{rig:.1e}')
    L, B, t, P = 2.0, 1.0, 0.01, 1000.0
    X, T, ns = _t6(8, 0.3)
    ns['c00'] = np.intersect1d(ns['x0'], ns['y0'])
    r = sh.solve(X, T, t, ISO, [{'node_set': 'x0', 'dofs': [0]}, {'node_set': 'c00', 'dofs': [1]},
                                {'node_set': 'all', 'dofs': [2, 3, 4]}], [{'node_set': 'x1', 'force': [P, 0, 0]}], ns)
    eps = P / (B * t) / ISO['E']
    em = np.abs(r['u6'][:, 0] - eps * X[:, 0]).max() / (eps * L)
    m = 50.0
    ns['c0B'], ns['cL0'] = np.intersect1d(ns['x0'], ns['y1']), np.intersect1d(ns['x1'], ns['y0'])
    r = sh.solve(X, T, t, ISO, [{'node_set': 'c00', 'dofs': [0, 1, 2]}, {'node_set': 'c0B', 'dofs': [0, 2]},
                                {'node_set': 'cL0', 'dofs': [2]}],
                 [{'node_set': 'x1', 'moment': [0, m * B, 0]}, {'node_set': 'x0', 'moment': [0, -m * B, 0]}], ns)
    k = 12 * m / (ISO['E'] * t ** 3)
    th = r['u6']
    eb = max(np.abs((th[:, 4] - th[ns['c00'][0], 4]) - k * X[:, 0]).max(),
             np.abs((-th[:, 3] + th[ns['c00'][0], 3]) + ISO['nu'] * k * X[:, 1]).max()) / (k * L)
    check(em < 1e-10 and eb < 1e-8, f'patch tests en malla distorsionada ±30 %: membrana {em:.1e}, '
                                    f'flexión pura con anticlástica {eb:.1e}')
    for clamped, ref, name in ((False, 0.00406235, 'apoyada'), (True, 0.00126532, 'empotrada')):
        nn = (4, 8, 16) if quick else (4, 8, 16, 32)
        vals = []
        for n in nn:
            X, T, nsx = sh.plate(1.0, 1.0, n, n, order=2)
            nsx['edge'] = np.unique(np.concatenate([nsx['x0'], nsx['x1'], nsx['y0'], nsx['y1']]))
            rr = sh.solve(X, T, 1e-3, {'E': 1e7, 'nu': 0.3}, [{'node_set': 'edge', 'dofs': [0, 1, 2, 3, 4, 5]
                                                               if clamped else [0, 1, 2]}], [{'pressure': -1.0}], nsx)
            vals.append(rr['u6'][nsx['center'][0], 2] * 1e7 * 1e-9 / (12 * 0.91) / ref - 1)
        print(f'     placa {name} a/t 1000: ' + ' · '.join(f'n {n} {v:+.2%}' for n, v in zip(nn, vals)))
        check(abs(vals[-1]) < (0.006 if quick else 0.002), f'placa {name}: n {nn[-1]} {vals[-1]:+.3%} vs Timoshenko')

    def scord(n, o):
        X, T, nsx = sh.cylinder(25.0, 25.0, 0, np.radians(40), n, n, order=o)
        rr = sh.solve(X, T, 0.25, {'E': 4.32e8, 'nu': 0.0}, [{'node_set': 'y0', 'dofs': [0, 2]},
                                                             {'node_set': 'y1', 'dofs': [1, 3, 5]},
                                                             {'node_set': 'phi0', 'dofs': [0, 4, 5]}],
                      [{'body_force': [0, 0, -90 / 0.25]}], nsx)
        return rr['u6'][np.intersect1d(nsx['y1'], nsx['phi1'])[0], 2] / -0.3024

    def pinch(n, o):
        X, T, nsx = sh.cylinder(300.0, 300.0, 0, np.pi / 2, n, n, order=o)
        nsx['load'] = np.intersect1d(nsx['y1'], nsx['phi0'])
        bc = [{'node_set': 'y0', 'dofs': [0, 2]}, {'node_set': 'y1', 'dofs': [1, 3, 5]},
              {'node_set': 'phi0', 'dofs': [0, 4, 5]}, {'node_set': 'phi1', 'dofs': [2, 3, 4]}]
        rr = sh.solve(X, T, 3.0, {'E': 3e6, 'nu': 0.3}, bc, [{'node_set': 'load', 'force': [0, 0, -0.25]}], nsx)
        return rr['u6'][nsx['load'][0], 2] / -1.8248e-5
    nn = (4, 8) if quick else (4, 8, 16)
    s6v, s3v = [scord(n, 2) for n in nn], [scord(2 * n, 1) for n in nn]
    pairs = (f'MITC6 n {n} {a:.4f} / MITC3 n {2 * n} {b:.4f}' for n, a, b in zip(nn, s6v, s3v))
    print('     Scordelis–Lo: ' + ' · '.join(pairs))
    check(abs(s6v[-1] - 1) < (0.03 if quick else 0.006) and abs(s6v[-1] - 1) < abs(s3v[-1] - 1),
          f'Scordelis–Lo MITC6 n {nn[-1]} {s6v[-1]:.4f}, más cerca que MITC3 con los mismos nodos ({s3v[-1]:.4f})')
    nn = (8, 16) if quick else (8, 16, 32)
    t0 = time.perf_counter()
    pv = [pinch(n, 2) for n in nn]
    ref_rm = 1.8541 / 1.8248
    print('     cilindro pellizcado MITC6: ' + ' · '.join(f'n {n} {v:.4f}' for n, v in zip(nn, pv))
          + f' ({time.perf_counter() - t0:.1f} s)')
    check(abs(pv[-1] / ref_rm - 1) < (0.03 if quick else 0.005),
          f'cilindro pellizcado n {nn[-1]}: {pv[-1]:.4f} de 1,8248e-5 = {pv[-1] / ref_rm:.4f} del valor con cortante '
          '1,8541e-5')


def _tl(d):
    import gmsh
    from app.gmsh_init import initialize
    initialize()
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        occ = gmsh.model.occ
        gmsh.model.add('t')
        occ.fuse([(3, occ.addBox(0, 0, 0, 200, 60, 4))], [(3, occ.addBox(0, 28.5, 4, 200, 3, 40))])
        occ.synchronize()
        gmsh.write(str(d / 'T.brep'))
        gmsh.model.add('l')
        occ.fuse([(3, occ.addBox(0, 0, 0, 200, 40, 4))], [(3, occ.addBox(0, 0, 0, 200, 4, 40))])
        occ.synchronize()
        gmsh.write(str(d / 'L.brep'))
    finally:
        gmsh.finalize()


def _solid_work(brep, o, h, P):
    """All-solid T10 cantilever, clamp x = 0, total −P z on x = 200 → Σ F·u / P (the load's conjugate deflection)."""
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.assembler import assemble_F
    from app.design.services.fem.kernel import FEMKernel
    clamp, tip = _plane(o, 0, 0.0)[0], _plane(o, 0, 200.0)[0]
    with cm._gmsh_lock:
        m, _, _ = cm.mesh_brep(brep, o, h, 2, 1e-3)
    loads = [{'face_set': f'F_{tip}', 'force': [0, 0, -P]}]
    mat = {'type': 'linear_elastic_isotropic', **ISO, 'rho': 7850.0}
    spec = {'mesh_source': 'inline', 'nodes': m.nodes, 'elements': m.elements, 'face_sets': dict(m.face_sets),
            'physics': ['structural'], 'tier': 2, 'material': mat,
            'bcs': [{'face_set': f'F_{clamp}', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], 'loads': loads}
    u = np.asarray(FEMKernel().solve_sync(spec)['displacement']).ravel()
    return float(assemble_F(m, loads) @ u / -P), m.n_elements


def section_10(d, quick):
    print('── 10. Uniones entre paredes (nervios, esquinas, uniones en T) ──')
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.midsurface import mid_surface
    _tl(d)
    P = 500.0
    h_sol = 3.0 if quick else 2.0
    cases = (('T', 'viga en T, chapa por abajo + un lado del nervio',
              lambda o: _plane(o, 2, 0.0) + _plane(o, 1, 28.5)),
             ('T', 'viga en T, chapa por arriba + un lado del nervio',
              lambda o: _plane(o, 2, 4.0) + _plane(o, 1, 28.5)),
             ('L', 'angular en L, caras exteriores', lambda o: _plane(o, 2, 0.0) + _plane(o, 1, 0.0)),
             ('L', 'angular en L, caras interiores', lambda o: _plane(o, 2, 4.0) + _plane(o, 1, 4.0)))
    refs = {}
    for name, label, pick in cases:
        brep = str(d / f'{name}.brep')
        o = _sig(brep)
        if name not in refs:
            refs[name] = _solid_work(brep, o, h_sol, P)
        w_ref, n_ref = refs[name]
        x0, x1 = _plane(o, 0, 0.0), _plane(o, 0, 200.0)
        out = []
        for order in (1, 2):
            with cm._gmsh_lock:
                m = mid_surface(brep, o, pick(o), 5.0 if quick else 2.5, 1e-3, order=order)
            ns = m['node_sets']
            ns['tip'] = np.unique(np.concatenate([ns[f'F_{f}'] for f in x1]))
            r = sh.solve(m['nodes'], m['tris'], m['thickness'], ISO,
                         [{'node_set': f'F_{f}', 'dofs': [0, 1, 2, 3, 4, 5]} for f in x0],
                         [{'node_set': 'tip', 'force': [0, 0, -P]}], ns, ties=m['ties'])
            out.append((float(r['F'] @ r['u6'].ravel()) / -P / w_ref - 1, m['report']['junction'], r['free_residual']))
        j = out[1][1]
        lim = 0.03 if name == 'T' else 0.045          # L: load off the shear centre, thick angle (t / b = 0.1)
        check(all(abs(e) < lim and res < 1e-8 for e, _, res in out) and j['walls'] >= 2,
              f"{label}: {j['walls']} paredes, {j['merged']} nodos fusionados, {j['tied']} atados; flecha MITC3 "
              f"{out[0][0]:+.2%} / MITC6 {out[1][0]:+.2%} vs T10 ({n_ref:,} tets)")


def section_6(keep):
    print('── 6. Estudio del grafo por la cola (app en proceso + worker) ──')
    import logging
    from app import create_app
    from app.extensions import db
    app = create_app()
    with app.app_context():
        db.engine.echo = False
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    c = app.test_client()
    G, V = '/api/design/graph', '/api/design/solver'
    gid = c.post(f'{G}/', json={'name': 'HITO 11.7 láminas', 'tier': 1}).get_json()['id']
    try:
        def node(t, label, props):
            r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
            assert r.status_code == 201, r.get_json()
            return r.get_json()['node_id']
        node('GEOMETRY', 'cubierta', {'shape': 'shell_cylinder', 'radius_mm': 25000, 'length_mm': 25000,
                                      'angle_deg': 40, 'thickness_mm': 250, 'n_div': 16, 'n_div_y': 16})
        node('MATERIAL', 'hormigón', {'E': 4.32e8, 'nu': 0.0, 'rho': 360.0})
        node('BC', 'diafragma', {'bc_type': 'fixed', 'shell_support': 'diaphragm_y', 'face_set': 'y0'})
        node('BC', 'simetría centro', {'bc_type': 'symmetry', 'shell_support': 'symmetry_y', 'face_set': 'y1'})
        node('BC', 'simetría cumbrera', {'bc_type': 'symmetry', 'shell_support': 'symmetry_x', 'face_set': 'phi0'})
        node('LOAD', 'peso', {'load_type': 'gravity', 'magnitude': 1.0, 'dir_x': 0, 'dir_y': 0, 'dir_z': -1})
        bad = c.post(f'{G}/{gid}/nodes', json={'node_type': 'GEOMETRY', 'label': 'mal',
                                                'properties': {'shape': 'shell_plate', 'thickness_mm': -1}})
        pf = c.get(f'{V}/{gid}/preflight').get_json()
        r = c.post(f'{V}/{gid}/run', json={})
        run_id = r.get_json().get('run_id')
        t0 = time.time()
        st = {}
        while time.time() - t0 < 120:
            st = c.get(f'{V}/{run_id}/status').get_json()
            if st.get('status') in ('done', 'failed', 'error'):
                break
            time.sleep(0.5)
        uz = scordelis(16)
        local = None
        if st.get('status') == 'done':
            from app.design.services.fem.kernel import FEMKernel
            from app.design.services.graph_to_solver_spec import graph_to_solver_spec
            with app.app_context():
                spec = graph_to_solver_spec(gid)
            local = FEMKernel().solve_sync(spec)['summary']
        check(r.status_code in (200, 201, 202) and st.get('status') == 'done' and local is not None and pf.get('ready')
              and local['result_hash'] == st.get('result_hash') and bad.status_code == 422,
              f"preflight listo {pf.get('ready')} ({(pf.get('size') or {}).get('n_dof')} GDL, tier ok {pf.get('tier_ok')}), "
              f"run {st.get('status')} = solución local bit a bit {bool(local) and local['result_hash'] == st.get('result_hash')} "
              f"(|u|máx {local and local['max_displacement_mm']:.2f} mm; uz borde libre {uz:.4f} m vs −0,3024), "
              f'espesor negativo → {bad.status_code}')
        surf = c.get(f'{V}/{run_id}/surface')
        check(surf.status_code == 200 and len(surf.data) > 1000, f'paquete de superficie {surf.status_code}, '
                                                                f'{len(surf.data):,} bytes')
        setup = c.get(f'/api/design/explore/{gid}/setup').get_json() or {}
        ids = [p.get('id', '') for p in setup.get('candidates') or setup.get('parameters') or []]
        top = c.post(f'/api/design/topology/{gid}/run-simp', json={})
        check(any(i.endswith(':thickness_mm') for i in ids) and top.status_code == 422,
              f"espesor como parámetro de exploración {any(i.endswith(':thickness_mm') for i in ids)}, "
              f'topología → {top.status_code} ({(top.get_json() or {}).get("kind")})')
    finally:
        if not keep:
            c.delete(f'{G}/{gid}', query_string={'cascade': 1})


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--server', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    section_1()
    section_2(a.quick)
    section_3(a.quick)
    section_4(a.quick)
    section_5()
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        dd = Path(tmp)
        _cad(dd)
        section_7(dd, a.quick)
        section_8(dd, a.quick)
        section_9(a.quick)
        section_10(dd, a.quick)
    if a.server:
        section_6(a.keep)
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if not FAILS else f'HITO: {len(FAILS)} comprobación(es) fallan')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
