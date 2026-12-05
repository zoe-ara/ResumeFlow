#!/bin/sh
set -eu

if [ -z "${NOVNC_PASSWORD:-}" ]; then
  echo "NOVNC_PASSWORD is required" >&2
  exit 1
fi

mkdir -p /run/resume-inbox /data/browser-profile /data/resumes
# A prior container instance's Chromium can leave these behind on an abrupt
# stop/restart; left in place, the new Chromium refuses to start at all.
rm -f /data/browser-profile/SingletonLock /data/browser-profile/SingletonSocket /data/browser-profile/SingletonCookie
x11vnc -storepasswd "$NOVNC_PASSWORD" /run/resume-inbox/vnc.pass >/dev/null
chmod 600 /run/resume-inbox/vnc.pass
exec /usr/bin/supervisord -c /opt/resume-inbox/docker/supervisord.conf
