"""SELAFIN (Serafin) files of the TELEMAC system (FASE 10.8): Fortran sequential unformatted, big endian.

Records: title (80 chars, ends with 'SERAFIN ' single / 'SERAFIND' double precision), [NBV1, NBV2], NBV1 × name +
unit (2 × 16 chars), IPARAM (10 ints; IPARAM(7) = number of planes of a 3-D file; IPARAM(10) = 1 → a date record of 6 ints
follows), [NELEM, NPOIN, NDP, 1],
IKLE (NELEM × NDP, 1-based), IPOBO (NPOIN: boundary rank of each node, 0 inside), X, Y; then per time step one record
with the time and one record per variable (NPOIN values).
"""
from __future__ import annotations

import struct

import numpy as np


def _rec(f, payload: bytes):
    n = struct.pack('>i', len(payload))
    f.write(n + payload + n)


def write(path: str, title: str, variables: list, x, y, ikle, ipobo, frames=(), double: bool = True,
          nplan: int = 0):
    """``variables`` [(name, unit)], ``ikle`` (nelem, 3 | 6) 0-based, ``ipobo`` (npoin,), ``frames`` [(t, [arrays])];
    ``nplan`` > 0 = a 3-D file (prisms, nodes plane by plane: IPARAM(7))."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    ikle = np.asarray(ikle, np.int64)
    fmt = '>f8' if double else '>f4'
    with open(path, 'wb') as f:
        _rec(f, (title[:72].ljust(72) + ('SERAFIND' if double else 'SERAFIN ')).encode('ascii'))
        _rec(f, struct.pack('>2i', len(variables), 0))
        for name, unit in variables:
            _rec(f, (name[:16].ljust(16) + unit[:16].ljust(16)).encode('ascii'))
        _rec(f, struct.pack('>10i', 1, 0, 0, 0, 0, 0, int(nplan), 0, 0, 0))
        _rec(f, struct.pack('>4i', len(ikle), len(x), ikle.shape[1], 1))
        _rec(f, (ikle + 1).astype('>i4').tobytes())
        _rec(f, np.asarray(ipobo, np.int64).astype('>i4').tobytes())
        _rec(f, x.astype(fmt).tobytes())
        _rec(f, y.astype(fmt).tobytes())
        for t, arrays in frames:
            _rec(f, np.array([t], fmt).tobytes())
            for a in arrays:
                _rec(f, np.asarray(a, float).astype(fmt).tobytes())


def read(path: str) -> dict:
    """→ {title, names [(name, unit)], x, y, ikle (0-based), ipobo, times (nt,), values (nt, nvar, npoin)}."""
    with open(path, 'rb') as f:
        data = f.read()
    pos = 0
    recs = []
    while pos < len(data):
        (n,) = struct.unpack('>i', data[pos:pos + 4])
        recs.append(data[pos + 4:pos + 4 + n])
        pos += n + 8
    title = recs[0].decode('ascii', 'replace')
    double = title[72:80].strip() == 'SERAFIND'
    fmt = '>f8' if double else '>f4'
    nbv1, nbv2 = struct.unpack('>2i', recs[1])
    names = [(r[:16].decode('ascii', 'replace').strip(), r[16:32].decode('ascii', 'replace').strip())
             for r in recs[2:2 + nbv1 + nbv2]]
    k = 2 + nbv1 + nbv2
    ip = struct.unpack('>10i', recs[k])
    k += 1
    if ip[9] == 1:
        k += 1
    nelem, npoin, ndp, _ = struct.unpack('>4i', recs[k])
    ikle = np.frombuffer(recs[k + 1], '>i4').reshape(nelem, ndp).astype(np.int64) - 1
    ipobo = np.frombuffer(recs[k + 2], '>i4').astype(np.int64)
    x = np.frombuffer(recs[k + 3], fmt).astype(float)
    y = np.frombuffer(recs[k + 4], fmt).astype(float)
    k += 5
    nv = nbv1 + nbv2
    times, values = [], []
    while k + nv < len(recs) + 1 and k < len(recs):
        if len(recs) - k < nv + 1:
            break                                    # truncated last frame (run still writing / killed)
        times.append(float(np.frombuffer(recs[k], fmt)[0]))
        values.append(np.stack([np.frombuffer(recs[k + 1 + j], fmt).astype(float) for j in range(nv)]))
        k += nv + 1
    return {'title': title[:72].strip(), 'names': names, 'nplan': int(ip[6]), 'x': x, 'y': y, 'ikle': ikle, 'ipobo': ipobo,
            'times': np.array(times), 'values': np.stack(values) if values else np.zeros((0, nv, npoin)),
            'double': double}
