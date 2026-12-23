#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
install -d -m 0755 /opt/whodrey-deploy
install -d -m 0700 /etc/whodrey-deploy /var/lib/whodrey-deploy
install -m 0755 deploy.py configure.py git-askpass /opt/whodrey-deploy/
install -m 0644 whodrey-deploy.service whodrey-deploy.timer whodrey-tunnel.service /etc/systemd/system/
systemctl daemon-reload
echo 'Installed controller. Configure credentials before enabling the timer.'

