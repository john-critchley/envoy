#!/usr/bin/python3
"""
Acquire an SMTP refresh token for Envoy's outbound mail via Office365 XOAUTH2.

Run this once, then add the printed netrc entry to ~/.netrc (chmod 600).
Envoy reads credentials from machine 'smtp.office365.com' in ~/.netrc.
"""
import argparse, sys
import msal


class TokenManager:
    def __init__(self, client_id, user, authority="https://login.microsoftonline.com/consumers",
                 scope="https://outlook.office.com/SMTP.Send"):
        self.client_id = client_id
        self.user = user
        self.authority = authority
        self.scope = scope
        self.app = msal.PublicClientApplication(client_id, authority=authority)

    def get_device_flow_url_and_code(self):
        flow = self.app.initiate_device_flow(scopes=[self.scope])
        if "user_code" not in flow:
            raise Exception(f"Failed to start device flow: {flow}")
        return flow

    def acquire_token_by_device_flow(self, flow):
        result = self.app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise Exception(result.get("error_description", result))
        return result

    def format_netrc_entry(self, refresh_token):
        return (
            f"machine smtp.office365.com\n"
            f"  login {self.user}\n"
            f"  account MSAL:{self.client_id}\n"
            f"  password {refresh_token}"
        )


def main_cli(client_id='60da67f7-5fde-4e85-baf3-ab28d0c8e034',
             user='jsr_critchley@hotmail.com',
             authority="https://login.microsoftonline.com/consumers",
             scope="https://outlook.office.com/SMTP.Send"):
    try:
        tm = TokenManager(client_id, user, authority, scope)
        flow = tm.get_device_flow_url_and_code()
        print(flow["message"])  # URL + code to paste in browser

        result = tm.acquire_token_by_device_flow(flow)
        rt = result.get("refresh_token")
        if not rt:
            sys.exit("No refresh_token returned.")

        print("\n# Add this to ~/.netrc (chmod 600):\n")
        print(tm.format_netrc_entry(rt))
        print()
    except Exception as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Acquire SMTP refresh token for Envoy (Office365 XOAUTH2).")
    ap.add_argument("--client-id", default="60da67f7-5fde-4e85-baf3-ab28d0c8e034")
    ap.add_argument("--user", default="jsr_critchley@hotmail.com")
    ap.add_argument("--authority", default="https://login.microsoftonline.com/consumers")
    ap.add_argument("--scope", default="https://outlook.office.com/SMTP.Send")
    ns = ap.parse_args()
    main_cli(**vars(ns))
