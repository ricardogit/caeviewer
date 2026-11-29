"""FASE 11.11: Code_Aster adapter (case writer, MED reader, command selection, model checks, contrast).

Writer / reader / checks are DB-free; the solve test needs Code_Aster (run_aster or the caeviewer-aster Docker image)
and is skipped otherwise.
"""
import numpy as np
import pytest

from app.design.services.aster import deck, med, service as aster
from app.design.services.fem.export_deck import ExportError


def _beam(**kw):
    s = {'mesh_source': 'cantilever', 'tier': 1,
         'mesh_params': {'length': 0.2, 'width': 0.02, 'height': 0.02, 'n_along_length': 6, 'order': 2},
         'material': {'type': 'linear_elastic_isotropic', 'E': 210e9, 'nu': 0.3, 'rho': 7850},
         'bcs': [{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]}],
         'loads': [{'face_set': 'tip', 'force': [0, 0, -1000]}]}
    s.update(kw)
    return s


def _mesh(spec):
    from app.design.services.fem.kernel import FEMKernel
    return FEMKernel()._build_mesh(spec)[0]


def _blocks(mail):
    """{block keyword: [lines]} of a .mail text (several GROUP_NO / GROUP_MA blocks → lists of lines each)."""
    out, cur, name = {}, None, None
    for ln in mail.splitlines():
        if ln in ('FINSF', 'FIN') or ln.startswith('%'):
            if cur is not None:
                out.setdefault(name, []).append(cur)
            cur = None
            continue
        if cur is None:
            name, cur = ln.strip(), []
        else:
            cur.append(ln.split())
    return out


def test_mail_mesh_groups_and_skin():
    spec = _beam(loads=[{'face_set': 'tip', 'force': [0, 0, -1000]}, {'face_set': 'z1', 'pressure': 2e4},
                        {'node_set': 'tip', 'force': [9, 0, 0]}, {'gravity': [0, 0, -9.81]}],
                 bcs=[{'face_set': 'fixed', 'dofs': [0, 1, 2], 'values': [0, 0, 0]},
                      {'face_set': 'tip', 'dofs': [1], 'values': [1e-4]}])
    m = _mesh(spec)
    case = deck.write_case(m, spec, 't')
    b = _blocks(case['mail'])
    coor = b['COOR_3D'][0]
    assert len(coor) == m.n_nodes and coor[0][0] == 'N1'
    assert np.allclose([float(x) for x in coor[5][1:]], m.nodes[5])
    tets = b['TETRA10'][0]
    assert len(tets) == len(m.elements)
    assert [int(x[1:]) - 1 for x in tets[3][1:]] == m.elements[3].tolist()     # kernel order = Aster order
    # skin of the pressure face: TRIA6 with the mid of each corner pair
    tri = b['TRIA6'][0]
    edge_mid = {}
    for e in m.elements:
        for (i, j), k in deck.EDGE_MID.items():
            edge_mid[frozenset((int(e[i]), int(e[j])))] = int(e[k])
    for row in tri:
        n = [int(x[1:]) - 1 for x in row[1:]]
        assert n[3] == edge_mid[frozenset((n[0], n[1]))] and n[4] == edge_mid[frozenset((n[1], n[2]))]
        assert n[5] == edge_mid[frozenset((n[2], n[0]))]
    z1 = len(m.face_sets['z1']) + len(m.face_sets['tip'])
    assert len(tri) == z1
    comm = case['comm']
    assert "PRES_REP=(_F(GROUP_MA='P1', PRES=20000.0),)" in comm
    assert "FORCE_FACE=(_F(GROUP_MA='T1'" in comm and 'PESANTEUR=_F(GRAVITE=9.81, DIRECTION=(0.0, 0.0, -1.0))' in comm
    assert "ORIE_PEAU=_F(GROUP_MA_PEAU=('P1', 'T1',))" in comm
    assert "_F(GROUP_NO='B2Y', DY=0.0001)" in comm and case['n_nodal_force_groups'] == 1
    ntip = len(m.node_sets['tip'])
    assert f"FX={9 / ntip!r}" in comm
    fz = float(comm.split("GROUP_MA='T1'")[1].split('FZ=')[1].split(')')[0])
    assert np.isclose(fz, -1000 / (0.02 * 0.02), rtol=1e-12)                  # traction F / A of the face force


def test_modal_and_buckling_commands():
    m = _mesh(_beam())
    modal = deck.write_case(m, _beam(analysis={'type': 'modal', 'n_modes': 5}, loads=[]), 'm')
    assert modal['kind'] == 'modal' and "OPTION='CENTRE'" in modal['comm'] and 'NMAX_FREQ=5' in modal['comm']
    assert 'FREQ=-' in modal['comm'] and 'MECA_STATIQUE' not in modal['comm']
    buck = deck.write_case(m, _beam(analysis={'type': 'buckling', 'n_modes': 3},
                                    loads=[{'face_set': 'tip', 'force': [-1000, 0, 0]}]), 'b')
    assert "TYPE_RESU='MODE_FLAMB'" in buck['comm'] and 'NMAX_CHAR_CRIT=6' in buck['comm']
    assert 'RIGI_GEOM' in buck['comm'] and 'MECA_STATIQUE' in buck['comm']
    with pytest.raises(ExportError):
        deck.write_case(m, _beam(loads=[]), 'x')                  # static without loads
    exp = deck.export_file('job')
    assert 'F mail job.mail D 20' in exp and 'F rmed job.rmed R 80' in exp


def test_model_checks():
    deck.check(_beam())
    for bad in (_beam(analysis={'type': 'harmonic', 'f_start': 1, 'f_end': 9}),
                _beam(ties=[{'auto': True}]),
                _beam(couplings=[{'ref': 'a', 'face_set': 'tip', 'kind': 'rigid'}]),
                {**_beam(), 'mesh_source': 'shell'},
                _beam(material={'type': 'elastoplastic_vonmises', 'E': 2e11, 'nu': 0.3, 'sigma_y': 2e8})):
        with pytest.raises(ExportError):
            deck.check(bad)


def test_med_reader_and_buckling_filter(tmp_path):
    import h5py
    p = tmp_path / 'r.rmed'
    u = np.arange(12, dtype=float).reshape(4, 3)
    with h5py.File(p, 'w') as f:
        for name, nco, comps, steps in (('modes___DEPL', 3, 'DX DY DZ', [(1, -5.0), (2, 2.0), (3, 7.0)]),
                                        ('modes___SIGM_NOEU', 6, 'SIXX SIYY SIZZ SIXY SIXZ SIYZ',
                                         [(1, -5.0), (2, 2.0), (3, 7.0)])):
            g = f.create_group(f'CHA/{name}')
            g.attrs['NCO'] = nco
            g.attrs['NOM'] = ''.join(c.ljust(16) for c in comps.split()).encode()
            for nor, pdt in steps:
                st = g.create_group(f'{nor:020d}{nor:020d}')
                st.attrs['NOR'], st.attrs['PDT'], st.attrs['NDT'] = nor, pdt, nor
                pr = st.create_group('NOE/MED_NO_PROFILE_INTERNAL')
                pr.attrs['NBR'] = 4
                vals = (u * nor if nco == 3 else np.tile(np.arange(6.0), (4, 1)) * nor)
                pr['CO'] = vals.T.ravel()                         # no interlace: component by component
    F = med.read_fields(str(p))
    nor, pdt, arr, comps = F['DEPL'][1]
    assert nor == 2 and pdt == 2.0 and np.allclose(arr, 2 * u) and comps == ['DX', 'DY', 'DZ']
    assert F['SIGM_NOEU'][0][3][-1] == 'SIYZ'
    res = aster.to_res(F, 'buckling', 1)
    assert [s['value'] for s in res['steps']] == [2.0] and res['static_first'] is False   # λ = −5 dropped, n = 1
    s0 = res['steps'][0]['fields']['STRESS'][1][0]
    assert s0.tolist() == [0, 2, 4, 6, 10, 8]            # SIXZ / SIYZ swapped to the frd order xx yy zz xy yz zx
    assert len(aster.to_res(F, 'modal', 3)['steps']) == 3


def test_command_selection_and_messages(monkeypatch, tmp_path):
    monkeypatch.setenv('ASTER_COMMAND', 'myaster --x')
    assert aster.command(str(tmp_path)) == ['myaster', '--x', 'job.export']
    monkeypatch.delenv('ASTER_COMMAND')
    monkeypatch.setattr(aster.shutil, 'which', lambda n: 'docker' if n == 'docker' else None)
    cmd = aster.command(str(tmp_path))
    assert cmd[:3] == ['docker', 'run', '--rm'] and cmd[-2:] == ['run_aster', 'job.export']
    monkeypatch.setattr(aster.shutil, 'which', lambda n: None)
    with pytest.raises(aster.AsterError):
        aster.command(str(tmp_path))
    assert aster.available()['available'] is False
    mess = (' ╔══╗\n ║ <A> <MODELE1_63>     ║\n ║ texto de alarma   ║\n ╚══╝\n'
            ' ╔══╗\n ║ <EXCEPTION> <ALGELINE3_81>  ║\n ║ Le shift=-0.01   ║\n ║ coïncide   ║\n ╚══╝\n')
    assert aster.first_error(mess) == 'ALGELINE3_81: Le shift=-0.01 coïncide'
    assert aster.alarms(mess) == ['MODELE1_63: texto de alarma']


def test_rigid_modes_are_relative_to_the_highest_frequency():
    from app.design.services.ccx import service as ccx
    m = _mesh(_beam())
    N = m.n_nodes
    ids = np.arange(1, N + 1)
    rng = np.random.default_rng(1)
    steps = [{'value': f, 'modal': True, 'mode': i + 1, 'fields': {'DISP': (ids, rng.normal(size=(N, 3)))}}
             for i, f in enumerate([1.8e-3, 2e-3, 520.0, 1400.0])]
    out = ccx.build_result(m, {'steps': steps}, None, _beam(analysis={'type': 'modal'}),
                           {'wall_s': 1, 'version': '18', 'command': 'x', 'warnings': []}, solver='code_aster')
    assert [x['rigid'] for x in out['summary']['modal']['modes']] == [True, True, False, False]
    assert out['dynamic']['default_step'] == 2 and out['summary']['solver_method'] == 'code_aster'
    assert 'code_aster' in out['summary']


aster_missing = not aster.available()['available']


@pytest.mark.skipif(aster_missing, reason='Code_Aster not available (run_aster / Docker image caeviewer-aster)')
def test_static_contrast_with_the_kernel(tmp_path):
    from app.design.services.fem.kernel import FEMKernel

    class KRD:
        def __init__(self, res):
            self.u = np.asarray(res['displacement']).reshape(-1, 3)
            self.vm = np.asarray(res['von_mises_nodal'])
            self.dynamic = None
    spec = _beam(loads=[{'face_set': 'tip', 'force': [0, 200, -1000]}, {'face_set': 'z1', 'pressure': 1e4}])
    k = FEMKernel()
    res = k.solve_sync(spec)
    mesh, _ = k._build_mesh(spec)
    case = deck.write_case(mesh, spec, 't')
    info = aster.run_case(case, str(tmp_path))
    out = aster.build_result(mesh, med.read_fields(info['rmed']), KRD(res), spec, info, case)
    c = out['summary']['contrast']
    assert c['rel_du'] < 1e-8 and abs(c['rel_peak_vm']) < 1e-8 and 'max_u_aster_m' in c
    assert out['summary']['mesh_hash'] == res['summary']['mesh_hash']
    assert out['summary']['code_aster']['version']
