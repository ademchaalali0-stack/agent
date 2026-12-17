"""Tools the PC agent can use on Windows.

Each tool has a JSON schema (sent to Claude) and a Python function.
`RISK` marks tools as "read" (look only) or "write" (changes something),
which decides whether the user is asked for approval first.
"""
import base64
import io
import os
import re
import subprocess
import webbrowser
from pathlib import Path

MAX_OUTPUT = 20000

# Commands that are always refused, even in --auto mode.
BLOCKED_PATTERNS = [
    r"\bformat\s+[a-z]:",
    r"\bdiskpart\b",
    r"\bcipher\s+/w",
    r"\bbcdedit\b",
    r"\bdel\s+/[sfq]+.*\b[a-z]:\\(windows|system32)",
    r"reg(\.exe)?\s+delete\s+hk(lm|ey_local_machine)",
    r"\bclear-disk\b",
    r"\bset-executionpolicy\s+unrestricted\b",
    r"\bvssadmin\s+delete\b",
]

# Folders the agent may never write into.
PROTECTED_WRITE_DIRS = [
    os.environ.get("SystemRoot", r"C:\Windows"),
    os.environ.get("ProgramFiles", r"C:\Program Files"),
    os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
]


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return text[:half] + f"\n...[{len(text) - MAX_OUTPUT} characters cut]...\n" + text[-half:]


_DELETE_WORDS = {"remove-item", "rm", "ri", "del", "erase", "rd", "rmdir"}
_RECURSE_WORDS = {"-recurse", "-r", "/s"}
_DRIVE_ROOT = re.compile(r"""^["']?[a-z]:[\\/]?\*?["']?$""")


def is_blocked_command(command: str) -> str | None:
    lowered = command.lower()
    for pattern in BLOCKED_PATTERNS:
        if re.search(pattern, lowered):
            return pattern
    # Recursive delete aimed at a whole drive (C:\, D:\*, ...), in any argument order.
    tokens = re.split(r"[\s;|&]+", lowered)
    if _DELETE_WORDS & set(tokens) and _RECURSE_WORDS & set(tokens):
        if any(_DRIVE_ROOT.match(t) for t in tokens):
            return "recursive delete of a drive root"
    return None


def _powershell(command: str, timeout: int = 60) -> str:
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
    )
    out = proc.stdout or ""
    if proc.stderr:
        out += "\n[stderr]\n" + proc.stderr
    out += f"\n[exit code {proc.returncode}]"
    return _truncate(out.strip())


# ---------------------------------------------------------------- tools

def run_powershell(command: str, timeout_seconds: int = 60) -> str:
    blocked = is_blocked_command(command)
    if blocked:
        return f"REFUSED: this command matches a blocked pattern ({blocked})."
    try:
        return _powershell(command, timeout=min(int(timeout_seconds), 600))
    except subprocess.TimeoutExpired:
        return f"Command timed out after {timeout_seconds} seconds."


def read_file(path: str, max_chars: int = 20000) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        return f"Not a file: {p}"
    try:
        return _truncate(p.read_text(encoding="utf-8", errors="replace")[:max_chars])
    except OSError as exc:
        return f"Could not read {p}: {exc}"


def write_file(path: str, content: str, append: bool = False) -> str:
    p = Path(path).expanduser().resolve()
    for protected in PROTECTED_WRITE_DIRS:
        try:
            p.relative_to(Path(protected).resolve())
            return f"REFUSED: {protected} is a protected folder."
        except ValueError:
            continue
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a" if append else "w", encoding="utf-8", newline="") as fh:
        fh.write(content)
    return f"{'Appended to' if append else 'Wrote'} {p} ({len(content)} characters)."


def list_dir(path: str = ".") -> str:
    p = Path(path).expanduser()
    if not p.is_dir():
        return f"Not a folder: {p}"
    lines = []
    for entry in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:500]:
        try:
            size = "" if entry.is_dir() else f"  ({entry.stat().st_size} bytes)"
        except OSError:
            size = ""
        lines.append(f"{'[dir] ' if entry.is_dir() else '      '}{entry.name}{size}")
    return "\n".join(lines) or "(empty folder)"


def search_files(root: str, pattern: str, max_results: int = 100) -> str:
    base = Path(root).expanduser()
    if not base.is_dir():
        return f"Not a folder: {base}"
    found = []
    for hit in base.rglob(pattern):
        found.append(str(hit))
        if len(found) >= max_results:
            break
    return "\n".join(found) or "No matches."


def open_target(target: str) -> str:
    """Open a file, folder, app or URL the same way double-clicking would."""
    if target.lower().startswith(("http://", "https://")):
        webbrowser.open(target)
        return f"Opened {target} in the default browser."
    os.startfile(target)  # type: ignore[attr-defined]  # Windows only
    return f"Opened {target}."


def get_clipboard() -> str:
    return _powershell("Get-Clipboard -Raw")


def set_clipboard(text: str) -> str:
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "$input | Set-Clipboard"],
        input=text,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    return "Clipboard updated." if proc.returncode == 0 else f"Failed: {proc.stderr}"


def list_processes(top: int = 25) -> str:
    return _powershell(
        f"Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First {int(top)} "
        "Name, Id, @{n='MB';e={[int]($_.WorkingSet64/1MB)}} | Format-Table -AutoSize | Out-String"
    )


_scale = 1.0  # real screen pixels per screenshot pixel (set by screenshot())


def screenshot():
    """Return a screenshot of the main screen as an image Claude can look at.

    The image may be shrunk; click/move coordinates are always given in the
    coordinates of the LAST screenshot and converted back automatically.
    """
    global _scale
    try:
        from PIL import ImageGrab
    except ImportError:
        return "Pillow is not installed. Run: pip install pillow"
    _enable_dpi_awareness()
    img = ImageGrab.grab()
    real_w, real_h = img.size
    img.thumbnail((1600, 1600))
    _scale = real_w / img.size[0]
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = base64.standard_b64encode(buf.getvalue()).decode()
    note = (
        f"Screenshot is {img.size[0]}x{img.size[1]} pixels (real screen {real_w}x{real_h}). "
        "Use coordinates from this image for mouse tools."
    )
    return [
        {"type": "text", "text": note},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}},
    ]


# ------------------------------------------------ mouse and keyboard
# Uses the Windows API through ctypes, so no extra packages are needed.
# Failsafe: if the mouse is in the very top-left corner (0, 0) the action stops.

_VK = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "space": 0x20,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
}
_VK.update({f"f{i}": 0x6F + i for i in range(1, 13)})

_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_MOUSE_FLAGS = {  # button -> (down, up)
    "left": (0x0002, 0x0004),
    "right": (0x0008, 0x0010),
    "middle": (0x0020, 0x0040),
}
_dpi_done = False


def _enable_dpi_awareness() -> None:
    global _dpi_done
    if not _dpi_done and os.name == "nt":
        import ctypes
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
        _dpi_done = True


def _user32():
    if os.name != "nt":
        raise RuntimeError("Mouse and keyboard control only works on Windows.")
    import ctypes
    _enable_dpi_awareness()
    return ctypes.windll.user32


def _failsafe(user32) -> None:
    import ctypes
    from ctypes import wintypes
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    if pt.x == 0 and pt.y == 0:
        raise RuntimeError("Failsafe: mouse is in the top-left corner, stopping.")


def _send_key_events(events) -> None:
    """events: list of (vk, scan, flags). Sent with SendInput."""
    import ctypes
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class _Union(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _Union)]

    arr = (INPUT * len(events))()
    for i, (vk, scan, flags) in enumerate(events):
        arr[i].type = 1  # INPUT_KEYBOARD
        arr[i].ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def get_screen_size() -> str:
    user32 = _user32()
    return f"{user32.GetSystemMetrics(0)}x{user32.GetSystemMetrics(1)} (real pixels, main screen)"


def mouse_move(x: int, y: int) -> str:
    user32 = _user32()
    _failsafe(user32)
    user32.SetCursorPos(int(x * _scale), int(y * _scale))
    return f"Moved mouse to ({x}, {y})."


def mouse_click(x: int, y: int, button: str = "left", double: bool = False) -> str:
    import time
    user32 = _user32()
    _failsafe(user32)
    if button not in _MOUSE_FLAGS:
        return "button must be left, right or middle."
    down, up = _MOUSE_FLAGS[button]
    user32.SetCursorPos(int(x * _scale), int(y * _scale))
    time.sleep(0.05)
    for _ in range(2 if double else 1):
        user32.mouse_event(down, 0, 0, 0, 0)
        user32.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.05)
    return f"{'Double-' if double else ''}clicked {button} at ({x}, {y})."


def mouse_scroll(amount: int) -> str:
    """Positive scrolls up, negative scrolls down (one unit is one wheel notch)."""
    user32 = _user32()
    _failsafe(user32)
    user32.mouse_event(0x0800, 0, 0, (int(amount) * 120) & 0xFFFFFFFF, 0)
    return f"Scrolled {amount}."


def type_text(text: str) -> str:
    import time
    user32 = _user32()
    _failsafe(user32)
    for ch in text:
        if ch == "\n":
            _send_key_events([(0x0D, 0, 0), (0x0D, 0, _KEYEVENTF_KEYUP)])
        elif ch == "\t":
            _send_key_events([(0x09, 0, 0), (0x09, 0, _KEYEVENTF_KEYUP)])
        else:
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):
                unit = int.from_bytes(data[i:i + 2], "little")
                _send_key_events([(0, unit, _KEYEVENTF_UNICODE),
                                  (0, unit, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP)])
        time.sleep(0.005)
    return f"Typed {len(text)} characters."


def press_keys(keys: str) -> str:
    """Press a shortcut, e.g. 'ctrl+c', 'alt+tab', 'win+r', 'enter', 'f5'."""
    user32 = _user32()
    _failsafe(user32)
    codes = []
    for name in keys.lower().replace(" ", "").split("+"):
        if name in _VK:
            codes.append(_VK[name])
        elif len(name) == 1 and name.isalnum():
            codes.append(ord(name.upper()))
        else:
            return f"Unknown key: {name!r}"
    events = [(vk, 0, 0) for vk in codes] + [(vk, 0, _KEYEVENTF_KEYUP) for vk in reversed(codes)]
    _send_key_events(events)
    return f"Pressed {keys}."


# ------------------------------------------------------- registry

RISK = {
    "run_powershell": "write",
    "read_file": "read",
    "write_file": "write",
    "list_dir": "read",
    "search_files": "read",
    "open_target": "write",
    "get_clipboard": "read",
    "set_clipboard": "write",
    "list_processes": "read",
    "screenshot": "read",
    "get_screen_size": "read",
    "mouse_move": "write",
    "mouse_click": "write",
    "mouse_scroll": "write",
    "type_text": "write",
    "press_keys": "write",
}

FUNCTIONS = {
    "run_powershell": run_powershell,
    "read_file": read_file,
    "write_file": write_file,
    "list_dir": list_dir,
    "search_files": search_files,
    "open_target": open_target,
    "get_clipboard": get_clipboard,
    "set_clipboard": set_clipboard,
    "list_processes": list_processes,
    "screenshot": screenshot,
    "get_screen_size": get_screen_size,
    "mouse_move": mouse_move,
    "mouse_click": mouse_click,
    "mouse_scroll": mouse_scroll,
    "type_text": type_text,
    "press_keys": press_keys,
}

TOOL_SCHEMAS = [
    {
        "name": "run_powershell",
        "description": "Run a PowerShell command on the user's Windows PC and return its output. "
        "Use for anything not covered by the other tools: installing software, system info, "
        "managing files in bulk, network checks, etc.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "PowerShell command or script."},
                "timeout_seconds": {"type": "integer", "description": "Default 60, max 600."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "max_chars": {"type": "integer"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a text file (or append to it).",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "append": {"type": "boolean"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "list_dir",
        "description": "List the files and folders in a directory.",
        "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
    {
        "name": "search_files",
        "description": "Find files by glob pattern (e.g. '*.pdf') under a folder.",
        "input_schema": {
            "type": "object",
            "properties": {
                "root": {"type": "string"},
                "pattern": {"type": "string"},
                "max_results": {"type": "integer"},
            },
            "required": ["root", "pattern"],
        },
    },
    {
        "name": "open_target",
        "description": "Open a file, folder, application or URL (like double-clicking it).",
        "input_schema": {
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "required": ["target"],
        },
    },
    {
        "name": "get_clipboard",
        "description": "Read the current clipboard text.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "set_clipboard",
        "description": "Put text on the clipboard.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "list_processes",
        "description": "Show the processes using the most memory.",
        "input_schema": {"type": "object", "properties": {"top": {"type": "integer"}}},
    },
    {
        "name": "screenshot",
        "description": "Take a screenshot of the main screen so you can see what is on it. "
        "Mouse coordinates you give afterwards must be in this screenshot's pixel coordinates.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_screen_size",
        "description": "Get the real pixel size of the main screen.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "mouse_move",
        "description": "Move the mouse pointer to x, y (screenshot coordinates).",
        "input_schema": {
            "type": "object",
            "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
            "required": ["x", "y"],
        },
    },
    {
        "name": "mouse_click",
        "description": "Click at x, y (screenshot coordinates). Take a screenshot first to find the target.",
        "input_schema": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "double": {"type": "boolean", "description": "Double-click."},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "mouse_scroll",
        "description": "Scroll the mouse wheel at the current pointer position. Positive = up, negative = down.",
        "input_schema": {
            "type": "object",
            "properties": {"amount": {"type": "integer"}},
            "required": ["amount"],
        },
    },
    {
        "name": "type_text",
        "description": "Type text into whatever has keyboard focus (click the field first). Supports any language.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "press_keys",
        "description": "Press a key or shortcut, e.g. 'enter', 'ctrl+c', 'alt+tab', 'win+r', 'f5'.",
        "input_schema": {
            "type": "object",
            "properties": {"keys": {"type": "string"}},
            "required": ["keys"],
        },
    },
]
