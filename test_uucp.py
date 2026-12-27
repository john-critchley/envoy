import inspect

import pytest

import orchestrator
from uucp_addr import uucp_target
from uucp_inbox import move_new


@pytest.mark.parametrize('addr,want', [
    ('kelp!john', 'john@kelp'), ('pomelo!john', 'john@pomelo'),
    ('john@kelp', 'john@kelp'), ('John@Kelp.critchley.biz', 'john@kelp'),
    ('kelp!macmini!john', 'john%macmini@kelp'), ('pomelo!radagast!john', 'john@radagast'),
    ('john@critchley.biz', None), ('a@example.com', None), ('evil!john', None),
    ('john@kelp.example.com', None), ('john', None),
])
def test_target(addr, want):
    assert uucp_target(addr) == want


def test_move_keeps_message_until_appended(tmp_path):
    for d in ('new', 'cur'):
        (tmp_path / d).mkdir()
    (tmp_path / 'new' / 'm1').write_bytes(b'Subject: x\n\ny\n')

    class Down:
        def append(self, *a):
            raise OSError

    with pytest.raises(OSError):
        move_new(Down(), tmp_path)
    assert (tmp_path / 'new' / 'm1').exists()

    got = []

    class Up:
        def append(self, folder, data):
            got.append((folder, data))

    assert move_new(Up(), tmp_path) == 1
    assert got == [('UUCP', b'Subject: x\n\ny\n')] and not list((tmp_path / 'new').iterdir())


@pytest.mark.parametrize('park,flags', [(True, '(\\Seen)'), (False, '')])
def test_continuation_goes_only_to_trusted_folder(park, flags):
    got = []

    class Conn:
        def append(self, folder, flg, when, data):
            got.append((folder, flg))

    class Client:
        connection = Conn()

    orchestrator.send_continuation_email(
        {'message_id': '<a@pomelo>', 'subject': 's', 'from': 'john@kelp'}, 1, 1, '', [], [],
        park=park, client=Client())
    assert got == [('UUCP', flags)]


def test_trusted_folder_is_the_default():
    for fn in (orchestrator.main, orchestrator.run_daemon):
        assert inspect.signature(fn).parameters['folder'].default == 'UUCP'
