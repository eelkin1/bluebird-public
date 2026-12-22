#!/bin/bash
# Security updates for ntfy, in place, so the phone's subscription survives. Runs as root when the program leaves an order in
# /opt/minute/ntfy.want (signed with the update key). It only ever installs a newer official release whose checksum matches,
# and puts the old one back if the new one doesn't answer.
set -euo pipefail
read -r V H < /opt/minute/ntfy.want
[[ "$V" =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ && "$H" =~ ^[0-9a-f]{64}$ ]]
HAVE=$(dpkg-query -W -f='${Version}' ntfy)
echo "$HAVE" > /var/lib/ntfy-version
dpkg --compare-versions "$V" gt "$HAVE" || exit 0
cd /root
curl -fsSL --retry 5 -o ntfy-new.deb "https://github.com/binwiederhier/ntfy/releases/download/v$V/ntfy_${V}_linux_amd64.deb"
echo "$H  ntfy-new.deb" | sha256sum -c
well() { for _ in 1 2 3 4 5 6; do sleep 5; curl -fsS -m 5 http://127.0.0.1:2586/v1/health | grep -q true && return 0; done; return 1; }
if dpkg --force-confold -i ntfy-new.deb && systemctl restart ntfy && well; then
  mv ntfy-new.deb ntfy.deb
  echo "$V" > /var/lib/ntfy-version
else
  dpkg --force-confold --force-downgrade -i ntfy.deb
  systemctl restart ntfy
  echo "$HAVE (put back: $V didn't answer)" > /var/lib/ntfy-version
fi
