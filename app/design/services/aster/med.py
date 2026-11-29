"""Reader of the Code_Aster results this adapter asks for (DB-free): MED fields DEPL / SIGM_NOEU per step.

MED layout (HDF5): ``CHA/<result 8 chars, '_' padded><NOM_CHAM>`` with attributes NCO (components) and NOM (16-char
component names); one group per step ``<NDT 20 digits><NOR 20 digits>`` (attributes NDT, NOR, PDT = time / frequency);
nodal values under ``NOE/<profile>/CO``, stored **component by component** (no interlace). Nodes keep the .mail order.
"""
from __future__ import annotations

import numpy as np


def read_fields(path: str) -> dict:
    """{NOM_CHAM: [(nume_ordre, pdt, (n_nodes, ncomp) array, component names)]} sorted by NUME_ORDRE."""
    import h5py
    out: dict = {}
    with h5py.File(path, 'r') as f:
        if 'CHA' not in f:
            return out
        for name, g in f['CHA'].items():
            field = name[8:] if len(name) > 8 else name
            ncomp = int(g.attrs['NCO'])
            raw = g.attrs['NOM']
            raw = raw.decode() if isinstance(raw, bytes) else str(raw)
            comps = [raw[k:k + 16].strip() for k in range(0, len(raw), 16)][:ncomp]
            steps = []
            for key, st in g.items():
                if 'NOE' not in st:
                    continue
                prof = next(iter(st['NOE'].values()))
                co = np.asarray(prof['CO'])
                n = int(prof.attrs['NBR'])
                steps.append((int(st.attrs['NOR']), float(st.attrs['PDT']), co.reshape(ncomp, n).T.copy(), comps))
            out[field] = sorted(steps, key=lambda s: s[0])
    return out
