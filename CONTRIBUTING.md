# Contributing to TriggerKiln

TriggerKiln is a zero-dependency project (agent skill scaffolder and linter); there is
nothing to install.

## Run the tests

```bash
python3 -m unittest discover -s tests -v
```

Every behaviour change needs a test that locks it in, and a nearby
honest case that must keep working. Note the change under the top
`## X.Y.Z — unreleased` section in `CHANGELOG.md` (the date is
filled in on release day, never in advance), and keep `README.md` claims in
sync with what the code actually does — no claim without a test or a
runnable example behind it.

## Maintainer releases

One project per day (Asia/Taipei); only release on the
coordinator-designated date. Push `main` first, wait for CI
and CodeQL to complete green on that exact commit (cancelled
or queued runs do not count; CodeQL default setup is a
dynamic workflow, so the release guard checks code-scanning
analyses for the tagged SHA plus zero open CodeQL alerts),
then push the tag the same day.
The bundled skill's version-pinned blob/raw links 404 between
the `main` push and the tag; keep that window short and do not
announce until the tag and release exist. Bump `__version__` in `triggerkiln.py`,
sync the bundled skill copy byte-identical (`cmp`), date the
`## X.Y.Z — unreleased` section in `CHANGELOG.md` with the
release date, set `CITATION.cff` version and `date-released` to
match, re-check competitor star counts live, verify demo output
verbatim, dogfood `lint skills/trigger-kiln --strict`, run the
full test suite, then push a matching `vX.Y.Z` tag.
The release workflow re-runs the tests, verifies that the tag,
`--version`, and changelog section agree, packages the zip and its
SHA-256 checksum, attests the zip's build provenance, and creates
the GitHub release. Do not create the release by hand first.

## Bug reports

Open an issue with the smallest input that reproduces the problem,
the command or steps you ran, and what you expected instead. The
issue templates ask for exactly that.

By submitting a contribution you agree to license it under the MIT
License, the same license as this project (inbound = outbound).

## Maintainer rules

- A cancelled CI run is not a pass; re-run until it completes.
- Flaky tests get a root-cause fix, not a retry loop.
- Dependabot security updates: triage within 7 days (critical:
  48 hours). The project has no runtime dependencies; Dependabot
  covers GitHub Actions only.
- Exit codes (0/1/2) and the JSON `schema_version` are contracts;
  breaking either needs a major-version note in the changelog.
  Deprecated markers (e.g. `skillkiln:ignore`) are kept for at
  least one minor release after deprecation is announced.
- Support matrix: Python 3.9 and 3.12 on Ubuntu/Windows, 3.12 on
  macOS (CI). Only the latest release is supported (see
  SECURITY.md); older releases are end-of-life on the next release.
- AI-assisted contributions are welcome and must be disclosed in
  the pull request; the author remains responsible for the change.
- Release zips are built with `git archive` from the tagged
  commit (reproducible for a given commit) and carry a
  build-provenance attestation; verify with
  `gh attestation verify` as shown in the README.
