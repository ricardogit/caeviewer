"""Hito FASE 11.6 — gemelo digital de fabricación (app/design/services/twin/).

  python validate_twin.py [--server http://127.0.0.1:8080] [--server-only] [--keep]

Synthetic scans with a known truth: points sampled on the surface of a "real" part (another mesh), noise 5 µm,
moved by a known rigid pose.
1. Readers: STL ASCII / binary, PLY ASCII / binary, XYZ / CSV with header — the same points (1e-9).
2. Alignment: pose of 8° + 30 mm recovered (no landmarks: principal axes + robust point-to-plane ICP; with 3
   landmarks); 5 % background points (a fixture plate) are trimmed out.
3. Deviation map: a part 0.5 mm thicker on the top face — per-face mean deviation vs the truth, with datum faces
   (the other faces) and without (the ICP then shares the excess between top and bottom: why datums matter).
4. As built: the study mesh moved onto the scan of a beam 1 mm higher and of a tapered beam → deflection vs the beam
   meshed with the real shape (and vs the nominal run).
5. FASE 8 cross: «measured» tip-region displacements of the real part correlated against the nominal run and the
   as-built run (same correlator as the validation panel).
6. Compensation: linear beam sag (the deformed compensated shape = the nominal), large-deflection Neo-Hookean beam,
   and the mirror compensation from a scan (factor −1 = nominal − measured deviation, at every node).
7. Determinism: the as-built mesh is bit for bit the same on a second build.
Server: upload STL (mm) → deviation job → as-built version → run through the queue = local, `dev` field in the
surface pack; compensation run + STL download; delete of a used scan → 409; bad file → 422.
"""
from __future__ import annotations

import argparse
import io
import struct
import sys
import time

import numpy as np

E, NU, P = 210e9, 0.3, 1000.0
L, B, H = 0.5, 0.025, 0.025


def check(ok, msg):
    print(f'   {"✓" if ok else "✗"} {msg}')
    return bool(ok)


def beam(h=H, n=60, order=1, taper=None):
    from app.design.services.fem.mesh import FEMMesh
    m = FEMMesh.generate_cantilever(length=L, width=B, height=h, n_along_length=n, order=order)
    if taper is not None:                       # height h → h + taper at the tip, bottom face kept
        X = m.nodes.copy()
        X[:, 2] *= 1 + taper / h * X[:, 0] / L
        m = FEMMesh.from_inline(X, m.elements, node_sets=m.node_sets, face_sets=m.face_sets)
    return m


def sample(mesh, n, seed=0, noise=5e-6):
    from app.design.services.fem import tet_batch as tb
    tris = tb.boundary_faces(mesh.elements)
    X = mesh.nodes[tris[:, :3]]
    a = 0.5 * np.linalg.norm(np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]), axis=1)
    rng = np.random.default_rng(seed)
    k = rng.choice(len(tris), n, p=a / a.sum())
    r1, r2 = rng.random(n), rng.random(n)
    s = np.sqrt(r1)
    P_ = (1 - s)[:, None] * X[k, 0] + (s * (1 - r2))[:, None] * X[k, 1] + (s * r2)[:, None] * X[k, 2]
    return P_ + noise * rng.standard_normal(P_.shape)


def pose(deg=8.0, t=(0.03, -0.01, 0.005)):
    th, ph = np.radians(deg), np.radians(5.0)
    Rz = np.array([[np.cos(th), -np.sin(th), 0], [np.sin(th), np.cos(th), 0], [0, 0, 1]])
    Rx = np.array([[1, 0, 0], [0, np.cos(ph), -np.sin(ph)], [0, np.sin(ph), np.cos(ph)]])
    return Rz @ Rx, np.asarray(t)


def spec(**kw):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': L, 'width': B, 'height': H, 'n_along_length': 20, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': E, 'nu': NU, 'rho': 7850},
         'bcs': [{'node_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'node_set': 'tip', 'force': [0, 0, -P]}]}
    s.update(kw)
    return s


DATUM = ['fixed', 'y0', 'y1', 'z0']


def case_readers():
    from app.design.services.twin.readers import read_scan, write_stl
    from app.design.services.fem import tet_batch as tb
    print('1. Lectores de escaneo')
    m = beam(n=10)
    tris = tb.boundary_faces(m.elements)
    ref = np.unique(np.round(m.nodes[np.unique(tris)] * 1e3, 6), axis=0)
    binstl = write_stl(m.nodes, tris)
    X = m.nodes[tris] * 1e3
    asc = 'solid t\n' + ''.join('facet normal 0 0 0\nouter loop\n' + ''.join(
        f'vertex {v[0]:.9f} {v[1]:.9f} {v[2]:.9f}\n' for v in t) + 'endloop\nendfacet\n' for t in X) + 'endsolid t\n'
    V = m.nodes[np.unique(tris)] * 1e3
    remap = {int(i): k for k, i in enumerate(np.unique(tris))}
    F = np.vectorize(remap.get)(tris)
    plya = (f'ply\nformat ascii 1.0\nelement vertex {len(V)}\nproperty float x\nproperty float y\nproperty float z\n'
            f'element face {len(F)}\nproperty list uchar int vertex_indices\nend_header\n'
            + ''.join(f'{a:.9f} {b:.9f} {c:.9f}\n' for a, b, c in V) + ''.join(f'3 {a} {b} {c}\n' for a, b, c in F))
    hdr = (f'ply\nformat binary_little_endian 1.0\nelement vertex {len(V)}\nproperty double x\nproperty double y\n'
           f'property double z\nelement face {len(F)}\nproperty list uchar int vertex_indices\nend_header\n').encode()
    plyb = hdr + V.astype('<f8').tobytes() + b''.join(struct.pack('<B3i', 3, *f) for f in F.tolist())
    xyz = 'x;y;z\n' + ''.join(f'{a:.9f};{b:.9f};{c:.9f}\n' for a, b, c in V)
    ok, errs = True, []
    for name, data in (('a.stl', binstl), ('b.stl', asc.encode()), ('c.ply', plya.encode()), ('d.ply', plyb),
                       ('e.csv', xyz.encode())):
        r = read_scan(data, name, 'mm')
        got = np.unique(np.round(r['points'] * 1e3, 6), axis=0)
        err = float(np.abs(got - ref).max()) if got.shape == ref.shape else float('inf')
        errs.append(f'{name.split(".")[1]} {r["kind"]} {err:.0e}')
        ok &= err < 2e-3 if name == 'a.stl' else err < 1e-6            # binary STL is float32 (µm in mm)
    return check(ok, 'mismos puntos que la malla: ' + ', '.join(errs) + ' mm (STL binario en float32)')


def case_alignment():
    from app.design.services.twin import asbuilt as ab
    print('2. Alineación (pose conocida 8° + 5°, 32 mm)')
    m = beam(n=20, order=2)
    Pt = sample(m, 40000)
    R, t = pose()
    Ps = Pt @ R.T + t
    surf = ab.Surface(m)
    ok = True
    t0 = time.perf_counter()
    R1, t1, info = ab.align(surf, Ps)
    e = float(np.abs(Ps @ R1.T + t1 - Pt).max())
    ok &= check(e < 2e-6, f'sin puntos de referencia ({info["method"]}, {info["iterations"]} it., '
                f'{time.perf_counter() - t0:.1f} s): error de pose máx. {e * 1e6:.2f} µm, RMS {info["rms_m"] * 1e6:.2f} µm '
                f'(ruido 5 µm)')
    lm = [{'scan': np.asarray(q) @ R.T + t, 'nominal': np.asarray(q)} for q in ([0, 0, 0], [L, 0, 0], [L, B, H])]
    R2, t2, info2 = ab.align(surf, Ps, landmarks=lm)
    e2 = float(np.abs(Ps @ R2.T + t2 - Pt).max())
    ok &= check(e2 < 2e-6, f'con 3 puntos de referencia: error {e2 * 1e6:.2f} µm ({info2["iterations"]} it.)')
    rng = np.random.default_rng(5)                      # fixture plate under the part: 5 % of the points
    fx = np.column_stack([rng.uniform(-0.05, L + 0.05, 2000), rng.uniform(-0.05, B + 0.05, 2000),
                          np.full(2000, -0.004)])
    R3, t3, info3 = ab.align(surf, np.vstack([Ps, fx @ R.T + t]), trim=0.9)
    e3 = float(np.abs(Ps @ R3.T + t3 - Pt).max())
    Q = np.vstack([Ps, fx @ R.T + t]) @ R3.T + t3
    _, summ = ab.deviations(surf, Q, max_distance=1e-3)
    ok &= check(e3 < 1e-5 and summ['n_outliers'] >= 1900,
                f'con un 5 % de puntos de un utillaje: error {e3 * 1e6:.2f} µm, {summ["n_outliers"]} puntos atípicos '
                f'descartados (> 1 mm)')
    return ok


def case_deviation():
    from app.design.services.twin import asbuilt as ab
    print('3. Mapa de desviación: la cara superior 0,5 mm por encima')
    m = beam(n=20, order=2)
    real = beam(h=H + 5e-4, n=60)
    R, t = pose()
    Ps = sample(real, 60000, 1) @ R.T + t
    surf = ab.Surface(m)
    ok = True
    for datum in (DATUM, None):
        R1, t1, _ = ab.align(surf, Ps, datum=datum)
        _, s = ab.deviations(surf, Ps @ R1.T + t1)
        f = {x['face']: x for x in s['faces']}
        top, bot = f['z1']['mean_m'] * 1e3, f['z0']['mean_m'] * 1e3
        if datum:
            ok &= check(abs(top - 0.5) < 0.005 and abs(bot) < 0.002,
                        f'con caras de referencia {"/".join(datum)}: z1 {top:+.4f} mm (real +0.5), z0 {bot:+.4f}, '
                        f'σ z1 {f["z1"]["std_m"] * 1e6:.1f} µm, puntos más allá de una arista descartados '
                        f'{s["n_beyond_edges"]}')
        else:
            ok &= check(abs(top + bot - 0.5) < 0.01 and min(top, bot) > 0.1,
                        f'sin caras de referencia: z1 {top:+.4f} / z0 {bot:+.4f} mm (el ajuste reparte el exceso entre '
                        'las dos caras: por eso las caras de referencia)')
    return ok


def case_as_built():
    from app.design.services.fem.kernel import FEMKernel
    print('4. Simulación «tal como se fabricó»')
    k = FEMKernel()
    ok = True
    R, t = pose()
    nom = k.solve_sync(spec())['summary']['max_displacement_mm']
    for what, real, direct in (('1 mm más alta', beam(h=H + 1e-3, n=60), {'height': H + 1e-3}),
                               ('cónica (+1 mm en la punta)', beam(n=60, taper=1e-3), None)):
        Ps = sample(real, 60000, 2) @ R.T + t
        t0 = time.perf_counter()
        r = k.solve_sync(spec(as_built={'points': Ps, 'datum_faces': DATUM}))
        s = r['summary']
        ab_u = s['max_displacement_mm']
        if direct:
            ref = k.solve_sync(spec(mesh_params={'length': L, 'width': B, 'height': H + 1e-3, 'n_along_length': 20,
                                                 'order': 2}))['summary']['max_displacement_mm']
        else:
            from app.design.services.fem.mesh import FEMMesh
            base = k._build_mesh(spec())[0]
            X = base.nodes.copy()
            X[:, 2] *= 1 + 1e-3 / H * X[:, 0] / L
            ref = k.solve_sync({**spec(), 'mesh_source': 'inline', 'nodes': X.tolist(),
                                'elements': base.elements.tolist(),
                                'node_sets': {a: b.tolist() for a, b in base.node_sets.items()},
                                'face_sets': {a: b.tolist() for a, b in base.face_sets.items()}})['summary'][
                'max_displacement_mm']
        d = s['mesh']['as_built']
        ok &= check(abs(ab_u / ref - 1) < 2e-3 and 'dev' in r['extra_fields'],
                    f'{what}: flecha {ab_u:.4f} mm vs malla con la forma real {ref:.4f} ({ab_u / ref - 1:+.2e}); '
                    f'nominal {nom:.4f} ({nom / ref - 1:+.1%}); cobertura de nodos {d["node_coverage"]:.0%}, '
                    f'{time.perf_counter() - t0:.1f} s')
    return ok


def case_fase8():
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.validation.correlator import correlation_metrics
    from app.design.services.validation.sensors import MeshProbe
    print('5. Cruce con FASE 8: sensores de la pieza real contra el run nominal y el «tal como se fabricó»')
    k = FEMKernel()
    R, t = pose()
    real_spec = spec(mesh_params={'length': L, 'width': B, 'height': H + 1e-3, 'n_along_length': 20, 'order': 2})
    truth = k.solve_sync(real_spec)
    sensors = np.array([[x, B / 2, H + 1e-3] for x in (0.2, 0.3, 0.4, 0.5)])
    rng = np.random.default_rng(9)

    def at(res, pts):
        mm = res['mesh']
        pr = MeshProbe(mm.nodes, mm.elements)
        el, nat, _ = pr.locate(pts)
        return pr.displacement(np.asarray(res['displacement']).reshape(-1, 3), el, nat)[:, 2] * 1e3
    meas = at(truth, sensors) * (1 + 0.002 * rng.standard_normal(len(sensors)))
    nomr = k.solve_sync(spec())
    abr = k.solve_sync(spec(as_built={'points': sample(beam(h=H + 1e-3, n=60), 60000, 3) @ R.T + t,
                                      'datum_faces': DATUM}))
    m_nom = correlation_metrics(meas, at(nomr, np.minimum(sensors, [L, B, H])))
    m_ab = correlation_metrics(meas, at(abr, sensors))
    return check(m_ab['max_rel_error'] < 0.01 < m_nom['max_rel_error'],
                 f'error máx. nominal {m_nom["max_rel_error"]:.1%} (pendiente {m_nom["slope"]:.3f}) → tal como se '
                 f'fabricó {m_ab["max_rel_error"]:.2%} (pendiente {m_ab["slope"]:.4f}); ruido de sensor 0,2 %')


def case_compensation():
    from app.design.services.fem.kernel import FEMKernel
    print('6. Compensación de forma')
    k = FEMKernel()
    ok = True
    t0 = time.perf_counter()
    r = k.solve_sync(spec(compensation={'tol': 1e-6}))
    c = r['summary']['compensation']
    Xn = k._build_mesh(spec())[0].nodes
    e = float(np.abs(r['mesh'].nodes + np.asarray(r['displacement']).reshape(-1, 3) - Xn).max())
    ok &= check(c['converged'] and e < 1e-8,
                f'flexión lineal: deformada compensada = nominal {e:.1e} m en {c["iterations"]} iteraciones '
                f'(espejo de un paso: residuo {c["one_step_residual_ratio"]:.1e} × |u|), contraflecha '
                f'{c["max_offset_m"] * 1e3:.3f} mm, {time.perf_counter() - t0:.1f} s')
    t0 = time.perf_counter()
    hy = spec(material={'type': 'hyperelastic_neohookean', 'E': E, 'nu': NU, 'rho': 7850, 'n_load_steps': 4},
              loads=[{'node_set': 'tip', 'force': [0, 0, -10000]}], compensation={'tol': 1e-6, 'max_iter': 20})
    r = k.solve_sync(hy)
    c = r['summary']['compensation']
    h = c['history']
    rate = (h[-1]['max_residual_m'] / h[2]['max_residual_m']) ** (1 / max(len(h) - 3, 1))
    ok &= check(c['converged'], f'Neo-Hookean, flecha {h[0]["max_u_m"] * 1e3:.1f} mm ({h[0]["max_u_m"] / L:.0%} de L): '
                f'{c["iterations"]} iteraciones, factor de convergencia {rate:.2f}, residuo final '
                f'{h[-1]["max_residual_m"]:.1e} m, {time.perf_counter() - t0:.0f} s')
    # mirror from a scan: the real part grows towards the top face, e(x, z) = 0.4 mm (x/L)² (z/H); bottom and
    # sides are datums (their normal deviation is 0; the side faces' interior nodes need the tangential completion)
    real = beam(n=60)
    X = real.nodes.copy()
    X[:, 2] += 4e-4 * (X[:, 0] / L) ** 2 * X[:, 2] / H
    from app.design.services.fem.mesh import FEMMesh
    real = FEMMesh.from_inline(X, real.elements, node_sets=real.node_sets, face_sets=real.face_sets)
    R, t = pose()
    out = k._build_mesh(spec(as_built={'points': sample(real, 60000, 4) @ R.T + t, 'datum_faces': DATUM,
                                       'factor': -1.0}))[0]
    Xn = k._build_mesh(spec())[0].nodes
    want = Xn[:, 2] - 4e-4 * (Xn[:, 0] / L) ** 2 * Xn[:, 2] / H
    err = float(np.abs(out.nodes[:, 2] - want).max())
    return ok & check(err < 2e-5, f'espejo desde un escaneo con la cara superior 0,4 mm más alta en la punta: forma '
                      f'compensada = nominal − desviación en todos los nodos, error máx. {err * 1e6:.1f} µm')


def case_determinism():
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.traceability.hasher import mesh_hash
    print('7. Determinismo')
    k = FEMKernel()
    R, t = pose()
    ab_ = {'points': sample(beam(h=H + 1e-3, n=60), 30000, 6) @ R.T + t, 'datum_faces': DATUM}
    a = k._build_mesh(spec(as_built=ab_))[0]
    b = k._build_mesh(spec(as_built=ab_))[0]
    return check(mesh_hash(a.nodes, a.elements) == mesh_hash(b.nodes, b.elements), 'malla «tal como se fabricó» '
                 'idéntica bit a bit en dos construcciones')


def server(S, keep):
    import requests
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.fem import tet_batch as tb
    from app.design.services.twin.readers import write_stl
    print(f'── Servidor {S}: escaneo → desviación → versión tal como se fabricó → run; compensación')
    G, V, T = f'{S}/api/design/graph', f'{S}/api/design/solver', f'{S}/api/design/twin'
    gid = requests.post(f'{G}/', json={'name': 'HITO gemelo 11.6', 'tier': 1,
                                       'description': 'validate_twin.py'}).json()['id']
    ok, gids, scan_id = True, [gid], None

    def add(g, t, label, props):
        return requests.post(f'{G}/{g}/nodes', json={'node_type': t, 'label': label, 'properties': props})

    def wait_run(rid, limit=300):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < limit:
            st = requests.get(f'{V}/{rid}/status').json().get('status')
            if st in ('done', 'failed', 'cancelled'):
                return st
            time.sleep(1)
        return 'timeout'
    try:
        geo = add(gid, 'GEOMETRY', 'Viga', {'shape': 'beam', 'length_mm': 500, 'width_mm': 25, 'height_mm': 25,
                                            'n_div': 20, 'element_order': 2}).json()['node_id']
        mat = add(gid, 'MATERIAL', 'Acero', {'model_type': 'linear_elastic_isotropic', 'E': E, 'nu': NU,
                                             'rho': 7850}).json()['node_id']
        bc = add(gid, 'BC', 'Empotramiento', {'bc_type': 'fixed'}).json()['node_id']
        ld = add(gid, 'LOAD', 'Carga', {'load_type': 'force', 'magnitude': P, 'unit': 'N', 'dir_x': 0, 'dir_y': 0,
                                        'dir_z': -1}).json()['node_id']
        for s, t, kk in ((mat, geo, 'CONSTRAINS_MATERIAL'), (bc, geo, 'CONSTRAINS_BC'), (ld, geo, 'APPLIED_TO')):
            requests.post(f'{G}/{gid}/edges', json={'source_id': s, 'target_id': t, 'edge_type': kk})
        real = beam(h=H + 1e-3, n=80)
        R, t = pose()
        stl = write_stl(real.nodes @ R.T + t, tb.boundary_faces(real.elements))
        r = requests.post(f'{T}/scans', files={'file': ('pieza.stl', io.BytesIO(stl))},
                          data={'graph_id': gid, 'units': 'mm', 'name': 'pieza 1'})
        ok &= check(r.status_code == 201, f'subida STL binario → {r.status_code}, {r.json().get("n_points")} puntos')
        scan_id = r.json()['id']
        r2 = requests.post(f'{T}/scans', files={'file': ('pieza.stl', io.BytesIO(stl))},
                           data={'graph_id': gid, 'units': 'mm'})
        ok &= check(r2.status_code == 200 and r2.json()['id'] == scan_id, f'mismo fichero otra vez → {r2.status_code}'
                    ' (deduplicado)')
        bad = requests.post(f'{T}/scans', files={'file': ('x.stl', io.BytesIO(b'solid nada'))}, data={'graph_id': gid})
        ok &= check(bad.status_code == 422, f'fichero no válido → {bad.status_code} ({bad.json().get("error")})')
        j = requests.post(f'{T}/scans/{scan_id}/deviation', json={'graph_id': gid,
                                                                    'as_built_datum_faces': DATUM}).json()
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 300:
            st = requests.get(f'{S}/api/jobs/{j["job_id"]}').json().get('status')
            if st in ('done', 'failed', 'cancelled'):
                break
            time.sleep(1)
        dev = (requests.get(f'{T}/scans/{scan_id}').json().get('summary') or {}).get('deviation') or {}
        f = {x['face']: x for x in dev.get('faces') or []}
        top = (f.get('z1') or {}).get('mean_m', 0) * 1e3
        ok &= check(st == 'done' and abs(top - 1.0) < 0.01,
                    f'job de desviación {st}: z1 {top:+.4f} mm (real +1), alineación {dev.get("alignment", {}).get("rotation_deg", 0):.3f}°')
        pts = requests.get(f'{T}/scans/{scan_id}/points').json()
        ok &= check(pts['aligned'] and len(pts['points']) > 1000, f'nube alineada para el visor: {len(pts["points"])} '
                    'puntos con desviación')
        v = requests.post(f'{T}/{gid}/as-built', json={'scan_id': scan_id, 'as_built_datum_faces': DATUM})
        ok &= check(v.status_code == 201, f'versión «tal como se fabricó» → {v.status_code}')
        g2 = v.json()['id']
        gids.append(g2)
        rid = requests.post(f'{V}/{g2}/run', json={}).json()['run_id']
        st = wait_run(rid)
        s = requests.get(f'{V}/{rid}/results').json().get('summary') or {}
        hdr = requests.get(f'{V}/{rid}/surface')
        import json as _json
        n = struct.unpack('<I', hdr.content[:4])[0]
        head = _json.loads(hdr.content[4:4 + n])
        keys = [e['key'] for e in head.get('extra_fields') or []]
        ok &= check(st == 'done' and 'dev' in keys, f'run por la cola {st}: flecha {s.get("max_displacement_mm")} mm, '
                    f'campo «dev» en el paquete ({", ".join(keys)})')
        dl = requests.delete(f'{T}/scans/{scan_id}')
        ok &= check(dl.status_code == 409, f'borrar un escaneo en uso → {dl.status_code}')
        c = requests.post(f'{T}/{gid}/compensate', json={'tol': 1e-6})
        ok &= check(c.status_code == 202, f'compensación → {c.status_code}')
        rid = c.json()['run_id']
        st = wait_run(rid)
        cs = (requests.get(f'{V}/{rid}/results').json().get('summary') or {}).get('compensation') or {}
        local = FEMKernel().solve_sync(spec(compensation={'tol': 1e-6}))['summary']['compensation']
        stl2 = requests.get(f'{T}/run/{rid}/stl')
        ok &= check(st == 'done' and cs.get('converged') and abs(cs['max_offset_m'] - local['max_offset_m']) < 1e-12
                    and stl2.status_code == 200 and len(stl2.content) > 84,
                    f'run de compensación {st}: {cs.get("iterations")} it., contraflecha '
                    f'{cs.get("max_offset_m", 0) * 1e3:.4f} mm = local, STL {len(stl2.content):,} bytes')
        bad = requests.post(f'{T}/{gid}/compensate', json={'relax': 3})
        ok &= check(bad.status_code == 422, f'relajación 3 → {bad.status_code}')
    finally:
        if not keep:
            for g in reversed(gids):
                requests.delete(f'{G}/{g}', params={'cascade': 1})
            if scan_id:
                requests.delete(f'{T}/scans/{scan_id}')
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--server')
    ap.add_argument('--server-only', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    t0 = time.perf_counter()
    ok = True
    if not a.server_only:
        for case in (case_readers, case_alignment, case_deviation, case_as_built, case_fase8, case_compensation,
                     case_determinism):
            ok &= case()
    if a.server:
        from app import create_app
        with create_app().app_context():
            ok &= server(a.server.rstrip('/'), a.keep)
    print(f'HITO {"OK" if ok else "FALLA"} ({time.perf_counter() - t0:.0f} s)')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
