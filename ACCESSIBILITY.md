# Accessibility

TriggerKiln is a command-line tool: findings are plain text or
JSON on stdout, readable by screen readers and other tools, with
no colour-only signalling (severity is spelled out). The README
tables are plain Markdown. A Markdown image with empty alt
text (`![](…)`) or an `<img>` with no `alt` attribute warns
(`empty-image-alt`); a deliberately decorative HTML image
should say so with `alt=""`, which stays clean.
Report accessibility problems as a GitHub issue with the
`accessibility` label.
