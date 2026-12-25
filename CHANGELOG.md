# Changelog

## 0.2.6 — unreleased

- Round 24 (A/B/C NO-GO residuals, paired tests):
  scoped-wildcard grants are default-deny — only a
  read-only allowlist (`git status:*`, `gh pr view:*`,
  `jq:*`, `ls:*`, interpreter+script-path) stays clean;
  unknown tools, runner-unknown subcommands, editors,
  and whole-tool wildcards flag. Editor config/script
  flags, functional env (HOME/PYTHONBREAKPOINT/
  JAVA_HOME/GEM_HOME/GIT_TRACE/TMPDIR/DOCKER_CONFIG),
  git config keys parsed as tokens (includeIf,
  credential.*.helper, submodule.*.update, difftool/
  mergetool/gpg/http.proxy, empty sslVerify), and
  inline interpreters (julia/groovy/swift/guile/racket/
  R/octave, node --print, clustered -Bc/-ne) flag on
  grant and body surfaces from one classifier. Registry
  values validate per ecosystem against one official
  host table (official pip config/trusted-host multi-
  value/system-CA paths stay clean; strict-ssl/CA/
  conda/sslVerify/proxy/GONOSUMDB reconfiguration,
  .cmd/.exe/quoted tools, and scope registries flag).
  Write/bundled share the registry-config name set
  (.condarc/nuget.config/.cargo/config/.gemrc/.pypirc/
  pip.ini and extensions); bare Enter/ExitPlanMode flag;
  nested `sub/.vscode/tasks.json` write stays clean.
- Round 23 (A/B/C NO-GO residuals, paired tests): grant
  checking is one generic normalization (tokenize, strip
  quotes/path prefixes/.exe, peel wrappers with flag
  arity, collect env assignments at any prefix position,
  classify the real tool) instead of per-spelling regexes.
  Write+exec covers skill-dir variables, deno/bun/poetry/
  mise runners, `python3 --`, call operators, backslashes,
  case, and hook commands; PowerShell space wildcards and
  path-prefixed/quoted tools flag; runner subcommand
  wildcards (cargo/go/deno/nix/mise/task), exact exec
  flags (fd -X, find -ok, tar -I, curl -K, rsync -e,
  scp -S, ssh -F, bat/man/delta --pager, fzf --preview),
  and env injection (PATH/PAGER/EDITOR/LESSOPEN/
  JAVA_TOOL_OPTIONS/OPENSSL_CONF/CURL_HOME/WGETRC/
  PIP_INDEX_URL/RUSTC_WRAPPER/MAKEFLAGS/…) flag, while
  `git status:*`, `gh pr view:*`, `jq:*`,
  `Read(references/**)`, `rg --pre-glob`, and
  `GIT_PAGER=cat`/`less -R` stay clean. Registry checks
  require an exact official-host boundary
  (`pypi.org.evil.com`, `pypi.org@evil.com` flag;
  `HTTPS://PYPI.ORG`, trailing dot, uv `--index`/
  `--default-index`/`--find-links` official stay clean)
  and config persistence (`npm/pip/yarn config set`)
  flags. Wiki basename-with-extension, table `\|`
  alias, C++ attributes with arguments, and short
  interwiki stay clean; placeholder topic forms
  (`Detect {{placeholder}}`, `XXX-rated`), bash-test/
  `foo$bar`/template-href named arguments, and
  `argument-hint: [file]` stay clean.
- Round 22 (A/B/C residuals): PowerShell/wrapper/runner
  `:*` grants and exact exec flags (rg --pre, fd -x,
  gh alias --shell, git grep pager) flag; write+exec
  covers env/timeout/uv-run wrappers and skill-dir
  write paths; MCP legal grants
  (`mcp__github__search`) stay clean; wiki namespaces/
  interwiki/C++ attributes/bash tests/escaped links/
  Obsidian basenames and keyboard notation
  (`[Ctrl][C]`) stay clean; registry backtick paths
  match link/fence forms; official pip/yarn registries
  stay clean, plain-http registry and non-official
  bun/gem/dotnet registries flag; lorem topic verbs
  (Check/Scan/Find/Remove) stay clean.

- Rounds 20–21 (A/B/C NO-GO residuals, paired tests):
  every `Tool(:*)`/`Tool(**)`/`Tool(?:*)` grant flags
  (scoped forms like `PowerShell(Get-ChildItem:*)`,
  `Skill(review:*)`, `WebFetch(domain:example.com:8080)`,
  `CronCreate(0 9 * * *)` stay clean); bare read-only
  tools (Read/Grep/Glob/WebSearch) stay clean while bare
  state-changing tools warn; write grants to auto-exec
  config (.mcp.json/.envrc/devcontainer/.codex),
  `tar:*`/`curl:*`/`git log:*` flag-appending grants,
  Windows-env credential paths, and `**/.env`-style
  grants flag. License file paths (`docs/LICENSE.txt`,
  `licenses/MIT.txt`, `(LICENSE)`, `LICENSE,`) must
  resolve inside the skill; `see LICENSE.` and
  `LicenseRef-*` stay clean. Shebang `env -i/-u/--chdir/
  -Spython3`, `pythonw`, and `uv run --script` forms are
  recognised. Named arguments are prose-only: fenced/
  inline code, math, shell-assigned, defaulted, and
  JSON-Schema/Mongo `$` keys stay clean, undeclared
  prose `$target` warns, `$1` is the first declared
  argument. Hook prompt/statusMessage text no longer
  reads as structure; wrong-case/typo/match-all matchers
  and empty hook values warn; plain `curl … | sh` in a
  hook command still flags. Write+exec cross-grants
  cover globs, NotebookEdit, `uv run`/`env`, `.ts`,
  quoted/`//` paths, and hook commands. Real fence
  languages (typescript/javascript/rescript/…) are not
  shell typos (`bashh` still warns); adjacent bracket
  notation (`[A♠][K♠]`, `[STR][DEX]`) and indexing
  (`df[["name"]]`, `[[nodiscard]]`, `[[ -f ]]`) stay
  clean while `[guide][g]`/`[[missing]]` still error.
  Variable expansion is budgeted (no exponential blowup,
  no `re.sub` back-reference crash), globstar repeats
  collapse, referenced-file checks are memoised, walks
  are entry-budgeted, and report label/detail/file text
  is ANSI/bidi/surrogate-cleaned and Markdown-escaped.
  GitHub Action + pre-commit hook definitions and
  `pyproject.toml` (pre-commit/local install only; no
  PyPI package) ship in-tree (103 tests then).

- Round 20 (A/B/C NO-GO residuals): bare/wildcard
  `PowerShell`/`CronCreate`/`Monitor`/`Skill(*)`/
  `Agent(*)`/`WebFetch(domain:*)` and `mcp__*__*` grants
  flag, while `WebFetch(domain:example.com:8080)` stays
  clean (host:port is not a scheme); named body arguments
  (`$target`) need an `arguments:` declaration;
  backticked `license:` is an error; hook event/type/enum
  case and non-positive/non-numeric hook `timeout:` warn;
  escaped-quote frontmatter keys parse; direct execution
  from `allowed-tools`/`hooks` gets the same +x/shebang
  checks as body fences, with a full shebang language
  matrix and unknown `env` interpreters flagged; nested
  `usercustomize.py`/`package.json` are auto-exec config;
  extensionless Python-shebang files are compile-checked
  by `test`; wildcard script-path, write+exec cross,
  directory-wide, `PYTHONPATH`/`NODE_PATH`/classpath,
  PHP `auto_prepend_file`, and `uv --with`/`--project`
  grants flag. False-positive fixes: inline math is
  masked and ChordPro `[Am][G]` / concentration
  `[Na+][Cl-]` / PGN tag pairs are not undefined
  references; legitimate RTL marks (LRM/RLM/ALM) stay
  clean while bidi overrides still warn; Stripe
  test-mode keys, decorative empty-alt images, lone
  backticked identifiers, bibliography citations, and
  removed-flag history (`--check-overlap` was removed)
  stay clean. Report output strips ANSI/control/bidi
  injection and escapes Markdown table/HTML breakers.
  CI gains a bundled-copy byte-compare and a 10s
  dogfood performance budget. Competitor stars
  re-checked live 2026-12-26 (agnix 531★, alint 176★ —
  README/CHANGELOG/QUEUE unified).

- Rounds 17–19 (A/B/C paired audits): single-quote
  concatenation substitution, placeholder/secret shapes
  (Discord/Twilio/Doppler/Vault/…; AWS documentation example
  and env-without-fallback stay clean, env fallback secrets
  flag), SSRF bare `//host`/percent-encoded/IPv6 hosts,
  checksum semantics (cross-line verification only gates
  execution under `set -e`/`&&`; defined `EXPECTED` hash
  verifies, undefined or same-origin checksum does not),
  persistence writes (`$HOME/.bashrc`, `authorized_keys`,
  cron/systemd/agent config), clone `--upload-pack`,
  directory-copy taint, cross-file download state (shell,
  guide fence, and Python `urlretrieve`), wrapper/absolute
  allowed-tools grants, guide soft-context downgrade,
  block-prompt/headers hook parsing, UTF-16 secret scan,
  and release guards (CI/CodeQL-green + designated-date
  check, no `--clobber`, exact zip allowlist, CI init
  skeleton asserts exactly 6 warnings). Round 19:
  SSRF bare-host/IPv6-with-port/wildcard-nip.io hosts,
  negated checksum pipelines never verify (the
  `if ! …; then exit 1; fi` gate stays clean), clone
  attached `-c`/`-u` and `ext::` transports, wrapper
  long flags (attached and separated) in grants,
  download-exec and pipes, `LD_PRELOAD` from
  home/tmp and preload grants, credential-file
  persistence writes, and release guards
  (`actions: read` + `security-events: read`,
  push-on-main CI/CodeQL only, zero open
  code-scanning alerts, zip allowlist ignores
  directory entries).

- Round 16 (A/B/C paired audit): magick montage/compare/
  mogrify outputs and two-value options, clone flag values,
  curl/wget combined/attached output flags, heredoc content
  in body/guide/whole-tree scans, indented and `<pre>`
  download-then-execute in document order, pipe-to-shell
  variants (busybox/xargs/`|&`/php/pwsh/process substitution),
  checksum-verification scoping, taint through copy/base64/
  variable destinations, secret placeholders vs namespace/
  CDATA/YAML-tag variants, over-broad `allowed-tools`
  grants, guide HTML discovery, and bundled-script scope.

- Command fences: heredoc bodies are content, not commands;
  existence guards scope to their `&&` chain / `if…fi` block
  (`;` and `||` after a guard run unconditionally, cross-line
  guards work); download/clone/venv/`--output` destinations are
  creations; `cd` bare-file checks cover pwsh/jq/grep/deno/bun/
  cmd forms and more shell fence languages (dash/ksh/csh/nu/…);
  skill-dir variables resolve in Unix, PowerShell
  (`$env:CLAUDE_SKILL_DIR\…`), and cmd (`%CLAUDE_SKILL_DIR%\…`)
  forms; literal `DIR=scripts` assignments and path-splitting
  continuations resolve; indented command blocks are checked;
  directly-run scripts need +x and a usable shebang.
- References: `allowed-tools`/`hooks` script references, `@path`
  mentions, footnote definitions, CSS `url()`, meta refresh,
  `<base href>`, two levels into referenced guides (links resolve
  relative to the guide), and bundled scripts' own string
  references / `scripts.*` imports are checked. Directory,
  empty, FIFO, oversized, unreadable, non-UTF-8, and invalid-JSON
  link targets warn or error instead of passing on existence.
  Symlink escapes are caught through globs, module packages, and
  `SKILL.md` itself. Anchor slugs handle emphasis, reference
  links, multi-line setext headings, and GitHub duplicate
  suffixes; comment/`data-id` phantom anchors no longer count.
  Inline/reference/badge images no longer false-positive as
  undefined references.
- Frontmatter: typed values in string/bool fields, block-sequence
  and timestamp descriptions, `!!int` tags, undefined aliases,
  tab separation, indented duplicate keys, invalid nested
  `metadata:`, plain-scalar continuations with `: `, and YAML
  `\x` escapes (valid, previously rejected) are handled.
  Trigger phrasing covers imperative forms (Nutze/Gebruik/
  Utilisez…) and simplified Chinese; repetitive descriptions
  warn; emoji/zero-width padding does not count toward length.
- Placeholders: line-leading `TODO write …`, `TBD.`, lorem
  ipsum, `[insert … here]`, `{{placeholder}}`, `**TODO**`,
  `[TODO]`, HTML-comment and shell-fence TODOs, "Coming soon.",
  `Replace me`, 待補/待填, and `YOUR_TOKEN` names are caught,
  while TODO-handling topic forms stay clean.
- `test` cross-checks referenced files and frontmatter validity
  (no more `checked 0` false green), bounds symlink traversal,
  reports walk errors, catches compiler RecursionError, and
  `--format json` includes `checked`. Non-UTF-8 filenames no
  longer produce lone-surrogate JSON.
- `init` quotes the skeleton name (YAML-typed names like `123`
  lint clean), rejects newline/reserved names, refuses
  hardlinked targets, warns on weak `--description`, creates no
  empty `scripts/`, and prints a next-step command pointing at
  the actual script path.
- Pathological lines over 20,000 chars warn `line-too-long`
  instead of hanging; thousands of links lint in linear time.
  Invalid glob patterns are findings, not crashes.
- Examples/docs: `examples/good-skill` checker now really
  verifies CSV totals; the bundled skill documents its working
  directory and direct blob/raw links; README gains the full
  check-id list, exit-code and JSON-schema tables, release-zip
  verification steps, and an honest competitor table
  (vercel-labs/skills scaffold/config, skill-creator
  evals/benchmarks, openai/skills quick_validate). CI adds macOS.
- Audit round 7 (A/B/C static audits of the candidate):
  nested frontmatter containers (`effort: {level: high}`,
  `metadata` list-of-maps, deep duplicate keys/aliases/merge
  keys, quoted `metadata`/`hooks` scalars) no longer lint
  clean; `allowed-tools`/`hooks` reuse the body command
  scanner (skill-dir variables, quoted space paths, creation
  destinations, symlink escapes as errors) while
  `disallowed-tools` is not existence-checked; referenced
  guides get HTML/reference/fence/placeholder scanning with
  `file` attribution in JSON (`schema_version: 1` added);
  Windows `.\scripts\…` paths, escaped-space paths, and
  variable forms (`$DIR\…`, `${DIR:-scripts}/…`, `%F%`) are
  checked; creation destinations (tar/zip/ffmpeg/`--outdir`/
  `dd of=`/cp -t/…) and files created earlier in the fence
  (`touch`/heredoc/cp/curl) are not missing references, while
  guard negation, `else` branches, and `echo … | sh` run
  unconditionally; script-internal print/write/guard/regex/
  blacklist literals stay clean and `from scripts import x`,
  `os.path.join`, and `Path(__file__).parent` references are
  checked; footnote bare domains stay clean; TODO topic forms
  are consistent; legacy `skillkiln:ignore` works again;
  top-level `version`/`author`/`homepage` warn (move under
  `metadata:`); oversized SKILL.md/guide/compile inputs are
  capped instead of read whole; referenced JSON rejects
  NaN/Infinity/BOM and deep nesting without crashing.
- Audit rounds 8+ (A/B/C audits of the candidate): tool-spec
  unwrapping (`Bash(…)` commands, `Read`/`Edit` files, `Write`
  destinations, grep patterns), hooks `command:` chunks and
  flow-form event/danger checks, absolute/escaping references
  in allowed-tools/hooks, cross-line `&&`/`||` guards, quoted
  and double-slash guard paths, echo/printf redirect and
  pandoc `-o` creation, conditional/cwd-scoped creation with
  same-segment self-exemption removed, brace expansion in
  fences (templates in prose), root/`bin/`/`tools/`/`hooks/`/
  `docs/`/`templates/` references, shell-order variables,
  flow-bracket mismatch and plain-scalar indicators, guides in
  any folder (first 50 scanned, code spans/comments blanked),
  soft-prose downgrade for dead links, secret-shape errors
  with redacted details, dangerous fence commands, script/data
  URL and credential-URL warnings, documented argparse flags,
  trigger negation/over-broad/multilingual (Wenn/Quand/когда/
  כאשר/เมื่อ/…), `init` ancestor-symlink refusal and random
  exclusive temp file.
- Audit round 9 (A/B/C static audits, reproduced before
  fixing): secrets are never `triggerkiln:ignore`-suppressible
  and are scanned in every shipped text file (guides, assets,
  `.env`, vendor) with payment-key/Telegram/Basic-auth/
  token-URL/passphrase shapes; dangerous-command covers
  two-step download-then-execute (checksum-verified stays
  clean), `eval`/`source <(curl…)`, pipe-through-tee,
  base64-pipe-shell, long-flag `rm`, `Remove-Item`, `dd` to a
  disk, backtick and indented commands; over-broad
  `allowed-tools` (bare `Bash`/`Write`, `Read(**)`, `mcp__*`,
  wildcard interpreter) and incomplete hooks (`type: http`
  without `url:`) warn; YAML anchor/tag alone on a line and
  explicit-key duplicates parse; placeholder link destinations
  warn while bare domains/SCP/localhost stay external; bare
  `LICENSE-MIT`-style license files are checked; auto-exec
  config (Makefile/Dockerfile/conftest/`*.pth`/composite
  action/VS Code/mise/just/Taskfile, nested forms) warns;
  body token budget warns over ~60k chars; `.exe`/versioned
  interpreters and preload flag files (`node -r …`) are
  checked while inline-code argv is not; gitignore `*` no
  longer crosses `/`, nested/parent-repo ignore files and
  directory-negation semantics apply, `.gitattributes`
  last-match wins; nested SKILL.md/empty dirs/case-NFC
  collisions scan the whole tree; vendor scripts compile in
  `test` and `checked` counts successes; closing HTML tags
  are not absolute links; 68 check ids, AST-guarded against
  the README table with severity sets.
- Audit round 14 (A/B/C paired must-flag/must-clean):
  secret shapes cover quoted/JSON/XML/block-scalar keys,
  placeholder-prefix values, fragment/query tokens, and
  credential files by name, while identifier references and
  exact placeholders stay clean; download-then-execute is
  tracked across fences/guides/scripts/hooks with
  file-scoped checksum verification; interpreter/flag arity
  (fish, rg/grep/jq/yq, cat/wc, uv, magick, Select-String),
  YAML merge-key expansion, NFC labels/footnotes, gitignore
  character classes/escapes, nested auto-exec config, and
  over-broad allowed-tools variants are checked. Repo
  hygiene: README.zh-TW, ACCESSIBILITY.md,
  .well-known/security.txt, .github/labels.yml (mirrors the
  remote 17 labels), and the OpenSSF Scorecard workflow.
- Audit round 15 (A/B/C paired must-flag/must-clean):
  clone flag values are not positionals (`git clone
  --depth 1 <url>` clones into the repo basename, then
  running or `cd`-ing into it flags; `gh repo clone … --
  --depth 1` likewise); benign `echo hello | sh` stays
  clean while a quoted download-pipe piped to a shell
  flags; indented wrapper commands (`sudo curl … | sh`)
  and `<pre>`/`<code>` commands are checked like fences
  and inline code, in guides too (shortcut-reference
  guides included); download taint follows variable
  assignment (`F=x.sh; sh $F`) and archive extraction;
  `curl … | xargs sh` flags; `--jit`/`--without-jit` are
  boolean interpreter flags, not value flags; magick
  subcommand/generic option values (`-format %w`,
  `-geometry +5+5`, `-resize 50%`) are not input files,
  while bare inputs after `cd` are checked; hooks events
  SubagentStart/PermissionRequest/TaskCompleted/
  ConfigChange/WorktreeCreate/WorktreeRemove/Setup/
  Elicitation are known; local `.venv/`/`venv/`/
  `node_modules/` trees are not shipped files (secrets,
  auto-exec, nested-skill, and size scans skip them),
  while `vendor/` still is. Competitor star counts
  re-checked 2026-12-26 (agnix 531★, alint 176★, lintlang 159★; re-checked live 2026-12-26, release-day re-check still required).
- (103 tests then.)

- Tests: 104.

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
