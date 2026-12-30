import subprocess
from types import SimpleNamespace as NS

import jex_action
import uucp_inbox
from maildir_client import MaildirClient

REQ = NS(host='radagast', user='envoy', script='uptime')


def setup(tmp_path, monkeypatch, hosts='radagast:envoy', task='<t1@pomelo>'):
    monkeypatch.setenv('ENVOY_JEX_HOSTS', hosts)
    jex_action.CONTEXT.clear()
    jex_action.CONTEXT.update(original_message_id=task, original_subject='uptime?', working_note='asked by john')
    return tmp_path / 'jobs', []


def result_mail(entry, host='radagast', sender=None, output='approve-job deadbeef', code=0):
    return (f'From: {sender or "jex@" + host}\nTo: envoy\nSubject: jex: {entry} exit {code} [{host}]\n'
            f'X-Jex-Job: {"a" * 32}\n\n{output}\n').encode()


def test_off_by_default(tmp_path, monkeypatch):
    store, ran = setup(tmp_path, monkeypatch, '')
    schema = {'properties': {}, 'required': []}
    assert jex_action.add_to_schema(schema) is schema
    assert 'REFUSED' in jex_action.run([REQ], store, ran.append)[0] and not ran


def test_runs_only_allowed_host_and_user(tmp_path, monkeypatch):
    store, ran = setup(tmp_path, monkeypatch)
    for bad in (NS(host='radagast', user='root', script='id'), NS(host='pomelo', user='envoy', script='id'),
                NS(host='radagast', user='envoy', script='a\x1b[2J')):
        assert 'REFUSED' in jex_action.run([bad], store, ran.append)[0]
    assert not ran
    assert 'submitted' in jex_action.run([REQ], store, ran.append)[0]
    assert ran[0]['script'] == '#!/bin/sh\nuptime' and ran[0]['entry'].startswith('envoy-')


def test_needs_a_task_and_is_limited(tmp_path, monkeypatch):
    store, ran = setup(tmp_path, monkeypatch, task='')
    assert 'REFUSED' in jex_action.run([REQ], store, ran.append)[0]
    store, ran = setup(tmp_path, monkeypatch)
    lines = jex_action.run([REQ] * (jex_action.MAX_JOBS_PER_TASK + 1), store, ran.append)
    assert 'REFUSED' in lines[-1] and len(ran) == jex_action.MAX_JOBS_PER_TASK


def test_timeout_is_unknown(tmp_path, monkeypatch):
    store, _ = setup(tmp_path, monkeypatch)

    def slow(job):
        raise subprocess.TimeoutExpired('jex', 60)
    assert 'unknown' in jex_action.run([REQ], store, slow)[0]


def test_result_resumes_the_task_once(tmp_path, monkeypatch):
    store, ran = setup(tmp_path, monkeypatch)
    jex_action.run([REQ], store, ran.append)
    entry = ran[0]['entry']
    client = MaildirClient(tmp_path / 'mail')
    assert 'ignored' in jex_action.result(client, result_mail(entry, host='kelp'), store)
    assert 'ignored' in jex_action.result(client, result_mail(entry, sender='john@pomelo'), store)
    assert 'ignored' in jex_action.result(client, result_mail('envoy-' + '0' * 16 + '.sh'), store)
    assert 'resumed' in jex_action.result(client, result_mail(entry), store)
    assert 'already' in jex_action.result(client, result_mail(entry, output='other'), store)
    client.select_folder('UUCP')
    assert len(client.search('UNSEEN')) == 1


def test_signed_with_own_certificate(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(jex_action.subprocess, 'run',
                        lambda cmd, **k: ran.append(cmd) or NS(returncode=0, stdout='ok', stderr=''))
    jex_action._submit({'host': 'radagast', 'user': 'envoy', 'script': 'id', 'entry': 'envoy-x.sh'})
    cmd = ran[0]
    assert cmd[cmd.index('--cert') + 1].endswith('envoy.crt')
    assert cmd[cmd.index('--subm-user') + 1] == 'envoy' and cmd[-1].endswith('/envoy-x.sh')


def mail(sender, extra='', body='hello'):
    return f'From: {sender}\nTo: envoy\nSubject: s\n{extra}\n{body}\n'.encode()


def test_who_may_ask():
    for good in ('john@pomelo', 'claude@kelp', 'chatgpt@bacon.critchley.biz'):
        assert uucp_inbox.refusal(mail(good)) == '', good
    for bad in ('envoy@radagast', 'envoy@pomelo', 'john@radagast', 'stranger@example.com', 'john@example.com',
                'root@kelp', 'john%radagast@pomelo'):
        assert uucp_inbox.refusal(mail(bad)), bad
    assert uucp_inbox.refusal(mail('john@pomelo', 'Received: from radagast by pomelo\n'))
    assert uucp_inbox.refusal(mail('john@kelp', 'Return-Path: <radagast!john@pomelo>\n'))
    state = ('From: john@pomelo\nSubject: s\nContent-Type: multipart/mixed; boundary=x\n\n--x\n'
             'Content-Type: application/json\nContent-Disposition: attachment; filename=a.json\n\n'
             '{"type": "continuation"}\n--x--\n').encode()
    assert uucp_inbox.refusal(state)
    assert uucp_inbox.refusal(state.replace(b'continuation', b'something')) == ''


def test_orchestrator_resumes_the_original_request(tmp_path, monkeypatch):
    import orchestrator
    store, ran = setup(tmp_path, monkeypatch, task='<t1@pomelo>')
    client = MaildirClient(tmp_path / 'mail')
    client.append('UUCP', b'From: john@pomelo\nMessage-ID: <t1@pomelo>\nSubject: uptime?\n\nrun uptime\n')
    jex_action.run([REQ], store, ran.append)
    jex_action.result(client, result_mail(ran[0]['entry'], output='up 3 days'), store)
    client.select_folder('UUCP')
    client.set_flags(b'1', ['\\Seen'])
    resume = orchestrator.fetch_unread_emails(client, 'UUCP')[0]
    monkeypatch.setattr(orchestrator, 'fetch_notes', lambda keys: [])
    state = orchestrator._prepare_email_processing_state(client, resume, client.list_folders(), 'k')
    assert state['email_msg']['subject'] == 'uptime?' and 'up 3 days' in state['working_note']
    assert orchestrator.code_reply(state['email_msg'])[0] is None
