// @vitest-environment jsdom
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import axios from 'axios';
import TemplatesPanel, { BatchTable } from './TemplatesPanel';
import useTemplateStore from '../../stores/templateStore';

vi.mock('axios');

const CAND = [{ id: 'node-load:magnitude', node_label: 'Carga', label: 'Magnitud', nominal: 10, display_scale: 1,
  display_unit: 'kN' }];
const T = {
  id: 't1', name: 'Placa', kind: 'cad', n_nodes: 4, node_types: ['BC', 'GEOMETRY', 'LOAD', 'MATERIAL'],
  parameters: [{ id: 'n3:magnitude', label: 'Carga · Magnitud', default: 10, display_scale: 1, display_unit: 'kN' }],
  slots: [{ id: 'n2:entity_ids', label: 'empotrado · entity_ids', n_faces: 1 },
    { id: 'n3:entity_ids', label: 'tracción · entity_ids', n_faces: 1 }],
  meta: { source_geometry_id: 'gA' },
};
const GEOS = [{ id: 'gA', name: 'A', version: 1, status: 'ready' }, { id: 'gB', name: 'B', version: 1, status: 'ready' },
  { id: 'gP', name: 'P', version: 1, status: 'pending' }];

function mockApi() {
  axios.get.mockImplementation((url) => {
    if (url === '/api/design/templates/') return Promise.resolve({ data: { templates: [T] } });
    if (url === '/api/geometry') return Promise.resolve({ data: { geometries: GEOS } });
    if (url.endsWith('/setup')) return Promise.resolve({ data: { parameters: CAND } });
    if (url === '/api/design/templates/t1') return Promise.resolve({ data: T });
    if (url.startsWith('/api/design/templates/batches/')) {
      return Promise.resolve({ data: { id: 'b1', name: 'Lote', status: 'done', items: [] } });
    }
    return Promise.reject(new Error(url));
  });
}

describe('Study templates and batches (FASE 11.10)', () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
    useTemplateStore.setState({ templates: [], template: null, rows: [], matches: {}, batch: null, error: null,
      candidates: [], geometries: [] });
    mockApi();
  });

  it('saves the active study as a template with the chosen parameters', async () => {
    axios.post.mockResolvedValue({ data: { ...T, id: 't2', name: 'Nueva' } });
    render(<TemplatesPanel graphId="g1" />);
    await screen.findByText(/Carga · Magnitud = 10 kN/);
    fireEvent.change(screen.getByLabelText('nombre'), { target: { value: 'Nueva' } });
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByText('Guardar plantilla'));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/design/templates/', {
      graph_id: 'g1', name: 'Nueva', description: '', parameters: [{ id: 'node-load:magnitude' }] }));
  });

  it('lists only ready geometries and builds batch items in model units', async () => {
    render(<TemplatesPanel graphId="g1" />);
    fireEvent.click(await screen.findByText('Placa · CAD'));
    await screen.findByText(/2 grupo\(s\) de caras/);
    expect(useTemplateStore.getState().geometries.map((g) => g.id)).toEqual(['gA', 'gB']);
    fireEvent.click(screen.getByText('Añadir variante'));
    useTemplateStore.getState().setRow(1, { geometry_id: 'gB' });
    useTemplateStore.getState().setValue(1, 'n3:magnitude', '20');
    expect(useTemplateStore.getState().items()).toEqual([
      { label: 'Variante 1', geometry_id: 'gA', values: {} },
      { label: 'Variante 2', geometry_id: 'gB', values: { 'n3:magnitude': 20 } }]);
  });

  it('checks the face mapping per geometry and flags unassigned slots', async () => {
    axios.post.mockImplementation((url, body) => Promise.resolve({ data: body.geometry_id === 'gA'
      ? { ok: true, slots: [{ id: 'a', label: 'x', ok: true, confidence: 0.98, faces: [1] }] }
      : { ok: false, slots: [{ id: 'a', label: 'x', ok: false, ambiguous: true, confidence: 0.9, faces: [7] }] } }));
    render(<TemplatesPanel graphId="g1" />);
    fireEvent.click(await screen.findByText('Placa · CAD'));
    await screen.findByText('Comprobar caras');
    fireEvent.click(screen.getByText('Añadir variante'));
    useTemplateStore.getState().setRow(1, { geometry_id: 'gB' });
    fireEvent.click(screen.getByText('Comprobar caras'));
    expect(await screen.findByText('caras ok · 98 %')).toBeTruthy();
    expect(screen.getByText('1 grupo(s) de caras sin asignar')).toBeTruthy();
  });

  it('launches the batch and shows the variants with their metrics', async () => {
    const batch = { id: 'b1', name: 'Lote · Placa', status: 'running', items: [
      { label: 'A', status: 'done', graph_id: 'x', metrics: { max_u_mm: 0.01234, max_vm_mpa: 25.5, mass_kg: 0.9, safety_factor: 9.8 } },
      { label: 'C', status: 'mapping_failed', error: 'Caras sin asignar' }] };
    axios.post.mockResolvedValue({ data: batch });
    render(<TemplatesPanel graphId="g1" />);
    fireEvent.click(await screen.findByText('Placa · CAD'));
    fireEvent.click(await screen.findByText('Lanzar lote'));
    await screen.findByTestId('batch-table');
    expect(axios.post).toHaveBeenCalledWith('/api/design/templates/t1/batch', {
      name: 'Lote · Placa', items: [{ label: 'Variante 1', geometry_id: 'gA', values: {} }] });
    expect(screen.getByText('0.01234')).toBeTruthy();
    expect(screen.getByText('Caras sin asignar')).toBeTruthy();
  });

  it('batch table counts finished variants', () => {
    render(<BatchTable batch={{ name: 'L', status: 'running', items: [{ label: 'a', status: 'done' },
      { label: 'b', status: 'queued' }] }} />);
    expect(screen.getByText('L · 1/2')).toBeTruthy();
    expect(screen.getByText('En cola')).toBeTruthy();
  });
});
