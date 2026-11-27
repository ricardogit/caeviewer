// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, within } from '@testing-library/react';
import axios from 'axios';
import { CATALOG, FrameGeometryFields, FrameLoadFields, FrameSupportFields, frameRows } from './FrameFields';

vi.mock('axios');
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const portal = {
  shape: 'frame',
  frame_nodes: [{ id: 'A', x: 0, y: 0, z: 0 }, { id: 'B', x: 0, y: 0, z: 3000 }, { id: 'C', x: 4000, y: 0, z: 3000 }],
  frame_sections: [{ id: 'S1', type: 'catalog', name: 'IPE200' }],
  frame_members: [{ id: 'B1', a: 'A', b: 'B', section: 'S1' }, { id: 'B2', a: 'B', b: 'C', section: 'S1', end_b: 'hinge' }],
};

describe('Frames (FASE 11.9)', () => {
  beforeEach(() => { cleanup(); vi.clearAllMocks(); });

  it('catalog has the rolled profiles once each', () => {
    expect(CATALOG).toContain('IPE200');
    expect(CATALOG).toContain('HEB300');
    expect(new Set(CATALOG).size).toBe(CATALOG.length);
    expect(CATALOG.filter((n) => n.startsWith('HEA'))).toHaveLength(11);
  });

  it('only for frame studies; sketch, nodes and members editable', () => {
    const setProp = vi.fn();
    const { rerender, container } = render(<FrameGeometryFields props={{ shape: 'beam' }} setProp={setProp} />);
    expect(container.innerHTML).toBe('');
    rerender(<FrameGeometryFields props={portal} setProp={setProp} graphId="g1" />);
    const svg = screen.getByTestId('frame-sketch');
    expect(svg.querySelectorAll('line')).toHaveLength(2);
    expect(svg.querySelectorAll('circle').length).toBe(3 + 1);          // nodes + one hinge mark
    fireEvent.click(screen.getByText('+ Nudo'));
    expect(setProp).toHaveBeenCalledWith('frame_nodes', [...portal.frame_nodes, { id: 'N4', x: 0, y: 0, z: 0 }]);
    fireEvent.change(screen.getAllByLabelText('z')[2], { target: { value: '3500' } });
    expect(setProp.mock.calls.at(-1)[1][2].z).toBe(3500);
    fireEvent.click(screen.getByText('+ Barra'));
    expect(setProp.mock.calls.at(-1)).toEqual(['frame_members', [...portal.frame_members,
      { id: 'B3', a: 'A', b: 'B', section: 'S1' }]]);
  });

  it('semi-rigid end asks for its stiffness; section type switches dimensions', () => {
    const setProp = vi.fn();
    const p = { ...portal, frame_members: [{ id: 'B1', a: 'A', b: 'B', section: 'S1', end_a: 'semi_rigid' }],
      frame_sections: [{ id: 'S1', type: 'rhs', b: 100, h: 150, t: 6 }] };
    render(<FrameGeometryFields props={p} setProp={setProp} graphId="g1" />);
    fireEvent.change(screen.getByLabelText('kA [kN·m/rad]'), { target: { value: '800' } });
    expect(setProp.mock.calls.at(-1)[1][0].k_a).toBe(800);
    expect(screen.getByLabelText('t [mm]')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('h [mm]'), { target: { value: '200' } });
    expect(setProp.mock.calls.at(-1)).toEqual(['frame_sections', [{ id: 'S1', type: 'rhs', b: 100, h: 200, t: 6 }]]);
  });

  it('paso a sólido posts the mesh size', async () => {
    axios.post.mockResolvedValue({ data: { job_id: 'abcdef123456' } });
    render(<FrameGeometryFields props={portal} setProp={vi.fn()} graphId="g1" />);
    fireEvent.click(screen.getByRole('button', { name: 'Paso a sólido' }));
    expect(axios.post).toHaveBeenCalledWith('/api/design/frame/g1/to-solid', { mesh_size_mm: 20 });
    expect(await screen.findByText(/trabajo abcdef12/)).toBeTruthy();
  });

  it('supports and loads pick frame nodes / members', () => {
    const setProp = vi.fn();
    render(<FrameSupportFields frame={portal} props={{ frame_nodes: ['A'] }} setProp={setProp} />);
    fireEvent.click(within(screen.getByTestId('frame-support')).getByText('C'));
    expect(setProp).toHaveBeenCalledWith('frame_nodes', ['A', 'C']);
    cleanup();
    render(<FrameLoadFields frame={portal} props={{ load_type: 'line_load' }} setProp={setProp} />);
    fireEvent.click(screen.getByText('B2'));
    expect(setProp).toHaveBeenCalledWith('members', ['B2']);
    cleanup();
    render(<FrameLoadFields frame={portal} props={{ load_type: 'force' }} setProp={setProp} />);
    fireEvent.change(screen.getByLabelText('My [N·m]'), { target: { value: '500' } });
    expect(setProp).toHaveBeenCalledWith('moment_y', 500);
  });

  it('results rows', () => {
    const rows = frameRows({ n_nodes: 4, n_members: 3, n_elements: 12, mass_kg: 223.6, max_axial_N: 5090,
      max_moment_Nm: 8975, max_rotation_rad: 0.0012, max_utilisation: 0.2,
      members: [{ id: 'c1', utilisation: 0.1 }, { id: 'c2', utilisation: 0.2 }],
      superelements: [{ label: 'brida', interface_dofs: 12, n_modal: 6, n_elements: 900, cache_hit: true }] });
    expect(rows[0][1]).toMatch(/4 nudos · 3 barras/);
    expect(rows[2][1]).toBe('20.0 % (barra c2)');
    expect(rows[3][0]).toBe('Superelemento «brida»');
    expect(rows[3][1]).toMatch(/6 modos CB.*reutilizada/);
    expect(frameRows(undefined)).toEqual([]);
  });
});
