// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import TwinPanel, { DeviationTable } from './TwinPanel';
import useTwinStore, { settingsBody } from '../../stores/twinStore';
import useDesignStore from '../../stores/designStore';
import { twinRows } from '../Results/ResultsViewer';

vi.mock('axios');
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const DEV = {
  n_points: 60000, n_outliers: 12, p95_abs_m: 0.0005, out_of_tolerance: ['z1'],
  alignment: { method: 'identidad', rotation_deg: 9.4, translation_mm: 32, rms_m: 4e-6 },
  histogram: { edges_m: [-1e-5, 0, 1e-5], counts: [10, 20] },
  faces: [
    { face: 'z1', n_points: 9000, mean_m: 0.0005, std_m: 1e-5, min_m: 0.0004, max_m: 0.0006, p95_abs_m: 0.0005,
      coverage: 1, ok: false },
    { face: 'F_3', label: 'Cara 3 (plana)', n_points: 800, mean_m: 0, std_m: 5e-6, min_m: -1e-5, max_m: 1e-5,
      p95_abs_m: 1e-5, coverage: 0.9, ok: true },
    { face: 'y0', n_points: 0, coverage: 0 },
  ],
};
const SCAN = { id: 's1', name: 'pieza 1', n_points: 60000, summary: { deviation: DEV } };

describe('Manufacturing digital twin (FASE 11.6)', () => {
  beforeEach(() => {
    cleanup();
    useTwinStore.setState({ scans: [], scanId: null, scan: null, busy: false, measuring: false, error: null,
      compRun: null });
    useDesignStore.setState({ graphData: { nodes: [{ id: 'n1', data: { node_type: 'GEOMETRY', properties: {} } }],
      edges: [] } });
    axios.get.mockReset();
    axios.post.mockReset();
  });

  it('settings body: faces by name or CAD id, numbers only when given', () => {
    const f = { datum: ['fixed', 'z0'], nominal: null, tolerance: '0.1', maxDistance: '', radius: 'x', trim: 0.8 };
    expect(settingsBody(f, false)).toEqual({ as_built_datum_faces: ['fixed', 'z0'], as_built_tolerance_mm: 0.1,
      as_built_trim: 0.8 });
    expect(settingsBody({ ...f, datum: ['e1'] }, true)).toEqual({ as_built_datum_entity_ids: ['e1'],
      as_built_tolerance_mm: 0.1, as_built_trim: 0.8 });
  });

  it('deviation table: faces with points, labels, out-of-tolerance mark, values in mm', () => {
    render(<DeviationTable dev={DEV} />);
    const t = screen.getByTestId('twin-faces');
    expect(t.textContent).toContain('z1 ✗');
    expect(t.textContent).toContain('Cara 3 (plana) ✓');
    expect(t.textContent).toContain('0.500');
    expect(t.textContent).not.toContain('y0');
  });

  it('panel: lists scans, measures (job), creates the as-built version', async () => {
    axios.get.mockImplementation((url) => {
      if (url.endsWith('/scans')) return Promise.resolve({ data: [SCAN] });
      if (url.includes('/scans/s1')) return Promise.resolve({ data: SCAN });
      if (url.includes('/api/jobs/')) return Promise.resolve({ data: { status: 'done' } });
      return Promise.resolve({ data: {} });
    });
    axios.post.mockImplementation((url) => Promise.resolve({ data: url.includes('as-built') ? { id: 'g2', version: 2 }
      : { job_id: 'j1' } }));
    window.confirm = vi.fn(() => false);
    render(<TwinPanel graphId="g1" />);
    await waitFor(() => expect(screen.getByTestId('twin-alignment').textContent).toContain('identidad'));
    expect(screen.getByText(/pieza 1/)).toBeTruthy();
    fireEvent.click(screen.getByText('Medir desviación'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/twin/scans/s1/deviation',
      expect.objectContaining({ graph_id: 'g1' })));
    fireEvent.click(screen.getByText('Forma compensada (espejo)'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/twin/g1/as-built',
      expect.objectContaining({ scan_id: 's1', as_built_factor: -1 })));
    expect(window.confirm).toHaveBeenCalled();
  });

  it('results rows for as-built and compensation runs', () => {
    const rows = twinRows({
      mesh: { as_built: { factor: 1, n_points: 1000, p95_abs_m: 2e-4, node_coverage: 0.98,
        alignment: { method: 'identidad', rms_m: 4e-6, rotation_deg: 9.4, datum: ['fixed'] }, out_of_tolerance: ['z1'] } },
      compensation: { iterations: 4, residual_ratio: 1e-7, converged: true, max_offset_m: 0.006 },
    });
    expect(rows.map((r) => r[0])).toEqual(['Geometría tal como se fabricó', 'Alineación del escaneo',
      'Fuera de tolerancia', 'Compensación de forma']);
    expect(rows[3][1]).toContain('4 iteraciones');
    expect(twinRows({})).toEqual([]);
  });
});
