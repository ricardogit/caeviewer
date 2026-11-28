// @vitest-environment jsdom
import React, { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axios from 'axios';
import RequirementFields, { RequirementMatrix, requirementText } from './RequirementFields';

vi.mock('axios');
afterEach(() => { cleanup(); vi.resetAllMocks(); });

function Harness({ initial = {}, onProps }) {
  const [props, setProps] = useState(initial);
  const setProp = (k, v) => setProps((p) => { const n = { ...p, [k]: v }; onProps?.(n); return n; });
  return <RequirementFields props={props} setProp={setProp} />;
}

describe('REQUIREMENT node', () => {
  it('short text of the node', () => {
    expect(requirementText({ metric: 'max_u_mm', limit: 2 })).toBe('Desplazamiento máximo ≤ 2 mm');
    expect(requirementText({ metric: 'safety_factor', limit: 1.5 })).toBe('Factor de seguridad ≥ 1.5');
    expect(requirementText({ metric: 'f1_hz' })).toBe('sin definir');
  });

  it('edits metric, limit, priority and verification', () => {
    let last = {};
    render(<Harness onProps={(p) => { last = p; }} />);
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Magnitud' }));
    fireEvent.click(within(screen.getByRole('listbox')).getByText('1.ª frecuencia propia'));
    expect(last.metric).toBe('f1_hz');
    expect(screen.getByText('Necesita un nodo ANALYSIS modal.')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Límite'), { target: { value: '120' } });
    expect(last.limit).toBe(120);
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Prioridad' }));
    fireEvent.click(within(screen.getByRole('listbox')).getByText('Deseable (debería)'));
    expect(last.priority).toBe('should');
    fireEvent.change(screen.getByLabelText('Identificador (ej. R-01)'), { target: { value: 'R-07' } });
    expect(last.req_id).toBe('R-07');
  });

  it('verification matrix', async () => {
    axios.get.mockResolvedValue({ data: { run_id: 'abcdef123456', overall: 'fail', requirements: [
      { node_id: 'a', req_id: 'R-1', statement: 'Flecha', metric: 'max_u_mm', limit: 2, priority: 'must',
        verification: 'analysis', value: 2.4, margin: -0.2, status: 'fail' },
      { node_id: 'b', req_id: 'R-2', metric: 'f1_hz', limit: 50, priority: 'should', verification: 'analysis',
        value: null, margin: null, status: 'unverified', why: 'el run no es un análisis modal' },
      { node_id: 'c', req_id: 'R-3', metric: 'mass_kg', limit: 3, priority: 'must', verification: 'test',
        value: null, margin: null, status: 'other_method' }] } });
    render(<RequirementMatrix graphId="g1" />);
    await waitFor(() => expect(screen.getByTestId('requirement-matrix')).toBeTruthy());
    expect(axios.get).toHaveBeenCalledWith('/api/design/post/g1/requirements', { params: {} });
    const rows = screen.getAllByTestId('requirement-row');
    expect(rows.map((r) => r.dataset.status)).toEqual(['fail', 'unverified', 'other_method']);
    expect(within(rows[0]).getByText('-20.0 %')).toBeTruthy();
    expect(within(rows[2]).getByText('Ensayo')).toBeTruthy();
    expect(screen.getByTestId('requirement-overall').textContent).toBe('no cumple');
  });
});
