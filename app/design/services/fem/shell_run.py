"""Kernel adapter for shell studies (FASE 11.7): spec ``mesh_source 'shell'`` + ``spec['shell']`` → ``shell.solve``
(or ``shell_solid.solve`` when the study also has solids).

``spec['shell']``:
- ``element`` MITC3 (default, 3-node flat) | MITC6 (6-node curved, ``shell6``): parametric and mid-surface meshes are
  built quadratic; an inline mesh with 6 columns is MITC6 whatever the key;
- parametric {shape plate | cylinder, thickness m, plate: length, width, nx, ny; cylinder: radius, length, angle_deg,
  n_phi, n_l} — node sets plate x0 x1 y0 y1 all (+ center), cylinder phi0 phi1 y0 y1 all;
- inline {nodes, tris, node_sets, thickness (scalar or per triangle)};
- CAD {shape midsurface, faces [CAD face indices of one side of the wall], mesh_size (model units), thickness m |
  None = measured} with ``spec['geometry_id']``: the mid-surface of the solid holding those faces
  (``midsurface.mid_surface``, cached under ``DATA_DIR/meshes/<geometry>/shell_<key>.npz``); node sets ``F_<i>`` =
  the CAD faces touching it (side faces = its edges). The **other solids** of the geometry are meshed with
  tetrahedra (``cad_mesh.mesh_geometry(only_solids=…)``, ``mesh_params``) and coupled to the shell edges that touch
  them (``shell_solid``).

BC / load targets: ``face_set`` / ``node_set`` names (str or list) of the shell sets or of the solid's face / node sets
(each name goes to the part that has it). Shell BCs: ``shell_dofs`` (0..5 = u v w θx θy θz), else ``dofs``; solid
BCs: translational ``dofs``. Loads: pressure (whole shell, or the triangles whose nodes are all in the set; on a solid
face set → solid), gravity / body force (both), force / moment on a set or at a ``point`` (nearest shell node).
Results: nodes = solid nodes + shell nodes, surface = solid boundary + shell triangles, displacement, σvM (shell: max
of the two faces), extra fields rotation [mrad], |N| [N/mm], |M| [N·mm/mm] (0 on solids).
"""
from __future__ import annotations

import hashlib
import json
import time

import numpy as np

from app.design.services.fem import shell as sh

SHELL_KERNEL_VERSION = 2          # 2: CAD mid-surface, shell–solid coupling, per-triangle thickness


def build(spec: dict):
    """Shell part of a spec → (X, tris, node_sets, thickness scalar | per triangle)."""
    s = spec.get('shell') or {}
    if s.get('shape') == 'midsurface':
        m = _midsurface(spec)
        return m['nodes'], m['tris'], m['node_sets'], m['thickness']
    # inline meshes may carry junction ties {nodes, masters, weights} (tests / hito): see ``ties_of``
    t = s.get('thickness')
    if t is None or np.any(np.asarray(t, float) <= 0):
        raise sh.ShellError('La lámina necesita un espesor > 0.')
    if s.get('nodes') is not None:
        X, T = np.asarray(s['nodes'], float), np.asarray(s['tris'], np.int64)
        ns = {k: np.asarray(v, np.int64) for k, v in (s.get('node_sets') or {}).items()}
        ns.setdefault('all', np.arange(len(X)))
    elif s.get('shape', 'plate') == 'plate':
        X, T, ns = sh.plate(float(s['length']), float(s['width']), int(s.get('nx') or 16), int(s.get('ny') or 16),
                            order=order(s))
    elif s['shape'] == 'cylinder':
        a = np.radians(float(s.get('angle_deg') or 90))
        X, T, ns = sh.cylinder(float(s['radius']), float(s['length']), -a / 2 if s.get('centered') else 0.0,
                               a / 2 if s.get('centered') else a, int(s.get('n_phi') or 16), int(s.get('n_l') or 16),
                               order=order(s))
    else:
        raise sh.ShellError(f"Forma de lámina desconocida: {s.get('shape')}")
    if len(T) == 0:
        raise sh.ShellError('La malla de lámina no tiene triángulos.')
    t = np.asarray(t, float)
    return X, T, ns, (float(t) if t.ndim == 0 else t)


def order(s: dict) -> int:
    e = s.get('element') or 'MITC3'
    if e not in ('MITC3', 'MITC6'):
        raise sh.ShellError(f'Elemento de lámina desconocido: {e} (MITC3 | MITC6).')
    return 2 if e == 'MITC6' else 1


def _midsurface_key(geo, s: dict) -> str:
    import gmsh
    from app.design.services.fem.midsurface import MIDSURFACE_VERSION
    key = {'digest': geo.digest, 'sha256': geo.sha256, 'faces': sorted(int(f) for f in s['faces']),
           'h': round(float(s['mesh_size']), 9), 't': s.get('thickness'), 'gmsh': gmsh.GMSH_API_VERSION,
           'mid': MIDSURFACE_VERSION}
    if order(s) == 2:
        key['order'] = 2
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]


def _midsurface(spec: dict) -> dict:
    """Mid-surface of the CAD solid holding ``shell.faces`` (cached) + which solid it is + all solids."""
    from app.design.services.fem import cad_mesh as cm
    from app.design.services.fem.midsurface import MidSurfaceError, mid_surface
    from app.geometry.storage import abs_path, data_dir
    s = spec['shell']
    if not spec.get('geometry_id'):
        raise sh.ShellError('La superficie media necesita la geometría CAD del estudio.')
    geo, faces, solids = cm._load(spec['geometry_id'])
    by_index = {int(f['index']): f for f in faces}
    picked = [int(f) for f in s.get('faces') or []]
    if not picked or any(f not in by_index for f in picked):
        raise sh.ShellError('Elige las caras de un lado de la pared (las caras de referencia de la lámina).')
    sol = {by_index[f].get('solid') for f in picked}
    if len(sol) != 1:
        raise sh.ShellError('Las caras de referencia de la lámina deben ser de un mismo sólido.')
    solid = sol.pop()
    h = float(s.get('mesh_size') or cm.default_mesh_size(geo, solids))
    s = {**s, 'mesh_size': h}
    base = {'solid': solid, 'solids': [int(x['index']) for x in solids]}
    path = data_dir() / 'meshes' / str(geo.id) / f'shell_{_midsurface_key(geo, s)}.npz'
    if path.exists():
        z = np.load(path, allow_pickle=False)
        sets = json.loads(str(z['sets']))
        ties = {k: z[f'tie_{k}'] for k in ('nodes', 'masters', 'weights')} if 'tie_nodes' in z.files else None
        return {'nodes': z['nodes'], 'tris': z['tris'], 'thickness': z['thickness'], 'ties': ties,
                'node_sets': {k: np.asarray(v, np.int64) for k, v in sets.items()},
                'report': {**json.loads(str(z['report'])), 'cache_hit': True}, **base}
    scale = cm.UNIT_TO_M.get(geo.units or 'mm', 1e-3)
    one = len(solids) > 1
    occ = {'faces': [f for f in faces if f.get('solid') == solid] if one else faces,
           'solids': [x for x in solids if x['index'] == solid] if one else solids, 'scale': geo.scale}
    t_model = float(s['thickness']) / scale if s.get('thickness') else None
    try:
        with cm._gmsh_lock:
            m = mid_surface(str(abs_path(geo.brep_uri)), occ, picked, h, scale, t_model, isolate=one,
                            order=order(s))
    except MidSurfaceError as e:
        raise sh.ShellError(str(e)) from e
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, nodes=m['nodes'], tris=m['tris'], thickness=m['thickness'],
             **{f'tie_{k}': v for k, v in m['ties'].items()},
             sets=json.dumps({k: v.tolist() for k, v in m['node_sets'].items()}), report=json.dumps(m['report']))
    return {**m, 'report': {**m['report'], 'cache_hit': False}, **base}


def _names(entry, default=None):
    v = entry.get('node_set', entry.get('face_set'))
    if v is None:
        v = default
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def _union(ns, names):
    if len(names) == 1:
        return names[0]
    key = '@' + '+'.join(sorted(names))
    ns[key] = np.unique(np.concatenate([ns[n] for n in names]))
    return key


def translate(spec, X, ns, solid=None):
    """Spec BCs / loads → (shell bcs, shell loads, node sets, point snaps, solid bcs, solid loads). ``solid`` = the
    solid FEMMesh of a coupled study (names found in its face / node sets go there)."""
    ns = dict(ns)
    bcs, loads, snaps, sbcs, sloads = [], [], [], [], []
    ssets = (set(solid.face_sets) | set(solid.node_sets)) if solid is not None else set()

    def split(names, what):
        bad = [n for n in names if n not in ns and n not in ssets]
        if bad:
            raise sh.ShellError(f"{what} «{bad[0]}» no existe en la lámina (bordes: "
                                f"{', '.join(sorted(k for k in ns if not k.startswith('@')))}).")
        return [n for n in names if n in ns], [n for n in names if n in ssets and n not in ns]

    for k, bc in enumerate(spec.get('bcs') or []):
        if not ('dofs' in bc or 'shell_dofs' in bc):
            raise sh.ShellError(f"Condición «{bc.get('label', k)}» no aplica a una lámina (solo apoyos).")
        a, b = split(_names(bc, 'x0'), 'Borde')
        vals = bc.get('values') if not bc.get('shell_dofs') else None
        if a:
            dofs = [int(d) for d in (bc.get('shell_dofs') or bc['dofs'])]
            bcs.append({'node_set': _union(ns, a), 'dofs': dofs, 'values': list(vals) if vals else [0.0] * len(dofs)})
        if b:
            d3 = [int(d) for d in bc.get('dofs') or [0, 1, 2] if int(d) < 3]
            key = 'face_set' if all(n in solid.face_sets for n in b) else 'node_set'
            sbcs.append({key: b, 'dofs': d3, 'values': list(vals)[:len(d3)] if vals else [0.0] * len(d3)})
    rho = float((spec.get('material') or {}).get('rho') or 0.0)
    for k, ld in enumerate(spec.get('loads') or []):
        e = {kk: ld[kk] for kk in ('pressure', 'gravity', 'body_force', 'force', 'moment') if kk in ld}
        if not e:
            raise sh.ShellError(f"Carga «{ld.get('label', k)}» no aplica a una lámina "
                                '(presión, gravedad, fuerza o momento).')
        if 'gravity' in e or 'body_force' in e:
            loads.append(e)
            if solid is not None:
                sloads.append({**e, 'density': rho})
            continue
        if ld.get('point') is not None:
            p = np.asarray(ld['point'], float)
            i = int(np.argmin(np.linalg.norm(X - p, axis=1)))
            name = f'@point{k}'
            ns[name] = np.array([i])
            snaps.append({'label': ld.get('label'), 'node': i, 'distance_m': float(np.linalg.norm(X[i] - p))})
            loads.append({**e, 'node_set': name, 'total': True})
            continue
        names = _names(ld, 'x1' if ('force' in e or 'moment' in e) else None)
        if 'pressure' in e and (not names or names[0] in ('all', '@all', '@free', 'surface')):
            loads.append(e)
            continue
        a, b = split(names, 'Conjunto')
        if a and b and 'force' in e:
            raise sh.ShellError('Una fuerza total debe ir a la lámina o al sólido, no a los dos a la vez.')
        if a:
            key = 'node_set' if ('force' in e or 'moment' in e) else 'element_set'
            loads.append({**e, key: _union(ns, a)})
        if b:
            if 'moment' in e:
                raise sh.ShellError('Los momentos solo se aplican a bordes de la lámina (los sólidos no tienen giros).')
            key = 'face_set' if all(n in solid.face_sets for n in b) else 'node_set'
            sloads.append({**e, key: b})
    if not bcs and not sbcs:
        raise sh.ShellError('La lámina no tiene apoyos.')
    return bcs, loads, ns, snaps, sbcs, sloads


def run(spec: dict, emit, tier: int, check_tier) -> dict:
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    t0 = time.perf_counter()
    emit(5, 'malla de lámina')
    mat = spec.get('material') or {}
    if mat.get('type', 'linear_elastic_isotropic') not in ('linear_elastic_isotropic',):
        raise sh.ShellError('Las láminas admiten solo material elástico lineal isótropo.')
    s_in = spec.get('shell') or {}
    solid = None
    mesh_info = {'source': 'shell', 'shape': s_in.get('shape', 'inline')}
    if s_in.get('shape') == 'midsurface':
        mid = _midsurface(spec)
        X, T, ns, t = mid['nodes'], mid['tris'], mid['node_sets'], mid['thickness']
        ties = mid.get('ties')
        mesh_info['midsurface'] = mid['report']
        others = [i for i in mid['solids'] if i != mid['solid']]
        if others:
            from app.design.services.fem import cad_mesh as cm
            p = spec.get('mesh_params') or {}
            emit(10, f'mallando {len(others)} sólido(s) acoplado(s)')
            solid, smeta = cm.mesh_geometry(spec['geometry_id'], p.get('mesh_size') or s_in.get('mesh_size'),
                                            int(p.get('order', 2)), only_solids=others, **cm.mesh_options(p))
            mesh_info['solid_mesh'] = {k: smeta.get(k) for k in ('n_nodes', 'n_elements', 'element_type',
                                                                 'mesh_size', 'cache_hit')}
    elif s_in.get('solid') is not None:                  # inline coupled model (tests / hito)
        from app.design.services.fem.mesh import FEMMesh
        so = s_in['solid']
        solid = FEMMesh(np.asarray(so['nodes'], float), np.asarray(so['elements'], np.int64),
                        face_sets={k: np.asarray(v, np.int64) for k, v in (so.get('face_sets') or {}).items()})
        X, T, ns, t = build(spec)
        ties = ties_of(s_in)
    else:
        X, T, ns, t = build(spec)
        ties = ties_of(s_in)
    nsol = solid.n_nodes if solid is not None else 0
    n_dof = 6 * len(X) + 3 * nsol
    check_tier(len(X) + nsol, len(T) + (solid.n_elements if solid is not None else 0), n_dof, tier)
    bcs, loads, ns, snaps, sbcs, sloads = translate(spec, X, ns, solid)
    emit(30, 'ensamblando y resolviendo')
    t_el = np.asarray(t, float) if np.ndim(t) else np.full(len(T), float(t))
    n_coupled = 0
    if solid is None:
        r = sh.solve(X, T, t_el, mat, bcs, loads, ns, ties=ties)
        u6, vm_sh, vm_sh_el, Nm, Mm, A, F = r['u6'], r['vm_nodal'], r['vm_el'], r['N'], r['M'], r['area'], r['F']
        Rsh = r['reactions']
        us, vm_s, vm_s_el, Rs = np.zeros((0, 3)), np.zeros(0), np.zeros(0), np.zeros((0, 3))
        residual = r['free_residual']
    else:
        from app.design.services.fem import shell_solid as ss
        from app.design.services.fem.assembler import assemble_F, dirichlet
        from app.design.services.fem.constitutive import LinearElasticIsotropic
        D = LinearElasticIsotropic(float(mat['E']), float(mat['nu'])).get_D_matrix()
        Fs = assemble_F(solid, sloads) if sloads else np.zeros(3 * nsol)
        presc = dirichlet(solid, sbcs) if sbcs else (np.zeros(0, np.int64), np.zeros(0))
        try:
            r = ss.solve(solid, D, Fs, presc, X, T, t_el, mat, bcs, loads, ns, ties=ties)
        except ss.CouplingError as e:
            raise sh.ShellError(str(e)) from e
        u6, vm_sh, vm_sh_el, Nm, Mm, A = r['u6'], r['vm_shell'], r['vm_shell_el'], r['N'], r['M'], r['area']
        us, vm_s, vm_s_el, F = r['u_solid'], r['vm_solid'], r['vm_solid_el'], r['F']
        sup = np.zeros(3 * nsol, bool)
        sup[presc[0]] = True
        Rs = np.where(sup.reshape(-1, 3), r['reactions_solid'], 0.0)      # coupling forces are internal
        Rsh = r['reactions_shell']
        residual = r['residual']
        n_coupled = r['n_coupled']
    fixed = np.zeros((len(X), 6), bool)
    for bc in bcs:
        fixed[np.ix_(np.asarray(ns[bc['node_set']]), np.asarray(bc['dofs'], int))] = True
    Rsh = np.where(fixed, Rsh, 0.0)
    rot = np.linalg.norm(u6[:, 3:], axis=1)
    u_all = np.vstack([us, u6[:, :3]])
    umag = np.linalg.norm(u_all, axis=1)
    vm_all = np.concatenate([vm_s, vm_sh])
    Fsum = F[:3 * nsol].reshape(-1, 3).sum(0) + F[3 * nsol:].reshape(-1, 6)[:, :3].sum(0)
    Rsum = Rs.sum(0) + Rsh[:, :3].sum(0)
    area = float(A.sum())
    vol_sh = float((A * t_el).sum())
    pad = np.zeros(nsol)
    six = T.shape[1] == 6
    Td = sh.draw_triangles(T)                            # MITC6: 4 linear triangles per element for drawing
    vm_sh_draw = np.repeat(vm_sh_el, 4) if six else vm_sh_el
    etype = 'MITC6' if six else 'MITC3'
    if solid is not None:
        from app.design.services.fem import tet_batch as tb
        nodes = np.vstack([solid.nodes, X])
        surf = np.vstack([tb.boundary_faces(solid.elements)[:, :3], Td + nsol])
        elements = solid.elements
        vol_s = _tet_volume(solid)
    else:
        nodes, surf, elements, vol_s = X, Td, Td, 0.0
    nmag = np.concatenate([pad, sh.nodal_average(T, A, np.linalg.norm(Nm, axis=1), len(X))])
    mmag = np.concatenate([pad, sh.nodal_average(T, A, np.linalg.norm(Mm, axis=1), len(X))])
    rho = float(mat.get('rho') or 0.0)
    vmax = float(max(vm_sh_el.max(), vm_s_el.max() if len(vm_s_el) else 0.0))
    s = {'physics': ['structural'], 'n_nodes': int(len(nodes)),
         'n_elements': int(len(T) + (solid.n_elements if solid is not None else 0)), 'n_dof': int(n_dof),
         'element_type': etype if solid is None else f'{etype} + {solid.element_type}',
         'tier': tier, 'converged': residual < 1e-8, 'n_iterations': 1, 'final_residual': residual,
         'solver_method': f'lámina {etype}, directo' + (' + sólidos acoplados' if solid is not None else ''),
         'wall_time_s': round(time.perf_counter() - t0, 3), 'material_model': 'linear_elastic_isotropic',
         'max_displacement_m': float(umag.max()), 'max_displacement_mm': round(float(umag.max()) * 1e3, 6),
         'max_von_mises_pa': vmax, 'max_von_mises_mpa': round(vmax / 1e6, 4),
         'max_von_mises_nodal_mpa': round(float(vm_all.max()) / 1e6, 4),
         'equilibrium_error': float(np.linalg.norm(Fsum + Rsum) / max(np.linalg.norm(Fsum), np.abs(F).max(), 1e-300)),
         'shell': {'thickness_m': float(np.median(t_el)), 'thickness_min_m': float(t_el.min()),
                   'thickness_max_m': float(t_el.max()), 'area_m2': area, 'volume_m3': vol_sh + vol_s,
                   'mass_kg': (vol_sh + vol_s) * rho, 'E': float(mat['E']), 'nu': float(mat['nu']),
                   'max_rotation_rad': float(rot.max()),
                   'max_membrane_N_m': float(np.linalg.norm(Nm, axis=1).max()),
                   'max_moment_N': float(np.linalg.norm(Mm, axis=1).max()),
                   'applied_force_N': Fsum.tolist(), 'reaction_N': Rsum.tolist(),
                   'edges': sorted(k for k in ns if not k.startswith('@')), 'points': snaps,
                   'node_offset': int(nsol), 'kernel_version': SHELL_KERNEL_VERSION, 'element': etype,
                   'ties': int(len(ties['nodes'])) if ties is not None else 0},
         'extra_fields': [{'key': 'rot', 'label': 'Giro', 'unit': 'mrad'},
                          {'key': 'nmem', 'label': 'Esfuerzo de membrana |N|', 'unit': 'N/mm'},
                          {'key': 'mbend', 'label': 'Momento flector |M|', 'unit': 'N·mm/mm'}],
         'mesh': {**mesh_info, 'n_nodes': int(len(nodes)), 'n_elements': int(len(T))},
         'mesh_hash': mesh_hash(nodes, np.asarray(surf)),
         'result_hash': array_hash(np.concatenate([us.ravel(), u6.ravel()]))}
    if solid is not None:
        s['shell']['coupling'] = {'solid_nodes': int(n_coupled), 'solid_n_nodes': int(nsol),
                                  'solid_n_elements': int(solid.n_elements), 'solid_volume_m3': vol_s}
    emit(95, 'resultados')
    return {'nodes': nodes.tolist(), 'elements': np.asarray(elements).tolist(), 'surface_triangles': surf.tolist(),
            'displacement': u_all.tolist(), 'displacement_magnitude': umag.tolist(),
            'von_mises_nodal': vm_all.tolist(), 'von_mises_elemental': np.concatenate([vm_s_el, vm_sh_draw]).tolist(),
            'extra_fields': {'rot': np.concatenate([pad, rot * 1e3]), 'nmem': nmag * 1e-3, 'mbend': mmag},
            'solve_info': {'method': s['solver_method'], 'converged': s['converged'],
                           'final_residual': s['final_residual']},
            'summary': s, 'u6': u6}


def ties_of(s: dict):
    t = s.get('ties')
    if not t:
        return None
    return {'nodes': np.asarray(t['nodes'], np.int64), 'masters': np.asarray(t['masters'], np.int64),
            'weights': np.asarray(t['weights'], float)}


def _tet_volume(mesh) -> float:
    from app.design.services.post.data import tet_volumes
    return float(tet_volumes(mesh.nodes, mesh.elements).sum())
