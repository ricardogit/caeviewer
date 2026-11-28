// @vitest-environment jsdom
import React, { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import AnalysisFields, { ec8Spectrum, NAVMAT } from './AnalysisFields';
import ConnectorFields from './ConnectorFields';
import { DynamicCharts, dynamicRows } from '../Results/DynamicTools';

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

describe('base excitation, response spectrum and random vibration', () => {
  it('EC8 type 1 spectrum: plateau a_g·S·2.5 and the T_C / T decay', () => {
    const t = ec8Spectrum(0.2, 'B', 5);
    expect(t[0]).toEqual([0, 0.24]);
    expect(t.find((r) => r[0] === 0.5)[1]).toBeCloseTo(0.6, 6);
    expect(t.find((r) => r[0] === 4)[1]).toBeCloseTo(0.6 * 0.5 * 2 / 16, 6);
    expect(ec8Spectrum(0.2, 'B', 10)[1][1]).toBeCloseTo(0.6 * Math.sqrt(10 / 15), 4);
  });

  it('spectrum: base direction, table, EC8 fill, combination', () => {
    let last = {};
    render(<Harness initial={{ analysis_type: 'spectrum' }} onProps={(p) => { last = p; }} />);
    fireEvent.click(screen.getByText('Rellenar EC8 tipo 1'));
    expect(last.spectrum_table.length).toBeGreaterThan(8);
    expect(last.spectrum_abscissa).toBe('period');
    fireEvent.change(screen.getByLabelText('Espectro: abscisa, Sa'), { target: { value: ['0, 0.3', '0.5, 0.75'].join(String.fromCharCode(10)) } });
    expect(last.spectrum_table).toEqual([[0, 0.3], [0.5, 0.75]]);
    fireEvent.change(screen.getByLabelText('Espectro: abscisa, Sa'), { target: { value: '0, x' } });
    expect(screen.getByText(/Una línea por punto/)).toBeTruthy();
    expect(last.spectrum_table).toEqual([[0, 0.3], [0.5, 0.75]]);
    fireEvent.click(screen.getByLabelText('Corrección de masa omitida'));
    expect(last.missing_mass).toBe(true);
    expect(screen.getByLabelText('ζ [%]').value).toBe('5');
  });

  it('random: NAVMAT preset; harmonic base excitation switch', () => {
    let last = {};
    render(<Harness initial={{ analysis_type: 'random' }} onProps={(p) => { last = p; }} />);
    fireEvent.click(screen.getByText('NAVMAT P-9492'));
    expect(last.psd_table).toEqual(NAVMAT);
    cleanup();
    render(<Harness initial={{ analysis_type: 'harmonic' }} onProps={(p) => { last = p; }} />);
    expect(screen.queryByLabelText('Dirección de la base')).toBeNull();
    fireEvent.click(screen.getByLabelText('Excitación de base'));
    expect(last.base_excitation).toBe(true);
    expect(screen.getByLabelText('Amplitud de la aceleración')).toBeTruthy();
  });

  it('result rows and charts', () => {
    const sp = { combination: 'cqc', damping: { zeta: 0.05 }, direction: [0, 1, 0], mass_fraction_sum: 0.92,
      missing_mass: { applied: true, mass_fraction: 0.08 }, zpa_m_s2: 2.94, base_shear_N: 5500, max_u_mm: 0.014,
      max_von_mises_mpa: 3.1, modes: [{ n: 1, f_hz: 80, period_s: 0.0125, sa_g: 0.4, mass_fraction: 0.61,
        base_shear_N: 4000, max_u_mm: 0.013 }] };
    const rows = dynamicRows({ spectrum: sp });
    expect(rows[0][1]).toContain('CQC');
    expect(rows[2][1]).toContain('masa omitida 8 %');
    expect(rows[3][1]).toContain('5.5 kN');
    const rr = dynamicRows({ random: { modes: [{ n: 1 }], psd_hz: [20, 2000], input_rms_g: 6.06, direction: [0, 1, 0],
      max_u_rms_mm: 0.05, max_von_mises_rms_mpa: 2, base_force_rms_N: 1000,
      probes: [{ accel_rms_g: 10, u_rms_total_mm: 0.05, u_nu0_hz: 84 }] } });
    expect(rr[2][1]).toContain('3σ 0.15 mm');
    expect(rr[5][1]).toContain('ν₀⁺ 84 Hz');
    render(<DynamicCharts summary={{ spectrum: sp }} />);
    expect(screen.getByText(/combinación CQC/)).toBeTruthy();
  });
});
