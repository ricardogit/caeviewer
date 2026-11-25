// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import ConnectorFields, { RemoteBCFields, RemoteLoadFields } from './ConnectorFields';
import { SummaryRows } from '../Results/ResultsViewer';

describe('assembly fields (ties, connectors, remote conditions)', () => {
  beforeEach(() => cleanup());

  it('tie: automatic by default, explicit faces show master and slave inputs', () => {
    const setProp = vi.fn();
    const { rerender } = render(<ConnectorFields props={{}} setProp={setProp} />);
    expect(screen.getByText(/mortar/)).toBeTruthy();
    expect(screen.queryByLabelText('Caras: esclava')).toBeNull();
    rerender(<ConnectorFields props={{ tie_mode: 'faces' }} setProp={setProp} />);
    fireEvent.change(screen.getByLabelText('Caras: esclava'), { target: { value: 'B_x0, B_y1' } });
    expect(setProp).toHaveBeenCalledWith('slave_face_set', ['B_x0', 'B_y1']);
  });

  it('spring to ground hides side B; bolt edits the preload', () => {
    const setProp = vi.fn();
    const { rerender } = render(<ConnectorFields props={{ connector_type: 'spring', to_ground: true }} setProp={setProp} />);
    expect(screen.queryByLabelText('Caras: lado b')).toBeNull();
    fireEvent.change(screen.getByLabelText('kz'), { target: { value: '50' } });
    expect(setProp).toHaveBeenCalledWith('kz', 50);
    rerender(<ConnectorFields props={{ connector_type: 'bolt' }} setProp={setProp} />);
    expect(screen.getByLabelText('Caras: lado b (tuerca)')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Pretensado'), { target: { value: '12' } });
    expect(setProp).toHaveBeenCalledWith('preload', 12);
  });

  it('contact: friction, search and load steps; faces like the tie', () => {
    const setProp = vi.fn();
    const { rerender } = render(<ConnectorFields props={{ connector_type: 'contact' }} setProp={setProp} />);
    expect(screen.getByText(/Coulomb/)).toBeTruthy();
    expect(screen.queryByLabelText('Tolerancia [mm] (vacío = automática)')).toBeNull();
    fireEvent.change(screen.getByLabelText('Rozamiento μ'), { target: { value: '0.2' } });
    expect(setProp).toHaveBeenCalledWith('friction', 0.2);
    fireEvent.change(screen.getByLabelText('Pasos de carga'), { target: { value: '4' } });
    expect(setProp).toHaveBeenCalledWith('load_steps', 4);
    rerender(<ConnectorFields props={{ connector_type: 'contact', tie_mode: 'faces' }} setProp={setProp} />);
    expect(screen.getByLabelText('Caras: esclava')).toBeTruthy();
  });

  it('remote displacement toggles DOFs; remote load edits the moment', () => {
    const setProp = vi.fn();
    render(<RemoteBCFields props={{ remote_dofs: [0, 4] }} setProp={setProp} />);
    fireEvent.click(screen.getByLabelText('UZ'));
    expect(setProp).toHaveBeenCalledWith('remote_dofs', [0, 2, 4]);
    cleanup();
    render(<RemoteLoadFields props={{}} setProp={setProp} />);
    fireEvent.change(screen.getByLabelText('My [N·m]'), { target: { value: '5' } });
    expect(setProp).toHaveBeenCalledWith('moment_y', 5);
  });

  it('results summary lists ties, reference points and bolts', () => {
    render(<SummaryRows header={{ summary: { connections: {
      n_bodies: 2, n_constraints: 120,
      ties: [{ label: 'tie 1 (1↔2)', n_tied: 16, force_N: [0, 0, 1e4], max_gap_m: 0 }],
      couplings: [{ label: 'Cabeza', displacement_m: [0, 0, -1e-6], rotation_rad: [0, 0, 0] }],
      connectors: [{ label: 'M8', kind: 'bolt', axial_force_N: 1e4, preload_N: 1e4, shear_force_N: 0,
        bending_moment_Nm: 0, max_stress_Pa: 2e8 }],
    } } }} />);
    expect(screen.getByText('2 cuerpos · 120 GDL eliminados')).toBeTruthy();
    expect(screen.getByText('Tie 1: tie 1 (1↔2)')).toBeTruthy();
    expect(screen.getByText('Punto Cabeza')).toBeTruthy();
    expect(screen.getByText(/^N 10000 N \(pretensado 10000\)/)).toBeTruthy();
  });

  it('results summary lists contacts and the contact solution', () => {
    render(<SummaryRows header={{ summary: { connections: {
      n_bodies: 2, n_constraints: 40,
      contacts: [{ label: 'Apoyo', friction: 0.3, n_slave_nodes: 25, n_closed: 20, n_stick: 12, n_slip: 8,
        normal_force_N: 2500, max_pressure_Pa: 1.2e6, contact_area_m2: 2.5e-3, max_open_gap_m: 1e-5, max_slip_m: 2e-6 }],
      contact_solution: { iterations: 9, load_steps: 2, converged: false },
    } } }} />);
    expect(screen.getByText('Contacto 1: Apoyo')).toBeTruthy();
    expect(screen.getByText(/^20\/25 nodos cerrados \(12 adheridos · 8 deslizan, μ 0.3\)/)).toBeTruthy();
    expect(screen.getByText('9 iteraciones en 2 pasos · ⚠ no convergió')).toBeTruthy();
  });
});
