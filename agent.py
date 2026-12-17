"""A Claude-powered agent that controls your Windows PC.

Usage:
    python agent.py              # asks before anything that changes your PC
    python agent.py --auto       # runs everything without asking (blocked commands still refused)
    python agent.py "do X"       # one-shot task, then exit
"""
import json
import os
import sys
import time
from pathlib import Path

import anthropic

import tools

HERE = Path(__file__).parent
LOG_FILE = HERE / "agent.log"
MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")
MAX_STEPS = 25  # tool-use rounds per task, to stop runaway loops

SYSTEM_PROMPT = """You are a personal assistant running on the user's Windows PC.
You can run PowerShell, read and write files, open apps and URLs, use the clipboard,
list processes, take screenshots, and control the mouse and keyboard.

Working with the screen:
- Prefer PowerShell, files and open_target when they can do the job; they are faster and more reliable.
- For anything that needs clicking: take a screenshot, click using coordinates from that screenshot,
  then take another screenshot to check it worked before the next step.
- Click a text field before using type_text. Never type passwords or payment details.
- If the mouse is in the top-left corner (0,0) the user is stopping you.

Rules:
- Do the task, don't just describe it. Use tools, check results, fix errors.
- Prefer the simplest tool (list_dir, read_file) before reaching for run_powershell.
- Before anything destructive (deleting, overwriting, uninstalling), say what you are about to do.
- Never touch system folders or security settings unless the user explicitly asks.
- Keep answers short. Report what you did and the result.
- Answer in the language the user writes in."""


def load_env() -> None:
    env_file = HERE / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def log(entry: dict) -> None:
    entry["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


class Approver:
    def __init__(self, auto: bool):
        self.auto = auto
        self.always = set()  # tool names approved for the rest of this session

    def allow(self, name: str, args: dict) -> bool:
        if self.auto or tools.RISK.get(name) == "read" or name in self.always:
            return True
        print(f"\n  Agent wants to use: {name}")
        for key, value in args.items():
            text = str(value)
            print(f"    {key}: {text[:500]}{'...' if len(text) > 500 else ''}")
        answer = input("  Allow? [y]es / [n]o / [a]lways for this tool: ").strip().lower()
        if answer == "a":
            self.always.add(name)
            return True
        return answer in ("y", "yes")


def execute(name: str, args: dict, approver: Approver):
    if name not in tools.FUNCTIONS:
        return f"Unknown tool: {name}"
    if not approver.allow(name, args):
        log({"tool": name, "args": args, "result": "DENIED by user"})
        return "The user denied this action. Do not retry it; ask what they want instead."
    try:
        result = tools.FUNCTIONS[name](**args)
    except Exception as exc:  # report errors to the model so it can adapt
        result = f"Tool error: {type(exc).__name__}: {exc}"
    log({"tool": name, "args": args, "result": result if isinstance(result, str) else "<image>"})
    return result


def run_task(client, messages: list, approver: Approver) -> None:
    for _ in range(MAX_STEPS):
        response = client.messages.create(
            model=MODEL,
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            tools=tools.TOOL_SCHEMAS,
            messages=messages,
        )
        messages.append({"role": "assistant", "content": response.content})

        for block in response.content:
            if block.type == "text" and block.text.strip():
                print(f"\nagent> {block.text.strip()}")

        if response.stop_reason != "tool_use":
            return

        results = []
        for block in response.content:
            if block.type == "tool_use":
                print(f"  [{block.name}]")
                output = execute(block.name, block.input, approver)
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
        messages.append({"role": "user", "content": results})

    print("\nagent> Stopped: reached the step limit for one task.")


def main() -> None:
    load_env()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is missing. Put it in the .env file (see .env.example).")

    args = [a for a in sys.argv[1:] if a != "--auto"]
    approver = Approver(auto="--auto" in sys.argv)
    client = anthropic.Anthropic()
    messages: list = []

    if args:  # one-shot mode
        messages.append({"role": "user", "content": " ".join(args)})
        run_task(client, messages, approver)
        return

    mode = "AUTO (no prompts)" if approver.auto else "ASK before changes"
    print(f"PC agent ready. Mode: {mode}. Model: {MODEL}. Type 'exit' to quit.")
    while True:
        try:
            user = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user.lower() in ("exit", "quit"):
            break
        if not user:
            continue
        messages.append({"role": "user", "content": user})
        try:
            run_task(client, messages, approver)
        except anthropic.APIError as exc:
            print(f"\nAPI error: {exc}")
            messages.pop()


if __name__ == "__main__":
    main()
