#!/usr/bin/env bash
set -euo pipefail
chgrp budugu-backup-export /var/backups/budugu
chmod 0750 /var/backups/budugu
find /var/backups/budugu -maxdepth 1 -type f -name 'budugu-*.tar.gz.gpg' -exec chgrp budugu-backup-export {} + -exec chmod 0640 {} +
