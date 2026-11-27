"""CAE Viewer — light Python SDK over the REST API (FASE 11.10).

One file, standard library only (``urllib``; numpy only for ``surface()``). Copy it next to your script or put
``sdk/`` on ``PYTHONPATH``::

    from caeviewer import Client
    c = Client('http://127.0.0.1:8080')
    s = c.create_study('Ménsula', tier=1)
    geo = s.add('GEOMETRY', 'Viga', shape='beam', length_mm=500, width_mm=25, height_mm=25, n_div=20)
    mat = s.add('MATERIAL', 'Acero', model_type='linear_elastic_isotropic', E=210e9, nu=0.3, rho=7850)
    bc = s.add('BC', 'Empotramiento', bc_type='fixed')
    ld = s.add('LOAD', 'Carga', load_type='force', magnitude=1, unit='kN', dir_x=0, dir_y=0, dir_z=-1)
    s.connect(mat, geo, 'CONSTRAINS_MATERIAL'); s.connect(bc, geo, 'CONSTRAINS_BC'); s.connect(ld, geo, 'APPLIED_TO')
    run = s.run()                       # validates (schema, compatibility matrix, tier) and enqueues
    run.wait()                          # polls until done / failed (raises RunFailed)
    print(run.summary['max_displacement_mm'], run.hotspots()[0]['value_pa'] / 1e6)

Errors of the API come back as ``APIError`` (status, message, body). Every helper is a thin wrapper of one
endpoint; ``Client.get / post / put / delete`` reach any other route (paths relative to ``/api``).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

__version__ = '1.0'
__all__ = ['Client', 'Study', 'Run', 'Template', 'Batch', 'APIError', 'RunFailed']


class APIError(RuntimeError):
    def __init__(self, status: int, message: str, body=None):
        super().__init__(f'HTTP {status}: {message}')
        self.status, self.message, self.body = status, message, body


class RunFailed(RuntimeError):
    pass


class Client:
    def __init__(self, base_url: str = 'http://127.0.0.1:8080', timeout: float = 60.0):
        self.base = base_url.rstrip('/')
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    # ── transport ──────────────────────────────────────────────────────────────────────────────────────────
    def request(self, method: str, path: str, body=None, params: dict | None = None, raw: bool = False):
        url = f"{self.base}/api/{path.lstrip('/')}"
        if params:
            url += '?' + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={'Content-Type': 'application/json'} if data is not None else {})
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                payload = r.read()
                if raw:
                    return payload
                return json.loads(payload.decode() or 'null') if payload else None
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors='replace')
            try:
                b = json.loads(text)
            except ValueError:
                b = text
            msg = (b.get('error') or b.get('message') or text) if isinstance(b, dict) else text
            raise APIError(e.code, str(msg)[:500], b) from None

    def get(self, path, **params):
        return self.request('GET', path, params=params)

    def post(self, path, body=None, **params):
        return self.request('POST', path, body if body is not None else {}, params)

    def put(self, path, body=None):
        return self.request('PUT', path, body if body is not None else {})

    def delete(self, path, **params):
        return self.request('DELETE', path, params=params)

    # ── session ────────────────────────────────────────────────────────────────────────────────────────────
    def login(self, email: str, password: str):
        """Only needed when the server runs with AUTH_REQUIRED."""
        return self.post('auth/login', {'email': email, 'password': password})

    def environment(self) -> dict:
        return self.get('design/solver/environment')

    # ── studies ────────────────────────────────────────────────────────────────────────────────────────────
    def create_study(self, name: str, tier: int = 1, description: str = '') -> 'Study':
        g = self.post('design/graph/', {'name': name, 'tier': tier, 'description': description})
        return Study(self, g['id'])

    def study(self, graph_id: str) -> 'Study':
        return Study(self, str(graph_id))

    def studies(self) -> list:
        r = self.get('design/graph/')
        return r.get('graphs', r) if isinstance(r, dict) else r

    def run(self, run_id: str) -> 'Run':
        return Run(self, str(run_id))

    # ── templates and batches ──────────────────────────────────────────────────────────────────────────────
    def templates(self) -> list:
        return self.get('design/templates/')['templates']

    def template(self, template_id: str) -> 'Template':
        return Template(self, self.get(f'design/templates/{template_id}'))

    def batch(self, batch_id: str) -> 'Batch':
        return Batch(self, self.get(f'design/templates/batches/{batch_id}'))

    # ── jobs ───────────────────────────────────────────────────────────────────────────────────────────────
    def jobs(self, **params) -> list:
        r = self.get('jobs', **params)
        return r.get('jobs', r) if isinstance(r, dict) else r


class Study:
    """A study (DesignGraph)."""

    def __init__(self, client: Client, graph_id: str):
        self.c, self.id = client, graph_id

    def __repr__(self):
        return f'<Study {self.id}>'

    def info(self) -> dict:
        return self.c.get(f'design/graph/{self.id}')

    def nodes(self) -> list:
        """[{id, node_type, label, properties}] (flattened from the ReactFlow format)."""
        out = []
        for n in self.info().get('nodes') or []:
            d = n.get('data') or n
            out.append({'id': n.get('id'), 'node_type': d.get('node_type'), 'label': d.get('label'),
                        'properties': d.get('properties') or {}})
        return out

    def node(self, label_or_type: str) -> dict:
        for n in self.nodes():
            if label_or_type in (n['label'], n['node_type']):
                return n
        raise KeyError(label_or_type)

    def add(self, node_type: str, label: str, properties: dict | None = None, x: float = 0, y: float = 0,
            **props) -> str:
        """Add a node (properties as a dict and / or keyword arguments); returns its id."""
        r = self.c.post(f'design/graph/{self.id}/nodes', {'node_type': node_type, 'label': label,
                                                          'properties': {**(properties or {}), **props},
                                                          'pos_x': x, 'pos_y': y})
        return r['node_id']

    def update(self, node_id: str, **props) -> dict:
        """Merge properties into a node (the input schema checks them: APIError 422 with ``fields``)."""
        cur = next(n for n in self.nodes() if n['id'] == node_id)
        return self.c.put(f'design/graph/{self.id}/nodes/{node_id}', {'properties': {**cur['properties'], **props}})

    def connect(self, source: str, target: str, edge_type: str) -> str:
        r = self.c.post(f'design/graph/{self.id}/edges', {'source_id': source, 'target_id': target,
                                                          'edge_type': edge_type})
        return r.get('edge_id') or r.get('id')

    def validate(self) -> dict:
        return self.c.get(f'design/graph/{self.id}/validate')

    def preflight(self) -> dict:
        return self.c.get(f'design/solver/{self.id}/preflight')

    def new_version(self, note: str = '') -> 'Study':
        r = self.c.post(f'design/graph/{self.id}/versions', {'note': note})
        return Study(self.c, r.get('id') or r.get('graph_id'))

    def run(self, **overrides) -> 'Run':
        r = self.c.post(f'design/solver/{self.id}/run', overrides)
        return Run(self.c, r['run_id'])

    def runs(self) -> list:
        r = self.c.get('design/solver/runs', graph_id=self.id)
        return r.get('runs', r) if isinstance(r, dict) else r

    def dashboard(self) -> dict:
        return self.c.get(f'design/post/{self.id}/dashboard')

    def save_as_template(self, name: str, parameters: list | None = None, description: str = '') -> 'Template':
        """``parameters`` [{id '<node_id>:<property>', range?}] (ids as in exploration candidates)."""
        return Template(self.c, self.c.post('design/templates/', {'graph_id': self.id, 'name': name,
                                                                  'description': description,
                                                                  'parameters': parameters or []}))

    def delete(self, cascade: bool = True):
        return self.c.delete(f'design/graph/{self.id}', cascade=1 if cascade else None)


class Run:
    def __init__(self, client: Client, run_id: str):
        self.c, self.id = client, run_id
        self._status = None

    def __repr__(self):
        return f'<Run {self.id} {self._status or ""}>'

    def status(self) -> dict:
        self._status = self.c.get(f'design/solver/{self.id}/status')
        return self._status

    def wait(self, timeout: float = 3600.0, poll: float = 1.0) -> 'Run':
        t0 = time.monotonic()
        while True:
            st = self.status()['status']
            if st == 'done':
                return self
            if st in ('failed', 'cancelled'):
                r = self.c.get(f'design/solver/{self.id}/results')
                raise RunFailed(f"run {self.id} {st}: {(r or {}).get('error_message')}")
            if time.monotonic() - t0 > timeout:
                raise TimeoutError(f'run {self.id} still {st} after {timeout:.0f} s')
            time.sleep(poll)

    @property
    def summary(self) -> dict:
        return (self.c.get(f'design/solver/{self.id}/results') or {}).get('summary') or {}

    def results(self) -> dict:
        return self.c.get(f'design/solver/{self.id}/results')

    def hotspots(self, n: int = 8) -> list:
        return self.c.get(f'design/post/runs/{self.id}/hotspots', n=n).get('hotspots') or []

    def compare(self, other: 'Run | str') -> dict:
        return self.c.get(f'design/post/runs/{self.id}/compare/{getattr(other, "id", other)}')

    def surface(self, step: int | None = None):
        """(header, {xyz mm, tris, u mm, vm MPa, …}) of the surface pack (needs numpy)."""
        import struct
        import numpy as np
        body = self.c.request('GET', f'design/solver/{self.id}/surface', params={'step': step}, raw=True)
        (n,) = struct.unpack('<I', body[:4])
        header = json.loads(body[4:4 + n].decode())
        start = 4 + n + ((-(4 + n)) % 4)
        arrays = {}
        for m in header['arrays']:
            cnt = 1
            for s in m['shape']:
                cnt *= s
            arrays[m['name']] = np.frombuffer(body, np.dtype(m['dtype']), cnt, start + m['offset']).reshape(
                m['shape'])
        return header, arrays

    def report(self, fmt: str = 'markdown') -> str:
        b = self.c.request('GET', f'design/solver/{self.id}/report', params={'format': fmt}, raw=True)
        return b.decode()

    def reproduce(self, force: bool = False) -> 'Run':
        r = self.c.post(f'design/solver/{self.id}/reproduce', {'force': force})
        return Run(self.c, r['run_id'])


class Template:
    def __init__(self, client: Client, data: dict):
        self.c, self.data, self.id = client, data, data['id']

    def __repr__(self):
        return f"<Template {self.data.get('name')} {self.id}>"

    @property
    def parameters(self) -> list:
        return self.data.get('parameters') or []

    @property
    def slots(self) -> list:
        return self.data.get('slots') or []

    def match(self, geometry_id: str, face_map: dict | None = None) -> dict:
        return self.c.post(f'design/templates/{self.id}/match', {'geometry_id': geometry_id, 'face_map': face_map})

    def instantiate(self, geometry_id: str | None = None, values: dict | None = None, name: str | None = None,
                    face_map: dict | None = None) -> 'Study':
        r = self.c.post(f'design/templates/{self.id}/instantiate', {'geometry_id': geometry_id, 'values': values,
                                                                     'name': name, 'face_map': face_map})
        return Study(self.c, r['graph_id'])

    def batch(self, items: list, name: str | None = None, launch: bool = True) -> 'Batch':
        """``items`` [{label, geometry_id?, values? {param id: value}, face_map?}]."""
        return Batch(self.c, self.c.post(f'design/templates/{self.id}/batch', {'items': items, 'name': name,
                                                                                'launch': launch}))

    def delete(self):
        return self.c.delete(f'design/templates/{self.id}')


class Batch:
    def __init__(self, client: Client, data: dict):
        self.c, self.data, self.id = client, data, data['id']

    def __repr__(self):
        return f"<Batch {self.data.get('name')} {self.data.get('status')} {self.data.get('counts')}>"

    @property
    def items(self) -> list:
        return self.data.get('items') or []

    def refresh(self) -> 'Batch':
        self.data = self.c.get(f'design/templates/batches/{self.id}')
        return self

    def wait(self, timeout: float = 7200.0, poll: float = 2.0) -> 'Batch':
        t0 = time.monotonic()
        while self.refresh().data['status'] != 'done':
            if time.monotonic() - t0 > timeout:
                raise TimeoutError(f'batch {self.id} not finished after {timeout:.0f} s')
            time.sleep(poll)
        return self

    def table(self, metrics=('max_u_mm', 'max_vm_mpa', 'mass_kg', 'safety_factor')) -> list:
        """[{label, status, <metric>…}] — one row per variant."""
        return [{'label': i['label'], 'status': i['status'], **{m: (i.get('metrics') or {}).get(m) for m in metrics},
                 **({'error': i['error']} if i.get('error') else {})} for i in self.items]
