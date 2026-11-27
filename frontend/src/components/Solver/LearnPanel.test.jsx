// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import LearnPanel from './LearnPanel';
import useLearnStore from '../../stores/learnStore';
import { buildBody, DEFAULT_FORM } from '../../stores/exploreStore';

vi.mock('axios');
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const B = 'g:width_mm';
const H = 'g:height_mm';
const P = [{ id: B, label: 'Ancho', range: [15, 40], display_scale: 1, display_unit: 'mm' },
  { id: H, label: 'Alto', range: [20, 60], display_scale: 1, display_unit: 'mm' }];
const SETUP = {
  graph_id: 'g1',
  sources: [{ run_id: 'x1', kind: 'doe', method: 'lhs', parameters: P, n_full: 20 }],
  metrics: [{ key: 'max_u_mm', label: 'Desplazamiento máx.', unit: 'mm' }, { key: 'mass_kg', label: 'Masa', unit: 'kg' }],
  fields: [{ key: 'u', label: 'Desplazamiento', unit: 'mm' }, { key: 'vm', label: 'σvM', unit: 'MPa' }],
  models: [],
};
const LOO = { rms_rel: 0.001, max_rel: 0.003, coverage95: 1, nrmse: 0.002 };
const MODEL = {
  model_id: 'm1234567', status: 'done', n_train: 20, parameters: P.map((p) => ({ ...p, unit: 'mm' })),
  summary: {
    n_train: 20, wall_time_s: 2.1, warnings: [],
    domain: { lo: [15.2, 20.5], hi: [39.8, 59.6] },
    metrics: {
      max_u_mm: { label: 'Desplazamiento máx.', unit: 'mm', loo: LOO, relevance: { [B]: 0.25, [H]: 0.75 },
        loo_points: { actual: [1, 2, 3], predicted: [1.01, 1.99, 3.0], lo95: [0.9, 1.9, 2.9], hi95: [1.1, 2.1, 3.1] } },
    },
    fields: {},
  },
};
const PRED = { values: { [B]: 27.5, [H]: 40 }, in_domain: true, outside_by: 0,
  metrics: { max_u_mm: { mean: 1.5, std: 0.01, lo95: 1.48, hi95: 1.52 } } };

describe('Learned surrogates (FASE 11.8)', () => {
  beforeEach(() => {
    cleanup();
    useLearnStore.getState().reset();
    axios.get.mockReset();
    axios.post.mockReset();
  });

  it('explore request bodies: EGO settings and the kriging evaluator', () => {
    const chosen = { [H]: { range: [20, 60] } };
    const objs = [{ metric: 'mass_kg', sense: 'min' }];
    const ego = buildBody({ ...DEFAULT_FORM, kind: 'optimize', optMethod: 'ego', nInitial: 4, maxEvals: 14 }, chosen, objs, []);
    expect(ego.method).toBe('ego');
    expect(ego.settings).toEqual({ n_initial: 4, max_evals: 14, seed: 0 });
    const kr = buildBody({ ...DEFAULT_FORM, kind: 'optimize', evaluator: 'kriging', modelId: 'm1' }, chosen, objs, []);
    expect(kr.evaluator).toEqual({ kind: 'kriging', model_id: 'm1' });
  });

  it('no sources: asks for a DOE with full runs, training disabled', async () => {
    axios.get.mockResolvedValue({ data: { ...SETUP, sources: [] } });
    render(<LearnPanel graphId="g1" />);
    expect(await screen.findByTestId('learn-no-sources')).toBeTruthy();
    expect(screen.getByTestId('learn-train').disabled).toBe(true);
  });

  it('trains on a source parameter set with the chosen metrics and fields', async () => {
    axios.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/setup') ? SETUP : MODEL }));
    axios.post.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/train') ? { model_id: 'm1234567' }
      : { predictions: [PRED] } }));
    render(<LearnPanel graphId="g1" />);
    fireEvent.click(await screen.findByText(/Ancho, Alto · 20 runs/));
    fireEvent.click(screen.getByLabelText('campo Desplazamiento'));
    fireEvent.click(screen.getByTestId('learn-train'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/learn/g1/train', expect.objectContaining({
      parameters: [B, H], fields: ['u'], settings: { kernel: 'matern52' } })));
    expect(axios.post.mock.calls[0][1].metrics).toContain('max_u_mm');
    expect(await screen.findByTestId('learn-loo')).toBeTruthy();
  });

  it('model view: LOO table, relevance, prediction with interval, extrapolation flag, verification', async () => {
    axios.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/setup') ? SETUP
      : url.includes('/explore/run/') ? { run_id: 'v1', status: 'done', summary: {
        points: [{ metrics: { max_u_mm: 1.505 } }],
        verification: { points: [{ rel_error: { max_u_mm: -0.0033 }, within95: { max_u_mm: true } }] } } }
        : MODEL }));
    axios.post.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/verify') ? { run_id: 'v1' }
      : { predictions: [PRED] } }));
    render(<LearnPanel graphId="g1" />);
    await waitFor(() => expect(useLearnStore.getState().setup).toBeTruthy());
    await useLearnStore.getState().openModel('m1234567');
    expect(await screen.findByTestId('learn-prediction')).toBeTruthy();
    expect(screen.getByTestId('learn-loo').textContent).toContain('0.1 %');
    expect(screen.getByTestId('learn-relevance').textContent).toMatch(/Alto 75 %/);
    expect(screen.getByTestId('learn-prediction').textContent).toMatch(/1\.5 ± 0\.02/);
    expect(useLearnStore.getState().point).toEqual({ [B]: 27.5, [H]: 40 });
    useLearnStore.setState({ prediction: { ...PRED, in_domain: false, outside_by: 0.3 } });
    expect(await screen.findByTestId('learn-extrapolation')).toBeTruthy();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fireEvent.click(screen.getByTestId('learn-verify'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/learn/model/m1234567/verify',
      { points: [{ [B]: 27.5, [H]: 40 }] }));
    await vi.advanceTimersByTimeAsync(1500);
    vi.useRealTimers();
    expect((await screen.findByTestId('learn-verified')).textContent).toMatch(/-0\.33 %/);
  });
});
