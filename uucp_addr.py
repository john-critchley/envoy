"""Addresses of our own hosts, reached by UUCP mail (bang paths)."""
from typing import Optional

UUCP_HOSTS = ('pomelo', 'kelp', 'bacon', 'radagast', 'macmini')
ENVOY_UUCP_FROM = 'Envoy <envoy@pomelo>'   # i.e. pomelo!envoy
# The only mailbox whose mail Envoy acts on. Fed by UUCP mail (and Envoy's own
# continuations); internet mail stays in INBOX, which Envoy only reads.
TRUSTED_FOLDER = 'UUCP'


def uucp_target(addr: str) -> Optional[str]:
    """
    Return the address to hand to the local Postfix for an internal host, or
    None if addr is not one of ours.

    Accepts host!user, a!b!user (relayed by a) and user@host[.critchley.biz].
    """
    addr = addr.strip().lower()
    if '!' in addr:
        parts = addr.split('@')[0].split('!')
        if not all(parts) or parts[0] not in UUCP_HOSTS:
            return None
        if parts[0] == 'pomelo' and len(parts) > 2:
            parts = parts[1:]
        local = parts[-1] + ''.join('%' + hop for hop in reversed(parts[1:-1]))
        return f'{local}@{parts[0]}'
    local, sep, domain = addr.rpartition('@')
    if not sep or not local:
        return None
    host = domain[:-len('.critchley.biz')] if domain.endswith('.critchley.biz') else domain
    return f'{local}@{host}' if host in UUCP_HOSTS else None


def is_envoy(addr: str) -> bool:
    """True for any address that reaches Envoy, so it cannot mail itself."""
    addr = addr.strip().lower()
    if '!' in addr:
        user = addr.split('@')[0].split('!')[-1]
    else:
        user, _, domain = addr.partition('@')
        host = domain[:-len('.critchley.biz')] if domain.endswith('.critchley.biz') else domain
        if domain and domain != 'critchley.biz' and host not in UUCP_HOSTS:
            return False
    return user.split('%')[0].split('+')[0] == 'envoy'
