// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import MorphFields, { FFDFields } from './MorphFields';
import { morphConstraintRow } from '../Results/ResultsViewer';

describe('FASE 11.5 extended morphing', () => {
  beforeEach(() => { cleanup(); });

  it('FFD box: box corners, degree and control points', () => {
    const set = vi.fn();
    render(<FFDFields m={{ kind: 'ffd', ffd_points: [{ i: 1, j: 1, k: 1, dx: 0, dy: 0, dz: 1 }] }} set={set} />);
    fireEvent.change(screen.getByLabelText('caja x0'), { target: { value: '200' } });
    expect(set).toHaveBeenCalledWith('box_x0', 200);
    fireEvent.change(screen.getByLabelText('punto 1 dz'), { target: { value: '0.5' } });
    expect(set).toHaveBeenCalledWith('ffd_points', [{ i: 1, j: 1, k: 1, dx: 0, dy: 0, dz: 0.5 }]);
    fireEvent.click(screen.getByText('Punto de control'));
    expect(set.mock.calls.at(-1)[1]).toHaveLength(2);
    fireEvent.click(screen.getByLabelText('quitar punto de control 1'));
    expect(set).toHaveBeenLastCalledWith('ffd_points', []);
  });

  it('curve parameter shows its points and radius; ffd hides the face picker', () => {
    const setProp = vi.fn();
    const { rerender } = render(<MorphFields setProp={setProp} props={{ morphs: [{ label: 'n', kind: 'curve',
      curve_points: [{ x: 0, y: 0, z: 0 }, { x: 1, y: 0, z: 0 }] }] }} />);
    expect(screen.getByTestId('points-curve_points')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Radio 1'), { target: { value: '10' } });
    expect(setProp.mock.calls.at(-1)[1][0].radius_mm).toBe(10);
    expect(screen.getByLabelText('Caras que se mueven')).toBeTruthy();
    rerender(<MorphFields setProp={setProp} props={{ morphs: [{ label: 'b', kind: 'ffd' }] }} />);
    expect(screen.getByTestId('ffd-fields')).toBeTruthy();
    expect(screen.queryByLabelText('Caras que se mueven')).toBeNull();
  });

  it('constraints and clearances are written on the GEOMETRY node', () => {
    const setProp = vi.fn();
    const { rerender } = render(<MorphFields setProp={setProp} props={{ morphs: [{ label: 'p1', kind: 'normal' }] }} />);
    fireEvent.click(screen.getByText('Añadir restricción'));
    expect(setProp).toHaveBeenCalledWith('morph_constraints', [{ label: 'r1', kind: 'hole' }]);
    fireEvent.click(screen.getByLabelText('conservar holguras'));
    expect(setProp).toHaveBeenCalledWith('morph_keep_clearances', true);
    rerender(<MorphFields setProp={setProp} props={{ morphs: [{ label: 'p1', kind: 'normal' }],
      morph_constraints: [{ label: 'r1', kind: 'hole', face_set: ['hole'] }], morph_keep_clearances: true }} />);
    fireEvent.click(screen.getByLabelText('quitar restricción 1'));
    expect(setProp).toHaveBeenLastCalledWith('morph_constraints', null);
    expect(screen.getByLabelText('Distancia de contacto [mm] (vacía = automática)')).toBeTruthy();
  });

  it('results rows report the measured deviation of each constraint', () => {
    expect(morphConstraintRow({ kind: 'hole', label: 'r1', radius_m: 0.02, radius_after_m: 0.02,
      max_radius_change_m: 5e-13 })[0]).toBe('Agujero r1');
    expect(morphConstraintRow({ kind: 'clearance', label: 'holguras', max_gap_change_m: 1e-17 }))
      .toEqual(['Holguras', expect.stringContaining('cambio de holgura')]);
    expect(morphConstraintRow({ kind: 'flat', label: 'cara', flatness_m: 1e-9, flatness_before_m: 0 })[1])
      .toContain('desviación del plano');
  });
});
