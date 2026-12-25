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
import ast
import functools
import bisect
import html
import json
import os
import re
import hashlib
import sys
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import unquote

__version__ = "0.2.6"

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# Inline destinations may contain two levels of balanced parentheses
# (`references/a(b(c)).md`); stopping at the first `)` truncates
# them and the dead link lints clean.
LINK_RE = re.compile(
    # Link text may nest one bracket level (`[a [b] c](x.md)`);
    # the destination is tokenised so an escaped `\)` or `\ `
    # does not end/truncate it, and may sit on the next line.
    r"(?<!\\)!?\[(?:\\.|[^\[\]]|\[(?:\\.|[^\]])*\]){0,500}\]"
    r"\(\s*((?:\\.|[^()\\]"
    r"|\((?:\\.|[^()\\]|\((?:\\.|[^()\\])*\))*\))*?)\s*\)",
    re.DOTALL)
# [![alt](img.png)](page.md): the outer destination is navigation too.
OUTER_LINK_RE = re.compile(
    r"(?<!\\)\[!\[(?:\\.|[^\[\]]|\[(?:\\.|[^\]])*\]){0,500}\]"
    r"\([^()]*\)\]\(([^()]*)\)")
# Reference-style links: `[guide][g]` / `[guide][]` / `[guide]`, with
# the destination on a `[g]: references/guide.md` definition line.
# Definitions may sit inside block containers (`- [g]: …`,
# `> - [g]: …`, `1. [g]: …`): CommonMark still registers them
# document-wide, so missing them false-positives undefined-ref.
REF_DEF_RE = re.compile(
    r"^\s*(?:>\s*)*(?:(?:[-*+]|\d{1,9}[.)])\s+)?"
    r"\[([^\]]{1,200})\]:[ \t]*(<[^>]+>|\S+)?[ \t]*(.*)$")
REF_USE_RE = re.compile(
    r"(?<!\\)!?\[((?:\\.|[^\]]){0,500})\]\[((?:\\.|[^\]]){0,200})\]")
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
    r"(?<!\\)!\[((?:\\.|[^\[\]]|\[(?:\\.|[^\]])*\]){1,500})\]"
    r"(?![\[(])(?!:)")
# Skills also embed raw HTML; an <a href> / <img src> is navigation
# the agent follows just like a Markdown link.
HTML_LINK_RE = re.compile(
    # The attribute name must follow whitespace: `data-href`,
    # `:href`, `v-bind:href` are framework bindings holding
    # expressions, not navigation destinations.
    r"<(?:[^>\"']|\"[^\"]*\"|'[^']*')+?"
    r"\s(xlink:href|href|src|srcset|imagesrcset|poster|ping"
    r"|usemap)\s*=\s*"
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
FENCE_RE = re.compile(r"^\s*(?:>\s*)*(`{3,}|~{3,})(.*)$")
SCRIPT_REF_RE = re.compile(
    r"`((?:\./)?(?:scripts|references|assets|tools|hooks|docs)[/\\][^`\s]+)`")
# A command fence is an instruction the agent runs, not an example:
# `python3 scripts/gone.py` inside ```bash breaks exactly like a
# backticked reference. Documentation fences (```markdown showing
# link syntax) stay examples and are not checked.
FENCE_PATH_RE = re.compile(
    # Not after `(`: `[x](references/nope.md)` in a code span is
    # link syntax being quoted, not a command being run.
    r"(?<![\w./\\(:-])((?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs)"
    r"[/\\][^\s'\"`)\]}>]+(?:\][^\s'\"`)\]}>]*)?)")
# Only shell fences are instructions the agent runs. A python/json/
# yaml/html/no-language fence showing `scripts/example.py` is a
# directory tree, output sample, or config example — flagging it
# trains users to ignore the linter.
COMMAND_FENCE_LANGS = {"bash", "sh", "shell", "zsh", "fish",
                       "console", "terminal", "shell-session",
                       "powershell", "pwsh", "ps1", "cmd", "bat",
                       "batch", "dash", "ksh", "mksh", "ash",
                       "csh", "tcsh", "nu", "nushell", "xonsh",
                       "elvish", "yash", "shellscript", "session",
                       "batchfile", "shell-session", "console",
                       "shellsession"}
# `TODO:` / `todo:` is unfinished work; a skill *about* TODO
# handling ("## TODO handling", "flag FIXME comments") is finished.
PLACEHOLDER_RE = re.compile(r"\b(TODO|TBD|FIXME|XXX)\s*[:(\-]", re.I)
# Unfinished forms without the colon: a list item that is just
# "- TODO write the steps", "Status: TBD.", lorem ipsum filler,
# "[insert your name here]", "{{placeholder}}". A skill *about*
# TODO handling stays clean: the marker must lead the line (after
# a list/quote/heading marker) or take a fill-in verb, and topic
# collocations ("TODO handling/scanning/management") are exempt.
PLACEHOLDER_LINE_RE = re.compile(
    r"^\s*(?:>\s*)*(?:#{1,6}\s+|(?:[-*+]|\d{1,9}[.)])\s+)?"
    r"(TODO|TBD|FIXME|XXX)\b"
    r"(?!\s*(?:[:\-]\s*)?(?:handling|scanning|management"
    r"|tracking|comments?|lists?|guide|detection|markers?"
    r"|triage|triaging)\b)", re.I)
PLACEHOLDER_FILL_RE = re.compile(
    r"\b(?:TODO|TBD|FIXME|XXX)\s+"
    r"(?:fill|write|add|insert|replace|complete|describe)\b"
    r"|\b(?:TODO|TBD|FIXME|XXX)\s*[.]\s*$"
    r"|\blorem\s+ipsum\b"
    r"|\[insert\s+[^\]]+\]|\[your\s+[^\]]+\bhere\]"
    r"|\{\{\s*(?:placeholder|todo|tbd|insert\b[^}]*"
    r"|your[-_ ][^}]*)\}\}"
    r"|\*\*\s*(?:TODO|TBD|FIXME|XXX)\s*\*\*"
    r"|\[\s*(?:TODO|TBD|FIXME|XXX)\s*\]"
    r"|\$\{\s*(?:TODO|PLACEHOLDER|YOUR_[A-Z0-9_]+)\s*\}"
    r"|\breplace\s+me\b|\byour-domain\.com\b"
    r"|example\.com/(?:your|my)-[\w-]+"
    r"|待補|待填|尚未完成|本節未完成"
    r"|\bXXX\s+(?:items?|things?|steps?)\b"
    r"|\|\s*(?:TBD|TODO)\s*\||\[your\s+[^\]]+\]"
    r"|ＴＯＤＯ|ＴＢＤ|__\s*(?:TODO|TBD|FIXME)\s*__"
    r"|\b(?:TODO|TBD|FIXME)\s+(?:later|soon)\b"
    r"|\(\s*(?:TODO|TBD|FIXME)\s*\)|\breplace[- ]me\b"
    r"|待完成|尚未填寫"
    r"|\bYOUR_[A-Z][A-Z0-9_]*\b", re.I)
PLACEHOLDER_LINE_ONLY_RE = re.compile(
    r"^\s*(?:>\s*)*(?:#{1,6}\s+|(?:[-*+]|\d{1,9}[.)])\s+)?"
    r"(?:coming\s+soon|under\s+construction)\s*[.!]?\s*$", re.I)
def _ignored(text):
    """`triggerkiln:ignore` exempts its line; the pre-rename
    `skillkiln:ignore` marker is still accepted (CHANGELOG
    promised it at the rename). Case-sensitive by design."""
    return "triggerkiln:ignore" in text or "skillkiln:ignore" in text


def _placeholder_hit(text):
    """True for an unfinished TODO/FIXME marker, exempting the
    topic forms a finished skill about TODOs uses: `TODO:
    handling`, `TODO-handling`, `Flag TODO: comments`. The
    guard forms `TODO: write the steps` still hit."""
    text = re.sub(r"[\u200b-\u200d\ufeff]", "", text)
    text = text.replace("&#58;", ":").replace("&colon;", ":")
    for m in re.finditer(
            r"\b(TODO|TBD|FIXME|XXX)\s*[:\-\u2014]\s*(\w+)?",
            text, re.I):
        following = (m.group(2) or "").lower()
        if following in ("handling", "scanning", "management",
                         "tracking", "comments", "comment",
                         "lists", "list", "guide", "detection",
                         "markers", "marker", "triage", "triaging"):
            continue
        before = text[:m.start()].rstrip().lower()
        if re.search(r"(?:flag|detect|scan|find|report|check"
                     r"|triage|triaging|handle|handling)"
                     r"(?:s|ging|ning)?\s*$", before):
            continue
        return True
    return False


ANGLE_PLACEHOLDER_RE = re.compile(r"<([A-Za-z][\w ./-]{1,58})>")
# Angle brackets that are markup, not unfinished placeholders.
HTML_TAGS = {"a", "abbr", "article", "aside", "audio", "b", "blockquote",
             "body", "br", "button", "canvas", "caption", "code",
             "details", "div", "em", "fieldset", "figcaption", "figure",
             "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
             "head", "header", "hr", "html", "i", "iframe", "img",
             "mark", "time", "wbr", "picture", "figure",
             "path", "circle", "rect", "line", "polyline",
             "polygon", "g", "defs", "use", "symbol", "text",
             "ellipse", "stop", "lineargradient",
             "input", "kbd", "label", "legend", "li", "main", "nav",
             "ol", "option", "p", "pre", "script", "section", "select",
             "source", "span", "strong", "style", "sub", "summary",
             "sup", "svg", "table", "tbody", "td", "textarea", "tfoot",
             "th", "thead", "title", "tr", "ul", "video"}
TRIGGER_WORDS = ("use when", "use this", "use for", "use to", "when ",
                 "before ", "after ", "whenever", "for requests",
                 "triggers when", "trigger when",
                 "triggered when", "trigger on", "invoke",
                 "apply when",
                 # CJK trigger phrasing: a Chinese/Japanese/Korean
                 # description is not missing its trigger just because
                 # it never says "use when".
                 "if the user", "handles", "apply to", "cuando",
                 "quando", "lorsque", "utiliser", "verwenden",
                 "usare quando", "da usare",
                 "使用時", "當使用者", "用於", "適用於", "啟用",
                 "用在", "觸發", "使用者要求", "使用者提供",
                 "使用する", "ときに", "場合", "際に",
                 "사용할 때", "사용하세요", "경우", "때",
                 # Imperative forms authors actually write
                 # ("Nutze … wenn", "Gebruik … wanneer",
                 # "Utilisez … lorsque") and simplified Chinese.
                 "nutze", "nutzen", "verwende", "gebruik", "wenn",
                 "quand", "falls", "sobald",
                 "wanneer", "utilisez", "utiliza", "utilize",
                 "当用户", "用户要求", "用户提供", "用于", "适用于",
                 "使用时", "触发", "启用", "用在",
                 "designed for", "intended for", "meant for",
                 "any time", "anytime", "activates",
                 "activate when", "should be used",
                 "trigger:", "triggers:", "prior to",
                 "時使用", "的時候使用", "时使用",
                 "usar cuando", "utiliser quand",
                 "verwenden wenn", "gebruik wanneer",
                 "usar quando", "usare quando", "使うとき",
                 "عندما", "استخدم", "когда", "используйте",
                 "जब", "उपयोग करें", "เมื่อ", "ใช้เมื่อ",
                 "khi người dùng", "sử dụng khi", "ketika",
                 "כאשר", "השתמש", "όταν", "χρησιμοποιήστε",
                 "gunakan ketika", "kullanıcı", "kiedy",
                 "gdy użytkownik", "když", "když uživatel",
                 "사용할 때", "cuando el usuario",
                 "lorsque l'utilisateur")
KNOWN_KEYS = {"name", "description", "license", "compatibility",
              "metadata", "allowed-tools",
              # Keys real loaders (e.g. Claude Code skills) accept;
              # warning on them trains users to ignore the linter.
              "argument-hint", "disable-model-invocation",
              "user-invocable", "model", "context", "agent", "hooks",
              "paths", "shell",
              "when_to_use", "arguments", "disallowed-tools",
              "effort"}
MAX_BODY_LINES = 500
MIN_DESC, MAX_DESC = 40, 1024

TEMPLATE = """---
name: "{name}"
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
    def __init__(self, severity, check, detail, line=None,
                 file="SKILL.md"):
        self.severity = severity  # "error" | "warning"
        self.check = check
        self.detail = detail
        self.line = line
        self.file = file

    def as_dict(self, file=None):
        return {"severity": self.severity, "check": self.check,
                "detail": self.detail, "line": self.line,
                "file": file or self.file}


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
    """Open-bracket count of a flow collection, ignoring quotes.
    An apostrophe inside a plain scalar (`[don't, Read]`) is not
    a quote opener; only a quote at a value boundary is."""
    depth, quote = 0, None
    for i, ch in enumerate(value):
        if quote:
            if ch == quote and (quote == "'" or i == 0
                                or value[i - 1] != "\\"):
                quote = None
        elif ch in "\"'" and (i == 0 or value[i - 1]
                                in " \t[{,:"):
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
    return depth


def _flow_mismatch(value):
    """True for `[a, b}` / `{a: 1]` — bracket kinds must match,
    a net-zero count is not valid YAML."""
    stack, quote = [], None
    for i, ch in enumerate(value):
        if quote:
            if ch == quote and (quote == "'" or i == 0
                                or value[i - 1] != "\\"):
                quote = None
        elif ch in "\"'" and (i == 0 or value[i - 1]
                                in " \t[{,:"):
            quote = ch
        elif ch in "[{":
            stack.append(ch)
        elif ch in "]}":
            if not stack or stack[-1] != ("[" if ch == "]"
                                          else "{"):
                return True
            stack.pop()
    return bool(stack)


def _is_multiline_start(value):
    """A quoted scalar or flow collection that continues on the
    next line — legal YAML (`description: "…` / `allowed-tools: [`),
    not an unterminated value."""
    if not value:
        return False
    if value[0] in "\"'":
        return not _quote_closed(value)
    return value[0] in "[{" and _flow_balance(value) > 0


_YAML_ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "t": "\t",
                 "\t": "\t", "n": "\n", "v": "\v", "f": "\f",
                 "r": "\r", "e": "\x1b", '"': '"', "/": "/",
                 "\\": "\\", " ": " ", "N": "\u0085",
                 "_": "\u00a0", "L": "\u2028", "P": "\u2029"}


def _yaml_dq(token):
    """Unescape a YAML double-quoted scalar, or None if invalid.
    YAML escapes are a superset of JSON's: `\\x41` and `\\_`
    are legal YAML a JSON parser rejects, so json.loads would
    false-positive a valid description as broken frontmatter."""
    body, out, i = token[1:-1], [], 0
    while i < len(body):
        ch = body[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        esc = body[i + 1:i + 2]
        if esc in _YAML_ESCAPES:
            out.append(_YAML_ESCAPES[esc])
            i += 2
        elif esc in ("x", "u", "U"):
            width = {"x": 2, "u": 4, "U": 8}[esc]
            digits = body[i + 2:i + 2 + width]
            if len(digits) != width or not re.fullmatch(
                    r"[0-9A-Fa-f]+", digits):
                return None
            code = int(digits, 16)
            if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                return None
            out.append(chr(code))
            i += 2 + width
        else:
            return None
    return "".join(out)


def _multiline_value(buffer):
    """Parse a closed multi-line quoted scalar / flow collection."""
    if buffer[0] in "\"'":
        m = re.match(r'^("(?:[^"\\]|\\.)*"'
                     r"|'(?:[^']|'')*')", buffer)
        if not m:
            return "\x00invalid:" + buffer
        token = m.group(1)
        if token[0] == '"':
            value = _yaml_dq(token)
            return value if value is not None \
                else "\x00invalid:" + buffer
        return token[1:-1].replace("''", "'")
    if _flow_mismatch(buffer) or re.search(
            r"[,{\[]\s*,|\[\s*,|\{\s*,", buffer):
        return "\x00invalid:" + buffer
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
    current_kind = None  # plain | block | empty | other
    nested_seen, nested_indent = set(), None
    deep_seen = {}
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
        if raw[:1] == "\u00a0" or re.match(r"^ +\t", raw):
            if current:
                fields[current] = (
                    "\x00invalid:tab/NBSP indentation; "
                    "YAML requires spaces")
            continue
        # Tabs may not indent or separate a key from its value in
        # YAML; a loader rejects the whole block. Report that
        # instead of the misleading "missing name" a tab after
        # `name:` otherwise produces.
        tab_key = re.match(
            r'^( *)(?:\"([^\"]+)\"' + r"|\'([^\']+)\'"
            r'|([A-Za-z0-9][\w.-]*))\s*:\t', raw)
        if tab_key and (base_indent is None
                        or indent <= base_indent):
            if base_indent is None:
                base_indent = indent
            current = next(g for g in tab_key.groups()[1:4] if g)
            fields[current] = ("\x00invalid:tab after the colon; "
                               "YAML requires spaces")
            current_kind, pending_block = "other", None
            nested_seen, nested_indent = set(), None
            deep_seen = {}
            continue
        if raw[:1] == "\t" and current:
            fields[current] = ("\x00invalid:tab indentation; "
                               "YAML requires spaces")
            continue
        # YAML keys may be quoted or have space before the colon;
        # keys are case-sensitive (`Name:` is not `name:` to a
        # loader). A tab after the colon or no space at all
        # (`name:probe`) is not a mapping entry.
        m = re.match(
            r'^( *)(?:"([^"]+)"|' + r"'([^']+)'"
            r'|([A-Za-z0-9][\w.-]*))[ ]*:(?: +(.*)|[ ]*)$', raw)
        if base_indent is None and m:
            base_indent = indent
        if m and indent <= (base_indent or 0):
            base_indent = indent
            pending_block = None
            current = next(g for g in m.groups()[1:4] if g)
            value = (m.group(5) or "").strip()
            # YAML anchors/tags are not part of the value a loader
            # reads: `name: &n my-skill`, `name: !!str my-skill`.
            anchor, tag = None, None
            while True:
                am = re.match(r"(?:&(\S+)|(!\S+))\s+(.*)$", value)
                if not am:
                    break
                anchor = am.group(1) or anchor
                tag = am.group(2) or tag
                value = am.group(3).strip()
            if tag in ("!!str", "!<tag:yaml.org,2002:str>") \
                    and value[:1] in "[{":
                # `!!str [a]` tags a sequence as a string; a YAML
                # loader rejects the node outright.
                value = "\x00invalid:tag !!str on a collection"
            elif tag == "!!seq" and value[:1] == "[":
                pass  # sequence where a sequence belongs
            elif tag == "!!map" and value[:1] == "{":
                pass
            elif tag and tag not in ("!!str",
                                   "!<tag:yaml.org,2002:str>"):
                # `!!int "123"` forces a non-string type; an
                # unknown `!tag` makes strict loaders reject the
                # block. Either way it is not the string the
                # field name promises.
                value = ("\x00non-string:" + value
                         if tag.startswith("!!")
                         else "\x00invalid:unknown tag " + tag)
            if re.fullmatch(r"\*\S+", value):
                # An alias to an anchor never defined is invalid
                # YAML, not a literal string starting with `*`.
                value = anchors.get(
                    value[1:],
                    "\x00invalid:undefined alias " + value)
            multi = value if _is_multiline_start(value) else None
            quoted = re.match(
                r'^("(?:[^"\\]|\\.)*"|' + r"'(?:[^']|'')*')"
                r'(?:\s+#.*)?$', value)
            if quoted and current in ("metadata", "hooks"):
                value = "\x00non-string:[quoted scalar]"
                quoted = None
            elif quoted:
                token = quoted.group(1)
                if token[0] == '"':
                    # YAML double-quoted scalars share JSON's escapes;
                    # `init` writes descriptions this way so a colon,
                    # a `#`, or a quote in the text cannot corrupt
                    # the frontmatter. A trailing ` # comment` after
                    # the closing quote is not part of the value.
                    parsed = _yaml_dq(token)
                    value = parsed if parsed is not None \
                        else "\x00invalid:" + value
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
                if value[:1] in ("@", "`", "%", ",", "]", "}"):
                    # Reserved/directive/flow indicators; a plain
                    # scalar may not start with any of them
                    # (`description: %YAML …` rejects at load).
                    value = "\x00invalid:" + value
                elif "\t" in value:
                    # A tab may not separate plain-scalar words.
                    value = "\x00invalid:tab in plain scalar"
                elif re.match(r"[-?:](?:\s|$)", value):
                    # `- item` / `? key` / `: value` is a block
                    # sequence/mapping indicator, not scalar text.
                    value = "\x00invalid:" + value
                elif value and value[:1] in ">|" and not re.fullmatch(
                        r"[>|](?:[+-]?\d*|\d+[+-]?)", value):
                    value = "\x00invalid:block scalar indicator"
                elif value.startswith("*") and not re.fullmatch(
                        r"\*\S+", value):
                    value = "\x00invalid:alias with trailing text"
                elif (value and value[:1] in "[{"
                        and (_flow_balance(value) != 0
                             or _flow_mismatch(value)
                             or re.search(r"[,{\[]\s*,|[,{\[]\s*[,]"
                                          r"|\[\s*,|\{\s*,",
                                          value)
                             or not re.fullmatch(
                                 r"(?:\[[^\]]*\]|\{[^}]*\})"
                                 r"(?:\s+#.*)?", value)
                             and _flow_balance(value) == 0
                             and re.search(
                                 r"[]}]\s+\S", value)
                             or any(a not in anchors for a in
                                    re.findall(r"\*([A-Za-z_]\w*)",
                                               value))
                             or re.search(
                                 r"\{[^}]*[\"'](\w[\w.-]*)[\"']"
                                 r"\s*:[^}]*[\"']\1[\"']\s*:",
                                 value)
                             or re.search(
                                 r"\{[^}]*\b(\w[\w.-]*)\s*:"
                                 r"[^}]*\b\1\s*:", value))):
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
                        or value in ("True", "False", "TRUE",
                                      "FALSE", "Yes", "No",
                                      "YES", "NO", "On", "Off",
                                      "ON", "OFF", "Null", "NULL")
                        or re.fullmatch(r"[-+]?\d[\d_.]*", value)
                        or re.fullmatch(
                            r"[-+]?(?:\d+\.?\d*|\.\d+)"
                            r"[eE][-+]?\d+", value)
                        or value.lower() in (
                            ".inf", "-.inf", "+.inf", ".nan")
                        or re.fullmatch(
                            r"\d{4}-\d{2}-\d{2}"
                            r"(?:[Tt ]\d{2}:\d{2}(?::\d{2})?"
                            r"(?:\.\d+)?(?:Z|[-+]\d{2}(?::\d{2})?)?)?",
                            value)
                        or value[:1] in "[{"):
                    # YAML typed value, not a string: loaders reject
                    # or misread it as a name/description. An empty
                    # value is just missing, not non-string.
                    value = "\x00non-string:" + value
            nested_seen, nested_indent = set(), None
            deep_seen = {}
            if multi is not None:
                fields[current] = ""
                pending_multi = [current, multi, anchor]
                current_kind = "other"
            elif re.fullmatch(r"[>|](?:[+-]?\d*|\d+[+-]?)", value):
                fields[current] = ""
                pending_block = current
                current_kind = "block"
            else:
                fields[current] = value
                current_kind = ("empty" if not value else
                                "other" if value.startswith("\x00")
                                or quoted else "plain")
            if anchor and multi is None:
                anchors[anchor] = fields[current]
        elif indent > (base_indent or 0) and current:
            # Continuation / folded block / nested mapping content:
            # belongs to the current top-level key, never replaces it.
            pending_block = None
            stripped = raw.strip()
            if fields[current].startswith("\x00invalid:"):
                continue
            if current_kind == "plain" and (
                    ": " in stripped or stripped.endswith(":")):
                # A plain scalar continued onto the next line may
                # not gain a `: ` — YAML reads it as a mapping
                # value inside a scalar and rejects the block.
                fields[current] = ("\x00invalid:plain scalar "
                                   "continuation contains `: `; "
                                   "quote the value")
                continue
            if current_kind == "empty":
                if nested_indent is None:
                    nested_indent = indent
                nested = re.match(
                    r'^(?:\"([^\"]+)\"' + r"|\'([^\']+)\'"
                    r'|([A-Za-z0-9][\w.-]*))\s*:(?: +(.*)|\s*)$',
                    stripped)
                deep = re.match(
                    r"^(?:-\s+)?(?:\"[^\"]+\"|\'[^\']+\'"
                    r"|[A-Za-z0-9][\w.-]*)\s*:(?: +(.*)|\s*)$",
                    stripped)
                deep_val = (deep.group(1) or "").strip() \
                    if deep else ""
                deep_key = re.match(
                    r"^(?:-\s+)?(?:\"([^\"]+)\"|'([^']+)'"
                    r"|([A-Za-z0-9_][\w.-]*|<<))\s*:",
                    stripped)
                if stripped.startswith("- "):
                    deep_seen = {k: v for k, v in deep_seen.items()
                                 if k <= indent}
                if deep_key and not stripped.startswith("- "):
                    kname = next(g for g in deep_key.groups()
                                 if g)
                    if kname == "<<":
                        fields[current] = (
                            "\x00invalid:merge key `<<` in "
                            f"`{current}`; loaders expand it "
                            "invisibly")
                        continue
                    seen_here = deep_seen.setdefault(indent, set())
                    if kname in seen_here and indent != nested_indent:
                        fields[current] = (
                            "\x00invalid:duplicate nested key "
                            f"`{kname}` under `{current}`")
                        continue
                    seen_here.add(kname)
                    deep_seen = {k: v for k, v in deep_seen.items()
                                 if k <= indent}
                if deep_val.startswith("*") and \
                        deep_val[1:].split()[0] not in anchors:
                    fields[current] = (
                        "\x00invalid:undefined alias "
                        + deep_val)
                    continue
                if deep and (
                        (deep_val[:1] in ('"', "'")
                         and not _quote_closed(deep_val))
                        or (bool(deep_val) and deep_val[:1] in "[{"
                            and not deep_val.endswith(("]", "}")))
                        or (deep_val
                            and deep_val[:1] not in "[{\"'"
                            and (": " in deep_val
                                 or deep_val.endswith(":")))):
                    # Invalid YAML at any depth rejects the whole
                    # frontmatter, not just the first nested level
                    # (`metadata: {owner: {name: "unclosed}}` in
                    # block form, list-of-maps children, ...).
                    fields[current] = (
                        "\x00invalid:nested value under "
                        f"`{current}` is not valid YAML")
                    continue
                if indent == nested_indent and nested \
                        and current in (
                            "name", "description", "license",
                            "compatibility", "when_to_use",
                            "model", "context", "agent",
                            "argument-hint", "shell", "author",
                            "homepage", "version", "effort",
                            "allowed-tools", "disallowed-tools",
                            "paths", "arguments",
                            "disable-model-invocation",
                            "user-invocable"):
                    # `effort:\n  level: high` is a map where a
                    # scalar belongs, however valid the YAML is.
                    fields[current] = (
                        "\x00non-string:[nested map]")
                    continue
                if indent == nested_indent and nested:
                    # Nested map (`metadata:` children): invalid
                    # YAML or a duplicate key in here rejects /
                    # silently overrides at load time too.
                    nkey = next(g for g in nested.groups()[:3] if g)
                    nval = (nested.group(4) or "").strip()
                    bad = nkey in nested_seen or (
                        nval[:1] in ('"', "'")
                        and not _quote_closed(nval)) or (
                        bool(nval) and nval[:1] in "[{"
                        and not nval.endswith(("]", "}"))) or (
                        bool(nval) and nval[:1] not in "[{\"'" and (
                            ": " in nval or nval.endswith(":")))
                    nested_seen.add(nkey)
                    if bad:
                        fields[current] = (
                            "\x00invalid:nested value under "
                            f"`{current}` is not valid YAML or "
                            "repeats a key")
                        continue
                elif indent == nested_indent \
                        and stripped.startswith("- ") \
                        and current in (
                        "name", "description", "license",
                        "compatibility", "when_to_use", "model",
                        "context", "agent", "argument-hint",
                        "shell", "author", "homepage", "version",
                        "effort", "metadata", "hooks",
                        "disable-model-invocation",
                        "user-invocable"):
                    # `description:` followed by a block sequence
                    # is a YAML list, not trigger text, however
                    # trigger-like the items read.
                    fields[current] = ("\x00non-string:"
                                       "[block sequence]")
                    continue
                elif indent == nested_indent and not \
                        stripped.startswith("- "):
                    # `description:` with the plain scalar on the
                    # next line; later continuations are plain.
                    current_kind = "plain"
            fields[current] = (fields[current] + " "
                               + stripped).strip()
        elif raw.strip():
            if base_indent is not None \
                    and indent <= base_indent \
                    and not pending_block:
                # An unindented non-key line (`garbage!!!` between
                # fields) is invalid YAML, not a continuation: a
                # plain scalar continues only when indented.
                key = current or "\x00garbage"
                fields[key] = ("\x00invalid:unindented line "
                               "in frontmatter is not a "
                               "`key: value` entry")
                current = None
                continue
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
    seen, dupes, base_indent = set(), [], None
    for raw in text.lstrip("\ufeff").splitlines()[1:]:
        if re.match(r"^---(\s+#.*)?\s*$", raw):
            break
        m = re.match(r'^( *)(?:"([^"]+)"|' + r"'([^']+)'"
                     r'|([A-Za-z0-9][\w.-]*))\s*:', raw)
        if m:
            indent = len(m.group(1))
            if base_indent is None:
                base_indent = indent
            if indent > base_indent:
                continue  # nested key, not a top-level duplicate
            base_indent = indent
            key = next(g for g in m.groups()[1:] if g)
            if key in seen and key not in dupes:
                dupes.append(key)
            seen.add(key)
    return dupes


@functools.lru_cache(maxsize=8192)
def _escapes(skill_dir, target):
    """True if a relative target resolves outside the skill folder —
    it exists on the author's machine but will not travel with the
    copied skill."""
    base = os.path.realpath(str(skill_dir))
    joined = os.path.realpath(os.path.join(base, target))
    try:
        return os.path.commonpath([base, joined]) != base
    except ValueError:
        return True  # different Windows drive: outside by definition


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
    # A destination wrapped across lines joins without a space
    # (`[g](references/\nguide.md)`); a quoted title on the
    # next line stays a title.
    text = re.sub(r"([^\s])\n[ \t]*(?=[^\s\"'])", r"\1", text)
    title = ""
    if text[:1] in ("\"", "'"):
        # Title only, empty destination: `[x]("TODO: fill")`.
        end = text.find(text[0], 1)
        return "", "", text[1:end] if end > 0 else text[1:]
    if text.startswith("<") and re.search(r"(?<!\\)>", text):
        end = re.search(r"(?<!\\)>", text).start()
        dest, rest = text[1:end], text[end + 1:]
        dest = dest.replace("\\>", ">")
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
    dest = html.unescape(dest)
    fragment = ""
    hash_m = re.search(r"(?<!\\)#", dest)
    if hash_m:
        fragment = unquote(dest[hash_m.end():])
        dest = dest[:hash_m.start()]
    return _link_target(dest, split_title=False), fragment, title


def _slugify(heading):
    """GitHub-style heading slug: lowercase, punctuation dropped,
    spaces become hyphens, CJK/underscore kept."""
    text = unicodedata.normalize("NFC", html.unescape(heading))
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"<((?:https?|ftp)://[^>]+)>", r"\1", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    # Reference/shortcut links render as their text:
    # `## [Guide][g]` slugs as `guide`, not `guideg`.
    text = re.sub(r"!?\[([^\]]*)\]\[[^\]]*\]", r"\1", text)
    text = re.sub(r"!?\[([^\]]*)\]", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    # Emphasis markers are not slug text (`## _Setup_` -> setup),
    # but an intra-word underscore is (`## snake_case` keeps it).
    text = re.sub(r"(?<!\w)__(.+?)__(?!\w)", r"\1", text)
    text = re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*|\*(.+?)\*|~~(.+?)~~",
                  lambda m: next(g for g in m.groups() if g), text)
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
    paragraph = []  # consecutive plain lines (setext heading text)
    in_comment = False
    for line in lines:
        fm = FENCE_RE.match(line)
        if fence is None and fm and not (
                fm.group(1).startswith("`") and "`" in fm.group(2)):
            fence = (fm.group(1)[0], len(fm.group(1)))
            prev, paragraph = "", []
            continue
        if fence is not None:
            if fm and fm.group(1)[0] == fence[0] \
                    and len(fm.group(1)) >= fence[1] \
                    and not fm.group(2).strip():
                fence = None
            prev, paragraph = "", []
            continue
        # An id inside an HTML comment or inline code is not a
        # navigation target, and `data-id=` is framework state:
        # none of them makes `#x` land anywhere.
        visible = line
        if in_comment:
            if "-->" in visible:
                visible = visible.split("-->", 1)[1]
                in_comment = False
            else:
                prev, paragraph = "", []
                continue
        visible = re.sub(r"<!--.*?-->", "", visible)
        if "<!--" in visible:
            visible = visible.split("<!--", 1)[0]
            in_comment = True
        code_free = re.sub(r"`[^`]*`", "", visible)
        for am in re.finditer(
                r"(?<![-\w])(?:id|name)\s*=\s*"
                r"(?:[\"']([^\"']+)[\"']|([^\s>]+))",
                code_free):
            targets.add((am.group(1) or am.group(2)).lower())
        line = visible
        heading = None
        # A heading inside a blockquote still renders and slugs.
        bare = re.sub(r"^\s*(?:>\s?)+", "", line)
        bare = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+(?=#{1,6}\s)",
                      "", bare)
        m = re.match(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", bare)
        if m:
            heading = m.group(1)
        elif paragraph and re.match(r"^\s*(=+|-+)\s*$", line):
            # Setext heading text may wrap over several lines;
            # the slug joins them all.
            heading = " ".join(paragraph)
        if heading is not None:
            custom = re.search(
                r"\{#([\w-]+)(?:\s[^}]*)?\}\s*$", heading)
            if custom:
                targets.add(custom.group(1).lower())
                heading = heading[:custom.start()]
            slug = _slugify(heading)
            if slug:
                # GitHub slugger: a generated `setup-1` that a
                # later literal "Setup 1" heading also wants
                # becomes `setup-1-1`, not a duplicate.
                original = slug
                while slug in counts:
                    counts[original] = counts.get(original, 0) + 1
                    slug = f"{original}-{counts[original]}"
                counts[slug] = 0
                targets.add(slug)
            paragraph = []
        elif line.strip() and not re.match(
                r"^\s*(?:[-*+]|\d+[.)])\s", line) \
                and not line.lstrip().startswith(("#", "|", ">")):
            paragraph.append(line.strip())
        else:
            paragraph = []
        prev = line
    return targets


_ANCHOR_CACHE = {}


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
    key = hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()
    if key not in _ANCHOR_CACHE:
        if len(_ANCHOR_CACHE) > 32:
            _ANCHOR_CACHE.clear()
        _ANCHOR_CACHE[key] = _anchor_targets(text)
    frag = unicodedata.normalize("NFC", frag)
    if frag.lower() not in _ANCHOR_CACHE[key]:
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
    ref = ref.replace("\x02", " ").replace("` ", " ")
    ref = ref.replace("\\", "/").removeprefix("./")
    ref = re.sub(r"(?<!:)/{2,}", "/", ref)
    ref = ref.split("#")[0]
    ref = re.sub(r"(\.[A-Za-z0-9]+)\?.*$", r"\1", ref)
    ref = re.sub(r"\?[^/]*=.*$", "", ref)
    ref = re.sub(r":\d+(?:-\d+)?(?::\d+)?$", "", ref).rstrip(".,;:")
    ref = re.sub(r":\*+$", "", ref)  # allowed-tools `run.py:*`
    if "[" not in ref:
        ref = ref.rstrip("]")
    if (not ref or ref.endswith("/") or "..." in ref
            or any(ch in ref for ch in "<>{}$|")
            or "%s" in ref or "%d" in ref
            or re.search(r"%[A-Za-z_]\w*%|%\d*d|%[YmdHMS]", ref)
            or re.search(r"\[[A-Za-z][\w-]*\]", ref)
            or re.search(r"/:[A-Za-z_]\w*(?:/|\.)", ref)
            or re.search(r"__[A-Z][A-Z0-9_]*__", ref)
            or re.search(r"\([A-Za-z][\w-]*\)", ref)):
        return None  # template: %tool%, guide-[lang], :lang
    return ref


def _safe_glob(skill_dir, pattern):
    """Glob that treats an invalid pattern (`references/[.md`)
    as matching nothing instead of raising ValueError/re.error
    out of lint — a malformed pattern is a finding, not a crash."""
    try:
        return list(Path(skill_dir).glob(pattern))
    except (ValueError, re.error, OSError, RecursionError):
        return []


@functools.lru_cache(maxsize=8192)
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
        found = None
        try:
            for entry in cur.iterdir():
                if unicodedata.normalize("NFC", entry.name) == \
                        unicodedata.normalize("NFC", part):
                    found = entry
                    break
        except OSError:
            return False
        if found is None:
            return False
        cur = found
    return cur.exists()


@functools.lru_cache(maxsize=4096)
def _actual_path(skill_dir, target):
    """The on-disk path for a reference, matching each component
    up to Unicode normalization: a link written NFD
    (`cafe\u0301.md`) names the NFC file on disk and vice versa,
    on filesystems where the two byte forms differ."""
    cur = Path(skill_dir)
    for part in str(target).replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        found = None
        try:
            for entry in cur.iterdir():
                if unicodedata.normalize("NFC", entry.name) == \
                        unicodedata.normalize("NFC", part):
                    found = entry
                    break
        except OSError:
            return cur / part
        if found is None:
            return cur / part
        cur = found
    return cur


_BUNDLED_DIRS = ("scripts", "references", "assets",
                 "tools", "hooks", "docs")
_OTHER_CWD = "\x00other"


def _split_shell(line):
    """Split a command line on &&, ||, ;, | outside quotes.
    Returns [(segment, operator_before), ...]."""
    parts, buf, quote, op = [], [], None, None
    bracket = 0  # [[ … && … ]] is one test, not two commands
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
        if two == "[[":
            bracket += 1
        elif two == "]]" and bracket:
            bracket -= 1
        if bracket and two in ("&&", "||"):
            buf.append(two)
            i += 2
            continue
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
        if ch == "&" and two != "&&" and (
                i == 0 or line[i - 1] not in ">&") and \
                line[i + 1:i + 2] != ">":
            parts.append(("".join(buf), op))
            buf, op = [], ";"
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
                "time", "command", "nohup",
                "builtin", "exec", "then", "do", "else",
                "and", "or", "not", "&", "call", "$", ">"):
            toks, changed = toks[1:], True
        elif head == "sudo":
            toks = toks[1:]
            while toks and toks[0].startswith("-"):
                flag = toks.pop(0)
                if flag in ("-u", "--user", "-g", "--group",
                            "-h", "--host", "-p", "--prompt",
                            "-C", "--close-from", "-T",
                            "--command-timeout") and toks:
                    toks.pop(0)
            changed = True
        elif head in ("nice", "env"):
            toks = toks[1:]
            while toks and (toks[0].startswith("-")
                            or re.match(r"^[A-Za-z_]\w*=",
                                        toks[0])):
                flag = toks.pop(0)
                if flag in ("-n", "--adjustment", "-u",
                            "--unset", "-C", "--chdir", "-S",
                            "--split-string") and toks:
                    toks.pop(0)
            changed = True
        elif head == "xargs":
            toks = toks[1:]
            while toks and toks[0].startswith("-"):
                flag = toks.pop(0)
                if flag in ("-n", "-P", "-L", "-s", "-E", "-a",
                            "-I", "-d", "-e", "--max-args",
                            "--max-procs", "--replace",
                            "--delimiter", "--arg-file") \
                        and toks:
                    toks.pop(0)
            changed = True
        elif head in ("uv", "poetry", "pipenv") \
                and len(toks) > 1 and toks[1] == "run":
            toks, changed = toks[2:], True
        elif head in ("timeout", "stdbuf", "watch", "parallel"):
            # Wrappers that run the next command as-is; their own
            # flags/duration are not the bundled file.
            toks = toks[1:]
            while toks and (toks[0].startswith("-")
                            or re.fullmatch(r"[\d.]+[smhd]?",
                                            toks[0])):
                flag = toks.pop(0)
                if flag in ("-n", "--interval", "-s", "--signal",
                            "-k", "--kill-after", "-i", "-o",
                            "-e", "--input", "--output",
                            "--error") and toks:
                    toks.pop(0)
            changed = True
    if toks:
        m = re.match(
            r"^(?:/|~[/\\]|[A-Za-z]:[/\\]).*[/\\]"
            r"(python3?|py|node|ruby|perl|php|sh|bash|zsh|"
            r"pwsh|powershell|deno|bun|tsx)(?:\.exe)?$",
            toks[0], re.I)
        if m:
            toks[0] = m.group(1).lower()
    return toks


def _resolve_cwd(cwd, target):
    """Working directory after `cd target`, as a bundled relative
    path, None for the skill root, or _OTHER_CWD for anywhere
    else (absolute, home, another project, a template variable).
    Only a known bundled cwd lets a bare filename be checked."""
    target = target.strip("\"'").rstrip("/")
    target = re.sub(
        r"^(?:\$\{?(?:env:)?(?:CLAUDE_SKILL_DIR|SKILL_DIR)"
        r"(?:[:=?+-][^}]*)?\}?|%(?:CLAUDE_SKILL_DIR|SKILL_DIR)%)"
        r"[/\\]", "", target, flags=re.I)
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
    if toks and toks[0].lower() in (
            "cd", "pushd", "set-location", "push-location",
            "sl", "chdir"):
        args = [t for t in toks[1:]
                if t.lower() not in ("/d", "-path", "-literalpath")]
        return args[0] if args else ""
    if toks and toks[0].lower() in ("popd", "pop-location"):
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
    # `--output references/generated.md` names a file the
    # command writes, whatever the command is.
    seg = re.sub(
        r"--[A-Za-z0-9_-]*(?:out|report|dest|target)"
        r"[A-Za-z0-9_-]*(?:=|\s+)[\"']?(?:\.[\\/])?"
        r"(?:scripts|references|assets|tools|hooks|docs)(?:[/\\][^\s\"';|&]+)?",
        " ", seg, flags=re.I)
    # `-o=path`, `dd of=path`, `DEST=path`, pwsh `-OutFile path`
    seg = re.sub(
        r"(?:^|\s)(?:-o=|of=|-OutFile\s+|-outfile\s+)"
        r"[\"']?(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs)"
        r"[/\\][^\s\"';|&]+", " ", seg, flags=re.I)
    seg = re.sub(r"\d*>&\d+", " ", seg)
    seg = re.sub(
        r"\b[A-Za-z_]*(?:OUT|REPORT|DEST|TARGET|OUTPUT)"
        r"[A-Za-z_]*=[\"']?(?:\.[\\/])?"
        r"(?:scripts|references|assets|tools|hooks|docs)[/\\][^\s\"';|&]+",
        " ", seg)
    if toks and toks[0] in ("unzip", "tar", "wget", "javac",
                            "install", "ssh-keygen", "openssl"):
        # Destination-directory / output flags: `unzip -d
        # references x.zip`, `tar -C references -xf x.tgz`,
        # `wget -P scripts URL`, `ssh-keygen -f scripts/id`,
        # `openssl req -out scripts/cert.pem`, `install -d
        # scripts/sub`, `javac -d scripts/classes A.java`.
        for i, tok in enumerate(toks):
            dest = None
            if tok in ("-d", "-C", "-P", "-f", "-out", "-keyout") \
                    and i + 1 < len(toks):
                dest = toks[i + 1]
            if dest and re.match(
                    r"^(?:\.[\\/])?(?:scripts|references"
                    r"|assets|tools|hooks|docs)(?:[/\\]|$)", dest):
                seg = seg.replace(dest, " ", 1)
    if toks and toks[0] not in ("grep", "egrep", "fgrep", "rg"):
        seg = re.sub(
            r"(?:^|\s)-o\s+[\"']?(?:\.[\\/])?"
            r"(?:scripts|references|assets|tools|hooks|docs)[/\\][^\s\"';|&]+",
            " ", seg)
    if not toks:
        return seg
    cmd = toks[0]
    drop_all = cmd in ("mkdir", "touch", "tee") or cmd.lower() in (
        "new-item", "set-content", "add-content", "out-file") or (
        cmd == "rm" and any(
            t == "--force" or re.match(r"^-[a-z]*f", t)
            for t in toks[1:])) or (
        cmd.lower() == "remove-item" and any(
            t.lower() == "-force" for t in toks[1:]))
    if drop_all:
        keep = set()
        for i, tok in enumerate(toks):
            if tok in ("<", "-r", "--reference") \
                    and i + 1 < len(toks):
                keep.add(toks[i + 1])
        for tok in toks[1:]:
            if tok not in keep and re.match(
                    r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/", tok):
                seg = seg.replace(tok, " ", 1)
    elif cmd in ("curl", "wget"):
        # `curl -o scripts/dl.py URL` / `wget -O ref.md URL`
        # create the destination; an upload (`-T`) or input list
        # (`-i`) reads a bundled file and stays checked.
        flags = ("-o", "--output") if cmd == "curl" else (
            "-O", "--output-document")
        for i, tok in enumerate(toks):
            dest = None
            if tok in flags and i + 1 < len(toks):
                dest = toks[i + 1]
            elif any(tok.startswith(f + "=") for f in flags
                     if f.startswith("--")):
                dest = tok.split("=", 1)[1]
            if dest and re.match(
                    r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/", dest):
                seg = seg.replace(dest, " ", 1)
    elif cmd == "git" and len(toks) > 1 and toks[1] == "clone":
        args = [t for t in toks[2:] if not t.startswith("-")]
        if len(args) >= 2 and re.match(
                r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/", args[-1]):
            seg = seg.replace(args[-1], " ", 1)
    elif cmd in ("virtualenv",) or (
            cmd in ("python", "python3", "py")
            and toks[1:3] == ["-m", "venv"]):
        args = [t for t in toks[1:] if not t.startswith("-")
                and t not in ("venv",)]
        if args and re.match(
                r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/", args[-1]):
            seg = seg.replace(args[-1], " ", 1)
    elif cmd in ("tar", "zip", "ffmpeg", "convert", "magick",
                 "copy", "xcopy", "move", "robocopy"):
        # Archive/media/copy destinations are created:
        # `tar -czf references/b.tgz in`, `zip references/b.zip
        # in`, `ffmpeg -i in assets/out.mp4`, `convert in
        # assets/out.png`, cmd `copy in references\out.txt`.
        # Sources stay checked (`ffmpeg -i assets/in.mp4 out`).
        args = [t for t in toks[1:] if not t.startswith("-")]
        dest = None
        if cmd == "tar":
            for i, tok in enumerate(toks):
                flags = tok.lstrip("-")
                if re.fullmatch(r"[a-z]+", flags) \
                        and "f" in flags and "c" in flags \
                        and i + 1 < len(toks):
                    dest = toks[i + 1]
                elif tok.startswith("--file="):
                    dest = tok.split("=", 1)[1]
        elif cmd == "zip":
            dest = args[0] if args else None
        elif args:
            dest = args[-1]
        if dest and re.match(
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs)"
                r"[/\\]", dest):
            seg = seg.replace(dest, " ", 1)
    elif cmd == "gh" and toks[1:3] == ["repo", "clone"]:
        args = [t for t in toks[3:] if not t.startswith("-")]
        if len(args) >= 2 and re.match(
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs)"
                r"[/\\]", args[-1]):
            seg = seg.replace(args[-1], " ", 1)
    elif cmd == "uv" and len(toks) > 1 and toks[1] in (
            "venv", "init"):
        args = [t for t in toks[2:] if not t.startswith("-")]
        if args and re.match(
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs)"
                r"[/\\]", args[-1]):
            seg = seg.replace(args[-1], " ", 1)
    elif cmd.lower() in ("copy-item", "move-item") or cmd in (
            "cp", "mv", "install", "ln", "rsync"):
        for i, tok in enumerate(toks):
            dest = None
            if tok in ("-t", "--target-directory") \
                    and i + 1 < len(toks):
                dest = toks[i + 1]
            elif tok.startswith("--target-directory="):
                dest = tok.split("=", 1)[1]
            if dest and re.match(
                    r"^(?:\.[\\/])?(?:scripts|references"
                    r"|assets|tools|hooks|docs)(?:[/\\]|$)", dest):
                seg = seg.replace(dest, " ", 1)
        args = [t for t in toks[1:] if not t.startswith("-")]
        if len(args) >= 2 and not any(
                t in ("-t", "--target-directory")
                or t.startswith("--target-directory=")
                for t in toks) and re.match(
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs)"
                r"[/\\]", args[-1]):
            seg = seg.replace(args[-1], " ", 1)
    return seg


def _bare_file_refs(toks, cwd):
    """Files a command run from a bundled cwd reads by bare name:
    `cd scripts && python3 gone.py`, `cd references && cat
    guide.md`, `cd scripts && ./gone.sh`. Only the file argument
    counts — `python3 run.py output.json` writes output.json,
    `make test` and `python3 -c ...` name no bundled file."""
    if not toks or cwd == _OTHER_CWD:
        return []
    cmd, args = toks[0], toks[1:]
    refs = []
    def add(name):
        name = name.rstrip(")}];")
        if (name and name not in ("-", ".", "..")
                and not name.startswith("-")
                and "\x01" not in name
                and not re.match(r"^[A-Za-z][\w+.-]*:", name)
                and not any(ch in name for ch in "<>{}$|*?%")):
            if re.match(r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/",
                        name):
                return  # explicit form, handled by the path scan
            if cwd is None and not (
                    "/" in name or "\\" in name
                    or re.search(r"\.[A-Za-z0-9]+$", name)):
                return  # bare word at root is not a file claim
            if cwd is None:
                refs.append(name.removeprefix("./")
                            .replace("\\", "/"))
            else:
                refs.append(_resolve_relative(
                    cwd, name.removeprefix("./")))
    if cmd in ("deno", "bun", "tsx", "ts-node"):
        args = args[1:] if args and args[0] == "run" else args
        for arg in args:
            if arg.startswith("-"):
                continue
            if not re.match(r"^[A-Za-z][\w+.-]*://", arg):
                add(arg.strip("\"'"))
            break
    elif cmd in ("cmd", "cmd.exe"):
        rest = [a for a in args if a.lower() not in ("/c", "/k")]
        if rest:
            add(rest[0].strip("\"'").replace("\\", "/"))
    elif cmd in ("python", "python3", "py", "sh", "bash", "zsh",
                 "node", "ruby", "perl", "php", "Rscript",
                 "julia", "lua", "osascript", "groovy", "kotlin"):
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
    elif cmd.lower() in ("cat", "head", "tail", "less", "more",
                         "bat", "source", ".", "get-content",
                         "type", "gc"):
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
    elif cmd in ("pwsh", "powershell"):
        i = 0
        while i < len(args):
            arg = args[i]
            if arg.lower() in ("-file", "-f") and i + 1 < len(args):
                add(args[i + 1].strip("\"'"))
                break
            if arg.lower() in ("-command", "-c", "-encodedcommand"):
                break  # inline code, not a bundled file
            if not arg.startswith("-"):
                add(arg.strip("\"'"))
                break
            i += 1
    elif cmd.lower() in ("grep", "egrep", "fgrep", "rg",
                         "ripgrep", "select-string", "sls"):
        # First non-flag argument is the pattern; the rest are
        # files. `-f patterns.txt` reads its pattern file too.
        seen_pattern, i = False, 0
        while i < len(args):
            arg = args[i]
            if arg in ("-f", "--file") and i + 1 < len(args):
                add(args[i + 1].strip("\"'"))
                i += 2
                continue
            if arg.startswith("--file="):
                add(arg.split("=", 1)[1].strip("\"'"))
                i += 1
                continue
            if re.match(r"^-[a-zA-Z]*f(.+)$", arg) \
                    and not arg.startswith("--"):
                add(re.match(r"^-[a-zA-Z]*f(.+)$", arg)
                    .group(1).strip("\"'"))
                i += 1
                continue
            if arg.startswith(("--regexp=", "-e")) \
                    and len(arg) > 2:
                seen_pattern = True
                i += 1
                continue
            if arg in ("-e", "--regexp"):
                seen_pattern = True
                i += 2
                continue
            if arg == "--":
                i += 1
                continue
            if arg in ("-m", "-A", "-B", "-C", "--max-count",
                       "--context", "--after-context",
                       "--before-context", "-d", "--directories",
                       "--exclude", "--include", "--label",
                       "--color", "-g", "--glob", "-D",
                       "--devices", "-Path", "-LiteralPath"):
                i += 2  # flag value, not the pattern
                continue
            if re.match(r"^-[a-zA-Z]*[mABC]\d+$", arg):
                i += 1  # attached value: -m5, -A2
                continue
            if arg.startswith("-") or arg in (">", ">>", "<"):
                i += 1
                continue
            if i and args[i - 1] in (">", ">>"):
                i += 1
                continue
            if not seen_pattern:
                seen_pattern = True
            else:
                add(arg.strip("\"'"))
            i += 1
    elif cmd in ("jq", "yq"):
        # First non-flag argument is the filter; `-f` names a
        # filter file; remaining arguments are input files.
        seen_filter, i = False, 0
        while i < len(args):
            arg = args[i]
            if arg in ("-f", "--from-file") and i + 1 < len(args):
                add(args[i + 1].strip("\"'"))
                seen_filter = True
                i += 2
                continue
            if arg in ("--arg", "--argjson"):
                i += 3  # name and value, neither is a file
                continue
            if arg in ("--slurpfile", "--rawfile"):
                if i + 2 < len(args):
                    add(args[i + 2].strip("\"'"))
                i += 3  # name plus the file it reads
                continue
            if arg == "-L":
                i += 2
                continue
            if arg.startswith("-") or arg in (">", ">>", "<"):
                i += 1
                continue
            if i and args[i - 1] in (">", ">>"):
                i += 1
                continue
            if not seen_filter:
                seen_filter = True
            else:
                add(arg.strip("\"'"))
            i += 1
    elif cmd in ("awk", "gawk", "mawk", "sed"):
        # First positional is the script (unless -e/-f gave
        # one); the rest are input files it reads.
        seen_script, i = False, 0
        while i < len(args):
            arg = args[i]
            if arg in ("-f", "--file") and i + 1 < len(args):
                add(args[i + 1].strip("\"'"))
                seen_script = True
                i += 2
                continue
            if arg.startswith("--file="):
                add(arg.split("=", 1)[1].strip("\"'"))
                seen_script = True
                i += 1
                continue
            if arg in ("-e", "--expression") \
                    and i + 1 < len(args):
                seen_script = True
                i += 2
                continue
            if arg.startswith(("--expression=", "-e")) \
                    and len(arg) > 2:
                seen_script = True
                i += 1
                continue
            if arg in ("-v", "-F", "--assign",
                       "--field-separator") \
                    and i + 1 < len(args):
                i += 2
                continue
            if arg.startswith("-") or arg in (">", ">>", "<"):
                i += 1
                continue
            if i and args[i - 1] in (">", ">>"):
                i += 1
                continue
            if not seen_script:
                seen_script = True
            else:
                add(arg.strip("\"'"))
            i += 1
    elif cmd in ("diff", "cmp", "md5sum", "sha1sum", "sha256sum",
                 "unzip", "sqlite3"):
        for arg in args:
            if not arg.startswith("-"):
                add(arg.strip("\"'"))
                if cmd == "sqlite3":
                    break  # later args are SQL, not files
    elif "/" in cmd or "\\" in cmd:
        if not cmd.startswith(("/", "~", "$")):
            # ./gone.sh, sub/gone.sh, .\gone.ps1 run directly
            add(cmd.replace("\\", "/"))
    elif re.search(r"\.(bat|cmd|ps1|sh)$", cmd, re.I):
        add(cmd)  # gone.bat run by bare name from a bundled cwd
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
            if cwd not in (None, _OTHER_CWD) \
                    and re.fullmatch(r"[A-Za-z_]\w*", module):
                # `cd scripts && python3 -m gone`: a non-stdlib
                # bare module resolves from the bundled cwd.
                stdlib = getattr(sys, "stdlib_module_names",
                                 {"json", "http", "os", "sys",
                                  "re", "math", "time", "pathlib",
                                  "unittest", "pip", "venv",
                                  "ensurepip", "site", "io",
                                  "collections", "itertools",
                                  "functools", "typing", "enum",
                                  "dataclasses", "argparse",
                                  "subprocess", "shutil", "glob",
                                  "hashlib", "random", "string",
                                  "textwrap", "datetime", "csv",
                                  "sqlite3", "urllib", "email",
                                  "html", "xml", "logging",
                                  "threading", "multiprocessing",
                                  "asyncio", "socket", "ssl",
                                  "zipfile", "tarfile", "gzip",
                                  "base64", "uuid", "tempfile",
                                  "contextlib", "operator",
                                  "warnings", "traceback",
                                  "inspect", "ast", "dis",
                                  "compileall", "pdb", "profile",
                                  "timeit", "doctest", "test"})
                if module in stdlib:
                    return None
                base = f"{cwd}/{module}"
                primary = f"{base}.py"
                return (primary, (primary,
                                  f"{base}/__init__.py",
                                  f"{base}/__main__.py"))
            if not re.fullmatch(
                    r"(?:scripts|references|assets|tools|hooks|docs)"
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


def _substitute_vars(segment, variables):
    """Expand literal `$F` / `${F}` / `$env:F` / `%F%` uses with
    the value in force at this point. `$F2` is a different
    variable from `$F`; `${F}2` appends to the value."""
    for name, value in list(variables.items()):
        esc = re.escape(name)
        if value in _BUNDLED_DIRS or re.match(
                r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/", value):
            segment = re.sub(
                r"\$\{" + esc + r"(?:[:=][-+?][^}]*)?\}[/\\]",
                value.rstrip("/") + "/", segment)
            segment = re.sub(
                r"(?:\$env:|\$)" + esc + r"[/\\]",
                value.rstrip("/") + "/", segment)
            segment = re.sub(r"%" + esc + r"%[/\\]",
                             value.rstrip("/") + "/", segment)
            segment = re.sub(
                r"\$\{" + esc + r"\}(?=[\s\"';|&)]|$)",
                value, segment)
            segment = re.sub(
                r"\$" + esc + r"(?=[\s\"';|&)]|$)",
                value, segment)
        elif re.fullmatch(r"[\w.-]+\.[A-Za-z0-9]+", value):
            segment = re.sub(r"\$\{" + esc + r"\}", value,
                             segment)
            segment = re.sub(
                r"(?:\$env:|\$)" + esc + r"(?![A-Za-z0-9_])",
                value, segment)
            segment = re.sub(r"%" + esc + r"%", value, segment)
        elif re.fullmatch(r"[\w-]+", value):
            segment = re.sub(r"\$\{" + esc + r"\}", value,
                             segment)
            segment = re.sub(
                r"\$" + esc + r"(?=[./\s\"';|&)]|$)",
                value, segment)
    return segment


def _strip_comment(line):
    """Cut a shell comment: `#` at a word boundary outside
    quotes. A `#` inside quotes (`echo "hi # there"; run x`)
    is text, and the command after it still runs."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and (quote == "'" or i == 0
                                or line[i - 1] != "\\"):
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t;&|("):
            return line[:i]
    return line


def _guard_names(segment):
    """Paths an existence test names, quoted space paths whole:
    `[ -f "scripts/my tool.py" ]`, `Test-Path 'a b.ps1'`."""
    names = []
    for m in re.finditer(
            r"-[fexrs]\s+(?:\"([^\"]+)\"|'([^']+)'"
            r"|([^\s\"';\]]+))", segment):
        names.append(next(g for g in m.groups() if g))
    for m in re.finditer(
            r"(?i)Test-Path\s+(?:-Path\s+|-LiteralPath\s+)?"
            r"(?:\"([^\"]+)\"|'([^']+)'|([^\s\"';)}]+))",
            segment):
        names.append(next(g for g in m.groups() if g))
    return names


def _command_refs(line, absolute=False, cwd=None, direct_out=None,
                  state=None):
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
    if stripped.startswith("#") or re.match(
            r"(?i)(?:rem\b|::|@rem\b)", stripped):
        return []
    # Escaped spaces (`scripts/my\ tool.py`, pwsh backtick-space)
    # are one path, not a truncated `scripts/my`.
    line = line.replace("\\ ", "\x02").replace("` ", "\x02")
    if absolute and re.fullmatch(
            r"(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/[^\s|]+"
            r"(?:\s*\|\s*(?:\./)?(?:scripts|references|assets|tools|hooks|docs)"
            r"/[^\s|]+)+", stripped):
        return []  # quoted alternation, not a pipe
    line = _strip_comment(line)
    # `scripts/a.py|scripts/b.py` is an alternation template, not
    # a pipe between two commands.
    line = re.sub(
        r"(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/[^\s'\"`|]+"
        r"\|(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/[^\s'\"`|]+",
        " ", line)
    # Mark skill-dir-variable references so cwd resolution leaves
    # them at the skill root.
    line = re.sub(
        r"(?:\$\{?(?:env:)?(?:CLAUDE_SKILL_DIR|SKILL_DIR)"
        r"(?:[:=?+-][^}]*)?\}?|%(?:CLAUDE_SKILL_DIR|SKILL_DIR)%)"
        r"[\"']?[/\\](?=(?:scripts|references|assets|tools|hooks|docs)[/\\])",
        "\x01", line, flags=re.I)
    line = re.sub(
        r"\$\{[A-Za-z_]\w*[:=]?-?((?:scripts|references|assets|tools|hooks|docs)"
        r"/[^}\s]+)\}", r"\1", line)
    # `${DIR:-scripts}/gone.py` defaults to the bundled folder.
    line = re.sub(
        r"\$\{[A-Za-z_]\w*[:=]?-?((?:scripts|references|assets|tools|hooks|docs))"
        r"\}/", r"\1/", line)
    # Existence guards are scoped: `[ -f x ] && run x` is optional
    # by design, but `; run x` after it, or `|| run x` (runs
    # exactly when x is missing), is unconditional. An
    # `if [ -f x ]; then … fi` block guards its body, across
    # fence lines too (state carries the stack between lines).
    if state is None:
        state = {"stack": [], "carry": set(), "heredoc": []}
    # Literal assignments (`DIR=scripts`, `F=gone.py`) make the
    # later `$DIR/gone.py` / `$F` a bundled reference, in shell
    # order: a reassignment after the use does not rewrite it,
    # and an overwritten value that never runs is not a
    # reference. Only literal values are tracked; `$HOME/…`
    # stays someone else's. Substitution happens per segment
    # below, with the values in force at that point.
    variables = state.setdefault("vars", {})
    if state.get("depth", 0) > 100:
        return []  # eval/eval/… nesting: a finding cap, not a
        # RecursionError traceback (exit-code contract)
    chain = set(state.get("carry") or ())
    state["carry"] = set()
    created = state.setdefault("created", {})
    if isinstance(created, (set, list)):
        created = state["created"] = {k: 0 for k in created}
    written = state.setdefault("written", {})
    or_chain = set()
    refs = []
    segments = _split_shell(line)
    for idx, (segment, op_before) in enumerate(segments):
        segment = _substitute_vars(segment, variables)
        _stripped = segment.strip()
        if len(_stripped) >= 2 and _stripped[0] in chr(34)+chr(39) \
                and _stripped[-1] == _stripped[0] \
                and " " in _stripped:
            # A quoted whole command (hooks YAML value):
            # `"python3 scripts/check.py"` tokenizes as a
            # command, not as one filename with spaces.
            segment = _stripped[1:-1]
        segments[idx] = (segment, op_before)
        if op_before in (";", "|", "||") and segment.strip() \
                and not re.match(r"\s*and\b", segment):
            # fish `test -f x; and run x` keeps the guard;
            # `; or run x` runs when x is missing.
            chain = set()
        guards = set(chain)
        if op_before == "||":
            guards |= or_chain
        for guarded in state["stack"]:
            if isinstance(guarded, tuple):
                if not guarded[1]:
                    guards |= guarded[0]
            else:
                guards |= guarded
        cond_level = len(state["stack"]) + (
            1 if (chain or or_chain)
            and op_before in ("&&", "||") else 0)
        op_after = (segments[idx + 1][1]
                    if idx + 1 < len(segments) else None)
        toks = _command_tokens(segment)
        if idx > 0 and ((segments[idx - 1][0].strip() == "false"
                         and op_before == "&&")
                        or (segments[idx - 1][0].strip() == "true"
                            and op_before == "||")):
            continue  # short-circuited: this segment never runs
        # Assignments in shell order. A pure assignment segment
        # updates the tracked value and references nothing itself
        # (an overwritten value never runs); an env-prefix
        # (`F=x cmd $F`) expands $F with the old value and does
        # not persist.
        assign_only = re.fullmatch(
            r"\s*(?:export\s+|local\s+|readonly\s+"
            r"|declare\s+(?:-\w+\s+)?|typeset\s+)?"
            r"((?:\$env:|\$)?[A-Za-z_]\w*\+?="
            r"(?:\"[^\"]*\"|'[^']*'|\S+)"
            r"(?:\s+(?:\$env:|\$)?[A-Za-z_]\w*\+?="
            r"(?:\"[^\"]*\"|'[^']*'|\S+))*)\s*",
            segment)
        fish_set = re.fullmatch(
            r"\s*set\s+(?:-\w+\s+)*([A-Za-z_]\w*)\s+"
            r"(\"[^\"]*\"|'[^']*'|\S+)\s*", segment)
        pwsh_set = re.fullmatch(
            r"\s*\$(?:env:)?([A-Za-z_]\w*)\s*=\s*"
            r"(\"[^\"]*\"|'[^']*'|\S+)\s*", segment)
        for_loop = re.match(
            r"\s*for\s+([A-Za-z_]\w*)\s+in\s+(\S+)",
            segment)
        if assign_only or fish_set or pwsh_set or for_loop:
            pairs = []
            if assign_only:
                pairs = re.findall(
                    r"(?:\$env:|\$)?([A-Za-z_]\w*)(\+?)="
                    r"(\"[^\"]*\"|'[^']*'|\S+)",
                    assign_only.group(1))
            elif fish_set:
                pairs = [(fish_set.group(1), "",
                          fish_set.group(2))]
            elif pwsh_set:
                pairs = [(pwsh_set.group(1), "",
                          pwsh_set.group(2))]
            else:
                pairs = [(for_loop.group(1), "",
                          for_loop.group(2))]
                # Every listed file is iterated over, not just
                # the first: `for F in scripts/a.py
                # scripts/b.py; do python3 $F; done`.
                rest = segment[for_loop.end():]
                items = [for_loop.group(2)] + [
                    t.strip("\"'") for t in rest.split()
                    if t not in ("do", "done")]
                for item in items:
                    bm = re.search(
                        r"\{([\w.-]+(?:,[\w.-]+)+)\}", item)
                    variants = [item[:bm.start()] + o
                                + item[bm.end():]
                                for o in bm.group(1).split(",")
                                ] if bm else [item]
                    for variant in variants:
                        if re.match(
                                r"^(?:\./)?[\w.-]+(?:/[\w.-]+)+"
                                r"$", variant):
                            refs.append(
                                variant.removeprefix("./"))
            if not segment.lstrip().startswith("("):
                for name, plus, value in pairs:
                    value = value.strip("\"'") \
                        .replace("\x02", " ") \
                        .removeprefix("./").removeprefix(".\\")
                    if plus and name in variables:
                        value = variables[name] + value
                    variables[name] = value
            for inner in re.findall(r"\$\(([^)]*)\)",
                                    segment):
                refs += _command_refs(
                    inner, absolute=absolute, cwd=cwd,
                    direct_out=direct_out,
                    state={"stack": state["stack"],
                           "carry": guards, "heredoc": [],
                           "vars": variables,
                           "created": created,
                           "written": written,
                           "depth": state.get("depth", 0) + 1})
            continue
        if re.fullmatch(r"\s*unset\s+[A-Za-z_]\w*\s*",
                        segment):
            variables.pop(segment.split()[-1], None)
            continue
        env_prefix = re.match(
            r"^(\s*(?:[A-Za-z_]\w*="
            r"(?:\"[^\"]*\"|'[^']*'|\S+)\s+)+)(?=\S)",
            segment)
        if env_prefix:
            segment = segment[env_prefix.end():]
            segments[idx] = (segment, op_before)
            toks = _command_tokens(segment)
        target = _cd_target(segment)
        if target is not None:
            # A pipelined cd runs in a subshell; it does not move
            # the commands after the pipe.
            if op_before != "|" and op_after != "|":
                cwd = _resolve_cwd(cwd, target.replace("\x01", ""))
            continue
        if toks and toks[0] in ("fi", "done", "end"):
            if state["stack"]:
                top = state["stack"].pop()
                if isinstance(top, tuple) and len(top) > 2 \
                        and top[2] == "until":
                    # `until [ -f x ]; do …; done` exits only
                    # once x exists.
                    created.update({k: 0 for k in top[0]})
            continue
        if re.match(r"\s*elif\b", segment) and state["stack"] \
                and not re.search(r"-[fexrs]\s|Test-Path", segment):
            top = state["stack"][-1]
            if isinstance(top, tuple):
                state["stack"][-1] = (top[0], True)
            continue
        if re.match(r"\s*else\b", segment) and state["stack"]:
            top = state["stack"][-1]
            if isinstance(top, tuple):
                state["stack"][-1] = (top[0], not top[1])
            # `else python3 scripts/gone.py` on one segment: the
            # else branch runs exactly when the guard failed.
            rest = segment.strip()[4:].strip(" :")
            if rest:
                refs += _command_refs(
                    rest, absolute=absolute, cwd=cwd,
                    direct_out=direct_out,
                    state={"stack": state["stack"],
                           "carry": set(), "heredoc": [],
                           "vars": variables,
                           "created": created})
            continue
        if re.match(r"\s*(?:!\s*)?(?:\[\[?|test\b)", segment) \
                and op_after == "||" and re.search(
                    r"!\s*(?:\[\[?|test\b)|\[\[?\s+!\s|test\s+!\s",
                    segment):
            for name in _guard_names(segment):
                resolved = name.replace("\x01", "") \
                    .removeprefix("./")
                or_chain.add(resolved)
                chain.add(resolved)  # for `||` at end of line:
                # the guard carries to the next fence line
            continue
        guard = []
        if not re.search(
                r"(?:\[\[?|test|if|while)\s+!\s"
                r"|!\s*(?:\[\[?|test\b)|\bnot\s+test\b"
                r"|(?i:-not\s+Test-Path)", segment) and re.search(
                r"(?:\[\[?\s|\btest\s|Test-Path\s"
                r"|(?:if|elif|while)\s+(?:\[\[?|test\b"
                r"|\(\s*Test-Path))", segment):
            guard = _guard_names(segment)
        if re.search(r"\s-o\s|\s-or\s|\|\|", segment) \
                and len(guard) > 1:
            # `[ -f a -o -f b ] && run a`: b alone can satisfy
            # the test while a is missing — no guard for either.
            guard = []
        if guard and re.search(r"\}\s*else\s*\{", segment):
            rest = re.split(r"\}\s*else\s*\{", segment)[-1]
            rest = rest.strip().rstrip("}").strip()
            if rest:
                refs += _command_refs(
                    rest, absolute=absolute, cwd=cwd,
                    direct_out=direct_out,
                    state={"stack": [], "carry": set(),
                           "heredoc": [], "vars": variables,
                           "created": created})
            continue
        if guard:
            found_guards = set()
            for name in guard:
                name = name.replace("\x01", "")
                if re.match(r"^(?:\./)?(?:scripts|references"
                            r"|assets|tools|hooks|docs)/", name):
                    resolved = _resolve_ref(cwd, name)
                elif cwd not in (None, _OTHER_CWD):
                    resolved = _resolve_relative(cwd, name)
                else:
                    resolved = name.removeprefix("./")
                if resolved:
                    found_guards.add(resolved)
            chain |= found_guards
            if op_after == "||" and idx + 1 < len(segments) \
                    and re.match(r"\s*(?:exit|return)\b",
                                 segments[idx + 1][0]):
                or_chain |= found_guards
            head = segment.strip().split(None, 1)[0] \
                if segment.strip() else ""
            if head in ("if", "while", "until"):
                state["stack"].append(
                    (found_guards, False, head))
            elif head == "elif" and state["stack"]:
                state["stack"][-1] = (found_guards, False)
            continue  # the test itself reads nothing
        if toks and toks[0] in ("exit", "return") \
                and op_before == "||":
            created.update({k: 0 for k in (chain or or_chain)})
            continue
        if toks and toks[0] in ("[", "[[", "test") and not guard:
            continue  # `[ "$x" = scripts/gone.py ]` compares text
        if re.match(r"\s*(?:if|elif|while)\s+(?:!\s*)?"
                    r"(?:\[\[?|test\b|not\s+test\b)", segment):
            if re.search(r"\bif\s+!|\bnot\s+test\b|"
                         r"\[\[?\s+!\s", segment):
                neg_guards = set()
                for name in _guard_names(segment):
                    neg_guards.add(
                        name.replace("\x01", "")
                        .removeprefix("./"))
                if neg_guards and op_after in (";", None):
                    # then-branch runs when missing; else-branch
                    # is the guarded one.
                    state["stack"].append((neg_guards, True))
            # Pure test segment (`if ! [ -f x ]`): reads nothing.
            # `[ ! -f x ] || run x` runs only when x exists.
            if op_after == "||":
                for name in _guard_names(segment):
                    name = name.replace("\x01", "")
                    resolved = _resolve_ref(cwd, name) \
                        if re.match(r"^(?:\./)?(?:scripts"
                                    r"|references|assets)/", name) \
                        else name.removeprefix("./")
                    if resolved:
                        chain.add(resolved)
            continue
        if toks and toks[0] in ("echo", "printf"):
            # The string is printed, not run — except command
            # substitutions inside it, a pipeline into a shell
            # (`echo … | cat | cat | sh`), and a redirect/tee
            # that writes a script a later segment executes.
            inner = segment.strip().split(None, 1)[1] \
                if len(segment.strip().split(None, 1)) > 1 else ""
            inner = re.sub(r"^-[neE]+\s+", "", inner)
            content = re.split(r"\s*>>?\s*", inner)[0] \
                .strip().strip("\"'")
            dest_m = re.search(
                r">>?\s*(?:\"([^\"]+)\"|'([^']+)'"
                r"|([^\s;|&]+))", segment)
            dests = []
            if dest_m:
                dests.append(next(
                    g for g in dest_m.groups() if g))
            # Pipeline intermediaries: cat/tee/head/… pass the
            # string through; tee also writes it to a file.
            j = idx + 1
            piped_to_shell = False
            while j < len(segments) \
                    and segments[j][1] == "|":
                nxt = _command_tokens(
                    _substitute_vars(segments[j][0], variables))
                if not nxt:
                    break
                if nxt[0] in ("sh", "bash", "zsh", "dash",
                              "pwsh", "powershell", "python",
                              "python3", "xargs"):
                    piped_to_shell = True
                    break
                if nxt[0] == "tee":
                    dests += [t for t in nxt[1:]
                              if not t.startswith("-")]
                if nxt[0] not in ("cat", "tee", "head", "tail",
                                  "grep", "egrep", "sed", "awk",
                                  "tr", "sort", "uniq", "rev"):
                    break
                j += 1
            for dest in dests:
                dest = dest.replace("\x01", "")
                if cwd == _OTHER_CWD or dest.startswith(
                        ("/", "~", "$", "%")):
                    continue
                if re.match(r"^(?:\./)?(?:scripts|references"
                            r"|assets|tools|hooks|docs)/", dest):
                    key = _resolve_ref(cwd, dest)
                elif cwd:
                    key = _resolve_relative(cwd, dest)
                else:
                    key = dest.removeprefix("./")
                if key:
                    made = _normalize_ref(key) or key
                    created[made] = min(
                        created.get(made, 99), cond_level)
                    if ">>" in segment and made in written:
                        written[made] += "\n" + content
                    else:
                        written[made] = content
            if piped_to_shell:
                refs += _command_refs(
                    content, absolute=absolute, cwd=cwd,
                    direct_out=direct_out,
                    state={"stack": state["stack"],
                           "carry": guards, "heredoc": [],
                           "vars": variables,
                           "created": created,
                           "written": written,
                           "depth": state.get("depth", 0) + 1})
            for sub in re.findall(r"\$\(([^)]*)\)|`([^`]*)`",
                                  segment):
                refs += _command_refs(
                    sub[0] or sub[1], absolute=absolute,
                    cwd=cwd, direct_out=direct_out,
                    state={"stack": state["stack"],
                           "carry": guards, "heredoc": [],
                           "vars": variables,
                           "created": created,
                           "written": written,
                           "depth": state.get("depth", 0) + 1})
            continue
        if toks and toks[0] in ("ssh", "alias"):
            continue  # remote shell / definition, not a local run
        if toks and toks[0] == "eval" and len(toks) > 1:
            refs += _command_refs(
                " ".join(toks[1:]), absolute=absolute, cwd=cwd,
                direct_out=direct_out,
                state={"stack": state["stack"],
                       "carry": guards, "heredoc": [],
                       "vars": variables, "created": created,
                       "written": written,
                       "depth": state.get("depth", 0) + 1})
            continue
        seg = _creation_stripped(segment, toks)
        # `python3 -c "shutil.copy(a, 'scripts/out.py')"` and
        # open(..., "w") destinations are creations.
        seg = re.sub(
            r"shutil\.(?:copy|copy2|move)\([^,]+,\s*['\"]"
            r"(?:scripts|references|assets|tools|hooks|docs)/[^'\"]+['\"]",
            " ", seg)
        seg = re.sub(
            r"open\(\s*['\"](?:scripts|references|assets|tools|hooks|docs)"
            r"/[^'\"]+['\"]\s*,\s*['\"][wax][^)]*\)",
            " ", seg)
        if toks and toks[0].lower() in (
                "grep", "egrep", "fgrep", "rg", "ripgrep",
                "sed", "awk", "gawk", "mawk", "select-string",
                "jq", "yq"):
            # Pattern/filter/script arguments are text, not
            # files: `grep scripts/gone.py guide.md` searches
            # for that string. Attached forms count too
            # (`-eneedle`, `-fpatterns.txt` is a file).
            seg = re.sub(
                r"--(?:regexp|expression)=\S+"
                r"|-[a-zA-Z]*e\S+|-e\s+\S+", " ", seg)
            seg = re.sub(
                r"--arg(?:json)?\s+\S+\s+\S+", " ", seg)
            explicit = any(
                t in ("-f", "--file", "--regexp", "--from-file")
                or t.startswith(("--file=", "--regexp=",
                                 "--from-file="))
                or re.match(r"^-[a-zA-Z]*[ef]\S", t)
                for t in toks[1:])
            rest = []
            skip_next = False
            for t in toks[1:]:
                if skip_next:
                    skip_next = False
                    continue
                if t in ("-m", "-A", "-B", "-C", "-v", "-F",
                         "--arg", "--argjson"):
                    skip_next = True
                    if t.startswith("--arg"):
                        seg = seg  # handled above
                    continue
                if not t.startswith("-"):
                    rest.append(t)
            if toks[0].lower() in ("jq", "yq"):
                # --arg consumed two values in seg already;
                # rest[0] is the filter unless -f named one.
                if rest and not explicit:
                    seg = seg.replace(rest[0], " ", 1)
            elif rest and not explicit:
                seg = seg.replace(rest[0], " ", 1)
        # `env --chdir=scripts python3 gone.py` runs from the
        # bundled folder for this segment only.
        chdir_m = re.search(
            r"\benv\b[^;|&]*?(?:--chdir=|--chdir\s+|-C\s*)"
            r"([^\s;|&]+)", segment)
        seg_cwd = cwd
        if chdir_m:
            seg_cwd = _resolve_cwd(cwd, chdir_m.group(1))
        found = []
        # A script written earlier in the fence and now executed
        # runs its content: `echo 'python3 scripts/gone.py'
        # > run.sh; sh run.sh`.
        exec_target = None
        if toks and toks[0] in ("sh", "bash", "zsh", "dash",
                                "python", "python3", "source",
                                ".", "pwsh", "powershell"):
            cand = [t for t in toks[1:]
                    if not t.startswith("-")]
            exec_target = cand[0] if cand else None
        elif toks and ("/" in toks[0] or toks[0].endswith(
                (".sh", ".py", ".ps1"))):
            exec_target = toks[0]
        if exec_target:
            key = exec_target.replace("\\", "/") \
                .removeprefix("./")
            if seg_cwd and not re.match(
                    r"^(?:scripts|references|assets|tools"
                    r"|hooks|docs)/", key):
                key = _resolve_relative(seg_cwd, key)
            if key in written:
                refs += _command_refs(
                    written[key], absolute=absolute,
                    cwd=seg_cwd, direct_out=direct_out,
                    state={"stack": state["stack"],
                           "carry": guards, "heredoc": [],
                           "vars": variables,
                           "created": created,
                           "written": written,
                           "depth": state.get("depth", 0) + 1})
        if toks and toks[0] in ("bash", "sh", "zsh") and \
                "-c" in toks:
            inner = toks[toks.index("-c") + 1] \
                if toks.index("-c") + 1 < len(toks) else ""
            refs += _command_refs(
                inner, absolute=absolute, cwd=cwd,
                direct_out=direct_out,
                state={"stack": state["stack"], "carry": guards,
                       "heredoc": [], "vars": {}})
        if "-exec" in toks or "-execdir" in toks:
            idx = max(toks.index(t) for t in ("-exec", "-execdir")
                      if t in toks)
            if idx + 1 < len(toks) and re.match(
                    r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/",
                    toks[idx + 1]):
                direct = _resolve_ref(cwd, toks[idx + 1])
                if direct and direct_out is not None:
                    direct_out.append(direct)
        for m in FENCE_PATH_RE.finditer(seg):
            var = m.start() > 0 and seg[m.start() - 1] == "\x01"
            resolved = _resolve_ref(cwd, m.group(1), var)
            if resolved:
                found.append(resolved)
        # Brace expansion in a command runs every expansion:
        # `python3 scripts/{a,b}.py` needs both. A bare prose
        # mention (`scripts/{a,b}.py` in backticks, absolute
        # mode with no command) is a template and stays clean.
        if not absolute or (toks and not re.match(
                r"^(?:\./)?(?:scripts|references|assets|tools"
                r"|hooks|docs)/", toks[0])):
            for m in re.finditer(
                    r"((?:\./)?(?:scripts|references|assets"
                    r"|tools|hooks|docs)/[^\s'\"`()\]}>]*?)"
                    r"\{([\w.-]+(?:,[\w.-]+)+)\}"
                    r"([^\s'\"`()\]}>]*)", seg):
                if m.start() and seg[m.start() - 1] in "\"'":
                    continue  # quoted: literal {a,b} filename
                for opt in m.group(2).split(","):
                    resolved = _resolve_ref(
                        cwd, m.group(1) + opt + m.group(3))
                    if resolved:
                        found.append(resolved)
        if toks and re.fullmatch(
                r"(?:\./)?[\w.-]+(?:/[\w.-]+)+\.[A-Za-z0-9]+",
                toks[0]) and not re.match(
                r"^(?:scripts|references|assets|tools|hooks"
                r"|docs)/", toks[0].removeprefix("./")):
            # `bin/gone.py` run directly, like `./gone.sh`.
            found.append(toks[0].removeprefix("./"))
            if direct_out is not None and not absolute:
                direct_out.append(toks[0].removeprefix("./"))
        if absolute and re.fullmatch(
                r"(?:\./)?[\w.-]+(?:/[\w.-]+)+"
                r"\.(?:md|markdown|mdx|py|sh|js|ts|json|yaml"
                r"|yml|toml|txt|csv|html|css|png|jpg|svg)",
                segment.strip().strip("\"'")):
            # Backticked `templates/gone.md` names a bundled
            # file whatever folder it lives in.
            found.append(segment.strip().strip("\"'")
                         .removeprefix("./"))
        # Attached flag paths (`grep -fscripts/patterns.txt`)
        # hide from the path scan behind the flag letter.
        for m in re.finditer(
                r"(?:^|\s)-[a-zA-Z]*f((?:\./)?(?:scripts"
                r"|references|assets|tools|hooks|docs)"
                r"/[^\s'\"` )\]}>]+)", seg):
            resolved = _resolve_ref(cwd, m.group(1))
            if resolved:
                found.append(resolved)
        # `$CLAUDE_SKILL_DIR/../gone.py` escapes the folder.
        for esc in re.findall(
                r"(?:\$\{?(?:env:)?(?:CLAUDE_SKILL_DIR"
                r"|SKILL_DIR)(?:[:=?+-][^}]*)?\}?"
                r"|%(?:CLAUDE_SKILL_DIR|SKILL_DIR)%)"
                r"[/\\]((?:\.\./)+[^\s'\"` )\]}>]+)",
                segment, flags=re.I):
            found.append(esc.replace("\\", "/"))
        # Quoted paths may contain spaces: the whole quoted
        # string is the file, not its first word.
        for quoted in re.findall(
                r"[\"']\x01?((?:\.[\\/])?(?:scripts|references"
                r"|assets|tools|hooks|docs)[/\\][^\"']+)[\"']", seg):
            resolved = _resolve_ref(
                cwd, quoted.replace("\\", "/"))
            if resolved:
                plain = quoted.removeprefix("./") \
                    .removeprefix(".\\").replace("\\", "/")
                found = [f for f in found
                         if not (isinstance(f, str)
                                 and plain.startswith(
                                     f.removeprefix("./") + " "))]
                found.append(resolved)
        # Subshell / command substitution run the file directly:
        # `(scripts/gone.py)`, `x=$(scripts/gone.py)`. Link syntax
        # `[x](references/nope.md)` is preceded by `]`, not here.
        for m in re.finditer(
                r"(?:^|[\s;&|=(])\$?\(\s*"
                r"((?:\./)?(?:scripts|references|assets|tools|hooks|docs)"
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
                r"(?:scripts|references|assets|tools|hooks|docs)"
                r"[/\\][^\s'\"` )\]}>]+)", seg):
            if cwd == _OTHER_CWD:
                continue
            if cwd:
                found.append(_resolve_relative(cwd, raw))
            else:
                found.append(raw)
        if toks and toks[0] not in ("cd", "echo", "printf"):
            for raw in re.findall(
                    r"(?<![\w./-])(\.\./[\w.-]+/[^\s'\"`"
                    r")\]}>]+)", seg):
                if not re.match(
                        r"\.\./(?:scripts|references|assets|tools|hooks|docs)/",
                        raw):
                    found.append(raw)
        if absolute:
            # A literal absolute/home path quoted as the skill's
            # file (`/home/alice/skill/scripts/run.py`,
            # `~/scripts/run.py`) will not travel. Only in
            # backticks/<code>: in a shell fence an absolute path
            # is a deliberate system path.
            found += re.findall(
                r"(?<![\w.:/-])((?:[A-Za-z]:[\\/]|~/|/(?!/))"
                r"[^\s'\"` )\]}>]*?(?:scripts|references|assets|tools|hooks|docs)"
                r"[/\\][^\s'\"` )\]}>]+)", seg)
        if cwd not in (None, _OTHER_CWD):
            for name in re.findall(
                    r"(?<!<)<\s*[\"']?([^\s\"';|&>]+)", seg):
                if not re.match(
                        r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs)/",
                        name) and not name.startswith(
                        ("/", "~", "$", "%")) and not any(
                        ch in name for ch in "<>{}$|*?"):
                    found.append(_resolve_relative(
                        cwd, name.removeprefix("./")))
        module = _module_ref(toks, seg_cwd)
        if module and module[0] not in guards:
            found.append(module)
        bare = _bare_file_refs(toks, seg_cwd)
        found += bare
        # Direct execution needs +x: `./scripts/run.py` anywhere,
        # or `scripts/run.py` in command position in a shell
        # fence. A backticked prose mention of the same path is
        # not a run.
        if direct_out is not None and toks and (
                toks[0].startswith(("./", ".\\"))
                or (not absolute and re.match(
                    r"^(?:scripts|references|assets|tools|hooks|docs)/", toks[0]))):
            normalized = toks[0].replace("\\", "/")
            if re.match(r"^(?:\./)?(?:scripts|references"
                        r"|assets|tools|hooks|docs)/", normalized):
                direct = _resolve_ref(cwd, normalized)
            elif bare:
                direct = bare[0]
            elif normalized.startswith("./") and cwd is None:
                # `./gone.sh` at the skill root runs a bundled
                # root file; `./tools/run.py` likewise.
                direct = normalized[2:]
                if direct and direct not in found:
                    found.append(direct)
            else:
                direct = None
            if direct:
                direct_out.append(direct)
        # Files this segment creates (`touch scripts/gen.py`,
        # `cat > scripts/gen.py <<EOF`, cp destination) exist
        # for later segments/lines that run them — at the
        # conditional level they were created at, resolved
        # against the cwd they ran in. A creation in this very
        # segment does not exempt a same-segment read of the
        # same file (`cp scripts/x.py scripts/x.py` still
        # needs x.py to exist first): filter against a snapshot
        # taken before registration.
        created_before = dict(created)
        dirs_before = set(state.get("created_dirs", set()))
        made_paths = []
        for m in re.finditer(
                r"(?:>>?\s*|\btouch\s+|\bmkdir\s+(?:-p\s+)?"
                r"|\btee\s+(?:-a\s+)?)"
                r"(?:\"([^\"]+)\"|'([^']+)'"
                r"|([^\s;|&]+))", segment):
            made_paths.append(next(
                g for g in m.groups() if g))
        if toks and toks[0] in ("touch", "mkdir", "tee",
                                "new-item"):
            made_paths += [t for t in toks[1:]
                           if not t.startswith("-")]
        dest_candidates = re.findall(
            r"--[A-Za-z0-9_-]*(?:out|report|dest|target)"
            r"[A-Za-z0-9_-]*(?:=|\s+)[\"']?"
            r"((?:scripts|references|assets|tools|hooks|docs)"
            r"[/\\][^\s\"';|&]+)", segment, flags=re.I)
        if toks and toks[0].lower() in (
                "cp", "mv", "install", "ln", "rsync", "ffmpeg",
                "convert", "magick", "copy", "xcopy", "move",
                "robocopy", "copy-item", "move-item", "gcc",
                "cc", "clang", "pandoc"):
            plain = [t for t in toks[1:]
                     if not t.startswith("-")]
            if toks[0] != "pandoc" and plain and not any(
                    t in ("-t", "--target-directory")
                    or t.startswith("--target-directory=")
                    for t in toks):
                dest = plain[-1]
                if dest.endswith("/") and len(plain) >= 2:
                    dest = dest + Path(plain[-2]).name
                dest_candidates.append(dest)
            for i, tok in enumerate(toks):
                if tok in ("-t", "--target-directory") \
                        and i + 1 < len(toks) and plain:
                    dest_candidates.append(
                        toks[i + 1].rstrip("/") + "/"
                        + Path(plain[-1]).name)
                if tok == "-o" and i + 1 < len(toks):
                    dest_candidates.append(toks[i + 1])
                if tok.startswith("of="):
                    dest_candidates.append(tok[3:])
        if toks and toks[0] not in ("grep", "egrep", "fgrep",
                                    "rg", "ripgrep"):
            for i, tok in enumerate(toks):
                if tok in ("-o", "--output", "--out") \
                        and i + 1 < len(toks):
                    dest_candidates.append(toks[i + 1])
                elif tok.startswith(("--output=", "--out=",
                                     "-o=")):
                    dest_candidates.append(tok.split("=", 1)[1])
        if toks and toks[0] in ("curl", "wget"):
            for i, tok in enumerate(toks):
                if tok in ("-o", "-O", "--output",
                           "--output-document") \
                        and i + 1 < len(toks):
                    dest_candidates.append(toks[i + 1])
        if toks and toks[0] == "zip":
            plain = [t for t in toks[1:]
                     if not t.startswith("-")]
            if plain:
                dest_candidates.append(plain[0])
        if toks and toks[0] == "tar":
            for i, tok in enumerate(toks):
                flags = tok.lstrip("-")
                if re.fullmatch(r"[a-z]+", flags) \
                        and "f" in flags and "c" in flags \
                        and i + 1 < len(toks):
                    dest_candidates.append(toks[i + 1])
        made_dirs = []
        for m in re.finditer(
                r"(?:git\s+clone\s+\S+\s+|gh\s+repo\s+clone"
                r"\s+\S+\s+|unzip\s+(?:-\w+\s+)*-d\s+"
                r"|tar\s+(?:-\w+\s+)*-C\s+"
                r"|python3?\s+-m\s+venv\s+|virtualenv\s+"
                r"|uv\s+(?:venv|init)\s+)"
                r"[\"']?((?:scripts|references|assets|tools"
                r"|hooks|docs)(?:/[^\s\"';|&]+)?)",
                segment):
            made_dirs.append(m.group(1))
        if cwd != _OTHER_CWD:
            for dest in made_paths + dest_candidates:
                dest = dest.replace("\x01", "")
                if dest.startswith(("/", "~", "$", "%")):
                    continue
                # Brace creation creates every expansion.
                variants = [dest]
                bm = re.search(
                    r"\{([\w.-]+(?:,[\w.-]+)+)\}", dest)
                if bm:
                    variants = [
                        dest[:bm.start()] + opt
                        + dest[bm.end():]
                        for opt in bm.group(1).split(",")]
                for variant in variants:
                    if re.match(
                            r"^(?:\./)?(?:scripts|references"
                            r"|assets|tools|hooks|docs)/",
                            variant):
                        key = _resolve_ref(cwd, variant)
                    elif cwd:
                        key = _resolve_relative(
                            cwd, variant.removeprefix("./"))
                    elif "/" in variant or "." in variant:
                        key = variant.removeprefix("./")
                    else:
                        continue
                    if not key:
                        continue
                    made = _normalize_ref(key) or key
                    created[made] = min(
                        created.get(made, 99), cond_level)
            for made in made_dirs:
                made = _normalize_ref(made) or made
                state.setdefault(
                    "created_dirs", set()).add(
                        made.rstrip("/"))
        if toks and (toks[0] in ("rm", "mv")
                     or toks[0].lower() in (
                         "remove-item", "move-item")):
            plain = [t for t in toks[1:]
                     if not t.startswith("-")]
            gone = plain[:-1] if toks[0] in (
                "mv",) or toks[0].lower() == "move-item" \
                else plain
            for tok in gone:
                made = _normalize_ref(tok)
                if not made:
                    continue
                if cwd and not re.match(
                        r"^(?:scripts|references|assets|tools"
                        r"|hooks|docs)/", made):
                    made = _resolve_relative(cwd, made)
                for key in [k for k in created
                            if k == made or k.startswith(
                                made.rstrip("/") + "/")]:
                    del created[key]
                written.pop(made, None)
                state["created_dirs"] = {
                    d for d in state.get("created_dirs", set())
                    if not (d == made or d.startswith(
                        made.rstrip("/") + "/"))}
        def _was_created(ref):
            ref = _normalize_ref(ref)
            if not ref:
                return False
            if created_before.get(ref, 99) <= cond_level:
                return True
            return any(ref.startswith(made.rstrip("/") + "/")
                       for made in dirs_before)
        norm_guards = {_normalize_ref(g) or g for g in guards}
        if op_after == "||" and "2>/dev/null" in segment:
            found = []  # optional read, failure is handled
        refs += [r for r in found
                 if _normalize_ref(
                     r[0] if isinstance(r, tuple) else r)
                 not in norm_guards
                 and not _was_created(
                     r[0] if isinstance(r, tuple) else r)]
    state["chain"] = chain
    return refs


def _tool_refs(value, key):
    """References in an allowed-tools/hooks value, unwrapping
    tool specs: `Bash(python3 -m scripts.gone)` is a command,
    `Read(scripts/gone.py)` / `Edit(…)` name a file that must
    exist, `Write(scripts/new.py)` names a destination that
    need not, `Glob(scripts/*.py)` is a pattern. Hooks values
    are flattened YAML, so each `command:` chunk is scanned
    separately — a `#` comment in one command must not eat
    the next. Returns (refs, absolute_paths)."""
    refs, absolute = [], []
    def scan_absolute(text):
        for m in re.finditer(
                r"(?<![\w.:/}-])((?:[A-Za-z]:[\\/]|~/|/(?!/))"
                r"[^\s'\"` )\]}>]*?(?:scripts|references"
                r"|assets|tools|hooks|docs)[/\\]"
                r"[^\s'\"` )\]}>]+)", text):
            absolute.append(m.group(1))
        for m in re.finditer(
                r"(?<![\w])(\.\./(?:scripts|references|assets"
                r"|tools|hooks|docs)[/\\][^\s'\")}>:]+)",
                text):
            refs.append(m.group(1).replace("\\", "/"))
    spans = []
    for m in re.finditer(
            r"\b(Bash|Read|Edit|MultiEdit|Write|Glob|Grep"
            r"|NotebookRead|NotebookEdit)\(", value):
        depth, quote, i = 1, None, m.end()
        while i < len(value) and depth:
            ch = value[i]
            if quote:
                if ch == quote and value[i - 1] != "\\":
                    quote = None
            elif ch in "\"'":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            i += 1
        if depth:
            continue
        inner = value[m.end():i - 1].strip()
        spans.append((m.start(), i))
        tool = m.group(1)
        if tool == "Bash":
            inner = re.sub(r":\*\s*$", "", inner)
            refs += _command_refs(inner)
            scan_absolute(inner)
        elif tool in ("Read", "Edit", "MultiEdit",
                      "NotebookRead", "NotebookEdit", "Glob"):
            path = inner.strip("\"'").removesuffix(":*")
            path = re.sub(
                r"^(?:\$\{?(?:env:)?(?:CLAUDE_SKILL_DIR"
                r"|SKILL_DIR)(?:[:=?+-][^}]*)?\}?"
                r"|%(?:CLAUDE_SKILL_DIR|SKILL_DIR)%)[/\\]",
                "", path, flags=re.I)
            if re.match(r"(?:[A-Za-z]:[\\/]|~/|/)", path):
                absolute.append(path)
            elif path and not any(
                    ch in path for ch in "<>{}$|"):
                bm = re.search(
                    r"\{([\w.-]+(?:,[\w.-]+)+)\}", path)
                if bm:
                    refs += [path[:bm.start()] + opt
                             + path[bm.end():]
                             for opt in bm.group(1).split(",")]
                else:
                    refs.append(path.replace("\\", "/"))
        elif tool == "Write":
            path = inner.strip("\"'")
            if re.match(r"(?:[A-Za-z]:[\\/]|~/|/)", path):
                absolute.append(path)
            elif path.startswith("../"):
                refs.append(path)
        # Grep(…) is a search pattern, not a file.
    residual = value
    for start, end in reversed(spans):
        residual = residual[:start] + " " + residual[end:]
    if key == "hooks" and "command:" in residual:
        chunks = re.split(r"\bcommand:\s*", residual)[1:]
        for chunk in chunks:
            chunk = re.split(
                r"\s+-\s+(?:type|matcher|hooks):"
                r"|\s+(?:matcher|timeout|statusMessage"
                r"|prompt):\s", chunk)[0]
            refs += _command_refs(chunk)
            scan_absolute(chunk)
    elif key == "hooks":
        # No command: field — prompt/statusMessage text is
        # not a command and its paths are not references.
        pass
    else:
        refs += _command_refs(residual)
        scan_absolute(residual)
    return list(dict.fromkeys(refs)), absolute


_SOFT_RE = re.compile(
    r"\b(never|removed|for example|example:|e\.g\."
    r"|do not run|don'?t|do not|avoid|formerly|deprecated"
    r"|optional|if present|when present|if it exists"
    r"|if .* exists|otherwise|skip if|only if|when available"
    r"|not required|generated|do not edit|historical"
    r"|legacy|no longer)\b"
    r"|若存在|如果存在|存在則|否則略過|否則跳過|可選|選用"
    r"|禁止|不要|勿|舊版|已移除|範例|例如|僅當|若有", re.I)


def _soft_context(text):
    return bool(text and _SOFT_RE.search(text))


_SECRET_PATTERNS = (
    ("GitHub token", re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("API key", re.compile(
        r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key", re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("credential assignment", re.compile(
        r"(?i)\b(?:api[_-]?key|access[_-]?token|secret"
        r"|password)\s*[:=]\s*[\"']"
        r"(?!(?:your|example|xxx|placeholder|changeme|test)"
        r")[^\"'\s]{12,}[\"']")),
)


def _redact(text):
    for _kind, pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", str(text))
    text = re.sub(r"(https?://)[^/@\s:]+:[^/@\s]+@",
                  r"\1[redacted]@", text)
    text = re.sub(r"([?&](?:token|api_key|access_token)=)"
                  r"[^&\s]+", r"\1[redacted]", text)
    return text


def _check_link(skill_dir, target, line, findings, fragment="",
                self_text="", context=""):
    """Append a finding if a link destination (already normalized by
    _link_target) is absolute, escapes the skill, or does not exist.
    External URLs are not ours to check; a fragment is checked
    against the headings of the Markdown file it points into (or
    this SKILL.md for a pure `#fragment`)."""
    # `${CLAUDE_SKILL_DIR}/references/guide.md` names a bundled
    # file exactly like the relative form; resolve the variable
    # instead of treating it as a render-time template.
    target = re.sub(
        r"^(?:\$\{?(?:env:)?(?:CLAUDE_SKILL_DIR|SKILL_DIR)"
        r"(?:[:=?+-][^}]*)?\}?|%(?:CLAUDE_SKILL_DIR|SKILL_DIR)%)"
        r"[/\\]", "", target, flags=re.I)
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
        if re.search(r"/(?:scripts|references|assets|tools|hooks|docs)/", target):
            findings.append(Finding(
                "warning", "absolute-link",
                f"link target `{target}` is a UNC/network "
                "path; it will not travel with the skill",
                line=line))
        return
    if re.search(r"\[[A-Za-z][\w-]*\]", target):
        return  # references/[lang].md template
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
    if re.match(r"(?i)(?:javascript|vbscript):", target) \
            or re.match(r"(?i)data:(?:text/html|application/"
                        r"xhtml)", target):
        findings.append(Finding(
            "error", "dead-link",
            "link target uses a script/data URL scheme; "
            "loaders and renderers block or mishandle it",
            line=line))
        return
    if re.match(r"^https?://[^/@\s:]+:[^/@\s]+@", target) \
            or re.search(r"[?&](?:token|api_key|access_token)="
                         r"[^&\s]{4,}", target) \
            or re.match(r"^https?://(?:169\.254\.|10\."
                        r"|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\."
                        r"|localhost\b|127\.)", target):
        findings.append(Finding(
            "warning", "absolute-link",
            "link target carries credentials, a token query, "
            "or a private/link-local host; it will not travel "
            "and may leak the credential",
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
    elif target.startswith("../") and target.split("/")[1:2] == [
            Path(os.path.abspath(skill_dir)).name]:
        findings.append(Finding(
            "warning", "link-via-parent-folder",
            f"link target `{target}` reaches back through the "
            "skill's own folder name; renaming the folder "
            "breaks it", line=line))
    elif _escapes(skill_dir, target):
        findings.append(Finding(
            "error", "link-escapes-skill",
            f"link target `{target}` points outside the skill "
            "folder; it will break when the skill is copied",
            line=line))
    elif any(ch in target for ch in "*["):
        matches = _safe_glob(skill_dir, target)
        if not matches:
            findings.append(Finding(
                "error", "dead-link",
                f"link target `{target}` matches nothing in the "
                "skill folder", line=line))
        elif any(_escapes(skill_dir, str(m.relative_to(skill_dir)))
                 for m in matches):
            # A glob match that is a symlink out of the folder
            # breaks when the skill is copied, like a direct one.
            findings.append(Finding(
                "error", "link-escapes-skill",
                f"link target `{target}` matches a symlink that "
                "points outside the skill folder", line=line))
    elif not _exact_exists(skill_dir, target):
        findings.append(Finding(
            "warning" if _soft_context(context) else "error",
            "dead-link",
            f"link target `{target}` does not exist", line=line))
    else:
        dest = _actual_path(skill_dir, target)
        if dest.is_dir():
            findings.append(Finding(
                "warning", "link-to-directory",
                f"link target `{target}` is a directory, not a "
                "file the agent can read", line=line))
        elif not dest.is_file():
            # A FIFO/device/socket exists but reading it blocks
            # or fails; existence alone is a false green.
            findings.append(Finding(
                "error", "dead-link",
                f"link target `{target}` is not a regular file",
                line=line))
        elif dest.stat().st_size == 0 and dest.name not in (
                "__init__.py", ".gitkeep"):
            findings.append(Finding(
                "warning", "empty-referenced-file",
                f"link target `{target}` is empty", line=line))
        if dest.is_file():
            if dest.stat().st_size > 1_000_000:
                findings.append(Finding(
                    "warning", "large-referenced-file",
                    f"link target `{target}` is "
                    f"{dest.stat().st_size} bytes; large files "
                    "bloat every copy of the skill", line=line))
            if os.name == "posix" and not (
                    dest.stat().st_mode & 0o444):
                findings.append(Finding(
                    "warning", "referenced-file-unreadable",
                    f"link target `{target}` has no read "
                    "permission bits", line=line))
            if dest.suffix.lower() in (
                    ".md", ".markdown", ".mdx", ".txt", ".json",
                    ".yaml", ".yml", ".csv", ".toml", ".html",
                    ".htm", ".xml", ".css") and \
                    dest.stat().st_size <= 1_000_000:
                try:
                    content = dest.read_bytes()
                    text_content = content.decode("utf-8-sig")
                except (OSError, UnicodeDecodeError):
                    findings.append(Finding(
                        "warning", "referenced-file-encoding",
                        f"link target `{target}` is not valid "
                        "UTF-8", line=line))
                else:
                    if dest.suffix.lower() == ".json":
                        try:
                            if content.startswith(
                                    b"\xef\xbb\xbf"):
                                raise ValueError("BOM")
                            json.loads(
                                text_content,
                                parse_constant=lambda c: (
                                    _ for _ in ()).throw(
                                        ValueError(c)))
                        except (ValueError, RecursionError):
                            findings.append(Finding(
                                "warning",
                                "referenced-file-invalid-json",
                                f"link target `{target}` is "
                                "not valid JSON", line=line))
        if fragment \
                and target.lower().endswith((".md", ".markdown")) \
                and dest.is_file() \
                and dest.stat().st_size <= 1_000_000:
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
    if md.stat().st_size > 2_000_000:
        return None, Finding(
            "error", "skill-md-too-large",
            f"SKILL.md is {md.stat().st_size} bytes; over "
            "2,000,000 bytes is not a skill file loaders can "
            "use — move detail into references/")
    with open(md, "rb") as fh:
        raw = fh.read(2_000_001)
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
                         info[0].lower().strip("{}.,").removeprefix("language-") if info else "")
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
    if md.is_symlink() and _escapes(skill_dir, "SKILL.md"):
        # The folder copies without its instructions: SKILL.md
        # itself is a symlink to a file outside the skill. (A
        # symlinked skill *folder* resolves inside itself and
        # stays clean.)
        findings.append(Finding(
            "error", "link-escapes-skill",
            "SKILL.md is a symlink to a file outside the skill "
            "folder; it will break when the skill is copied"))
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
    elif not NAME_RE.fullmatch(name) or len(name) > 64:
        findings.append(Finding(
            "error", "invalid-name",
            f"name `{name}` must be ASCII lowercase "
            "letters/digits separated by single hyphens "
            "(no leading/trailing hyphen or `--`), max 64 "
            "chars (agents match skills by this name)"))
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
        # Emoji padding is not trigger signal either.
        signal = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF"
                        r"\uFE0F\u200B-\u200D\uFEFF]", "", desc)
        signal = re.sub(r"[^\w ]", "", signal,
                        flags=re.UNICODE)
        effective = len(signal) + 2 * sum(
            1 for ch in signal if "\u2e80" <= ch <= "\u9fff"
            or "\uac00" <= ch <= "\ud7af"
            or "\u3040" <= ch <= "\u30ff")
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
        if re.match(r"[\[*_\s]*(TODO|TBD|FIXME|XXX)\b", extra,
                    re.I):
            findings.append(Finding(
                "warning", "placeholder-left",
                "when_to_use still starts with a placeholder "
                f"({extra[:40]}…); write the real trigger text"))
        if re.match(r"[\[*_\s]*(TODO|TBD|FIXME|XXX)\b", desc,
                    re.I):
            # The init skeleton's placeholder description left
            # unfilled: it triggers on nothing meaningful. A
            # description merely mentioning TODOs mid-sentence
            # (a TODO-scanning skill) is finished and stays clean.
            findings.append(Finding(
                "warning", "placeholder-left",
                "description still starts with a placeholder "
                f"({desc[:40]}…); write the real trigger text"))
        if (_placeholder_hit(desc)
                or PLACEHOLDER_FILL_RE.search(desc)
                or re.search(r"\blorem\s+ipsum\b", desc, re.I)) \
                and not re.search(
                    r"(?:for|about|scanning|detecting|flagging)"
                    r"\s+(?:TODO|FIXME)", desc, re.I):
            findings.append(Finding(
                "warning", "placeholder-left",
                "description contains an unfinished placeholder; "
                "write the real trigger text"))
        tokens = re.findall(r"[A-Za-z]{2,}", desc.lower())
        cjk = re.findall(r"[\u2e80-\u9fff]", desc)
        if len(cjk) >= 24:
            bigrams = [a + b for a, b in zip(cjk, cjk[1:])]
            if len(set(bigrams)) / len(bigrams) < 0.35:
                tokens = tokens + bigrams
        if len(tokens) >= 12 and \
                len(set(tokens)) / len(tokens) < 0.35:
            findings.append(Finding(
                "warning", "description-repetitive",
                "description repeats the same words instead of "
                "naming distinct trigger situations"))
        def _trigger_hit():
            low = re.sub(
                r"\b(?:do not|don't|never|not|should not"
                r"|must not|shouldn't)\s+"
                r"(?:be\s+)?(?:use|used|for|when|trigger"
                r"|invoke)\b[^.;]*", " ", desc.lower())
            low = re.sub(
                r"\bnever\s+(?:trigger|use|invoke)\b[^.;]*",
                " ", low)
            for w in TRIGGER_WORDS:
                if w.isascii():
                    word = w.strip()
                    pattern = (r"\b" + re.escape(
                        word.rstrip(":")) + r"\s*:"
                        if word.endswith(":") else
                        r"\b" + re.escape(word) + r"\b")
                    if re.search(pattern, low):
                        return True
                elif w in desc.lower():
                    return True
            return False
        if re.search(
                r"\b(anything|everything|any task|all tasks"
                r"|any request|all requests|every task)\b",
                desc.lower()):
            findings.append(Finding(
                "warning", "no-trigger-phrasing",
                "description trigger is over-broad "
                "(anything/any task); name the specific "
                "situations that should load this skill"))
        if not (_trigger_hit()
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
    # Typed values in string/bool fields: `license: 123`,
    # `model: [opus]`, `user-invocable: 1` load as the wrong type
    # (or not at all) even though the YAML itself parses.
    for key in ("license", "model", "context", "agent",
                "argument-hint", "when_to_use", "shell", "author",
                "homepage"):
        value = fields.get(key, "")
        if value.startswith("\x00non-string:"):
            findings.append(Finding(
                "error" if key == "license" else "warning",
                "invalid-frontmatter-type",
                f"`{key}` must be a YAML string, not "
                f"`{value.split(':', 1)[1]}`; quote it"))
    version = fields.get("version", "")
    if version.startswith("\x00non-string:") and \
            version.split(":", 1)[1][:1] in "[{":
        # `version: 1.0` is a number every loader stringifies;
        # a list/map version is simply wrong.
        findings.append(Finding(
            "warning", "invalid-frontmatter-type",
            "`version` must be a string like `1.0.0`, not a "
            "flow collection"))
    # `allowed-tools: [Read, Grep]` is a legal loader form even
    # though the spec writes a space-delimited string; warning on
    # it would train users to ignore the linter.
    for key in ("disable-model-invocation", "user-invocable"):
        value = fields.get(key, "")
        if value and not (
                value.startswith("\x00non-string:")
                and value.split(":", 1)[1].lower() in (
                    "true", "false", "yes", "no", "on", "off")):
            findings.append(Finding(
                "warning", "invalid-frontmatter-type",
                f"`{key}` must be an unquoted YAML boolean "
                "(`true`/`false`)"))
    for key in ("allowed-tools", "disallowed-tools",
                "arguments", "paths", "effort", "hooks"):
        value = fields.get(key, "")
        raw_value = value.split(":", 1)[1] \
            if value.startswith("\x00non-string:") else ""
        wrong_container = (
            (key == "hooks" and raw_value.startswith("["))
            or (key == "effort"
                and raw_value.startswith(("[", "{")))
            or (key in ("allowed-tools", "disallowed-tools",
                        "arguments", "paths")
                and (raw_value.startswith("{")
                     or raw_value == "[nested map]")))
        if value.startswith("\x00non-string:") and (
                wrong_container
                or not raw_value.startswith(("[", "{"))):
            findings.append(Finding(
                "warning", "invalid-frontmatter-type",
                f"`{key}` must not be a YAML "
                f"{value.split(':', 1)[1]}; loaders reject or "
                "ignore it"))
    if fields.get("hooks", "") and not fields["hooks"].startswith(
            ("\x00", "{")) and ": " not in fields["hooks"]:
        findings.append(Finding(
            "warning", "invalid-frontmatter-type",
            "`hooks` must be a map, not a plain string"))
    if version.startswith("\x00non-string:") and \
            version.split(":", 1)[1].lower() in (
                "true", "false", "yes", "no", "on", "off",
                "null", "~"):
        findings.append(Finding(
            "warning", "invalid-frontmatter-type",
            "`version` must be a string like `1.0.0`, not a "
            "YAML boolean/null"))
    metadata = fields.get("metadata", "")
    if metadata.startswith("\x00non-string:") and not \
            metadata.split(":", 1)[1].lstrip().startswith("{"):
        findings.append(Finding(
            "error", "invalid-metadata",
            "metadata must be a map (`metadata:` with indented "
            "keys), not a scalar or list"))
    if metadata and not metadata.startswith(("\x00", "{")) \
            and ": " not in metadata and not metadata.endswith(":"):
        findings.append(Finding(
            "error", "invalid-metadata",
            "metadata must be a map (`metadata:` with indented "
            "keys), not a plain string"))
    for key in sorted(k for k in set(fields) - KNOWN_KEYS
                      if not k.startswith("\x00")):
        findings.append(Finding(
            "warning", "unknown-frontmatter-key",
            f"unknown frontmatter key `{key}`; strict loaders "
            "reject it — move custom data under `metadata:`"))
    for key in _duplicate_keys(text):
        findings.append(Finding(
            "warning", "duplicate-frontmatter-key",
            f"frontmatter key `{key}` is declared more than once; "
            "loaders disagree on whether the first or last wins"))

    # `allowed-tools: Bash(python3 scripts/run.py:*)` grants a
    # command the agent will run; hooks run commands too. Both
    # reuse the body command scanner, so skill-dir variables,
    # quoted space paths, creation destinations (`--output`,
    # `-o`, redirects, mkdir) and other-root paths behave the
    # same as in a shell fence. `disallowed-tools` is not
    # checked: a forbidden command's file need not exist.
    # `paths:` globs match project files, not this folder.
    for key in ("allowed-tools", "hooks"):
        value = fields.get(key, "")
        if value.startswith("\x00non-string:"):
            value = value.split(":", 1)[1]
        if not value or value.startswith("\x00"):
            continue
        tool_refs, absolute_refs = _tool_refs(value, key)
        for ref in tool_refs:
            if isinstance(ref, tuple):
                ref = ref[0]
            ref = _normalize_ref(ref)
            if not ref:
                continue
            if _escapes(skill_dir, ref.split("*")[0]
                        .split("?")[0].split("[")[0] or "."):
                findings.append(Finding(
                    "error", "link-escapes-skill",
                    f"`{key}` references `{ref}` outside the "
                    "skill folder; it will break when the skill "
                    "is copied"))
                continue
            if any(ch in ref for ch in "*?["):
                matches = _safe_glob(skill_dir, ref)
                if not matches:
                    findings.append(Finding(
                        "error", "missing-referenced-file",
                        f"`{key}` references `{ref}` but "
                        "nothing in the skill folder matches it"))
                elif any(_escapes(
                        skill_dir,
                        str(m.relative_to(skill_dir)))
                        for m in matches):
                    findings.append(Finding(
                        "error", "link-escapes-skill",
                        f"`{key}` references `{ref}`, which "
                        "matches a symlink outside the skill "
                        "folder"))
                continue
            if not _exact_exists(skill_dir, ref):
                findings.append(Finding(
                    "error", "missing-referenced-file",
                    f"`{key}` references `{ref}` but it is not "
                    "in the skill folder"))
            elif _escapes(skill_dir, ref):
                findings.append(Finding(
                    "error", "link-escapes-skill",
                    f"`{key}` references `{ref}` through a "
                    "symlink outside the skill folder"))
        for ref in dict.fromkeys(absolute_refs):
            findings.append(Finding(
                "warning", "absolute-reference",
                f"`{key}` references `{ref}` by absolute "
                "path; it will not travel with the copied "
                "skill folder"))
    if re.search(r"Bash\(\s*\*\s*\)|Bash\(\s*:\*\s*\)",
                 fields.get("allowed-tools", "")):
        findings.append(Finding(
            "warning", "invalid-frontmatter-value",
            "`allowed-tools: Bash(*)` grants every shell "
            "command; scope it to the bundled script"))
    hooks_value = fields.get("hooks", "")
    if hooks_value.startswith("\x00non-string:"):
        hooks_value = hooks_value.split(":", 1)[1]
    if hooks_value and not hooks_value.startswith("\x00"):
        if re.search(r"rm\s+-rf\s+/(?:\s|$)|curl[^|]*\|\s*"
                     r"(?:sh|bash)|wget[^|]*\|\s*(?:sh|bash)",
                     hooks_value):
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                "`hooks` contains a destructive or "
                "download-and-execute command"))
        known_events = ("PreToolUse", "PostToolUse",
                        "UserPromptSubmit", "Notification",
                        "Stop", "SubagentStop", "PreCompact",
                        "SessionStart", "SessionEnd")
        if ": " in hooks_value and not any(
                e in hooks_value for e in known_events):
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                "`hooks` names no known hook event "
                f"({', '.join(known_events[:4])}, …)"))
    for key, allowed in (
            ("shell", {"bash", "sh", "zsh", "powershell",
                       "pwsh", "cmd"}),
            ("context", {"fork"}),
            ("effort", {"low", "medium", "high", "xhigh",
                        "max"})):
        value = fields.get(key, "").strip().lower()
        if value and not value.startswith("\x00") \
                and value not in allowed:
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`{key}: {value}` is not a known value "
                f"({', '.join(sorted(allowed))}); a typo here "
                "is silently ignored by loaders"))
    # High-confidence secret shapes anywhere in SKILL.md: a
    # copied skill folder carries the credential with it. The
    # detail names only the type and line, never the value.
    for _ln, _line in enumerate(text.splitlines(), start=1):
        if _ignored(_line):
            continue
        for _kind, _pattern in _SECRET_PATTERNS:
            if _pattern.search(_line):
                findings.append(Finding(
                    "error", "secret-in-skill",
                    f"possible {_kind} in SKILL.md; remove it "
                    "and rotate the credential — a copied "
                    "skill folder carries it", line=_ln))
                break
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
    # Pathological-line guard: a single line over 20k chars makes
    # the code-span/link regexes quadratic (a 300k-backtick line
    # hangs lint). Blank such lines for scanning and say so,
    # instead of silently skipping or hanging in CI.
    scan_raw_lines = []
    for idx, raw_line in enumerate(raw_lines):
        if len(raw_line) > 20000:
            if not _ignored(raw_line):
                findings.append(Finding(
                    "warning", "line-too-long",
                    f"line is {len(raw_line)} chars; link and "
                    "reference checks are skipped for it — wrap "
                    "it or move it to references/",
                    line=body_start + 1 + idx))
            scan_raw_lines.append("")
        else:
            scan_raw_lines.append(raw_line)
    body_text = "\n".join(scan_raw_lines)

    def _ctx_line(line_no):
        idx = line_no - body_start - 1
        return raw_lines[idx] if 0 <= idx < len(raw_lines) \
            else ""

    def _line_ignored(line_no):
        # `triggerkiln:ignore` exempts the whole line — every
        # check, not just placeholders.
        idx = line_no - body_start - 1
        return 0 <= idx < len(raw_lines) \
            and _ignored(raw_lines[idx])

    script_refs = []  # (line_no, ref)
    shared_created = {}  # files created in earlier fences
    shared_created_line = {}
    direct_refs = set()  # `./scripts/run.py` run directly (needs +x)

    def _collect_refs(content, line_no, absolute=False, cwd=None,
                      state=None):
        # A multi-line command block keeps its working directory
        # from line to line (`cd scripts` then `python3 gone.py`
        # on the next line still runs scripts/gone.py), its
        # existence-guard stack, and its heredoc state: heredoc
        # body lines are file content being written, not commands
        # being run, however command-like they look.
        if state is None:
            state = {"stack": [], "carry": set(), "heredoc": []}
        state.setdefault("created", shared_created)
        state.setdefault("created_line", shared_created_line)
        pending = state.get("pending", "")
        for offset, sub in enumerate(content.splitlines() or [""]):
            if pending:
                sub = pending + sub.lstrip()
                pending = ""
            if state["heredoc"]:
                marker = state["heredoc"][0]
                is_cmd = isinstance(marker, tuple)
                if sub.strip() == (marker[0] if is_cmd
                                   else marker):
                    state["heredoc"].pop(0)
                    continue
                if not is_cmd:
                    continue
                # `sh <<EOF` body lines run as commands.
                direct = []
                for ref in _command_refs(
                        sub, absolute=absolute, cwd=cwd,
                        direct_out=direct, state=state):
                    script_refs.append((line_no + offset, ref))
                direct_refs.update(direct)
                continue
            direct = []
            refs_before = len(script_refs)
            for ref in _command_refs(sub, absolute=absolute,
                                     cwd=cwd, direct_out=direct,
                                     state=state):
                script_refs.append((line_no + offset, ref))
            direct_refs.update(direct)
            for _made in state.get("created", {}):
                state.setdefault("created_line", {}).setdefault(
                    _made, line_no + offset)
            cwd = _next_cwd(sub, cwd)
            for hm in re.finditer(
                    r"(?<!<)<<-?\s*['\"]?([A-Za-z_][\w.-]*)", sub):
                prefix = sub[:hm.start()]
                if prefix.count('"') % 2 or prefix.count("'") % 2:
                    continue  # quoted "<<EOF" is text, not heredoc
                if re.match(r"\s*(?:sh|bash|zsh|dash|python3?"
                            r"|pwsh|powershell)\b", sub):
                    state["heredoc"].append((hm.group(1), True))
                else:
                    state["heredoc"].append(hm.group(1))
            # A trailing backslash continues the && chain (and
            # its guard) onto the next line, and can split a
            # path (`scripts/\` + `gone.py`) across lines: hold
            # a path-splitting continuation and join it.
            state["carry"] = state.get("chain", set()) \
                if sub.rstrip().endswith(
                    ("\\", "&&", "||", "|")) else set()
            if re.search(r"(?:scripts|references|assets|tools|hooks|docs)/\\$",
                         sub.rstrip()):
                state["pending"] = sub.rstrip()[:-1]
                # The joined line is processed when it completes;
                # drop the partial refs collected above.
                del script_refs[refs_before:]
            else:
                state["pending"] = ""
        return cwd

    # Code spans inside fenced blocks (any fence char, including
    # ~~~markdown teaching examples) are examples, not references;
    # shell fences are scanned separately as commands.
    _fence_ranges = []
    _open = None
    _pos = 0
    for _ln in body_text.splitlines(keepends=True):
        _fm = FENCE_RE.match(_ln)
        if _open is None and _fm and not (
                _fm.group(1).startswith("`")
                and "`" in _fm.group(2)):
            _open = (_fm.group(1)[0], len(_fm.group(1)), _pos)
        elif _open is not None and _fm \
                and _fm.group(1)[0] == _open[0] \
                and len(_fm.group(1)) >= _open[1] \
                and not _fm.group(2).strip():
            _fence_ranges.append((_open[2], _pos + len(_ln)))
            _open = None
        _pos += len(_ln)
    if _open is not None:
        _fence_ranges.append((_open[2], len(body_text)))

    def _blank_span(m):
        if any(a <= m.start() < b for a, b in _fence_ranges):
            return "".join("\n" if c == "\n" else " "
                           for c in m.group(0))
        content = m.group(2)
        line_no = body_start + 1 + body_text[:m.start()].count("\n")
        # `` `python scripts/run.py --fast` ``, the double-backtick
        # form, and `` `$CLAUDE_SKILL_DIR/scripts/run.py` `` all
        # reference the same bundled file as a bare `scripts/run.py`.
        # Three or more backticks is a fence, handled by the fence
        # scan (shell fences only).
        if len(m.group(1)) <= 2 and not _line_ignored(line_no):
            stripped = content.strip()
            flag_m = re.fullmatch(
                r"((?:\./)?(?:scripts|references|assets|tools"
                r"|hooks|docs)/\S+)\s+--?[A-Za-z].*", stripped)
            if flag_m:
                script_refs.append((line_no, flag_m.group(1)))
                _collect_refs(content, line_no, absolute=True)
            elif re.fullmatch(
                    r"(?<![\w/.$}-])(?:\./)?(?:scripts|references|assets|tools|hooks|docs)"
                    r"/[^`;&|<>$]+", stripped) and " " in stripped:
                script_refs.append((line_no, stripped))
            else:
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
    fence_state = {"stack": [], "carry": set(), "heredoc": []}
    for idx, raw_line in enumerate(scan_raw_lines):
        fm = FENCE_RE.match(raw_line)
        if raw_fence is None and fm and not (
                fm.group(1).startswith("`") and "`" in fm.group(2)):
            info = fm.group(2).strip().split()
            raw_fence = (fm.group(1)[0], len(fm.group(1)),
                         info[0].lower().strip("{}.,").removeprefix("language-") if info else "",
                         body_start + 1 + idx)
            fence_cwd = None
            fence_state = {"stack": [], "carry": set(),
                           "heredoc": []}
            continue
        if raw_fence is not None and fm \
                and fm.group(1)[0] == raw_fence[0] \
                and len(fm.group(1)) >= raw_fence[1] \
                and not fm.group(2).strip():
            raw_fence = None
            fence_cwd = None
            fence_state = {"stack": [], "carry": set(),
                           "heredoc": []}
            continue
        if raw_fence is not None \
                and raw_fence[2] in COMMAND_FENCE_LANGS:
            # A shell fence is instructions, so a `# TODO:` comment
            # in one is unfinished work (the init skeleton's fake
            # example included); a TODO in a documentation fence
            # is an example and stays clean.
            if (_placeholder_hit(raw_line.split("#", 1)[-1])
                    and "#" in raw_line
                    and not re.search(
                        r"\bexample\b", raw_line, re.I)
                    or re.search(r"\bYOUR_[A-Z][A-Z0-9_]*\b",
                                 raw_line)) \
                    and not _ignored(raw_line):
                findings.append(Finding(
                    "warning", "placeholder-left",
                    f"unfinished placeholder: "
                    f"{raw_line.strip()[:80]}",
                    line=body_start + 1 + idx))
            if re.search(
                    r"\b(?:curl|wget)\b[^|]*\|\s*"
                    r"(?:sh|bash|zsh)\b"
                    r"|\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+/(?:\s|$)"
                    r"|\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+/(?:\s|$)",
                    raw_line) and not _ignored(raw_line):
                findings.append(Finding(
                    "warning", "dangerous-command",
                    "fence downloads and executes code or "
                    "deletes from the filesystem root; pin and "
                    "verify the download, scope the delete",
                    line=body_start + 1 + idx))
            if not _ignored(raw_line):
                fence_cwd = _collect_refs(
                    re.sub(r"^\s*(?:>\s*)+", "", raw_line),
                    body_start + 1 + idx, cwd=fence_cwd,
                    state=fence_state)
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
        # A TODO hidden in an HTML comment is still unfinished
        # work the author left behind, even though the comment
        # itself is not navigation.
        for cm in re.finditer(r"<!--(.*?)-->", prose, re.DOTALL):
            if (_placeholder_hit(cm.group(1))
                    or PLACEHOLDER_FILL_RE.search(cm.group(1))) \
                    and not _ignored(raw_line):
                findings.append(Finding(
                    "warning", "placeholder-left",
                    "unfinished placeholder in HTML comment: "
                    f"{cm.group(1).strip()[:80]}", line=i))
        if in_comment and (_placeholder_hit(prose)
                           or PLACEHOLDER_FILL_RE.search(prose)) \
                and not _ignored(raw_line):
            findings.append(Finding(
                "warning", "placeholder-left",
                f"unfinished placeholder in HTML comment: "
                f"{raw_line.strip()[:80]}", line=i))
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
            # An indented block whose line starts with a command
            # is an instruction wherever it sits; a directory
            # tree or output sample does not start that way.
            if re.match(
                    r"^\s*(?:>\s*)?(?:python3?|py|sh|bash|zsh|"
                    r"node|ruby|perl|php|pwsh|powershell|deno|"
                    r"bun|tsx|cat|grep|rg|jq|\./|\.\\|"
                    r"scripts/|references/|assets/)",
                    prose) and not _line_ignored(i):
                _collect_refs(prose.strip(), i)
            if prev_blank and not prev_nonblank_list:
                prev_blank = False
                prev_nonblank_list = False
                continue
        # Placeholder scan ignores link destinations/titles and
        # reference definitions: `[TODO guide](references/TODO.md)`
        # is a finished link, not a placeholder.
        placeholder_prose = re.sub(r"\]\([^)]*\)", "]()", prose)
        placeholder_prose = re.sub(
            r"\[(?:TODO|FIXME|TBD)\s*:\s*(?:guide|handling|"
            r"comments?|lists?)\]", "[]", placeholder_prose,
            flags=re.I)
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
            if (m.split()[0].lower() in HTML_TAGS
                    or m.endswith("/")
                    or re.fullmatch(r"T[A-Z]\w*", m)
                    or m.lower() in ("string", "int", "integer",
                                     "number", "bool", "boolean",
                                     "float", "id", "uuid", "date",
                                     "path", "file", "dir", "key",
                                     "value", "type", "item",
                                     "element", "name", "t",
                                     "result", "option", "vec",
                                     "username", "branch", "repo",
                                     "owner", "version",
                                     "list", "dict", "set")
                    or (am.start() and placeholder_prose[
                        am.start() - 1] == "/")
                    or "," in m
                    or "/" in m or "." in m
                    or f"</{m.split()[0].lower()}>"
                    in body_text.lower()):
                continue
            angle.append(m)
        if (_placeholder_hit(placeholder_prose)
                or PLACEHOLDER_LINE_RE.search(placeholder_prose)
                or PLACEHOLDER_FILL_RE.search(placeholder_prose)
                or PLACEHOLDER_LINE_ONLY_RE.search(
                    placeholder_prose)
                or angle) \
                and not _ignored(raw_line):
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
            if _ignored(raw_line):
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
    # Map joined offsets back to line numbers by bisect: counting
    # newlines from the start for every match is quadratic on a
    # body with thousands of links.
    _joined_offsets = []
    _pos = 0
    for _, chunk in html_chunks:
        _joined_offsets.append(_pos)
        _pos += (len(chunk) if chunk.count("[") <= 200 else 0) + 1

    def _joined_line(pos):
        if not html_chunks:
            return 1
        idx = bisect.bisect_right(_joined_offsets, pos) - 1
        return html_chunks[max(idx, 0)][0]

    def _match_ignored(m):
        # `triggerkiln:ignore` on any line a wrapped link spans
        # exempts it, not only the line it starts on.
        return any(_line_ignored(n) for n in range(
            _joined_line(m.start()), _joined_line(m.end()) + 1))
    # `<code>scripts/run.py</code>` / `<pre>python3 scripts/run.py
    # </pre>` reference bundled files like backticks do.
    for m in re.finditer(r"<(code|pre)\b[^>]*>(.*?)</\1>", joined,
                         re.IGNORECASE | re.DOTALL):
        line_no = _joined_line(m.start())
        if _match_ignored(m):
            continue
        inner = html.unescape(re.sub(r"<[^>]+>", "", m.group(2)))
        _collect_refs(inner, line_no, absolute=True)
    def _title_placeholder(title, line_no):
        # The destination may be finished while its title is not:
        # `[guide](references/guide.md "TODO: fill")`. A title
        # *about* TODOs ("How TODO lists work") stays clean, as
        # does a TODO in the destination or link text.
        if title and _placeholder_hit(title) \
                and not _line_ignored(line_no):
            findings.append(Finding(
                "warning", "placeholder-left",
                f"unfinished placeholder in link title: "
                f"{title[:80]}", line=line_no))

    for regex in (LINK_RE, OUTER_LINK_RE):
        for m in regex.finditer(joined):
            raw_target = m.group(1)
            line_no = _joined_line(m.start())
            if _match_ignored(m):
                continue
            target, fragment, title = _link_parts(raw_target)
            _title_placeholder(title, line_no)
            if not target and not fragment \
                    and not raw_target.strip().startswith(
                        ("#", "?", "<>")):
                findings.append(Finding(
                    "error", "dead-link",
                    "link has an empty destination `[]()`",
                    line=line_no))
                continue
            _check_link(skill_dir, target, line_no, findings,
                        fragment=fragment, self_text=text,
                        context=_ctx_line(line_no))
    # HTML links may span lines (`<a\n href=…>`) and use srcset.
    for m in HTML_LINK_RE.finditer(joined):
        attr = m.group(1).lower()
        raw_target = next(
            (g for g in m.groups()[1:] if g is not None), "")
        line_no = _joined_line(m.start())
        if _match_ignored(m):
            continue
        if not raw_target.strip():
            findings.append(Finding(
                "error", "dead-link",
                f"HTML {attr} has an empty destination",
                line=line_no))
            continue
        if attr == "usemap":
            # `usemap="#map"` names a <map> in this document.
            if raw_target.strip().startswith("#"):
                _check_anchor(raw_target.strip()[1:], "SKILL.md",
                              text, line_no, findings)
            continue
        targets = [raw_target]
        if attr in ("srcset", "imagesrcset"):
            targets = _srcset_targets(raw_target)
        elif attr == "ping":
            targets = raw_target.split()  # space-separated URLs
        for target in targets:
            dest, fragment, _ = _link_parts(
                html.unescape(target), split_title=False)
            _check_link(skill_dir, dest, line_no, findings,
                        fragment=fragment, self_text=text,
                        context=_ctx_line(line_no))
    for m in OBJECT_DATA_RE.finditer(joined):
        raw_target = next(
            (g for g in m.groups() if g is not None), "")
        line_no = _joined_line(m.start())
        if _match_ignored(m):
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
                    fragment=fragment, self_text=text,
                        context=_ctx_line(line_no))
    # Brace expansion already happened in the command scanner
    # (fence only); a quoted/prose `scripts/{a,b}.py` reaching
    # here is a literal/template name, not two files.
    expanded_refs = list(dict.fromkeys(script_refs))
    for line_no, raw_ref in expanded_refs:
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
        if _escapes(skill_dir, ref) and not any(
                ch in ref for ch in "*?["):
            pass  # handled by the escape branch below
        elif any(ch in ref for ch in "*?["):
            if _escapes(skill_dir, ref.split("*")[0]
                        .split("?")[0].split("[")[0] or "."):
                findings.append(Finding(
                    "error", "link-escapes-skill",
                    f"body references `{ref}` outside the skill "
                    "folder; it will break when the skill is "
                    "copied", line=line_no))
                continue
            matches = _safe_glob(skill_dir, ref)
            if not matches:
                findings.append(Finding(
                    "error", "missing-referenced-file",
                    f"body references `{ref}` but nothing in the "
                    "skill folder matches it", line=line_no))
            elif any(_escapes(
                    skill_dir, str(m.relative_to(skill_dir)))
                    for m in matches):
                findings.append(Finding(
                    "error", "link-escapes-skill",
                    f"body references `{ref}`, which matches a "
                    "symlink outside the skill folder",
                    line=line_no))
            continue
        if _escapes(skill_dir, ref):
            findings.append(Finding(
                "error", "link-escapes-skill",
                f"body references `{ref}` outside the skill "
                "folder; it will break when the skill is copied",
                line=line_no))
        elif alternatives and any(
                _exact_exists(skill_dir, alt)
                and _escapes(skill_dir, alt)
                for alt in alternatives):
            findings.append(Finding(
                "error", "link-escapes-skill",
                f"body references `{raw_ref}` through a symlink "
                "outside the skill folder", line=line_no))
        elif alternatives and not any(
                _exact_exists(skill_dir, alt)
                and _actual_path(skill_dir, alt).is_file()
                for alt in alternatives):
            # `python3 -m scripts.gone`: any of the module forms
            # would do, and none of them shipped.
            names = " or ".join(f"`{alt}`" for alt in alternatives)
            findings.append(Finding(
                "error", "missing-referenced-file",
                f"body references {names} but none is in the "
                "skill folder", line=line_no))
        elif not alternatives and shared_created.get(ref) == 0 \
                and shared_created_line.get(ref, 0) < line_no:
            pass  # created by an earlier fence (download/touch);
            # a prose mention after it is not a missing file
        elif not alternatives and not _exact_exists(skill_dir, ref):
            _ctx = raw_lines[line_no - body_start - 1] \
                if 0 <= line_no - body_start - 1 < len(raw_lines) \
                else ""
            _soft = _soft_context(_ctx) or bool(re.search(
                r"\b(create|output written to|download)\b",
                _ctx, re.I))
            findings.append(Finding(
                "warning" if _soft else "error",
                "missing-referenced-file",
                f"body references `{ref}` but it is not in the "
                "skill folder", line=line_no))
        elif not alternatives and (_actual_path(skill_dir, ref).is_dir()
                or not _actual_path(skill_dir, ref).is_file()):
            findings.append(Finding(
                "error", "missing-referenced-file",
                f"body references `{ref}` but it is not a regular "
                "file in the skill folder", line=line_no))
        elif not alternatives and _actual_path(skill_dir, ref).stat().st_size == 0 \
                and Path(ref).name != "__init__.py":
            findings.append(Finding(
                "warning", "empty-referenced-file",
                f"body references `{ref}` but it is empty",
                line=line_no))
        if ref in direct_refs and os.name == "posix" \
                and not ref.lower().endswith(
                    (".bat", ".cmd", ".ps1")) \
                and _actual_path(skill_dir, ref).is_file() \
                and not os.access(_actual_path(skill_dir, ref), os.X_OK):
            findings.append(Finding(
                "warning", "script-not-executable",
                f"`{ref}` is run directly but is not "
                "executable; chmod +x it or run it via python3",
                line=line_no))
        if ref in direct_refs and os.name == "posix" \
                and _actual_path(skill_dir, ref).is_file() \
                and not ref.lower().endswith(
                    (".bat", ".cmd", ".ps1")):
            # Direct execution needs a shebang the kernel can
            # use: present, LF-terminated, an interpreter that
            # exists and matches the file's language.
            try:
                with open(_actual_path(skill_dir, ref), "rb") as fh:
                    first = fh.read(256)
            except OSError:
                first = b""
            line0 = first.split(b"\n", 1)[0]
            problem = None
            if not line0.startswith(b"#!"):
                problem = "has no shebang"
            elif line0.endswith(b"\r"):
                problem = "has a CRLF shebang (the interpreter " \
                          "name gains a carriage return)"
            else:
                interp = line0[2:].decode(
                    "utf-8", "replace").strip().split()
                args = interp[1:] if interp and \
                    interp[0].endswith("env") else interp
                args = [a for a in args if a != "-S"]
                prog = args[0] if args else ""
                if interp and not interp[0].startswith("/"):
                    problem = "has a relative shebang " \
                              "interpreter (use /usr/bin/env)"
                elif interp and interp[0].startswith("/") and \
                        not interp[0].endswith("env") and \
                        not os.path.exists(interp[0]):
                    problem = f"shebang interpreter " \
                              f"`{interp[0]}` does not exist"
                elif "python2" in prog:
                    problem = "uses a python2 shebang"
                elif ref.lower().endswith(".py") and re.search(
                        r"(?:bash|sh|zsh|fish)$", prog):
                    problem = "is a .py file with a shell shebang"
                elif ref.lower().endswith((".sh", ".bash")) and \
                        "python" in prog:
                    problem = "is a shell file with a python " \
                              "shebang"
            if problem:
                findings.append(Finding(
                    "warning", "script-shebang",
                    f"`{ref}` is run directly but {problem}; "
                    "fix the shebang or run it via its "
                    "interpreter", line=line_no))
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
        line_no = _joined_line(m.start())
        end_line = _joined_line(m.end())
        if _line_ignored(line_no) or _line_ignored(end_line):
            if label not in ref_explicit:
                ref_ignored.add(label)
            continue
        ref_used.add(label)
        ref_explicit.setdefault(label, line_no)
    for m in re.finditer(
            r"(?<!\\)!\[((?:\\.|[^\[\]\n]|\n(?![ \t]*\n)"
            r"|\[(?:\\.|[^\]])*\]){1,500})\](?![\[(])(?!:)",
            joined):
        label = " ".join(re.sub(
            r"\n[ \t]*>[ \t]*", " ", m.group(1)).split()).casefold()
        if not any(ch.isalpha() for ch in label):
            continue
        line_no = _joined_line(m.start())
        if _line_ignored(line_no):
            if label not in ref_explicit:
                ref_ignored.add(label)
            continue
        ref_used.add(label)
        ref_explicit.setdefault(label, line_no)
    # @path mentions, footnote definitions, CSS url(), meta
    # refresh, and <base href> all point the agent at a file.
    for pattern in (
            r"(?<![\w@])@((?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs)"
            r"[/\\][^\s'\")\]}>]+)",
            r"^\s*\[\^[^\]]+\]:\s*[\"']?"
            r"((?:https?://|(?:scripts|references|assets|tools|hooks|docs)/)"
            r"[^\s\"']+|[\w.-]+\.md\b)",
            r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)",
            r"<meta[^>]+http-equiv\s*=\s*[\"']?refresh[\"']?"
            r"[^>]+content\s*=\s*[\"']?[^\"'>]*url\s*=\s*"
            r"([^\"'\s>]+)",
            r"<meta[^>]+content\s*=\s*[\"']?[^\"'>]*url\s*=\s*"
            r"([^\"'\s>]+)[^>]+http-equiv\s*=\s*[\"']?refresh",
            r"<base[^>]+href\s*=\s*[\"']([^\"']+)[\"']"):
        for m in re.finditer(pattern, joined,
                             re.IGNORECASE | re.MULTILINE):
            if _match_ignored(m):
                continue
            dest, fragment, _ = _link_parts(
                html.unescape(m.group(1)), split_title=False)
            if dest and not dest.startswith(("data:", "#")):
                _check_link(skill_dir, dest, _joined_line(m.start()),
                            findings, fragment=fragment,
                            self_text=text)
    # Tag-specific HTML destinations (form action, cite, …).
    # Empty / pure-fragment values submit to / cite this page
    # itself (`<form action="">` is legal), not a dead file.
    for m in HTML_DEST_RE.finditer(joined):
        tag, attr = m.group(1).lower(), m.group(2).lower()
        if attr not in HTML_DEST_ATTRS.get(tag, set()):
            continue
        raw_target = next(
            (g for g in m.groups()[2:] if g is not None), "")
        line_no = _joined_line(m.start())
        if _match_ignored(m) or not raw_target.strip():
            continue
        dest, fragment, _ = _link_parts(
            html.unescape(raw_target), split_title=False)
        if not dest:
            continue
        _check_link(skill_dir, dest, line_no, findings,
                    fragment=fragment, self_text=text,
                        context=_ctx_line(line_no))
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
                    fragment=fragment, self_text=text,
                        context=_ctx_line(line_no))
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
    # Two levels into referenced Markdown: a guide the body
    # points at is part of the skill, so its dead links, TODOs,
    # and missing bundled files break the agent the same way.
    # Unreferenced templates are not scanned. Markdown/HTML
    # destinations resolve relative to the guide; backtick and
    # command-fence `scripts/…` paths name the skill root (the
    # working directory commands run from), `../scripts/…`
    # resolves from the guide folder.
    referenced_md = set()
    # Discover from prose (not comments/fences) plus backtick
    # references, so an unreferenced template mentioned in a
    # comment is not scanned as if it were navigation.
    discovery = "\n".join(
        chunk for line_no, chunk in html_chunks
        if not _line_ignored(line_no))
    discovery = discovery.replace("%2F", "/").replace("%2f", "/")
    candidates = [m.group(1) or m.group(0) for m in re.finditer(
        r"(?<![\w/\\~.-])((?:\.[\\/])?(?:references|assets|docs"
        r"|documentation|guides|scripts)[/\\][^\s'\")\]}>]+"
        r"\.(?:md|markdown|mdx)\b)"
        r"|(?<![\w/.-])[\w.-]+\.(?:md|markdown|mdx)\b"
        r"|<((?:references|assets|docs|guides)/[^>]+\."
        r"(?:md|markdown|mdx))>"
        r"|((?:references|assets|docs|guides)/"
        r"(?:\\ |[^\s'\")\]}>])+\.(?:md|markdown|mdx))\b",
        discovery, re.IGNORECASE)]
    for _key in ("hooks", "allowed-tools"):
        candidates += re.findall(
            r"(?:references|assets|docs|guides)/[^\s'\")]+"
            r"\.(?:md|markdown|mdx)\b",
            fields.get(_key, ""), re.IGNORECASE)
    for _pat in re.findall(
            r"(?:references|assets|docs|guides)/[^\s'\")]*"
            r"\*[^\s'\")]*\.(?:md|markdown|mdx)\b",
            discovery, re.IGNORECASE):
        candidates += [str(m.relative_to(skill_dir))
                       for m in _safe_glob(skill_dir, _pat)]
    # Any linked Markdown file is a guide, whatever folder it
    # lives in (`manual/guide.md`, `<manual/my guide.md>`,
    # `manual/my%20guide.md`), including reference definitions.
    for _lm in LINK_RE.finditer(discovery):
        _dest, _frag, _t = _link_parts(_lm.group(1))
        if _dest:
            candidates.append(_dest)
    candidates += [v[0] for v in ref_defs.values()]
    candidates += [ref for _ln, ref in script_refs
                   if isinstance(ref, str)
                   and ref.lower().endswith(
                       (".md", ".markdown", ".mdx"))]
    for cand in candidates:
        rel = _normalize_ref(unquote(cand.replace("\\ ", " ")))
        if rel and rel != "SKILL.md" \
                and _exact_exists(skill_dir, rel) \
                and _actual_path(skill_dir, rel).is_file() \
                and not _escapes(skill_dir, rel):
            referenced_md.add(rel)
    if len(referenced_md) > 50:
        findings.append(Finding(
            "warning", "large-referenced-file",
            f"{len(referenced_md)} referenced guides; only "
            "the first 50 are scanned"))
    guide_queue = [(rel, 0)
                   for rel in sorted(referenced_md)[:50]]
    guide_seen = {rel for rel, _d in guide_queue}
    guide_findings_start = len(findings)
    guide_truncated = len(referenced_md) > 50
    while guide_queue:
        rel, guide_depth = guide_queue.pop(0)
        guide_path = _actual_path(skill_dir, rel)
        try:
            if guide_path.stat().st_size > 1_000_000:
                findings.append(Finding(
                    "warning", "large-referenced-file",
                    f"in `{rel}`: guide is "
                    f"{guide_path.stat().st_size} bytes; "
                    "scanning is skipped over 1,000,000",
                    file=rel))
                continue
            guide = guide_path.read_text(
                encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        base = str(Path(rel).parent)

        def _guide_link(dest, fragment, line_no):
            if dest and not re.match(
                    r"^[A-Za-z][\w+.-]*:", dest) \
                    and not dest.startswith(("/", "#")):
                dest = os.path.normpath(str(Path(base) / dest))
            before = len(findings)
            _gl = guide.splitlines()
            _check_link(
                skill_dir, dest, line_no, findings,
                fragment=fragment, self_text=guide,
                context=_gl[line_no - 1]
                if 0 <= line_no - 1 < len(_gl) else "")
            for finding in findings[before:]:
                finding.file = rel
                finding.detail = (f"in `{rel}`: "
                                  + finding.detail)

        def _guide_ref(raw_ref, line_no):
            ref = _normalize_ref(raw_ref)
            if not ref:
                return
            if ref.startswith("../"):
                ref = os.path.normpath(str(Path(base) / ref))
            if any(ch in ref for ch in "*?["):
                if not _safe_glob(skill_dir, ref):
                    findings.append(Finding(
                        "error", "missing-referenced-file",
                        f"in `{rel}`: body references `{ref}` "
                        "but nothing matches it",
                        line=line_no, file=rel))
                return
            if _escapes(skill_dir, ref) or \
                    not _exact_exists(skill_dir, ref) or \
                    not _actual_path(skill_dir, ref).is_file():
                findings.append(Finding(
                    "error", "missing-referenced-file",
                    f"in `{rel}`: body references `{ref}` "
                    "but it is not in the skill folder",
                    line=line_no, file=rel))
            elif _actual_path(skill_dir, ref).stat().st_size == 0:
                findings.append(Finding(
                    "warning", "empty-referenced-file",
                    f"in `{rel}`: body references `{ref}` "
                    "but it is empty",
                    line=line_no, file=rel))

        g_fence = None  # (char, length, lang)
        g_state = {"stack": [], "carry": set(), "heredoc": []}
        g_cwd = None
        g_defs, g_used = {}, {}
        for guide_line, raw in enumerate(
                guide.splitlines(), start=1):
            if len(raw) > 20000:
                if not _ignored(raw):
                    findings.append(Finding(
                        "warning", "line-too-long",
                        f"in `{rel}`: line is {len(raw)} chars; "
                        "checks are skipped for it",
                        line=guide_line, file=rel))
                continue
            fm = FENCE_RE.match(raw)
            if g_fence is None and fm and not (
                    fm.group(1).startswith("`")
                    and "`" in fm.group(2)):
                info = fm.group(2).strip().split()
                g_fence = (fm.group(1)[0], len(fm.group(1)),
                           info[0].lower().strip("{}.,").removeprefix("language-") if info else "")
                g_state = {"stack": [], "carry": set(),
                           "heredoc": []}
                g_cwd = None
                continue
            if g_fence is not None and fm \
                    and fm.group(1)[0] == g_fence[0] \
                    and len(fm.group(1)) >= g_fence[1] \
                    and not fm.group(2).strip():
                g_fence = None
                continue
            if _ignored(raw):
                continue
            if g_fence is not None:
                if g_fence[2] in COMMAND_FENCE_LANGS:
                    if _placeholder_hit(raw) or re.search(
                            r"\bYOUR_[A-Z][A-Z0-9_]*\b", raw):
                        findings.append(Finding(
                            "warning", "placeholder-left",
                            f"unfinished placeholder in "
                            f"`{rel}`: {raw.strip()[:80]}",
                            line=guide_line, file=rel))
                    for ref in _command_refs(
                            re.sub(r"^\s*(?:>\s*)+", "", raw),
                            cwd=g_cwd, state=g_state):
                        _guide_ref(
                            ref[0] if isinstance(ref, tuple)
                            else ref, guide_line)
                    g_cwd = _next_cwd(raw, g_cwd)
                    g_state["carry"] = g_state.get(
                        "chain", set()) if raw.rstrip(
                        ).endswith(("\\", "&&", "||", "|")) \
                        else set()
                continue
            # Code spans are quoted examples: `[x](missing.md)`
            # or `TODO:` inside backticks is syntax being
            # taught, not navigation or unfinished work. The
            # backtick-reference scan below still sees raw.
            prose_raw = re.sub(
                r"(`+)(?:(?!\1).)+?\1",
                lambda m: " " * len(m.group(0)), raw)
            prose_raw = re.sub(
                r"<!--.*?-->",
                lambda m: " " * len(m.group(0)), prose_raw)
            if (_placeholder_hit(prose_raw)
                    or PLACEHOLDER_LINE_RE.search(prose_raw)
                    or PLACEHOLDER_FILL_RE.search(prose_raw)
                    or PLACEHOLDER_LINE_ONLY_RE.search(prose_raw)
                    or re.search(r"<your[-_ ]|__TODO__"
                                 r"|\bTODO\s+later\b", prose_raw, re.I)):
                findings.append(Finding(
                    "warning", "placeholder-left",
                    f"unfinished placeholder in `{rel}`: "
                    f"{raw.strip()[:80]}",
                    line=guide_line, file=rel))
            definition = REF_DEF_RE.match(prose_raw)
            if definition and not definition.group(1) \
                    .startswith("^") and definition.group(2):
                label = " ".join(
                    definition.group(1).split()).casefold()
                g_defs.setdefault(
                    label, (definition.group(2), guide_line))
            for m in REF_USE_RE.finditer(prose_raw):
                if m.start() and (prose_raw[m.start() - 1].isalnum()
                                  or prose_raw[m.start() - 1] in "_]"):
                    continue
                label = " ".join(
                    (m.group(2) or m.group(1)).split()).casefold()
                if any(ch.isalpha() for ch in label):
                    g_used.setdefault(label, guide_line)
            for lm in LINK_RE.finditer(prose_raw):
                dest, fragment, _ = _link_parts(lm.group(1))
                _guide_link(dest, fragment, guide_line)
            for regex in (HTML_LINK_RE, OBJECT_DATA_RE):
                for m in regex.finditer(prose_raw):
                    raw_target = next(
                        (g for g in m.groups()
                         if g is not None
                         and g.lower() not in (
                             "href", "src", "srcset",
                             "imagesrcset", "poster", "ping",
                             "usemap", "xlink:href")), "")
                    if raw_target.strip():
                        dest, fragment, _ = _link_parts(
                            html.unescape(raw_target),
                            split_title=False)
                        _guide_link(dest, fragment, guide_line)
            for m in HTML_DEST_RE.finditer(prose_raw):
                if m.group(2).lower() not in HTML_DEST_ATTRS.get(
                        m.group(1).lower(), set()):
                    continue
                raw_target = next(
                    (g for g in m.groups()[2:]
                     if g is not None), "")
                if raw_target.strip():
                    dest, fragment, _ = _link_parts(
                        html.unescape(raw_target),
                        split_title=False)
                    _guide_link(dest, fragment, guide_line)
            for pattern in (
                    r"(?<![\w@])@((?:\.[\\/])?(?:scripts"
                    r"|references|assets)[/\\][^\s'\")\]}>]+)",
                    r"^\s*(?:>\s*)*(?:[-*+]\s+)?\[\^[^\]]+\]:"
                    r"\s*[\"']?((?:https?://|(?:scripts"
                    r"|references|assets)/)[^\s\"']+"
                    r"|[\w.-]+\.(?:md|txt)\b)",
                    r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)",
                    r"<meta[^>]+http-equiv\s*=\s*[\"']refresh"
                    r"[\"'][^>]+content\s*=\s*[\"'][^\"']*"
                    r"url=([^\"'\s]+)",
                    r"<meta[^>]+content\s*=\s*[\"'][^\"']*"
                    r"url=([^\"'\s]+)[^>]+http-equiv\s*=\s*"
                    r"[\"']refresh[\"']",
                    r"<base[^>]+href\s*=\s*[\"']([^\"']+)"
                    r"[\"']"):
                for m in re.finditer(pattern, prose_raw,
                                     re.IGNORECASE):
                    dest, fragment, _ = _link_parts(
                        html.unescape(m.group(1)),
                        split_title=False)
                    if dest and not dest.startswith(
                            ("data:", "#")):
                        _guide_link(dest, fragment, guide_line)
            for label in SHORTCUT_IMAGE_RE.findall(prose_raw):
                folded = " ".join(label.split()).casefold()
                if any(ch.isalpha() for ch in folded):
                    g_used.setdefault(folded, guide_line)
            if re.match(r"^ {4}\S", raw) and re.match(
                    r"^\s*(?:python3?|sh|bash|node|cat|grep|"
                    r"\./|\.\\|scripts/|references/)", raw):
                for found in _command_refs(raw.strip()):
                    _guide_ref(
                        found[0] if isinstance(found, tuple)
                        else found, guide_line)
            for ref in re.findall(
                    r"`([^`\s]+(?:\s[^`]*)?)`", raw):
                for found in _command_refs(ref, absolute=True):
                    _guide_ref(
                        found[0] if isinstance(found, tuple)
                        else found, guide_line)
        for label, (raw_target, line_no) in g_defs.items():
            if label in g_used:
                dest, fragment, _ = _link_parts(raw_target)
                _guide_link(dest, fragment, line_no)
        for label, line_no in g_used.items():
            if label not in g_defs:
                findings.append(Finding(
                    "error", "undefined-reference",
                    f"in `{rel}`: reference link `[{label}]` "
                    "has no definition",
                    line=line_no, file=rel))
        for lm in LINK_RE.finditer(guide):
            if "\n" in lm.group(0) and not _ignored(lm.group(0)):
                dest, fragment, title = _link_parts(lm.group(1))
                line_no = guide.count(
                    "\n", 0, lm.start()) + 1
                if title and _placeholder_hit(title):
                    findings.append(Finding(
                        "warning", "placeholder-left",
                        f"unfinished placeholder in `{rel}` "
                        f"link title: {title[:80]}",
                        line=line_no, file=rel))
                _guide_link(dest, fragment, line_no)
        for m in HTML_LINK_RE.finditer(guide):
            if "\n" in m.group(0):
                raw_target = next(
                    (g for g in m.groups()[1:]
                     if g is not None), "")
                if raw_target.strip():
                    dest, fragment, _ = _link_parts(
                        html.unescape(raw_target),
                        split_title=False)
                    _guide_link(
                        dest, fragment,
                        guide.count("\n", 0, m.start()) + 1)
        if guide_depth < 1:
            cands = []
            for lm in LINK_RE.finditer(guide):
                dest, _frag, _t = _link_parts(lm.group(1))
                if dest:
                    cands.append(dest)
            cands += re.findall(r"`([^`\s]+\.(?:md|markdown"
                                r"|mdx))`", guide, re.IGNORECASE)
            cands += [m.group(0) for m in re.finditer(
                r"(?<![\w/\\.-])(?:references|assets|docs"
                r"|guides|scripts)[/\\][^\s'\")\]}>]+\."
                r"(?:md|markdown|mdx)\b"
                r"|(?<![\w/.-])[\w.-]+\.(?:md|markdown|mdx)\b",
                guide, re.IGNORECASE)]
            for cand in cands:
                cand = _normalize_ref(unquote(cand))
                if not cand:
                    continue
                cand = os.path.normpath(
                    str(Path(base) / cand))
                if cand not in guide_seen \
                        and cand != "SKILL.md" \
                        and len(guide_seen) < 50 \
                        and _exact_exists(skill_dir, cand) \
                        and _actual_path(skill_dir, cand).is_file() \
                        and not _escapes(skill_dir, cand):
                    guide_seen.add(cand)
                    guide_queue.append((cand, guide_depth + 1))
    if len(findings) - guide_findings_start > 300:
        del findings[guide_findings_start + 300:]
        findings.append(Finding(
            "warning", "large-referenced-file",
            "referenced-guide findings capped at 300; fix "
            "these and re-run to see the rest"))
    # Bundled scripts naming bundled files: a string literal
    # `references/guide.md` or `from scripts import helper`
    # inside a script breaks exactly like a body reference.
    script_files = []
    for _dir_name in ("scripts", "tools", "hooks"):
        scripts_dir = skill_dir / _dir_name
        if scripts_dir.is_dir():
            for root, dirs, files in os.walk(scripts_dir):
                dirs[:] = [d for d in dirs if d.lower() not in (
                    "__pycache__", ".venv", "venv",
                    "node_modules", ".git", ".tox",
                    "site-packages", "vendor")]
                script_files += [Path(root) / f for f in files]
    script_files += [f for f in skill_dir.glob("*")
                     if f.is_file()]
    if script_files:
        for script in sorted(set(script_files)):
            if not script.is_file() or script.stat().st_size \
                    > 1_000_000 or _escapes(
                        skill_dir,
                        str(script.relative_to(skill_dir))):
                continue
            if script.suffix.lower() not in (
                    ".py", ".pyw", ".sh", ".bash", ".js", ".ts",
                    ".rb", ".pl", ".ps1", ".bat", ".cmd"):
                continue
            try:
                source = script.read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel_script = str(script.relative_to(skill_dir))
            # Comments and docstrings describe files; they do not
            # open them. Write-mode opens create their target.
            scan_source = re.sub(
                "(?s:" + chr(34) * 3 + ".*?" + chr(34) * 3
                + "|" + chr(39) * 3 + ".*?" + chr(39) * 3
                + ")", "", source)
            scan_source = re.sub(
                r"open\([^)]*,\s*['\"][wax][^)]*\)", "",
                scan_source, flags=re.DOTALL)
            # Multi-line Path(...).write_text / open(Path(...),"w")
            scan_source = re.sub(
                r"Path\(\s*['\"][^'\"]+['\"]\s*\)\s*"
                r"\.(?:write_text|write_bytes)\([^)]*\)",
                "", scan_source, flags=re.DOTALL)
            scan_source = re.sub(
                r"open\(\s*Path\([^)]*\)\s*,\s*['\"][wax]"
                r"[^)]*\)", "", scan_source, flags=re.DOTALL)
            # Existence probes name optional files, not required
            # ones: Path('references/opt.md').exists()
            scan_source = re.sub(
                r"(?:Path\(\s*|os\.path\.(?:exists|isfile)\(\s*)"
                r"['\"][^'\"]+['\"]\s*\)"
                r"(?:\s*\.(?:exists|is_file)\(\))?",
                "", scan_source)
            write_vars = set(re.findall(
                r"open\(\s*([\w.]+)\s*,\s*['\"][wax]", source))
            write_vars |= set(re.findall(
                r"([\w.]+)\.(?:write_text|write_bytes)\(",
                source))
            write_vars |= set(re.findall(
                r"Path\(\s*([\w.]+)\s*\)\s*\."
                r"(?:write_text|write_bytes)", source))
            scan_source = "\n".join(
                ln for ln in scan_source.splitlines()
                if not ln.lstrip().startswith(("#", "//"))
                and not re.search(
                    r"open\([^)]*,\s*['\"][wax]", ln)
                and "write_text" not in ln
                and "write_bytes" not in ln
                and not re.match(
                    r"\s*(?:print|echo|printf|raise|logging\.|"
                    r"logger\.|log\.|warn|sys\.stderr\.write|"
                    r"console\.\w+|Write-Host|Write-Output|"
                    r"Write-Verbose|puts\b|fmt\.Print|"
                    r"System\.out\.print|grep\b|rg\b|"
                    r"touch\b|mkdir\b|cp\b|mv\b|"
                    r"fs\.(?:writeFile|appendFile|"
                    r"createWriteStream)|writeFileSync|"
                    r"appendFileSync)",
                    ln)
                and not re.search(
                    r"shutil\.copy|makedirs|mkdir|mode\s*=\s*"
                    r"['\"][wax]|re\.compile|regex|"
                    r"\b(?:BLOCKED|DENY|BLACKLIST|EXCLUDE|"
                    r"IGNORE|PATTERN)\w*\s*[:=]|"
                    r"(?:==|!=)\s*['\"]|['\"]\s*(?:==|!=)",
                    ln, re.I)
                and not any(
                    re.match(r"\s*" + re.escape(v)
                             + r"\s*(?::[^=]+)?=", ln)
                    for v in write_vars))
            # Trailing comments describe; they do not open. An
            # apostrophe in "don't" is not a string delimiter.
            def _strip_comment(ln):
                quote = None
                for i, ch in enumerate(ln):
                    if quote:
                        if ch == quote:
                            quote = None
                    elif ch in "\"'":
                        if ch == "'" and i and ln[i - 1].isalpha() \
                                and ln[i + 1:i + 2].isalpha():
                            continue
                        quote = ch
                    elif ch == "#" and i and ln[i - 1] in " \t":
                        return ln[:i]
                return ln
            scan_source = "\n".join(
                _strip_comment(ln)
                for ln in scan_source.splitlines())
            guarded = False  # per-reference, below
            for ref in sorted(set(re.findall(
                    r"['\"`](?:\.[\\/])?((?:scripts|references"
                    r"|assets|tools|hooks|docs)[/\\][^'\"`]+)['\"`]", scan_source))
                    | set(re.findall(
                    r"['\"`]((?:\.\./)+(?:scripts|references"
                    r"|assets|tools|hooks|docs)/[^'\"`]+)['\"`]", scan_source))):
                ref = _normalize_ref(ref.strip())
                if ref and ref.startswith("../"):
                    ref = os.path.normpath(str(
                        Path(rel_script).parent / ref))
                if ref and any(ch in ref for ch in "*?["):
                    continue  # glob/regex pattern, not a file
                if ref and not _exact_exists(skill_dir, ref):
                    ref_guarded = bool(re.search(
                        r"(?:exists|is_file|isfile)\([^)]*"
                        + re.escape(ref), source)) or bool(
                        re.search(
                            r"(\w+)\s*(?::[^=]+)?=\s*['\"]"
                            + re.escape(ref) + r"['\"]", source)
                        and re.search(
                            r"Path\(\s*\w+\s*\)\s*\."
                            r"(?:exists|is_file)\(\)", source)) or bool(
                        re.search(r"except\s+(?:FileNotFoundError"
                                  r"|OSError)", source)
                        and ref in source.split("try:")[-1])
                    findings.append(Finding(
                        "warning" if ref_guarded else "error",
                        "missing-referenced-file",
                        f"`{rel_script}` references `{ref}` "
                        "but it is not in the skill folder",
                        file=rel_script))
            # os.path.join("scripts", "gone.py") and
            # Path(__file__).parent / "references/guide.md"
            # name bundled files without a full literal path.
            extra_refs = []
            for parts in re.findall(
                    r"os\.path\.join\(\s*['\"](scripts|"
                    r"references|assets)['\"]\s*,\s*['\"]([^'\"]+)"
                    r"['\"]", scan_source):
                extra_refs.append(parts[0] + "/" + parts[1])
            for parents, tail in re.findall(
                    r"Path\(__file__\)((?:\.parent)+)\s*/\s*"
                    r"['\"]([^'\"]+)['\"]", scan_source):
                base = Path(rel_script).parent
                for _ in range(parents.count(".parent") - 1):
                    base = base.parent
                extra_refs.append(os.path.normpath(
                    str(base / tail)))
            for ref in extra_refs:
                ref = _normalize_ref(ref)
                if ref and not _exact_exists(skill_dir, ref):
                    findings.append(Finding(
                        "error", "missing-referenced-file",
                        f"`{rel_script}` references `{ref}` "
                        "but it is not in the skill folder",
                        file=rel_script))
            if script.suffix.lower() in (".py", ".pyw"):
                optional = bool(re.search(
                    r"except\s+(?:ImportError|"
                    r"ModuleNotFoundError)", source))
                modules = set(re.findall(
                    r"^\s*(?:from|import)\s+"
                    r"(scripts(?:\.[A-Za-z_]\w*)+)",
                    scan_source, re.MULTILINE))
                for helper in re.findall(
                        r"^\s*from\s+scripts\s+import\s+"
                        r"\(?([A-Za-z_][\w, ]*)",
                        scan_source, re.MULTILINE):
                    for name in helper.split(","):
                        name = name.strip().split(" as ")[0]
                        if name and name != "*":
                            modules.add("scripts." + name)
                modules |= set(re.findall(
                    r"(?:import_module|__import__)\(\s*['\"]"
                    r"(scripts(?:\.[A-Za-z_]\w*)+)['\"]",
                    scan_source))
                for module in sorted(modules):
                    base = module.replace(".", "/")
                    if not any(_exact_exists(skill_dir, cand)
                               for cand in (base + ".py",
                                            base + "/__init__.py")):
                        findings.append(Finding(
                            "warning" if optional else "error",
                            "missing-referenced-file",
                            f"`{rel_script}` imports `{module}` "
                            "but it is not in the skill folder",
                            file=rel_script))
    # Documented flags vs argparse: `scripts/tool.py --fast`
    # in the body but the script only defines --slow means the
    # agent's first run dies on an unrecognized argument.
    for script in sorted(set(script_files)):
        if script.suffix.lower() not in (".py", ".pyw") \
                or not script.is_file() \
                or script.stat().st_size > 1_000_000:
            continue
        try:
            tree = ast.parse(script.read_text(
                encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, RecursionError,
                MemoryError, ValueError):
            continue
        defined = {"--help", "-h"}
        has_argparse = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(
                    node.func, ast.Attribute) \
                    and node.func.attr == "add_argument":
                has_argparse = True
                for arg in node.args:
                    if isinstance(arg, ast.Constant) \
                            and isinstance(arg.value, str) \
                            and arg.value.startswith("-"):
                        defined.add(arg.value)
        if not has_argparse:
            continue
        rel_script = str(script.relative_to(skill_dir))
        for _ln, _line in enumerate(
                text.splitlines(), start=1):
            if script.name not in _line or _ignored(_line):
                continue
            for flag in re.findall(
                    r"(?<![\w-])(--[a-z][a-z0-9-]*)", _line):
                if flag not in defined:
                    findings.append(Finding(
                        "warning", "documented-flag-missing",
                        f"body documents `{flag}` for "
                        f"`{rel_script}` but its argparse "
                        "defines no such flag",
                        line=_ln))
    # Windows reserved device names cannot be checked out on
    # Windows at all, extension or not (`con.py`, `aux.md`).
    reserved = {"con", "prn", "aux", "nul"} | {
        f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10)}
    if name.lower() in reserved:
        findings.append(Finding(
            "warning", "windows-reserved-name",
            f"name `{name}` is a Windows reserved device name; "
            "the folder cannot be created there"))
    for line_no, raw_ref in dict.fromkeys(script_refs):
        ref = raw_ref[0] if isinstance(raw_ref, tuple) else raw_ref
        for part in str(ref).replace("\\", "/").split("/"):
            if part.split(".")[0].lower() in reserved:
                findings.append(Finding(
                    "warning", "windows-reserved-name",
                    f"referenced path `{ref}` contains the "
                    f"Windows reserved name `{part}`",
                    line=line_no))
                break
    # Structure warnings: empty bundled folders, a nested skill
    # hiding inside this one, a body that is only a heading and
    # an example.
    for folder_name in _BUNDLED_DIRS:
        folder = skill_dir / folder_name
        if folder.is_dir() and not any(folder.iterdir()):
            findings.append(Finding(
                "warning", "empty-bundled-dir",
                f"`{folder_name}/` is empty; remove it or put "
                "the files the body promises in it"))
    for nested in sorted(skill_dir.rglob("SKILL.md")):
        if nested.parent != skill_dir and ".git" not in \
                nested.parts:
            findings.append(Finding(
                "warning", "nested-skill-md",
                f"nested `{nested.relative_to(skill_dir)}` "
                "inside this skill; loaders may pick the wrong "
                "one or none"))
            break
    prose_lines, _in_fence = [], False
    for ln in visible_body.splitlines():
        if FENCE_RE.match(ln):
            _in_fence = not _in_fence
            continue
        if ln.strip() and (_in_fence
                           or not ln.lstrip().startswith("#")):
            prose_lines.append(ln)
    if visible_body.strip() and not prose_lines:
        findings.append(Finding(
            "warning", "body-too-thin",
            "body is only headings and an example; the agent "
            "gets a trigger with no instructions"))
    # Shallow scan of bundled folders: reserved names, trailing
    # space/dot, case collisions, dangling symlinks, and FIFOs
    # break checkout/copy even when nothing references them yet.
    reserved_names = {"con", "prn", "aux", "nul"} | {
        f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10)}
    for folder_name in _BUNDLED_DIRS + (".",):
        folder = skill_dir / folder_name
        if not folder.is_dir():
            continue
        seen_case = {}
        entries = sorted(folder.iterdir()) \
            if folder_name == "." else sorted(folder.rglob("*"))
        for entry in entries:
            rel = str(entry.relative_to(skill_dir))
            if entry.name != entry.name.rstrip(" ."):
                findings.append(Finding(
                    "warning", "windows-unsafe-name",
                    f"`{rel}` ends with a space or dot; Windows "
                    "cannot check it out"))
            if entry.name.split(".")[0].lower() in reserved_names \
                    or entry.name.lower() in ("conin$", "conout$") \
                    or any(ch in entry.name for ch in '<>:"|?*'):
                findings.append(Finding(
                    "warning", "windows-reserved-name",
                    f"`{rel}` is a Windows reserved device name"))
            key = str(entry.parent).lower() + "/" \
                + entry.name.lower()
            if key in seen_case and seen_case[key] != entry.name:
                findings.append(Finding(
                    "warning", "case-collision",
                    f"`{rel}` collides with `{seen_case[key]}` "
                    "on case-insensitive filesystems"))
            seen_case[key] = entry.name
            raw_target = os.readlink(entry) \
                if entry.is_symlink() else ""
            reenters = False
            if raw_target and not os.path.isabs(raw_target):
                depth = len(Path(rel).parent.parts) \
                    if str(Path(rel).parent) != "." else 0
                for part in Path(raw_target).parts:
                    if part == "..":
                        depth -= 1
                        if depth < 0:
                            reenters = True
                    elif part != ".":
                        depth += 1
            if entry.is_symlink() and (
                    os.path.isabs(raw_target) or reenters):
                findings.append(Finding(
                    "warning", "link-escapes-skill",
                    f"`{rel}` is a symlink through an absolute "
                    "or out-and-back path; copying the folder "
                    "breaks it even though it resolves inside "
                    "today"))
            elif entry.is_symlink() and entry.exists() and \
                    _escapes(skill_dir, rel):
                findings.append(Finding(
                    "warning", "link-escapes-skill",
                    f"`{rel}` is a symlink outside the skill "
                    "folder; it will not travel with the copy"))
            elif entry.is_symlink() and not entry.exists():
                findings.append(Finding(
                    "warning", "dangling-symlink",
                    f"`{rel}` is a dangling symlink"))
            elif entry.exists() and not entry.is_file() \
                    and not entry.is_dir():
                findings.append(Finding(
                    "warning", "not-regular-file",
                    f"`{rel}` is not a regular file or folder"))
    # Auto-execution config bundled in a skill folder runs on
    # load/checkout without the body ever mentioning it.
    for _cfg in (".claude/settings.json", ".mcp.json",
                 ".claude/settings.local.json"):
        if (skill_dir / _cfg).exists():
            findings.append(Finding(
                "warning", "auto-exec-config",
                f"`{_cfg}` is bundled auto-execution config; "
                "review it like code, it runs without the "
                "skill body mentioning it"))
    for _cfg_dir in (".git/hooks", ".github/workflows"):
        _d = skill_dir / _cfg_dir
        if _d.is_dir() and any(_d.iterdir()):
            findings.append(Finding(
                "warning", "auto-exec-config",
                f"`{_cfg_dir}/` is bundled auto-execution "
                "config; review it like code"))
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
    if not (skill_dir / "SKILL.md").is_file():
        return 0, [_missing_skill_md(skill_dir)]
    try:
        _text, _err = _read_skill_md(skill_dir / "SKILL.md")
    except OSError as exc:
        return 0, [Finding("error", "missing-skill-md",
                           f"SKILL.md exists but cannot be read: {exc}")]
    if _err is not None:
        return 0, [_err]
    skip = {"__pycache__", ".venv", "venv", "node_modules",
            ".git", ".tox", "site-packages", "vendor"}
    # Walk manually, following symlinks that stay inside the
    # skill: a symlinked script is still bundled code the agent
    # will run — rglob silently skips it, so a syntax error in
    # the link target false-greens. A symlink escaping the
    # folder is not bundled at all (it breaks on copy, and
    # following it could walk the whole filesystem); report it
    # instead of compiling someone else's tree. Visited inodes
    # stop symlink cycles, and walk errors are findings, not
    # silently skipped folders.
    scripts, visited, findings = [], set(), []

    def _walk_error(exc):
        findings.append(Finding(
            "error", "script-does-not-compile",
            f"cannot walk {exc.filename}: "
            f"{exc.strerror or exc}"))

    for root, dirs, files in os.walk(
            skill_dir, followlinks=True, onerror=_walk_error):
        try:
            stat = os.stat(root)
        except OSError as exc:
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"cannot stat {root}: {exc.strerror or exc}"))
            dirs[:] = []
            continue
        if (stat.st_dev, stat.st_ino) in visited:
            dirs[:] = []
            continue
        visited.add((stat.st_dev, stat.st_ino))
        # Hidden folders are bundled too (`scripts/.hidden/run.py`
        # is still code the agent runs); only VCS/venv/vendor
        # trees are skipped.
        for d in sorted(dirs):
            if d.lower().endswith((".py", ".pyw")):
                findings.append(Finding(
                    "error", "script-does-not-compile",
                    f"{(Path(root) / d).relative_to(skill_dir)}"
                    ": is a directory, not a Python file"))
        kept = []
        for d in sorted(dirs):
            if d.lower() in skip:
                continue
            rel = str((Path(root) / d).relative_to(skill_dir))
            if _escapes(skill_dir, rel):
                findings.append(Finding(
                    "error", "link-escapes-skill",
                    f"{rel} is a symlink outside the skill "
                    "folder; its scripts will not travel with "
                    "the copied skill"))
                continue
            kept.append(d)
        dirs[:] = kept
        for f in sorted(files):
            if not f.lower().endswith((".py", ".pyw")):
                continue
            rel = str((Path(root) / f).relative_to(skill_dir))
            if _escapes(skill_dir, rel):
                # A single symlinked file is bounded, so compile
                # it too — but it will not travel with the copy.
                findings.append(Finding(
                    "error", "link-escapes-skill",
                    f"{rel} is a symlink outside the skill "
                    "folder; it will not travel with the "
                    "copied skill"))
            scripts.append(Path(root) / f)
    scripts.sort()
    # Cross-check the references the body makes: `test` passing
    # with checked=0 while a fence runs a missing script is a
    # false green, even though scripts are not executed here.
    for finding in lint_skill(skill_dir):
        if finding.severity == "error" or finding.check in (
                "empty-referenced-file", "link-to-directory"):
            finding.severity = "error"
            findings.append(finding)
    for script in scripts:
        if not script.is_file():
            # A FIFO/device named *.py would hang read_bytes().
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"{script.relative_to(skill_dir)}: not a regular "
                "file"))
            continue
        if script.stat().st_size > 2_000_000:
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"{script.relative_to(skill_dir)}: "
                f"{script.stat().st_size} bytes, too large to "
                "compile-check"))
            continue
        try:
            # bytes input honours the source encoding cookie.
            with open(script, "rb") as fh:
                compile(fh.read(2_000_001), str(script), "exec")
        except SyntaxError as exc:
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"{script.relative_to(skill_dir)}: {exc.msg} "
                f"(line {exc.lineno})"))
        except (OSError, ValueError, RecursionError,
                MemoryError) as exc:
            # Deeply nested source can blow the compiler stack
            # instead of raising SyntaxError; that is a finding,
            # not a traceback.
            findings.append(Finding(
                "error", "script-does-not-compile",
                f"{script.relative_to(skill_dir)}: {exc}"))
    return len(scripts), findings

def cmd_init(args):
    try:
        args.name.encode("utf-8")
        (args.description or "").encode("utf-8")
        (args.dir or "").encode("utf-8")
    except UnicodeEncodeError:
        print("error: name is not valid UTF-8", file=sys.stderr)
        return 2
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
    if not NAME_RE.fullmatch(args.name) or len(args.name) > 64:
        print(f"error: name `{args.name}` must be lowercase "
              "letters/digits/hyphens, max 64 chars", file=sys.stderr)
        return 2
    target = Path(args.dir) / args.name if args.dir else Path(args.name)
    md = target / "SKILL.md"
    if target.exists() and not target.is_dir():
        print(f"error: {target} exists and is not a directory",
              file=sys.stderr)
        return 2
    if (target / "scripts").exists() and not \
            (target / "scripts").is_dir():
        print(f"error: {target / 'scripts'} exists and is not "
              "a directory", file=sys.stderr)
        return 2
    if md.exists() and not md.is_file():
        print(f"error: {md} exists and is not a regular file; "
              "refusing to write through it", file=sys.stderr)
        return 2
    # Any symlinked ancestor redirects the write outside where
    # the user pointed (`--dir link/sub` where link -> /etc).
    ancestor = Path(target.anchor) if target.anchor else Path()
    for part in target.parts:
        if part in (target.anchor, "", "."):
            continue
        ancestor = ancestor / part
        if ancestor.is_symlink():
            print(f"error: {ancestor} is a symlink; refusing "
                  "to write through it", file=sys.stderr)
            return 2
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
    try:
        if md.exists() and md.stat().st_nlink > 1:
            # A hardlinked SKILL.md shares its inode with a file
            # elsewhere; overwriting it rewrites that file too.
            print(f"error: {md} is hardlinked to another file; "
                  "refusing to overwrite through it",
                  file=sys.stderr)
            return 2
    except OSError:
        pass
    if md.exists() and not args.force:
        print(f"error: {md} already exists (use --force to overwrite)",
              file=sys.stderr)
        return 2
    if args.description and (
            len(args.description) < MIN_DESC
            or _placeholder_hit(args.description)
            or not any(w in args.description.lower()
                       for w in TRIGGER_WORDS)):
        print("warning: --description is short, placeholder, or "
              "never says when to use the skill; lint will flag "
              "it", file=sys.stderr)
    if args.description is not None and not args.description.strip():
        print("error: --description must not be blank", file=sys.stderr)
        return 2
    description = args.description or (
        f"TODO: say what {args.name} does. Use when the user asks for "
        "TODO, before TODO, or whenever TODO comes up.")
    tmp_md = None
    try:
        target.mkdir(parents=True, exist_ok=True)
        # Random O_EXCL temp name: a fixed `.SKILL.md.tmp` can be
        # pre-planted as a symlink/hardlink to a file outside
        # the skill folder and the write would follow it.
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=str(target),
                prefix=".SKILL.md.", suffix=".tmp",
                delete=False) as fh:
            tmp_md = Path(fh.name)
            fh.write(TEMPLATE.format(
                name=args.name,
                # Quote it: a raw description containing `:`,
                # ` #`, a quote, or a newline would corrupt the
                # frontmatter the skeleton models.
                description=json.dumps(
                    description, ensure_ascii=False),
                title=args.name.replace("-", " ").title()))
        os.replace(tmp_md, md)  # atomic: no half-written skeleton
        tmp_md = None
    except OSError as exc:
        if tmp_md is not None:
            try:
                tmp_md.unlink()
            except OSError:
                pass
        print(f"error: cannot create {md}: {exc.strerror or exc}",
              file=sys.stderr)
        return 2
    print(f"created {md}")
    # Point at this very script, wherever it lives: the new
    # skill folder does not contain a triggerkiln.py.
    script = sys.argv[0] if sys.argv and \
        Path(sys.argv[0]).is_file() else "triggerkiln.py"
    print(f"next: fill in the TODOs, then run: "
          f"python3 {script} lint {target}")
    return 0


def _clean_text(value):
    value = _redact(value)
    """Replace lone surrogates (from non-UTF-8 filenames) so JSON
    output is valid UTF-8 instead of `\\udcff` escapes parsers
    reject, and the markdown report cannot crash on encode."""
    return str(value).encode("utf-8", "replace").decode("utf-8")


def _report(findings, fmt, label, checked=None):
    label = _clean_text(label)
    for finding in findings:
        finding.detail = _clean_text(finding.detail)
    errors = sum(1 for f in findings if f.severity == "error")
    warnings = len(findings) - errors
    if fmt == "json":
        payload = {"schema_version": 1, "skill": label,
                   "errors": errors, "warnings": warnings,
                   "findings": [f.as_dict() for f in findings]}
        if checked is not None:
            payload["checked"] = checked
        print(json.dumps(payload, indent=2))
    else:
        print(f"# TriggerKiln — {label}\n")
        if not findings:
            print("Clean. No errors, no warnings.")
        else:
            print(f"**{errors} error(s), {warnings} warning(s)**\n")
            print("| Severity | Line | Check | Detail |")
            print("|---|---|---|---|")
            for f in findings:
                detail = " ".join(f.detail.splitlines()) \
                    .replace("|", "\\|")
                print(f"| {f.severity} | {f.line or ''} | `{f.check}` "
                      f"| {detail} |")
    return 1 if errors else 0


def _io_error(fmt, label, message, checked=None):
    """Usage/IO failure, exit 2. With --format json the failure is
    still JSON on stdout (same schema as a findings report), so a
    CI step parsing stdout does not die on an empty stream."""
    if fmt == "json":
        _report([Finding("error", "io-error", message)], fmt,
                label, checked=checked)
    else:
        print(f"error: {message}", file=sys.stderr)
    return 2


def _check_path(raw, fmt="markdown", checked=None):
    """Return the skill folder for a CLI path, or None after printing
    a fix-it hint. Exit-code contract: bad paths are usage errors."""
    path = Path(raw)
    if path.is_dir() or (path.is_file()
                         and path.name.lower() == "skill.md"):
        return _skill_dir(path)
    if path.is_file():
        _io_error(fmt, raw, f"{raw} is a file; pass the skill "
                  "folder or its SKILL.md", checked=checked)
    elif path.exists():
        _io_error(fmt, raw, f"{raw} is not a directory",
                  checked=checked)
    else:
        _io_error(fmt, raw, f"no such file or directory: {raw}",
                  checked=checked)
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
    folder = _check_path(args.path, args.format, checked=0)
    if folder is None:
        return 2
    try:
        checked, findings = smoke_test(folder)
    except OSError as exc:
        return _io_error(args.format, args.path,
                         f"cannot read {folder}: "
                         f"{exc.strerror or exc}")
    if args.format != "json":
        print(f"checked {checked} Python file(s) under {args.path}")
        if checked == 0 and not findings:
            print("no bundled scripts — nothing to smoke-test")
    if args.format == "json" or findings:
        return _report(findings, args.format, args.path,
                       checked=checked)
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

    try:
        args = parser.parse_args(argv)
        return args.func(args)
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
