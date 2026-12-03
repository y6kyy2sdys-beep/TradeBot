#!/usr/bin/env python3
"""WAYNE GUARDIAN – PostToolUse-Audit für Claude Code.

Schreibt nach jedem Werkzeugaufruf eine Zeile nach ~/Library/Logs/ClaudeGuardian/audit.jsonl:
Zeit, Sitzung, Werkzeug, gekürzte Eingabe (Zugangsdaten-Muster maskiert), Ergebnisstatus.
Die Sandbox verhindert, dass Bash-Befehle von Claude die Datei ändern; Edit/Write darauf sind gesperrt.
Das Audit blockiert nie (Exit 0 auch bei Fehlern), damit ein volles Laufwerk die Arbeit nicht stoppt.

Nur Standardbibliothek. Installiert root-eigen unter /Library/Application Support/ClaudeCode/guardian/.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

LOG_DIR = Path.home() / "Library" / "Logs" / "ClaudeGuardian"
MAX_BYTES = 20 * 1024 * 1024          # danach wird auf audit.jsonl.1 rotiert
SECRET_PATTERNS = [
    r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}",
    r"sk-ant-[A-Za-z0-9_\-]{10,}", r"sk-[A-Za-z0-9]{20,}",
    r"xox[abprs]-[A-Za-z0-9\-]{10,}", r"AKIA[0-9A-Z]{16}",
    r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b",                      # Telegram-Bot-Token
    r"(?i)(bearer|token|authorization)[\"'=:\s]+[A-Za-z0-9_\-\.]{16,}",
    r"\b[0-9a-fA-F]{48,}\b",                                  # lange Hex-Geheimnisse (Commit-SHAs mit 40 Zeichen bleiben lesbar)
    r"AIza[0-9A-Za-z_\-]{30,}",                               # Google-/YouTube-API-Schlüssel
]
_SECRET = re.compile("|".join(f"(?:{p})" for p in SECRET_PATTERNS))


def mask(text: str) -> str:
    return _SECRET.sub("[maskiert]", text or "")


def summary(tool: str, inp: dict) -> str:
    if not isinstance(inp, dict):
        return str(inp)
    for key in ("command", "file_path", "notebook_path", "url", "pattern", "query", "path"):
        if inp.get(key):
            return f"{key}={inp[key]}"
    return json.dumps(inp, ensure_ascii=False)


def status(resp) -> str:
    if isinstance(resp, dict):
        if resp.get("is_error") or resp.get("isError") or resp.get("interrupted"):
            return "fehler"
        if resp.get("returnCodeInterpretation") or resp.get("exitCode") not in (None, 0):
            return f"exit {resp.get('exitCode')}"
    return "ok"


def write(entry: dict) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    f = LOG_DIR / "audit.jsonl"
    if f.exists() and f.stat().st_size > MAX_BYTES:
        f.replace(LOG_DIR / "audit.jsonl.1")
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    try:
        f.chmod(0o600)
    except OSError:
        pass


def main() -> int:
    try:
        data = json.load(sys.stdin)
        tool = data.get("tool_name", "")
        write({
            "zeit": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "art": "aufruf",
            "sitzung": data.get("session_id"),
            "agent": data.get("agent_id") or data.get("agent_type"),
            "cwd": data.get("cwd"),
            "werkzeug": tool,
            "eingabe": mask(summary(tool, data.get("tool_input") or {}))[:2000],
            "status": status(data.get("tool_response")),
        })
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
