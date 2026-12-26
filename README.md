# TriggerKiln

[![CI](https://github.com/nowpa/triggerkiln/actions/workflows/ci.yml/badge.svg)](https://github.com/nowpa/triggerkiln/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/nowpa/triggerkiln)](https://github.com/nowpa/triggerkiln/releases)
[![License: MIT](https://img.shields.io/github/license/nowpa/triggerkiln)](LICENSE)

**Forge agent skills that actually trigger.** [繁體中文](README.zh-TW.md) An agent decides whether
to load your skill from its `name` and `description` alone, then
follows whatever files the body points at. TriggerKiln scaffolds new
skills and lints existing ones for the quiet breakage in between:
invalid names, trigger descriptions too vague to fire, dead links,
referenced scripts that were never copied, leftover TODOs, secret shapes, dangerous download-and-execute commands, and bundled auto-execution config.

Zero dependencies — Python 3.9+ standard library only (CI tests
3.9 and 3.12 on Ubuntu, Windows, and macOS; all six
jobs are required branch-protection checks). No network,
no telemetry, your files never leave your machine.

For `SKILL.md` agent-skill folders — the format used by
Claude Code skills and compatible agent-skill loaders
(Codex / Cursor-style skill folders included). It lints
the folder you ship, whichever loader reads it; it does
not install skills or talk to any registry.

```mermaid
flowchart LR
    A[name + description<br/>the trigger] --> B{TriggerKiln lint}
    C[body links + scripts<br/>dead refs, secrets] --> B
    D[allowed-tools + hooks<br/>over-broad grants] --> B
    B -->|exit 0| E[ship it]
    B -->|exit 1| F[fix the finding]
    B -->|exit 2| G[usage / IO error]
```

| You want to… | Run |
|---|---|
| Start a new skill | `python3 triggerkiln.py init my-skill` |
| Check a skill before shipping | `python3 triggerkiln.py lint path/to/skill` |
| Fail CI on warnings too | add `--strict` (warnings become exit 1; expect a first-run cleanup pass on existing skills) |
| Machine-readable findings | add `--format json` |
| Smoke-test bundled Python | `python3 triggerkiln.py test path/to/skill` |
| Compare triggers across skills | not shipped — `--check-overlap` is roadmap, see below |

## See it in 10 seconds

![Terminal demo: linting examples/broken-skill reports 3 errors and 4 warnings (invalid-name, description-too-short, no-trigger-phrasing, no-example, placeholder-left, dead-link, missing-referenced-file) and exits 1; linting examples/good-skill reports clean and exits 0.](docs/demo.gif)

Static version: [docs/demo.png](docs/demo.png) (same terminal
output, for readers who prefer no animation).

```bash
# A clone tracks the development branch; for a pinned version
# use a release zip below. There is no PyPI package — do not
# `pip install triggerkiln` (any such package is not this project).
git clone https://github.com/nowpa/triggerkiln.git
cd triggerkiln
python3 triggerkiln.py lint examples/broken-skill
```

```text
# TriggerKiln — examples/broken-skill

**3 error(s), 4 warning(s)**

| Severity | Line | Check | Detail |
|---|---|---|---|
| error |  | `invalid-name` | name `Broken_Skill` must be ASCII lowercase letters/digits separated by single hyphens (no leading/trailing hyphen or `--`), max 64 chars (agents match skills by this name) |
| warning |  | `description-too-short` | description has 16 effective chars (17 raw); under 40 rarely gives the agent enough signal to trigger |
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
zip plus its `.sha256` checksum:

```bash
# download triggerkiln-X.Y.Z.zip and .zip.sha256 from the release, then:
sha256sum -c triggerkiln-X.Y.Z.zip.sha256   # Linux
shasum -a 256 -c triggerkiln-X.Y.Z.zip.sha256   # macOS
# Windows PowerShell: Get-FileHash triggerkiln-X.Y.Z.zip -Algorithm SHA256
unzip triggerkiln-X.Y.Z.zip   # Windows: Expand-Archive triggerkiln-X.Y.Z.zip
cd triggerkiln-X.Y.Z
python3 triggerkiln.py lint examples/broken-skill
```

Release zips also carry a GitHub build-provenance attestation
(`gh attestation verify triggerkiln-X.Y.Z.zip --repo nowpa/triggerkiln`).

In CI (GitHub Actions; any runner with Python 3.9+ works
the same — the composite Action definition ships in-tree
at `action.yml`, not yet on the Marketplace; see
"Use it in CI" below):

```yaml
- uses: actions/checkout@v4
- name: Lint skills
  run: |
    git clone --depth 1 https://github.com/nowpa/triggerkiln.git /tmp/triggerkiln
    python3 /tmp/triggerkiln/triggerkiln.py lint path/to/skill --strict
```

Pin a release zip + SHA-256 (above) instead of cloning
`main` if you need a reproducible gate.

## Usage

```bash
python3 triggerkiln.py init my-new-skill            # scaffold ./my-new-skill/SKILL.md
python3 triggerkiln.py init my-new-skill --dir path/to/skills --description "Use when …"
python3 triggerkiln.py lint path/to/skill-folder    # validate a skill
python3 triggerkiln.py lint path/to/skill --strict  # warnings fail too
python3 triggerkiln.py lint path/to/skill --format json
python3 triggerkiln.py test path/to/skill-folder    # smoke-test scripts
python3 triggerkiln.py test path/to/skill --format json
python3 triggerkiln.py --version
```

(On Windows, use `python` or `py` if `python3` is not on PATH.)

`init` creates `./<name>/SKILL.md` in the current directory (or
under `--dir`) and nothing else. It refuses to overwrite an
existing `SKILL.md` (pass `--force`; symlinked or hardlinked
targets are refused even then) and rejects names agents cannot
match, including Windows reserved names. The generated skeleton
passes `lint` with no errors — exactly 6 TODO warnings until you
fill it in. A `--description` that is short, placeholder, or missing
trigger phrasing warns on stderr at creation time.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | Clean, or warnings only (`lint` without `--strict`) |
| 1 | Errors found; warnings under `--strict`; `test` failures including a missing `SKILL.md` |
| 2 | Usage/IO error: bad path, invalid `init` name, existing skeleton without `--force`, bad flags |

With `--format json`, stdout is one JSON object:
`{"schema_version": 1, "skill": <path as given>, "errors": n,
"warnings": n, "findings": [{"severity", "check", "detail",
"line", "file"}, …]}` — `line` is 1-based or `null`, and `file`
is the skill-relative source of the finding (`SKILL.md`, or a
referenced guide/script such as `references/guide.md`).
`test --format json` adds `"checked": n` (Python files
compiled), so a clean run that checked nothing is
distinguishable from one that checked ten; `test` has no
`--strict` flag (only `lint` does). IO failures keep the same
schema with a single `io-error` finding (`checked: 0` for
`test`).

`lint` checks:

- `SKILL.md` is UTF-8 (a UTF-16 file from a Windows editor, or
  undecodable bytes, is an error with a re-save hint — not a
  misleading "no frontmatter" or a silent pass), and the file is
  named `SKILL.md` exactly (a lowercase `skill.md` that works on
  Windows/macOS gets a rename hint before Linux CI rejects it)
- frontmatter exists, is closed, and has a valid `name`: ASCII
  lowercase letters/digits separated by single hyphens (no
  leading/trailing hyphen, no `--`), ≤64 chars, matching the
  folder name (mismatch is a warning)
- `description` present and says *when* to use the skill — that
  text is the trigger. Length is counted on `description` +
  `when_to_use` combined: under 40 *effective* chars (CJK counts
  triple; emoji, zero-width, and punctuation padding do not
  count) warns, and over 1024 combined chars warns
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
  every `` `scripts/…` `` / `` `references/…` `` / `` `tools/…` ``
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
  body line to exempt that line from the body checks (it does not
  affect frontmatter or whole-skill checks; the marker is
  case-sensitive, and the pre-rename `skillkiln:ignore` is still
  accepted as a deprecated alias). The scan also covers
  `allowed-tools`/`hooks` script references, `paths:` globs,
  heredoc bodies (content, not commands), existence-guard scope
  (`[ -f x ] && run x` is optional; `; run x` and `|| run x` are
  not), download/clone/venv creation destinations, `@references/…`
  mentions, footnote definitions, CSS `url()`, meta refresh, and
  two levels into referenced Markdown guides (any folder, first
  50) plus bundled scripts' own string references and
  `scripts.*` imports.
- no leftover placeholder text: `TODO:`/`FIXME:` (including in a
  link title, an HTML comment, a shell-fence comment, and the
  description/`when_to_use`), line-leading `TODO write …`,
  `TBD.`, lorem ipsum, `[insert … here]`, `{{placeholder}}`,
  `<your-name>`, `**TODO**`, `[TODO]`, "Coming soon." on its own
  line, `Replace me`, 待補/待填, and `YOUR_TOKEN`-style names in
  command fences — while a finished skill *about* TODO handling
  (`## TODO: handling`, "flag TODO: comments", `` `TODO:` `` in
  backticks) stays clean; put teaching examples in backticks or a
  fence, or append `triggerkiln:ignore` to the line
- at least one copyable code example (an empty, whitespace-only,
  or comment-only fence and an empty `<pre>` do not count), a
  non-empty body, and a body of at most 500 lines (exactly 500 is
  clean; only body lines count — move the rest to `references/`)
- frontmatter types: `license: 123`, `model: [opus]`,
  `user-invocable: "false"`, a block-sequence or timestamp
  description, `!!int`-tagged values, undefined aliases, tab
  separation, duplicate keys (including indented), invalid nested
  `metadata:` values, and plain-scalar continuations containing
  `: ` are findings, not silent passes. Description length counts
  `description` + `when_to_use` together, CJK characters count
  triple (roughly a word each), emoji/zero-width padding does not
  count, and under 40 effective chars warns

`test` compiles every bundled `.py`/`.pyw` file in memory
(nothing is written into your skill folder; `__pycache__`,
`.venv`, `venv`, `node_modules`, and `.git` are skipped, hidden
folders are not), so a syntax error in a helper script fails here
instead of mid-task in front of a user. It also cross-checks that
files the body references exist and are non-empty, and that the
frontmatter itself is valid — `checked 0` with a fence running a
missing script is a failure, not a pass. Lint warnings other
than `empty-referenced-file`/`link-to-directory` are not
reported by `test` (run `lint --strict` for those). Pointing it at a folder
with no `SKILL.md` is an error, not a pass. A symlinked script
file is compiled but flagged (it will not travel with the copy);
a symlinked folder escaping the skill is flagged and not walked.

`lint` and `test` accept the skill folder, `.` from inside it, or
the `SKILL.md` file itself.

## Check ids

All 68 rule ids `lint`/`test` can emit (severity varies by context for the `error/warning` rows: soft-prose or existence-guarded references, unreferenced symlinks, and footnote definitions downgrade to warnings; under `test`, `empty-referenced-file` and `link-to-directory` are upgraded to errors):

| Check | Severity |
|---|---|
| `absolute-link` | warning |
| `absolute-reference` | warning |
| `auto-exec-config` | warning |
| `bidi-control` | warning |
| `body-too-long` | warning |
| `body-too-thin` | warning |
| `bundled-junk-file` | warning |
| `case-collision` | warning |
| `compatibility-too-long` | warning |
| `dangerous-command` | warning |
| `dangling-symlink` | warning |
| `dead-anchor` | warning |
| `dead-link` | error/warning |
| `description-angle-brackets` | warning |
| `description-repetitive` | warning |
| `description-too-long` | warning |
| `description-too-short` | warning |
| `documented-flag-missing` | warning |
| `duplicate-frontmatter-key` | warning |
| `duplicate-reference-definition` | warning |
| `empty-body` | error |
| `empty-bundled-dir` | warning |
| `empty-image-alt` | warning |
| `empty-referenced-file` | warning |
| `excluded-referenced-file` | warning |
| `frontmatter` | error |
| `invalid-compatibility` | error |
| `invalid-description` | error |
| `invalid-encoding` | error |
| `invalid-frontmatter` | error |
| `invalid-frontmatter-type` | error/warning |
| `invalid-frontmatter-value` | error/warning |
| `invalid-metadata` | error/warning |
| `invalid-name` | error |
| `io-error` | error |
| `large-referenced-file` | warning |
| `line-too-long` | warning |
| `link-escapes-skill` | error/warning |
| `link-to-directory` | warning |
| `link-via-parent-folder` | warning |
| `missing-description` | error |
| `missing-name` | error |
| `missing-referenced-file` | error/warning |
| `missing-skill-md` | error |
| `name-dir-mismatch` | warning |
| `nested-skill-md` | warning |
| `no-example` | warning |
| `no-trigger-phrasing` | warning |
| `not-regular-file` | warning |
| `placeholder-left` | warning |
| `referenced-file-encoding` | warning |
| `referenced-file-invalid-data` | warning |
| `referenced-file-invalid-json` | warning |
| `referenced-file-unreadable` | warning |
| `script-does-not-compile` | error |
| `script-not-executable` | warning |
| `script-shebang` | warning |
| `secret-in-skill` | error |
| `skill-md-too-large` | error |
| `skill-too-large` | warning |
| `unclosed-comment` | warning |
| `unclosed-fence` | warning |
| `undefined-reference` | error/warning |
| `unicode-normalization` | warning |
| `unknown-fence-language` | warning |
| `unknown-frontmatter-key` | warning |
| `windows-reserved-name` | warning |
| `windows-unsafe-name` | warning |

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
  flow collections, anchors/aliases, `!!str` tags) checked against
  the agentskills.io specification as of 2026-12-25. Known loader
  keys beyond the spec's six fields (`model`, `hooks`,
  `when_to_use`, `allowed-tools`, …) are accepted silently —
  strict spec loaders reject them. Top-level `version`,
  `author`, and `homepage` are *not* loader keys and warn as
  unknown (move them under `metadata:`), as do other unknown
  keys. `disallowed-tools` references are not existence-checked
  (a forbidden command's file need not exist). Exotic YAML
  beyond the subset is read shallowly.
- Trigger-quality checks are heuristics (length, "use when" phrasing);
  they catch empty descriptions, not subtly wrong ones. Only real
  usage tells you whether a skill triggers at the right moments.
- `test` compiles bundled `.py`/`.pyw` scripts (including in
  hidden folders); it does not execute them, and non-Python
  scripts (`.sh`, `.js`, shebang files) are not syntax-checked.
  Running unknown skill code is your call, not a linter's.
  `script-not-executable`/`script-shebang` are POSIX-only checks.
- A single body line over 20,000 chars is skipped for link and
  reference checks with a `line-too-long` warning instead of
  hanging the linter, and dangerous-command scanning of any
  single line (body, guide, or bundled script) is capped at
  its first 20,000 chars for the same reason; lines with over 200 `[` skip the
  reference-link scan. Referenced-guide scanning goes two levels
  deep (first 50 guides); script string-reference scanning skips comments,
  docstrings, and write-mode opens, and does not resolve
  f-string templates or sibling imports. TODO markers inside
  bundled scripts are not scanned. Unreferenced bundled files
  are not reported as orphans.
- Thinner checks, one line each: `empty-image-alt` warns on
  `![](…)`; `unknown-fence-language` flags near-miss shell
  fence languages; `line-too-long` skips pathological lines;
  `bidi-control` flags Trojan-Source controls;
  `unicode-normalization` flags NFC/NFD-only path matches;
  `excluded-referenced-file` flags gitignore/export-ignore
  exclusions; `large-referenced-file` caps guide/data scans;
  `documented-flag-missing` compares body flags to argparse;
  `auto-exec-config` flags bundled lifecycle config.
- One skill folder per invocation; loop in your CI for a whole repo.
- Secret scanning is high-confidence shapes only (GitHub/AWS/API
  and payment keys, Telegram/Basic-auth/JWT shapes, private-key
  blocks, credential assignments, token-bearing URLs) across
  every shipped text file — SKILL.md, guides, scripts, `.env`,
  vendor — and is never suppressed by `triggerkiln:ignore`
  (neither is `bidi-control`); it is not a general secret
  scanner and cannot see split/obfuscated credentials.
  Dangerous-command scanning covers fences, inline code,
  indented blocks, guides, and bundled scripts (download-then-
  execute, pipe-to-shell, root deletes); a checksum-verified
  download is clean. Documented-flag checking covers argparse
  `add_argument` flags on lines naming the script. Empty image
  alt text warns (`empty-image-alt`); alt-text *quality*,
  license SPDX validity, and description/body semantic
  agreement are not checked. Bundled binaries/archives are not
  inspected beyond existence/size. Auto-execution config
  bundled in the folder (Makefile, Dockerfile, conftest.py,
  `*.pth`, composite `action.yml`, `.vscode/tasks.json`,
  `.claude/` settings/commands, mise/just/Taskfile, hooks
  dirs) warns as `auto-exec-config`. Over-broad
  `allowed-tools` grants (bare `Bash`/`Write`, `Read(**)`,
  `mcp__*`, wildcard interpreter grants) warn. Grants are
  normalized before judging — wrappers (`nice --adjustment`,
  `timeout --signal`, stacked `sudo nice …`), runners
  (`cargo build:*`, `deno run:*`, `nix shell:*`), env
  injection at any prefix position (`FOO=1 LD_PRELOAD=…`),
  exact exec flags (`fd -X`, `curl -K`, `bat --pager`), and
  write+exec pairs across skill-dir variables/hooks flag;
  scoped forms (`git status:*`, `gh pr view:*`, `jq:*`,
  `Read(references/**)`, `GIT_PAGER=cat`) stay clean.
  Policy, stated plainly: an exact transparent command
  is judged by what it does, not by its spelling —
  root/home recursive deletes and download-and-execute
  flag, an ordinary exact `rm build/output.tmp` or
  `chmod +x scripts/run.py` does not. `git branch:*`
  flags as a scoped grant because appended flags can
  delete branches (`-D`); an exact `git branch --list`
  stays clean.
- Anchor checking is conservative: only heading slugs and explicit
  `id`/`name` anchors in Markdown targets are resolved
  (case-insensitively); text fragments (`#:~:text=…`), routes
  (`#/setup`), dotted renderer ids, and line anchors (`#L10`) are
  left alone, so a renderer-specific anchor can still be dead
  without a warning. Paths in backticks or command fences are
  existence-checked whatever folder they name (`scripts/`,
  `references/`, `assets/`, `tools/`, `hooks/`, `docs/`, `bin/`,
  `templates/`, or a bare root filename run by an interpreter);
  a bare-prose path is not: bare prose often names examples,
  conventions, or another project's files. Backticks or a command
  fence are the "this file is bundled" signal. Optional/soft
  prose context ("when present", "if it exists", "otherwise
  skip", 若存在…否則略過, "don't edit", 舊版已移除) downgrades a
  missing reference to a warning, not silence — `--strict` still
  fails on it, by design. A footnote definition
  that is plain prose (not a path or URL) is likewise not
  checked; bare domains (`example.com/guide`) are treated as
  external, not as dead local links.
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

Checked 2026-12-26. The official validator asks "does it conform?",
the skills CLI asks "can it install?", TriggerKiln asks "will it
trigger, and do its links still work?" — they compose, not compete.

| | TriggerKiln | [skills-ref](https://github.com/agentskills/agentskills/tree/main/skills-ref) (official) | [anthropics/skills](https://github.com/anthropics/skills/tree/main/skills/skill-creator) skill-creator | [vercel-labs/skills](https://github.com/vercel-labs/skills) CLI |
|---|---|---|---|---|
| Job | Scaffold + lint + script compile check | Spec validation (self-described demonstration, not production) | Scaffold + validate + package + evals/benchmarks + description optimization | Install/distribute + scaffold template + config validation |
| Scaffold | Yes (`init`, 0-error skeleton, 6 TODO warnings) | No | Yes | Yes (`npx skills init`, template only) |
| Dead links / missing files / placeholders / trigger heuristics | Yes | No (validator checks frontmatter + name/folder) | No (its `quick_validate.py` checks frontmatter only; trigger quality is measured by running evals, not statically) | No (`npx skills config` validates its own YAML config, not a skill) |
| Packaging / installing | No | No | Yes (`.skill` zip) | Yes (`npx skills add`) |
| Runtime | Python 3.9+, zero deps, single file, offline | Python 3.11+, install required (click, StrictYAML) | Python + PyYAML | Node.js ≥22.20 (`npx` fetch needs network) |
| CI | Exit 0/1/2, `--strict`, JSON | CLI validate | Script exit codes | Not a skill validator |

[openai/skills](https://github.com/openai/skills) (now
deprecated upstream) ships its own
skill-creator with `init_skill.py` scaffolding and a
`quick_validate.py` frontmatter validator (PyYAML; five allowed
fields, no `compatibility`) — the same frontmatter-only scope as
Anthropic's, and likewise no dead-link or placeholder checks.
Direct linters also exist. Selected direct-linter star
counts checked 2026-12-26 (re-checked on release day; stars
move; this is a selection, not a census):
[agent-sh/agnix](https://github.com/agent-sh/agnix)
531★ (broad agent-config linter: LSP, autofix, SARIF — wider
than skills alone),
[agent-ecosystem/skill-validator](https://github.com/agent-ecosystem/skill-validator)
283★ (spec validation plus link/reference checks),
[thedaviddias/skill-check](https://github.com/thedaviddias/skill-check)
196★, [alint-dev/alint](https://github.com/alint-dev/alint)
176★, [hermes-labs-ai/lintlang](https://github.com/hermes-labs-ai/lintlang)
159★, [skillland-io/skills](https://github.com/skillland-io/skills)
158★, [stbenjam/skillsaw](https://github.com/stbenjam/skillsaw)
80★,
[skillland-io/skill-validator](https://github.com/skillland-io/skill-validator)
71★,
[William-Yeh/agent-skill-linter](https://github.com/William-Yeh/agent-skill-linter)
12★, and
[ccorniuk/skill-lint](https://github.com/ccorniuk/skill-lint)
1★. TriggerKiln has no autofix, LSP, or SARIF output today;
its niche is trigger quality plus dead references, secret and
dangerous-command shapes, and auto-exec config in one
zero-dependency offline file. Scoped `Bash(tool args:*)`
grants are default-deny: only read-only allowlisted
tools/subcommands stay clean, and registry/CA/proxy
reconfiguration is value-validated against official
hosts (official config and system-CA paths stay clean). The vercel-labs/skills
CLI's `check`/`sync` and any telemetry
are registry/install-side concerns, not local skill linting.
TriggerKiln's static checks compose with all of the above: run it
in CI on every commit, and use evals to measure what static
analysis cannot.

## Roadmap

Recorded from user/friend feedback, not yet shipped and not
claimed above: trigger-collision / overlap checking across
a skills directory (a future `--check-overlap`; it does
not exist in the CLI today and passing it is a usage
error), per-skill token-budget reporting beyond the
60k-char `body-too-long` warning, `--target`
loader profiles, `--fix` for mechanical findings, and
packaging (PyPI/Homebrew) — each needs its own
design/false-positive budget before it lands. Cross-skill
collision and packaging are deferred, not silently absent.
The GitHub Action (`action.yml`) and pre-commit hook
(`.pre-commit-hooks.yaml`) definitions ship in-tree; the
Action is not yet listed on the GitHub Marketplace, and
`pyproject.toml` exists for pre-commit/local installs —
there is still no PyPI package (see the anti-impersonation
note above).

## Use it in CI

GitHub Action (composite, no Marketplace listing yet — pin
by tag or SHA; the v0.2.6 pins below resolve only once
that tag is published, use v0.2.5 until then):

```yaml
- uses: nowpa/triggerkiln@v0.2.6
  with:
    path: skills/my-skill
    strict: "true"
    # python-executable: python3   # default
# outputs: errors, warnings, exit-code
```

pre-commit (`.pre-commit-config.yaml`):

```yaml
- repo: https://github.com/nowpa/triggerkiln
  rev: v0.2.6
  hooks:
    - id: triggerkiln
      args: [skills/my-skill]
```

## Development

```bash
python3 -m unittest discover -s tests   # 105 tests
```

## License

MIT — see [LICENSE](LICENSE). Contributing:
[CONTRIBUTING.md](CONTRIBUTING.md); security:
[SECURITY.md](SECURITY.md); support: [SUPPORT.md](SUPPORT.md);
code of conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md);
changes: [CHANGELOG.md](CHANGELOG.md);
[繁體中文](README.zh-TW.md);
[accessibility](ACCESSIBILITY.md);
[security.txt](.well-known/security.txt) (repo copy; the
reporting channel is SECURITY.md). Label definitions live in
`.github/labels.yml` (sync to the remote is a maintainer step);
An OpenSSF Scorecard workflow runs at
`.github/workflows/scorecard.yml` (pushes to `main`, weekly,
branch-protection-rule changes) and publishes its SARIF to
code scanning; its findings are triaged like CodeQL's
(solo-maintainer items such as required approvers and
code-review counts are documented non-applicable, not
silently ignored).
