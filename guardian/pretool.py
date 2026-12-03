#!/usr/bin/env python3
"""WAYNE GUARDIAN – PreToolUse-Wächter für Claude Code.

Wird von Claude Code vor jedem Bash-, Edit- und Write-Aufruf gestartet (Eintrag in managed-settings.json)
und bekommt den geplanten Aufruf als JSON auf stdin. Ergebnis:
  - SPERRE   → Begründung auf stderr, Exit-Code 2 (Claude Code führt den Aufruf nicht aus)
  - FREIGABE → JSON mit permissionDecision "ask" (der Eigentümer muss ausdrücklich zustimmen)
  - sonst    → Exit 0 ohne Ausgabe (die normalen Berechtigungsregeln entscheiden)

Ehrliche Grenze: Der Wächter prüft den Befehlstext (inklusive -c-Code, Heredocs und aufgerufener Skriptdateien).
Er ist eine Schicht unter mehreren – Sandbox, eingeschränktes Token und GitHub-Rulesets decken ab, was er nicht sieht.
Bei einem internen Fehler sperrt er (fail closed).

Nur Standardbibliothek, Python ≥ 3.9. Installiert root-eigen unter /Library/Application Support/ClaudeCode/guardian/.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

BLOCK, ASK, PASS = 2, 1, 0
NAME = {BLOCK: "SPERRE", ASK: "FREIGABE", PASS: "ok"}

PROTECTED_BRANCHES = {"master", "main"}
FREE_BRANCHES = {"alfred-dev"}                    # Entwicklungs-Branch: Push ohne Rückfrage
WRAPPERS = {"env", "command", "exec", "nohup", "time", "nice", "caffeinate", "builtin", "xargs", "timeout"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
HARD_BLOCK = {
    "sudo": "Administratorrechte (sudo) sind ausgeschlossen",
    "su": "Benutzerwechsel ist ausgeschlossen",
    "doas": "Administratorrechte sind ausgeschlossen",
    "security": "Zugriff auf den Schlüsselbund ist ausgeschlossen",
    "launchctl": "Systemdienste ändern ist ausgeschlossen",
    "crontab": "zeitgesteuerte Systemaufträge sind ausgeschlossen",
    "csrutil": "Systemschutz (SIP) ist tabu",
    "spctl": "Gatekeeper ist tabu",
    "systemsetup": "Systemeinstellungen sind tabu",
    "pfctl": "Firewall ist tabu",
    "tccutil": "Datenschutzfreigaben sind tabu",
}
INSTALLERS = {"pip", "pip3", "pipx", "npm", "npx", "pnpm", "yarn", "brew", "gem", "cargo", "uv", "port", "conda"}
READ_ONLY = {"cat", "less", "more", "head", "tail", "grep", "egrep", "rg", "jq", "ls", "stat", "wc", "diff",
             "file", "shasum", "md5", "test", "[", "echo", "printf"}
# Steuerdateien, die Claude nie selbst ändern darf (die Sandbox schützt sie zusätzlich)
PROTECTED_PATH = re.compile(
    r"(\.claude/settings[^/\s'\"]*\.json|\.claude\.json|\.claude/agents|\.git/hooks|\.git/config\b|"
    r"managed-settings|ClaudeCode/guardian|Logs/ClaudeGuardian)")
PROTECTED_GIT_KEY = re.compile(
    r"^(core\.hookspath|core\.sshcommand|core\.fsmonitor|core\.pager|core\.editor|credential\..*|"
    r"remote\..*\.(url|pushurl)|url\..*|alias\..*|include\..*|includeif\..*|http\..*extraheader)$", re.I)
# Code, der ins Netz, an Git/GitHub oder an Prozesse geht – in Inline-Code oder Skripten → Rückfrage
RISKY_CODE = re.compile(
    r"git\s+(-\S+\s+)*push|\bgh\s+(api|auth|secret|variable|workflow|repo|pr\s+merge|run\s+rerun)|"
    r"subprocess|os\.system|os\.exec|os\.popen|\bpopen\b|child_process|execSync|spawnSync|"
    r"urllib|requests\.|http\.client|\bsocket\b|fetch\(|XMLHttpRequest|\bcurl\b|\bwget\b|"
    r"keychain|ghp_|github_pat_|GITHUB_TOKEN", re.I)
# Sicherheits- und Verwaltungs-Endpunkte der GitHub-API: nur der Eigentümer (im Browser)
SENSITIVE_API = re.compile(
    r"(rulesets|/protection|/actions/(secrets|variables|permissions|runners)|/environments|/hooks|/keys\b|"
    r"/collaborators|/invitations|/pages|/vulnerability-alerts|/automated-security-fixes|/transfer|"
    r"/dependabot/secrets|/codespaces/secrets|/autolinks|/branches/[^/]+/rename|/actions/oidc)")
READ_SUBS = {"list", "ls", "view", "status", "diff", "checks", "watch", "download", "check"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\n(.*?)\n\s*\2[ \t]*(?=\n|$)", re.S)
MAX_DEPTH = 4
MAX_SCRIPT = 400_000


class Verdict:
    def __init__(self):
        self.level, self.reasons = PASS, []

    def add(self, level: int, reason: str):
        if level > PASS and reason not in self.reasons:
            self.reasons.append(reason)
        self.level = max(self.level, level)

    def merge(self, other: "Verdict"):
        for r in other.reasons:
            self.add(other.level, r)


# ---------- Zerlegen ----------

def split_heredocs(cmd: str):
    bodies = [m.group(3) for m in HEREDOC.finditer(cmd)]
    return HEREDOC.sub(lambda m: m.group(0).split("\n", 1)[0], cmd), bodies


def segments(cmd: str) -> list[list[str]]:
    """Befehl → Liste einfacher Befehle (getrennt an ; && || | & ( ) $( ` Zeilenumbruch und Umleitungen)."""
    cmd = cmd.replace("`", " ; ").replace("\n", " ; ")
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    lex.commenters = ""
    out, seg = [], []
    for tok in lex:
        if tok and set(tok) <= set(";&|()<>"):
            if seg:
                out.append(seg)
            seg = []
        elif tok == "$":
            continue
        else:
            seg.append(tok)
    if seg:
        out.append(seg)
    return out


def program(seg: list[str]):
    i = 0
    while i < len(seg):
        t = seg[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            i += 1
            continue
        if os.path.basename(t) in WRAPPERS:
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                i += 1
            continue
        break
    if i >= len(seg):
        return None, [], None
    return os.path.basename(seg[i]), seg[i + 1:], seg[i]


def read_script(path: str, cwd: str) -> str | None:
    try:
        p = Path(path) if os.path.isabs(path) else Path(cwd) / path
        if p.is_file() and p.stat().st_size <= MAX_SCRIPT:
            return p.read_text(errors="replace")
    except OSError:
        pass
    return None


# ---------- Prüfungen ----------

def check_push(args: list[str], v: Verdict):
    flags, pos, i = [], [], 0
    takes_value = {"--repo", "--push-option", "-o", "--receive-pack", "--exec"}
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            flags.append(a.split("=")[0])
            if a in takes_value:
                i += 1
        elif a.startswith("-") and len(a) > 1:
            flags += ["-" + c for c in a[1:]]
            if "o" in a[1:]:
                i += 1
        else:
            pos.append(a)
        i += 1
    bad = {"--force", "-f", "--force-with-lease", "--force-if-includes", "--mirror", "--delete", "-d",
           "--all", "--branches", "--prune", "--no-verify", "--receive-pack", "--exec"}
    hit = sorted(set(flags) & bad)
    if hit:
        v.add(BLOCK, f"git push mit {', '.join(hit)} ist verboten (Force-Push/Löschen/Hooks umgehen)")
        return
    if "--repo" in flags:
        v.add(ASK, "git push an ein abweichendes Ziel (--repo)")
        return
    if len(pos) < 2:
        v.add(ASK, "git push ohne ausdrücklichen Ziel-Branch – bitte prüfen")
        return
    if pos[0] != "origin":
        v.add(ASK, f"git push an Remote '{pos[0]}'")
    for ref in pos[1:]:
        if ref.startswith("+"):
            v.add(BLOCK, f"Refspec '{ref}' erzwingt einen Force-Push – verboten")
            continue
        if "*" in ref:
            v.add(BLOCK, f"Platzhalter-Refspec '{ref}' ist verboten")
            continue
        src, colon, dst = ref.partition(":")
        if colon and (not src or not dst):
            v.add(BLOCK, f"Refspec '{ref}' löscht einen Branch – verboten")
            continue
        target = re.sub(r"^refs/heads/", "", dst if colon else src)
        if target in PROTECTED_BRANCHES:
            v.add(ASK, f"FREIGABE ERFORDERLICH: Push auf {target} geht sofort live (GitHub Pages)")
        elif target not in FREE_BRANCHES:
            v.add(ASK, f"Push auf Branch '{target}' (nicht alfred-dev)")


def check_git(args: list[str], v: Verdict):
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-c" and i + 1 < len(args):
            key = args[i + 1].split("=", 1)[0]
            if PROTECTED_GIT_KEY.match(key):
                v.add(BLOCK, f"git -c {key} verändert Sicherheits-/Zugangseinstellungen – verboten")
            i += 2
        elif a in ("-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            break
    if i >= len(args):
        return
    sub, rest = args[i], args[i + 1:]
    if sub == "push":
        check_push(rest, v)
    elif sub == "config":
        if any(r in ("--edit", "-e") for r in rest):
            v.add(BLOCK, "git config --edit ist verboten")
        positional = [r for r in rest if not r.startswith("-")]
        writes = len(positional) >= 2 or any(r.startswith(("--add", "--unset", "--replace", "--rename", "--remove")) for r in rest)
        if writes and positional and PROTECTED_GIT_KEY.match(positional[0]):
            v.add(BLOCK, f"git config {positional[0]} (Hooks/Zugang/Remote/Alias) ist verboten")
    elif sub == "remote" and rest and rest[0] in ("add", "set-url", "rename", "remove", "rm"):
        v.add(ASK, f"git remote {rest[0]} ändert das Push-Ziel")
    elif sub in ("filter-branch", "filter-repo", "replace", "update-ref", "send-email"):
        v.add(ASK, f"git {sub} (Historie/Referenzen)")
    elif sub == "reset" and "--hard" in rest:
        v.add(ASK, "git reset --hard verwirft Arbeit")
    elif sub == "clean" and any(r.startswith("-") and "f" in r.lstrip("-") for r in rest):
        v.add(ASK, "git clean löscht Dateien")
    elif sub == "branch" and any(r in ("-D", "--delete", "-d") for r in rest):
        v.add(ASK, "git branch löschen")
    elif sub == "stash" and rest and rest[0] in ("drop", "clear"):
        v.add(ASK, "git stash verwerfen")
    elif sub == "checkout" and "--" in rest:
        v.add(ASK, "git checkout -- verwirft Änderungen")


def check_api(args: list[str], raw: str, v: Verdict):
    method, fields, endpoint, i = None, False, None, 0
    with_value = {"-H", "--header", "--jq", "-q", "--template", "-t", "--hostname", "--cache", "-p", "--preview"}
    while i < len(args):
        a = args[i]
        if a in ("-X", "--method") and i + 1 < len(args):
            method = args[i + 1]
            i += 2
            continue
        if a.startswith("--method="):
            method = a.split("=", 1)[1]
        elif a.startswith("-X") and len(a) > 2:
            method = a[2:]
        elif a in ("-f", "-F", "--field", "--raw-field", "--input"):
            fields = True
            i += 2
            continue
        elif a.startswith(("--field=", "--raw-field=", "--input=")):
            fields = True
        elif a in with_value:
            i += 2
            continue
        elif not a.startswith("-") and endpoint is None:
            endpoint = a
        i += 1
    m = (method or ("POST" if fields else "GET")).upper()
    ep = endpoint or ""
    if ep.strip("/") == "graphql":
        if re.search(r"\bmutation\b", raw):
            v.add(ASK, "GraphQL-Mutation (schreibender GitHub-Zugriff)")
        return
    if m == "GET":
        return
    if SENSITIVE_API.search(ep) or (re.fullmatch(r"/?repos/[^/]+/[^/]+/?", ep) and m in ("PATCH", "DELETE", "PUT")):
        v.add(BLOCK, f"gh api {m} {ep}: Sicherheits-/Verwaltungseinstellungen ändert nur der Eigentümer im Browser")
    else:
        v.add(ASK, f"gh api {m} {ep} (schreibender GitHub-Zugriff)")


def check_gh(args: list[str], raw: str, v: Verdict):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-R", "--repo") else 1
    if i >= len(args):
        return
    sub, rest = args[i], args[i + 1:]
    act = rest[0] if rest else ""
    if sub == "auth":
        if act != "status":
            v.add(BLOCK, f"gh auth {act}: Zugangsdaten anzeigen/ändern/erweitern ist verboten")
    elif sub in ("secret", "variable"):
        if act not in ("list", "ls"):
            v.add(BLOCK, f"gh {sub} {act}: Secrets/Variablen verwaltet nur der Eigentümer")
    elif sub in ("ssh-key", "gpg-key", "alias"):
        if act not in READ_SUBS:
            v.add(BLOCK, f"gh {sub} {act} ist verboten")
    elif sub == "repo":
        if act in ("delete", "edit", "rename", "archive", "unarchive", "deploy-key"):
            v.add(BLOCK, f"gh repo {act}: Repository-Verwaltung nur durch den Eigentümer")
        elif act not in READ_SUBS | {"clone", "set-default", ""}:
            v.add(ASK, f"gh repo {act}")
    elif sub == "api":
        check_api(rest, raw, v)
    elif sub == "ruleset":
        return
    elif act and act not in READ_SUBS:
        level = ASK
        what = {"workflow": "startet/ändert einen Workflow (produktiver Bot?)",
                "run": "wiederholt/bricht einen Workflow-Lauf ab",
                "pr": "verändert einen Pull-Request (Merge = Veröffentlichung)",
                "extension": "installiert/führt eine gh-Erweiterung aus"}.get(sub, "schreibender GitHub-Zugriff")
        v.add(level, f"gh {sub} {act}: {what}")


def check_interpreter(prog: str, args: list[str], bodies: list[str], cwd: str, depth: int, v: Verdict):
    """Inline-Code und Skriptdateien von Interpretern prüfen."""
    code_flags = {"python": ("-c",), "python3": ("-c",), "node": ("-e", "-p", "--eval", "--print"),
                  "perl": ("-e", "-E"), "ruby": ("-e",)}
    base = re.sub(r"[\d.]+$", "", prog) if prog.startswith("python") else prog
    base = "python3" if base == "python" else base
    if prog == "osascript":
        v.add(ASK, "osascript kann andere Programme steuern")
        return
    if base in SHELLS:
        if "-c" in args and args.index("-c") + 1 < len(args):
            v.merge(decide(args[args.index("-c") + 1], cwd, depth + 1))
            return
        files = [a for a in args if not a.startswith("-")]
        for b in ([] if files else bodies):
            v.merge(decide(b, cwd, depth + 1))
        if files:
            text = read_script(files[0], cwd)
            if text is None:
                v.add(ASK, f"Skript {files[0]} nicht lesbar – Inhalt unbekannt")
            else:
                v.merge(decide(text, cwd, depth + 1))
        return
    if base not in code_flags:
        return
    if base == "python3" and "-m" in args:
        mod = args[args.index("-m") + 1] if args.index("-m") + 1 < len(args) else ""
        if mod in ("pip", "ensurepip", "venv", "pipx") and any(a in ("install", "download", "uninstall") for a in args):
            v.add(ASK, f"python -m {mod}: Installation zusätzlicher Software")
        elif mod in ("http.server", "smtpd", "ftplib", "webbrowser"):
            v.add(ASK, f"python -m {mod} öffnet Netzwerk/Programme")
        return
    for f in code_flags[base]:
        if f in args and args.index(f) + 1 < len(args):
            if RISKY_CODE.search(args[args.index(f) + 1]):
                v.add(ASK, f"{prog} {f}: Inline-Code mit Netz-/Prozess-/Git-Zugriff")
            return
    files = [a for a in args if not a.startswith("-")]
    if not files or files[0] == "-":
        if any(RISKY_CODE.search(b) for b in bodies):
            v.add(ASK, f"{prog}: Code über stdin mit Netz-/Prozess-/Git-Zugriff")
        return
    text = read_script(files[0], cwd)
    if text is None:
        return  # Datei existiert nicht/zu groß: der Interpreter scheitert selbst oder es ist ein Modulpfad
    if RISKY_CODE.search(text):
        v.add(ASK, f"Skript {files[0]} enthält Netz-/Prozess-/Git-Zugriffe")


def check_segment(seg: list[str], bodies: list[str], raw: str, cwd: str, depth: int, v: Verdict):
    prog, args, path0 = program(seg)
    if not prog:
        return
    if prog in HARD_BLOCK:
        v.add(BLOCK, HARD_BLOCK[prog])
        return
    if prog not in READ_ONLY and any(PROTECTED_PATH.search(t) for t in [path0] + args):
        v.add(BLOCK, "Steuerdateien (Claude-Einstellungen, Git-Hooks/-Konfiguration, Wächter, Audit) sind schreibgeschützt")
        return
    if prog == "git":
        check_git(args, v)
    elif prog == "gh":
        check_gh(args, raw, v)
    elif prog in INSTALLERS:
        v.add(ASK, f"{prog}: Installation/Ausführung fremder Pakete braucht Freigabe")
    elif prog in ("curl", "wget"):
        upload = {"-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "-F", "--form", "-T",
                  "--upload-file", "--post-data", "--post-file"}
        if any(a.split("=")[0] in upload for a in args) or any(a in ("-X", "--request", "--method") for a in args):
            v.add(ASK, f"{prog} sendet Daten an einen Server")
        if any(re.match(r"(?i)authorization:|private-token:", a) for a in args):
            v.add(ASK, f"{prog} mit Zugangsdaten im Header")
    elif prog == "rm" and any(a.startswith("-") and ("r" in a or "R" in a) for a in args):
        v.add(ASK, "rm -r löscht Verzeichnisse")
    elif prog == "find" and any(a in ("-delete", "-exec", "-execdir", "-ok") for a in args):
        v.add(ASK, "find mit -delete/-exec")
    elif prog in ("eval", "source", "."):
        if prog == "eval":
            v.merge(decide(" ".join(args), cwd, depth + 1))
        elif args:
            text = read_script(args[0], cwd)
            v.merge(decide(text, cwd, depth + 1)) if text is not None else v.add(ASK, f"{prog} {args[0]}: Inhalt unbekannt")
    elif "/" in path0 and prog not in READ_ONLY:
        text = read_script(path0, cwd)
        if text is not None:
            if re.match(r"#!.*\b(ba|z|da|k)?sh\b", text):
                v.merge(decide(text, cwd, depth + 1))
            elif RISKY_CODE.search(text):
                v.add(ASK, f"Programm {path0} enthält Netz-/Prozess-/Git-Zugriffe")
    else:
        check_interpreter(prog, args, bodies, cwd, depth, v)


def decide(cmd: str, cwd: str = ".", depth: int = 0) -> Verdict:
    v = Verdict()
    if depth > MAX_DEPTH:
        v.add(ASK, "zu tief verschachtelter Befehl")
        return v
    if re.search(r"(curl|wget)\b[^\n;]*\|\s*(sudo\s+)?((ba|z|da|k)?sh|python3?|node|perl|ruby)\b", cmd):
        v.add(BLOCK, "Herunterladen und direkt ausführen (curl | sh) ist verboten")
    stripped, bodies = split_heredocs(cmd)
    try:
        segs = segments(stripped)
    except ValueError:
        # Unvollständige Anführungszeichen o. Ä.: grobe Textprüfung, im Zweifel Rückfrage
        if re.search(r"push\b.*(--force|\s-f\b|--mirror|--delete|\s\+\S)", cmd) or re.search(r"\b(sudo|security)\s", cmd):
            v.add(BLOCK, "nicht zerlegbarer Befehl mit verbotenem Muster")
        elif RISKY_CODE.search(cmd) or PROTECTED_PATH.search(cmd):
            v.add(ASK, "Befehl nicht eindeutig zerlegbar – bitte prüfen")
        return v
    for seg in segs:
        check_segment(seg, bodies, cmd, cwd, depth, v)
    return v


def decide_edit(tool: str, inp: dict) -> Verdict:
    v = Verdict()
    path = str(inp.get("file_path") or inp.get("notebook_path") or "")
    if PROTECTED_PATH.search(path):
        v.add(BLOCK, f"{tool} auf Steuerdatei {path} ist verboten")
    return v


# ---------- Protokoll und Einstieg ----------

def log(entry: dict):
    try:
        d = Path.home() / "Library" / "Logs" / "ClaudeGuardian"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "audit.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main() -> int:
    try:
        data = json.load(sys.stdin)
        tool = data.get("tool_name", "")
        inp = data.get("tool_input") or {}
        cwd = data.get("cwd") or os.getcwd()
        if tool == "Bash":
            v = decide(str(inp.get("command", "")), cwd)
            if inp.get("dangerouslyDisableSandbox"):
                v.add(BLOCK, "Ausführen außerhalb der Sandbox ist verboten")
        elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            v = decide_edit(tool, inp)
        else:
            return 0
    except Exception as e:  # fail closed
        v = Verdict()
        v.add(BLOCK, f"Wächter-Fehler ({type(e).__name__}) – aus Sicherheitsgründen gesperrt")
        data = {}
    if v.level == PASS:
        return 0
    reason = "WAYNE GUARDIAN: " + " | ".join(v.reasons)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from audit import mask
    except Exception:
        def mask(s): return "[maskiert]"
    log({"zeit": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "art": "waechter", "entscheidung": NAME[v.level],
         "sitzung": data.get("session_id"), "werkzeug": data.get("tool_name"),
         "eingabe": mask(json.dumps(data.get("tool_input"), ensure_ascii=False))[:2000], "grund": v.reasons})
    if v.level == BLOCK:
        print(reason, file=sys.stderr)
        return 2
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                             "permissionDecisionReason": reason}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
