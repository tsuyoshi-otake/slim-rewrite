---
name: slim-rewrite
description: List the source files that cost the most reading (IRV), change after change, and rewrite those that state the same rule many times, so that the next change needs less reading, with the same behavior, natively on Windows (Rust, C#/WinForms, C++/MSBuild, Node, Python). A separate codex exec session writes without the tests, the checks run directly on this PC like an ordinary test run, and there is a patch only when the original's own checks pass and two blind readers prefer the result. Also shows long functions, parts that import each other in a circle, and damage that the tests do not notice. Use only when the user explicitly asks for slim-rewrite or to shrink existing code this way ("slim-rewrite", "コードを短く書き直して", "nanolize みたいに") or invokes $slim-rewrite. Not for ordinary refactoring, cleanup of a diff or bug fixes.
---

# Slim rewrite (Codex)

The procedure, the job file, the recipes and the scripts have one owner, shared with Claude Code:

1. Read `~/.claude/skills/slim-rewrite/SKILL.md` completely and follow it. If it is missing, stop and say so; do not rebuild the scripts.
2. Always set `"agent": "codex"` in the job file. Do not use Claude as the author from here.
3. Set `"model"` only when the user names one. The author uses the `model` from `config.toml` at effort `xhigh`; of the other settings in that file only `sandbox_mode` and `[windows] sandbox` apply to it.

What differs in Codex:

- Run `python ~/.claude/skills/slim-rewrite/scripts/slim.py JOB.json` in a session that may use the network and write outside its folder (`danger-full-access`): the script starts `codex exec`, writes to `~/tmp/slim-rewrite`, and runs the checks. `--survey` needs neither.
- Do not run the project's checks yourself in place of the script, and do not write the rewrite yourself. The author is the separate session that the script starts; it is part of the tool, not a review by a third party. The same holds for the two readers.
- One command can take many minutes. Give it a long time limit, or start it in the background and read its output; never start a second run of the same job meanwhile.
- `budget` counts tokens and is checked between sessions only. Tell the user the number before the run.
