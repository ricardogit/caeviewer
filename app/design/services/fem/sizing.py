"""Problem size before solving (tier check at enqueue time, plan: 413 on overflow).

Exact for inline meshes, CAE meshes and cached CAD meshes; a calibrated estimate
for uncached CAD meshes and generated cantilevers. The worker always re-checks
the exact size after meshing.
"""
from __future__ import annotations

import math


def estimate_problem_size(spec: dict) -> dict | None:
    source = spec.get('mesh_source', 'inline')
    p = spec.get('mesh_params') or {}

    if source == 'geometry' and spec.get('geometry_id'):
        from app.design.services.fem.cad_mesh import cached_stats, estimate_size, mesh_options
        order = int(p.get('order', 2))
        opts = mesh_options(p)
        return (cached_stats(spec['geometry_id'], p.get('mesh_size'), order, **opts)
                or estimate_size(spec['geometry_id'], p.get('mesh_size'), order, **opts))

    if source == 'cantilever':
        L = float(p.get('length', 0.05)); W = float(p.get('width', 0.01)); H = float(p.get('height', 0.01))
        lc = L / max(1, int(p.get('n_along_length', 12)))
        n_tets = int(1.8 * L * W * H / (lc ** 3 / (6 * math.sqrt(2)))) + 1
        n_nodes = int(n_tets * (1.6 if int(p.get('order', spec.get('element_order', 1))) == 2 else 0.22)) + 1
        return {'n_nodes': n_nodes, 'n_elements': n_tets, 'n_dof': 3 * n_nodes, 'estimated': True}

    if source == 'cae_mesh' and spec.get('mesh_id'):
        from app.cae.models import CAEMesh
        rec = CAEMesh.query.filter_by(id=spec['mesh_id']).first()
        if rec is None or rec.node_count is None:
            return None
        return {'n_nodes': rec.node_count, 'n_elements': rec.element_count or 0,
                'n_dof': 3 * rec.node_count, 'estimated': False}

    if source == 'domain_2d' and spec.get('domain_2d'):        # FASE 10.3: cached 2D mesh, else not known
        try:
            from app.geodata.mesh2d import Mesh2D
            from app.geodata.service import mesh_inputs, mesh_path
            path = mesh_path(mesh_inputs(spec['domain_2d'])['key'])
            if path.exists():
                m = Mesh2D.from_bytes(path.read_bytes())
                return {'n_nodes': m.n_nodes, 'n_elements': m.n_elements, 'n_dof': 3 * m.n_elements,
                        'estimated': False}
        except Exception:
            return None
        return None

    if source == 'shell' and spec.get('shell'):                  # FASE 11.7: exact (structured or inline)
        s = spec['shell']
        if s.get('shape') == 'midsurface':                      # CAD mid-surface: known once meshed
            return None
        if s.get('nodes') is not None:
            n, m = len(s['nodes']), len(s.get('tris') or [])
        elif s.get('shape') == 'cylinder':
            a, b = int(s.get('n_phi') or 16), int(s.get('n_l') or 16)
            n, m = (a + 1) * (b + 1), 2 * a * b
        else:
            a, b = int(s.get('nx') or 16), int(s.get('ny') or 16)
            n, m = (a + 1) * (b + 1), 2 * a * b
        return {'n_nodes': n, 'n_elements': m, 'n_dof': 6 * n, 'estimated': False}

    if source == 'frame' and spec.get('frame'):                  # FASE 11.9: exact for the beams
        f = spec['frame']
        nd = int(f.get('n_div') or 1)
        mem = f.get('members') or []
        n = len(f.get('nodes') or []) + sum(max(int(m.get('n_div') or nd), 1) - 1 for m in mem)
        e = sum(max(int(m.get('n_div') or nd), 1) for m in mem)
        # components of superelements are meshed (and tier-checked) in the worker
        return {'n_nodes': n, 'n_elements': e, 'n_dof': 6 * n, 'estimated': bool(spec.get('superelements'))}

    if source == 'inline' and spec.get('nodes') is not None:
        n = len(spec['nodes'])
        return {'n_nodes': n, 'n_elements': len(spec.get('elements') or []), 'n_dof': 3 * n,
                'estimated': False}
    return None
