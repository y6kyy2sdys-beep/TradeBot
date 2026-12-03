#!/bin/bash
# WAYNE GUARDIAN – Installation (führt der EIGENTÜMER aus, nicht Claude):
#     sudo bash guardian/install.sh
# Kopiert Wächter und Audit root-eigen nach /Library/Application Support/ClaudeCode/guardian/
# und erzeugt daraus managed-settings.json. Claude kann diese Dateien ohne sudo nicht ändern.
# Nichts wird heruntergeladen, nichts außerhalb der genannten Pfade verändert.
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo ausführen: sudo bash guardian/install.sh"; exit 1; }
USER_NAME="${SUDO_USER:?Bitte über sudo aus dem eigenen Benutzerkonto starten}"
USER_HOME=$(dscl . -read "/Users/$USER_NAME" NFSHomeDirectory | awk '{print $2}')
SRC=$(cd "$(dirname "$0")" && pwd)
PROJ=$(dirname "$SRC")
DEST="/Library/Application Support/ClaudeCode"

# 1. Nur einen sauberen, committeten Stand installieren (Schutz gegen nachträgliche Änderungen)
if ! sudo -u "$USER_NAME" git -C "$PROJ" diff --quiet HEAD -- guardian/; then
  echo "ABBRUCH: guardian/ hat nicht committete Änderungen. Erst prüfen und committen."; exit 1
fi
COMMIT=$(sudo -u "$USER_NAME" git -C "$PROJ" rev-parse --short HEAD)
echo "Installiere WAYNE GUARDIAN aus Commit $COMMIT"
echo "Projekt: $PROJ"
read -r -p "Stimmt der Commit mit dem geprüften Stand überein? [j/N] " ok
[ "$ok" = "j" ] || { echo "Abgebrochen."; exit 1; }

# 2. Vorherigen Stand sichern
if [ -e "$DEST/managed-settings.json" ]; then
  cp -p "$DEST/managed-settings.json" "$DEST/managed-settings.json.vorher-$(date +%Y%m%d-%H%M%S)"
fi

# 3. Dateien root-eigen ablegen
install -d -o root -g wheel -m 755 "$DEST" "$DEST/guardian"
install -o root -g wheel -m 755 "$SRC/pretool.py" "$DEST/guardian/pretool.py"
install -o root -g wheel -m 755 "$SRC/audit.py" "$DEST/guardian/audit.py"
TMP=$(mktemp)
sed -e "s#@@PROJ@@#$PROJ#g" -e "s#@@HOME@@#$USER_HOME#g" "$SRC/managed-settings.template.json" > "$TMP"
/usr/bin/python3 -I -m json.tool "$TMP" > /dev/null
install -o root -g wheel -m 644 "$TMP" "$DEST/managed-settings.json"
rm -f "$TMP"

# 4. Audit-Ordner (gehört dem Benutzer, weil die Hooks als Benutzer laufen; die Sandbox sperrt ihn für Claudes Befehle)
install -d -o "$USER_NAME" -g staff -m 700 "$USER_HOME/Library/Logs/ClaudeGuardian"

echo
echo "Fertig. Prüfsummen:"
shasum -a 256 "$DEST/guardian/pretool.py" "$DEST/guardian/audit.py" "$DEST/managed-settings.json"
echo
echo "Nächster Schritt: Claude-App neu starten, dann in einer Sitzung /status – 'Setting sources' muss"
echo "'Enterprise managed settings (file)' zeigen. Danach Wirksamkeitstests laut guardian/README.md."
