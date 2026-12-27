#!/bin/sh
# Set up the envoy mailbox on pomelo.  Run as john; safe to run again.
#   mail to envoy  ->  alias john+envoy  ->  ~/.forward+envoy  ->  ~/Mail/envoy/
set -e
cd "$(dirname "$0")"
PATH=$PATH:/usr/sbin
export XDG_RUNTIME_DIR=/run/user/$(id -u)

mkdir -p "$HOME/Mail/envoy/new" "$HOME/Mail/envoy/cur" "$HOME/Mail/envoy/tmp"
chmod 700 "$HOME/Mail" "$HOME/Mail/envoy"
echo "$HOME/Mail/envoy/" > "$HOME/.forward+envoy"
chmod 600 "$HOME/.forward+envoy"

[ -f /etc/aliases.pre-envoy ] || sudo cp -p /etc/aliases /etc/aliases.pre-envoy
case "$(postconf -h recipient_delimiter)" in
  '') sudo postconf -e recipient_delimiter=+ ;;
  +) ;;
  *) echo "unexpected recipient_delimiter"; exit 1 ;;
esac
grep -q '^envoy:' /etc/aliases || echo 'envoy: john+envoy' | sudo tee -a /etc/aliases >/dev/null
sudo newaliases
# No mail from the network: only local submission and rmail (UUCP).
if [ "$(postconf -h inet_interfaces)" != loopback-only ]; then
  sudo postconf -e inet_interfaces=loopback-only
  sudo systemctl restart postfix
fi
# pomelo calls bacon directly; kelp and radagast are already in uucp_transport.
grep -q '^bacon ' /etc/postfix/transport || {
  echo 'bacon uucp-mail:bacon' | sudo tee -a /etc/postfix/transport >/dev/null
  sudo postmap /etc/postfix/transport
}
sudo postfix reload 2>&1 | tail -1

mkdir -p "$HOME/.config/systemd/user"
cp envoy-daemon.service envoy-uucp-inbox.service envoy-uucp-inbox.path envoy-uucp-inbox.timer "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now envoy-daemon envoy-uucp-inbox.path envoy-uucp-inbox.timer
systemctl --user restart envoy-daemon
