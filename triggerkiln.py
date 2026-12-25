#!/usr/bin/env python3
"""TriggerKiln — scaffold and lint agent skills (SKILL.md folders).

An agent skill is only as good as its trigger description and the files
it points at. TriggerKiln checks the boring, breakable parts before your
agent silently never loads the skill:

  init   generate a compliant SKILL.md skeleton
  lint   validate frontmatter, trigger description, links, placeholders
  test   smoke-test bundled Python scripts (byte-compile every .py)

Zero dependencies, Python 3.9+ standard library only. No network,
no telemetry. Exit codes: 0 = clean, 1 = findings, 2 = usage/IO error,
so it drops straight into CI or a pre-commit hook.
"""

import argparse
import html
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote

__version__ = "0.2.5"

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# Inline destinations may contain two levels of balanced parentheses
# (`references/a(b(c)).md`); stopping at the first `)` truncates
# them and the dead link lints clean.
LINK_RE = re.compile(
    # Link text may nest one bracket level (`[a [b] c](x.md)`);
    # the destination is tokenised so an escaped `\)` or `\ `
    # does not end/truncate it, and may sit on the next line.
    r"(?<!\\)!?\[(?:[^\[\]]|\[[^\]]*\]){0,500}\]"
    r"\(\s*((?:\\.|[^()\\]"
    r"|\((?:\\.|[^()\\]|\((?:\\.|[^()\\])*\))*\))*?)\s*\)",
    re.DOTALL)
# [![alt](img.png)](page.md): the outer destination is navigation too.
OUTER_LINK_RE = re.compile(
    r"(?<!\\)\[!\[[^\]]{0,500}\]\([^()]*\)\]\(([^()]*)\)")
# Reference-style links: `[guide][g]` / `[guide][]` / `[guide]`, with
# the destination on a `[g]: references/guide.md` definition line.
# Definitions may sit inside block containers (`- [g]: …`,
# `> - [g]: …`, `1. [g]: …`): CommonMark still registers them
# document-wide, so missing them false-positives undefined-ref.
REF_DEF_RE = re.compile(
    r"^\s*(?:>\s*)*(?:(?:[-*+]|\d{1,9}[.)])\s+)?"
    r"\[([^\]]{1,200})\]:[ \t]*(<[^>]+>|\S+)?[ \t]*(.*)$")
REF_USE_RE = re.compile(r"(?<!\\)!?\[([^\]]{0,500})\]\[([^\]]{0,200})\]")
# A reference use may wrap: `[guide]\n[g]`, `[gui\nde][g]`. The
# per-line scan cannot see those; this joined scan supplements it
# (no blank line inside — that ends the paragraph/link).
REF_USE_JOINED_RE = re.compile(
    r"(?<!\\)!?\[((?:[^\[\]\n]|\n(?![ \t]*\n)){0,500})\]"
    r"(?:[ \t]*\n[ \t]*(?:>[ \t]*)*)?"
    r"\[((?:[^\]\n]|\n(?![ \t]*\n)){0,200})\]")
SHORTCUT_REF_RE = re.compile(r"(?<!\\)!?\[([^\]]{1,500})\](?![\[(])")
# `![alt]` with no definition renders as literal text, like
# `[guide][g]` — the `!` makes the intent unambiguous, unlike a
# bare shortcut `[guide]` which is ordinary prose. `![alt]:` is a
# definition line, not a use.
SHORTCUT_IMAGE_RE = re.compile(
    r"(?<!\\)!\[([^\]]{1,500})\](?![\[(]:)")
# Skills also embed raw HTML; an <a href> / <img src> is navigation
# the agent follows just like a Markdown link.
HTML_LINK_RE = re.compile(
    # The attribute name must follow whitespace: `data-href`,
    # `:href`, `v-bind:href` are framework bindings holding
    # expressions, not navigation destinations.
    r"<(?:[^>\"']|\"[^\"]*\"|'[^']*')+?"
    r"\s(href|src|srcset|poster)\s*=\s*"
    r"(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
    re.IGNORECASE | re.DOTALL)
# `<object data="assets/spec.pdf">` embeds a file just like
# `<img src>`; `data=` on any other tag is not a destination
# (framework state, `<div data="…">`), so only object counts.
OBJECT_DATA_RE = re.compile(
    r"<object\b(?:[^>\"']|\"[^\"]*\"|'[^']*')*?"
    r"\sdata\s*=\s*"
    r"(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
    re.IGNORECASE | re.DOTALL)
# Destinations that only count on their own tag: a form's action,
# a button's formaction, a quotation's cite, a table's background,
# an image's longdesc. The same attribute on a <div> is framework
# state, not navigation — like `data=` off <object>.
HTML_DEST_RE = re.compile(
    r"<(form|button|input|blockquote|q|del|ins|body|table|td|th"
    r"|img|frame|iframe)\b(?:[^>\"']|\"[^\"]*\"|'[^']*')*?"
    r"\s(action|formaction|cite|background|longdesc)\s*=\s*"
    r"(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
    re.IGNORECASE | re.DOTALL)
HTML_DEST_ATTRS = {
    "form": {"action"}, "button": {"formaction"},
    "input": {"formaction"},
    "blockquote": {"cite"}, "q": {"cite"}, "del": {"cite"},
    "ins": {"cite"}, "body": {"background"},
    "table": {"background"}, "td": {"background"},
    "th": {"background"}, "img": {"longdesc"},
    "frame": {"longdesc"}, "iframe": {"longdesc"},
}
# Fenced code blocks: ``` or ~~~, any length >= 3. A four-backtick
# fence exists precisely to show triple-backtick examples inside it.
# Fences may sit inside nested lists (4+ spaces) or blockquotes.
FENCE_RE = re.compile(r"^\s*(?:>\s*)?(`{3,}|~{3,})(.*)$")
SCRIPT_REF_RE = re.compile(
    r"`((?:\./)?(?:scripts|references|assets)[/\\][^`\s]+)`")
# A command fence is an instruction the agent runs, not an example:
# `python3 scripts/gone.py` inside ```bash breaks exactly like a
# backticked reference. Documentation fences (```markdown showing
# link syntax) stay examples and are not checked.
FENCE_PATH_RE = re.compile(
    # Not after `(`: `[x](references/nope.md)` in a code span is
    # link syntax being quoted, not a command being run.
    r"(?<![\w./\\(\[-])((?:\./)?(?:scripts|references|assets)"
    r"[/\\][^\s'\"`)\]}>]+)")
# Only shell fences are instructions the agent runs. A python/json/
# yaml/html/no-language fence showing `scripts/example.py` is a
# directory tree, output sample, or config example — flagging it
# trains users to ignore the linter.
COMMAND_FENCE_LANGS = {"bash", "sh", "shell", "zsh", "fish",
                       "console", "terminal", "shell-session",
                       "powershell", "pwsh", "ps1", "cmd", "bat",
                       "batch"}
# `TODO:` / `todo:` is unfinished work; a skill *about* TODO
# handling ("## TODO handling", "flag FIXME comments") is finished.
PLACEHOLDER_RE = re.compile(r"\b(TODO|TBD|FIXME|XXX)\s*[:(\-]", re.I)
ANGLE_PLACEHOLDER_RE = re.compile(r"<([A-Za-z][\w ./-]{1,58})>")
# Angle brackets that are markup, not unfinished placeholders.
HTML_TAGS = {"a", "abbr", "article", "aside", "audio", "b", "blockquote",
             "body", "br", "button", "canvas", "caption", "code",
             "details", "div", "em", "fieldset", "figcaption", "figure",
             "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
             "head", "header", "hr", "html", "i", "iframe", "img",
             "input", "kbd", "label", "legend", "li", "main", "nav",
             "ol", "option", "p", "pre", "script", "section", "select",
             "source", "span", "strong", "style", "sub", "summary",
             "sup", "svg", "table", "tbody", "td", "textarea", "tfoot",
             "th", "thead", "title", "tr", "ul", "video"}
TRIGGER_WORDS = ("use when", "use this", "use for", "use to", "when ",
                 "before ", "after ", "whenever", "for requests",
                 "trigger", "invoke", "apply when",
                 # CJK trigger phrasing: a Chinese/Japanese/Korean
                 # description is not missing its trigger just because
                 # it never says "use when".
                 "if the user", "handles", "apply to", "cuando",
                 "quando", "lorsque", "utiliser", "verwenden",
                 "usare quando", "da usare",
                 "使用時", "當使用者", "用於", "適用於", "啟用",
                 "用在", "觸發", "使用者要求", "使用者提供",
                 "使用する", "ときに", "場合", "際に",
                 "사용할 때", "사용하세요", "경우", "때")
KNOWN_KEYS = {"name", "description", "license", "compatibility",
              "metadata", "allowed-tools", "version",
              # Keys real loaders (e.g. Claude Code skills) accept;
              # warning on them trains users to ignore the linter.
              "argument-hint", "disable-model-invocation",
              "user-invocable", "model", "context", "agent", "hooks",
              "paths", "shell", "author", "homepage",
              "when_to_use", "arguments", "disallowed-tools",
              "effort"}
MAX_BODY_LINES = 500
MIN_DESC, MAX_DESC = 40, 1024

TEMPLATE = """---
name: {name}
description: {description}
---

# {title}

TODO: one paragraph on what this skill does and when the agent should
reach for it instead of improvising.

## Workflow

1. TODO: first step, with the exact command or file to use.
2. TODO: second step.
3. Verify the result before reporting success.

## Example

```bash
# TODO: a real command the agent can copy, with expected output
echo "replace me"
```

## Known limits

- TODO: what this skill deliberately does not cover.
"""


class Finding:
    def __init__(self, severity, check, detail, line=None):
        self.severity = severity  # "error" | "warning"
        self.check = check
        self.detail = detail
        self.line = line

    def as_dict(self):
        return {"severity": self.severity, "check": self.check,
                "detail": self.detail, "line": self.line}


def _quote_closed(value):
    """True if a quoted scalar starting at value[0] closes."""
    if value[0] == '"':
        return re.search(r'(?<!\\)"', value[1:]) is not None
    i = 1
    while i < len(value):
        if value[i] == "'":
            if value[i + 1:i + 2] == "'":
                i += 2  # '' is an escaped quote, not the end
                continue
            return True
        i += 1
    return False


def _flow_balance(value):
    """Open-bracket count of a flow collection, ignoring quotes."""
    depth, quote = 0, None
    for ch in value:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
    return depth


def _is_multiline_start(value):
    """A quoted scalar or flow collection that continues on the
    next line — legal YAML (`description: "…` / `allowed-tools: [`),
    not an unterminated value."""
    if not value:
        return False
    if value[0] in "\"'":
        return not _quote_closed(value)
    return value[0] in "[{" and _flow_balance(value) > 0


def _multiline_value(buffer):
    """Parse a closed multi-line quoted scalar / flow collection."""
    if buffer[0] in "\"'":
        m = re.match(r'^("(?:[^"\\]|\\.)*"'
                     r"|'(?:[^']|'')*')", buffer)
        if not m:
            return "\x00invalid:" + buffer
        token = m.group(1)
        if token[0] == '"':
            try:
                return json.loads(token)
            except ValueError:
                return "\x00invalid:" + buffer
        return token[1:-1].replace("''", "'")
    return "\x00non-string:" + buffer


def parse_frontmatter(text):
    """Return (fields dict, body, error or None). Deliberately tiny YAML
    subset: `key: value` lines, quoted values, folded continuation lines
    indented under a key. Enough for SKILL.md frontmatter, no PyYAML."""
    # utf-8-sig files from Windows editors start with a BOM; loaders
    # strip it, so a BOM is not "missing frontmatter".
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or not re.match(r"^---(\s+#.*)?\s*$", lines[0]):
        return {}, text, "file does not start with a `---` frontmatter block"
    fields, current = {}, None
    # The whole mapping may be indented (`  name: ...`); its first
    # key sets the base indent. Anything indented deeper is nested
    # under the previous key — `metadata:` children named `name:` /
    # `description:` are metadata, not the skill's trigger fields,
    # and must never override (or substitute for) the top level.
    base_indent = None
    pending_block = None  # key awaiting indented block-scalar content
    pending_multi = None  # [key, buffer, anchor] multi-line value
    anchors = {}  # YAML `&name value` / `*name` alias resolution
    for i, raw in enumerate(lines[1:], start=2):
        if re.match(r"^---(\s+#.*)?\s*$", raw):
            if pending_multi:
                fields[pending_multi[0]] = \
                    "\x00invalid:" + pending_multi[1]
            return fields, "\n".join(lines[i:]), None
        if pending_multi and raw.strip():
            pending_multi[1] += " " + raw.strip()
            if not _is_multiline_start(pending_multi[1]):
                key, buffer, anchor = pending_multi
                fields[key] = _multiline_value(buffer)
                if anchor:
                    anchors[anchor] = fields[key]
                pending_multi = None
            continue
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        # YAML keys may be quoted or have space before the colon;
        # keys are case-sensitive (`Name:` is not `name:` to a
        # loader). A tab after the colon or no space at all
        # (`name:probe`) is not a mapping entry.
        m = re.match(
            r'^( *)(?:"([^"]+)"|' + r"'([^']+)'"
            r'|([A-Za-z0-9][\w.-]*))\s*:(?: +(.*)|\s*)$', raw)
        if base_indent is None and m:
            base_indent = indent
        if m and indent <= (base_indent or 0):
            base_indent = indent
            pending_block = None
            current = next(g for g in m.groups()[1:4] if g)
            value = (m.group(5) or "").strip()
            # YAML anchors/tags are not part of the value a loader
            # reads: `name: &n my-skill`, `name: !!str my-skill`.
            anchor = None
            while True:
                am = re.match(r"(?:&(\S+)|!!?\S+)\s+(.*)$", value)
                if not am:
                    break
                anchor = am.group(1) or anchor
                value = am.group(2).strip()
            if re.fullmatch(r"\*\S+", value):
                value = anchors.get(value[1:], value)
            multi = value if _is_multiline_start(value) else None
            quoted = re.match(
                r'^("(?:[^"\\]|\\.)*"|' + r"'(?:[^']|'')*')"
                r'(?:\s+#.*)?$', value)
            if quoted:
                token = quoted.group(1)
                if token[0] == '"':
                    # YAML double-quoted scalars share JSON's escapes;
                    # `init` writes descriptions this way so a colon,
                    # a `#`, or a quote in the text cannot corrupt
                    # the frontmatter. A trailing ` # comment` after
                    # the closing quote is not part of the value.
                    try:
                        value = json.loads(token)
                    except ValueError:
                        value = "\x00invalid:" + value
                else:
                    value = token[1:-1].replace("''", "'")
            elif value[:1] in ('"', "'"):
                # Unterminated quote: a real YAML loader rejects the
                # whole frontmatter, so the skill never triggers.
                value = "\x00invalid:" + value
            else:
                # YAML: `name: my-skill # folder` — the comment is
                # not part of the value.
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
                if (value and value[:1] in "[{"
                        and not value.endswith(("]", "}"))):
                    # Unclosed flow collection: loader rejects all.
                    value = "\x00invalid:" + value
                elif value[:1] not in "[{" and (
                        ": " in value or value.endswith(":")):
                    # A plain scalar may not contain `: ` — YAML
                    # reads it as a nested mapping and errors out.
                    # Quote the value instead.
                    value = "\x00invalid:" + value
                elif value and (value.lower() in (
                        "null", "~", "true", "false", "yes", "no",
                        "on", "off")
                        or re.fullmatch(r"[-+]?\d[\d_.]*", value)
                        or value[:1] in "[{"):
                    # YAML typed value, not a string: loaders reject
                    # or misread it as a name/description. An empty
                    # value is just missing, not non-string.
                    value = "\x00non-string:" + value
            if multi is not None:
                fields[current] = ""
                pending_multi = [current, multi, anchor]
            elif re.fullmatch(r"[>|](?:[+-]?\d*|\d+[+-]?)", value):
                fields[current] = ""
                pending_block = current
            else:
                fields[current] = value
            if anchor and multi is None:
                anchors[anchor] = fields[current]
        elif indent > (base_indent or 0) and current:
            # Continuation / folded block / nested mapping content:
            # belongs to the current top-level key, never replaces it.
            pending_block = None
            fields[current] = (fields[current] + " "
                               + raw.strip()).strip()
        elif raw.strip():
            if pending_block:
                # Block scalar (`description: >`) whose content is
                # not indented is invalid YAML, not an empty value.
                fields[pending_block] = "\x00invalid:block scalar " \
                    "content must be indented"
                pending_block = None
            current = None
    return {}, text, "frontmatter block is never closed with `---`"


def _duplicate_keys(text):
    """Top-level frontmatter keys declared more than once. Loaders
    disagree on first-vs-last wins, so the skill that triggers may
    not be the one the author read."""
    seen, dupes = set(), []
    for raw in text.lstrip("\ufeff").splitlines()[1:]:
        if re.match(r"^---(\s+#.*)?\s*$", raw):
            break
        m = re.match(r'^(?:"([^"]+)"|' + r"'([^']+)'"
                     r'|([A-Za-z0-9][\w.-]*))\s*:', raw)
        if m:
            key = next(g for g in m.groups() if g)
            if key in seen and key not in dupes:
                dupes.append(key)
            seen.add(key)
    return dupes


def _escapes(skill_dir, target):
    """True if a relative target resolves outside the skill folder —
    it exists on the author's machine but will not travel with the
    copied skill."""
    base = os.path.realpath(str(skill_dir))
    joined = os.path.realpath(os.path.join(base, target))
    return os.path.commonpath([base, joined]) != base


def _link_target(raw, split_title=True):
    """Normalize a Markdown link destination: `<my file.md>`,
    `guide.md "Title"`, `guide.md#anchor`, `my%20file.md` all name
    a plain relative path. HTML attribute values are already quoted,
    so a space in one is part of the path, not a title separator."""
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        target = target[1:target.index(">")]
    elif split_title:
        # Split the title on an *unescaped* space: `my\ guide.md`
        # is one destination, `guide.md "Title"` is dest + title.
        parts = re.split(r"(?<!\\)\s+", target)
        target = parts[0] if parts else ""
        if target[:1] in ('"', "'"):
            target = ""  # title only, empty destination
    target = target.split("#")[0].split("?")[0]
    # Markdown backslash escapes: `my\ file.md`, `my\)file.md`.
    target = re.sub(r"\\([\\`*{}\[\]()#+\-.!_> ])", r"\1", target)
    return unquote(target)


def _link_parts(raw, split_title=True):
    """Split a raw destination into (target, fragment, title).

    `references/guide.md#setup "TODO: fill"` names a file, a heading
    inside it, and a title — each is checked separately: the file
    must exist, the heading must exist, and a TODO title is an
    unfinished placeholder even though the destination is finished.
    A pure `#setup` fragment targets this SKILL.md itself; it is
    not an empty destination."""
    text = raw.strip()
    title = ""
    if text[:1] in ("\"", "'"):
        # Title only, empty destination: `[x]("TODO: fill")`.
        end = text.find(text[0], 1)
        return "", "", text[1:end] if end > 0 else text[1:]
    if text.startswith("<") and ">" in text:
        dest, rest = text[1:text.index(">")], text[text.index(">") + 1:]
    elif split_title:
        m = re.match(r"((?:\\.|[^\s\\])+)(?:\s+(.*))?$", text, re.DOTALL)
        dest, rest = (m.group(1), m.group(2) or "") if m else (text, "")
    else:
        dest, rest = text, ""
    rest = rest.strip()
    if len(rest) >= 2 and rest[0] in "\"'" and rest[-1] == rest[0]:
        title = rest[1:-1]
    elif len(rest) >= 2 and rest[0] == "(" and rest[-1] == ")":
        title = rest[1:-1]
    fragment = ""
    hash_m = re.search(r"(?<!\\)#", dest)
    if hash_m:
        fragment = unquote(dest[hash_m.end():])
        dest = dest[:hash_m.start()]
    return _link_target(dest, split_title=False), fragment, title


def _slugify(heading):
    """GitHub-style heading slug: lowercase, punctuation dropped,
    spaces become hyphens, CJK/underscore kept."""
    text = html.unescape(heading)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("`", "").strip().lower()
    return re.sub(r"[^\w\- ]", "", text, flags=re.UNICODE) \
        .replace(" ", "-")


def _anchor_targets(text):
    """Heading slugs and explicit id/name anchors in a Markdown
    document. Headings inside fenced code are examples, not
    navigation targets, and frontmatter is not body."""
    lines = text.lstrip("\ufeff").splitlines()
    if lines and re.match(r"^---(\s+#.*)?\s*$", lines[0]):
        for i in range(1, len(lines)):
            if re.match(r"^---(\s+#.*)?\s*$", lines[i]):
                lines = lines[i + 1:]
                break
    targets, counts = set(), {}
    fence = None
    prev = ""
    for line in lines:
        fm = FENCE_RE.match(line)
        if fence is None and fm and not (
                fm.group(1).startswith("`") and "`" in fm.group(2)):
            fence = (fm.group(1)[0], len(fm.group(1)))
            prev = ""
            continue
        if fence is not None:
            if fm and fm.group(1)[0] == fence[0] \
                    and len(fm.group(1)) >= fence[1] \
                    and not fm.group(2).strip():
                fence = None
            prev = ""
            continue
        for am in re.finditer(
                r"\b(?:id|name)\s*=\s*[\"']([^\"']+)[\"']", line):
            targets.add(am.group(1).lower())
        heading = None
        # A heading inside a blockquote still renders and slugs.
        bare = re.sub(r"^\s*(?:>\s?)+", "", line)
        m = re.match(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", bare)
        if m:
            heading = m.group(1)
        elif prev.strip() and re.match(r"^\s*(=+|-+)\s*$", line) \
                and not re.match(r"^\s*(?:[-*+]|\d+[.)])\s", prev):
            heading = prev.strip()  # setext heading
        if heading is not None:
            custom = re.search(r"\{#([\w-]+)\}\s*$", heading)
            if custom:
                targets.add(custom.group(1).lower())
                heading = heading[:custom.start()]
            slug = _slugify(heading)
            if slug:
                seen = counts.get(slug, 0)
                counts[slug] = seen + 1
                targets.add(slug if seen == 0 else f"{slug}-{seen}")
        prev = line
    return targets


def _check_anchor(fragment, where, text, line, findings):
    """Warn if a `#fragment` matches no heading in the target
    Markdown. Conservative on purpose: text fragments
    (`#:~:text=…`), routes (`#/setup`), dotted renderer ids, and
    GitHub line anchors (`#L10`) are not heading slugs and are
    left alone; matching is case-insensitive so a renderer that
    preserves case is not flagged."""
    frag = fragment
    if frag.lower().startswith("user-content-"):
        frag = frag[len("user-content-"):]
    if not frag or not re.fullmatch(r"[\w-]+", frag, re.UNICODE):
        return
    if re.fullmatch(r"L\d+(?:-L?\d+)?", frag):
        return
    if frag.lower() == "top" or re.fullmatch(
            r"fn-?\d+|fnref-?\d+", frag.lower()):
        return  # browsers scroll to top; footnotes generate ids
    if frag.lower() not in _anchor_targets(text):
        findings.append(Finding(
            "warning", "dead-anchor",
            f"link anchor `#{fragment}` matches no heading in "
            f"{where}; the link lands at the top instead",
            line=line))


def _srcset_targets(value):
    """Split a srcset attribute into URLs. A data: URI contains
    commas (`data:image/png;base64,iVBOR... 1x`) that are part of
    the URL, not candidate separators — splitting on every comma
    invents a dead link out of the base64 payload."""
    targets, i, n = [], 0, len(value)
    while i < n:
        while i < n and value[i] in " \t\n,":
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not value[i].isspace():
            i += 1
        url = value[start:i]
        if url.endswith(","):
            targets.append(url.rstrip(","))
            continue
        targets.append(url)
        while i < n and value[i] != ",":
            i += 1  # descriptors (`1x`, `480w`) up to the next comma
    return [t for t in targets if t]


def _normalize_ref(ref):
    """Clean a `scripts/…` reference, or None if it names a template
    rather than a file (`scripts/<name>.py`, `scripts/$tool.py`,
    `scripts/{a,b}.py`, `scripts/...`). `?query` and `#anchor` and
    `:line` suffixes name the same file and are stripped."""
    ref = ref.replace("\\", "/").removeprefix("./")
    ref = ref.split("#")[0]
    ref = re.sub(r"(\.[A-Za-z0-9]+)\?.*$", r"\1", ref)
    ref = re.sub(r"\?[^/]*=.*$", "", ref)
    ref = re.sub(r":\d+(?:-\d+)?(?::\d+)?$", "", ref).rstrip(".,;:")
    if (not ref or ref.endswith("/") or "..." in ref
            or any(ch in ref for ch in "<>{}$|")
            or "%s" in ref or "%d" in ref):
        return None
    return ref


def _exact_exists(skill_dir, target):
    """Existence with exact case per path component. On
    case-insensitive filesystems (Windows/macOS) `exists()` opens
    `references/Guide.md` when the file is `guide.md`, and the
    skill then breaks on Linux — same trap as lowercase skill.md."""
    cur = Path(skill_dir)
    for part in target.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        try:
            entries = {e.name: e for e in cur.iterdir()}
        except OSError:
            return False
        if part not in entries:
            return False
        cur = entries[part]
    return cur.exists()


_BUNDLED_DIRS = ("scripts", "references", "assets")
_OTHER_CWD = "\x00other"


def _split_shell(line):
    """Split a command line on &&, ||, ;, | outside quotes.
    Returns [(segment, operator_before), ...]."""
    parts, buf, quote, op = [], [], None, None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            buf.append(ch)
            if ch == quote and (quote == "'" or i == 0
                                or line[i - 1] != "\\"):
                quote = None
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        two = line[i:i + 2]
        if two in ("&&", "||"):
            parts.append(("".join(buf), op))
            buf, op = [], two
            i += 2
            continue
        if ch in ";|":
            parts.append(("".join(buf), op))
            buf, op = [], ch
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append(("".join(buf), op))
    return parts


def _tokens(segment):
    return [t.strip("\"'") for t in re.findall(
        r'"[^"]*"|\'[^\']*\'|\S+', segment)]


def _command_tokens(segment):
    """Tokens with wrappers that do not change what runs removed:
    subshell/group parens, env assignments, sudo/time/xargs,
    `uv run`-style prefixes."""
    toks = _tokens(segment.strip().lstrip("({! \t"))
    changed = True
    while changed and toks:
        changed = False
        head = toks[0].rstrip(")}")
        if re.match(r"^[A-Za-z_]\w*=", head) or head in (
                "sudo", "time", "command", "nice", "nohup", "env",
                "builtin", "exec"):
            toks, changed = toks[1:], True
        elif head == "xargs":
            toks = toks[1:]
            while toks and toks[0].startswith("-"):
                flag = toks.pop(0)
                if flag in ("-n", "-P", "-L", "-s", "-E", "-a") \
                        and toks:
                    toks.pop(0)
            changed = True
        elif head in ("uv", "poetry", "pipenv") \
                and len(toks) > 1 and toks[1] == "run":
            toks, changed = toks[2:], True
    return toks


def _resolve_cwd(cwd, target):
    """Working directory after `cd target`, as a bundled relative
    path, None for the skill root, or _OTHER_CWD for anywhere
    else (absolute, home, another project, a template variable).
    Only a known bundled cwd lets a bare filename be checked."""
    target = target.strip("\"'").rstrip("/")
    target = re.sub(
        r"^\$\{?(?:CLAUDE_SKILL_DIR|SKILL_DIR)\}?/", "", target)
    if target in ("", "-") or target.startswith(
            ("/", "~", "$", "%")) or re.match(r"^[A-Za-z]:", target) \
            or any(ch in target for ch in "<>{}|*?"):
        return _OTHER_CWD
    if target == ".":
        return cwd
    if cwd == _OTHER_CWD:
        return _OTHER_CWD
    parts = cwd.split("/") if cwd else []
    for part in target.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return _OTHER_CWD
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        return None
    if parts[0] in _BUNDLED_DIRS:
        return "/".join(parts)
    return _OTHER_CWD


def _cd_target(segment):
    toks = _command_tokens(segment)
    if toks and toks[0] in ("cd", "pushd"):
        return toks[1] if len(toks) > 1 else ""
    if toks and toks[0] == "popd":
        return ".."  # back out of the pushed bundled folder
    return None


def _next_cwd(line, cwd):
    """cwd after a whole shell-fence line, for the next line.
    A cd inside a subshell or a pipeline does not persist."""
    if line.strip().startswith("("):
        return cwd
    segments = _split_shell(line)
    for idx, (segment, op_before) in enumerate(segments):
        op_after = (segments[idx + 1][1]
                    if idx + 1 < len(segments) else None)
        if op_before == "|" or op_after == "|":
            continue
        if segment.strip().startswith("("):
            continue
        target = _cd_target(segment)
        if target is not None:
            cwd = _resolve_cwd(cwd, target)
    return cwd


def _resolve_ref(cwd, ref, skill_dir_var=False):
    """A bundled reference as written, resolved against cwd.
    None when cwd is somewhere else: `cd /tmp && python3
    scripts/run.py` names /tmp's scripts, not this skill's."""
    ref = ref.removeprefix("./")
    if skill_dir_var or cwd is None:
        return ref
    if cwd == _OTHER_CWD:
        return None
    return f"{cwd}/{ref}"


def _resolve_relative(cwd, name):
    """A bare relative filename run from a bundled cwd."""
    parts = cwd.split("/")
    for part in name.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return "../" + name
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def _creation_stripped(segment, toks):
    """Remove destination tokens a command creates rather than
    reads: redirect targets, mkdir/touch/tee paths, the last
    argument of cp/mv/ln, `rm -f` cleanup. Sources stay checked:
    `cp scripts/src.py scripts/dst.py` still needs src.py."""
    seg = re.sub(r"(?:\d*>>?|&>>?)\s*[\"']?[^\s\"';|&]+",
                 " ", segment)
    seg = re.sub(r"\d*>&\d+", " ", seg)
    if not toks:
        return seg
    cmd = toks[0]
    drop_all = cmd in ("mkdir", "touch", "tee") or (
        cmd == "rm" and any(
            t == "--force" or re.match(r"^-[a-z]*f", t)
            for t in toks[1:]))
    if drop_all:
        keep = set()
        for i, tok in enumerate(toks):
            if tok in ("<", "-r", "--reference") \
                    and i + 1 < len(toks):
                keep.add(toks[i + 1])
        for tok in toks[1:]:
            if tok not in keep and re.match(
                    r"^(?:\./)?(?:scripts|references|assets)/", tok):
                seg = seg.replace(tok, " ", 1)
    elif cmd in ("cp", "mv", "install", "ln", "rsync"):
        args = [t for t in toks[1:] if not t.startswith("-")]
        if len(args) >= 2 and re.match(
                r"^(?:\./)?(?:scripts|references|assets)/", args[-1]):
            seg = seg.replace(args[-1], " ", 1)
    return seg


def _bare_file_refs(toks, cwd):
    """Files a command run from a bundled cwd reads by bare name:
    `cd scripts && python3 gone.py`, `cd references && cat
    guide.md`, `cd scripts && ./gone.sh`. Only the file argument
    counts — `python3 run.py output.json` writes output.json,
    `make test` and `python3 -c ...` name no bundled file."""
    if not toks or cwd in (None, _OTHER_CWD):
        return []
    cmd, args = toks[0], toks[1:]
    refs = []
    def add(name):
        name = name.rstrip(")}];")
        if (name and name != "-" and not name.startswith("-")
                and "\x01" not in name
                and not re.match(r"^[A-Za-z][\w+.-]*:", name)
                and not any(ch in name for ch in "<>{}$|*?%")):
            if re.match(r"^(?:\./)?(?:scripts|references|assets)/",
                        name):
                return  # explicit form, handled by the path scan
            refs.append(_resolve_relative(
                cwd, name.removeprefix("./")))
    if cmd in ("python", "python3", "py", "sh", "bash", "zsh",
               "node", "ruby", "perl", "php"):
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in ("-m", "-c", "-e", "--eval"):
                return []  # module form handled separately
            if arg in ("-W", "-X", "-r", "-I", "-d"):
                i += 2
                continue
            if arg.startswith("-") and arg != "-":
                i += 1
                continue
            add(arg.strip("\"'"))
            break
    elif cmd in ("cat", "head", "tail", "less", "more", "bat",
                 "source", "."):
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in ("-n", "-c", "--lines", "--bytes"):
                i += 2
                continue
            if arg.startswith("-") or arg in (">", ">>", "<"):
                i += 1
                continue
            if i and args[i - 1] in (">", ">>"):
                i += 1
                continue  # redirect target is created, not read
            add(arg.strip("\"'"))
            i += 1
    elif "/" in cmd and not cmd.startswith(("/", "~", "$")):
        add(cmd)  # ./gone.sh, sub/gone.sh run directly
    return refs


def _module_ref(toks, cwd):
    """`python3 -m scripts.gone` needs scripts/gone.py or a
    package; `python3 -m scripts` needs scripts/__main__.py.
    Returns (primary, alternatives) or None. A stdlib module
    (`-m http.server`) is not a bundled file."""
    if not toks or toks[0] not in ("python", "python3", "py"):
        return None
    if cwd == _OTHER_CWD:
        return None
    args = toks[1:]
    for i, arg in enumerate(args):
        if arg in ("-c", "-"):
            return None
        if arg == "-m" and i + 1 < len(args):
            module = args[i + 1].strip("\"'")
            if not re.fullmatch(
                    r"(?:scripts|references|assets)"
                    r"(?:\.[A-Za-z_]\w*)*", module):
                return None
            base = module.replace(".", "/")
            if cwd:
                base = f"{cwd}/{base}"
            if "." not in module:
                primary = f"{base}/__main__.py"
                return (primary, (primary,))
            primary = f"{base}.py"
            return (primary, (primary, f"{base}/__init__.py",
                              f"{base}/__main__.py"))
        if not arg.startswith("-"):
            return None  # a script file comes first; -m is its arg
    return None


def _command_refs(line, absolute=False, cwd=None, direct_out=None):
    """Bundled-file references a command line actually runs.

    Not references: a comment (`# removed: scripts/old.py`), an
    echo/printf string (but a command substitution inside one
    runs), a file guarded by an existence test
    (`[ -f scripts/opt.py ] && python3 scripts/opt.py` — optional
    by design), a path under some other root
    (`${PROJECT_ROOT}/scripts/run.py`, `$HOME/scripts/run.py` —
    only the skill-dir variables name this folder), or a file the
    command creates (`> scripts/out.txt`, `mkdir scripts/sub`,
    the destination of `cp`). A `cd` into a bundled folder makes
    the bare filenames after it bundled references, and explicit
    `scripts/…` paths after it resolve from there."""
    stripped = line.strip()
    if stripped.startswith("#"):
        return []
    if absolute and re.fullmatch(
            r"(?:\./)?(?:scripts|references|assets)/[^\s|]+"
            r"(?:\s*\|\s*(?:\./)?(?:scripts|references|assets)"
            r"/[^\s|]+)+", stripped):
        return []  # quoted alternation, not a pipe
    line = re.split(r"\s+#", line, maxsplit=1)[0]
    # `scripts/a.py|scripts/b.py` is an alternation template, not
    # a pipe between two commands.
    line = re.sub(
        r"(?:\./)?(?:scripts|references|assets)/[^\s'\"`|]+"
        r"\|(?:\./)?(?:scripts|references|assets)/[^\s'\"`|]+",
        " ", line)
    # Mark skill-dir-variable references so cwd resolution leaves
    # them at the skill root.
    line = re.sub(
        r"\$\{?(?:CLAUDE_SKILL_DIR|SKILL_DIR)\}?/"
        r"(?=(?:scripts|references|assets)/)", "\x01", line)
    guards = set()
    refs = []
    segments = _split_shell(line)
    for idx, (segment, op_before) in enumerate(segments):
        op_after = (segments[idx + 1][1]
                    if idx + 1 < len(segments) else None)
        toks = _command_tokens(segment)
        target = _cd_target(segment)
        if target is not None:
            # A pipelined cd runs in a subshell; it does not move
            # the commands after the pipe.
            if op_before != "|" and op_after != "|":
                cwd = _resolve_cwd(cwd, target.replace("\x01", ""))
            continue
        guard = re.findall(
            r"(?:\[\s+|test\s+|if\s+\[\s+)-[fe]\s+"
            r"[\"']?([^\s\"';\]]+)", segment)
        if guard:
            for name in guard:
                name = name.replace("\x01", "")
                if re.match(r"^(?:\./)?(?:scripts|references"
                            r"|assets)/", name):
                    resolved = _resolve_ref(cwd, name)
                elif cwd not in (None, _OTHER_CWD):
                    resolved = _resolve_relative(cwd, name)
                else:
                    resolved = name.removeprefix("./")
                if resolved:
                    guards.add(resolved)
            continue  # the test itself reads nothing
        if toks and toks[0] in ("echo", "printf"):
            # The string is printed, not run — except command
            # substitutions inside it, which do run.
            for inner in re.findall(r"\$\(([^)]*)\)|`([^`]*)`",
                                    segment):
                refs += _command_refs(
                    inner[0] or inner[1], absolute=absolute,
                    cwd=cwd, direct_out=direct_out)
            continue
        seg = _creation_stripped(segment, toks)
        found = []
        for m in FENCE_PATH_RE.finditer(seg):
            var = m.start() > 0 and seg[m.start() - 1] == "\x01"
            resolved = _resolve_ref(cwd, m.group(1), var)
            if resolved:
                found.append(resolved)
        # Subshell / command substitution run the file directly:
        # `(scripts/gone.py)`, `x=$(scripts/gone.py)`. Link syntax
        # `[x](references/nope.md)` is preceded by `]`, not here.
        for m in re.finditer(
                r"(?:^|[\s;&|=(])\$?\(\s*"
                r"((?:\./)?(?:scripts|references|assets)"
                r"[/\\][^\s'\"` )\]}>]+)", seg):
            var = "\x01" in seg[max(0, m.start()):m.start(1)]
            resolved = _resolve_ref(cwd, m.group(1), var)
            if resolved:
                found.append(resolved)
                if direct_out is not None:
                    direct_out.append(resolved)
        # `../scripts/gone.py` escapes the skill folder — unless
        # cwd is a bundled subfolder it climbs back out of.
        for raw in re.findall(
                r"(?<![\w./\\-])((?:\.\./)+"
                r"(?:scripts|references|assets)"
                r"[/\\][^\s'\"` )\]}>]+)", seg):
            if cwd == _OTHER_CWD:
                continue
            if cwd:
                found.append(_resolve_relative(cwd, raw))
            else:
                found.append(raw)
        if absolute:
            # A literal absolute/home path quoted as the skill's
            # file (`/home/alice/skill/scripts/run.py`,
            # `~/scripts/run.py`) will not travel. Only in
            # backticks/<code>: in a shell fence an absolute path
            # is a deliberate system path.
            found += re.findall(
                r"(?<![\w.:/-])((?:[A-Za-z]:[\\/]|~/|/(?!/))"
                r"[^\s'\"` )\]}>]*?(?:scripts|references|assets)"
                r"[/\\][^\s'\"` )\]}>]+)", seg)
        if cwd not in (None, _OTHER_CWD):
            for name in re.findall(
                    r"(?<!<)<\s*[\"']?([^\s\"';|&>]+)", seg):
                if not re.match(
                        r"^(?:\./)?(?:scripts|references|assets)/",
                        name) and not name.startswith(
                        ("/", "~", "$", "%")) and not any(
                        ch in name for ch in "<>{}$|*?"):
                    found.append(_resolve_relative(
                        cwd, name.removeprefix("./")))
        module = _module_ref(toks, cwd)
        if module and module[0] not in guards:
            found.append(module)
        bare = _bare_file_refs(toks, cwd)
        found += bare
        # Direct execution needs +x: `./scripts/run.py` anywhere,
        # or `scripts/run.py` in command position in a shell
        # fence. A backticked prose mention of the same path is
        # not a run.
        if direct_out is not None and toks and (
                toks[0].startswith("./")
                or (not absolute and re.match(
                    r"^(?:scripts|references|assets)/", toks[0]))
                or (bare and toks[0].startswith("./"))):
            direct = _resolve_ref(cwd, toks[0]) \
                if re.match(r"^(?:\./)?(?:scripts|references"
                            r"|assets)/", toks[0]) else bare[0]
            if direct:
                direct_out.append(direct)
        refs += [r for r in found
                 if (r[0] if isinstance(r, tuple) else r)
                 not in guards]
    return refs


def _check_link(skill_dir, target, line, findings, fragment="",
                self_text=""):
    """Append a finding if a link destination (already normalized by
    _link_target) is absolute, escapes the skill, or does not exist.
    External URLs are not ours to check; a fragment is checked
    against the headings of the Markdown file it points into (or
    this SKILL.md for a pure `#fragment`)."""
    if "\x00" in target:
        findings.append(Finding(
            "error", "dead-link",
            "link target contains a NUL byte (`%00`); no such file",
            line=line))
        return
    if not target:
        if fragment:
            _check_anchor(fragment, "SKILL.md", self_text, line,
                          findings)
        return
    if target.startswith("//"):
        return
    if any(tok in target for tok in ("${", "{{", "{%", "<%", "%>",
                                     "<", ">", "{", "}", "|")):
        return  # template/alternation, filled in at render time:
        # `{url}`, `<%= url %>`, `references/{a,b}.md`,
        # `references/a.md|references/b.md`
    if re.match(r"%[=#-]", target) \
            or (target.startswith("%") and target.endswith("%")) \
            or re.search(r"%[A-Za-z_]\w*%", target) \
            or re.match(r"\$[A-Za-z_]\w*(?:/|$)", target):
        return  # `%GUIDE_URL%` / `$GUIDE_URL` placeholder
    if re.match(r"^[A-Za-z]:[\\/]", target) or target.startswith("\\\\"):
        # C:\\… / UNC: an absolute Windows path, not a URL scheme —
        # it will not travel with the skill.
        findings.append(Finding(
            "warning", "absolute-link",
            f"link target `{target}` is an absolute path; it "
            "will not travel with the copied skill folder",
            line=line))
        return
    if re.match(r"^[A-Za-z]:", target) \
            or target.lower().startswith("file:"):
        findings.append(Finding(
            "warning", "absolute-link",
            f"link target `{target}` is an absolute path; it "
            "will not travel with the copied skill folder",
            line=line))
        return
    if re.match(r"^[A-Za-z][\w+.-]*:", target):
        return
    # Windows authors write references\\guide.md; the file is
    # references/guide.md everywhere else.
    target = target.replace("\\", "/")
    if target.startswith("/"):
        findings.append(Finding(
            "warning", "absolute-link",
            f"link target `{target}` is an absolute path; it "
            "will not travel with the copied skill folder",
            line=line))
    elif _escapes(skill_dir, target):
        findings.append(Finding(
            "error", "link-escapes-skill",
            f"link target `{target}` points outside the skill "
            "folder; it will break when the skill is copied",
            line=line))
    elif any(ch in target for ch in "*["):
        if not list(skill_dir.glob(target)):
            findings.append(Finding(
                "error", "dead-link",
                f"link target `{target}` matches nothing in the "
                "skill folder", line=line))
    elif not _exact_exists(skill_dir, target):
        findings.append(Finding(
            "error", "dead-link",
            f"link target `{target}` does not exist", line=line))
    else:
        dest = skill_dir / target
        if dest.is_dir() and target.endswith("/"):
            findings.append(Finding(
                "warning", "link-to-directory",
                f"link target `{target}` is a directory, not a "
                "file the agent can read", line=line))
        elif dest.is_file() \
                and target.lower().endswith((".md", ".markdown")):
            try:
                if dest.stat().st_size == 0:
                    findings.append(Finding(
                        "warning", "empty-referenced-file",
                        f"link target `{target}` is empty",
                        line=line))
            except OSError:
                pass
        if fragment \
                and target.lower().endswith((".md", ".markdown")) \
                and dest.is_file():
            try:
                target_text = dest.read_text(
                    encoding="utf-8-sig", errors="replace")
            except OSError:
                return
            _check_anchor(fragment, f"`{target}`", target_text,
                          line, findings)


def _skill_dir(path):
    """Accept a skill folder or the SKILL.md inside it — pointing the
    tool at the file is the most natural first guess, not an error."""
    path = Path(path)
    if path.is_file() and path.name.lower() == "skill.md":
        return path.parent
    return path


def _missing_skill_md(skill_dir):
    """Finding for a folder with no SKILL.md. On case-insensitive
    filesystems (Windows/macOS) `skill.md` works locally and then
    fails on Linux CI, so name the rename instead of just "missing"."""
    try:
        variants = [e.name for e in Path(skill_dir).iterdir()
                    if e.name.lower() == "skill.md"
                    and e.name != "SKILL.md"]
    except OSError:
        variants = []
    if variants:
        return Finding(
            "error", "missing-skill-md",
            f"found `{variants[0]}` but loaders look for `SKILL.md` "
            "exactly; rename it (case matters on Linux)")
    if (Path(skill_dir) / "SKILL.md").is_dir():
        return Finding("error", "missing-skill-md",
                       "SKILL.md is a directory, not a file")
    return Finding("error", "missing-skill-md",
                   f"no SKILL.md in {skill_dir}")


def _read_skill_md(md):
    """Return (text, error Finding or None). SKILL.md must be UTF-8:
    silently replacing undecodable bytes (errors="replace") lints a
    corrupted file clean, and a UTF-16 file from a Windows editor
    otherwise reports the misleading "no frontmatter"."""
    raw = md.read_bytes()
    for bom, label in ((b"\xff\xfe\x00\x00", "UTF-32"),
                       (b"\x00\x00\xfe\xff", "UTF-32"),
                       (b"\xff\xfe", "UTF-16"),
                       (b"\xfe\xff", "UTF-16")):
        if raw.startswith(bom):
            return None, Finding(
                "error", "invalid-encoding",
                f"SKILL.md is {label}, not UTF-8; re-save it as "
                "UTF-8 or loaders may never see the skill")
    if b"\x00" in raw:
        return None, Finding(
            "error", "invalid-encoding",
            "SKILL.md contains NUL bytes (UTF-16 without a BOM, or "
            "binary content); re-save it as UTF-8")
    try:
        return raw.decode("utf-8-sig"), None
    except UnicodeDecodeError as exc:
        return None, Finding(
            "error", "invalid-encoding",
            f"SKILL.md is not valid UTF-8 (byte {exc.start}); "
            "re-save it as UTF-8 instead of a legacy encoding")


def _has_exact_skill_md(skill_dir):
    """True only if a directory entry is named exactly SKILL.md.
    On case-insensitive filesystems (Windows/macOS) `is_file()`
    happily opens a lowercase `skill.md` that Linux loaders and
    CI will not find — check the entry name, not the open."""
    try:
        return any(e.name == "SKILL.md" and e.is_file()
                   for e in Path(skill_dir).iterdir())
    except OSError:
        return False



def _has_example(body):
    """A copyable example: a fenced block with real content, a
    non-empty <pre>, or an indented code block. An empty,
    whitespace-only, or comment-only fence is a placeholder for
    an example, not an example."""
    fence = None  # (char, length, lang)
    for line in body.splitlines():
        fm = FENCE_RE.match(line)
        if fence is None:
            if fm and not (fm.group(1).startswith("`")
                           and "`" in fm.group(2)):
                info = fm.group(2).strip().split()
                fence = (fm.group(1)[0], len(fm.group(1)),
                         info[0].lower() if info else "")
            elif re.match(r"^ {4}\S", line):
                return True
            continue
        if fm and fm.group(1)[0] == fence[0] \
                and len(fm.group(1)) >= fence[1] \
                and not fm.group(2).strip():
            fence = None
            continue
        content = line.strip().lstrip(">").strip()
        if not content:
            continue
        lang = fence[2]
        if lang in ("bash", "sh", "shell", "zsh", "fish", "python",
                    "py", "ruby", "perl", "yaml", "yml", "toml",
                    "powershell", "pwsh") \
                and content.startswith("#"):
            continue
        if lang in ("js", "javascript", "ts", "typescript", "java",
                    "c", "cpp", "go", "rust", "swift", "kotlin") \
                and content.startswith("//"):
            continue
        return True
    for m in re.finditer(r"<pre\b[^>]*>(.*?)</pre>", body,
                         re.IGNORECASE | re.DOTALL):
        if html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip():
            return True
    return False


def lint_skill(skill_dir):
    """Return a list of Finding for the skill folder at skill_dir."""
    skill_dir = _skill_dir(skill_dir)
    md = skill_dir / "SKILL.md"
    if not _has_exact_skill_md(skill_dir):
        return [_missing_skill_md(skill_dir)]
    text, encoding_error = _read_skill_md(md)
    if encoding_error:
        return [encoding_error]
    findings = []
    fields, body, error = parse_frontmatter(text)
    if error:
        return [Finding("error", "frontmatter", error, line=1)]

    name = fields.get("name", "")
    if name.startswith("\x00invalid:"):
        findings.append(Finding(
            "error", "invalid-name",
            "name is not valid YAML (unterminated quote or `: ` in a "
            "plain scalar); a loader rejects the whole frontmatter"))
        name = ""
    elif name.startswith("\x00non-string:"):
        findings.append(Finding(
            "error", "invalid-name",
            f"name `{name.split(':', 1)[1]}` is not a YAML string; "
            "quote it or use a plain lowercase-hyphen name"))
        name = ""
    elif not name:
        findings.append(Finding("error", "missing-name",
                                "frontmatter has no `name`"))
    elif not NAME_RE.match(name) or len(name) > 64:
        findings.append(Finding(
            "error", "invalid-name",
            f"name `{name}` must be lowercase letters/digits/hyphens, "
            "max 64 chars (agents match skills by this name)"))
    elif name != Path(os.path.abspath(skill_dir)).name:
        # abspath, not resolve: `lint .` inside the folder must
        # compare against the folder's real name (not ""), while a
        # symlinked folder keeps the name the user chose.
        folder = Path(os.path.abspath(skill_dir)).name
        findings.append(Finding(
            "warning", "name-dir-mismatch",
            f"name `{name}` != folder name `{folder}`; "
            "some loaders require them to match"))

    desc = fields.get("description", "")
    if desc.startswith("\x00invalid:"):
        findings.append(Finding(
            "error", "invalid-description",
            "description is not valid YAML (unterminated quote, "
            "`: ` in a plain scalar, or unindented block content); "
            "quote it — a loader rejects the whole frontmatter"))
        desc = ""
    elif desc.startswith("\x00non-string:"):
        findings.append(Finding(
            "error", "invalid-description",
            "description is not a YAML string (null/number/flow "
            "collection); write it as plain or quoted text"))
        desc = ""
    elif not desc:
        findings.append(Finding(
            "error", "missing-description",
            "frontmatter has no `description` — the agent decides "
            "whether to load this skill from that text alone"))
    else:
        # Padding with spaces is not trigger signal; some loaders
        # append `when_to_use` to the description, so it counts.
        desc = desc.strip()
        extra = fields.get("when_to_use", "").strip()
        if extra and not extra.startswith("\x00"):
            desc = (desc + " " + extra).strip()
        # CJK characters carry roughly a word each; counting them
        # like Latin letters flags complete Chinese descriptions
        # as too short.
        effective = len(desc) + sum(
            1 for ch in desc if "\u2e80" <= ch <= "\u9fff"
            or "\uac00" <= ch <= "\ud7af")
        if effective < MIN_DESC:
            findings.append(Finding(
                "warning", "description-too-short",
                f"description is {len(desc)} chars; under {MIN_DESC} "
                "rarely gives the agent enough signal to trigger"))
        if len(desc) > MAX_DESC:
            findings.append(Finding(
                "warning", "description-too-long",
                f"description is {len(desc)} chars (max {MAX_DESC}); "
                "move detail into the body"))
        if "<" in desc or ">" in desc:
            findings.append(Finding(
                "warning", "description-angle-brackets",
                "description contains `<`/`>`; some loaders "
                "reject angle brackets in descriptions"))
        if re.match(r"(TODO|TBD|FIXME|XXX)\b", desc):
            # The init skeleton's placeholder description left
            # unfilled: it triggers on nothing meaningful. A
            # description merely mentioning TODOs mid-sentence
            # (a TODO-scanning skill) is finished and stays clean.
            findings.append(Finding(
                "warning", "placeholder-left",
                "description still starts with a placeholder "
                f"({desc[:40]}…); write the real trigger text"))
        if not (any(w in desc.lower() for w in TRIGGER_WORDS)
                or desc.lower().startswith("for ")
                or re.search(r"(當|使用者|用戶).{0,30}時", desc)):
            findings.append(Finding(
                "warning", "no-trigger-phrasing",
                "description never says when to use the skill "
                "(try starting with \"Use when …\")"))

    compat = fields.get("compatibility", "")
    if compat.startswith("\x00"):
        findings.append(Finding(
            "error", "invalid-compatibility",
            "compatibility must be a YAML string"))
    elif len(compat) > 500:
        findings.append(Finding(
            "warning", "compatibility-too-long",
            f"compatibility is {len(compat)} chars (spec max 500)"))
    # Invalid YAML anywhere rejects the whole frontmatter at load
    # time, not just in name/description.
    for key in sorted(fields):
        if key in ("name", "description", "compatibility"):
            continue
        if fields[key].startswith("\x00invalid:"):
            findings.append(Finding(
                "error", "invalid-frontmatter",
                f"`{key}` is not valid YAML; a loader rejects the "
                "whole frontmatter"))
    metadata = fields.get("metadata", "")
    if metadata and not metadata.startswith(("\x00", "{")) \
            and ": " not in metadata and not metadata.endswith(":"):
        findings.append(Finding(
            "error", "invalid-metadata",
            "metadata must be a map (`metadata:` with indented "
            "keys), not a plain string"))
    for key in sorted(set(fields) - KNOWN_KEYS):
        findings.append(Finding(
            "warning", "unknown-frontmatter-key",
            f"unknown frontmatter key `{key}`; strict loaders "
            "reject it — move custom data under `metadata:`"))
    for key in _duplicate_keys(text):
        findings.append(Finding(
            "warning", "duplicate-frontmatter-key",
            f"frontmatter key `{key}` is declared more than once; "
            "loaders disagree on whether the first or last wins"))

    body_lines = body.splitlines()
    # A body that is only an HTML comment (even one containing a
    # fence) has no instructions and no example.
    visible_body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    if not visible_body.strip():
        # A trigger with no instructions loads and then improvises —
        # worse than never loading. This is an error, not a warning.
        findings.append(Finding(
            "error", "empty-body",
            "body is empty; the skill would load with no instructions"))
    elif not _has_example(visible_body):
        findings.append(Finding(
            "warning", "no-example",
            "no code block in the body; one copyable example beats "
            "a paragraph of prose"))
    if len(body_lines) > MAX_BODY_LINES:
        findings.append(Finding(
            "warning", "body-too-long",
            f"body is {len(body_lines)} lines; over {MAX_BODY_LINES} "
            "belongs in references/ loaded on demand"))

    # Scan the body only: frontmatter mentioning TODO/<name> is a
    # description of the skill, not an unfinished placeholder.
    all_lines = text.lstrip("\ufeff").splitlines()
    body_start = next(
        (i for i, raw in enumerate(all_lines[1:], start=2)
         if re.match(r"^---(\s+#.*)?\s*$", raw)), 1)
    fence = None  # (char, length) of the open fenced code block
    ref_defs, ref_used, ref_ignored = {}, set(), set()
    ref_explicit = {}  # label -> first use line, for `[text][label]`
    html_chunks = []  # (line_no, prose) for multi-line HTML tags
    in_comment = False
    # Multi-line / multi-backtick code spans are quoted text. Blank
    # them (keeping newlines) before the per-line scan; single-
    # backtick `scripts/…` references are collected first, with
    # their line numbers, because those ARE checked.
    body_text = "\n".join(all_lines[body_start:])
    raw_lines = body_text.splitlines()

    def _line_ignored(line_no):
        # `triggerkiln:ignore` exempts the whole line — every
        # check, not just placeholders.
        idx = line_no - body_start - 1
        return 0 <= idx < len(raw_lines) \
            and "triggerkiln:ignore" in raw_lines[idx]

    script_refs = []  # (line_no, ref)
    direct_refs = set()  # `./scripts/run.py` run directly (needs +x)

    def _collect_refs(content, line_no, absolute=False, cwd=None):
        # A multi-line command block keeps its working directory
        # from line to line (`cd scripts` then `python3 gone.py`
        # on the next line still runs scripts/gone.py).
        for offset, sub in enumerate(content.splitlines() or [""]):
            direct = []
            for ref in _command_refs(sub, absolute=absolute,
                                     cwd=cwd, direct_out=direct):
                script_refs.append((line_no + offset, ref))
            direct_refs.update(direct)
            cwd = _next_cwd(sub, cwd)
        return cwd

    def _blank_span(m):
        content = m.group(2)
        line_no = body_start + 1 + body_text[:m.start()].count("\n")
        # `` `python scripts/run.py --fast` ``, the double-backtick
        # form, and `` `$CLAUDE_SKILL_DIR/scripts/run.py` `` all
        # reference the same bundled file as a bare `scripts/run.py`.
        # Three or more backticks is a fence, handled by the fence
        # scan (shell fences only).
        if len(m.group(1)) <= 2 and not _line_ignored(line_no):
            _collect_refs(content, line_no, absolute=True)
        return "".join("\n" if c == "\n" else " " for c in m.group(0))
    # A code span does not cross a paragraph break: an unpaired
    # backtick in one paragraph must not blank the dead links and
    # TODOs in the paragraphs after it.
    blanked = re.sub(r"(`+)((?:(?!\n[ \t]*\n).)+?)\1", _blank_span,
                     body_text, flags=re.DOTALL)
    scan_lines = blanked.splitlines()
    # Command fences are instructions: a `scripts/…` path inside
    # ```bash must exist, even though links/TODOs in fences are
    # examples. Scan the raw lines with their own fence tracking
    # (the blanked scan above cannot see inside backtick fences).
    raw_fence = None  # (char, length, lang, open_line)
    fence_cwd = None  # cd state inside the open command fence
    for idx, raw_line in enumerate(raw_lines):
        fm = FENCE_RE.match(raw_line)
        if raw_fence is None and fm and not (
                fm.group(1).startswith("`") and "`" in fm.group(2)):
            info = fm.group(2).strip().split()
            raw_fence = (fm.group(1)[0], len(fm.group(1)),
                         info[0].lower() if info else "",
                         body_start + 1 + idx)
            fence_cwd = None
            continue
        if raw_fence is not None and fm \
                and fm.group(1)[0] == raw_fence[0] \
                and len(fm.group(1)) >= raw_fence[1] \
                and not fm.group(2).strip():
            raw_fence = None
            fence_cwd = None
            continue
        if raw_fence is not None \
                and raw_fence[2] in COMMAND_FENCE_LANGS:
            if "triggerkiln:ignore" not in raw_line:
                fence_cwd = _collect_refs(
                    raw_line, body_start + 1 + idx, cwd=fence_cwd)
            else:
                fence_cwd = _next_cwd(raw_line, fence_cwd)
    if raw_fence is not None:
        # Everything after an unclosed fence renders as code; the
        # instructions below it never reach the agent as prose.
        findings.append(Finding(
            "warning", "unclosed-fence",
            "fenced code block opened here is never closed; the "
            "rest of the body renders as code",
            line=raw_fence[3]))
    prev_blank = True
    prev_nonblank_list = False
    comment_start = None
    for idx, line in enumerate(scan_lines):
        i = body_start + 1 + idx
        raw_line = raw_lines[idx] if idx < len(raw_lines) else line
        fence_match = FENCE_RE.match(line)
        if fence is None and fence_match and not (
                fence_match.group(1).startswith("`")
                and "`" in fence_match.group(2)):
            fence = (fence_match.group(1)[0],
                     len(fence_match.group(1)))
            continue
        if fence is not None and fence_match \
                and fence_match.group(1)[0] == fence[0] \
                and len(fence_match.group(1)) >= fence[1] \
                and not fence_match.group(2).strip():
            fence = None
            continue
        if fence is not None:
            # Code block contents are examples, not navigation or
            # placeholders (a script teaching TODO handling is done).
            continue
        prose = line
        # HTML comments are not navigation.
        if in_comment:
            if "-->" in prose:
                prose = prose.split("-->", 1)[1]
                in_comment = False
            else:
                continue
        prose = re.sub(r"<!--.*?-->", "", prose)
        if "<!--" in prose:
            prose = prose.split("<!--", 1)[0]
            in_comment = True
            comment_start = i
        # Indented code block (4+ spaces, not a list item) — but
        # indented code cannot interrupt a paragraph, and a list
        # continuation indented 4 spaces is prose the agent reads,
        # dead links and all.
        if re.match(r"^ {4}\S", prose) and not re.match(
                r"^\s*[-*+]\s", prose):
            if prev_blank and not prev_nonblank_list:
                prev_blank = False
                prev_nonblank_list = False
                continue
            if re.match(r"^\s*(?:python3?|sh|bash|\./|scripts/)",
                        prose) and not _line_ignored(i):
                _collect_refs(prose.strip(), i)
        # Placeholder scan ignores link destinations/titles and
        # reference definitions: `[TODO guide](references/TODO.md)`
        # is a finished link, not a placeholder.
        placeholder_prose = re.sub(r"\]\([^)]*\)", "]()", prose)
        placeholder_prose = re.sub(
            r"^\s*(?:>\s*)*(?:(?:[-*+]|\d{1,9}[.)])\s+)?"
            r"\[[^\]]+\]:.*$", "", placeholder_prose)
        angle = []
        for am in ANGLE_PLACEHOLDER_RE.finditer(placeholder_prose):
            m = am.group(1)
            # `Array<string>` is a type, `<references/guide.md>` a
            # path, `<my-widget>…</my-widget>` a custom element —
            # none is an unfinished placeholder. `<your-name>`,
            # `<YourName>`, `<API_KEY>` are.
            if am.start() and (placeholder_prose[am.start() - 1]
                               .isalnum()
                               or placeholder_prose[am.start() - 1]
                               == "_"):
                continue
            if (m.split()[0].lower() in HTML_TAGS or "," in m
                    or "/" in m or "." in m
                    or f"</{m.split()[0].lower()}>"
                    in body_text.lower()):
                continue
            angle.append(m)
        if (PLACEHOLDER_RE.search(placeholder_prose) or angle) \
                and "triggerkiln:ignore" not in raw_line:
            findings.append(Finding(
                "warning", "placeholder-left",
                f"unfinished placeholder: {raw_line.strip()[:80]}",
                line=i))
        html_chunks.append((i, prose))
        if len(prose) > 20000 or prose.count("[") > 200:
            continue  # pathological line: bracket regexes go quadratic
        definition = REF_DEF_RE.match(prose)
        if definition and not definition.group(1).startswith("^"):
            label = " ".join(definition.group(1).split()).casefold()
            dest = definition.group(2)
            title_rest = definition.group(3) or ""
            if dest is None and idx + 1 < len(scan_lines):
                # Destination may sit on the next line.
                nxt = scan_lines[idx + 1].strip()
                m2 = re.match(r"^(<[^>]+>|\S+)[ \t]*(.*)$", nxt)
                dest = m2.group(1) if m2 else None
                title_rest = m2.group(2) if m2 else ""
            if dest:
                _, _, title = _link_parts(
                    f"{dest} {title_rest}".strip())
                ref_defs.setdefault(label, (dest, i, title))
        else:
            line_labels = set()
            for m in REF_USE_RE.finditer(prose):
                # `matrix[i][j]` is indexing, not a reference link.
                if m.start() and (prose[m.start() - 1].isalnum()
                                  or prose[m.start() - 1] in "_]"):
                    continue
                label = " ".join(
                    (m.group(2) or m.group(1)).split()).casefold()
                ref_used.add(label)
                line_labels.add(label)
                if any(ch.isalpha() for ch in label):
                    ref_explicit.setdefault(label, i)
            for label in SHORTCUT_REF_RE.findall(prose):
                if not label.startswith("^"):
                    folded = " ".join(label.split()).casefold()
                    ref_used.add(folded)
                    line_labels.add(folded)
            for label in SHORTCUT_IMAGE_RE.findall(prose):
                folded = " ".join(label.split()).casefold()
                if any(ch.isalpha() for ch in folded):
                    ref_explicit.setdefault(folded, i)
                    line_labels.add(folded)
            if "triggerkiln:ignore" in raw_line:
                ref_ignored |= line_labels
        if prose.strip():
            prev_blank = False
            prev_nonblank_list = bool(re.match(
                r"^\s*(?:[-*+]|\d+[.)])\s", prose))
        else:
            prev_blank = True
    if in_comment:
        findings.append(Finding(
            "warning", "unclosed-comment",
            "HTML comment opened here is never closed; the rest "
            "of the body is commented out", line=comment_start))
    # Inline links may span lines (`[guide](\nreferences/g.md)`);
    # scan the joined prose and map matches back to line numbers.
    joined = "\n".join(
        chunk if chunk.count("[") <= 200 else ""
        for _, chunk in html_chunks)
    # `<code>scripts/run.py</code>` / `<pre>python3 scripts/run.py
    # </pre>` reference bundled files like backticks do.
    for m in re.finditer(r"<(code|pre)\b[^>]*>(.*?)</\1>", joined,
                         re.IGNORECASE | re.DOTALL):
        line_no = html_chunks[joined[:m.start()].count("\n")][0] \
            if html_chunks else 1
        if _line_ignored(line_no):
            continue
        inner = html.unescape(re.sub(r"<[^>]+>", "", m.group(2)))
        _collect_refs(inner, line_no, absolute=True)
    def _title_placeholder(title, line_no):
        # The destination may be finished while its title is not:
        # `[guide](references/guide.md "TODO: fill")`. A title
        # *about* TODOs ("How TODO lists work") stays clean, as
        # does a TODO in the destination or link text.
        if title and PLACEHOLDER_RE.search(title) \
                and not _line_ignored(line_no):
            findings.append(Finding(
                "warning", "placeholder-left",
                f"unfinished placeholder in link title: "
                f"{title[:80]}", line=line_no))

    for regex in (LINK_RE, OUTER_LINK_RE):
        for m in regex.finditer(joined):
            raw_target = m.group(1)
            line_no = html_chunks[joined[:m.start()].count("\n")][0] \
                if html_chunks else 1
            if _line_ignored(line_no):
                continue
            target, fragment, title = _link_parts(raw_target)
            _title_placeholder(title, line_no)
            if not target and not fragment \
                    and not raw_target.strip().startswith(("#", "?")):
                findings.append(Finding(
                    "error", "dead-link",
                    "link has an empty destination `[]()`",
                    line=line_no))
                continue
            _check_link(skill_dir, target, line_no, findings,
                        fragment=fragment, self_text=text)
    # HTML links may span lines (`<a\n href=…>`) and use srcset.
    for m in HTML_LINK_RE.finditer(joined):
        attr = m.group(1).lower()
        raw_target = next(
            (g for g in m.groups()[1:] if g is not None), "")
        line_no = html_chunks[joined[:m.start()].count("\n")][0] \
            if html_chunks else 1
        if _line_ignored(line_no):
            continue
        if not raw_target.strip():
            findings.append(Finding(
                "error", "dead-link",
                f"HTML {attr} has an empty destination",
                line=line_no))
            continue
        targets = [raw_target]
        if attr == "srcset":
            targets = _srcset_targets(raw_target)
        for target in targets:
            dest, fragment, _ = _link_parts(
                html.unescape(target), split_title=False)
            _check_link(skill_dir, dest, line_no, findings,
                        fragment=fragment, self_text=text)
    for m in OBJECT_DATA_RE.finditer(joined):
        raw_target = next(
            (g for g in m.groups() if g is not None), "")
        line_no = html_chunks[joined[:m.start()].count("\n")][0] \
            if html_chunks else 1
        if _line_ignored(line_no):
            continue
        if not raw_target.strip():
            findings.append(Finding(
                "error", "dead-link",
                "HTML object data has an empty destination",
                line=line_no))
            continue
        dest, fragment, _ = _link_parts(
            html.unescape(raw_target), split_title=False)
        _check_link(skill_dir, dest, line_no, findings,
                    fragment=fragment, self_text=text)
    for line_no, raw_ref in dict.fromkeys(script_refs):
        alternatives = ()
        if isinstance(raw_ref, tuple):
            raw_ref, alternatives = raw_ref
        if "\x00" in raw_ref:
            findings.append(Finding(
                "error", "missing-referenced-file",
                "body reference contains a NUL byte (`%00`)",
                line=line_no))
            continue
        if re.match(r"(?:[A-Za-z]:[\\/]|~/|/)", raw_ref):
            findings.append(Finding(
                "warning", "absolute-reference",
                f"body references `{raw_ref}` by absolute path; "
                "it will not travel with the copied skill folder",
                line=line_no))
            continue
        ref = _normalize_ref(raw_ref)
        if ref is None:
            continue  # template/placeholder, not a file
        if any(ch in ref for ch in "*?["):
            if not list(skill_dir.glob(ref)):
                findings.append(Finding(
                    "error", "missing-referenced-file",
                    f"body references `{ref}` but nothing in the "
                    "skill folder matches it", line=line_no))
            continue
        if _escapes(skill_dir, ref):
            findings.append(Finding(
                "error", "link-escapes-skill",
                f"body references `{ref}` outside the skill "
                "folder; it will break when the skill is copied",
                line=line_no))
        elif alternatives and not any(
                _exact_exists(skill_dir, alt)
                and (skill_dir / alt).is_file()
                for alt in alternatives):
            # `python3 -m scripts.gone`: any of the module forms
            # would do, and none of them shipped.
            names = " or ".join(f"`{alt}`" for alt in alternatives)
            findings.append(Finding(
                "error", "missing-referenced-file",
                f"body references {names} but none is in the "
                "skill folder", line=line_no))
        elif not alternatives and not _exact_exists(skill_dir, ref):
            findings.append(Finding(
                "error", "missing-referenced-file",
                f"body references `{ref}` but it is not in the "
                "skill folder", line=line_no))
        elif not alternatives and ((skill_dir / ref).is_dir()
                or not (skill_dir / ref).is_file()):
            findings.append(Finding(
                "error", "missing-referenced-file",
                f"body references `{ref}` but it is not a regular "
                "file in the skill folder", line=line_no))
        elif not alternatives and (skill_dir / ref).stat().st_size == 0 \
                and Path(ref).name != "__init__.py":
            findings.append(Finding(
                "warning", "empty-referenced-file",
                f"body references `{ref}` but it is empty",
                line=line_no))
        elif ref in direct_refs and os.name == "posix" \
                and not os.access(skill_dir / ref, os.X_OK):
            findings.append(Finding(
                "warning", "script-not-executable",
                f"`{ref}` is run directly but is not "
                "executable; chmod +x it or run it via python3",
                line=line_no))
    # Wrapped reference uses the per-line scan cannot see
    # (`[guide]\n[g]`, `[gui\nde][g]`, `![arch\nitecture]`).
    for m in REF_USE_JOINED_RE.finditer(joined):
        if m.start() and (joined[m.start() - 1].isalnum()
                          or joined[m.start() - 1] in "_]"):
            continue  # `matrix[i][j]` indexing, not a link
        label = " ".join(re.sub(
            r"\n[ \t]*>[ \t]*", " ",
            m.group(2) or m.group(1)).split()).casefold()
        if not label or not any(ch.isalpha() for ch in label):
            continue
        line_no = html_chunks[joined[:m.start()].count("\n")][0] \
            if html_chunks else 1
        end_line = html_chunks[joined[:m.end()].count("\n")][0] \
            if html_chunks else 1
        if _line_ignored(line_no) or _line_ignored(end_line):
            if label not in ref_explicit:
                ref_ignored.add(label)
            continue
        ref_used.add(label)
        ref_explicit.setdefault(label, line_no)
    for m in re.finditer(
            r"(?<!\\)!\[((?:[^\]\n]|\n(?![ \t]*\n)){1,500})\]"
            r"(?![\[(]:)", joined):
        label = " ".join(re.sub(
            r"\n[ \t]*>[ \t]*", " ", m.group(1)).split()).casefold()
        if not any(ch.isalpha() for ch in label):
            continue
        line_no = html_chunks[joined[:m.start()].count("\n")][0] \
            if html_chunks else 1
        if _line_ignored(line_no):
            if label not in ref_explicit:
                ref_ignored.add(label)
            continue
        ref_used.add(label)
        ref_explicit.setdefault(label, line_no)
    # Tag-specific HTML destinations (form action, cite, …).
    # Empty / pure-fragment values submit to / cite this page
    # itself (`<form action="">` is legal), not a dead file.
    for m in HTML_DEST_RE.finditer(joined):
        tag, attr = m.group(1).lower(), m.group(2).lower()
        if attr not in HTML_DEST_ATTRS.get(tag, set()):
            continue
        raw_target = next(
            (g for g in m.groups()[2:] if g is not None), "")
        line_no = html_chunks[joined[:m.start()].count("\n")][0] \
            if html_chunks else 1
        if _line_ignored(line_no) or not raw_target.strip():
            continue
        dest, fragment, _ = _link_parts(
            html.unescape(raw_target), split_title=False)
        if not dest:
            continue
        _check_link(skill_dir, dest, line_no, findings,
                    fragment=fragment, self_text=text)
    # A reference definition nobody uses is not navigation; one that
    # is used points the agent at its destination exactly like an
    # inline link, so it gets the same checks (reported at the
    # definition line, where the fix belongs).
    for label in sorted(ref_used & ref_defs.keys()):
        raw_target, line_no, title = ref_defs[label]
        if label in ref_ignored or _line_ignored(line_no):
            continue
        _title_placeholder(title, line_no)
        dest, fragment, _ = _link_parts(raw_target)
        _check_link(skill_dir, dest, line_no, findings,
                    fragment=fragment, self_text=text)
    # `[guide][g]` with no `[g]: …` definition renders as literal
    # brackets — the agent follows nothing. Shortcut `[guide]`
    # without a definition is ordinary prose and stays clean.
    for label in sorted(ref_explicit.keys() - ref_defs.keys()):
        if label in ref_ignored \
                or _line_ignored(ref_explicit[label]):
            continue
        findings.append(Finding(
            "error", "undefined-reference",
            f"reference link `[{label}]` has no definition; "
            "add a `[label]: path` line or use an inline link",
            line=ref_explicit[label]))
    # The same dead target named three times on one line is one
    # fix, not three findings; different lines stay separate.
    seen, unique = set(), []
    for finding in findings:
        key = (finding.severity, finding.check, finding.detail,
               finding.line)
        if key not in seen:
            seen.add(key)
            unique.append(finding)
    return unique


def smoke_test(skill_dir):
    """Compile every bundled .py. Returns (checked, findings).

    Compiles in memory: writing __pycache__ into someone's skill
    folder (py_compile's default) pollutes their repo and fails on
    read-only checkouts. A folder without SKILL.md is not a skill,
    so `test` on the wrong directory fails instead of false-green.
    """
    skill_dir = _skill_dir(skill_dir)
    if not _has_exact_skill_md(skill_dir):
        return 0, [_missing_skill_md(skill_dir)]
    try:
        (skill_dir / "SKILL.md").read_bytes()
    except OSError as exc:
        return 0, [Finding("error", "missing-skill-md",
                           f"SKILL.md exists but cannot be read: {exc}")]
    skip = {"__pycache__", ".venv", "venv", "node_modules", ".git"}
    # Walk manually, following symlinks: a symlinked script (or a
    # symlinked scripts/ folder) is still bundled code the agent
    # will run — rglob silently skips it, so a syntax error in the
    # link target false-greens. Visited inodes stop symlink cycles.
    scripts, visited = [], set()
    for root, dirs, files in os.walk(skill_dir, followlinks=True):
        try:
            stat = os.stat(root)
        except OSError:
            dirs[:] = []
            continue
        if (stat.st_dev, stat.st_ino) in visited:
            dirs[:] = []
            continue
        visited.add((stat.st_dev, stat.st_ino))
        # Hidden folders are bundled too (`scripts/.hidden/run.py`
        # is still code the agent runs); only VCS/venv/vendor
        # trees are skipped.
        dirs[:] = sorted(d for d in dirs if d not in skip)
        scripts.extend(Path(root) / f for f in sorted(files)
                       if f.lower().endswith((".py", ".pyw")))
    scripts.sort()
    findings = []
    for script in scripts:
        if not script.is_file():
            # A FIFO/device named *.py would hang read_bytes().
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"{script.relative_to(skill_dir)}: not a regular "
                "file"))
            continue
        try:
            # bytes input honours the source encoding cookie.
            compile(script.read_bytes(), str(script), "exec")
        except SyntaxError as exc:
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"{script.relative_to(skill_dir)}: {exc.msg} "
                f"(line {exc.lineno})"))
        except (OSError, ValueError) as exc:
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"{script.relative_to(skill_dir)}: {exc}"))
    return len(scripts), findings

def cmd_init(args):
    if args.name in ("con", "prn", "aux", "nul") or re.fullmatch(
            r"(?:com|lpt)[1-9]", args.name):
        print(f"error: name `{args.name}` is a reserved Windows "
              "device name; the folder cannot be created there",
              file=sys.stderr)
        return 2
    if args.description and len(args.description) > MAX_DESC:
        print(f"error: --description is {len(args.description)} "
              f"chars (max {MAX_DESC}); lint would flag it",
              file=sys.stderr)
        return 2
    if not NAME_RE.match(args.name) or len(args.name) > 64:
        print(f"error: name `{args.name}` must be lowercase "
              "letters/digits/hyphens, max 64 chars", file=sys.stderr)
        return 2
    target = Path(args.dir) / args.name if args.dir else Path(args.name)
    md = target / "SKILL.md"
    if target.is_symlink() or (target / "scripts").is_symlink():
        # Writing through a symlinked skill folder (or scripts/)
        # would create files outside where the user pointed.
        print(f"error: {target} is a symlink; refusing to write "
              "through it", file=sys.stderr)
        return 2
    if md.is_symlink():
        # Writing through a symlink would overwrite a file outside
        # the skill folder; refuse even with --force.
        print(f"error: {md} is a symlink; refusing to write "
              "through it", file=sys.stderr)
        return 2
    if md.exists() and not args.force:
        print(f"error: {md} already exists (use --force to overwrite)",
              file=sys.stderr)
        return 2
    if args.description is not None and not args.description.strip():
        print("error: --description must not be blank", file=sys.stderr)
        return 2
    description = args.description or (
        f"TODO: say what {args.name} does. Use when the user asks for "
        "TODO, before TODO, or whenever TODO comes up.")
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / "scripts").mkdir(exist_ok=True)
        md.write_text(TEMPLATE.format(
            name=args.name,
            # Quote it: a raw description containing `:`, ` #`, a
            # quote, or a newline would corrupt the frontmatter the
            # skeleton is supposed to model correctly.
            description=json.dumps(description, ensure_ascii=False),
            title=args.name.replace("-", " ").title()), encoding="utf-8")
    except OSError as exc:
        print(f"error: cannot create {md}: {exc.strerror or exc}",
              file=sys.stderr)
        return 2
    print(f"created {md}")
    print(f"next: fill in the TODOs, then run: "
          f"python3 triggerkiln.py lint {target}")
    return 0


def _report(findings, fmt, label):
    errors = sum(1 for f in findings if f.severity == "error")
    warnings = len(findings) - errors
    if fmt == "json":
        print(json.dumps({"skill": label, "errors": errors,
                          "warnings": warnings,
                          "findings": [f.as_dict() for f in findings]},
                         indent=2))
    else:
        print(f"# TriggerKiln — {label}\n")
        if not findings:
            print("Clean. No errors, no warnings.")
        else:
            print(f"**{errors} error(s), {warnings} warning(s)**\n")
            print("| Severity | Line | Check | Detail |")
            print("|---|---|---|---|")
            for f in findings:
                detail = f.detail.replace("|", "\\|")
                print(f"| {f.severity} | {f.line or ''} | `{f.check}` "
                      f"| {detail} |")
    return 1 if errors else 0


def _io_error(fmt, label, message):
    """Usage/IO failure, exit 2. With --format json the failure is
    still JSON on stdout (same schema as a findings report), so a
    CI step parsing stdout does not die on an empty stream."""
    if fmt == "json":
        _report([Finding("error", "io-error", message)], fmt, label)
    else:
        print(f"error: {message}", file=sys.stderr)
    return 2


def _check_path(raw, fmt="markdown"):
    """Return the skill folder for a CLI path, or None after printing
    a fix-it hint. Exit-code contract: bad paths are usage errors."""
    path = Path(raw)
    if path.is_dir() or (path.is_file()
                         and path.name.lower() == "skill.md"):
        return _skill_dir(path)
    if path.is_file():
        _io_error(fmt, raw, f"{raw} is a file; pass the skill "
                  "folder or its SKILL.md")
    elif path.exists():
        _io_error(fmt, raw, f"{raw} is not a directory")
    else:
        _io_error(fmt, raw, f"no such file or directory: {raw}")
    return None


def cmd_lint(args):
    folder = _check_path(args.path, args.format)
    if folder is None:
        return 2
    try:
        findings = lint_skill(folder)
    except OSError as exc:
        return _io_error(args.format, args.path,
                         f"cannot read {folder / 'SKILL.md'}: "
                         f"{exc.strerror or exc}")
    code = _report(findings, args.format, args.path)
    if args.strict and findings:
        return 1
    return code


def cmd_test(args):
    folder = _check_path(args.path, args.format)
    if folder is None:
        return 2
    checked, findings = smoke_test(folder)
    if args.format != "json":
        print(f"checked {checked} Python file(s) under {args.path}")
        if checked == 0 and not findings:
            print("no bundled scripts — nothing to smoke-test")
    if args.format == "json" or findings:
        return _report(findings, args.format, args.path)
    return 0

def main(argv=None):
    # Findings quote the user's own lines (CJK, emoji); a legacy
    # Windows console encoding must not turn the report into a
    # UnicodeEncodeError traceback.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(
        prog="triggerkiln",
        description="Scaffold and lint agent skills (SKILL.md folders).")
    parser.add_argument("--version", action="version",
                        version=f"triggerkiln {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="generate a SKILL.md skeleton")
    p.add_argument("name", help="skill name, lowercase-with-hyphens")
    p.add_argument("--dir", help="parent directory (default: current)")
    p.add_argument("--description", help="trigger description")
    p.add_argument("--force", action="store_true",
                   help="overwrite an existing SKILL.md")
    p.set_defaults(func=cmd_init)

    for name, func, helptext in (
            ("lint", cmd_lint, "validate a skill folder"),
            ("test", cmd_test, "smoke-test bundled Python scripts")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("path", help="path to the skill folder")
        p.add_argument("--format", choices=("markdown", "json"),
                       default="markdown")
        if name == "lint":
            p.add_argument("--strict", action="store_true",
                           help="warnings also fail (exit 1)")
        p.set_defaults(func=func)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
