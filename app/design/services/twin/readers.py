"""Scan readers (DB-free): STL (ASCII / binary), PLY (ASCII / binary little / big endian; vertices + optional
normals + faces) and point clouds XYZ / CSV / TXT (x y z [nx ny nz], any of space / tab / comma / semicolon
separators, header lines skipped). Units: the scan's length unit (mm by default) → metres.

``read_scan(data, filename, units)`` → {'points' (n, 3) m, 'normals' (n, 3) | None, 'triangles' (m, 3) | None,
'kind' stl|ply|xyz, 'n_points', 'bbox_m'}. Triangle scans keep their vertices (merged) as points and their
triangles (the deviation uses the vertices; the triangles give an area-weighted sample when the mesh is coarse)."""
from __future__ import annotations

import re
import struct

import numpy as np

UNITS = {'mm': 1e-3, 'm': 1.0, 'cm': 1e-2, 'in': 0.0254, 'um': 1e-6}
MAX_POINTS = 5_000_000


class ScanReadError(ValueError):
    pass


def _merge(V: np.ndarray, F: np.ndarray, tol: float) -> tuple[np.ndarray, np.ndarray]:
    """Merge coincident vertices (STL stores each triangle's corners separately)."""
    if not len(V):
        return V, F
    key = np.round(V / tol).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    return V[first], inv.reshape(-1)[F]


def _stl(data: bytes) -> tuple[np.ndarray, np.ndarray]:
    if len(data) >= 84:
        n = struct.unpack('<I', data[80:84])[0]
        if 84 + 50 * n == len(data):                       # binary: the size matches exactly
            rec = np.frombuffer(data, dtype=np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')]),
                                count=n, offset=84)
            return rec['v'].reshape(-1, 3).astype(float), np.arange(3 * n).reshape(-1, 3)
    text = data.decode('latin-1')
    if 'vertex' not in text:
        raise ScanReadError('STL no válido: ni binario (tamaño) ni ASCII (sin «vertex»).')
    v = re.findall(r'vertex\s+(\S+)\s+(\S+)\s+(\S+)', text)
    try:
        V = np.array(v, float)
    except ValueError as e:
        raise ScanReadError(f'STL ASCII: coordenada no numérica ({e}).') from e
    if len(V) % 3:
        raise ScanReadError('STL ASCII: el número de vértices no es múltiplo de 3.')
    return V, np.arange(len(V)).reshape(-1, 3)


_PLY_TYPES = {'char': 'i1', 'int8': 'i1', 'uchar': 'u1', 'uint8': 'u1', 'short': 'i2', 'int16': 'i2',
              'ushort': 'u2', 'uint16': 'u2', 'int': 'i4', 'int32': 'i4', 'uint': 'u4', 'uint32': 'u4',
              'float': 'f4', 'float32': 'f4', 'double': 'f8', 'float64': 'f8'}


def _ply(data: bytes):
    end = data.find(b'end_header')
    if not data.startswith(b'ply') or end < 0:
        raise ScanReadError('PLY no válido: falta la cabecera «ply … end_header».')
    nl = data.find(b'\n', end)
    header = data[:nl].decode('latin-1').splitlines()
    body = data[nl + 1:]
    fmt, elements = None, []
    for line in header:
        t = line.split()
        if not t:
            continue
        if t[0] == 'format':
            fmt = t[1]
        elif t[0] == 'element':
            elements.append({'name': t[1], 'count': int(t[2]), 'props': []})
        elif t[0] == 'property' and elements:
            if t[1] == 'list':
                elements[-1]['props'].append(('list', t[4], t[2], t[3]))
            else:
                elements[-1]['props'].append(('scalar', t[2], t[1]))
    if fmt not in ('ascii', 'binary_little_endian', 'binary_big_endian'):
        raise ScanReadError(f'PLY: formato «{fmt}» no soportado.')
    V = N = F = None
    if fmt == 'ascii':
        tokens = body.decode('latin-1').split()
        pos = 0
        for el in elements:
            if el['name'] == 'vertex' and all(p[0] == 'scalar' for p in el['props']):
                k = len(el['props'])
                arr = np.array(tokens[pos:pos + k * el['count']], float).reshape(el['count'], k)
                pos += k * el['count']
                names = [p[1] for p in el['props']]
                V = arr[:, [names.index(c) for c in 'xyz']]
                if all(c in names for c in ('nx', 'ny', 'nz')):
                    N = arr[:, [names.index(c) for c in ('nx', 'ny', 'nz')]]
            elif el['name'] == 'face':
                faces = []
                for _ in range(el['count']):
                    m = int(tokens[pos])
                    idx = [int(x) for x in tokens[pos + 1:pos + 1 + m]]
                    pos += 1 + m
                    faces += [[idx[0], idx[i], idx[i + 1]] for i in range(1, m - 1)]
                F = np.array(faces, np.int64).reshape(-1, 3)
            else:
                pos += sum(1 for _ in el['props']) * el['count']      # scalar elements we do not use
    else:
        bo = '<' if fmt == 'binary_little_endian' else '>'
        off = 0
        for el in elements:
            if all(p[0] == 'scalar' for p in el['props']):
                dt = np.dtype([(p[1], bo + _PLY_TYPES[p[2]]) for p in el['props']])
                arr = np.frombuffer(body, dtype=dt, count=el['count'], offset=off)
                off += dt.itemsize * el['count']
                if el['name'] == 'vertex':
                    V = np.column_stack([arr[c].astype(float) for c in 'xyz'])
                    if all(c in arr.dtype.names for c in ('nx', 'ny', 'nz')):
                        N = np.column_stack([arr[c].astype(float) for c in ('nx', 'ny', 'nz')])
            elif el['name'] == 'face' and len(el['props']) == 1:
                _, name, ct, it = el['props'][0]
                cdt, idt = np.dtype(bo + _PLY_TYPES[ct]), np.dtype(bo + _PLY_TYPES[it])
                faces = []
                for _ in range(el['count']):
                    m = int(np.frombuffer(body, cdt, 1, off)[0])
                    off += cdt.itemsize
                    idx = np.frombuffer(body, idt, m, off).astype(np.int64)
                    off += idt.itemsize * m
                    faces += [[idx[0], idx[i], idx[i + 1]] for i in range(1, m - 1)]
                F = np.array(faces, np.int64).reshape(-1, 3)
            else:
                raise ScanReadError(f'PLY binario: elemento «{el["name"]}» con listas no soportado.')
    if V is None:
        raise ScanReadError('PLY sin vértices x, y, z.')
    return V, N, F


_NUM = re.compile(r'[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$')


def _xyz(data: bytes):
    rows = []
    for line in data.decode('utf-8', errors='replace').splitlines():
        t = [x for x in re.split(r'[\s,;]+', line.strip()) if x]
        if len(t) < 3 or not all(_NUM.match(x) for x in t[:3]):
            continue                                            # header / comment lines
        rows.append([float(x) for x in t[:6] if _NUM.match(x)])
    if not rows:
        raise ScanReadError('Nube de puntos sin filas x y z numéricas.')
    k = min(len(r) for r in rows)
    A = np.array([r[:k] for r in rows], float)
    return A[:, :3], (A[:, 3:6] if k >= 6 else None)


def read_scan(data: bytes, filename: str, units: str = 'mm') -> dict:
    if units not in UNITS:
        raise ScanReadError(f'Unidad «{units}» desconocida ({", ".join(UNITS)}).')
    ext = (filename.rsplit('.', 1)[-1] if '.' in filename else '').lower()
    N = F = None
    if ext == 'stl':
        V, F = _stl(data)
        kind = 'stl'
    elif ext == 'ply':
        V, N, F = _ply(data)
        kind = 'ply'
    elif ext in ('xyz', 'csv', 'txt', 'asc', 'pts'):
        V, N = _xyz(data)
        kind = 'xyz'
    else:
        raise ScanReadError(f'Formato «.{ext}» no soportado (STL, PLY, XYZ / CSV / TXT).')
    V = np.asarray(V, float) * UNITS[units]
    if not np.isfinite(V).all():
        raise ScanReadError('El escaneo tiene coordenadas no finitas.')
    if F is not None and len(F):
        span = float(np.ptp(V, 0).max()) or 1.0
        V, F = _merge(V, np.asarray(F, np.int64), 1e-9 * span)
        F = F[(F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])]
        N = None if N is None or len(N) != len(V) else N
    if len(V) < 10:
        raise ScanReadError(f'El escaneo tiene sólo {len(V)} puntos.')
    if len(V) > MAX_POINTS:
        raise ScanReadError(f'El escaneo tiene {len(V):,} puntos (máximo {MAX_POINTS:,}): submuestrea antes.')
    if N is not None:
        N = N / (np.linalg.norm(N, axis=1, keepdims=True) + 1e-300)
    return {'points': V, 'normals': N, 'triangles': F if F is not None and len(F) else None, 'kind': kind,
            'n_points': int(len(V)), 'bbox_m': [V.min(0).tolist(), V.max(0).tolist()]}


def write_stl(nodes: np.ndarray, tris: np.ndarray, scale: float = 1e3) -> bytes:
    """Binary STL of corner triangles (nodes in m → mm by default)."""
    X = nodes[np.asarray(tris)[:, :3]] * scale
    n = np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-300
    rec = np.zeros(len(X), dtype=np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')]))
    rec['n'], rec['v'] = n, X
    return b'CAE twin STL'.ljust(80, b' ') + struct.pack('<I', len(X)) + rec.tobytes()
