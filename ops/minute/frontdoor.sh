#!/bin/bash
# Keeps the web server in front of the alerts (Caddy) current. Ubuntu's own copy is years old, so this takes Caddy's own packages,
# lets the nightly updates include them, and lets the machine restart itself at a quiet hour when an update needs it.
# Runs as root: at first boot, and from Google's startup script when a builder runs `python -m bb.minuteserver front`.
# Running it twice changes nothing. If the new Caddy doesn't answer, the old one goes back.
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive
KEY=65760C51EDEA2017CEA2CA15155B6D79CA56EA34          # the key Caddy signs its packages with
FROM=https://dl.cloudsmith.io/public/caddy/stable
RESTART_UTC="08:45"                                   # 3:45 am Eastern, 4:45 in summer
WAIT="${FRONT_WAIT:-120}"                             # tries, 5 seconds apart: a first boot still has its certificate to fetch

say() { echo "FRONT $(date -u +%FT%TZ) $*" | tee /var/lib/front-door > /dev/ttyS0; echo "FRONT $*"; }
apt() { apt-get -q -y -o DPkg::Lock::Timeout=900 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "$@"; }
have() { dpkg-query -W -f='${Version}' caddy; }
host() { grep -oE '^[0-9a-z.-]+\.sslip\.io' /etc/caddy/Caddyfile | head -1; }
# Through the front door, as the phone does it: the certificate, the alert program and ntfy.
well() {
  local h n; h=$(host); [ -n "$h" ] || return 1
  for ((n = 0; n < $1; n++)); do
    curl -fsS -m 10 --resolve "$h:443:127.0.0.1" "https://$h/minute/health" 2>/dev/null | grep -Eq '"ok": ?true' &&
      curl -fsS -m 10 --resolve "$h:443:127.0.0.1" "https://$h/v1/health" 2>/dev/null | grep -Eq '"healthy": ?true' && return 0
    sleep 5
  done
  return 1
}

OLD=$(have)
say "start caddy=$OLD kernel=$(uname -r)"
well "$WAIT" || { say "stopped: the server wasn't healthy before the change, so nothing was changed"; exit 1; }

cat > /etc/apt/apt.conf.d/52bluebird <<EOF
Unattended-Upgrade::Origins-Pattern { "origin=cloudsmith/caddy/stable"; };
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-WithUsers "true";
Unattended-Upgrade::Automatic-Reboot-Time "$RESTART_UTC";
Dpkg::Options { "--force-confdef"; "--force-confold"; };
EOF

T=$(mktemp -d)
curl -fsSL --retry 5 -o "$T/key.asc" "$FROM/gpg.key" || { say "stopped: Caddy's key didn't download"; exit 1; }
GOT=$(gpg --homedir "$T" --show-keys --with-colons "$T/key.asc" 2>/dev/null | awk -F: '$1=="pub"{p=1} $1=="fpr"&&p{print $10; p=0}')
[ "$GOT" = "$KEY" ] || { say "stopped: Caddy's key isn't the expected one"; exit 1; }
cd "$T" && apt update >/dev/null && apt download "caddy=$OLD" >/dev/null || { say "stopped: no copy of the old Caddy to go back to"; exit 1; }
BACK=$(ls "$T"/caddy_*.deb)

install -m 644 "$T/key.asc" /usr/share/keyrings/caddy-stable.asc
echo "deb [signed-by=/usr/share/keyrings/caddy-stable.asc] $FROM/deb/debian any-version main" > /etc/apt/sources.list.d/caddy-stable.list
# That address may only ever supply Caddy, never replace another package.
printf 'Package: *\nPin: origin dl.cloudsmith.io\nPin-Priority: -1\n\nPackage: caddy\nPin: origin dl.cloudsmith.io\nPin-Priority: 900\n' > /etc/apt/preferences.d/caddy-stable
chmod 644 /etc/apt/sources.list.d/caddy-stable.list /etc/apt/preferences.d/caddy-stable

if apt update && apt install caddy && caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && systemctl restart caddy && well 24; then
  systemctl enable caddy unattended-upgrades apt-daily.timer apt-daily-upgrade.timer 2>/dev/null
  SRC=$(apt-cache policy | grep -c 'o=cloudsmith/caddy/stable')
  RULE=$(unattended-upgrade --dry-run --debug 2>&1 | grep -c 'origin=cloudsmith/caddy/stable')
  say "done caddy=$(have) was=$OLD nightly=$([ "$SRC" -gt 0 ] && [ "$RULE" -gt 0 ] && echo yes || echo "NO(source=$SRC,rule=$RULE)") restart=$(apt-config dump | grep -c 'Automatic-Reboot "true"')@$RESTART_UTC waiting=$([ -e /run/reboot-required ] && echo yes || echo no)"
else
  rm -f /etc/apt/sources.list.d/caddy-stable.list /etc/apt/preferences.d/caddy-stable
  dpkg --force-confold --force-downgrade -i "$BACK"
  systemctl restart caddy
  if well 24; then say "put back caddy=$(have): the new one didn't answer"; else say "FAILED caddy=$(have): the old one is back and doesn't answer"; fi
  exit 1
fi
