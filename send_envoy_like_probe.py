#!/usr/bin/env python3
"""
Send an Envoy-like SMTP probe directly to a destination MX.

Default behavior is tuned for critchley.biz loop testing:
- FQDN EHLO
- Stable From identity: Envoy <envoy@critchley.biz>
- RFC-style Date and Message-ID with critchley.biz domain
- Optional In-Reply-To / References

Example:
  python3 send_envoy_like_probe.py \
      --to envoy_test@critchley.biz \
      --token envoy-loop-$(date -u +%Y%m%dT%H%M%SZ)
"""

import argparse
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid


def build_message(args: argparse.Namespace) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = args.from_addr
    msg["To"] = args.to
    msg["Subject"] = args.subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="critchley.biz")
    if args.in_reply_to:
        msg["In-Reply-To"] = args.in_reply_to
    if args.references:
        msg["References"] = args.references
    body = args.body
    if args.token:
        body = f"{body}\n\nToken: {args.token}\n"
    msg.set_content(body)
    return msg


def send_message(args: argparse.Namespace, msg: EmailMessage) -> None:
    with smtplib.SMTP(args.server, args.port, timeout=30) as smtp:
        smtp.ehlo(args.ehlo)
        smtp.send_message(msg)


def main() -> int:
    p = argparse.ArgumentParser(description="Send Envoy-like probe email")
    p.add_argument("--server", default="mx-caprica.zoneedit.com", help="SMTP server hostname")
    p.add_argument("--port", type=int, default=25, help="SMTP server port")
    p.add_argument("--ehlo", default="pomelo.critchley.biz", help="EHLO name")
    p.add_argument("--from-addr", default="Envoy <envoy@critchley.biz>", help="From header")
    p.add_argument("--to", required=True, help="Recipient email address")
    p.add_argument("--subject", default="[ENVOY-LOOP-PROBE] Envoy-like probe", help="Subject")
    p.add_argument("--body", default="Envoy-like loop probe message.", help="Body text")
    p.add_argument("--token", default="", help="Optional token to include in body")
    p.add_argument("--in-reply-to", default="", help="Optional In-Reply-To message-id")
    p.add_argument("--references", default="", help="Optional References header")
    args = p.parse_args()

    msg = build_message(args)
    send_message(args, msg)

    print("Sent Envoy-like probe")
    print(f"  Server: {args.server}:{args.port}")
    print(f"  EHLO: {args.ehlo}")
    print(f"  From: {msg['From']}")
    print(f"  To: {msg['To']}")
    print(f"  Subject: {msg['Subject']}")
    print(f"  Message-ID: {msg['Message-ID']}")
    if args.token:
        print(f"  Token: {args.token}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
