"""Kernel side of frames and superelements (FASE 11.9): ``mesh_source 'frame'`` → static or modal result.

Spec: ``frame`` {nodes [{id, x, y, z} m], members [{id, a, b, section, orient, roll, release_a, release_b, n_div}],
n_div}, ``superelements`` [{label, component {mesh_source, mesh_params, geometry_id, material…}, interfaces
[{face_set, frame_node, point}], n_modes}], material (E, ν, ρ; the components default to it), BCs
{frame_nodes, dofs, values}, loads {frame_nodes, force, moment} | {members, line_load, local} | {gravity}, optional
``analysis`` {type modal, n_modes}. Each component is meshed by the kernel, reduced (``superelement.reduce``),
cached in ``DATA_DIR/superelements/<key>.npz`` and placed on its frame nodes by a rigid fit.

Result (the usual kernel keys, so HDF5 / ``/surface`` / Results work): ``nodes`` / ``surface_triangles`` = the
drawn members (outline extruded) + the components' boundary, displacement, σvM (fibre stresses on the outline, the
components' own nodal σvM), extra fields ``nax`` (axial force, kN) and ``mb`` (bending moment resultant, kN·m) on
the members; summary ``frame`` {nodes (u, θ, reactions), members (section, extremes, σvM max, utilisation vs σy,
diagram), superelements, mass, reactions, equilibrium}; modal → ``dynamic`` modes + ``modal`` table.
"""
from __future__ import annotations

import hashlib
import json
import time

import numpy as np

from app.design.services.fem import frame as fr
from app.design.services.fem import superelement as se

MAX_DIAGRAM_MEMBERS = 300


def _component_key(comp: dict, interfaces: list, n_modes: int) -> str:
    from app.design.services.fem.cad_mesh import MESHER_VERSION
    from app.design.services.traceability.hasher import canonical_inputs
    keep = {k: comp.get(k) for k in ('mesh_source', 'mesh_params', 'geometry_id', 'morph', 'material', 'nodes',
                                     'elements', 'face_sets', 'element_order') if comp.get(k) is not None}
    ci = canonical_inputs({**keep, 'bcs': [], 'loads': []})
    blob = json.dumps({'c': ci, 'i': [{'face_set': it['face_set'], 'point': it.get('point')} for it in interfaces],
                       'n': int(n_modes), 'v': se.SUPERELEMENT_VERSION, 'm': MESHER_VERSION}, sort_keys=True,
                      default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def _cache_dir():
    try:
        from app.geometry.storage import data_dir
        return data_dir() / 'superelements'
    except Exception:                                   # noqa: BLE001 — outside an app context (tests)
        import pathlib
        import tempfile
        return pathlib.Path(tempfile.gettempdir()) / 'cae_superelements'


def _component(s: dict, host_mat: dict, emit, tier, check_tier):
    from app.design.services.fem.constitutive import build_material
    from app.design.services.fem.kernel import FEMKernel
    comp = dict(s.get('component') or {})
    if not comp:
        raise fr.FrameError(f"Superelemento «{s.get('label', '')}» sin componente.")
    mat = comp.get('material') or host_mat
    comp['material'] = mat
    if mat.get('type', 'linear_elastic_isotropic') not in ('linear_elastic_isotropic', 'linear_elastic_orthotropic'):
        raise fr.FrameError('Un superelemento necesita un material elástico lineal.')
    its = s.get('interfaces') or []
    nm = int(s.get('n_modes') or 0)
    key = _component_key(comp, its, nm)
    path = _cache_dir() / f'{key}.npz'
    mesh, _ = FEMKernel()._build_mesh(comp, progress=lambda m: emit(8, f"{s.get('label', 'componente')}: {m}"))
    check_tier(mesh.n_nodes, mesh.n_elements, mesh.n_dof_structural, tier)
    D = build_material(mat).get_D_matrix()
    hit = path.exists()
    if hit:
        r = dict(np.load(path, allow_pickle=False))
    else:
        r = se.reduce(mesh, D, float(mat.get('rho') or 0.0), its, nm,
                      progress=lambda m: emit(12, f"{s.get('label', 'componente')}: {m}"))
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp.npz')
        np.savez(tmp, **r)
        tmp.replace(path)
    return {'r': r, 'mesh': mesh, 'D': D, 'key': key, 'cache_hit': hit, 'material': mat}


def _place(model_nodes, s, comp):
    r = comp['r']
    P = np.asarray(r['points'], float)
    Q = np.array([model_nodes[str(it['frame_node'])] for it in s['interfaces']], float)
    size = max(float(np.ptp(comp['mesh'].nodes, axis=0).max()), 1e-9)
    R, t, res = se.rigid_fit(P, Q, tol=max(1e-6 * size, 1e-9) + float(s.get('tolerance') or 0.0) + 1e-3 * size,
                             roll_deg=float(s.get('roll_deg') or 0.0))
    return R, t, res


def run(spec: dict, emit, tier: int, check_tier) -> dict:
    from app.design.services.fem import tet_batch as tb
    t0 = time.perf_counter()
    mat = spec.get('material') or {}
    if mat.get('type', 'linear_elastic_isotropic') != 'linear_elastic_isotropic':
        raise fr.FrameError('Los pórticos admiten material elástico lineal isótropo.')
    fin = dict(spec.get('frame') or {})
    analysis = (spec.get('analysis') or {}).get('type')
    if analysis not in (None, 'static', 'modal'):
        raise fr.FrameError('Pórticos: análisis estático o modal (armónico / transitorio aún no).')
    modal = analysis == 'modal'
    emit(5, 'pórtico')
    pos = {str(p['id']): [float(p['x']), float(p['y']), float(p['z'])] for p in fin.get('nodes') or []}
    comps, placed = [], []
    loads = list(spec.get('loads') or [])
    grav = [ld for ld in loads if 'gravity' in ld]
    for s in spec.get('superelements') or []:
        c = _component(s, mat, emit, tier, check_tier)
        R, t, res = _place(pos, s, c)
        Fb, ui0 = (None, None)
        if grav and not modal:
            g_loc = [{'gravity': (R.T @ np.asarray(g['gravity'], float)).tolist(),
                      'density': float(c['material'].get('rho') or 0.0)} for g in grav]
            Fb, ui0 = se.interior_load(c['r'], c['mesh'], g_loc)
        pl = se.place(c['r'], R, modal, Fb)
        placed.append({'label': s.get('label'), 'nodes': [str(it['frame_node']) for it in s['interfaces']], **pl})
        comps.append({**c, 'R': R, 't': t, 'fit_residual_m': res, 'ui0': ui0, 'label': s.get('label') or
                      f'superelemento {len(comps) + 1}', 'n_modal': pl['n_modal']})
    fin['superelements'] = placed
    bcs = list(spec.get('bcs') or [])
    n_frame_dof = 6 * (len(pos) + sum(max(int(m.get('n_div') or fin.get('n_div') or 1), 1) - 1
                                      for m in fin.get('members') or []))
    check_tier(n_frame_dof // 6, len(fin.get('members') or []), n_frame_dof, tier)
    emit(30, 'ensamblando y resolviendo')
    if modal:
        n_modes = int((spec.get('analysis') or {}).get('n_modes') or 6)
        model, lam, Phi, M = fr.modal(fin, mat, bcs, n_modes)
        return _modal_result(spec, model, lam, Phi, M, comps, t0, tier, emit)
    sol = fr.solve(fin, mat, bcs, loads)
    m, U = sol['model'], sol['U']
    emit(70, 'esfuerzos y tensiones')
    XS, TS, US, VS, EL = fr.surface(m, U, sol['diagrams'])
    nax, mb = _vertex_forces(m, sol['diagrams'], EL, XS)
    parts_X, parts_T, parts_U, parts_V, parts_nax, parts_mb = [XS], [TS], [US], [VS], [nax], [mb]
    off = len(XS)
    se_rep = []
    for c, s in zip(comps, fin['superelements']):
        idx = [m.index[n] for n in s['nodes']]
        ub_host = np.concatenate([U[6 * i: 6 * i + 6] for i in idx])
        Rb = np.kron(np.eye(2 * len(idx)), c['R'])
        u_c = se.recover(c['r'], Rb.T @ ub_host, None, c['ui0'])
        mesh = c['mesh']
        _, st = tb.nodal_stress(mesh.nodes, mesh.elements, u_c.ravel(), c['D'])
        vm = tb.von_mises_v(st)
        bf = tb.boundary_faces(mesh.elements)[:, :3]
        used, inv = np.unique(bf.ravel(), return_inverse=True)
        Xc = mesh.nodes[used] @ c['R'].T + c['t']
        parts_X.append(Xc)
        parts_T.append(inv.reshape(-1, 3) + off)
        parts_U.append(u_c[used] @ c['R'].T)
        parts_V.append(vm[used])
        parts_nax.append(np.zeros(len(used)))
        parts_mb.append(np.zeros(len(used)))
        off += len(used)
        se_rep.append({'label': c['label'], 'nodes': s['nodes'], 'n_nodes': int(mesh.n_nodes),
                       'n_elements': int(mesh.n_elements), 'element_type': mesh.element_type,
                       'interface_dofs': 6 * len(idx), 'n_modal': int(c['n_modal']), 'cache_hit': c['cache_hit'],
                       'key': c['key'], 'fit_residual_m': c['fit_residual_m'], 'max_von_mises_pa': float(vm.max()),
                       'max_displacement_m': float(np.linalg.norm(u_c, axis=1).max()),
                       'mass_kg': float(_tet_volume(mesh) * float(c['material'].get('rho') or 0.0))})
    X = np.vstack(parts_X)
    T = np.vstack(parts_T)
    Uv = np.vstack(parts_U)
    V = np.concatenate(parts_V)
    summary = _summary(spec, m, sol, se_rep, X, T, Uv, V, t0, tier)
    emit(95, 'resultados')
    return {'nodes': X.tolist(), 'elements': T.tolist(), 'surface_triangles': T.tolist(),
            'displacement': Uv.tolist(), 'displacement_magnitude': np.linalg.norm(Uv, axis=1).tolist(),
            'von_mises_nodal': V.tolist(), 'von_mises_elemental': V[T].mean(1).tolist(),
            'extra_fields': {'nax': np.concatenate(parts_nax) / 1e3, 'mb': np.concatenate(parts_mb) / 1e3},
            'solve_info': {'method': 'pórtico Timoshenko, directo', 'converged': True,
                           'final_residual': sol['residual']},
            'summary': summary}


def _tet_volume(mesh) -> float:
    from app.design.services.post.data import tet_volumes
    return float(tet_volumes(mesh.nodes, mesh.elements).sum())


def _vertex_forces(m, diagrams, EL, XS):
    nax, mb = np.zeros(len(XS)), np.zeros(len(XS))
    for ei, e in enumerate(m.elems):
        sel = np.flatnonzero(EL == ei)
        if not len(sel):
            continue
        x = (XS[sel] - m.X[e['i']]) @ e['R'][0]
        d = diagrams[ei]
        nax[sel] = np.interp(x, d['x'], d['N'])
        mb[sel] = np.hypot(np.interp(x, d['x'], d['My']), np.interp(x, d['x'], d['Mz']))
    return nax, mb


def _member_rows(m, sol, sigma_y):
    rows = []
    U, D = sol['U'], sol['diagrams']
    for mi, mb in enumerate(m.members):
        xs, cols = [], {c: [] for c in ('N', 'Vy', 'Vz', 'T', 'My', 'Mz')}
        vm_max = 0.0
        for ei in mb['elems']:
            e, d = m.elems[ei], D[ei]
            xs.append(e['s0'] * mb['L'] + d['x'])
            for c in cols:
                cols[c].append(d[c])
            for k in range(len(d['x'])):
                for loop in e['p']['outline']:
                    vm_max = max(vm_max, float(m.fibre_stress(e['p'], d['N'][k], d['My'][k], d['Mz'][k], d['T'][k],
                                                              loop[:, 0], loop[:, 1])[2].max()))
        x = np.concatenate(xs)
        c = {k: np.concatenate(v) for k, v in cols.items()}
        tau_v = max(np.abs(c['Vy']).max() / mb['p']['Asy'], np.abs(c['Vz']).max() / mb['p']['Asz'])
        nodes = [mb['a']] + [e['j'] for e in (m.elems[i] for i in mb['elems'])]
        defl = max(float(np.linalg.norm(U[6 * n: 6 * n + 3])) for n in nodes)
        row = {'id': mb['id'], 'a': m.node_ids[mb['a']], 'b': m.node_ids[mb['b']], 'length_m': mb['L'],
               'section': mb['section'], 'releases': mb['releases'],
               'max': {k: float(np.abs(v).max()) for k, v in c.items()},
               'max_von_mises_pa': vm_max, 'shear_stress_pa': float(tau_v), 'max_displacement_m': defl}
        if sigma_y:
            row['utilisation'] = vm_max / sigma_y
        if mi < MAX_DIAGRAM_MEMBERS:
            row['diagram'] = {'x': x.tolist(), **{k: v.tolist() for k, v in c.items()}}
        rows.append(row)
    return rows


def _summary(spec, m, sol, se_rep, X, T, Uv, V, t0, tier):
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    mat = spec.get('material') or {}
    U, R, F = sol['U'], sol['R'], sol['F']
    N = m.N
    U6 = U[:6 * N].reshape(-1, 6)
    R6 = R[:6 * N].reshape(-1, 6)
    sy = float((spec.get('frame') or {}).get('sigma_y') or mat.get('sigma_y') or 0.0)
    rows = _member_rows(m, sol, sy)
    nodes = [{'id': nid, 'u_m': U6[i, :3].tolist(), 'rot_rad': U6[i, 3:].tolist(),
              **({'reaction_N': R6[i, :3].tolist(), 'reaction_Nm': R6[i, 3:].tolist()}
                 if np.any(R6[i] != 0) else {})} for i, nid in enumerate(m.node_ids)]
    rho = m.rho
    mass = sum(mb['p']['A'] * mb['L'] for mb in m.members) * rho + sum(s['mass_kg'] for s in se_rep)
    ext = F[:6 * N].reshape(-1, 6)
    Fsum = ext[:, :3].sum(0)                      # incl. member line loads / gravity and the components' gravity
    Rsum = R6[:, :3].sum(0)
    applied = Fsum
    eq = float(np.linalg.norm(Fsum + Rsum) / max(np.linalg.norm(Fsum), np.abs(R6).max(), 1e-300))
    umag = np.linalg.norm(Uv, axis=1)
    vmax = float(max([r['max_von_mises_pa'] for r in rows] + [s['max_von_mises_pa'] for s in se_rep] + [0.0]))
    s = {'physics': ['structural'], 'n_nodes': int(len(X)), 'n_elements': int(len(m.elems)), 'n_dof': int(m.ndof),
         'element_type': 'Timoshenko' + (' + superelementos' if se_rep else ''), 'tier': tier, 'converged': True,
         'n_iterations': 1, 'final_residual': sol['residual'], 'solver_method': 'pórtico Timoshenko, directo',
         'wall_time_s': round(time.perf_counter() - t0, 3), 'material_model': 'linear_elastic_isotropic',
         'max_displacement_m': float(umag.max()), 'max_displacement_mm': round(float(umag.max()) * 1e3, 6),
         'max_von_mises_pa': vmax, 'max_von_mises_mpa': round(vmax / 1e6, 4),
         'max_von_mises_nodal_mpa': round(float(V.max()) / 1e6, 4), 'equilibrium_error': eq,
         'frame': {'n_nodes': int(len(m.node_ids)), 'n_members': len(m.members), 'n_elements': len(m.elems),
                   'nodes': nodes, 'members': rows, 'superelements': se_rep, 'mass_kg': mass,
                   'volume_m3': (mass / rho) if rho > 0 else None,
                   'applied_force_N': applied.tolist(), 'reaction_N': Rsum.tolist(),
                   'max_rotation_rad': float(np.abs(U6[:, 3:]).max()),
                   'max_axial_N': max([r['max']['N'] for r in rows] + [0.0]),
                   'max_moment_Nm': max([max(r['max']['My'], r['max']['Mz']) for r in rows] + [0.0]),
                   'sigma_y': sy or None, 'frame_version': fr.FRAME_VERSION},
         'extra_fields': [{'key': 'nax', 'label': 'Axil N', 'unit': 'kN'},
                          {'key': 'mb', 'label': 'Momento flector |M|', 'unit': 'kN·m'}],
         'mesh': {'source': 'frame', 'n_nodes': int(len(X)), 'n_elements': int(len(m.elems))},
         'mesh_hash': mesh_hash(X, T), 'result_hash': array_hash(U)}
    if sy:
        s['frame']['max_utilisation'] = max([r.get('utilisation', 0.0) for r in rows] + [0.0])
    return s


def _modal_result(spec, m, lam, Phi, M, comps, t0, tier, emit):
    from app.design.services.fem import tet_batch as tb
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    N = m.N
    r = np.zeros((m.ndof, 3))
    for d in range(3):
        r[d:6 * N:6, d] = 1.0
    Mr = M @ r
    tot = np.diag(r.T @ Mr)
    disp, vms, modes = [], [], []
    m.assemble([])
    base = None
    for i in range(len(lam)):
        ph = Phi[:, i]
        gam = ph @ Mr
        f = float(np.sqrt(lam[i]) / (2 * np.pi))
        modes.append({'n': i + 1, 'f_hz': f, 'omega_rad_s': float(np.sqrt(lam[i])), 'rigid': bool(f < 1e-6),
                      'participation': gam.tolist(),
                      'effective_mass_fraction': (gam ** 2 / np.maximum(tot, 1e-300)).tolist()})
        fe = m.end_forces(ph)
        dg = m.internal(fe)
        XS, TS, US, VS, EL = fr.surface(m, ph, dg)
        parts_X, parts_T, parts_U, parts_V = [XS], [TS], [US], [VS]
        off = len(XS)
        for c, s in zip(comps, m.supers):
            idx = s['idx']
            ub = np.concatenate([ph[6 * k: 6 * k + 6] for k in idx])
            eta = ph[s['q0']: s['q0'] + s['n_modal']]
            Rb = np.kron(np.eye(2 * len(idx)), c['R'])
            u_c = se.recover(c['r'], Rb.T @ ub, eta)
            bf = tb.boundary_faces(c['mesh'].elements)[:, :3]
            used, inv = np.unique(bf.ravel(), return_inverse=True)
            parts_X.append(c['mesh'].nodes[used] @ c['R'].T + c['t'])
            parts_T.append(inv.reshape(-1, 3) + off)
            parts_U.append(u_c[used] @ c['R'].T)
            parts_V.append(np.zeros(len(used)))
            off += len(used)
        X, T = np.vstack(parts_X), np.vstack(parts_T)
        u = np.vstack(parts_U)
        peak = float(np.linalg.norm(u, axis=1).max()) or 1.0
        u = u / peak * 1e-3
        j = int(np.argmax(np.abs(u)))
        sg = -1.0 if u.ravel()[j] < 0 else 1.0
        disp.append(sg * u)
        vms.append(np.concatenate(parts_V) / peak * 1e-3)
        modes[-1]['shape_scale'] = 1e-3 / peak
        base = (X, T)
    X, T = base
    cum = np.cumsum([md['effective_mass_fraction'] for md in modes], axis=0) if modes else np.zeros((0, 3))
    for md, c in zip(modes, cum):
        md['cumulative_mass_fraction'] = c.tolist()
    labels = [f"Modo {md['n']} · {md['f_hz']:.4g} Hz" for md in modes]
    u0 = disp[0] if disp else np.zeros((len(X), 3))
    s = {'physics': ['structural'], 'analysis': 'modal', 'n_nodes': int(len(X)), 'n_elements': int(len(m.elems)),
         'n_dof': int(m.ndof), 'element_type': 'Timoshenko' + (' + superelementos' if comps else ''), 'tier': tier,
         'converged': True, 'solver_method': 'pórtico Timoshenko, modal directo',
         'wall_time_s': round(time.perf_counter() - t0, 3), 'material_model': 'linear_elastic_isotropic',
         'max_displacement_m': 1e-3, 'max_displacement_mm': 1.0, 'max_von_mises_pa': 0.0, 'max_von_mises_mpa': 0.0,
         'modal': {'modes': modes, 'total_mass_kg': float(tot.max()), 'frequencies_hz': [md['f_hz'] for md in modes],
                   'normalisation': 'max |u| = 1 mm (amplitud arbitraria)'},
         'frame': {'n_nodes': len(m.node_ids), 'n_members': len(m.members), 'n_elements': len(m.elems),
                   'superelements': [{'label': c['label'], 'n_modal': int(c['n_modal']), 'cache_hit': c['cache_hit'],
                                      'key': c['key']} for c in comps], 'frame_version': fr.FRAME_VERSION},
         'mesh': {'source': 'frame', 'n_nodes': int(len(X)), 'n_elements': int(len(m.elems))},
         'mesh_hash': mesh_hash(X, T), 'result_hash': array_hash(np.concatenate([lam, np.abs(Phi).ravel()]))}
    emit(95, 'modos')
    return {'nodes': X.tolist(), 'elements': T.tolist(), 'surface_triangles': T.tolist(),
            'displacement': u0.tolist(), 'displacement_magnitude': np.linalg.norm(u0, axis=1).tolist(),
            'von_mises_nodal': np.zeros(len(X)).tolist(), 'von_mises_elemental': np.zeros(len(T)).tolist(),
            'solve_info': {'method': 'frame_modal', 'converged': True, 'final_residual': 0.0},
            'summary': s,
            'dynamic': {'kind': 'modes', 'values': [md['f_hz'] for md in modes], 'labels': labels,
                        'default_step': 0, 'displacement': disp, 'von_mises': vms, 'unit': 'Hz', 'normalised': True}}
