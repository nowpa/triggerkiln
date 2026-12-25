# Contributing to TriggerKiln

TriggerKiln is a zero-dependency project (agent skill scaffolder and linter); there is
nothing to install.

## Run the tests

```bash
python3 -m unittest discover -s tests -v
```

Every behaviour change needs a test that locks it in, and a nearby
honest case that must keep working. Note the change under
`## Unreleased` in `CHANGELOG.md`, and keep `README.md` claims in
sync with what the code actually does — no claim without a test or a
runnable example behind it.

## Maintainer releases

Bump `__version__` in `triggerkiln.py` and the bundled skill copy,
move the `## Unreleased` notes in `CHANGELOG.md` under the new
version, run the full test suite, then push a matching `vX.Y.Z` tag.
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
