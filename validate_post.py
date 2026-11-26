"""Hito FASE 11.2 — decision-oriented post-processing.

Local (known truths):
  1. Interpolation of a run's field at arbitrary points (comparison on another mesh): T4 linear and T10 quadratic
     fields exact, the run compared with itself through the interpolation path gives 0.
  2. Exact comparison (same mesh): a load ×4 gives Δσ = ¾ σ node by node.
  3. Interpolated comparison: the same cantilever on two meshes differs by the discretisation only.
  4. Hot spots on a plate with a hole in tension: the two peaks at the hole (θ = ±90°) are found as two hot spots on
     the face 'hole', peak / net-section stress vs Heywood K_tn = 2 + (1 − d/W)³; local convergence between two
     meshes; safety factor = σy / peak.
  5. Self-contained HTML report: one file, no network resource, surface embedded.
Server (--server): beam study with RESULT targets → two meshes + a second version (other height) through the job
queue → hot spots with the mesh-convergence reference, comparison exact / interpolated (+ /surface?against=),
dashboard lights per version, history with the varying inputs, HTML report from the API.

    python validate_post.py [--server http://127.0.0.1:8080] [--keep]
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import tempfile
import time
import types

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')

OK = True


def check(cond, msg):
    global OK
    OK &= bool(cond)
    print(f"   {'OK   ' if cond else 'FALLA'} {msg}")


def solved(spec, d, name):
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.post.data import RunData
    res = FEMKernel().solve_sync(spec)
    FEMKernel()._save_results(name, res, types.SimpleNamespace(config={'SOLVER_DATA_DIR': d}))
    return RunData(os.path.join(d, f'{name}.h5')), res


def beam(n, load=-1000.0, order=2):
    from app.design.services.fem.mesh import FEMMesh
    m = FEMMesh.generate_grid(np.linspace(0, .2, n + 1), np.linspace(0, .02, 3), np.linspace(0, .02, 3), order=order)
    return {'mesh_source': 'inline', 'nodes': m.nodes.tolist(), 'elements': m.elements.tolist(),
            'face_sets': {k: np.asarray(v).tolist() for k, v in m.face_sets.items()}, 'physics': ['structural'],
            'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850.0}, 'tier': 2,
            'bcs': [{'face_set': 'x0', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
            'loads': [{'face_set': 'x1', 'force': [0, 0, load]}]}


def local():
    from app.design.services.fem.mesh import FEMMesh
    from app.design.services.post import compare as cmp, hotspots as hsp, report_html as rh
    d = tempfile.mkdtemp(prefix='post_')

    print('── 1. Interpolación entre mallas ───────────────────────────────────────')
    rng = np.random.default_rng(1)
    for order, f, lab in ((1, lambda X: 1 + 2 * X[:, 0] - X[:, 1] + 3 * X[:, 2], 'T4 lineal'),
                          (2, lambda X: X[:, 0] ** 2 - 2 * X[:, 1] * X[:, 2] + X[:, 2] + 1, 'T10 cuadrático')):
        m = FEMMesh.generate_grid(np.linspace(0, 1, 7) ** 1.3, np.linspace(0, .5, 4), np.linspace(0, .5, 4), order=order)
        src = types.SimpleNamespace(nodes=m.nodes, elements=m.elements)
        pts = rng.uniform([0, 0, 0], [1, .5, .5], (20000, 3))
        t0 = time.perf_counter()
        vals, dist = cmp.interpolate(src, pts, {'f': f(m.nodes)})
        err = np.abs(vals['f'] - f(pts)).max()
        check(err < 1e-11 and dist.max() == 0, f'{lab}: error {err:.1e} en 20 000 puntos ({time.perf_counter() - t0:.2f} s)')

    rd8, _ = solved(beam(8), d, 'b8')
    rd16, _ = solved(beam(16), d, 'b16')
    rd16x4, _ = solved(beam(16, -4000.0), d, 'b16x4')
    self_cmp = cmp.compare(rd16, rd16, same_mesh=False)
    check(self_cmp['info']['max_rel_d_vm'] < 1e-9 and self_cmp['info']['outside_fraction'] == 0,
          f"run contra sí mismo por interpolación: max|Δσ|/σ {self_cmp['info']['max_rel_d_vm']:.1e}")

    print('── 2. Comparación exacta (misma malla) ────────────────────────────────')
    c = cmp.compare(rd16x4, rd16, same_mesh=True)
    idx = rd16.surface_nodes
    e = np.abs(c['d_vm'] - 0.75 * rd16x4.vm[idx]).max() / rd16x4.vm.max()
    check(c['info']['mode'] == 'exact' and e < 1e-12, f'carga ×4: Δσ = ¾ σ nodo a nodo, error {e:.1e}')

    print('── 3. Comparación interpolada (otra malla) ────────────────────────────')
    c = cmp.compare(rd16, rd8, same_mesh=False)
    tip = np.abs(rd16.u[:, 2]).max()
    du = np.abs(c['d_u'][:, 2]).max() / tip
    check(c['info']['mode'] == 'interpolated' and c['info']['outside_fraction'] == 0 and du < 0.01,
          f'voladizo n 16 vs 8: |Δu_z| máx {du * 100:.3f} % de la flecha, max|Δσ| '
          f"{c['info']['max_rel_d_vm'] * 100:.1f} % (empotramiento singular)")

    print('── 4. Puntos calientes: placa con agujero a tracción (Heywood) ─────────')
    W, L, t, r, F = 0.1, 0.2, 0.01, 0.01, 10e3
    out = {}
    for h in (0.004, 0.002):
        spec = {'mesh_source': 'plate', 'mesh_params': {'length': L, 'height': W, 'thickness': t, 'mesh_size': h,
                                                        'hole_radius': r, 'order': 2},
                'physics': ['structural'], 'tier': 2,
                'material': {'type': 'linear_elastic_isotropic', 'E': 70e9, 'nu': 0.33, 'rho': 2700.0},
                'bcs': [{'face_set': 'left', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
                'loads': [{'face_set': 'right', 'force': [F, 0, 0]}]}
        from app.design.services.fem.kernel import FEMKernel
        rd, _ = solved(spec, d, f'plate{h}')
        mesh, _ = FEMKernel()._build_mesh(spec)
        res = hsp.find(rd, face_sets=dict(mesh.face_sets))
        hsp.assess(res, 250e6, 'σy')
        out[h] = (rd, res)
    rd, res = out[0.002]
    hs = res['hotspots']
    s_nom = F / ((W - 2 * r) * t)
    kt = 2 + (1 - 2 * r / W) ** 3
    top2 = hs[:2]
    ys = sorted(h['point_mm'][1] for h in top2)
    at_hole = all(h['face'] == 'hole' for h in top2)
    check(at_hole and abs(ys[0] - (W / 2 - r) * 1e3) < 0.5 and abs(ys[1] - (W / 2 + r) * 1e3) < 0.5,
          f"2 puntos calientes en la cara 'hole' a θ = ±90° (y = {ys[0]:.2f}, {ys[1]:.2f} mm)")
    ratio = top2[0]['value_pa'] / s_nom
    check(abs(ratio / kt - 1) < 0.03, f'σ_pico / σ_neta = {ratio:.3f} vs Heywood {kt:.3f} ({(ratio / kt - 1) * 100:+.2f} %)')
    check(abs(top2[0]['safety_factor'] - 250e6 / top2[0]['value_pa']) < 1e-12,
          f"FS = σy / pico = {top2[0]['safety_factor']:.3f}")
    hsp.convergence(res, out[0.004][0], {'run_id': 'h4'})
    ch = res['hotspots'][0]['convergence']
    coarse = out[0.004][1]['hotspots'][0]['value_pa']
    e4, e2 = coarse / s_nom / kt - 1, ratio / kt - 1
    # the reference is the coarse run's own peak there, and the change is the gap between the two peaks
    gap = (top2[0]['value_pa'] - coarse) / top2[0]['value_pa']
    check(ch is not None and abs(ch['ref_value_mpa'] * 1e6 / coarse - 1) < 0.01 and abs(ch['change'] - gap) < 0.01
          and ch['converged'] == (abs(ch['change']) < hsp.CONVERGED_TOL),
          f"convergencia local h 4 → 2 mm: cambio {ch['change'] * 100:+.2f} % ({'✓' if ch['converged'] else '✗ sin converger'}); "
          f"Heywood: h 4 {e4 * 100:+.2f} %, h 2 {e2 * 100:+.2f} %")

    print('── 5. Informe HTML autónomo ───────────────────────────────────────────')
    import datetime
    run = types.SimpleNamespace(summary={}, environment={}, provenance={}, hash='0' * 64, mesh_hash=None,
                                result_hash=None, created_at=datetime.datetime.now(), purpose='run', graph_version=1,
                                parent_run_id=None, parameter_delta={}, solver_config={})
    html = rh.build(run, rd, None, {'max_vm_mpa': rd.vm.max() / 1e6}, res, {})
    script = html.split('<script>')[1]
    check(html.startswith('<!doctype html>') and 'http' not in script and 'src=' not in html,
          f'un archivo, sin recursos externos, {len(html) / 1e6:.2f} MB ({len(rd.tris)} triángulos)')


def parse_pack(buf):
    n = struct.unpack('<I', buf[:4])[0]
    return json.loads(buf[4:4 + n])


def server(S, keep, timeout=300):
    import requests
    G, V, P = f'{S}/api/design/graph', f'{S}/api/design/solver', f'{S}/api/design/post'
    print('── 6. Servidor: estudio, dos mallas, segunda versión (cola) ───────────')
    gid = requests.post(f'{G}/', json={'name': 'HITO F11.2 postproceso', 'tier': 1}).json()['id']
    v2id = None
    try:
        def add(t, label, props):
            return requests.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props}).json()['node_id']
        geo = add('GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25, 'n_div': 10,
                                       'element_order': 2, 'tier': 1})
        mat = add('MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850,
                                        'yield_strength': 250e6})
        bc = add('BC', 'Empotramiento', {'bc_type': 'fixed'})
        ld = add('LOAD', 'Carga', {'load_type': 'force', 'magnitude': 1000, 'unit': 'N', 'dir_x': 0, 'dir_y': 0, 'dir_z': -1})
        r422 = requests.post(f'{G}/{gid}/nodes', json={'node_type': 'RESULT', 'label': 'x',
                                                      'properties': {'target_min_sf': 0.5}})
        check(r422.status_code == 422, f'objetivo inválido (FS mínimo 0.5 < 1) → {r422.status_code}')
        add('RESULT', 'Objetivos', {'target_max_u_mm': 6.0, 'target_min_sf': 1.5, 'target_max_mass_kg': 2.5})
        for s, t, k in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            requests.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': k})

        def run(graph):
            rid = requests.post(f'{V}/{graph}/run', json={}).json()['run_id']
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < timeout:
                st = requests.get(f'{V}/{rid}/status').json().get('status')
                if st in ('done', 'failed', 'cancelled'):
                    break
                time.sleep(0.5)
            check(st == 'done', f'run {rid[:8]} {st} ({time.perf_counter() - t0:.1f} s)')
            return rid

        coarse = run(gid)
        requests.put(f'{G}/{gid}/nodes/{geo}', json={'properties': {'shape': 'beam', 'length_mm': 500, 'width_mm': 25,
                                                                    'height_mm': 25, 'n_div': 20, 'element_order': 2,
                                                                    'tier': 1}})
        fine = run(gid)
        v2 = requests.post(f'{G}/{gid}/versions', json={'note': 'canto 30 mm'}).json()
        v2id = v2.get('id') or v2.get('graph_id')
        nodes = requests.get(f'{G}/{v2id}').json()['nodes']
        g2 = next(n for n in nodes if n['data']['node_type'] == 'GEOMETRY')
        requests.put(f'{G}/{v2id}/nodes/{g2["id"]}', json={'properties': {**g2['data']['properties'], 'height_mm': 30}})
        thick = run(v2id)

        print('── 7. Puntos calientes, comparación, tablero, historial, informe ─────')
        h = requests.get(f'{P}/runs/{fine}/hotspots').json()
        top = h['hotspots'][0]
        check(h['limit_mpa'] == 250 and abs(top['safety_factor'] - 250 / top['value_mpa']) < 1e-9 and top['face'],
              f"pico {top['value_mpa']:.1f} MPa en la cara '{top['face']}', FS {top['safety_factor']:.2f} (σy del estudio)")
        check(h.get('convergence_ref', {}).get('run_id') == coarse and top['convergence'] is not None,
              f"convergencia frente al run de malla gruesa: {top['convergence']['change'] * 100:+.1f} %")
        c = requests.get(f'{P}/runs/{fine}/compare/{coarse}').json()
        check(c['mode'] == 'interpolated' and c['outside_fraction'] == 0,
              f"n_div 20 vs 10: interpolada, |Δu| máx {c['max_d_u_mm']:.4f} mm de {c['a']['max_u_mm']:.3f}")
        c = requests.get(f'{P}/runs/{thick}/compare/{fine}').json()
        ratio = c['a']['max_u_mm'] / c['b']['max_u_mm']
        check(c['outside_fraction'] > 0 and abs(ratio - (25 / 30) ** 3) < 0.02,
              f"versión canto 30: {c['outside_fraction'] * 100:.0f} % de la superficie fuera de la otra geometría, "
              f"u_30/u_25 {ratio:.3f} vs (25/30)³ {(25 / 30) ** 3:.3f}")
        pk = parse_pack(requests.get(f'{V}/{fine}/surface', params={'against': coarse}).content)
        check(pk['compare']['mode'] == 'interpolated' and {'b_vm', 'd_vm', 'd_u'} <= {a['name'] for a in pk['arrays']},
              '/surface?against= añade b_vm, d_vm, d_u')
        dash = requests.get(f'{P}/{v2id}/dashboard').json()
        rows = {r['version']: r for r in dash['versions']}
        m1, m2 = rows[1]['run'], rows[2]['run']
        check(abs(m1['mass_kg'] - 0.5 * 0.025 ** 2 * 7850) < 1e-9 and m1['run_id'] == fine and m2['run_id'] == thick,
              f"masa v1 {m1['mass_kg']:.4f} kg (exacta), v2 {m2['mass_kg']:.4f} kg")
        print('      ' + ' | '.join(f"v{v}: u {r['run']['max_u_mm']:.2f} mm {r['lights']['max_u_mm']}, FS "
                                     f"{r['run']['safety_factor']:.2f} {r['lights']['safety_factor']}, masa "
                                     f"{r['lights']['mass_kg']} → {r['overall']}" for v, r in rows.items()))
        want = {k: ('fail' if m[k[0]] > k[1] else 'warn' if m[k[0]] > 0.9 * k[1] else 'ok')
                for m in (m1,) for k in (('max_u_mm', 6.0),)}
        check(rows[1]['lights']['max_u_mm'] == want[('max_u_mm', 6.0)] and rows[2]['lights']['f1_hz'] == 'none',
              'semáforos = objetivos del nodo RESULT')
        hist = requests.get(f'{P}/{gid}/history').json()
        check(len(hist['runs']) == 3 and 'mesh_params.height' in hist['inputs']
              and 'mesh_params.n_along_length' in hist['inputs'], f"historial: entradas que varían {hist['inputs']}")
        html = requests.get(f'{V}/{fine}/report', params={'format': 'html'}).text
        check(html.startswith('<!doctype html>') and 'http' not in html.split('<script>')[1],
              f'informe HTML desde la API: {len(html) / 1e3:.0f} kB, autónomo')
    finally:
        if not keep:
            for g in (v2id, gid):                  # later versions survive their parent's deletion
                if g:
                    requests.delete(f'{G}/{g}', params={'cascade': 1})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    if not a.server_only:
        local()
    if a.server:
        server(a.server.rstrip('/'), a.keep)
    print(f"\n{'HITO 11.2 SUPERADO' if OK else 'HITO 11.2 CON FALLOS'} ({time.perf_counter() - t0:.0f} s)")
    sys.exit(0 if OK else 1)


if __name__ == '__main__':
    main()
