# TriggerKiln

[![CI](https://github.com/nowpa/triggerkiln/actions/workflows/ci.yml/badge.svg)](https://github.com/nowpa/triggerkiln/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/nowpa/triggerkiln)](https://github.com/nowpa/triggerkiln/releases)
[![License: MIT](https://img.shields.io/github/license/nowpa/triggerkiln)](LICENSE)

**Forge agent skills that actually trigger.** An agent decides whether
to load your skill from its `name` and `description` alone, then
follows whatever files the body points at. TriggerKiln scaffolds new
skills and lints existing ones for the quiet breakage in between:
invalid names, trigger descriptions too vague to fire, dead links,
referenced scripts that were never copied, leftover TODOs.

Zero dependencies — Python 3.9+ standard library only. No network,
no telemetry, your files never leave your machine.

## See it in 10 seconds

```bash
git clone https://github.com/nowpa/triggerkiln.git
cd triggerkiln
python3 triggerkiln.py lint examples/broken-skill
```

```text
# TriggerKiln — examples/broken-skill

**3 error(s), 4 warning(s)**

| Severity | Line | Check | Detail |
|---|---|---|---|
| error |  | `invalid-name` | name `Broken_Skill` must be lowercase letters/digits/hyphens, max 64 chars (agents match skills by this name) |
| warning |  | `description-too-short` | description is 17 chars; under 40 rarely gives the agent enough signal to trigger |
| warning |  | `no-trigger-phrasing` | description never says when to use the skill (try starting with "Use when …") |
| warning |  | `no-example` | no code block in the body; one copyable example beats a paragraph of prose |
| warning | 8 | `placeholder-left` | unfinished placeholder: TODO: write the actual instructions. |
| error | 10 | `dead-link` | link target `references/guide.md` does not exist |
| error | 10 | `missing-referenced-file` | body references `scripts/missing.py` but it is not in the skill folder |
```

Exit code is `1` when errors are found, `0` when clean, `2` on usage
or IO errors (with `--format json` that failure is still JSON on
stdout, in the same findings schema) — drop it in CI or a pre-commit
hook so broken skills
never ship. Prefer not to clone? Each
[release](https://github.com/nowpa/triggerkiln/releases) attaches a
zip plus its `.sha256` checksum.

## Usage

```bash
python3 triggerkiln.py init my-new-skill            # scaffold SKILL.md
python3 triggerkiln.py lint path/to/skill-folder    # validate a skill
python3 triggerkiln.py lint path/to/skill --strict  # warnings fail too
python3 triggerkiln.py lint path/to/skill --format json
python3 triggerkiln.py test path/to/skill-folder    # smoke-test scripts
python3 triggerkiln.py test path/to/skill --format json
python3 triggerkiln.py --version
```

(On Windows, use `python` or `py` if `python3` is not on PATH.)

`init` refuses to overwrite an existing `SKILL.md` (pass `--force`)
and rejects names agents cannot match. The generated skeleton passes
`lint` with no errors — only TODO warnings until you fill it in.

`lint` checks:

- `SKILL.md` is UTF-8 (a UTF-16 file from a Windows editor, or
  undecodable bytes, is an error with a re-save hint — not a
  misleading "no frontmatter" or a silent pass), and the file is
  named `SKILL.md` exactly (a lowercase `skill.md` that works on
  Windows/macOS gets a rename hint before Linux CI rejects it)
- frontmatter exists, is closed, and has a valid `name` (lowercase,
  hyphens, ≤64 chars) matching the folder name (mismatch is a warning)
- `description` present, 40–1024 chars (over 1024 is a warning), and says *when* to use the
  skill — that text is the trigger
- every relative link — inline (including two-level-parenthesis
  destinations like `references/a(b(c)).md`), reference-style
  (`[guide][g]` with a `[g]: …` definition, even wrapped across
  lines or defined inside a list item; a shortcut image `![alt]`
  with no definition is an error, while template destinations
  like `{url}`, `<%= url %>`, `%GUIDE_URL%` are filled in at
  render time and stay clean), or raw HTML (`<a href>`,
  `<img src>`, `<object data>`, `<form action>`,
  `<blockquote cite>`) — and a `#fragment` that matches no heading in
  the Markdown file it points into (or in `SKILL.md` itself) warns
  instead of silently landing at the top; and
  every `` `scripts/…` `` / `` `references/…` `` / `` `assets/…` ``
  path mentioned in the body actually exists in the folder — and
  stays inside it, so the skill still works after being copied
  elsewhere — Windows-style `references\guide.md` paths resolve,
  `C:\…` absolute paths warn, a `[guide][g]` reference with no
  `[g]: …` definition is an error, and a `scripts/…` path inside a
  shell fence (```` ```bash ````, ```` ```sh ````, …) must exist
  because the agent will run it — including the bare filename after
  `cd scripts && python3 gone.py` (same line or later fence lines),
  `python3 -m scripts.gone` (module file or package; `-m scripts`
  needs `scripts/__main__.py`), and a subshell run
  `(scripts/gone.py)` — but a comment, an `echo` string, an
  existence-guarded optional file, a path under another root
  (`${PROJECT_ROOT}/scripts/…`, or any `scripts/…` after
  `cd /tmp`), and a file the command creates (`> scripts/out.txt`,
  `mkdir scripts/sub`, the destination of `cp`, `rm -f` cleanup)
  is not a bundled reference, and non-shell fences
  (```` ```python ````, ```` ```json ````, no language) showing a
  path are examples, not commands. Append `triggerkiln:ignore` to a
  line to exempt it from every check.
- no leftover `TODO` / placeholder text — including in a link
  title (`[guide](references/guide.md "TODO: fill")`); append
  `triggerkiln:ignore` to a line to exempt it — at least one
  copyable code example (an empty, whitespace-only, or
  comment-only fence and an empty `<pre>` do not count), a
  non-empty body, and a body under 500
  lines (move the rest to
  `references/`)

`test` compiles every bundled `.py` file in memory (nothing is
written into your skill folder), so a syntax error in a helper
script fails here instead of mid-task in front of a user. Pointing
it at a folder with no `SKILL.md` is an error, not a pass.

`lint` and `test` accept the skill folder, `.` from inside it, or
the `SKILL.md` file itself.

## Use it as an agent skill

`skills/trigger-kiln/` is a ready-made, self-contained skill (it
bundles `scripts/triggerkiln.py`, kept byte-identical by a test): copy
that folder into your agent's skills directory and it will lint
skills it creates or edits before calling them done. It dogfoods
clean — `python3 triggerkiln.py lint skills/trigger-kiln` reports no
findings.

## Known limits

- Frontmatter parsing is a deliberately small YAML subset
  (`key: value`, quotes including multi-line, folded `>` blocks,
  flow collections) — exotic YAML such as nested maps under
  `metadata:` is read shallowly, not validated.
- Trigger-quality checks are heuristics (length, "use when" phrasing);
  they catch empty descriptions, not subtly wrong ones. Only real
  usage tells you whether a skill triggers at the right moments.
- `test` compiles bundled `.py` scripts (including in hidden
  folders); it does not execute them, and non-Python scripts
  (`.sh`, `.js`, shebang files) are not syntax-checked. Running
  unknown skill code is your call, not a linter's.
- One skill folder per invocation; loop in your CI for a whole repo.
- Anchor checking is conservative: only heading slugs and explicit
  `id`/`name` anchors in Markdown targets are resolved
  (case-insensitively); text fragments (`#:~:text=…`), routes
  (`#/setup`), dotted renderer ids, and line anchors (`#L10`) are
  left alone, so a renderer-specific anchor can still be dead
  without a warning. Only `scripts/` / `references/` / `assets/`
  paths in backticks or command fences are existence-checked — a
  bare-prose path or a `tools/…` path is not: bare prose often
  names examples, conventions, or another project's files, and
  `tools/` is not a skill-spec folder, so flagging them would
  train users to ignore the linter. Backticks or a command fence
  are the "this file is bundled" signal.
- A citation-style `[Doe][jones]` with no `[jones]: …` definition
  is reported as an undefined reference, because in Markdown that
  is what it renders as; append `triggerkiln:ignore` to the line
  if the brackets are prose. The same dead target repeated on one
  line is reported once.
- Not a spec-conformance validator: name/folder mismatch and an
  over-1024 description are warnings here, unknown frontmatter keys
  warn instead of failing. For strict
  [agentskills.io](https://agentskills.io/specification) conformance,
  also run the official
  [skills-ref](https://github.com/agentskills/agentskills/tree/main/skills-ref)
  validator.

## How it compares

Checked 2026-12-25. The official validator asks "does it conform?",
the skills CLI asks "can it install?", TriggerKiln asks "will it
trigger, and do its links still work?" — they compose, not compete.

| | TriggerKiln | [skills-ref](https://github.com/agentskills/agentskills/tree/main/skills-ref) (official) | [anthropics/skills](https://github.com/anthropics/skills/tree/main/skills/skill-creator) skill-creator | [vercel-labs/skills](https://github.com/vercel-labs/skills) CLI |
|---|---|---|---|---|
| Job | Scaffold + lint + script compile check | Spec validation (self-described demonstration, not production) | Scaffold + validate + package | Install/distribute |
| Dead links / missing files / placeholders / trigger heuristics | Yes | No (validator checks frontmatter + name/folder) | No (its `quick_validate.py` checks frontmatter only) | No |
| Packaging / installing | No | No | Yes (`.skill` zip) | Yes (`npx skills add`) |
| Runtime | Python 3.9+, zero deps, single file, offline | Python 3.11+, install required (click, StrictYAML) | Python + PyYAML | Node.js ≥22.20 (`npx` fetch needs network) |
| CI | Exit 0/1/2, `--strict`, JSON | CLI validate | Script exit codes | Not a validator |

## Development

```bash
python3 -m unittest discover -s tests   # 77 tests
```

## License

MIT — see [LICENSE](LICENSE). Contributing:
[CONTRIBUTING.md](CONTRIBUTING.md); security:
[SECURITY.md](SECURITY.md); changes: [CHANGELOG.md](CHANGELOG.md).
