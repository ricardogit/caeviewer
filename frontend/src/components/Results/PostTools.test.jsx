// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import { CompareBar, HotspotPanel, StudyDashboard, compareValues } from './PostTools';
import { availableFields, fieldValues, normalizer } from './resultsField';
import TargetFields from '../DesignGraph/TargetFields';

vi.mock('axios');
// recharts' ResponsiveContainer needs it (not in jsdom)
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const f32 = (a) => ({ data: new Float32Array(a) });

describe('Decision-oriented post-processing (FASE 11.2)', () => {
  beforeEach(() => cleanup());

  it('comparison fields: present only with header.compare; Δσ symmetric, |Δu| and B values', () => {
    const pack = { nNodes: 2, header: { fields: ['u', 'vm'], compare: { mode: 'exact' } },
      u: f32([1, 0, 0, 0, 2, 0]), vm: f32([10, 20]), b_vm: f32([8, 25]), d_vm: f32([2, -5]),
      d_u: f32([0.5, 0, 0, 0, 0, 0]) };
    expect(availableFields(pack)).toEqual(['vm', 'umag', 'ux', 'uy', 'uz', 'd_vm', 'd_umag', 'b_vm']);
    expect(availableFields({ ...pack, header: { fields: ['u', 'vm'] } })).not.toContain('d_vm');
    expect(Array.from(fieldValues(pack, 'd_umag'))).toEqual([0.5, 0]);
    const n = normalizer('d_vm', [-5, 2]);
    expect([n.min, n.max, n.t(0)]).toEqual([-5, 5, 0.5]);
    expect(Array.from(compareValues(pack, 'umag'))).toEqual([0.5, 2]);
    expect(Array.from(compareValues(pack, 'vm'))).toEqual([8, 25]);
  });

  it('hot spot table: value, face, safety factor colour, local convergence', () => {
    const data = { limit_mpa: 250, limit_source: 'σy del material del estudio', relative: false,
      convergence_ref: { run_id: 'abcdef0123', n_nodes: 500 },
      hotspots: [
        { rank: 1, value_mpa: 180, face_label: 'Cara 3 (cilíndrica)', point_mm: [1, 2, 3], region_area_mm2: 4,
          safety_factor: 1.39, status: 'ok', convergence: { change: 0.021, converged: true, ref_value_mpa: 176 } },
        { rank: 2, value_mpa: 240, face: 'z0', point_mm: [0, 0, 0], region_area_mm2: 1, safety_factor: 1.04,
          status: 'warn', convergence: null },
      ] };
    render(<HotspotPanel data={data} loading={false} onClose={() => {}} />);
    expect(screen.getAllByTestId('hotspot-row')).toHaveLength(2);
    expect(screen.getByText('Cara 3 (cilíndrica)')).toBeTruthy();
    expect(screen.getByText('z0')).toBeTruthy();
    expect(screen.getByText(/2.1 % ✓/)).toBeTruthy();
    expect(screen.getByText(/σy del material del estudio = 250 MPa/)).toBeTruthy();
  });

  it('modal shapes: relative stresses, no margin', () => {
    render(<HotspotPanel data={{ relative: true, hotspots: [] }} loading={false} onClose={() => {}} />);
    expect(screen.getByText(/tensiones relativas/)).toBeTruthy();
  });

  it('compare bar lists the other finished runs and reports the mode', () => {
    const setAgainst = vi.fn();
    const runs = [{ run_id: 'aaaaaaaa1', status: 'done' }, { run_id: 'bbbbbbbb2', status: 'done' },
      { run_id: 'cccccccc3', status: 'failed' }];
    render(<CompareBar runs={runs} runId="aaaaaaaa1" against="bbbbbbbb2" setAgainst={setAgainst}
      compare={{ mode: 'interpolated', max_abs_d_vm_mpa: 3, max_rel_d_vm: 0.02, outside_fraction: 0 }}
      sideBySide={false} setSideBySide={() => {}} />);
    expect(screen.getByTestId('compare-info').textContent).toMatch(/interpolada.*2.0 %/);
    expect(screen.getByText('Lado a lado')).toBeTruthy();
  });

  it('dashboard: traffic lights per version and the history chart axes', async () => {
    axios.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/dashboard') ? {
      targets: { target_max_u_mm: 1 },
      metrics: [{ key: 'max_u_mm', target_key: 'target_max_u_mm', sense: 'max', label: 'Desplazamiento máx.', unit: 'mm' }],
      versions: [
        { graph_id: 'g1', version: 1, run: { run_id: 'r1xxxxxxxx', max_u_mm: 1.2 }, lights: { max_u_mm: 'fail' },
          overall: 'fail' },
        { graph_id: 'g2', version: 2, current: true, run: { run_id: 'r2xxxxxxxx', max_u_mm: 0.7 },
          lights: { max_u_mm: 'ok' }, overall: 'ok' },
        { graph_id: 'g3', version: 3, run: null, lights: {} },
      ] } : {
      inputs: ['material.E'], results: ['max_u_mm'], result_labels: { max_u_mm: 'Desplazamiento máx. [mm]' },
      runs: [{ run_id: 'r1xxxxxxxx', inputs: { 'material.E': 2e11 }, results: { max_u_mm: 1.2 } }] } }));
    render(<StudyDashboard open onClose={() => {}} graphId="g2" />);
    await waitFor(() => expect(screen.getAllByTestId('dashboard-row')).toHaveLength(3));
    const lights = Array.from(document.querySelectorAll('[data-light]')).map((e) => e.getAttribute('data-light'));
    expect(lights).toEqual(['fail', 'ok', 'none']);
    expect(screen.getByText('sin simular')).toBeTruthy();
    expect(screen.getByText(/Desplazamiento máx. ≤ 1 mm/)).toBeTruthy();
    expect(screen.getByText(/Historial del estudio \(1 simulaciones\)/)).toBeTruthy();
  });

  it('RESULT node targets', () => {
    const setProp = vi.fn();
    render(<TargetFields props={{ target_min_sf: 1.5 }} setProp={setProp} errors={{ target_max_u_mm: 'debe ser > 0' }} />);
    fireEvent.change(screen.getByLabelText('Masa ≤'), { target: { value: '2.5' } });
    expect(setProp).toHaveBeenCalledWith('target_max_mass_kg', 2.5);
    expect(screen.getByText('debe ser > 0')).toBeTruthy();
  });
});
