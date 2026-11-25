"""GIS export of 2-D / σ-layer shallow-water results (FASE 10.7): GeoTIFF, NetCDF (CF) and KMZ.

A run stores nodal P1 fields on its triangle mesh in the local UTM frame (``summary.shallow_water.frame``: EPSG +
origin). Export = exact P1 interpolation onto a regular grid (NaN outside the water), in the run's UTM CRS or in
WGS84 lon/lat, then:

- GeoTIFF: one field, one output step, float32, PixelIsArea, ModelPixelScale/Tiepoint + GeoKeyDirectory (EPSG),
  GDAL_NODATA 'nan' (readable by GDAL/QGIS and by ``readers.read_geotiff``);
- NetCDF classic (CF-1.8): every field, series as (time, y, x), ``crs`` grid-mapping variable with the WKT, UTM x/y
  axes plus 2-D lon/lat, or 1-D lon/lat axes for WGS84;
- KMZ (Google Earth): a GroundOverlay PNG per output step with its TimeSpan (time slider), colour bar, the iso-line
  of a level (default: the species threshold) per step, probes and outfalls as placemarks.

No GDAL: tifffile, scipy.io.netcdf_file, Pillow, pyproj.
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import numpy as np

from app.geodata.crs import WGS84, LocalFrame

MAX_PIXELS = 4_000_000
# same stops as frontend/src/utils/colormap.js (blue → cyan → green → yellow → red)
STOPS = np.array([[0.13, 0.35, 0.85], [0.1, 0.75, 0.9], [0.3, 0.8, 0.3], [0.95, 0.85, 0.2], [0.9, 0.2, 0.15]])


class ExportError(ValueError):
    pass


# ── run data ──────────────────────────────────────────────────────────────────

class RunFields:
    """Nodal fields of a finished shallow-water run (HDF5 written by the kernel)."""

    def __init__(self, path: str):
        import h5py
        with h5py.File(path, 'r') as f:
            self.summary = json.loads(f.attrs['summary_json']) if 'summary_json' in f.attrs else {}
            sw = self.summary.get('shallow_water')
            if not sw or 'frame' not in sw:
                raise ExportError('La exportación GIS solo está disponible para runs de aguas someras (dominio 2D).')
            X = f['nodes'][:]
            self.nodes = np.asarray(X[:, :2], float)
            self.tris = np.asarray(f['surface_triangles'][:], np.int64)
            self.meta = {m['key']: m for m in self.summary.get('extra_fields') or []}
            self.data = {}
            self.times = None
            for key in self.meta:
                g = f.get(f'fields/x_{key}')
                if g is None:
                    continue
                if 'final_step' in g.attrs:
                    n = int(g.attrs['final_step']) + 1
                    self.data[key] = np.stack([g[f'step_{i}'][:] for i in range(n)])
                    self.times = [float(t) for t in g.attrs['times']]
                else:
                    self.data[key] = np.asarray(g['step_0'][:], float)
        self.sw = sw
        fr = sw['frame']
        self.frame = LocalFrame(fr['epsg'], fr['origin'])

    def is_series(self, key: str) -> bool:
        return self.data[key].ndim == 2

    def values(self, key: str, step: int | None = None) -> np.ndarray:
        if key not in self.data:
            raise ExportError(f'Campo «{key}» no disponible; campos: {", ".join(self.data)}.')
        a = self.data[key]
        if a.ndim == 1:
            return a
        k = len(a) - 1 if step is None else int(step)
        if not 0 <= k < len(a):
            raise ExportError(f'Paso de salida {step} fuera de rango (0 … {len(a) - 1}).')
        return a[k]

    def threshold(self, key: str):
        """Species threshold for c<k> / c<k>_s / c<k>_b / cmax<k> fields (None otherwise)."""
        import re
        m = re.fullmatch(r'c(?:max)?(\d+)(?:_[sb])?', key)
        if not m:
            return None
        tr = (self.sw.get('tracers') or [])
        k = int(m.group(1))
        return tr[k].get('threshold') if k < len(tr) else None


# ── interpolation ─────────────────────────────────────────────────────────────

class TriLocator:
    """Point location in a triangle mesh (KD-tree of centroids + barycentric test on the k nearest)."""

    def __init__(self, nodes: np.ndarray, tris: np.ndarray):
        from scipy.spatial import cKDTree
        self.nodes, self.tris = nodes, tris
        P = nodes[tris]                                           # (m, 3, 2)
        self.a = P[:, 0]
        e1, e2 = P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]
        det = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
        self.inv = np.stack([np.stack([e2[:, 1], -e2[:, 0]], -1), np.stack([-e1[:, 1], e1[:, 0]], -1)], 1) \
            / det[:, None, None]                                  # rows: (λ1, λ2) = inv @ (p − a)
        self.tree = cKDTree(P.mean(1))

    def locate(self, pts: np.ndarray, tol: float = 1e-9):
        """(triangle index or −1, barycentric (n, 3)) of each point."""
        n = len(pts)
        tri = np.full(n, -1, np.int64)
        bary = np.zeros((n, 3))
        todo = np.arange(n)
        for k in (8, 32, 128):
            if not len(todo):
                break
            k = min(k, len(self.tris))
            _, cand = self.tree.query(pts[todo], k=k)
            cand = cand.reshape(len(todo), -1)
            found = np.zeros(len(todo), bool)
            for j in range(cand.shape[1]):
                c = cand[:, j]
                d = pts[todo] - self.a[c]
                l12 = np.einsum('nij,nj->ni', self.inv[c], d)
                l0 = 1.0 - l12.sum(1)
                ok = ~found & (l0 >= -tol) & (l12[:, 0] >= -tol) & (l12[:, 1] >= -tol)
                tri[todo[ok]] = c[ok]
                bary[todo[ok]] = np.column_stack([l0, l12])[ok]
                found |= ok
            todo = todo[~found]
            if k == len(self.tris):
                break
        return tri, bary

    def weights(self, pts):
        tri, bary = self.locate(pts)
        inside = tri >= 0
        idx = np.where(inside[:, None], self.tris[np.maximum(tri, 0)], 0)
        return idx, np.where(inside[:, None], bary, 0.0), inside

    @staticmethod
    def apply(values, idx, w, inside):
        out = np.einsum('ni,ni->n', values[idx], w)
        out[~inside] = np.nan
        return out


def _grid_axes(lo, hi, res):
    n = int(np.floor((hi - lo) / res)) + 1
    c = 0.5 * (lo + hi)
    return c + (np.arange(n) - (n - 1) / 2) * res


class Grid:
    """Regular export grid (cell centres) in UTM metres or WGS84 degrees, with the P1 interpolation weights."""

    def __init__(self, rf: RunFields, crs: str = 'utm', res: float | None = None):
        fr = rf.frame
        xy = rf.nodes
        if crs in ('utm', None, ''):
            self.crs, self.epsg, self.geographic = fr.crs, fr.epsg, False
            X, Y = xy[:, 0] + fr.origin[0], xy[:, 1] + fr.origin[1]
        elif crs in ('wgs84', 'lonlat', '4326', WGS84):
            self.crs, self.epsg, self.geographic = WGS84, 4326, True
            X, Y = fr.to_lonlat(xy[:, 0], xy[:, 1])
        else:
            raise ExportError(f'CRS de exportación «{crs}» no soportado (utm | wgs84).')
        if res is None:
            e = xy[rf.tris[:, [0, 1, 2]]] - xy[rf.tris[:, [1, 2, 0]]]
            res_m = float(np.median(np.linalg.norm(e, axis=2))) / 2
            span = max(np.ptp(xy[:, 0]), np.ptp(xy[:, 1]))
            res_m = max(res_m, span / 2000)
        else:
            res_m = float(res)
        if res_m <= 0:
            raise ExportError('La resolución debe ser positiva.')
        lat0 = float(np.mean(Y)) if self.geographic else 0.0
        self.res_m = res_m
        self.dx = res_m / (111_320.0 * np.cos(np.radians(lat0))) if self.geographic else res_m
        self.dy = res_m / 110_574.0 if self.geographic else res_m
        self.x = _grid_axes(X.min(), X.max(), self.dx)
        self.y = _grid_axes(Y.min(), Y.max(), self.dy)
        if len(self.x) * len(self.y) > MAX_PIXELS:
            raise ExportError(f'Rejilla de {len(self.x)}×{len(self.y)} celdas: demasiado fina (máx. {MAX_PIXELS:,}); '
                              'aumente la resolución en metros.')
        GX, GY = np.meshgrid(self.x, self.y)
        if self.geographic:
            lx, ly = fr.from_lonlat(GX.ravel(), GY.ravel())
        else:
            lx, ly = GX.ravel() - fr.origin[0], GY.ravel() - fr.origin[1]
        loc = TriLocator(xy, rf.tris)
        self.idx, self.w, self.inside = loc.weights(np.column_stack([lx, ly]))
        self.shape = (len(self.y), len(self.x))

    def sample(self, values) -> np.ndarray:
        """(ny, nx), rows from south to north; NaN outside the mesh."""
        return TriLocator.apply(np.asarray(values, float), self.idx, self.w, self.inside).reshape(self.shape)

    def bounds(self):
        """(west, south, east, north) of the pixel edges."""
        return (self.x[0] - self.dx / 2, self.y[0] - self.dy / 2, self.x[-1] + self.dx / 2, self.y[-1] + self.dy / 2)


# ── iso-lines (marching triangles) ────────────────────────────────────────────

def isolines(nodes: np.ndarray, tris: np.ndarray, values: np.ndarray, level: float) -> np.ndarray:
    """Segments (m, 2, 2) of the P1 contour values = level (exact for a linear field per triangle)."""
    v = np.asarray(values, float)[tris] - level
    above = v >= 0
    n_above = above.sum(1)
    cut = (n_above == 1) | (n_above == 2)
    t, v, above = tris[cut], v[cut], above[cut]
    P = nodes[t]
    segs = np.zeros((len(t), 2, 2))
    k = np.zeros(len(t), int)
    for a, b in ((0, 1), (1, 2), (2, 0)):
        c = above[:, a] != above[:, b]
        s = v[c, a] / (v[c, a] - v[c, b])
        pt = P[c, a] + s[:, None] * (P[c, b] - P[c, a])
        rows = np.flatnonzero(c)
        segs[rows, k[rows]] = pt
        k[rows] += 1
    return segs


# ── colours ───────────────────────────────────────────────────────────────────

def colormap(t: np.ndarray) -> np.ndarray:
    x = np.clip(np.nan_to_num(t), 0, 0.9999) * 4
    i = np.floor(x).astype(int)
    f = (x - i)[..., None]
    return STOPS[i] + f * (STOPS[i + 1] - STOPS[i])


def normalise(z, lo, hi, log=False):
    if log:
        lo = max(lo, hi * 1e-4) if hi > 0 else 1e-12
        lo = max(lo, 1e-300)
        return (np.log10(np.maximum(z, lo)) - np.log10(lo)) / max(np.log10(hi / lo), 1e-12), lo
    return (z - lo) / ((hi - lo) or 1.0), lo


def png_rgba(z, lo, hi, log=False, alpha=200) -> bytes:
    from PIL import Image
    t, _ = normalise(z, lo, hi, log)
    rgb = (colormap(t) * 255).astype(np.uint8)
    a = np.where(np.isfinite(z), alpha, 0).astype(np.uint8)
    img = np.dstack([rgb, a])[::-1]                               # north up
    buf = io.BytesIO()
    Image.fromarray(img, 'RGBA').save(buf, 'PNG', optimize=True)
    return buf.getvalue()


def colorbar_png(lo, hi, label, log=False) -> bytes:
    from PIL import Image, ImageDraw
    w, h = 300, 54
    img = Image.new('RGBA', (w, h), (26, 26, 26, 220))
    bar = (colormap(np.linspace(0, 1, w - 20))[None] * 255).astype(np.uint8).repeat(14, 0)
    img.paste(Image.fromarray(bar, 'RGB'), (10, 22))
    d = ImageDraw.Draw(img)
    d.text((10, 4), label[:46], fill=(230, 230, 230, 255))
    d.text((10, 38), _fmt(lo), fill=(220, 220, 220, 255))
    hi_s = _fmt(hi) + (' (log)' if log else '')
    d.text((w - 10 - 6 * len(hi_s), 38), hi_s, fill=(220, 220, 220, 255))
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    return buf.getvalue()


def _fmt(v):
    a = abs(v)
    return f'{v:.3g}' if a == 0 or 1e-3 <= a < 1e5 else f'{v:.2e}'


# ── GeoTIFF ───────────────────────────────────────────────────────────────────

def geotiff_bytes(z: np.ndarray, grid: Grid, description: str = '') -> bytes:
    """Float32 GeoTIFF (rows north → south), PixelIsArea, EPSG from the grid."""
    import tifffile
    w, s, e, n = grid.bounds()
    model = 2 if grid.geographic else 1
    keys = [(1024, model), (1025, 1), ((2048 if grid.geographic else 3072), grid.epsg)]
    gkd = [1, 1, 0, len(keys)]
    for k, v in keys:
        gkd += [k, 0, 1, v]
    extratags = [(33550, 'd', 3, (grid.dx, grid.dy, 0.0), False),
                 (33922, 'd', 6, (0.0, 0.0, 0.0, w, n, 0.0), False),
                 (34735, 'H', len(gkd), tuple(gkd), False),
                 (42113, 's', 0, 'nan', False)]
    buf = io.BytesIO()
    tifffile.imwrite(buf, np.ascontiguousarray(z[::-1].astype(np.float32)), extratags=extratags,
                     description=description or None, metadata=None, compression='zlib')
    return buf.getvalue()


# ── NetCDF (classic, CF) ──────────────────────────────────────────────────────

def _att(obj, name, value):
    """NetCDF classic attribute: strings as UTF-8 bytes (scipy encodes str as ASCII)."""
    setattr(obj, name, value.encode('utf-8') if isinstance(value, str) else value)


def netcdf_bytes(rf: RunFields, grid: Grid, keys: list[str], title: str = '') -> bytes:
    from pyproj import CRS
    from scipy.io import netcdf_file
    buf = io.BytesIO()
    nc = netcdf_file(buf, 'w', version=2)
    _att(nc, 'Conventions', 'CF-1.8')
    _att(nc, 'title', title or 'CAE Viewer — resultados de aguas someras')
    _att(nc, 'source', 'CAE Viewer, módulo ambiental (FASE 10)')
    _att(nc, 'history', f'{datetime.now(timezone.utc).isoformat(timespec="seconds")} exportado')
    ny, nx = grid.shape
    nc.createDimension('x', nx)
    nc.createDimension('y', ny)
    series = [k for k in keys if rf.is_series(k)]
    if series:
        nc.createDimension('time', len(rf.times))
        tv = nc.createVariable('time', 'd', ('time',))
        tv[:] = rf.times
        _att(tv, 'units', 'seconds since 2000-01-01 00:00:00')
        _att(tv, 'long_name', 'tiempo desde el inicio de la simulación')
        _att(tv, 'standard_name', 'time')
        _att(tv, 'axis', 'T')
    crs = nc.createVariable('crs', 'i', ())
    wkt = CRS.from_user_input(grid.crs).to_wkt()
    _att(crs, 'crs_wkt', wkt)
    _att(crs, 'spatial_ref', wkt)
    _att(crs, 'epsg_code', f'EPSG:{grid.epsg}')
    if grid.geographic:
        _att(crs, 'grid_mapping_name', 'latitude_longitude')
        xv, yv = nc.createVariable('lon', 'd', ('x',)), nc.createVariable('lat', 'd', ('y',))
        xv.units, yv.units = 'degrees_east', 'degrees_north'
        xv.standard_name, yv.standard_name = 'longitude', 'latitude'
    else:
        _att(crs, 'grid_mapping_name', 'transverse_mercator')
        cf = CRS.from_user_input(grid.crs).to_cf()
        for k in ('longitude_of_central_meridian', 'latitude_of_projection_origin', 'scale_factor_at_central_meridian',
                  'false_easting', 'false_northing', 'semi_major_axis', 'inverse_flattening'):
            if k in cf:
                setattr(crs, k, cf[k])
        xv, yv = nc.createVariable('x', 'd', ('x',)), nc.createVariable('y', 'd', ('y',))
        xv.units = yv.units = 'm'
        xv.standard_name, yv.standard_name = 'projection_x_coordinate', 'projection_y_coordinate'
        GX, GY = np.meshgrid(grid.x, grid.y)
        lon, lat = rf.frame.to_lonlat(GX.ravel() - rf.frame.origin[0], GY.ravel() - rf.frame.origin[1])
        lo_v, la_v = nc.createVariable('lon', 'f', ('y', 'x')), nc.createVariable('lat', 'f', ('y', 'x'))
        lo_v[:], la_v[:] = lon.reshape(grid.shape), lat.reshape(grid.shape)
        lo_v.units, la_v.units = 'degrees_east', 'degrees_north'
        lo_v.standard_name, la_v.standard_name = 'longitude', 'latitude'
    xv[:], yv[:] = grid.x, grid.y
    xv.axis, yv.axis = 'X', 'Y'
    fill = np.float32(-9999.0)
    used = set()
    for key in keys:
        m = rf.meta.get(key, {})
        name = ''.join(ch if ch.isalnum() or ch == '_' else '_' for ch in key)
        while name in used or name in ('x', 'y', 'lon', 'lat', 'time', 'crs'):
            name += '_'
        used.add(name)
        if rf.is_series(key):
            v = nc.createVariable(name, 'f', ('time', 'y', 'x'))
            v[:] = np.stack([np.where(np.isfinite(z := grid.sample(a)), z, fill) for a in rf.data[key]])
        else:
            v = nc.createVariable(name, 'f', ('y', 'x'))
            z = grid.sample(rf.data[key])
            v[:] = np.where(np.isfinite(z), z, fill)
        v._FillValue = fill
        _att(v, 'long_name', m.get('label', key))
        _att(v, 'units', m.get('unit', '') or '1')
        _att(v, 'grid_mapping', 'crs')
        if not grid.geographic:
            _att(v, 'coordinates', 'lon lat')
    nc.flush()
    data = buf.getvalue()
    nc.close()
    return data


# ── KMZ ───────────────────────────────────────────────────────────────────────

def _esc(s) -> str:
    return (str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;'))


def _iso(t0: datetime, s: float) -> str:
    return (t0 + timedelta(seconds=float(s))).strftime('%Y-%m-%dT%H:%M:%SZ')


def kmz_bytes(rf: RunFields, key: str, res: float | None = None, log: bool = False, level=None,
              start: datetime | None = None, name: str = '') -> bytes:
    """Google Earth KMZ of a field: GroundOverlay per output step (TimeSpan), colour bar, iso-line of ``level``."""
    grid = Grid(rf, 'wgs84', res)
    m = rf.meta.get(key, {'label': key, 'unit': ''})
    label = f"{m.get('label', key)} [{m.get('unit', '')}]" if m.get('unit') else m.get('label', key)
    steps = list(range(len(rf.times))) if rf.is_series(key) else [None]
    all_v = rf.data[key]
    lo, hi = float(np.nanmin(all_v)), float(np.nanmax(all_v))
    if log:
        _, lo = normalise(np.array([hi]), lo, hi, True)
    if level is None:
        level = rf.threshold(key)
    t0 = start or datetime(2000, 1, 1, tzinfo=timezone.utc)
    w, s, e, n = grid.bounds()
    files = {}
    parts = [f'<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
             f'<name>{_esc(name or label)}</name>'
             '<Style id="iso"><LineStyle><color>ff000000</color><width>2</width></LineStyle></Style>'
             '<Style id="pt"><IconStyle><scale>0.8</scale></IconStyle></Style>'
             '<ScreenOverlay><name>Escala</name><Icon><href>colorbar.png</href></Icon>'
             '<overlayXY x="0" y="0" xunits="fraction" yunits="fraction"/>'
             '<screenXY x="0.02" y="0.05" xunits="fraction" yunits="fraction"/>'
             '<size x="0" y="0" xunits="pixels" yunits="pixels"/></ScreenOverlay>']
    files['colorbar.png'] = colorbar_png(lo, hi, label, log)
    times = rf.times or [0.0]
    parts.append(f'<Folder><name>{_esc(label)}</name>')
    for j, k in enumerate(steps):
        vals = rf.values(key, k)
        png = f'overlay_{j:03d}.png'
        files[png] = png_rgba(grid.sample(vals), lo, hi, log)
        span = ''
        if k is not None and len(steps) > 1:
            t1 = times[k + 1] if k + 1 < len(times) else times[k] + (times[k] - times[k - 1] if k else 1.0)
            span = f'<TimeSpan><begin>{_iso(t0, times[k])}</begin><end>{_iso(t0, t1)}</end></TimeSpan>'
        tl = f't = {times[k] / 3600:.3g} h' if k is not None else 'final'
        parts.append(f'<GroundOverlay><name>{_esc(tl)}</name>{span}<Icon><href>{png}</href></Icon>'
                     f'<LatLonBox><north>{n:.8f}</north><south>{s:.8f}</south><east>{e:.8f}</east>'
                     f'<west>{w:.8f}</west></LatLonBox></GroundOverlay>')
        if level is not None:
            seg = isolines(rf.nodes, rf.tris, vals, float(level))
            if len(seg):
                lon, lat = rf.frame.to_lonlat(seg[..., 0].ravel(), seg[..., 1].ravel())
                lon, lat = lon.reshape(-1, 2), lat.reshape(-1, 2)
                lines = ''.join(f'<LineString><coordinates>{a0:.7f},{b0:.7f} {a1:.7f},{b1:.7f}'
                                f'</coordinates></LineString>'
                                for (a0, a1), (b0, b1) in zip(lon, lat))
                parts.append(f'<Placemark><name>{_esc(f"Isolínea {_fmt(float(level))} ({tl})")}</name>{span}'
                             f'<styleUrl>#iso</styleUrl><MultiGeometry>{lines}</MultiGeometry></Placemark>')
    parts.append('</Folder>')
    pts = [(p.get('label'), p.get('lon'), p.get('lat'), 'Punto de control') for p in rf.sw.get('probes') or []]
    pts += [(o.get('label'), o.get('lon'), o.get('lat'), 'Vertido') for o in rf.sw.get('outfalls') or []]
    pts = [p for p in pts if p[1] is not None and p[2] is not None]
    if pts:
        parts.append('<Folder><name>Puntos</name>')
        parts += [f'<Placemark><name>{_esc(lb or kind)}</name><description>{_esc(kind)}</description>'
                  f'<styleUrl>#pt</styleUrl><Point><coordinates>{lo_:.7f},{la_:.7f}</coordinates></Point></Placemark>'
                  for lb, lo_, la_, kind in pts]
        parts.append('</Folder>')
    parts.append('</Document></kml>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('doc.kml', ''.join(parts))              # first entry: the KML Google Earth opens
        for fn, b in files.items():
            z.writestr(fn, b)
    return buf.getvalue()
