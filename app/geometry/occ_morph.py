"""CAD write-back of a deformed study mesh (pythonOCC 7.7) — the morphed / as-built / compensated shape as a B-rep.

Input: the source BREP (mm) and, per CAD face index (TopExp order, 1-based = ``F_<i>`` of the study mesh), the face's
mesh nodes before the change and their displacement (mm). The topology is kept (same faces, edges, vertices, same
TopExp order → entity links by index); only the geometry of what moved is replaced:

* face kinds (``classify``): ``zero`` (nothing moved: exact surface kept) · ``rigid`` (rigid motion: the surface
  transformed, exact) · ``offset`` (rigid + uniform offset along the normal of a plane / cylinder / sphere / torus:
  same analytic type, radius ± δ, same (u, v)) · ``slide`` (the moved nodes still lie on a plane / cylinder: that
  surface, trimming curves re-projected) · ``general`` (cubic B-spline interpolating S(u, v) + d(S(u, v)) on the
  face's **original** (u, v) grid, refined until the mid-cell error ≤ tol: the old trimming curves stay valid);
* edges take the exact motion of an adjacent face (zero > rigid > offset), else the mean of the adjacent faces'
  fields; their new curve is the transformed curve (rigid), a circle (rigid + radial offset), a straight segment or a
  cubic B-spline on the edge's own parameter; vertices likewise;
* then SameParameter + ShapeFix (tolerances) + BRepCheck. A face that breaks the check is redone as ``general``
  (and then the whole write-back fails with the face list).
"""
from __future__ import annotations

import time

import numpy as np

from app.geometry.morph_field import (FaceField, cylinder_fit, interp_curve, interp_tensor, plane_fit,
                                      refined_knots, rigid_offset_fit)
from app.geometry.occ_import import _static

GRID_START = 9
GRID_MAX_POLES = 260         # poles per direction of a refitted face (source knots + refinement)
EDGE_START = 9
EDGE_MAX = 257
OFFSET_TYPES = ('Geom_Plane', 'Geom_CylindricalSurface', 'Geom_SphericalSurface', 'Geom_ToroidalSurface')


class WritebackError(RuntimeError):
    pass


# --- small OCC helpers -------------------------------------------------------------------------------------------

def _trsf(R, t):
    from OCC.Core.gp import gp_Trsf
    T = gp_Trsf()
    T.SetValues(*[float(x) for x in (R[0, 0], R[0, 1], R[0, 2], t[0], R[1, 0], R[1, 1], R[1, 2], t[1],
                                     R[2, 0], R[2, 1], R[2, 2], t[2])])
    return T


def _mat(T):
    """gp_Trsf → (R, t) numpy."""
    R = np.array([[T.Value(i, j) for j in (1, 2, 3)] for i in (1, 2, 3)])
    t = np.array([T.Value(i, 4) for i in (1, 2, 3)])
    return R, t


def _arr(p):
    return np.array([p.X(), p.Y(), p.Z()])


def _pnt(x):
    from OCC.Core.gp import gp_Pnt
    return gp_Pnt(float(x[0]), float(x[1]), float(x[2]))


def _vec_dir(x):
    from OCC.Core.gp import gp_Dir
    return gp_Dir(float(x[0]), float(x[1]), float(x[2]))


def _downcast(h, cls_name):
    import OCC.Core.Geom as G
    return getattr(G, cls_name).DownCast(h)


def read_brep(path):
    from OCC.Core.BRep import BRep_Builder
    from OCC.Core.TopoDS import TopoDS_Shape
    sh = TopoDS_Shape()
    if not _static('BRepTools', 'breptools', 'Read')(sh, str(path), BRep_Builder()):
        raise WritebackError(f'No se pudo leer el BREP {path}')
    return sh


def write_step(shape, path):
    from OCC.Core.IFSelect import IFSelect_RetDone
    from OCC.Core.Interface import Interface_Static
    from OCC.Core.STEPControl import STEPControl_AsIs, STEPControl_Writer
    Interface_Static.SetCVal('write.step.unit', 'MM')
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    if w.Write(str(path)) != IFSelect_RetDone:
        raise WritebackError(f'No se pudo escribir el STEP {path}')
    return str(path)


def volume(shape, eps=1e-9) -> float:
    """Adaptive volume (relative error eps): the default fixed Gauss order is off by 1e-6…1e-4 on B-spline parts
    and depends on where the part sits (a translated Pedestalx 'changed' by 4.5e-6)."""
    from OCC.Core.GProp import GProp_GProps
    g = GProp_GProps()
    _static('BRepGProp', 'brepgprop', 'VolumeProperties')(shape, g, float(eps))
    return float(g.Mass())


def _maps(shape):
    from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
    from OCC.Core.TopTools import TopTools_IndexedMapOfShape
    ms = _static('TopExp', 'topexp', 'MapShapes')
    out = []
    for kind in (TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX):
        m = TopTools_IndexedMapOfShape()
        ms(shape, kind, m)
        out.append(m)
    return out


def _sub(shape, kind):
    from OCC.Core.TopExp import TopExp_Explorer
    ex = TopExp_Explorer(shape, kind)
    while ex.More():
        yield ex.Current()
        ex.Next()


# --- face geometry sampling --------------------------------------------------------------------------------------

class FaceGeom:
    """Surface of one face in its local frame + the location (global = L(local))."""

    def __init__(self, face):
        from OCC.Core.BRep import BRep_Tool
        from OCC.Core.TopLoc import TopLoc_Location
        self.face = face
        self.loc = TopLoc_Location()
        self.surf = BRep_Tool.Surface(face, self.loc)
        self.type = self.surf.DynamicType().Name()
        self.R, self.t = _mat(self.loc.Transformation())
        self.u0, self.u1, self.v0, self.v1 = _static('BRepTools', 'breptools', 'UVBounds')(face)

    def to_global(self, X):
        return X @ self.R.T + self.t

    def to_local(self, X):
        return (X - self.t) @ self.R

    def full_period(self):
        """(u, v): the face spans the whole period of a periodic direction (a closed seam face)."""
        s = self.surf
        fu = s.IsUPeriodic() and abs((self.u1 - self.u0) - s.UPeriod()) <= 1e-9 * s.UPeriod()
        fv = s.IsVPeriodic() and abs((self.v1 - self.v0) - s.VPeriod()) <= 1e-9 * s.VPeriod()
        return fu, fv

    def grid(self, nu, nv, margin=0.02):
        su, sv = self.u1 - self.u0, self.v1 - self.v0
        U1, U2, V1, V2 = self.surf.Bounds()
        fu, fv = self.full_period()
        per_u, per_v = self.surf.IsUPeriodic(), self.surf.IsVPeriodic()
        mu = 0.0 if fu else margin
        mv = 0.0 if fv else margin
        lo_u = self.u0 - mu * su if per_u else max(self.u0 - mu * su, U1)
        hi_u = self.u1 + mu * su if per_u else min(self.u1 + mu * su, U2)
        lo_v = self.v0 - mv * sv if per_v else max(self.v0 - mv * sv, V1)
        hi_v = self.v1 + mv * sv if per_v else min(self.v1 + mv * sv, V2)
        return np.linspace(lo_u, hi_u, nu), np.linspace(lo_v, hi_v, nv)

    def points(self, U, V):
        """Local points (len U, len V, 3)."""
        s = self.surf
        return np.array([[_arr(s.Value(float(u), float(v))) for v in V] for u in U])

    def normals(self, X_local):
        """Unit normals (D1u × D1v, local frame) at the projections of the local points."""
        from OCC.Core.GeomAPI import GeomAPI_ProjectPointOnSurf
        from OCC.Core.GeomLProp import GeomLProp_SLProps
        out = np.zeros((len(X_local), 3))
        for k, x in enumerate(X_local):
            pr = GeomAPI_ProjectPointOnSurf(_pnt(x), self.surf)
            if pr.NbPoints() == 0:
                raise WritebackError('Proyección sobre la cara fallida')
            u, v = pr.LowerDistanceParameters()
            pp = GeomLProp_SLProps(self.surf, u, v, 1, 1e-9)
            n = pp.Normal() if pp.IsNormalDefined() else None
            out[k] = [n.X(), n.Y(), n.Z()] if n is not None else 0.0
        return out

    def distances(self, X_local):
        from OCC.Core.GeomAPI import GeomAPI_ProjectPointOnSurf
        d = np.empty(len(X_local))
        for k, x in enumerate(X_local):
            pr = GeomAPI_ProjectPointOnSurf(_pnt(x), self.surf)
            d[k] = pr.LowerDistance() if pr.NbPoints() else np.inf
        return d


def _inside(face, surf, X_local, tol):
    """Fraction of the local points whose projection lies on the trimmed face. A point the 2-D classifier rejects is
    measured against the trimmed face itself (a node at a sphere pole projects to an arbitrary u)."""
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCC.Core.BRepClass import BRepClass_FaceClassifier
    from OCC.Core.BRepExtrema import BRepExtrema_DistShapeShape
    from OCC.Core.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCC.Core.TopAbs import TopAbs_IN, TopAbs_ON
    from OCC.Core.gp import gp_Pnt2d
    ok = 0
    for x in X_local:
        pr = GeomAPI_ProjectPointOnSurf(_pnt(x), surf)
        if pr.NbPoints() == 0 or pr.LowerDistance() > tol:
            continue
        u, v = pr.LowerDistanceParameters()
        # the projection returns (u, v) in one period; the face's trimming curves may live in another
        us = [u] + ([u - surf.UPeriod(), u + surf.UPeriod()] if surf.IsUPeriodic() else [])
        vs = [v] + ([v - surf.VPeriod(), v + surf.VPeriod()] if surf.IsVPeriodic() else [])
        if any(BRepClass_FaceClassifier(face, gp_Pnt2d(a, b), tol).State() in (TopAbs_IN, TopAbs_ON)
               for a in us for b in vs):
            ok += 1
            continue
        R, t = _mat(face.Location().Transformation())          # X_local is in the surface's frame
        dist = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(_pnt(x @ R.T + t)).Vertex(), face)
        if dist.IsDone() and dist.Value() <= tol:
            ok += 1
    return ok / max(len(X_local), 1)


def match_faces(faces, fields, diag):
    """Field index → face index (1-based). The field's index is tried first; a face whose sample nodes do not lie on
    it is searched among all faces (a mesh face set numbered otherwise)."""
    tol = 1e-4 * diag
    geoms = {i: FaceGeom(f) for i, f in faces.items()}
    out, notes = {}, []
    for i, (P, _D) in fields.items():
        sel = P[np.linspace(0, len(P) - 1, min(12, len(P))).astype(int)]
        if i in geoms and _inside(geoms[i].face, geoms[i].surf, geoms[i].to_local(sel), tol) >= 0.99:
            out[i] = i
            continue
        best = max(geoms, key=lambda j: _inside(geoms[j].face, geoms[j].surf, geoms[j].to_local(sel), tol))
        if _inside(geoms[best].face, geoms[best].surf, geoms[best].to_local(sel), tol) < 0.99:
            raise WritebackError(f'Los nodos de la cara {i} no están sobre ninguna cara del CAD')
        out[i] = best
        notes.append(f'cara {i} de la malla = cara {best} del CAD')
    if len(set(out.values())) != len(out):
        raise WritebackError('Dos conjuntos de caras de la malla caen en la misma cara del CAD')
    return out, notes


# --- motions -----------------------------------------------------------------------------------------------------

class Motion:
    """Displacement of one face (global mm): kind + callable."""

    def __init__(self, kind, field=None, R=None, t=None, delta=0.0, geom=None, extra=None):
        self.kind, self.field, self.R, self.t, self.delta, self.geom = kind, field, R, t, delta, geom
        self.extra = extra or {}

    def __call__(self, X):
        D = self._eval(X)
        if not np.all(np.isfinite(D)):
            raise WritebackError('Campo de desplazamiento no finito en una cara')
        return D

    def _eval(self, X):
        X = np.asarray(X, float).reshape(-1, 3)
        if self.kind == 'zero':
            return np.zeros_like(X)
        if self.kind in ('rigid', 'offset'):
            if self.delta:
                N = self.geom.normals(self.geom.to_local(X)) @ self.geom.R.T
                X2 = X + self.delta * N
            else:
                X2 = X
            return X2 @ self.R.T + self.t - X
        return self.field(X)


# an exact shape is accepted when the nodes deviate ≤ 1e-3 of the face's own motion (the morph's normal offsets come
# from mesh normals: ~4e-4 of δ off the true radial)
EXACT_REL = 1e-3


def shared_masks(fields: dict, diag: float) -> dict:
    """{face: mask of its nodes that also lie in another face's node set} (edge and vertex nodes)."""
    keys = {fi: [tuple(k) for k in np.round(P / (1e-9 * diag)).astype(np.int64)] for fi, (P, _D) in fields.items()}
    count = {}
    for ks in keys.values():
        for k in set(ks):
            count[k] = count.get(k, 0) + 1
    return {fi: np.array([count[k] > 1 for k in ks], bool) for fi, ks in keys.items()}


def classify(geom: FaceGeom, P, D, tol_exact, tol_fit, force_general=False, shared=None):
    """Motion of one face from its nodes P and displacements D (global mm). ``tol_exact`` is the absolute floor;
    the face's own tolerance is max(tol_exact, EXACT_REL · its max |d|)."""
    field = FaceField(P, D, tol_fit * 0.1, shared)
    if field.zero:
        return Motion('zero', field)
    if force_general:
        return Motion('general', field)
    tol_exact = max(tol_exact, EXACT_REL * field.max_d)
    Q = P + D
    rig = rigid_offset_fit(P, Q)
    if rig['residual'] <= tol_exact:
        return Motion('rigid', field, rig['R'], rig['t'], extra={'residual': rig['residual']})
    if geom.type in OFFSET_TYPES:
        N = geom.normals(geom.to_local(P)) @ geom.R.T
        off = rigid_offset_fit(P, Q, N)
        if off['residual'] <= tol_exact:
            return Motion('offset', field, off['R'], off['t'], off['delta'], geom, extra={'residual': off['residual']})
    if geom.type == 'Geom_Plane':
        pl = _downcast(geom.surf, 'Geom_Plane').Position()
        c0 = geom.to_global(_arr(pl.Location())[None])[0]
        n0 = _arr(pl.Direction()) @ geom.R.T
        res0 = float(np.abs((Q - c0) @ n0).max())
        if res0 <= tol_exact:                    # nodes slide within their own plane: keep it exactly
            return Motion('slide', field, extra={'plane': (c0, n0), 'residual': res0})
        c, n, res = plane_fit(Q)
        if res <= tol_exact:
            return Motion('slide', field, extra={'plane': (c, n), 'residual': res})
    if geom.type == 'Geom_CylindricalSurface':
        cyl = _downcast(geom.surf, 'Geom_CylindricalSurface')
        ax = cyl.Position()
        a0 = geom.to_global(_arr(ax.Location())[None])[0]
        w0 = _arr(ax.Direction()) @ geom.R.T
        fit = cylinder_fit(Q, a0, w0, cyl.Radius())
        if fit['residual'] <= tol_exact:
            return Motion('slide', field, extra={'cylinder': fit, 'residual': fit['residual']})
    return Motion('general', field)


# --- new geometry ------------------------------------------------------------------------------------------------

def _local_trsf(geom_R, geom_t, R, t):
    """Global rigid motion (R, t) expressed in a local frame x_g = Rg x_l + tg: x_l' = Rgᵀ(R(Rg x_l + tg) + t − tg)."""
    Rl = geom_R.T @ R @ geom_R
    tl = geom_R.T @ (R @ geom_t + t - geom_t)
    return _trsf(Rl, tl)


def new_surface(geom: FaceGeom, m: Motion, tol_fit):
    """(new local surface, keep_pcurves, info)."""
    from OCC.Core.gp import gp_Ax3, gp_Vec
    s = geom.surf
    if m.kind == 'rigid':
        return _downcast(s.Transformed(_local_trsf(geom.R, geom.t, m.R, m.t)), 'Geom_Surface'), True, {}
    if m.kind == 'offset':
        T = _local_trsf(geom.R, geom.t, m.R, m.t)
        tp = geom.type
        if tp == 'Geom_Plane':
            pl = _downcast(s, 'Geom_Plane')
            n = _arr(pl.Position().Direction())
            base = _downcast(s.Translated(gp_Vec(*[float(x) for x in m.delta * n])), 'Geom_Surface')
        else:
            src = _downcast(s, tp.replace('Geom_', 'Geom_'))
            ax3 = src.Position()
            # sign of the normal vs the radial direction (D1u × D1v may point inwards on an indirect frame)
            u, v = (geom.u0 + geom.u1) / 2, (geom.v0 + geom.v1) / 2
            p = _arr(s.Value(u, v))
            nn = geom.normals(p[None])[0]
            import OCC.Core.Geom as G
            if tp == 'Geom_CylindricalSurface':
                o, w = _arr(ax3.Location()), _arr(ax3.Direction())
                rad = (p - o) - ((p - o) @ w) * w
                r = src.Radius() + np.sign(nn @ rad) * m.delta
                base = G.Geom_CylindricalSurface(ax3, float(r)) if r > 0 else None
            elif tp == 'Geom_SphericalSurface':
                r = src.Radius() + np.sign(nn @ (p - _arr(ax3.Location()))) * m.delta
                base = G.Geom_SphericalSurface(ax3, float(r)) if r > 0 else None
            else:                                                # torus: minor radius
                o, w = _arr(ax3.Location()), _arr(ax3.Direction())
                q = (p - o) - ((p - o) @ w) * w
                ring = o + src.MajorRadius() * q / np.linalg.norm(q)
                r = src.MinorRadius() + np.sign(nn @ (p - ring)) * m.delta
                base = G.Geom_ToroidalSurface(ax3, src.MajorRadius(), float(r)) if r > 0 else None
            if base is None:
                raise WritebackError('El desplazamiento anula el radio de una cara')
            base = _downcast(base, 'Geom_Surface')
        return _downcast(base.Transformed(T), 'Geom_Surface'), True, {'delta_mm': m.delta}
    if m.kind == 'slide':
        import OCC.Core.Geom as G
        if 'plane' in m.extra:
            c, n = m.extra['plane']
            pl = _downcast(s, 'Geom_Plane').Position()
            n_old = _arr(pl.Direction()) @ geom.R.T
            n = n if n @ n_old > 0 else -n
            x_old = _arr(pl.XDirection()) @ geom.R.T
            x = x_old - (x_old @ n) * n
            cl, nl, xl = geom.to_local(c[None])[0], n @ geom.R, (x / np.linalg.norm(x)) @ geom.R
            return _downcast(G.Geom_Plane(gp_Ax3(_pnt(cl), _vec_dir(nl), _vec_dir(xl))), 'Geom_Surface'), False, {}
        f = m.extra['cylinder']
        ax = _downcast(s, 'Geom_CylindricalSurface').Position()
        x_old = _arr(ax.XDirection()) @ geom.R.T
        w = f['axis'] if f['axis'] @ (_arr(ax.Direction()) @ geom.R.T) > 0 else -f['axis']
        x = x_old - (x_old @ w) * w
        x /= np.linalg.norm(x)
        if not any(geom.full_period()):
            # the pcurves are projected again: put the seam (u = 0) opposite the face's mid point, or a face that
            # straddled the new seam gets pcurves wrapped across 0 / 2π (unorientable wire)
            pm = geom.to_global(_arr(s.Value((geom.u0 + geom.u1) / 2, (geom.v0 + geom.v1) / 2))[None])[0]
            rad = (pm - f['point']) - ((pm - f['point']) @ w) * w
            if np.linalg.norm(rad) > 0:
                x = -rad / np.linalg.norm(rad)
        al, wl, xl = geom.to_local(f['point'][None])[0], w @ geom.R, x @ geom.R
        ax3 = gp_Ax3(_pnt(al), _vec_dir(wl), _vec_dir(xl))
        if not ax.Direct():                     # keep the handedness, i.e. the sign of D1u × D1v (face normal)
            ax3.YReverse()
        surf = G.Geom_CylindricalSurface(ax3, float(f['radius']))
        return _downcast(surf, 'Geom_Surface'), False, {'radius_mm': f['radius']}
    return _bspline_surface(geom, m, tol_fit)


def _bspline_surface(geom: FaceGeom, m: Motion, tol_fit):
    from OCC.Core.Geom import Geom_BSplineSurface
    from OCC.Core.TColgp import TColgp_Array2OfPnt
    from OCC.Core.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
    # parameter box (the grid's: 2 % margin, none along a full period) and the source's own knots
    (ulo, uhi), (vlo, vhi) = [(x[0], x[-1]) for x in geom.grid(2, 2)]
    base = {'u': ((), (), 3), 'v': ((), (), 3)}
    if geom.type == 'Geom_BSplineSurface':
        bs = _downcast(geom.surf, 'Geom_BSplineSurface')
        if not bs.IsUPeriodic():
            base['u'] = ([bs.UKnot(i) for i in range(1, bs.NbUKnots() + 1)],
                         [bs.UMultiplicity(i) for i in range(1, bs.NbUKnots() + 1)], bs.UDegree())
        if not bs.IsVPeriodic():
            base['v'] = ([bs.VKnot(i) for i in range(1, bs.NbVKnots() + 1)],
                         [bs.VMultiplicity(i) for i in range(1, bs.NbVKnots() + 1)], bs.VDegree())
    ku, kv = max(3, base['u'][2]), max(3, base['v'][2])
    # start proportional to the face's extent along u and v
    U, V = geom.grid(5, 5)
    X = geom.points(U, V)
    lu = np.linalg.norm(np.diff(X, axis=0), axis=2).sum(0).max()
    lv = np.linalg.norm(np.diff(X, axis=1), axis=2).sum(1).max()
    nu = GRID_START * max(1.0, lu / max(lv, 1e-300)) ** 0.5
    nv = GRID_START * max(1.0, lv / max(lu, 1e-300)) ** 0.5

    def spans(lo, hi, knots):
        return 1 + sum(1 for k in knots if lo < k < hi)
    su, sv = spans(ulo, uhi, base['u'][0]), spans(vlo, vhi, base['v'][0])
    pu, pv = max(1, int(np.ceil(nu / su)) - 1), max(1, int(np.ceil(nv / sv)) - 1)

    def target(Uq, Vq):
        Xg = geom.to_global(geom.points(Uq, Vq).reshape(-1, 3))
        return geom.to_local(Xg + m(Xg)).reshape(len(Uq), len(Vq), 3)
    while True:
        tu = refined_knots(ulo, uhi, *base['u'][:2], base['u'][2], ku, pu)
        tv = refined_knots(vlo, vhi, *base['v'][:2], base['v'][2], kv, pv)
        fit = interp_tensor(tu, ku, tv, kv, target)
        gu, gv = fit['gu'], fit['gv']
        Um, Vm = (gu[1:] + gu[:-1]) / 2, (gv[1:] + gv[:-1]) / 2
        err = float(np.linalg.norm(fit['eval'](Um, Vm) - target(Um, Vm), axis=2).max())
        nu, nv = len(gu), len(gv)
        if err <= tol_fit or (nu >= GRID_MAX_POLES and nv >= GRID_MAX_POLES):
            break
        pu = pu * 2 + 1 if nu < GRID_MAX_POLES else pu
        pv = pv * 2 + 1 if nv < GRID_MAX_POLES else pv
    P = fit['poles']
    poles = TColgp_Array2OfPnt(1, P.shape[0], 1, P.shape[1])
    for i in range(P.shape[0]):
        for j in range(P.shape[1]):
            poles.SetValue(i + 1, j + 1, _pnt(P[i, j]))

    def arrays(kn, mu):
        a, b = TColStd_Array1OfReal(1, len(kn)), TColStd_Array1OfInteger(1, len(mu))
        for k, (x, y) in enumerate(zip(kn, mu)):
            a.SetValue(k + 1, x)
            b.SetValue(k + 1, int(y))
        return a, b
    uk, um = arrays(fit['uknots'], fit['umults'])
    vk, vm = arrays(fit['vknots'], fit['vmults'])
    surf = Geom_BSplineSurface(poles, uk, vk, um, vm, fit['udeg'], fit['vdeg'])
    fu, fv = geom.full_period()
    if fu and surf.IsUClosed():                   # same seam as the source: pcurves at u0 and u0 + period stay valid
        surf.SetUPeriodic()
    if fv and surf.IsVClosed():
        surf.SetVPeriodic()
    return _downcast(surf, 'Geom_Surface'), True, {'grid': [nu, nv], 'fit_error_mm': err}


def new_curve(edge, motion, tol_exact, tol_fit):
    """(new local 3-D curve, loc, kind, info) or None when the edge has no 3-D curve (degenerated)."""
    from OCC.Core.BRep import BRep_Tool
    from OCC.Core.Geom import Geom_BSplineCurve
    from OCC.Core.TColgp import TColgp_Array1OfPnt
    from OCC.Core.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
    from OCC.Core.TopLoc import TopLoc_Location
    if BRep_Tool.Degenerated(edge):
        return None
    loc = TopLoc_Location()
    c, a, b = BRep_Tool.Curve(edge, loc)
    if c is None:
        return None
    Rg, tg = _mat(loc.Transformation())
    to_g = lambda X: X @ Rg.T + tg                    # noqa: E731
    to_l = lambda X: (X - tg) @ Rg                    # noqa: E731
    ctype = c.DynamicType().Name()

    def sample(n):
        T = np.linspace(a, b, n)
        Xl = np.array([_arr(c.Value(float(t))) for t in T])
        Xg = to_g(Xl)
        return T, Xg, Xg + motion(Xg)

    T, Xg, Q = sample(EDGE_START * 2 + 1)
    if np.linalg.norm(Q - Xg, axis=1).max() <= tol_exact * 1e-3:
        return c, loc, 'zero', {}
    rig = rigid_offset_fit(Xg, Q)
    if rig['residual'] <= tol_exact:
        nc = c.Transformed(_local_trsf(Rg, tg, rig['R'], rig['t']))
        return _downcast(nc, 'Geom_Curve'), loc, 'rigid', {}
    if ctype == 'Geom_Circle':
        import OCC.Core.Geom as G
        circ = _downcast(c, 'Geom_Circle')
        ax2 = circ.Position()
        o = _arr(ax2.Location())
        radial = to_l(Xg) - o
        radial /= np.linalg.norm(radial, axis=1)[:, None]
        off = rigid_offset_fit(Xg, Q, radial @ Rg.T)
        r = circ.Radius() + off['delta']
        if off['residual'] <= tol_exact and r > 0:
            nc = G.Geom_Circle(ax2, float(r)).Transformed(_local_trsf(Rg, tg, off['R'], off['t']))
            return _downcast(nc, 'Geom_Curve'), loc, 'circle', {'radius_mm': r}
    # straight segment whose motion is affine in t → degree-1 B-spline (stays straight, same parameter)
    Ql = to_l(Q)
    lin = Ql[0] + np.outer((T - a) / (b - a), Ql[-1] - Ql[0])
    if ctype == 'Geom_Line' and np.linalg.norm(lin - Ql, axis=1).max() <= tol_exact:
        fit = {'poles': Ql[[0, -1]], 'knots': [a, b], 'mults': [2, 2], 'degree': 1}
        kind, err = 'line', 0.0
    else:
        n = EDGE_START
        while True:
            T, Xg, Q = sample(n)
            fit = interp_curve(T, to_l(Q))
            Tm = (T[1:] + T[:-1]) / 2
            Xm = to_g(np.array([_arr(c.Value(float(t))) for t in Tm]))
            err = float(np.linalg.norm(fit['spline'](Tm) - to_l(Xm + motion(Xm)), axis=1).max())
            if err <= tol_fit or n >= EDGE_MAX:
                break
            n = 2 * n - 1
        kind = 'bspline'
    P = fit['poles']
    poles = TColgp_Array1OfPnt(1, len(P))
    for i, p in enumerate(P):
        poles.SetValue(i + 1, _pnt(p))
    kn, mu = TColStd_Array1OfReal(1, len(fit['knots'])), TColStd_Array1OfInteger(1, len(fit['mults']))
    for k, (x, y) in enumerate(zip(fit['knots'], fit['mults'])):
        kn.SetValue(k + 1, float(x))
        mu.SetValue(k + 1, int(y))
    return _downcast(Geom_BSplineCurve(poles, kn, mu, fit['degree']), 'Geom_Curve'), loc, kind, {'fit_error_mm': err}


# --- driver ------------------------------------------------------------------------------------------------------

def _mean_motion(ms):
    ms = [m for m in ms if m is not None]
    for kind in ('zero', 'rigid', 'offset'):
        for m in ms:
            if m.kind == kind:
                return m
    if len(ms) == 1:
        return ms[0]
    return lambda X: sum(m(X) for m in ms) / len(ms)


def deform(brep_path, fields: dict, tol_exact=None, tol_fit=None, force_general=(), forced_same_parameter=True,
           shape_fix=True):
    """Deform the B-rep of ``brep_path`` by the per-face nodal fields {face index: (P mm, D mm)}.

    Returns (shape, report). Faces without a field follow the mean of the fields of their neighbours' edges only
    through their boundary (their surface is refitted as ``general`` with the field of the nearest faces)."""
    from OCC.Core.BRep import BRep_Builder, BRep_Tool
    from OCC.Core.BRepCheck import BRepCheck_Analyzer
    from OCC.Core.ShapeBuild import ShapeBuild_Edge
    from OCC.Core.ShapeFix import ShapeFix_Edge, ShapeFix_Shape
    from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_VERTEX
    from OCC.Core.TopoDS import topods

    t0 = time.perf_counter()
    shape = read_brep(brep_path)
    fmap, emap, vmap = _maps(shape)
    from app.geometry.occ_import import _bbox
    bb = _bbox(shape)
    diag = float(np.linalg.norm(np.array(bb[3:]) - np.array(bb[:3])))
    all_d = np.concatenate([D for _P, D in fields.values()]) if fields else np.zeros((1, 3))
    dmax = float(np.linalg.norm(all_d, axis=1).max())
    tol_exact = tol_exact if tol_exact is not None else 1e-6 * diag
    tol_fit = tol_fit if tol_fit is not None else max(1e-5 * dmax, 1e-7 * diag)
    faces = {i: topods.Face(fmap.FindKey(i)) for i in range(1, fmap.Size() + 1)}
    for i in faces:
        for j in range(i + 1, len(faces) + 1):
            if faces[i].IsPartner(faces[j]):
                raise WritebackError('La geometría repite instancias de una misma cara; no se puede deformar')
    match, notes = match_faces(faces, fields, diag)
    geoms = {i: FaceGeom(f) for i, f in faces.items()}
    motions = {}
    shared = shared_masks(fields, diag)
    for fi, ci in match.items():
        P, D = fields[fi]
        motions[ci] = classify(geoms[ci], P, D, tol_exact, tol_fit, force_general=ci in force_general,
                               shared=shared[fi])
    missing = [i for i in faces if i not in motions]
    if missing:
        P = np.concatenate([p for p, _ in fields.values()])
        D = np.concatenate([d for _, d in fields.values()])
        glob = FaceField(P, D, tol_fit)
        for i in missing:
            motions[i] = Motion('zero', glob) if glob.zero else Motion('general', glob)
        notes.append(f'{len(missing)} caras sin nodos en la malla: siguen el campo global')

    # adjacency
    edge_faces, vert_faces = {}, {}
    for i, f in faces.items():
        for e in _sub(f, TopAbs_EDGE):
            edge_faces.setdefault(emap.FindIndex(e), set()).add(i)
        for v in _sub(f, TopAbs_VERTEX):
            vert_faces.setdefault(vmap.FindIndex(v), set()).add(i)

    B = BRep_Builder()
    sbe = ShapeBuild_Edge()
    # 1) faces: new surface + pcurves carried over (same (u, v)) or rebuilt later
    rebuild, face_info = [], {}
    for i, f in faces.items():
        m = motions[i]
        if m.kind == 'zero':
            face_info[i] = {'kind': 'zero'}
            continue
        g = geoms[i]
        surf, keep, info = new_surface(g, m, tol_fit)
        pcs = []
        seen = set()
        for e in _sub(f, TopAbs_EDGE):
            e = topods.Edge(e)
            k = emap.FindIndex(e)
            if k in seen:
                continue
            seen.add(k)
            rng = BRep_Tool.Range(e, f)                  # a degenerated edge has no 3-D range to fall back on
            if BRep_Tool.IsClosed(e, f):
                c1 = BRep_Tool.CurveOnSurface(topods.Edge(e.Oriented(TopAbs_FORWARD)), f)[0]
                c2 = BRep_Tool.CurveOnSurface(topods.Edge(e.Oriented(TopAbs_REVERSED)), f)[0]
                pcs.append((e, c1, c2, rng))
            else:
                pcs.append((e, BRep_Tool.CurveOnSurface(e, f)[0], None, rng))
        for e, _c1, _c2, _r in pcs:
            sbe.RemovePCurve(e, f)
        B.UpdateFace(f, surf, g.loc, BRep_Tool.Tolerance(f))
        if keep:
            for e, c1, c2, rng in pcs:
                tol = BRep_Tool.Tolerance(e)
                if c2 is not None:
                    B.UpdateEdge(topods.Edge(e.Oriented(TopAbs_FORWARD)), c1, c2, f, tol)
                else:
                    B.UpdateEdge(e, c1, f, tol)
                B.Range(e, f, *rng)
        else:
            rebuild.append((i, [(e, c2 is not None) for e, _c1, c2, _r in pcs]))
        face_info[i] = {'kind': m.kind, **info, 'max_d_mm': m.field.max_d}
        if 'residual' in m.extra:
            face_info[i]['snap_mm'] = m.extra['residual']     # how far the exact shape is from the moved nodes

    # 2) edges and vertices
    edge_kinds = {}
    for k in range(1, emap.Size() + 1):
        e = topods.Edge(emap.FindKey(k))
        mot = _mean_motion([motions.get(i) for i in edge_faces.get(k, ())])
        if getattr(mot, 'kind', None) == 'zero':
            edge_kinds['zero'] = edge_kinds.get('zero', 0) + 1
            continue
        res = new_curve(e, mot, tol_exact, tol_fit)
        if res is None:
            continue
        c, loc, kind, _info = res
        edge_kinds[kind] = edge_kinds.get(kind, 0) + 1
        if kind != 'zero':
            B.UpdateEdge(e, c, loc, BRep_Tool.Tolerance(e))
    for k in range(1, vmap.Size() + 1):
        v = topods.Vertex(vmap.FindKey(k))
        mot = _mean_motion([motions.get(i) for i in vert_faces.get(k, ())])
        if getattr(mot, 'kind', None) == 'zero':
            continue
        p = _arr(BRep_Tool.Pnt(v))
        B.UpdateVertex(v, _pnt(p + mot(p[None])[0]), BRep_Tool.Tolerance(v))

    # 3) trimming curves of the faces whose surface changed parametrisation
    sfe = ShapeFix_Edge()
    for i, edges in rebuild:
        for e, seam in edges:
            sfe.FixAddPCurve(e, faces[i], seam, tol_fit)
    _static('BRepLib', 'breplib', 'SameParameter')(shape, tol_fit, forced_same_parameter)
    gap = _close_gaps(shape, [faces[i] for i, m in motions.items() if m.kind != 'zero'])
    if shape_fix:
        fix = ShapeFix_Shape(shape)
        fix.SetPrecision(tol_fit)
        fix.SetMaxTolerance(max(10 * tol_fit, 1e-3 * diag))
        fix.Perform()
        shape = fix.Shape()

    touching = _fix_touching_wires(shape, cap=max(10 * tol_fit, _max_tol(read_brep(brep_path)), 1e-6 * diag))
    valid = BRepCheck_Analyzer(shape).IsValid()
    bad = []
    if not valid:
        an = BRepCheck_Analyzer(shape)
        fm2 = _maps(shape)[0]
        for i in range(1, fm2.Size() + 1):
            if not an.IsValid(fm2.FindKey(i)):
                bad.append(i)
    rep = {'valid': bool(valid), 'invalid_faces': bad, 'faces': face_info, 'notes': notes,
           'edge_kinds': edge_kinds, 'face_kinds': _count(f['kind'] for f in face_info.values()),
           'tol_exact_mm': tol_exact, 'tol_fit_mm': tol_fit, 'max_displacement_mm': dmax,
           'n_faces': len(faces), 'n_edges': emap.Size(), 'n_vertices': vmap.Size(),
           'same_topology': _maps(shape)[0].Size() == len(faces),
           'max_tolerance_mm': _max_tol(shape), 'vertex_gap_mm': gap, 'touching_wire_vertices': touching,
           'seconds': round(time.perf_counter() - t0, 3)}
    rep['match'] = match
    return shape, rep


def _close_gaps(shape, faces) -> float:
    """Vertex / degenerated-edge tolerances that cover what the deformation opened: a vertex follows its own motion,
    the ends of the new edge curves and of the pcurves on the new surfaces land within the fit error of it (a
    degenerated edge sits on a collapsed side of a refitted B-spline: its wire did not close at 1e-7). Returns the
    largest gap (mm)."""
    from OCC.Core.BRep import BRep_Builder, BRep_Tool
    from OCC.Core.TopAbs import TopAbs_EDGE
    from OCC.Core.TopExp import topexp
    from OCC.Core.TopLoc import TopLoc_Location
    from OCC.Core.TopoDS import topods
    B = BRep_Builder()
    need = {}                                 # vertex hash → (vertex, distance)

    def note(v, x):
        if v.IsNull():
            return 0.0
        d = float(np.linalg.norm(_arr(BRep_Tool.Pnt(v)) - x))
        key = v.TShape().__hash__()
        if d > need.get(key, (None, -1))[1]:
            need[key] = (v, d)
        return d

    worst = 0.0
    for f in faces:
        loc = TopLoc_Location()
        surf = BRep_Tool.Surface(f, loc)
        R, t = _mat(loc.Transformation())
        for e in _sub(f, TopAbs_EDGE):
            e = topods.Edge(e)
            v0, v1 = topexp.FirstVertex(e, False), topexp.LastVertex(e, False)   # at the curve's first / last param
            c2, a, b = BRep_Tool.CurveOnSurface(e, f)
            if c2 is None:
                continue
            ends = [_arr(surf.Value(*_uv(c2.Value(x)))) @ R.T + t for x in (a, b)]
            d = max(note(v0, ends[0]), note(v1, ends[1]))
            if BRep_Tool.Degenerated(e):
                mid = _arr(surf.Value(*_uv(c2.Value((a + b) / 2)))) @ R.T + t
                d = max(d, note(v0, mid))
                if d > BRep_Tool.Tolerance(e):
                    B.UpdateEdge(e, 1.5 * d)
            worst = max(worst, d)
            if BRep_Tool.Degenerated(e):
                continue
            lc = TopLoc_Location()
            res3 = BRep_Tool.Curve(e, lc)
            c3, a3, b3 = res3 if len(res3) == 3 else (None, 0.0, 0.0)
            if c3 is not None:
                R3, t3 = _mat(lc.Transformation())
                worst = max(worst, note(v0, _arr(c3.Value(a3)) @ R3.T + t3), note(v1, _arr(c3.Value(b3)) @ R3.T + t3))
    for v, d in need.values():
        if 1.5 * d > BRep_Tool.Tolerance(v):
            B.UpdateVertex(v, 1.5 * d)
    return worst


def _fix_touching_wires(shape, cap: float) -> int:
    """Faces whose wires touch tangentially at a shared vertex (a hole tangent to the outline): once the edges get the
    fit tolerance (SameParameter: ~5e-5 instead of 1e-7) the zone where the tangent curves are within tolerance
    reaches past the vertex and BRepCheck reports IntersectingWires. Grow those vertices' tolerance (×2 from the
    largest incident edge tolerance, ≤ cap) until the face checks. Returns the number of vertices changed."""
    from OCC.Core.BRep import BRep_Builder, BRep_Tool
    from OCC.Core.BRepCheck import BRepCheck_Analyzer, BRepCheck_IntersectingWires
    from OCC.Core.BRepCheck import BRepCheck_ListIteratorOfListOfStatus as It
    from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_VERTEX, TopAbs_WIRE
    from OCC.Core.TopoDS import topods
    B = BRep_Builder()
    an = BRepCheck_Analyzer(shape)
    if an.IsValid():
        return 0
    fmap, _e, vmap = _maps(shape)
    changed = set()
    for i in range(1, fmap.Size() + 1):
        f = fmap.FindKey(i)
        if an.IsValid(f):
            continue
        it, st = It(an.Result(f).Status()), []
        while it.More():
            st.append(it.Value())
            it.Next()
        if BRepCheck_IntersectingWires not in st:
            continue
        wires = list(_sub(f, TopAbs_WIRE))
        vs = [{vmap.FindIndex(x) for x in _sub(w, TopAbs_VERTEX)} for w in wires]
        shared = set()
        for a in range(len(vs)):
            for b in range(a + 1, len(vs)):
                shared |= vs[a] & vs[b]
        if not shared:
            continue
        t = 2 * max(BRep_Tool.Tolerance(topods.Edge(e)) for e in _sub(f, TopAbs_EDGE))
        while t <= cap:
            for k in shared:
                v = topods.Vertex(vmap.FindKey(k))
                if BRep_Tool.Tolerance(v) < t:
                    B.UpdateVertex(v, t)
                    changed.add(k)
            if BRepCheck_Analyzer(f).IsValid():
                break
            t *= 2
    return len(changed)


def _uv(p2):
    return p2.X(), p2.Y()


def deform_checked(brep_path, fields, **kw):
    """``deform``; faces that break the B-rep check are redone as ``general`` (once)."""
    shape, rep = deform(brep_path, fields, **kw)
    if not rep['valid'] and rep['invalid_faces']:
        force = set(rep['invalid_faces']) | set(kw.pop('force_general', ()))
        shape, rep2 = deform(brep_path, fields, force_general=force, **kw)
        rep2['retried_general'] = sorted(force)
        rep = rep2
    if not rep['valid']:
        raise WritebackError(f"La geometría deformada no es un B-rep válido (caras {rep['invalid_faces']})")
    return shape, rep


def deviation(shape, fields, match):
    """Max / RMS distance of the target nodes (P + D) to their new faces, per face and overall (mm)."""
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCC.Core.BRepExtrema import BRepExtrema_DistShapeShape
    from OCC.Core.TopoDS import topods
    fmap = _maps(shape)[0]
    out, allv = {}, []
    for fi, (P, D) in fields.items():
        g = FaceGeom(topods.Face(fmap.FindKey(match[fi])))
        Q = P + D
        sel = Q[np.linspace(0, len(Q) - 1, min(len(Q), 2000)).astype(int)]
        d = g.distances(g.to_local(sel))
        # GeomAPI_ProjectPointOnSurf can stop at a wrong local minimum on B-splines (0.026 mm reported for a node
        # 0.0013 mm from its face): re-measure the outliers against the trimmed face
        for k in np.flatnonzero(d > max(3 * np.median(d), 1e-5 * np.ptp(Q, 0).max())):
            ds = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(_pnt(sel[k])).Vertex(), g.face)
            if ds.IsDone():
                d[k] = min(d[k], ds.Value())
        out[fi] = {'max_mm': float(d.max()), 'rms_mm': float(np.sqrt((d * d).mean()))}
        allv.append(d)
    a = np.concatenate(allv) if allv else np.zeros(1)
    return {'max_mm': float(a.max()), 'rms_mm': float(np.sqrt((a * a).mean())), 'faces': out}


def _count(it):
    c = {}
    for x in it:
        c[x] = c.get(x, 0) + 1
    return c


def _max_tol(shape):
    from OCC.Core.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
    return float(ShapeAnalysis_ShapeTolerance().Tolerance(shape, 1))
