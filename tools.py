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


def screenshot():
    """Return a screenshot as an image block Claude can look at."""
    try:
        from PIL import ImageGrab
    except ImportError:
        return "Pillow is not installed. Run: pip install pillow"
    img = ImageGrab.grab(all_screens=True)
    img.thumbnail((1600, 1600))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = base64.standard_b64encode(buf.getvalue()).decode()
    return [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}]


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
        "description": "Take a screenshot of the whole screen so you can see what is on it.",
        "input_schema": {"type": "object", "properties": {}},
    },
]
