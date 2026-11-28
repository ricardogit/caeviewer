"""Read a finished run's fields from its HDF5 (FASE 11.2)."""
from __future__ import annotations

import json
import os

import numpy as np


class PostError(ValueError):
    pass


def run_path(run, solver_dir: str | None = None) -> str:
    if solver_dir is None:
        from flask import current_app
        solver_dir = str(current_app.config.get('SOLVER_DATA_DIR', 'data/solver'))
    return os.path.join(solver_dir, f'{run.id}.h5')


class RunData:
    """Nodes [m], elements, surface triangles, displacement [m] and nodal σvM [Pa] of one output step.

    Dynamic runs: ``step`` = mode / frequency / time index (default the stored default step)."""

    def __init__(self, path: str, step: int | None = None):
        import h5py
        if not os.path.exists(path):
            raise PostError('Este run no tiene campos 3D (archivo de resultados no encontrado).')
        with h5py.File(path, 'r') as f:
            if 'surface_triangles' not in f or 'fields/displacement/step_0' not in f:
                raise PostError('El run no tiene superficie con desplazamientos (estudio no estructural).')
            self.nodes = np.asarray(f['nodes'][:], float)
            self.elements = np.asarray(f['elements'][:], np.int64)
            self.tris = np.asarray(f['surface_triangles'][:], np.int64)
            g = f['fields/displacement']
            self.dynamic = None
            k = 0
            if 'dyn_kind' in g.attrs:
                vals = [float(v) for v in g.attrs['dyn_values']]
                k = int(g.attrs['default_step']) if step is None else max(0, min(int(step), len(vals) - 1))
                self.dynamic = {'kind': str(g.attrs['dyn_kind']), 'values': vals,
                                'labels': json.loads(g.attrs['dyn_labels']), 'step': k}
            self.step = k
            self.u = np.asarray(f[f'fields/displacement/step_{k}'][:], float)
            key = f'fields/von_mises_nodal/step_{k}'
            self.vm = np.asarray(f[key][:], float) if key in f else np.zeros(len(self.nodes))
            self.summary = json.loads(f.attrs['summary_json']) if 'summary_json' in f.attrs else {}
        self.surface_nodes = np.unique(self.tris.ravel())
        self.path = path

    def _field(self, key):
        import h5py
        with h5py.File(self.path, 'r') as f:
            return np.asarray(f[key][:], float) if key in f else None

    def stress(self) -> np.ndarray | None:
        """Nodal stress tensor (N, 6) Voigt [Pa] of static runs (failure criteria), None if not stored."""
        return None if self.dynamic else self._field('fields/stress_nodal/step_0')

    def psd_moments(self) -> np.ndarray | None:
        """Random vibration: moments m0 m1 m2 m4 of the von Mises stress PSD per node (Dirlik)."""
        return self._field('fields/vm_psd_moments') if self.dynamic and self.dynamic['kind'] == 'random' else None

    @property
    def is_mode_shape(self) -> bool:
        """Modal shapes are normalised: their stresses are relative, never compared with σy."""
        return bool(self.dynamic and self.dynamic['kind'] in ('modes', 'buckling'))

    def volume_m3(self) -> float:
        fr = self.summary.get('frame') or {}
        if fr.get('volume_m3') is not None:                                 # frames (+ superelements), FASE 11.9
            return float(fr['volume_m3'])
        sh = self.summary.get('shell') or {}
        if sh.get('volume_m3') is not None:                                 # shells (+ coupled solids), FASE 11.7
            return float(sh['volume_m3'])
        if self.elements.ndim == 2 and self.elements.shape[1] == 3:
            t = sh.get('thickness_m')
            return float(tri_areas(self.nodes, self.elements).sum() * t) if t else 0.0
        return float(np.sum(tet_volumes(self.nodes, self.elements)))

    def node_areas(self) -> np.ndarray:
        """Lumped surface area per node [m²] (a third of each touching triangle)."""
        A = tri_areas(self.nodes, self.tris)
        out = np.zeros(len(self.nodes))
        np.add.at(out, self.tris.ravel(), np.repeat(A / 3.0, 3))
        return out

    def mean_edge(self) -> float:
        P = self.nodes[self.tris[:, :3]]
        return float(np.mean(np.linalg.norm(P[:, 1] - P[:, 0], axis=1)))


def tet_volumes(nodes, elements) -> np.ndarray:
    V = nodes[elements[:, :4]]
    return np.abs(np.einsum('ij,ij->i', V[:, 1] - V[:, 0], np.cross(V[:, 2] - V[:, 0], V[:, 3] - V[:, 0]))) / 6.0


def tri_areas(nodes, tris) -> np.ndarray:
    P = nodes[tris[:, :3]]
    return 0.5 * np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1)


def material_limit(material: dict) -> float | None:
    """σy [Pa] of the run's material (J2 σy, library yield strength), or None."""
    m = material or {}
    for k in ('sigma_y', 'yield_strength'):
        v = m.get(k)
        try:
            if v is not None and float(v) > 0:
                return float(v)
        except (TypeError, ValueError):
            pass
    return None
