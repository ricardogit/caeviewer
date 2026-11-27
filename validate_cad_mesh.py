"""Hito: CAD mesher robustness on the example parts (cad_mesh.mesh_brep, MESHER_VERSION 8).

    python validate_cad_mesh.py [--dir data/face_bridge_spike] [--order 2] [--part Cuerpo]

Every *.brep of the directory is meshed in its own subprocess (a Gmsh crash cannot stop the run) at the default size
(~15 000 tets) with the face signatures taken from Gmsh itself (the bridge is then the identity; no pythonOCC / DB).
Checks per part: mesh produced or a CAD error naming faces, |V_mesh / V_CAD − 1| < 0.2 %, no inverted T10, every
CAD face has a face set unless absorbed by a compound, bitwise determinism (2 runs). Measured 2026-11-25 (Windows,
Gmsh 4.15.2): 6 of 7 parts mesh (before: 4, all with straight T10), volumes −0.03 … +0.023 %; "tapa entredos" is
reported (faces #20 / #34 overlap the coincident cylinder face 63: a double sheet in the B-rep).
Wall-thickness limit (MESHER_VERSION 6; ``--no-thin`` = reference without it): tets ×1.4–1.8 (Cuerpo 47K → 83K,
impeller 27K → 47K, árbol unchanged), thin walls get 1.4–2.0 T10 layers (target 2, budget 3× the uniform count).
Sliver removal (FASE 11.7, 2026-11-26): tets < 5° Cuerpo 418 → 178, Cuerpo con soporte 429 → 184, Pedestal 350 → 277,
Pedestalx 85 → 41, impeller 4 → 0, árbol 5 → 0; the check requires no part to get worse.
"""
import argparse
import json
import os
import subprocess
import sys

CHILD = r'''
import hashlib, json, sys
sys.path.insert(0, {root!r})
from app.design.services.fem import cad_mesh as cm
from app.design.services.fem import mesh_repair as mr
from app.design.services.fem.tet_batch import volumes
from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
brep, order = {brep!r}, {order}
if {no_thin}:
    cm.THIN_BUDGET = 1.0       # reference run: no thin-wall refinement
with gmsh_session('sig') as g:
    import_brep(brep)
    gm = gmsh_signatures()
    vol = sum(g.model.occ.getMass(3, t) for _, t in g.model.getEntities(3))
occ = {{'faces': [{{**s, 'solid': s['volume_tag']}} for s in gm['surfaces']], 'solids': gm['volumes'],
        'scale': gm['scale']}}
h = min((vol / (cm.REGULAR_TET * cm.DEFAULT_TARGET_TETS)) ** (1 / 3), gm['scale'] / 8)
out = {{'h': h}}
try:
    hashes = []
    for _ in range(2):
        mesh, rep, secs = cm.mesh_brep(brep, occ, h, order, 1e-3)
        hashes.append(hashlib.sha256(mesh.nodes.tobytes() + mesh.elements.tobytes()).hexdigest())
    v = float(volumes(mesh.nodes, mesh.elements).sum()) * 1e9
    out.update(ok=True, secs=secs, n_tets=mesh.n_elements, volume_err=v / vol - 1,
               deterministic=hashes[0] == hashes[1],
               invalid_t10=int(mr.invalid_t10(mesh.nodes, mesh.elements).sum()) if order == 2 else 0,
               missing_faces=len(gm['surfaces']) - len(mesh.face_sets) - len(rep['absorbed_faces']),
               straightened=rep.get('straightened_t10', 0), repair=rep['repair'], quality=rep['quality'],
               thickness=rep.get('thickness'), slivers=rep.get('slivers'),
               narrow=[(f['face'], round(f['width_m'] * 1e3, 3), f['needles']) for f in rep.get('narrow_faces', [])][:4])
except cm.CADMeshError as e:
    out.update(ok=False, cad_error=str(e))
print('RESULT ' + json.dumps(out))
'''


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', default='data/face_bridge_spike')
    ap.add_argument('--order', type=int, default=2)
    ap.add_argument('--part', default=None)
    ap.add_argument('--no-thin', action='store_true', help='reference without the wall-thickness limit')
    a = ap.parse_args()
    root = os.path.dirname(os.path.abspath(__file__))
    parts = sorted(f for f in os.listdir(a.dir) if f.endswith('.brep') and (not a.part or f.startswith(a.part)))
    fails = 0
    for p in parts:
        code = CHILD.format(root=root, brep=os.path.abspath(os.path.join(a.dir, p)), order=a.order, no_thin=a.no_thin)
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=1800,
                           env={**os.environ, 'OPENBLAS_NUM_THREADS': '1'})
        line = next((x for x in r.stdout.splitlines() if x.startswith('RESULT ')), None)
        if line is None:
            print(f'✗ {p}: crash (rc {r.returncode}) {r.stderr[-300:]}')
            fails += 1
            continue
        res = json.loads(line[7:])
        if not res['ok']:
            print(f'· {p}: CAD reportado — {res["cad_error"][:160]}')
            continue
        sv = res.get('slivers') or {'before': {'lt_5': 0}, 'after': {'lt_5': 0}}
        ok = (abs(res['volume_err']) < 2e-3 and res['deterministic'] and not res['invalid_t10']
              and res['missing_faces'] == 0 and sv['after']['lt_5'] <= sv['before']['lt_5'])
        fails += not ok
        q, rp = res['quality'], res['repair']
        mark = '✓' if ok else '✗'
        print(f'{mark} {p}: {res["n_tets"]:,} tets en {res["secs"]:.1f} s · V {100 * res["volume_err"]:+.3f} % · '
              f'determinista {res["deterministic"]} · T10 enderezados {res["straightened"]} · diedro mín. '
              f'{q["dihedral_min_deg"]:.2f}° ({q["n_dihedral_lt_5"]} < 5°) · rondas {rp["rounds"]}, curvas '
              f'{rp["local_size_curves"]}, MeshAdapt {rp["meshadapt_faces"]}, compuestos {rp["compounds"]}')
        sv = res.get('slivers')
        if sv:
            print(f'     slivers < 5°: {sv["before"]["lt_5"]} → {sv["after"]["lt_5"]} (< 10°: {sv["before"]["lt_10"]} → '
                  f'{sv["after"]["lt_10"]}) · intercambios 2-3 {sv["flips_23"]}, aristas retiradas {sv["edge_removals"]}, '
                  f'nodos recolocados {sv["relocated"]}' + (f' · caras estrechas {res["narrow"]}' if res['narrow'] else ''))
        th = res.get('thickness')
        if th:
            print(f'     paredes delgadas: {th["faces"]} caras, t mín. {th["min_thickness"]:.2f} mm, tamaño mín. '
                  f'{th["min_size"]:.2f} mm, capas mín. {th["layers_min"]} (objetivo {th["layers"]})'
                  + (f', limitado por presupuesto ×{th["scale"]}' if th['budget_limited'] else ''))
    print('HITO OK' if not fails else f'HITO: {fails} pieza(s) fallan')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
