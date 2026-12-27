"""
jex for Envoy.  Off unless host:user pairs are listed in ENVOY_JEX_HOSTS or, if
that is unset, in ~/.config/envoy/jex_hosts (so cron and the daemon agree).
Jobs are signed with Envoy's own certificate, never the user's default one.

The model can only PROPOSE a job.  The exact script is stored and mailed to
John, and nothing runs until a UUCP mail from him says "approve-job <id>".
The code, not the model, then submits the stored script.  Job output goes to
John, not back to Envoy.
"""
import os
import re
import secrets
import subprocess
import tempfile
import time
from email.utils import parseaddr
from pathlib import Path

import mail_store
from uucp_addr import UUCP_HOSTS

JOBS = Path(os.environ.get('ENVOY_JEX_JOBS', Path.home() / 'Mail' / 'envoy-jobs.gdbm'))
APPROVER = os.environ.get('ENVOY_JEX_APPROVER', 'john')
MAX_SCRIPT = 4000
HOSTS_FILE = Path.home() / '.config' / 'envoy' / 'jex_hosts'
CERT = os.environ.get('ENVOY_JEX_CERT', str(Path.home() / '.jex' / 'envoy.crt'))
KEY = os.environ.get('ENVOY_JEX_KEY', str(Path.home() / '.jex' / 'envoy.key'))
EXPIRY = 24 * 3600
_COMMAND = re.compile(r'^[ \t]*(approve|reject)-job[ \t]+([0-9a-f]{8})[ \t]*\r?$', re.I | re.M)


def allowed() -> set:
    pairs = os.environ.get('ENVOY_JEX_HOSTS')
    if pairs is None:
        pairs = HOSTS_FILE.read_text() if HOSTS_FILE.is_file() else ''
    return {tuple(p.strip().split(':', 1)) for p in pairs.replace('\n', ',').split(',') if ':' in p}


def add_to_schema(schema: dict) -> dict:
    """Offer run_jobs to the model only when jex is switched on."""
    pairs = allowed()
    if not pairs:
        return schema
    text = ('Shell jobs to PROPOSE for another host. Nothing runs until John approves the exact '
            'script. Allowed host:user: ' + ', '.join(sorted(':'.join(p) for p in pairs))
            + '. Empty array if none.')
    item = {'type': 'object', 'additionalProperties': False, 'required': ['host', 'user', 'script'],
            'properties': {k: {'type': 'string'} for k in ('host', 'user', 'script')}}
    return dict(schema,
                properties=dict(schema['properties'],
                                run_jobs={'type': 'array', 'items': item, 'description': text}),
                required=schema['required'] + ['run_jobs'])


def propose(requests, notify, path=None) -> list:
    """notify(subject, body) mails John.  Returns one result line per request."""
    results = []
    for req in requests:
        host, user, script = req.host, req.user, req.script
        if (host, user) not in allowed():
            results.append(f'run_jobs({host}:{user}): REFUSED - not an allowed host and user')
            continue
        if not script.strip() or len(script) > MAX_SCRIPT or any(
                not (c.isprintable() or c in '\n\t') for c in script):
            results.append(f'run_jobs({host}:{user}): REFUSED - script empty, too long or has control characters')
            continue
        if not script.startswith('#!'):
            script = '#!/bin/sh\n' + script   # jex execs the file directly
        job = secrets.token_hex(4)
        with mail_store.opened(path or JOBS) as db:
            db[job] = {'host': host, 'user': user, 'script': script, 'state': 'pending', 'time': time.time()}
        notify(f'Envoy asks to run a job: {job}',
               f'Envoy proposes this job for {host} as {user}. It has not run.\n\n'
               f'----- script -----\n{script}\n----- end -----\n\n'
               f'To run it send envoy a mail containing the line:\n\napprove-job {job}\n\n'
               f'or "reject-job {job}". It expires in 24 hours.')
        results.append(f'run_jobs({host}:{user}): proposed as {job}; waiting for John, it has NOT run')
    return results


def _submit(job: dict) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / 'envoy-job.sh'
        script.write_text(job['script'] + '\n')
        script.chmod(0o755)
        done = subprocess.run(['jex', 'submit', job['host'], '--user', job['user'],
                               '--cert', CERT, '--key', KEY,
                               '--node', 'pomelo', '--subm-user', APPROVER, str(script)],
                              capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip()[:500])
    return done.stdout.strip()


def command(email_msg: dict, path=None, submit=_submit):
    """Reply text if the mail approves or rejects jobs, else None."""
    found = _COMMAND.findall(email_msg.get('body') or '')
    if not found:
        return None
    sender = parseaddr(email_msg.get('from', ''))[1].lower()
    user, _, host = sender.partition('@')
    if user != APPROVER or host.split('.')[0] not in UUCP_HOSTS:
        return f'Only {APPROVER} may approve or reject jobs.'
    lines = []
    for verb, job_id in found:
        verb, job_id = verb.lower(), job_id.lower()
        with mail_store.opened(path or JOBS) as db:
            job = db.get(job_id)
            if not job or job['state'] != 'pending':
                lines.append(f'{job_id}: no job waiting with this ID.')
                continue
            if time.time() - job['time'] > EXPIRY:
                job['state'] = 'expired'
            elif verb == 'reject':
                job['state'] = 'rejected'
            elif (job['host'], job['user']) not in allowed():
                job['state'] = 'refused'
            else:
                job['state'] = 'submitting'   # recorded first: never run twice
            db[job_id] = job
        if job['state'] == 'submitting':
            try:
                submit(job)
                job['state'] = 'submitted'
            except Exception as e:
                job['state'] = f'failed: {e}'
            with mail_store.opened(path or JOBS) as db:
                db[job_id] = job
        lines.append(f'{job_id}: {job["state"]}')
    return '\n'.join(lines)
