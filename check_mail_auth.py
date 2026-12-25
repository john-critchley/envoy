#!/usr/bin/env python3
"""Mail authentication diagnostics for a domain.

Checks SPF, DMARC, and DKIM selectors using both recursive DNS and
authoritative nameservers.
"""

import argparse
import subprocess
import sys
from typing import List


def run_cmd(args: List[str]) -> str:
    try:
        proc = subprocess.run(args, check=True, capture_output=True, text=True)
        return proc.stdout.strip()
    except subprocess.CalledProcessError as exc:
        return (exc.stdout or "").strip()


def dig_short_txt(name: str, ns: str = "") -> List[str]:
    cmd = ["dig", "+short"]
    if ns:
        cmd.append(f"@{ns}")
    cmd.extend(["TXT", name])
    out = run_cmd(cmd)
    return [line.strip() for line in out.splitlines() if line.strip()]


def dig_ns(domain: str) -> List[str]:
    out = run_cmd(["dig", "+short", "NS", domain])
    return [line.strip().rstrip(".") for line in out.splitlines() if line.strip()]


def print_section(title: str) -> None:
    print(f"\n=== {title} ===")


def print_records(label: str, records: List[str]) -> None:
    if not records:
        print(f"{label}: <none>")
        return
    print(f"{label}:")
    for rec in records:
        print(f"  {rec}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Check SPF/DKIM/DMARC DNS records")
    ap.add_argument("--domain", default="critchley.biz", help="Domain to inspect")
    ap.add_argument(
        "--selectors",
        default="brevo1,brevo2,default,selector1,selector2,mail,envoy",
        help="Comma-separated DKIM selectors",
    )
    args = ap.parse_args()

    domain = args.domain.strip().lower()
    selectors = [s.strip() for s in args.selectors.split(",") if s.strip()]

    print(f"Domain: {domain}")
    ns_list = dig_ns(domain)
    print_records("Authoritative NS", ns_list)

    print_section("Recursive DNS")
    root_txt = dig_short_txt(domain)
    dmarc_txt = dig_short_txt(f"_dmarc.{domain}")
    print_records(f"TXT {domain}", root_txt)
    print_records(f"TXT _dmarc.{domain}", dmarc_txt)
    for sel in selectors:
        host = f"{sel}._domainkey.{domain}"
        print_records(f"TXT {host}", dig_short_txt(host))

    if ns_list:
        for ns in ns_list:
            print_section(f"Authoritative DNS @{ns}")
            print_records(f"TXT {domain}", dig_short_txt(domain, ns))
            print_records(f"TXT _dmarc.{domain}", dig_short_txt(f"_dmarc.{domain}", ns))
            for sel in selectors:
                host = f"{sel}._domainkey.{domain}"
                print_records(f"TXT {host}", dig_short_txt(host, ns))

    print_section("Quick Summary")
    spf = [r for r in root_txt if "v=spf1" in r.lower()]
    dmarc = [r for r in dmarc_txt if "v=dmarc1" in r.lower()]
    print("SPF found:" if spf else "SPF found: NO")
    for rec in spf:
        print(f"  {rec}")
    print("DMARC found:" if dmarc else "DMARC found: NO")
    for rec in dmarc:
        print(f"  {rec}")

    dkim_hits = 0
    for sel in selectors:
        host = f"{sel}._domainkey.{domain}"
        recs = dig_short_txt(host)
        if recs:
            dkim_hits += 1
            print(f"DKIM selector present: {host}")
    if dkim_hits == 0:
        print("DKIM selectors present: none found from recursive DNS")

    return 0


if __name__ == "__main__":
    sys.exit(main())
