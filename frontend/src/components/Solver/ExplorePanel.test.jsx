// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import ExplorePanel, { ExploreResults } from './ExplorePanel';
import useExploreStore, { buildBody, DEFAULT_FORM } from '../../stores/exploreStore';

vi.mock('axios');
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const H = 'n1:height_mm';
const SETUP = {
  graph_id: 'g1',
  parameters: [
    { id: H, node_id: 'n1', node_label: 'Viga', key: 'height_mm', label: 'Alto', unit: 'mm', display_unit: 'mm',
      display_scale: 1, nominal: 25, integer: false, default_range: [20, 30] },
    { id: 'n2:E', node_id: 'n2', node_label: 'Acero', key: 'E', label: 'E', unit: 'Pa', display_unit: 'GPa',
      display_scale: 1e-9, nominal: 210e9, integer: false, default_range: [168e9, 252e9] },
  ],
  metrics: [{ key: 'mass_kg', label: 'Masa', unit: 'kg' }, { key: 'max_u_mm', label: 'Desplazamiento máx.', unit: 'mm' }],
  suggested_constraints: [{ metric: 'max_u_mm', op: 'le', value: 2, from_target: 'target_max_u_mm' }],
  roms: [], does: [],
};
const METRICS = { mass_kg: { label: 'Masa', unit: 'kg' }, max_u_mm: { label: 'Desplazamiento máx.', unit: 'mm' } };

describe('Design exploration (FASE 11.3)', () => {
  beforeEach(() => {
    cleanup();
    useExploreStore.setState({ setup: null, chosen: {}, objectives: [{ metric: 'mass_kg', sense: 'min' }],
      constraints: [], form: { ...DEFAULT_FORM }, explorations: [], active: null, error: null, launching: false });
    axios.get.mockReset();
    axios.post.mockReset();
  });

  it('request body: DOE vs sizing vs Pareto, evaluator ids, constraints as numbers', () => {
    const chosen = { [H]: { range: [20, 60] } };
    const cons = [{ metric: 'max_u_mm', op: 'le', value: '2' }, { metric: 'mass_kg', op: 'le', value: '' }];
    const objs = [{ metric: 'mass_kg', sense: 'min' }, { metric: 'max_u_mm', sense: 'min' }];
    const doe = buildBody({ ...DEFAULT_FORM, kind: 'doe', doeMethod: 'factorial', levels: 4 }, chosen, objs, cons);
    expect(doe.method).toBe('factorial');
    expect(doe.parameters).toEqual([{ id: H, range: [20, 60], levels: 4 }]);
    expect(doe.constraints).toEqual([{ metric: 'max_u_mm', op: 'le', value: 2 }]);
    const sz = buildBody({ ...DEFAULT_FORM, kind: 'optimize', optMethod: 'sizing', evaluator: 'rom', romId: 'r1' },
      chosen, objs, cons);
    expect(sz.objectives).toHaveLength(1);
    expect(sz.evaluator).toEqual({ kind: 'rom', rom_id: 'r1' });
    expect(sz.settings.algorithm).toBe('slsqp');
    const pa = buildBody({ ...DEFAULT_FORM, kind: 'optimize', optMethod: 'pareto', evaluator: 'surrogate', doeId: 'd1' },
      chosen, objs, cons);
    expect(pa.objectives).toHaveLength(2);
    expect(pa.evaluator).toEqual({ kind: 'surrogate', doe_id: 'd1' });
    expect(pa.settings.population).toBe(40);
  });

  it('panel: loads the candidates, pre-fills the RESULT constraint, launches the DOE', async () => {
    axios.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/setup') ? SETUP
      : url.endsWith('/list') ? { explorations: [] }
        : { run_id: 'x1', status: 'queued', kind: 'doe', method: 'lhs', summary: {} } }));
    axios.post.mockResolvedValue({ data: { run_id: 'x1' } });
    render(<ExplorePanel graphId="g1" />);
    await waitFor(() => expect(screen.getByLabelText('Viga Alto')).toBeTruthy());
    expect(screen.getAllByTestId('explore-constraint')).toHaveLength(1);
    expect(screen.getByTestId('explore-launch').disabled).toBe(true);           // no parameter yet
    fireEvent.click(screen.getByLabelText('Acero E'));
    expect(screen.getByDisplayValue('168')).toBeTruthy();                        // range shown in GPa
    fireEvent.click(screen.getByTestId('explore-launch'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const [url, body] = axios.post.mock.calls[0];
    expect(url).toBe('/api/design/explore/g1/doe');
    expect(body.parameters).toEqual([{ id: 'n2:E', range: [168e9, 252e9] }]);
    expect(body.constraints).toEqual([{ metric: 'max_u_mm', op: 'le', value: 2 }]);
    useExploreStore.getState().close();
  });

  it('results: optimum card with promote, verification table with the model error, sensitivity', () => {
    const onPromote = vi.fn();
    const active = {
      run_id: 'x1', status: 'done', kind: 'optimize', method: 'pareto',
      summary: {
        parameters: [{ id: H, label: 'Alto', display_unit: 'mm', display_scale: 1 }], metrics: METRICS,
        objectives: [{ metric: 'mass_kg', sense: 'min' }, { metric: 'max_u_mm', sense: 'min' }], constraints: [],
        points: [
          { i: 0, status: 'ok', role: 'search', feasible: true, values: { [H]: 30 }, metrics: { mass_kg: 3, max_u_mm: 3 } },
          { i: 1, status: 'ok', role: 'search', feasible: true, values: { [H]: 60 }, metrics: { mass_kg: 6, max_u_mm: 0.4 } },
          { i: 2, status: 'ok', role: 'verify', feasible: true, values: { [H]: 30 }, run_id: 'r9',
            metrics: { mass_kg: 3, max_u_mm: 3.01 }, predicted: { mass_kg: 3, max_u_mm: 3 } },
          { i: 3, status: 'ok', role: 'verify', feasible: true, values: { [H]: 60 }, metrics: { mass_kg: 6, max_u_mm: 0.4 } },
        ],
        pareto: [0, 1], n_points: 4, n_solved: 2, n_model_evals: 2, evaluator: 'surrogate',
        verification: { points: [{ of: 0, point: 2, status: 'ok', feasible: true, rel_error: { max_u_mm: -0.0033 } },
          { of: 1, point: 3, status: 'ok', feasible: true, rel_error: {} }] },
        sensitivity: { max_u_mm: { spearman: { [H]: -0.97 }, share: { [H]: 1 }, src: { [H]: -0.9 }, r2_linear: 0.9,
          sobol: { S1: { [H]: 0.95 }, ST: { [H]: 0.97 }, surrogate_loo: { rms_rel: 0.001 } } } },
      },
    };
    render(<ExploreResults active={active} onPromote={onPromote} onOpenRun={() => {}} />);
    expect(screen.getAllByTestId('explore-verify-row')).toHaveLength(2);
    expect(screen.getByText(/-0.33 %/)).toBeTruthy();
    expect(screen.getByText(/S1 0.95 · ST 0.97/)).toBeTruthy();
    expect(screen.getByText(/2 evaluaciones del sustituto/)).toBeTruthy();
    fireEvent.click(screen.getAllByLabelText('Guardar como nueva versión')[0]);
    expect(onPromote).toHaveBeenCalledWith(2);
  });

  it('results: sizing optimum verified, promote button calls back with the point', () => {
    const onPromote = vi.fn();
    const active = {
      run_id: 'x2', status: 'done', kind: 'optimize', method: 'sizing',
      summary: {
        parameters: [{ id: H, label: 'Alto', display_unit: 'mm', display_scale: 1 }], metrics: METRICS,
        objectives: [{ metric: 'mass_kg', sense: 'min' }], constraints: [{ metric: 'max_u_mm', op: 'le', value: 2 }],
        points: [{ i: 0, status: 'ok', role: 'search', feasible: true, values: { [H]: 36.18 }, run_id: 'r1',
          metrics: { mass_kg: 3.55, max_u_mm: 2 } }],
        optimum: 0, n_points: 1, n_solved: 1,
      },
    };
    render(<ExploreResults active={active} onPromote={onPromote} onOpenRun={() => {}} />);
    expect(screen.getByTestId('explore-optimum').textContent).toMatch(/36.18/);
    fireEvent.click(screen.getByText('Guardar como nueva versión'));
    expect(onPromote).toHaveBeenCalledWith(0);
    expect(screen.getByText('Ver en Resultados')).toBeTruthy();
  });
});
