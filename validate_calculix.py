"""Hito: the exported .inp decks run in CalculiX (ccx 2.24, Docker) and reproduce the kernel.

    docker build -t caeviewer-ccx -f docker/calculix.Dockerfile .
    python validate_calculix.py [--image caeviewer-ccx] [--keep DIR]

Each case: kernel run → write_deck(.inp) + *NODE PRINT U → ccx → last displacement block of the .dat (printed with
~7 digits, so "exact" means ≤ 1e-6) compared node by node with the kernel. Same model → print precision; ties
(node to surface) and contact (penalty) are other methods than the kernel's dual mortar → their own tolerance;
*DISTRIBUTING uses CalculiX's tributary weights (kernel: lumped area) → 0.2 % on a remote moment.
Measured and NOT reproduced by CalculiX (the deck header lists them, `export_deck._calculix_limits`): bolts (B31 with
a circular section is rejected; expanded beams do not connect to coupling reference nodes), rotational springs
(ignored), *BOUNDARY and elements on a *DISTRIBUTING reference node (ignored / singular).
"""
import argparse
import os
import subprocess
import sys
import tempfile

import numpy as np


def read_dat(path):
    blocks, cur = [], None
    for line in open(path, errors='replace'):
        if 'displacements' in line:
            cur = {}
            blocks.append(cur)
            continue
        f = line.split()
        if cur is not None and len(f) == 4:
            try:
                cur[int(f[0])] = [float(x) for x in f[1:]]
            except ValueError:
                cur = None
    return blocks


def cases():
    from validate_export import assembly_cases, beam
    from app.design.services.fem.mesh import FEMMesh
    bm = FEMMesh.generate_grid(np.linspace(0, .2, 11), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=2)

    def inline(**kw):
        s = {'mesh_source': 'inline', 'nodes': bm.nodes.tolist(), 'elements': bm.elements.tolist(),
             'face_sets': {k: np.asarray(v).tolist() for k, v in bm.face_sets.items()},
             'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850.0},
             'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}], 'loads': [], 'tier': 2}
        s.update(kw)
        return s
    tip = {'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid', 'point': [.21, .01, .01]}
    asm = assembly_cases()
    exact = 1e-6
    return [
        ('viga T10: fuerza + presión + gravedad', beam(loads=[{'face_set': 'tip', 'force': [0, 300, -1000]},
                                                              {'face_set': 'z1', 'pressure': 2e4},
                                                              {'gravity': [0, 0, -9.81]}]), exact),
        ('viga T4', beam(order=1), exact),
        ('rígido: fuerza remota excéntrica', inline(loads=[{'reference': 'tip', 'force': [0, 0, -300]}],
                                                    couplings=[tip]), exact),
        ('rígido: momento remoto', inline(loads=[{'reference': 'tip', 'moment': [2, 1, 1]}], couplings=[tip]), exact),
        ('rígido: desplazamiento y giro remotos', inline(
            bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                 {'reference': 'tip', 'dofs': [2, 3], 'values': [-1e-4, 1e-3]}], couplings=[tip]), exact),
        ('rígido sobre cara con apoyo parcial', inline(
            bcs=[{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                 {'face_set': 'y0', 'dofs': [1], 'values': [0]}],
            loads=[{'reference': 'tip', 'force': [0, 0, -300]}], couplings=[tip]), 2e-4),
        ('muelle a tierra y entre dos rígidos', inline(
            loads=[{'face_set': 'x1', 'force': [0, 0, -300]}],
            couplings=[{'ref': 'tip', 'face_set': 'x1', 'kind': 'rigid'},
                       {'ref': 'mid', 'face_set': 'y1', 'kind': 'rigid'}],
            connectors=[{'kind': 'spring', 'a': 'tip', 'b': 'mid', 'stiffness': [0, 0, 2e6, 0, 0, 0]},
                        {'kind': 'spring', 'a': 'tip', 'b': None, 'stiffness': [1e6, 1e6, 1e6, 0, 0, 0]}]), exact),
        ('distribuido: fuerza remota', inline(loads=[{'reference': 'tip', 'force': [0, 0, -300]}],
                                              couplings=[dict(tip, kind='distributing')]), 5e-4),
        ('distribuido: momento remoto', inline(loads=[{'reference': 'tip', 'moment': [2, 1, 1]}],
                                               couplings=[{'ref': 'tip', 'face_set': 'x1',
                                                           'kind': 'distributing'}]), 3e-3),
        (asm[2][0], asm[2][1], 5e-4),
        (asm[3][0], asm[3][1], 5e-4),
        (asm[4][0], asm[4][1], 5e-3),
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', default='caeviewer-ccx')
    ap.add_argument('--keep')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    from app.design.services.fem.export_deck import write_deck
    from app.design.services.fem.kernel import FEMKernel
    d = a.keep or tempfile.mkdtemp(prefix='ccx_')
    os.makedirs(d, exist_ok=True)
    ok = True
    print('Mazos .inp exportados → CalculiX (Docker) → desplazamientos vs el kernel')
    for i, (name, spec, tol) in enumerate(cases()):
        k = FEMKernel()
        res = k.solve_sync(spec)
        mesh, _ = k._build_mesh(spec)
        ref = np.asarray(res['displacement']).reshape(-1, 3)
        deck = write_deck(mesh, spec, 'inp', name).replace('*END STEP', '*NODE PRINT, NSET=NALL\nU\n*END STEP')
        key = f'case{i}'
        open(os.path.join(d, key + '.inp'), 'w', encoding='utf-8', newline='\n').write(deck)
        r = subprocess.run(['docker', 'run', '--rm', '-v', f'{os.path.abspath(d)}:/work', '-e', 'OMP_NUM_THREADS=1',
                            a.image, '/opt/conda/bin/ccx', '-i', key], capture_output=True, text=True,
                           env=dict(os.environ, MSYS_NO_PATHCONV='1'))
        blocks = read_dat(os.path.join(d, key + '.dat')) if r.returncode == 0 else []
        if not blocks:
            errs = [ln.strip() for ln in r.stdout.splitlines() if 'ERROR' in ln][:2]
            print(f'   ✗ {name}: ccx exit {r.returncode} {errs}')
            ok = False
            continue
        u = np.array([blocks[-1][n + 1] for n in range(len(ref))])
        e = float(np.abs(u - ref).max() / np.abs(ref).max())
        good = e <= tol
        ok &= good
        print(f'   {"✓" if good else "✗"} {name}: |u| máx {np.linalg.norm(u, axis=1).max() * 1e3:.6g} mm, '
              f'error {e:.1e} (tolerancia {tol:.0e})')
    print('HITO OK' if ok else 'HITO FALLA')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
