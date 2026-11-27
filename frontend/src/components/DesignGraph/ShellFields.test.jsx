// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, within } from '@testing-library/react';
import { ShellGeometryFields, ShellLoadFields, ShellSupportFields } from './ShellFields';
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
