# Changelog

## 0.2.6 — unreleased

- Added an original `docs/social-preview.png` (1280x640) for the
  repository social preview, plus an original terminal demo
  (`docs/demo.gif` / `docs/demo.png`, real broken/good example
  output) embedded with alt text in both READMEs; the
  Traditional Chinese README now covers usage, exit codes,
  checks, known limits, and CI like the English one.
- CI now tests Python 3.9 and 3.12 on Ubuntu, Windows, and
  macOS (six jobs, all required by branch protection; the
  macOS dogfood perf budget is per-version — 30s on 3.12,
  45s on 3.9, worst measured 23.8s and 26.3s on the shared
  Intel runners).
- CodeQL triage: the Homebrew API/bottle domain check now
  validates the exact URL host instead of a substring, and
  dangerous-command / download-exec scanning caps any single
  line at 20,000 chars (the body/guide `line-too-long` guard
  extended to bundled scripts), so a megabyte single line
  cannot hang the linter. Remaining ReDoS alerts are bounded
  by the existing line-length and bracket-count guards on a
  local, offline CLI; clear-text logging/storage alerts are
  false positives (findings are secret-redacted before any
  output; the test fixture writes synthetic shapes to a temp
  dir) — each dismissed with that reason recorded.
- Marketplace readiness validated (unique name, 121-char
  description, Feather icon/color branding, composite step
  simulated locally); listing itself happens with a release
  through the Marketplace UI, not before.

- Grant and command checking now share one generic
  classifier on both surfaces (allowed-tools, hooks,
  body fences, guides, bundled scripts): wrappers and
  runners are peeled with flag arity (attached,
  combined, boolean, and positional forms), container
  exec/run is graded (a read-only, no-network,
  auto-removed run stays clean; privileged, host-mount,
  and exec forms flag), and exact destructive,
  download-and-execute, inline-code, package-runner,
  and secret-injecting forms flag without a wildcard.
  Scoped read-only grants (`git status:*`,
  `gh pr view:*`, `jq:*`, `Read(references/**)`,
  `GIT_PAGER=cat`) stay clean; unknown scoped
  wildcards are default-deny.
- Registry, CA, proxy, and endpoint reconfiguration is
  validated per ecosystem against official hosts on
  every surface: env assignments (including flag,
  fish/csh/nu, and scoped forms), config-file flags,
  `config set` with flags before the key, direct
  VCS/URL installs, bare conda channels, and the
  contents of bundled manifests and lockfiles
  (requirements, uv.toml, go.mod, environment.yml,
  package/Cargo/Gem/composer/poetry/uv lockfiles,
  nuget/cargo config). Official values, named official
  indexes, trusted-host with a port, system CA paths,
  vendored cargo sources, and security-hardening
  values stay clean.
- Write grants, bundled auto-exec config, and shell
  writes share one manifest/persistence name set
  (including glob and brace forms, agent instruction
  files, lockfiles, and relative persistence paths);
  `.env.example` templates and nested
  `sub/.vscode/tasks.json` stay clean. Write+exec
  pairing covers wrappers, Rscript/julia, stdin
  execution, dd/sed writes, and local artifact
  installs.
- Referenced guides are discovered through bare and
  nested wiki links and globs, in addition to Markdown
  and HTML links, and scanned for dead references and
  dangerous commands.
- GitHub Action and pre-commit hook definitions ship
  in-tree (pre-commit/local install only; no PyPI
  package). Release guards verify the tagged SHA's
  CI/CodeQL success, zero open code-scanning alerts,
  CHANGELOG/CITATION dates, the exact zip allowlist,
  and refuse to clobber an existing release.
- Competitor star counts checked 2026-12-26 and
  re-checked on release day.

- Windows/macOS/Python 3.9 CI fixes: nested auto-exec
  and manifest paths compare as POSIX on Windows,
  `init` accepts the macOS `/var`/`/tmp`/`/etc` system
  aliases, and pathological script nesting is graded
  the same on every Python version. macOS CI is pinned
  to `macos-26-intel` and required by branch protection.

- Tests: 105.

## 0.2.5 — 2026-12-25

- Commands that change directory first are checked where they
  actually run: `cd scripts && python3 gone.py`,
  `pushd references && cat guide.md`, a `cd scripts` line followed
  by `python3 gone.py` on later fence lines, `./gone.sh`, and a
  stdin redirect (`python3 - < input.txt`) are
  `missing-referenced-file` errors when the file never shipped.
  An explicit `scripts/…` path after `cd scripts` resolves from
  there (`scripts/scripts/…`); `$CLAUDE_SKILL_DIR/scripts/…` still
  names the skill root, and `cd /tmp` (or any non-bundled folder)
  makes later paths someone else's files, not bundled references.
  `make test`, `python3 -c …`, an output argument
  (`python3 run.py output.json`), a template name, and an
  existence-guarded file stay clean.
- `python3 -m scripts.gone` needs `scripts/gone.py` or a package
  (`scripts/gone/__init__.py` / `__main__.py`); `python3 -m
  scripts` needs `scripts/__main__.py` — an `__init__.py` alone
  does not run. Flags before `-m` and `uv run python -m …` are
  recognised; a stdlib module (`-m http.server`) stays clean.
- Creation contexts are no longer false positives: a redirect
  target (`> scripts/out.txt`), `mkdir`/`touch`/`tee` paths, the
  destination of `cp`/`mv`/`ln`, and `rm -f` cleanup are files
  the command makes or removes, not bundled references — while a
  `cp` source, a bare `rm`, and a stdin redirect input are still
  checked. An `echo` string stays clean even with `;` or `|`
  after it, and the command after that pipe
  (`echo x | xargs python3 scripts/gone.py`), a command
  substitution (`echo $(scripts/gone.py)`), and a subshell run
  (`(scripts/gone.py)`) are checked.
- An empty, whitespace-only, or comment-only fenced block and an
  empty `<pre>` no longer count as the copyable example; they
  warn `no-example` like a body with no code block at all.
- `--format json` on a bad path (or an unreadable `SKILL.md`)
  prints a JSON `io-error` finding on stdout in the usual schema
  and still exits `2`, instead of leaving CI parsers an empty
  stream; the markdown format keeps the message on stderr.
- Tests: 77.

## 0.2.4 — 2026-12-25

- Tag-specific HTML destinations are existence-checked like
  `<a href>`: `<form action>`, `<button formaction>`,
  `<blockquote cite>` / `<q cite>` / `<del cite>` / `<ins cite>`,
  table `background=`, and `longdesc=`. The same attribute on a
  `<div>` is framework state, not navigation, and an empty or
  pure-fragment form action (submit to this page) stays clean.
- Wrapped reference uses are checked: `[guide]` / `[g]` split
  across lines (including inside a blockquote) and a shortcut
  image `![alt]` with no definition are `undefined-reference`
  errors instead of linting clean. A definition inside a list
  item (`- [g]: references/guide.md`, numbered too) registers
  document-wide as CommonMark renders it, instead of
  false-positiving as undefined — and its destination is still
  checked.
- Template destinations stay clean: `{url}`, `<%= url %>`,
  `%GUIDE_URL%`, `$GUIDE_URL`, brace/alternation forms
  (`references/{a,b}.md`, `scripts/a.py|scripts/b.py`) are filled
  in at render time, not dead files.
- Two-level-parenthesis destinations
  (`references/a(b(c)).md`) are checked instead of truncating at
  the first `)` and linting clean.
- The same finding repeated on one line is reported once;
  different lines stay separate.
- Repository infrastructure: code of conduct and support guide;
  CI now runs once per pull request instead of duplicating push and
  pull-request runs, with job timeouts and checkout credentials not
  persisted; Dependabot groups minor/patch action updates.
- Tests: 72.

## 0.2.3 — 2026-12-25

- Dead anchors warn: a `#fragment` matching no heading (or explicit
  `id`/`name`) in `SKILL.md` or the Markdown file it points into is
  a `dead-anchor` warning; a pure `[x](#setup)` link is no longer
  misreported as an empty destination. Text fragments, routes,
  dotted renderer ids, and line anchors stay unchecked.
- A `TODO:` in a link title (`[guide](references/guide.md
  "TODO: fill")`, inline or reference-style) is a placeholder
  warning; a title about TODOs stays clean.
- `<object data="assets/spec.pdf">` is existence-checked like
  `<img src>`; `data=` on other tags is not a destination.
- `triggerkiln:ignore` now exempts its line from every check
  (links, script references, anchors, references), as documented —
  previously only placeholders honoured it.
- Only shell fences are treated as commands: a `scripts/…` path in
  a python/json/yaml/no-language fence is an example. Inside a
  shell fence, comments, `echo` strings, existence-guarded
  optional files, and paths under other roots
  (`${PROJECT_ROOT}/…`, `$HOME/…`) are not bundled references;
  `$CLAUDE_SKILL_DIR/…` still is.
- Multi-line YAML values parse: a quoted description wrapped over
  two lines and flow collections (`allowed-tools: [` … `]`) are
  legal, not `invalid-description`/`invalid-frontmatter`.
- Missed-breakage round: an unpaired backtick no longer blanks
  later paragraphs; double-backtick, `<code>`, and `<pre>` script
  references are checked, as are `../` escapes and literal
  absolute/home paths quoted as the skill's files; indented list
  continuations are prose, not code; unclosed fences/comments
  warn; directory/empty/non-executable reference targets are
  flagged; existence is exact-case (`Guide.md` ≠ `guide.md`) on
  every filesystem; a `%00` target is a finding, not a crash.
- `test` compiles `.py` files in hidden folders too and refuses
  non-regular files instead of hanging on a FIFO; `init` refuses
  a symlinked skill directory, not just a symlinked `SKILL.md`.
- The bundled skill copy now carries its own `LICENSE`, and the
  README points at the release zip + `.sha256`.
- Repository infrastructure: Dependabot updates for GitHub Actions,
  CODEOWNERS, dependency review on pull requests, full-SHA action
  pinning, and a tag-driven release workflow that packages the zip,
  publishes its SHA-256 checksum, and attests build provenance.
- Tests: 69.

## 0.2.2 — 2026-12-25

- Sync the bundled skill copy (`skills/trigger-kiln/scripts/`)
  with the 0.2.1 fix; no behaviour change. (This section and the
  0.2.1 section below correct an earlier changelog that credited
  the rename hint to 0.2.2 and omitted 0.2.1.)

## 0.2.1 — 2026-12-25

- Windows/macOS: a lowercase `skill.md` is now reported with the
  rename hint instead of linting clean — case-insensitive
  filesystems let `is_file()` open it, but Linux loaders and CI
  look for `SKILL.md` exactly. Caught by the first Windows CI run.

## 0.2.0 — 2026-12-25

- Renamed SkillKiln → TriggerKiln before first release: the old name
  was already taken by a same-domain GitHub project
  (ranadhir19/skillkiln). TriggerKiln had no GitHub/PyPI/npm/web
  collision at check time (2026-12-25). The `skillkiln:ignore`
  marker is still accepted alongside `triggerkiln:ignore`.

- Audit P1 round: `scripts/…` paths inside command fences
  (```bash) are checked like backticked references (documentation
  fences stay examples); `metadata:` nested `name:`/`description:`
  no longer override or substitute for the top level; invalid YAML
  descriptions (unterminated quote, `: ` in a plain scalar,
  unindented block content) are errors instead of passing; a
  `[guide][g]` reference with no definition is an
  `undefined-reference` error; `test` follows symlinked scripts
  instead of skipping them; an empty `name:`/`description:` is
  reported as missing, not non-string; `srcset` data URIs no
  longer false-positive as dead links; script references with
  `?query` resolve and template refs (`scripts/<name>.py`,
  `scripts/$tool.py`) are not missing files. Competitor table
  anchors skill-creator to anthropics/skills. Second audit round:
  invalid YAML in any key, quoted duplicate keys, nested-bracket
  and multi-line link destinations, HTML attributes containing
  `>`, command-form code spans and `$CLAUDE_SKILL_DIR/…` refs,
  comment-only bodies, `init` refusing to write through a symlink;
  legal forms no longer false-positive (framework `data-href` /
  `:href` bindings, template hrefs, escaped link destinations,
  link globs, `file.py:10:5` refs, YAML anchors/tags, loader keys
  `when_to_use`/`arguments`/`disallowed-tools`/`effort`, folded
  `>+` indicators, type parameters and TODO-as-topic prose).

- Four-line audit round: legal Markdown no longer false-positives
  (double-backtick/cross-line code spans, escaped links, nested-list
  and blockquote fences, TODO inside code/frontmatter, script refs
  with `#anchor`/`:line`/brace globs, quoted YAML values with
  trailing comments, `key : value`, quoted keys); missed breakage
  now caught (nested image-link outer target, empty `[]()`,
  next-line and blockquote reference definitions, multi-line HTML
  tags, `srcset`, symlink escapes, `file:`/`C:` absolute links,
  non-string YAML name/description, case-mismatched keys,
  unmatched script globs, `./scripts/…` refs). Pathological
  bracket lines no longer hang the linter. `test --format json`
  always emits JSON. `test` skips `.venv`/`node_modules`/hidden
  folders and unreadable SKILL.md fails. `init` rejects Windows
  reserved names and over-long descriptions. The bundled dogfood
  skill now carries `scripts/triggerkiln.py` (sync-tested). README
  gained an honest comparison table and spec-conformance limits.
  Tests: 55.

- Link-form rehearsal: reference-style links (`[guide][g]` plus its
  `[g]: …` definition, collapsed and shortcut forms) and raw-HTML
  `<a href>` / `<img src>` destinations are now checked like inline
  links (was: dead ones linted clean); links inside `~~~` fences and
  longer ```` ```` ```` fences are examples, not dead links (was:
  false errors), a `~~~` block counts as the copyable example, and
  destinations with balanced parentheses (`references/my(1).md`)
  resolve instead of truncating at the first `)`.

- Encoding/portability rehearsal: a UTF-16/UTF-32 or otherwise
  non-UTF-8 `SKILL.md` is now an `invalid-encoding` error with a
  re-save hint (was: misleading "no frontmatter", or undecodable
  bytes silently replaced and linted clean); Windows-style
  `references\guide.md` links and `scripts\run.py` references
  resolve and are checked (was: false dead-link / not checked),
  `C:\…` absolute links warn instead of passing as a URL scheme,
  `..\` escapes are caught, and a lowercase `skill.md` gets a
  rename hint. Reports are written as UTF-8 so CJK/emoji findings
  cannot crash a legacy Windows console.

- First-contact paths fixed: `lint .` inside a skill no longer
  invents a folder-name mismatch, `lint`/`test` accept the
  `SKILL.md` file itself, and wrong paths explain what to pass.
- `init` no longer tracebacks when the target is blocked by a file
  (clean exit 2), and a `--description` containing `:`, `#`, quotes,
  or newlines is quoted so it cannot corrupt the frontmatter.
- `test` on a folder without `SKILL.md` fails instead of
  false-green, and compiles scripts in memory instead of writing
  `__pycache__` into the skill folder.

- Lint no longer false-positives on legal skills: BOM frontmatter,
  YAML trailing comments, link titles / `<angle>` destinations /
  `%20` / anchors, example links inside code blocks, HTML tags,
  "Use for …" and CJK trigger descriptions, glob references, and
  loader frontmatter keys (`argument-hint`, `model`, …).
- Lint now catches what it used to wave through: an empty body is
  an error, duplicate frontmatter keys warn, and links or script
  references pointing outside the skill folder are errors (they
  break when the skill is copied).


- `init` scaffolds a compliant SKILL.md skeleton.
- `lint` validates frontmatter, trigger description quality, dead
  links, missing referenced files, and leftover placeholders.
- `test` byte-compiles every bundled Python script as a smoke test.
- Markdown and JSON reports; exit codes 0/1/2 for CI.
