"""Reader of CalculiX ASCII result files (.frd), DB-free (FASE 11.11).

Layout: ``    2C`` node block, ``    3C`` element block, then one result block per output request and step:
``    1PSTEP`` + ``  100CL`` (step value: time / load factor, or the frequency in Hz for *FREQUENCY steps — flag
``MODAL``), ``-4  NAME  ncomp`` + ``-5`` component lines, ``-1`` value lines (node id in columns 3–13, then fixed
12-character fields: values run together when negative), ``-3`` end of block. Only what the contrast needs is kept:
DISP (3 components), STRESS (SXX SYY SZZ SXY SYZ SZX), NDTEMP (temperature), FLUX (heat flux, 3) and PE (equivalent
plastic strain) per step.
"""
from __future__ import annotations

import numpy as np

WANT = {'DISP': 3, 'STRESS': 6, 'NDTEMP': 1, 'FLUX': 3, 'PE': 1}     # block → components kept


def _values(line: str, n: int) -> tuple[int, list]:
    node = int(line[3:13])
    vals = [float(line[13 + 12 * k: 25 + 12 * k]) for k in range(n)]
    return node, vals


def read(path) -> dict:
    """{'steps': [{'value', 'modal', 'mode', 'fields': {'DISP': (ids, (n, 3)), 'STRESS': (ids, (n, 6))}}],
    'n_nodes'}."""
    steps: list[dict] = []
    cur_step = None
    name, ncomp, rows, ids = None, 0, [], []
    n_nodes = 0
    with open(path, errors='replace') as f:
        for line in f:
            tag = line[:6]
            if line.startswith('    2C'):
                n_nodes = int(line[6:36].split()[0]) if line[6:36].split() else 0
            elif line.startswith('  100C'):
                parts = line.split()
                value = float(parts[2])
                modal = 'MODAL' in line
                mode = None
                if modal:
                    tail = line[line.index('MODAL') - 5:line.index('MODAL')].strip()
                    mode = int(tail) if tail.isdigit() else None
                key = (value, modal, mode)
                if cur_step is None or cur_step['key'] != key:
                    cur_step = {'key': key, 'value': value, 'modal': modal, 'mode': mode, 'fields': {}}
                    steps.append(cur_step)
                name = None
            elif line.startswith(' -4'):
                p = line.split()
                name, ncomp, rows, ids = p[1], int(p[2]), [], []
            elif tag.startswith(' -1') and name in WANT:
                node, vals = _values(line.rstrip('\n'), WANT[name])
                ids.append(node)
                rows.append(vals)
            elif line.startswith(' -3'):
                if name in WANT and cur_step is not None:
                    cur_step['fields'][name] = (np.asarray(ids, int), np.asarray(rows, float))
                name = None
    for s in steps:
        s.pop('key', None)
    return {'steps': steps, 'n_nodes': n_nodes, 'ncomp_last': ncomp}


def nodal(ids, vals, n_nodes: int, ncomp: int) -> np.ndarray:
    """Values on the first ``n_nodes`` nodes (1-based ids; extra reference nodes of couplings dropped)."""
    out = np.zeros((n_nodes, ncomp))
    keep = (ids >= 1) & (ids <= n_nodes)
    out[ids[keep] - 1] = vals[keep]
    return out


def von_mises(s: np.ndarray) -> np.ndarray:
    """σvM of Voigt rows (xx yy zz xy yz zx)."""
    xx, yy, zz, xy, yz, zx = (s[:, k] for k in range(6))
    return np.sqrt(0.5 * ((xx - yy) ** 2 + (yy - zz) ** 2 + (zz - xx) ** 2) + 3.0 * (xy ** 2 + yz ** 2 + zx ** 2))
