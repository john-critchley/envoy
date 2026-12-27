import time
from types import SimpleNamespace as NS

import jex_action

REQ = NS(host='kelp', user='john', script='uptime')
FROM_JOHN = 'john@pomelo'


def setup(tmp_path, monkeypatch, hosts='kelp:john'):
    monkeypatch.setenv('ENVOY_JEX_HOSTS', hosts)
    return tmp_path / 'jobs', [], []


def approve(job, store, ran, sender=FROM_JOHN, verb='approve'):
    return jex_action.command({'from': sender, 'body': f'{verb}-job {job}\n'}, store, ran.append)


def test_off_by_default(tmp_path, monkeypatch):
    store, mails, _ = setup(tmp_path, monkeypatch, '')
    schema = {'properties': {}, 'required': []}
    assert jex_action.add_to_schema(schema) is schema
    assert 'REFUSED' in jex_action.propose([REQ], lambda *a: mails.append(a), store)[0]
    assert not mails


def test_runs_once_and_only_after_john_approves(tmp_path, monkeypatch):
    store, mails, ran = setup(tmp_path, monkeypatch)
    assert 'NOT run' in jex_action.propose([REQ], lambda *a: mails.append(a), store)[0]
    job = mails[0][0].split()[-1]
    assert 'uptime' in mails[0][1] and not ran
    assert 'Only john' in approve(job, store, ran, 'eve@example.com') and not ran
    assert 'submitted' in approve(job, store, ran) and ran[0]['script'] == '#!/bin/sh\nuptime'
    approve(job, store, ran)
    assert len(ran) == 1


def test_reject_expiry_and_bad_requests(tmp_path, monkeypatch):
    store, mails, ran = setup(tmp_path, monkeypatch)
    note = lambda *a: mails.append(a)
    for bad in (NS(host='macmini', user='root', script='id'), NS(host='kelp', user='john', script='a\x1b[2J')):
        assert 'REFUSED' in jex_action.propose([bad], note, store)[0]
    jex_action.propose([REQ, REQ], note, store)
    first, second = [m[0].split()[-1] for m in mails]
    assert 'rejected' in approve(first, store, ran, verb='reject')
    monkeypatch.setattr(time, 'time', lambda: 10 ** 11)
    assert 'expired' in approve(second, store, ran) and not ran


def test_hosts_file_and_own_certificate(tmp_path, monkeypatch):
    monkeypatch.delenv('ENVOY_JEX_HOSTS', raising=False)
    conf = tmp_path / 'jex_hosts'
    conf.write_text('kelp:john\n')
    monkeypatch.setattr(jex_action, 'HOSTS_FILE', conf)
    assert jex_action.allowed() == {('kelp', 'john')}
    ran, modes = [], []
    monkeypatch.setattr(jex_action.subprocess, 'run',
                        lambda cmd, **k: ran.append(cmd) or modes.append(jex_action.Path(cmd[-1]).stat().st_mode & 0o777)
                        or NS(returncode=0, stdout='ok', stderr=''))
    jex_action._submit({'host': 'kelp', 'user': 'john', 'script': 'id'})
    assert ran[0][ran[0].index('--cert') + 1].endswith('envoy.crt')
    assert ran[0][ran[0].index('--key') + 1].endswith('envoy.key')
    assert modes == [0o755]
