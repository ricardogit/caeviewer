"""Hito: CAD write-back of a morphed study (the deformed mesh → a deformed B-rep → STEP → new geometry version).

  python validate_cad_writeback.py --occ        # section 1 only, inside the OCC image:
      MSYS_NO_PATHCONV=1 docker run --rm -v C:/cae-viewer:/w -w /w -e PYTHONPATH=/w caeviewer-geometry \
          python validate_cad_writeback.py --occ
  python validate_cad_writeback.py [--server http://127.0.0.1:8080] [--keep]   # section 2 (app + workers)

Section 1 (DB-free, pythonOCC): a plate 200 × 100 × 20 mm with a Ø 30 hole meshed with Gmsh (nodes on the CAD
faces), analytic displacement fields applied to the nodes → ``occ_morph.deform_checked`` → checks: valid B-rep, same
topology, the face kinds expected for each field (zero / rigid / offset / slide / general), new hole radius, target
nodes on the new faces, volume vs the exact deformed volume, STEP written and read back. Section 1b: the example parts
of data/face_bridge_spike bent by 1 % of their length (valid B-rep, nodes on the new faces, volume kept).
Section 2 (server): sample plate geometry → study with a morph handle on the hole → run through the queue →
POST /cad-writeback → geometry.writeback job (OCC worker) → new geometry version (links by index) + study version
with the morph at 0 → its run on the new CAD vs the morphed run.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

FAIL = []


def check(ok, msg):
    print(('  OK   ' if ok else '  FAIL ') + msg)
    if not ok:
        FAIL.append(msg)


# --- section 1 ---------------------------------------------------------------------------------------------------

L, W, T, R0, CX, CY = 200.0, 100.0, 20.0, 15.0, 100.0, 50.0


def make_plate(path):
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCC.Core.gp import gp_Ax2, gp_Dir, gp_Pnt
    from app.geometry.occ_import import _static
    box = BRepPrimAPI_MakeBox(L, W, T).Shape()
    cyl = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(CX, CY, -1), gp_Dir(0, 0, 1)), R0, T + 2).Shape()
    sh = BRepAlgoAPI_Cut(box, cyl).Shape()
    _static('BRepTools', 'breptools', 'Write')(sh, str(path))
    return sh


def mesh_faces(path, h=6.0):
    """Gmsh 2-D mesh of the BREP: {gmsh surface tag: nodes (mm)} (boundary nodes included)."""
    import gmsh
    gmsh.initialize()
    gmsh.option.setNumber('General.Terminal', 0)
    gmsh.option.setNumber('General.NumThreads', 1)
    gmsh.model.occ.importShapes(str(path))
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber('Mesh.MeshSizeMax', h)
    gmsh.option.setNumber('Mesh.MeshSizeMin', h)
    gmsh.model.mesh.generate(2)
    out = {}
    for _, tag in gmsh.model.getEntities(2):
        _, xyz, _ = gmsh.model.mesh.getNodes(2, tag, includeBoundary=True)
        out[tag] = xyz.reshape(-1, 3)
    gmsh.finalize()
    return out


def smooth_step(r, a, b):
    s = np.clip((r - a) / (b - a), 0, 1)
    return 1 - s * s * (3 - 2 * s)


FIELDS = {
    # name: (field(P) -> D, expected kinds {face kind: count or None}, exact volume function or None)
    'rigid': (lambda P: P @ _rot(10).T + np.array([5.0, -3.0, 2.0]) - P, {'rigid': 7}),
    'hole_grow': (lambda P: _hole(P, 3.0), {'offset': 1, 'slide': 2, 'zero': 4}),
    'stretch': (lambda P: np.column_stack([0.2 * P[:, 0], 0 * P[:, 0], 0 * P[:, 0]]),
                {'rigid': 1, 'slide': 4, 'general': 1, 'zero': 1}),
    'bump': (lambda P: np.column_stack([0 * P[:, 0], 0 * P[:, 0],
                                        np.where(P[:, 2] > T - 1e-6, 2.0 * np.exp(
                                            -((P[:, 0] - 40) ** 2 + (P[:, 1] - 50) ** 2) / 10.0 ** 2), 0)]),
             {'general': 1, 'zero': 6}),
}


def _rot(deg):
    a = np.radians(deg)
    return np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1.0]])


def _hole(P, delta):
    """Hole radius +delta (removes material), radial field decaying to 0 at r = 40 mm, in-plane only."""
    d = P[:, :2] - [CX, CY]
    r = np.linalg.norm(d, axis=1)
    w = smooth_step(r, R0, 40.0)
    out = np.zeros_like(P)
    out[:, :2] = (delta * w / np.maximum(r, 1e-12))[:, None] * d
    return out


def section_occ():
    from app.geometry import occ_morph as om
    from app.geometry.occ_import import read_step
    print('\n1. Deformación del B-rep (pythonOCC, sin base de datos)')
    tmp = Path(tempfile.mkdtemp())
    src = tmp / 'plate.brep'
    sh0 = make_plate(src)
    v0 = om.volume(sh0)
    faces = mesh_faces(src)
    print(f'   placa {L:.0f}×{W:.0f}×{T:.0f} con Ø{2 * R0:.0f}: {len(faces)} caras, volumen {v0:.1f} mm³')
    for name, (fn, kinds) in FIELDS.items():
        fields = {tag: (P, fn(P)) for tag, P in faces.items()}
        t0 = time.perf_counter()
        shape, rep = om.deform_checked(src, fields)
        dt = time.perf_counter() - t0
        dev = om.deviation(shape, fields, rep['match'])
        v1 = om.volume(shape)
        print(f'   {name}: caras {rep["face_kinds"]}, aristas {rep["edge_kinds"]}, {dt:.1f} s, '
              f'nodos→caras max {dev["max_mm"]:.2e} mm, tolerancia {rep["max_tolerance_mm"]:.1e} mm')
        check(rep['valid'] and rep['same_topology'], f'{name}: B-rep válido con la misma topología')
        check(all(rep['face_kinds'].get(k, 0) == n for k, n in kinds.items()),
              f'{name}: tipos de cara {rep["face_kinds"]} = {kinds}')
        dmax = rep['max_displacement_mm']
        check(dev['max_mm'] <= max(2e-3 * dmax, 1e-5), f'{name}: nodos desplazados sobre las caras nuevas '
              f'{dev["max_mm"]:.2e} ≤ 2e-3·{dmax:.2f} mm')
        if name == 'rigid':
            check(abs(v1 / v0 - 1) < 1e-10, f'rigid: volumen {v1 / v0 - 1:.1e}')
        elif name == 'hole_grow':
            vex = v0 - np.pi * ((R0 + 3) ** 2 - R0 ** 2) * T
            radii = [f.get('delta_mm') for f in rep['faces'].values() if f['kind'] == 'offset']
            check(abs(v1 / vex - 1) < 1e-9, f'hole_grow: volumen vs exacto {v1 / vex - 1:.1e} (agujero R + δ, '
                  f'δ = {radii[0]:.6f} mm)')
        elif name == 'stretch':
            check(abs(v1 / (1.2 * v0) - 1) < 1e-5, f'stretch: volumen vs 1.2·V0 {v1 / (1.2 * v0) - 1:.1e}')
        elif name == 'bump':
            # ∫ bump over the top face (edges and hole ≥ 4σ away)
            vex = v0 + 2.0 * np.pi * 10.0 ** 2
            check(abs(v1 / vex - 1) < 1e-5, f'bump: volumen vs V0 + ∫ bulto {v1 / vex - 1:.1e}')
        out = tmp / f'{name}.step'
        om.write_step(shape, out)
        g = read_step(out)
        check(g.n_faces == len(faces), f'{name}: STEP escrito y releído ({g.n_faces} caras)')


def section_real(quick=False):
    """The example parts (B-splines, fillets, tangent holes, sphere poles): bend along the longest axis by 1 % of the
    length (div d = 0: the volume is kept) applied to Gmsh nodes at h = diag / 40."""
    from app.geometry import occ_morph as om
    from app.geometry.occ_import import _bbox
    parts = sorted(Path('data/face_bridge_spike').glob('*.brep'))
    print(f'\n1b. Piezas de ejemplo ({len(parts)}): flexión 1 % de la longitud (volumen constante)')
    if not parts:
        print('   (data/face_bridge_spike no existe: se omite)')
        return
    for path in parts[:2] if quick else parts:
        sh = om.read_brep(str(path))
        bb = np.array(_bbox(sh))
        lo, L = bb[:3], bb[3:] - bb[:3]
        ax = int(np.argmax(L))

        def fn(P):
            d = np.zeros_like(P)
            d[:, (ax + 1) % 3] = 0.01 * L[ax] * np.sin(np.pi * (P[:, ax] - lo[ax]) / L[ax])
            return d
        fields = {t: (P, fn(P)) for t, P in mesh_faces(str(path), np.linalg.norm(L) / 40).items()}
        try:
            shape, rep = om.deform_checked(str(path), fields)
        except om.WritebackError as e:
            check(False, f'{path.stem}: {e}')
            continue
        dev = om.deviation(shape, fields, rep['match'])
        dv = om.volume(shape) / om.volume(sh) - 1
        print(f'   {path.stem}: {rep["n_faces"]} caras {rep["face_kinds"]}, {rep["seconds"]:.0f} s, tolerancia '
              f'{rep["max_tolerance_mm"]:.1e} mm, vértices tangentes {rep["touching_wire_vertices"]}')
        check(rep['valid'] and rep['same_topology'], f'{path.stem}: B-rep válido, misma topología')
        check(dev['max_mm'] <= 2e-3 * rep['max_displacement_mm'],
              f'{path.stem}: nodos sobre el CAD nuevo {dev["max_mm"]:.1e} mm ≤ 2e-3·{rep["max_displacement_mm"]:.2f}')
        check(abs(dv) < 1e-5, f'{path.stem}: volumen {dv:+.1e}')


# --- section 2 ---------------------------------------------------------------------------------------------------

G, V = '/api/design/graph', '/api/design/solver'
PL, PW, PT, PR, DELTA = 200.0, 60.0, 10.0, 10.0, 3.0
E, NU, RHO = 210e9, 0.3, 7850.0


def section_server(keep):
    from app import create_app
    from app.extensions import db
    from app.design.services.templates import samples
    from app.geometry.models import Geometry, GeometryEntity
    print('\n2. Servidor: estudio con morphing → CAD → nueva versión (cola + worker OCC)')
    app = create_app()
    import logging
    for name in ('sqlalchemy.engine', 'sqlalchemy.engine.Engine', 'app'):
        logging.getLogger(name).setLevel(logging.WARNING)
    c = app.test_client()
    tmp = Path(tempfile.mkdtemp())
    with app.app_context():
        g0 = samples.register(samples.build_plate(tmp / 'wb.brep', PL, PW, PT, [(PL / 2, PW / 2, 2 * PR)]),
                              'HITO write-back placa')
        geo_id = str(g0.id)
        fx = samples.face_id(g0.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0]) < 1e-6)
        ld = samples.face_id(g0.id, lambda e: e.surface_type == 'plane' and abs(e.centroid[0] - PL) < 1e-6)
        hole = samples.face_id(g0.id, lambda e: e.surface_type == 'cylinder')
    created = []

    def wait_run(rid, limit=900):
        for _ in range(limit):
            st = c.get(f'{V}/{rid}/status').get_json()['status']
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'

    def run(gid):
        r = c.post(f'{V}/{gid}/run', json={})
        assert r.status_code in (200, 202), r.get_json()
        rid = r.get_json()['run_id']
        st = wait_run(rid)
        assert st == 'done', (rid, st)
        return rid

    def add(gid, t, label, props):
        r = c.post(f'{G}/{gid}/nodes', json={'node_type': t, 'label': label, 'properties': props})
        assert r.status_code == 201, r.get_json()
        return r.get_json()['node_id']

    def edges(gid, pairs):
        for s_, t_, k_ in pairs:
            assert c.post(f'{G}/{gid}/edges', json={'source_id': s_, 'target_id': t_,
                                                    'edge_type': k_}).status_code == 201

    def summary(rid):
        from app.design.models.simulation import SimulationRun
        with app.app_context():
            return dict(db.session.get(SimulationRun, rid).summary or {})

    try:
        gid = c.post(f'{G}/', json={'name': 'HITO write-back CAD', 'tier': 1}).get_json()['id']
        created.append(gid)
        geo = add(gid, 'GEOMETRY', 'placa', {'geometry_id': geo_id, 'mesh_size_mm': 4, 'element_order': 2,
                                             'morphs': [{'label': 'agujero', 'kind': 'normal', 'entity_ids': hole,
                                                         'amount_mm': -DELTA}]})
        mat = add(gid, 'MATERIAL', 'acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU,
                                             'rho': RHO, 'yield_strength': 355e6})
        bc = add(gid, 'BC', 'empotrado', {'bc_type': 'fixed', 'entity_ids': fx})
        ldn = add(gid, 'LOAD', 'tracción', {'load_type': 'force', 'magnitude': 10, 'unit': 'kN', 'dir_x': 1,
                                            'dir_y': 0, 'dir_z': 0, 'entity_ids': ld})
        edges(gid, ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ldn, geo, 'APPLIED_TO')))
        t0 = time.perf_counter()
        rid = run(gid)
        s_m = summary(rid)
        print(f'   run con morphing (agujero Ø{2 * PR:.0f} → Ø{2 * (PR + DELTA):.0f}): '
              f'{time.perf_counter() - t0:.0f} s')

        # a study without CAD is refused
        gid_b = c.post(f'{G}/', json={'name': 'HITO write-back viga', 'tier': 1}).get_json()['id']
        created.append(gid_b)
        gb = add(gid_b, 'GEOMETRY', 'viga', {'shape': 'beam', 'length_mm': 100, 'width_mm': 10, 'height_mm': 10,
                                             'n_div': 4, 'element_order': 2})
        mb = add(gid_b, 'MATERIAL', 'acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': RHO})
        bb = add(gid_b, 'BC', 'empotrado', {'bc_type': 'fixed'})
        lb = add(gid_b, 'LOAD', 'punta', {'load_type': 'force', 'magnitude': 1, 'unit': 'kN', 'dir_x': 0, 'dir_y': 0,
                                          'dir_z': -1})
        edges(gid_b, ((mb, gb, 'CONSTRAINS_MATERIAL'), (bb, gb, 'CONSTRAINS_BC'), (lb, gb, 'APPLIED_TO')))
        r = c.post(f'{V}/{run(gid_b)}/cad-writeback')
        msg = (r.get_json() or {}).get('error', '')[:70]
        check(r.status_code == 422, f'run sin geometría CAD → {r.status_code} «{msg}»')

        t0 = time.perf_counter()
        r = c.post(f'{V}/{rid}/cad-writeback')
        check(r.status_code == 202, f'POST /cad-writeback → {r.status_code} {r.get_json()}')
        job = r.get_json()['job_id']
        st = {}
        for _ in range(900):
            st = c.get(f'{V}/cad-writeback/{job}').get_json()
            if st['status'] in ('failed', 'cancelled') or (st['stage'] == 'cad' and st['status'] == 'done'):
                break
            time.sleep(1)
        check(st.get('stage') == 'cad' and st.get('status') == 'done',
              f'cadena writeback.prepare → geometry.writeback: {st.get("stage")} {st.get("status")} '
              f'{st.get("error") or ""} ({time.perf_counter() - t0:.0f} s)')
        res = st.get('result') or {}
        print(f'   caras {res.get("face_kinds")}, aristas {res.get("edge_kinds")}, desviación máx '
              f'{res.get("deviation_max_mm", float("nan")):.2e} mm, tolerancia {res.get("max_tolerance_mm", 0):.1e} mm')
        check(res.get('face_kinds') == {'zero': 4, 'slide': 2, 'offset': 1},
              'agujero = cilindro desplazado (radio + δ), caras de la placa = sus planos, el resto sin tocar')
        vex = PL * PW * PT - np.pi * (PR + DELTA) ** 2 * PT
        check(abs(res.get('volume_mm3', 0) / vex - 1) < 1e-5, f'volumen del CAD nuevo vs placa con Ø'
              f'{2 * (PR + DELTA):.0f} exacta {res.get("volume_mm3", 0) / vex - 1:.1e}')
        check(res.get('deviation_max_mm', 1) < 1e-3 * 2 * DELTA, f'nodos de la malla con morphing sobre el CAD nuevo '
              f'{res.get("deviation_max_mm", 1):.1e} mm (ruido de las normales del morphing)')
        with app.app_context():
            g1 = db.session.get(Geometry, res['geometry_id'])
            ents = GeometryEntity.query.filter_by(geometry_id=g1.id, entity_type='face').all()
            cyl = [e for e in ents if e.surface_type == 'cylinder']
            linked = sum(1 for e in ents if e.parent_entity_id is not None)
            check(g1.version == 2 and str(g1.parent_id) == geo_id and g1.status == 'ready',
                  f'nueva versión {g1.version} de la geometría, lista, padre = la de origen')
            check(len(cyl) == 1 and abs(cyl[0].radius - (PR + DELTA)) < 1e-5 and linked == len(ents),
                  f'agujero R {cyl[0].radius if cyl else None} mm, {linked}/{len(ents)} caras enlazadas con el origen')
            hole_parent = str(cyl[0].parent_entity_id) if cyl else None
        check(hole_parent == hole[0], 'la cara del agujero nueva enlaza con la de origen (las CC siguen valiendo)')
        r = c.get(f'/api/geometry/{res["geometry_id"]}/step')
        check(r.status_code == 200 and b'ISO-10303-21' in r.data[:200], f'STEP descargable ({len(r.data)} bytes)')
        study = res.get('study') or {}
        gid2 = study.get('id')
        created.append(gid2)
        from app.design.models.graph import DesignNode
        with app.app_context():
            gp = dict(DesignNode.query.filter_by(graph_id=gid2, node_type='GEOMETRY').first().properties)
        check(gp.get('geometry_id') == res['geometry_id'] and gp['morphs'][0]['amount_mm'] == 0,
              f'versión {study.get("version")} del estudio: CAD nuevo, morphing a 0')
        t0 = time.perf_counter()
        rid2 = run(gid2)
        s_n = summary(rid2)
        um, un = s_m['max_displacement_m'], s_n['max_displacement_m']
        vm, vn = s_m['max_von_mises_nodal_mpa'], s_n['max_von_mises_nodal_mpa']
        print(f'   run sobre el CAD nuevo ({time.perf_counter() - t0:.0f} s): |u| {un * 1e3:.6f} vs {um * 1e3:.6f} mm '
              f'(morphing), σvM {vn:.2f} vs {vm:.2f} MPa')
        check(abs(un / um - 1) < 5e-3, f'|u| máx del CAD remallado vs la malla con morphing {un / um - 1:+.2e}')
        check(abs(vn / vm - 1) < 0.03, f'σvM máx {vn / vm - 1:+.2%} (mallas distintas alrededor del agujero)')
        r = c.post(f'{V}/{rid2}/cad-writeback')
        check(r.status_code == 422, f'run sin morphing (la versión nueva) → {r.status_code}')
    finally:
        if not keep:
            for g in created:
                if g:
                    c.delete(f'{G}/{g}?cascade=1')


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('--occ', action='store_true', help='section 1 only (inside the OCC image)')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--quick', action='store_true', help='--occ: only two example parts')
    a = ap.parse_args()
    if a.occ:
        section_occ()
        section_real(a.quick)
    else:
        section_server(a.keep)
    print('\nHITO OK' if not FAIL else f'\nHITO FALLA ({len(FAIL)})')
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
