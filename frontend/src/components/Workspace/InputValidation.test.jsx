// @vitest-environment jsdom
import React from 'react';
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import fixture from '../../../../tests/fixtures/input_rules_cases.json';
import { _setInputSchemaForTests } from '../../utils/inputRules';
import useDesignStore from '../../stores/designStore';
import NodePanel from '../DesignGraph/NodePanel';
import { WorkflowNotice } from './WorkflowGate';

beforeAll(() => _setInputSchemaForTests(fixture.schema));
afterEach(() => { cleanup(); useDesignStore.setState({ preflight: null }); });

const node = (properties) => ({ id: 'n1', data: { node_type: 'MATERIAL', label: 'Acero', properties } });

describe('NodePanel input schema (FASE 11.15)', () => {
  it('lists invalid fields and disables Guardar', () => {
    render(<NodePanel node={node({ E: 210e9, nu: 0.3 })} graphId="g" onClose={() => {}} />);
    const save = screen.getByRole('button', { name: 'Guardar cambios' });
    expect(screen.queryByTestId('node-input-errors')).toBeNull();
    fireEvent.change(screen.getByLabelText(/Poisson|ν/), { target: { value: '0.7' } });
    expect(screen.getByTestId('node-input-errors').textContent).toMatch(/ν debe ser < 0.5/);
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Poisson|ν/), { target: { value: '0.25' } });
    expect(screen.queryByTestId('node-input-errors')).toBeNull();
    expect(save.disabled).toBe(false);
  });

  it('shows what the run still needs (required fields)', () => {
    render(<NodePanel node={node({ model_type: 'elastoplastic_vonmises', E: 210e9, nu: 0.3 })} graphId="g"
      onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText(/Poisson|ν/), { target: { value: '0.3' } });   // dirty → footer shown
    expect(screen.getByTestId('node-input-missing').textContent).toMatch(/Límite elástico/);
  });
});

describe('WorkflowNotice', () => {
  it('shows the reasons of an incompatible tool and nothing when compatible', () => {
    useDesignStore.setState({ preflight: { workflows: {
      topology: { ok: false, label: 'Optimización topológica',
        reasons: [{ kind: 'prescribed_unsupported', message: 'Desplazamientos prescritos distintos de cero no.' }] },
      rom: { ok: true, label: 'ROM', reasons: [] } } } });
    render(<><WorkflowNotice wf="topology" /><WorkflowNotice wf="rom" /></>);
    expect(screen.getByTestId('workflow-notice-topology').textContent).toMatch(/prescritos/);
    expect(screen.queryByTestId('workflow-notice-rom')).toBeNull();
  });
});
