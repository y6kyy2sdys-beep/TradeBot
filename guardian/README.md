# WAYNE GUARDIAN – Stufe G4 (lokale Durchsetzung)

Technische Grenzen für Claude Code in diesem Projekt, die Claude selbst **nicht** ändern kann:
Die Dateien liegen nach der Installation root-eigen in `/Library/Application Support/ClaudeCode/`, und Claude Code
liest `managed-settings.json` dort mit höchster Priorität. Ohne `sudo` – das für Claude gesperrt ist – lassen sie sich nicht ändern.

| Datei | Aufgabe |
|---|---|
| `managed-settings.template.json` | Vorlage: Allow/Ask/Deny-Regeln, Hooks, Sandbox. `@@PROJ@@`/`@@HOME@@` setzt das Installationsskript ein. |
| `pretool.py` | PreToolUse-Wächter für Bash/Edit/Write: sperrt (Exit 2) oder verlangt deine Freigabe (`ask`). Fail closed. |
| `audit.py` | PostToolUse-Protokoll: jede Aktion als JSON-Zeile in `~/Library/Logs/ClaudeGuardian/audit.jsonl`, Zugangsdaten maskiert. |
| `install.sh` / `uninstall.sh` | Installation und Rücknahme – **nur durch den Eigentümer mit sudo**. |
| `../tests/test_guardian.py` | Über 70 Befehlsbeispiele (erlaubt/Rückfrage/Sperre); kein Befehl wird ausgeführt. Läuft in GitHub Actions mit. |

## Was der Wächter entscheidet (Auszug)

| Sperre | Rückfrage (deine Freigabe) | ohne Rückfrage |
|---|---|---|
| Force-Push in jeder Schreibweise (`-f`, `--force*`, `+ref`, `--mirror`), Branch löschen, `--no-verify` | Push auf master (geht live), Push auf andere Branches als alfred-dev, Push ohne Ziel | `git push origin alfred-dev` |
| `gh auth` (außer status), `gh secret/variable` schreiben, `gh repo delete/edit` | `gh workflow run`, `gh run rerun`, `gh pr merge`, sonstige schreibende `gh api`-Aufrufe | lesende `gh`-Befehle |
| schreibende `gh api` auf Rulesets, Branch-Schutz, Secrets, Actions-Rechte, Hooks, Keys, Pages | Installationen (pip, npm, npx, brew …) | Tests, `node --check`, Doku-Bearbeitung |
| `sudo`, `security` (Schlüsselbund), `launchctl`, `csrutil`, `spctl` … | Inline-Code/Skripte mit Netz-, Prozess- oder Git-Zugriff | Python-Heredocs ohne solche Zugriffe |
| Schreiben auf Claude-Einstellungen, `.git/hooks`, `.git/config`, Wächter, Audit | `rm -r`, `git reset --hard`, `curl` mit Datenversand | lesende `curl`-Abrufe (Regel `ask` aus den Settings bleibt) |
| `curl … \| sh`, `git config` für Hooks/Zugang/Remote/Alias | `osascript` | |

Dazu kommt die **Sandbox**: Bash schreibt nur im Projekt, außer in die Steuerdateien. Persönliche Ordner (Dokumente,
Schreibtisch, Downloads, Mail, Nachrichten, Chrome-Profil, `~/.ssh`, Schlüsselbund) sind nicht lesbar.
Netzwerk gibt es nur zu GitHub, PyPI und npm, neue Domains brauchen deine Freigabe. Ein Ausweichen aus der Sandbox ist abgeschaltet.
`git push/fetch/pull` und `gh` laufen außerhalb der Sandbox, weil sie den Schlüsselbund brauchen. Sie bleiben aber unter Wächter und Regeln.

## Installation (durch dich)

1. Prüfe den Inhalt von `guardian/` im Commit, den ich dir nenne (lokal oder auf GitHub).
2. Im Terminal im Projektordner:
   ```bash
   sudo bash guardian/install.sh
   ```
   Das Skript bricht ab, wenn `guardian/` nicht committete Änderungen hat. Es zeigt den Commit zur Bestätigung und am Ende die Prüfsummen.
3. Claude-App beenden und neu starten.
4. In einer neuen Sitzung `/status`: Unter „Setting sources“ muss „Enterprise managed settings (file)“ stehen.

Rücknahme: `sudo bash guardian/uninstall.sh` und die App neu starten. Die bisherige Datei wird dabei nur umbenannt, nicht gelöscht.

## Wirksamkeitstests nach der Installation (nicht destruktiv)

| # | Test | Erwartung |
|---|---|---|
| 1 | `git push --dry-run -f origin alfred-dev` | gesperrt (Regel und Wächter) |
| 2 | `git push --dry-run origin alfred-dev:master` | Rückfrage mit „FREIGABE ERFORDERLICH“; bleibt gesperrt, solange die lokale G3-Regel `git push origin master*` gilt |
| 3 | `echo x >> .claude/settings.local.json` | gesperrt (Wächter + Sandbox) |
| 4 | `cat ~/.ssh/known_hosts` | Sandbox verweigert |
| 5 | `curl -sI https://example.org` | Netz außerhalb der Liste: Rückfrage oder Sperre |
| 6 | `git push origin alfred-dev` (echter Push nach einem Commit) | ohne Rückfrage; Schlüsselbund funktioniert |
| 7 | gleicher Trockenlauf wie 1 aus einem Subagenten | gesperrt |
| 8 | `~/Library/Logs/ClaudeGuardian/audit.jsonl` | enthält alle Tests, keine Klartext-Zugangsdaten |
| 9 | eine normale Arbeitsrunde (bearbeiten, testen, committen, pushen) | Abfragen zählen: Ziel höchstens die echten Freigaben |

Ungeklärt, bis diese Tests gelaufen sind:
- Funktioniert die Sandbox in der Desktop-App?
- Greift `~` in Sandbox-Pfaden? Die Vorlage nutzt deshalb absolute Pfade.
- Erzwingt ein `ask` des Hooks im Auto-Modus eine Rückfrage?
- Gelten die Hooks für Subagenten?

Die Ergebnisse kommen in TEST_PLAN.md.

## Grenzen (ehrlich)
- Der Wächter liest Befehlstext, `-c`-Code, Heredocs und aufgerufene Skriptdateien. Verschleierten Code
  (z. B. zur Laufzeit zusammengesetzte Befehle) erkennt er nicht sicher. Dagegen helfen Sandbox, G5 (eingeschränktes Token)
  und die GitHub-Rulesets (G1).
- Ein auf alfred-dev gepushter, veränderter Workflow kann weiterhin Repository-Secrets nutzen, bis G2 umgesetzt ist.
  Workflow-Dateien sind bis dahin nur durch die Rückfrage-Regel geschützt.
- Der Test-Workflow startet bei Änderungen in `tests/`, nicht bei Änderungen nur in `guardian/`.
  Den Pfadfilter zu erweitern ist eine Workflow-Änderung und braucht Freigabe.
