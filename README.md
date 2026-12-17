# PC Agent for Windows

A small AI agent powered by Claude that can control your Windows PC: run PowerShell,
read and write files, open apps and websites, use the clipboard, list processes and
look at your screen.

## Setup (5 minutes)

1. Install Python 3.10+ from https://www.python.org/downloads/ (tick **Add Python to PATH**).
2. Download this repo (green **Code** button > **Download ZIP**) and unzip it, or `git clone` it.
3. Get an API key at https://console.anthropic.com/settings/keys
   (this is separate from a claude.ai chat subscription and is billed per use).
4. Double-click **setup.bat**. When Notepad opens, paste your key after `ANTHROPIC_API_KEY=` and save.
5. Double-click **run.bat**.

## Using it

```
you> put all the PDFs from my Downloads folder into a new folder called Documents\PDFs
you> what is using the most memory right now?
you> take a screenshot and tell me what is open
you> copy the text of notes.txt to the clipboard
```

One-shot from a terminal: `python agent.py "list the 10 biggest files in Downloads"`

## Mouse and keyboard control

The agent can take a screenshot, then click, double-click, right-click, scroll, type text
(any language) and press shortcuts such as `ctrl+c` or `alt+tab`. It uses the Windows API
directly, so there is nothing extra to install.

```
you> open Notepad, type "meeting at 5pm", and save it to the Desktop as meeting.txt
you> look at my screen and close the pop-up
```

Stop it at any time: **throw the mouse into the top-left corner** of the screen (the failsafe),
or press Ctrl+C in the agent window. Use the default ask mode while you are testing this.

## Permissions

| Mode | Command | Behavior |
|---|---|---|
| Ask (default) | `run.bat` | Reading is automatic. Anything that changes the PC shows what it will do and waits for `y` / `n` / `a` (always allow that tool this session). |
| Auto | `run.bat --auto` | Nothing asks. Use only for tasks you trust. |

Always refused, even in auto mode: formatting disks, `diskpart`, `bcdedit`, deleting
registry hives under HKLM, wiping drive roots, writing into `C:\Windows` or `Program Files`.

Every tool call is recorded in `agent.log` next to the code.

## Files

- `agent.py`: the chat loop and approval logic
- `tools.py`: the tools Claude can call (edit this to add your own)
- `setup.bat` / `run.bat`: Windows launchers

## Adding a tool

In `tools.py`: write a function, add it to `FUNCTIONS`, give it a `RISK` of `"read"` or `"write"`,
and add its schema to `TOOL_SCHEMAS`.
