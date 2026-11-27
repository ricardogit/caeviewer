"""Hito FASE 11.7 (malla): eliminación de slivers, plantillas de tamaño por rasgo, ensamblajes mallados por sólido.

    python validate_mesh_ng.py [--quick] [--server http://127.0.0.1:8080] [--server-only]

1. Slivers sobre un cubo con los nodos interiores desordenados (T4 / T10): menos tets < 10°, volumen y contorno
   idénticos, determinista.
2. La pasada no empeora la solución: voladizo T10 con los nodos interiores desordenados, flecha vs Timoshenko y σvM
   máxima antes / después.
3. Plantillas: placa CAD (Gmsh OCC, 200 × 100 × 10 mm, agujero Ø 20 mm) a tracción a h = 10 mm, σ_pico / σ_neta
   frente a una malla uniforme h = 2 mm (referencia; Heywood K_tn = 2 + (1 − d/W)³ queda a +1,6 % de ella: placa 3-D)
   y tets de cada malla (``--quick``: sin la referencia, frente a Heywood).
4. Ensamblaje de dos bloques: mallado sólido a sólido (``mesh_geometry`` con la geometría simulada en disco), tamaño
   por sólido, caché por sólido (cambiar un tamaño vuelve a mallar solo ese sólido); los bloques unidos con un tie
   automático = un bloque único (compresión).
"""
import argparse
import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from app.design.services.fem import cad_mesh as cm  # noqa: E402
from app.design.services.fem import sliver as sv  # noqa: E402
from app.design.services.fem import tet_batch as tb  # noqa: E402

FAILS = []


def check(ok, msg):
    print(('  ✓ ' if ok else '  ✗ ') + msg)
    if not ok:
        FAILS.append(msg)


def build_breps(d: Path):
    import gmsh
    from app.gmsh_init import initialize
    initialize()
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        occ = gmsh.model.occ
        gmsh.model.add('plate')
        box = occ.addBox(0, 0, 0, 200, 100, 10)
        cyl = occ.addCylinder(100, 50, -1, 0, 0, 12, 10)
        occ.cut([(3, box)], [(3, cyl)])
        occ.synchronize()
        gmsh.write(str(d / 'plate.brep'))
        gmsh.model.add('asm')
        occ.addBox(0, 0, 0, 40, 20, 10)
        occ.addBox(0, 0, 10, 40, 20, 6)
        occ.synchronize()
        gmsh.write(str(d / 'asm.brep'))
        gmsh.model.add('one')
        occ.addBox(0, 0, 0, 40, 20, 16)
        occ.synchronize()
        gmsh.write(str(d / 'one.brep'))
    finally:
        gmsh.finalize()


def signatures(brep):
    from app.geometry.gmsh_bridge import gmsh_session, gmsh_signatures, import_brep
    with gmsh_session('sig'):
        import_brep(brep)
        gm = gmsh_signatures()
    return {'faces': [{**s, 'solid': s['volume_tag']} for s in gm['surfaces']], 'solids': gm['volumes'],
            'scale': gm['scale']}


def face_at(occ, axis, value, tol=1e-6):
    out = [f"F_{f['index']}" for f in occ['faces']
           if abs(f['centroid'][axis] - value) < tol and f['surface_type'] == 'plane'
           and abs(f['bbox'][axis] - f['bbox'][axis + 3]) < tol]
    return out


def cylinder_faces(occ):
    return [f"F_{f['index']}" for f in occ['faces'] if f['surface_type'] == 'cylinder']


MAT = {'type': 'linear_elastic_isotropic', 'E': 70e9, 'nu': 0.33, 'rho': 2700.0}


def solve_plate(mesh, occ, F=20e3):
    from app.design.services.fem.kernel import FEMKernel
    left, right = face_at(occ, 0, 0.0), face_at(occ, 0, 200.0)
    spec = {'mesh_source': 'inline', 'nodes': mesh.nodes, 'elements': mesh.elements,
            'face_sets': dict(mesh.face_sets), 'physics': ['structural'], 'tier': 2, 'material': MAT,
            'bcs': [{'face_set': left[0], 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': [{'face_set': right[0], 'force': [F, 0, 0]}]}
    r = FEMKernel().solve_sync(spec)
    vm = np.asarray(r['von_mises_nodal'] if 'von_mises_nodal' in r else r['von_mises'])
    hole = np.unique(np.vstack([mesh.face_sets[k] for k in cylinder_faces(occ)]))
    u = np.asarray(r['displacement']).reshape(-1, 3)
    return {'peak': float(vm[hole].max()), 'u_max': float(np.linalg.norm(u, axis=1).max()),
            'n_tets': mesh.n_elements}


def section_1():
    print('── 1. Eliminación de slivers (cubo con nodos interiores desordenados) ──')
    from app.design.services.fem.mesh import FEMMesh
    for order in (1, 2):
        m = FEMMesh.generate_grid(*(np.linspace(0, 1, 7),) * 3, order=order)
        X = m.nodes.copy()
        bnd = np.zeros(len(X), bool)
        bnd[tb.boundary_faces(m.elements)[:, :3].ravel()] = True
        corner = np.zeros(len(X), bool)
        corner[np.unique(m.elements[:, :4])] = True
        inner = np.where(corner & ~bnd)[0]
        X[inner] += np.random.default_rng(3).uniform(-0.06, 0.06, (len(inner), 3))
        if order == 2:
            for k, (a, b) in enumerate(tb.T10_EDGES):
                X[m.elements[:, 4 + k]] = 0.5 * (X[m.elements[:, a]] + X[m.elements[:, b]])
        E = tb.canonicalize(X, m.elements, reorder_mids=False)
        t0 = time.perf_counter()
        X2, E2, fs2, rep = sv.remove_slivers(X, E, m.face_sets)
        secs = time.perf_counter() - t0
        d0, d1 = sv.dihedral_min(X[E[:, :4]]), sv.dihedral_min(X2[E2[:, :4]])
        b0, b1 = tb.boundary_faces(E), tb.boundary_faces(E2)
        same_b = np.allclose(np.sort(X[np.unique(b0[:, :3])], 0), np.sort(X2[np.unique(b1[:, :3])], 0)) \
            and len(b0) == len(b1)
        vol = tb.volumes(X2, E2).sum()
        again = sv.remove_slivers(X, E, m.face_sets)
        det = np.array_equal(again[0], X2) and np.array_equal(again[1], E2)
        check(rep['after']['lt_10'] < 0.5 * rep['before']['lt_10'] and d1.min() > d0.min() and same_b
              and abs(vol - 1) < 1e-12 and det,
              f"T{4 if order == 1 else 10}: tets < 10° {rep['before']['lt_10']} → {rep['after']['lt_10']}, "
              f"diedro mín. {d0.min():.2f}° → {d1.min():.2f}°, volumen {vol - 1:+.1e}, contorno idéntico "
              f"{same_b}, determinista {det} ({rep['edge_removals']} aristas, {rep['flips_23']} 2-3, "
              f"{rep['relocated']} nodos, {secs:.1f} s)")


def section_2():
    print('── 2. La pasada no empeora la solución: voladizo T10 con nodos interiores desordenados ──')
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.fem.mesh import FEMMesh
    L, B, H, P = 0.2, 0.02, 0.02, 1000.0
    m = FEMMesh.generate_grid(np.linspace(0, L, 41), np.linspace(0, B, 5), np.linspace(0, H, 5), order=2)
    X = m.nodes.copy()
    bnd = np.zeros(len(X), bool)
    bnd[tb.boundary_faces(m.elements)[:, :3].ravel()] = True
    corner = np.zeros(len(X), bool)
    corner[np.unique(m.elements[:, :4])] = True
    inner = np.where(corner & ~bnd)[0]
    X[inner] += np.random.default_rng(5).uniform(-1, 1, (len(inner), 3)) * 0.0022
    for k, (a, b) in enumerate(tb.T10_EDGES):
        X[m.elements[:, 4 + k]] = 0.5 * (X[m.elements[:, a]] + X[m.elements[:, b]])
    E = tb.canonicalize(X, m.elements, reorder_mids=False)
    X2, E2, fs2, rep = sv.remove_slivers(X, E, m.face_sets)
    E_, nu = 210e9, 0.3
    I, A, G = B * H ** 3 / 12, B * H, E_ / (2 * (1 + nu))
    timo = P * L ** 3 / (3 * E_ * I) + P * L / (5 / 6 * G * A)
    out = []
    for nodes, els, fs in ((X, E, m.face_sets), (X2, E2, fs2)):
        spec = {'mesh_source': 'inline', 'nodes': nodes, 'elements': els, 'face_sets': dict(fs),
                'physics': ['structural'], 'tier': 2,
                'material': {'type': 'linear_elastic_isotropic', 'E': E_, 'nu': nu, 'rho': 7850.0},
                'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                'loads': [{'face_set': 'x1', 'force': [0, 0, -P]}]}
        r = FEMKernel().solve_sync(spec)
        u = np.asarray(r['displacement']).reshape(-1, 3)
        tip = float(-u[np.unique(np.asarray(fs['x1'])), 2].mean())
        out.append((tip, float(np.max(r['von_mises_nodal']))))
    (t0, s0), (t1, s1) = out
    check(rep['after']['lt_10'] < rep['before']['lt_10'] and abs(t1 / timo - 1) <= abs(t0 / timo - 1) + 1e-3
          and abs(t1 / t0 - 1) < 5e-3,
          f"tets < 10° {rep['before']['lt_10']} → {rep['after']['lt_10']} (diedro mín. {rep['before']['min_deg']:.2f}° → "
          f"{rep['after']['min_deg']:.2f}°): flecha {(t0 / timo - 1) * 100:+.2f} % → {(t1 / timo - 1) * 100:+.2f} % vs "
          f"Timoshenko, σvM máx. {s0 / 1e6:.1f} → {s1 / 1e6:.1f} MPa")


def section_3(d: Path, quick: bool):
    brep = str(d / 'plate.brep')
    occ = signatures(brep)
    print('── 3. Plantillas por rasgo: placa con agujero a tracción (Heywood) ──')
    W, dh, t, F = 100.0, 20.0, 10.0, 20e3
    s_net = F / ((W - dh) * t * 1e-6)
    kt = 2 + (1 - dh / W) ** 3
    rows = {}
    for label, h, tpl in (('h 10, sin plantillas', 10.0, None), ('h 10, agujero 32/vuelta', 10.0, {'hole_per_360': 32}),
                          ('h 10, agujero 48/vuelta', 10.0, {'hole_per_360': 48}),
                          ('uniforme h 2', 2.0, None))[: 3 if quick else 4]:
        with cm._gmsh_lock:
            m, rep, secs = cm.mesh_brep(brep, occ, h, 2, 1e-3, templates=tpl)
        res = solve_plate(m, occ, F)
        rows[label] = (res['peak'] / s_net, res['n_tets'], secs)
        print(f'     {label:26s} σ_pico/σ_neta {res["peak"] / s_net:.3f} ({(res["peak"] / s_net / kt - 1) * 100:+.2f} % '
              f'vs Heywood {kt:.3f}) · {res["n_tets"]:,} tets · {secs:.1f} s')
    if quick:                                        # Heywood only (its own ~1.6 % offset here: 3-D plate)
        e0 = rows['h 10, sin plantillas'][0] / kt - 1
        e1 = rows['h 10, agujero 48/vuelta'][0] / kt - 1
        check(abs(e1) < 0.5 * abs(e0) and abs(e1) < 0.035,
              f'error del pico vs Heywood: {e0 * 100:+.2f} % sin plantilla → {e1 * 100:+.2f} % con 48 por vuelta')
        return
    ref, nref = rows['uniforme h 2'][0], rows['uniforme h 2'][1]
    e0 = rows['h 10, sin plantillas'][0] / ref - 1
    e1 = rows['h 10, agujero 48/vuelta'][0] / ref - 1
    n1 = rows['h 10, agujero 48/vuelta'][1]
    check(abs(e1) < 0.02 and abs(e1) < abs(e0) / 3 and n1 < nref / 3,
          f'pico vs la malla uniforme h 2 (referencia): {e0 * 100:+.2f} % sin plantilla → {e1 * 100:+.2f} % con 48 '
          f'por vuelta, {n1:,} tets frente a {nref:,} (×{nref / n1:.1f} menos)')


def section_4(d: Path):
    print('── 4. Ensamblaje mallado sólido a sólido (tamaño y caché por sólido) ──')
    from app.design.services.fem.kernel import FEMKernel
    import app.geometry.storage as storage
    asm = str(d / 'asm.brep')
    occ = signatures(asm)
    geo = SimpleNamespace(id='asm', name='bloques', version=1, digest='d' * 64, sha256='s' * 64, scale=occ['scale'],
                          units='mm', brep_uri='asm.brep')
    saved = cm._load, storage.data_dir, storage.abs_path
    cm._load = lambda gid: (geo, occ['faces'], occ['solids'])
    storage.data_dir = lambda: d
    storage.abs_path = lambda uri: d / uri
    try:
        t0 = time.perf_counter()
        m1, meta1 = cm.mesh_geometry('asm', 5.0, 2, solid_sizes={'2': 2.5})
        t1 = time.perf_counter() - t0
        sol = {s['solid']: s for s in meta1['solids']}
        check(meta1['n_bodies'] == 2 and len(sol) == 2 and sol[1]['mesh_size'] == 5.0 and sol[2]['mesh_size'] == 2.5
              and not meta1['cache_hit'],
              f"2 sólidos mallados por separado: {sol[1]['n_elements']:,} tets a 5 mm + {sol[2]['n_elements']:,} a "
              f"2,5 mm ({t1:.1f} s)")
        t0 = time.perf_counter()
        _, meta2 = cm.mesh_geometry('asm', 5.0, 2, solid_sizes={'2': 3.0})
        sol2 = {s['solid']: s for s in meta2['solids']}
        check(sol2[1]['cache_hit'] and not sol2[2]['cache_hit'],
              f'tamaño del sólido 2 → 3 mm: sólido 1 desde la caché, solo el 2 se vuelve a mallar '
              f'({time.perf_counter() - t0:.1f} s)')
        m3, meta3 = cm.mesh_geometry('asm', 5.0, 2, solid_sizes={'2': 2.5})
        same = hashlib.sha256(m3.nodes.tobytes() + m3.elements.tobytes()).digest() == \
            hashlib.sha256(m1.nodes.tobytes() + m1.elements.tobytes()).digest()
        check(meta3['cache_hit'] and same, 'mismos tamaños otra vez: todo desde la caché, malla idéntica')
        top = face_at(occ, 2, 16.0)
        bot = face_at(occ, 2, 0.0)
        p = 10e6

        def run(mesh, top, bot, ties):
            spec = {'mesh_source': 'inline', 'nodes': mesh.nodes, 'elements': mesh.elements,
                    'face_sets': dict(mesh.face_sets), 'physics': ['structural'], 'tier': 2, 'material': MAT,
                    'bcs': [{'face_set': bot, 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                    'loads': [{'face_set': top, 'pressure': p}], **({'ties': ties} if ties else {})}
            r = FEMKernel().solve_sync(spec)
            u = np.asarray(r['displacement']).reshape(-1, 3)
            return float(-u[np.unique(mesh.face_sets[top]), 2].mean())
        ua = run(m1, top[0], bot[0], [{'auto': True}])
        one = str(d / 'one.brep')
        occ1 = signatures(one)
        with cm._gmsh_lock:
            mo, _, _ = cm.mesh_brep(one, occ1, 2.5, 2, 1e-3)
        uo = run(mo, face_at(occ1, 2, 16.0)[0], face_at(occ1, 2, 0.0)[0], None)
        check(abs(ua / uo - 1) < 5e-3, f'bloques unidos por tie = bloque único: acortamiento {ua * 1e6:.4f} µm vs '
                                      f'{uo * 1e6:.4f} µm ({(ua / uo - 1) * 100:+.3f} %)')
    finally:
        cm._load, storage.data_dir, storage.abs_path = saved


def section_5(server: str):
    print('── 5. Servidor: GEOMETRY con plantillas y tamaños por sólido (esquema) ──')
    import requests
    G = f'{server}/api/design/graph'
    gid = requests.post(f'{G}/', json={'name': 'HITO 11.7 malla', 'tier': 1}).json()['id']
    try:
        ok = requests.post(f'{G}/{gid}/nodes', json={'node_type': 'GEOMETRY', 'label': 'pieza', 'properties': {
            'mesh_templates': True, 'mesh_hole_per_360': 24, 'mesh_chamfer_across': 0,
            'solid_mesh_sizes': [{'solid': 2, 'mesh_size_mm': 1.5}]}})
        bad = requests.post(f'{G}/{gid}/nodes', json={'node_type': 'GEOMETRY', 'label': 'mal', 'properties': {
            'mesh_templates': True, 'mesh_hole_per_360': 200}})
        fields = [f['key'] for f in bad.json().get('fields') or []] if bad.status_code == 422 else []
        check(ok.status_code == 201 and bad.status_code == 422 and 'mesh_hole_per_360' in fields,
              f'nodo válido {ok.status_code}, 200 elementos por vuelta → {bad.status_code} en mesh_hole_per_360')
    finally:
        requests.delete(f'{G}/{gid}', params={'cascade': 1})


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--server', default=None)
    ap.add_argument('--server-only', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    if a.server_only:
        section_5(a.server or 'http://127.0.0.1:8080')
        print('HITO OK' if not FAILS else f'HITO: {len(FAILS)} comprobación(es) fallan')
        return 1 if FAILS else 0
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        build_breps(d)
        section_1()
        section_2()
        section_3(d, a.quick)
        section_4(d)
    if a.server:
        section_5(a.server)
    print(f'({time.perf_counter() - t0:.0f} s)')
    print('HITO OK' if not FAILS else f'HITO: {len(FAILS)} comprobación(es) fallan')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
