"""GIS export of shallow-water results (FASE 10.7): P1 rasterisation, GeoTIFF / NetCDF / KMZ, iso-lines."""
import io
import json
import xml.etree.ElementTree as ET
import zipfile

import h5py
import numpy as np
import pytest

from app.geodata import export as gx
from app.geodata import readers

EPSG = 32630
ORIGIN = (450_000.0, 4_800_000.0)


def _mesh(n=12, L=3000.0, hole=True):
    """Structured triangulation of a square [-L/2, L/2]², optionally with a square hole (island)."""
    xs = np.linspace(-L / 2, L / 2, n + 1)
    X, Y = np.meshgrid(xs, xs)
    nodes = np.column_stack([X.ravel(), Y.ravel()])
    tris = []
    for j in range(n):
        for i in range(n):
            if hole and n // 3 <= i < 2 * n // 3 and n // 3 <= j < 2 * n // 3:
                continue
            a, b, c, d = j * (n + 1) + i, j * (n + 1) + i + 1, (j + 1) * (n + 1) + i + 1, (j + 1) * (n + 1) + i
            tris += [[a, b, c], [a, c, d]] if (i + j) % 2 else [[a, b, d], [b, c, d]]
    return nodes, np.array(tris)


def lin(xy, t=0.0):
    return 2.0 + 1e-3 * xy[:, 0] - 4e-4 * xy[:, 1] + 0.5 * t


def _run_file(tmp_path, nodes, tris, times=(0.0, 1800.0, 3600.0)):
    summary = {
        'physics': ['shallow_water'],
        'shallow_water': {'frame': {'epsg': EPSG, 'origin': list(ORIGIN)}, 'times': list(times),
                          'tracers': [{'name': 'E. coli', 'threshold': 2.5}],
                          'probes': [{'label': 'P1', 'lon': -3.6, 'lat': 43.35}],
                          'outfalls': [{'label': 'E1', 'lon': -3.62, 'lat': 43.34}]},
        'extra_fields': [{'key': 'eta', 'label': 'Nivel η', 'unit': 'm', 'series': True},
                         {'key': 'depth', 'label': 'Profundidad', 'unit': 'm'},
                         {'key': 'c0', 'label': 'E. coli', 'unit': 'ufc/100 mL', 'series': True}]}
    p = tmp_path / 'run.h5'
    with h5py.File(p, 'w') as f:
        f.create_dataset('nodes', data=np.column_stack([nodes, np.zeros(len(nodes))]))
        f.create_dataset('surface_triangles', data=tris)
        g = f.create_group('fields')
        for key in ('eta', 'c0'):
            s = g.create_group(f'x_{key}')
            for i, t in enumerate(times):
                s.create_dataset(f'step_{i}', data=lin(nodes, t / 3600.0))
            s.attrs['times'] = np.asarray(times)
            s.attrs['final_step'] = len(times) - 1
        g.create_dataset('x_depth/step_0', data=10.0 + 0.002 * nodes[:, 0])
        f.attrs['summary_json'] = json.dumps(summary)
    return str(p)


@pytest.fixture
def rf(tmp_path):
    nodes, tris = _mesh()
    return gx.RunFields(_run_file(tmp_path, nodes, tris))


def test_locator_and_raster_exact_for_p1(rf):
    grid = gx.Grid(rf, 'utm', 50.0)
    z = grid.sample(rf.values('eta', 1))
    GX, GY = np.meshgrid(grid.x - ORIGIN[0], grid.y - ORIGIN[1])
    ref = lin(np.column_stack([GX.ravel(), GY.ravel()]), 0.5).reshape(z.shape)
    ok = np.isfinite(z)
    assert ok.mean() > 0.8
    assert np.max(np.abs(z[ok] - ref[ok])) < 1e-12
    # the island (hole) is NaN, the water around it is not
    hole = (np.abs(GX) < 450) & (np.abs(GY) < 450)
    assert not ok[hole].any()
    assert ok[(np.abs(GX) > 600) & (np.abs(GX) < 1400)].all()


def test_geotiff_round_trip_utm_and_wgs84(rf):
    for crs, epsg in (('utm', EPSG), ('wgs84', 4326)):
        grid = gx.Grid(rf, crs, 60.0)
        z = grid.sample(rf.values('depth'))
        g = readers.read_geotiff(gx.geotiff_bytes(z, grid))
        assert g['crs'] == f'EPSG:{epsg}'
        assert np.allclose(g['x'], grid.x, rtol=0, atol=1e-9 * max(1, abs(grid.x[0])))
        assert np.allclose(g['y'], grid.y, rtol=0, atol=1e-9 * max(1, abs(grid.y[0])))
        both = np.isfinite(z)
        assert np.array_equal(np.isfinite(g['z']), both)
        assert np.max(np.abs(g['z'][both] - z[both])) < 1e-5 * np.nanmax(np.abs(z))


def test_netcdf_cf_series(rf):
    from scipy.io import netcdf_file
    grid = gx.Grid(rf, 'utm', 100.0)
    data = gx.netcdf_bytes(rf, grid, ['eta', 'depth', 'c0'])
    nc = netcdf_file(io.BytesIO(data), 'r', mmap=False)
    assert nc.Conventions == b'CF-1.8'
    assert nc.variables['eta'].shape == (3, *grid.shape)
    assert nc.variables['depth'].shape == grid.shape
    assert nc.variables['crs'].grid_mapping_name == b'transverse_mercator'
    assert np.allclose(nc.variables['time'][:], [0, 1800, 3600])
    eta2 = np.array(nc.variables['eta'][2], float)
    z = grid.sample(rf.values('eta', 2))
    ok = np.isfinite(z)
    assert np.allclose(eta2[ok], z[ok], atol=1e-6)
    assert np.all(eta2[~ok] == -9999.0)
    # lon/lat of the grid centre agree with the frame
    j, i = grid.shape[0] // 2, grid.shape[1] // 2
    lon, lat = rf.frame.to_lonlat([grid.x[i] - ORIGIN[0]], [grid.y[j] - ORIGIN[1]])
    assert abs(nc.variables['lon'][j, i] - lon[0]) < 1e-5 and abs(nc.variables['lat'][j, i] - lat[0]) < 1e-5
    nc.close()
    # WGS84 grid: 1-D lon/lat axes, readable by the bathymetry reader
    g = readers.read_netcdf(gx.netcdf_bytes(rf, gx.Grid(rf, 'wgs84', 100.0), ['depth']))
    assert g['crs'] == 'EPSG:4326' and g['variable'] == 'depth'


def test_isolines_exact_on_linear_field(rf):
    level = 2.3
    vals = rf.values('eta', 0)
    seg = gx.isolines(rf.nodes, rf.tris, vals, level)
    assert len(seg) > 10
    pts = seg.reshape(-1, 2)
    assert np.max(np.abs(lin(pts) - level)) < 1e-12


def test_kmz_overlays_timespans_iso(rf):
    data = gx.kmz_bytes(rf, 'c0', res=100.0, log=True)
    z = zipfile.ZipFile(io.BytesIO(data))
    assert z.namelist()[0] == 'doc.kml'
    assert {'colorbar.png', 'overlay_000.png', 'overlay_002.png'} <= set(z.namelist())
    root = ET.fromstring(z.read('doc.kml'))
    ns = {'k': 'http://www.opengis.net/kml/2.2'}
    ovs = root.findall('.//k:GroundOverlay', ns)
    assert len(ovs) == 3
    assert all(o.find('k:TimeSpan', ns) is not None for o in ovs)
    grid = gx.Grid(rf, 'wgs84', 100.0)
    w, s, e, n = grid.bounds()
    box = ovs[0].find('k:LatLonBox', ns)
    assert abs(float(box.find('k:north', ns).text) - n) < 1e-7 and abs(float(box.find('k:west', ns).text) - w) < 1e-7
    # threshold 2.5 (species) → iso-line placemarks; probe + outfall
    names = [p.find('k:name', ns).text for p in root.findall('.//k:Placemark', ns)]
    assert any(nm.startswith('Isolínea 2.5') for nm in names)
    assert 'P1' in names and 'E1' in names


def test_errors(tmp_path, rf):
    with pytest.raises(gx.ExportError):
        rf.values('nope')
    with pytest.raises(gx.ExportError):
        rf.values('eta', 7)
    with pytest.raises(gx.ExportError):
        gx.Grid(rf, 'utm', 0.01)
    p = tmp_path / 'other.h5'
    with h5py.File(p, 'w') as f:
        f.attrs['summary_json'] = json.dumps({'physics': ['structural']})
    with pytest.raises(gx.ExportError):
        gx.RunFields(str(p))


def test_export_url_dispatches_gis_formats(monkeypatch):
    """/api/design/solver/<run>/export is one URL for the solver decks (inp / bdf) and the GIS export: a GIS format
    must reach run_export (a second @bp.route on the same rule was never reached: the deck route answered 422)."""
    from flask import Flask
    from app.design.api import solver_routes as sr
    seen = []
    monkeypatch.setattr(sr, 'run_export', lambda run_id: (seen.append(run_id), ('gis', 200))[1])

    class _Run:
        purpose, solver_config = 'env_mc', {}

    monkeypatch.setattr(sr.db.session, 'get', lambda model, run_id: _Run(), raising=False)
    app = Flask(__name__)
    for fmt in ('geotiff', 'netcdf', 'kmz'):
        with app.test_request_context(f'/x?format={fmt}'):
            assert sr.export_deck('abc') == ('gis', 200)
    assert seen == ['abc'] * 3


def test_single_export_rule():
    rules = [r.rule for r in __import__('app').create_app().url_map.iter_rules() if r.rule.endswith('/export')
             and 'solver' in r.rule]
    assert len(rules) == 1
