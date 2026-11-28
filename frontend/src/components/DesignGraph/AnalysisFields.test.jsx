// @vitest-environment jsdom
import React, { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import AnalysisFields from './AnalysisFields';
import ConnectorFields from './ConnectorFields';
import { dynamicRows } from '../Results/DynamicTools';

function Harness({ initial = {}, Comp = AnalysisFields, onProps }) {
  const [props, setProps] = useState(initial);
  const setProp = (k, v) => setProps((p) => { const n = { ...p, [k]: v }; onProps?.(n); return n; });
  return <Comp props={props} setProp={setProp} cad={false} />;
}

afterEach(cleanup);

describe('AnalysisFields', () => {
  it('shows the fields of each analysis type', () => {
    let last = {};
    render(<Harness onProps={(p) => { last = p; }} />);
    expect(screen.getByText(/Equilibrio estático/)).toBeTruthy();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Tipo de análisis' }));
    fireEvent.click(within(screen.getByRole('listbox')).getByText(/Modal/));
    expect(last.analysis_type).toBe('modal');
    fireEvent.change(screen.getByLabelText('Número de modos'), { target: { value: '12' } });
    expect(last.n_modes).toBe(12);
  });

  it('buckling and pre-stressed modal', () => {
    let last = {};
    render(<Harness initial={{ analysis_type: 'buckling' }} onProps={(p) => { last = p; }} />);
    expect(screen.getByText(/Pandeo lineal \(autovalores\)/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Número de modos de pandeo'), { target: { value: '6' } });
    expect(last.n_modes).toBe(6);
    cleanup();
    render(<Harness initial={{ analysis_type: 'modal' }} onProps={(p) => { last = p; }} />);
    expect(screen.queryByLabelText('Factor')).toBeNull();
    fireEvent.click(screen.getByLabelText('Pretensado por las cargas'));
    expect(last.prestress).toBe(true);
    fireEvent.change(screen.getByLabelText('Factor'), { target: { value: '0.5' } });
    expect(last.prestress_factor).toBe(0.5);
    const rows = dynamicRows({ buckling: { modes: [{ n: 1, load_factor: 3.2, critical_force_N: 3200 }],
      load_factors: [3.2], prestate: { max_u_mm: 0.1, max_vm_mpa: 5 } } });
    expect(rows[1][1]).toContain('3.2');
    expect(rows[2][1]).toContain('3.2 kN');
  });

  it('harmonic: sweep, method, damping and probes', () => {
    render(<Harness initial={{ analysis_type: 'harmonic' }} />);
    expect(screen.getByLabelText('f final [Hz]')).toBeTruthy();
    expect(screen.getByLabelText('ζ [%]')).toBeTruthy();
    expect(screen.getByText(/Puntos de medida \(FRF\)/)).toBeTruthy();
  });

  it('transient: pulse duration only for ramp / half sine, HHT α only for HHT', () => {
    render(<Harness initial={{ analysis_type: 'transient', load_time: 'half_sine' }} />);
    expect(screen.getByLabelText('Duración')).toBeTruthy();
    expect(screen.queryByLabelText('α [−⅓, 0]')).toBeNull();
    cleanup();
    render(<Harness initial={{ analysis_type: 'transient', scheme: 'hht' }} />);
    expect(screen.getByLabelText('α [−⅓, 0]')).toBeTruthy();
    expect(screen.queryByLabelText('Duración')).toBeNull();
  });
});

describe('ConnectorFields point mass', () => {
  it('mass connector has mass and inertias, no side B', () => {
    render(<Harness Comp={ConnectorFields} initial={{ connector_type: 'mass' }} />);
    expect(screen.getByLabelText('Masa [kg]')).toBeTruthy();
    expect(screen.getByLabelText('Ixx [kg·m²]')).toBeTruthy();
    expect(screen.queryByText('Lado B')).toBeNull();
  });
});

describe('dynamicRows', () => {
  it('modal, harmonic and transient summaries', () => {
    const modal = dynamicRows({ modal: { n_rigid: 0, total_mass_kg: 1.2, cumulative_fraction: [0.9, 0.8, 0.8, 0, 0, 0],
      modes: [{ n: 1, f_hz: 104.6, rigid: false }, { n: 2, f_hz: 104.7, rigid: false }] } });
    expect(modal[0][1]).toMatch(/modal · 2 modos/);
    expect(modal[1][1]).toMatch(/104\.6/);
    const h = dynamicRows({ harmonic: { method: 'modal', freqs_hz: [0, 100], damping: { kind: 'modal', zeta: 0.02 },
      peaks: [{ f_hz: 100, max_u_mm: 3 }] } });
    expect(h.map((r) => r[0])).toContain('Pico 1');
    const t = dynamicRows({ transient: { scheme: 'newmark', dt: 1e-3, n_steps: 100, max_u_mm: 2, t_max_u_s: 0.01,
      static_u_mm: 1, dynamic_amplification: 2, max_von_mises_mpa: 5 } });
    expect(t[2][1]).toMatch(/×2/);
  });
});
