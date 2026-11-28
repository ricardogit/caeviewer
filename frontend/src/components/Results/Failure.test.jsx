// @vitest-environment jsdom
import React, { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import TargetFields from '../DesignGraph/TargetFields';
import { failureRows, withFailure } from './failureFields';
import { availableFields, fieldMeta, fieldValues } from './resultsField';

afterEach(cleanup);

function Harness({ initial = {}, onProps }) {
  const [props, setProps] = useState(initial);
  const setProp = (k, v) => setProps((p) => { const n = { ...p, [k]: v }; onProps?.(n); return n; });
  return <TargetFields props={props} setProp={setProp} />;
}

const pack = () => ({
  nNodes: 3, header: { run_id: 'r', fields: ['u', 'vm'], extra_fields: [{ key: 'foo', label: 'Foo', unit: '' }] },
  u: { data: new Float32Array(9), shape: [3, 3] }, vm: { data: new Float32Array([1, 2, 3]), shape: [3] },
  x_foo: { data: new Float32Array(3), shape: [3] },
});

describe('failure criterion', () => {
  it('merges the criterion fields into the pack', () => {
    const data = { criterion: 'tresca', label: 'Tresca (cortante máximo)', limit_mpa: 250, limit_label: 'σy',
      max_eq_mpa: 120, safety_factor: 2.08, point_mm: [1, 2, 3],
      surface: { eq_mpa: [10, 120, 0], sf: [25, 2.08, null] } };
    const p = withFailure(pack(), data);
    expect(availableFields(p)).toEqual(expect.arrayContaining(['x_foo', 'x_feq', 'x_fsf']));
    expect(fieldMeta(p, 'x_feq').label).toBe('σ equivalente (Tresca)');
    expect(Array.from(fieldValues(p, 'x_fsf'))).toEqual([10, expect.closeTo(2.08, 5), 10]);   // capped at 10
    expect(p.header.failure.surface).toBeUndefined();
    const again = withFailure(p, data);                              // no duplicated fields on reload
    expect(again.header.extra_fields.filter((m) => m.key === 'feq')).toHaveLength(1);
    expect(withFailure(pack(), { ...data, surface: { eq_mpa: [1], sf: [1] } }).x_feq).toBeUndefined();
    const rows = failureRows(p.header.failure);
    expect(rows[0][1]).toContain('σy 250 MPa');
    expect(rows[2][1]).toBe('2.08');
    expect(failureRows(withFailure(pack(), { error: 'necesita σut' }).header.failure)[0][1]).toBe('necesita σut');
  });

  it('fatigue rows: cycle and random', () => {
    const en = { se: 1.5e8, se_prime: 3e8, estimated: true, marin: { ka: 0.82, kb: 1, kc: 1, kd: 1, ke: 0.814 } };
    const c = failureRows({ label: 'Fatiga', limit_label: 'Se', limit_mpa: 150, max_eq_mpa: 75, safety_factor: 2,
      fatigue: { mode: 'cycle', R: 0, method: 'goodman', endurance: en, min_life_cycles: null, yield_factor: 3.1 } });
    expect(c[3][1]).toContain('(0.5·σu)');
    expect(c.find((r) => r[0] === 'Vida mínima')[1]).toBe('infinita');
    const r = failureRows({ label: 'Fatiga', limit_label: 'Se', limit_mpa: 150, max_eq_mpa: 75, safety_factor: 2,
      fatigue: { mode: 'random', endurance: en, max_damage: 0.02, duration_h: 10, rayleigh_damage: 0.025,
        sn_exponent_k: 8.1, min_life_h: 500 } });
    expect(r.find((x) => x[0] === 'Vida mínima')[1]).toBe('500 h');
  });

  it('RESULT node: criterion selector and fatigue fields', () => {
    let last = {};
    render(<Harness onProps={(p) => { last = p; }} />);
    expect(screen.queryByLabelText('R = carga mín / máx')).toBeNull();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Criterio de fallo' }));
    fireEvent.click(within(screen.getByRole('listbox')).getByText(/Coulomb–Mohr/));
    expect(last.failure_criterion).toBe('coulomb_mohr');
    expect(screen.getByLabelText('σuc (vacío = material)')).toBeTruthy();
    cleanup();
    render(<Harness initial={{ failure_criterion: 'fatigue' }} onProps={(p) => { last = p; }} />);
    fireEvent.change(screen.getByLabelText('R = carga mín / máx'), { target: { value: '-1' } });
    expect(last.fatigue_R).toBe(-1);
    expect(screen.queryByLabelText('σuc (vacío = material)')).toBeNull();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Criterio de fallo' }));
    fireEvent.click(within(screen.getByRole('listbox')).getByText(/von Mises/));
    expect(last.failure_criterion).toBeNull();
  });
});
