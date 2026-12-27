"""
Messages kept by Message-ID in a gdata (gdbm) file, opened directly: no server.

Every entry holds the raw message, a hash of its content and the boxes it
arrived in.  gdbm allows one writer, so the file is opened briefly each time.

The sender chooses the Message-ID, so it is not trusted to be unique:
  same ID, same content      -> a repeat
  same ID, different content -> stored under a new ID; the old one is then
                                ambiguous and must not be acted on

Run "python3 mail_store.py list [n]" to see the newest external messages.
"""
import base64
import hashlib
import importlib.util
import os
import sys
import time
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path


def _load_gdata():
    """By file path: a Google package also called gdata is installed on pomelo."""
    for base in (Path(__file__).resolve().parent.parent, Path('/home/claude')):
        source = base / 'gdata-server' / 'gdata.py'
        if source.is_file():
            spec = importlib.util.spec_from_file_location('gdata_store', source)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError('gdata-server/gdata.py not found beside this repository')


gdata = _load_gdata()

STORE = Path(os.environ.get('ENVOY_MAIL_STORE', Path.home() / 'Mail' / 'envoy-messages.gdbm'))
EXTERNAL = 'INBOX'


@contextmanager
def opened(path=None, tries=50, wait=0.2):
    for attempt in range(tries):
        try:
            db = gdata.gdata_local(str(path or STORE))
            break
        except gdata.GDataLockedError:
            if attempt == tries - 1:
                raise
            time.sleep(wait)
    try:
        yield db
    finally:
        db.close()


def normalise_id(mid: str) -> str:
    mid = (mid or '').strip().strip('<>').strip()
    return f'<{mid}>' if mid else ''


def content_hash(raw: bytes) -> str:
    """Hash of subject, body and attachments; delivery headers do not count."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    digest = hashlib.sha256(str(msg.get('Subject', '')).strip().encode('utf-8', 'replace'))
    for part in msg.walk():
        if part.is_multipart():
            continue
        payload = (part.get_payload(decode=True) or b'').replace(b'\r\n', b'\n').rstrip()
        for item in (part.get_content_type().encode(), str(part.get_filename() or '').encode(), payload):
            digest.update(b'\0%d\0' % len(item))
            digest.update(item)
    return digest.hexdigest()


def _with_id(raw: bytes, new_id: str, original: str) -> bytes:
    msg = BytesParser(policy=policy.compat32).parsebytes(raw)
    del msg['Message-ID']
    msg['Message-ID'] = new_id
    if original:
        del msg['X-Original-Message-ID']
        msg['X-Original-Message-ID'] = original
    return msg.as_bytes()


def check(raw: bytes, box: str, path=None) -> dict:
    """
    Classify a message without storing it: status is new, repeat or clash.
    'raw' in the result is what should be delivered (ID added or replaced).
    """
    digest = content_hash(raw)
    msg = BytesParser(policy=policy.compat32).parsebytes(raw)
    mid = normalise_id(str(msg.get('Message-ID', '')))
    if not mid:
        mid = f'<noid-{digest[:24]}@envoy>'
        raw = _with_id(raw, mid, '')
    result = {'status': 'new', 'id': mid, 'original': '', 'hash': digest, 'raw': raw}
    with opened(path) as db:
        entry = db.get(mid)
        if entry and entry['hash'] != digest:
            new_id = f'<dup-{digest[:16]}.{mid[1:-1]}>'
            result.update(status='clash', id=new_id, original=mid, raw=_with_id(raw, new_id, mid))
            entry = db.get(new_id)
        if entry and box in entry['boxes']:
            result['status'] = 'repeat'
    return result


def commit(result: dict, box: str, path=None) -> None:
    """Record a checked message; call once it has been delivered."""
    with opened(path) as db:
        entry = db.get(result['id']) or {
            'hash': result['hash'], 'boxes': {}, 'clashes': [], 'original': result['original'],
            'raw': base64.b64encode(result['raw']).decode('ascii'),
        }
        entry['boxes'].setdefault(box, time.time())
        db[result['id']] = entry
        if result['original']:
            first = db[result['original']]
            if result['id'] not in first['clashes']:
                first['clashes'].append(result['id'])
                db[result['original']] = first


def resolve(mid: str, path=None):
    """('ok', raw), ('missing', None) or ('ambiguous', [ids])."""
    mid = normalise_id(mid)
    with opened(path) as db:
        entry = db.get(mid) if mid else None
        if not entry:
            return 'missing', None
        if entry['clashes']:
            return 'ambiguous', [mid] + entry['clashes']
        return 'ok', base64.b64decode(entry['raw'])


def newest_external(count: int = 10, path=None) -> list:
    """(id, date, from, subject) of the latest external messages."""
    with opened(path) as db:
        found = []
        for key in db.keys():
            if key.startswith('<'):
                entry = db[key]
                if EXTERNAL in entry['boxes']:
                    found.append((entry['boxes'][EXTERNAL], key, entry['raw']))
    rows = []
    for _, key, raw in sorted(found, reverse=True)[:count]:
        msg = BytesParser(policy=policy.default).parsebytes(base64.b64decode(raw), headersonly=True)
        rows.append((key, str(msg.get('Date', '')), str(msg.get('From', '')), str(msg.get('Subject', ''))))
    return rows


def index_external(client, notify=None, limit: int = 200, path=None) -> int:
    """Store INBOX messages not yet seen.  Reads only: flags are not changed."""
    client.select_folder(EXTERNAL)
    conn = client.connection
    validity = (conn.response('UIDVALIDITY')[1] or [b'0'])[0].decode()
    mark = f'uid:{EXTERNAL}:{validity}'
    with opened(path) as db:
        last = db.get(mark, 0)
    status, data = conn.uid('search', None, f'UID {last + 1}:*')
    uids = sorted(int(u) for u in data[0].split() if int(u) > last) if status == 'OK' else []
    done = 0
    for uid in uids[:limit]:
        status, data = conn.uid('fetch', str(uid), '(BODY.PEEK[])')
        if status != 'OK' or not data or not isinstance(data[0], tuple):
            continue
        result = check(data[0][1], EXTERNAL, path)
        if result['status'] != 'repeat':
            commit(result, EXTERNAL, path)
            done += 1
            if result['status'] == 'clash' and notify:
                notify(result)
        with opened(path) as db:
            db[mark] = uid
    return done


if __name__ == '__main__':
    if sys.argv[1:2] != ['list']:
        sys.exit('usage: mail_store.py list [n]')
    for row in newest_external(int(sys.argv[2]) if len(sys.argv) > 2 else 10):
        print('\n  '.join(row))
