// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, within } from '@testing-library/react';
import { CadShellFields, ShellGeometryFields, ShellLoadFields, ShellSupportFields } from './ShellFields';
import { shellRows } from '../Results/ResultsViewer';

vi.mock('axios');
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

describe('Shells (FASE 11.7)', () => {
  beforeEach(() => cleanup());

  it('geometry fields per shape, gauge as a number', () => {
    const setProp = vi.fn();
    const { rerender, container } = render(<ShellGeometryFields props={{ shape: 'beam' }} setProp={setProp} />);
    expect(container.innerHTML).toBe('');
    rerender(<ShellGeometryFields props={{ shape: 'shell_cylinder' }} setProp={setProp} />);
    expect(screen.getByLabelText('R [mm]')).toBeTruthy();
    expect(screen.getByText(/phi0, phi1, y0, y1/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Espesor t [mm]'), { target: { value: '3' } });
    expect(setProp).toHaveBeenCalledWith('thickness_mm', 3);
    rerender(<ShellGeometryFields props={{ shape: 'shell_plate' }} setProp={setProp} />);
    expect(screen.queryByLabelText('R [mm]')).toBeNull();
    expect(screen.getByLabelText('B [mm]')).toBeTruthy();
  });

  it('support kind and edge', () => {
    const setProp = vi.fn();
    render(<ShellSupportFields props={{ bc_type: 'pinned' }} setProp={setProp} shape="shell_cylinder" />);
    const box = screen.getByTestId('shell-support');
    expect(within(box).getByText('Articulado (u, giros libres)')).toBeTruthy();
    fireEvent.mouseDown(within(box).getAllByRole('combobox')[1]);
    fireEvent.click(screen.getByText(/phi0 · generatriz/));
    expect(setProp).toHaveBeenCalledWith('face_set', 'phi0');
  });

  it('point force switch replaces the edge selector', () => {
    const setProp = vi.fn();
    const { rerender } = render(<ShellLoadFields props={{ load_type: 'force' }} setProp={setProp} shape="shell_plate" />);
    expect(screen.getByLabelText('Borde cargado (fuerza total repartida)')).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox'));
    expect(setProp).toHaveBeenCalledWith('at_point', true);
    rerender(<ShellLoadFields props={{ load_type: 'force', at_point: true }} setProp={setProp} shape="shell_plate" />);
    fireEvent.change(screen.getByLabelText('y [mm]'), { target: { value: '250' } });
    expect(setProp).toHaveBeenCalledWith('y', 250);
  });

  it('results rows', () => {
    const rows = shellRows({ thickness_m: 0.003, area_m2: 0.25, mass_kg: 5.9, max_membrane_N_m: 2000,
      max_moment_N: 12, max_rotation_rad: 0.004, points: [{ label: 'P', node: 7, distance_m: 0.001 }] });
    expect(rows.map((r) => r[0])).toEqual(['Lámina MITC3', 'Esfuerzos de lámina', 'Fuerza puntual «P»']);
    expect(rows[0][1]).toContain('espesor 3.00 mm');
    expect(shellRows(undefined)).toEqual([]);
  });
});

describe('CAD shells (FASE 11.7)', () => {
  beforeEach(() => cleanup());

  it('mid-surface switch, faces and measured thickness', () => {
    const setProp = vi.fn();
    const Faces = ({ onChange }) => <button type="button" onClick={() => onChange(['f1'])}>caras</button>;
    const { rerender } = render(<CadShellFields props={{}} setProp={setProp} FaceSelector={Faces} />);
    expect(screen.queryByText('caras')).toBeNull();
    fireEvent.click(screen.getByRole('checkbox'));
    expect(setProp).toHaveBeenCalledWith('shell_face_ids', []);
    rerender(<CadShellFields props={{ shell_face_ids: [] }} setProp={setProp} FaceSelector={Faces} />);
    fireEvent.click(screen.getByText('caras'));
    expect(setProp).toHaveBeenCalledWith('shell_face_ids', ['f1']);
    fireEvent.change(screen.getByLabelText('Espesor t [mm] (vacío = medido)'), { target: { value: '2.5' } });
    expect(setProp).toHaveBeenCalledWith('thickness_mm', 2.5);
  });

  it('CAD support has no edge selector; rows for the mid-surface and the coupling', () => {
    render(<ShellSupportFields props={{}} setProp={vi.fn()} shape="shell_cad" />);
    expect(screen.getByText(/caras laterales/)).toBeTruthy();
    const rows = shellRows({ thickness_m: 0.003, thickness_min_m: 0.0029, thickness_max_m: 0.0031, area_m2: 0.1,
      max_membrane_N_m: 1, max_moment_N: 1, max_rotation_rad: 0, coupling: { solid_nodes: 61, solid_n_elements: 2471 } },
    { midsurface: { faces: [3], measured: true, ray_hits: 1, edges: ['F_1', 'F_2'], cache_hit: true } });
    expect(rows[0][1]).toContain('2.90…3.10 (mediana 3.00) mm');
    expect(rows.map((r) => r[0])).toEqual(['Lámina MITC3', 'Esfuerzos de lámina', 'Superficie media',
      'Acoplamiento lámina–sólido']);
    expect(rows[2][1]).toContain('medido (100 % de rayos)');
  });
});
