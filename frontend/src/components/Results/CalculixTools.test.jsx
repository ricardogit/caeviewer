// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import CalculixButton, { calculixRows, modflowRows, foamRows, telemacRows, dflowfmRows, solverFor, solversFor } from './CalculixTools';
import useResultsStore from '../../stores/resultsStore';

vi.mock('axios');

describe('CalculiX contrast (FASE 11.11)', () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('summary rows for static and modal contrasts', () => {
    expect(calculixRows({})).toEqual([]);
    const st = calculixRows({ calculix: { version: '2.24', wall_s: 0.84, deck_lines: 1180, warnings: [] },
      contrast: { kind: 'static', rel_du: 8.4e-7, rel_peak_vm: -3.4e-6, rel_vm_top1pct: 6.4e-6 } });
    expect(st[0]).toEqual(['Solver externo', 'CalculiX 2.24 · 0.840 s · mazo 1180 líneas']);
    expect(st[1][1]).toContain('|Δu| máx 0.0000840 %');
    const mo = calculixRows({ calculix: { version: '2.24', wall_s: 1, deck_lines: 9 },
      contrast: { kind: 'modal', modes: [{}, {}], max_rel_f: 6.2e-6, min_mac: 0.9999955 } });
    expect(mo[1][1]).toMatch(/^2 modos · Δf máx 0.000620 % · MAC mín. 0.99999[56]$/);
    const bk = calculixRows({ calculix: { version: '2.24', wall_s: 1, deck_lines: 9 },
      contrast: { kind: 'buckling', modes: [{}], max_rel_f: 4e-7, min_mac: 1 } });
    expect(bk[1][1]).toBe('1 modos de pandeo · Δλ máx 0.0000400 % · MAC mín. 1.000000');
    const ca = calculixRows({ code_aster: { version: '18.1.11', wall_s: 4.2, deck_lines: 14, warnings: [] },
      contrast: { kind: 'static', rel_du: 1.7e-10, rel_peak_vm: 2e-10, rel_vm_top1pct: 3e-10 } });
    expect(ca[0]).toEqual(['Solver externo', 'Code_Aster 18.1.11 · 4.20 s · fichero de comandos 14 líneas']);
    expect(ca[1][0]).toBe('Contraste con el kernel');
  });

  it('structural runs offer CalculiX and Code_Aster; the Code_Aster run opens against the kernel run', async () => {
    const open = vi.fn();
    const setAgainst = vi.fn();
    useResultsStore.setState({ open, setAgainst, listRuns: vi.fn() });
    expect(solversFor({ physics: ['structural'] })).toEqual(['calculix', 'code_aster']);
    axios.post.mockResolvedValue({ data: { run_id: 'a1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    const { rerender } = render(<CalculixButton run={{ run_id: 'k1', status: 'done', purpose: 'run' }} />);
    expect(screen.getByTestId('ccx-btn-code_aster').textContent).toBe('Contrastar con Code_Aster');
    fireEvent.click(screen.getByTestId('ccx-btn-code_aster'));
    await waitFor(() => expect(setAgainst).toHaveBeenCalledWith('k1'));
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/k1/code_aster');
    expect(open).toHaveBeenCalledWith('a1');
    rerender(<CalculixButton run={{ run_id: 'a1', status: 'done', purpose: 'aster', parent_run_id: 'k1' }} />);
    fireEvent.click(screen.getByTestId('ccx-compare'));
    expect(setAgainst).toHaveBeenLastCalledWith('k1');
  });

  it('thermal and non-linear runs: CalculiX only, rows of the procedure / ΔT / εp, no u comparison when thermal only', async () => {
    expect(solversFor({ physics: ['structural', 'thermal'] })).toEqual(['calculix']);
    expect(solversFor({ physics: ['structural'], material_type: 'elastoplastic_vonmises' })).toEqual(['calculix']);
    expect(solversFor({ physics: ['structural'], material_type: 'linear_elastic_orthotropic' })).toEqual(['calculix']);
    const rows = calculixRows({ calculix: { version: '2.24', wall_s: 1.2, deck_lines: 900, warnings: [],
      procedure: 'plasticidad J2 (*PLASTIC)', notes: ['Endurecimiento de Voce muestreado en 151 puntos'] },
    contrast: { kind: 'plastic', rel_du: 2.4e-6, rel_peak_vm: -2e-6, rel_vm_top1pct: 3e-6, max_ep_kernel: 8.5e-5,
      max_ep_ccx: 8.5e-5, rel_dep: 8e-6 } });
    expect(rows.map((r) => r[0])).toEqual(['Solver externo', 'Procedimiento', 'Nota', 'Contraste con el kernel',
      'Deformación plástica']);
    const th = calculixRows({ calculix: { version: '2.24', wall_s: 1, deck_lines: 10, procedure: 'conducción' },
      contrast: { kind: 'thermal', max_abs_dT: 0.004, rel_dT: 7e-6, T_range_kernel: 550, rel_peak_q: -7.6e-6 } });
    expect(th[2][0]).toBe('Contraste térmico');
    expect(th[2][1]).toContain('% del rango 550 °C');
    const open = vi.fn();
    const setAgainst = vi.fn();
    useResultsStore.setState({ open, setAgainst, listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 't1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    const { rerender } = render(<CalculixButton run={{ run_id: 'k9', status: 'done', purpose: 'run', physics: ['thermal'] }} />);
    expect(screen.queryByTestId('ccx-btn-code_aster')).toBeNull();
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(open).toHaveBeenCalledWith('t1'));
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/k9/calculix');
    expect(setAgainst).not.toHaveBeenCalled();
    rerender(<CalculixButton run={{ run_id: 't1', status: 'done', purpose: 'ccx', parent_run_id: 'k9', physics: ['thermal'] }} />);
    expect(screen.queryByTestId('ccx-compare')).toBeNull();
  });

  it('only on finished normal runs; a CalculiX run offers the comparison with its kernel run', () => {
    const setAgainst = vi.fn();
    useResultsStore.setState({ setAgainst });
    const { rerender } = render(<CalculixButton run={{ run_id: 'r', status: 'running', purpose: 'run' }} />);
    expect(screen.queryByTestId('ccx-btn')).toBeNull();
    rerender(<CalculixButton run={{ run_id: 'r', status: 'done', purpose: 'adaptive' }} />);
    expect(screen.queryByTestId('ccx-btn')).toBeNull();
    rerender(<CalculixButton run={{ run_id: 'c', status: 'done', purpose: 'ccx', parent_run_id: 'k' }} />);
    fireEvent.click(screen.getByTestId('ccx-compare'));
    expect(setAgainst).toHaveBeenCalledWith('k');
  });

  it('launches the contrast, waits for the ccx run and opens it against the kernel run', async () => {
    const open = vi.fn();
    const setAgainst = vi.fn();
    const listRuns = vi.fn();
    useResultsStore.setState({ open, setAgainst, listRuns });
    axios.post.mockResolvedValue({ data: { run_id: 'c1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 'k1', status: 'done', purpose: 'run' }} />);
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(setAgainst).toHaveBeenCalledWith('k1'));
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/k1/calculix');
    expect(open).toHaveBeenCalledWith('c1');
  });

  it('shows the error of a refused model', async () => {
    useResultsStore.setState({ open: vi.fn(), setAgainst: vi.fn(), listRuns: vi.fn() });
    axios.post.mockRejectedValue({ response: { data: { error: 'CalculiX no reproduce este modelo: tornillos' } } });
    render(<CalculixButton run={{ run_id: 'k1', status: 'done', purpose: 'run' }} />);
    fireEvent.click(screen.getByTestId('ccx-btn'));
    expect(await screen.findByText('CalculiX: error')).toBeTruthy();
  });

  it('MODFLOW 6: rows, solver choice by physics, the Darcy run launches /modflow without a node-by-node comparison', async () => {
    const rows = modflowRows({ modflow: { version: '6.8.1', wall_s: 0.8, cells: 688, grid: [43, 4, 4],
      scheme: 'steady', budget_discrepancy_pct: 0 },
    contrast: { kind: 'darcy', max_abs_dh_m: 0.0157, rel_max: 4.3e-3, rel_rms: 1.3e-3, head_range_m: 3.662,
      excluded_near_wells: 12, probes: [{ label: 'P1', head_kernel_m: 10.0357, head_mf6_m: 10.0305 }] } });
    expect(rows[0][1]).toBe('MODFLOW 6 6.8.1 · 0.800 s · 688 celdas (43 × 4 × 4) · steady · balance 0.0 %');
    expect(rows[1][1]).toContain('0.430 % del rango 3.66 m');
    expect(rows[2][0]).toBe('Piezómetro P1');
    expect(rows[2][1]).toMatch(/^h 10\.036 \(kernel\) \/ 10\.03[01] m \(MODFLOW\)$/);
    const dv = modflowRows({ modflow: { version: '6.8.1', wall_s: 1.2, cells: 3848, grid: [1924, 2], scheme: 'steady',
      discretization: 'DISV' }, contrast: { kind: 'darcy', max_abs_dh_m: 0.001, rel_max: 1e-3, rel_rms: 2e-4,
      head_range_m: 0.31 } });
    expect(dv[0][1]).toContain('3848 celdas (DISV: 1924 en planta × 2 capas)');
    expect(dv[1]).toEqual(['Rejilla', expect.stringContaining('Voronoi')]);
    expect(solverFor({ physics: ['darcy'] })).toBe('modflow');
    expect(solverFor({ physics: ['structural'] })).toBe('calculix');
    expect(solverFor({ physics: ['thermal'] })).toBe('calculix');
    expect(solverFor({ physics: ['piezoelectric'] })).toBeNull();
    const open = vi.fn();
    const setAgainst = vi.fn();
    useResultsStore.setState({ open, setAgainst, listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'm1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    const { rerender } = render(<CalculixButton run={{ run_id: 'k2', status: 'done', purpose: 'run', physics: ['darcy'] }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con MODFLOW 6');
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(open).toHaveBeenCalledWith('m1'));
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/k2/modflow');
    expect(setAgainst).not.toHaveBeenCalled();
    rerender(<CalculixButton run={{ run_id: 'm1', status: 'done', purpose: 'mf6', parent_run_id: 'k2' }} />);
    expect(screen.queryByTestId('ccx-compare')).toBeNull();
  });

  it('OpenFOAM: rows per species, transport runs launch /openfoam, the foam run shows no button', async () => {
    const rows = foamRows({ openfoam: { version: '2406', solver: 'scalarTransportFoam', wall_s: 13.3, cells: 806,
      scheme: 'backward', dt: 0.5, cases: [{ steady_iterations: null }] },
    contrast: { kind: 'transport', species: [{ species: 'Trazador', unit: 'mg/L', max_abs_dc: 0.002, rel_max: 0.002,
      rel_rms: 6.2e-4, rel_mass: -1.8e-5, excluded_near_sources: 0,
      probes: [{ label: 'x300', c_kernel: 0.94021, c_foam: 0.94153, max_abs_dc_curve: 0.0015 }] }] } });
    expect(rows[0][1]).toBe('OpenFOAM 2406 scalarTransportFoam · 13.3 s · 806 celdas · backward Δt 0.500 s');
    expect(rows[1][0]).toBe('Contraste Trazador');
    expect(rows[1][1]).toContain('0.200 % del rango');
    expect(rows[2][0]).toBe('Sonda x300');
    expect(rows[2][1]).toMatch(/^c 0\.9402[01] \(kernel\) \/ 0\.9415[23] \(OpenFOAM\)/);
    expect(foamRows({ modflow: {} })).toEqual([]);
    expect(solverFor({ physics: ['transport'] })).toBe('openfoam');
    const open = vi.fn();
    const setAgainst = vi.fn();
    useResultsStore.setState({ open, setAgainst, listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'f1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    const { rerender } = render(<CalculixButton run={{ run_id: 't1', status: 'done', purpose: 'run', physics: ['transport'] }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con OpenFOAM');
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(open).toHaveBeenCalledWith('f1'));
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/t1/openfoam');
    expect(setAgainst).not.toHaveBeenCalled();
    rerender(<CalculixButton run={{ run_id: 'f1', status: 'done', purpose: 'foam', parent_run_id: 't1' }} />);
    expect(screen.queryByTestId('ccx-btn')).toBeNull();
  });

  it('OpenFOAM flow: only laminar Navier–Stokes runs get the button; velocity / pressure / flow / force rows', async () => {
    expect(solversFor({ physics: ['fluid'], flow_model: 'navier_stokes' })).toEqual(['openfoam_flow']);
    expect(solversFor({ physics: ['fluid'], flow_model: 'stokes' })).toEqual([]);
    expect(solversFor({ physics: ['fluid'], flow_model: 'rans' })).toEqual([]);
    const rows = foamRows({ openfoam: { version: '2406', solver: 'simpleFoam', wall_s: 21.4, cells: 61440,
      scheme: 'steadyState', steady_iterations: 412, steady_converged: true },
    contrast: { kind: 'flow', max_abs_dv_m_s: 1e-4, rel_dv: 0.004, max_v_kernel_m_s: 0.3, max_v_foam_m_s: 0.2995,
      rel_rms_dv: 0.001, max_abs_dp_pa: 0.02, rel_dp: 0.003, p_range_kernel_pa: 6.6, rel_rms_dp: 8e-4, enclosed: false,
      flows: [{ face_set: 'outlet', label: 'salida', q_kernel_m3_s: 2.4e-3, q_foam_m3_s: 2.4e-3, rel_dq: 1e-5 }],
      forces: [{ face_set: 'cylinder', label: 'cilindro', force_kernel_N: [0.1, 0.003, 0],
        force_foam_N: [0.1005, 0.003, 0], rel_df: 0.005 }] } });
    expect(rows[0][1]).toContain('simpleFoam');
    expect(rows.map((r) => r[0])).toEqual(['Solver externo', 'Convergencia SIMPLE', 'Contraste de velocidad',
      'Contraste de presión', 'Caudal salida', 'Fuerza cilindro']);
    expect(rows[2][1]).toContain('0.400 % de |v| máx');
    expect(rows[5][1]).toContain('|ΔF| 0.500 %');
    const open = vi.fn();
    const setAgainst = vi.fn();
    useResultsStore.setState({ open, setAgainst, listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'ff1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 'n1', status: 'done', purpose: 'run', physics: ['fluid'],
      flow_model: 'navier_stokes' }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con OpenFOAM');
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(open).toHaveBeenCalledWith('ff1'));
    expect(axios.post).toHaveBeenCalledWith('/api/design/solver/n1/openfoam');
    expect(setAgainst).not.toHaveBeenCalled();
  });

  it('MODFLOW 6 GWT: aquifer transport runs launch /modflow, rows per species and inlet', async () => {
    expect(solverFor({ physics: ['transport'], porous_transport: true })).toBe('gwt');
    expect(solverFor({ physics: ['transport'], porous_transport: false })).toBe('openfoam');
    const rows = modflowRows({ modflow: { version: '6.8.1', model: 'gwt', wall_s: 2.1, cells: 688, grid: [43, 4, 4],
      scheme: 'backward Euler', dt: 3600, advection: 'TVD', inlet: 'inflow', budget_discrepancy_pct: 0 },
    contrast: { kind: 'transport', species: [{ species: 'Nitrato', unit: 'mg/L', max_abs_dc: 0.4, rel_max: 0.04,
      rel_rms: 0.01, rel_mass: -0.02, excluded_near_points: 3,
      probes: [{ label: 'P1', c_kernel: 1.2345, c_mf6: 1.2222, max_abs_dc_curve: 0.05 }] }] } });
    expect(rows[0][1]).toContain('MODFLOW 6 6.8.1 GWT');
    expect(rows[0][1]).toContain('Δt 3.60e+3 s · advección TVD');
    expect(rows[1][0]).toBe('Entrada de concentración');
    expect(rows[1][1]).toMatch(/condición de flujo/);
    expect(rows[2][0]).toBe('Contraste Nitrato');
    expect(rows[2][1]).toContain('4.00 % del rango');
    expect(rows[2][1]).toContain('3 celdas junto a fuentes excluidas');
    expect(rows[3][1]).toMatch(/^c 1\.2345 \(kernel\) \/ 1\.2222 \(MODFLOW\)/);
    useResultsStore.setState({ open: vi.fn(), setAgainst: vi.fn(), listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'g1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 't2', status: 'done', purpose: 'run', physics: ['transport'], porous_transport: true }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con MODFLOW 6 GWT');
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/solver/t2/modflow'));
  });

  it('TELEMAC-2D: shallow-water runs launch /telemac (2-D only), rows for η, |u|, volume, species, probes', async () => {
    expect(solverFor({ physics: ['shallow_water'], sw_layers: 1 })).toBe('telemac');
    expect(solverFor({ physics: ['shallow_water'], sw_layers: 6 })).toBe('telemac3d');
    expect(telemacRows({ modflow: {} })).toEqual([]);
    const rows = telemacRows({ telemac: { version: '9.1', wall_s: 12.3, nodes: 300, n_steps: 720, dt_s: 30,
      waqtel: true, volume_error: 1e-15, notes: ['Viscosidad turbulenta: mínimo 1e-6'] },
    contrast: { kind: 'shallow_water', n_times: 13,
      eta: { max_abs_m: 0.01, rel_max: 0.005, rel_rms: 0.001, scale_m: 2, scale_kind: 'range' },
      speed: { max_abs_m_s: 0.02, rel_max: 0.04, rel_rms: 0.01, scale_m_s: 0.5 },
      volume_kernel_final_m3: 1.234e9, volume_telemac_final_m3: 1.235e9, wet_mismatch_nodes_final: 2,
      species: [{ species: 'Salinidad', unit: 'psu', max_abs_dc: 0.3, rel_max: 0.01, rel_rms: 0.002, rel_mass: 1e-4 }],
      probes: [{ label: 'P', eta_range_kernel_m: 1.9, eta_range_telemac_m: 1.91, max_abs_deta_m: 0.01,
        max_speed_kernel_m_s: 0.3, max_speed_telemac_m_s: 0.31 }] } });
    expect(rows[0][1]).toContain('TELEMAC-2D 9.1');
    expect(rows[0][1]).toContain('WAQTEL');
    expect(rows[1][0]).toBe('Nota TELEMAC');
    expect(rows[2][0]).toBe('Contraste η');
    expect(rows[2][1]).toContain('0.500 % del rango 2.00 m');
    expect(rows[3][1]).toContain('4.00 % de la velocidad máxima');
    expect(rows[4][1]).toContain('2 nodos mojados en uno solo');
    expect(rows[5][0]).toBe('Contraste Salinidad');
    expect(rows[6][0]).toBe('Sonda P');
    useResultsStore.setState({ open: vi.fn(), setAgainst: vi.fn(), listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'w1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 's2', status: 'done', purpose: 'run', physics: ['shallow_water'], sw_layers: 1 }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con TELEMAC-2D');
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/solver/s2/telemac'));
    cleanup();
    const { container } = render(<CalculixButton run={{ run_id: 's3', status: 'done', purpose: 'telemac', physics: ['shallow_water'] }} />);
    expect(container.textContent).toBe('');
  });

  it('TELEMAC-3D: σ-layer runs launch /telemac, rows per layer field and probe profile', async () => {
    const rows = telemacRows({ telemac: { version: '9.1', wall_s: 40, nodes: 221, planes: 7, layers: 6, three_d: true,
      n_steps: 1000, dt_s: 10.8, notes: [] },
    contrast: { kind: 'shallow_water', n_times: 7,
      eta: { max_abs_m: 0.01, rel_max: 0.005, rel_rms: 0.001, scale_m: 2, scale_kind: 'range' },
      volume_kernel_final_m3: 1e9, volume_telemac_final_m3: 1e9,
      layers: [{ key: 'T_b', label: 'Temperatura (fondo)', unit: '°C', max_abs: 0.4, rel_max: 0.1, rel_rms: 0.02, scale: 4 }],
      profiles: [{ label: 'E', t: 10800, T: { max_abs: 0.2 }, u: { max_abs: 0.01 } }] } });
    expect(rows[0][1]).toContain('TELEMAC-3D 9.1');
    expect(rows[0][1]).toContain('× 7 planos σ (6 capas)');
    expect(rows.find((r) => r[0] === 'Capa: Temperatura (fondo)')[1]).toContain('10.0 % de 4.00 °C');
    expect(rows.find((r) => r[0] === 'Perfil E')[1]).toBe('u máx |Δ| 0.0100 · T máx |Δ| 0.200');
    useResultsStore.setState({ open: vi.fn(), setAgainst: vi.fn(), listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'w3' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 's4', status: 'done', purpose: 'run', physics: ['shallow_water'], sw_layers: 6 }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con TELEMAC-3D');
    fireEvent.click(screen.getByTestId('ccx-btn'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/solver/s4/telemac'));
  });

  it('D-Flow FM: 2-D shallow water offers a second button (/dflowfm), rows for η, cell masses and notes', async () => {
    expect(solversFor({ physics: ['shallow_water'], sw_layers: 1 })).toEqual(['telemac', 'dflowfm']);
    expect(solversFor({ physics: ['shallow_water'], sw_layers: 6 })).toEqual(['telemac3d', 'dflowfm']);
    expect(solversFor({ physics: ['thermal', 'piezoelectric'] })).toEqual([]);
    expect(dflowfmRows({ telemac: {} })).toEqual([]);
    const rows = dflowfmRows({ dflowfm: { version: '1.2.200', wall_s: 8.5, elements: 420, n_steps: 1300, dt_mean_s: 33.2,
      dt_max_s: 60, warnings: 1, notes: ['Coriolis con una latitud'],
      water_balance: { boundary_in_m3: 1.86e6, boundary_out_m3: 1.17e6, storage_m3: 6.9e5, volume_error_m3: 1.2e-7 } },
    contrast: { kind: 'shallow_water', n_times: 13,
      eta: { max_abs_m: 0.02, rel_max: 0.01, rel_rms: 0.004, scale_m: 2, scale_kind: 'range' },
      speed: { max_abs_m_s: 0.03, rel_max: 0.05, rel_rms: 0.01, scale_m_s: 0.6 },
      volume_kernel_final_m3: 1.5e8, volume_dflowfm_final_m3: 1.51e8,
      species: [{ species: 'Sal', unit: 'psu', max_abs_dc: 1, rel_max: 0.1, rel_rms: 0.02, range: 10,
        mass_kernel_cells: 2e9, mass_dflowfm_cells: 2.02e9, rel_mass_cells: 0.01 }],
      probes: [{ label: 'P', eta_range_kernel_m: 1.9, eta_range_dflowfm_m: 1.88, max_abs_deta_m: 0.01,
        max_speed_kernel_m_s: 0.3, max_speed_dflowfm_m_s: 0.29 }] } });
    expect(rows[0][1]).toBe('D-Flow FM 1.2.200 · 8.50 s · 420 celdas · 1300 pasos (Δt medio 33.2 s, máx. 60.0 s) · 1 aviso(s)');
    expect(rows[1][1]).toBe('entra 1.860e+6 · sale 1.170e+6 m³ por los contornos · almacenado 6.900e+5 m³ · error 1.2e-7 m³');
    expect(rows[2]).toEqual(['Nota D-Flow FM', 'Coriolis con una latitud']);
    expect(rows.find((r) => r[0] === 'Volumen final')[1]).toContain('1.51000e+8 m³ (D-Flow FM)');
    expect(rows.find((r) => r[0] === 'Sonda P')[1]).toContain('1.88 m (D-Flow FM)');
    expect(rows.find((r) => r[0] === 'Masa de Sal (celdas)')[1]).toContain('1.00 %');
    useResultsStore.setState({ open: vi.fn(), setAgainst: vi.fn(), listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'd1' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 's5', status: 'done', purpose: 'run', physics: ['shallow_water'], sw_layers: 1 }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con TELEMAC-2D');
    expect(screen.getByTestId('ccx-btn-dflowfm').textContent).toBe('Contrastar con D-Flow FM');
    fireEvent.click(screen.getByTestId('ccx-btn-dflowfm'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/solver/s5/dflowfm'));
    cleanup();
    const { container } = render(<CalculixButton run={{ run_id: 's6', status: 'done', purpose: 'dflowfm', physics: ['shallow_water'] }} />);
    expect(container.textContent).toBe('');
  });

  it('D-Flow FM σ layers: second button on stratified runs, layer / profile / content rows', async () => {
    const rows = dflowfmRows({ dflowfm: { version: '1.2.184', wall_s: 4, elements: 381, three_d: true, layers: 6,
      closure: 'k_epsilon', n_steps: 300, dt_mean_s: 36, dt_max_s: 60, notes: [],
      budget: { volume_m3: [1, 2], S: [3.5e10, 3.4e10] } },
    contrast: { kind: 'shallow_water', n_times: 7,
      eta: { max_abs_m: 0.01, rel_max: 0.005, rel_rms: 0.001, scale_m: 2, scale_kind: 'range' },
      volume_kernel_final_m3: 1e8, volume_dflowfm_final_m3: 1e8,
      layers: [{ key: 'T_b', label: 'Temperatura (fondo)', unit: '°C', max_abs: 0.4, rel_max: 0.1, rel_rms: 0.02, scale: 4 }],
      profiles: [{ label: 'E', u: { max_abs: 0.01 }, S: { max_abs: 0.06 } }],
      contents: [{ key: 'c0', name: 'E. coli', kind: 'final', kernel: 1e9, dflowfm: 1.02e9, rel: 0.02 }] } });
    expect(rows.find((r) => r[0] === 'Contenido: E. coli')[1]).toBe('masa final 1.000e+9 (kernel) / 1.020e+9 (D-Flow FM) · 2.00 %');
    expect(rows[0][1]).toContain('381 celdas × 6 capas σ (k-ε)');
    expect(rows.find((r) => r[0] === 'Contenido de sal (Σ V S) (D-Flow FM)')[1]).toContain('3.50000e+10 → 3.40000e+10');
    expect(rows.find((r) => r[0] === 'Capa: Temperatura (fondo)')[1]).toContain('10.0 % de 4.00 °C');
    expect(rows.find((r) => r[0] === 'Perfil E')[1]).toBe('u máx |Δ| 0.0100 · S máx |Δ| 0.0600');
    useResultsStore.setState({ open: vi.fn(), setAgainst: vi.fn(), listRuns: vi.fn() });
    axios.post.mockResolvedValue({ data: { run_id: 'd3' } });
    axios.get.mockResolvedValue({ data: { status: 'done' } });
    render(<CalculixButton run={{ run_id: 's7', status: 'done', purpose: 'run', physics: ['shallow_water'], sw_layers: 6 }} />);
    expect(screen.getByTestId('ccx-btn').textContent).toBe('Contrastar con TELEMAC-3D');
    fireEvent.click(screen.getByTestId('ccx-btn-dflowfm'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/solver/s7/dflowfm'));
  });
});
