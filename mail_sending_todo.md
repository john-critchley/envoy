# Mail Sending Todo (Deliverability)

Goal: improve inbox placement reliability for Hotmail/Outlook while keeping Envoy behavior stable.

## Checklist

- [x] Confirm current failure mode from real headers
  - Inbox examples still show `dmarc=fail` and `dkim=none`; delivery currently depends on trust/reputation.
  - Junked probe was delivered but not polled by popit3 because it landed outside Inbox.

- [x] Keep sender identity stable for loop tests
  - Use `From: Envoy <envoy@critchley.biz>` for loop probes.
  - Avoid ad-hoc sender identities like `probe@critchley.biz` for deliverability checks.

- [x] Improve routing for `envoy_test@critchley.biz`
  - Prefer Brevo relay for this recipient to reduce dependence on local forwarding path.

- [x] Add deterministic Envoy-like probe sender
  - New script sends with Envoy identity, proper `Message-ID`, optional thread headers, and FQDN EHLO.

- [x] Run live verification probe
  - Token `envoy-loop-20260401T215210Z` arrived in `responses/new/2c983991.eml`.
  - popit3 logs show `envoy_test@critchley.biz` processed during polling.

- [ ] Verify DNS auth state on authoritative nameservers
  - Check SPF TXT exists and matches intended provider setup.
  - Check DKIM selector records are present and valid.
  - Keep DMARC policy at monitoring (`p=none`) until DKIM/SPF alignment is confirmed.

- [ ] Infrastructure follow-up (highest impact)
  - Ensure DKIM signing is active for production outbound path.
  - Move toward DMARC alignment (`From: critchley.biz` signed by critchley.biz).

- [ ] Post-auth tightening
  - After confirming stable DKIM alignment, raise DMARC policy from `p=none` to `p=quarantine` (then potentially `p=reject`) in staged steps.
