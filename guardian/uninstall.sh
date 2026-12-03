#!/bin/bash
# WAYNE GUARDIAN – Rücknahme (führt der EIGENTÜMER aus):
#     sudo bash guardian/uninstall.sh
# Entfernt managed-settings.json und den Wächter. Das Audit-Protokoll bleibt erhalten.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo ausführen: sudo bash guardian/uninstall.sh"; exit 1; }
DEST="/Library/Application Support/ClaudeCode"
read -r -p "WAYNE GUARDIAN wirklich entfernen? [j/N] " ok
[ "$ok" = "j" ] || { echo "Abgebrochen."; exit 1; }
if [ -e "$DEST/managed-settings.json" ]; then
  mv "$DEST/managed-settings.json" "$DEST/managed-settings.json.entfernt-$(date +%Y%m%d-%H%M%S)"
fi
rm -rf "$DEST/guardian"
echo "Entfernt. Claude-App neu starten. Sicherungen liegen in: $DEST"
