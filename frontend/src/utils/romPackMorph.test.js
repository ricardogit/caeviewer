import { describe, expect, it } from 'vitest';
import { morphedXyz } from './romPack';

describe('morphedXyz', () => {
  const pack = {
    nNodes: 2,
    xyz: { data: new Float32Array([0, 0, 0, 100, 0, 0]) },
    morph: { data: new Float32Array([0, 0, 0, 1000, 0, 0]) },     // mm per m of the parameter (tip moves)
    header: { geo: [{ key: 'geo_0', nominal: 0.01 }] },
  };
  it('moves the surface linearly from the nominal geometry', () => {
    expect(Array.from(morphedXyz(pack, { geo_0: 0.05 }))).toEqual([0, 0, 0, 140, 0, 0]);
    expect(Array.from(morphedXyz(pack, { geo_0: 0.01 }))).toEqual([0, 0, 0, 100, 0, 0]);
  });
  it('returns the pack coordinates without geometric parameters', () => {
    const plain = { ...pack, header: {} };
    expect(morphedXyz(plain, { geo_0: 1 })).toBe(plain.xyz.data);
  });
});
