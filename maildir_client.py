"""
The part of IMAPClient that the orchestrator uses, over a local Maildir++.

The trusted folder is the root of the Maildir; other folders are .Name under it.
Only Envoy can write here, which is why saved state found in it may be trusted.
There is no external INBOX: it is always empty.

Flags live in the file name (":2,<letters>"): S seen, T deleted, F flagged,
a = $EnvoyAnalysed.
"""
import imaplib
import os
import re
import secrets
import time
from datetime import datetime
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path

from uucp_addr import TRUSTED_FOLDER

ROOT = Path(os.environ.get('ENVOY_MAILDIR', Path.home() / 'Mail' / 'envoy'))
DEFAULT_FOLDERS = (TRUSTED_FOLDER, 'Done', 'Sent', 'Active')
_FLAGS = {'\\Seen': 'S', '\\Deleted': 'T', '\\Flagged': 'F', '$EnvoyAnalysed': 'a'}
_FOLDER_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9 _-]{0,63}')
# Not a credential: _TOKEN splits an IMAP SEARCH string into words and quoted strings.
_TOKEN = re.compile(r'"((?:\\.|[^"\\])*)"|(\S+)')
Error = imaplib.IMAP4.error


def _flags(path: Path) -> set:
    name, sep, letters = path.name.partition(':2,')
    return set(letters) if sep else set()


def _with_flags(path: Path, letters: set) -> Path:
    base = path.name.partition(':2,')[0]
    new = path.parent.parent / 'cur' / f'{base}:2,{"".join(sorted(letters))}'
    path.rename(new)
    return new


class MaildirClient:
    def __init__(self, root=None, use_ssl=False):
        # A host name (from code written for IMAP) is ignored.
        self.root = Path(root) if root and os.sep in str(root) else ROOT
        self.current_folder = None
        self.files = []
        self.connection = self          # callers use client.connection.fetch/append
        for folder in DEFAULT_FOLDERS:
            self.create_folder(folder)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass

    # ---- folders
    def _path(self, folder: str) -> Path:
        if folder == TRUSTED_FOLDER:
            return self.root
        if folder.upper() == 'INBOX' or not _FOLDER_NAME.fullmatch(folder):
            raise Error(f'no such folder: {folder}')
        return self.root / f'.{folder}'

    def create_folder(self, folder: str):
        for sub in ('tmp', 'new', 'cur'):
            (self._path(folder) / sub).mkdir(parents=True, exist_ok=True, mode=0o700)

    def list_folders(self):
        extra = sorted(p.name[1:] for p in self.root.glob('.*') if (p / 'cur').is_dir())
        return [TRUSTED_FOLDER] + [f for f in extra if f != TRUSTED_FOLDER]

    def _scan(self, folder: str):
        base = self._path(folder)
        found = [p for sub in ('new', 'cur') for p in (base / sub).iterdir() if not p.name.startswith('.')]
        return sorted(found, key=lambda p: p.name)

    def select_folder(self, folder: str = TRUSTED_FOLDER):
        if folder.upper() == 'INBOX':          # external mail is not available
            self.files = []
        else:
            if not (self._path(folder) / 'cur').is_dir():
                raise Error(f'no such folder: {folder}')
            self.files = self._scan(folder)
        self.current_folder = folder
        return 'OK', len(self.files)

    # ---- messages
    def _file(self, message_id) -> Path:
        index = int(message_id) - 1
        if not 0 <= index < len(self.files) or self.files[index] is None:
            raise Error(f'no such message: {message_id!r}')
        return self.files[index]

    def search(self, criteria: str = 'ALL'):
        tests = _parse(criteria)
        found = []
        for number, path in enumerate(self.files, 1):
            if path is not None and all(test(path) for test in tests):
                found.append(str(number).encode())
        return found

    def fetch(self, message_id, parts: str = '(RFC822)'):
        path = self._file(message_id)
        raw = path.read_bytes()
        if 'HEADER.FIELDS' in parts:
            names = re.search(r'HEADER\.FIELDS \(([^)]*)\)', parts).group(1).upper().split()
            msg = BytesParser(policy=policy.compat32).parsebytes(raw, headersonly=True)
            lines = [f'{k}: {" ".join(str(v).split())}' for k, v in msg.items() if k.upper() in names]
            letters = _flags(path)
            flags = ' '.join(name for name, letter in _FLAGS.items() if letter in letters)
            return 'OK', [(f'{int(message_id)} (FLAGS ({flags}))'.encode(),
                           ('\r\n'.join(lines) + '\r\n\r\n').encode()), b')']
        if 'PEEK' not in parts:
            self.set_flags(message_id, ['\\Seen'])
        return raw

    def _change(self, message_id, flags, add: bool):
        path = self._file(message_id)
        letters = {_FLAGS[f] for f in flags if f in _FLAGS}
        current = _flags(path)
        self.files[int(message_id) - 1] = _with_flags(path, current | letters if add else current - letters)

    def set_flags(self, message_id, flags):
        self._change(message_id, flags, True)

    def clear_flags(self, message_id, flags):
        self._change(message_id, flags, False)

    def delete_message(self, message_id):
        self._change(message_id, ['\\Deleted'], True)

    def expunge(self):
        for i, path in enumerate(self.files):
            if path is not None and 'T' in _flags(path):
                path.unlink()
                self.files[i] = None

    def append(self, folder: str, *args):
        """append(folder, bytes) or, as imaplib, append(folder, flags, date, bytes)."""
        raw = args[-1]
        flags = args[0] if len(args) == 3 else ''
        base = self._path(folder)
        if not (base / 'cur').is_dir():
            raise Error(f'no such folder: {folder}')
        name = f'{time.time_ns():020d}.{os.getpid()}.{secrets.token_hex(4)}'
        tmp = base / 'tmp' / name
        tmp.write_bytes(raw)
        letters = ''.join(sorted(_FLAGS[f] for f in _FLAGS if f in (flags or '')))
        tmp.rename(base / 'cur' / f'{name}:2,{letters}')
        return 'OK', []

    def move_message(self, message_id, destination_folder: str):
        path = self._file(message_id)
        self.append(destination_folder, '(\\Seen)' if 'S' in _flags(path) else '', None, path.read_bytes())
        self.delete_message(message_id)

    # ---- waiting for mail
    def _unseen(self):
        return {p.name.partition(':2,')[0] for p in self._scan(self.current_folder or TRUSTED_FOLDER)
                if 'S' not in _flags(p)}

    def idle_start(self):
        self._before = self._unseen()

    def idle_check(self, timeout: float = 1680.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._unseen() - self._before:
                return True
            time.sleep(2)
        return False

    def idle_done(self):
        pass


def _parse(criteria: str) -> list:
    """IMAP SEARCH terms, all of which must hold.  Anything unknown is an error."""
    tokens = [re.sub(r'\\(.)', r'\1', q) if q or not w else w for q, w in _TOKEN.findall(criteria)]
    tests = []
    flag_words = {'SEEN': ('S', True), 'UNSEEN': ('S', False), 'FLAGGED': ('F', True),
                  'UNFLAGGED': ('F', False), 'DELETED': ('T', True), 'UNDELETED': ('T', False)}

    def headers(path):
        return BytesParser(policy=policy.default).parsebytes(path.read_bytes(), headersonly=True)

    def header_has(name, value):
        return lambda p: value.lower() in str(headers(p).get(name, '')).lower()

    def on(path):
        try:
            return parsedate_to_datetime(str(headers(path).get('Date', ''))).date()
        except (TypeError, ValueError):
            return None

    def day(text):
        return datetime.strptime(text, '%d-%b-%Y').date()

    try:
        while tokens:
            word = tokens.pop(0).upper()
            if word == 'ALL':
                continue
            if word in flag_words:
                letter, wanted = flag_words[word]
                tests.append(lambda p, l=letter, w=wanted: (l in _flags(p)) == w)
            elif word in ('KEYWORD', 'UNKEYWORD'):
                letter = _FLAGS.get(tokens.pop(0), '?')
                tests.append(lambda p, l=letter, w=word == 'KEYWORD': (l in _flags(p)) == w)
            elif word == 'HEADER':
                name = tokens.pop(0)
                tests.append(header_has(name, tokens.pop(0)))
            elif word in ('FROM', 'TO', 'CC', 'SUBJECT'):
                tests.append(header_has(word, tokens.pop(0)))
            elif word in ('TEXT', 'BODY'):
                value = tokens.pop(0).lower().encode()
                tests.append(lambda p, v=value: v in p.read_bytes().lower())
            elif word == 'SINCE':
                limit = day(tokens.pop(0))
                tests.append(lambda p, d=limit: on(p) is not None and on(p) >= d)
            elif word == 'BEFORE':
                limit = day(tokens.pop(0))
                tests.append(lambda p, d=limit: on(p) is not None and on(p) < d)
            else:
                raise Error(f'unsupported search term: {word}')
    except (IndexError, ValueError) as e:
        raise Error(f'bad search: {criteria!r}: {e}')
    return tests
