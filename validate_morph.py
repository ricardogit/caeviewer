"""Hito: geometric parameters by RBF mesh morphing (fem/morph.py) and in the POD ROM.

    python validate_morph.py [--quick]

1. Beam 500×25×25 mm T10, tip load 1 kN: length and depth changed by morphing (translate the tip face, offset the
   top face; an exact affine map of the mesh) vs meshing the changed beam directly (generate_cantilever picks other
   cross-section divisions: 1e-4 discretization difference) and vs Timoshenko (T10 −0.6 %, as the FASE 2 hito).
2. Plate 200×100×10 mm with a Ø40 hole (6 mm elements), tension 10 MPa: hole radius 15 / 25 / 30 mm by offsetting the
   hole face vs a plate meshed with that radius at 6 mm and at 2.5 mm (reference, ~90K nodes) — peak σvM at the hole.
   Measured 2026-11-25: morph −0.8 % / −0.1 % (r 15 / 30) vs the reference, the direct 6 mm mesh −2.8 % / −1.6 %:
   the morphed mesh keeps the number of elements around the hole. Volume error ≤ 1.5e-6.
3. Geometric ROM: beam with E, L and h varied (2 geometric parameters, 9×9 Chebyshev grid of reduced operators):
   validation vs full solves, evaluation time, tip deflection vs Timoshenko across the box.
"""
import argparse
import sys
import time

import numpy as np

E, NU, P = 210e9, 0.3, 1000.0


def timoshenko(L, b, h):
    inertia = b * h ** 3 / 12
    G = E / (2 * (1 + NU))
    k = 10 * (1 + NU) / (12 + 11 * NU)
    return P * L ** 3 / (3 * E * inertia) + P * L / (k * G * b * h)


def beam_spec(L=0.5, h=0.025, morph=None, n=20):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': L, 'width': 0.025, 'height': h, 'n_along_length': n, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850},
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'tip', 'force': [0, 0, -P]}]}
    if morph:
        s['morph'] = {'handles': morph}
    return s


def tip(res):
    u = np.asarray(res['displacement'])
    nodes = np.asarray(res['nodes'])
    at_tip = np.isclose(nodes[:, 0], nodes[:, 0].max())
    return -u[at_tip, 2].mean()


def plate_spec(r, morph=None, size=0.006):
    s = {'mesh_source': 'plate', 'tier': 1,
         'mesh_params': {'length': 0.2, 'height': 0.1, 'thickness': 0.01, 'mesh_size': size, 'hole_radius': r,
                         'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850},
         'bcs': [{'face_set': 'left', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'right', 'pressure': -10e6}]}
    if morph is not None:
        s['morph'] = {'handles': [{'label': 'r', 'kind': 'normal', 'face_set': ['hole'], 'amount': morph}]}
    return s


def hole_peak(res, r):
    X = np.asarray(res['nodes'])
    vm = np.asarray(res['von_mises_nodal'])
    near = np.hypot(X[:, 0] - 0.1, X[:, 1] - 0.05) < r + 0.004
    return vm[near].max()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.fem import tet_batch as tb
    k = FEMKernel()
    ok = True

    print('1. Viga: morphing de L y h frente a malla directa y Timoshenko')
    for L, h in ((0.4, 0.025), (0.6, 0.025), (0.5, 0.02), (0.6, 0.03)):
        handles = []
        if L != 0.5:
            handles.append({'label': 'L', 'kind': 'translate', 'face_set': ['tip'], 'direction': [1, 0, 0],
                            'amount': L - 0.5})
        if h != 0.025:
            handles.append({'label': 'h', 'kind': 'normal', 'face_set': ['z1'], 'amount': h - 0.025})
        dm, dd = tip(k.solve_sync(beam_spec(morph=handles))), tip(k.solve_sync(beam_spec(L, h)))
        t = timoshenko(L, 0.025, h)
        good = abs(dm / dd - 1) < 1e-3 and abs(dm / t - 1) < 0.01
        ok &= good
        print(f'   {"✓" if good else "✗"} L {L * 1e3:.0f} h {h * 1e3:.0f} mm: morph {dm * 1e3:.5f} mm · directa '
              f'{dd * 1e3:.5f} ({dm / dd - 1:+.1e}) · Timoshenko {t * 1e3:.5f} ({dm / t - 1:+.2%})')

    print('2. Placa con agujero: radio por morphing frente a placas malladas con ese radio (6 mm y referencia 2,5 mm)')
    for r in ((0.03,) if a.quick else (0.015, 0.025, 0.03)):
        rm = k.solve_sync(plate_spec(0.02, morph=0.02 - r))
        sm, sd = hole_peak(rm, r), hole_peak(k.solve_sync(plate_spec(r)), r)
        sr = hole_peak(k.solve_sync(plate_spec(r, size=0.0025)), r)
        vm_ = float(tb.volumes(np.asarray(rm['nodes']), np.asarray(rm['elements'])).sum())
        vex = 0.2 * 0.1 * 0.01 - np.pi * r ** 2 * 0.01
        good = abs(sm / sr - 1) < 0.015 and abs(vm_ / vex - 1) < 1e-4
        ok &= good
        mm = rm['summary']['mesh']['morph']
        print(f'   {"✓" if good else "✗"} r {r * 1e3:.0f} mm: σvM máx. en el agujero: morph {sm / 1e6:.2f} MPa '
              f'({sm / sr - 1:+.2%}) · directa 6 mm {sd / 1e6:.2f} ({sd / sr - 1:+.2%}) · referencia {sr / 1e6:.2f} · '
              f'volumen {vm_ / vex - 1:+.1e} · elemento más deformado ×{mm["min_volume_ratio"]:.2f}')

    print('3. ROM geométrico: E, L, h (rejilla 9×9 de operadores reducidos)')
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.rom.pod import PODROMBuilder, evaluate_arrays
    base = FEMMesh.generate_cantilever(length=0.5, width=0.025, height=0.025, n_along_length=20, order=2)
    spec = beam_spec(morph=[{'label': 'L', 'kind': 'translate', 'face_set': ['tip'], 'direction': [1, 0, 0],
                             'amount': 0.0}, {'label': 'h', 'kind': 'normal', 'face_set': ['z1'], 'amount': 0.0}])
    t0 = time.perf_counter()
    b = PODROMBuilder(base, spec, {'E': [180e9, 240e9], 'geo_0': [-0.1, 0.2], 'geo_1': [-0.005, 0.01]},
                      {'n_snapshots': 30, 'n_test': 3 if a.quick else 8})
    rom = b.build()
    eu = max(v['error_u'] for v in rom['validation'])
    ev_ = max(v['error_max_vm'] for v in rom['validation'])
    good = eu < 1e-3 and ev_ < 1e-3
    ok &= good
    print(f'   {"✓" if good else "✗"} {rom["r"]} modos, construcción {time.perf_counter() - t0:.1f} s; validación '
          f'({len(rom["validation"])} solves): error u {eu:.1e}, σvM máx. {ev_:.1e}')
    times = []
    for L, h in ((0.4, 0.02), (0.55, 0.03), (0.7, 0.035)):
        q = b.full_params({'geo_0': L - 0.5, 'geo_1': h - 0.025})
        t1 = time.perf_counter()
        ev = evaluate_arrays(rom, q)
        times.append((time.perf_counter() - t1) * 1e3)
        t = timoshenko(L, 0.025, h)
        print(f'     L {L * 1e3:.0f} h {h * 1e3:.0f} mm: ROM {ev["max_displacement_m"] * 1e3:.4f} mm vs Timoshenko '
              f'{t * 1e3:.4f} ({ev["max_displacement_m"] / t - 1:+.2%})')
    print(f'     evaluación {np.median(times):.1f} ms (mediana)')
    print('HITO OK' if ok else 'HITO FALLA')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
