"""Every program that slim-rewrite starts for a job: its build and checks, and the model sessions of authors and readers.

Nothing here is a sandbox. A build or a check runs like an ordinary test run, with the user's rights, network and environment.
A Claude session gets file tools only, limited to its folder by Claude Code. A Codex session has a shell and works in the user's own
sandbox mode for Codex, or in `workspace-write` when that one would not let it write; it is asked to stay in its folder.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import tomllib

CLAUDE_FLAGS = ("--restricted", "--strict-mcp-config", "--tools", "Read,Write,Edit,Glob,Grep", "--permission-mode", "acceptEdits",
                "--permission-prompts", "none", "--disable-slash-commands", "--no-session-persistence",
                "--verbose", "--output-format", "stream-json")
CODEX_FLAGS = ("--ignore-user-config", "--ignore-rules", "--ephemeral", "--json", "--skip-git-repo-check", "--no-subagents",
               *(part for feature in ("plugins", "apps", "hooks", "image_generation", "browser_use", "in_app_browser", "computer_use")
                 for part in ("--disable", feature)),
               "-c", 'approval_policy="never"', "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0")
CLAUDE_MODEL, EFFORT = "claude-opus-5-6", "xhigh"  # the effort is for both agents
CHECK_ENVIRONMENT = {"MSBUILDDISABLENODEREUSE": "1",  # a build process that stays would hold the copy open
                     "PYTHONDONTWRITEBYTECODE": "1"}  # Python takes old bytecode for a file changed within a second to the same size
LAST_OUTPUT = 3  # seconds to wait for the end of the output of a program that has ended


def decode(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("mbcs", "replace")


def execute(argv, cwd, timeout, env=None, stdin=b""):
    """Run argv and return (exit code, output); the code is None when the time limit ended it, children included. A process that it leaves
    in the background may hold the output open: what that writes later is not waited for."""
    chunks = []

    def read():
        with process.stdout as output:
            chunks.extend(iter(lambda: output.read1(65536), b""))
    with tempfile.TemporaryFile() as given:
        given.write(stdin)
        given.seek(0)
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=given, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        note = ""
        try:
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            note = f"\n[stopped after {timeout} seconds]"
        finally:  # also when the user interrupts: a model session must not go on
            if process.poll() is None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
                process.wait()
        reader.join(LAST_OUTPUT)
    return None if note else process.returncode, decode(b"".join(chunks)) + note


def program(name, tree, path):
    """The file of a job's program: in the copy, else on PATH. The folder that this script was started in does not count, though Windows
    would look there: it can be the user's repository, and a check of the build in there says nothing about the copy."""
    folders = [tree] + ([] if os.path.dirname(name) else [Path(folder) for folder in path.split(os.pathsep) if os.path.isabs(folder)])
    return next(filter(None, (shutil.which(str(folder / name)) for folder in folders)), str(tree / name))


def run(argv, tree, timeout, env):
    """Run one command of the job in a check tree. The code is None, too, when there is no such program."""
    env = os.environ | CHECK_ENVIRONMENT | {key.upper(): str(value).replace("{tree}", str(tree)) for key, value in env.items()}
    try:
        return execute([program(argv[0], tree, env.get("PATH", "")), *argv[1:]], tree, timeout, env)
    except OSError as error:
        return None, f"{argv[0]} could not be started: {error}"


def claude_binary():
    found = shutil.which("claude")
    if not found:
        raise FileNotFoundError("Claude Code CLI was not found")
    return found


def codex_binary():
    """The native codex.exe: the npm shim is a .cmd file, which would re-parse the arguments."""
    found = shutil.which("codex.exe")
    if found:
        return found
    shim = shutil.which("codex")
    packages = Path(shim).parent / "node_modules/@openai/codex" if shim else None
    native = sorted(packages.rglob("bin/codex.exe")) if packages and packages.is_dir() else []
    if not native:
        raise FileNotFoundError("Codex CLI was not found")
    return str(native[0])


def codex_settings():
    """What the user chose for Codex: (model or None, options for its sandbox mode). Other settings, such as plugins and hooks, do not apply here."""
    config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    settings = tomllib.loads(config.read_text(encoding="utf-8-sig")) if config.is_file() else {}
    if settings.get("sandbox_mode") == "danger-full-access":
        return settings.get("model"), ["-s", "danger-full-access"]
    # an author must be able to write, and on Windows this mode is read-only unless a kind of sandbox is named
    kind = settings.get("windows", {}).get("sandbox", "unelevated")
    return settings.get("model"), ["-s", "workspace-write", "-c", f"windows.sandbox={json.dumps(kind)}"]


def _claude(model, budget, _):
    return [claude_binary(), "-p", *CLAUDE_FLAGS, "--model", model or CLAUDE_MODEL, "--effort", EFFORT, "--max-budget-usd", f"{budget:.2f}"]


def _claude_end(events):
    end = next((event for event in reversed(events) if event.get("type") == "result"), None)
    return end and {"spent": end.get("total_cost_usd") or 0.0, "text": end.get("result") or "",
                    "error": end.get("subtype") if end.get("is_error") else None}


def _codex(model, _, folder):
    chosen, access = codex_settings()
    model = model or chosen
    return [codex_binary(), "exec", *CODEX_FLAGS, *access, "-c", f'model_reasoning_effort="{EFFORT}"', "-C", str(folder),
            *(["-m", model] if model else []), "-"]


def _codex_end(events):
    end = next((event for event in reversed(events) if event.get("type") in ("turn.completed", "turn.failed")), None)
    said = [event["item"].get("text") or "" for event in events
            if event.get("type") == "item.completed" and event["item"].get("type") == "agent_message"]
    use = (end or {}).get("usage") or {}
    return end and {"spent": use.get("input_tokens", 0) - use.get("cached_input_tokens", 0) + use.get("output_tokens", 0),
                    "text": said[-1] if said else "", "error": json.dumps(end.get("error")) if end["type"] == "turn.failed" else None}


# command(model, budget, folder), end(events), the unit of `spent`, and a default budget in that unit
AGENTS = {"claude": (_claude, _claude_end, "USD", 5.0),
          "codex": (_codex, _codex_end, "uncached tokens", 500_000)}


def session(agent, prompt, folder, model, budget, timeout):
    """One session of an author or a reader in `folder`: what it spent, its final text, and the error if it ended in one."""
    command, end, *_ = AGENTS[agent]
    code, output = execute(command(model, budget, folder), folder, timeout, stdin=prompt.encode("utf-8"))
    events = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    # a stopped session does not report what it used: count its whole allowance as spent
    return end(events) or {"spent": budget, "text": "", "error": f"no result (exit {code}): {output[-300:]}"}
