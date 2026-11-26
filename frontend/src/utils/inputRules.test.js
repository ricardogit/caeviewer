import { describe, expect, it } from 'vitest';
import fixture from '../../../tests/fixtures/input_rules_cases.json';
import { asNumber, errorMap, validateNode } from './inputRules';

const norm = (errs) => errs.map((e) => `${e.key}|${e.message}`).sort();

describe('inputRules = inputs/schema.py (parity fixture)', () => {
  it.each(fixture.cases.map((c, i) => [i, c]))('case %i', (_, c) => {
    expect(norm(validateNode(fixture.schema, c.node_type, c.props, c.mode))).toEqual(norm(c.errors));
  });
});

describe('inputRules details', () => {
  it('strict numbers like the backend', () => {
    expect(asNumber(' 2.5e3 ')).toBe(2500);
    expect(asNumber('1_000')).toBeNull();
    expect(asNumber('1,5')).toBeNull();
    expect(asNumber('Infinity')).toBeNull();
    expect(asNumber(true)).toBeNull();
  });

  it('error map for helper texts', () => {
    const errs = validateNode(fixture.schema, 'ANALYSIS', { analysis_type: 'harmonic', f_start: 10, f_end: 5 });
    expect(errorMap(errs).f_end).toMatch(/mayor que la inicial/);
  });
});
