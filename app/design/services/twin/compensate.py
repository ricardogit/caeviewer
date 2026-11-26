"""Shape compensation (FASE 11.6): the manufacturing shape X_c whose deformed shape under the process loads of the
study (springback, thermal warp, clamping, gravity sag…) is the nominal one: X_c + u(X_c) = X_nom.

Fixed point on the mesh nodes with the morph as the shape operator: X_{k+1} = X_k − ω (X_k + u(X_k) − X_nom),
X_0 = X_nom − u(X_nom) after the first solve (the one-step mirror). Each iterate is applied through ``morph.apply``
(fold / volume-ratio checks, T10 mids straightened when they fold), so a compensation that inverts elements stops
with a clear error. Converges linearly with the rate ‖∂u/∂X‖ (geometric sensitivity of the deformation): for small
strain / small rotation one or two corrections; large deformation converges more slowly. When the residual grows
(or the corrected shape does not solve) the step is halved from the last accepted shape (≤ 6 times, then an error);
the step then grows back by 1.5× per accepted iteration up to ω.

Spec ``compensation`` {max_iter 8, tol 1e-3 (max residual / max |u|), relax 1.0}: the kernel runs the loop, the
stored result is the last solve **on the compensated mesh** (its deformed shape = the nominal), with summary
``compensation`` {iterations, history [{iteration, max_residual_m, rms_residual_m, max_u_m}], converged,
max_offset_m, residual_ratio} and fields ``comp`` (offset X_c − X_nom along the outward normal, mm) and
``comp_mag`` (|X_c − X_nom|, mm). ``GET /api/design/twin/run/<id>/stl`` = the compensated surface (mm)."""
from __future__ import annotations

import time

import numpy as np

DEFAULTS = {'max_iter': 8, 'tol': 1e-3, 'relax': 1.0}
MAX_HALVINGS = 6


class CompensationError(ValueError):
    pass


def _morphed(mesh0, X: np.ndarray):
    from app.design.services.fem import morph as mo
    try:
        out, rep = mo.apply(mesh0, {'handles': [{'amount': 1.0}]}, U=(X - mesh0.nodes)[None],
                            info={'handles': [{'kind': 'compensation', 'label': 'compensación'}]})
    except mo.MorphError as e:
        raise CompensationError(f'Compensación: la forma corregida invierte elementos ({e}). Reduce la relajación '
                                'o revisa las cargas del proceso.') from e
    return out, rep


def _normals(mesh) -> np.ndarray:
    from app.design.services.fem import tet_batch as tb
    tris = tb.boundary_faces(mesh.elements)
    sign = tb.outward_sign(mesh.nodes, mesh.elements, tris).astype(float)
    X = mesh.nodes[tris[:, :3]]
    fn = np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]) * sign[:, None]
    n = np.zeros_like(mesh.nodes)
    for c in range(tris.shape[1]):
        np.add.at(n, tris[:, c], fn)
    return n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-300)


def run(kernel, run_id, spec: dict, socketio) -> dict:
    st = {**DEFAULTS, **{k: v for k, v in (spec.get('compensation') or {}).items() if v is not None}}
    max_iter, tol, relax = int(st['max_iter']), float(st['tol']), float(st['relax'])
    if not (1 <= max_iter <= 50 and 0 < tol < 1 and 0 < relax <= 1.5):
        raise CompensationError('Compensación: max_iter 1–50, tol en (0, 1), relajación en (0, 1.5].')
    inner = {k: v for k, v in spec.items() if k != 'compensation'}
    t0 = time.perf_counter()
    mesh0, meta = kernel._build_mesh(inner)
    if getattr(mesh0, 'morph_base_nodes', None) is not None and (meta.get('morph') or meta.get('as_built')):
        from app.design.services.fem.morph import follow_points        # joints follow the (morphed) nominal
        inner, _ = follow_points(inner, mesh0.morph_base_nodes, mesh0.elements,
                                 mesh0.nodes - mesh0.morph_base_nodes)
    Xn = mesh0.nodes.copy()
    X, mesh, hist, result, rep = Xn.copy(), mesh0, [], None, None
    converged, w, halvings, accepted = False, relax, 0, None     # accepted = (X, residual, max residual, result…)
    for k in range(max_iter + 1 + MAX_HALVINGS):
        kernel._emit(socketio, run_id, min(90, 5 + int(85 * len(hist) / (max_iter + 1))),
                     f'Compensación: iteración {len(hist)} de {max_iter}', t0)
        try:
            result = kernel._solve(run_id, inner, socketio, mesh=mesh)
        except Exception:
            if accepted is None:
                raise
            result = None                   # the corrected shape does not solve (limit load…): back off
        if result is not None and 'displacement' not in result:
            raise CompensationError('La compensación necesita un estudio con desplazamientos (estructural).')
        if result is not None:
            u = np.asarray(result['displacement'], float).reshape(-1, 3)
            if len(u) != len(Xn):
                raise CompensationError('La compensación necesita una malla fija (sin tornillos sólidos ni refinado).')
            res = X + u - Xn
            um = float(np.linalg.norm(u, axis=1).max()) or 1e-300
            rmax = float(np.linalg.norm(res, axis=1).max())
        if accepted is not None and (result is None or rmax > accepted[2]):   # residual grew: halve the step
            halvings += 1
            if halvings > MAX_HALVINGS:
                raise CompensationError(
                    'Compensación: el residuo crece incluso con pasos pequeños (la deformación del proceso depende '
                    'demasiado de la forma; reduce las cargas o usa un modelo lineal).')
            w *= 0.5
            X = accepted[0] - w * accepted[1]
            mesh, rep = _morphed(mesh0, X)
            X = mesh.nodes.copy()
            continue
        accepted = (X, res, rmax, result, mesh, rep)
        hist.append({'iteration': len(hist), 'max_residual_m': rmax,
                     'rms_residual_m': float(np.sqrt((res ** 2).sum(1).mean())), 'max_u_m': um, 'relax': w})
        if rmax <= tol * um:
            converged = True
            break
        if len(hist) > max_iter:
            break
        w = min(relax, 1.5 * w) if halvings else w
        X = X - w * res
        mesh, rep = _morphed(mesh0, X)
        X = mesh.nodes.copy()                   # straightened T10 mids are part of the shape
    X, _, _, result, mesh, rep = accepted
    off = X - Xn
    n = _normals(mesh0)
    s = result['summary']
    s['compensation'] = {'iterations': len(hist) - 1, 'history': hist, 'converged': converged, 'tol': tol,
                         'relax': relax, 'max_offset_m': float(np.linalg.norm(off, axis=1).max()),
                         'residual_ratio': hist[-1]['max_residual_m'] / hist[-1]['max_u_m'],
                         'one_step_residual_ratio': (hist[1]['max_residual_m'] / hist[1]['max_u_m']
                                                     if len(hist) > 1 else None), 'step_halvings': halvings,
                         'volume_change': (rep or {}).get('volume_change', 0.0)}
    if not converged:
        s.setdefault('warnings', []).append(
            f'La compensación no llegó a la tolerancia en {max_iter} iteraciones (residuo / |u| '
            f'{s["compensation"]["residual_ratio"]:.2e}).')
    result['extra_fields'] = {**(result.get('extra_fields') or {}), 'comp': (off * n).sum(1) * 1e3,
                              'comp_mag': np.linalg.norm(off, axis=1) * 1e3}
    s['extra_fields'] = (s.get('extra_fields') or []) + [
        {'key': 'comp', 'label': 'Compensación (normal, + = añadir material)', 'unit': 'mm'},
        {'key': 'comp_mag', 'label': '|Compensación|', 'unit': 'mm'}]
    if meta:
        s['mesh'] = {**(s.get('mesh') or {}), **{k: v for k, v in meta.items() if k not in ('attempts', 'bridge')}}
    s['compensation']['wall_time_s'] = time.perf_counter() - t0
    return result
