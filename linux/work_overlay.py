#!/usr/bin/env python3
import base64
import hashlib
import http.client
import io
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
PROJECTS_DIR = CLAUDE_DIR / "projects"
SESSIONS_DIR = CLAUDE_DIR / "sessions"
REPO_DIR = Path(__file__).resolve().parent.parent
VERSION = "dev"
UPDATE_REPO = "Witrix/work-overlay"
UPDATE_PUBLIC_KEY = "fMlBrVMV8y2LBfwMYPm1ChQGfmg6HfFxczQkEWa6e1c="
UPDATE_ARCHIVE = "work-overlay-linux.tar.gz"
UPDATE_FILES = {"linux/work_overlay.py": Path(__file__).resolve(), "clean-worktrees.sh": REPO_DIR / "clean-worktrees.sh"}
AUTOSTART_FILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart" / "work-overlay.desktop"
CONFIG_FILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "work-overlay" / "config.json"

QUOTA_INTERVAL = 300
PLACEHOLDER_QUOTAS = [
    {"id": "five_hour", "label": "", "pct": -1, "resets_at": None},
    {"id": "seven_day", "label": "", "pct": -1, "resets_at": None},
]
QUOTA_ORDER = ["five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "seven_day_fable"]
LANGUAGE = "fr"


def system_language():
    if sys.platform == "win32":
        import ctypes

        return "fr" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x0C else "en"
    name = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return "fr" if name.lower().startswith("fr") else "en"


def set_language(choice):
    """`choice` is "fr", "en", or anything else to follow the system."""
    global LANGUAGE
    LANGUAGE = choice if choice in ("fr", "en") else system_language()


def tr(fr, en):
    return en if LANGUAGE == "en" else fr


def quota_label(q):
    if q["id"] == "five_hour":
        return tr("Session 5 h", "5 h session")
    if q["id"] == "seven_day":
        return tr("Semaine", "Week")
    if q["id"] == "seven_day_oauth_apps":
        return tr("Semaine apps", "Apps week")
    if q["id"].startswith("seven_day_"):
        model = q["id"][len("seven_day_"):].replace("_", " ").title()
        return tr(f"Semaine {model}", f"{model} week")
    return q["label"]


def is_newer(candidate, current):
    a, b = ([int(x) if x.isdigit() else 0 for x in v.split(".")] for v in (candidate, current))
    size = max(len(a), len(b))
    return a + [0] * (size - len(a)) > b + [0] * (size - len(b))


def ed25519_verify(public, message, signature):
    p = 2**255 - 19
    order = 2**252 + 27742317777372353535851937790883648493
    d = -121665 * pow(121666, -1, p) % p

    def add(P, Q):
        a = (P[1] - P[0]) * (Q[1] - Q[0]) % p
        b = (P[1] + P[0]) * (Q[1] + Q[0]) % p
        c = 2 * P[3] * Q[3] * d % p
        e = 2 * P[2] * Q[2] % p
        return ((b - a) * (e - c) % p, (e + c) * (b + a) % p, (e - c) * (e + c) % p, (b - a) * (b + a) % p)

    def mul(n, P):
        Q = (0, 1, 1, 0)
        while n:
            if n & 1:
                Q = add(Q, P)
            P = add(P, P)
            n >>= 1
        return Q

    def decode(raw):
        y = int.from_bytes(raw, "little")
        sign = y >> 255
        y &= (1 << 255) - 1
        if y >= p:
            return None
        x2 = (y * y - 1) * pow(d * y * y + 1, -1, p) % p
        x = pow(x2, (p + 3) // 8, p)
        if (x * x - x2) % p:
            x = x * pow(2, (p - 1) // 4, p) % p
        if (x * x - x2) % p or (x == 0 and sign):
            return None
        if x & 1 != sign:
            x = p - x
        return (x, y, 1, x * y % p)

    if len(public) != 32 or len(signature) != 64:
        return False
    A, R = decode(public), decode(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if A is None or R is None or s >= order:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % order
    left = mul(s, decode((4 * pow(5, -1, p) % p).to_bytes(32, "little")))
    right = add(R, mul(h, A))
    return (left[0] * right[2] - right[0] * left[2]) % p == 0 and (left[1] * right[2] - right[1] * left[2]) % p == 0


def github_get(url, accept):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": accept}), timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b""


def latest_release():
    url = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
    status, body = github_get(url, "application/vnd.github+json")
    try:
        o = json.loads(body) if status == 200 else None
        tag = o["tag_name"] if o else None
    except (ValueError, KeyError, TypeError):
        tag = None
    if not isinstance(tag, str):
        if status == 0:
            return None, tr("GitHub est injoignable.", "GitHub is unreachable.")
        if status == 404:
            return None, tr("Aucune release publiée.", "No release published.")
        return None, tr(f"GitHub a répondu HTTP {status}.", f"GitHub answered HTTP {status}.")
    assets = {a["name"]: a["url"] for a in o.get("assets") or [] if isinstance(a.get("name"), str) and isinstance(a.get("url"), str)}
    return {"version": tag[1:] if tag.startswith("v") else tag, "notes": o.get("body") or "", "assets": assets}, ""


def install_release(release):
    assets = release["assets"]
    if UPDATE_ARCHIVE not in assets or UPDATE_ARCHIVE + ".sig" not in assets:
        return tr(f"La release ne contient pas {UPDATE_ARCHIVE} et sa signature.", f"The release has no {UPDATE_ARCHIVE} and its signature.")
    status, archive = github_get(assets[UPDATE_ARCHIVE], "application/octet-stream")
    sig_status, sig = github_get(assets[UPDATE_ARCHIVE + ".sig"], "application/octet-stream")
    if status != 200 or sig_status != 200:
        return tr(f"Téléchargement impossible (HTTP {status} / {sig_status}).", f"Download failed (HTTP {status} / {sig_status}).")
    try:
        signature = base64.b64decode(sig.strip(), validate=True)
    except ValueError:
        signature = b""
    if not ed25519_verify(base64.b64decode(UPDATE_PUBLIC_KEY), archive, signature):
        return tr("Signature invalide : mise à jour refusée.", "Invalid signature: update refused.")
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            files = {member: tar.extractfile(member).read() for member in UPDATE_FILES}
    except (tarfile.TarError, KeyError, AttributeError, OSError):
        return tr("Archive illisible.", "Unreadable archive.")
    if f'\nVERSION = "{release["version"]}"\n'.encode() not in files["linux/work_overlay.py"]:
        return tr("L'archive ne correspond pas à la version annoncée.", "The archive does not match the announced version.")
    try:
        for member, target in UPDATE_FILES.items():
            tmp = target.with_name(target.name + ".new")
            tmp.write_bytes(files[member])
            tmp.chmod(0o755)
            os.replace(tmp, target)
    except OSError as e:
        return str(e)
    return None


def parse_date(s):
    if not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def read_tail(path, size):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            end = f.tell()
            start = max(0, end - size)
            f.seek(start)
            data = f.read()
    except OSError:
        return []
    lines = data.split(b"\n")
    if start > 0 and lines:
        lines = lines[1:]
    out = []
    for line in lines:
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def shorten(s, n=90):
    line = (s or "").strip().split("\n")[0].strip()
    return line[:n] + "…" if len(line) > n else line


def describe_tool(name, inp):
    file = os.path.basename(inp.get("file_path", "")) or None
    if name == "Bash":
        return "⌘ " + shorten(inp.get("description") or inp.get("command") or "Bash")
    if name == "Read":
        return "📖 " + (file or name)
    if name in ("Edit", "MultiEdit"):
        return "✏️ " + (file or name)
    if name == "Write":
        return "📝 " + (file or name)
    if name in ("Grep", "Glob"):
        return "🔍 " + shorten(inp.get("pattern") or name)
    if name in ("Agent", "Task"):
        return "🤖 " + shorten(inp.get("description") or "agent")
    if name == "WebSearch":
        return "🌐 " + shorten(inp.get("query") or name)
    if name == "WebFetch":
        return "🌐 " + shorten(inp.get("url") or name)
    if name == "TodoWrite":
        return "☑️ todo list"
    if name == "Skill":
        return "📚 skill " + str(inp.get("skill", ""))
    if name.startswith("mcp__"):
        parts = [p for p in name.split("_") if p]
        return "🔌 " + "_".join(parts[-2:])
    return "🛠 " + name


def last_activity(entries):
    for o in reversed(entries):
        if o.get("type") != "assistant":
            continue
        content = (o.get("message") or {}).get("content")
        if not isinstance(content, list) or not content:
            continue
        block = content[-1]
        date = parse_date(o.get("timestamp"))
        kind = block.get("type")
        if kind == "tool_use":
            return describe_tool(block.get("name", "?"), block.get("input") or {}), date
        if kind == "text":
            return "💬 " + shorten(block.get("text", "")), date
        if kind in ("thinking", "redacted_thinking"):
            return "💭 " + tr("réfléchit…", "thinking…"), date
    return "", None


def cutoff_time():
    now = time.time()
    start_of_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return min(start_of_day, now - 5 * 3600)


def new_lines(offsets, cutoff):
    for path in PROJECTS_DIR.rglob("*.jsonl"):
        try:
            st = path.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            continue
        key = str(path)
        off = offsets.get(key, 0)
        if st.st_size < off:
            off = 0
        if st.st_size == off:
            continue
        try:
            with open(path, "rb") as f:
                f.seek(off)
                data = f.read()
        except OSError:
            continue
        last_nl = data.rfind(b"\n")
        if last_nl < 0:
            continue
        chunk = data[: last_nl + 1]
        offsets[key] = off + len(chunk)
        yield key, st.st_mtime, chunk.split(b"\n")


class ArtifactScanner:
    def __init__(self):
        self.offsets = {}
        self.by_url = {}

    def scan(self):
        for _path, mtime, lines in new_lines(self.offsets, time.time() - 30 * 86400):
            for line in lines:
                if b'"url":"https://claude.ai/' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                r = o.get("toolUseResult") if isinstance(o, dict) else None
                url = r.get("url") if isinstance(r, dict) else None
                if not isinstance(url, str) or not url.startswith("https://claude.ai/") or "/artifact/" not in url:
                    continue
                date = parse_date(o.get("timestamp")) or mtime
                old = self.by_url.get(url)
                if old and old["date"] > date:
                    continue
                title = r.get("title") or (old or {}).get("title") or os.path.basename(r.get("path") or url)
                self.by_url[url] = {"url": url, "title": title, "date": date}
        return sorted(self.by_url.values(), key=lambda a: -a["date"])[:15]


def list_skills():
    roots = [("anthropic-skills", CLAUDE_DIR / "skills")]
    try:
        plugins = json.loads((CLAUDE_DIR / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins", {})
    except (OSError, ValueError):
        plugins = {}
    for key, installs in plugins.items():
        if installs and installs[0].get("installPath"):
            roots.append((key.split("@")[0], Path(installs[0]["installPath"]) / "skills"))
    out = []
    for plugin, root in roots:
        names = sorted({f.parent.name for f in root.rglob("SKILL.md") if not {"deprecated", "in-progress"} & set(f.parts)})
        if names:
            out.append((plugin, names))
    return sorted(out)


def user_plugins():
    """{key: version} of user-scope plugins: a project or local install is updated from inside its own project."""
    try:
        plugins = json.loads((CLAUDE_DIR / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins", {})
    except (OSError, ValueError):
        return {}
    return {k: next(i for i in installs if i.get("scope") == "user").get("version") or "?"
            for k, installs in plugins.items() if any(i.get("scope") == "user" for i in installs or [])}


def claude_cli(args):
    """Run in a login shell so `claude` is on the PATH, as in a terminal."""
    try:
        r = subprocess.run(["bash", "-lc", "claude " + " ".join(shlex.quote(a) for a in args)],
                           capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, r.stdout + r.stderr


def last_line(out):
    return shorten(next((l for l in reversed(out.splitlines()) if l.strip()), ""), 200)


def plugins_recap(market_ok, market_out, before, after, failed):
    name = lambda key: key.split("@")[0]
    lines = [tr("Marketplaces : mises à jour", "Marketplaces: updated") if market_ok
             else tr("Marketplaces : échec — ", "Marketplaces: failed — ") + last_line(market_out)]
    changed = [k for k in sorted(before) if k not in failed and after.get(k) and after[k] != before[k]]
    same = [k for k in sorted(before) if k not in failed and k not in changed]
    if changed:
        lines += ["", tr("Mis à jour :", "Updated:")] + [f"  • {name(k)}  {before[k]} → {after[k]}" for k in changed]
    if same:
        lines += ["", tr("Déjà à jour :", "Already up to date:")] + [f"  • {name(k)}  {before[k]}" for k in same]
    if failed:
        lines += ["", tr("Échec :", "Failed:")] + [f"  • {name(k)} — {failed[k]}" for k in sorted(failed)]
    if changed:
        lines += ["", tr("Redémarrez les sessions Claude pour prendre en compte les mises à jour.", "Restart Claude sessions to pick up the updates.")]
    return "\n".join(lines)


def refresh_plugins(cli=None):
    """-> (ok, recap) after updating the marketplaces, then each user-scope plugin; never raises, as it runs in a thread."""
    try:
        return update_plugins_with(cli or claude_cli)
    except Exception as e:
        return False, str(e)


def update_plugins_with(cli):
    market_ok, market_out = cli(["plugin", "marketplace", "update"])
    before = user_plugins()
    failed = {}
    for plugin in sorted(before):
        ok, out = cli(["plugin", "update", plugin, "--scope", "user"])
        if not ok:
            failed[plugin] = last_line(out)
    return market_ok and not failed, plugins_recap(market_ok, market_out, before, user_plugins(), failed)


def recent_projects():
    seen = []
    for o in reversed(read_tail(CLAUDE_DIR / "history.jsonl", 400_000)):
        project = o.get("project") if isinstance(o, dict) else None
        if project and "-worktrees/" not in project and project not in seen and os.path.exists(os.path.join(project, ".git")):
            seen.append(project)
    return seen


def parse_worktrees(text):
    out = []
    for line in text.splitlines():
        f = line.split("\t")
        if len(f) == 4:
            out.append({"repo": f[0], "dir": f[1], "branch": f[2], "state": f[3]})
    return out


def worktree_state_label(state):
    if state.startswith("merged"):
        return tr("fusionnée", "merged")
    return {"kept: local changes": tr("changements non commités", "uncommitted changes"),
            "kept: detached HEAD": tr("HEAD détachée", "detached HEAD")}.get(state, tr("non fusionnée", "not merged"))


def valid_branch(b):
    return not b.startswith("-") and re.fullmatch(r"[A-Za-z0-9._/-]+", b) is not None


def issue_branch(linear_branch, title, labels):
    is_fix = any(re.search(r"\b(bug|fix|hotfix)", t, re.I) for t in [title, *labels])
    return ("fix/" if is_fix else "feat/") + linear_branch.split("/")[-1]


# Where a Claude session opens: a terminal (or herdr) runs the whole script; VS Code and the desktop
# app only get the folder and the prompt, prefilled, so the model flags and the final push are not applied.
LAUNCH_TARGETS = ["terminal", "vscode", "desktop", "herdr"]


def launch_target_label(target):
    return {"vscode": "VS Code", "desktop": tr("Claude (app de bureau)", "Claude (desktop app)"), "herdr": "herdr"}.get(target, "Terminal")


def herdr_installed():
    home = Path.home()
    return bool(herdr_app() or shutil.which("herdr") or shutil.which("herdr", path=os.pathsep.join(str(home / d) for d in (".local/bin", ".cargo/bin", "bin"))))


def herdr_app():
    """The herdr desktop app's command (herdr-app), which arranges the herdr-core terminals in spaces and tabs.
    Without it, herdr is the terminal app and its herdr command."""
    if sys.platform == "win32":
        return None
    home = Path.home()
    return shutil.which("herdr-app") or shutil.which("herdr-app", path=os.pathsep.join(str(home / d) for d in (".local/bin", "bin")))


def herdr_space_command(app, r, script, focus):
    branch = r["branch"].split("/")[-1]
    name = branch or os.path.basename(r["dir"].rstrip("/")) or "claude"
    return [app, "do", "space.new", "--name", name, "--folder", r["dir"], "--argv", json.dumps(["bash", script]),
            "--focus", "true" if focus else "false"]


def herdr_terminal_in(environ):
    """The herdr-core terminal (t7) a process runs in, from its NUL-separated environment."""
    for entry in environ.split(b"\0"):
        if entry.startswith(b"HC_TERMINAL_ID="):
            return entry[15:].decode(errors="replace") or None
    return None


def herdr_terminal(pid):
    try:
        return herdr_terminal_in(Path(f"/proc/{pid}/environ").read_bytes())
    except OSError:
        return None


def parent_pid(stat):
    """The parent pid in /proc/<pid>/stat; the command name before it may hold spaces and parentheses."""
    try:
        return int(stat[stat.rindex(")") + 2:].split()[1])
    except (ValueError, IndexError):
        return 0


def in_vscode(pid):
    """Whether a process runs under VS Code: its terminal, or the Claude extension."""
    seen = 0
    while pid > 1 and seen < 40:
        try:
            if Path(f"/proc/{pid}/comm").read_text().strip() in ("code", "code-insiders"):
                return True
            pid = parent_pid(Path(f"/proc/{pid}/stat").read_text())
        except OSError:
            return False
        seen += 1
    return False


def desktop_installed():
    if sys.platform == "win32":
        import winreg
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "claude"))
            return True
        except OSError:
            return False
    try:
        return bool(subprocess.run(["xdg-mime", "query", "default", "x-scheme-handler/claude"], capture_output=True, text=True, timeout=5).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def available_targets():
    """The targets this machine can open: the terminal always, the others when their app is installed."""
    found = {"terminal": True, "vscode": bool(shutil.which("code")), "desktop": desktop_installed(), "herdr": herdr_installed()}
    return [t for t in LAUNCH_TARGETS if found[t]]


def pick_target(*choices, available=LAUNCH_TARGETS):
    return next((c for c in choices if c in available), "terminal")


def launch_request(directory, prompt, branch="", worktree=False, push=False, flags=""):
    return {"dir": directory, "prompt": prompt, "branch": branch, "worktree": worktree, "push": push, "flags": flags}


def session_script(r, prep_only=False):
    """prep_only: switch the branch or create the worktree, then print the folder Claude should open in."""
    q = shlex.quote
    branch = r["branch"]
    lines = ["#!/bin/bash", f"cd {q(r['dir'])} || exit 1"]
    if branch and r["worktree"]:
        wt = q(r["dir"] + "-worktrees/" + branch.replace("/", "-"))
        lines.append(f"[ -d {wt} ] || git worktree add {wt} {q(branch)} 2>/dev/null || git worktree add -b {q(branch)} {wt} || exit 1")
        lines.append(f"cd {wt} || exit 1")
    elif branch:
        lines.append(f"git switch {q(branch)} 2>/dev/null || git switch -c {q(branch)} || exit 1")
    if prep_only:
        return "\n".join(lines + ["pwd"]) + "\n"
    lines.append("claude" + (" " + q(r["prompt"]) if r["prompt"] else "") + r["flags"])
    if r["push"] and branch:
        lines.append(f"git push -u origin {q(branch)}")
    return "\n".join(lines) + "\n"


def vscode_url(prompt):
    return "vscode://anthropic.claude-code/open" + ("?prompt=" + urllib.parse.quote(prompt, safe="") if prompt else "")


def desktop_url(directory, prompt):
    return "claude://code/new?folder=" + urllib.parse.quote(directory, safe="") + ("&q=" + urllib.parse.quote(prompt, safe="") if prompt else "")


def order_folders(repos, default_folder, last):
    """The folder the dialogs preselect: the default folder when set, else the last one used."""
    repos = list(repos)
    if default_folder and os.path.isdir(default_folder):
        return [default_folder] + [r for r in repos if r != default_folder]
    if last in repos:
        repos.remove(last)
        repos.insert(0, last)
    return repos


def herdr_pane_id(text):
    try:
        return json.loads(text)["result"]["root_pane"]["pane_id"]
    except (ValueError, KeyError, TypeError):
        return None


def last_dir(out):
    lines = [l for l in out.splitlines() if l.strip()]
    return lines[-1].strip() if lines and os.path.isdir(lines[-1].strip()) else None


def terminal_command(script, configured=None):
    inner = ["bash", "-c", f"{shlex.quote(script)}; exec bash"]
    if configured:
        return shlex.split(configured) + inner
    for term, flag in (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xfce4-terminal", "-x"),
                       ("kitty", None), ("alacritty", "-e"), ("foot", None), ("xterm", "-e")):
        if shutil.which(term):
            return [term, *([flag] if flag else []), *inner]
    return None


def linear_key(config):
    return os.environ.get("LINEAR_API_KEY") or config.get("linear_api_key")


def fetch_linear(key):
    query = ('{ viewer { assignedIssues(first: 40, orderBy: updatedAt, filter: { state: { type: { in: ["started", "unstarted"] } } }) '
             "{ nodes { identifier title branchName labels { nodes { name } } } } } }")
    req = urllib.request.Request("https://api.linear.app/graphql", data=json.dumps({"query": query}).encode(),
                                 headers={"Authorization": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            nodes = json.load(resp)["data"]["viewer"]["assignedIssues"]["nodes"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    out = []
    for n in nodes:
        labels = [l["name"] for l in (n.get("labels") or {}).get("nodes", [])]
        out.append({"id": n["identifier"], "title": n.get("title") or "",
                    "branch": issue_branch(n.get("branchName") or n["identifier"].lower(), n.get("title") or "", labels)})
    return out


# The weather behind Telula, from Open-Meteo (free, no key), for the "weather_city" of the config.
WEATHER_KINDS = ("clear", "partly", "cloudy", "fog", "rain", "snow", "storm")


def weather_kind(code):
    """The WMO weather code that Open-Meteo returns, as one of WEATHER_KINDS."""
    if code == 0:
        return "clear"
    if code in (1, 2):
        return "partly"
    if code in (45, 48):
        return "fog"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if 95 <= code <= 99:
        return "storm"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    return "cloudy"


def weather_label(kind):
    return {"clear": tr("ensoleillé", "sunny"), "partly": tr("éclaircies", "partly cloudy"), "cloudy": tr("nuageux", "cloudy"),
            "fog": tr("brouillard", "fog"), "rain": tr("pluie", "rain"), "snow": tr("neige", "snow"), "storm": tr("orage", "storm")}[kind]


def weather_city(config):
    city = config.get("weather_city")
    return city.strip() if isinstance(city, str) else ""


def fetch_weather(city):
    """{"kind", "day", "wind"} now in that city, False when the city is not found (or the answer is refused or does not
    make sense), None when Open-Meteo does not answer (network, rate limit, server error: worth trying again soon)."""
    def get(url, **query):
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(query), headers={"User-Agent": "work-overlay"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)

    try:
        places = get("https://geocoding-api.open-meteo.com/v1/search", name=city, count=1).get("results") or []
        if not places:
            return False
        now = get("https://api.open-meteo.com/v1/forecast", latitude=places[0]["latitude"], longitude=places[0]["longitude"],
                  current="weather_code,is_day,wind_speed_10m")["current"]
        return {"kind": weather_kind(int(now["weather_code"])), "day": bool(now["is_day"]), "wind": float(now.get("wind_speed_10m") or 0)}
    except urllib.error.HTTPError as e:
        return None if e.code == 429 or e.code >= 500 else False
    except (OSError, http.client.HTTPException):
        return None
    except Exception:
        return False


ROUTINES_FILE = CONFIG_FILE.parent / "routines.json"


def example_routines():
    return json.dumps([
        {
            "name": tr("Point du matin", "Morning recap"),
            "at": "09:00",
            "days": ["mon", "tue", "wed", "thu", "fri"],
            "cwd": "~",
            "prompt": tr("Résume ce que j'ai fait hier dans mes dépôts git (commits, branches, changements non commités) et dis-moi ce qui reste en cours.",
                         "Summarize what I did yesterday in my git repositories (commits, branches, uncommitted changes) and tell me what is still in progress."),
        },
        {
            "name": tr("Branches à nettoyer", "Branches to clean up"),
            "cwd": "~",
            "ui": "choices",
            "model": "haiku",
            "effort": "low",
            "prompt": tr("Dans mes dépôts git, trouve les branches locales déjà fusionnées. Pour chacune, propose la commande git qui la supprime.",
                         "In my git repositories, find the local branches that are already merged. For each one, suggest the git command that deletes it."),
        },
    ], indent=2, ensure_ascii=False) + "\n"


CHOICES_INSTRUCTION = (
    "\n\nRun without asking anything and change nothing. Return what you would propose as `choices`: "
    "`section` is a short heading that groups choices, `label` one line naming the item, `detail` an "
    "optional short note, and `launch` the Claude sessions to open if the user picks it, each with the "
    "folder (`cwd`) and the prompt to run there (a skill such as `/name args`, or plain text). An item "
    "with nothing to run has an empty `launch`."
)

CHOICES_SCHEMA = json.dumps({"type": "object", "required": ["choices"], "properties": {"choices": {"type": "array", "items": {
    "type": "object", "required": ["section", "label", "launch"], "properties": {
        "section": {"type": "string"}, "label": {"type": "string"}, "detail": {"type": "string"},
        "launch": {"type": "array", "items": {"type": "object", "required": ["cwd", "prompt"],
                                              "properties": {"cwd": {"type": "string"}, "prompt": {"type": "string"}}}}}}}}})


def choices_command(r):
    """Run in a login shell so `claude` is on the PATH, as in a terminal."""
    q = shlex.quote
    cmd = (f"cd {q(os.path.expanduser(r['cwd']))} && claude -p {q(r['prompt'] + CHOICES_INSTRUCTION)} "
           f"--output-format json --json-schema {q(CHOICES_SCHEMA)}")
    return cmd + (" --allowedTools " + " ".join(q(t) for t in r["allowed_tools"]) if r["allowed_tools"] else "") + model_flags(r)


def model_flags(r):
    return (f" --model {shlex.quote(r['model'])}" if r.get("model") else "") + (f" --effort {shlex.quote(r['effort'])}" if r.get("effort") else "")


def permission_flag(r):
    return f" --permission-mode {shlex.quote(r['permission_mode'])}" if r.get("permission_mode") else ""


def parse_choices(text):
    """-> (choices or None, error message)"""
    try:
        o = json.loads(text)
    except ValueError:
        return None, shorten(text, 200)
    choices = (o.get("structured_output") or {}).get("choices") if isinstance(o, dict) else None
    if not isinstance(choices, list) or o.get("is_error"):
        return None, shorten((o.get("result") if isinstance(o, dict) else None) or tr("réponse sans choix", "answer without choices"), 200)
    return [{"section": c.get("section") or "", "label": c.get("label") or "", "detail": c.get("detail") or "",
             "launch": [(l["cwd"], l["prompt"]) for l in c.get("launch") or [] if isinstance(l.get("cwd"), str) and isinstance(l.get("prompt"), str)]}
            for c in choices if isinstance(c, dict)], ""


def parse_routines(text):
    try:
        data = json.loads(text)
    except ValueError:
        return []
    return [{"name": r["name"], "at": r.get("at") or "", "days": [d.lower() for d in r.get("days") or []],
             "cwd": r.get("cwd") or "~", "prompt": r["prompt"], "ui": r.get("ui") or "", "allowed_tools": list(r.get("allowedTools") or []),
             "model": r.get("model") or "", "effort": r.get("effort") or "", "permission_mode": r.get("permissionMode") or "",
             "open": r.get("open") or ""}
            for r in data if isinstance(r, dict) and isinstance(r.get("name"), str) and isinstance(r.get("prompt"), str)] \
        if isinstance(data, list) else []


def load_routines():
    try:
        return parse_routines(ROUTINES_FILE.read_text())
    except OSError:
        return []


def routine_due(r, now, last_run):
    """Due once a day, from its time on: a machine started after the time still gets it that day."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", r["at"])
    if not m or last_run == now.strftime("%Y-%m-%d"):
        return False
    if r["days"] and now.strftime("%a").lower()[:3] not in r["days"]:
        return False
    return now.hour * 60 + now.minute >= int(m.group(1)) * 60 + int(m.group(2))


def claude_request(cwd, prompt, flags=""):
    return launch_request(os.path.expanduser(cwd), prompt, flags=flags)


class Ledger:
    def __init__(self):
        self.offsets = {}
        self.seen = set()
        self.events = []

    def scan(self):
        cutoff = cutoff_time()
        for _path, _mtime, lines in new_lines(self.offsets, cutoff):
            for line in lines:
                if b'"usage"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if o.get("type") != "assistant":
                    continue
                msg = o.get("message") or {}
                usage = msg.get("usage")
                date = parse_date(o.get("timestamp"))
                if not usage or date is None or date < cutoff:
                    continue
                uid = f"{msg.get('id', '')}|{o.get('requestId', '')}"
                if uid in self.seen:
                    continue
                self.seen.add(uid)
                tokens = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "output_tokens"))
                self.events.append((date, tokens, o.get("sessionId", "")))
        self.events = [e for e in self.events if e[0] >= cutoff]

    def total(self, since, session=None):
        return sum(t for d, t, s in self.events if d >= since and (session is None or s == session))


def set_autostart(enabled):
    if not enabled:
        AUTOSTART_FILE.unlink(missing_ok=True)
        return
    script = Path(__file__).resolve()
    exec_line = " ".join('"' + str(a).replace("\\", "\\\\").replace('"', '\\"') + '"' for a in (sys.executable, script))
    AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUTOSTART_FILE.write_text(
        "[Desktop Entry]\nType=Application\nName=Work overlay\n"
        f"Exec={exec_line}\nPath={script.parent}\nX-GNOME-Autostart-enabled=true\nTerminal=false\n"
    )


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def parse_git_info(status, shortstat):
    branch, oid, files = "", "", 0
    for line in status.splitlines():
        if line.startswith("# branch.head "):
            branch = line[14:]
        elif line.startswith("# branch.oid "):
            oid = line[13:]
        elif line.startswith(("1 ", "2 ", "u ", "? ")):
            files += 1
    if not branch:
        return None
    if branch == "(detached)":
        branch = oid[:7]

    def count(word):
        m = re.search(r"(\d+) " + word, shortstat)
        return int(m.group(1)) if m else 0

    return {"branch": branch, "files": files, "added": count("insertion"), "removed": count("deletion")}


def read_git_info(cwd):
    def git(*args):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            r = subprocess.run(["git", "--no-optional-locks", "-C", cwd, *args], capture_output=True, text=True, errors="replace",
                               stdin=subprocess.DEVNULL, timeout=10, creationflags=flags)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout if r.returncode == 0 else None

    status = git("status", "--porcelain=v2", "--branch")
    return parse_git_info(status, git("diff", "HEAD", "--shortstat") or "") if status else None


def notify_send(title, text):
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(["notify-send", "-a", "Work overlay", title, text])
        except OSError:
            pass


def fmt_files(n):
    return f"{n} {tr('fichiers', 'files') if n > 1 else tr('fichier', 'file')}"


class GitWatcher:
    """Branch and uncommitted changes of each session folder, read off the UI thread."""

    def __init__(self):
        self.cache = {}
        self.pending = set()

    def get(self, cwd, now):
        if not cwd:
            return None
        date, info = self.cache.get(cwd, (0, None))
        if now - date >= 30 and cwd not in self.pending:
            self.pending.add(cwd)
            threading.Thread(target=self.refresh, args=(cwd,), daemon=True).start()
        return info

    def refresh(self, cwd):
        self.cache[cwd] = (time.time(), read_git_info(cwd))
        self.pending.discard(cwd)


PR_FIELDS = "number,state,isDraft,reviewDecision,statusCheckRollup,url"
PR_FAILED = {"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}


def checks_rollup(items):
    """statusCheckRollup mixes check runs (status + conclusion) and commit statuses (state). A cancelled run is
    left out: it is usually one that a newer push replaced."""
    if not items:
        return ""
    pending = False
    for c in items:
        conclusion = (c.get("conclusion") or "").upper()
        state = (c.get("state") or "").upper()
        status = (c.get("status") or "").upper()
        if conclusion in PR_FAILED or state in ("FAILURE", "ERROR"):
            return "fail"
        if (status and status != "COMPLETED") or state in ("PENDING", "EXPECTED"):
            pending = True
    return "pending" if pending else "pass"


def parse_pr(text):
    try:
        o = json.loads(text)
    except ValueError:
        return None
    if not isinstance(o, dict) or not isinstance(o.get("number"), int):
        return None
    return {"number": o["number"], "state": o.get("state") or "", "draft": bool(o.get("isDraft")),
            "checks": checks_rollup(o.get("statusCheckRollup") or []), "review": o.get("reviewDecision") or "",
            "url": o.get("url") or ""}


def pr_events(old, new):
    """What changed on a PR since the last fetch, worth a notification. Nothing the first time a PR is seen."""
    if not old or not new or old["number"] != new["number"]:
        return []
    if new["state"] == "MERGED":
        return [] if old["state"] == "MERGED" else [tr("fusionnée", "merged")]
    out = []
    if new["checks"] == "fail" and old["checks"] != "fail":
        out.append(tr("CI en échec", "CI failed"))
    if new["checks"] == "pass" and old["checks"] == "pending":
        out.append(tr("CI verte", "CI passed"))
    if new["review"] != old["review"] and new["review"] == "APPROVED":
        out.append(tr("approuvée", "approved"))
    if new["review"] != old["review"] and new["review"] == "CHANGES_REQUESTED":
        out.append(tr("modifications demandées", "changes requested"))
    return out


def pr_checks_label(c):
    return {"pass": "CI ✓", "fail": "CI ✗", "pending": "CI …"}.get(c, "")


def pr_review_label(r):
    return {"APPROVED": tr("approuvée", "approved"), "CHANGES_REQUESTED": tr("modifs demandées", "changes requested"),
            "REVIEW_REQUIRED": tr("en review", "in review")}.get(r, "")


def pr_parts(pr):
    """The badge of a PR after its number, as (text, level) pairs; level is ok, warn, bad, merged or dim."""
    if pr["state"] == "MERGED":
        return [(tr("fusionnée", "merged"), "merged")]
    if pr["state"] == "CLOSED":
        return [(tr("fermée", "closed"), "dim")]
    parts = [(tr("brouillon", "draft"), "dim")] if pr["draft"] else []
    if pr["checks"]:
        parts.append((pr_checks_label(pr["checks"]), {"pass": "ok", "fail": "bad"}.get(pr["checks"], "warn")))
    if pr_review_label(pr["review"]):
        parts.append((pr_review_label(pr["review"]), {"APPROVED": "ok", "CHANGES_REQUESTED": "warn"}.get(pr["review"], "dim")))
    return parts


def pr_help(pr):
    parts = [f"PR #{pr['number']}"]
    if pr["state"] == "MERGED":
        parts.append(tr("fusionnée", "merged"))
    elif pr["state"] == "CLOSED":
        parts.append(tr("fermée", "closed"))
    else:
        if pr["draft"]:
            parts.append(tr("brouillon", "draft"))
        checks = {"pass": tr("CI verte", "CI passed"), "fail": tr("CI en échec", "CI failed"),
                  "pending": tr("CI en cours", "CI running")}.get(pr["checks"])
        if checks:
            parts.append(checks)
        if pr_review_label(pr["review"]):
            parts.append(pr_review_label(pr["review"]))
    return " · ".join(parts) + " — " + tr("cliquer pour l'ouvrir", "click to open it")


def gh_path():
    return shutil.which("gh") or next((p for p in (str(Path.home() / ".local/bin/gh"), "/usr/local/bin/gh") if os.access(p, os.X_OK)), None)


def read_pr(cwd, branch, gh=None):
    gh = gh or gh_path()
    if not gh:
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run([gh, "pr", "view", branch, "--json", PR_FIELDS], cwd=cwd, capture_output=True, text=True,
                           errors="replace", stdin=subprocess.DEVNULL, timeout=30, creationflags=flags,
                           env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_pr(r.stdout) if r.returncode == 0 else None


class PRWatcher:
    """The PR of each session's branch, read with gh off the UI thread: a session shows what the last fetch
    found, refreshed every 2 minutes (5 without a PR, 10 once merged or closed). A failed fetch keeps the PR
    already known. What changed since the previous fetch waits in events for the UI to notify."""

    def __init__(self):
        self.gh = gh_path()
        self.cache = {}
        self.pending = set()
        self.events = []
        self.lock = threading.Lock()

    def get(self, cwd, branch, now):
        if not self.gh or not cwd or branch in ("main", "master"):
            return None
        key = (cwd, branch)
        with self.lock:
            date, info = self.cache.get(key, (0, None))
            ttl = 300 if not info else 120 if info["state"] == "OPEN" else 600
            if now - date >= ttl and key not in self.pending:
                self.pending.add(key)
                threading.Thread(target=self.refresh, args=(key,), daemon=True).start()
        return info

    def refresh(self, key):
        info = read_pr(*key, gh=self.gh)
        with self.lock:
            old = self.cache.get(key, (0, None))[1]
            self.cache[key] = (time.time(), info or old)
            self.pending.discard(key)
            events = pr_events(old, info)
            if info and events:
                self.events.append((f"PR #{info['number']} · {os.path.basename(key[0])}", " · ".join(events)))

    def take_events(self):
        with self.lock:
            events, self.events = self.events, []
        return events


def context_usage(entries):
    """Tokens in the context at the last reply: what the next request sends, with its model. None after a
    compaction until the next reply, or when the tail holds no reply."""
    for o in reversed(entries):
        if o.get("type") == "system" and o.get("subtype") == "compact_boundary":
            return None
        msg = o.get("message") if o.get("type") == "assistant" and not o.get("isSidechain") else None
        usage = msg.get("usage") if isinstance(msg, dict) else None
        if not isinstance(usage, dict):
            continue
        tokens = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
        model = msg.get("model") or ""
        if model == "<synthetic>" or not tokens:
            continue
        return tokens, model
    return None


MODEL_MARK = b'"model":"claude-'


def line_model(line):
    i = line.rfind(MODEL_MARK)
    if i < 0:
        return None
    start = i + 9
    end = line.find(b'"', start)
    return line[start:end].decode("utf-8", "replace") if end > 0 else None


class ContextLimits:
    """When Claude Code compacts a conversation by itself, per model: the size of the context it compacted at,
    from the last automatic compaction in the transcripts of the last 30 days. Read once in full, then only
    what was appended, off the UI thread. The model is the one of the last reply before the compaction."""

    def __init__(self):
        self.offsets = {}
        self.models = {}
        self.limits = {}
        self.ready = False
        self.next = 0
        self.running = False

    def limit(self, model):
        found = self.limits.get(model)
        return found[1] if found else None

    def refresh(self, now):
        if now < self.next or self.running:
            return
        self.next = now + 60
        self.running = True

        def work():
            try:
                self.scan()
            finally:
                self.running = False

        threading.Thread(target=work, daemon=True).start()

    def scan(self):
        found = dict(self.limits)
        for path, _mtime, lines in new_lines(self.offsets, time.time() - 30 * 86400):
            for line in lines:
                if b'"compact_boundary"' in line:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    meta = o.get("compactMetadata") or {}
                    model, date = self.models.get(path), parse_date(o.get("timestamp"))
                    tokens = int(meta.get("preTokens") or 0)
                    if meta.get("trigger") == "auto" and model and date and tokens and date > found.get(model, (0, 0))[0]:
                        found[model] = (date, tokens)
                elif MODEL_MARK in line:
                    self.models[path] = line_model(line) or self.models.get(path)
        self.limits = found
        self.ready = True


def context_level(tokens, limit):
    if not limit:
        return 0
    pct = tokens * 100 // limit
    return 2 if pct >= 90 else 1 if pct >= 75 else 0


def context_label(tokens, limit):
    return f"ctx {tokens * 100 // limit} %" if limit else "ctx " + fmt_tokens(tokens)


def context_help(tokens, limit):
    base = tr(f"Contexte : {fmt_tokens(tokens)} tokens", f"Context: {fmt_tokens(tokens)} tokens")
    if not limit:
        return base + tr(" (seuil de compaction encore inconnu pour ce modèle)", " (compaction threshold not known yet for this model)")
    return base + tr(f", compaction automatique vers {fmt_tokens(limit)}", f", automatic compaction around {fmt_tokens(limit)}")


class SessionScanner:
    def __init__(self):
        self.transcripts = {}
        self.titles = {}
        self.git = GitWatcher()
        self.prs = PRWatcher()
        self.limits = ContextLimits()

    def transcript(self, sid):
        p = self.transcripts.get(sid)
        if p and p.exists():
            return p
        for d in PROJECTS_DIR.iterdir() if PROJECTS_DIR.exists() else []:
            candidate = d / f"{sid}.jsonl"
            if candidate.exists():
                self.transcripts[sid] = candidate
                return candidate
        return None

    def title(self, sid, path, tail):
        for o in reversed(tail):
            if o.get("type") == "ai-title" and o.get("aiTitle"):
                self.titles[sid] = o["aiTitle"]
                return o["aiTitle"]
        if sid in self.titles:
            return self.titles[sid]
        t = ""
        for o in reversed(read_tail(path, 8_000_000)):
            if o.get("type") == "ai-title" and o.get("aiTitle"):
                t = o["aiTitle"]
                break
        self.titles[sid] = t
        return t

    def agents(self, path, now):
        d = path.with_suffix("") / "subagents"
        rows = []
        if not d.is_dir():
            return rows
        for meta in d.glob("*.meta.json"):
            base = meta.name[: -len(".meta.json")]
            log = d / f"{base}.jsonl"
            try:
                updated = log.stat().st_mtime
            except OSError:
                continue
            age = now - updated
            if age >= 600:
                continue
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            finished = m.get("finished")
            running = finished is False or (finished is None and age < 60)
            if not running and age >= 20:
                continue
            act, _ = last_activity(read_tail(log, 96_000))
            rows.append({
                "label": m.get("description") or base,
                "kind": m.get("agentType") or "agent",
                "activity": act if running else "✅ " + tr("terminé", "done"),
                "running": running,
                "updated": updated,
            })
        return sorted(rows, key=lambda r: -r["updated"])

    def scan(self, ledger, now):
        rows = []
        self.limits.refresh(now)
        if not SESSIONS_DIR.exists():
            return rows
        for f in SESSIONS_DIR.glob("*.json"):
            try:
                o = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            sid = o.get("sessionId")
            pid = int(o.get("pid") or 0)
            if not sid or pid <= 0 or not pid_alive(pid):
                continue
            cwd = o.get("cwd", "")
            updated = (o.get("updatedAt") or 0) / 1000
            activity, title, agents, context = "", "", [], None
            path = self.transcript(sid)
            if path:
                tail = read_tail(path, 160_000)
                context = context_usage(tail)
                activity, date = last_activity(tail)
                if date:
                    updated = max(updated, date)
                title = self.title(sid, path, tail)
                agents = self.agents(path, now)
            status = session_status(o.get("status", "?"), agents)
            updated = max([updated] + [a["updated"] for a in agents if a["running"]])
            if status != "busy" and not (title or activity or agents):
                continue
            git = self.git.get(cwd, now)
            rows.append({
                "project": os.path.basename(cwd) or o.get("name", "?"),
                "status": status,
                "title": title,
                "activity": activity,
                "updated": updated,
                "tokens5h": ledger.total(now - 5 * 3600, sid),
                "pid": pid,
                "cwd": cwd,
                "agents": agents,
                "git": git,
                "pr": self.prs.get(cwd, git["branch"], now) if git else None,
                "context": context[0] if context and self.limits.ready else 0,
                "context_limit": self.limits.limit(context[1]) if context else None,
                "herdr": herdr_terminal(pid),
                "vscode": in_vscode(pid),
                "session_id": sid,
                "in_extension": o.get("entrypoint") == "claude-vscode",
            })
        return sorted(rows, key=lambda r: (r["status"] != "busy", -r["updated"]))


class QuotaFetcher:
    def __init__(self):
        self.token = None

    def read_token(self):
        try:
            o = json.loads((CLAUDE_DIR / ".credentials.json").read_text(encoding="utf-8"))
            return (o.get("claudeAiOauth") or {}).get("accessToken")
        except (OSError, ValueError):
            return None

    def fetch(self, retry=True):
        if not self.token:
            self.token = self.read_token()
        if not self.token:
            return None, tr("Token Claude introuvable (~/.claude/.credentials.json)", "Claude token not found (~/.claude/.credentials.json)"), None
        req = urllib.request.Request(
            "https://api.anthropic.com/api/oauth/usage",
            headers={
                "Authorization": f"Bearer {self.token}",
                "anthropic-beta": "oauth-2025-04-20",
                "User-Agent": "work-overlay",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                o = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry:
                self.token = None
                return self.fetch(retry=False)
            retry_after = e.headers.get("Retry-After") if e.headers else None
            try:
                retry_after = float(retry_after) if retry_after else None
            except ValueError:
                retry_after = None
            return None, tr("limite d'appels atteinte", "rate limit reached") if e.code == 429 else f"HTTP {e.code}", retry_after
        except (urllib.error.URLError, OSError, ValueError) as e:
            return None, str(e), None
        rows = []
        for k, v in o.items():
            if not isinstance(v, dict) or not isinstance(v.get("utilization"), (int, float)):
                continue
            rows.append({
                "id": k,
                "label": k.replace("_", " "),
                "pct": float(v["utilization"]),
                "resets_at": parse_date(v.get("resets_at")),
            })
        for lim in o.get("limits") or []:
            if not isinstance(lim, dict) or lim.get("kind") != "weekly_scoped":
                continue
            name = ((lim.get("scope") or {}).get("model") or {}).get("display_name")
            pct = lim.get("percent_precise", lim.get("percent"))
            if not name or not isinstance(pct, (int, float)):
                continue
            rid = "seven_day_" + name.lower()
            if any(r["id"] == rid for r in rows):
                continue
            rows.append({"id": rid, "label": name, "pct": float(pct), "resets_at": parse_date(lim.get("resets_at"))})
        rows.sort(key=lambda r: (QUOTA_ORDER.index(r["id"]) if r["id"] in QUOTA_ORDER else 99, r["id"]))
        return rows, None, None


def fmt_tokens(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def fmt_age(t, now):
    s = int(max(0, now - t))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h"


def fmt_reset(t, now):
    if not t:
        return ""
    s = int(max(0, t - now))
    h, m = s // 3600, (s % 3600) // 60
    if h >= 24:
        return f"↻ {h // 24}{tr('j', 'd')} {h % 24}h"
    return f"↻ {h}h{m:02d}" if h else f"↻ {m} min"


def quota_level(p):
    return "high" if p >= 90 else "mid" if p >= 70 else "low"


IDLE_AFTER = 3600


# Claude Code marks a session idle as soon as its main thread hands back, even while a background subagent works.
def session_status(raw, agents):
    return "busy" if raw in ("idle", "?") and any(a["running"] for a in agents) else raw


def idle_sessions(sessions, now):
    """Sessions waiting for nothing: not working, and no activity for an hour."""
    return [s for s in sessions if s["status"] != "busy" and now - s["updated"] > IDLE_AFTER]


def status_label(status):
    return {"busy": tr("travaille", "working"), "idle": tr("en attente", "waiting")}.get(status, status)


COMPACT_SESSIONS = 3
DETAILED_SESSIONS = 5


# The chipmunk ("Tamia" display), drawn with cairo like the macOS one.

HAS_GI_CAIRO = None


def has_pycairo():
    """The chipmunk is drawn with cairo, which GTK hands to Python only with python3-gi-cairo."""
    global HAS_GI_CAIRO
    if HAS_GI_CAIRO is None:
        try:
            import gi

            gi.require_foreign("cairo")
            HAS_GI_CAIRO = True
        except ImportError:
            HAS_GI_CAIRO = False
    return HAS_GI_CAIRO


def mascot_mood(sessions, now):
    """Alert when a session waits on us (shown in orange), even if another one works; then working, then asleep after 3 min of calm.
    A session without a status ("?") counts as resting: nothing says that it waits on us."""
    if any(s["status"] not in ("idle", "busy", "?") for s in sessions):
        return "alert"
    if any(s["status"] == "busy" for s in sessions):
        return "working"
    if any(now - s["updated"] < 180 for s in sessions):
        return "idle"
    return "sleeping"


def mascot_click_target(sessions):
    """The session a click on the animal brings forward, in the order of mascot_mood: the first one waiting
    on us, else the first one working; None when all rest, and the click shows the menu."""
    return (next((s for s in sessions if s["status"] not in ("idle", "busy", "?")), None)
            or next((s for s in sessions if s["status"] == "busy"), None))


MOODS = ("working", "alert", "idle", "sleeping")


def mood_label(mood):
    return {"working": tr("travaille", "working"), "alert": tr("t'attend", "waiting for you"),
            "idle": tr("au repos", "resting"), "sleeping": tr("dort", "asleep")}[mood]


def quota_letter(q):
    if q["id"] == "five_hour":
        return "S"
    if q["id"] == "seven_day":
        return "W"
    if q["id"] == "seven_day_oauth_apps":
        return "A"
    name = q["id"][len("seven_day_"):] if q["id"].startswith("seven_day_") else q["label"]
    return name[:1].upper() or "?"


def frac(x):
    return x - math.floor(x)


def clamp01(x):
    return min(1.0, max(0.0, x))


def blink(t, every=3.7):
    p = t % every
    return abs(p - 0.08) / 0.08 if p < 0.16 else 1.0


# Everything that moves, as numbers, so that two moods can blend into each other.
# head_x / head_y turn the face (-1 … 1), look_x / look_y move the pupils.
POSE_KEYS = ("bob", "squash", "tail_base", "tail_tip", "tilt", "head_x", "head_y", "eye_open", "look_x", "look_y",
             "happy", "mouth", "ear", "tablet", "glow", "tap", "code", "night", "alert", "zzz", "wave")
CHART_CYCLE = 2.4


def base_pose():
    p = dict.fromkeys(POSE_KEYS, 0.0)
    p.update(eye_open=1.0, tablet=1.0, glow=0.25)
    return p


def mix_poses(a, b, k):
    return {key: a[key] + (b[key] - a[key]) * k for key in POSE_KEYS}


def mascot_pose(mood, t):
    p = base_pose()
    if mood == "working":
        beat = abs(math.sin(t * 5))
        c = frac(t / CHART_CYCLE)
        p.update(bob=-beat * 1.6, squash=(1 - beat) * 0.03, tail_base=4 * math.sin(t * 1.3), tail_tip=8 * math.sin(t * 1.3 - 0.8),
                 tilt=2 * math.sin(t * 2.5), head_y=0.7, eye_open=blink(t, 4.3), look_y=1.2,
                 happy=clamp01((c - 0.7) / 0.04) * clamp01((1 - c) / 0.04), tap=1.4, glow=0.65 + 0.35 * math.sin(t * 4), code=1.0)
    elif mood == "alert":
        hop = frac(t / 1.3)
        air = math.sin(hop / 0.35 * math.pi) if hop < 0.35 else 0.0
        p.update(bob=-air * 6, squash=0.07 * math.sin((hop - 0.35) / 0.12 * math.pi) if 0.35 <= hop < 0.47 else -air * 0.04,
                 tail_base=9 * math.sin(t * 5.5), tail_tip=17 * math.sin(t * 5.5 - 1), tilt=5 * math.sin(t * 4), head_y=-0.5,
                 eye_open=blink(t), look_y=-1.0, ear=8 * math.sin(t * 14), mouth=0.6, tablet=0.0, glow=0.0, alert=1.0, wave=1.0)
    elif mood == "idle":
        breathe = math.sin(t * 2.4)
        p.update(bob=breathe * 0.7, squash=breathe * 0.012, tail_base=5 * math.sin(t * 1.1), tail_tip=10 * math.sin(t * 1.1 - 0.8),
                 head_x=0.7 * math.sin(t * 0.45), look_x=1.1 * math.sin(t * 0.45), tilt=3 * math.sin(t * 0.45 + 0.3), eye_open=blink(t))
        twitch = frac(t / 5.3)
        if twitch < 0.12:
            p["ear"] = 14 * math.sin(twitch / 0.12 * math.pi * 2)
        yawn = frac(t / 13)
        if yawn < 0.16:
            k = math.sin(yawn / 0.16 * math.pi)
            p["mouth"] = k
            p["eye_open"] = min(p["eye_open"], 1 - 0.85 * k)
            p["head_y"] -= 0.5 * k
    else:
        breathe = math.sin(t * 1.3)
        p.update(bob=1 + breathe * 0.8, squash=-breathe * 0.025, tail_base=-4 + 2 * math.sin(t * 0.9),
                 tail_tip=-8 + 4 * math.sin(t * 0.9 - 0.6), tilt=10 + 1.5 * breathe, head_y=0.6, eye_open=0.0,
                 tablet=0.0, glow=0.0, night=1.0, zzz=1.0)
    return p


class MoodBlend:
    """Keeps the pose of the previous mood for a short cross-fade, and turns the head to the mouse."""

    def __init__(self):
        self.mood = None
        self.start = base_pose()
        self.last = base_pose()
        self.since = -100.0
        self.mouse = (0.0, 0.0)
        self.moved_at = -100.0
        self.last_t = 0.0
        self.attention = self.gaze_x = self.gaze_y = 0.0

    def pose(self, mood, t):
        if self.mood != mood:
            if self.mood is not None:
                self.start, self.since = self.last, t
            self.mood = mood
        k = clamp01((t - self.since) / 0.8)
        target = mascot_pose(mood, t)
        self.last = target if k >= 1 else mix_poses(self.start, target, k * k * (3 - 2 * k))
        return self.last

    def follow(self, dx, dy, t, p, always=False):
        """(dx, dy): the mouse from the centre of the face, y down. While it moves, and for 4 s after, the head follows it;
        with always, as long as it is awake (the cat)."""
        if math.hypot(dx - self.mouse[0], dy - self.mouse[1]) > 1:
            self.mouse = (dx, dy)
            self.moved_at = t
        dt = min(0.1, max(0.0, t - self.last_t))
        self.last_t = t
        d = max(1.0, math.hypot(dx, dy))
        reach = min(1.0, d / 90)
        self.attention += ((1.0 if (always or t - self.moved_at < 4) and p["night"] < 0.5 else 0.0) - self.attention) * min(1, dt * 3)
        self.gaze_x += (dx / d * reach - self.gaze_x) * min(1, dt * 8)
        self.gaze_y += (dy / d * reach - self.gaze_y) * min(1, dt * 8)
        a = self.attention
        p["head_x"] += (self.gaze_x - p["head_x"]) * a
        p["head_y"] += (self.gaze_y - p["head_y"]) * a
        p["look_x"] += (1.3 * self.gaze_x - p["look_x"]) * a
        p["look_y"] += (1.3 * self.gaze_y - p["look_y"]) * a
        p["tilt"] += (5 * self.gaze_x - p["tilt"]) * a


def bezier(a, b, c, d, u):
    v = 1 - u
    return (v ** 3 * a[0] + 3 * v * v * u * b[0] + 3 * v * u * u * c[0] + u ** 3 * d[0],
            v ** 3 * a[1] + 3 * v * v * u * b[1] + 3 * v * u * u * c[1] + u ** 3 * d[1])


def tail_spine(p):
    """The tail's centre line, from its root behind the body to the curled tip, bent more toward the tip."""
    root, n, points = (44, 92), 56, []
    for i in range(n + 1):
        s = i / n
        q = (bezier(root, (31, 92), (23, 81), (23, 67), s * 2) if s < 0.5
             else bezier((23, 67), (23, 57), (19, 50), (13, 47), s * 2 - 1))
        a = math.radians(p["tail_base"] + (p["tail_tip"] - p["tail_base"]) * s)
        dx, dy = q[0] - root[0], q[1] - root[1]
        points.append((root[0] + dx * math.cos(a) - dy * math.sin(a), root[1] + dx * math.sin(a) + dy * math.cos(a)))
    return points


def tail_band(spine, k):
    """The outline of a band of the tail: k = 1 is the whole tail, smaller k the stripes inside."""
    left, right, tangent = [], [], 0.0
    last = len(spine) - 1
    for i, (x, y) in enumerate(spine):
        s = i / last
        a, b = spine[max(0, i - 1)], spine[min(last, i + 1)]
        tx, ty = b[0] - a[0], b[1] - a[1]
        length = max(0.001, math.hypot(tx, ty))
        tangent = math.atan2(ty, tx)
        w = k * (3 + 5 * math.sin(math.pi * s ** 0.6))
        left.append((x - ty / length * w, y + tx / length * w))
        right.append((x + ty / length * w, y - tx / length * w))
    tip, r = spine[-1], k * 3
    cap = [(tip[0] + r * math.cos(tangent + math.pi / 2 - math.pi * j / 12), tip[1] + r * math.sin(tangent + math.pi / 2 - math.pi * j / 12))
           for j in range(1, 12)]
    return left + cap + right[::-1]


def hex_rgb(h):
    return ((h >> 16 & 0xFF) / 255, (h >> 8 & 0xFF) / 255, (h & 0xFF) / 255)


FUR_ORANGE, FUR_DARK, FUR_CREAM, INK_BLUE = hex_rgb(0xD9823B), hex_rgb(0x7B3F1E), hex_rgb(0xF6DFB8), hex_rgb(0x1B2230)
EAR_PINK, SCREEN_CYAN, WHITE, ORANGE = hex_rgb(0xEFA77A), hex_rgb(0x45D4FF), (1.0, 1.0, 1.0), hex_rgb(0xFF9F0A)
# Telula, a black tricolour miniature American shepherd: black coat with a dark outline on the sky, white blaze, muzzle and chest, tan eyebrows and cheeks, brown eyes, pink tongue.
DOG_BLACK, DOG_RIM, DOG_SHEEN, DOG_WHITE = hex_rgb(0x23242A), hex_rgb(0x666C80), hex_rgb(0x454955), hex_rgb(0xF4F1EA)
DOG_TAN, DOG_EYE, DOG_INK, TONGUE, BONE = hex_rgb(0xC47A3A), hex_rgb(0xA45A2A), hex_rgb(0x111216), hex_rgb(0xEC7F93), hex_rgb(0xF3E6CC)
DOG_EDGE = hex_rgb(0x0C0D10)
# Shuby, a long-haired tortoiseshell tabby: brown coat with ginger and dark patches, tabby stripes, white chin and bib, green eyes, pink nose, red bow.
CAT_FUR, CAT_GINGER, CAT_DARK, CAT_WHITE, CAT_MUZZLE = hex_rgb(0xBFA07F), hex_rgb(0xD39A5C), hex_rgb(0x5C4C40), hex_rgb(0xF3EEE6), hex_rgb(0xDDD3C6)
CAT_EYE, CAT_NOSE, CAT_INK, BOW_RED, BOW_SHADE = hex_rgb(0xC2C483), hex_rgb(0xD9958C), hex_rgb(0x2A211C), hex_rgb(0xE3261F), hex_rgb(0x8E1410)
YARN_TEAL = hex_rgb(0x4FA89A)
MASCOT_DISK, RING_WIDTH, RING_STEP, RING_GAP = 104, 5, 10, 70
# Room around the outer ring, for the weekday marker; the coffee cup badge in the top left corner toggles the screen kept on.
RING_MARGIN, CUP_INSET, CUP_RADIUS = 6, 18, 10


def quota_rgb(p):
    return hex_rgb(0xFF453A) if p >= 90 else hex_rgb(0xFF9F0A) if p >= 70 else hex_rgb(0x34C759)


# The weekly gauges are split in fifths (20 % each) by thin dark marks.
QUOTA_SPLITS, SPLIT_ALPHA, SPLIT_WIDTH = 5, 0.35, 2


def splits_quota(q):
    return q["id"].startswith("seven_day")


def workday_section(resets_at, now):
    """Each fifth of a weekly gauge is one weekday (Monday to Friday) of the quota's week, the reset day being the
    first. A weekend keeps the section of the weekday before it, or Monday's when the week starts on a weekend."""
    if resets_at is None or not resets_at - 7 * 86400 <= now < resets_at:
        return None
    day = datetime.fromtimestamp(resets_at).date() - timedelta(days=7)
    today = datetime.fromtimestamp(now).date()
    workdays = 0
    while day <= today:
        workdays += day.weekday() < 5
        day += timedelta(days=1)
    return min(max(workdays, 1), QUOTA_SPLITS) - 1


def pace_level(pct, k):
    """The weekly pace: 0 while the quota stays under today's share (20 % a weekday), 1 in the last quarter of
    today's 20 %, 2 once past it."""
    budget = (k + 1) * 100 / QUOTA_SPLITS
    return 2 if pct > budget else 1 if pct > budget - 25 / QUOTA_SPLITS else 0


def cup_badge(side):
    """The centre of the coffee cup badge, in the top right corner of the round overlay."""
    return side - CUP_INSET, CUP_INSET


def day_marker(cr, tip, angle, pct, k):
    """A small triangle whose tip is at `tip`, pointing towards `angle` (radians, y down), coloured by the pace."""
    bx, by = tip[0] - 4 * math.cos(angle), tip[1] - 4 * math.sin(angle)
    sx, sy = -3.5 * math.sin(angle), 3.5 * math.cos(angle)
    poly(cr, [tip, (bx + sx, by + sy), (bx - sx, by - sy)], close=True)
    if pct < 0:
        fill(cr, WHITE, 0.85)
    else:
        fill(cr, hex_rgb((0x34C759, 0xFF9F0A, 0xFF453A)[pace_level(pct, k)]))


def draw_day_marker(widget, cr, k, pct):
    w, h = widget.get_allocated_width(), widget.get_allocated_height()
    day_marker(cr, (w * (k + 0.5) / QUOTA_SPLITS, h - 0.5), math.pi / 2, pct, k)
    return False


def draw_bar_splits(widget, cr):
    w, h = widget.get_allocated_width(), widget.get_allocated_height()
    cr.set_source_rgba(0, 0, 0, SPLIT_ALPHA)
    for k in range(1, QUOTA_SPLITS):
        cr.rectangle(round(w * k / QUOTA_SPLITS) - SPLIT_WIDTH / 2, max(0, (h - 5) / 2), SPLIT_WIDTH, min(h, 5))
    cr.fill()
    return False


def mascot_side(rings):
    return MASCOT_DISK + 2 * (7 + (max(rings, 1) - 1) * RING_STEP + RING_WIDTH / 2 + RING_MARGIN)


class Saved:
    def __init__(self, cr):
        self.cr = cr

    def __enter__(self):
        self.cr.save()
        return self.cr

    def __exit__(self, *_):
        self.cr.restore()


class Faded:
    """Draws what is inside at an opacity, as one layer."""

    def __init__(self, cr, alpha):
        self.cr, self.alpha = cr, alpha

    def __enter__(self):
        self.cr.push_group()
        return self.cr

    def __exit__(self, *_):
        self.cr.pop_group_to_source()
        self.cr.paint_with_alpha(self.alpha)


def oval(cr, cx, cy, rx, ry):
    cr.new_path()
    if rx <= 0 or ry <= 0:
        return
    with Saved(cr):
        cr.translate(cx, cy)
        cr.scale(rx, ry)
        cr.arc(0, 0, 1, 0, 2 * math.pi)
    cr.close_path()


def rounded(cr, x, y, w, h, r):
    cr.new_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def poly(cr, points, close=False):
    cr.new_path()
    cr.move_to(*points[0])
    for pt in points[1:]:
        cr.line_to(*pt)
    if close:
        cr.close_path()


def curve(cr, start, control, end):
    """A quadratic curve, as cairo only draws cubic ones."""
    x0, y0 = start
    cr.new_path()
    cr.move_to(x0, y0)
    cr.curve_to(x0 + 2 / 3 * (control[0] - x0), y0 + 2 / 3 * (control[1] - y0),
                end[0] + 2 / 3 * (control[0] - end[0]), end[1] + 2 / 3 * (control[1] - end[1]), *end)


def fill(cr, rgb, alpha=1.0):
    cr.set_source_rgba(*rgb, alpha)
    cr.fill()


def stroke(cr, rgb, width, alpha=1.0):
    cr.set_source_rgba(*rgb, alpha)
    cr.set_line_width(width)
    cr.set_line_cap(1)
    cr.set_line_join(1)
    cr.stroke()


def inked(cr, rgb, line=2.0, ink=INK_BLUE):
    cr.set_source_rgba(*rgb, 1)
    cr.fill_preserve()
    stroke(cr, ink, line)


def glow(cr, draw, rgb, alpha, spread):
    """A soft halo around a shape: the shape stroked wider and fainter, as cairo has no blur."""
    for i in range(4, 0, -1):
        draw()
        stroke(cr, rgb, spread * i / 2, alpha / 4)


def centered_text(cr, text, x, y, size, rgb, alpha, mono=False, halo=None):
    cr.select_font_face("monospace" if mono else "sans-serif", 0, 1)
    cr.set_font_size(size)
    ext = cr.text_extents(text)
    cr.new_path()
    cr.move_to(x - ext.x_bearing - ext.width / 2, y - ext.y_bearing - ext.height / 2)
    cr.text_path(text)
    if halo:
        cr.set_source_rgba(*halo, alpha * 0.45)
        cr.set_line_width(1.6)
        cr.stroke_preserve()
    fill(cr, rgb, alpha)


def trimmed(points, part):
    """The start of a polyline, `part` of its length."""
    lengths = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]
    left, out = sum(lengths) * part, [points[0]]
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        if left >= length:
            out.append(b)
            left -= length
            continue
        k = left / length if length else 0
        out.append((a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k))
        break
    return out


def draw_mascot(cr, size, p, t, dog=False, weather=None, cat=False):
    """The chipmunk of the logo (or Telula, the dog, or Shuby, the cat), seen from the front, drawn in a 100 × 100 box and moved by the clock."""
    import cairo

    if dog or cat:
        # The dog's ball and the cat's yarn only show while a session works: at rest, their paws are empty.
        p = {**p, "tablet": p["tablet"] * p["code"]}
    with Saved(cr):
        cr.scale(size / 100, size / 100)
        gradient = cairo.RadialGradient(50, 38, 0, 50, 38, 62)
        gradient.add_color_stop_rgb(0, *hex_rgb(0x252C3B))
        gradient.add_color_stop_rgb(1, *hex_rgb(0x12151B))
        oval(cr, 50, 50, 50, 50)
        cr.set_source(gradient)
        cr.fill_preserve()
        if dog or cat:
            with Saved(cr):
                cr.clip()
                (draw_seaside if dog else draw_window_view)(cr, p, t, weather)
            oval(cr, 50, 50, 50, 50)
        tamia_room = not dog and not cat
        cr.set_source_rgba(*hex_rgb(0x070A18), 0.55 * p["night"] if tamia_room else 0)
        cr.fill()
        if p["alert"] > 0.02:
            pulse = 0.5 + 0.5 * math.sin(t * 5)
            glow(cr, lambda: oval(cr, 50, 50, 48, 48), ORANGE, p["alert"] * (0.35 + 0.5 * pulse), 1.5 + pulse)
        oval(cr, 50, 50, 50, 50)
        cr.clip()

        if p["night"] > 0.01 and tamia_room:
            for i, (sx, sy) in enumerate([(18, 30), (30, 12), (88, 40), (12, 48), (64, 8), (90, 60), (76, 14)]):
                r = 0.6 + 0.4 * (i % 3)
                oval(cr, sx, sy, r, r)
                fill(cr, WHITE, p["night"] * (0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 1.7 + i * 2.3))))
            with Faded(cr, p["night"]):
                oval(cr, 22, 18, 5, 5)
                fill(cr, hex_rgb(0xFBE7B5))
                oval(cr, 24.5, 16.2, 4.4, 4.4)
                fill(cr, hex_rgb(0x0E1220))

        dim = 1 - 0.6 * p["night"]
        win_alpha = (0.22 + 0.2 * p["code"]) * dim * (1 if tamia_room else 0)
        rounded(cr, 22, 10, 56, 34, 4)
        stroke(cr, SCREEN_CYAN, 1.5, win_alpha)
        for i in range(3):
            oval(cr, 66 + i * 4, 15, 1.1, 1.1)
            fill(cr, SCREEN_CYAN, min(1, win_alpha * 1.6))
        with Saved(cr):
            cr.rectangle(22, 19, 56, 44 - 21)
            cr.clip()
            scroll = frac(t * 0.8) * p["code"]
            row = int(math.floor(t * 0.8))
            for i in range(6):
                y = 22 + (i - scroll) * 5
                n = row + i if p["code"] > 0.5 else i
                indent = (n * 7) % 3 * 4
                w = 8 + (n * 13) % 5 * 3.5
                poly(cr, [(27 + indent, y), (27 + indent + w, y)])
                stroke(cr, SCREEN_CYAN, 1.6, (0.14 + 0.22 * p["code"]) * clamp01((y - 19) / 4) * dim * (1 if tamia_room else 0))

        if weather and tamia_room:
            kind = weather["kind"]
            draw_weather(cr, kind, weather["wind"], p["night"], t, 0.0 if kind == "clear" else 0.55)

        with Saved(cr):
            still = 1 - p["wave"] if cat else 1
            cr.translate(50, 100 + p["bob"] * still)
            cr.scale(1 + p["squash"] * still, 1 - p["squash"] * still)
            cr.translate(-50, -100)
            if dog:
                draw_dog(cr, p, t)
            elif cat:
                draw_cat(cr, p, t)
            else:
                draw_chipmunk(cr, p, t)
            if not cat:
                draw_held(cr, p, t, dog)

        if p["code"] > 0.02 and tamia_room:
            for i, glyph in enumerate(["{ }", "</>", "01", "λ", "( )", ";", "=>"]):
                q = frac(t * 0.38 + i / 7)
                a = p["code"] * math.sin(q * math.pi) * 0.9
                centered_text(cr, glyph, 84 + 5 * q + 3 * math.sin(i * 2.1 + q * 5), 70 - q * 50, 4.5 + 2.5 * q,
                              WHITE, a, mono=True, halo=SCREEN_CYAN)

        if p["zzz"] > 0.02:
            for i in range(3):
                q = frac(t * 0.3 + i / 3)
                centered_text(cr, "z", 74 + 10 * q + 2 * math.sin(q * 6), 40 - 26 * q, 5 + 6 * q, WHITE, 0.85 * p["zzz"] * math.sin(q * math.pi))

        if p["alert"] > 0.02:
            pop = 0.85 + 0.15 * abs(math.sin(t * 6))
            with Faded(cr, p["alert"]), Saved(cr):
                cr.translate(80, 22)
                cr.rotate(math.radians(12 * math.sin(t * 9)))
                cr.scale(pop, pop)
                for r, a in ((10, 0.2), (9, 0.35)):
                    oval(cr, 0, 0, r, r)
                    fill(cr, ORANGE, a)
                oval(cr, 0, 0, 7, 7)
                fill(cr, ORANGE)
                centered_text(cr, "!", 0, 0, 10, WHITE, 1)


SKIES = {"clear": (0x1F6FD0, 0x86C8F6), "partly": (0x2D78CF, 0x98CDF2), "cloudy": (0x6C7E92, 0xAEBBC8), "fog": (0x96A2AD, 0xC8CFD5),
         "rain": (0x4C5B6C, 0x8492A2), "snow": (0x8A9AAD, 0xD3DCE4), "storm": (0x2B3240, 0x586273)}
SEAS = {"clear": (0x3F8AD2, 0x163F78), "partly": (0x3F8AD2, 0x163F78), "storm": (0x34495E, 0x141F2C)}
CLOUDS = {"clear": (1, 0xFFFFFF), "partly": (3, 0xFFFFFF), "cloudy": (5, 0xDCE2E8), "fog": (2, 0xDCE2E8),
          "rain": (5, 0x8C97A5), "snow": (4, 0xDCE2E8), "storm": (5, 0x5C6676)}


def mix_rgb(a, b, k):
    return tuple(x + (y - x) * k for x, y in zip(a, b))


def draw_seaside(cr, p, t, weather=None):
    """Telula's background, from the photos: the sky and the sea, with the weather of the configured city (sunny without
    one). It gets dark at night there, and while Telula sleeps."""
    import cairo

    kind = weather["kind"] if weather else "clear"
    wind = weather["wind"] if weather else 10.0
    dark = max(p["night"], 0.0 if not weather or weather["day"] else 1.0)
    calm = kind in ("clear", "partly")

    top, bottom = SKIES[kind]
    sky = cairo.LinearGradient(0, 0, 0, 64)
    sky.add_color_stop_rgb(0, *hex_rgb(top))
    sky.add_color_stop_rgb(1, *hex_rgb(bottom))
    cr.rectangle(0, 0, 100, 64)
    cr.set_source(sky)
    cr.fill()
    top, bottom = SEAS.get(kind, (0x4D6F8F, 0x1E3A58))
    sea = cairo.LinearGradient(0, 62, 0, 100)
    sea.add_color_stop_rgb(0, *hex_rgb(top))
    sea.add_color_stop_rgb(1, *hex_rgb(bottom))
    cr.rectangle(0, 62, 100, 38)
    cr.set_source(sea)
    cr.fill()
    poly(cr, [(0, 62.3), (100, 62.3)])
    stroke(cr, hex_rgb(0xCFE8FA), 0.8, 0.6)
    rough = 1 + min(2.0, wind / 25)
    for i in range(int(9 * rough)):
        y = 65 + (i * 7) % 30
        x = frac(t * 0.02 * rough + i * 0.37) * 120 - 10
        w = 3 + i % 3 * 2
        poly(cr, [(x, y), (x + w, y)])
        stroke(cr, WHITE, 0.8, (0.25 + 0.35 * (0.5 + 0.5 * math.sin(t * 2 + i))) * (1 - 0.6 * dark))

    sun = (1 - dark) * calm
    if sun > 0.01:
        with Faded(cr, sun):
            for r, a in ((16, 0.12), (12.5, 0.2), (9.5, 0.35)):
                oval(cr, 24, 24, r, r)
                fill(cr, hex_rgb(0xFFF6CF), a)
            for i in range(10):
                a = t * 0.25 + i / 10 * 2 * math.pi
                poly(cr, [(24 + 9.5 * math.cos(a), 24 + 9.5 * math.sin(a)), (24 + 12.5 * math.cos(a), 24 + 12.5 * math.sin(a))])
                stroke(cr, hex_rgb(0xFFE9A0), 1.2, 0.8)
            oval(cr, 24, 24, 7, 7)
            fill(cr, hex_rgb(0xFFF1B8))
            for i in range(5):
                y = 64 + i * 2.6
                w = 5 - i * 0.6 + 1.2 * math.sin(t * 3 + i * 1.7)
                poly(cr, [(24 - w, y), (24 + w, y)])
                stroke(cr, hex_rgb(0xFFF1B8), 1.0, 0.55)

    cr.rectangle(0, 0, 100, 100)
    fill(cr, hex_rgb(0x070A18), 0.8 * dark)
    night_sky = dark * {"clear": 1.0, "partly": 0.7}.get(kind, 0.0)
    if night_sky > 0.01:
        for i, (sx, sy) in enumerate([(18, 30), (30, 12), (88, 40), (12, 48), (64, 8), (90, 60), (76, 14)]):
            r = 0.6 + 0.4 * (i % 3)
            oval(cr, sx, sy, r, r)
            fill(cr, WHITE, night_sky * (0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 1.7 + i * 2.3))))
        with Saved(cr):
            cr.new_path()
            cr.rectangle(0, 0, 100, 100)
            cr.new_sub_path()
            cr.arc(26.5, 16.2, 4.4, 0, 2 * math.pi)
            cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            cr.clip()
            oval(cr, 24, 18, 5, 5)
            fill(cr, hex_rgb(0xFBE7B5), night_sky)

    draw_weather(cr, kind, wind, dark, t)


WINDOW_GLASS = (14, 6, 72, 60)


def window_dark(p, weather):
    """How dark it is at Shuby's window: night in the configured city, or Shuby asleep."""
    return max(p["night"], 0.0 if not weather or weather["day"] else 1.0)


def draw_window_view(cr, p, t, weather=None):
    """Shuby's background: a window over the hills with the weather of the configured city (sunny without one), a wooden
    sill with a plant, and a butterfly fluttering outside by fair days. The room gets dark at night there, and while
    Shuby sleeps."""
    import cairo

    kind = weather["kind"] if weather else "clear"
    wind = weather["wind"] if weather else 10.0
    dark = window_dark(p, weather)
    wall = cairo.LinearGradient(0, 0, 0, 100)
    wall.add_color_stop_rgb(0, *hex_rgb(0x463C48))
    wall.add_color_stop_rgb(1, *hex_rgb(0x2B2631))
    cr.rectangle(0, 0, 100, 100)
    cr.set_source(wall)
    cr.fill()

    with Saved(cr):
        cr.rectangle(*WINDOW_GLASS)
        cr.clip()
        top, bottom = SKIES[kind]
        sky = cairo.LinearGradient(0, 6, 0, 66)
        sky.add_color_stop_rgb(0, *hex_rgb(top))
        sky.add_color_stop_rgb(1, *hex_rgb(bottom))
        cr.rectangle(*WINDOW_GLASS)
        cr.set_source(sky)
        cr.fill()
        sun = (1 - dark) * (kind in ("clear", "partly"))
        if sun > 0.01:
            with Faded(cr, sun):
                for r, a in ((15, 0.12), (11.5, 0.2), (8.5, 0.35)):
                    oval(cr, 28, 20, r, r)
                    fill(cr, hex_rgb(0xFFF6CF), a)
                for i in range(10):
                    a = t * 0.25 + i / 10 * 2 * math.pi
                    poly(cr, [(28 + 8.5 * math.cos(a), 20 + 8.5 * math.sin(a)), (28 + 11 * math.cos(a), 20 + 11 * math.sin(a))])
                    stroke(cr, hex_rgb(0xFFE9A0), 1.1, 0.8)
                oval(cr, 28, 20, 6, 6)
                fill(cr, hex_rgb(0xFFF1B8))
        oval(cr, 30, 70, 34, 14)
        fill(cr, hex_rgb(0x6E9F62))
        oval(cr, 76, 72, 30, 15)
        fill(cr, hex_rgb(0x5B8C54))
        cr.rectangle(*WINDOW_GLASS)
        fill(cr, hex_rgb(0x070A18), 0.75 * dark)
        stars = dark * {"clear": 1.0, "partly": 0.7}.get(kind, 0.0)
        if stars > 0.01:
            for i, (sx, sy) in enumerate([(20, 30), (34, 12), (80, 40), (18, 48), (64, 10), (82, 22), (52, 26)]):
                r = 0.6 + 0.4 * (i % 3)
                oval(cr, sx, sy, r, r)
                fill(cr, WHITE, stars * (0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 1.7 + i * 2.3))))
            with Saved(cr):
                cr.new_path()
                cr.rectangle(0, 0, 100, 100)
                cr.new_sub_path()
                cr.arc(30.5, 16.2, 4.4, 0, 2 * math.pi)
                cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
                cr.clip()
                oval(cr, 28, 18, 5, 5)
                fill(cr, hex_rgb(0xFBE7B5), stars)
        draw_weather(cr, kind, wind, dark, t)
        shown = butterfly_shown(p, weather)
        if shown > 0.01:
            with Faded(cr, shown):
                draw_butterfly(cr, *butterfly_spot(t), t)
        sheen = cairo.LinearGradient(14, 6, 44, 40)
        sheen.add_color_stop_rgba(0, 1, 1, 1, 0.12)
        sheen.add_color_stop_rgba(1, 1, 1, 1, 0)
        cr.rectangle(*WINDOW_GLASS)
        cr.set_source(sheen)
        cr.fill()

    wood, shade = hex_rgb(0xEDE4D6), hex_rgb(0xA99C8A)
    x, y, w, h = WINDOW_GLASS
    cr.rectangle(x - 1.6, y - 1.6, w + 3.2, h + 3.2)
    stroke(cr, wood, 3.2)
    cr.rectangle(x - 3.3, y - 3.3, w + 6.6, h + 6.6)
    stroke(cr, shade, 0.6)
    for line in ([(50, 6), (50, 66)], [(14, 34), (86, 34)]):
        poly(cr, line)
        stroke(cr, wood, 2.2)

    rounded(cr, 6, 65, 88, 6, 1.5)
    fill(cr, hex_rgb(0x9C6B45))
    cr.rectangle(6, 65, 88, 1.6)
    fill(cr, hex_rgb(0xC08A5E))
    cr.rectangle(8, 71, 84, 1.4)
    fill(cr, hex_rgb(0x5E3E28))

    with Saved(cr):
        cr.translate(80, 58)
        cr.rotate(math.radians(3 * math.sin(t * 0.8)))
        for angle, length in ((-50, 9), (-20, 11), (10, 10.5), (40, 8.5), (-75, 7)):
            with Saved(cr):
                cr.rotate(math.radians(angle))
                oval(cr, 0, -length / 2, 2.2, length / 2)
                fill(cr, hex_rgb(0x4F9A55))
                poly(cr, [(0, -1), (0, -length + 1.5)])
                stroke(cr, hex_rgb(0x2F6B38), 0.5)
    poly(cr, [(75.5, 58), (84.5, 58), (83, 65.2), (77, 65.2)], close=True)
    fill(cr, hex_rgb(0xC0663F))
    cr.rectangle(75, 57.2, 10, 2)
    fill(cr, hex_rgb(0xD47A50))

    cr.rectangle(0, 0, 100, 100)
    fill(cr, hex_rgb(0x070A18), 0.55 * dark)


def butterfly_spot(t):
    """The butterfly outside the window: it flutters around the panes."""
    return 50 + 26 * math.sin(t * 0.29) + 4 * math.sin(t * 1.3), 26 + 11 * math.sin(t * 0.47 + 1) + 2 * math.sin(t * 2.1)


def butterfly_shown(p, weather):
    """It shows only by fair days, and fades at night and in rain, snow, fog or storms."""
    kind = weather["kind"] if weather else "clear"
    return (1 - window_dark(p, weather)) * (kind in ("clear", "partly", "cloudy"))


def draw_butterfly(cr, x, y, t):
    flap = 0.25 + 0.75 * abs(math.sin(t * 12))
    edge, body = hex_rgb(0x5A3A1E), hex_rgb(0x3A2615)
    with Saved(cr):
        cr.translate(x, y)
        cr.rotate(math.radians(12 * math.sin(t * 1.3)))
        cr.scale(1.4, 1.4)
        for side in (-1, 1):
            with Saved(cr):
                cr.scale(side * flap, 1)
                for (wx, wy, rx, ry), color in (((2.2, -1.6, 2.4, 2), 0xF6A13A), ((1.7, 1.4, 1.6, 1.5), 0xF7C948)):
                    oval(cr, wx, wy, rx, ry)
                    cr.set_source_rgba(*hex_rgb(color), 1)
                    cr.fill_preserve()
                    stroke(cr, edge, 0.4)
                oval(cr, 2.8, -2, 0.6, 0.6)
                fill(cr, WHITE, 0.8)
        oval(cr, 0, 0, 0.55, 2.2)
        fill(cr, body)
        for side in (-1, 1):
            curve(cr, (0, -2), (side * 0.6, -3.6), (side * 1.4, -4))
            stroke(cr, body, 0.35)


def draw_weather(cr, kind, wind, dark, t, clouds=1.0):
    """What the weather puts in the sky: clouds (scaled by clouds), rain, snow, fog, lightning. Telula's sea view and
    Tamia's dark room both show it."""
    count, color = CLOUDS[kind]
    shade = mix_rgb(hex_rgb(color), hex_rgb(0x1A2130), 0.8 * dark)
    if count and clouds > 0.01:
        with Faded(cr, 0.85 * clouds):
            for i in range(count):
                k = 0.7 + 0.35 * ((i * 5) % 3) / 2
                y = (12, 30, 20, 6, 38)[i]
                x = -15 + 130 * frac(t * (0.006 + wind / 4000) + i * 0.29)
                for ox, oy, r in ((0, 0, 4), (4.5, -1.5, 5), (9, 0, 3.8), (4.5, 1.6, 4.2)):
                    oval(cr, x + ox * k, y + oy * k, r * k * 1.3, r * k)
                    fill(cr, shade)

    if kind in ("rain", "storm"):
        slant = min(0.7, wind / 50)
        for i in range(45 if kind == "storm" else 30):
            x = (i * 37) % 104 - 2
            y = frac(t * 1.3 + i * 0.137) * 112 - 6
            poly(cr, [(x, y), (x - 4 * slant, y + 4)])
            stroke(cr, hex_rgb(0xCFE3F5), 0.7, 0.65)
    elif kind == "snow":
        for i in range(28):
            y = frac(t * 0.12 + i * 0.173) * 110 - 5
            x = (i * 41) % 100 + 3 * math.sin(t * 0.8 + i)
            r = 0.6 + 0.4 * (i % 3)
            oval(cr, x, y, r, r)
            fill(cr, WHITE, 0.9)
    elif kind == "fog":
        for i, y in enumerate((40, 56, 72)):
            x = 50 + 20 * math.sin(t * 0.07 + i * 2)
            oval(cr, x, y, 70, 5)
            fill(cr, hex_rgb(0xE4E8EC), 0.35 * (1 - 0.5 * dark))
    if kind == "storm":
        flash = frac(t / 7)
        if flash < 0.05:
            k = 1 - flash / 0.05
            cr.rectangle(0, 0, 100, 100)
            fill(cr, WHITE, 0.35 * k)
            poly(cr, [(72, 4), (66, 18), (71, 18), (64, 34), (76, 15), (70, 15), (75, 4)], close=True)
            fill(cr, hex_rgb(0xFFF6C0), k)


def draw_chipmunk(cr, p, t):
    spine = tail_spine(p)
    poly(cr, tail_band(spine, 1), close=True)
    inked(cr, FUR_ORANGE)
    poly(cr, tail_band(spine, 0.66), close=True)
    fill(cr, FUR_DARK)
    poly(cr, tail_band(spine, 0.34), close=True)
    fill(cr, FUR_ORANGE)

    oval(cr, 50, 88, 24, 23)
    inked(cr, FUR_ORANGE)
    oval(cr, 50, 90, 13.5, 17)
    fill(cr, FUR_CREAM)
    for side in (-1, 1):
        curve(cr, (50 + side * 18, 74), (50 + side * 23, 85), (50 + side * 21, 98))
        stroke(cr, FUR_DARK, 3)

    hx, hy = p["head_x"], p["head_y"]
    with Saved(cr):
        cr.translate(50, 66)
        cr.rotate(math.radians(p["tilt"]))
        cr.translate(-50, -66)
        cr.translate(1.5 * hx, 1.2 * hy)
        for side in (-1, 1):
            ex, ey = 50 + side * 15 - 1.2 * hx, 30.5 - 0.8 * hy
            with Saved(cr):
                cr.translate(ex, ey + 6)
                cr.rotate(math.radians(side * (20 + (p["ear"] if side > 0 else 0))))
                cr.translate(-ex, -ey - 6)
                oval(cr, ex, ey, 5.5, 7.5)
                inked(cr, FUR_ORANGE, 1.8)
                oval(cr, ex, ey + 1, 2.8, 4.6)
                fill(cr, EAR_PINK)
        oval(cr, 50, 48, 21, 18.5)
        inked(cr, FUR_ORANGE)

        with Saved(cr):
            oval(cr, 50, 48, 20, 17.5)
            cr.clip()
            cr.translate(3.2 * hx, 2.2 * hy)
            poly(cr, [(50, 29), (50, 38)])
            stroke(cr, FUR_DARK, 3.2)
            for side in (-1, 1):
                curve(cr, (50 + side * 5, 38.5), (50 + side * 10, 35.5), (50 + side * 17, 37))
                stroke(cr, FUR_CREAM, 2.4)
                curve(cr, (50 + side * 11.5, 45), (50 + side * 17, 44), (50 + side * 21, 40))
                stroke(cr, FUR_DARK, 3)
                curve(cr, (50 + side * 5, 50), (50 + side * 12, 51), (50 + side * 18, 48))
                stroke(cr, FUR_CREAM, 2.6)

        with Saved(cr):
            cr.translate(3.2 * hx, 2.2 * hy)
            puff = 0.4 * p["code"] * math.sin(t * 9)
            for side in (-1, 1):
                oval(cr, 50 + side * 9, 57, 9.5, 7 + puff)
                inked(cr, FUR_CREAM, 1.4)
            oval(cr, 50, 54.5, 6.5, 5)
            inked(cr, FUR_CREAM, 1.4)
            oval(cr, 50, 51.8, 2.8, 2)
            fill(cr, INK_BLUE)
            if p["mouth"] > 0.1:
                oval(cr, 50, 58, 1.6 + 0.6 * p["mouth"], 0.8 + 2 * p["mouth"])
                fill(cr, hex_rgb(0x4A1E1E))
            else:
                curve(cr, (46.5, 56), (48, 58), (50, 55.5))
                stroke(cr, INK_BLUE, 1.1)
                curve(cr, (50, 55.5), (52, 58), (53.5, 56))
                stroke(cr, INK_BLUE, 1.1)
            for side in (-1, 1):
                cx, cy = 50 + side * 8.5, 45.0
                if p["happy"] > 0.5:
                    curve(cr, (cx - 3, cy + 1.5), (cx, cy - 4), (cx + 3, cy + 1.5))
                    stroke(cr, INK_BLUE, 1.6)
                    oval(cr, cx + side * 3, cy + 7, 2.6, 1.4)
                    fill(cr, EAR_PINK, 0.8)
                elif p["eye_open"] > 0.2:
                    ex, ey = cx + 0.9 * p["look_x"], cy + 0.8 * p["look_y"]
                    oval(cr, ex, ey, 3.1, 3.7 * p["eye_open"])
                    fill(cr, INK_BLUE)
                    if p["eye_open"] > 0.6:
                        oval(cr, ex + 1.1, ey - 1.3, 1.05, 1.05)
                        fill(cr, WHITE)
                        oval(cr, ex - 1, ey + 1.4, 0.5, 0.5)
                        fill(cr, WHITE, 0.7)
                else:
                    curve(cr, (cx - 3.2, cy), (cx, cy + 3), (cx + 3.2, cy))
                    stroke(cr, INK_BLUE, 1.4)

def rimmed(cr, rgb, line=1.4):
    """Fills a black part of the dog and outlines it in near black: a soft line between two black parts, a clear one on the sky."""
    cr.set_source_rgba(*rgb, 1)
    cr.fill_preserve()
    stroke(cr, DOG_EDGE, line)


def fur_oval(cr, cx, cy, rx, ry, tufts, depth, start=0.0, end=2 * math.pi):
    """An oval whose edge is cut in small tufts of fur, between the angles start and end (y down)."""
    cr.new_path()
    n = tufts * 2
    for i in range(n + 1):
        a = start + (end - start) * i / n
        r = 1 - depth * (i % 2)
        (cr.line_to if i else cr.move_to)(cx + rx * r * math.cos(a), cy + ry * r * math.sin(a))
    cr.close_path()


def draw_dog(cr, p, t):
    """Telula, the dog of the "Telula" display: same frame and poses as the chipmunk, a wagging tail in place of the bushy one."""
    wag = 2.2 * p["tail_tip"] + 1.2 * p["tail_base"]
    with Saved(cr):
        cr.translate(68, 92)
        cr.rotate(math.radians(40 + wag))
        cr.new_path()
        cr.move_to(-3, 2)
        cr.curve_to(-9, -8, -6, -20, 1, -25)
        cr.curve_to(5, -19, 8, -8, 4, 2)
        cr.close_path()
        rimmed(cr, DOG_BLACK)
        oval(cr, 1, -23, 2.6, 2.8)
        fill(cr, DOG_WHITE)

    oval(cr, 50, 88, 24, 23)
    rimmed(cr, DOG_BLACK, 1.8)
    for side in (-1, 1):
        oval(cr, 50 + side * 17, 101, 6, 7)
        fill(cr, DOG_TAN)
    fur_oval(cr, 50, 87, 16.5, 21.5, 16, 0.07)
    fill(cr, DOG_WHITE)
    for side in (-1, 1):
        curve(cr, (50 + side * 19, 74), (50 + side * 23, 85), (50 + side * 21, 98))
        stroke(cr, DOG_SHEEN, 2.4)

    # While it plays, its head and its eyes follow the ball.
    bx, by = ball_spot(p, t)
    play = clamp01(p["code"]) * clamp01(p["tablet"])
    gx, gy = max(-1.0, min(1.0, (bx - 50) / 12)), max(-1.0, min(1.0, (by - 62) / 12))

    def toward(value, target):
        return value + (target - value) * play

    hx, hy = toward(p["head_x"], gx), toward(p["head_y"], gy)
    look_x, look_y = toward(p["look_x"], 1.3 * gx), toward(p["look_y"], 1.3 * gy)
    with Saved(cr):
        cr.translate(50, 66)
        cr.rotate(math.radians(toward(p["tilt"], 7 * gx)))
        cr.translate(-50, -66)
        cr.translate(1.5 * hx, 1.2 * hy)
        # Like on the photo, the left ear stands with its tip folded forward and the right one folds out to the side.
        for side, lean in ((-1, 10), (1, 42 + p["ear"])):
            bx, by = 50 + side * 13 - 1.2 * hx, 33 - 0.8 * hy
            with Saved(cr):
                cr.translate(bx, by)
                cr.rotate(math.radians(side * lean))
                cr.scale(side, 1)
                cr.new_path()
                cr.move_to(-7.5, 4)
                cr.curve_to(-7.5, -3, -5.5, -8, -3.5, -10)
                cr.line_to(5, -10)
                cr.curve_to(7.5, -5, 8.5, 0, 8, 4)
                cr.close_path()
                rimmed(cr, DOG_BLACK, 1.4)
                cr.new_path()
                cr.move_to(-4, -9.5)
                cr.curve_to(-0.5, -12, 3.5, -12, 5.5, -9.5)
                cr.curve_to(8, -7, 10.5, -3, 11, -0.5)
                cr.curve_to(6, -1.5, 0, -4, -4, -9.5)
                cr.close_path()
                rimmed(cr, DOG_BLACK, 1.2)
                curve(cr, (-1, -9), (4, -8.5), (9, -2.5))
                stroke(cr, DOG_SHEEN, 1.0)

        # The long black fur of the cheeks, in tufts, from the ears down to the chest.
        for side in (-1, 1):
            cr.new_path()
            cr.move_to(50 + side * 15, 40)
            for (c1, c2, end) in (((19, 40), (22, 43), (21.5, 46)), ((24, 48), (24, 54), (21.5, 55)),
                                  ((24, 58), (21, 63), (17, 63)), ((15, 67), (10, 65), (9, 61))):
                cr.curve_to(50 + side * c1[0], c1[1], 50 + side * c2[0], c2[1], 50 + side * end[0], end[1])
            cr.close_path()
            rimmed(cr, DOG_BLACK, 1.2)
            for a, b in (((20.5, 47), (23, 51.5)), ((20.5, 56), (22, 60))):
                poly(cr, [(50 + side * a[0], a[1]), (50 + side * b[0], b[1])])
                stroke(cr, DOG_SHEEN, 1.0)
        for x, h in ((46.5, 26.8), (50.5, 26)):
            poly(cr, [(x - 2.4, 30.5), (x + 0.8, h), (x + 2.8, 30.5)], close=True)
            rimmed(cr, DOG_BLACK, 1.2)
        oval(cr, 50, 47, 20, 18.5)
        rimmed(cr, DOG_BLACK, 1.6)
        oval(cr, 50, 47, 19.2, 17.7)
        fill(cr, DOG_BLACK)

        with Saved(cr):
            oval(cr, 50, 47, 19.2, 17.7)
            cr.clip()
            cr.translate(3.2 * hx, 2.2 * hy)
            for side in (-1, 1):
                curve(cr, (50 + side * 6, 33), (50 + side * 12, 31), (50 + side * 17, 36))
                stroke(cr, DOG_SHEEN, 1.8, 0.8)
                curve(cr, (50 + side * 10, 53), (50 + side * 12.5, 54), (50 + side * 12.5, 57.5))
                stroke(cr, DOG_TAN, 2.2)
                oval(cr, 50 + side * 8.8, 38.6, 2.3, 1.5)
                fill(cr, DOG_TAN)
            poly(cr, [(49.5, 27), (50.5, 27), (51.3, 41), (53, 46), (47, 46), (48.7, 41)], close=True)
            fill(cr, DOG_WHITE)

        with Saved(cr):
            cr.translate(3.2 * hx, 2.2 * hy)
            pant = abs(math.sin(t * (9 if p["code"] > 0.5 else 6)))
            open_ = clamp01(1 - p["night"]) * (0.6 + 0.4 * p["mouth"])
            if open_ > 0.05:
                drop = 3 * open_ + 1.5 * p["mouth"]
                cr.new_path()
                cr.move_to(41.5, 54)
                cr.curve_to(44, 56, 46, 56.5, 50, 56.5)
                cr.curve_to(54, 56.5, 56, 56, 58.5, 54)
                cr.curve_to(57.5, 58 + drop, 54, 60 + drop, 50, 60 + drop)
                cr.curve_to(46, 60 + drop, 42.5, 58 + drop, 41.5, 54)
                cr.close_path()
                fill(cr, hex_rgb(0x3A1820))
                for side in (-1, 1):
                    oval(cr, 50 + side * 5.2, 57.5 + 0.4 * drop, 1.1, 1.3)
                    fill(cr, DOG_WHITE, 0.9)
            cr.new_path()
            cr.move_to(44, 51)
            cr.curve_to(44, 46.5, 46.5, 44.5, 50, 44.5)
            cr.curve_to(53.5, 44.5, 56, 46.5, 56, 51)
            cr.curve_to(56.5, 55, 53.5, 57, 50, 57)
            cr.curve_to(46.5, 57, 43.5, 55, 44, 51)
            cr.close_path()
            fill(cr, DOG_WHITE)
            for fx, fy in ((45.6, 52.5), (46.6, 54.6), (54.4, 52), (55, 54.2), (53.4, 55.2), (47.3, 47.6)):
                oval(cr, fx, fy, 0.45, 0.45)
                fill(cr, hex_rgb(0x8C7468), 0.9)
            if open_ > 0.05:
                tongue = clamp01(1 - p["night"]) * (8 + 1.5 * pant * (1 - p["mouth"]))
                top = 56.5
                cr.new_path()
                cr.move_to(46.6, top)
                cr.curve_to(46, top + 0.5 * tongue, 45.8, top + tongue, 50.6, top + tongue)
                cr.curve_to(55.4, top + tongue, 54.8, top + 0.5 * tongue, 54, top)
                cr.close_path()
                cr.set_source_rgba(*TONGUE, 1)
                cr.fill_preserve()
                stroke(cr, hex_rgb(0xB24E66), 0.7)
                curve(cr, (50.3, top + 1), (50.8, top + 0.5 * tongue), (50.6, top + 0.85 * tongue))
                stroke(cr, hex_rgb(0xB24E66), 0.7)
                oval(cr, 48.4, top + 0.45 * tongue, 0.8, 1.6)
                fill(cr, WHITE, 0.3)
            else:
                curve(cr, (46.5, 55), (48.2, 56.8), (50, 54.6))
                stroke(cr, DOG_INK, 1.0)
                curve(cr, (50, 54.6), (51.8, 56.8), (53.5, 55))
                stroke(cr, DOG_INK, 1.0)
            cr.new_path()
            cr.move_to(46.2, 49.2)
            cr.curve_to(46.2, 46.6, 53.8, 46.6, 53.8, 49.2)
            cr.curve_to(53.8, 51.6, 51.2, 53.4, 50, 53.4)
            cr.curve_to(48.8, 53.4, 46.2, 51.6, 46.2, 49.2)
            cr.close_path()
            fill(cr, DOG_INK)
            oval(cr, 48.2, 48.3, 1.3, 0.7)
            fill(cr, WHITE, 0.55)
            for side in (-1, 1):
                oval(cr, 50 + side * 1.6, 50.6, 0.9, 0.6)
                fill(cr, hex_rgb(0x000000), 0.8)

            for side in (-1, 1):
                cx, cy = 50 + side * 8.8, 43.4
                if p["happy"] > 0.5:
                    curve(cr, (cx - 3, cy + 1.5), (cx, cy - 4), (cx + 3, cy + 1.5))
                    stroke(cr, DOG_RIM, 1.6)
                elif p["eye_open"] > 0.2:
                    o = p["eye_open"]
                    cr.new_path()
                    cr.move_to(cx - 3.8, cy + 0.3)
                    cr.curve_to(cx - 2.4, cy - 5.6 * o, cx + 2.4, cy - 5.6 * o, cx + 3.8, cy - 0.3)
                    cr.curve_to(cx + 2.4, cy + 4.6 * o, cx - 2.4, cy + 4.6 * o, cx - 3.8, cy + 0.3)
                    cr.close_path()
                    fill(cr, DOG_EYE)
                    with Saved(cr):
                        cr.new_path()
                        cr.move_to(cx - 3.8, cy + 0.3)
                        cr.curve_to(cx - 2.4, cy - 5.6 * o, cx + 2.4, cy - 5.6 * o, cx + 3.8, cy - 0.3)
                        cr.curve_to(cx + 2.4, cy + 4.6 * o, cx - 2.4, cy + 4.6 * o, cx - 3.8, cy + 0.3)
                        cr.close_path()
                        cr.clip()
                        ex, ey = cx + 0.9 * look_x, cy + 0.8 * look_y
                        oval(cr, ex, ey - 0.2, 2.2, 2.6)
                        fill(cr, DOG_INK)
                        if o > 0.6:
                            oval(cr, ex + 1, ey - 1.3, 0.9, 0.9)
                            fill(cr, WHITE)
                    curve(cr, (cx - 4, cy + 0.4), (cx, cy - 6 * o), (cx + 4, cy - 0.4))
                    stroke(cr, DOG_INK, 1.1)
                else:
                    curve(cr, (cx - 3.2, cy), (cx, cy + 3), (cx + 3.2, cy))
                    stroke(cr, DOG_RIM, 1.4)


def quad_to(cr, control, end):
    """Continues the path with a quadratic curve, as cairo only draws cubic ones."""
    x0, y0 = cr.get_current_point()
    cr.curve_to(x0 + 2 / 3 * (control[0] - x0), y0 + 2 / 3 * (control[1] - y0),
                end[0] + 2 / 3 * (control[0] - end[0]), end[1] + 2 / 3 * (control[1] - end[1]), *end)


def draw_cat(cr, p, t):
    """Shuby, the cat of the "Shuby" display, in front of its window: sitting up while sessions run, curled up in a ball when it sleeps."""
    curl = clamp01(p["zzz"])
    if curl < 0.99:
        with Faded(cr, 1 - curl):
            draw_sitting_cat(cr, p, t)
    if curl > 0.01:
        with Faded(cr, curl):
            draw_curled_cat(cr, p, t)


def draw_sitting_cat(cr, p, t):
    """Shuby sitting up, with a fluffy ringed tail: it plays with a yarn ball in place of the tablet while a session works,
    and scratches at your screen when one waits on you."""
    play = clamp01(p["code"]) * clamp01(p["tablet"])
    swish = {**p, "tail_tip": p["tail_tip"] + 12 * play * math.sin(t * 7), "tail_base": p["tail_base"] + 4 * play * math.sin(t * 7 - 0.6)}
    spine = tail_spine(swish)
    tail = tail_band(spine, 1.15)
    poly(cr, tail, close=True)
    inked(cr, CAT_FUR, 1.6, CAT_INK)
    with Saved(cr):
        poly(cr, tail, close=True)
        cr.clip()
        last = len(spine) - 1
        for s in (0.2, 0.38, 0.56, 0.74, 0.9):
            i = int(s * last)
            a, b = spine[max(0, i - 1)], spine[min(last, i + 1)]
            length = max(0.001, math.hypot(b[0] - a[0], b[1] - a[1]))
            nx, ny = -(b[1] - a[1]) / length * 10, (b[0] - a[0]) / length * 10
            x, y = spine[i]
            poly(cr, [(x - nx, y - ny), (x + nx, y + ny)])
            stroke(cr, CAT_DARK, 2.2)

    fur_oval(cr, 50, 88, 24.5, 23.5, 18, 0.05)
    inked(cr, CAT_FUR, 1.8, CAT_INK)
    with Saved(cr):
        fur_oval(cr, 50, 88, 24.5, 23.5, 18, 0.05)
        cr.clip()
        for (x, y, rx, ry), color, alpha in (((35, 97, 10, 12), CAT_GINGER, 1), ((66, 84, 8, 9), CAT_DARK, 0.75), ((63, 101, 7, 6), CAT_GINGER, 0.8)):
            oval(cr, x, y, rx, ry)
            fill(cr, color, alpha)
        for side in (-1, 1):
            curve(cr, (50 + side * 18, 75), (50 + side * 23, 85), (50 + side * 21, 97))
            stroke(cr, CAT_DARK, 2.2)
            curve(cr, (50 + side * 13, 86), (50 + side * 17, 93), (50 + side * 15, 103))
            stroke(cr, CAT_DARK, 1.6, 0.7)
        fur_oval(cr, 50, 77, 11.5, 8.5, 10, 0.1)
        fill(cr, CAT_WHITE)

    # Its head and its eyes always follow the mouse (see MoodBlend.follow).
    hx, hy, look_x, look_y = p["head_x"], p["head_y"], p["look_x"], p["look_y"]
    with Saved(cr):
        cr.translate(50, 66)
        cr.rotate(math.radians(p["tilt"]))
        cr.translate(-50, -66)
        cr.translate(1.5 * hx, 1.2 * hy)
        for side in (-1, 1):
            with Saved(cr):
                cr.translate(50 + side * 13.5 - 1.2 * hx, 33 - 0.8 * hy)
                cr.rotate(math.radians(side * (16 + (p["ear"] if side > 0 else 0))))
                cr.scale(side, 1)
                cr.new_path()
                cr.move_to(-7.5, 5)
                quad_to(cr, (-5.5, -5), (0.5, -13))
                quad_to(cr, (5.5, -5), (7.5, 4))
                cr.close_path()
                inked(cr, CAT_FUR, 1.6, CAT_INK)
                cr.new_path()
                cr.move_to(-4.5, 4)
                quad_to(cr, (-3, -3), (0.3, -8.5))
                quad_to(cr, (3.2, -3), (4.5, 3.5))
                cr.close_path()
                fill(cr, hex_rgb(0xE2A99E))
                for dx in (-1.6, 0.4, 2.2):
                    curve(cr, (dx, 4), (dx - 0.6, 0), (dx * 0.4, -4.5))
                    stroke(cr, CAT_WHITE, 0.6, 0.85)

        fur_oval(cr, 50, 49, 22.5, 18.5, 22, 0.045)
        inked(cr, CAT_FUR, 1.8, CAT_INK)
        with Saved(cr):
            oval(cr, 50, 49, 21.5, 17.5)
            cr.clip()
            cr.translate(3.2 * hx, 2.2 * hy)
            for (x, y, rx, ry), color, alpha in (((43, 38, 8, 9), CAT_GINGER, 0.9), ((58.5, 35.5, 7, 6), CAT_DARK, 0.65), ((58, 52, 7, 5), CAT_GINGER, 0.55)):
                oval(cr, x, y, rx, ry)
                fill(cr, color, alpha)
            for x0, x1 in ((46.5, 47.5), (50, 50), (53.5, 52.5)):
                poly(cr, [(x0, 30.5), (x1, 37)])
                stroke(cr, CAT_DARK, 1.4)
            for side in (-1, 1):
                curve(cr, (50 + side * 14, 47), (50 + side * 18, 46.5), (50 + side * 21.5, 43.5))
                stroke(cr, CAT_DARK, 1.6)
                curve(cr, (50 + side * 15, 51.5), (50 + side * 18.5, 51), (50 + side * 21.5, 48.5))
                stroke(cr, CAT_DARK, 1.4)

        with Saved(cr):
            cr.translate(3.2 * hx, 2.2 * hy)
            oval(cr, 50, 59, 6.8, 4.2)
            fill(cr, CAT_WHITE)
            for side in (-1, 1):
                oval(cr, 50 + side * 4.2, 55.6, 4.6, 3.6)
                fill(cr, CAT_MUZZLE)
            for side in (-1, 1):
                for dy, rise in ((-1, -4), (0.6, -1), (2.2, 2)):
                    curve(cr, (50 + side * 6, 55 + dy), (50 + side * 16, 54 + dy), (50 + side * 27, 54 + dy + rise))
                    stroke(cr, WHITE, 0.45, 0.8)
            cr.new_path()
            cr.move_to(47.4, 51)
            cr.line_to(52.6, 51)
            quad_to(cr, (52.2, 53), (50, 54))
            quad_to(cr, (47.8, 53), (47.4, 51))
            cr.close_path()
            cr.set_source_rgba(*CAT_NOSE, 1)
            cr.fill_preserve()
            stroke(cr, CAT_INK, 0.6)
            poly(cr, [(50, 54), (50, 55.6)])
            stroke(cr, CAT_INK, 0.8)
            if p["mouth"] > 0.1:
                oval(cr, 50, 57.6, 1.4 + 0.6 * p["mouth"], 0.6 + 1.8 * p["mouth"])
                fill(cr, hex_rgb(0x4A1E1E))
            else:
                for side in (-1, 1):
                    curve(cr, (50, 55.6), (50 + side * 1.4, 57.4), (50 + side * 3, 56.4))
                    stroke(cr, CAT_INK, 0.8)
            for side in (-1, 1):
                cx, cy = 50 + side * 8.5, 45.0
                if p["happy"] > 0.5:
                    curve(cr, (cx - 3, cy + 1.5), (cx, cy - 4), (cx + 3, cy + 1.5))
                    stroke(cr, CAT_INK, 1.6)
                    oval(cr, cx + side * 3, cy + 7, 2.6, 1.4)
                    fill(cr, EAR_PINK, 0.7)
                elif p["eye_open"] > 0.2:
                    o = p["eye_open"]
                    oval(cr, cx, cy, 4.2, 4 * o)
                    fill(cr, CAT_EYE)
                    with Saved(cr):
                        oval(cr, cx, cy, 4.2, 4 * o)
                        cr.clip()
                        # When a session waits on you, its pupils grow big and round, with bright highlights.
                        cute = clamp01(p["wave"])
                        ex, ey = cx + 0.9 * look_x, cy + 0.8 * look_y
                        oval(cr, ex, ey, 1.3 + 1.4 * play + 1.9 * cute, 3.4 * o)
                        fill(cr, CAT_INK)
                        if o > 0.6:
                            oval(cr, ex + 1.4, ey - 1.5, 0.9 + 0.4 * cute, 0.9 + 0.4 * cute)
                            fill(cr, WHITE)
                            oval(cr, ex - 1.2, ey + 1.5, 0.55 * cute, 0.55 * cute)
                            fill(cr, WHITE, 0.85)
                    oval(cr, cx, cy, 4.2, 4 * o)
                    stroke(cr, CAT_INK, 1)
                else:
                    curve(cr, (cx - 3.2, cy), (cx, cy + 3), (cx + 3.2, cy))
                    stroke(cr, CAT_INK, 1.4)

    for side in (-1, 1):
        cr.new_path()
        cr.move_to(50, 69)
        cr.curve_to(50 + side * 4, 63, 50 + side * 8.5, 64.5, 50 + side * 7.5, 72.5)
        quad_to(cr, (50 + side * 4, 71.5), (50, 69))
        cr.close_path()
        cr.set_source_rgba(*BOW_RED, 1)
        cr.fill_preserve()
        stroke(cr, BOW_SHADE, 0.6)
        poly(cr, [(50 + side * 0.6, 69.5), (50 + side * 4.5, 76.5), (50 + side * 2.6, 76), (50 + side * 1.6, 77.2)], close=True)
        cr.set_source_rgba(*BOW_RED, 1)
        cr.fill_preserve()
        stroke(cr, BOW_SHADE, 0.5)
    oval(cr, 50, 69, 1.8, 2)
    cr.set_source_rgba(*BOW_RED, 1)
    cr.fill_preserve()
    stroke(cr, BOW_SHADE, 0.5)

    # While it plays, the yarn ball rolls under its paws, its loose end trailing to the floor.
    k = clamp01(p["tablet"])
    if p["tablet"] > 0.02:
        with Faded(cr, p["tablet"]):
            cx, cy = yarn_spot(p, t)
            curve(cr, (cx + 3, cy + 3), ((cx + 40) / 2, cy + 12), (40, 106))
            stroke(cr, YARN_TEAL, 1)
            draw_yarn(cr, cx, cy, (cx - 50) / 5.4)
    # When a session waits on you, both paws scratch at the glass in turn, leaving faint marks.
    w = clamp01(p["wave"])
    if w > 0.02:
        for side in (-1, 1):
            for j in (-1.7, 0, 1.7):
                x = 50 + side * 12 + j
                poly(cr, [(x - 0.8, 60), (x + 0.8, 76)])
                stroke(cr, WHITE, 0.6, 0.22 * w)
    hold = held_frame(p)
    held = [hold.transform_point(-14, 1), hold.transform_point(14, 1)]
    batting, bat = yarn_play(t)[1], clamp01(p["code"]) * k
    for i, side in enumerate((-1, 1)):
        rx, ry = (44.5, 78) if side < 0 else (55.5, 78)
        x, y = rx + (held[i][0] - rx) * k, ry + (held[i][1] - ry) * k
        x, y = x + (batting[i][0] - x) * bat, y + (batting[i][1] - y) * bat
        s = frac(t * 2.4 + (0.5 if side > 0 else 0))
        if w > 0.02:
            sy = 61 + 14 * s / 0.65 if s < 0.65 else 75 - 14 * (s - 0.65) / 0.35
            x, y = x + (50 + side * 12 - x) * w, y + (sy - y) * w
            for color, width in ((CAT_INK, 7.4), (CAT_FUR, 4.6)):
                curve(cr, (50 + side * 13, 86), (50 + side * 16, 78), (x, y))
                stroke(cr, color, width)
        oval(cr, x, y, 3.2 + 0.3 * (1 - k) + 0.6 * w, 4 - (1 - k) + 0.4 * w)
        inked(cr, CAT_FUR, 1.4, CAT_INK)
        if w > 0.02 and s < 0.65:
            for j in (-1.4, 0, 1.4):
                poly(cr, [(x + j, y - 3.6), (x + j * 1.2, y - 5.6)])
                stroke(cr, WHITE, 0.7, w)


def cat_ear(cr):
    """One of the cat's ears, in its own frame."""
    cr.new_path()
    cr.move_to(-7.5, 5)
    quad_to(cr, (-5.5, -5), (0.5, -13))
    quad_to(cr, (5.5, -5), (7.5, 4))
    cr.close_path()
    inked(cr, CAT_FUR, 1.8, CAT_INK)
    cr.new_path()
    cr.move_to(-4.5, 4)
    quad_to(cr, (-3, -3), (0.3, -8.5))
    quad_to(cr, (3.2, -3), (4.5, 3.5))
    cr.close_path()
    fill(cr, hex_rgb(0xE2A99E))


def draw_curled_cat(cr, p, t):
    """Shuby asleep, curled up in a ball on the floor: the ringed tail wrapped around the front, the head resting on it, eyes shut."""
    with Saved(cr):
        cr.translate(0, -7)
        fur_oval(cr, 52, 82, 27, 15, 20, 0.04)
        inked(cr, CAT_FUR, 1.8, CAT_INK)
        with Saved(cr):
            fur_oval(cr, 52, 82, 27, 15, 20, 0.04)
            cr.clip()
            oval(cr, 62, 75, 11, 6)
            fill(cr, CAT_GINGER)
            oval(cr, 72, 85, 7, 6)
            fill(cr, CAT_DARK, 0.75)
            for x in (48, 56, 64, 72):
                curve(cr, (x, 66), (x + 4, 73), (x + 2, 81))
                stroke(cr, CAT_DARK, 2)

        def tail():
            cr.new_path()
            cr.move_to(76, 86)
            cr.curve_to(75, 99, 36, 100, 27, 91)
            quad_to(cr, (22, 88), (27, 83))

        with Saved(cr):
            cr.translate(0, 0.6 * math.sin(t * 0.9))
            tail()
            stroke(cr, CAT_INK, 8.4)
            tail()
            stroke(cr, CAT_FUR, 5.6)
            tail()
            cr.set_dash([2.2, 5], 3)
            cr.set_line_cap(0)
            cr.set_source_rgba(*CAT_DARK, 1)
            cr.set_line_width(5.6)
            cr.stroke()
        for x in (47, 52.5):
            oval(cr, x, 90, 3.2, 2.4)
            inked(cr, CAT_FUR, 1.3, CAT_INK)

        with Saved(cr):
            cr.translate(38, 80)
            cr.rotate(math.radians(-12))
            cr.translate(-38, -80)
            for side in (-1, 1):
                with Saved(cr):
                    cr.translate(38 + side * 8.5, 72)
                    cr.rotate(math.radians(side * 18))
                    cr.scale(side * 0.75, 0.75)
                    cat_ear(cr)
            fur_oval(cr, 38, 81, 14, 11.5, 16, 0.05)
            inked(cr, CAT_FUR, 1.6, CAT_INK)
            with Saved(cr):
                fur_oval(cr, 38, 81, 14, 11.5, 16, 0.05)
                cr.clip()
                oval(cr, 33, 74, 6, 6)
                fill(cr, CAT_GINGER, 0.9)
                oval(cr, 45, 73.5, 5, 4)
                fill(cr, CAT_DARK, 0.6)
                for x in (36, 38, 40):
                    poly(cr, [(x, 70.5), (x, 74.5)])
                    stroke(cr, CAT_DARK, 1.1)
            oval(cr, 38, 87.5, 4.8, 2.8)
            fill(cr, CAT_WHITE)
            for side in (-1, 1):
                oval(cr, 38 + side * 2.8, 85.4, 3, 2.3)
                fill(cr, CAT_MUZZLE)
                eye = 38 + side * 5
                curve(cr, (eye - 2.4, 79.4), (eye, 81.6), (eye + 2.4, 79.4))
                stroke(cr, CAT_INK, 1.2)
                for dy in (-0.6, 0.8):
                    curve(cr, (38 + side * 4, 85.5 + dy), (38 + side * 10, 85 + dy), (38 + side * 16, 86 + 2 * dy))
                    stroke(cr, WHITE, 0.4, 0.75)
            cr.new_path()
            cr.move_to(36.4, 83.4)
            cr.line_to(39.6, 83.4)
            quad_to(cr, (39.3, 84.8), (38, 85.2))
            quad_to(cr, (36.7, 84.8), (36.4, 83.4))
            cr.close_path()
            fill(cr, CAT_NOSE)
        for side in (-1, 1):
            cr.new_path()
            cr.move_to(50, 88)
            cr.curve_to(50 + side * 2.6, 84, 50 + side * 5.6, 85, 50 + side * 5, 90.5)
            quad_to(cr, (50 + side * 2.6, 90), (50, 88))
            cr.close_path()
            cr.set_source_rgba(*BOW_RED, 1)
            cr.fill_preserve()
            stroke(cr, BOW_SHADE, 0.5)
        oval(cr, 50, 88, 1.3, 1.4)
        fill(cr, BOW_RED)


YARN_HALF = 0.9


def smooth(a, b, x):
    k = clamp01((x - a) / (b - a))
    return k * k * (3 - 2 * k)


def yarn_play(t):
    """The cat's game while it works: one paw swipes the yarn ball across the floor, it hops, rolls and slows down, and
    the other paw rises to meet it and swipes it back, a swipe every YARN_HALF s. Returns the ball and the two paws."""
    n, s = divmod(t / YARN_HALF, 1)
    start = -1 if int(n) % 2 == 0 else 1
    x = 50 + start * 14 - start * 28 * (1 - (1 - s) ** 2.2)
    hop = 6 * math.sin(math.pi * s / 0.6) if s < 0.6 else 2 * math.sin(math.pi * (s - 0.6) / 0.4)
    paws = []
    for side in (-1, 1):
        ext = 1 - smooth(0, 0.3, s) if side == start else smooth(0.62, 1, s)
        paws.append((50 + side * (9 + 5 * ext), 78 + 3 * ext - 4 * math.sin(math.pi * ext)))
    return (x, 88 - hop), paws


def yarn_spot(p, t):
    """Where the yarn ball is: in play while a session works, resting between the paws otherwise."""
    rest, ball = held_frame(p).transform_point(-1, 1), yarn_play(t)[0]
    k = clamp01(p["code"])
    return rest[0] + (ball[0] - rest[0]) * k, rest[1] + (ball[1] - rest[1]) * k


def draw_yarn(cr, x=50, y=79, spin=0.0):
    """The cat's yarn ball, batted from paw to paw while it works."""
    with Saved(cr):
        cr.translate(x, y)
        cr.rotate(spin)
        cr.translate(-50, -79)
        oval(cr, 50, 79, 5.4, 5.4)
        inked(cr, YARN_TEAL, 1.4, CAT_INK)
        with Saved(cr):
            oval(cr, 50, 79, 5.4, 5.4)
            cr.clip()
            for a, b in (((45, 76), (54, 84)), ((44, 80), (53, 74)), ((47, 85), (55, 77))):
                curve(cr, a, ((a[0] + b[0]) / 2 + 2, (a[1] + b[1]) / 2 - 2), b)
                stroke(cr, hex_rgb(0x2E6E64), 0.8)
        cr.new_path()
        cr.move_to(54.5, 81)
        cr.curve_to(58, 81, 56, 86, 60, 86)
        stroke(cr, YARN_TEAL, 1)
        oval(cr, 48, 77, 1.2, 1.6)
        fill(cr, WHITE, 0.3)


def held_frame(p):
    """Where the paws hold the tablet (or the dog's ball): it slides down out of view as p["tablet"] goes to 0."""
    import cairo

    hold = cairo.Matrix()
    hold.translate(50, 79 + (1 - p["tablet"]) * 30)
    hold.rotate(math.radians(-4))
    return hold


BALL_PASS = 0.7


def ball_spot(p, t):
    """The dog's tennis ball: while it works, it flies in an arc from one paw to the other and back, a pass every
    BALL_PASS s; otherwise it rests between the paws."""
    hold = held_frame(p)
    left, right = hold.transform_point(-14, -4.5), hold.transform_point(14, -4.5)
    n, s = divmod(t / BALL_PASS, 1)
    a, b = (left, right) if int(n) % 2 == 0 else (right, left)
    fly = (a[0] + (b[0] - a[0]) * s, a[1] + (b[1] - a[1]) * s - 9 * math.sin(math.pi * s))
    rest = hold.transform_point(-1, 1)
    k = clamp01(p["code"])
    return rest[0] + (fly[0] - rest[0]) * k, rest[1] + (fly[1] - rest[1]) * k


def draw_ball(cr, x, y, spin):
    r = 5.6
    oval(cr, x, y, r, r)
    cr.set_source_rgba(*hex_rgb(0xD4E84A), 1)
    cr.fill_preserve()
    stroke(cr, hex_rgb(0x6F7F1E), 0.8)
    with Saved(cr):
        oval(cr, x, y, r, r)
        cr.clip()
        cr.translate(x, y)
        cr.rotate(spin)
        for side in (-1, 1):
            curve(cr, (side * 5.8, -4.8), (side * 1, 0), (side * 5.8, 4.8))
            stroke(cr, WHITE, 1.2, 0.9)
    oval(cr, x - 1.8, y - 2, 1.5, 1.1)
    fill(cr, WHITE, 0.45)


def draw_held(cr, p, t, dog):
    """The tablet in its paws (a tennis ball for the dog), or what it hugs while it sleeps: an acorn for the chipmunk,
    a bone for the dog."""
    import cairo

    hold = held_frame(p)
    tap = 0.0 if dog else p["tap"] * math.sin(t * 14)
    if p["tablet"] > 0.02 and not dog:
        with Faded(cr, p["tablet"]), Saved(cr):
            cr.transform(hold)
            for i, a in enumerate((0.12, 0.2, 0.3)):
                rounded(cr, -16 - 2 + i, -11 - 2 + i, 32 + 4 - 2 * i, 22 + 4 - 2 * i, 5)
                fill(cr, SCREEN_CYAN, a * p["glow"])
            gradient = cairo.LinearGradient(0, -9, 0, 9)
            gradient.add_color_stop_rgb(0, *hex_rgb(0x2B5A86))
            gradient.add_color_stop_rgb(1, *hex_rgb(0x16304A))
            rounded(cr, -14, -9, 28, 18, 3)
            cr.set_source(gradient)
            cr.fill_preserve()
            stroke(cr, SCREEN_CYAN, 1.4, 0.5 + 0.5 * p["glow"])
            poly(cr, [(-10, -5), (-5, -5)])
            stroke(cr, SCREEN_CYAN, 1.2, 0.6)
            c = frac(t / CHART_CYCLE)
            chart = trimmed([(-9, 5), (-4, 0), (-1, 3), (4, -3), (9, -6)], min(1, c / 0.7) if p["code"] > 0.5 else 1)
            glow(cr, lambda: poly(cr, chart), SCREEN_CYAN, p["glow"], 2.5)
            poly(cr, chart)
            stroke(cr, SCREEN_CYAN, 1.5)
            if p["code"] > 0.5 and c > 0.7:
                k = (c - 0.7) / 0.3
                for i in range(8):
                    a = i / 8 * 2 * math.pi
                    r0 = 1.5 + 5 * k
                    r1 = r0 + 2.5 * (1 - k)
                    poly(cr, [(9 + r0 * math.cos(a), -6 + r0 * math.sin(a)), (9 + r1 * math.cos(a), -6 + r1 * math.sin(a))])
                    stroke(cr, hex_rgb(0xFFE27A), 1.1, 1 - k)
    if dog:
        if p["zzz"] > 0.02:
            with Faded(cr, clamp01(p["zzz"]) * (1 - p["wave"])), Saved(cr):
                cr.translate(50, 79)
                for color, width in ((DOG_INK, 2.4), (BONE, 0)):
                    for x, y in ((-9, -1.6), (-9, 1.6), (9, -1.6), (9, 1.6)):
                        oval(cr, x, y, 2.4, 2.4)
                        stroke(cr, color, width) if width else fill(cr, color)
                    rounded(cr, -9.5, -1.8, 19, 3.6, 1.2)
                    stroke(cr, color, width) if width else fill(cr, color)
    elif p["tablet"] < 0.98:
        with Faded(cr, (1 - p["tablet"]) * (1 - p["wave"])):
            oval(cr, 50, 79, 4.6, 5.4)
            inked(cr, hex_rgb(0xB0672E), 1.4)
            rounded(cr, 44.6, 72, 10.8, 4.6, 2.3)
            inked(cr, hex_rgb(0x6E3C1C), 1.4)
            poly(cr, [(50, 72), (51, 69.5)])
            stroke(cr, INK_BLUE, 1.4)
            oval(cr, 48.4, 79.5, 1, 1.8)
            fill(cr, WHITE, 0.35)
    k = clamp01(p["tablet"])
    # While waiting on us, the right paw rises beside the head and waves.
    swing = math.radians(25 + 16 * math.sin(t * 9))
    raised = (66 + 23 * math.sin(swing), 80 - 23 * math.cos(swing))
    paw_fill, paw_ink = (DOG_TAN, DOG_INK) if dog else (FUR_ORANGE, INK_BLUE)
    paws = zip([(44.5, 78), (55.5, 78)], [hold.transform_point(-14, 1 + tap), hold.transform_point(14, 1 - tap)])
    for i, ((rx, ry), held) in enumerate(paws):
        x, y = rx + (held[0] - rx) * k, ry + (held[1] - ry) * k
        if i == 1 and p["wave"] > 0.02:
            x, y = x + (raised[0] - x) * p["wave"], y + (raised[1] - y) * p["wave"]
            for color, width in ((paw_ink, 8.6 if dog else 7.4), (paw_fill, 5.8 if dog else 4.6)):
                curve(cr, (60, 82), (x + 2, 80), (x, y))
                stroke(cr, color, width)
        grow = 1.3 if dog else 1.0
        oval(cr, x, y, (3.2 + 0.3 * (1 - k)) * grow, (4 - (1 - k)) * grow)
        inked(cr, paw_fill, 1.4, paw_ink)
        if dog:
            for dx in (-1.4, 1.4):
                poly(cr, [(x + dx, y + 1.6), (x + dx, y + 4.2)])
                stroke(cr, DOG_INK, 0.8, 0.7)
    if dog and p["tablet"] > 0.02:
        with Faded(cr, p["tablet"]):
            draw_ball(cr, *ball_spot(p, t), t * 9 * p["code"])


def draw_cup(cr, x, y, on=True):
    """A small coffee cup centred on (x, y): orange and full when the screen is kept on, dim and empty otherwise."""
    color, alpha = (ORANGE, 1) if on else (WHITE, 0.6)
    rounded(cr, x - 4, y - 3, 6.5, 5.5, 1.2)
    if on:
        fill(cr, color)
    else:
        stroke(cr, color, 1.1, alpha)
    cr.new_path()
    cr.arc(x + 2.7, y - 0.4, 1.7, -math.pi / 2, math.pi / 2)
    stroke(cr, color, 1.1, alpha)
    poly(cr, [(x - 5, y + 3.6), (x + 4, y + 3.6)])
    stroke(cr, color, 1.2, alpha)


def draw_mascot_disk(cr, quotas, pose, t, caffeinated, dog=False, weather=None, cat=False):
    """The whole round overlay: the dark disk, the quota rings with their percentage and the chipmunk (or the dog, or the cat)."""
    side = mascot_side(len(quotas))
    c = side / 2
    oval(cr, c, c, c, c)
    fill(cr, (0, 0, 0), 0.45)
    arc = (360 - RING_GAP) / 360
    start = math.radians(90 + RING_GAP / 2)
    for i, q in enumerate(quotas):
        r = MASCOT_DISK / 2 + 7 + i * RING_STEP
        cr.new_path()
        cr.arc(c, c, r, start, start + 2 * math.pi * arc)
        stroke(cr, WHITE, RING_WIDTH, 0.12)
        if q["pct"] > 0:
            cr.new_path()
            cr.arc(c, c, r, start, start + 2 * math.pi * arc * min(1, q["pct"] / 100))
            stroke(cr, quota_rgb(q["pct"]), RING_WIDTH)
        if splits_quota(q):
            cr.set_source_rgba(0, 0, 0, SPLIT_ALPHA)
            cr.set_line_width(RING_WIDTH)
            cr.set_line_cap(0)
            for k in range(1, QUOTA_SPLITS):
                a = start + 2 * math.pi * arc * k / QUOTA_SPLITS
                cr.new_path()
                cr.arc(c, c, r, a - SPLIT_WIDTH / 2 / r, a + SPLIT_WIDTH / 2 / r)
                cr.stroke()
            k = workday_section(q["resets_at"], time.time())
            if k is not None:
                a = start + 2 * math.pi * arc * (k + 0.5) / QUOTA_SPLITS
                d = r + RING_WIDTH / 2 + 1
                day_marker(cr, (c + d * math.cos(a), c + d * math.sin(a)), a + math.pi, q["pct"], k)
        cr.select_font_face("sans-serif", 0, 1)
        cr.set_font_size(8.5)
        pct = "–" if q["pct"] < 0 else f"{q['pct']:.0f} %"
        baseline = c + r + 3
        cr.move_to(c - 18, baseline)
        cr.set_source_rgba(*WHITE, 0.55)
        cr.show_text(quota_letter(q))
        cr.move_to(c + 18 - cr.text_extents(pct).x_advance, baseline)
        cr.set_source_rgba(*(WHITE if q["pct"] < 0 else quota_rgb(q["pct"])), 0.55 if q["pct"] < 0 else 1)
        cr.show_text(pct)
    with Saved(cr):
        cr.translate(c - MASCOT_DISK / 2, c - MASCOT_DISK / 2)
        draw_mascot(cr, MASCOT_DISK, pose, t, dog, weather, cat)
    oval(cr, *cup_badge(side), CUP_RADIUS, CUP_RADIUS)
    fill(cr, (0, 0, 0), 0.7)
    draw_cup(cr, *cup_badge(side), caffeinated)


def dump():
    ledger = Ledger()
    ledger.scan()
    now = time.time()
    start_of_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    print("tokens 5h:", fmt_tokens(ledger.total(now - 5 * 3600)), "today:", fmt_tokens(ledger.total(start_of_day)))
    scanner = SessionScanner()
    scanner.limits.scan()
    print("gh:", scanner.prs.gh or "not found")
    for s in scanner.scan(ledger, now):
        print(f"[{s['status']}] {s['project']} — {s['title']} — {s['activity']} ({fmt_age(s['updated'], now)}, {fmt_tokens(s['tokens5h'])})")
        g = read_git_info(s["cwd"]) if s["cwd"] else None
        if g:
            print(f"   git: {g['branch']} · {fmt_files(g['files'])} +{g['added']} −{g['removed']}")
        if s["context"]:
            print("   " + context_help(s["context"], s["context_limit"]))
        if g and scanner.prs.gh and g["branch"] not in ("main", "master"):
            pr = read_pr(s["cwd"], g["branch"], scanner.prs.gh)
            print("   pr:", pr_help(pr) if pr else "none")
        for a in s["agents"]:
            print(f"   ↳ {a['label']} [{a['kind']}] {a['activity']}")
    for a in ArtifactScanner().scan():
        print(f"artifact: {a['title']} ({fmt_age(a['date'], now)}) {a['url']}")
    for plugin, names in list_skills():
        print(f"skills {plugin}: {', '.join(names)}")
    print("repos:", ", ".join(recent_projects()))
    try:
        key = linear_key(json.loads(CONFIG_FILE.read_text()))
    except (OSError, ValueError):
        key = linear_key({})
    issues = fetch_linear(key) if key else None
    print("linear:", "unavailable" if issues is None else f"{len(issues)} issues")
    for i in issues or []:
        print(f"   {i['id']} — {shorten(i['title'], 50)} [{i['branch']}]")
    for r in load_routines():
        print(f"routine: {r['name']} at {r['at'] or '-'} {r['days']} in {r['cwd']}: {shorten(r['prompt'], 60)}")
    assert parse_git_info("# branch.oid abc1234def\n# branch.head feat/x\n1 .M N... 100644 100644 100644 a b f.txt\n"
                          "2 R. N... 100644 100644 100644 a b R100 n\to\n? new.txt\n", " 2 files changed, 12 insertions(+), 3 deletions(-)\n") == {
        "branch": "feat/x", "files": 3, "added": 12, "removed": 3}
    assert parse_git_info("# branch.oid abc1234def\n# branch.head (detached)\n", " 1 file changed, 1 insertion(+)\n") == {
        "branch": "abc1234", "files": 0, "added": 1, "removed": 0}
    assert parse_git_info("fatal: not a git repository", "") is None
    pr = parse_pr('{"number":16,"state":"OPEN","isDraft":false,"reviewDecision":"REVIEW_REQUIRED","url":"u","statusCheckRollup":'
                  '[{"__typename":"CheckRun","status":"COMPLETED","conclusion":"SUCCESS"},{"status":"IN_PROGRESS","conclusion":""}]}')
    assert pr == {"number": 16, "state": "OPEN", "draft": False, "checks": "pending", "review": "REVIEW_REQUIRED", "url": "u"}
    assert parse_pr("no pull requests found") is None
    assert checks_rollup([]) == "" and checks_rollup([{"state": "SUCCESS"}, {"conclusion": "CANCELLED", "status": "COMPLETED"}]) == "pass"
    assert checks_rollup([{"state": "PENDING"}, {"conclusion": "FAILURE", "status": "COMPLETED"}]) == "fail"
    green = {**pr, "checks": "pass", "review": "APPROVED"}
    red = {**pr, "checks": "fail", "review": "CHANGES_REQUESTED"}
    merged = {**green, "state": "MERGED"}
    assert pr_events(None, red) == [] and pr_events(red, red) == [] and pr_events(pr, None) == []
    assert pr_events(pr, green) == [tr("CI verte", "CI passed"), tr("approuvée", "approved")]
    assert pr_events(green, red) == [tr("CI en échec", "CI failed"), tr("modifications demandées", "changes requested")]
    assert pr_events(green, merged) == [tr("fusionnée", "merged")] and pr_events(merged, merged) == []
    assert pr_parts(red) == [("CI ✗", "bad"), (tr("modifs demandées", "changes requested"), "warn")]
    assert pr_parts(merged) == [(tr("fusionnée", "merged"), "merged")]
    assert context_usage([
        {"type": "assistant", "message": {"model": "claude-x", "usage": {"input_tokens": 2, "cache_read_input_tokens": 70_000,
                                                                       "cache_creation_input_tokens": 5_000, "output_tokens": 100}}},
        {"type": "assistant", "message": {"model": "<synthetic>", "usage": {"input_tokens": 0}}},
    ]) == (75_102, "claude-x")
    assert context_usage([{"type": "assistant", "message": {"model": "claude-x", "usage": {"input_tokens": 9}}},
                          {"type": "system", "subtype": "compact_boundary"}]) is None
    assert line_model(b'{"message":{"model":"claude-opus-5-5","id":"m"}}') == "claude-opus-5-5" and line_model(b'{"model": "haiku"}') is None
    assert context_label(184_000, 368_000) == "ctx 50 %" and context_label(72_000, None) == "ctx 72k"
    assert context_level(300_000, 368_000) == 1 and context_level(340_000, 368_000) == 2 and context_level(340_000, None) == 0
    assert [(w["branch"], worktree_state_label(w["state"])) for w in parse_worktrees(
        "/r\t/r-wt/a\tfeat/a\tkept: local changes\nnoise\n/r\t/x\t?\tmerged into origin/main\n")] == [
        ("feat/a", "changements non commités"), ("?", "fusionnée")]
    assert [r["ui"] for r in parse_routines(example_routines())] == ["", "choices"] and parse_routines("{") == [] and parse_routines('[{"name": 1}]') == []
    morning = {"name": "m", "at": "08:00", "days": ["mon", "tue", "wed", "thu", "fri"], "cwd": "~/git", "prompt": "/morning-recap"}
    friday, saturday = datetime(2026, 12, 4, 8, 30), datetime(2026, 12, 5, 9, 0)
    assert routine_due(morning, friday, None) and routine_due(morning, friday, "2026-12-03")
    assert not routine_due(morning, friday, "2026-12-04") and not routine_due(morning, datetime(2026, 12, 4, 7, 59), None)
    assert not routine_due(morning, saturday, None) and routine_due({**morning, "days": []}, saturday, None)
    assert not routine_due({**morning, "at": ""}, friday, None)
    assert session_script(claude_request(morning["cwd"], morning["prompt"])) == f"#!/bin/bash\ncd {shlex.quote(os.path.expanduser('~/git'))} || exit 1\nclaude /morning-recap\n"
    assert session_script(claude_request("/r", "x", model_flags({"model": "sonnet"}))) == "#!/bin/bash\ncd /r || exit 1\nclaude x --model sonnet\n"
    assert session_script(launch_request("/r", "")) == "#!/bin/bash\ncd /r || exit 1\nclaude\n"
    assert session_script(launch_request("/r", "x", "b", push=True), prep_only=True) == (
        "#!/bin/bash\ncd /r || exit 1\ngit switch b 2>/dev/null || git switch -c b || exit 1\npwd\n")
    assert vscode_url("/s a+b & c=é") == "vscode://anthropic.claude-code/open?prompt=%2Fs%20a%2Bb%20%26%20c%3D%C3%A9"
    assert vscode_url("") == "vscode://anthropic.claude-code/open"
    assert desktop_url("/r x", "hi") == "claude://code/new?folder=%2Fr%20x&q=hi"
    assert [session_status(*c) for c in (("idle", [{"running": False}, {"running": True}]), ("idle", [{"running": False}]),
                                         ("?", [{"running": True}]), ("waiting", [{"running": True}]))] == ["busy", "idle", "busy", "waiting"]
    assert [s["pid"] for s in idle_sessions([{"pid": 1, "status": "idle", "updated": 0}, {"pid": 2, "status": "busy", "updated": 0},
                                             {"pid": 3, "status": "idle", "updated": 3000}], 4000)] == [1]
    assert [mascot_mood(rows, 4000) for rows in ([{"status": "busy", "updated": 0}, {"status": "idle", "updated": 3900}],
                                                [{"status": "?", "updated": 0}], [{"status": "idle", "updated": 3900}], [{"status": "idle", "updated": 3700}],
                                                [{"status": "busy", "updated": 0}, {"status": "waiting", "updated": 0}],
                                                [{"status": "busy", "updated": 0}, {"status": "?", "updated": 0}])] == [
        "working", "sleeping", "idle", "sleeping", "alert", "working"]
    assert mascot_mood([], 4000) == "sleeping"
    assert [(mascot_click_target([{"pid": i, "status": st} for i, st in enumerate(rows)]) or {}).get("pid")
            for rows in (["idle", "busy", "waiting", "busy"], ["idle", "busy", "busy"], ["idle", "?"])] == [2, 1, None]
    ts = lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M").timestamp()
    assert [workday_section(ts("2026-12-10 10:00"), ts(d)) for d in ("2026-12-03 12:00", "2026-12-04 09:00", "2026-12-05 09:00",
                                                                     "2026-12-07 09:00", "2026-12-09 09:00", "2026-12-10 08:00")] == [0, 1, 1, 2, 4, 4]
    assert [workday_section(ts("2026-12-12 09:00"), ts(d)) for d in ("2026-12-06 09:00", "2026-12-07 09:00", "2026-12-11 09:00",
                                                                     "2026-12-12 08:00", "2026-12-12 10:00")] == [0, 0, 4, 4, None]
    assert [pace_level(p, k) for k, p in ((0, 15), (0, 16), (0, 20.5), (2, 55), (2, 56), (2, 60), (2, 61))] == [0, 1, 2, 0, 1, 1, 2]
    assert [quota_letter({"id": i, "label": "x"}) for i in ("five_hour", "seven_day", "seven_day_opus", "other")] == ["S", "W", "O", "X"]
    assert trimmed([(0, 0), (4, 0), (4, 4)], 0.75) == [(0, 0), (4, 0), (4, 2.0)] and trimmed([(0, 0), (2, 0)], 1) == [(0, 0), (2, 0)]
    assert mix_poses(base_pose(), mascot_pose("sleeping", 1), 0.5)["night"] == 0.5
    try:
        import cairo
    except ImportError:
        cairo = None
    if cairo:
        cr = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 200))
        rings = [{"id": "five_hour", "label": "", "pct": 42, "resets_at": None}, {"id": "seven_day", "label": "", "pct": 63, "resets_at": None}]
        for dog, cat in ((False, False), (True, False), (False, True)):
            for mood in ("working", "alert", "idle", "sleeping"):
                for weather in [None] + [{"kind": k, "day": d, "wind": 30} for k in WEATHER_KINDS for d in (True, False)]:
                    draw_mascot_disk(cr, rings, mascot_pose(mood, 7.02), 7.02, False, dog, weather, cat)
    assert [weather_kind(c) for c in (0, 2, 3, 45, 53, 81, 73, 86, 95, 42)] == [
        "clear", "partly", "cloudy", "fog", "rain", "rain", "snow", "snow", "storm", "cloudy"]
    assert order_folders(["/a", "/b", "/c"], "/", "/b") == ["/", "/a", "/b", "/c"]
    assert order_folders(["/a", "/b"], "/gone-for-good", "/b") == ["/b", "/a"] and order_folders(["/a"], None, None) == ["/a"]
    assert herdr_pane_id('{"id": "1", "result": {"root_pane": {"pane_id": "p_3"}}}') == "p_3" and herdr_pane_id("error") is None
    assert herdr_space_command("h", launch_request("/r/app/", "x", "feat/myc-1"), "/s.sh", True) == [
        "h", "do", "space.new", "--name", "myc-1", "--folder", "/r/app/", "--argv", '["bash", "/s.sh"]', "--focus", "true"]
    assert herdr_space_command("h", launch_request("/r/app", ""), "/s", False)[4] == "app"
    assert herdr_terminal_in(b"A=1\0HC_TERMINAL_ID=t1s\0B=2") == "t1s" and herdr_terminal_in(b"HC_TERMINAL_ID=\0") is None
    assert herdr_terminal(os.getpid()) == os.environ.get("HC_TERMINAL_ID")
    assert parent_pid("12 (a) b) S 34 12 12") == 34 and parent_pid("junk") == 0 and not in_vscode(1)
    assert pick_target("", "vscode") == "vscode" and pick_target("nope", None) == "terminal"
    assert pick_target("herdr", available=["terminal", "vscode"]) == "terminal" and "terminal" in available_targets()
    print("targets:", ", ".join(available_targets()))
    assert parse_routines('[{"name": "a", "prompt": "p", "open": "herdr"}]')[0]["open"] == "herdr"
    assert permission_flag({"permission_mode": "auto"}) == " --permission-mode auto" and permission_flag({}) == ""
    assert choices_command({"cwd": "/r", "prompt": "it's", "allowed_tools": ["mcp__x"], "model": "haiku", "effort": "low"}) == (
        "cd /r && claude -p " + shlex.quote("it's" + CHOICES_INSTRUCTION) + " --output-format json --json-schema "
        + shlex.quote(CHOICES_SCHEMA) + " --allowedTools mcp__x --model haiku --effort low")
    parsed, _ = parse_choices('{"is_error": false, "structured_output": {"choices": [{"section": "A", "label": "x", "launch": [{"cwd": "~", "prompt": "/s 1"}]}, {"section": "B", "label": "y", "launch": []}]}}')
    assert [(c["section"], c["label"], c["launch"]) for c in parsed] == [("A", "x", [("~", "/s 1")]), ("B", "y", [])]
    assert parse_choices('{"is_error": true, "result": "boom"}') == (None, "boom") and parse_choices("oops")[0] is None
    assert valid_branch("feat/x-1") and not valid_branch("-f") and not valid_branch("a b") and not valid_branch("a;b")
    assert issue_branch("jane/eng-1-add-x", "Add x", ["Feature"]) == "feat/eng-1-add-x"
    assert issue_branch("jane/eng-2-crash", "Crash", ["Bug"]) == "fix/eng-2-crash"
    assert session_script(launch_request("/r", "/p:s", "b", False, True)) == (
        "#!/bin/bash\ncd /r || exit 1\ngit switch b 2>/dev/null || git switch -c b || exit 1\nclaude /p:s\ngit push -u origin b\n")
    assert session_script(launch_request("/r", "/s A-1; x", "feat/x", True, False)) == (
        "#!/bin/bash\ncd /r || exit 1\n[ -d /r-worktrees/feat-x ] || git worktree add /r-worktrees/feat-x feat/x 2>/dev/null"
        " || git worktree add -b feat/x /r-worktrees/feat-x || exit 1\ncd /r-worktrees/feat-x || exit 1\nclaude '/s A-1; x'\n")
    assert terminal_command("/tmp/a b.sh", "wezterm start --") == ["wezterm", "start", "--", "bash", "-c", "'/tmp/a b.sh'; exec bash"]
    if "--quota" in sys.argv:
        rows, err, _ = QuotaFetcher().fetch()
        for r in rows or []:
            print(f"quota {quota_label(r)}: {r['pct']:.0f} % {fmt_reset(r['resets_at'], now)}")
        if err:
            print(err)


CSS = b"""
window { background-color: transparent; }
.panel {
  background-color: rgba(24, 24, 28, 0.88);
  border-radius: 14px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  padding: 12px;
  color: #eee;
}
.title { font-weight: bold; font-size: 13px; }
.small { font-size: 10px; }
.dim { color: rgba(255, 255, 255, 0.55); }
.label { font-size: 11px; }
.session-title { font-size: 12px; font-weight: 500; }
.bold { font-weight: 600; }
.card { background-color: rgba(255, 255, 255, 0.06); border-radius: 8px; padding: 8px; }
.dot-busy { color: #34c759; }
.dot-idle { color: #8e8e93; }
.dot-other { color: #ff9f0a; }
.dot-agent { color: #0a84ff; }
.removed { color: #ff453a; }
.merged { color: #bf5af2; }
.pr-chip { background: rgba(255, 255, 255, 0.08); border: none; box-shadow: none; border-radius: 8px; padding: 0 5px;
  min-height: 0; min-width: 0; color: rgba(255, 255, 255, 0.55); }
.warn { color: #ff9f0a; font-size: 10px; }
.flat { background: none; border: none; box-shadow: none; padding: 0 4px; color: #eee; min-height: 0; min-width: 0; }
.toggle { font-size: 14px; padding: 2px 9px; }
.chip { background-color: rgba(255, 255, 255, 0.06); border-radius: 8px; padding: 4px 8px; }
.stop { font-size: 8px; padding: 0 2px; }
.pill { background: rgba(255, 255, 255, 0.08); border: none; box-shadow: none; border-radius: 14px; padding: 6px 10px;
  color: #eee; font-size: 12px; min-height: 0; }
.mascot-card { background-color: rgba(24, 24, 28, 0.88); border-radius: 12px; border: 1px solid rgba(255, 255, 255, 0.12);
  padding: 6px; color: #eee; }
.more { font-size: 11px; color: rgba(255, 255, 255, 0.55); padding: 2px 10px; }
.cards scrollbar, .cards scrollbar trough { background: none; border: none; box-shadow: none; padding: 0; margin: 0; }
.cards scrollbar { margin-left: 3px; }
.cards scrollbar slider { min-width: 3px; min-height: 24px; margin: 0; border: none; border-radius: 2px;
  background-color: rgba(255, 255, 255, 0.35); }
.cards scrollbar button { min-width: 0; min-height: 0; padding: 0; border: none; background: none; }
.pill-on { background: rgba(255, 159, 10, 0.3); color: #ff9f0a; }
progressbar trough { min-height: 5px; border-radius: 3px; background-color: rgba(255, 255, 255, 0.12); border: none; }
progressbar progress { min-height: 5px; border-radius: 3px; border: none; }
progressbar.low progress { background-color: #34c759; }
progressbar.mid progress { background-color: #ff9f0a; }
progressbar.high progress { background-color: #ff453a; }
"""


def run_gui():
    import gi

    gi.require_version("Gtk", "3.0")
    layer_shell = None
    if os.environ.get("WAYLAND_DISPLAY"):
        try:
            gi.require_version("GtkLayerShell", "0.1")
            from gi.repository import GtkLayerShell as layer_shell
        except (ValueError, ImportError):
            layer_shell = None
    app_indicator = None
    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            app_indicator = getattr(__import__("gi.repository", fromlist=[name]), name)
            break
        except (ValueError, ImportError, AttributeError):
            continue
    from gi.repository import Gdk, Gio, GLib, Gtk

    icon_path = Path(__file__).resolve().parent.parent / "macos" / "icon" / "icon.png"

    class Overlay:
        def __init__(self):
            self.config = self.load_config()
            self.disk_city = self.config.get("weather_city")
            self.targets = available_targets()
            set_language(self.config.get("language"))
            self.ledger = Ledger()
            self.scanner = SessionScanner()
            self.quotas = QuotaFetcher()
            self.quota_rows = []
            self.quota_error = None
            self.quota_updated = None
            self.updating = False
            self.refreshing_plugins = False
            self.next_quota = 0
            self.quota_backoff = 0
            cached = self.config.get("quota_cache") or {}
            if cached.get("updated") and time.time() - cached["updated"] < 6 * 3600:
                self.quota_rows = cached.get("rows") or []
                self.quota_updated = cached["updated"]
                self.next_quota = cached["updated"] + QUOTA_INTERVAL
            self.sessions = []
            self.loading = True
            self.quota_loading = False
            self.artifact_scanner = ArtifactScanner()
            self.artifacts = []
            self.linear = None
            self.next_extras = 0
            self.next_weather = 0
            self.weather = None
            self.weather_missing = None
            self.extras = []
            self.autostart_items = []
            self.awake_items = []
            self.extras_state = None
            self.awake_cookie = None
            self.blend = MoodBlend()
            self.mascot_area = None
            self.animating = False
            self.press = None

            provider = Gtk.CssProvider()
            provider.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

            self.win = Gtk.Window(title="Work overlay")
            screen = self.win.get_screen()
            visual = screen.get_rgba_visual()
            if visual:
                self.win.set_visual(visual)
            self.win.set_app_paintable(True)
            self.win.set_decorated(False)
            self.win.set_resizable(False)
            self.win.set_skip_taskbar_hint(True)
            self.win.set_skip_pager_hint(True)
            self.win.set_accept_focus(False)
            self.win.connect("destroy", Gtk.main_quit)

            self.use_layer = bool(layer_shell) and getattr(layer_shell, "is_supported", lambda: True)()
            if self.use_layer:
                layer_shell.init_for_window(self.win)
                layer_shell.set_layer(self.win, layer_shell.Layer.OVERLAY)
                layer_shell.set_anchor(self.win, layer_shell.Edge.TOP, True)
                layer_shell.set_anchor(self.win, layer_shell.Edge.RIGHT, True)
                layer_shell.set_margin(self.win, layer_shell.Edge.TOP, int(self.config.get("margin_top", 20)))
                layer_shell.set_margin(self.win, layer_shell.Edge.RIGHT, int(self.config.get("margin_right", 20)))
            else:
                self.win.set_type_hint(Gdk.WindowTypeHint.UTILITY)
                self.win.set_keep_above(True)
                self.win.stick()
                if "x" in self.config and "y" in self.config:
                    self.win.move(int(self.config["x"]), int(self.config["y"]))
                else:
                    geo = Gdk.Display.get_default().get_monitor(0).get_workarea()
                    self.win.move(geo.x + geo.width - 380, geo.y + 20)
                self.win.connect("configure-event", self.on_configure)

            events = Gtk.EventBox()
            events.connect("button-press-event", self.on_press)
            self.win.add(events)
            self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.root.get_style_context().add_class("panel")
            self.root.set_size_request(360, -1)
            events.add(self.root)

            self.menu = self.build_menu(with_toggle=False)

            self.indicator = None
            if app_indicator:
                self.indicator = app_indicator.Indicator.new(
                    "work-overlay",
                    str(icon_path) if icon_path.exists() else "starred-symbolic",
                    app_indicator.IndicatorCategory.APPLICATION_STATUS,
                )
                self.indicator.set_status(app_indicator.IndicatorStatus.ACTIVE)
                self.indicator.set_title("Work overlay")
                self.indicator.set_menu(self.build_menu(with_toggle=True))
            self.update_indicator()

            self.render()
            if not (self.indicator and self.config.get("hidden")):
                self.win.show_all()
            threading.Thread(target=self.first_scan, daemon=True).start()
            self.tick()
            self.update_from_github(silent=True)
            GLib.timeout_add(1500, self.tick)

        def load_config(self):
            try:
                return json.loads(CONFIG_FILE.read_text())
            except (OSError, ValueError):
                return {}

        def adopt_disk_city(self):
            """Takes the weather_city of config.json when it was edited by hand since the overlay last read or wrote it."""
            try:
                disk = json.loads(CONFIG_FILE.read_text())
            except (OSError, ValueError):
                return
            city = disk.get("weather_city") if isinstance(disk, dict) else self.disk_city
            if city != self.disk_city:
                self.disk_city = city
                if city is None:
                    self.config.pop("weather_city", None)
                else:
                    self.config["weather_city"] = city
                self.weather = None
                self.weather_missing = None
                self.next_weather = 0
                GLib.idle_add(lambda: self.rebuild_menus() and False)

        def save_config(self):
            self.adopt_disk_city()
            self.disk_city = self.config.get("weather_city")
            try:
                CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
                CONFIG_FILE.touch(mode=0o600)
                CONFIG_FILE.chmod(0o600)
                CONFIG_FILE.write_text(json.dumps(self.config))
            except OSError:
                pass

        def on_configure(self, _w, event):
            if (self.config.get("x"), self.config.get("y")) != (event.x, event.y):
                self.config["x"], self.config["y"] = event.x, event.y
                self.save_config()
            return False

        def on_press(self, _w, event):
            if event.button == 3:
                self.menu.popup_at_pointer(event)
                return True
            if event.button == 1 and not self.use_layer:
                self.win.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
                return True
            return False

        def build_menu(self, with_toggle):
            menu = Gtk.Menu()
            arts_menu, skills_menu, routines_menu = Gtk.Menu(), Gtk.Menu(), Gtk.Menu()
            languages = Gtk.Menu()
            chosen = self.config.get("language") or ""
            for label, code in ((tr("Automatique (système)", "Automatic (system)"), ""), ("Français", "fr"), ("English", "en")):
                item = Gtk.CheckMenuItem(label=label)
                item.set_draw_as_radio(True)
                item.set_active(code == chosen)
                # after set_active, which also emits "activate"; later, as the handler replaces this menu
                item.connect("activate", lambda _i, code=code: GLib.idle_add(self.pick_language, code))
                languages.append(item)
            displays = Gtk.Menu()
            for label, display in ((tr("Panneau", "Panel"), "panel"), (tr("Tamia", "Chipmunk"), "mascot"), ("Shuby", "shuby"), ("Telula", "telula")):
                item = Gtk.CheckMenuItem(label=label)
                item.set_draw_as_radio(True)
                item.set_active(display == self.display())
                if display != "panel" and not has_pycairo():
                    item.set_sensitive(False)
                    item.set_tooltip_text(tr("Installez python3-gi-cairo (Debian / Ubuntu) ou python-cairo (Arch)",
                                             "Install python3-gi-cairo (Debian / Ubuntu) or python-cairo (Arch)"))
                item.connect("activate", lambda _i, display=display: GLib.idle_add(self.pick_display, display))
                displays.append(item)
            displays.append(Gtk.SeparatorMenuItem())
            city = weather_city(self.config)
            found = "" if self.weather_missing != city else tr(" (introuvable)", " (not found)")
            item = Gtk.MenuItem(label=tr("Météo : ", "Weather: ") + city + found + "…" if city else tr("Météo…", "Weather…"))
            item.set_sensitive(has_pycairo())
            item.connect("activate", lambda _i: GLib.idle_add(self.pick_weather_city))
            displays.append(item)
            animations = Gtk.Menu()
            for i, (label, mood) in enumerate((("Auto", None), *((mood_label(m).capitalize(), m) for m in MOODS))):
                if i == 1:
                    animations.append(Gtk.SeparatorMenuItem())
                item = Gtk.CheckMenuItem(label=label)
                item.set_draw_as_radio(True)
                item.set_active(mood == self.forced_mood())
                item.connect("activate", lambda _i, mood=mood: GLib.idle_add(self.pick_mood, mood))
                animations.append(item)
            targets = Gtk.Menu()
            for target in self.targets:
                item = Gtk.CheckMenuItem(label=launch_target_label(target))
                item.set_draw_as_radio(True)
                item.set_active(target == self.launch_target())
                item.connect("activate", lambda _i, target=target: GLib.idle_add(self.pick_launch_target, target))
                targets.append(item)
            folders = Gtk.Menu()
            folder = self.config.get("default_folder")
            for label, action, on in ((tr("Le dernier utilisé", "The last one used"), self.clear_default_folder, not folder),
                                      *(((folder.replace(str(Path.home()), "~", 1), None, True),) if folder else ()),
                                      (tr("Choisir un dossier…", "Choose a folder…"), self.choose_default_folder, False)):
                item = Gtk.CheckMenuItem(label=label)
                item.set_draw_as_radio(True)
                item.set_active(on)
                if action:
                    item.connect("activate", lambda _i, action=action: GLib.idle_add(action))
                else:
                    item.set_sensitive(False)
                folders.append(item)
            entries = [(tr("Afficher / masquer", "Show / hide"), self.toggle_visible)] if with_toggle else []
            entries += [(tr("Réduire / déplier", "Collapse / expand"), self.toggle_collapsed),
                        (tr("Garder l'écran allumé", "Keep the screen on"), self.pick_awake, self.awake_items, self.awake_cookie is not None),
                        (tr("Affichage", "Display"), displays),
                        *(((tr("Animation", "Animation"), animations),) if self.mascot() else ()),
                        (tr("Rafraîchir les quotas", "Refresh quotas"), self.refresh_quota),
                        (tr("Vérifier les mises à jour", "Check for updates"), self.update_from_github),
                        (tr("Lancer au démarrage", "Launch at login"), self.toggle_autostart, self.autostart_items, AUTOSTART_FILE.exists()),
                        (tr("Langue", "Language"), languages),
                        (tr("Ouvrir les sessions dans", "Open sessions in"), targets),
                        (tr("Dossier par défaut", "Default folder"), folders),
                        None,
                        (tr("Nouvelle session…", "New session…"), lambda *_: self.session_dialog(None)),
                        (tr("Derniers artifacts", "Latest artifacts"), arts_menu),
                        (tr("Lancer un skill", "Run a skill"), skills_menu),
                        (tr("Mettre à jour marketplaces et skills", "Update marketplaces and skills"), self.update_plugins),
                        ("Worktrees…", self.manage_worktrees),
                        (tr("Nettoyer les worktrees…", "Clean up worktrees…"), self.clean_worktrees),
                        ("Routines", routines_menu),
                        None,
                        (tr("Quitter", "Quit"), lambda *_: Gtk.main_quit())]
            for entry in entries:
                if entry is None:
                    menu.append(Gtk.SeparatorMenuItem())
                    continue
                if len(entry) == 4:
                    item = Gtk.CheckMenuItem(label=entry[0])
                    item.set_active(entry[3])
                    item.connect("toggled", entry[1])
                    entry[2].append(item)
                    menu.append(item)
                    continue
                item = Gtk.MenuItem(label=entry[0])
                if isinstance(entry[1], Gtk.Menu):
                    item.set_submenu(entry[1])
                else:
                    item.connect("activate", entry[1])
                menu.append(item)
            self.extras.append((arts_menu, skills_menu, routines_menu))
            menu.show_all()
            return menu

        def launch_target(self):
            return pick_target(self.config.get("launch_target"), available=self.targets)

        def pick_launch_target(self, target):
            self.config["launch_target"] = target
            self.save_config()
            self.rebuild_menus()
            return False

        def clear_default_folder(self):
            self.config.pop("default_folder", None)
            self.save_config()
            self.rebuild_menus()
            return False

        def choose_default_folder(self):
            chooser = Gtk.FileChooserDialog(title=tr("Dossier par défaut", "Default folder"), transient_for=self.win, action=Gtk.FileChooserAction.SELECT_FOLDER)
            chooser.add_buttons(tr("Annuler", "Cancel"), Gtk.ResponseType.CANCEL, tr("Choisir", "Choose"), Gtk.ResponseType.OK)
            path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.OK else None
            chooser.destroy()
            if path:
                self.config["default_folder"] = path
                self.save_config()
            self.rebuild_menus()
            return False

        def rebuild_menus(self):
            self.extras, self.autostart_items, self.awake_items, self.extras_state = [], [], [], None
            self.menu = self.build_menu(with_toggle=False)
            if self.indicator:
                self.indicator.set_menu(self.build_menu(with_toggle=True))
            self.fill_extras()
            for _arts, _skills, routines_menu in self.extras:
                self.fill_routines(routines_menu)

        def display(self):
            """"panel", "mascot" (the chipmunk, Tamia), "shuby" (the cat) or "telula" (the dog); the round ones need cairo."""
            chosen = self.config.get("display")
            return chosen if chosen in ("mascot", "shuby", "telula") and has_pycairo() else "panel"

        def mascot(self):
            return self.display() != "panel"

        def forced_mood(self):
            """The animation picked in the menu, None for "auto": the one the sessions give."""
            mood = self.config.get("mood")
            return mood if mood in MOODS else None

        def mood(self):
            return self.forced_mood() or mascot_mood(self.sessions, time.time())

        def pick_mood(self, mood):
            if mood != self.forced_mood():
                self.config["mood"] = mood
                self.save_config()
                self.rebuild_menus()
            return False

        def pick_display(self, display):
            self.next_weather = 0
            if display != self.display():
                self.config["display"] = display
                self.save_config()
                self.rebuild_menus()
                self.render()
            return False

        def pick_language(self, code):
            if code:
                self.config["language"] = code
            else:
                self.config.pop("language", None)
            self.save_config()
            set_language(code)
            self.rebuild_menus()
            self.update_indicator()
            self.tick()
            return False

        def fill_extras(self):
            now = time.time()
            arts = [(f"{shorten(a['title'], 60)}  ·  {fmt_age(a['date'], now)}", a["url"]) for a in self.artifacts]
            skills = list_skills()
            if (arts, skills) == self.extras_state:
                return
            self.extras_state = (arts, skills)
            for arts_menu, skills_menu, _routines in self.extras:
                for m in (arts_menu, skills_menu):
                    for child in m.get_children():
                        m.remove(child)
                for label, url in arts:
                    item = Gtk.MenuItem(label=label)
                    item.connect("activate", lambda _i, url=url: subprocess.Popen(["xdg-open", url]))
                    arts_menu.append(item)
                if not arts:
                    item = Gtk.MenuItem(label=tr("Aucun artifact sur 30 jours", "No artifact in the last 30 days"))
                    item.set_sensitive(False)
                    arts_menu.append(item)
                for plugin, names in skills:
                    sub = Gtk.Menu()
                    for name in names:
                        item = Gtk.MenuItem(label=name)
                        item.connect("activate", lambda _i, skill=f"{plugin}:{name}": self.session_dialog(skill))
                        sub.append(item)
                    parent = Gtk.MenuItem(label=plugin)
                    parent.set_submenu(sub)
                    skills_menu.append(parent)
                arts_menu.show_all()
                skills_menu.show_all()

        def extras_done(self, artifacts, issues):
            self.artifacts = artifacts
            self.linear = issues
            self.fill_extras()
            for _arts, _skills, routines_menu in self.extras:
                self.fill_routines(routines_menu)
            self.run_due_routines()
            return False

        def session_dialog(self, skill):
            """A skill, or a new session when skill is None: then the text field holds an optional prompt."""
            repos = order_folders(recent_projects(), self.config.get("default_folder"), self.config.get("skill_repo"))
            issues = self.linear or []
            dialog = Gtk.Dialog(title=f"/{skill}" if skill else tr("Nouvelle session", "New session"), transient_for=self.win)
            dialog.add_buttons(tr("Annuler", "Cancel"), Gtk.ResponseType.CANCEL, tr("Lancer", "Run"), Gtk.ResponseType.OK)
            box = dialog.get_content_area()
            box.set_spacing(6)
            box.set_border_width(10)
            repo = Gtk.ComboBoxText()
            for r in repos + [tr("Autre dossier…", "Other folder…")]:
                repo.append_text(r)
            repo.set_active(0)
            linear = Gtk.ComboBoxText()
            unavailable = tr("Linear indisponible (linear_api_key dans config.json)", "Linear unavailable (linear_api_key in config.json)")
            linear.append_text(unavailable if self.linear is None and skill else tr("Aucune tâche Linear", "No Linear issue"))
            if self.linear is None and not skill:
                linear.set_sensitive(False)
                linear.set_tooltip_text(unavailable)
            for i in issues:
                linear.append_text(f"{i['id']} — {shorten(i['title'], 50)}")
            linear.set_active(0)
            args = Gtk.Entry(placeholder_text=tr("Arguments (optionnel)", "Arguments (optional)") if skill else tr("Prompt (optionnel)", "Prompt (optional)"))
            branch = Gtk.Entry(placeholder_text=tr("Branche (vide = branche courante)", "Branch (empty = current branch)"))
            linear.connect("changed", lambda c: c.get_active() > 0 and branch.set_text(issues[c.get_active() - 1]["branch"]))
            worktree = Gtk.CheckButton(label=tr("Worktree séparé pour la branche (dossier <repo>-worktrees)", "Separate worktree for the branch (<repo>-worktrees folder)"))
            worktree.set_active(True)
            push = Gtk.CheckButton(label=tr("Pousser la branche quand Claude se termine (terminal, herdr)", "Push the branch when Claude finishes (terminal, herdr)"))
            target = Gtk.ComboBoxText()
            for t in self.targets:
                target.append_text(tr("Ouvrir dans : ", "Open in: ") + launch_target_label(t))
            target.set_active(self.targets.index(self.launch_target()))
            for w in (repo, linear, args, branch, worktree, push, target):
                box.add(w)
            dialog.show_all()
            ok = dialog.run() == Gtk.ResponseType.OK
            path = repo.get_active_text() if repo.get_active() < len(repos) else None
            picked = linear.get_active() - 1
            text = args.get_text().strip()
            all_args = " ".join(x for x in ([issues[picked]["id"]] if picked >= 0 else []) + [text] if x)
            prompt = f"/{skill} {all_args}".strip() if skill else text
            b = branch.get_text().strip()
            use_worktree, do_push = worktree.get_active(), push.get_active()
            chosen_target = self.targets[max(0, target.get_active())]
            dialog.destroy()
            if not ok:
                return
            if path is None:
                chooser = Gtk.FileChooserDialog(title=tr("Dossier du dépôt", "Repository folder"), transient_for=self.win, action=Gtk.FileChooserAction.SELECT_FOLDER)
                chooser.add_buttons(tr("Annuler", "Cancel"), Gtk.ResponseType.CANCEL, tr("Choisir", "Choose"), Gtk.ResponseType.OK)
                path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.OK else None
                chooser.destroy()
                if not path:
                    return
            if b and not valid_branch(b):
                self.show_message(Gtk.MessageType.ERROR, tr("Nom de branche invalide", "Invalid branch name"), b)
                return
            self.config["skill_repo"] = path
            self.save_config()
            self.launch([launch_request(path, prompt, b, use_worktree, do_push)], chosen_target)

        def launch(self, requests, target):
            if target == "terminal":
                for r in requests:
                    self.run_in_terminal(session_script(r))
                return

            def fail(title, text):
                GLib.idle_add(self.show_message, Gtk.MessageType.ERROR, title, shorten(text, 300))

            def work():
                for i, r in enumerate(requests):
                    try:
                        if target == "herdr" and herdr_app():
                            ran = subprocess.run(herdr_space_command(herdr_app(), r, self.write_script(session_script(r)), i == 0),
                                                 capture_output=True, text=True, timeout=30)
                            if ran.returncode or '"error"' in ran.stdout:
                                fail("herdr", ran.stderr or ran.stdout)
                            continue
                        if target == "herdr":
                            script = self.write_script(session_script(r))
                            created = subprocess.run(["bash", "-lc", f"herdr workspace create --cwd {shlex.quote(r['dir'])} "
                                                      f"--label {shlex.quote(os.path.basename(r['dir']))} --focus"], capture_output=True, text=True)
                            pane = herdr_pane_id(created.stdout)
                            if not pane:
                                return fail("herdr", created.stderr or created.stdout or tr("herdr introuvable", "herdr not found"))
                            ran = subprocess.run(["bash", "-lc", f"herdr pane run {shlex.quote(pane)} {shlex.quote('bash ' + shlex.quote(script))}"],
                                                 capture_output=True, text=True)
                            if ran.returncode:
                                fail("herdr", ran.stderr or ran.stdout)
                            continue
                        directory = r["dir"]
                        if r["branch"]:
                            prep = subprocess.run(["bash", "-lc", session_script(r, prep_only=True)], capture_output=True, text=True)
                            directory = last_dir(prep.stdout) if prep.returncode == 0 else None
                            if not directory:
                                fail(tr("Lancement impossible", "Could not launch"), prep.stderr or prep.stdout)
                                continue
                        if target == "vscode":
                            code = shutil.which("code")
                            if not code:
                                return fail(tr("VS Code introuvable", "VS Code not found"), tr("La commande code n'est pas dans le PATH.", "The code command is not on the PATH."))
                            subprocess.Popen([code, directory])
                            # ponytail: the extension's link goes to the frontmost VS Code window, so the folder's window gets a head start
                            time.sleep(1.5)
                            subprocess.Popen([code, "--open-url", vscode_url(r["prompt"])])
                        else:
                            subprocess.Popen(["xdg-open", desktop_url(directory, r["prompt"])])
                        if i < len(requests) - 1:
                            time.sleep(2.5)
                    except OSError as e:
                        return fail(tr("Lancement impossible", "Could not launch"), str(e))

            threading.Thread(target=work, daemon=True).start()

        def fill_routines(self, menu):
            for child in menu.get_children():
                menu.remove(child)
            routines = load_routines()
            for r in routines:
                when = r["at"] + (" " + ",".join(r["days"]) if r["days"] else "") if r["at"] else tr("à la demande", "on demand")
                item = Gtk.MenuItem(label=f"{r['name']}  ·  {when}")
                item.connect("activate", lambda _i, r=r: self.start_routine(r))
                menu.append(item)
            if not routines:
                item = Gtk.MenuItem(label=tr("Aucune routine", "No routine"))
                item.set_sensitive(False)
                menu.append(item)
            menu.append(Gtk.SeparatorMenuItem())
            edit = Gtk.MenuItem(label=tr("Modifier les routines…", "Edit routines…"))
            edit.connect("activate", self.edit_routines)
            menu.append(edit)
            menu.show_all()

        def start_routine(self, r):
            target = pick_target(r["open"], self.config.get("launch_target"), available=self.targets)
            if r["ui"] != "choices":
                self.launch([claude_request(r["cwd"], r["prompt"], model_flags(r) + permission_flag(r))], target)
                return

            def work():
                try:
                    out = subprocess.run(["bash", "-lc", choices_command(r)], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
                    result = parse_choices(out)
                except OSError as e:
                    result = (None, str(e))
                GLib.idle_add(self.choices_done, r["name"], *result, permission_flag(r), target)

            threading.Thread(target=work, daemon=True).start()

        def choices_done(self, title, choices, error, flags="", target="terminal"):
            if choices is None:
                self.show_message(Gtk.MessageType.ERROR, tr(f"La routine {title} a échoué", f"Routine {title} failed"), error)
                return False
            dialog = Gtk.Dialog(title=title, transient_for=self.win)
            box = dialog.get_content_area()
            box.set_spacing(4)
            box.set_border_width(12)
            boxes = []
            sections = list(dict.fromkeys(c["section"] for c in choices))
            for section in sections:
                header = Gtk.Label(xalign=0)
                header.set_markup(f"<b>{GLib.markup_escape_text(section)}</b>")
                box.add(header)
                for c in (c for c in choices if c["section"] == section):
                    text = shorten(c["label"], 80) + (f"   ({shorten(c['detail'], 60)})" if c["detail"] else "")
                    check = Gtk.CheckButton(label=text)
                    check.set_sensitive(bool(c["launch"]))
                    check.set_tooltip_text("\n".join(f"{cwd} : {prompt}" for cwd, prompt in c["launch"]) or tr("Rien à lancer", "Nothing to run"))
                    if c["launch"]:
                        boxes.append((check, c))
                    box.add(check)
            if not choices:
                box.add(Gtk.Label(label=tr("Rien à proposer.", "Nothing to suggest."), xalign=0))
            dialog.add_button(tr("Fermer", "Close"), Gtk.ResponseType.CANCEL)
            if boxes:
                dialog.add_button(tr("Lancer la sélection", "Run the selection"), Gtk.ResponseType.OK)
            dialog.show_all()
            ok = dialog.run() == Gtk.ResponseType.OK
            chosen = [c for check, c in boxes if check.get_active()]
            dialog.destroy()
            if ok:
                self.launch([claude_request(cwd, prompt, flags) for c in chosen for cwd, prompt in c["launch"]], target)
            return False

        def edit_routines(self, *_):
            if not ROUTINES_FILE.exists():
                ROUTINES_FILE.parent.mkdir(parents=True, exist_ok=True)
                ROUTINES_FILE.write_text(example_routines(), encoding="utf-8")
            subprocess.Popen(["xdg-open", str(ROUTINES_FILE)])

        def run_due_routines(self):
            now = datetime.now()
            runs = self.config.setdefault("routine_runs", {})
            due = [r for r in load_routines() if routine_due(r, now, runs.get(r["name"]))]
            for r in due:
                runs[r["name"]] = now.strftime("%Y-%m-%d")
                self.start_routine(r)
            if due:
                self.save_config()

        def manage_worktrees(self, *_):
            tool = Path(__file__).resolve().parent.parent / "clean-worktrees.sh"
            repos = sorted(set(recent_projects() + [r for r in [self.config.get("skill_repo")] if r]))

            def work():
                out = subprocess.run(["bash", str(tool), "--list", *repos], capture_output=True, text=True).stdout
                GLib.idle_add(self.show_worktrees, parse_worktrees(out))

            threading.Thread(target=work, daemon=True).start()

        def show_worktrees(self, worktrees):
            dialog = Gtk.Dialog(title="Worktrees", transient_for=self.win)
            box = dialog.get_content_area()
            box.set_spacing(4)
            box.set_border_width(12)
            box.add(Gtk.Label(label=tr("Cochez ceux à supprimer (survolez-en un pour voir son dossier). Les branches sont gardées.", "Check the ones to remove (hover one to see its folder). Branches are kept."), xalign=0))
            checks = []
            for w in worktrees:
                check = Gtk.CheckButton(label=f"{os.path.basename(w['repo'])} · {w['branch']}  —  {worktree_state_label(w['state'])}")
                check.set_tooltip_text(w["dir"])
                checks.append((check, w))
                box.add(check)
            if not worktrees:
                box.add(Gtk.Label(label=tr("Aucun worktree dans vos dépôts récents.", "No worktree in your recent repositories."), xalign=0))
            dialog.add_button(tr("Fermer", "Close"), Gtk.ResponseType.CANCEL)
            if worktrees:
                dialog.add_button(tr("Supprimer la sélection", "Remove the selection"), Gtk.ResponseType.OK)
            dialog.show_all()
            ok = dialog.run() == Gtk.ResponseType.OK
            chosen = [w for check, w in checks if check.get_active()]
            dialog.destroy()
            if not ok or not chosen:
                return False
            dirty = [w for w in chosen if w["state"] == "kept: local changes"]
            if dirty:
                confirm = Gtk.MessageDialog(transient_for=self.win, message_type=Gtk.MessageType.WARNING,
                                            buttons=Gtk.ButtonsType.OK_CANCEL, text=tr("Supprimer des changements non commités ?", "Remove uncommitted changes?"))
                confirm.format_secondary_text("\n".join(f"• {w['branch']} — {w['dir']}" for w in dirty)
                                              + "\n\n" + tr("Leurs changements non commités seront perdus.", "Their uncommitted changes will be lost."))
                answer = confirm.run()
                confirm.destroy()
                if answer != Gtk.ResponseType.OK:
                    return False
            failed = []
            for w in chosen:
                force = ["--force"] if w["state"] == "kept: local changes" else []
                r = subprocess.run(["git", "-C", w["repo"], "worktree", "remove", *force, w["dir"]], capture_output=True, text=True)
                if r.returncode:
                    failed.append(f"{w['branch']} : {shorten(r.stderr, 120)}")
                subprocess.run(["git", "-C", w["repo"], "worktree", "prune"], capture_output=True)
            if failed:
                self.show_message(Gtk.MessageType.ERROR, tr("Certains worktrees n'ont pas été supprimés", "Some worktrees were not removed"), "\n".join(failed))
            return False

        def clean_worktrees(self, *_):
            tool = Path(__file__).resolve().parent.parent / "clean-worktrees.sh"
            repos = sorted(set(recent_projects() + [r for r in [self.config.get("skill_repo")] if r]))
            self.run_in_terminal("#!/bin/bash\nbash " + " ".join(shlex.quote(str(x)) for x in [tool, *repos]) + "\n")

        def write_script(self, text):
            fd, script = tempfile.mkstemp(prefix="work-overlay-", suffix=".sh")
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.chmod(script, 0o700)
            return script

        def run_in_terminal(self, text):
            script = self.write_script(text)
            command = terminal_command(script, self.config.get("terminal"))
            if not command:
                self.show_message(Gtk.MessageType.ERROR, tr("Aucun terminal trouvé", "No terminal found"),
                                  tr('Ajoutez "terminal" dans config.json, par exemple "kitty".', 'Add "terminal" to config.json, for example "kitty".'))
                return
            subprocess.Popen(command)

        def toggle_visible(self, *_):
            if self.win.get_visible():
                self.win.hide()
            else:
                self.win.show_all()
                self.render()
            self.config["hidden"] = not self.win.get_visible()
            self.save_config()

        def update_indicator(self):
            if not self.indicator:
                return
            shown = [q for q in self.quota_rows if q["id"] in ("five_hour", "seven_day")]
            text = " · ".join(f"{q['pct']:.0f}%" for q in shown) or "–"
            self.indicator.set_label(text, "100% · 100%")
            details = [f"{quota_label(q)}{tr(' :', ':')} {q['pct']:.0f} % {fmt_reset(q['resets_at'], time.time())}" for q in self.quota_rows]
            self.indicator.set_title("\n".join(details) or "Work overlay")

        def toggle_autostart(self, item):
            enabled = item.get_active()
            if enabled == AUTOSTART_FILE.exists():
                return
            try:
                set_autostart(enabled)
            except OSError as e:
                print(f"autostart: {e}", file=sys.stderr)
            for other in self.autostart_items:
                other.set_active(AUTOSTART_FILE.exists())

        def toggle_collapsed(self, *_):
            self.config["collapsed"] = not self.config.get("collapsed", False)
            self.save_config()
            self.render()

        def toggle_awake(self, *_):
            # The session bus drops the inhibition when this process exits.
            def call(method, args, reply):
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                return bus.call_sync("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "org.freedesktop.ScreenSaver",
                                     method, args, reply, Gio.DBusCallFlags.NONE, 3000, None)

            try:
                if self.awake_cookie is None:
                    args = GLib.Variant("(ss)", ("Work overlay", tr("Garder l'écran allumé", "Keep the screen on")))
                    self.awake_cookie = call("Inhibit", args, GLib.VariantType("(u)")).unpack()[0]
                else:
                    cookie, self.awake_cookie = self.awake_cookie, None
                    call("UnInhibit", GLib.Variant("(u)", (cookie,)), None)
            except GLib.Error as e:
                self.show_message(Gtk.MessageType.ERROR, tr("Impossible de garder l'écran allumé", "Could not keep the screen on"), e.message)
            for item in self.awake_items:
                item.set_active(self.awake_cookie is not None)
            self.render()

        def pick_awake(self, item):
            if item.get_active() != (self.awake_cookie is not None):
                self.toggle_awake()

        def session_shower(self, s):
            """The hint and the action that show a session in Herdr or VS Code, or None. Other apps are left
            alone: Wayland does not let the overlay raise another app's window."""
            if s.get("herdr"):
                return tr(f"Afficher dans Herdr ({s['herdr']})", f"Show in Herdr ({s['herdr']})"), lambda: self.show_in_herdr(s["herdr"])
            if s.get("vscode"):
                return tr("Afficher dans VS Code", "Show in VS Code"), lambda: self.show_in_vscode(s)
            return None

        def mascot_shower(self):
            """The session a left click on the animal shows, with its hint and action, or None for the menu."""
            target = mascot_click_target(self.sessions)
            shower = target and self.session_shower(target)
            return (target, *shower) if shower else None

        def session_clickable(self, widget, s):
            """A click anywhere on a session (but its buttons) shows it in Herdr or VS Code."""
            shower = self.session_shower(s)
            if not shower:
                return widget
            hint, show = shower
            box = Gtk.EventBox()
            box.add(widget)
            if not widget.get_tooltip_text():
                box.set_tooltip_text(hint)

            def press(_w, event):
                if event.button != 1 or event.type != Gdk.EventType.BUTTON_PRESS:
                    return False
                show()
                return True

            box.connect("button-press-event", press)
            box.connect("realize", lambda w: w.get_window().set_cursor(Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
            return box

        def show_in_vscode(self, s):
            code = shutil.which("code")
            if not code:
                self.show_message(Gtk.MessageType.ERROR, tr("VS Code introuvable", "VS Code not found"), tr("La commande code n'est pas dans le PATH.", "The code command is not on the PATH."))
                return

            def work():
                try:
                    subprocess.Popen([code, s["cwd"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    if s.get("in_extension") and s.get("session_id"):
                        # ponytail: the link goes to the frontmost VS Code window, so the folder's window gets a head start
                        time.sleep(1)
                        subprocess.Popen([code, "--open-url", "vscode://anthropic.claude-code/open?session=" + urllib.parse.quote(s["session_id"])],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError as e:
                    GLib.idle_add(self.show_message, Gtk.MessageType.ERROR, "VS Code", str(e))

            threading.Thread(target=work, daemon=True).start()

        def show_in_herdr(self, terminal):
            app = herdr_app()
            if not app:
                self.show_message(Gtk.MessageType.ERROR, "Herdr", tr("herdr-app introuvable", "herdr-app not found"))
                return

            def work():
                try:
                    done = subprocess.run([app, "do", "agent.focus", "--terminal", terminal], capture_output=True, text=True, timeout=10)
                    if done.returncode or '"error"' in done.stdout:
                        return GLib.idle_add(self.show_message, Gtk.MessageType.ERROR, "Herdr", shorten(done.stderr or done.stdout, 300))
                    # Without arguments herdr-app raises its window, or opens it when closed
                    subprocess.Popen([app], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except (OSError, subprocess.SubprocessError) as e:
                    GLib.idle_add(self.show_message, Gtk.MessageType.ERROR, "Herdr", str(e))

            threading.Thread(target=work, daemon=True).start()

        def confirm_stop(self, s):
            dialog = Gtk.MessageDialog(
                transient_for=self.win,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.OK_CANCEL,
                text=tr(f"Arrêter la session {s['project']} ?", f"Stop the {s['project']} session?"),
            )
            dialog.format_secondary_text(tr(f"Le processus Claude Code (pid {s['pid']}) et ses agents seront arrêtés.", f"The Claude Code process (pid {s['pid']}) and its agents will be stopped."))
            answer = dialog.run()
            dialog.destroy()
            if answer != Gtk.ResponseType.OK:
                return
            try:
                os.kill(s["pid"], signal.SIGTERM)
            except OSError as e:
                self.show_message(Gtk.MessageType.ERROR, tr("Impossible d'arrêter la session", "Could not stop the session"), str(e))
            self.tick()

        def confirm_stop_idle(self, sessions):
            now = time.time()
            dialog = Gtk.MessageDialog(transient_for=self.win, message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.OK_CANCEL,
                                       text=tr(f"Fermer {len(sessions)} session(s) inactive(s) ?", f"Close {len(sessions)} idle session(s)?"))
            dialog.format_secondary_text("\n".join(f"• {s['project']}" + (f" — {shorten(s['title'], 50)}" if s["title"] else "") + f" ({fmt_age(s['updated'], now)})" for s in sessions)
                                         + "\n\n" + tr("Leurs processus Claude Code et leurs agents seront arrêtés.", "Their Claude Code processes and agents will be stopped."))
            answer = dialog.run()
            dialog.destroy()
            if answer != Gtk.ResponseType.OK:
                return
            failed = []
            for s in sessions:
                try:
                    os.kill(s["pid"], signal.SIGTERM)
                except OSError:
                    failed.append(s["project"])
            if failed:
                self.show_message(Gtk.MessageType.ERROR, tr("Impossible d'arrêter certaines sessions", "Could not stop some sessions"), ", ".join(failed))
            self.tick()

        def show_message(self, kind, title, text):
            dialog = Gtk.MessageDialog(transient_for=self.win, message_type=kind, buttons=Gtk.ButtonsType.OK, text=title)
            dialog.format_secondary_text(text)
            dialog.run()
            dialog.destroy()

        def update_plugins(self, *_):
            if self.refreshing_plugins:
                return
            self.refreshing_plugins = True
            threading.Thread(target=lambda: GLib.idle_add(self.plugins_updated, *refresh_plugins()), daemon=True).start()

        def plugins_updated(self, ok, text):
            self.refreshing_plugins = False
            self.show_message(Gtk.MessageType.INFO if ok else Gtk.MessageType.ERROR, tr("Marketplaces et skills", "Marketplaces and skills"), text)
            return False

        def update_from_github(self, *_, silent=False):
            if self.updating or (silent and VERSION == "dev"):
                return
            self.updating = True
            threading.Thread(target=lambda: GLib.idle_add(self.update_checked, *latest_release(), silent), daemon=True).start()

        def update_checked(self, release, error, silent):
            self.updating = False
            if release is None:
                if not silent:
                    self.show_message(Gtk.MessageType.ERROR, tr("Échec de la mise à jour", "Update failed"), error)
                return False
            if not is_newer(release["version"], VERSION):
                if not silent:
                    self.show_message(Gtk.MessageType.INFO, tr("Déjà à jour", "Already up to date"), f"Version {VERSION}.")
                return False
            dialog = Gtk.MessageDialog(transient_for=self.win, message_type=Gtk.MessageType.QUESTION,
                                       buttons=Gtk.ButtonsType.OK_CANCEL, text=tr(f"Version {release['version']} disponible", f"Version {release['version']} available"))
            dialog.format_secondary_text(tr(f"Version actuelle : {VERSION}", f"Current version: {VERSION}") + f"\n\n{release['notes'][:1500]}\n\n"
                                         + tr("L'overlay sera téléchargé, vérifié puis relancé.", "The overlay will be downloaded, verified, then relaunched."))
            answer = dialog.run()
            dialog.destroy()
            if answer != Gtk.ResponseType.OK:
                return False
            self.updating = True
            threading.Thread(target=lambda: GLib.idle_add(self.update_installed, install_release(release)), daemon=True).start()
            return False

        def update_installed(self, error):
            self.updating = False
            if error:
                self.show_message(Gtk.MessageType.ERROR, tr("Échec de la mise à jour", "Update failed"), error)
                return False
            os.execv(sys.executable, [sys.executable, *sys.argv])

        def refresh_quota(self, *_):
            self.next_quota = 0
            self.tick()

        def quota_done(self, rows, err, retry_after):
            now = time.time()
            if rows is not None:
                self.quota_rows = rows
                self.quota_updated = now
                self.quota_backoff = 0
                self.next_quota = now + QUOTA_INTERVAL
                self.config["quota_cache"] = {"rows": rows, "updated": now}
                self.save_config()
            else:
                self.quota_backoff = min(max(self.quota_backoff * 2, QUOTA_INTERVAL), 900)
                self.next_quota = now + max(retry_after or 0, self.quota_backoff)
            self.quota_error = err
            self.quota_loading = False
            self.update_indicator()
            self.render()
            return False

        def first_scan(self):
            now = time.time()
            self.ledger.scan()
            GLib.idle_add(self.first_scan_done, self.scanner.scan(self.ledger, now))

        def first_scan_done(self, sessions):
            self.sessions = sessions
            self.loading = False
            self.render()
            return False

        def loading_row(self, text):
            line = Gtk.Box(spacing=6)
            line.set_halign(Gtk.Align.CENTER)
            spinner = Gtk.Spinner()
            spinner.start()
            line.pack_start(spinner, False, False, 0)
            line.pack_start(self.label(text, "label", "dim", ellipsize=False), False, False, 0)
            return line

        def tick(self):
            now = time.time()
            if now >= self.next_extras:
                self.next_extras = now + 60

                def extras():
                    found = self.artifact_scanner.scan()
                    key = linear_key(self.config)
                    GLib.idle_add(self.extras_done, found, fetch_linear(key) if key else None)

                threading.Thread(target=extras, daemon=True).start()
            if now >= self.next_quota:
                self.next_quota = now + 3600
                self.quota_loading = True

                def work():
                    rows, err, retry_after = self.quotas.fetch()
                    GLib.idle_add(self.quota_done, rows, err, retry_after)

                threading.Thread(target=work, daemon=True).start()
            if now >= self.next_weather and self.mascot():
                self.adopt_disk_city()
                self.next_weather = now + 7200
                city = weather_city(self.config)
                if city:
                    threading.Thread(target=lambda: GLib.idle_add(self.weather_done, city, fetch_weather(city)), daemon=True).start()
                else:
                    self.weather = None
            if not self.loading:
                self.ledger.scan()
                self.sessions = self.scanner.scan(self.ledger, now)
            for title, text in self.scanner.prs.take_events():
                notify_send(title, text)
            self.render()
            return True

        def weather_done(self, city, weather):
            if city != weather_city(self.config):
                return False
            if weather is None:
                self.next_weather = time.time() + 300
                return False
            self.weather = {**weather, "city": city} if weather else None
            missing = None if weather else city
            if missing != self.weather_missing:
                self.weather_missing = missing
                self.rebuild_menus()
            return False

        def pick_weather_city(self):
            dialog = Gtk.Dialog(title=tr("Météo", "Weather"), transient_for=self.win)
            box = dialog.get_content_area()
            box.set_spacing(8)
            box.set_border_width(12)
            text = Gtk.Label(label=tr("La ville dont Tamia, Shuby et Telula montrent la météo (via Open-Meteo).\nLaissez vide pour ne pas l'afficher.",
                                      "The city whose weather Tamia, Shuby and Telula show (from Open-Meteo).\nLeave it empty not to show it."), xalign=0)
            box.add(text)
            entry = Gtk.Entry()
            entry.set_text(weather_city(self.config))
            entry.set_placeholder_text("Biarritz")
            entry.set_activates_default(True)
            box.add(entry)
            dialog.add_button(tr("Annuler", "Cancel"), Gtk.ResponseType.CANCEL)
            dialog.add_button("OK", Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.OK)
            dialog.show_all()
            ok = dialog.run() == Gtk.ResponseType.OK
            city = entry.get_text().strip()
            dialog.destroy()
            if ok:
                self.adopt_disk_city()
                if city:
                    self.config["weather_city"] = city
                else:
                    self.config.pop("weather_city", None)
                self.save_config()
                self.weather = None
                self.weather_missing = None
                self.next_weather = 0
                self.rebuild_menus()
            return False

        def label(self, text, *classes, ellipsize=True, xalign=0.0):
            lb = Gtk.Label(label=text, xalign=xalign)
            if ellipsize:
                lb.set_ellipsize(3)
                lb.set_max_width_chars(48)
            for c in classes:
                lb.get_style_context().add_class(c)
            return lb

        def dot(self, cls):
            return self.label("●", cls, "small", ellipsize=False)

        def render(self):
            if self.mascot():
                self.render_mascot()
                return
            self.root.get_style_context().add_class("panel")
            self.root.set_size_request(360, -1)
            now = time.time()
            start_of_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            collapsed = self.config.get("collapsed", False)
            busy = [s for s in self.sessions if s["status"] == "busy"]
            for child in self.root.get_children():
                self.root.remove(child)

            header = Gtk.Box(spacing=6)
            header.pack_start(self.dot("dot-busy" if busy else "dot-idle"), False, False, 0)
            header.pack_start(self.label("Claude", "title", ellipsize=False), False, False, 0)
            if collapsed and self.quota_rows:
                q = self.quota_rows[0]
                header.pack_start(self.label(f"{q['pct']:.0f} %", "label", "bold", ellipsize=False), False, False, 0)
                header.pack_start(self.label(f"· {len(busy)} {tr('actives', 'active')}", "label", "dim", ellipsize=False), False, False, 0)
            if collapsed:
                awake = Gtk.Button(label="☕")
                for cls in ("flat", "toggle", "warn" if self.awake_cookie is not None else "dim"):
                    awake.get_style_context().add_class(cls)
                awake.set_tooltip_text(tr("Écran maintenu allumé : cliquez pour arrêter", "Screen kept on: click to stop")
                                       if self.awake_cookie is not None else tr("Garder l'écran allumé", "Keep the screen on"))
                awake.connect("clicked", self.toggle_awake)
                header.pack_start(awake, False, False, 0)
            toggle = Gtk.Button(label="▴" if not collapsed else "▾")
            toggle.get_style_context().add_class("flat")
            toggle.get_style_context().add_class("toggle")
            toggle.set_tooltip_text(tr("Déplier", "Expand") if collapsed else tr("Réduire", "Collapse"))
            toggle.connect("clicked", self.toggle_collapsed)
            header.pack_end(toggle, False, False, 0)
            totals = "" if self.loading else (
                f"5h {fmt_tokens(self.ledger.total(now - 5 * 3600))} · {tr('jour', 'day')} {fmt_tokens(self.ledger.total(start_of_day))}")
            header.pack_end(self.label(totals, "small", "dim", ellipsize=False), False, False, 0)
            self.root.pack_start(header, False, False, 0)

            if collapsed and self.loading:
                self.root.pack_start(self.loading_row(tr("Chargement des sessions…", "Loading sessions…")), False, False, 0)
            if collapsed and self.sessions:
                for s in self.sessions[:COMPACT_SESSIONS]:
                    line = self.session_line(s, now)
                    line.get_style_context().add_class("chip")
                    if s["title"]:
                        line.set_tooltip_text(s["title"])
                    self.root.pack_start(self.session_clickable(line, s), False, False, 0)
                if len(self.sessions) > COMPACT_SESSIONS:
                    extra = len(self.sessions) - COMPACT_SESSIONS
                    more = Gtk.Button(label=f"+ {extra} session{'s' if extra > 1 else ''}")
                    more.get_style_context().add_class("pill")
                    more.set_halign(Gtk.Align.CENTER)
                    more.set_tooltip_text(tr("Déplier pour voir toutes les sessions", "Expand to see all sessions"))
                    more.connect("clicked", self.toggle_collapsed)
                    self.root.pack_start(more, False, False, 0)

            if not collapsed:
                if self.quota_error:
                    age = fmt_age(self.quota_updated, now) if self.quota_updated else ""
                    prefix = tr(f"Quota d'il y a {age}", f"Quota from {age} ago") if age else tr("Quota indisponible", "Quota unavailable")
                    self.root.pack_start(self.label(f"{prefix} · {self.quota_error}", "warn"), False, False, 0)
                for q in self.quota_rows or PLACEHOLDER_QUOTAS:
                    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                    line = Gtk.Box(spacing=6)
                    line.pack_start(self.label(quota_label(q), "label", "bold", ellipsize=False), False, False, 0)
                    if q["pct"] < 0 and self.quota_loading:
                        spinner = Gtk.Spinner()
                        spinner.start()
                        line.pack_end(spinner, False, False, 0)
                    else:
                        line.pack_end(self.label(fmt_reset(q["resets_at"], now), "small", "dim", ellipsize=False), False, False, 0)
                    pct_text = "– %" if q["pct"] < 0 else f"{q['pct']:.0f} %"
                    line.pack_end(self.label(pct_text, "label", "bold", ellipsize=False), False, False, 0)
                    bar = Gtk.ProgressBar()
                    bar.set_fraction(max(0.0, min(1.0, q["pct"] / 100)))
                    bar.get_style_context().add_class(quota_level(q["pct"]))
                    if splits_quota(q):
                        bar.connect_after("draw", draw_bar_splits)
                    box.pack_start(line, False, False, 0)
                    day = workday_section(q["resets_at"], now) if splits_quota(q) else None
                    if day is not None:
                        box.set_spacing(0)
                        line.set_margin_bottom(1)
                        marker = Gtk.DrawingArea()
                        marker.set_size_request(-1, 5)
                        marker.connect("draw", draw_day_marker, day, q["pct"])
                        box.pack_start(marker, False, False, 0)
                    box.pack_start(bar, False, False, 0)
                    self.root.pack_start(box, False, False, 0)
                awake = self.awake_cookie is not None
                pill = Gtk.Button(label="☕ " + (tr("Écran maintenu allumé", "Screen kept on") if awake else tr("Garder l'écran allumé", "Keep the screen on")))
                pill.get_style_context().add_class("pill")
                if awake:
                    pill.get_style_context().add_class("pill-on")
                pill.set_tooltip_text(tr("Ne plus empêcher la mise en veille de l'écran", "Let the screen sleep again") if awake
                                      else tr("Empêcher la mise en veille de l'écran tant que l'overlay tourne",
                                              "Keep the screen from sleeping while the overlay runs"))
                pill.connect("clicked", self.toggle_awake)
                create = Gtk.Button(label="+ " + tr("Nouvelle session", "New session"))
                create.get_style_context().add_class("pill")
                create.set_tooltip_text(tr("Ouvrir Claude Code dans un dossier", "Open Claude Code in a folder"))
                create.connect("clicked", lambda *_: self.session_dialog(None))
                actions = Gtk.Box(spacing=8, homogeneous=True)
                for button in (create, pill):
                    button.get_child().set_ellipsize(3)
                    actions.pack_start(button, True, True, 0)
                self.root.pack_start(actions, False, False, 0)
                if self.loading:
                    self.root.pack_start(self.loading_row(tr("Chargement des sessions…", "Loading sessions…")), False, False, 0)
                elif not self.sessions:
                    self.root.pack_start(self.label(tr("Aucune session Claude ouverte", "No Claude session open"), "label", "dim", xalign=0.5), False, False, 0)
                self.root.pack_start(self.session_cards(now, 8), False, False, 0)
                idle = idle_sessions(self.sessions, now)
                if idle:
                    close = Gtk.Button(label="✕ " + tr(f"Fermer les sessions inactives depuis 1 h ({len(idle)})", f"Close the sessions idle for 1 h ({len(idle)})"))
                    close.get_style_context().add_class("pill")
                    close.get_child().set_ellipsize(3)
                    close.set_tooltip_text("\n".join(f"{s['project']} — {fmt_age(s['updated'], now)}" for s in idle))
                    close.connect("clicked", lambda *_, idle=idle: self.confirm_stop_idle(idle))
                    self.root.pack_start(close, False, False, 0)

            self.root.show_all()
            self.fit_window()

        def fit_window(self):
            """Resizes the window to its content, keeping its right edge where it was (the chipmunk is narrower than the panel)."""
            width = self.win.get_size()[0]
            x, y = self.win.get_position()
            _, natural = self.win.get_preferred_size()
            self.win.resize(max(natural.width, 1), max(natural.height, 1))
            if not self.use_layer and self.win.get_visible() and natural.width != width:
                self.win.move(x + width - natural.width, y)

        def mascot_quotas(self):
            return [q for q in self.quota_rows or PLACEHOLDER_QUOTAS if q["id"] in ("five_hour", "seven_day")]

        def render_mascot(self):
            now = time.time()
            collapsed = self.config.get("collapsed", False)
            for child in self.root.get_children():
                self.root.remove(child)
            self.root.get_style_context().remove_class("panel")
            self.root.set_size_request(-1, -1)
            if not self.mascot_area:
                self.mascot_area = Gtk.DrawingArea()
                self.mascot_area.set_halign(Gtk.Align.CENTER)
                self.mascot_area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                                            | Gdk.EventMask.POINTER_MOTION_MASK)
                self.mascot_area.connect("draw", self.draw_mascot)
                self.mascot_area.connect("button-press-event", self.mascot_press)
                self.mascot_area.connect("motion-notify-event", self.mascot_motion)
                self.mascot_area.connect("button-release-event", self.mascot_release)
            side = int(math.ceil(mascot_side(len(self.mascot_quotas()))))
            self.mascot_area.set_size_request(side, side)
            self.mascot_area.set_tooltip_text(self.mascot_tooltip(now))
            self.root.pack_start(self.mascot_area, False, False, 0)

            def mascot_card():
                # As wide collapsed as expanded, so that toggling does not move it.
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                card.get_style_context().add_class("mascot-card")
                card.set_size_request(340, -1)
                card.set_halign(Gtk.Align.CENTER)
                return card

            if self.loading:
                card = mascot_card()
                card.pack_start(self.loading_row(tr("Chargement des sessions…", "Loading sessions…")), False, False, 0)
                self.root.pack_start(card, False, False, 0)
            elif self.sessions:
                card = mascot_card()
                if collapsed:
                    for s in self.sessions[:COMPACT_SESSIONS]:
                        line = self.session_line(s, now)
                        line.get_style_context().add_class("chip")
                        if s["title"]:
                            line.set_tooltip_text(s["title"])
                        card.pack_start(self.session_clickable(line, s), False, False, 0)
                else:
                    card.pack_start(self.session_cards(now, 4), False, False, 0)
                    idle = idle_sessions(self.sessions, now)
                    if idle:
                        close = Gtk.Button(label="✕ " + tr(f"Fermer les inactives depuis 1 h ({len(idle)})", f"Close idle for 1 h ({len(idle)})"))
                        close.get_style_context().add_class("pill")
                        close.get_child().set_ellipsize(3)
                        close.set_tooltip_text("\n".join(f"{s['project']} — {fmt_age(s['updated'], now)}" for s in idle))
                        close.connect("clicked", lambda *_, idle=idle: self.confirm_stop_idle(idle))
                        card.pack_start(close, False, False, 0)
                extra = len(self.sessions) - COMPACT_SESSIONS
                more = f"+ {extra} session{'s' if extra > 1 else ''}  " if collapsed and extra > 0 else ""
                toggle = Gtk.Button(label=more + ("▾" if collapsed else "▴"))
                toggle.get_style_context().add_class("flat")
                toggle.get_style_context().add_class("more")
                toggle.set_tooltip_text(tr("Déplier", "Expand") if collapsed else tr("Réduire", "Collapse"))
                toggle.connect("clicked", self.toggle_collapsed)
                card.pack_start(toggle, False, False, 0)
                self.root.pack_start(card, False, False, 0)

            self.root.show_all()
            self.fit_window()
            if not self.animating:
                self.animating = True
                GLib.timeout_add(33, self.animate)

        def animate(self):
            if not self.mascot() or not self.mascot_area:
                self.animating = False
                return False
            if self.win.get_visible():
                self.mascot_area.queue_draw()
            return True

        def draw_mascot(self, area, cr):
            t = time.monotonic()
            quotas = self.mascot_quotas()
            pose = self.blend.pose(self.mood(), t)
            side = mascot_side(len(quotas))
            window = area.get_window()
            pointer = Gdk.Display.get_default().get_default_seat().get_pointer()
            if window and pointer:
                _, mx, my, _ = window.get_device_position(pointer)
                self.blend.follow(mx - side / 2, my - side / 2, t, pose, self.display() == "shuby")
            draw_mascot_disk(cr, quotas, pose, t, self.awake_cookie is not None, self.display() == "telula",
                             self.weather if weather_city(self.config) else None, self.display() == "shuby")
            return False

        def mascot_tooltip(self, now):
            name = {"telula": "Telula", "shuby": "Shuby"}.get(self.display()) or tr("Tamia", "Chipmunk")
            lines = [name + tr(" : ", ": ") + mood_label(self.mood())]
            if self.weather_missing:
                lines.append(tr("Météo : ville introuvable (", "Weather: city not found (") + self.weather_missing + ")")
            if self.weather:
                lines.append(tr("Météo à ", "Weather in ") + self.weather["city"] + tr(" : ", ": ") + weather_label(self.weather["kind"]))
            lines += [f"{quota_label(q)}{tr(' :', ':')} {q['pct']:.0f} % {fmt_reset(q['resets_at'], now)}" for q in self.mascot_quotas() if q["pct"] >= 0]
            lines += [f"{s['project']} — {status_label(s['status'])}" + (f" — {shorten(s['title'], 50)}" if s["title"] else "")
                      for s in self.sessions[:6]]
            lines.append(tr("☕ : garder l'écran allumé", "☕: keep the screen on"))
            drag = "" if self.use_layer else tr(" · glisser pour déplacer", " · drag to move")
            shown = self.mascot_shower()
            if shown:
                lines.append(tr("Clic : afficher ", "Click: show ") + shown[0]["project"] + tr(" · clic droit : menu", " · right-click: menu") + drag)
            else:
                lines.append(tr("Clic : menu", "Click: menu") + drag)
            return "\n".join(lines)

        def mascot_press(self, _w, event):
            if event.type != Gdk.EventType.BUTTON_PRESS:
                return True
            if event.button == 3:
                self.menu.popup_at_pointer(event)
            elif event.button == 1:
                self.press = (event.x_root, event.y_root)
            return True

        def mascot_motion(self, _w, event):
            if self.press and math.hypot(event.x_root - self.press[0], event.y_root - self.press[1]) >= 3:
                self.press = None
                if not self.use_layer:
                    self.win.begin_move_drag(1, int(event.x_root), int(event.y_root), event.time)
            return True

        def mascot_release(self, _w, event):
            if event.button == 1 and self.press:
                self.press = None
                cx, cy = cup_badge(mascot_side(len(self.mascot_quotas())))
                shown = self.mascot_shower()
                if math.hypot(event.x - cx, event.y - cy) <= CUP_RADIUS:
                    self.toggle_awake()
                elif shown:
                    shown[2]()
                else:
                    self.menu.popup_at_pointer(event)
            return True

        def session_cards(self, now, spacing):
            """The detailed cards; past DETAILED_SESSIONS, a scrolled window as tall as the first ones, which
            keeps its scroll position across renders, with a thin scrollbar always shown (the "cards" style)."""
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
            cards = [self.session_clickable(self.session_card(s, now), s) for s in self.sessions]
            for c in cards:
                box.pack_start(c, False, False, 0)
            if len(cards) <= DETAILED_SESSIONS:
                return box
            box.show_all()
            first = cards[:DETAILED_SESSIONS]
            height = sum(c.get_preferred_height()[1] for c in first) + spacing * (len(first) - 1)
            scrolled = Gtk.ScrolledWindow()
            scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scrolled.set_propagate_natural_width(True)
            scrolled.set_overlay_scrolling(False)
            scrolled.get_style_context().add_class("cards")
            scrolled.set_min_content_height(height)
            scrolled.set_max_content_height(height)
            scrolled.add(box)
            adjustment = scrolled.get_vadjustment()
            adjustment.connect("value-changed", lambda a: setattr(self, "cards_scroll", a.get_value()))
            target = getattr(self, "cards_scroll", 0.0)

            def restore(a):
                if target and a.get_upper() - a.get_page_size() >= target:
                    a.set_value(target)
                    a.disconnect(handler)

            handler = adjustment.connect("changed", restore)
            return scrolled

        def session_line(self, s, now):
            status_cls = {"busy": "dot-busy", "idle": "dot-idle"}.get(s["status"], "dot-other")
            line = Gtk.Box(spacing=6)
            line.pack_start(self.dot(status_cls), False, False, 0)
            line.pack_start(self.label(s["project"], "label", "bold", ellipsize=False), False, False, 0)
            line.pack_start(self.label(status_label(s["status"]), "small", status_cls, ellipsize=False), False, False, 0)
            stop = Gtk.Button(label="■")
            stop.get_style_context().add_class("flat")
            stop.get_style_context().add_class("stop")
            stop.set_valign(Gtk.Align.CENTER)
            stop.set_tooltip_text(tr("Arrêter cette session", "Stop this session"))
            stop.connect("clicked", lambda *_: self.confirm_stop(s))
            line.pack_end(stop, False, False, 0)
            line.pack_end(self.label(fmt_age(s["updated"], now), "small", "dim", ellipsize=False), False, False, 0)
            line.pack_end(self.label(fmt_tokens(s["tokens5h"]), "small", "dim", ellipsize=False), False, False, 0)
            if s["context"]:
                line.pack_end(self.context_ring(s["context"], s["context_limit"]), False, False, 0)
            return line

        def context_ring(self, tokens, limit):
            """How full the context is, as a ring that fills clockwise from the top; the token count when the
            compaction threshold of the model is not known (or pycairo is missing)."""
            hint = (context_label(tokens, limit) + " — " if limit else "") + context_help(tokens, limit)
            if not limit or not has_pycairo():
                ctx = self.label(context_label(tokens, limit), "small", "dim", ellipsize=False)
                ctx.set_tooltip_text(hint)
                return ctx
            frac = min(1.0, tokens / limit)
            rgb = ((1, 1, 1), (1, 0.62, 0.04), (1, 0.27, 0.23))[context_level(tokens, limit)]
            area = Gtk.DrawingArea()
            area.set_size_request(11, 11)
            area.set_valign(Gtk.Align.CENTER)
            area.set_tooltip_text(hint)

            def draw(_w, cr):
                cr.set_line_width(1.8)
                cr.set_source_rgba(1, 1, 1, 0.18)
                cr.arc(5.5, 5.5, 4, 0, 2 * math.pi)
                cr.stroke()
                cr.set_line_cap(1)
                cr.set_source_rgba(*rgb, 0.7 if rgb == (1, 1, 1) else 1)
                cr.arc(5.5, 5.5, 4, -math.pi / 2, -math.pi / 2 + 2 * math.pi * frac)
                cr.stroke()
                return False

            area.connect("draw", draw)
            return area

        def pr_button(self, pr):
            box = Gtk.Box(spacing=4)
            box.pack_start(self.label(f"#{pr['number']}", "small", "dim", ellipsize=False), False, False, 0)
            classes = {"ok": "dot-busy", "bad": "removed", "warn": "dot-other", "merged": "merged", "dim": "dim"}
            for text, level in pr_parts(pr):
                box.pack_start(self.label(text, "small", classes[level], ellipsize=False), False, False, 0)
            button = Gtk.Button()
            button.add(box)
            button.get_style_context().add_class("pr-chip")
            button.set_valign(Gtk.Align.CENTER)
            button.set_tooltip_text(pr_help(pr))
            if pr["url"]:
                button.connect("clicked", lambda *_: subprocess.Popen(["xdg-open", pr["url"]]))
            return button

        def session_card(self, s, now):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            card.get_style_context().add_class("card")
            card.pack_start(self.session_line(s, now), False, False, 0)
            g = s["git"]
            if g:
                line = Gtk.Box(spacing=5)
                line.pack_start(self.label("⎇ " + g["branch"], "small", "dim"), False, False, 0)
                if g["files"]:
                    line.pack_start(self.label("· " + fmt_files(g["files"]), "small", "dim", ellipsize=False), False, False, 0)
                if g["added"]:
                    line.pack_start(self.label(f"+{g['added']}", "small", "dot-busy", ellipsize=False), False, False, 0)
                if g["removed"]:
                    line.pack_start(self.label(f"−{g['removed']}", "small", "removed", ellipsize=False), False, False, 0)
                if s["pr"]:
                    line.pack_start(self.pr_button(s["pr"]), False, False, 0)
                card.pack_start(line, False, False, 0)
            if s["title"]:
                card.pack_start(self.label(s["title"], "session-title"), False, False, 0)
            if s["activity"]:
                card.pack_start(self.label(s["activity"], "label", "dim"), False, False, 0)
            for a in s["agents"]:
                row = Gtk.Box(spacing=5)
                row.set_margin_start(6)
                row.pack_start(self.label("↳", "label", "dim", ellipsize=False), False, False, 0)
                col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                top = Gtk.Box(spacing=5)
                top.pack_start(self.dot("dot-agent" if a["running"] else "dot-idle"), False, False, 0)
                top.pack_start(self.label(a["label"], "label", "bold"), True, True, 0)
                top.pack_end(self.label(a["kind"], "small", "dim", ellipsize=False), False, False, 0)
                col.pack_start(top, False, False, 0)
                if a["activity"]:
                    col.pack_start(self.label(a["activity"], "small", "dim"), False, False, 0)
                row.pack_start(col, True, True, 0)
                card.pack_start(row, False, False, 0)
            return card

    Overlay()
    Gtk.main()


def adopt_old_names():
    old_config = CONFIG_FILE.parent.with_name("claude-overlay")
    old_autostart = AUTOSTART_FILE.with_name("claude-overlay.desktop")
    try:
        if old_config.is_dir() and not CONFIG_FILE.parent.exists():
            old_config.rename(CONFIG_FILE.parent)
        if old_autostart.exists():
            old_autostart.unlink()
            set_autostart(True)
    except OSError:
        pass


if __name__ == "__main__":
    adopt_old_names()
    if "--dump" in sys.argv:
        dump()
    else:
        run_gui()
