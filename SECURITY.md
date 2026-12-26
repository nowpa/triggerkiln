# Security policy

## Supported versions

Only the latest release is supported.

TriggerKiln is zero-dependency. It never executes the code it inspects and makes no network calls. A crafted input that
crashes it, hangs it, or injects markup/script into its output is a
security bug, not just a bug.

## Reporting a vulnerability

Please report privately through GitHub's private vulnerability
reporting: [report a vulnerability](https://github.com/nowpa/triggerkiln/security/advisories/new)
(the **Security** tab of this repository, then
**Report a vulnerability**; past advisories, if any, are listed
at <https://github.com/nowpa/triggerkiln/security/advisories>). Do not open a public issue with the
details. If that option is unavailable, open a public issue that
only asks for a private channel, without any details of the flaw.

Include the smallest input that reproduces the problem and what you
expected instead. There is no bounty program.

## Threat model and data handling

TriggerKiln reads only the skill folder it is pointed at, never
executes inspected code, and makes no network calls. It collects
no data, has no telemetry or accounts, and writes only the
`init` skeleton (atomically, refusing symlinked/hardlinked
targets). Crafted inputs are treated as hostile: oversized
files, symlink escapes, pathological lines, and deeply nested
structures are bounded or reported instead of crashing, hanging,
or escaping the folder. Deleting your data is deleting the
folder — nothing is stored anywhere else.
