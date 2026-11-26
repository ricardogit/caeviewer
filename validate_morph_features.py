"""Hito FASE 11.5 — morphing ampliado (fem/morph.py).

  python validate_morph_features.py [--server http://127.0.0.1:8080] [--server-only] [--keep]

1. FFD: a degree-1 control box with affine control-point moves is the affine map (exact); stretching a beam with
   it = the translate morph = the beam meshed at that length; a local degree-2 bump is zero outside its box and
   linear in the amount.
2. Feature curve (bead on the top face): the face takes amount·(1 − ρ²)³ across the curve exactly; added volume vs
   the integral of that profile.
3. Hole diameter: a plate with a hole stretched 25 % — without the constraint the hole becomes an ellipse, with it the
   radius is kept; peak σvM at the hole vs a plate meshed at the new length with that hole.
4. Flatness / straightness / rigid shape under an FFD bump and an FFD bend (measured residuals).
5. Stack-up: three tied blocks, the bottom one thickened 2 mm — the others follow rigidly (gaps exact), the stack
   compliance under a pressure = Σ t / E; without «conservar holguras» → clear error; a spot weld between the upper
   blocks follows the morph and carries the load.
6. Joints follow: a remote force with an offset reference point on a stretched beam = the beam meshed at that length.
7. Geometric ROM with an FFD parameter and a hole constraint (linear unit fields) vs full solves.
Server: a graph study (parametric beam) with an FFD parameter + rigid-tip constraint through the queue = local,
constraint report in the summary; an unknown constraint kind → 422.
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

E, NU, P = 210e9, 0.3, 1000.0


def check(ok, msg):
    print(f'   {"✓" if ok else "✗"} {msg}')
    return bool(ok)


def beam_spec(L=0.5, morph=None, n=20, couplings=None, loads=None, constraints=None):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': L, 'width': 0.025, 'height': 0.025, 'n_along_length': n, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850},
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': loads or [{'face_set': 'tip', 'force': [0, 0, -P]}]}
    if couplings:
        s['couplings'] = couplings
    if morph:
        s['morph'] = {'handles': morph, **({'constraints': constraints} if constraints else {})}
    return s


def tip(res):
    u, X = np.asarray(res['displacement']), np.asarray(res['nodes'])
    return -u[np.isclose(X[:, 0], X[:, 0].max()), 2].mean()


def case_ffd(k):
    from app.design.services.fem import morph as mo
    from app.design.services.fem.mesh import FEMMesh
    print('1. Caja de control FFD')
    ok = True
    m = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=20, order=2)
    A = np.array([[0.1, 0.02, 0], [0, 0.05, 0.01], [0.03, 0, -0.02]])
    b = np.array([1e-3, 2e-3, 0])
    lo, hi, _ = mo.ffd_box(m, {})
    moves = [{'index': [i, j, kk], 'direction': (A @ (lo + (hi - lo) * np.array([i, j, kk])) + b).tolist()}
             for i in range(2) for j in range(2) for kk in range(2)]
    U, _ = mo.unit_fields(m, {'handles': [{'kind': 'ffd', 'degree': 1, 'moves': moves}]})
    err = np.abs(U[0] - (m.nodes @ A.T + b)).max()
    ok &= check(err < 1e-15, f'grado 1 con movimientos afines = la aplicación afín ({err:.1e} m)')
    stretch = [{'label': 'L', 'kind': 'ffd', 'degree': 1, 'amount': 0.1,
                'moves': [{'index': [i, j, kk], 'direction': [(lo, hi)[i][0] / 0.5, 0, 0]}   # d = a·x / L
                          for i in range(2) for j in range(2) for kk in range(2)]}]
    rf = k.solve_sync(beam_spec(morph=stretch))
    rt = k.solve_sync(beam_spec(morph=[{'label': 'L', 'kind': 'translate', 'face_set': ['tip'],
                                        'direction': [1, 0, 0], 'amount': 0.1}]))
    rd = k.solve_sync(beam_spec(0.6))
    df, dt, dd = tip(rf), tip(rt), tip(rd)
    ok &= check(abs(df / dt - 1) < 1e-9 and abs(df / dd - 1) < 1e-3,
                f'viga 500 → 600 mm con FFD: flecha {df * 1e3:.5f} mm = traslación {dt * 1e3:.5f} '
                f'({df / dt - 1:+.1e}) = malla directa {dd * 1e3:.5f} ({df / dd - 1:+.1e})')
    bump = lambda a: {'kind': 'ffd', 'box': [[0.2, -0.01, -0.01], [0.3, 0.035, 0.035]], 'degree': 2,  # noqa: E731
                      'moves': [{'index': [1, 1, 1], 'direction': [0, 0, 1]}], 'amount': a}
    m1, r1 = mo.apply(m, {'handles': [bump(0.002)]})
    m2, _ = mo.apply(m, {'handles': [bump(0.004)]})
    d1 = m1.nodes - m.nodes
    out = (m.nodes[:, 0] < 0.2) | (m.nodes[:, 0] > 0.3)
    lin = np.abs((m2.nodes - m.nodes) - 2 * d1).max()
    ok &= check(np.abs(d1[out]).max() == 0 and lin < 1e-15,
                f'bulto local grado 2: 0 fuera de la caja, máx. {np.abs(d1).max() * 1e3:.3f} mm dentro, lineal en '
                f'la amplitud ({lin:.0e}), elemento más deformado ×{r1["min_volume_ratio"]:.3f}')
    return ok


def case_curve():
    from app.design.services.fem import morph as mo
    from app.design.services.fem import tet_batch as tb
    from app.design.services.fem.mesh import FEMMesh
    print('2. Curva de rasgo: nervio sobre la cara superior')
    ok = True
    r, a, L = 0.01, 0.001, 0.3
    h = {'kind': 'curve', 'face_set': ['z1'], 'points': [[0.1, 0.025, 0.025], [0.4, 0.025, 0.025]], 'radius': r,
         'amount': a}
    vols = []
    for n in (8, 16, 32):                                       # elements across the 20 mm band of the bead
        hy = 0.02 / n
        m = FEMMesh.generate_grid(np.linspace(0, 0.5, int(round(0.5 / (2 * hy))) + 1),
                                  np.linspace(0, 0.05, int(round(0.05 / hy)) + 1), [0, 0.0125, 0.025], order=2)
        ids, d = mo._curve_values(m, h)
        X = m.nodes[ids]
        rho = np.where((X[:, 0] >= 0.1) & (X[:, 0] <= 0.4), np.abs(X[:, 1] - 0.025),
                       np.hypot(X[:, 1] - 0.025, X[:, 0] - np.clip(X[:, 0], 0.1, 0.4))) / r
        exact = np.where(rho < 1, (1 - np.minimum(rho, 1) ** 2) ** 3, 0)
        err = np.abs(d[:, 2] - exact).max()
        mm, rep = mo.apply(m, {'handles': [h]})
        t = m.face_sets['z1']                                   # T6 on the flat face: ∫ = A/3 Σ mid values
        Xt = m.nodes[t[:, :3]]
        At = 0.5 * np.linalg.norm(np.cross(Xt[:, 1] - Xt[:, 0], Xt[:, 2] - Xt[:, 0]), axis=1)
        dz = (mm.nodes - m.nodes)[:, 2]
        dv = float((At / 3 * dz[t[:, 3:]].sum(1)).sum())
        dvol = float(tb.volumes(mm.nodes, mm.elements).sum() - tb.volumes(m.nodes, m.elements).sum())
        vols.append(dv)
        vex = a * (L * 32 * r / 35 + np.pi * r * r / 4)
        ok &= check(err < 1e-13 and abs(dv / vex - 1) < (0.03 if n < 32 else 1e-4),
                    f'{n} elementos en la banda: perfil (1 − ρ²)³ en los nodos de la cara {err:.0e}; volumen bajo la cara {dv * 1e9:.1f} '
                    f'mm³ vs ∫ perfil {vex * 1e9:.1f} ({dv / vex - 1:+.1e}); volumen de la pieza {dvol / vex - 1:+.1e} '
                    f'elemento más deformado ×{rep["min_volume_ratio"]:.3f}')
    return ok


def plate_spec(L, r=0.02, cx=None, morph=None, size=0.004):
    s = {'mesh_source': 'plate', 'tier': 2,
         'mesh_params': {'length': L, 'height': 0.1, 'thickness': 0.01, 'mesh_size': size, 'hole_radius': r,
                         'hole_center': [cx if cx is not None else L / 2, 0.05], 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850},
         'bcs': [{'face_set': 'left', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'right', 'pressure': -10e6}]}
    if morph:
        s['morph'] = morph
    return s


def hole_peak(res, c, r):
    X, vm = np.asarray(res['nodes']), np.asarray(res['von_mises_nodal'])
    return vm[np.hypot(X[:, 0] - c[0], X[:, 1] - c[1]) < r + 0.004].max()


def case_hole(k):
    print('3. Diámetro de agujero: placa estirada un 25 % (L 200 → 250 mm, r 20 mm)')
    ok = True
    stretch = {'handles': [{'label': 'L', 'kind': 'translate', 'face_set': ['right'], 'direction': [1, 0, 0],
                            'amount': 0.05}], 'anchors': ['left']}
    free = k.solve_sync(plate_spec(0.2, morph=stretch))
    held = k.solve_sync(plate_spec(0.2, morph={**stretch, 'constraints': [{'label': 'agujero', 'kind': 'hole',
                                                                           'face_set': ['hole']}]}))
    c = held['summary']['mesh']['morph']['constraints'][0]
    Xh = np.asarray(held['nodes'])
    X0 = np.asarray(free['nodes'])
    cx = 0.125                                    # the affine stretch moves the hole centre 100 → 125 mm
    direct = k.solve_sync(plate_spec(0.25, cx=cx))
    ref = k.solve_sync(plate_spec(0.25, cx=cx, size=0.0025))
    sh, sf, sd, sr = (hole_peak(x, (cx, 0.05), 0.02) for x in (held, free, direct, ref))
    ok &= check(c['max_radius_change_m'] < 1e-9,
                f'con la restricción: Ø {2e3 * c["radius_m"]:.4f} → {2e3 * c["radius_after_m"]:.4f} mm, cambio de '
                f'radio máx. {c["max_radius_change_m"]:.1e} m (sin ella: elipse, semieje x ×1.25)')
    ok &= check(abs(sh / sr - 1) < 0.02 and abs(sf / sr - 1) > 0.05,
                f'σvM máx. en el agujero: morph con restricción {sh / 1e6:.2f} MPa ({sh / sr - 1:+.2%}) · malla '
                f'directa 4 mm {sd / 1e6:.2f} ({sd / sr - 1:+.2%}) · referencia 2,5 mm {sr / 1e6:.2f} · sin '
                f'restricción (agujero elíptico) {sf / 1e6:.2f} ({sf / sr - 1:+.1%})')
    del Xh, X0
    return ok


def case_shape():
    from app.design.services.fem import morph as mo
    from app.design.services.fem.mesh import FEMMesh
    print('4. Planitud, rectitud y forma rígida')
    ok = True
    m = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=20, order=2)
    bump = {'kind': 'ffd', 'box': [[0.2, -0.01, -0.01], [0.3, 0.035, 0.035]], 'degree': 2,
            'moves': [{'index': [1, 1, 1], 'direction': [0, 0, 1]}], 'amount': 0.003}
    _, r0 = mo.apply(m, {'handles': [bump], 'constraints': [{'kind': 'straight', 'face_set': ['y0'], 'label': 'y0'}]})
    _, r1 = mo.apply(m, {'handles': [bump], 'constraints': [{'kind': 'flat', 'face_set': ['z1'], 'label': 'z1'},
                                                            {'kind': 'straight', 'face_set': ['fixed'],
                                                             'label': 'fixed'}]})
    fl, st = r1['constraints']
    m0, _ = mo.apply(m, {'handles': [bump]})
    z1 = np.unique(m.face_sets['z1'])
    ok &= check(fl['flatness_m'] < 1e-12 and st['affine_residual_m'] < 1e-12,
                f'bulto FFD 3 mm: sin restricción la cara z1 sale {np.ptp(m0.nodes[z1, 2]) * 1e3:.3f} mm; plana → '
                f'desviación {fl["flatness_m"]:.1e} m, cara «fixed» recta (comparten arista: '
                f'{r1["handles"][0]["feature_sweeps"]} pasadas) {st["affine_residual_m"]:.1e} m; y0 recta sola '
                f'{r0["constraints"][0]["affine_residual_m"]:.1e} m')
    for a in (0.002, 0.004, 0.008):
        bend = {'kind': 'ffd', 'degree': 2, 'amount': a,
                'moves': [{'index': [2, j, kk], 'direction': [0, 0, 1]} for j in range(3) for kk in range(3)]}
        _, rr = mo.apply(m, {'handles': [bend], 'constraints': [{'kind': 'rigid', 'face_set': ['tip']}]})
        res = rr['constraints'][0]['rigid_residual_m']
        ok &= check(res < 1e-6, f'flexión FFD {a * 1e3:.0f} mm con la cara «tip» rígida: residuo {res:.2e} m')
    return ok


def stack(n=3):
    from app.design.services.fem import connectors as cn
    from app.design.services.fem.mesh import FEMMesh
    parts = []
    for i in range(n):
        b = FEMMesh.generate_cantilever(length=0.02, width=0.02, height=0.01, n_along_length=4, order=2)
        parts.append((FEMMesh(b.nodes + [0, 0, 0.01 * i], b.elements, face_sets=b.face_sets,
                              node_sets=b.node_sets), f'b{i}_'))
    return cn.merge_meshes(parts)


def case_stack(k):
    from app.design.services.fem import morph as mo
    print('5. Apilado: tres bloques, el inferior engruesa 2 mm')
    ok = True
    S = stack()
    thicken = {'handles': [{'label': 't1', 'kind': 'normal', 'face_set': ['b0_z1'], 'amount': 0.002}]}
    try:
        mo.unit_fields(S, thicken)
        ok &= check(False, 'sin «conservar holguras» debería fallar')
    except mo.MorphError as e:
        ok &= check('conservar holguras' in str(e), f'sin «conservar holguras»: «{str(e)[:90]}…»')
    morph = {**thicken, 'keep_clearances': True}
    m, rep = mo.apply(S, morph)
    gaps = rep['constraints'][-1]['max_gap_change_m']
    zt = m.nodes[np.unique(S.face_sets['b2_z1']), 2]
    ok &= check(gaps < 1e-15 and np.allclose(zt, 0.032, atol=1e-15),
                f'con holguras: cuerpos {rep["handles"][0]["bodies"]}, cambio de holgura {gaps:.0e} m, cara '
                f'superior a {zt.mean() * 1e3:.6f} mm')
    pz = 5e6
    rollers = [{'face_set': f'b{i}_fixed', 'dofs': [0], 'values': [0]} for i in range(3)] + \
              [{'face_set': f'b{i}_y0', 'dofs': [1], 'values': [0]} for i in range(3)] + \
              [{'face_set': 'b0_z0', 'dofs': [2], 'values': [0]}]
    spec = {'mesh_source': 'inline', 'nodes': S.nodes.tolist(), 'elements': S.elements.tolist(),
            'face_sets': {kk: v.tolist() for kk, v in S.face_sets.items()}, 'tier': 1,
            'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850},
            'bcs': rollers, 'loads': [{'face_set': 'b2_z1', 'pressure': pz}],
            'ties': [{'auto': True}], 'morph': morph}
    res = k.solve_sync(spec)
    X, u = np.asarray(res['nodes']), np.asarray(res['displacement'])
    top = np.isclose(X[:, 2], X[:, 2].max())
    ut, uex = -u[top, 2].mean(), pz * 0.032 / E
    ok &= check(abs(ut / uex - 1) < 1e-4, f'compresión de la pila (ties automáticos): u {ut * 1e6:.5f} µm vs '
                f'p·Σt/E {uex * 1e6:.5f} ({ut / uex - 1:+.1e}; sin morph Σt = 30 mm)')
    spot = {**spec, 'ties': [{'master': ['b0_z1'], 'slave': ['b1_z0']}],
            'welds': [{'label': 'P', 'kind': 'spot', 'a': ['b2_z0'], 'b': ['b1_z1'], 'points': [[0.01, 0.01, 0.02]],
                       'diameter': 0.008}]}
    rs = k.solve_sync(spot)
    w = rs['summary']['connections']['welds'][0]
    F = pz * 0.02 * 0.02
    ok &= check(rs['summary']['mesh']['morph']['followed_points'] == 1 and abs(abs(w['normal_force_N']) / F - 1) < 1e-6,
                f'punto de soldadura entre los bloques 2 y 3 (z 20 → 22 mm con el morph): fuerza normal '
                f'{abs(w["normal_force_N"]):.4f} N = p·A {F:.1f} N')
    return ok


def case_follow(k):
    print('6. Las uniones siguen al morph: fuerza remota con punto desplazado en una viga estirada')
    pt = lambda L: [{'ref': 'r', 'face_set': 'tip', 'kind': 'rigid', 'point': [L + 0.05, 0.0125, 0.0125]}]  # noqa
    loads = [{'reference': 'r', 'force': [0, 0, -P]}]
    a = k.solve_sync(beam_spec(0.5, couplings=pt(0.5), loads=loads,
                               morph=[{'kind': 'translate', 'face_set': ['tip'], 'direction': [1, 0, 0],
                                       'amount': 0.1}]))
    b = k.solve_sync(beam_spec(0.6, couplings=pt(0.6), loads=loads))
    ua, ub = tip(a), tip(b)
    p = a['summary']['connections']['couplings'][0]['point_m']
    return check(abs(ua / ub - 1) < 1e-3 and abs(p[0] - 0.65) < 1e-12,
                 f'punto de referencia 550 → {p[0] * 1e3:.3f} mm; flecha {ua * 1e3:.5f} mm vs malla directa '
                 f'{ub * 1e3:.5f} ({ua / ub - 1:+.1e})')


def case_rom():
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.rom.pod import PODROMBuilder
    print('7. ROM geométrico con un parámetro FFD y una restricción de agujero')
    base = FEMMesh.generate_plate(length=0.2, height=0.1, thickness=0.01, mesh_size=0.006, hole_radius=0.02, order=2)
    spec = plate_spec(0.2, size=0.006, morph={
        'handles': [{'label': 'L', 'kind': 'translate', 'face_set': ['right'], 'direction': [1, 0, 0], 'amount': 0.0},
                    {'label': 'bulto', 'kind': 'ffd', 'box': [[0.02, -0.001, -0.001], [0.18, 0.101, 0.011]],
                     'degree': 2, 'moves': [{'index': [1, 1, 1], 'direction': [0, 1, 0]}], 'amount': 0.0}],
        'anchors': ['left'], 'constraints': [{'label': 'agujero', 'kind': 'hole', 'face_set': ['hole']}]})
    t0 = time.perf_counter()
    b = PODROMBuilder(base, spec, {'E': [180e9, 240e9], 'geo_0': [0.0, 0.04], 'geo_1': [-0.01, 0.01]},
                      {'n_snapshots': 24, 'n_test': 4})
    rom = b.build()
    eu = max(v['error_u'] for v in rom['validation'])
    ev = max(v['error_max_vm'] for v in rom['validation'])
    return check(eu < 1e-3 and ev < 1e-2, f'{rom["r"]} modos, {time.perf_counter() - t0:.0f} s; validación con '
                 f'{len(rom["validation"])} solves completos: error u {eu:.1e}, σvM máx. {ev:.1e}')


def server(S, keep):
    import requests
    from app.design.services.fem.kernel import FEMKernel
    print(f'── Servidor {S}: estudio con parámetro FFD y restricción')
    G, V = f'{S}/api/design/graph', f'{S}/api/design/solver'
    gid = requests.post(f'{G}/', json={'name': 'HITO morphing 11.5', 'tier': 1,
                                       'description': 'validate_morph_features.py'}).json()['id']
    ok = True

    def add(t, label, props):
        return requests.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})

    def run():
        rid = requests.post(f'{V}/{gid}/run', json={})
        if rid.status_code not in (200, 201, 202):
            return rid, None
        rid = rid.json()['run_id']
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 300:
            st = requests.get(f'{V}/{rid}/status').json().get('status')
            if st in ('done', 'failed', 'cancelled'):
                break
            time.sleep(1)
        return st, requests.get(f'{V}/{rid}/results').json()
    try:
        bend = {'label': 'curva', 'kind': 'ffd', 'amount_mm': 4, 'ffd_degree': 2,
                'ffd_points': [{'i': 2, 'j': j, 'k': kk, 'dx': 0, 'dy': 0, 'dz': 1} for j in range(3) for kk in range(3)]}
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 20,
                                       'element_order': 2, 'morphs': [bend],
                                       'morph_constraints': [{'label': 'extremo', 'kind': 'rigid', 'face_set': ['tip']}]})
        ok &= check(geo.status_code in (200, 201), f'GEOMETRY con FFD + restricción → {geo.status_code}')
        geo = geo.json()['node_id']
        mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850}).json()['node_id']
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'}).json()['node_id']
        ld = add('LOAD', 'Carga', {'load_type': 'force', 'magnitude': P, 'unit': 'N', 'dir_x': 0, 'dir_y': 0,
                                   'dir_z': -1}).json()['node_id']
        for s, t, kk in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            requests.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': kk})
        st, res = run()
        s = (res or {}).get('summary') or {}
        mm = (s.get('mesh') or {}).get('morph') or {}
        cons = mm.get('constraints') or [{}]
        # the graph's parametric beam loads / supports node sets (equal nodal shares), as the spec below
        local = FEMKernel().solve_sync(beam_spec(loads=[{'node_set': 'tip', 'force': [0, 0, -P]}],
                                                 morph=[{'label': 'curva', 'kind': 'ffd', 'degree': 2, 'amount': 0.004,
                                                         'moves': [{'index': [2, j, kk], 'direction': [0, 0, 1.0]}
                                                                   for j in range(3) for kk in range(3)]}],
                                                 constraints=[{'label': 'extremo', 'kind': 'rigid',
                                                               'face_set': ['tip']}]))
        same = abs(s.get('max_displacement_mm', 0) - local['summary']['max_displacement_mm']) < 1e-9
        ok &= check(st == 'done' and same and cons[0].get('kind') == 'rigid',
                    f'run por la cola {st}: u máx. {s.get("max_displacement_mm")} mm = local '
                    f'{local["summary"]["max_displacement_mm"]}, residuo rígido «extremo» '
                    f'{cons[0].get("rigid_residual_m", float("nan")):.1e} m')
        requests.put(f'{G}/{gid}/nodes/{geo}', json={'properties': {
            'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 20, 'element_order': 2,
            'morphs': [bend], 'morph_constraints': [{'kind': 'redondo', 'face_set': ['tip']}]}})
        r, _ = run()
        code = r.status_code if hasattr(r, 'status_code') else None
        ok &= check(code == 422, f'restricción de tipo desconocido → {code} ({(r.json() if code else {}).get("error")})')
    finally:
        if not keep:
            requests.delete(f'{G}/{gid}', params={'cascade': 1})
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    from app.design.services.fem.kernel import FEMKernel
    t0 = time.perf_counter()
    ok = True
    if not a.server_only:
        k = FEMKernel()
        ok &= case_ffd(k)
        ok &= case_curve()
        ok &= case_hole(k)
        ok &= case_shape()
        ok &= case_stack(k)
        ok &= case_follow(k)
        ok &= case_rom()
    if a.server:
        ok &= server(a.server.rstrip('/'), a.keep)
    print(f'HITO {"OK" if ok else "FALLA"} ({time.perf_counter() - t0:.0f} s)')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
