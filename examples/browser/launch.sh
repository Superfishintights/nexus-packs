#!/bin/sh
# Only the example page and runtime files are visible to this temporary browser.
set -eu
PATH=/usr/bin:/bin
exec bwrap --unshare-all --die-with-parent --new-session --clearenv \
    --ro-bind /usr/bin /usr/bin --ro-bind /usr/lib /usr/lib --ro-bind-try /usr/lib64 /usr/lib64 \
    --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 --symlink usr/bin /bin \
    --ro-bind /usr/share/fonts /usr/share/fonts --ro-bind /etc/fonts /etc/fonts \
    --ro-bind "$1" /node_modules --ro-bind "$(dirname "$0")/fixture.ts" /fixture.ts \
    --tmpfs /tmp --dev /dev --proc /proc --chdir /tmp \
    --setenv PATH /usr/bin --setenv HOME /tmp \
    -- /usr/bin/node /node_modules/@playwright/mcp/cli.js --headless --isolated --no-webmcp \
       --browser chromium --executable-path /usr/lib/chromium/chromium --init-page /fixture.ts
