#!/usr/bin/env python3
import ctypes
import importlib.util
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_DIR = HERE.parent
WIN = sys.platform == "win32"

# The data layer (sessions, quotas, tokens, artifacts, skills, Linear, updates) is the Linux script's.
_spec = importlib.util.spec_from_file_location("work_overlay_core", REPO_DIR / "linux" / "work_overlay.py")
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)
tr = core.tr

CONFIG_FILE = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "work-overlay" / "config.json"
core.CONFIG_FILE = CONFIG_FILE
core.UPDATE_ARCHIVE = "work-overlay-windows.tar.gz"
core.UPDATE_FILES = {
    "windows/work_overlay.py": Path(__file__).resolve(),
    "windows/icon.ico": HERE / "icon.ico",
    "linux/work_overlay.py": REPO_DIR / "linux" / "work_overlay.py",
    "clean-worktrees.sh": REPO_DIR / "clean-worktrees.sh",
}

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "WorkOverlay"

BG, CARD, BORDER, TROUGH = "#18181c", "#27272b", "#3a3a40", "#3a3a3f"
FG, DIM = "#eeeeee", "#9a9aa0"
GREEN, GREY, ORANGE, BLUE, RED = "#34c759", "#8e8e93", "#ff9f0a", "#0a84ff", "#ff453a"
PURPLE = "#bf5af2"
PR_COLORS = {"ok": GREEN, "bad": RED, "warn": ORANGE, "merged": PURPLE, "dim": DIM}
COMPACT_SESSIONS = 3
AWAKE_BG = "#55391a"
ES_CONTINUOUS, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000002
LEVEL_COLORS = {"low": GREEN, "mid": ORANGE, "high": RED}


if WIN:
    import winreg
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HANDLE),
                    ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                    ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
                    ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                    ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HANDLE)]

    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.SetThreadExecutionState.restype = wintypes.DWORD
    kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadIconW.restype = wintypes.HANDLE
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    # 32-bit Windows only exports the non-Ptr names
    get_window_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    set_window_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    get_window_long.restype = ctypes.c_ssize_t
    get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
    set_window_long.restype = ctypes.c_ssize_t
    set_window_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]

    def pid_alive(pid):
        # os.kill(pid, 0) is not a liveness test on Windows: it terminates the process.
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        code = wintypes.DWORD()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259

    core.pid_alive = pid_alive

    def autostart_enabled():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.QueryValueEx(key, RUN_NAME)
            return True
        except OSError:
            return False

    def set_autostart(enabled):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                pythonw = Path(sys.executable).with_name("pythonw.exe")
                exe = pythonw if pythonw.exists() else sys.executable
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{exe}" "{Path(__file__).resolve()}"')
            else:
                try:
                    winreg.DeleteValue(key, RUN_NAME)
                except FileNotFoundError:
                    pass

    class Tray:
        MESSAGE = 0x8001

        def __init__(self, on_click, on_menu):
            self.on_click, self.on_menu = on_click, on_menu
            self.proc = WNDPROC(self.wndproc)
            self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            instance = kernel32.GetModuleHandleW(None)
            cls = WNDCLASSW()
            cls.lpfnWndProc = self.proc
            cls.hInstance = instance
            cls.lpszClassName = "WorkOverlayTray"
            if not user32.RegisterClassW(ctypes.byref(cls)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.hwnd = user32.CreateWindowExW(0, cls.lpszClassName, "Work overlay", 0, 0, 0, 0, 0, None, None, instance, None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            size = user32.GetSystemMetrics(49)
            icon = user32.LoadImageW(None, str(HERE / "icon.ico"), 1, size, size, 0x10) or user32.LoadIconW(None, 32512)
            self.data = NOTIFYICONDATAW()
            self.data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            self.data.hWnd = self.hwnd
            self.data.uID = 1
            self.data.uFlags = 0x7
            self.data.uCallbackMessage = self.MESSAGE
            self.data.hIcon = icon
            self.data.szTip = "Work overlay"
            if not shell32.Shell_NotifyIconW(0, ctypes.byref(self.data)):
                user32.DestroyWindow(self.hwnd)
                raise OSError("Shell_NotifyIcon failed")

        def wndproc(self, hwnd, msg, wparam, lparam):
            if msg == self.MESSAGE:
                if lparam & 0xFFFF == 0x0202:
                    self.on_click()
                elif lparam & 0xFFFF == 0x0205:
                    self.on_menu()
                return 0
            if msg == self.taskbar_created:
                shell32.Shell_NotifyIconW(0, ctypes.byref(self.data))
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        def set_tip(self, text):
            self.data.uFlags = 0x7
            self.data.szTip = text[:127]
            shell32.Shell_NotifyIconW(1, ctypes.byref(self.data))

        def notify(self, title, text):
            self.data.uFlags = 0x17
            self.data.szInfoTitle = title[:63]
            self.data.szInfo = text[:255]
            self.data.dwInfoFlags = 2
            shell32.Shell_NotifyIconW(1, ctypes.byref(self.data))
            self.data.uFlags = 0x7

        def foreground(self):
            # a popup menu only closes on an outside click when its thread owns the foreground window
            user32.SetForegroundWindow(self.hwnd)

        def remove(self):
            shell32.Shell_NotifyIconW(2, ctypes.byref(self.data))
            user32.DestroyWindow(self.hwnd)


def psq(s):
    return "'" + s.replace("'", "''") + "'"


# ponytail: Windows PowerShell 5.1 drops double quotes inside an argument passed to a program,
# so skill arguments containing " arrive altered; PowerShell 7.3+ passes them intact.
# prep_only: switch the branch or create the worktree, then print the folder Claude should open in.
def session_script(r, prep_only=False):
    repo, branch, worktree = r["dir"], r["branch"], r["worktree"]
    lines = [f"Set-Location -LiteralPath {psq(repo)}", "if (-not $?) { return }"]
    if branch and worktree:
        wt = psq(repo + "-worktrees\\" + branch.replace("/", "-"))
        lines += [
            f"if (-not (Test-Path -LiteralPath {wt})) {{",
            f"  git worktree add {wt} {psq(branch)} 2>$null",
            f"  if ($LASTEXITCODE -ne 0) {{ git worktree add -b {psq(branch)} {wt} }}",
            "  if ($LASTEXITCODE -ne 0) { return }",
            "}",
            f"Set-Location -LiteralPath {wt}",
            "if (-not $?) { return }",
        ]
    elif branch:
        lines += [
            f"git switch {psq(branch)} 2>$null",
            f"if ($LASTEXITCODE -ne 0) {{ git switch -c {psq(branch)} }}",
            "if ($LASTEXITCODE -ne 0) { return }",
        ]
    if prep_only:
        return "\r\n".join(lines + ["(Get-Location).Path"]) + "\r\n"
    lines.append("claude" + (" " + psq(r["prompt"]) if r["prompt"] else ""))
    if r["push"] and branch:
        lines.append(f"git push -u origin {psq(branch)}")
    return "\r\n".join(lines) + "\r\n"


def powershell():
    return shutil.which("pwsh") or "powershell"


def write_script(text):
    fd, script = tempfile.mkstemp(prefix="work-overlay-", suffix=".ps1")
    # the BOM makes Windows PowerShell 5.1 read the file as UTF-8
    with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)
    return script


def claude_cli(args):
    claude = shutil.which("claude")
    if not claude:
        return False, tr("claude introuvable dans le PATH", "claude not found on the PATH")
    try:
        r = subprocess.run([claude, *args], capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                           timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, r.stdout + r.stderr


def recent_projects():
    return [p for p in core.recent_projects() if "-worktrees\\" not in p]


def git_bash():
    # not shutil.which("bash"): on Windows that finds WSL's launcher first
    git = shutil.which("git")
    roots = list(Path(git).resolve().parents)[1:3] if git else []
    roots += [Path(os.environ[v]) / "Git" for v in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(v)]
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Git")
    for root in roots:
        bash = root / "bin" / "bash.exe"
        if bash.exists():
            return str(bash)
    return None


def quota_step(pct):
    return 95 if pct >= 95 else 80 if pct >= 80 else 0


def dump():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    core.dump()
    assert psq("a'b") == "'a''b'"
    assert quota_step(79.9) == 0 and quota_step(80) == 80 and quota_step(96) == 95
    assert session_script(core.launch_request("C:\\r", "/p:s", "b", False, True)) == (
        "Set-Location -LiteralPath 'C:\\r'\r\nif (-not $?) { return }\r\ngit switch 'b' 2>$null\r\n"
        "if ($LASTEXITCODE -ne 0) { git switch -c 'b' }\r\nif ($LASTEXITCODE -ne 0) { return }\r\n"
        "claude '/p:s'\r\ngit push -u origin 'b'\r\n")
    assert session_script(core.launch_request("C:\\r", "", "b"), prep_only=True) == (
        "Set-Location -LiteralPath 'C:\\r'\r\nif (-not $?) { return }\r\ngit switch 'b' 2>$null\r\n"
        "if ($LASTEXITCODE -ne 0) { git switch -c 'b' }\r\nif ($LASTEXITCODE -ne 0) { return }\r\n(Get-Location).Path\r\n")
    assert session_script(core.launch_request("C:\\r", "")) == "Set-Location -LiteralPath 'C:\\r'\r\nif (-not $?) { return }\r\nclaude\r\n"
    assert session_script(core.launch_request("C:\\r", "/s A-1; x", "feat/x", True, False)) == (
        "Set-Location -LiteralPath 'C:\\r'\r\nif (-not $?) { return }\r\n"
        "if (-not (Test-Path -LiteralPath 'C:\\r-worktrees\\feat-x')) {\r\n"
        "  git worktree add 'C:\\r-worktrees\\feat-x' 'feat/x' 2>$null\r\n"
        "  if ($LASTEXITCODE -ne 0) { git worktree add -b 'feat/x' 'C:\\r-worktrees\\feat-x' }\r\n"
        "  if ($LASTEXITCODE -ne 0) { return }\r\n}\r\n"
        "Set-Location -LiteralPath 'C:\\r-worktrees\\feat-x'\r\nif (-not $?) { return }\r\nclaude '/s A-1; x'\r\n")
    if WIN:
        assert pid_alive(os.getpid())
        print("autostart:", autostart_enabled(), "· git bash:", git_bash())


def run_gui(smoke=False):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter import font as tkfont

    if WIN:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass

    class Overlay:
        def __init__(self):
            self.config = self.load_config()
            self.targets = core.available_targets() if WIN else ["terminal"]
            core.set_language(self.config.get("language"))
            self.ledger = core.Ledger()
            self.scanner = core.SessionScanner()
            self.quotas = core.QuotaFetcher()
            self.quota_rows = []
            self.quota_error = None
            self.quota_updated = None
            self.quota_steps = None
            self.updating = False
            self.refreshing_plugins = False
            self.next_quota = 0
            self.quota_backoff = 0
            cached = self.config.get("quota_cache") or {}
            if cached.get("updated") and time.time() - cached["updated"] < 6 * 3600:
                self.quota_rows = cached.get("rows") or []
                self.quota_updated = cached["updated"]
                self.next_quota = cached["updated"] + core.QUOTA_INTERVAL
            self.sessions = []
            self.loading = True
            self.quota_loading = False
            self.artifact_scanner = core.ArtifactScanner()
            self.artifacts = []
            self.linear = None
            self.next_extras = 0
            self.extras_state = None
            self.inbox = queue.Queue()
            self.dragging = None
            self.body = None
            self.awake = False

            self.root = tk.Tk()
            self.root.title("Work overlay")
            self.root.overrideredirect(True)
            self.root.attributes("-topmost", True)
            self.root.attributes("-alpha", 0.94)
            self.root.configure(bg=BORDER)
            self.scale = self.root.winfo_fpixels("1i") / 96 if WIN else 1
            family = "Segoe UI" if WIN else tkfont.nametofont("TkDefaultFont").actual("family")
            self.fonts = {
                "title": tkfont.Font(family=family, size=10, weight="bold"),
                "label": tkfont.Font(family=family, size=9),
                "session": tkfont.Font(family=family, size=10),
                "bold": tkfont.Font(family=family, size=9, weight="bold"),
                "small": tkfont.Font(family=family, size=8),
            }
            self.width = self.px(336)

            self.tray = None
            if WIN:
                try:
                    self.tray = Tray(lambda: self.root.after(1, self.toggle_visible), lambda: self.root.after(1, self.popup_menu))
                except OSError as e:
                    print(f"tray: {e}", file=sys.stderr)
            self.autostart = tk.BooleanVar(value=WIN and autostart_enabled())
            self.click_through = tk.BooleanVar(value=bool(self.tray and self.config.get("click_through")))
            self.language = tk.StringVar(value=self.config.get("language") or "")
            self.menu = None
            self.build_menu()

            x, y = self.config.get("x"), self.config.get("y")
            if not self.on_screen(x, y):
                x, y = self.root.winfo_screenwidth() - self.px(380), self.px(20)
            self.root.geometry(f"+{int(x)}+{int(y)}")
            self.root.bind("<ButtonPress-1>", self.on_press)
            self.root.bind("<B1-Motion>", self.on_drag)
            self.root.bind("<ButtonRelease-1>", self.on_release)
            self.root.bind("<Button-3>", lambda e: self.popup_menu())

            if self.tray and self.config.get("hidden"):
                self.root.withdraw()
            self.root.update_idletasks()
            self.style_window()
            self.in_thread(self.first_scan, self.first_scan_done)
            self.tick()
            self.pump()
            self.spin()
            self.update_from_github(silent=True)
            if smoke:
                self.root.after(3000, self.quit)

        def px(self, n):
            return int(round(n * self.scale))

        def load_config(self):
            try:
                return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}

        def save_config(self):
            try:
                CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
                CONFIG_FILE.write_text(json.dumps(self.config), encoding="utf-8")
            except OSError:
                pass

        def on_screen(self, x, y):
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                return False
            if not WIN:
                return True
            left, top, width, height = (user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
            return left <= x <= left + width - 60 and top <= y <= top + height - 40

        def hwnd(self):
            return int(self.root.wm_frame(), 16)

        def style_window(self):
            if not WIN:
                return
            try:
                dwm = ctypes.WinDLL("dwmapi")
                dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
                dwm.DwmSetWindowAttribute(self.hwnd(), 33, ctypes.byref(ctypes.c_int(2)), 4)
            except (OSError, AttributeError, ValueError):
                pass
            self.apply_click_through()

        def apply_click_through(self):
            if not WIN:
                return
            try:
                hwnd = self.hwnd()
                style = get_window_long(hwnd, -20)
                set_window_long(hwnd, -20, style | 0x80020 if self.click_through.get() else style & ~0x20)
            except (OSError, ValueError) as e:
                print(f"click-through: {e}", file=sys.stderr)

        def toggle_click_through(self):
            self.config["click_through"] = self.click_through.get()
            self.save_config()
            self.apply_click_through()

        def on_press(self, event):
            self.dragging = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

        def on_drag(self, event):
            if self.dragging:
                self.root.geometry(f"+{event.x_root - self.dragging[0]}+{event.y_root - self.dragging[1]}")

        def on_release(self, _event):
            if not self.dragging:
                return
            self.dragging = None
            x, y = self.root.winfo_x(), self.root.winfo_y()
            if (self.config.get("x"), self.config.get("y")) != (x, y):
                self.config["x"], self.config["y"] = x, y
                self.save_config()

        def build_menu(self):
            if self.menu:
                self.menu.destroy()
            self.menu = tk.Menu(self.root, tearoff=0)
            self.arts_menu = tk.Menu(self.menu, tearoff=0)
            self.skills_menu = tk.Menu(self.menu, tearoff=0)
            languages = tk.Menu(self.menu, tearoff=0)
            for label, code in ((tr("Automatique (système)", "Automatic (system)"), ""), ("Français", "fr"), ("English", "en")):
                # later, as the handler replaces this menu
                languages.add_radiobutton(label=label, variable=self.language, value=code,
                                          command=lambda: self.root.after(1, self.pick_language))
            if self.tray:
                self.menu.add_command(label=tr("Afficher / masquer", "Show / hide"), command=self.toggle_visible)
                self.menu.add_checkbutton(label=tr("Clics à travers", "Click-through"), variable=self.click_through, command=self.toggle_click_through)
            self.menu.add_command(label=tr("Réduire / déplier", "Collapse / expand"), command=self.toggle_collapsed)
            self.menu.add_command(label=tr("Rafraîchir les quotas", "Refresh quotas"), command=self.refresh_quota)
            self.menu.add_command(label=tr("Vérifier les mises à jour", "Check for updates"), command=self.update_from_github)
            if WIN:
                self.menu.add_checkbutton(label=tr("Lancer au démarrage", "Launch at startup"), variable=self.autostart, command=self.toggle_autostart)
            self.menu.add_cascade(label=tr("Langue", "Language"), menu=languages)
            targets = tk.Menu(self.menu, tearoff=0)
            self.target_var = tk.StringVar(value=self.launch_target())
            for target in self.targets:
                targets.add_radiobutton(label=core.launch_target_label(target), variable=self.target_var, value=target, command=self.pick_launch_target)
            self.menu.add_cascade(label=tr("Ouvrir les sessions dans", "Open sessions in"), menu=targets)
            folders = tk.Menu(self.menu, tearoff=0)
            folder = self.config.get("default_folder")
            self.folder_var = tk.StringVar(value=folder or "")
            folders.add_radiobutton(label=tr("Le dernier utilisé", "The last one used"), variable=self.folder_var, value="", command=self.clear_default_folder)
            if folder:
                folders.add_radiobutton(label=folder, variable=self.folder_var, value=folder, state="disabled")
            folders.add_command(label=tr("Choisir un dossier…", "Choose a folder…"), command=self.choose_default_folder)
            self.menu.add_cascade(label=tr("Dossier par défaut", "Default folder"), menu=folders)
            self.menu.add_separator()
            self.menu.add_command(label=tr("Nouvelle session…", "New session…"), command=lambda: self.session_dialog(None))
            self.menu.add_cascade(label=tr("Derniers artifacts", "Latest artifacts"), menu=self.arts_menu)
            self.menu.add_cascade(label=tr("Lancer un skill", "Run a skill"), menu=self.skills_menu)
            self.menu.add_command(label=tr("Mettre à jour marketplaces et skills", "Update marketplaces and skills"), command=self.update_plugins)
            self.menu.add_command(label=tr("Nettoyer les worktrees…", "Clean up worktrees…"), command=self.clean_worktrees)
            self.menu.add_separator()
            self.menu.add_command(label=tr("Quitter", "Quit"), command=self.quit)

        def launch_target(self):
            return core.pick_target(self.config.get("launch_target"), available=self.targets)

        def clear_default_folder(self):
            self.config.pop("default_folder", None)
            self.save_config()
            self.root.after(1, self.rebuild_menu)

        def choose_default_folder(self):
            path = filedialog.askdirectory(parent=self.root, title=tr("Dossier par défaut", "Default folder"))
            if path:
                self.config["default_folder"] = os.path.normpath(path)
                self.save_config()
                self.rebuild_menu()

        def rebuild_menu(self):
            self.build_menu()
            self.extras_state = None
            self.fill_extras()

        def pick_launch_target(self):
            self.config["launch_target"] = self.target_var.get()
            self.save_config()

        def pick_language(self):
            code = self.language.get()
            if code:
                self.config["language"] = code
            else:
                self.config.pop("language", None)
            self.save_config()
            core.set_language(code)
            self.build_menu()
            self.extras_state = None
            self.fill_extras()
            self.update_tray()
            self.tick(reschedule=False)

        def popup_menu(self):
            if self.tray:
                self.tray.foreground()
            x, y = self.root.winfo_pointerxy()
            try:
                self.menu.tk_popup(x, y)
            finally:
                self.menu.grab_release()

        def fill_extras(self):
            now = time.time()
            arts = [(f"{core.shorten(a['title'], 60)}  ·  {core.fmt_age(a['date'], now)}", a["url"]) for a in self.artifacts]
            skills = core.list_skills()
            if (arts, skills) == self.extras_state:
                return
            self.extras_state = (arts, skills)
            self.arts_menu.delete(0, "end")
            self.skills_menu.delete(0, "end")
            for child in self.skills_menu.winfo_children():
                child.destroy()
            for label, url in arts:
                self.arts_menu.add_command(label=self.clean(label), command=lambda url=url: webbrowser.open(url))
            if not arts:
                self.arts_menu.add_command(label=tr("Aucun artifact sur 30 jours", "No artifact in the last 30 days"), state="disabled")
            for plugin, names in skills:
                sub = tk.Menu(self.skills_menu, tearoff=0)
                for name in names:
                    sub.add_command(label=name, command=lambda skill=f"{plugin}:{name}": self.session_dialog(skill))
                self.skills_menu.add_cascade(label=plugin, menu=sub)

        # A skill, or a new session when skill is None: then the text field holds an optional prompt.
        def session_dialog(self, skill):
            repos = core.order_folders(recent_projects(), self.config.get("default_folder"), self.config.get("skill_repo"))
            issues = self.linear or []
            dialog = tk.Toplevel(self.root)
            dialog.title(f"/{skill}" if skill else tr("Nouvelle session", "New session"))
            dialog.attributes("-topmost", True)
            dialog.resizable(False, False)
            box = ttk.Frame(dialog, padding=12)
            box.pack(fill="both", expand=True)

            def field(title, widget):
                ttk.Label(box, text=title).pack(anchor="w")
                widget.pack(fill="x", pady=(2, 8))
                return widget

            repo = field(tr("Dépôt", "Repository"), ttk.Combobox(box, values=repos + [tr("Autre dossier…", "Other folder…")], state="readonly", width=64))
            repo.current(0)
            first = tr("Linear indisponible (linear_api_key dans config.json)", "Linear unavailable (linear_api_key in config.json)") if self.linear is None and skill else tr("Aucune tâche Linear", "No Linear issue")
            linear = field(tr("Tâche Linear", "Linear issue"), ttk.Combobox(
                box, values=[first] + [f"{i['id']} — {core.shorten(i['title'], 50)}" for i in issues], state="readonly"))
            linear.current(0)
            if self.linear is None and not skill:
                linear.configure(state="disabled")
            args = field(tr("Arguments (optionnel)", "Arguments (optional)") if skill else tr("Prompt (optionnel)", "Prompt (optional)"), ttk.Entry(box))
            branch = field(tr("Branche (vide = branche courante)", "Branch (empty = current branch)"), ttk.Entry(box))

            def linear_picked(_event):
                if linear.current() > 0:
                    branch.delete(0, "end")
                    branch.insert(0, issues[linear.current() - 1]["branch"])

            linear.bind("<<ComboboxSelected>>", linear_picked)
            worktree, push = tk.BooleanVar(value=True), tk.BooleanVar(value=False)
            ttk.Checkbutton(box, text=tr("Worktree séparé pour la branche (dossier <repo>-worktrees)", "Separate worktree for the branch (<repo>-worktrees folder)"), variable=worktree).pack(anchor="w")
            ttk.Checkbutton(box, text=tr("Pousser la branche quand Claude se termine (terminal, herdr)", "Push the branch when Claude finishes (terminal, herdr)"), variable=push).pack(anchor="w")
            target = field(tr("Ouvrir dans", "Open in"), ttk.Combobox(box, values=[core.launch_target_label(t) for t in self.targets], state="readonly"))
            target.current(self.targets.index(self.launch_target()))
            answer = {}

            def launch():
                picked = linear.current() - 1
                text = args.get().strip()
                all_args = " ".join(x for x in ([issues[picked]["id"]] if picked >= 0 else []) + [text] if x)
                answer.update(
                    path=repo.get() if repo.current() < len(repos) else None,
                    prompt=f"/{skill} {all_args}".strip() if skill else text,
                    branch=branch.get().strip(),
                    target=self.targets[max(0, target.current())])
                dialog.destroy()

            buttons = ttk.Frame(box)
            buttons.pack(fill="x", pady=(12, 0))
            ttk.Button(buttons, text=tr("Lancer", "Run"), command=launch).pack(side="right")
            ttk.Button(buttons, text=tr("Annuler", "Cancel"), command=dialog.destroy).pack(side="right", padx=(0, 8))
            dialog.bind("<Return>", lambda _e: launch())
            dialog.bind("<Escape>", lambda _e: dialog.destroy())
            dialog.update_idletasks()
            dialog.geometry(f"+{(dialog.winfo_screenwidth() - dialog.winfo_width()) // 2}+{(dialog.winfo_screenheight() - dialog.winfo_height()) // 3}")
            dialog.focus_force()
            dialog.grab_set()
            dialog.wait_window()
            if not answer:
                return
            path, b = answer["path"], answer["branch"]
            if path is None:
                path = filedialog.askdirectory(parent=self.root, title=tr("Dossier du dépôt", "Repository folder"))
                if not path:
                    return
                path = os.path.normpath(path)
            if b and not core.valid_branch(b):
                messagebox.showerror(tr("Nom de branche invalide", "Invalid branch name"), b, parent=self.root)
                return
            self.config["skill_repo"] = path
            self.save_config()
            self.launch([core.launch_request(path, answer["prompt"], b, worktree.get(), push.get())], answer["target"])

        def launch(self, requests, target):
            if not WIN:
                messagebox.showerror(tr("Indisponible", "Unavailable"),
                                     tr("Le lancement d'une session n'existe que sous Windows.", "Starting a session only exists on Windows."), parent=self.root)
                return
            if target == "terminal":
                for r in requests:
                    self.run_in_terminal(session_script(r))
                return
            hidden = {"capture_output": True, "text": True, "creationflags": subprocess.CREATE_NO_WINDOW}

            def work():
                for i, r in enumerate(requests):
                    try:
                        if target == "herdr":
                            created = subprocess.run(["herdr", "workspace", "create", "--cwd", r["dir"], "--label", os.path.basename(r["dir"]), "--focus"], **hidden)
                            pane = core.herdr_pane_id(created.stdout)
                            if not pane:
                                return ("herdr", created.stderr or created.stdout)
                            script = write_script(session_script(r))
                            ran = subprocess.run(["herdr", "pane", "run", pane, f'"{powershell()}" -ExecutionPolicy Bypass -File "{script}"'], **hidden)
                            if ran.returncode:
                                return ("herdr", ran.stderr or ran.stdout)
                            continue
                        directory = r["dir"]
                        if r["branch"]:
                            prep = subprocess.run([powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", write_script(session_script(r, prep_only=True))], **hidden)
                            directory = core.last_dir(prep.stdout)
                            if not directory:
                                return (tr("Lancement impossible", "Could not launch"), prep.stderr or prep.stdout)
                        if target == "vscode":
                            code = shutil.which("code")
                            if not code:
                                return (tr("VS Code introuvable", "VS Code not found"), tr("La commande code n'est pas dans le PATH.", "The code command is not on the PATH."))
                            subprocess.Popen([code, directory], creationflags=subprocess.CREATE_NO_WINDOW)
                            # ponytail: the extension's link goes to the frontmost VS Code window, so the folder's window gets a head start
                            time.sleep(1.5)
                            os.startfile(core.vscode_url(r["prompt"]))
                        else:
                            os.startfile(core.desktop_url(directory, r["prompt"]))
                        if i < len(requests) - 1:
                            time.sleep(2.5)
                    except OSError as e:
                        return (target, str(e))
                return (None, "")

            def done(title, error):
                if title:
                    messagebox.showerror(title, core.shorten(error, 300) or tr("introuvable", "not found"), parent=self.root)

            self.in_thread(work, done)

        def run_in_terminal(self, text):
            if not WIN:
                messagebox.showerror(tr("Indisponible", "Unavailable"),
                                     tr("Le lancement dans un terminal n'existe que sous Windows.", "Running in a terminal only exists on Windows."), parent=self.root)
                return
            subprocess.Popen([powershell(), "-NoExit", "-ExecutionPolicy", "Bypass", "-File", write_script(text)],
                             creationflags=subprocess.CREATE_NEW_CONSOLE)

        def clean_worktrees(self):
            bash = git_bash() if WIN else None
            if not bash:
                messagebox.showerror(tr("Git Bash introuvable", "Git Bash not found"),
                                     tr("Le nettoyage des worktrees utilise bash, fourni par Git for Windows.",
                                        "Cleaning up worktrees uses bash, which comes with Git for Windows."), parent=self.root)
                return
            repos = sorted(set(recent_projects() + [r for r in [self.config.get("skill_repo")] if r]))
            paths = [Path(p).as_posix() for p in [REPO_DIR / "clean-worktrees.sh", *repos]]
            subprocess.Popen([bash, "-c", 'bash "$@"; read -r -p "$0"', tr("Entrée pour fermer ", "Press Enter to close "), *paths],
                             creationflags=subprocess.CREATE_NEW_CONSOLE)

        def toggle_visible(self):
            if self.root.state() == "withdrawn":
                self.root.deiconify()
                self.root.attributes("-topmost", True)
                self.render()
            else:
                self.root.withdraw()
            self.config["hidden"] = self.root.state() == "withdrawn"
            self.save_config()

        def toggle_autostart(self):
            try:
                set_autostart(self.autostart.get())
            except OSError as e:
                messagebox.showerror(tr("Lancer au démarrage", "Launch at startup"), str(e), parent=self.root)
            self.autostart.set(autostart_enabled())

        def toggle_collapsed(self):
            self.config["collapsed"] = not self.config.get("collapsed", False)
            self.save_config()
            self.render()

        def toggle_awake(self):
            # The state belongs to this thread (the Tk main loop) and ends with the process.
            self.awake = not self.awake
            if WIN:
                kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_DISPLAY_REQUIRED if self.awake else 0))
            self.render()

        def confirm_stop(self, s):
            if not messagebox.askokcancel(
                    tr(f"Arrêter la session {s['project']} ?", f"Stop the {s['project']} session?"),
                    tr(f"Le processus Claude Code (pid {s['pid']}) et ses agents seront arrêtés.", f"The Claude Code process (pid {s['pid']}) and its agents will be stopped."),
                    icon="warning", parent=self.root):
                return
            try:
                self.stop_process(s["pid"])
            except OSError as e:
                messagebox.showerror(tr("Impossible d'arrêter la session", "Could not stop the session"), str(e), parent=self.root)
            self.tick(reschedule=False)

        def stop_process(self, pid):
            if WIN:
                # Windows has no SIGTERM: this ends the process tree at once, without a clean shutdown
                done = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True,
                                      errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
                if done.returncode != 0:
                    raise OSError(done.stderr.strip() or done.stdout.strip() or f"taskkill: code {done.returncode}")
            else:
                os.kill(pid, signal.SIGTERM)

        def confirm_stop_idle(self, sessions):
            now = time.time()
            lines = "\n".join(f"• {s['project']}" + (f" — {core.shorten(s['title'], 50)}" if s["title"] else "") + f" ({core.fmt_age(s['updated'], now)})" for s in sessions)
            if not messagebox.askokcancel(
                    tr(f"Fermer {len(sessions)} session(s) inactive(s) ?", f"Close {len(sessions)} idle session(s)?"),
                    lines + "\n\n" + tr("Leurs processus Claude Code et leurs agents seront arrêtés.", "Their Claude Code processes and agents will be stopped."),
                    icon="warning", parent=self.root):
                return
            failed = []
            for s in sessions:
                try:
                    self.stop_process(s["pid"])
                except OSError:
                    failed.append(s["project"])
            if failed:
                messagebox.showerror(tr("Impossible d'arrêter certaines sessions", "Could not stop some sessions"), ", ".join(failed), parent=self.root)
            self.tick(reschedule=False)

        def in_thread(self, work, done):
            threading.Thread(target=lambda: self.inbox.put((done, work())), daemon=True).start()

        def pump(self):
            while True:
                try:
                    done, result = self.inbox.get_nowait()
                except queue.Empty:
                    break
                done(*result)
            self.root.after(200, self.pump)

        def update_plugins(self):
            if self.refreshing_plugins:
                return
            self.refreshing_plugins = True
            self.in_thread(lambda: core.refresh_plugins(claude_cli), self.plugins_updated)

        def plugins_updated(self, ok, text):
            self.refreshing_plugins = False
            title = tr("Marketplaces et skills", "Marketplaces and skills")
            (messagebox.showinfo if ok else messagebox.showerror)(title, text, parent=self.root)

        def update_from_github(self, silent=False):
            if self.updating or (silent and core.VERSION == "dev"):
                return
            self.updating = True
            self.in_thread(core.latest_release, lambda release, error: self.update_checked(release, error, silent))

        def update_checked(self, release, error, silent):
            self.updating = False
            if release is None:
                if not silent:
                    messagebox.showerror(tr("Échec de la mise à jour", "Update failed"), error, parent=self.root)
                return
            if not core.is_newer(release["version"], core.VERSION):
                if not silent:
                    messagebox.showinfo(tr("Déjà à jour", "Already up to date"), f"Version {core.VERSION}.", parent=self.root)
                return
            if not messagebox.askokcancel(
                    tr(f"Version {release['version']} disponible", f"Version {release['version']} available"),
                    tr(f"Version actuelle : {core.VERSION}", f"Current version: {core.VERSION}") + f"\n\n{release['notes'][:1500]}\n\n"
                    + tr("L'overlay sera téléchargé, vérifié puis relancé.", "The overlay will be downloaded, verified, then relaunched."),
                    parent=self.root):
                return
            self.updating = True
            self.in_thread(lambda: (core.install_release(release),), self.update_installed)

        def update_installed(self, error):
            self.updating = False
            if error:
                messagebox.showerror(tr("Échec de la mise à jour", "Update failed"), error, parent=self.root)
                return
            subprocess.Popen([sys.executable, *sys.argv])
            self.quit()

        def quit(self):
            if self.tray:
                self.tray.remove()
            self.root.destroy()

        def refresh_quota(self):
            self.next_quota = 0
            self.tick(reschedule=False)

        def quota_done(self, rows, err, retry_after):
            now = time.time()
            if rows is not None:
                self.quota_rows = rows
                self.quota_updated = now
                self.quota_backoff = 0
                self.next_quota = now + core.QUOTA_INTERVAL
                self.config["quota_cache"] = {"rows": rows, "updated": now}
                self.save_config()
                self.notify_quotas(rows, now)
            else:
                self.quota_backoff = min(max(self.quota_backoff * 2, core.QUOTA_INTERVAL), 900)
                self.next_quota = now + max(retry_after or 0, self.quota_backoff)
            self.quota_error = err
            self.quota_loading = False
            self.update_tray()
            self.render()

        def first_scan(self):
            now = time.time()
            self.ledger.scan()
            return (self.scanner.scan(self.ledger, now),)

        def first_scan_done(self, sessions):
            self.sessions = sessions
            self.loading = False
            self.render()

        def spin(self):
            if self.loading or (self.quota_loading and not self.quota_rows):
                self.render()
                self.root.after(350, self.spin)

        def loading_text(self, text):
            return text + "." * (int(time.time() / 0.35) % 3 + 1)

        def notify_quotas(self, rows, now):
            steps = {q["id"]: quota_step(q["pct"]) for q in rows}
            if self.tray and self.quota_steps is not None:
                for q in rows:
                    if steps[q["id"]] > self.quota_steps.get(q["id"], 0):
                        label = core.quota_label(q)
                        self.tray.notify(tr(f"Quota Claude : {label}", f"Claude quota: {label}"),
                                         f"{q['pct']:.0f} % {tr('utilisés', 'used')} {core.fmt_reset(q['resets_at'], now)}")
            self.quota_steps = steps

        def update_tray(self):
            if not self.tray:
                return
            now = time.time()
            lines = [f"{core.quota_label(q)}{tr(' :', ':')} {q['pct']:.0f} % {core.fmt_reset(q['resets_at'], now)}" for q in self.quota_rows]
            self.tray.set_tip("\n".join(lines) or "Work overlay")

        def extras_done(self, artifacts, issues):
            self.artifacts = artifacts
            self.linear = issues
            self.fill_extras()

        def tick(self, reschedule=True):
            now = time.time()
            if now >= self.next_extras:
                self.next_extras = now + 60

                def extras():
                    key = core.linear_key(self.config)
                    return self.artifact_scanner.scan(), core.fetch_linear(key) if key else None

                self.in_thread(extras, self.extras_done)
            if now >= self.next_quota:
                self.next_quota = now + 3600
                self.quota_loading = True
                self.in_thread(self.quotas.fetch, self.quota_done)
            if not self.loading:
                self.ledger.scan()
                self.sessions = self.scanner.scan(self.ledger, now)
            for title, text in self.scanner.prs.take_events():
                if self.tray:
                    self.tray.notify(title, text)
            self.render()
            if reschedule:
                self.root.after(1500, self.tick)

        def clean(self, text):
            # Tk before 8.6 rejects characters outside the BMP (emoji)
            return text if tk.TkVersion >= 8.6 else "".join(c for c in text if ord(c) <= 0xFFFF)

        def label(self, parent, text, font="label", fg=FG, width=None):
            f = self.fonts[font]
            text = self.clean(text)
            if width and f.measure(text) > width:
                while text and f.measure(text + "…") > width:
                    text = text[:-1]
                text += "…"
            return tk.Label(parent, text=text, font=f, fg=fg, bg=parent["bg"], bd=0, padx=0, pady=0, anchor="w")

        def button(self, parent, text, command, font="label", width=None):
            b = self.label(parent, text, font, width=width)
            b.configure(cursor="hand2", padx=self.px(4))

            def press(_event):
                command()
                return "break"

            b.bind("<ButtonPress-1>", press)
            return b

        def toggle_button(self, parent, collapsed):
            b = self.button(parent, "▾" if collapsed else "▴", self.toggle_collapsed)
            b.configure(font=self.fonts["title"], padx=self.px(9), pady=self.px(2))
            return b

        def row(self, parent, left=(), right=()):
            line = tk.Frame(parent, bg=parent["bg"])
            for make in left:
                make(line).pack(side="left", padx=(0, self.px(6)))
            for make in right:
                make(line).pack(side="right", padx=(self.px(6), 0))
            line.pack(fill="x")
            return line

        def render(self):
            if self.dragging or self.root.state() == "withdrawn":
                return
            now = time.time()
            start_of_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            collapsed = self.config.get("collapsed", False)
            busy = [s for s in self.sessions if s["status"] == "busy"]
            L = self.label
            body = tk.Frame(self.root, bg=BG, padx=self.px(12), pady=self.px(12))
            tk.Frame(body, bg=BG, width=self.width, height=1).pack()

            left = [lambda p: L(p, "●", "small", GREEN if busy else GREY), lambda p: L(p, "Claude", "title")]
            if collapsed and self.quota_rows:
                left.append(lambda p: L(p, f"{self.quota_rows[0]['pct']:.0f} %", "bold"))
                left.append(lambda p: L(p, f"· {len(busy)} {tr('actives', 'active')}", "label", DIM))
            if collapsed and self.awake:
                left.append(lambda p: L(p, "☕", "label", ORANGE))
            totals = "" if self.loading else (
                f"5h {core.fmt_tokens(self.ledger.total(now - 5 * 3600))} · {tr('jour', 'day')} {core.fmt_tokens(self.ledger.total(start_of_day))}")
            self.row(body, left, [
                lambda p: self.toggle_button(p, collapsed),
                lambda p: self.button(p, "⋯", self.popup_menu),
                lambda p: L(p, totals, "small", DIM),
            ])

            if collapsed and self.loading:
                L(body, self.loading_text(tr("Chargement des sessions", "Loading sessions")), "label", DIM).pack(pady=(self.px(6), 0))
            if collapsed and self.sessions:
                for s in self.sessions[:COMPACT_SESSIONS]:
                    line = tk.Frame(body, bg=CARD, padx=self.px(8), pady=self.px(4))
                    self.session_line(line, s, now)
                    line.pack(fill="x", pady=(self.px(6), 0))
                if len(self.sessions) > COMPACT_SESSIONS:
                    extra = len(self.sessions) - COMPACT_SESSIONS
                    more = self.button(body, f"+ {extra} session{'s' if extra > 1 else ''}", self.toggle_collapsed)
                    more.configure(bg=CARD, fg=DIM, padx=self.px(8), pady=self.px(3))
                    more.pack(pady=(self.px(6), 0))

            if not collapsed:
                if self.quota_error:
                    age = core.fmt_age(self.quota_updated, now) if self.quota_updated else ""
                    prefix = tr(f"Quota d'il y a {age}", f"Quota from {age} ago") if age else tr("Quota indisponible", "Quota unavailable")
                    L(body, f"{prefix} · {self.quota_error}", "small", ORANGE, self.width).pack(fill="x", pady=(self.px(6), 0))
                for q in self.quota_rows or core.PLACEHOLDER_QUOTAS:
                    box = tk.Frame(body, bg=BG)
                    pct_text = "– %" if q["pct"] < 0 else f"{q['pct']:.0f} %"
                    reset_text = self.loading_text(tr("Chargement", "Loading")) if q["pct"] < 0 and self.quota_loading else core.fmt_reset(q["resets_at"], now)
                    self.row(box, [lambda p: L(p, core.quota_label(q), "bold")], [
                        lambda p: L(p, reset_text, "small", DIM),
                        lambda p: L(p, pct_text, "bold"),
                    ])
                    trough = tk.Frame(box, bg=TROUGH, height=self.px(5))
                    trough.pack(fill="x", pady=(self.px(3), 0))
                    fraction = max(0.0, min(1.0, q["pct"] / 100))
                    if fraction:
                        tk.Frame(trough, bg=LEVEL_COLORS[core.quota_level(q["pct"])]).place(relwidth=fraction, relheight=1)
                    box.pack(fill="x", pady=(self.px(8), 0))
                actions = tk.Frame(body, bg=BG)
                actions.pack(fill="x", pady=(self.px(8), 0))
                actions.columnconfigure((0, 1), weight=1, uniform="actions")
                half = (self.width - self.px(8)) // 2 - 2 * self.px(10)
                create = self.button(actions, "+ " + tr("Nouvelle session", "New session"), lambda: self.session_dialog(None), "bold", half)
                create.configure(bg=CARD, fg=FG, padx=self.px(10), pady=self.px(5), anchor="center")
                create.grid(row=0, column=0, sticky="ew", padx=(0, self.px(4)))
                pill = self.button(actions, "☕ " + (tr("Écran maintenu allumé", "Screen kept on") if self.awake else tr("Garder l'écran allumé", "Keep the screen on")),
                                   self.toggle_awake, "bold", half)
                pill.configure(bg=AWAKE_BG if self.awake else CARD, fg=ORANGE if self.awake else FG, padx=self.px(10), pady=self.px(5), anchor="center")
                pill.grid(row=0, column=1, sticky="ew", padx=(self.px(4), 0))
                if self.loading:
                    L(body, self.loading_text(tr("Chargement des sessions", "Loading sessions")), "label", DIM).pack(pady=(self.px(8), 0))
                elif not self.sessions:
                    L(body, tr("Aucune session Claude ouverte", "No Claude session open"), "label", DIM).pack(pady=(self.px(8), 0))
                for s in self.sessions:
                    self.session_card(body, s, now).pack(fill="x", pady=(self.px(8), 0))
                idle = core.idle_sessions(self.sessions, now)
                if idle:
                    close = self.button(body, "✕ " + tr(f"Fermer les sessions inactives depuis 1 h ({len(idle)})", f"Close the sessions idle for 1 h ({len(idle)})"),
                                        lambda: self.confirm_stop_idle(idle), "bold", self.width - 2 * self.px(10))
                    close.configure(bg=CARD, fg=FG, padx=self.px(10), pady=self.px(5), anchor="center")
                    close.pack(fill="x", pady=(self.px(8), 0))

            body.pack(padx=1, pady=1)
            if self.body:
                self.body.destroy()
            self.body = body

        def session_line(self, parent, s, now):
            L = self.label
            color = {"busy": GREEN, "idle": GREY}.get(s["status"], ORANGE)
            return self.row(parent, [
                lambda p: L(p, "●", "small", color),
                lambda p: L(p, s["project"], "bold", width=self.px(150)),
                lambda p: L(p, core.status_label(s["status"]), "small", color),
            ], [
                lambda p: self.button(p, "■", lambda: self.confirm_stop(s)),
                lambda p: L(p, core.fmt_age(s["updated"], now), "small", DIM),
                lambda p: L(p, core.fmt_tokens(s["tokens5h"]), "small", DIM),
            ] + ([lambda p: self.context_ring(p, s["context"], s["context_limit"])] if s["context"] else []))

        def context_ring(self, parent, tokens, limit):
            if not limit:
                return self.label(parent, core.context_label(tokens, limit), "small", DIM)
            size = self.px(11)
            ring = tk.Canvas(parent, width=size, height=size, bg=parent["bg"], highlightthickness=0, bd=0)
            pad, width = self.px(2), max(2, self.px(2))
            box = (pad, pad, size - pad, size - pad)
            ring.create_oval(*box, outline=BORDER, width=width)
            extent = -359.9 * min(1.0, tokens / limit)
            color = ("#b8b8bc", ORANGE, RED)[core.context_level(tokens, limit)]
            ring.create_arc(*box, start=90, extent=extent, style="arc", outline=color, width=width)
            return ring

        def session_card(self, parent, s, now):
            L = self.label
            card = tk.Frame(parent, bg=CARD, padx=self.px(8), pady=self.px(8))
            inner = self.width - self.px(16)
            self.session_line(card, s, now)
            g = s["git"]
            if g:
                room = inner - self.px(260 if s["pr"] else 150)
                parts = [lambda p: L(p, "⎇ " + g["branch"], "small", DIM, room)]
                if g["files"]:
                    parts.append(lambda p: L(p, "· " + core.fmt_files(g["files"]), "small", DIM))
                if g["added"]:
                    parts.append(lambda p: L(p, f"+{g['added']}", "small", GREEN))
                if g["removed"]:
                    parts.append(lambda p: L(p, f"−{g['removed']}", "small", RED))
                pr = s["pr"]
                if pr:
                    parts.append(lambda p: self.button(p, f"#{pr['number']}", lambda: webbrowser.open(pr["url"]), "small"))
                    for text, level in core.pr_parts(pr):
                        parts.append(lambda p, text=text, level=level: L(p, text, "small", PR_COLORS[level]))
                self.row(card, parts).pack_configure(pady=(self.px(3), 0))
            if s["title"]:
                L(card, s["title"], "session", FG, inner).pack(fill="x", pady=(self.px(3), 0))
            if s["activity"]:
                L(card, s["activity"], "label", DIM, inner).pack(fill="x", pady=(self.px(3), 0))
            for a in s["agents"]:
                line = tk.Frame(card, bg=CARD)
                L(line, "↳", "label", DIM).pack(side="left", anchor="n", padx=(self.px(6), self.px(5)))
                col = tk.Frame(line, bg=CARD)
                col.pack(side="left", fill="x", expand=True)
                room = inner - self.px(30)
                kind = self.fonts["small"].measure(a["kind"])
                self.row(col, [
                    lambda p: L(p, "●", "small", BLUE if a["running"] else GREY),
                    lambda p: L(p, a["label"], "bold", width=room - kind - self.px(30)),
                ], [lambda p: L(p, a["kind"], "small", DIM)])
                if a["activity"]:
                    L(col, a["activity"], "small", DIM, room).pack(fill="x")
                line.pack(fill="x", pady=(self.px(3), 0))
            return card

    overlay = Overlay()
    overlay.root.mainloop()


if __name__ == "__main__":
    if "--dump" in sys.argv:
        dump()
    else:
        run_gui(smoke="--smoke" in sys.argv)
