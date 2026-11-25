"""RBF mesh morphing (fem/morph.py) and geometric parameters in the kernel, the hash and the POD ROM."""
import numpy as np
import pytest

from app.design.services.fem import morph as mo
from app.design.services.fem.mesh import FEMMesh

L0, H0 = 0.5, 0.025
STRETCH = {'label': 'L', 'kind': 'translate', 'face_set': ['tip'], 'direction': [1, 0, 0], 'amount': 0.1}
THICKEN = {'label': 'h', 'kind': 'normal', 'face_set': ['z1'], 'amount': 0.005}


@pytest.fixture(scope='module')
def beam():
    return FEMMesh.generate_cantilever(length=L0, width=H0, height=H0, n_along_length=12, order=2)


def test_affine_changes_are_exact_and_superpose(beam):
    out, rep = mo.apply(beam, {'handles': [STRETCH, THICKEN]})
    X = beam.nodes
    assert np.abs(out.nodes[:, 0] - X[:, 0] * 1.2).max() < 1e-14          # L 500 → 600: x scaled exactly
    assert np.abs(out.nodes[:, 2] - X[:, 2] * 1.2).max() < 1e-14          # h 25 → 30 (z0 = 0 anchored)
    assert np.abs(out.nodes[:, 1] - X[:, 1]).max() < 1e-15
    assert rep['volume_change'] == pytest.approx(0.44, abs=1e-12)
    assert rep['straightened_t10'] == 0 and [h['anchors'] for h in rep['handles']] == [['fixed'], ['z0']]
    U, info = mo.unit_fields(beam, {'handles': [STRETCH, THICKEN]})
    a, b = mo.apply(beam, {'handles': [STRETCH]})[0], mo.apply(beam, {'handles': [THICKEN]})[0]
    assert np.allclose(out.nodes, a.nodes + b.nodes - X, atol=1e-15)     # linear in the amounts
    assert U.shape == (2, beam.n_nodes, 3)


def test_hole_offset_keeps_cylinder_and_plane_faces():
    m = FEMMesh.generate_plate(length=0.2, height=0.1, thickness=0.01, mesh_size=0.008, hole_radius=0.02, order=2)
    for a in (-0.005, 0.005):                                              # + adds material: hole shrinks
        out, rep = mo.apply(m, {'handles': [{'kind': 'normal', 'face_set': ['hole'], 'amount': a}]})
        hn = np.unique(m.face_sets['hole'])
        r = np.hypot(out.nodes[hn, 0] - 0.1, out.nodes[hn, 1] - 0.05)
        assert np.abs(r - (0.02 - a)).max() < 1e-8                            # Gmsh nodes: 1.6e-9
        for face in ('front', 'back'):                                     # rim nodes slide, faces stay planar
            n = np.unique(m.face_sets[face])
            assert np.ptp(out.nodes[n, 2]) < 1e-12
        vol = 0.2 * 0.1 * 0.01 - np.pi * (0.02 - a) ** 2 * 0.01
        assert abs((1 + rep['volume_change']) * (0.2 * 0.1 * 0.01 - np.pi * 0.02 ** 2 * 0.01) / vol - 1) < 2e-3


def test_errors(beam):
    with pytest.raises(mo.MorphError, match='colapsa o invierte'):
        mo.apply(beam, {'handles': [{**STRETCH, 'amount': -0.6}]})
    with pytest.raises(mo.MorphError, match='no existe'):
        mo.apply(beam, {'handles': [{**STRETCH, 'face_set': ['nope']}]})
    with pytest.raises(mo.MorphError, match='ninguna cara anclada'):
        mo.apply(beam, {'handles': [STRETCH], 'anchors': ['tip']})


def _spec(L=L0, h=H0, morph=None):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': L, 'width': H0, 'height': h, 'n_along_length': 12, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'tip', 'force': [0, 0, -1000]}]}
    if morph:
        s['morph'] = morph
    return s


def test_kernel_morph_matches_direct_mesh_and_hash():
    from app.design.services.fem.kernel import FEMKernel
    from app.design.services.traceability.hasher import canonical_inputs
    k = FEMKernel()
    direct = k.solve_sync(_spec(L=0.6))
    morphed = k.solve_sync(_spec(morph={'handles': [STRETCH]}))
    d0, d1 = max(direct['displacement_magnitude']), max(morphed['displacement_magnitude'])
    assert abs(d1 / d0 - 1) < 1e-4
    assert morphed['summary']['mesh']['morph']['labels'] == ['L']
    # parameters at 0 stay in the spec (ROM) but do not change the run nor its hash
    zero = {'handles': [{**STRETCH, 'amount': 0.0}]}
    assert canonical_inputs(_spec(morph=zero)) == canonical_inputs(_spec())
    assert canonical_inputs(_spec(morph={'handles': [{**STRETCH, 'label': 'otro'}]})) == \
        canonical_inputs(_spec(morph={'handles': [STRETCH]}))                          # labels are not physics
    assert canonical_inputs(_spec(morph={'handles': [STRETCH]})) != canonical_inputs(_spec())
    r0 = k.solve_sync(_spec(morph=zero))
    assert 'morph' not in (r0['summary'].get('mesh') or {})


def test_geometric_rom_against_full_solves(beam):
    from app.design.services.rom.pod import PODROMBuilder, describe_parameters, evaluate_arrays
    spec = _spec(morph={'handles': [{**STRETCH, 'amount': 0.0}, {**THICKEN, 'amount': 0.0}]})
    keys = {p['key']: p for p in describe_parameters(spec)}
    assert keys['geo_0']['geometric'] and keys['geo_1']['display_unit'] == 'mm'
    b = PODROMBuilder(beam, spec, {'E': [190e9, 230e9], 'geo_0': [-0.1, 0.1], 'geo_1': [-0.005, 0.005]},
                      {'n_snapshots': 16, 'n_test': 3})
    rom = b.build()
    assert rom['Kl_r_grid'].shape[0] == 81
    assert max(v['error_u'] for v in rom['validation']) < 1e-3
    assert max(v['error_max_vm'] for v in rom['validation']) < 1e-3
    q = b.full_params({'geo_0': 0.07, 'geo_1': -0.003, 'E': 205e9})
    ev = evaluate_arrays(rom, q, with_surface=True)
    u = np.zeros(beam.n_dof_structural)
    u[b.free] = b.full_solve(q)
    full = np.sqrt((u.reshape(-1, 3) ** 2).sum(1)).max()
    assert ev['max_displacement_m'] == pytest.approx(full, rel=1e-3)
    assert ev['max_von_mises_pa'] == pytest.approx(b._max_vm(u, q), rel=1e-3)
    assert len(ev['surface_vm']) == len(rom['surf_nodes']) and ev['residual'] is None
    with pytest.raises(Exception, match='se invierten elementos'):
        PODROMBuilder(beam, spec, {'geo_0': [-0.6, 0.1]}, {'n_snapshots': 4})

    # Monte Carlo on the geometric ROM (a thickness tolerance): batch = one-by-one, maxima as above
    import json
    from app.design.services.material.uncertainty import ROMEvaluator
    rom['params'], rom['space'] = json.loads(str(rom['params_json'])), json.loads(str(rom['space_json']))
    ev2 = ROMEvaluator(rom)
    qs = [{'geo_1': g} for g in (-0.004, 0.0, 0.004)]
    mv, mu_, disp, vm = ev2.evaluate_batch(qs)
    one = ev2.evaluate(qs[2])
    assert mv[2] == pytest.approx(one[0]) and vm.shape == (3, len(rom['surf_nodes']))
    assert mu_[0] > mu_[1] > mu_[2]                     # thicker beam deflects less
