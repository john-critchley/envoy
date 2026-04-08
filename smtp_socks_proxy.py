#!/usr/bin/env python3
"""
smtp_socks_proxy.py — SMTP proxy with SOCKS5 fallback

Listens on localhost:10025. For each message received from Postfix:
  1. Looks up MX records for the destination domain
  2. For each MX, tries direct TCP delivery first (fast timeout)
  3. If direct fails, retries the same MX via SOCKS5 (localhost:1080 → noodle)

This lets Postfix send mail normally when the local IP has good PTR records,
and fall back transparently through noodle's AWS IP when ZoneEdit rejects us.

Postfix config:
  /etc/postfix/transport:   critchley.biz smtp:[localhost]:10025
  /etc/postfix/main.cf:     transport_maps = hash:/etc/postfix/transport

Usage:
  python3 smtp_socks_proxy.py [--listen-port 10025] [--socks-port 1080]
"""

import asyncio
import logging
import re
import smtplib
import socks
import dns.resolver
import argparse
from concurrent.futures import ThreadPoolExecutor

# Defaults — override via command-line
LISTEN_HOST = '127.0.0.1'
LISTEN_PORT = 10025
SOCKS_HOST  = '127.0.0.1'
SOCKS_PORT  = 1080
EHLO_NAME   = 'pomelo.critchley.biz'
DIRECT_TIMEOUT = 10   # seconds before giving up on direct TCP
SOCKS_TIMEOUT  = 30

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s smtp-socks-proxy %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
log = logging.getLogger('smtp-socks-proxy')
executor = ThreadPoolExecutor(max_workers=4)

_ADDR_RE = re.compile(r'<([^>]*)>', re.ASCII)


def _extract_addr(token: str) -> str:
    """Pull address from 'MAIL FROM:<addr> PARAMS' or bare '<addr>'."""
    m = _ADDR_RE.search(token)
    return m.group(1) if m else token.strip()


def _lookup_mx(domain: str) -> list:
    """Return [(priority, hostname), ...] sorted by priority."""
    try:
        records = dns.resolver.resolve(domain, 'MX')
        result = sorted((r.preference, str(r.exchange).rstrip('.')) for r in records)
        log.info(f"MX {domain}: {result}")
        return result
    except Exception as e:
        log.warning(f"MX lookup failed for {domain}: {e} — trying A record")
        return [(10, domain)]


def _try_direct(mx: str, sender: str, rcpts: list, data: bytes) -> None:
    """Deliver via direct TCP. Raises on any failure."""
    log.info(f"  direct → {mx}:25")
    smtp = smtplib.SMTP(mx, 25, timeout=DIRECT_TIMEOUT)
    try:
        smtp.ehlo(EHLO_NAME)
        if smtp.has_extn('starttls'):
            smtp.starttls()
            smtp.ehlo(EHLO_NAME)
        smtp.sendmail(sender, rcpts, data)
    finally:
        try: smtp.quit()
        except Exception: pass


def _try_socks(mx: str, sender: str, rcpts: list, data: bytes) -> None:
    """Deliver via SOCKS5 proxy. Raises on any failure."""
    # microsocks on noodle cannot resolve hostnames — pre-resolve to IPv4 here.
    import socket as _socket
    mx_ip = _socket.gethostbyname(mx)
    log.info(f"  SOCKS5 → {mx} ({mx_ip}):25 via {SOCKS_HOST}:{SOCKS_PORT}")
    sock = socks.socksocket()
    sock.set_proxy(socks.SOCKS5, SOCKS_HOST, SOCKS_PORT)
    sock.settimeout(SOCKS_TIMEOUT)
    sock.connect((mx_ip, 25))
    smtp = smtplib.SMTP()
    smtp.sock = sock
    smtp.file = sock.makefile('rb')
    code, msg = smtp.getreply()
    if code != 220:
        sock.close()
        raise smtplib.SMTPConnectError(code, msg)
    try:
        smtp.ehlo(EHLO_NAME)
        if smtp.has_extn('starttls'):
            smtp.starttls()
            smtp.ehlo(EHLO_NAME)
        smtp.sendmail(sender, rcpts, data)
    finally:
        try: smtp.quit()
        except Exception: pass


def deliver(sender: str, rcpts: list, data: bytes) -> str | None:
    """
    Attempt delivery. For each MX: try direct first, then SOCKS5.
    Returns None on success, error string on total failure.
    """
    domain = rcpts[0].split('@')[-1]
    mx_list = _lookup_mx(domain)
    last_err = None
    for _prio, mx in mx_list:
        for label, fn in [('direct', _try_direct), ('SOCKS5', _try_socks)]:
            try:
                fn(mx, sender, rcpts, data)
                log.info(f"Delivered via {label} to {mx}")
                return None
            except Exception as e:
                log.warning(f"  {label} to {mx} failed: {e}")
                last_err = str(e)
    return last_err


class _SMTPProtocol(asyncio.Protocol):
    """Minimal SMTP server: accept one message from Postfix, deliver it."""

    def __init__(self, loop):
        self.loop = loop
        self.transport = None
        self.buf = b''
        self.in_data = False
        self.delivering = False   # True while _deliver() task is running
        self.quit_pending = False # QUIT arrived while delivery was in progress
        self.sender = ''
        self.rcpts = []
        self.data_lines = []

    def connection_made(self, transport):
        self.transport = transport
        self._send(f"220 {EHLO_NAME} ESMTP smtp-socks-proxy\r\n")

    def connection_lost(self, exc):
        pass

    def _send(self, text: str):
        self.transport.write(text.encode())

    def data_received(self, chunk: bytes):
        self.buf += chunk
        while b'\r\n' in self.buf:
            line, self.buf = self.buf.split(b'\r\n', 1)
            self._handle(line)

    def _handle(self, line: bytes):
        # While delivery is running, only allow QUIT (buffered) and ignore all else.
        if self.delivering:
            if line.decode(errors='replace').strip().upper() == 'QUIT':
                self.quit_pending = True
            return

        if self.in_data:
            if line == b'.':
                self.in_data = False
                self.delivering = True
                self.loop.create_task(self._deliver())
            else:
                self.data_lines.append((line[1:] if line.startswith(b'..') else line) + b'\r\n')
            return

        raw = line.decode(errors='replace').strip()
        cmd = raw.upper()

        if cmd.startswith('EHLO') or cmd.startswith('HELO'):
            # No PIPELINING: keeps Postfix synchronous so QUIT can't race the DATA response.
            self._send(f"250-{EHLO_NAME}\r\n250-8BITMIME\r\n250 SIZE 20971520\r\n")
        elif cmd.startswith('MAIL FROM'):
            self.sender = _extract_addr(raw[9:])
            self._send("250 OK\r\n")
        elif cmd.startswith('RCPT TO'):
            self.rcpts.append(_extract_addr(raw[7:]))
            self._send("250 OK\r\n")
        elif cmd == 'DATA':
            self._send("354 End data with <CR><LF>.<CR><LF>\r\n")
            self.in_data = True
            self.data_lines = []
        elif cmd == 'QUIT':
            self._send("221 Bye\r\n")
            self.transport.close()
        elif cmd == 'RSET':
            self.sender, self.rcpts, self.data_lines = '', [], []
            self._send("250 OK\r\n")
        elif cmd.startswith('NOOP'):
            self._send("250 OK\r\n")
        elif cmd.startswith('VRFY') or cmd.startswith('EXPN'):
            self._send("252 Cannot verify\r\n")
        else:
            self._send("502 Command not implemented\r\n")

    async def _deliver(self):
        data   = b''.join(self.data_lines)
        sender = self.sender
        rcpts  = list(self.rcpts)
        log.info(f"Delivering from=<{sender}> to={rcpts} ({len(data)} bytes)")
        try:
            err = await self.loop.run_in_executor(executor, deliver, sender, rcpts, data)
        except Exception as e:
            err = str(e)
        if err:
            log.error(f"Delivery failed: {err}")
            self._send(f"450 Temporary failure: {err[:100]}\r\n")
        else:
            self._send("250 OK: delivered\r\n")
        # Reset for next message on same connection
        self.sender, self.rcpts = '', []
        self.delivering = False
        # Now it's safe to honour a buffered QUIT
        if self.quit_pending:
            self.quit_pending = False
            self._send("221 Bye\r\n")
            self.transport.close()


async def _run(listen_port: int, socks_port: int):
    global LISTEN_PORT, SOCKS_PORT
    LISTEN_PORT = listen_port
    SOCKS_PORT  = socks_port
    loop = asyncio.get_running_loop()
    server = await loop.create_server(
        lambda: _SMTPProtocol(loop),
        LISTEN_HOST, LISTEN_PORT,
        reuse_address=True,
    )
    log.info(f"Listening on {LISTEN_HOST}:{LISTEN_PORT}, SOCKS5 at {SOCKS_HOST}:{SOCKS_PORT}")
    async with server:
        await server.serve_forever()


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='SMTP proxy with SOCKS5 fallback')
    ap.add_argument('--listen-port', type=int, default=LISTEN_PORT)
    ap.add_argument('--socks-port',  type=int, default=SOCKS_PORT)
    args = ap.parse_args()
    asyncio.run(_run(args.listen_port, args.socks_port))
