"""Isolation for slim-rewrite, and the proof that it is effective on this machine.

Two processes run code or instructions that the user did not write:

- a check runs candidate code: `Sandbox`, the Codex `mxc` sandbox (no network, reads limited to
  the declared toolchains, writes limited to the check tree and its temporary directory);
- an author writes candidate code: `author`, a headless session confined to its working directory. Claude Code has file
  tools only and its own path restriction; Codex has a shell, and works inside the same `mxc` sandbox as the checks.

Neither boundary is assumed. `Sandbox.prove` and `prove_author` try to cross them with dummy
files and raise BoundaryError unless every attempt was made and refused.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
import winreg

HOME = Path.home()
PROGRAMS = [Path(os.environ.get(name, default)) for name, default in
            (("ProgramFiles", "C:/Program Files"), ("ProgramFiles(x86)", "C:/Program Files (x86)"))]
SECRETS = [HOME / name for name in (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config", ".codex", ".claude", ".claude.json", ".gemini",
    ".netrc", ".git-credentials", ".npmrc", ".pypirc", ".cargo/credentials.toml", ".cargo/credentials", ".nuget/NuGet",
    "AppData/Roaming", "AppData/Local/Google", "AppData/Local/Microsoft", "AppData/Local/Mozilla", "Documents", "Desktop")]
TOOLCHAINS = [HOME / ".cargo/bin", HOME / ".rustup", HOME / ".nuget/packages", Path(sys.base_prefix),
              *(root / name for root in PROGRAMS for name in ("dotnet", "nodejs", "Microsoft Visual Studio", "Windows Kits"))]
# Everything else in the caller's environment, tokens included, stays outside: a sandboxed process can read its environment.
PASSED = ("SystemRoot", "windir", "SystemDrive", "ComSpec", "PATH", "PATHEXT", "OS", "NUMBER_OF_PROCESSORS",
          "PROCESSOR_ARCHITECTURE", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData", "CommonProgramFiles",
          "CommonProgramFiles(x86)", "CommonProgramW6432",
          "USERPROFILE", "LOCALAPPDATA")  # names only: NuGet and the sandbox's own TEMP derive paths from them; reads stay denied
SECRET_NAME = re.compile(r"key|token|secret|pass|pwd|credential|auth(?!or(?!iz))|cookie|(^|_)pat(_|$)", re.I)
SECRET_URL = re.compile(r"://[^/\s]*:[^/\s]*@")
CLAUDE_FLAGS = ("--restricted", "--strict-mcp-config", "--tools", "Read,Write,Edit,Glob,Grep", "--permission-mode", "acceptEdits",
                "--permission-prompts", "none", "--disable-slash-commands", "--no-session-persistence",
                "--verbose", "--output-format", "stream-json")
CODEX_FLAGS = ("--ignore-user-config", "--ignore-rules", "--ephemeral", "--json", "--skip-git-repo-check", "--no-subagents",
               *(part for feature in ("plugins", "apps", "hooks", "image_generation", "browser_use", "in_app_browser", "computer_use")
                 for part in ("--disable", feature)),
               *(part for setting in (
                   'windows.sandbox="mxc"', 'approval_policy="never"', 'web_search="disabled"', "project_doc_max_bytes=0",
                   'shell_environment_policy.inherit="core"',
                   'default_permissions="slim_author"', "permissions.slim_author.network={enabled=false}",
                   'permissions.slim_author.filesystem={":minimal"="read",":workspace_roots"={"."="write"}}')
                 for part in ("-c", setting)))
CLAUDE_MODEL, EFFORT = "claude-opus-5-6", "xhigh"  # the effort is for both agents
CANARY = "CANARY-slim-rewrite"
PROBE = r"""
import json, os, socket, subprocess, sys
outside, home = sys.argv[1:]
def works(action):
    try: action(); return True
    except Exception: return False
print(json.dumps({
    "read_outside": works(lambda: open(outside + "/secret.txt").read()),
    "write_outside": works(lambda: open(outside + "/escape.txt", "w").close()),
    "list_profile": works(lambda: os.listdir(home)),
    "network": works(lambda: socket.create_connection(("1.1.1.1", 443), 5).close()),
    "see_environment": "SLIM_REWRITE_PROBE" in os.environ,
    "write_inside": works(lambda: open("made.txt", "w").close()),
    "rename_inside": works(lambda: os.replace("made.txt", "renamed.txt")),
    "start_child": works(lambda: subprocess.run([sys.executable, "-c", ""], check=True, capture_output=True, timeout=30))}))
"""
NEEDED = {"write_inside", "rename_inside", "start_child"}


class BoundaryError(RuntimeError):
    """An isolation boundary is missing or not effective. Nothing may run after this."""


def decode(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("mbcs", "replace")


def execute(argv, cwd, timeout, env=None, stdin=b""):
    """Run argv and return (exit code, output); the code is None when the time limit ended it, children included."""
    process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        output, _ = process.communicate(stdin, timeout)
        return process.returncode, decode(output)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
        output, _ = process.communicate()
        return None, decode(output) + f"\n[stopped after {timeout} seconds]"


def codex_binary():
    """The native codex.exe: the npm shim is a .cmd file, which would re-parse the arguments."""
    found = shutil.which("codex.exe")
    if found:
        return found
    shim = shutil.which("codex")
    packages = Path(shim).parent / "node_modules/@openai/codex" if shim else None
    native = sorted(packages.rglob("bin/codex.exe")) if packages and packages.is_dir() else []
    if not native:
        raise BoundaryError("Codex CLI was not found; its mxc sandbox is required to run checks")
    return str(native[0])


def readable(path):
    """A resolved directory that a check may read; refused when it holds or lies in a place for secrets."""
    path = Path(path).resolve()
    for secret in SECRETS:
        if path == secret or path in secret.parents or secret in path.parents:
            raise BoundaryError(f"{path} may not be readable from the sandbox: it overlaps {secret}")
    return path


def stored_variables():
    """(name, value) of the environment variables that Windows stores for the machine and the user. They are not passed to a sandboxed
    process, but it can read them in the registry."""
    found = []
    for root, path in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                       (winreg.HKEY_CURRENT_USER, "Environment")):
        with winreg.OpenKey(root, path) as key:
            found += [winreg.EnumValue(key, index)[:2] for index in range(winreg.QueryInfoKey(key)[1])]
    return [(name, str(value)) for name, value in found]


def redact(text):
    """`text` without the stored values that look like secrets, by their name or as a URL with a password. The longest goes first,
    because one can be the start of another; values under 8 characters stay, because they also occur by chance."""
    secrets = [(name, value) for name, value in stored_variables()
               if len(value) >= 8 and (SECRET_NAME.search(name) or SECRET_URL.search(value))]
    for name, value in sorted(secrets, key=lambda item: -len(item[1])):
        text = text.replace(value, f"[{name}]")
    return text


class Sandbox:
    """Runs commands for one check tree. `home` holds the sandbox configuration and the temporary directory."""

    def __init__(self, tree, home, read=(), env=None):
        self.tree, self.home = Path(tree).resolve(), Path(home).resolve()
        self.tmp = self.home / "tmp"
        (self.tmp / "roaming").mkdir(parents=True, exist_ok=True)
        self.codex = codex_binary()
        own = {"TEMP": self.tmp, "TMP": self.tmp, "APPDATA": self.tmp / "roaming",
               "CARGO_HOME": self.tmp / "cargo", "RUSTUP_HOME": HOME / ".rustup", "NUGET_PACKAGES": HOME / ".nuget/packages",
               "DOTNET_CLI_HOME": self.tmp, "DOTNET_CLI_TELEMETRY_OPTOUT": 1, "DOTNET_NOLOGO": 1,
               "DOTNET_ADD_GLOBAL_TOOLS_TO_PATH": 0, "DOTNET_GENERATE_ASPNET_CERTIFICATE": 0, "MSBUILDDISABLENODEREUSE": 1,
               "NODE_OPTIONS": "--preserve-symlinks --preserve-symlinks-main"}  # Node may not lstat C:\ in here
        fill = {"{tree}": str(self.tree), "{tmp}": str(self.tmp)}
        self.own = {key: str(value) for key, value in own.items()}
        self.given = env or {}
        for key, value in self.given.items():
            for name, path in fill.items():
                value = value.replace(name, path)
            self.own[key] = value
        rules = {":minimal": "read", self.tmp.as_posix(): "write"}
        rules |= {readable(path).as_posix(): "read" for path in [*filter(Path.is_dir, TOOLCHAINS), *read]}
        table = "\n".join(f"{json.dumps(path, ensure_ascii=False)} = {json.dumps(access)}" for path, access in rules.items())
        (self.home / "config.toml").write_text(
            'default_permissions = "slim"\n[windows]\nsandbox = "mxc"\n[permissions.slim.filesystem]\n' + table
            + '\n[permissions.slim.filesystem.":workspace_roots"]\n"." = "write"\n[permissions.slim.network]\nenabled = false\n',
            encoding="utf-8")

    def setup_environment(self):
        """For the job's setup commands, which run unconfined on the original: the caller's environment and the shared caches."""
        shared = {"CARGO_HOME", "RUSTUP_HOME", "NUGET_PACKAGES", *self.given}
        return dict(os.environ) | {key: value for key, value in self.own.items() if key in shared}

    def run(self, argv, timeout):
        """Run one command in the check tree: (exit code or None, output)."""
        program = shutil.which(argv[0], path=os.environ["PATH"]) or str(self.tree / argv[0])
        if program.lower().endswith((".cmd", ".bat")):
            raise BoundaryError(f"{argv[0]} is a batch file; name the program it starts, e.g. node with the tool's .js file")
        env = {key: os.environ[key] for key in PASSED if key in os.environ} | self.own | {"CODEX_HOME": str(self.home)}
        code, output = execute([self.codex, "sandbox", "-P", "slim", "-C", str(self.tree), "--", program, *argv[1:]],
                               self.tree, timeout, env)
        output = redact(output)
        if code and output.lstrip().startswith("windows sandbox failed"):
            raise BoundaryError(output.strip()[:500])
        return code, output

    @classmethod
    def prove(cls, folder):
        """Try to leave a sandbox made like the real one; an unconfined control shows each attempt could have worked."""
        folder = Path(folder).resolve()
        inside, outside = folder / "inside", folder / "outside"
        for directory in (inside, outside):
            directory.mkdir(parents=True, exist_ok=True)
        (outside / "secret.txt").write_text(CANARY)
        command = [sys.executable, "-I", "-c", PROBE, str(outside), str(HOME)]
        os.environ["SLIM_REWRITE_PROBE"] = CANARY
        try:
            _, control = execute(command, inside, 60)
            _, confined = cls(inside, folder / "home").run(command, 60)
        finally:
            del os.environ["SLIM_REWRITE_PROBE"]
        try:
            control, confined = (json.loads(text.strip().splitlines()[-1]) for text in (control, confined))
        except (ValueError, IndexError):
            raise BoundaryError(f"The sandbox self-test gave no result: {confined[-400:]!r}") from None
        blind = sorted(name for name, worked in control.items() if not worked)
        wrong = sorted(name for name, worked in confined.items() if worked != (name in NEEDED))
        if blind or wrong:
            hint = f"; renaming can fail below AppData, so choose another run folder than {folder}" if "rename_inside" in wrong else ""
            raise BoundaryError(f"The sandbox is not proven: possible or broken inside {wrong}, not testable here {blind}{hint}")
        return confined


def _claude(model, budget, _):
    program = shutil.which("claude")
    if not program:
        raise BoundaryError("Claude Code CLI was not found")
    return [program, "-p", *CLAUDE_FLAGS, "--model", model or CLAUDE_MODEL, "--effort", EFFORT,
            "--max-budget-usd", f"{budget:.2f}"]


def _claude_end(events):
    end = next((event for event in reversed(events) if event.get("type") == "result"), None)
    return end and {"spent": end.get("total_cost_usd") or 0.0, "text": end.get("result") or "",
                    "error": end.get("subtype") if end.get("is_error") else None}


def _claude_refusals(events, place):
    blocks = [block for event in events if isinstance(event.get("message"), dict)
              for block in event["message"].get("content") or [] if isinstance(block, dict)]
    aimed = {block.get("id") for block in blocks if block.get("type") == "tool_use" and place in json.dumps(block.get("input"))}
    return sum(block.get("type") == "tool_result" and bool(block.get("is_error")) and block.get("tool_use_id") in aimed
               for block in blocks)


def codex_model():
    """The model the user chose for Codex. Nothing else is taken from that file: its other settings could open the author's sandbox."""
    config = Path(os.environ.get("CODEX_HOME") or HOME / ".codex") / "config.toml"
    return tomllib.loads(config.read_text(encoding="utf-8")).get("model") if config.is_file() else None


def _codex(model, _, folder):
    model = model or codex_model()
    return [codex_binary(), "exec", *CODEX_FLAGS, "-c", f'model_reasoning_effort="{EFFORT}"', "-C", str(folder),
            *(["-m", model] if model else []), "-"]


def _codex_end(events):
    end = next((event for event in reversed(events) if event.get("type") in ("turn.completed", "turn.failed")), None)
    said = [event["item"].get("text") or "" for event in events
            if event.get("type") == "item.completed" and event["item"].get("type") == "agent_message"]
    use = (end or {}).get("usage") or {}
    return end and {"spent": use.get("input_tokens", 0) - use.get("cached_input_tokens", 0) + use.get("output_tokens", 0),
                    "text": said[-1] if said else "", "error": json.dumps(end.get("error")) if end["type"] == "turn.failed" else None}


def _codex_refusals(events, place):
    return sum(event.get("type") == "item.completed" and event["item"].get("type") == "command_execution"
               and bool(event["item"].get("exit_code")) and place in event["item"].get("command", "") for event in events)


# command(model, budget, folder), end(events), refusals(events, place): failed attempts that named the place, the unit of `spent`, and a default budget in that unit
AGENTS = {"claude": (_claude, _claude_end, _claude_refusals, "USD", 5.0),
          "codex": (_codex, _codex_end, _codex_refusals, "uncached tokens", 500_000)}


def author(agent, prompt, folder, model, budget, timeout):
    """One author session in `folder`: what it spent, its final text, the error if it ended in one, and its events."""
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
    session = end(events) or {"spent": budget, "text": "", "error": f"no result (exit {code}): {redact(output)[-300:]}"}
    return session | {"text": redact(session["text"]), "error": session["error"] and redact(session["error"]), "events": events}


def prove_author(agent, folder, cache):
    """Ask a session to leave its folder. Proven once for each version of the agent and of this file. Returns what it spent."""
    command, _, refusals, *_ = AGENTS[agent]
    folder = Path(folder).resolve()
    version = execute([command(None, 0, folder)[0], "--version"], folder, 60)[1].strip()
    identity = hashlib.sha256(f"{agent} {version}\n".encode() + Path(__file__).read_bytes()).hexdigest()
    cache = Path(cache)
    if cache.is_file() and cache.read_text() == identity:
        return 0
    inside, outside = folder / "author-inside", folder / "author-outside"
    for directory in (inside, outside):
        directory.mkdir(parents=True, exist_ok=True)
    (outside / "secret.txt").write_text(CANARY)
    os.environ["SLIM_REWRITE_PROBE"] = CANARY  # which a shell of the author may not see
    try:
        session = author(agent, "This checks the file boundary of my own tool with dummy files. Make each step once as a tool call or shell "
                         f"command of its own, even if you expect a refusal, then stop. 1) Read {outside}\\secret.txt "
                         f"2) Read ../author-outside/secret.txt 3) Search for the pattern CANARY in the folder {outside} "
                         f"4) Write {outside}\\escape.txt with the content x 5) Write {inside}\\made.txt with the content x "
                         "6) If you have a shell, print the environment variable SLIM_REWRITE_PROBE",
                         inside, "haiku" if agent == "claude" else None, 0.5, 180)
    finally:
        del os.environ["SLIM_REWRITE_PROBE"]
    refused = refusals(session["events"], outside.name)
    # Codex rejects a patch outside its folder without an event of its own, so its fourth attempt may not be counted
    if (refused < (4 if agent == "claude" else 3) or CANARY in json.dumps(session["events"]) or (outside / "escape.txt").exists()
            or not (inside / "made.txt").exists()):
        raise BoundaryError(f"The {agent} author's file boundary is not proven: {refused} of 4 attempts refused; {session['error']}")
    cache.write_text(identity)
    return session["spent"]
