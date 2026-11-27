"""Kernel adapter for shell studies (FASE 11.7): spec ``mesh_source 'shell'`` + ``spec['shell']`` → ``shell.solve``.

``spec['shell']``: {shape plate | cylinder, thickness m, plate: length, width, nx, ny; cylinder: radius, length,
angle_deg, n_phi, n_l} or inline {nodes, tris, node_sets}. Node sets: plate x0 x1 y0 y1 all (+ center), cylinder
phi0 phi1 y0 y1 all; BC / load ``face_set`` / ``node_set`` names refer to them (on a shell a "face" is an edge).
BCs: ``shell_dofs`` (0..5 = u v w θx θy θz), else ``dofs``; loads: pressure (whole shell, or the elements whose
nodes are all in the named set), gravity / body_force, force / moment on a node set or at a ``point`` (nearest node).
Results: nodes + triangles (= surface), displacement (N, 3), σvM (max of the two faces) nodal / per element, extra
fields rotation magnitude [mrad], membrane force and bending moment magnitudes.
"""
from __future__ import annotations

import time

import numpy as np

from app.design.services.fem import shell as sh

SHELL_KERNEL_VERSION = 1


def build(spec: dict):
    s = spec.get('shell') or {}
    t = float(s.get('thickness') or 0)
    if t <= 0:
        raise sh.ShellError('La lámina necesita un espesor > 0.')
    if s.get('nodes') is not None:
        X, T = np.asarray(s['nodes'], float), np.asarray(s['tris'], np.int64)
        ns = {k: np.asarray(v, np.int64) for k, v in (s.get('node_sets') or {}).items()}
        ns.setdefault('all', np.arange(len(X)))
    elif s.get('shape', 'plate') == 'plate':
        X, T, ns = sh.plate(float(s['length']), float(s['width']), int(s.get('nx') or 16), int(s.get('ny') or 16))
    elif s['shape'] == 'cylinder':
        a = np.radians(float(s.get('angle_deg') or 90))
        X, T, ns = sh.cylinder(float(s['radius']), float(s['length']), -a / 2 if s.get('centered') else 0.0,
                               a / 2 if s.get('centered') else a, int(s.get('n_phi') or 16), int(s.get('n_l') or 16))
    else:
        raise sh.ShellError(f"Forma de lámina desconocida: {s.get('shape')}")
    if len(T) == 0:
        raise sh.ShellError('La malla de lámina no tiene triángulos.')
    return X, T, ns, t


def _set_name(entry):
    v = entry.get('node_set', entry.get('face_set'))
    if isinstance(v, list):
        if len(v) != 1:
            raise sh.ShellError('En láminas cada condición se aplica a un solo borde o conjunto.')
        v = v[0]
    return v


def translate(spec, X, ns):
    """Spec BCs / loads → shell.solve inputs (named sets checked, points snapped to the nearest node)."""
    ns = dict(ns)
    bcs, loads, snaps = [], [], []
    for k, bc in enumerate(spec.get('bcs') or []):
        if not ({'dofs'} & set(bc) or 'shell_dofs' in bc):
            raise sh.ShellError(f"Condición «{bc.get('label', k)}» no aplica a una lámina (solo apoyos).")
        dofs = [int(d) for d in (bc.get('shell_dofs') or bc['dofs'])]
        vals = bc.get('values') if not bc.get('shell_dofs') else None
        name = _set_name(bc) or 'x0'
        if name not in ns:
            raise sh.ShellError(f"Borde «{name}» no existe en la lámina (bordes: {', '.join(sorted(ns))}).")
        bcs.append({'node_set': name, 'dofs': dofs, 'values': list(vals) if vals else [0.0] * len(dofs)})
    for k, ld in enumerate(spec.get('loads') or []):
        e = {kk: ld[kk] for kk in ('pressure', 'gravity', 'body_force', 'force', 'moment') if kk in ld}
        if not e:
            raise sh.ShellError(f"Carga «{ld.get('label', k)}» no aplica a una lámina "
                                '(presión, gravedad, fuerza o momento).')
        if ld.get('point') is not None:
            p = np.asarray(ld['point'], float)
            i = int(np.argmin(np.linalg.norm(X - p, axis=1)))
            name = f'@point{k}'
            ns[name] = np.array([i])
            snaps.append({'label': ld.get('label'), 'node': i, 'distance_m': float(np.linalg.norm(X[i] - p))})
            e['node_set'], e['total'] = name, True
        elif 'force' in e or 'moment' in e:
            name = _set_name(ld) or 'x1'
            if name not in ns:
                raise sh.ShellError(f"Borde «{name}» no existe en la lámina (bordes: {', '.join(sorted(ns))}).")
            e['node_set'] = name
        else:
            name = _set_name(ld)
            if name and name not in ('all', '@all', '@free', 'surface'):
                if name not in ns:
                    raise sh.ShellError(f"Conjunto «{name}» no existe en la lámina.")
                e['element_set'] = name
        loads.append(e)
    if not bcs:
        raise sh.ShellError('La lámina no tiene apoyos.')
    return bcs, loads, ns, snaps


def run(spec: dict, emit, tier: int, check_tier) -> dict:
    from app.design.services.traceability.hasher import array_hash, mesh_hash
    t0 = time.perf_counter()
    emit(5, 'malla de lámina')
    X, T, ns, t = build(spec)
    check_tier(len(X), len(T), 6 * len(X), tier)
    mat = spec.get('material') or {}
    if mat.get('type', 'linear_elastic_isotropic') not in ('linear_elastic_isotropic',):
        raise sh.ShellError('Las láminas admiten solo material elástico lineal isótropo.')
    bcs, loads, ns, snaps = translate(spec, X, ns)
    emit(30, 'ensamblando y resolviendo la lámina')
    r = sh.solve(X, T, t, mat, bcs, loads, ns)
    u6 = r['u6']
    u = u6[:, :3]
    umag = np.linalg.norm(u, axis=1)
    rot = np.linalg.norm(u6[:, 3:], axis=1)
    A = r['area']
    nmag = sh.nodal_average(T, A, np.linalg.norm(r['N'], axis=1), len(X))
    mmag = sh.nodal_average(T, A, np.linalg.norm(r['M'], axis=1), len(X))
    Fsum = r['F'].reshape(-1, 6)[:, :3].sum(0)
    Rsum = r['reactions'][:, :3].sum(0)
    E = float(mat['E'])
    area = float(A.sum())
    s = {'physics': ['structural'], 'n_nodes': len(X), 'n_elements': len(T), 'n_dof': 6 * len(X),
         'element_type': 'MITC3', 'tier': tier, 'converged': r['free_residual'] < 1e-8,
         'n_iterations': 1, 'final_residual': r['free_residual'], 'solver_method': 'lámina MITC3, directo',
         'wall_time_s': round(time.perf_counter() - t0, 3), 'material_model': 'linear_elastic_isotropic',
         'max_displacement_m': float(umag.max()), 'max_displacement_mm': round(float(umag.max()) * 1e3, 6),
         'max_von_mises_pa': float(r['vm_el'].max()), 'max_von_mises_mpa': round(float(r['vm_el'].max()) / 1e6, 4),
         'max_von_mises_nodal_mpa': round(float(r['vm_nodal'].max()) / 1e6, 4),
         'equilibrium_error': float(np.linalg.norm(Fsum + Rsum) / max(np.linalg.norm(r['F'][:]), 1e-300)),
         'shell': {'thickness_m': t, 'area_m2': area, 'mass_kg': area * t * float(mat.get('rho') or 0.0),
                   'E': E, 'nu': float(mat['nu']), 'max_rotation_rad': float(rot.max()),
                   'max_membrane_N_m': float(np.linalg.norm(r['N'], axis=1).max()),
                   'max_moment_N': float(np.linalg.norm(r['M'], axis=1).max()),
                   'applied_force_N': Fsum.tolist(), 'reaction_N': Rsum.tolist(),
                   'edges': sorted(k for k in ns if not k.startswith('@')), 'points': snaps,
                   'kernel_version': SHELL_KERNEL_VERSION},
         'extra_fields': [{'key': 'rot', 'label': 'Giro', 'unit': 'mrad'},
                          {'key': 'nmem', 'label': 'Esfuerzo de membrana |N|', 'unit': 'N/mm'},
                          {'key': 'mbend', 'label': 'Momento flector |M|', 'unit': 'N·mm/mm'}],
         'mesh': {'source': 'shell', 'shape': (spec.get('shell') or {}).get('shape', 'inline'),
                  'n_nodes': len(X), 'n_elements': len(T)},
         'mesh_hash': mesh_hash(X, T), 'result_hash': array_hash(u6)}
    emit(95, 'resultados de la lámina')
    return {'nodes': X.tolist(), 'elements': T.tolist(), 'surface_triangles': T.tolist(),
            'displacement': u.tolist(), 'displacement_magnitude': umag.tolist(),
            'von_mises_nodal': r['vm_nodal'].tolist(), 'von_mises_elemental': r['vm_el'].tolist(),
            'extra_fields': {'rot': rot * 1e3, 'nmem': nmag * 1e-3, 'mbend': mmag},
            'solve_info': {'method': s['solver_method'], 'converged': s['converged'],
                           'final_residual': s['final_residual']},
            'summary': s, 'u6': u6}
