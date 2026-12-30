import pytest

from maildir_client import MaildirClient

MSG = (b'From: John <john@pomelo>\nTo: envoy\nSubject: Garden notes\nDate: Wed, 30 Dec 2026 10:00:00 +0000\n'
       b'Message-ID: <a@pomelo>\n\nbody\n')


def test_search_flags_move_and_delete(tmp_path):
    c = MaildirClient(tmp_path / 'm')
    c.append('UUCP', MSG)
    c.append('UUCP', MSG.replace(b'<a@', b'<b@'))
    c.select_folder('UUCP')
    assert len(c.search('UNSEEN UNKEYWORD $EnvoyAnalysed')) == 2
    assert c.search('HEADER Message-ID "<b@pomelo>"') == [b'2']
    assert c.search('FROM "john" SUBJECT "garden" SINCE 30-Dec-2026') == [b'1', b'2']
    assert c.fetch(b'1', '(BODY.PEEK[])').startswith(b'From:') and len(c.search('UNSEEN')) == 2
    c.fetch(b'1')
    assert c.search('UNSEEN') == [b'2']
    c.move_message(b'2', 'Done')
    c.expunge()
    c.select_folder('Done')
    assert len(c.search('ALL')) == 1
    c.select_folder('UUCP')
    assert len(c.search('ALL')) == 1


def test_no_external_inbox_and_unknown_terms(tmp_path):
    c = MaildirClient(tmp_path / 'm')
    c.select_folder('INBOX')
    assert c.search('ALL') == []
    for bad in ('../x', 'a/b', '.hidden'):
        with pytest.raises(c.__module__ and Exception):
            c.create_folder(bad)
    with pytest.raises(Exception):
        c.search('OR SEEN FLAGGED')
