// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import ConnectorFields from './ConnectorFields';
import AssemblyReviewDialog, { pairNodes } from './AssemblyReviewDialog';
import { SummaryRows } from '../Results/ResultsViewer';

vi.mock('axios');

describe('FASE 11.4 joints', () => {
  beforeEach(() => { cleanup(); vi.resetAllMocks(); });

  it('spot weld edits diameter and weld points', () => {
    const setProp = vi.fn();
    render(<ConnectorFields props={{ connector_type: 'spot_weld', weld_points: [{ x: 1, y: 2, z: 3 }] }} setProp={setProp} />);
    fireEvent.change(screen.getByLabelText('Diámetro de pepita [mm]'), { target: { value: '5' } });
    expect(setProp).toHaveBeenCalledWith('diameter_mm', 5);
    fireEvent.change(screen.getByLabelText('weld_points 1 y'), { target: { value: '7' } });
    expect(setProp).toHaveBeenCalledWith('weld_points', [{ x: 1, y: 7, z: 3 }]);
    fireEvent.click(screen.getByText('Punto'));
    expect(setProp).toHaveBeenCalledWith('weld_points', [{ x: 1, y: 2, z: 3 }, { x: null, y: null, z: null }]);
  });

  it('seam keeps at least two path points; adhesive and solid bolt fields', () => {
    const setProp = vi.fn();
    const { rerender } = render(<ConnectorFields props={{ connector_type: 'seam_weld',
      path_points: [{ x: 0, y: 0, z: 0 }, { x: 1, y: 0, z: 0 }] }} setProp={setProp} />);
    expect(screen.getByLabelText('quitar punto 1').disabled).toBe(true);
    rerender(<ConnectorFields props={{ connector_type: 'adhesive' }} setProp={setProp} />);
    fireEvent.change(screen.getByLabelText('Espesor [mm]'), { target: { value: '0.2' } });
    expect(setProp).toHaveBeenCalledWith('thickness_mm', 0.2);
    rerender(<ConnectorFields props={{ connector_type: 'solid_bolt' }} setProp={setProp} />);
    expect(screen.getByText(/sección de pretensado \[mm\]/)).toBeTruthy();
  });

  it('review pairs → one tie node and one contact node per friction', () => {
    const pairs = [
      { bodies: [2, 1], face_sets: [['S12'], ['S3']], entity_ids: [['u2'], ['u1']] },
      { bodies: [3, 1], face_sets: [['S20'], ['S4']] },
      { bodies: [3, 2], face_sets: [['S21'], ['S9']] },
    ];
    const out = pairNodes(pairs, { 0: { kind: 'tie' }, 1: { kind: 'contact', mu: '0.2' }, 2: { kind: 'none' } });
    expect(out).toHaveLength(2);
    expect(out[0].properties).toMatchObject({ connector_type: 'tie', pairs: [[['u2'], ['u1']]] });
    expect(out[1].properties).toMatchObject({ connector_type: 'contact', friction: 0.2, pairs: [[['S20'], ['S4']]] });
  });

  it('bolt tab lists the proposals and posts the chosen ones', async () => {
    axios.get.mockResolvedValue({ data: { proposals: [{ label: 'Tornillo M10 1', kind: 'through', hole_diameter_mm: 11,
      grip_mm: 16, solids: [1, 2], preload_kN: 25.98, head_faces: ['a'], exists: false }] } });
    axios.post.mockResolvedValue({ data: { node_ids: ['n1'] } });
    render(<AssemblyReviewDialog open onClose={() => {}} graphId="g1" />);
    await waitFor(() => expect(screen.getAllByTestId('bolt-row')).toHaveLength(1));
    fireEvent.change(screen.getByLabelText('pretensado Tornillo M10 1'), { target: { value: '20' } });
    fireEvent.click(screen.getByText('Crear 1 tornillo'));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    expect(axios.post.mock.calls[0][0]).toBe('/api/design/assembly/g1/bolts');
    expect(axios.post.mock.calls[0][1].proposals[0].preload_kN).toBe(20);
  });

  it('summary rows for welds, adhesive and solid bolt', () => {
    const summary = { connections: { n_bodies: 2, n_constraints: 10,
      welds: [{ kind: 'spot', label: 'P', normal_force_N: 1, shear_force_N: 500, shear_stress_Pa: 2.5e7,
        normal_stress_Pa: 0, diameter_m: 0.005 }],
      adhesives: [{ label: 'cola', area_m2: 4e-4, force_N: [0, 0, -1000], min_normal_stress_Pa: 2.5e6,
        max_normal_stress_Pa: 2.5e6, max_shear_stress_Pa: 0, mean_shear_stress_Pa: 0 }],
      connectors: [{ kind: 'solid_bolt', label: 'M10', axial_force_N: 20000, preload_N: 20000, shear_force_N: 0,
        bending_moment_Nm: 0, max_stress_Pa: 2.5e8 }] } };
    render(<SummaryRows header={{ summary }} />);
    expect(screen.getByText('Punto de soldadura P')).toBeTruthy();
    expect(screen.getByText('Adhesivo cola')).toBeTruthy();
    expect(screen.getByText('Tornillo sólido M10')).toBeTruthy();
  });
});
