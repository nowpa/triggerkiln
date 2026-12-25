# Changelog

## Unreleased

- Repository infrastructure: Dependabot updates for GitHub Actions,
  CODEOWNERS, dependency review on pull requests, full-SHA action
  pinning, and a tag-driven release workflow that packages the zip,
  publishes its SHA-256 checksum, and attests build provenance.

## 0.2.2 — 2026-12-25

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
