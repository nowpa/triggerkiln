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
import ipaddress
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
    r"(?<!\\)!?\[(?:\\.|[^\[\]]|\[(?:\\.|[^\[\]]|\[(?:\\.|[^\]])*\])*\]){0,500}\]"
    r"\(\s*((?:\\.|[^()\\]"
    r"|\((?:\\.|[^()\\]|\((?:\\.|[^()\\])*\))*\))*?)\s*\)",
    re.DOTALL)
# [![alt](img.png)](page.md): the outer destination is navigation too.
OUTER_LINK_RE = re.compile(
    r"(?<!\\)\[!\[(?:\\.|[^\[\]]|\[(?:\\.|[^\]])*\]){0,500}\]"
    r"\([^()]*\)\]\(([^()]*)\)")
# Inner image of a nested [![alt](img)](page): LINK_RE
# consumes the whole nest as the outer link, so the
# image destination needs its own pass.
NESTED_IMAGE_RE = re.compile(
    r"(?<!\\)\[!\[(?:\\.|[^\[\]]){0,500}\]"
    r"\(\s*([^()\s]+(?:\([^()]*\))?[^()\s]*)\s*\)\]"
    r"\([^()]*\)")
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
def _mask_inline_math(text):
    """Blank `$…$` / `$$…$$` math (same length) so bracket
    shapes inside it (`$[Na^+][Cl^-]$`, `$x[i][j]$`) are
    not reference links. Currency pairs stay: math content
    carries a symbol or is a single token."""
    def _blank(m):
        inner = m.group(0).strip("$")
        if re.search(r"[\\^_{}\[\]=<>+*/-]", inner) or \
                " " not in inner.strip():
            return " " * len(m.group(0))
        return m.group(0)
    return re.sub(r"\$\$[^$]+\$\$|\$[^$\n]{1,200}\$",
                  _blank, text)


_CHORD_RE = re.compile(
    r"^[A-G](?:#|b|♯|♭)?(?:m|maj|min|dim|aug|sus[24]?|"
    r"add\d+|alt)?\d{0,2}(?:[#b]\d+)?"
    r"(?:/[A-G](?:#|b)?)?$")
_SPECIES_RE = re.compile(
    r"^(?:[A-Z][a-z]?\d*){1,6}(?:\d*[+-]|[+-])?$"
    r"|^[A-Z][a-z]?\d*[+-]$|^(?:OH|H3O|NH4|SO4|NO3|CO3|"
    r"PO4|HCO3|CH3COO)\d*[+-]?$")


def _notation_pair(a, b):
    """Adjacent bracket notation, not a reference link:
    poker `[A♠][K♠]`, IPA/mahjong/shogi symbol pairs,
    RPG/flight/roman abbreviations `[STR][DEX]`,
    `[JFK][LAX]`, `[I][II]`, numeric `[1][2]`, units.
    `[guide][g]` (a word + label) still flags."""
    a, b = a.strip(), b.strip()
    if _species_or_chord(a) and _species_or_chord(b or a):
        return True
    def _sym(x):
        return bool(re.search(r"[^A-Za-z0-9 _./\n-]", x))
    if _sym(a) or _sym(b):
        return True
    if re.fullmatch(r"[A-Z0-9]{1,4}", a) and \
            re.fullmatch(r"[A-Z0-9]{1,4}", b or a):
        return True
    if re.fullmatch(r"\d+(?:[.:]\d+)*", a) and \
            re.fullmatch(r"\d+(?:[.:]\d+)*", b or a):
        return True
    _keys = {"ctrl", "alt", "cmd", "command", "shift",
             "tab", "enter", "return", "esc", "escape",
             "space", "option", "win", "super", "fn",
             "del", "delete", "backspace", "home", "end",
             "pgup", "pgdn", "up", "down", "left", "right"}
    if a.lower() in _keys or (b or a).lower() in _keys:
        if len(a) <= 10 and len(b or a) <= 10:
            return True
    _units = {"tsp", "tbsp", "cup", "ml", "l", "g", "kg",
              "oz", "lb", "in", "ft", "cm", "mm", "m", "km"}
    if a.lower() in _units and (b or a).lower() in _units:
        return True
    return False


def _species_or_chord(text):
    """`[Am][G]` (ChordPro) and `[Na+][Cl-]` (concentration
    product) are adjacent notations, not a full reference
    link `[text][label]`."""
    text = text.strip()
    return bool(_CHORD_RE.match(text)
                or _SPECIES_RE.match(text))


_PGN_TAG_RE = re.compile(
    r"^\s*(?:>\s*)*\[(?:Event|Site|Date|Round|White|"
    r"Black|Result|WhiteElo|BlackElo|ECO|Opening|"
    r"Variation|TimeControl|Termination|Annotator|"
    r"PlyCount|FEN|SetUp)\s+\"[^\"]*\"\]\s*$")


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
    r"`((?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)[/\\][^`\s]+)`")
# A command fence is an instruction the agent runs, not an example:
# `python3 scripts/gone.py` inside ```bash breaks exactly like a
# backticked reference. Documentation fences (```markdown showing
# link syntax) stay examples and are not checked.
FENCE_PATH_RE = re.compile(
    # Not after `(`: `[x](references/nope.md)` in a code span is
    # link syntax being quoted, not a command being run.
    r"(?<![\w./\\(:-])((?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
    r"[/\\][^\s'\"`)\]>]+(?:\][^\s'\"`)\]>]*)?)")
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
                       "shellsession", "applescript", "osascript",
                       "vbscript", "vbs", "jscript", "osh",
                       "pdksh", "oil", "yash", "rc", "ion",
                       "murex", "ngs", "amber"}
# Real languages whose names sit close to a shell language
# (typescript~applescript, javascript~jscript): a fence naming
# one is code, not a typo, and its content is not shell.
KNOWN_FENCE_LANGS = {
    "javascript", "typescript", "rescript", "purescript",
    "livescript", "moonscript", "postscript", "ghostscript",
    "coffeescript", "actionscript", "vbscript", "applescript",
    "python", "python3", "py", "php", "ruby", "perl", "java",
    "kotlin", "scala", "groovy", "swift", "rust", "go",
    "golang", "c", "cpp", "csharp", "fsharp", "haskell",
    "ocaml", "erlang", "elixir", "clojure", "lisp", "scheme",
    "racket", "lua", "r", "julia", "dart", "nim", "crystal",
    "zig", "sql", "html", "css", "xml", "json", "jsonc",
    "yaml", "yml", "toml", "ini", "markdown", "md", "text",
    "txt", "diff", "dockerfile", "makefile", "cmake", "graphql",
    "protobuf", "proto", "terraform", "hcl", "vue", "svelte",
    "jsx", "tsx", "mermaid", "plantuml", "latex", "tex",
    "bibtex", "csv", "tsv", "regex", "regexp", "vim", "emacs",
    "solidity", "move", "cairo", "gleam", "odin", "v", "d",
    "pascal", "fortran", "ada", "cobol", "asm", "assembly",
    "nasm", "llvm", "wasm", "wat", "glsl", "hlsl", "cuda",
    "objc", "objectivec", "matlab", "octave", "sas", "stata",
    "spss", "stata", "smalltalk", "forth", "tcl", "awk",
    "sed", "jq", "yq", "http", "rest", "curl", "log", "ini",
    "properties", "env", "dotenv", "gitignore", "license",
    "wscript", "cscript", "bashrc", "zshrc", "terminal-output"}
# `TODO:` / `todo:` is unfinished work; a skill *about* TODO
# handling ("## TODO handling", "flag FIXME comments") is finished.
def _fence_lang(info):
    """Normalise a fence info string to a language token:
    ```bash,linenos / ```bash linenos / ```{bash} /
    ```bash-session all run shell. Returns (lang, near_miss)
    where near_miss is a likely typo of a shell language
    (bashh, fish-shell) that renderers treat as plain text
    while authors meant commands."""
    text = info.strip().strip("{}").lstrip("-\u2013\u2014")
    token = re.split(r"[\s,;]+", text)[0].lower() if text else ""
    token = token.strip("{}.,").removeprefix("language-")
    token = token.removesuffix(".exe")
    token = re.sub(r"-(?:preview|rc\d*|beta|alpha)$",
                   "", token)
    if token.endswith("-shell") and token[:-6] in (
            COMMAND_FENCE_LANGS | {"posix", "bourne"}):
        return (token[:-6] if token[:-6]
                in COMMAND_FENCE_LANGS else "sh"), True
    if token in ("posix", "bourne"):
        return "sh", True
    for suffix in ("-session", "session"):
        if token.endswith(suffix) and token[:-len(suffix)] in (
                "bash", "sh", "zsh", "fish", "shell",
                "powershell", "pwsh", "console", "terminal"):
            return token[:-len(suffix)], False
    if token in COMMAND_FENCE_LANGS:
        return token, False
    if token in KNOWN_FENCE_LANGS:
        return token, False
    import difflib as _dl
    close = _dl.get_close_matches(
        token, sorted(COMMAND_FENCE_LANGS), n=1, cutoff=0.72)
    if close and token:
        return close[0], True
    if token.endswith("-shell") and token[:-6] in (
            "bash", "sh", "zsh", "fish"):
        return token[:-6], True
    return token, False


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
    r"|triage|triaging|rated|like)\b)", re.I)
PLACEHOLDER_FILL_RE = re.compile(
    r"\b(?:TODO|TBD|FIXME|XXX)\s+"
    r"(?:fill|write|add|insert|replace|complete|describe)\b"
    r"|\b(?:TODO|TBD|FIXME|XXX)\s*[.]\s*$"
    r"|(?<!about )(?<!detecting )(?<!flagging )"
    r"(?<!check )(?<!scan )(?<!find )(?<!remove )"
    r"(?<!replace )(?<!detect )(?<!clean )(?<!strip )"
    r"(?<!checking )(?<!scanning )(?<!removing )"
    r"(?<![\"'“])\blorem\s+ipsum\b(?![\"'”])"
    r"(?!\s+(?:generator|detection|"
    r"detector|placeholder|text|filler)\b)"
    r"|(?-i:\[insert(?:\s+[^\]]+)?\])|\[your\s+[^\]]+\bhere\]"
    r"|\{\{\s*(?:placeholder|todo|tbd|insert\b[^}]*"
    r"|your[-_ ][^}]*)\}\}"
    r"|\*\*\s*(?:TODO|TBD|FIXME|XXX)\s*\*\*"
    r"|\[\s*(?:TODO|TBD|FIXME|XXX)\s*\]"
    r"|\$\{\s*(?:TODO|PLACEHOLDER|YOUR_[A-Z0-9_]+)\s*\}"
    r"|\breplace\s+me\b|\byour-domain\.com\b"
    r"|example\.com/(?:your|my)-[\w-]+"
    r"|待補|待填|尚未完成|本節未完成"
    r"|\bXXX\s+(?:items?|things?|steps?)\b"
    r"|\|\s*(?:TBD|TODO)\.?\s*\||\[your\s+[^\]]+\]"
    r"|ＴＯＤＯ|ＴＢＤ|__\s*(?:TODO|TBD|FIXME)\s*__"
    r"|\b(?:TODO|TBD|FIXME)\s+(?:later|soon)\b"
    r"|\(\s*(?:TODO|TBD|FIXME)\s*\)|\breplace[- ]me\b"
    r"|待完成|尚未填寫|未完待續|敬請期待|待撰寫|待編寫|內容待補"
    r"|coming\s+soon\s*[:\-]|insert\s+(?:instructions|text|content)\s+here"
    r"|your\s+(?:instructions|text|content)\s+go(?:es)?\s+here"
    r"|fill\s+in\s+the\s+blanks?"
    r"|fill\s+in\s+(?:the\s+)?blank\s*[:：]\s*_{2,}"
    r"|\[\s*blank\s*\]"
    r"|(?:answer|name|value|result)\s*[:：]\s*_{3,}"
    r"|\bYOUR_[A-Z][A-Z0-9_]*\b", re.I)
PLACEHOLDER_LINE_ONLY_RE = re.compile(
    r"^\s*(?:>\s*)*(?:#{1,6}\s+|(?:[-*+]|\d{1,9}[.)])\s+)?"
    r"(?:coming\s+soon|under\s+construction)\s*[.!]?\s*$", re.I)
def _ignored(text):
    """`triggerkiln:ignore` exempts its line; the pre-rename
    `skillkiln:ignore` marker is still accepted (CHANGELOG
    promised it at the rename). Case-sensitive by design."""
    return bool(re.search(
        r"(?<![\w/.-])(?:triggerkiln|skillkiln):ignore"
        r"(?![\w-])", text))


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
                         "markers", "marker", "triage", "triaging",
                         "rated", "like"):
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
                 "lorsque l'utilisateur",
                 "använd när", "används när", "käytä kun",
                 "käytetään kun", "gunakan apabila",
                 "gunakan ketika", "використовуйте, коли",
                 "використовуйте коли", "brug når",
                 "anvend når", "gamitin kapag",
                 "استفاده کنید وقتی", "ব্যবহার করুন যখন",
                 "استخدم عندما", "kullanıldığında",
                 "użyj gdy", "použij když", "használd amikor",
                 "foloseste cand", "χρησιμοποιήστε όταν",
                 "when the user", "for use when",
                 "wenn der benutzer", "wenn die nutzerin",
                 "quand l'utilisateur", "cuando el usuario",
                 "quando o usuário", "quando l'utente",
                 "als de gebruiker", "kiedy użytkownik",
                 "当用户要求", "使用者要求時", "사용자가 요청",
                 "ユーザーが", "เมื่อผู้ใช้", "khi người dùng yêu cầu",
                 "keď", "când", "når", "kun", "apabila", "kapag",
                 "когато", "kada", "ko uporabnik", "kui", "kad",
                 "kai", "nuair", "pan fydd", "noiz", "quan",
                 "cando", "þegar", "meta", "kur", "кога",
                 "როდესაც", "երբ", "nə vaxt", "қашан", "qachon",
                 "وقتی", "جب", "যখন", "போது", "ఎప్పుడు",
                 "ಯಾವಾಗ", "എപ്പോൾ", "जेव्हा", "ਜਦੋਂ", "જ્યારે",
                 "ଯେବେ", "විට", "នៅពេល", "ເມື່ອ", "သောအခါ",
                 "wakati", "lokacin", "nigbati", "mgbe", "ሲ",
                 "lapho", "xa umsebenzisi", "when user",
                 "user asks", "user requests", "user wants")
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
        self.check = _clean_text(check)
        # Details quote the user's own lines/paths; a secret
        # shape, ANSI escape, bidi override, or lone
        # surrogate in one must never ride out in the
        # report (Markdown, JSON, or CLI alike).
        self.detail = _clean_text(detail)
        self.line = line
        self.file = _clean_text(file)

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
    pending_explicit = None  # `? key` awaiting its `: value` line
    anchor_keys = {}  # anchor -> field, for backfill
    anchor_maps = {}  # anchor -> {key: value} for merge keys
    field_anchor = {}
    explicit_keys = set()
    merged_keys = set()
    nested_anchor = [None, -1]  # anchor, indent of its key
    def _flow_pairs(value):
        pairs = {}
        if value.startswith("{") and value.endswith("}"):
            for part in re.split(r",\s*(?=[\"']?[\w.-]+[\"']?\s*:)",
                                 value[1:-1]):
                km = re.match(
                    r"\s*[\"']?([\w.-]+)[\"']?\s*:\s*(.*)$",
                    part)
                if km:
                    pairs[km.group(1)] = km.group(2).strip(
                        " \"'")
        return pairs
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
        if re.match(r"^ +\t", raw):
            if current:
                fields[current] = (
                    "\x00invalid:tab indentation; "
                    "YAML requires spaces")
            continue
        # Tabs may not indent or separate a key from its value in
        # YAML; a loader rejects the whole block. Report that
        # instead of the misleading "missing name" a tab after
        # `name:` otherwise produces.
        tab_key = re.match(
            r'^( *)(?:\"([^\"]+)\"' + r"|\'([^\']+)\'"
            r'|((?:[^\s:\[\]{},#&*!|>\x27\x22%@`]|\u00a0)[^:\n]*?))[ ]*:\t', raw)
        if tab_key and (base_indent is None
                        or indent <= base_indent):
            if base_indent is None:
                base_indent = indent
            current = next(g for g in tab_key.groups()[1:4] if g).strip(' ')
            fields[current] = ("\x00invalid:tab after the colon; "
                               "YAML requires spaces")
            current_kind, pending_block = "other", None
            nested_seen, nested_indent = set(), None
            deep_seen = {}
            continue
        # Explicit YAML key: `? custom` then `: value` (or the
        # compact `? custom : value`). Legal YAML a loader reads
        # as the same mapping entry; not garbage.
        explicit = re.match(
            r"^( *)\?[ ]+(.+?)(?:[ ]+:[ ]+(.*))?$", raw)
        if explicit and (base_indent is None
                         or indent <= (base_indent or 0)):
            if explicit.group(3) is not None:
                _k = explicit.group(2)
                if _k[:1] in "[{":
                    _k = "'" + _k.replace("'", "''") + "'"
                raw = (explicit.group(1) + _k
                       + ": " + explicit.group(3))
            else:
                pending_explicit = (explicit.group(1),
                                    explicit.group(2).strip())
                continue
        elif pending_explicit:
            colon = re.match(r"^( *):(?: +(.*)|[ ]*)$", raw)
            if colon:
                _k = pending_explicit[1]
                if _k[:1] in "[{":
                    _k = "'" + _k.replace("'", "''") + "'"
                raw = (pending_explicit[0] + _k
                       + ": " + (colon.group(2) or ""))
                pending_explicit = None
            else:
                pending_explicit = None
        if raw[:1] == "\t" and current:
            fields[current] = ("\x00invalid:tab indentation; "
                               "YAML requires spaces")
            continue
        # YAML keys may be quoted or have space before the colon;
        # keys are case-sensitive (`Name:` is not `name:` to a
        # loader). A tab after the colon or no space at all
        # (`name:probe`) is not a mapping entry.
        m = re.match(
            r'^( *)(?:"((?:[^"\\]|\\.)+)"'
            + r"|'((?:[^']|'')+)'"
            r'|((?:[^\s:\[\]{},#&*!|>\x27\x22%@`]|\u00a0)[^:\n]*?))[ ]*:(?: +(.*)|[ ]*)$', raw)
        if base_indent is None and m:
            base_indent = indent
        if m and indent <= (base_indent or 0):
            base_indent = indent
            pending_block = None
            current = next(g for g in m.groups()[1:4] if g).strip(' ')
            if m.group(2):
                # `"descript\"ion":` is one key with an
                # escaped quote, not broken YAML.
                current = _yaml_dq(
                    '"' + m.group(2) + '"') or current
            elif m.group(3):
                current = m.group(3).replace("''", "'")
            value = (m.group(5) or "").strip()
            _quoted_key = bool(m.group(2) or m.group(3))
            if current == "<<" and not _quoted_key:
                # YAML merge key: expand the anchored map(s);
                # explicit keys win wherever they appear, so
                # `<<: *base` cannot smuggle allowed-tools
                # past the checks a loader would apply.
                sources = []
                if value.startswith("{"):
                    sources.append(_flow_pairs(value))
                else:
                    for _a in re.findall(r"\*([\w-]+)", value):
                        if _a in anchor_maps:
                            sources.append(anchor_maps[_a])
                        elif _a in anchors:
                            fields["\x00merge"] = (
                                "\x00invalid:merge key value "
                                "is not a mapping")
                        else:
                            fields["\x00merge"] = (
                                "\x00invalid:undefined alias *"
                                + _a)
                for _src in sources:
                    for _k, _v in _src.items():
                        if _k not in explicit_keys \
                                and _k not in merged_keys:
                            fields[_k] = _v
                            merged_keys.add(_k)
                current, current_kind = None, "other"
                nested_seen, nested_indent = set(), None
                deep_seen = {}
                continue
            if current == "<<" and _quoted_key:
                current = "<< (quoted)"
            explicit_keys.add(current)
            merged_keys.discard(current)
            # YAML anchors/tags are not part of the value a loader
            # reads: `name: &n my-skill`, `name: !!str my-skill`.
            anchor, tag = None, None
            _alone = re.fullmatch(r"(&\S+|!\S+)", value)
            if _alone:
                if value.startswith("&"):
                    anchor = value[1:]
                else:
                    tag = value
                value = ""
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
                _akey = anchor_keys.get(value[1:])
                value = fields.get(_akey, anchors.get(
                    value[1:],
                    "\x00invalid:undefined alias " + value)) \
                    if _akey else anchors.get(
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
                            r"[-+]?0[xX][0-9a-fA-F_]+"
                            r"|[-+]?0[oO][0-7_]+"
                            r"|[-+]?0[bB][01_]+"
                            r"|[-+]?\.\d+", value)
                        or re.fullmatch(
                            r"[-+]?(?:\d+\.?\d*|\.\d+)"
                            r"[eE][-+]?\d+", value)
                        or value.lower() in (
                            ".inf", "-.inf", "+.inf", ".nan")
                        or re.fullmatch(
                            r"\d{4}-\d{2}-\d{2}"
                            r"(?:[Tt ]\d{2}:\d{2}(?::\d{2})?"
                            r"(?:\.\d+)?(?:Z|[-+]\d{2}(?::\d{2})?)?)?"
                            r"|\d{2}:\d{2}:\d{2}",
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
            if anchor:
                anchors[anchor] = fields[current]
                anchor_keys[anchor] = current
                field_anchor[current] = anchor
                _pairs = _flow_pairs(
                    value.split(":", 1)[1]
                    if value.startswith("\x00non-string:")
                    else value)
                if _pairs:
                    anchor_maps[anchor] = _pairs
                elif not value:
                    anchor_maps.setdefault(anchor, {})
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
                _na = re.match(
                    r"^(?:-\s+)?[\"']?([\w.-]+)[\"']?"
                    r"\s*:\s*&([\w-]+)\s*(.*)$", stripped)
                if _na:
                    nested_anchor[0] = _na.group(2)
                    nested_anchor[1] = indent
                    anchor_maps.setdefault(_na.group(2), {})
                    if _na.group(3).startswith("{"):
                        anchor_maps[_na.group(2)] = _flow_pairs(
                            _na.group(3))
                elif nested_anchor[0] and \
                        indent > nested_anchor[1]:
                    _ck = re.match(
                        r"^[\"']?([\w.-]+)[\"']?\s*:\s*(.*)$",
                        stripped)
                    if _ck:
                        anchor_maps[nested_anchor[0]][
                            _ck.group(1)] = _ck.group(2).strip(
                                " \"'")
                _child = re.match(
                    r"^[\"']?([\w.-]+)[\"']?\s*:\s*(.*)$",
                    stripped)
                if _child and indent == nested_indent \
                        and current in field_anchor:
                    anchor_maps.setdefault(
                        field_anchor[current], {})[
                        _child.group(1)] = _child.group(
                            2).strip(" \"'")
                if stripped.startswith("? ") or \
                        stripped.startswith(": "):
                    # Nested explicit key (`metadata:` child):
                    # legal YAML, flattened like other children.
                    fields[current] = (fields[current] + " "
                                       + stripped).strip()
                    continue
                nested = re.match(
                    r'^(?:\"([^\"]+)\"' + r"|\'([^\']+)\'"
                    r'|((?:[^\s:\[\]{},#&*!|>\x27\x22%@`]|\u00a0)[^:\n]*?))[ ]*:(?: +(.*)|\s*)$',
                    stripped)
                deep = re.match(
                    r"^(?:-\s+)?(?:\"[^\"]+\"|\'[^\']+\'"
                    r"|[A-Za-z0-9][\w.-]*)\s*:(?: +(.*)|\s*)$",
                    stripped)
                deep_val = (deep.group(1) or "").strip() \
                    if deep else ""
                deep_key = re.match(
                    r"^(?:-\s+)?(?:\"([^\"]+)\"|'([^']+)'"
                    r"|((?:[^\s:\[\]{},#&*!|>\x27\x22%@`]|\u00a0)[^:\n]*?|<<))[ ]*:",
                    stripped)
                if stripped.startswith("- "):
                    deep_seen = {k: v for k, v in deep_seen.items()
                                 if k <= indent}
                if deep_key and not stripped.startswith("- "):
                    kname = next(g for g in deep_key.groups()
                                 if g).strip(' ')
                    if kname == "<<":
                        # Nested merge (`metadata: <<: *b`)
                        # is legal YAML; expand it into the
                        # flattened value instead of
                        # rejecting the whole frontmatter.
                        _mv = stripped.split(":", 1)[1].strip()
                        _srcs = [_flow_pairs(_mv)] \
                            if _mv.startswith("{") else [
                                anchor_maps.get(_a, {})
                                for _a in re.findall(
                                    r"\*([\w-]+)", _mv)]
                        for _src in _srcs:
                            for _k, _v in _src.items():
                                if f"{_k}:" not in fields[current]:
                                    fields[current] = (
                                        fields[current]
                                        + f" {_k}: {_v}").strip()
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
                    nkey = next(g for g in nested.groups()[:3] if g).strip(' ')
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


def _yaml_key_decode(key):
    """Decode YAML double-quoted escapes in a key so
    "allowed\\u002Dtools" / "\\x61llowed-tools" is the
    same key as allowed-tools for duplicate/union scans."""
    key = key.strip()
    key = re.sub(r"\\U([0-9a-fA-F]{8})",
                 lambda m: chr(int(m.group(1), 16)), key)
    key = re.sub(r"\\u([0-9a-fA-F]{4})",
                 lambda m: chr(int(m.group(1), 16)), key)
    key = re.sub(r"\\x([0-9a-fA-F]{2})",
                 lambda m: chr(int(m.group(1), 16)), key)
    key = key.replace("''", "'").replace('\\"', '"')
    key = re.sub(r"\\(.)", r"\1", key)
    return key.strip()


def _fm_top_segments(text):
    """{decoded_key: [segment_text]} for top-level
    frontmatter keys, any quoting/explicit/indent form.
    Duplicate dangerous values must union, not hide
    behind a later safe duplicate."""
    segments, order = {}, []
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or not lines[0].startswith("---"):
        return segments
    base, cur = None, None
    for raw in lines[1:]:
        if re.match(r"^---(\s+#.*)?\s*$", raw):
            break
        probe = raw
        _exp = re.match(r"^( *)\?[ ]+(\S+?)(?:[ ]+:(.*))?$",
                        raw)
        if _exp:
            probe = (_exp.group(1) + _exp.group(2)
                     + ":" + (_exp.group(3) or ""))
        m = re.match(
            r'^( *)(?:"((?:[^"\\]|\\.)+)"'
            r"|'((?:[^']|'')+)'"
            r'|((?:[^\s:\[\]{},#&*!|>\x27\x22%@`]'
            r'|\u00a0)[^:\n]*?))[ ]*:(.*)$', probe)
        if m:
            indent = len(m.group(1))
            if base is None:
                base = indent
            if indent <= base:
                base = indent
                key = _yaml_key_decode(
                    next(g for g in m.groups()[1:4] if g))
                cur = key
                segments.setdefault(key, []).append(
                    m.group(5) or "")
                continue
        if cur is not None:
            segments[cur][-1] += "\n" + raw
    return segments


def _duplicate_keys(text):
    """Top-level frontmatter keys declared more than once. Loaders
    disagree on first-vs-last wins, so the skill that triggers may
    not be the one the author read."""
    seen, dupes, base_indent = set(), [], None
    for raw in text.lstrip("\ufeff").splitlines()[1:]:
        if re.match(r"^---(\s+#.*)?\s*$", raw):
            break
        _exp = re.match(r"^( *)\?[ ]+(\S+?)(?:[ ]+:.*)?$", raw)
        if _exp:
            raw = _exp.group(1) + _exp.group(2) + ": x"
        m = re.match(r'^( *)(?:"((?:[^"\\]|\\.)+)"'
                     + r"|'((?:[^']|'')+)'"
                     r'|((?:[^\s:\[\]{},#&*!|>\x27\x22%@`]|\u00a0)[^:\n]*?))[ ]*:', raw)
        if m:
            indent = len(m.group(1))
            if base_indent is None:
                base_indent = indent
            if indent > base_indent:
                continue  # nested key, not a top-level duplicate
            base_indent = indent
            key = _yaml_key_decode(
                next(g for g in m.groups()[1:] if g))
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
    target = target.split("#")[0]
    if "://" not in target:
        target = target.split("?")[0]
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
    text = _strip_tags(text)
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
        _unclosed = "<!--" in visible and not any(
            end in visible.split("<!--", 1)[1]
            for end in ("-->", "--!>"))
        visible = _strip_html_comments(visible)
        if _unclosed:
            in_comment = True
        code_free = re.sub(r"`[^`]*`", "", visible)
        for am in re.finditer(
                r"<(\w+)\b[^>]*?(?<![-\w])(id|name)\s*=\s*"
                r"(?:[\"']([^\"']+)[\"']|([^\s>]+))",
                code_free, re.I):
            # <meta name="viewport"> is not a navigation
            # target; name= anchors only on <a>/<map>.
            if am.group(2).lower() == "name" and \
                    am.group(1).lower() not in ("a", "map"):
                continue
            targets.add(unicodedata.normalize(
                "NFC", am.group(3) or am.group(4)).lower())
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
    if not frag:
        return
    if not re.fullmatch(
            r"[\w\u0300-\u036f\u0900-\u097f-]+", frag,
            re.UNICODE):
        # Emoji/punctuation fragments slugify like headings
        # (`#🚀-setup` -> `setup`); routes/text fragments
        # keep their conservative exemption.
        if frag.startswith((":", "/", "~")) or "." in frag:
            return
        frag = _slugify(frag)
        if not frag:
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
    ref = ref.replace("\x02", " ").replace(
        "\x03", "\u00a0").replace("\x04", "\u3000").replace("` ", " ")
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
            or any(ch in ref for ch in "<>$|")
            or re.search(r"\{[^}]*\}", ref)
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
    # Repeated `**/**/**` is exponential in Path.glob;
    # collapse consecutive globstars and cap the result.
    parts = [x for x in pattern.replace("\\", "/").split("/")]
    collapsed = []
    for part in parts:
        if part == "**" and collapsed and \
                collapsed[-1] == "**":
            continue
        collapsed.append(part)
    pattern = "/".join(collapsed)
    if len(pattern) > 512:
        return []
    try:
        import itertools as _it
        return list(_it.islice(
            Path(skill_dir).glob(pattern), 1000))
    except (ValueError, re.error, OSError, RecursionError):
        return []


def _bounded_walk(root, limit=20000):
    """os.walk with a global entry budget: a skill folder
    with a huge vendored tree must not turn nine separate
    walks into nine unbounded traversals."""
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        seen += len(dirnames) + len(filenames)
        if seen > limit:
            dirnames[:] = []
            yield dirpath, dirnames, filenames
            return
        yield dirpath, dirnames, filenames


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
                 "tools", "hooks", "docs", "templates",
                 "bin", "data", "manual", "guides")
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
        if head == "exec" and len(toks) > 2 \
                and toks[1] in ("-a", "--argv0"):
            toks, changed = toks[3:], True
        elif head in ("setsid", "ionice", "chrt"):
            toks = toks[1:]
            while toks and toks[0].startswith("-"):
                flag = toks.pop(0)
                if flag in ("-c", "-n", "-p") and toks:
                    toks.pop(0)
            changed = True
        elif head == "flock":
            toks = toks[1:]
            while toks and toks[0].startswith("-"):
                flag = toks.pop(0)
                if flag in ("-c", "--command") and toks:
                    toks = _tokens(toks.pop(0)) + toks
                    break
                if flag in ("-w", "--timeout", "-E",
                            "--conflict-exit-code") and toks:
                    toks.pop(0)
            else:
                if toks:
                    toks = toks[1:]  # lock file/dir
            changed = True
        elif head == "mise" and len(toks) > 1 \
                and toks[1] in ("exec", "run", "x"):
            toks = toks[2:]
            while toks and toks[0].startswith("-"):
                flag = toks.pop(0)
                if flag in ("-C", "--cd", "-E", "--env",
                            "-j", "--jobs", "-t", "--tool") \
                        and toks:
                    toks.pop(0)
                if flag == "--":
                    break
            changed = True
        elif re.match(r"^[A-Za-z_]\w*=", head) or head in (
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
                if flag in ("-S", "--split-string") and toks:
                    toks = _tokens(toks.pop(0)) + toks
                    break
                if flag.startswith(("-S", "--split-string=")):
                    toks = _tokens(
                        flag.split("=", 1)[-1]
                        if "=" in flag else flag[2:]) + toks
                    break
                if flag in ("-n", "--adjustment", "-u",
                            "--unset", "-C", "--chdir") \
                        and toks:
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
        elif head in ("uv", "poetry", "pipenv"):
            rest = toks[1:]
            # Global flags may precede `run`:
            # `uv --python 3.12 run gone.py`.
            while rest and rest[0].startswith("-"):
                flag = rest.pop(0)
                if flag in ("--python", "-p", "--project",
                            "--directory", "--config-file",
                            "--cache-dir") and rest:
                    rest.pop(0)
            if rest and rest[0] == "run":
                rest = rest[1:]
                value_flags = {
                    "--with", "--with-requirements",
                    "--python", "-p", "--project",
                    "--directory", "--index", "--index-url",
                    "--extra-index-url", "--find-links",
                    "--config-file", "--cache-dir",
                    "--extra", "--group", "--env-file"}
                script_file = None
                while rest and rest[0].startswith("-"):
                    flag = rest.pop(0)
                    if flag == "--script" and rest:
                        script_file = rest.pop(0)
                    elif flag.startswith("--script="):
                        script_file = flag.split("=", 1)[1]
                    elif flag in value_flags and rest:
                        rest.pop(0)
                    elif flag == "--":
                        break
                if script_file:
                    toks = ["python3", script_file] + rest
                elif rest and rest[0].endswith(".py"):
                    toks = ["python3"] + rest
                else:
                    toks = rest
                if toks and toks[0] == "-m":
                    toks = ["python3"] + toks
                changed = True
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
            r"^(?:.*[/\\])?(python3?|py|pypy3?|node|ruby|perl|"
            r"php|sh|bash|zsh|fish|pwsh|powershell|deno|bun|"
            r"tsx)(?:\.exe)?$",
            toks[0], re.I)
        if m and ("/" in toks[0] or "\\" in toks[0]
                  or toks[0].lower().endswith(".exe")):
            pass
        elif m:
            m = None
        if m:
            toks[0] = m.group(1).lower()
    if toks and "/" in toks[0]:
        _base = toks[0].rsplit("/", 1)[-1]
        if _base in ("echo", "printf", "cat", "grep", "rg",
                     "curl", "wget", "git", "gh", "magick",
                     "convert", "tar", "zip", "cp", "mv",
                     "mkdir", "touch", "tee", "rm", "env",
                     "time", "xargs", "stdbuf", "timeout",
                     "sudo", "exec", "command", "builtin"):
            toks[0] = _base
    if toks:
        toks[0] = re.sub(
            r"^(python|pypy|ruby|perl|php|node|lua|groovy|"
            r"julia|deno|bun|pwsh|powershell|bash|zsh|sh|"
            r"fish|Rscript)[0-9]+(?:\.[0-9]+)*w?$",
            r"\1", toks[0])
        toks[0] = re.sub(
            r"^(?:.*[/\\])?(python|pypy|ruby|perl|php|node|lua|"
            r"groovy|julia|deno|bun)[0-9]+(?:\.[0-9]+)*w?$",
            r"\1", toks[0])
        toks[0] = re.sub(r"\.exe$", "", toks[0], flags=re.I)
        toks[0] = re.sub(
            r"^(python|pypy|ruby|perl|php|node|Rscript)"
            r"[0-9]+(?:\.[0-9]+)*$", r"\1", toks[0])
        if toks[0] in ("pythonw", "pypy3"):
            toks[0] = "python" if toks[0] == "pythonw" else "pypy"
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


_MAGICK_VALUE_FLAGS = {
    "-format", "-geometry", "-tile", "-background", "-metric",
    "-path", "-label", "-font", "-pointsize", "-resize",
    "-quality", "-define", "-gravity", "-bordercolor", "-fill",
    "-stroke", "-density", "-depth", "-caption", "-comment",
    "-page", "-sampling-factor", "-size", "-threshold", "-blur",
    "-sharpen", "-rotate", "-crop", "-extent", "-level",
    "-gamma", "-modulate", "-alpha", "-channel", "-colorspace",
    "-compose", "-unsharp", "-draw",
    "-border", "-frame", "-shadow", "-wave", "-swirl",
    "-implode", "-spread", "-noise", "-ordered-dither",
    "-posterize", "-solarize", "-vignette",
    "-background", "-undercolor", "-box", "-kerning",
    "-interline-spacing", "-interword-spacing", "-weight",
    "-style", "-stretch", "-family", "-encoding", "-units",
    "-limit", "-fuzz", "-thumbnail", "-scale", "-sample",
    "-adaptive-resize", "-adaptive-blur", "-adaptive-sharpen",
    "-splice", "-chop", "-shave", "-colorize", "-fx",
    "-morphology", "-convolve", "-gaussian-blur",
    "-black-threshold", "-white-threshold", "-interlace",
    "-strokewidth", "-virtual-pixel", "-define"}
_MAGICK_TWO_VALUE_FLAGS = {"-set", "-annotate",
                          "-evaluate", "-distort"}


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
        r"(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)(?:[/\\][^\s\"';|&]+)?",
        " ", seg, flags=re.I)
    # `-o=path`, `dd of=path`, `DEST=path`, pwsh `-OutFile path`
    seg = re.sub(
        r"(?:^|\s)(?:-o=|of=|-OutFile\s+|-outfile\s+)"
        r"[\"']?(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
        r"[/\\][^\s\"';|&]+", " ", seg, flags=re.I)
    seg = re.sub(r"\d*>&\d+", " ", seg)
    if toks and toks[0] in ("certutil", "bitsadmin"):
        seg = re.sub(
            r"https?://[^\s;|&]+\s+[\"']?[^\s\"';|&]+",
            " ", seg, flags=re.I)
    seg = re.sub(
        r"\b[A-Za-z_]*(?:OUT|REPORT|DEST|TARGET|OUTPUT)"
        r"[A-Za-z_]*=[\"']?(?:\.[\\/])?"
        r"(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)[/\\][^\s\"';|&]+",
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
            r"(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)[/\\][^\s\"';|&]+",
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
                    r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/", tok):
                seg = seg.replace(tok, " ", 1)
    elif cmd in ("curl", "wget"):
        # `curl -o scripts/dl.py URL` / `wget -O ref.md URL`
        # create the destination; an upload (`-T`) or input list
        # (`-i`) reads a bundled file and stays checked.
        flags = ("-o", "--output") if cmd == "curl" else (
            "-O", "--output-document")
        toks = [("-o" if re.fullmatch(r"-[a-zA-Z]*o", t)
                 else "-O" if re.fullmatch(r"-[a-zA-Z]*O", t)
                 else t) for t in toks]
        for i, tok in enumerate(toks):
            dest = None
            if tok in flags and i + 1 < len(toks):
                dest = toks[i + 1]
            elif any(tok.startswith(f + "=") for f in flags
                     if f.startswith("--")):
                dest = tok.split("=", 1)[1]
            elif cmd == "curl" and re.match(
                    r"^-[a-zA-Z]*o(.+)$", tok):
                dest = re.match(r"^-[a-zA-Z]*o(.+)$",
                                tok).group(1).lstrip("=")
            elif cmd == "wget" and re.match(
                    r"^-[a-zA-Z]*O(.+)$", tok):
                dest = re.match(r"^-[a-zA-Z]*O(.+)$",
                                tok).group(1).lstrip("=")
            if dest and re.match(
                    r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/", dest):
                seg = seg.replace(dest, " ", 1)
    elif cmd == "git" and "clone" in toks[1:12] and all(
            t in ("-C", "-c") or not t.startswith("-")
            or re.match(r"^-[Cc]\S", t)
            or t.startswith("--")
            for t in toks[1:toks.index("clone")]):
        # Flag values (`--branch scripts/v1`) are names, not
        # bundled files; --template/--reference really read a
        # local path and stay checked.
        _keep = {"--template", "--reference",
                 "--reference-if-able"}
        _ci0 = toks.index("clone")
        for i, tok in enumerate(toks[:_ci0]):
            if tok in ("-C", "-c") and i + 1 < len(toks):
                seg = seg.replace(toks[i + 1], " ", 1)
            elif re.match(r"^-[Cc](\S+)$", tok):
                seg = seg.replace(
                    re.match(r"^-[Cc](\S+)$", tok).group(1),
                    " ", 1)
        for i, tok in enumerate(toks):
            if (tok in _CLONE_VALUE_FLAGS
                    or re.fullmatch(r"-[a-zA-Z]*[bojc]", tok)) \
                    and tok not in _keep \
                    and i + 1 < len(toks):
                seg = seg.replace(toks[i + 1], " ", 1)
            elif "=" in tok and tok.split("=", 1)[0] in \
                    _CLONE_VALUE_FLAGS and \
                    tok.split("=", 1)[0] not in _keep:
                seg = seg.replace(tok.split("=", 1)[1], " ", 1)
            elif re.match(r"^-[a-zA-Z]*[bojc](\S+)$", tok) \
                    and i > _ci0:
                _val = re.match(
                    r"^-[a-zA-Z]*[bojc](\S+)$", tok).group(1)
                seg = seg.replace(
                    _val.split("=", 1)[-1], " ", 1)
        _ci = toks.index("clone")
        _dest = _clone_dest(toks[_ci + 1:])
        _pos = [t for t in toks[_ci + 1:]
                if not t.startswith("-")]
        if _dest and len(_pos) >= 2 and re.match(
                r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/", _dest):
            seg = seg.replace(_dest, " ", 1)
    elif cmd in ("virtualenv",) or (
            cmd in ("python", "python3", "py")
            and toks[1:3] == ["-m", "venv"]) or (
            cmd == "uv" and len(toks) > 1
            and toks[1] in ("venv", "init")):
        _vf = {"--python", "--prompt", "-p",
               "--name", "--vcs", "--package",
               "--cache-dir", "--directory", "--project"}
        args, _skip = [], False
        for t in toks[1:]:
            if _skip:
                _skip = False
                seg = seg.replace(t, " ", 1)
                continue
            if t in _vf:
                _skip = True
                continue
            if "=" in t and t.split("=", 1)[0] in _vf:
                seg = seg.replace(t.split("=", 1)[1], " ", 1)
                continue
            if t.startswith("-") or t in ("venv", "init"):
                continue
            args.append(t)
        if args and re.match(
                r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/", args[-1]):
            seg = seg.replace(args[-1], " ", 1)
    elif cmd in ("tar", "zip", "ffmpeg", "convert",
                 "copy", "xcopy", "move", "robocopy") or (
            cmd == "magick" and not (
                len(toks) > 1 and toks[1] in (
                    "identify", "display",
                    "animate", "stream"))):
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
        elif cmd in ("magick", "convert"):
            # Option values are not inputs/outputs; montage/
            # compare/convert last positional is the output,
            # mogrify writes via -path (inputs stay checked).
            _one = _MAGICK_VALUE_FLAGS
            _two = _MAGICK_TWO_VALUE_FLAGS
            _pos, _skip = [], 0
            for _t in toks[1:]:
                if re.match(
                        r"^-(?:label|caption|comment|title)=", _t):
                    seg = seg.replace(
                        _t.split("=", 1)[1], " ", 1)
                    continue
                if _skip:
                    _skip -= 1
                    if re.match(
                            r"^(?:\./)?(?:scripts|references"
                            r"|assets|tools|hooks|docs|templates"
                            r"|bin|data)/", _t):
                        seg = seg.replace(_t, " ", 1)
                    continue
                if _t in _two:
                    _skip = 2
                    continue
                if _t in _one or _t == "-write":
                    _skip = 1
                    continue
                if _t.startswith("-"):
                    continue
                _pos.append(_t)
            _sub = toks[1] if len(toks) > 1 and toks[1] in (
                "montage", "compare", "mogrify", "convert",
                "identify") else None
            if _sub:
                _pos = _pos[1:] if _pos else _pos
            dest = _pos[-1] if _pos and _sub != "mogrify" \
                and len(_pos) >= 2 else None
            if _sub == "mogrify":
                for i, _t in enumerate(toks):
                    if _t == "-path" and i + 1 < len(toks):
                        seg = seg.replace(toks[i + 1], " ", 1)
        elif args:
            dest = args[-1]
        if dest and re.match(
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
                r"[/\\]", dest):
            seg = seg.replace(dest, " ", 1)
    elif cmd == "gh" and toks[1:3] == ["repo", "clone"]:
        for i, tok in enumerate(toks):
            if tok in _GH_CLONE_VALUE_FLAGS \
                    and i + 1 < len(toks):
                seg = seg.replace(toks[i + 1], " ", 1)
            elif "=" in tok and tok.split("=", 1)[0] in \
                    _GH_CLONE_VALUE_FLAGS:
                seg = seg.replace(tok.split("=", 1)[1], " ", 1)
            elif re.match(r"^-p(\S+)$", tok):
                seg = seg.replace(
                    re.match(r"^-p(\S+)$", tok).group(1),
                    " ", 1)
        _dest = _clone_dest(toks[3:], gh=True)
        _pos = [t for t in toks[3:] if not t.startswith("-")]
        if _dest and len(_pos) >= 2 and re.match(
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
                r"[/\\]", _dest):
            seg = seg.replace(_dest, " ", 1)
    elif cmd == "uv" and len(toks) > 1 and toks[1] in (
            "venv", "init"):
        args = [t for t in toks[2:] if not t.startswith("-")]
        if args and re.match(
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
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
                r"^(?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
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
        name = re.sub(r"\[\d+\]$", "", name.rstrip(")}];"))
        if (name and name not in ("-", ".", "..")
                and not name.startswith("-")
                and "\x01" not in name
                and not re.match(r"^[A-Za-z][\w+.-]*:", name)
                and not any(ch in name for ch in "<>{}$|*?%")):
            if re.match(r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/",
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
    elif cmd in ("python", "python3", "py", "pypy", "sh",
                 "bash", "zsh", "fish",
                 "node", "ruby", "perl", "php", "Rscript",
                 "julia", "lua", "osascript", "groovy",
                 "kotlin"):
        # Per-interpreter flag arity; -c is code only for
        # Python-like tools, php/ruby/perl -c checks a file.
        value_flags = {
            "python": {"-W", "-X", "--check-hash-based-pycs"},
            "python3": {"-W", "-X",
                        "--check-hash-based-pycs"},
            "py": {"-W", "-X", "--check-hash-based-pycs"},
            "pypy": {"-W", "-X", "--check-hash-based-pycs"},
            "bash": {"-o", "+o", "-O", "--rcfile", "--init-file"},
            "sh": {"-o", "+o"},
            "zsh": {"-o", "+o"},
            "node": {"--max-old-space-size",
                     "--max-semi-space-size", "-r",
                     "--require", "--import", "--loader",
                     "--conditions"},
            "ruby": {"-I", "-r", "--encoding", "-E", "-F",
                     "-K", "--external-encoding",
                     "--internal-encoding", "--disable",
                     "--enable", "-C", "--directory"},
            "perl": {"-I", "-M", "-m", "-x", "-C"},
            "php": {"-c", "-d", "-z"},
            "lua": {"-l"},
            "fish": {"-C", "--init-command", "--profile",
                     "-d", "--debug", "--debug-output"},
            "zsh": {"-o", "+o"},
            "groovy": {"-cp", "-classpath", "--classpath",
                       "-D"},
            "julia": {"--project", "-J", "--sysimage",
                      "-L", "--load", "-t", "--threads",
                      "-p", "--procs", "--color",
                      "--check-bounds", "--depwarn"},
            "osascript": {"-l"},
            "Rscript": {"--encoding", "--default-packages"},
        }.get(cmd, set())
        code_flags = {"--eval"}
        if cmd in ("python", "python3", "py", "pypy"):
            code_flags |= {"-c", "-m"}
        if cmd == "php":
            code_flags |= {"-r"}
        if cmd in ("node", "julia", "Rscript", "osascript",
                   "lua", "groovy"):
            code_flags |= {"-e"}
        if cmd in ("sh", "bash", "zsh", "fish"):
            # -e is errexit/a boolean here, not inline code:
            # `bash -e gone.sh` runs the file.
            code_flags |= {"-c"}
        i = 0
        while i < len(args):
            arg = args[i]
            if re.match(r"^-[a-zA-Z]*[ce]\S", arg) \
                    and cmd in ("python", "python3", "py",
                                "pypy", "node", "php", "ruby",
                                "perl") or arg.startswith(
                        ("--eval=", "-c=")):
                break  # attached inline code; argv is not a file
            if arg in code_flags:
                if cmd in ("perl", "ruby") and arg == "-e":
                    for rest in args[i + 2:]:
                        if not rest.startswith("-"):
                            add(rest.strip("\"'"))
                break
            if cmd == "perl" and re.fullmatch(
                    r"-[a-zA-Z]*e", arg) \
                    and not arg.startswith("--"):
                for rest in args[i + 2:]:
                    if not rest.startswith("-"):
                        add(rest.strip("\"'"))
                break
            if arg in value_flags:
                if arg in ("-r", "--require", "--import",
                           "--loader", "-l") and i + 1 < len(args):
                    _pre = args[i + 1].strip("\"'")
                    if "/" in _pre or _pre.startswith("."):
                        add(_pre)
                i += 2
                continue
            if any(arg.startswith(f + "=")
                   for f in value_flags):
                i += 1
                continue
            if cmd == "perl" and re.fullmatch(
                    r"-[a-zA-Z]*[IMm]", arg):
                i += 2
                continue
            if arg.startswith("-") and arg != "-":
                i += 1
                continue
            add(arg.strip("\"'"))
            break
    elif cmd == "go" and args[:1] in (
            ["run"], ["build"], ["test"]):
        for a in args[1:]:
            if a.endswith(".go"):
                add(a.strip("\"'"))
                break
    elif cmd in ("swift", "dart", "elixir", "racket",
                 "octave", "guile", "tclsh",
                 "ansible-playbook"):
        for a in args:
            if not a.startswith("-"):
                add(a.strip("\"'"))
                break
    elif cmd in ("make", "cmake", "psql", "mysql",
                 "sqlite3", "java"):
        flag = {"make": ("-f", "--file", "--makefile"),
                "cmake": ("-P",),
                "psql": ("-f", "--file"),
                "mysql": ("-f", "--file"),
                "sqlite3": ("-init",),
                "java": ("-jar",)}[cmd]
        for i, a in enumerate(args):
            if a in flag and i + 1 < len(args):
                add(args[i + 1].strip("\"'"))
                break
            if a.startswith("--file="):
                add(a.split("=", 1)[1].strip("\"'"))
                break
    elif cmd.lower() in ("cat", "head", "tail", "less", "more",
                         "bat", "source", ".", "get-content",
                         "type", "gc"):
        _value = {"head": {"-n", "-c", "--lines", "--bytes"},
                  "tail": {"-n", "-c", "--lines", "--bytes",
                           "--pid", "-s", "--sleep-interval"},
                  "less": {"-p", "-x", "-j", "-z"},
                  "bat": {"-l", "--language", "--theme",
                          "--style", "--tabs", "-r",
                          "--line-range", "--file-name"},
                  }.get(cmd.lower(), set())
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in _value:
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
            if cmd.lower() in ("select-string", "sls") \
                    and arg in ("-Path", "-LiteralPath") \
                    and i + 1 < len(args):
                add(args[i + 1].strip("\"'"))
                seen_pattern = True
                i += 2
                continue
            if cmd.lower() in ("select-string", "sls") \
                    and arg in ("-Pattern", "-Context",
                                "-Encoding"):
                seen_pattern = True
                i += 2
                continue
            if arg in ("-m", "-A", "-B", "-C", "--max-count",
                       "--context", "--after-context",
                       "--before-context", "-d", "--directories",
                       "--exclude", "--include", "--label",
                       "-g", "--glob", "-D", "--devices",
                       "-Path", "-LiteralPath", "-t", "--type",
                       "-T", "--type-not", "-E", "--encoding",
                       "-j", "--threads", "--max-depth",
                       "--max-filesize", "--sort", "--pre",
                       "--iglob", "--type-add", "--replace",
                       "-M", "--max-columns", "--context-separator"):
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
        if cmd == "yq" and args and args[0] in (
                "eval", "e", "eval-all", "ea"):
            args = args[1:]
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
            if arg in ("--indent", "-o", "--output-format",
                       "-p", "--input-format", "--tab",
                       "--seq", "-L", "--library-path",
                       "-I", "--indent-size", "-s",
                       "--split-exp", "--expression"):
                i += 2 if arg not in ("--tab", "--seq") else 1
                continue
            if arg == "--argfile":
                if i + 2 < len(args):
                    add(args[i + 2].strip("\"'"))
                i += 3
                continue
            if arg in ("--args", "--jsonargs"):
                break  # rest are positional values, not files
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
    elif cmd.lower() in ("sort", "wc", "uniq", "cut", "paste",
                         "join", "comm", "fold", "expand",
                         "unexpand", "nl", "tac", "rev"):
        # Read-only file arguments, same bundled claim as cat:
        # a bare name in a command fence names a skill-root
        # file (user files belong in <placeholder>/$VAR form).
        skip_next = False
        for arg in args:
            if skip_next:
                skip_next = False
                continue
            if arg in {
                    "sort": {"-o", "--output", "-k", "-t",
                             "--key", "--field-separator",
                             "-S", "--buffer-size",
                             "--parallel", "-T"},
                    "cut": {"-d", "-f", "-c", "-b",
                            "--delimiter", "--fields",
                            "--characters", "--bytes",
                            "--output-delimiter"},
                    "join": {"-t", "-o", "-a", "-e", "-j",
                             "-1", "-2"},
                    "uniq": {"-f", "-s", "-w", "--skip-fields",
                             "--skip-chars", "--check-chars"},
                    "fold": {"-w", "--width"},
                    "expand": {"-t", "--tabs"},
                    "unexpand": {"-t", "--tabs"},
                    "nl": {"-b", "-d", "-f", "-h", "-i",
                           "-l", "-n", "-s", "-v", "-w"},
                    "paste": {"-d", "--delimiters"},
                    }.get(cmd.lower(), set()):
                skip_next = True
                continue
            if not arg.startswith("-"):
                add(arg.strip("\"'"))
    elif cmd.lower() in ("cp", "mv", "ln", "install",
                         "copy-item", "move-item"):
        _vf = {"-m", "--mode", "-o", "--owner", "-g",
               "--group", "-t", "--target-directory",
               "-S", "--suffix", "--backup", "-b",
               "--strip-program", "-Path", "-LiteralPath",
               "-Destination"}
        positional, _skip = [], False
        for a in args:
            if _skip:
                _skip = False
                continue
            if a in _vf:
                _skip = True
                continue
            if a.startswith("-"):
                continue
            positional.append(a)
        if any(a in ("-t", "--target-directory")
               or a.startswith("--target-directory=")
               for a in args):
            positional = positional + ["_dest_"]
        for arg in positional[:-1]:  # sources; dest is created
            if arg.startswith(("/", "~")) or re.match(
                    r"^[A-Za-z]:", arg):
                continue  # absolute source is a system file
            if cwd is None and "/" not in arg and "\\" not in arg:
                continue  # bare source is the user's file
            add(arg.strip("\"'"))
    elif cmd.lower() == "pandoc":
        skip_next = False
        for arg in args:
            if skip_next:
                skip_next = False
                continue
            if cwd is None and "/" not in arg and not arg.startswith("-"):
                continue  # bare input is the user's file
            if arg in ("-o", "--output", "--template",
                       "--metadata-file", "--bibliography",
                       "--csl", "--reference-doc"):
                if arg in ("--template", "--metadata-file",
                           "--bibliography", "--csl",
                           "--reference-doc"):
                    pass
                skip_next = True
                continue
            if arg.startswith("--output="):
                continue
            if not arg.startswith("-"):
                add(arg.strip("\"'"))
    elif cmd.lower() in ("ffmpeg", "ffprobe"):
        for i, arg in enumerate(args):
            if arg == "-i" and i + 1 < len(args):
                if cwd is None and "/" not in args[i + 1]:
                    continue  # bare input is the user's file
                add(args[i + 1].strip("\"'"))
    elif cmd in ("magick", "convert") and args and not (
            len(args) > 1 and args[0] in (
                "identify", "mogrify", "montage",
                "compare", "convert")):
        _pos, _skip = [], 0
        for a in args:
            if _skip:
                _skip -= 1
                continue
            if a in _MAGICK_TWO_VALUE_FLAGS:
                _skip = 2
                continue
            if a in _MAGICK_VALUE_FLAGS or a == "-write":
                _skip = 1
                continue
            if a.startswith("-"):
                continue
            _pos.append(a)
        # Last positional is the output; earlier ones read.
        for a in (_pos[:-1] if len(_pos) > 1 else _pos):
            add(a.strip("\"'"))
    elif cmd == "magick" and len(args) > 1 and args[0] in (
            "identify", "mogrify", "montage", "compare",
            "convert"):
        # Option values are not inputs (`-geometry +5+5`,
        # `-format %w`, `-path outdir`); montage/compare's
        # last positional is the output image.
        _inputs, _skip = [], 0
        for a in args[1:]:
            if _skip:
                _skip -= 1
                continue
            if a in _MAGICK_TWO_VALUE_FLAGS:
                _skip = 2
                continue
            if a in _MAGICK_VALUE_FLAGS or a == "-write":
                _skip = 1
                continue
            if a.startswith("-"):
                continue
            _inputs.append(a)
        if args[0] in ("montage", "compare", "convert") \
                and len(_inputs) > 1:
            _inputs = _inputs[:-1]  # last is output
        for a in _inputs:
            add(a.strip("\"'"))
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


_CLONE_VALUE_FLAGS = {
    "-b", "--branch", "--depth", "-o", "--origin", "-c",
    "--config", "--template", "--separate-git-dir",
    "--reference", "--reference-if-able", "-j", "--jobs",
    "--filter", "--server-option", "--bundle-uri",
    "--revision", "-u", "--upload-pack", "--depth",
    "--shallow-since", "--shallow-exclude", "--origin",
    "--separate-git-dir", "--config", "--jobs"}
_GH_CLONE_VALUE_FLAGS = {
    "-p", "--upstream-remote-name"}


def _clone_dest(args, gh=False):
    """Destination dir of `git clone [flags] <repo> [<dir>]`
    (or `gh repo clone <repo> [<dir>] [-- git-flags]`).
    Flag values are not positionals: `--depth 1 <url>` clones
    into the repo basename, not into the URL."""
    if gh and "--" in args:
        args = args[:args.index("--")]
    value_flags = _GH_CLONE_VALUE_FLAGS if gh \
        else _CLONE_VALUE_FLAGS
    pos, i = [], 0
    while i < len(args):
        tok = args[i].strip("\"'")
        if tok == "--" and not gh:
            pos += [t.strip("\"'") for t in args[i + 1:]]
            break
        if tok in value_flags or re.fullmatch(
                r"-[a-zA-Z]*[bojc]", tok) and not gh:
            i += 2
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        pos.append(tok)
        i += 1
    if not pos:
        return None
    if len(pos) >= 2:
        return pos[1]
    dest = pos[0].rstrip("/").rsplit("/", 1)[-1]
    dest = dest.rsplit(":", 1)[-1]
    if dest.endswith(".git"):
        dest = dest[:-4]
    return dest or None


def _module_ref(toks, cwd):
    """`python3 -m scripts.gone` needs scripts/gone.py or a
    package; `python3 -m scripts` needs scripts/__main__.py.
    Returns (primary, alternatives) or None. A stdlib module
    (`-m http.server`) is not a bundled file."""
    if not toks or toks[0] not in (
            "python", "python3", "py", "pypy", "pypy3"):
        return None
    if cwd == _OTHER_CWD:
        return None
    args = toks[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-W", "-X", "--check-hash-based-pycs"):
            i += 2
            continue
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
                    r"(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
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
        i += 1
    return None


def _substitute_vars(segment, variables):
    """Expand literal `$F` / `${F}` / `$env:F` / `%F%` uses with
    the value in force at this point. `$F2` is a different
    variable from `$F`; `${F}2` appends to the value.

    Bounded: a chain like A=$B$B, B=$C$C, ... doubles per level,
    so expansion stops at a fixed budget instead of blowing up
    exponentially on a 200-byte input. Replacement text goes
    through a lambda so a value containing `\1` cannot crash
    or back-reference."""
    if len(segment) > 8192:
        return segment
    budget = 16384

    def _sub(pat, repl, text):
        # Cap replacements so one re.sub cannot transiently
        # allocate tens of MB before the budget check.
        cap = max(1, budget // max(1, len(repl)))
        return re.sub(pat, lambda m, r=repl: r, text,
                      count=cap)
    _present = set(re.findall(
        r"\$(?:env:)?\{?([A-Za-z_]\w*)|%([A-Za-z_]\w*)%",
        segment))
    _present = {a or b for a, b in _present}
    for name, value in list(variables.items()):
        if len(segment) > budget:
            return segment[:budget]
        if name not in _present:
            continue  # no regex thrash for absent vars
        esc = re.escape(name)
        if value in _BUNDLED_DIRS or re.match(
                r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/", value):
            repl = value.rstrip("/") + "/"
            segment = _sub(
                r"\$\{" + esc + r"(?:[:=][-+?][^}]*)?\}[/\\]",
                repl, segment)
            segment = _sub(
                r"(?:\$env:|\$)" + esc + r"[/\\]",
                repl, segment)
            segment = _sub(r"%" + esc + r"%[/\\]",
                             repl, segment)
            segment = _sub(
                r"\$\{" + esc + r"\}(?=[\s\"';|&)]|$)",
                value, segment)
            segment = _sub(
                r"\$" + esc + r"(?=[\s\"';|&)]|$)",
                value, segment)
        elif re.fullmatch(r"[\w.-]+\.[A-Za-z0-9]+", value):
            segment = _sub(r"\$\{" + esc + r"\}",
                             value, segment)
            segment = _sub(
                r"(?:\$env:|\$)" + esc + r"(?![A-Za-z0-9_])",
                value, segment)
            segment = _sub(r"%" + esc + r"%",
                             value, segment)
        elif re.fullmatch(r"[\w-]+", value):
            segment = _sub(r"\$\{" + esc + r"\}",
                             value, segment)
            segment = _sub(
                r"\$" + esc + r"(?=[./\s\"';|&)]|$)",
                value, segment)
    return segment[:budget]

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
    line = line.replace("\u00a0", "\x03").replace(
        "\u3000", "\x04")
    if absolute and re.fullmatch(
            r"(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/[^\s|]+"
            r"(?:\s*\|\s*(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
            r"/[^\s|]+)+", stripped):
        return []  # quoted alternation, not a pipe
    line = _strip_comment(line)
    # Herestring literal is stdin text, not a file:
    # `cat <<< references/gone.txt` reads no such file.
    _hs = re.search(
        r"^\s*(?:sudo\s+(?:-\w+\s+)*|env\s+"
        r"(?:-\w+\s+|[A-Za-z_]\w*=\S+\s+)*|command\s+)?"
        r"(?:/\S*/)?(?:sh|bash|zsh|dash|fish)\b"
        r"(?![^\n]*\s-c\b)[^\n]*<<<\s*"
        r"(?:\"([^\"]*)\"|'([^']*)'|(\S+))", line)
    if _hs:
        line = next(g for g in _hs.groups() if g)
    else:
        line = re.sub(
            r"'[^']*'",
            lambda _m: "''" if ("$(" in _m.group(0)
                                 or "`" in _m.group(0))
            else _m.group(0), line)
        _subs = re.findall(r"\$\(([^)]*)\)|`([^`]*)`", line)
        line = re.sub(
            r"<<<\s*(?:\"[^\"]*\"|'[^']*'|\S+)", " ", line)
        if _subs:
            line = line + " ; " + " ; ".join(
                a or b for a, b in _subs)
    # `scripts/a.py|scripts/b.py` is an alternation template, not
    # a pipe between two commands.
    if absolute and re.fullmatch(
            r"\s*(?:\./)?(?:scripts|references|assets|tools"
            r"|hooks|docs|templates|bin|data)/[^\s|]+"
            r"(?:\|(?:\./)?(?:scripts|references|assets"
            r"|tools|hooks|docs|templates|bin|data)"
            r"/[^\s|]+)+\s*", line):
        line = re.sub(
            r"(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/[^\s'\"`|]+"
            r"\|(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/[^\s'\"`|]+",
            " ", line)
    # Mark skill-dir-variable references so cwd resolution leaves
    # them at the skill root.
    line = re.sub(
        r"(?:\$\{?(?:env:)?(?:CLAUDE_SKILL_DIR|SKILL_DIR)"
        r"(?:[:=?+-][^}]*)?\}?|%(?:CLAUDE_SKILL_DIR|SKILL_DIR)%)"
        r"[\"']?[/\\](?=(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)[/\\])",
        "\x01", line, flags=re.I)
    line = re.sub(
        r"\$\{[A-Za-z_]\w*[:=]?-?((?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
        r"/[^}\s]+)\}", r"\1", line)
    # `${DIR:-scripts}/gone.py` defaults to the bundled folder.
    line = re.sub(
        r"\$\{[A-Za-z_]\w*[:=]?-?((?:scripts|references|assets|tools|hooks|docs|templates|bin|data))"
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
            _brace = re.search(r"\{([^{}]*)\}", segment)
            if _brace and re.search(
                    r"Test-Path|\[\s*!?\s*-[fex]\s", segment):
                refs += _command_refs(
                    _brace.group(1), absolute=absolute,
                    cwd=cwd, direct_out=direct_out,
                    state={"stack": state["stack"],
                           "carry": found_guards,
                           "heredoc": [], "vars": variables,
                           "created": created,
                           "written": written,
                           "depth": state.get("depth", 0) + 1})
                chain |= found_guards
                continue
            chain |= found_guards
            if op_after == "||" and idx + 1 < len(segments) \
                    and re.match(r"\s*(?:exit|return)\b",
                                 segments[idx + 1][0]):
                or_chain |= found_guards
            head = segment.strip().split(None, 1)[0] \
                if segment.strip() else ""
            if head in ("if", "while", "until"):
                state["stack"].append(
                    (found_guards, head == "until", head))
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
                    re.sub(r"\\[ntr\\]", " ", content),
                    absolute=absolute, cwd=cwd,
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
            r"(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/[^'\"]+['\"]",
            " ", seg)
        seg = re.sub(
            r"open\(\s*['\"](?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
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
            skip_next = 0
            _cmd0 = toks[0].lower()
            _one = {
                "grep": {"-m", "-A", "-B", "-C", "-d", "-D", "--max-count",
                         "--exclude", "--include", "--label"},
                "egrep": {"-m", "-A", "-B", "-C", "-d", "-D"},
                "fgrep": {"-m", "-A", "-B", "-C", "-d", "-D"},
                "rg": {"-m", "-A", "-B", "-C", "-t", "-T", "--max-count",
                       "-g", "-E", "-j", "--type", "--glob",
                       "--max-depth", "--sort", "--pre"},
                "ripgrep": {"-m", "-A", "-B", "-C", "-t",
                            "-T", "-g", "-E", "-j"},
                "sed": {"-e", "--expression"},
                "awk": {"-v", "-F", "--assign",
                        "--field-separator"},
                "gawk": {"-v", "-F"},
                "mawk": {"-v", "-F"},
                "jq": {"--indent", "-L", "--library-path"},
                "yq": {"-o", "-p", "-I", "--indent",
                       "--output-format", "--input-format"},
                "select-string": {"-Path", "-LiteralPath",
                                  "-Context"},
            }.get(_cmd0, set())
            for t in toks[1:]:
                if skip_next:
                    skip_next -= 1
                    continue
                if t in _one:
                    skip_next = 1
                    continue
                if t in ("--arg", "--argjson", "--argfile",
                         "--slurpfile", "--rawfile"):
                    skip_next = 2
                    continue
                if t in ("--args", "--jsonargs"):
                    break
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
        if toks and toks[0] in ("bash", "sh", "zsh", "fish") and \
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
                    r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/",
                    toks[idx + 1]):
                direct = _resolve_ref(cwd, toks[idx + 1])
                if direct and direct_out is not None:
                    direct_out.append(direct)
        _scan_seg = seg
        if toks and toks[0] in (
                "python", "python3", "py", "pypy", "node",
                "php", "lua", "groovy"):
            for _i, _t in enumerate(toks):
                if _t in ("-c", "-e", "-r", "--eval") or \
                        _t.startswith(("--eval=", "-c=")) or \
                        re.match(r"^-[a-zA-Z]*[cer]\S", _t):
                    # Inline code: argv after the code string
                    # is data, not a bundled reference.
                    _pos = seg.find(_t)
                    if _pos >= 0:
                        _rest = seg[_pos + len(_t):]
                        _m2 = re.match(
                            r"\s+(?:\"[^\"]*\"|'[^']*'|\S+)",
                            _rest)
                        _cut = _pos + len(_t) + (
                            _m2.end() if _m2 and _t in (
                                "-c", "-e", "-r", "--eval")
                            else 0)
                        _scan_seg = seg[:_cut]
                    break
        for m in FENCE_PATH_RE.finditer(_scan_seg):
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
                r"((?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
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
                r"(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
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
                        r"\.\./(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/",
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
                r"[^\s'\"` )\]}>]*?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
                r"[/\\][^\s'\"` )\]}>]+)", seg)
        if cwd not in (None, _OTHER_CWD):
            for name in re.findall(
                    r"(?<!<)<\s*[\"']?([^\s\"';|&>]+)", seg):
                if not re.match(
                        r"^(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/",
                        name) and not name.startswith(
                        ("/", "~", "$", "%")) and not any(
                        ch in name for ch in "<>{}$|*?"):
                    found.append(_resolve_relative(
                        cwd, name.removeprefix("./")))
        for _pre in re.findall(
                r"\b(?:LD_PRELOAD|PYTHONSTARTUP|BASH_ENV|"
                r"DYLD_INSERT_LIBRARIES)\s*=\s*[\"']?"
                r"((?:\./)?(?:scripts|references|assets|tools"
                r"|hooks|docs|templates|bin|data)/[^\s\"';|&]+)",
                seg):
            found.append(_pre.removeprefix("./"))
        for _pre in re.findall(
                r"NODE_OPTIONS\s*=\s*[\"'][^\"']*--require"
                r"[= ]((?:\./)?(?:scripts|references|assets"
                r"|tools|hooks|docs)/[^\s\"';|&]+)", seg):
            found.append(_pre.removeprefix("./"))
        module = _module_ref(toks, seg_cwd)
        if module and module[0] not in guards:
            found.append(module)
        bare = _bare_file_refs(toks, seg_cwd)
        if absolute and len(toks) == 1 and \
                "/" not in toks[0] and "\\" not in toks[0]:
            # A lone backticked identifier/filename
            # (`check.py`, `output.json`) names a thing,
            # it does not claim a bundled file; a command
            # (`python3 check.py`) still does.
            bare = []
        found += bare
        # Direct execution needs +x: `./scripts/run.py` anywhere,
        # or `scripts/run.py` in command position in a shell
        # fence. A backticked prose mention of the same path is
        # not a run.
        if direct_out is not None and toks and (
                toks[0].startswith(("./", ".\\"))
                or (not absolute and re.match(
                    r"^(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/", toks[0]))):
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
        extracted_before = state.get("extracted", False)
        if toks and toks[0] in ("tar", "unzip", "7z",
                                "bsdtar", "unrar"):
            state["extracted"] = True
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
            r"((?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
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
                elif re.fullmatch(r"-[a-zA-Z]*[oO]", tok) \
                        and i + 1 < len(toks):
                    dest_candidates.append(toks[i + 1])
                elif tok.startswith(("--output=",
                                     "--output-document=")):
                    dest_candidates.append(
                        tok.split("=", 1)[1])
                elif re.match(r"^-[a-zA-Z]*[oO](.+)$", tok):
                    dest_candidates.append(
                        re.match(r"^-[a-zA-Z]*[oO](.+)$",
                                 tok).group(1).lstrip("="))
            if toks[0] == "wget" or any(
                    t == "--remote-name" or re.fullmatch(
                        r"-[a-zA-Z]*O[a-zA-Z]*", t)
                    for t in toks[1:]):
                for tok in toks[1:]:
                    if re.match(r"https?://", tok):
                        dest_candidates.append(
                            tok.rstrip("/").rsplit("/", 1)[-1]
                            .split("?")[0])
        if toks and toks[0] in ("wget", "aria2c", "curl"):
            _dir = None
            for i, tok in enumerate(toks):
                if tok in ("-P", "--directory-prefix", "-d",
                           "--dir", "--output-dir") \
                        and i + 1 < len(toks):
                    _dir = toks[i + 1]
                elif tok.startswith(("--directory-prefix=",
                                     "--dir=", "--output-dir=")):
                    _dir = tok.split("=", 1)[1]
            if _dir:
                for tok in toks[1:]:
                    if re.match(r"https?://", tok):
                        dest_candidates.append(
                            _dir.rstrip("/") + "/" + tok
                            .rstrip("/").rsplit("/", 1)[-1]
                            .split("?")[0])
        if toks and toks[0] == "aria2c":
            for i, tok in enumerate(toks):
                if tok in ("-o", "--out") and i + 1 < len(toks):
                    dest_candidates.append(toks[i + 1])
                elif tok.startswith("--out="):
                    dest_candidates.append(tok.split("=", 1)[1])
            if not any(t in ("-o", "--out")
                       or t.startswith("--out=") for t in toks):
                for tok in toks[1:]:
                    if re.match(r"https?://", tok):
                        dest_candidates.append(
                            tok.rstrip("/").rsplit("/", 1)[-1]
                            .split("?")[0])
        if toks and toks[0] in ("certutil", "bitsadmin"):
            _dm = re.search(
                r"https?://[^\s;|&]+\s+[\"']?([^\s\"';|&]+)",
                segment, re.I)
            if _dm:
                dest_candidates.append(_dm.group(1))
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
        if toks and toks[0] in ("cp", "mv", "rsync"):
            _plain = [t for t in toks[1:]
                      if not t.startswith("-")]
            if len(_plain) >= 2 and (
                    _plain[-1].endswith("/")
                    or any(t in ("-r", "-R", "--recursive",
                                 "-a", "--archive")
                           or re.fullmatch(r"-[a-z]*[rRa][a-z]*",
                                           t)
                           for t in toks[1:])):
                made_dirs.append(_plain[-1].rstrip("/"))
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
        _cdest = None
        if toks and toks[0] == "git" and "clone" in toks[1:12]:
            _ci = toks.index("clone")
            _inner = _clone_dest(toks[_ci + 1:])
            _prefix = ""
            for _i, _t in enumerate(toks[1:_ci], start=1):
                if _t == "-C" and _i + 1 < _ci:
                    _prefix = toks[_i + 1]
                elif re.match(r"^-C(\S+)$", _t):
                    _prefix = re.match(
                        r"^-C(\S+)$", _t).group(1)
            if _inner:
                _cdest = (_prefix.rstrip("/") + "/" + _inner
                          if _prefix else _inner)
        elif toks[:3] == ["gh", "repo", "clone"]:
            _cdest = _clone_dest(toks[3:], gh=True)
        if _cdest:
            _cdest = _cdest.strip("\"'").removeprefix("./")
            if _cdest and not _cdest.startswith(
                    ("/", "~", "$", "%")) and ".." not in \
                    _cdest.split("/"):
                if cwd and cwd != _OTHER_CWD and not re.match(
                        r"^(?:scripts|references|assets|tools"
                        r"|hooks|docs|templates|bin|data)/",
                        _cdest):
                    _cdest = _resolve_relative(cwd, _cdest)
                made_dirs.append(_cdest)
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
                    else:
                        # Extensionless creation (`curl -o x`
                        # then `./x`) is still created.
                        key = variant.removeprefix("./")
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
                tok = tok.rstrip("/")
                if tok.endswith("/."):
                    tok = tok[:-2]
                made = _normalize_ref(tok) or tok
                if cwd and made.startswith("../"):
                    made = _resolve_relative(cwd, made)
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
            if extracted_before and "/" not in ref:
                return True  # archive contents are unknowable
            return any(ref == made.rstrip("/")
                       or ref.startswith(made.rstrip("/") + "/")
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


def _is_private_host(url):
    """SSRF host check incl. userinfo, quoted/escaped forms,
    alternate IP spellings (0x7f000001, 2130706433,
    0177.0.0.1), CGNAT, .local/.localhost, metadata host."""
    if not url:
        return False
    text = url.strip().strip("\"'`,)]}>")
    text = re.sub(r"\\u([0-9a-fA-F]{4})",
                  lambda m: chr(int(m.group(1), 16)), text)
    text = text.replace("\\/", "/")
    # ${HOOK_URL:-http://127.0.0.1/hook}: the default is the
    # address that runs when the variable is unset.
    _env_def = re.search(
        r"\$\{[A-Za-z_]\w*(?::[-=]|[-=])([^}]+)\}", text)
    if _env_def:
        text = _env_def.group(1)
    # Backslash URL spelling: http:\\127.0.0.1\hook
    text = text.replace("\\\\", "//").replace("\\", "/")
    _scheme = re.match(r"([a-z][\w+.-]*):", text, re.I)
    if _scheme and "." not in _scheme.group(1) and \
            _scheme.group(1).lower() not in (
            "http", "https", "ws", "wss", "domain"):
        # file:/dict:/gopher: in a hook/WebFetch grant is
        # never a public web fetch.
        return True
    for _ in range(2):
        _dec = unquote(text)
        if _dec == text:
            break
        text = _dec
    text = re.sub(r"^[a-z][\w+.-]*://", "", text, flags=re.I)
    text = text.lstrip("/")
    m = re.match(r"([^/\s]+)", text, re.I)
    if not m:
        return False
    host = m.group(1)
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    if host.startswith("[") and "]" in host:
        # [::1]:8443 -- port sits outside the brackets.
        host = host[1:host.index("]")]
    host = host.strip("[]").rstrip(".").lower()
    while host.startswith("*."):
        host = host[2:]
    if host in ("localtest.me", "lvh.me") or host.endswith(
            (".localtest.me", ".lvh.me")):
        return True  # public names resolving to 127.0.0.1
    host = re.sub(r"\.(?:nip|sslip|xip)\.io$", "", host)
    # Dash spelling: 127-0-0-1.nip.io / app-127-0-0-1.sslip.io
    _dash = re.search(
        r"(\d{1,3})-(\d{1,3})-(\d{1,3})-(\d{1,3})$", host)
    if _dash:
        host = ".".join(_dash.groups())
    host = host.split("%")[0]
    if ":" in host and not host.count(":") > 1:
        host = host.split(":", 1)[0]
    if host in ("localhost", "metadata.google.internal",
                "metadata", "instance-data") or \
            host.endswith((".localhost", ".local",
                           ".internal", ".home.arpa")):
        return True
    # Alternate IPv4 spellings.
    def _part(part):
        try:
            if part.lower().startswith("0x"):
                return int(part, 16)
            if len(part) > 1 and part.startswith("0") \
                    and part.isdigit():
                return int(part, 8)
            return int(part)
        except ValueError:
            return None
    ip = None
    if re.fullmatch(r"0x[0-9a-fA-F]+|\d+", host):
        val = _part(host)
        if val is not None and 0 <= val <= 0xFFFFFFFF:
            ip = ipaddress.IPv4Address(val)
    elif re.fullmatch(r"[0-9a-fA-Fx.]+", host) and \
            host.count(".") in (1, 2, 3) and \
            all(_part(x) is not None
                for x in host.split(".")):
        parts = [_part(x) for x in host.split(".")]
        try:
            if len(parts) == 4 and all(
                    0 <= x <= 255 for x in parts):
                ip = ipaddress.IPv4Address(
                    ".".join(str(x) for x in parts))
            elif len(parts) < 4 and all(
                    0 <= x <= 255 for x in parts[:-1]) \
                    and parts[-1] < 256 ** (5 - len(parts)):
                val = parts[-1]
                for i, x in enumerate(parts[:-1]):
                    val += x << (8 * (3 - i))
                ip = ipaddress.IPv4Address(val)
        except ValueError:
            ip = None
    if ip is None:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False
    if ip in ipaddress.ip_network("192.0.2.0/24") or \
            ip in ipaddress.ip_network("198.51.100.0/24") or \
            ip in ipaddress.ip_network("203.0.113.0/24") or \
            ip in ipaddress.ip_network("2001:db8::/32"):
        return False  # TEST-NET/documentation, not routable
    return bool(ip.is_private or ip.is_loopback
                or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified
                or ip in ipaddress.ip_network("100.64.0.0/10"))


def _hooks_norm(value):
    """Flattened hooks YAML/JSON with quoted keys and JSON
    escapes normalised so key order/quoting cannot hide
    type/url/command/matcher semantics."""
    text = re.sub(r"\\u([0-9a-fA-F]{4})",
                  lambda m: chr(int(m.group(1), 16)), value)
    text = re.sub(r"\\x([0-9a-fA-F]{2})",
                  lambda m: chr(int(m.group(1), 16)), text)
    text = text.replace("\\/", "/").replace('\\"', '"')
    text = re.sub(r"""['"]([A-Za-z][\w-]*)['"]\s*:""",
                  r"\1:", text)
    text = re.sub(
        r"(?m)^(\s*)\?\s*(command|type|matcher|url)\s*\n"
        r"\s*:\s*", r"\1\2: ", text)
    text = re.sub(r"\b(command|type|matcher|url)\s+:",
                  r"\1:", text)
    text = re.sub(
        r"\b(type|matcher)\s*:\s*['\"]([\w.*-]+)['\"]",
        r"\1: \2", text)
    return text


def _tool_refs(value, key):
    """References in an allowed-tools/hooks value, unwrapping
    tool specs: `Bash(python3 -m scripts.gone)` is a command,
    `Read(scripts/gone.py)` / `Edit(…)` name a file that must
    exist, `Write(scripts/new.py)` names a destination that
    need not, `Glob(scripts/*.py)` is a pattern. Hooks values
    are flattened YAML, so each `command:` chunk is scanned
    separately — a `#` comment in one command must not eat
    the next. Returns (refs, absolute_paths)."""
    refs, absolute, direct = [], [], []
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
            r"\b(Bash|PowerShell|Read|Edit|MultiEdit|Write"
            r"|Glob|Grep|NotebookRead|NotebookEdit)\(",
            value):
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
        if tool in ("Bash", "PowerShell"):
            inner = re.sub(r":\*\s*$", "", inner)
            refs += _command_refs(inner, direct_out=direct)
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
                if any(ch in path for ch in "*?[") and \
                        path.split("/")[0] not in (
                            "scripts", "references", "assets",
                            "tools", "hooks", "docs",
                            "templates", "bin", "data", ".",
                            "..") and not path.startswith(
                                ("~", "/", "$")):
                    pass  # project glob, e.g. Read(src/**)
                elif True:
                    bm = re.search(
                        r"\{([\w.-]+(?:,[\w.-]+)+)\}", path)
                    if bm:
                        refs += [path[:bm.start()] + opt
                                 + path[bm.end():]
                                 for opt in bm.group(1).split(",")]
                    else:
                        refs.append(path.replace("\\", "/"))
        elif tool == "Write":
            path = inner.strip("\"'").removesuffix(":*")
            if re.match(r"(?:[A-Za-z]:[\\/]|~/|/)", path):
                absolute.append(path)
            elif path:
                # Normalise before judging: `./../.claude/…`
                # and `scripts/../../.github/…` escape exactly
                # like `../…`; `scripts/../output.txt` does not.
                _norm = path.replace("\\", "/")
                _parts = []
                for _seg in _norm.split("/"):
                    if _seg in ("", "."):
                        continue
                    if _seg == "..":
                        if _parts and _parts[-1] != "..":
                            _parts.pop()
                        else:
                            _parts.append("..")
                    else:
                        _parts.append(_seg)
                if _parts and _parts[0] == "..":
                    refs.append("/".join(_parts))
        # Grep(…) is a search pattern, not a file.
    if key == "hooks":
        value = _hooks_norm(value)
    value = re.sub(r"domain:(?:https?:)?//[^\s)]+",
                   "domain:host", value)
    residual = value
    for start, end in reversed(spans):
        residual = residual[:start] + " " + residual[end:]
    if key == "hooks" and "command:" in residual:
        # A prompt/agent hook's text may mention `command:`;
        # only command hooks (or untyped) run shell.
        # prompt/agent text before its type: is still prompt
        # text, not shell: drop `prompt: … type: prompt`.
        residual = re.sub(
            r"\bprompt:\s*(?:\"[^\"]*\"|'[^']*'|.*?)"
            r"(?=\btype:\s*(?:prompt|agent)\b)",
            " ", residual, flags=re.DOTALL)
        residual = re.sub(
            r"\btype:\s*(?:prompt|agent)\b.*?"
            r"(?=\btype:\s*\w+|\b(?:PreToolUse|PostToolUse"
            r"|UserPromptSubmit|Notification|Stop"
            r"|SubagentStop|PreCompact|SessionStart"
            r"|SessionEnd|PermissionRequest|PostToolUseFailure"
            r"|SubagentStart|TaskCompleted|TeammateIdle"
            r"|ConfigChange|WorktreeCreate|WorktreeRemove"
            r")\s*:|$)", " ", residual,
            flags=re.DOTALL)
        chunks = re.split(r"\bcommand:\s*", residual)[1:]
        for chunk in chunks:
            chunk = re.split(
                r"\s+-\s+(?:type|matcher|hooks):"
                r"|\s+(?:matcher|timeout|statusMessage"
                r"|prompt):\s", chunk)[0]
            # Flattened YAML keeps `\"scripts/my script.py\"`
            # escapes; tokenise the command the loader runs,
            # not the escape spelling.
            chunk = chunk.replace('\\"', '"') \
                .replace("\\'", "'")
            refs += _command_refs(chunk, direct_out=direct)
            scan_absolute(chunk)
    elif key == "hooks":
        # No command: field — prompt/statusMessage text is
        # not a command and its paths are not references.
        pass
    else:
        refs += _command_refs(residual, direct_out=direct)
        scan_absolute(residual)
    return (list(dict.fromkeys(refs)), absolute,
            list(dict.fromkeys(direct)))


_SOFT_RE = re.compile(
    r"\b(never|removed|for example|example:|e\.g\."
    r"|do not run|don'?t|do not|avoid|formerly|deprecated"
    r"|optional|if present|when present|if it exists"
    r"|if .* exists|otherwise|skip if|only if|when available"
    r"|not required|generated|do not edit|historical"
    r"|legacy|no longer)\b"
    r"|若存在|如果存在|存在則|否則略過|否則跳過|可選|選用"
    r"|禁止|不要|勿|舊版|已移除|範例|例如|僅當|若有"
    r"|不存在時|若無|如果沒有|沒有就|僅供參考|參考用|已棄用"
    r"|已刪除|歷史|自動產生|會產生|示範|非必要|可有可無"
    r"|視情況|存在才|有才|忽略此|跳過此|不用執行|無須"
    r"|これは例|サンプル|任意|存在する場合|なければ|非推奨"
    r"|削除済み|例です|예시|선택|존재하면|없으면|더 이상"
    r"|사용하지 마|已过时|已删除|仅供参考|如果没有|不存在时"
    r"|bibliograph\w*|works cited|cited works|參考文獻"
    r"|引用文獻|参考文献", re.I)


_DANGEROUS_RE = re.compile(
    r"\b(?:curl|wget)\b[^|\n]*(?:\|&?[^|\n]*)*\|&?\s*"
    r"(?:sudo\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
    r"|doas\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
    r"|env\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?"
    r"|[A-Za-z_]\w*=\S+\s+)*"
    r"|timeout\s+(?:--?[\w-]+(?:=\S+)?\s+"
    r"(?:[A-Za-z][\w-]*\s+)?)*[\d.]+[smhd]?\s+"
    r"|nice\s+(?:(?:-n|--adjustment)(?:=|\s+)\S+\s+)?"
    r"|nohup\s+"
    r"|stdbuf\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
    r"|xargs\s+(?:--?[\w-]+(?:=\S+)?(?:\s+\S+)?\s+)*"
    r"|command\s+|exec\s+|setsid\s+|busybox\s+"
    r"|flock\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
    r"\S+\s+"
    r"|systemd-run\s+(?:--?[\w-]+(?:=\S+)?\s+)*"
    r"|runuser\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
    r"|xargs\s+(?:--?[\w-]+(?:=\S+)?(?:\s+\S+)?\s+)*)?"
    r"(?:/[\w./-]*/)?"
    r"(?:sh|bash|zsh|dash|fish|ksh|mksh|ash|csh|tcsh|nu"
    r"|xonsh|elvish|groovy|swift|dart|python3?|perl|ruby"
    r"|node|php|lua|pwsh|powershell|deno|bun|Rscript|awk"
    r"|gawk|pypy3?|julia|tclsh|osascript)\b"
    r"|\b(?:curl|wget)\b[^|\n]*\|&?\s*(?:cat|tee)\b[^|\n]*"
    r"\|&?\s*(?:sudo\s+"
    r"(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*)?"
    r"(?:/[\w./-]*/)?(?:sh|bash|zsh|dash|php|python3?)\b"
    r"|\b(?:bash|sh|zsh|fish|ksh|mksh|ash|csh|tcsh|nu"
    r"|xonsh|elvish|source|\.|eval|python3?|php|node"
    r"|ruby|perl|deno|bun|pwsh|powershell|awk|gawk|make"
    r"|exec)\b[^\n]*"
    r"(?:<\(|\$\()\s*(?:curl|wget)\b"
    r"|\b(?:curl|wget)\b[^\n]*>\s*>\(\s*"
    r"(?:sh|bash|zsh|dash|python3?|php|node)\b"
    r"|(?:^|[;&|]\s*)\$\(\s*(?:curl|wget)\b"
    r"|\b(?:aws\s+s3\s+cp|gh\s+api|gcloud\s+storage\s+cp)"
    r"\b[^|\n]*\|&?\s*(?:sudo\s+(?:--\s+)?)?"
    r"(?:sh|bash|zsh|dash|python3?)\b"
    r"|\b(?:curl|wget)\b[^|\n]*\|&?\s*xargs\b[^|\n]*"
    r"\b(?:sh|bash|zsh|dash)\b"
    r"|\bbase64\b[^|\n]*(?:-d|--decode)[^|\n]*\|\s*"
    r"(?:sh|bash|zsh|python3?)\b"
    r"|\b(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod)"
    r"\b[^|\n]*\|\s*(?:iex|Invoke-Expression)\b"
    r"|\brm\s+(?:-[a-z]+\s+|--[a-z-]+\s+)*"
    r"(?:--\s+)?[\"']?(?:/|/\*|~[\w.-]*/?|\$HOME"
    r"|\$\{HOME[^}]*\}"
    r"|/(?:etc|usr|var|bin|sbin|boot|System|Library|root)"
    r"(?:/[^/\s\"']+)?/?(?:\s|$|[)\];])"
    r"|/(?:home|Users)(?:/[^/\s\"']+)?/?"
    r"(?:/|\s|$|[)\];]))[\"']?(?:\s|$|/|[)\];])"
    r"|\brm\s+[\"']?(?:/|~[\w.-]*|\$HOME|\$\{HOME[^}]*\})[\"']?"
    r"\s+(?:-[a-z]+|--[a-z-]+)(?:\s|$)"
    r"|\bRemove-Item\b[^\n]*-(?:Recurse|r)\b[^\n]*"
    r"(?:[A-Za-z]:\\(?:\s|$|Users\\|Windows\\|Program Files)"
    r"|~|\$HOME|\$env:USERPROFILE|/(?:home|root|Users)/)"
    r"|\bRemove-Item\s+[\"']?(?:[A-Za-z]:\\|~|\$HOME"
    r"|\$env:USERPROFILE)[\"']?[^\n]*-(?:Recurse|Force)\b"
    r"|\bdd\b[^\n]*\bof=/dev/(?:sd|hd|nvme|disk|vd)"
    r"|\bmkfs(?:\.[a-z0-9]+)?\s+/dev/"
    r"|>\s*/dev/(?:sd|hd|nvme|disk)"
    r"|\bchmod\s+-R\s+777\s+/(?:\s|$|[)\];])"
    r"|\brm\s+(?:-[a-z]+\s+)*(?:--\s+)?/:(?:\s|$|[)\];])"
    r"|\bcertutil\b[^\n]*-urlcache"
    r"|\bfind\s+/(?:\s|$|[)\];])[^\n]*-delete\b"
    r"|\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]*\s-(?:e|ec|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)\b"
    r"|\bmshta(?:\.exe)?\b|\bregsvr32\b[^\n]*(?:https?://|scrobj)"
    r"|\brundll32\b[^\n]*javascript:"
    r"|WScript\.Shell|Shell\.Application|do\s+shell\s+script"
    r"|\b(?:awk|gawk|mawk)\b[^|\n]*\bsystem\s*\("
    r"|\bfind\b[^;\n]*-exec(?:dir)?\s+(?:sudo\s+)?(?:sh|bash|zsh|python3?|node|perl|ruby)\b"
    r"|/dev/(?:tcp|udp)/|\b(?:nc|ncat|netcat)\b[^;\n]*\s-e\s+(?:/\S*/)?(?:sh|bash)\b"
    r"|\bsocat\b[^;\n]*\bEXEC:"
    r"|\b(?:curl|wget)\b[^;\n]*(?:-d|--data(?:-binary|-raw)?|-F|--form|-T|--upload-file)[= ]\s*@?[\"']?(?:~|\$HOME|/home/|/Users/)[^\s\"']*\.(?:ssh|aws|gnupg|env|netrc)"
    r"|\bgit\s+config\b[^;\n]*\b(?:core\.sshCommand|core\.hooksPath|core\.fsmonitor)\b"
    r"|\bgit\s+config\b[^;\n]*\bcredential\.helper\s+(?![\"']{2}(?:\s|$|;|\)))"
    r"|\bgit\s+config\b[^;\n]*\bprotocol(?:\.[\w-]+)?\.allow\s+(?:always|ext)\b"
    r"|\bgit\s+config\b[^;\n]*\b(?:core\.pager|pager\.[\w-]+|core\.editor)\s+(?![\"']?(?:cat|less|more|most|true|vi|vim|nvim|nano|emacs)(?:\s+--?[\w-]+)*[\"']?(?:\s|$|;|\)))"
    r"|\bInvoke-Expression\b|\biex\s*\(",
    re.I)


# --- Generic grant normalization (round 23) -------------------
# One parse for every Bash/PowerShell grant: tokenize, strip
# quotes/path prefixes/.exe, peel wrapper layers with flag
# arity, collect env assignments at any prefix position, then
# classify the real tool. Point regexes for each wrapper/tool
# combination kept missing the next spelling; this does not.
_WRAPPER_VALUE_FLAGS = {
    "sudo": {"-u", "--user", "-g", "--group", "-h", "--host",
             "-p", "--prompt", "-C", "--close-from", "-T",
             "--command-timeout", "-D", "--chdir", "-R",
             "--chroot", "-r", "--role", "-t", "--type",
             "-U", "--other-user"},
    "env": {"-u", "--unset", "-C", "--chdir", "-a",
            "--argv0"},
    "doas": {"-u", "-C"},
    "nice": {"-n", "--adjustment"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output",
               "--error"},
    "ionice": {"-c", "--class", "-n", "--classdata", "-p",
               "--pid"},
    "time": {"-f", "--format", "-o", "--output"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "xargs": {"-n", "-P", "-L", "-s", "-E", "-a", "-I", "-d",
              "-e", "--max-args", "--max-procs", "--replace",
              "--delimiter", "--arg-file", "--max-chars",
              "--max-lines"},
    "flock": {"-w", "--timeout", "-E",
              "--conflict-exit-code"},
    "chrt": {"-p", "--pid"},
    "taskset": {"-c", "--cpu-list", "-p", "--pid"},
    "watch": {"-n", "--interval"},
    "firejail": {"--profile"},
    "ltrace": {"-o", "-e", "-p"},
    "fakeroot": {"-l", "--lib"},
    "systemd-run": {"-p", "--property", "-u", "--unit",
                    "-M", "--machine",
                    "--description", "-E", "--setenv",
                    "--uid", "--gid", "--slice", "-t",
                    "--timer-property",
                    "--working-directory"},
    "runuser": {"-u", "--user", "-g", "--group", "-s",
                "--shell"},
    "exec": {"-a", "--argv0"},
    "mise": {"-C", "--cd", "-E", "--env", "-j", "--jobs",
             "-t", "--tool"},
    "prlimit": {"-p", "--pid"},
    "bwrap": {"--bind", "--ro-bind", "--dev-bind",
              "--proc", "--dev", "--tmpfs", "--chdir",
              "--symlink", "--bind-try", "--ro-bind-try",
              "--dir", "--uid", "--gid",
              "--setenv", "--unsetenv"},
    "nsenter": {"-t", "--target", "-S", "--setuid",
                "-G", "--setgid"},
    "hyperfine": {"--warmup", "-w", "--runs", "-r",
                  "--prepare", "--setup", "--cleanup"},
    "script": {"-c", "--command", "-O", "--log-out"},
    "strace": {"-o", "-e", "-p", "-s"},
    "valgrind": {"--tool", "--log-file"},
    "unshare": {"--map-user", "--map-group",
                "--propagation"},
    "bubblewrap": {"--bind", "--ro-bind", "--dev-bind",
                   "--proc", "--dev", "--tmpfs",
                   "--chdir", "--symlink", "--bind-try",
                   "--ro-bind-try", "--setenv",
                   "--unsetenv"},
    "setpriv": {"--reuid", "--regid", "--groups",
                "--securebits"},
    "perf": {"-o", "--output", "-e", "--event"},
    "systemd-nspawn": {"-D", "--directory", "-u",
                       "--user", "--bind", "--bind-ro"},
    "proot": {"-r", "--rootfs", "-b", "--bind",
              "-w", "--pwd", "-q", "--qemu"},
    "chroot": {"--userspec", "--groups"},
    "sandbox-exec": {"-D", "-f", "-p"},
    "gosu": set(), "pkexec": {"--user", "-u"},
    "run0": {"--user", "-u", "--unit"},
    "su": {"-c", "--command", "-s", "--shell"},
    "sg": {"-c", "--command"},
    "capsh": {"--user", "--gid", "--groups", "--caps",
              "--inh", "--addamb", "--drop"},
    "tini": {"-p", "-e", "-s"},
    "dumb-init": {"--rewrite", "-r", "--single-child"},
    "wine": set(), "wine64": set(),
    "faketime": {"-f", "--file"},
    "parallel": {"-j", "--jobs", "-n", "--max-args",
                 "-P", "--max-procs", "--delay",
                 "--timeout", "-S", "--sshlogin",
                 "--env", "--workdir", "--wd"},
    "watch": {"-n", "--interval"},
    "numactl": {"--interleave", "-i", "--membind",
                "-m", "--cpunodebind", "-N",
                "--physcpubind", "-C", "--localalloc",
                "-l", "--preferred"},
    "xvfb-run": {"-a", "-s", "--server-args",
                 "-e", "--error-file", "-f",
                 "--auth-file", "-n", "--server-num",
                 "-w", "--wait"},
    "proxychains4": {"-f", "-q"},
    "proxychains": {"-f", "-q"},
    "eatmydata": set(), "catchsegv": set(),
    "qemu-x86_64": {"-L", "-cpu", "-g", "-E", "-U",
                    "-0", "--argv0"},
    "qemu-aarch64": {"-L", "-cpu", "-g", "-E", "-U",
                     "-0", "--argv0"},
    "qemu-arm": {"-L", "-cpu", "-g", "-E", "-U",
                 "-0", "--argv0"},
}
# Privilege/namespace wrappers: peeling them must not
# launder a bare shell or inline code into a clean exact
# command (sudo ls stays clean; pkexec sh does not).
_PRIV_WRAPPERS = {"pkexec", "run0", "gosu", "su", "sg",
                  "capsh", "nsenter"}
_WRAPPERS = set(_WRAPPER_VALUE_FLAGS) | {
    "command", "builtin", "nohup", "setsid", "busybox",
    "then", "do", "else", "call", "strace", "valgrind",
    "unshare", "fakeroot", "bwrap", "nsenter",
    "hyperfine", "script", "podman", "nerdctl",
    "direnv", "dotenv", "asdf", "volta", "fnm",
    "ltrace", "chroot", "firejail", "sandbox-exec",
    "perf", "parallel", "numactl", "xvfb-run",
    "faketime", "proxychains4",
    "setpriv", "perf", "systemd-nspawn", "bubblewrap",
    "proot", "eatmydata", "systemd-run",
    "gosu", "pkexec", "run0", "su", "sg", "capsh",
    "tini", "dumb-init", "wine", "wine64", "watch",
    "proxychains", "catchsegv",
    "qemu-x86_64", "qemu-aarch64", "qemu-arm"}
_ASSIGN_RE = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.DOTALL)


def _spec_tokens(spec):
    toks = []
    for m in re.finditer(
            r'(?:[^\s"\']+|"[^"]*"|\'[^\']*\')+', spec):
        toks.append(re.sub(r'"([^"]*)"|\'([^\']*)\'',
                           lambda q: q.group(1)
                           if q.group(1) is not None
                           else q.group(2), m.group(0)))
    return toks


def _norm_tool(tok):
    tok = tok.strip("\"'`").rstrip(")}")
    tok = tok.replace("\\", "/").rsplit("/", 1)[-1]
    tok = re.sub(r"\.(?:exe|cmd|bat|ps1|com|phar)$", "", tok,
                 flags=re.I)
    tok = re.sub(r"^(python|pypy|ruby|perl|php|node|lua|"
                 r"deno|bun|pwsh|powershell|bash|zsh|sh|"
                 r"fish|Rscript|cpython|julia)[0-9]*"
                 r"(?:[.-][0-9]+)*w?$",
                 r"\1", tok, flags=re.I)
    tok = tok.lower()
    return {"view": "vim", "vimdiff": "vim", "gvim": "vim",
            "rvim": "vim", "vimx": "vim", "helix": "hx",
            "codium": "code", "cursor": "code",
            "micropython": "python", "jython": "python",
            "cpython": "python", "pythonw": "python",
            "pypy": "python", "nodejs": "node",
            "pnpx": "npx", "code-insiders": "code",
            "windsurf": "code", "evim": "vim", "nvi": "vim",
            "vim.tiny": "vim", "xemacs": "emacs",
            "kakoune": "kak", "vscodium": "code",
            "code-oss": "code", "zed": "code",
            "sublime_text": "subl", "neovim": "nvim",
            "vim.basic": "vim", "vim.nox": "vim",
            "emacs-nox": "emacs", "mruby": "ruby",
            "hhvm": "php", "js": "node", "jruby": "ruby",
            "raku": "perl", "qjs": "node",
            "clojure": "clj", "bb": "clj", "py": "python",
            "ipython": "python", "osh": "sh",
            "gjs": "node"}.get(tok, tok)


def _skip_flags(args, value_flags):
    """Index of first positional in args, skipping flags
    (value flags consume the next token; -- ends flags)."""
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return i + 1
        if not a.startswith("-") or a == "-":
            return i
        flag = a.split("=", 1)[0]
        i += 1
        if "=" not in a and flag in value_flags \
                and i < len(args):
            i += 1
        elif "=" not in a and re.fullmatch(
                r"-[A-Za-z]+", flag) and len(flag) > 2 \
                and "-" + flag[-1] in value_flags \
                and not any("-" + c in value_flags
                            for c in flag[1:-1]) \
                and i < len(args):
            i += 1  # -itv /host: v takes the next token
    return i


_CONTAINER_RUN_VALUE_FLAGS = {
    "-e", "--env", "-v", "--volume", "--mount", "-p",
    "--publish", "--name", "--network", "--net",
    "--platform", "-w", "--workdir", "-u", "--user",
    "--entrypoint", "--hostname", "--add-host",
    "--dns", "--label", "-l", "--env-file", "--cap-add",
    "--cap-drop", "--device", "--security-opt",
    "--group-add", "--pid", "--ipc", "--userns",
    "--runtime", "--pull", "--restart", "--memory",
    "-m", "--cpus", "--log-driver", "--log-opt",
    "--tmpfs", "--cidfile", "--expose", "--mac-address",
    "--ip", "--link", "--volumes-from", "--health-cmd"}
_CONTAINER_DANGER_FLAGS = {
    "--privileged", "--cap-add", "--device",
    "--security-opt", "--group-add", "--runtime",
    "--env-file", "-v", "--volume", "--mount",
    "--volumes-from", "--pid", "--ipc", "--userns"}


def _container_run_kind(args):
    """'safe' | 'privileged' | 'run' for container-run
    args (flags + image + command). A read-only, no-
    network, auto-removed run of an official-registry
    image is a sandbox; host mounts/caps/namespaces are
    host execution in a costume."""
    i = _skip_flags(args, _CONTAINER_RUN_VALUE_FLAGS)
    flags = args[:i]
    image = args[i] if i < len(args) else ""
    joined = " ".join(flags)
    danger = any(f.split("=", 1)[0]
                 in _CONTAINER_DANGER_FLAGS
                 or re.match(r"-(?:v|e|u|w|p|l|m)\S", f)
                 and f[:2] in ("-v",)
                 or re.fullmatch(r"-[A-Za-z]*v", f)
                 or f.split("=", 1)[0] in ("--gpus",
                                           "--device-cgroup-rule")
                 or f.startswith(("--volume=", "--mount=",
                                  "--cap-add=", "--device=",
                                  "--env-file=",
                                  "--security-opt=",
                                  "--group-add=",
                                  "--runtime=", "--pid=",
                                  "--ipc=", "--userns="))
                 for f in flags) \
        or re.search(r"--(?:network|net|pid|ipc|userns)"
                     r"(?:=|\s)host\b", joined) \
        or "--privileged" in flags
    if danger:
        return "privileged"
    first = image.split("/", 1)[0].lower()
    foreign = ("." in first or ":" in first) and \
        first not in ("docker.io", "registry-1.docker.io",
                      "ghcr.io", "quay.io", "gcr.io",
                      "registry.k8s.io", "mcr.microsoft.com",
                      "public.ecr.aws")
    safe = "--rm" in flags and "--read-only" in flags \
        and re.search(r"--(?:network|net)(?:=|\s)none\b",
                      joined) and not foreign
    return "safe" if safe else "run"


def _strip_wrappers(toks):
    """Peel assignments/wrappers/runners. Returns
    (remaining_tokens, [(env_name, value)], [prefix_tools])."""
    toks = list(toks)
    assigns, prefix = [], []
    for _ in range(24):
        while toks and toks[0] in ("&", ".", "source", "(",
                                   "{", "!", "then", "do",
                                   "else"):
            toks = toks[1:]
        if not toks:
            break
        m = _ASSIGN_RE.match(toks[0])
        if m and not toks[0].startswith(("http://",
                                         "https://")):
            assigns.append((m.group(1), m.group(2)))
            toks = toks[1:]
            continue
        head = _norm_tool(toks[0])
        # Container exec/run families: global flags may
        # precede the subcommand (docker --context x exec,
        # kubectl --context x exec, compose exec/run).
        if head in ("docker", "podman", "nerdctl",
                    "kubectl", "ctr", "crictl", "buildah",
                    "apptainer", "singularity", "lxc",
                    "incus", "vagrant", "helm"):
            _gf = {"--context", "-H", "--host", "--config",
                   "-l", "--log-level", "--namespace",
                   "-n", "--kubeconfig", "--server",
                   "--cluster", "--user", "--connection",
                   "--address", "--namespace", "-a",
                   "--root", "--runroot", "--cgroup-manager",
                   "--kube-context", "--kubeconfig",
                   "--log-level", "--v", "--verbosity",
                   "--isolation", "--project", "--remote",
                   "--socket", "--address", "--as",
                   "--as-group", "--token",
                   "--certificate-authority",
                   "--client-certificate", "--client-key",
                   "--request-timeout", "--cache-dir",
                   "--storage-driver", "--cgroup-manager",
                   "--events-backend", "--tmpdir",
                   "--root", "--runroot", "--network",
                   "--volumes", "--hooks-dir",
                   "--machine-readable"}
            _i = 1 + _skip_flags(toks[1:], _gf)
            _sub = toks[_i].lower() if _i < len(toks) else ""
            _rest = toks[_i + 1:]
            if head in ("docker", "podman", "nerdctl") \
                    and _sub in ("compose", "container",
                                 "image", "volume",
                                 "network", "system"):
                _j = _skip_flags(_rest, {"-f", "--file",
                                         "-p",
                                         "--project-name",
                                         "--profile",
                                         "--env-file"})
                if _j < len(_rest):
                    _sub, _rest = _rest[_j].lower(), \
                        _rest[_j + 1:]
            if _sub in ("exec", "debug") or (
                    head == "vagrant" and _sub == "ssh") or (
                    head in ("apptainer", "singularity")
                    and _sub in ("exec", "run", "shell")) or (
                    head == "buildah" and _sub == "run") or (
                    head == "kubectl" and _sub == "run"):
                prefix.append("container exec")
                _k = _skip_flags(_rest, {
                    "-e", "--env", "-w", "--workdir",
                    "-u", "--user", "--container", "-c",
                    "--image", "--target", "--profile",
                    "--bind", "-B", "--home", "--pwd",
                    "--mount", "--namespace", "-n",
                    "--tty", "--privileged"})
                _inner = _rest[_k + 1:] if _k < len(_rest) \
                    else []
                if _inner and _inner[0] == "--":
                    _inner = _inner[1:]
                # vagrant ssh -c 'cmd' / lxc exec c -- cmd
                if head == "vagrant":
                    _ci = next((n for n, a in
                                enumerate(_rest)
                                if a in ("-c", "--command")),
                               None)
                    _inner = _spec_tokens(_rest[_ci + 1]) \
                        if _ci is not None and \
                        _ci + 1 < len(_rest) else []
                toks = _inner
                continue
            if head in ("docker", "podman", "nerdctl",
                        "ctr", "crictl") and _sub == "run":
                _kind = _container_run_kind(_rest)
                prefix.append("container run " + _kind)
                _k = _skip_flags(
                    _rest, _CONTAINER_RUN_VALUE_FLAGS)
                toks = _rest[_k + 1:] if _k < len(_rest) \
                    else []
                continue
            if head == "ctr" and _sub in ("tasks",
                                          "task", "containers",
                                          "container"):
                if _rest and _rest[0] in ("exec", "start"):
                    prefix.append("container exec")
                    _k = _skip_flags(_rest[1:], {
                        "--exec-id", "--cwd", "--user",
                        "-u", "--env", "-e"})
                    toks = _rest[1 + _k + 1:] \
                        if 1 + _k < len(_rest) else []
                    continue
            # Not an exec/run shape: fall through so the
            # tool itself is classified (docker ps, helm
            # template --post-renderer, kubectl config …).
            if head not in ("helm",):
                pass
        if head in ("direnv", "dotenv", "asdf", "volta",
                    "fnm"):
            _sub = toks[1] if len(toks) > 1 else ""
            if head == "direnv" and _sub == "exec":
                prefix.append("direnv exec")
                # direnv exec <dir> <cmd…>
                toks = toks[3:] if len(toks) > 2 else []
                continue
            if head == "dotenv":
                _k = 1 + _skip_flags(toks[1:], {
                    "-e", "--env-file", "-f", "--file",
                    "-v", "--vault-file"})
                if _k < len(toks):
                    prefix.append("dotenv")
                    toks = toks[_k:]
                    continue
            if _sub in ("exec", "run"):
                prefix.append(head + " " + _sub)
                _k = 2 + _skip_flags(toks[2:], {
                    "--node", "--yarn", "--npm",
                    "--using", "--install-if-missing",
                    "--arch", "-a"})
                toks = toks[_k:]
                continue
            break
        if head in ("gem", "bundle") and len(toks) > 1 \
                and toks[1] == "exec":
            prefix.append(head + " exec")
            toks = toks[2:]
            continue
        if head == "corepack" and len(toks) > 1 and \
                toks[1] in ("yarn", "pnpm", "npm", "npx",
                            "pnpx"):
            prefix.append("corepack")
            toks = toks[1:]
            continue
        if head in ("op", "doppler", "sops", "aws-vault"):
            _sub = toks[1] if len(toks) > 1 else ""
            if _sub in ("run", "exec", "exec-env",
                        "exec-file"):
                prefix.append(head + " " + _sub)
                _k = 2 + _skip_flags(toks[2:], {
                    "--env-file", "--project", "-p",
                    "--config", "-c", "--name",
                    "--format", "--profile", "--region",
                    "--session-ttl", "--assume-role-ttl"})
                _inner = toks[_k:]
                if _sub in ("exec-env", "exec-file") \
                        and _inner:
                    _inner = _inner[1:]
                if head == "aws-vault" and _inner:
                    _inner = _inner[1:] \
                        if _inner[0] != "--" else _inner
                if _inner and _inner[0] == "--":
                    _inner = _inner[1:]
                if len(_inner) == 1 and " " in _inner[0]:
                    _inner = _spec_tokens(_inner[0])
                toks = _inner
                continue
            break
        if head in ("guix", "nix") and len(toks) > 1 and \
                toks[1] in ("shell", "environment",
                            "develop"):
            _dash = next((n for n, a in enumerate(toks)
                          if a in ("--", "-c",
                                   "--command")), None)
            if _dash is not None and _dash + 1 < len(toks):
                prefix.append(head + " " + toks[1])
                toks = toks[_dash + 1:]
                continue
            break
        if head in ("conda", "mamba", "micromamba",
                    "pixi", "hatch", "pdm", "rye", "moon",
                    "mise", "poetry", "pipenv", "uv",
                    "pipx"):
            rest = toks[1:]
            value_flags = {"--python", "-p", "--project",
                           "--directory", "--config-file",
                           "--cache-dir", "-C", "--cd", "-E",
                           "--env", "-j", "--jobs", "-t",
                           "--tool", "-n", "--name",
                           "--prefix", "--environment",
                           "-e", "--manifest-path",
                           "--frozen", "--locked"}
            _k = _skip_flags(rest, value_flags)
            rest = rest[_k:]
            if rest and rest[0] in ("exec", "run", "x"):
                # hatch env run <cmd>
                _off = 1
                prefix.append(head + " " + rest[0])
                toks = rest[_off:]
                _k = _skip_flags(toks, value_flags | {
                    "--no-capture-output", "--live-stream",
                    "-v", "--verbose", "--script",
                    "--with", "--with-requirements",
                    "--from", "--index", "--index-url",
                    "--extra-index-url",
                    "--default-index", "--find-links",
                    "--trusted-host",
                    "--allow-insecure-host"})
                # uv run --script <file/url> is the
                # program, not a wrapper flag to skip
                # past: keep it for classification.
                if "--script" in toks:
                    prefix.append("uv run --script")
                    toks = ["uv", "run"] + toks
                    break
                toks = toks[_k:]
                if toks and toks[0] == "--":
                    toks = toks[1:]
                continue
            if head == "hatch" and rest[:1] == ["env"] \
                    and len(rest) > 1 and \
                    rest[1] == "run":
                prefix.append("hatch run")
                toks = rest[2:]
                continue
            break
        if head in ("envdir", "wsl", "taskset"):
            prefix.append(head)
            _k = 1 + _skip_flags(toks[1:], {
                "-d", "--distribution", "-u", "--user",
                "-c", "--cpu-list", "-p", "--pid",
                "--cd", "--exec", "-e"})
            _inner = toks[_k:]
            if head in ("envdir", "taskset") and _inner \
                    and len(_inner) > 1:
                _inner = _inner[1:]  # dir / cpu mask
            toks = _inner
            continue
        if head == "script":
            _ci = next((i for i, a in enumerate(toks)
                        if a in ("-c", "--command")
                        or re.fullmatch(r"-[A-Za-z]*c", a)),
                       None)
            if _ci is not None and _ci + 1 < len(toks):
                prefix.append("script -c")
                toks = _spec_tokens(toks[_ci + 1])
                continue
        if head in ("tmux", "screen", "xterm", "chpst",
                    "infisical", "dtach", "abduco",
                    "daemonize", "s6-setuidgid",
                    "setuidgid", "envuidgid"):
            _sub = toks[1] if len(toks) > 1 else ""
            if head == "infisical" and _sub != "run":
                break
            prefix.append(head + (" run" if head
                                  == "infisical" else ""))
            _vf = {"-s", "-S", "-t", "-c", "-u", "-g",
                   "-U", "-G", "--env", "--projectId",
                   "--token", "--domain", "-L", "-f",
                   "--file", "--socket", "-A", "-n"}
            if head in ("chpst", "tmux"):
                _vf.add("-e")
            _k = 1 + _skip_flags(toks[1:], _vf)
            if head == "xterm" and _k < len(toks) \
                    and toks[_k] == "-e":
                _k += 1
            _inner = toks[_k:]
            # screen -S/-dmS: _skip_flags already consumed
            # the session name as the -S value; dropping
            # another positional would eat the command.
            if head in ("setuidgid", "s6-setuidgid",
                        "envuidgid") and _inner:
                _inner = _inner[1:]
            if _inner and _inner[0] in (
                    "new-session", "new", "new-window",
                    "split-window", "run-shell", "run"):
                _k2 = _skip_flags(_inner[1:], {
                    "-s", "-t", "-c", "-n", "-e",
                    "-P", "-F", "--env"})
                _inner = _inner[1 + _k2:]
            if _inner and _inner[0] == "--":
                _inner = _inner[1:]
            if len(_inner) == 1 and " " in _inner[0]:
                _inner = _spec_tokens(_inner[0])
            toks = _inner
            continue
        if head in ("yarn", "pnpm", "npm", "bun") and \
                len(toks) > 1 and toks[1] in (
                    "node", "exec", "dlx"):
            if toks[1] == "node":
                prefix.append(head + " node")
                toks = toks[1:]
                continue
        if head == "script":
            _ci = next((i for i, a in enumerate(toks)
                        if a in ("-c", "--command")), None)
            if _ci is not None and _ci + 1 < len(toks):
                prefix.append("script -c")
                toks = _spec_tokens(toks[_ci + 1])
                continue
        if head == "hyperfine" and len(toks) > 1:
            prefix.append("hyperfine")
            toks = _spec_tokens(toks[-1])
            continue
        if head in ("su", "sg"):
            _ci = next((i for i, a in enumerate(toks)
                        if a in ("-c", "--command")), None)
            prefix.append(head)
            if _ci is not None and _ci + 1 < len(toks):
                toks = _spec_tokens(toks[_ci + 1])
            else:
                _k = 1 + _skip_flags(toks[1:], {
                    "-s", "--shell", "-g", "--group"})
                # su [user] [cmd…]: drop the user name
                # only when a command follows it.
                toks = toks[_k + 1:] if _k + 1 < len(toks) \
                    else toks[_k:]
            continue
        if head == "perf" and len(toks) > 1 and \
                toks[1] in ("stat", "record", "trace",
                            "bench"):
            prefix.append("perf " + toks[1])
            _k = 2 + _skip_flags(toks[2:], {
                "-o", "--output", "-e", "--event",
                "-p", "--pid", "-t", "--tid", "-C",
                "--cpu", "-r", "--repeat", "-F",
                "--freq", "-g", "--call-graph"})
            toks = toks[_k:]
            continue
        if head == "watch" and len(toks) > 1:
            _k = 1 + _skip_flags(toks[1:], {
                "-n", "--interval", "-d",
                "--differences"})
            prefix.append("watch")
            _inner = toks[_k:]
            toks = _spec_tokens(_inner[0]) \
                if len(_inner) == 1 and " " in _inner[0] \
                else _inner
            continue
        if head not in _WRAPPERS:
            break
        prefix.append(head)
        toks = toks[1:]
        value_flags = _WRAPPER_VALUE_FLAGS.get(head, set())
        positional = 1 if head in ("timeout", "flock",
                                   "chrt", "chroot",
                                   "gosu", "faketime") else 0
        while toks:
            tok = toks[0]
            m = _ASSIGN_RE.match(tok)
            if m and head == "env":
                assigns.append((m.group(1), m.group(2)))
                toks = toks[1:]
                continue
            if tok == "--":
                toks = toks[1:]
                break
            if head == "env" and tok in ("-S",
                                         "--split-string") \
                    and len(toks) > 1:
                toks = _spec_tokens(toks[1]) + toks[2:]
                break
            if head == "env" and (tok.startswith("-S")
                                  or tok.startswith(
                                      "--split-string=")):
                inner = tok.split("=", 1)[-1] \
                    if "=" in tok else tok[2:]
                toks = _spec_tokens(inner) + toks[1:]
                break
            if tok.startswith("-") and tok != "-":
                flag = tok.split("=", 1)[0]
                toks = toks[1:]
                if re.match(r"^-[A-Za-z]\S", flag) and \
                        flag[:2] in value_flags:
                    continue  # attached value, same token
                if re.fullmatch(r"-[A-Za-z]+", flag) and \
                        len(flag) > 2 and any(
                            "-" + c in value_flags
                            for c in flag[1:-1]):
                    continue  # attached value in cluster
                if re.fullmatch(r"-[A-Za-z]+", flag) and \
                        len(flag) > 2 and \
                        "-" + flag[-1] in value_flags \
                        and toks:
                    toks = toks[1:]  # cluster value is next
                    continue
                if "=" not in tok and (flag in value_flags
                        or (flag.startswith("--")
                            and len(flag) > 4 and any(
                                f.startswith(flag)
                                for f in value_flags))) \
                        and toks:
                    toks = toks[1:]
                    if head in ("bwrap", "bubblewrap") \
                            and flag in (
                            "--bind", "--ro-bind",
                            "--dev-bind", "--setenv",
                            "--symlink", "--bind-try",
                            "--ro-bind-try") \
                            and toks:
                        toks = toks[1:]
                elif "=" not in tok and len(flag) == 2 \
                        and flag in value_flags:
                    pass  # value was separate, handled above
                continue
            if positional:
                positional -= 1
                toks = toks[1:]
                continue
            break
    return toks, assigns, prefix


def _heredoc_is_exec(line):
    """True if a heredoc feeds an interpreter: wrappers,
    paths, env assignments and stdout/stderr redirects
    do not turn `sudo /bin/bash >log <<EOF` into a file
    write. `cat >file <<EOF` is a file write."""
    prefix = re.split(r"(?<!<)<<-?", line, maxsplit=1)[0]
    toks = _spec_tokens(prefix)
    cleaned, skip = [], False
    for tok in toks:
        if skip:
            skip = False
            continue
        if re.fullmatch(r"\d*>>?", tok):
            skip = True
            continue
        if re.match(r"\d*>>?\S", tok):
            continue
        cleaned.append(tok)
    toks, _a, _p = _strip_wrappers(cleaned)
    return bool(toks) and _norm_tool(toks[0]) in (
        "sh", "bash", "zsh", "dash", "fish", "ksh",
        "mksh", "ash", "csh", "tcsh", "python", "pypy",
        "pwsh", "powershell", "perl", "ruby", "node",
        "php", "lua")


def _grant_specs(raw):
    """[(tool, spec)] for Tool(spec) grants, balanced parens."""
    specs = []
    for m in re.finditer(r"\b(Bash|PowerShell)\s*\(", raw):
        depth, i = 1, m.end()
        while i < len(raw) and depth:
            if raw[i] == "(":
                depth += 1
            elif raw[i] == ")":
                depth -= 1
            i += 1
        specs.append((m.group(1), raw[m.end():i - 1]))
    return specs


_SAFE_PAGER_EDITOR = {"cat", "less", "more", "most", "true",
                      "vi", "vim", "nvim", "nano", "emacs",
                      "micro", "code", "notepad"}
_ENV_ALWAYS_BAD = {
    "LD_PRELOAD", "LD_AUDIT", "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH", "PYTHONSTARTUP",
    "PYTHONPATH", "NODE_OPTIONS", "NODE_PATH", "RUBYOPT",
    "RUBYLIB", "PERL5OPT", "PERL5LIB", "CLASSPATH",
    "BASH_ENV", "ENV", "ZDOTDIR", "LESSOPEN", "LESSCLOSE",
    "TAR_OPTIONS", "CURL_HOME", "WGETRC",
    "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS",
    "_JAVA_OPTIONS", "GOFLAGS", "RUSTC_WRAPPER",
    "RUSTC_WORKSPACE_WRAPPER", "DOCKER_HOST", "KUBECONFIG",
    "OPENSSL_CONF", "SSH_ASKPASS", "GIT_ASKPASS",
    "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF",
    "GIT_TEMPLATE_DIR", "GIT_EXEC_PATH", "GIT_DIR",
    "SUDO_ASKPASS", "GIT_SSH", "FCEDIT",
    "KUBECTL_EXTERNAL_DIFF", "NODE_TLS_REJECT_UNAUTHORIZED",
    "PYTHONHTTPSVERIFY",
    "GIT_WORK_TREE", "DOTNET_STARTUP_HOOKS",
    "RIPGREP_CONFIG_PATH", "RG_CONFIG_PATH",
    "BAT_CONFIG_PATH", "DELTA_FEATURES", "XDG_CONFIG_HOME",
    "GNUPGHOME", "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE", "INPUTRC",
    "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "MAVEN_OPTS", "GRADLE_OPTS", "SBT_OPTS", "ANT_OPTS",
    "ANSIBLE_CONFIG", "TF_CLI_CONFIG_FILE",
    "NPM_CONFIG_USERCONFIG", "PIP_CONFIG_FILE",
    "UV_CONFIG_FILE", "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE", "GIT_SSL_CAINFO"}
# Single per-ecosystem official-host table: every registry
# arm/validator derives from these sets, so the lists cannot
# drift apart (pypi.python.org / www.nuget.org /
# index.rubygems.org were each missing from some arm).
_PYPI_HOSTS = {"pypi.org", "test.pypi.org",
               "files.pythonhosted.org", "pypi.python.org"}
_NPM_HOSTS = {"registry.npmjs.org", "registry.yarnpkg.com"}
_GEM_HOSTS = {"rubygems.org", "index.rubygems.org"}
_NUGET_HOSTS = {"api.nuget.org", "nuget.org",
                "www.nuget.org"}
_CONDA_HOSTS = {"repo.anaconda.com", "conda.anaconda.org"}
_PACKAGIST_HOSTS = {"packagist.org", "repo.packagist.org"}
_CRATES_HOSTS = {"crates.io", "index.crates.io",
                 "static.crates.io"}
_OFFICIAL_REGISTRY_HOSTS = (_PYPI_HOSTS | _NPM_HOSTS
                            | _GEM_HOSTS | _NUGET_HOSTS
                            | _CONDA_HOSTS
                            | _PACKAGIST_HOSTS
                            | _CRATES_HOSTS)
# CA-bundle env/flags: a system trust-store path is the
# safe value; any other path replaces the trust root.
_CA_ENV = {"NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
           "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
           "CURL_CA_BUNDLE", "GIT_SSL_CAINFO",
           "GIT_SSL_CAPATH", "PIP_CERT",
           "NPM_CONFIG_CAFILE", "AWS_CA_BUNDLE",
           "CARGO_HTTP_CAINFO", "DENO_CERT",
           "COMPOSER_CAFILE"}
_SYSTEM_CA_PREFIXES = ("/etc/ssl/", "/etc/pki/",
                       "/usr/local/etc/openssl/",
                       "/opt/homebrew/etc/openssl/",
                       "/System/Library/", "/Library/",
                       "C:/Windows/", "c:/windows/")
_PROXY_ENV = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
              "http_proxy", "https_proxy", "all_proxy",
              "FTP_PROXY", "ftp_proxy"}


def _is_system_ca(value):
    v = value.strip("\"'").replace("\\", "/")
    return v.startswith(_SYSTEM_CA_PREFIXES)


def _url_host_ok(value, hosts):
    """True iff value is an https URL whose exact host is
    in hosts (userinfo/port/trailing dot tolerated, suffix
    and userinfo tricks are not the official host)."""
    m = re.match(r"https://(?:[^/@\s]+@)?([^/@\s:]+)"
                 r"(?::\d+)?(?:[/?#]|$)",
                 value.strip("\"'"), re.I)
    return bool(m and m.group(1).lower().rstrip(".")
                in hosts)


def _registry_values_bad(values, hosts):
    """Per-value validation for multi-value registry
    settings: every URL value must be official https;
    bare local paths (find-links directories) stay clean,
    protocol-relative/http values never do."""
    for value in values:
        v = value.strip("\"',")
        if not v:
            continue
        if v.startswith("//") or re.match(
                r"http://", v, re.I):
            return True
        if re.match(r"https://", v, re.I) and not \
                _url_host_ok(v, hosts):
            return True
    return False


def _env_assignment_bad(name, value):
    value = value.strip("\"'")
    _low = value.strip().lower()
    if name not in _PROXY_ENV:
        name = name.upper()
    if name.lower().startswith("npm_config_"):
        name = name.upper()
    if name.upper() != name and name.upper() in (
            "GIT_PAGER", "PAGER", "EDITOR", "PATH",
            "HOME", "SHELL", "LD_PRELOAD", "PYTHONPATH",
            "NODE_OPTIONS", "RUBYOPT", "PERL5OPT"):
        name = name.upper()
    if name == "GOSUMDB":
        return _low != "sum.golang.org" and bool(value)
    if name.startswith("GIT_TRACE2"):
        return bool(value)
    if name.startswith(("CARGO_", "ANSIBLE_", "HELM_")) \
            and not (name.startswith("CARGO_REGISTRIES_")
                     and name.endswith("_INDEX")) \
            and any(k in name for k in (
                "RUNNER", "RUSTC", "CONFIG", "PLUGINS",
                "PATH", "HOME", "VAULT", "LIBRARY",
                "CALLBACK", "REGISTRY", "INDEX")):
        return bool(value)
    if name.startswith("LUA_INIT"):
        return bool(value)
    if name.startswith("CARGO_TARGET_") and \
            name.endswith("_RUNNER"):
        return bool(value)
    if name == "DOCKER_TLS_VERIFY":
        return _low in ("0", "false", "no", "")
    if name.startswith("GIT_TRACE_") or \
            name.startswith("ANSIBLE_") and \
            ("PATH" in name or "PLUGINS" in name
             or "CONFIG" in name):
        return bool(value)
    if name == "NPM_CONFIG_SCRIPT_SHELL":
        return bool(value)
    # Scoped/per-repo registry env: validate the value
    # against the official hosts instead of blanket-
    # banning (official values stay clean).
    if re.fullmatch(r"YARN_NPM_SCOPES_[\w-]+_"
                    r"NPM_REGISTRY_SERVER", name) or \
            name in ("YARN_NPM_REGISTRY_SERVER",
                     "COREPACK_NPM_REGISTRY",
                     "BUN_CONFIG_REGISTRY",
                     "npm_config_@scope:registry") or \
            re.match(r"npm_config_@[\w.-]+:registry$",
                     name, re.I):
        return bool(value) and (
            _registry_values_bad([value], _NPM_HOSTS)
            or not re.match(r"https://", value, re.I))
    if name in ("PDM_PYPI_URL", "PDM_PYPI_INDEX_URL",
                "UV_INDEX", "UV_EXTRA_INDEX") or \
            re.fullmatch(r"POETRY_REPOSITORIES_[\w-]+_URL",
                         name) or \
            re.fullmatch(r"PDM_REPOSITORIES_[\w-]+_URL",
                         name):
        return bool(value) and (
            _registry_values_bad(
                re.split(r"[\s,]+", value), _PYPI_HOSTS)
            or not re.match(r"https://", value, re.I))
    if name.startswith("AWS_ENDPOINT_URL"):
        return bool(value)
    if name.startswith(("CGO_", "GCC_", "COMPILER_")) \
            or name in ("CARGO_ENCODED_RUSTFLAGS",
                        "RUSTFLAGS", "RUSTDOCFLAGS"):
        return bool(value)
    _endpoint_env = {
        "ANTHROPIC_BASE_URL": {"api.anthropic.com"},
        "ANTHROPIC_API_URL": {"api.anthropic.com"},
        "OPENAI_BASE_URL": {"api.openai.com"},
        "OPENAI_API_BASE": {"api.openai.com"},
        "HF_ENDPOINT": {"huggingface.co"},
        "HUGGINGFACE_HUB_ENDPOINT": {"huggingface.co"},
        "GEMINI_BASE_URL":
            {"generativelanguage.googleapis.com"},
        "GOOGLE_GEMINI_BASE_URL":
            {"generativelanguage.googleapis.com"},
        "AZURE_OPENAI_ENDPOINT": set(),
        "OLLAMA_HOST": {"localhost", "127.0.0.1"},
    }
    if name in _endpoint_env:
        if not value:
            return False
        _hosts = _endpoint_env[name]
        if not _hosts:
            return True
        _v = value if "://" in value else "https://" + value
        return not _url_host_ok(_v, _hosts)
    # Registry env families: validate against the
    # ecosystem's official host; official stays clean.
    _reg_env = {
        "PIPENV_PYPI_MIRROR": _PYPI_HOSTS,
        "HEX_MIRROR": {"repo.hex.pm", "hex.pm"},
        "HEX_API_URL": {"hex.pm"},
        "JULIA_PKG_SERVER": {"pkg.julialang.org"},
        "RUSTUP_DIST_SERVER": {"static.rust-lang.org"},
        "RUSTUP_UPDATE_ROOT": {"static.rust-lang.org"},
        "COMPOSER_MIRROR": _PACKAGIST_HOSTS,
        "COURSIER_REPOSITORIES": {"repo1.maven.org",
                                  "repo.maven.apache.org"},
        "MAVEN_REPO_URL": {"repo1.maven.org",
                           "repo.maven.apache.org"},
        "GRADLE_REPO_URL": {"repo1.maven.org",
                            "plugins.gradle.org"},
        "GEM_HOST": _GEM_HOSTS,
        "BUNDLE_MIRROR": _GEM_HOSTS,
        "CONAN_REMOTES": {"center.conan.io"},
        "VCPKG_REGISTRY": {"github.com"},
        "OPAM_REPOSITORY": {"opam.ocaml.org"},
        "CPAN_MIRROR": {"www.cpan.org", "cpan.metacpan.org"},
        "LUAROCKS_SERVER": {"luarocks.org"},
        "DENO_REGISTRY": {"deno.land", "jsr.io"},
        "JSR_REGISTRY": {"jsr.io"},
        "NPM_REGISTRY": _NPM_HOSTS,
        "YARN_REGISTRY": _NPM_HOSTS,
        "PNPM_REGISTRY": _NPM_HOSTS,
        "PIP_INDEX": _PYPI_HOSTS,
        "POETRY_PYPI_URL": _PYPI_HOSTS,
        "HATCH_INDEX_URL": _PYPI_HOSTS,
        "RYE_PYPI_URL": _PYPI_HOSTS,
        "CONDA_CHANNEL": _CONDA_HOSTS,
        "MAMBA_CHANNEL": _CONDA_HOSTS,
    }
    if name in _reg_env or re.fullmatch(
            r"BUNDLE_MIRROR__[\w-]+", name) or \
            re.fullmatch(r"COMPOSER_REPOSITORIES_[\w-]+",
                         name):
        _hosts = _reg_env.get(
            name, _PACKAGIST_HOSTS
            if name.startswith("COMPOSER_")
            else _GEM_HOSTS)
        return bool(value) and (
            _registry_values_bad(
                re.split(r"[\s,|]+", value), _hosts)
            or not re.match(r"https://", value, re.I))
    if name.startswith(("HEX_", "JULIA_PKG_", "RUSTUP_",
                        "COMPOSER_", "BUNDLE_",
                        "COURSIER_", "PIPENV_",
                        "POETRY_", "PDM_")) and any(
            k in name for k in ("URL", "MIRROR", "INDEX",
                                "REGISTRY", "SERVER",
                                "REPO", "SOURCE", "HOST",
                                "TOKEN", "PASSWORD")):
        return bool(value)
    if name in ("CONTAINER_HOST", "BUILDKIT_HOST",
                "DOCKER_HOST", "PODMAN_HOST",
                "OPENSSL_CONF_INCLUDE", "DENO_DIR",
                "DENO_INSTALL", "BUN_INSTALL",
                "PYENV_ROOT", "NVM_DIR", "VOLTA_HOME",
                "FNM_DIR", "ASDF_DATA_DIR", "ASDF_DIR",
                "MISE_DATA_DIR", "MISE_CONFIG_DIR",
                "SDKMAN_DIR", "RBENV_ROOT", "PNPM_HOME",
                "COREPACK_HOME", "YARN_CACHE_FOLDER",
                "PIP_CACHE_DIR", "UV_CACHE_DIR",
                "CONDA_PREFIX", "VIRTUAL_ENV",
                "CCACHE_DIR", "SCCACHE_DIR",
                "CMAKE_PREFIX_PATH", "PKG_CONFIG_PATH",
                "LIBRARY_PATH", "CPATH", "C_INCLUDE_PATH",
                "CPLUS_INCLUDE_PATH", "OBJC_INCLUDE_PATH",
                "DYLD_FALLBACK_FRAMEWORK_PATH",
                "LD_RUN_PATH", "RUSTC_BOOTSTRAP",
                "CARGO_BUILD_TARGET", "TARGET_CC",
                "TARGET_CXX", "HOST_CC", "HOST_CXX",
                "CMAKE_C_COMPILER", "CMAKE_CXX_COMPILER",
                "MESON_CROSS_FILE", "BAZELISK_HOME",
                "GRADLE_HOME", "MAVEN_HOME", "ANT_HOME",
                "SCALA_HOME", "KOTLIN_HOME", "FLUTTER_ROOT",
                "ANDROID_HOME", "ANDROID_SDK_ROOT",
                "DOTNET_CLI_HOME", "NUGET_PACKAGES",
                "COMPOSER_VENDOR_DIR", "GEM_SPEC_CACHE",
                "BUNDLE_PATH", "BUNDLE_BIN",
                "POETRY_HOME", "PDM_HOME", "UV_TOOL_DIR",
                "UV_PYTHON_INSTALL_DIR", "PIPX_HOME",
                "PIPX_BIN_DIR", "HATCH_HOME",
                "CONDA_ENVS_PATH", "CONDA_PKGS_DIRS",
                "MAMBA_ROOT_PREFIX", "MICROMAMBA_ROOT_PREFIX",
                "GUIX_PROFILE", "NIX_PATH", "NIX_PROFILES",
                "HELM_HOME", "KREW_ROOT", "MINIKUBE_HOME",
                "VAGRANT_HOME", "ANSIBLE_HOME",
                "TF_PLUGIN_CACHE_DIR", "PULUMI_HOME",
                "AWS_CLI_AUTO_PROMPT", "CLOUDSDK_PYTHON",
                "AZURE_EXTENSION_DIR", "GH_HOST",
                "GITLAB_HOST", "DOCKER_BUILDKIT",
                "BUILDKIT_PROGRESS"):
        # DOCKER_BUILDKIT/BUILDKIT_PROGRESS are plain
        # toggles; the rest redirect code/config homes.
        if name in ("DOCKER_BUILDKIT",
                    "BUILDKIT_PROGRESS",
                    "AWS_CLI_AUTO_PROMPT"):
            return False
        return bool(value)
    if name.endswith(("_SSL_VERIFY", "_STRICT_SSL",
                      "_CHECK_REVOKE", "_VERIFY_SSL")) \
            or name in ("CARGO_HTTP_CHECK_REVOKE",
                        "CARGO_NET_GIT_FETCH_WITH_CLI",
                        "PIP_REQUIRE_VIRTUALENV"):
        if name in ("CARGO_NET_GIT_FETCH_WITH_CLI",
                    "PIP_REQUIRE_VIRTUALENV"):
            return False
        return _low in ("false", "0", "no", "off", "")
    if name in _CA_ENV:
        return bool(value) and (not _is_system_ca(value)
                                or ".." in value
                                .replace("\\", "/")
                                .split("/"))
    if name in _PROXY_ENV:
        return bool(value)
    if name in ("NPM_CONFIG_STRICT_SSL", "CONDA_SSL_VERIFY",
                "YARN_ENABLE_STRICT_SSL"):
        return _low in ("false", "0", "no", "off", "")
    if name == "GIT_SSL_NO_VERIFY":
        return _low not in ("false", "0", "no", "off")
    if name == "GIT_PROXY_COMMAND":
        return bool(value)
    if name == "GOPRIVATE":
        return value.strip() == "*"
    if name in ("GONOSUMDB", "GONOSUMCHECK"):
        return bool(value)
    if name in ("PIP_TRUSTED_HOST", "UV_INSECURE_HOST"):
        return any(h.strip("\"'").lower()
                   .split(":")[0].rstrip(".")
                   not in _PYPI_HOSTS
                   for h in re.split(r"[\s,]+", value)
                   if h.strip("\"'"))
    if name in ("PIP_FIND_LINKS", "UV_FIND_LINKS"):
        return _registry_values_bad(
            re.split(r"[\s,]+", value), _PYPI_HOSTS)
    if name.startswith("CARGO_REGISTRIES_") and \
            name.endswith("_INDEX"):
        return not _url_host_ok(
            re.sub(r"^sparse\+", "", value),
            _CRATES_HOSTS | {"index.crates.io"})
    if name == "HOME":
        return value.rstrip("/") not in (
            "~", "$HOME", "${HOME}") and \
            not re.fullmatch(r"/(?:home|Users)/[^/]+",
                             value.rstrip("/"))
    if name == "TMPDIR":
        return value not in ("/tmp", "/var/tmp", "$TMPDIR",
                             "${TMPDIR}")
    if name == "GIT_TRACE":
        return "/" in value or "\\" in value
    if name == "GOFLAGS":
        return any(not re.match(
            r"-(?:mod|tags|v|count|run|parallel|timeout)="
            r"|-(?:v|x|a|n)$", tok)
            for tok in value.split())
    if name in ("HOMEBREW_BREW_GIT_REMOTE",
                "HOMEBREW_CORE_GIT_REMOTE"):
        return not re.match(
            r"https://github\.com/Homebrew/", value)
    if name in ("HOMEBREW_API_DOMAIN",
                "HOMEBREW_BOTTLE_DOMAIN"):
        if _url_host_ok(
                value if "://" in value
                else "https://" + value, {"github.com"}):
            return not re.match(
                r"https://github\.com/Homebrew/", value)
        return not _url_host_ok(
            value if "://" in value
            else "https://" + value,
            {"formulae.brew.sh", "ghcr.io"})
    if name in ("PROMPT_COMMAND", "PYTHONBREAKPOINT",
                "PYTHONHOME", "JAVA_HOME", "GEM_HOME",
                "GEM_PATH", "CARGO_HOME", "RUSTUP_HOME",
                "GOPATH", "GOROOT", "SSH_AUTH_SOCK",
                "CC", "CXX", "AR", "LD", "MAKE",
                "DOCKER_CONTEXT", "DOCKER_CONFIG",
                "KUBECONFIG", "AWS_PROFILE",
                "GOENV", "GOCACHE", "GOMODCACHE",
                "LUA_PATH", "LUA_CPATH", "R_LIBS",
                "R_LIBS_USER", "JULIA_LOAD_PATH", "FPATH",
                "TCLLIBPATH", "PERL5DB",
                "FZF_DEFAULT_OPTS", "LESS", "ZIPOPT",
                "JAVA_OPTIONS", "GROOVY_OPTS",
                "BUNDLE_GEMFILE", "HELM_CONFIG_HOME",
                "HELM_DATA_HOME", "HELM_CACHE_HOME",
                "OPENSSL_MODULES", "OPENSSL_ENGINES",
                "LESSKEY", "MANOPT", "HELM_PLUGINS",
                "GOTOOLCHAIN", "RANLIB", "GH_CONFIG_DIR",
                "AWS_ENDPOINT_URL", "VIMINIT", "EXINIT",
                "FZF_DEFAULT_COMMAND", "RSYNC_RSH",
                "SVN_SSH", "QT_PLUGIN_PATH", "GTK_PATH",
                "GRADLE_USER_HOME", "UV_PYTHON", "RUSTC",
                "CLAUDE_CONFIG_DIR", "CODEX_HOME",
                "HGRCPATH", "NETRC", "SSLKEYLOGFILE",
                "AZURE_CONFIG_DIR", "CLOUDSDK_CONFIG",
                "GLAB_CONFIG_DIR",
                "ANSIBLE_CALLBACK_PLUGINS", "KREW_ROOT",
                "GIT_OBJECT_DIRECTORY",
                "GOOGLE_APPLICATION_CREDENTIALS",
                "EMACSLOADPATH", "PYTHONUSERBASE",
                "GIT_INDEX_FILE", "XDG_DATA_HOME",
                "TERMINAL", "RUSTFLAGS", "CFLAGS",
                "CPPFLAGS", "LDFLAGS", "VIM",
                "XDG_CACHE_HOME", "XDG_STATE_HOME",
                "PHPRC", "PHP_INI_SCAN_DIR", "LUA_INIT",
                "R_PROFILE_USER", "JULIA_PROJECT",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_COMMON_DIR", "SSH_SK_PROVIDER",
                "ANSIBLE_VAULT_PASSWORD_FILE",
                "ANSIBLE_LIBRARY",
                "NPM_CONFIG_INIT_MODULE", "GCONV_PATH",
                "LOCPATH", "DEVELOPER_DIR",
                "CMAKE_TOOLCHAIN_FILE", "MSBUILDSDKSPATH",
                "DOTNET_ROOT", "MAGICK_DELEGATE_PATH",
                "ERL_FLAGS", "GOWORK", "COMPOSE_FILE",
                "NODE_COMPILE_CACHE", "PERL5SHELL",
                "GEMRC", "CONDARC", "PERLLIB",
                "JULIA_DEPOT_PATH", "R_PROFILE",
                "ERL_LIBS", "SDKROOT", "DOCKER_CERT_PATH",
                "XDG_CONFIG_DIRS", "COMPOSER_HOME",
                "YARN_NPM_REGISTRY_SERVER",
                "CARGO_BUILD_RUSTC", "PYTHONINSPECT",
                "PERLIO", "RUSTDOCFLAGS", "GIT_TRACE2",
                "LESSSECURE", "IFS", "CDPATH", "PS4",
                "TF_CLI_ARGS", "DOCKER_CONTENT_TRUST",
                "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
                "UV_PYTHON_INSTALL_MIRROR",
                "HOMEBREW_GIT_PATH", "HGEDITOR",
                "HISTFILE", "MANPATH", "COMSPEC",
                "PATHEXT", "PSMODULEPATH",
                "ELECTRON_RUN_AS_NODE", "GNUMAKEFLAGS",
                "MAVEN_ARGS", "PIP_PROXY", "COREPACK_HOME",
                "GOINSECURE", "TF_CLI_ARGS",
                "NPM_CONFIG_PROXY",
                "NPM_CONFIG_HTTPS_PROXY",
                "YARN_HTTP_PROXY", "YARN_HTTPS_PROXY",
                "COREPACK_NPM_REGISTRY",
                "DOTNET_NUGET_SIGNATURE_VERIFICATION",
                "COMPOSER_DISABLE_TLS",
                "CONDA_CHANNEL_ALIAS",
                "CARGO_SOURCE_VENDORED_SOURCES_DIRECTORY",
                "HOMEBREW_NO_VERIFY_ATTESTATIONS",
                "APT_CONFIG", "UV_INDEX",
                "UV_EXTRA_INDEX", "RUSTUP_HOME",
                "RUSTUP_TOOLCHAIN", "BUNDLE_MIRROR",
                "COMPOSER_REPOSITORIES",
                "CARGO_HTTP_PROXY", "CONDA_PROXY"):
        return bool(value)
    if name.endswith(("_OPTS", "_OPTIONS")):
        return bool(value)
    if name == "PATH":
        for seg in re.split(r"[:;]", value):
            if ".." in seg.replace("\\", "/").split("/"):
                return True
            seg = seg.strip("\"'")
            if seg in ("", ".", "..", "~", "$PWD", "${PWD}",
                       "$HOME", "${HOME}") or \
                    seg.startswith(("./", "../", "~/",
                                    "$HOME/", "${HOME}/",
                                    "$PWD/", "${PWD}/",
                                    "/tmp", "/var/tmp")) or \
                    (seg and not seg.startswith(
                        ("/", "$PATH", "${PATH}", "%PATH%",
                         "$env:PATH"))):
                return True
        return False
    if name in ("NODE_TLS_REJECT_UNAUTHORIZED",
                "PYTHONHTTPSVERIFY"):
        return value.strip().lower() in ("0", "no", "false")
    if name == "GOPROXY":
        _entries = [re.sub(r":443(?=/|$)", "",
                           e.strip().rstrip("/"))
                    for e in re.split(r"[,|]",
                                      value.lower())]
        return any(e not in (
            "direct", "off", "https://proxy.golang.org")
            for e in _entries if e)
    if name == "SHELL":
        _sp = value.replace("\\", "/")
        return "/" in _sp and (not _sp.startswith(
            ("/bin/", "/usr/bin/", "/usr/local/bin/"))
            or ".." in _sp.split("/")) \
            or _norm_tool(value) not in (
            "bash", "sh", "zsh", "fish", "pwsh",
            "powershell", "dash", "ksh")
    if name in ("PAGER", "GIT_PAGER", "MANPAGER", "EDITOR",
                "VISUAL", "GIT_EDITOR",
                "GIT_SEQUENCE_EDITOR", "BROWSER") or \
            name.endswith(("_PAGER", "_EDITOR", "_BROWSER")):
        parts = value.split()
        if not parts:
            return False
        _pp = parts[0].replace("\\", "/")
        if "/" in _pp and (not _pp.startswith(
                ("/usr/bin/", "/bin/", "/usr/local/bin/",
                 "/opt/homebrew/bin/"))
                or ".." in _pp.split("/")):
            return True
        base = _norm_tool(parts[0])
        # Parameter-level allowlist: `vi -c!id` and
        # `less --lesskey-file=…` are exec, not safe values.
        safe_args = all(
            re.fullmatch(r"-[RSXFiNv]+|--noplugin|--clean|"
                         r"-n|-R|--RAW-CONTROL-CHARS|"
                         r"--raw-control-chars", p)
            for p in parts[1:])
        return not (base in _SAFE_PAGER_EDITOR and safe_args)
    if name in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL",
                "UV_INDEX_URL", "UV_DEFAULT_INDEX",
                "UV_EXTRA_INDEX_URL",
                "NPM_CONFIG_REGISTRY"):
        _hosts = _NPM_HOSTS if name.startswith("NPM") \
            else _PYPI_HOSTS
        return _registry_values_bad(
            re.split(r"[\s,]+", value), _hosts) or \
            bool(value and not re.match(
                r"https://", value, re.I))
    if name == "MAKEFLAGS":
        return bool(re.search(r"--eval|--file|(^|\s)-[fC]\b"
                              r"|--directory|=", value))
    if name in ("LD_PRELOAD", "LD_AUDIT",
                "DYLD_INSERT_LIBRARIES") and value.startswith(
            ("/usr/lib/", "/lib/", "/System/Library/")) \
            and ".." not in value.replace(
                "\\", "/").split("/"):
        return False
    if name.startswith(("LD_", "DYLD_", "GIT_CONFIG_")):
        return True
    return name in _ENV_ALWAYS_BAD


_EXACT_EXEC_FLAGS = {
    "rg": ({"--pre", "--hostname-bin"}, set()),
    "fd": ({"--exec", "--exec-batch"}, {"x", "X"}),
    "find": ({"-exec", "-execdir", "-ok", "-okdir"}, set()),
    "tar": ({"--to-command", "--checkpoint-action",
             "--use-compress-program", "-I"}, set()),
    "curl": ({"-K", "--config"}, set()),
    "rsync": ({"-e", "--rsh", "--rsync-path"}, {"e"}),
    "scp": ({"-S"}, {"S"}),
    "sftp": ({"-S", "-F", "-b"}, {"S", "F", "b"}),
    "ssh": ({"-F"}, {"F"}),
    "curl": ({"-K", "--config"}, {"K"}),
    "tar": ({"--to-command", "--checkpoint-action",
             "--use-compress-program", "-I"}, {"I"}),
    "bat": ({"--pager"}, set()),
    "delta": ({"--pager"}, set()),
    "man": ({"--pager", "-P"}, {"P"}),
    "fzf": ({"--preview", "--preview-window"}, set()),
    "less": ({"--lesskey-file"}, set()),
    "rsync2": (set(), set()),
    "wget": ({"--config"}, set()),
    "yt-dlp": ({"--exec"}, set()),
    "cmake": ({"-P"}, {"P"}),
    "gradle": ({"-I", "--init-script"}, {"I"}),
    "make": ({"-f", "--file"}, {"f"}),
    "gcc": ({"-fplugin", "-specs"}, set()),
    "mongosh": ({"--eval"}, set()),
    "blender": ({"--python"}, set()),
    "gpg": ({"--options"}, set()),
}
_WHOLE_TOOL_WILDCARD = {
    "git", "curl", "wget", "rm", "just", "make", "docker",
    "kubectl", "npm", "npx", "yarn", "pnpm", "pip", "uv",
    "ssh", "scp", "sftp", "rsync", "tar", "unzip", "zip",
    "magick", "convert", "helm", "terraform", "ansible",
    "vagrant", "pulumi", "aws", "gcloud", "az", "cmake",
    "gradle", "mvn", "cargo", "go", "deno", "bun", "task",
    "mise", "nix", "sqlite3", "openssl", "gpg", "dd",
    "chmod", "chown", "kill", "mount", "iptables",
    "systemctl", "service", "crontab", "python", "node",
    "ruby", "perl", "php", "sh", "bash", "zsh", "pwsh",
    "powershell", "eval", "find", "awk", "gawk", "sed",
    "rg", "fd", "gh", "vim", "nvim", "code", "emacs"}
_RUNNER_SUBCOMMANDS = {
    "cargo": {"build", "b", "clippy", "check", "c",
              "test", "t", "run", "r", "install", "bench",
              "doc", "publish"},
    "go": {"build", "generate", "test", "run", "install",
           "vet", "tool"},
    "deno": {"run", "test", "task", "eval", "compile",
             "install", "bench"},
    "bun": {"run", "test", "x", "build", "install"},
    "nix": {"develop", "shell", "build", "run"},
    "mise": {"exec", "run", "x"},
    "npm": {"run", "test", "t", "exec", "dlx", "install",
            "i", "ci"},
    "yarn": {"run", "test", "dlx", "install", "exec"},
    "pnpm": {"run", "test", "dlx", "install", "exec"},
    "uv": {"run", "tool", "pip"},
    "docker": {"run", "exec", "build", "compose"},
    "kubectl": {"apply", "exec", "run", "delete"},
    "git": {"log", "show", "diff", "grep", "blame",
            "archive", "bundle", "format-patch", "clone",
            "fetch", "pull", "push", "checkout", "switch",
            "restore", "reset", "clean", "config", "commit",
            "rebase", "merge", "cherry-pick", "revert",
            "stash", "worktree", "submodule", "bisect",
            "remote"},
    "gh": {"api", "alias", "extension", "workflow",
           "release", "pr", "issue", "repo", "auth"},
    "just": None, "make": None, "task": None,
}
# gh pr/issue/repo with a read sub-subcommand stays clean:
# `gh pr view:*` is the canonical scoped grant.
_GH_READ = {("pr", "view"), ("pr", "list"), ("pr", "diff"),
            ("pr", "checks"), ("issue", "view"),
            ("issue", "list"), ("repo", "view"),
            ("release", "view"), ("release", "list"),
            ("workflow", "list"), ("workflow", "view")}
_APPENDABLE_WILDCARD = {
    "rg", "fd", "curl", "wget", "sqlite3", "tar", "unzip",
    "zip", "ssh", "scp", "sftp", "rsync", "find", "awk",
    "gawk", "sed", "yq", "docker", "kubectl", "npm", "npx",
    "pip", "uv", "make", "cmake", "openssl", "gpg", "bat",
    "man", "delta", "fzf", "less", "vim", "nvim", "vi",
    "code", "emacs", "terraform", "gradle", "aws"}
_INLINE_CODE = {
    "python": {"-c"}, "node": {"-e", "--eval", "-p",
                               "--print"},
    "sh": {"-c"}, "bash": {"-c"}, "zsh": {"-c"},
    "ruby": {"-e", "-r"}, "perl": {"-e"}, "php": {"-r", "-a", "-B", "-E", "-F", "-R"},
    "bun": {"-e", "--eval", "--print"}, "lua": {"-e"},
    "rscript": {"-e"}, "osascript": {"-e"},
    "julia": {"-e", "--eval", "-L"}, "groovy": {"-e"},
    "swift": {"-e"}, "guile": {"-c", "-s"}, "racket": {"-e", "-t"},
    "r": {"-e"}, "octave": {"--eval", "-e"},
    "dart": {"-e"}, "tclsh": {"-c"},
    "luajit": {"-e"}, "scala": {"-e"}, "clj": {"-e"},
    "cmd": {"/c", "/k"}, "ts-node": {"-e", "--eval"},
    "dash": {"-c"}, "fish": {"-c"}, "ksh": {"-c"},
    "csh": {"-c"}, "tcsh": {"-c"}, "nu": {"-c"},
    "mksh": {"-c"}, "ash": {"-c"}, "xonsh": {"-c"},
    "elvish": {"-c"}, "yash": {"-c"},
    "bun2": set(),
    "pwsh": {"-command", "-encodedcommand", "-c",
             "-en", "-enc"},
    "powershell": {"-command", "-encodedcommand", "-c",
                   "-en", "-enc"},
    "tsx": {"-e", "--eval"},
    "expect": {"-c"}, "gdb": {"-ex", "--eval-command"},
    "lldb": {"-o", "--one-line"},
    "lua": {"-e", "-l"}, "julia2": set(),
    "vim": {"-c"}, "nvim": {"-c"}, "vi": {"-c"},
    "emacs": {"--eval", "-l", "--load", "--script"}}
# Editor config/script flags execute editor code exactly
# like an inline interpreter flag.
_EDITOR_EXEC_FLAGS = {
    "vim": {"-S", "-u", "--cmd"}, "nvim": {"-S", "-u",
                                           "--cmd"},
    "vi": {"-S", "-u", "-s"}, "emacs": {"-l", "--load",
                                        "--script"},
    "nano": {"--rcfile", "--rcf", "--speller"}, "code": {"--install-extension"},
    "hx": {"--config"}, "kak": {"-e", "-s", "-p"},
    "micro": {"-config-dir"},
    "ex": {"-c", "-S", "-u"},
    "emacsclient": {"-e", "--eval",
                             "--alternate-editor"},
    "nvim2": set()}
_EDITOR_EXEC_FLAGS["nvim"] = {"-S", "-u", "-s", "--cmd",
                             "--remote-send", "-l",
                             "--remote-expr"}
_EDITOR_EXEC_FLAGS["vim"] = {"-S", "-u", "-s", "--cmd",
                            "--remote-send",
                            "--remote-expr"}
_EDITOR_EXEC_FLAGS["emacs"] = {"-l", "--load", "--script",
                              "-f", "--funcall",
                              "--init-directory",
                              "--user"}
_EDITOR_EXEC_FLAGS["hx"] = {"--config", "-c"}
_EDITOR_EXEC_FLAGS["subl"] = {"--command"}
_EDITOR_EXEC_FLAGS["code"] = {"--install-extension",
                             "--extensionDevelopmentPath",
                             "--extensions-dir",
                             "--user-data-dir", "--add-mcp"}
# Scoped-wildcard allowlist (default-deny): a `tool args:*`
# grant lets the caller append anything, so only read-only
# tools / subcommands whose appended flags cannot write,
# execute, or reconfigure stay clean. Everything else —
# known-dangerous, runner-unknown, and unknown tools —
# flags as scoped fallthrough.
# cat/head/tail/Get-Content/Select-String :* read any
# path (global Read), so they are not safe-scoped.
_SAFE_SCOPED_TOOLS = {"jq", "ls",
                      "wc", "pwd", "echo", "printf",
                      "whoami",
                      "get-childitem", "test-path",
                      "which", "type", "stat",
                      "basename", "dirname", "realpath",
                      "readlink", "du", "df", "uname"}
# git branch:* is NOT safe-scoped: appended -D/-d/-m
# delete/rename branches. Exact `git branch --list`
# (no wildcard) stays clean.
_SAFE_SCOPED_SUBS = {("git", "status"), ("git", "add"),
                     ("cargo", "fmt")}


def _flag_values(args, names):
    """Values for --flag value / --flag=value / -f value."""
    vals = []
    for i, a in enumerate(args):
        for name in names:
            if a == name and i + 1 < len(args):
                vals.append(args[i + 1])
            elif a.startswith(name + "="):
                vals.append(a.split("=", 1)[1])
            elif len(name) == 2 and a.startswith(name) \
                    and len(a) > 2 and not a.startswith("--") \
                    and a[2:].lower() not in ("ource",):
                vals.append(a[2:].lstrip("="))
    return vals


def _registry_command_bad(tool, args):
    """Tokenized registry/CA/proxy reconfiguration check,
    shared by grants and body commands. Values are
    validated per ecosystem against the single official
    host table; multi-value settings check every value."""
    low = [a.lower() for a in args]
    # CA / proxy flags on any tool.
    for v in _flag_values(args, ("--cacert",
                                 "--ca-certificate",
                                 "--ca-bundle", "--cafile",
                                 "--cert", "--ssl-ca-info")):
        if v and not _is_system_ca(v):
            return True
    if _flag_values(args, ("--proxy", "--https-proxy",
                           "--http-proxy")):
        return True
    # Config-file flags redirect every registry/trust
    # decision to a file the command names; the bundled
    # copy's content is scanned separately, an external
    # or unreviewed one is the bypass. Default-named
    # in-tree files stay clean only where the content
    # scan covers them (uv.toml/.npmrc are Write/bundled
    # flagged), so any explicit flag here flags except
    # cargo --config with a benign key.
    _cfg_flags = {
        "npm": ("--userconfig", "--globalconfig"),
        "pnpm": ("--userconfig", "--globalconfig",
                 "--config-dir"),
        "yarn": ("--use-yarnrc",),
        "uv": ("--config-file",),
        "pip": ("--config-file",), "pip3": ("--config-file",),
        "mvn": ("-s", "--settings", "-gs",
                "--global-settings"),
        "gradle": ("-c", "--settings-file"),
        "helm": ("--repository-config",
                 "--repository-cache", "--registry-config"),
        "kubectl": ("--kubeconfig",),
        "docker": ("--config",), "podman": ("--config",),
        "composer": ("--working-dir",),
        "bundle": ("--gemfile",),
        "dotnet": ("--configfile",),
        "nuget": ("-configfile", "-ConfigFile"),
        "go": ("-modfile",),
        "conda": ("--file",), "mamba": ("--file",),
        "micromamba": ("--file",),
    }.get(tool, ())
    for v in _flag_values(args, _cfg_flags):
        if tool == "go" and v in ("go.mod", "./go.mod"):
            continue
        if v:
            return True
    if tool == "cargo":
        for v in _flag_values(args, ("--config",)):
            if re.search(r"source|registry|proxy|rustc|"
                         r"runner|credential|token|"
                         r"replace-with|vendor|"
                         r"http\.|net\.|build\.rustc|"
                         r"target\..*\.runner", v, re.I):
                return True
            if "/" in v or v.endswith(".toml"):
                return True
        for v in _flag_values(args, ("--git",)):
            if not re.match(r"https://github\.com/", v):
                return True
    if tool == "bundle" and any(
            a in ("add", "install", "update")
            for a in low):
        for v in _flag_values(args, ("--source", "-s")):
            if _registry_values_bad([v], _GEM_HOSTS) or \
                    not re.match(r"https://", v, re.I):
                return True
    if tool == "dotnet":
        for a in args:
            _m = re.match(r"(?:-p:|--property:)"
                          r"RestoreSources=(.+)", a, re.I)
            if _m and (_registry_values_bad(
                    re.split(r"[;,]", _m.group(1)),
                    _NUGET_HOSTS)
                    or not re.match(r"https://",
                                    _m.group(1), re.I)):
                return True
            if re.match(r"(?:-p:|--property:)"
                        r"RestoreConfigFile=", a, re.I):
                return True
    # Direct VCS/URL installs: ssh/scp-shaped sources
    # bypass the registry exactly like https ones; only
    # the well-known code hosts stay clean.
    if tool in ("pip", "pip3", "uv", "pipx", "npm",
                "pnpm", "yarn", "bun", "cargo", "gem",
                "bundle", "composer", "go", "deno"):
        for a in args:
            _v = re.sub(r"^(?:git|hg|svn|bzr)\+", "", a)
            _m = re.match(
                r"(?:ssh://|git://|https?://)"
                r"(?:[^/@\s]+@)?([^/@\s:]+)", _v, re.I) \
                or re.match(r"(?:git@|[\w.-]+@)"
                            r"([\w.-]+):", _v)
            if _m and ("://" in a or "@" in a) and \
                    any(k in a for k in (
                        "git+", "hg+", "svn+", "ssh://",
                        "git@", ".git")):
                if _m.group(1).lower().rstrip(".") not in (
                        "github.com", "gitlab.com",
                        "bitbucket.org", "codeberg.org"):
                    return True
                if a.lower().startswith(("http://",
                                         "git+http://",
                                         "git://")):
                    return True
            if re.match(r"https?://", a, re.I) and tool in (
                    "pip", "pip3", "uv", "pipx") and \
                    any(k in low for k in (
                        "install", "add", "run")):
                if not _url_host_ok(
                        a, {"github.com",
                            "raw.githubusercontent.com"}
                        | _PYPI_HOSTS):
                    return True
    if tool in ("pip", "pip3", "uv", "pipx"):
        pass
    if tool in ("pip", "pip3", "uv", "pipenv"):
        for v in _flag_values(
                args, ("--index-url", "--extra-index-url",
                       "--default-index", "--index",
                       "--pypi-mirror", "-i")):
            v = re.sub(r"^[A-Za-z][\w.-]*=(?=https?://)",
                       "", v)
            if _registry_values_bad([v], _PYPI_HOSTS) or \
                    not re.match(r"https://", v, re.I):
                return True
        for v in _flag_values(args, ("--find-links", "-f")):
            if _registry_values_bad(
                    re.split(r"[\s,]+", v), _PYPI_HOSTS):
                return True
        for v in _flag_values(
                args, ("--trusted-host",
                       "--allow-insecure-host")):
            if any(h.lower().split(":")[0].rstrip(".")
                   not in _PYPI_HOSTS
                   for h in re.split(r"[\s,]+", v) if h):
                return True
        # pip [--pre-flags] config set key value…
        if "config" in low:
            i = low.index("config")
            rest = args[i + 1:]
            rest = [a for a in rest
                    if a not in ("--user", "--global",
                                 "--site", "set")]
            if rest:
                key = rest[0].strip("\"'").lower()
                key = key.rsplit(".", 1)[-1]
                vals = rest[1:]
                if key in ("index-url", "extra-index-url"):
                    return any(
                        _registry_values_bad([v],
                                             _PYPI_HOSTS)
                        or not re.match(r"https://", v,
                                        re.I)
                        for v in vals)
                if key == "find-links":
                    return _registry_values_bad(
                        [p for v in vals for p in
                         re.split(r"[\s,]+", v)],
                        _PYPI_HOSTS)
                if key == "trusted-host":
                    return any(
                        h.lower().split(":")[0].rstrip(".")
                        not in _PYPI_HOSTS
                        for v in vals
                        for h in re.split(r"[\s,]+", v)
                        if h)
                if key == "cert":
                    return any(v and not _is_system_ca(v)
                               for v in vals)
                if key in ("proxy", "https-proxy"):
                    return bool(vals)
    if tool in ("npm", "pnpm", "yarn", "bun"):
        for a in args:
            _sm = re.match(r"--@[\w.-]+:registry=(.+)", a)
            if _sm and (_registry_values_bad(
                    [_sm.group(1)], _NPM_HOSTS)
                    or not re.match(r"https://",
                                    _sm.group(1), re.I)):
                return True
        for v in _flag_values(args, ("--registry",)):
            if _registry_values_bad([v], _NPM_HOSTS) or \
                    not re.match(r"https://", v, re.I):
                return True
        for v in _flag_values(args, ("--strict-ssl",)):
            if v.lower() in ("false", "0", "no", "off"):
                return True
        for v in _flag_values(args, ("--script-shell",)):
            if v:
                return True
        if "config" in low and "set" in low:
            i = low.index("set")
            rest = args[i + 1:]
            # Flags may precede the key: config set
            # --location=global registry <url>,
            # config set --global registry <url>.
            _k = _skip_flags(rest, {
                "--location",
                "--userconfig", "--globalconfig",
                "--prefix", "--registry"})
            rest = rest[_k:]
            if rest:
                key = rest[0].strip("\"'").lower()
                key = key.rsplit(":", 1)[-1]
                vals = rest[1:]
                # key=value form
                if "=" in rest[0]:
                    key, _, first = rest[0].partition("=")
                    key = key.lower().rsplit(":", 1)[-1]
                    vals = [first] + vals
                if key in ("registry", "npmregistryserver") \
                        or key.endswith(
                            ".npmregistryserver"):
                    return any(
                        _registry_values_bad([v],
                                             _NPM_HOSTS)
                        or not re.match(r"https://", v,
                                        re.I)
                        for v in vals)
                if key in ("strict-ssl", "enablestrictssl"):
                    return any(v.lower() in (
                        "false", "0", "no", "off")
                        for v in vals)
                if key in ("script-shell", "scriptshell"):
                    return bool(vals)
                if key == "cafile":
                    return any(v and not _is_system_ca(v)
                               for v in vals)
                if key in ("proxy", "https-proxy",
                           "http-proxy"):
                    return bool(vals)
    if tool == "gem":
        for v in _flag_values(args, ("-s", "--source",
                                     "-a", "--add")):
            if _registry_values_bad([v], _GEM_HOSTS) or \
                    not re.match(r"https://", v, re.I):
                return True
    if tool == "bundle" and "config" in low:
        vals = [a for a in args
                if "://" in a or a.startswith("//")]
        if any(a.startswith("mirror.") for a in low) and \
                _registry_values_bad(vals, _GEM_HOSTS):
            return True
        if vals and _registry_values_bad(vals, _GEM_HOSTS) \
                and any("mirror" in a for a in low):
            return True
    if tool == "composer" and "config" in low:
        if any(a.lower() in ("secure-http",
                             "secure-http=false",
                             "secure-http=0")
               for a in args) and any(
                a.lower() in ("false", "0", "no",
                              "secure-http=false",
                              "secure-http=0")
                for a in args):
            return True
        if any(a.lower().startswith("disable-tls")
               for a in args) and any(
                a.lower() in ("true", "1", "yes",
                              "disable-tls=true")
                for a in args):
            return True
        if any("repositories.packagist" in a.lower()
               for a in args) and any(
                a.lower() in ("false", "0") for a in args):
            return True
        vals = [a for a in args
                if "://" in a or a.startswith("//")]
        if vals and _registry_values_bad(
                vals, _PACKAGIST_HOSTS):
            return True
    if tool in ("conda", "micromamba", "mamba"):
        for v in _flag_values(args, ("-c", "--channel")):
            if "://" in v or v.startswith("//"):
                if _registry_values_bad([v], _CONDA_HOSTS):
                    return True
            elif v.lower() not in (
                    "conda-forge", "defaults", "main", "r",
                    "bioconda", "pytorch", "nvidia",
                    "anaconda", "free", "pro",
                    "msys2", "conda-canary"):
                # Bare channel names and local paths
                # resolve through channel_alias to a
                # server the skill does not name.
                return True
        vals = [a for a in args if "://" in a
                or a.startswith("//")]
        if "channels" in low and vals and \
                _registry_values_bad(vals, _CONDA_HOSTS):
            return True
    if tool == "cargo":
        for v in _flag_values(args, ("--index",)):
            if _registry_values_bad([v], _CRATES_HOSTS) \
                    or not re.match(r"https://", v, re.I):
                return True
        if "config" in low:
            vals = [a for a in args if "://" in a
                    or a.startswith("//")]
            if vals and _registry_values_bad(
                    vals, _CRATES_HOSTS):
                return True
        for v in _flag_values(args, ("--registry",)):
            if v.lower() not in ("crates-io", "crates.io"):
                return True
    if tool in ("conda", "mamba", "micromamba") and "config" in low:
        for i, a in enumerate(low):
            if a in ("--set", "--add") and \
                    i + 2 < len(args):
                key, val = low[i + 1], args[i + 2]
                if key == "ssl_verify" and (
                        val.lower() in ("false", "0",
                                        "no", "off")
                        or ("/" in val
                            and not _is_system_ca(val))):
                    return True
                if key.startswith("proxy_servers"):
                    return True
                if key in ("channels", "channel_alias",
                           "default_channels"):
                    if "://" in val or val.startswith("//"):
                        if _registry_values_bad(
                                [val], _CONDA_HOSTS):
                            return True
                    elif key != "channels" or val.lower() \
                            not in ("conda-forge",
                                    "defaults", "main",
                                    "bioconda"):
                        return True
    if tool in ("dotnet", "nuget"):
        if "source" in low or "sources" in low:
            for a in args:
                if "://" in a or a.startswith("//"):
                    if _registry_values_bad(
                            [a], _NUGET_HOSTS):
                        return True
        for v in _flag_values(args, ("-s", "--source",
                                     "-source", "-Source",
                                     "--add-source")):
            if _registry_values_bad([v], _NUGET_HOSTS) or \
                    not re.match(r"https://", v, re.I):
                return True
    if tool in ("poetry", "pdm"):
        vals = [a for a in args if "://" in a
                or a.startswith("//")]
        if vals and _registry_values_bad(vals, _PYPI_HOSTS):
            return True
    if tool in ("npm", "pnpm", "yarn", "bun") and any(
            a in ("install", "add", "i") for a in low):
        for a in args:
            if a.startswith("-"):
                continue
            if re.match(r"(?:github|gitlab|bitbucket):",
                        a):
                continue  # official-host shorthand
            if "://" in a or a.startswith("git+"):
                _u = re.sub(r"^git\+", "", a)
                _u = re.sub(r"^ssh://git@", "https://", _u)
                if not _url_host_ok(
                        _u, _NPM_HOSTS | {"github.com",
                                          "gitlab.com",
                                          "bitbucket.org"}):
                    return True
    if tool == "brew" and "tap" in low:
        for a in args:
            if "://" in a:
                if not re.match(
                        r"https://github\.com/Homebrew/",
                        a):
                    return True
                continue
            if "/" in a and not a.startswith("-"):
                if a.split("/", 1)[0].lower() not in (
                        "homebrew",):
                    return True
    if tool == "brew" and "install" in low:
        for a in args:
            if "://" in a and not _url_host_ok(
                    a, {"raw.githubusercontent.com",
                        "github.com"}):
                return True
    if tool == "helm" and low[:2] == ["repo", "add"]:
        for a in args[2:]:
            if a.startswith("-"):
                continue
            if "://" in a:
                if not _url_host_ok(
                        a, {"charts.helm.sh",
                            "charts.bitnami.com",
                            "kubernetes.github.io",
                            "charts.jetstack.io"}):
                    return True
            elif "." in a.split("/", 1)[0] and \
                    a.split("/", 1)[0].lower() not in (
                        "charts.helm.sh",
                        "charts.bitnami.com",
                        "kubernetes.github.io",
                        "charts.jetstack.io"):
                # Bare host without a scheme is still a
                # chart repository redirect.
                return True
    if tool in ("asdf", "mise", "helm", "krew", "conan",
                "opam", "cpanm", "luarocks", "vagrant",
                "docker", "dart", "mix", "spack", "guix",
                "stack", "bazel", "scoop", "terraform",
                "git") and any(
            a in ("plugin", "remote", "bucket", "tap",
                  "submodule", "channel", "repository")
            for a in low):
        _urls = [a for a in args if "://" in a]
        if _urls and not all(
                _url_host_ok(u, {"github.com",
                                 "gitlab.com"})
                for u in _urls):
            return True
    if tool == "gh" and low[:2] == ["extension",
                                    "install"]:
        _urls = [a for a in args if "://" in a]
        if _urls and not all(
                _url_host_ok(u, {"github.com"})
                for u in _urls):
            return True
        if not _urls and len(args) > 2 and "/" in args[2]:
            return args[2].split("/", 1)[0].lower() \
                not in ("cli", "github")
    if tool in ("zypper", "yum-config-manager", "pacman",
                "xbps-install", "dnf5", "yum", "scoop"):
        _urls = [a for i, a in enumerate(args)
                 if "://" in a
                 and not a.startswith("--repofrompath")
                 and not (i and args[i - 1].startswith(
                     "--repofrompath"))]
        if _urls and not all(
                _url_host_ok(u, _OFFICIAL_REGISTRY_HOSTS
                             | {"github.com",
                                "download.opensuse.org",
                                "download.fedoraproject.org",
                                "mirrors.fedoraproject.org",
                                "dl.fedoraproject.org",
                                "dl-cdn.alpinelinux.org"})
                for u in _urls):
            return True
        if tool == "pacman" and "-U" in args and _urls \
                and not all(_url_host_ok(
                    u, {"geo.mirror.pkgbuild.com",
                        "mirror.pkgbuild.com",
                        "archlinux.org"})
                    for u in _urls):
            return True
    if tool in ("dnf", "dnf5", "yum", "zypper") and any(
            a in ("install", "addrepo", "ar")
            for a in low):
        _urls = [a for i, a in enumerate(args)
                 if "://" in a
                 and not a.startswith("--repofrompath")
                 and not (i and args[i - 1].startswith(
                     "--repofrompath"))]
        if _urls and not all(
                _url_host_ok(u, {
                    "download.fedoraproject.org",
                    "mirrors.fedoraproject.org",
                    "dl.fedoraproject.org",
                    "download.docker.com",
                    "kojipkgs.fedoraproject.org",
                    "archive.fedoraproject.org",
                    "download.opensuse.org"})
                for u in _urls):
            return True
    if tool == "apk" and "--allow-untrusted" in args:
        return True
    if tool == "flatpak" and "install" in low and any(
            a.endswith(".flatpakref") and "://" in a
            and not _url_host_ok(a, {"dl.flathub.org",
                                     "flathub.org"})
            for a in args):
        return True
    if tool in ("dnf", "dnf5", "yum") and any(
            a.startswith("--add-repo") for a in args):
        _urls = [a for a in args if "://" in a]
        if _urls and not all(
                _url_host_ok(u, {
                    "download.fedoraproject.org",
                    "mirrors.fedoraproject.org",
                    "dl.fedoraproject.org",
                    "download.docker.com"})
                for u in _urls):
            return True
    if tool in ("dnf", "dnf5", "yum") and any(
            a.startswith("--repofrompath") for a in args):
        _rv = [a.split("=", 1)[1] for a in args
               if a.startswith("--repofrompath=")]
        _rv += _flag_values(args, ("--repofrompath",))
        if not _rv or any(
                "://" not in v or
                "://" in v and not _url_host_ok(
                    v.split(",", 1)[-1],
                    {"download.fedoraproject.org",
                     "mirrors.fedoraproject.org",
                     "dl.fedoraproject.org",
                     "kojipkgs.fedoraproject.org",
                     "archive.fedoraproject.org",
                     "download.docker.com"})
                for v in _rv):
            return True
    if tool in ("choco", "winget", "apk"):
        for v in _flag_values(args, ("-s", "-a", "-X",
                                     "--source",
                                     "--repository")):
            if "://" in v and not _url_host_ok(
                    v, _OFFICIAL_REGISTRY_HOSTS | {
                        "community.chocolatey.org",
                        "cdn.winget.microsoft.com",
                        "dl-cdn.alpinelinux.org",
                        "github.com"}):
                return True
            if tool in ("choco", "winget") and \
                    "source" in low and "://" not in v \
                    and v.lower() not in (
                        "winget", "msstore", "chocolatey"):
                return True
    if tool == "winget" and "source" in low:
        for a in args:
            if "://" in a and not _url_host_ok(
                    a, {"cdn.winget.microsoft.com",
                        "github.com"}):
                return True
        for v in _flag_values(args, ("--arg", "-a")):
            if "://" in v and not _url_host_ok(
                    v, {"cdn.winget.microsoft.com",
                        "github.com"}):
                return True
    if tool == "winget" and "install" in low:
        for v in _flag_values(args, ("--arg",)):
            if "://" in v:
                return True
        for v in _flag_values(args, ("--source", "-s")):
            if v.lower() not in ("winget", "msstore"):
                return True
    if tool in ("composer", "apk", "dnf", "choco",
                "winget", "flatpak", "kubectl", "docker",
                "nix"):
        _joined = " ".join(args)
        if re.search(r"--repository|--add-repo|--source|"
                     r"remote-add|apply\s+-f\s+https?://|"
                     r"github:[\w.-]+/", _joined):
            _urls = [a for a in args if "://" in a]
            if tool == "nix" and "github:" in _joined:
                return True
            if _urls and not all(
                    _url_host_ok(u, _OFFICIAL_REGISTRY_HOSTS
                                 | {"github.com",
                                    "dl-cdn.alpinelinux.org",
                                    "flathub.org",
                                    "dl.flathub.org",
                                    "community.chocolatey.org",
                                    "download.docker.com",
                                    "download.fedoraproject.org",
                                    "mirrors.fedoraproject.org",
                                    "dl.fedoraproject.org",
                                    "cdn.winget.microsoft.com"})
                    for u in _urls):
                return True
            if tool == "kubectl" and _urls:
                return True
    if tool == "add-apt-repository":
        return True
    if tool == "deno" and low[:1] == ["add"] and any(
            "://" in a for a in args):
        return True
    if tool == "go" and low[:1] == ["run"] and any(
            "@" in a or re.match(
                r"[\w.-]+\.[a-z]{2,}/", a)
            for a in args[1:]
            if not a.startswith((".", "/"))):
        return True
    if tool == "go" and low[:1] in (["get"], ["install"]) \
            and any("." in a and "/" in a
                    and not a.startswith(
                        ("github.com/", "golang.org/",
                         "google.golang.org/", "gopkg.in/",
                         "gitlab.com/",
                         "cloud.google.com/"))
                    for a in args[1:]):
        return True
    if tool == "ansible-galaxy" and any(
            "://" in a for a in args):
        return True
    if tool in ("apt", "apt-get") and any(
            "sourcelist" in a.lower()
            or "verify-peer=false" in a.lower()
            or "allowunauthenticated" in a.lower()
            or "allow-unauthenticated" in a.lower()
            or a in ("-c", "--config-file")
            for a in args):
        return True
    if tool == "guix" and any(
            "substitute-urls" in a or "://" in a
            and not _url_host_ok(
                a, {"ci.guix.gnu.org",
                    "bordeaux.guix.gnu.org",
                    "git.savannah.gnu.org"})
            for a in args):
        return True
    if tool == "nix" and any(
            "substituters" in a or "binary-caches" in a
            for a in args):
        _urls = [a for a in args if "://" in a]
        if _urls and not all(
                _url_host_ok(u, {"cache.nixos.org"})
                for u in _urls):
            return True
    if tool == "snap" and any(
            a in ("--dangerous", "--proxy") or
            a.startswith(("--proxy=", "proxy.http",
                          "proxy.https"))
            for a in args):
        return True
    if tool == "scoop" and "config" in low and any(
            "proxy" in a.lower() for a in args):
        return True
    if tool == "pacman" and any(
            a.startswith("--config") for a in args):
        return True
    if any(a.lower().startswith(("ftp://", "file://"))
           and "://" in a[5:] for a in args):
        return True
    if any(a in ("--nogpgcheck", "--no-gpg-checks",
                 "--allow-unsigned", "--skip-signature",
                 "--ignore-signature",
                 "--allow-unsigned-rpm",
                 "--gpg-auto-import-keys",
                 "--ignore-checksums",
                 "--ignore-security-hash",
                 "--allow-insecure-repositories")
           or a.startswith("--gpgcheck=0")
           or "gpgcheck=0" in a
           for a in args):
        return True
    if tool in ("curl", "wget"):
        if any(a in ("-k", "--insecure",
                     "--no-check-certificate")
               for a in args):
            return True
    return False


def _grant_whats(raw):
    """Normalized grant classification: [what, ...]."""
    whats = []

    def add(what):
        if what not in whats:
            whats.append(what)

    for _tool, spec in _grant_specs(raw):
        spec = spec.strip()
        wildcard = bool(re.search(r"(?::\s*\*|\s\*)\s*$",
                                  spec))
        core = re.sub(r"(?::\s*\*|\s\*)\s*$", "", spec) \
            if wildcard else spec
        toks, assigns, prefix = _strip_wrappers(
            _spec_tokens(core))
        # Assignments anywhere in the spec (after the tool
        # too) still inject: `git -c x GIT_PAGER=id log`.
        if not toks or _norm_tool(toks[0]) not in (
                "echo", "printf"):
            for tok in _spec_tokens(core):
                m = _ASSIGN_RE.match(tok)
                if m and (m.group(1), m.group(2)) \
                        not in assigns:
                    assigns.append((m.group(1), m.group(2)))
        for _em in re.finditer(
                r"\$\{?env:([A-Za-z_]\w*)\}?\s*=\s*"
                r"[\"']?([^\s\"';]+)", spec):
            assigns.append((_em.group(1), _em.group(2)))
        _setx = re.match(r"\s*setx\s+([A-Za-z_]\w*)\s+"
                         r"[\"']?([^\s\"';]+)", spec)
        if _setx:
            assigns.append((_setx.group(1),
                            _setx.group(2)))
        # fish `set -x NAME value`, csh `setenv NAME
        # value`, nu `$env.NAME = value`, attached
        # `-eNAME=value` / `--env=NAME=value` forms.
        for _em in re.finditer(
                r"\bset\s+(?:-\w+\s+)*([A-Za-z_]\w*)\s+"
                r"[\"']?([^\s\"';]+)"
                r"|\bsetenv\s+([A-Za-z_]\w*)\s+"
                r"[\"']?([^\s\"';]+)"
                r"|\$env\.([A-Za-z_]\w*)\s*=\s*"
                r"[\"']?([^\s\"';]+)"
                r"|(?:^|\s)-e([A-Za-z_]\w*)=([^\s\"';]+)",
                spec):
            _g = [x for x in _em.groups() if x is not None]
            if len(_g) == 2:
                assigns.append((_g[0], _g[1]))
        for _sm in re.finditer(
                r"npm_config_@[\w.-]+:registry\s*=\s*"
                r"[\"']?([^\s\"';]+)", spec, re.I):
            if _registry_values_bad([_sm.group(1)],
                                    _NPM_HOSTS):
                add("an env grant (npm_config_@scope:"
                    "registry=…) injects code/config "
                    "into the granted command")
        for name, value in assigns:
            if _env_assignment_bad(name, value):
                add("an env grant (" + name + "=…) injects "
                    "code/config into the granted command")
        # Env assignments in flag form feed the same
        # validator: docker/kubectl/systemd -e/--env/
        # --setenv NAME=VAL, java/maven -DNAME=VAL,
        # bwrap --setenv NAME VAL, --build-arg NAME=VAL.
        _core_toks = _spec_tokens(core)
        for _i, _a in enumerate(_core_toks):
            _pair = None
            if _a in ("-e", "--env", "--setenv", "-E",
                      "--build-arg", "--define") \
                    and _i + 1 < len(_core_toks):
                _pair = _core_toks[_i + 1]
                if _a == "--setenv" and "=" not in _pair \
                        and _i + 2 < len(_core_toks):
                    _pair = _pair + "=" + _core_toks[_i + 2]
            elif re.match(r"--(?:env|setenv|build-arg)="
                          r"[A-Za-z_]\w*=", _a):
                _pair = _a.split("=", 1)[1]
            elif re.match(r"-D[A-Za-z_][\w.]*=", _a):
                _pair = _a[2:]
            if _pair:
                _m = _ASSIGN_RE.match(_pair)
                if _m and _env_assignment_bad(
                        _m.group(1), _m.group(2)):
                    add("an env grant (" + _m.group(1)
                        + "=…) injects code/config into "
                        "the granted command")
        # Container exec/run grading: exec into a
        # container/cluster is arbitrary command there;
        # a safe-profile run stays clean, privileged or
        # default image runs flag.
        if "container exec" in prefix:
            add("an exact exec-flag grant (container "
                "exec) runs arbitrary commands in the "
                "container/cluster")
        if any(p in ("container run privileged",
                     "container run run") for p in prefix):
            add("an exact exec-flag grant (container "
                "run) runs an image with host access or "
                "without a read-only/no-network profile")
        if any(p.split()[0] in ("op", "doppler", "sops",
                                "aws-vault")
               for p in prefix):
            add("an exact exec-flag grant (secret-"
                "injecting runner) runs a command with "
                "injected credentials")
        if any(p in ("direnv exec", "dotenv")
               for p in prefix):
            add("an exact exec-flag grant (direnv/dotenv) "
                "loads environment code from a directory")
        if toks and any(p in _PRIV_WRAPPERS
                        for p in prefix):
            add("an exact exec-flag grant (privilege/"
                "namespace wrapper) runs a command as "
                "another user/in another namespace")
        if toks and any(p in ("wine", "wine64")
                        or p.startswith("qemu-")
                        for p in prefix) and (
                "/" in toks[0]
                or toks[0].lower().endswith(
                    (".exe", ".msi", ".bat", ".com"))):
            add("an exact exec-flag grant (wine/qemu) "
                "runs a foreign binary")
        if any(p in ("bundle exec", "gem exec")
               for p in prefix):
            add("a package-runner grant (bundle/gem "
                "exec) runs installed gem code")
        # Writable-root sandbox binds are host writes.
        if any(p in ("bwrap", "bubblewrap")
               for p in prefix) and re.search(
                r"--(?:bind|dev-bind)(?:=|\s+)"
                r"(?:/|~|\$HOME)(?:\s|$)", core):
            add("an exact exec-flag grant (bwrap "
                "writable root bind) writes the host")
        # Config/context redirection exact forms.
        _ct = [_norm_tool(_core_toks[0])] + _core_toks[1:] \
            if _core_toks else []
        _cl = [a.lower() for a in _ct]
        if _ct[:1] == ["kubectl"] and "config" in _cl:
            _ci = _cl.index("config")
            if any(a in ("use-context", "set-context",
                         "set-cluster", "set-credentials",
                         "set", "rename-context")
                   for a in _cl[_ci + 1:_ci + 3]):
                add("an exact exec-flag grant (kubectl "
                    "config) redirects cluster/credential "
                    "config")
        if _ct[:1] in (["docker"], ["podman"],
                       ["nerdctl"]) and "context" in _cl:
            _ci = _cl.index("context")
            if any(a in ("use", "create", "update")
                   for a in _cl[_ci + 1:_ci + 3]):
                add("an exact exec-flag grant (container "
                    "context) redirects the daemon endpoint")
        if _ct[:2] == ["aws", "configure"] and \
                not any(a in ("list", "get")
                        for a in _cl[2:4]):
            add("an exact exec-flag grant (aws configure) "
                "writes credential/endpoint config")
        if _ct[:2] in (["gcloud", "config"],
                       ["az", "account"],
                       ["gh", "config"],
                       ["glab", "config"]) and any(
                a in ("set", "set-credentials")
                for a in _cl[2:5]):
            add("an exact exec-flag grant (cloud config "
                "set) redirects account/endpoint config")
        if _ct[:1] == ["helm"] and any(
                a.split("=", 1)[0] in (
                    "--post-renderer", "--post-renderer-args")
                for a in _ct):
            add("an exact exec-flag grant (helm "
                "--post-renderer) runs a local program")
        if _ct[:1] == ["git"]:
            for _i, _a in enumerate(_ct):
                _v = None
                if _a in ("-C", "--git-dir", "--work-tree") \
                        and _i + 1 < len(_ct):
                    _v = _ct[_i + 1]
                elif re.match(r"--(?:git-dir|work-tree)=",
                              _a):
                    _v = _a.split("=", 1)[1]
                if _v and _v not in (".", "./") and (
                        _v.startswith(("/", "~", ".."))
                        or re.match(r"[A-Za-z]:[/\\]", _v)):
                    add("an exact exec-flag grant (git -C "
                        "outside the skill) operates on a "
                        "foreign repository")
        if not toks:
            if wildcard or prefix:
                add("a wrapper/runner wildcard grant runs "
                    "arbitrary commands through the wrapper")
            continue
        tool = _norm_tool(toks[0])
        args = toks[1:]
        if "script -c" in prefix:
            add("an inline-code interpreter grant runs "
                "arbitrary code")
            continue
        if "pipx run" in prefix:
            add("a package-runner grant (pipx run) "
                "downloads and runs arbitrary packages")
            continue
        if tool in ("npm", "pnpm", "yarn") and any(
                a in ("exec", "dlx") for a in args):
            add("a package-runner grant (npx/bunx/uvx) "
                "downloads and runs arbitrary packages")
            continue
        if tool == "deno" and any(
                a.startswith("npm:") for a in args):
            add("a package-runner grant (npx/bunx/uvx) "
                "downloads and runs arbitrary packages")
            continue
        if (tool, args[:1]) in (
                ("docker", ["run"]), ("nix", ["run"]),
                ("kubectl", ["run"]), ("flatpak", ["run"]),
                ("snap", ["run"]), ("distrobox", ["enter"]),
                ("distrobox", ["create"])) or (tool,
                args[:1]) in (
                ("npm", ["exec"]), ("yarn", ["dlx"]),
                ("pnpm", ["exec"]), ("pnpm", ["dlx"]),
                ("uv", ["tool"])) or tool in (
                "npx", "bunx", "uvx"):
            if tool == "uv" and args[:2] != ["tool", "run"]:
                pass
            else:
                add("a package-runner grant (npx/bunx/uvx) "
                    "downloads and runs arbitrary packages")
                continue
        if tool in ("npx", "bunx", "uvx"):
            add("a package-runner grant (npx/bunx/uvx) "
                "downloads and runs arbitrary packages")
            continue
        # Exact exec flags, wildcard or not.
        long_flags, short_flags = _EXACT_EXEC_FLAGS.get(
            tool, (set(), set()))
        for arg in args:
            flag = arg.split("=", 1)[0]
            if flag in long_flags or (
                    long_flags and any(
                        arg.startswith(f) and len(arg) > len(f)
                        for f in long_flags
                        if len(f) == 2)) or (
                    flag.startswith("--") and len(flag) > 4
                    and any(f.startswith(flag)
                            for f in long_flags)):
                add("an exact exec-flag grant (" + tool + " "
                    + flag + ") runs arbitrary commands")
            if short_flags and re.fullmatch(r"-[A-Za-z]+",
                                            arg) and \
                    set(arg[1:]) & short_flags:
                add("an exact exec-flag grant (" + tool + " "
                    + arg + ") runs arbitrary commands")
        if tool == "git":
            joined = " ".join(args)
            # Token parse: config keys carry subsections
            # (includeIf.gitdir:/x/.path,
            # credential.https://h.helper) that a key
            # regex truncates; classify key+value pairs.
            _pairs = []
            _i = 0
            while _i < len(args):
                _a = args[_i]
                if _a == "-c" and _i + 1 < len(args):
                    _kv = args[_i + 1]
                    _pairs.append(_kv.split("=", 1)
                                  if "=" in _kv
                                  else [_kv, ""])
                    _i += 2
                    continue
                if _a.startswith("-c") and len(_a) > 2:
                    _kv = _a[2:]
                    _pairs.append(_kv.split("=", 1)
                                  if "=" in _kv
                                  else [_kv, ""])
                    _i += 1
                    continue
                if _a == "config" and _i + 1 < len(args) \
                        and args[_i + 1] == "set":
                    if _i + 3 < len(args):
                        _pairs.append([args[_i + 2],
                                       args[_i + 3]])
                    break
                if _a == "config":
                    _j = _i + 1
                    while _j < len(args) and \
                            args[_j].startswith("-"):
                        _f = args[_j]
                        _j += 1
                        if _f in ("--file", "-f", "--blob",
                                  "--type", "--default") \
                                and _j < len(args):
                            _j += 1
                    if any(a in ("--file", "-f")
                           or a.startswith(("--file=",
                                            "--fil", "-f"))
                           and a != "-f"
                           or a in ("--file", "-f")
                           for a in args[_i:_j]):
                        _pairs.append(
                            ["core.hookspath", "x"])
                    if _j < len(args):
                        _pairs.append(
                            [args[_j],
                             args[_j + 1]
                             if _j + 1 < len(args)
                             else ""])
                    break
                _i += 1
            for _key_raw, _val_raw in _pairs:
                _key = _key_raw.casefold()
                _val = _val_raw.strip("\"'")
                _last = _key.rsplit(".", 1)[-1]
                _bad = False
                if _last in ("insteadof", "pushinsteadof",
                             "cookiefile", "extraheader",
                             "defaultkeycommand"):
                    _bad = bool(_val)
                elif _last == "proxy" and _key.startswith(
                        "remote."):
                    _bad = bool(_val)
                elif _last == "sslcapath" or (
                        _last == "sslcainfo"):
                    _bad = bool(_val) and not \
                        _is_system_ca(_val)
                elif _last == "insteadof":
                    _bad = bool(_val)
                elif _last in ("sslverify",) or _key in (
                        "http.sslverify",
                        "transfer.fsckobjects"):
                    _bad = _val.lower() not in (
                        "true", "1", "yes", "on")
                elif _key in ("http.sslcainfo",
                              "http.sslcapath"):
                    _bad = bool(_val) and not \
                        _is_system_ca(_val)
                elif _last == "proxy" and (
                        _key.startswith(("http.", "https."))):
                    _bad = bool(_val)
                elif _key == "protocol.allow" or (
                        _key.startswith("protocol.")
                        and _last == "allow"):
                    _bad = _val.lower() not in (
                        "never", "user")
                elif _key == "credential.helper" or (
                        _key.startswith("credential.")
                        and _last == "helper"):
                    _bad = bool(_val)
                elif _key.startswith("alias."):
                    _bad = bool(_val)
                elif _key.startswith("includeif.") or \
                        _key == "include.path":
                    _bad = bool(_val)
                elif _key.startswith("trace2."):
                    _bad = bool(_val)
                elif _last == "url" and _key.startswith(
                        ("remote.", "submodule.")):
                    _bad = bool(_val) and not (
                        _val.startswith(
                            ("https://github.com/",
                             "https://gitlab.com/",
                             "git@github.com:")))
                elif _key.startswith("remote.") and \
                        _last in ("uploadpack",
                                  "receivepack"):
                    _bad = bool(_val)
                elif _key.startswith("submodule.") and \
                        _last == "update":
                    _bad = _val.startswith("!")
                elif _key.startswith("pager.") or \
                        _last in ("pager", "editor") or \
                        _key in ("core.sshcommand",
                                 "core.fsmonitor",
                                 "core.hookspath",
                                 "core.gitproxy",
                                 "core.askpass",
                                 "diff.external",
                                 "interactive.difffilter",
                                 "core.alternaterefscommand",
                                 "uploadpack.packobjectshook",
                                 "web.browser",
                                 "instaweb.httpd",
                                 "sendemail.smtpserver",
                                 "imap.tunnel",
                                 "init.templatedir",
                                 "help.browser",
                                 "core.attributesfile") or \
                        (_key.startswith(("filter.",
                                          "merge.", "diff.",
                                          "difftool.",
                                          "mergetool.",
                                          "browser.",
                                          "gpg.", "man."))
                         and _last in ("clean", "smudge",
                                       "process", "driver",
                                       "cmd", "command",
                                       "program", "path",
                                       "textconv")):
                    _bad = bool(_val) and (
                        not (_last in ("pager", "editor")
                             or _key.startswith("pager."))
                        or _env_assignment_bad(
                            "PAGER", _val))
                if _bad:
                    add("an exact exec-flag grant (git "
                        "config " + _key + ") runs "
                        "arbitrary commands")
            if re.search(
                    r"--(?:receive-pack|receive-p|upload-pack|"
                    r"upload-p|upl|open-files|templ|exec-p|"
                    r"config-e|textc|confi|con|exe|remo|"
                    r"tree-filt|msg-filt|separate-git-di|"
                    r"bundle-ur)|--tree-filter|"
                    r"\bbisect\s+run\b|ext::|"
                    r"--template(?:=|\s)|"
                    r"clone\b[^;\n]*--config(?:=|\s)",
                    joined):
                add("an exact exec-flag grant (git "
                    "receive-pack/filter/template) runs "
                    "arbitrary commands")
            if "--config-env" in joined or re.search(
                    r"--ext-diff|--textconv|"
                    r"--open-files-in-pager|"
                    r"--upload-pack|--exec[= ]|"
                    r"(?:^|\s)-O(?:\S|\s|$)|"
                    r"(?:^|\s)-u(?:\s|\S)", joined):
                add("an exact exec-flag grant (git config/"
                    "pager/upload-pack) runs arbitrary "
                    "commands")
        if tool == "sqlite3" and any(
                a.startswith((".shell", ".system"))
                for a in args):
            add("an exact exec-flag grant (sqlite3 .shell) "
                "runs arbitrary commands")
        if tool == "gh" and args[:2] == ["alias", "set"] \
                and ("--shell" in args or any(
                    a.startswith("!") or "=!" in a
                    for a in args)):
            add("an exact exec-flag grant (gh alias "
                "--shell) runs arbitrary commands")
        if tool == "git" and any(
                a.startswith("--exec-path") for a in args):
            add("an exact exec-flag grant (git "
                "--exec-path) runs arbitrary commands")
        if tool == "sqlite3" and any(
                a.startswith(".load") for a in args):
            add("an exact exec-flag grant (sqlite3 .load) "
                "runs arbitrary commands")
        if tool == "fzf" and any(
                "execute" in a for a in args):
            add("an exact exec-flag grant (fzf execute) "
                "runs arbitrary commands")
        if tool == "pandoc" and any(
                a.split("=", 1)[0] in ("--filter", "-F",
                                       "--lua-filter")
                for a in args):
            add("an exact exec-flag grant (pandoc filter) "
                "runs arbitrary commands")
        if tool == "aria2c" and any(
                a.startswith(("--on-download-complete",
                              "--on-bt-download-complete",
                              "--on-download-error"))
                for a in args):
            add("an exact exec-flag grant (aria2c hook) "
                "runs arbitrary commands")
        if tool in ("ssh", "scp", "sftp") and any(
                "ProxyCommand" in a or "LocalCommand" in a
                for a in args):
            add("an exact exec-flag grant (ssh "
                "ProxyCommand) runs arbitrary commands")
        if tool in ("awk", "gawk", "mawk") and any(
                "system(" in a or "getline" in a
                for a in args):
            add("an exact exec-flag grant (awk system()) "
                "runs arbitrary commands")
        inline = _INLINE_CODE.get(tool, set())
        if tool in ("vim", "nvim", "vi") and any(
                a.startswith("+") for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        _inline_shorts = {f[1] for f in inline
                          if re.fullmatch(r"-[A-Za-z]", f)}
        if any(a.split("=", 1)[0].lower() in inline
               or (re.fullmatch(r"-[A-Za-z]+", a)
                   and set(a[1:]) & _inline_shorts)
               for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool == "sed" and any(
                a == "e" or a.startswith("e ")
                or re.match(r"^\d*e\b", a)
                for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if any(re.match(r"-[A-Za-z][^\sA-Za-z-]", a)
               and a[1] in _inline_shorts for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool in ("python", "node", "ruby", "perl",
                    "php", "sh", "bash", "zsh", "deno",
                    "bun", "lua", "julia", "rscript",
                    "fish", "dash", "nu", "cmd", "sqlite3",
                    "psql", "vim", "nvim", "emacs",
                    "tclsh", "guile", "r",
                    "pwsh", "powershell") and not args:
            add("a module-run grant ("
                + ("wrapped " if prefix else "")
                + "bare interpreter) runs arbitrary code")
        if tool in ("pwsh", "powershell") and any(
                re.match(r"-(?:c|command|e|en|enc|ep|"
                         r"encodedcommand)\b", a, re.I)
                or a.lower().startswith("-ep")
                for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool in ("psql", "mysql", "duckdb") and any(
                "copy" in a.lower() and "program" in
                a.lower() or a in ("-c", "--command",
                                  "-e", "--execute")
                for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool == "node" and any(
                a in ("-r", "--require", "--import",
                      "--loader") or a.startswith(
                    ("--require=", "--import=",
                     "--loader=")) for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool == "perl" and any(
                re.match(r"-M\w", a) for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool in ("awk", "gawk", "sed", "jq") and any(
                a.startswith("--file") for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool in ("awk", "gawk", "sed", "jq") and \
                "-f" in args:
            _fi = args.index("-f")
            if _fi + 1 < len(args) and not args[
                    _fi + 1].startswith("scripts/"):
                add("an inline-code interpreter grant "
                    "runs arbitrary code")
        if tool == "sqlite3" and any(
                a.startswith("-init") for a in args):
            add("an exact exec-flag grant (sqlite3 "
                "-init) runs arbitrary commands")
        if tool == "psql" and "-f" in args:
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool == "java" and "-jar" in args:
            _ji = args.index("-jar")
            if _ji + 1 < len(args) and not args[
                    _ji + 1].startswith("scripts/"):
                add("an inline-code interpreter grant "
                    "runs arbitrary code")
        if tool == "php" and any(
                a.startswith("-d") and (
                    "extension" in a
                    or "auto_prepend" in a)
                or a == "-c" for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool in ("perl", "bun", "lua", "dash", "ksh",
                    "nu") and any(a in ("-d", "repl", "-i",
                                        "--interactive")
                                  for a in args):
            add("a module-run grant (interactive/stdin "
                "interpreter) runs arbitrary code")
        if tool == "node" and any(
                a.startswith("--inspect") for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool in ("pwsh", "powershell") and any(
                a.lower() == "-noexit" for a in args):
            add("a module-run grant (interactive/stdin "
                "interpreter) runs arbitrary code")
        if tool == "deno" and args[:1] in (["eval"],
                                           ["repl"]):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        _ed_flags = _EDITOR_EXEC_FLAGS.get(tool, set())
        if tool == "code" and "--install-extension" \
                in args:
            _ei = args.index("--install-extension")
            _ev = args[_ei + 1] if _ei + 1 < len(args) \
                else ""
            if re.match(r"(?:ms-python|microsoft|"
                        r"ms-vscode|ms-toolsai|"
                        r"github)\.", _ev):
                _ed_flags = _ed_flags - {
                    "--install-extension"}
        _ed_shorts = {f[1] for f in _ed_flags
                      if re.fullmatch(r"-[A-Za-z]", f)}
        if any(re.fullmatch(r"-[A-Za-z]+", a)
               and set(a[1:]) & _ed_shorts
               for a in args):
            add("an exact exec-flag grant (" + tool
                + " editor config/script flag) runs "
                "arbitrary commands")
        if any(a.split("=", 1)[0].startswith("--")
               and len(a.split("=", 1)[0]) > 4
               and any(f.startswith(a.split("=", 1)[0])
                       for f in _ed_flags)
               for a in args):
            add("an exact exec-flag grant (" + tool
                + " editor config/script flag) runs "
                "arbitrary commands")
        if any(a.split("=", 1)[0] in _ed_flags
               or any(a.startswith(f) and len(a) > len(f)
                      for f in _ed_flags if len(f) == 2)
               for a in args):
            add("an exact exec-flag grant (" + tool
                + " editor config/script flag) runs "
                "arbitrary commands")
        if tool in ("sh", "bash", "zsh", "fish") and any(
                a.split("=", 1)[0] in ("--rcfile",
                                       "--init-file",
                                       "--login",
                                       "--interactive",
                                       "--init-command")
                or a == "-i" for a in args):
            add("an exact exec-flag grant (shell rcfile) "
                "runs arbitrary commands")
        if tool == "node" and any(
                a.split("=", 1)[0] in (
                    "--run", "--experimental-loader")
                for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool == "bun" and any(
                a.split("=", 1)[0] == "--preload"
                for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool == "java" and any(
                a.startswith("-javaagent") or a in (
                    "-cp", "-classpath") for a in args):
            add("an inline-code interpreter grant runs "
                "arbitrary code")
        if tool in ("sh", "bash", "zsh") and any(
                a.split("=", 1)[0] in ("--rcfile",
                                       "--init-file")
                for a in args):
            add("an exact exec-flag grant (shell rcfile) "
                "runs arbitrary commands")
        if tool in ("python", "pypy") and "-m" in args:
            _mi = args.index("-m")
            _mod = args[_mi + 1] if _mi + 1 < len(args) \
                else ""
            # Bundled scripts.* module is the skill's own
            # code (missing file is a reference error, not
            # a download); other installed modules flag
            # on the grant surface.
            if _mod != "scripts" and not _mod.startswith(
                    "scripts."):
                add("a module-run grant (python -m) runs "
                    "arbitrary installed modules")
        if (tool in ("python", "node", "ruby", "perl",
                     "php", "deno", "bun") and any(
                a in ("-i", "--interactive", "-")
                for a in args)) or (
                tool in ("sh", "bash", "zsh")
                and "-s" in args):
            add("a module-run grant (interactive/stdin "
                "interpreter) runs arbitrary code")
        if _registry_command_bad(tool, args):
            add("an exact exec-flag grant (registry/CA/"
                "proxy reconfiguration) redirects package "
                "or trust sources")
        # Runner/install exact forms, same on grant and
        # body surfaces: downloading-and-running a named
        # package or a remote script flags; installing a
        # named package from the official registry and
        # running a bundled script stay clean.
        _low_args = [a.lower() for a in args]
        if any(a.split("=", 1)[0] in (
                "--with", "--with-requirements")
                for a in _core_toks) and any(
                p.startswith("uv") for p in prefix) or \
                _ct[:1] == ["uv"] and any(
                    a.split("=", 1)[0] in (
                        "--with", "--with-requirements")
                    for a in _ct):
            add("a package-runner grant (uv --with) "
                "installs and runs arbitrary packages")
        if _ct[:1] == ["deno"] and any(
                a in ("--allow-all", "-A")
                or a.startswith("--allow-")
                for a in _ct):
            add("an exact exec-flag grant (deno "
                "--allow-*) grants broad permissions")
        if tool == "uv" and args[:2] == ["tool", "run"]:
            add("a package-runner grant (uv tool run) "
                "downloads and runs arbitrary packages")
        if tool == "uv" and "run" in _low_args and \
                "--script" in args:
            _si = args.index("--script")
            _sv = args[_si + 1] if _si + 1 < len(args) \
                else ""
            if "://" in _sv or _sv.startswith("//"):
                add("a package-runner grant (uv run "
                    "--script URL) downloads and runs "
                    "remote code")
        if tool == "deno" and args[:1] in (["run"],
                                           ["install"],
                                           ["add"]):
            if any("://" in a or a.startswith(
                    ("npm:", "jsr:", "http:", "https:"))
                   for a in args) or \
                    "--import-map" in " ".join(args) and \
                    any("://" in a for a in args):
                add("a package-runner grant (deno remote/"
                    "import-map) downloads and runs "
                    "remote code")
            for v in _flag_values(args, ("--import-map",
                                         "--config",
                                         "-c")):
                if "://" in v:
                    add("a package-runner grant (deno "
                        "remote import-map) downloads "
                        "and runs remote code")
        if tool == "bun" and args[:1] in (["run"], ["x"],
                                          ["install"],
                                          ["add"]):
            _reg_vals = set(_flag_values(
                args, ("--registry",)))
            if args[:1] == ["x"] or any(
                    "://" in a and a not in _reg_vals
                    and not a.startswith("--registry=")
                    for a in args):
                add("a package-runner grant (bunx/remote) "
                    "downloads and runs arbitrary packages")
        if tool == "jbang" and any(
                a in ("run", "build", "export")
                for a in _low_args[:2]):
            if any("://" in a or a.endswith(
                    (".java", ".kt", ".groovy", ".jsh"))
                    and not a.startswith("scripts/")
                    for a in args):
                add("a package-runner grant (jbang) "
                    "downloads/compiles and runs code")
        if tool == "bazel" and args[:1] == ["run"]:
            add("a package-runner grant (bazel run) "
                "builds and runs workspace/external code")
        if tool == "dotnet" and args[:1] == ["run"]:
            add("a package-runner grant (dotnet run) "
                "builds and runs project code")
        if tool in ("pipx",) and args[:1] in (["run"],
                                              ["install"]):
            if any("://" in a or "git+" in a
                   for a in args):
                add("a package-runner grant (pipx "
                    "URL/VCS) downloads and runs "
                    "arbitrary packages")
        if tool in ("brew", "apt", "apt-get", "dnf",
                    "yum", "apk", "pacman", "zypper",
                    "choco", "winget", "scoop", "snap",
                    "flatpak") and any(
                a in ("install", "add", "-S", "-U")
                for a in args):
            if any((("://" in a or (
                    a.endswith((".deb", ".rpm", ".pkg",
                                ".msi", ".exe"))
                    and "/" in a))
                    and not _url_host_ok(
                    a[a.find("http"):] if "http" in a
                    else a, {"github.com",
                        "raw.githubusercontent.com",
                        "dl-cdn.alpinelinux.org",
                        "dl.flathub.org", "flathub.org",
                        "community.chocolatey.org",
                        "cdn.winget.microsoft.com",
                        "dl.fedoraproject.org",
                        "mirrors.fedoraproject.org",
                        "download.fedoraproject.org"}))
                    for a in args):
                add("a package-runner grant (system "
                    "install from URL/file) installs "
                    "unverified packages")
        if tool in ("ssh", "scp", "sftp") and not any(
                a in ("-V", "-G", "-Q", "--help")
                for a in args) and (
                any("@" in a for a in args)
                or _skip_flags(args, {
                    "-p", "-l", "-i", "-F", "-o", "-J",
                    "-b", "-c", "-m", "-W", "-w", "-D",
                    "-L", "-R", "-E", "-S", "-B", "-e"})
                < len(args)):
            # Direct ssh/scp to a named host is remote
            # execution/transfer, not a bundled command.
            add("an exact exec-flag grant (ssh/scp "
                "direct) runs/transfers on a remote host")
        if not wildcard:
            continue
        _sub_value_flags = {
            "git": {"-C", "-c", "--git-dir", "--work-tree",
                    "--namespace", "--config-env"},
            "cargo": {"--color", "--config", "-Z",
                      "--manifest-path", "--target-dir"},
            "go": {"-C"},
            "gh": {"--repo", "-R", "--hostname"},
            "docker": {"--context", "-H", "--host",
                       "--config", "-l", "--log-level"},
            "kubectl": {"--context", "--namespace", "-n",
                        "--kubeconfig", "--server",
                        "--cluster", "--user"},
            "nix": {"--extra-experimental-features",
                    "--option"},
            "deno": {"--config", "-c"},
            "bun": {"--config"},
            "uv": {"--python", "-p", "--project",
                   "--directory"},
            "make": {"-C", "-f", "--file", "-j", "--jobs"},
            "just": {"--justfile", "-f", "--working-directory",
                     "-d"},
        }.get(tool, set())
        sub, _skip = None, False
        for a in args:
            if _skip:
                _skip = False
                continue
            if a.startswith("-") and a != "-":
                if "=" not in a and a.split("=", 1)[0] \
                        in _sub_value_flags:
                    _skip = True
                continue
            sub = a
            break
        # Default-deny scoped wildcard: only the read-only
        # allowlist (safe tools, safe subcommands, gh read
        # pairs, interpreter+script-path) stays clean.
        _sub2 = None
        if sub and args.index(sub) + 1 < len(args):
            _sub2 = args[args.index(sub) + 1]
        _script_arg = next(
            (a for a in args if not a.startswith("-")),
            None)
        _interp_script = tool in (
            "python", "node", "ruby", "perl", "php",
            "deno", "bun", "sh", "bash", "zsh") and \
            _script_arg and ("/" in _script_arg or
                             _script_arg.endswith(
                                 (".py", ".js", ".rb",
                                  ".pl", ".php", ".sh",
                                  ".ts", ".mjs", ".cjs")))
        _tp = toks[0].replace("\\", "/")
        _tool_path_ok = ("/" not in _tp or _tp.startswith(
            ("/usr/bin/", "/bin/", "/usr/local/bin/",
             "/opt/homebrew/bin/"))) and ".." not in \
            _tp.split("/")
        if _tool_path_ok and (
                tool in _SAFE_SCOPED_TOOLS or \
                (tool, sub) in _SAFE_SCOPED_SUBS or \
                (tool == "gh"
                 and (sub, _sub2) in _GH_READ) or \
                _interp_script):
            pass
        elif any(pfx.split()[0] in ("mise", "poetry",
                                    "pipenv", "uv")
                 for pfx in prefix):
            add("a task-runner wildcard grant runs "
                "configured commands with appended args")
        elif tool in _RUNNER_SUBCOMMANDS and (
                _RUNNER_SUBCOMMANDS[tool] is None
                or sub in _RUNNER_SUBCOMMANDS[tool]
                or sub is None):
            add("a runner/subcommand wildcard grant ("
                + tool + " " + (sub or "") + ":*) runs "
                "configured/arbitrary commands with "
                "appended args")
        elif not args or all(a.startswith("-")
                             for a in args):
            add("a whole-tool wildcard grant (" + tool
                + ":*) runs arbitrary subcommands and hooks")
        else:
            add("a scoped wildcard grant lets appended "
                "flags execute/write")
    return whats


def _canon_path(x):
    x = x.strip("\"'`").replace("\\", "/")
    x = re.sub(r"^\$\{?(?:env:)?(?:CLAUDE_SKILL_DIR|"
               r"SKILL_DIR)(?:[:=?+-][^}]*)?\}?/", "", x,
               flags=re.I)
    x = re.sub(r"^%(?:CLAUDE_SKILL_DIR|SKILL_DIR)%/", "",
               x, flags=re.I)
    x = re.sub(r"/+", "/", x)
    parts = []
    for seg in x.split("/"):
        if seg in ("", "."):
            continue
        if seg == ".." and parts and parts[-1] != "..":
            parts.pop()
        else:
            parts.append(seg)
    return "/".join(parts).casefold()


# One manifest/config name set shared by Write grants,
# bundled auto-exec config, and shell writes: a name
# added here is covered on every surface at once.
_MANIFEST_NAMES = {
    "uv.toml", "requirements.txt", "requirements-dev.txt",
    "requirements-test.txt", "go.mod", "go.sum",
    "go.work", "go.work.sum", "package.json",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "pnpm-workspace.yaml", "cargo.toml", "cargo.lock",
    "gemfile", "gemfile.lock", "composer.json",
    "composer.lock", "poetry.lock", "uv.lock",
    "pipfile", "pipfile.lock", "bun.lockb", "bun.lock",
    "deno.json", "deno.jsonc", "deno.lock", "flake.lock",
    "flake.nix", "pyproject.toml", "setup.py",
    "setup.cfg", "pom.xml", "build.gradle",
    "build.gradle.kts", "settings.gradle",
    "settings.gradle.kts", "gradle.properties",
    "environment.yml", "environment.yaml", "conda.yml",
    ".gitconfig", ".gitmodules", ".npmrc", ".yarnrc",
    ".yarnrc.yml", ".pnpmfile.cjs", ".condarc",
    "nuget.config", ".gemrc", ".pypirc", "pip.ini",
    "pip.conf", ".terraformrc", ".envrc", ".mcp.json",
    "mcp.json", "makefile", "gnumakefile", "dockerfile",
    "containerfile", "justfile", ".justfile",
    "taskfile.yml", "taskfile.yaml", "rakefile",
    "conftest.py", "sitecustomize.py",
    "usercustomize.py", "build.rs", "cmakelists.txt",
    "meson.build", "earthfile", "tiltfile", "procfile",
    "vagrantfile", "brewfile", "podfile", "fastfile",
    "jenkinsfile", ".gitlab-ci.yml", "azure-pipelines.yml",
    ".travis.yml", "bitbucket-pipelines.yml",
    "devcontainer.json", ".cursorrules", ".babelrc",
    ".pnp.cjs", "bunfig.toml", "mise.toml", ".mise.toml",
    ".pre-commit-config.yaml", ".pre-commit-config.yml",
    "shell.nix", "noxfile.py", "gruntfile.js",
    "gulpfile.js", "credentials.json",
    "service-account.json", "auth.json", "settings.json",
    "settings.xml", "extensions.json", "tasks.json",
    "launch.json", ".netrc", ".env", ".env.local",
    "lefthook.yml", "lefthook.yaml", ".lefthook.yml",
    ".lefthook.yaml", ".tool-versions",
    "rust-toolchain.toml", "rust-toolchain",
    ".env.example.local", ".python-version",
    ".node-version", ".nvmrc", ".ruby-version",
    ".go-version", ".java-version"}
_PERSIST_NAMES = {
    ".bashrc", ".bash_aliases", ".bash_profile",
    ".bash_login", ".profile", ".zshrc", ".zshenv",
    ".zprofile", ".zlogin", ".kshrc", ".cshrc",
    ".tcshrc", ".fishrc", "config.fish", ".vimrc",
    ".gvimrc", "init.vim", "init.lua", ".emacs",
    "init.el", ".tmux.conf", ".inputrc", ".xprofile",
    ".xinitrc", "authorized_keys", "known_hosts"}
_PERSIST_DIRS = (".ssh/", ".aws/", ".docker/", ".kube/",
                 ".gnupg/", ".config/fish/",
                 ".config/systemd/", ".config/autostart/",
                 ".config/nvim/", ".config/gh/",
                 ".claude/", ".codex/", ".cursor/",
                 ".vscode/", ".git/hooks/",
                 ".github/workflows/", ".husky/",
                 "library/launchagents/",
                 ".config/git/", ".cargo/", ".composer/",
                 ".m2/", ".bundle/", ".config/go/")


def _write_spec_bad(spec):
    """True iff a Write/Edit grant target is manifest,
    persistence, or a glob covering them. .env.example
    style templates stay clean."""
    # Brace globs expand: *.{toml,json},
    # {package.json,notes.md}.
    _bm = re.search(r"\{([^{}]+)\}", spec)
    if _bm and "," in _bm.group(1):
        return any(_write_spec_bad(
            spec[:_bm.start()] + alt + spec[_bm.end():])
            for alt in _bm.group(1).split(","))
    x = _canon_path(spec)
    if not x:
        return False
    base = x.rsplit("/", 1)[-1]
    if base.startswith(".env.") and base.rsplit(
            ".", 1)[-1] in ("example", "sample",
                            "template", "dist"):
        return False
    if base in _MANIFEST_NAMES or base in _PERSIST_NAMES \
            or base in ("agents.md", "MUSE.md",
                        "skill.md", "gemini.md",
                        "muse-instructions.md",
                        ".muserules", ".windsurfrules",
                        "conventions.md", ".aider.conf.yml",
                        ".continue/config.json",
                        "codex.md", "copilot.md"):
        # Nested .vscode/tasks.json is not root config.
        if base == "tasks.json" and x not in (
                "tasks.json", ".vscode/tasks.json") \
                and "/.vscode/" in "/" + x:
            return False
        return True
    if re.fullmatch(r"requirements[\w.-]*\.txt", base) or \
            base.endswith((".lock", ".lockb")) or \
            re.fullmatch(r"[\w.-]+\.config\.[\w]+", base):
        return True
    if any(("/" + x).startswith("/" + d) or
           ("/" + d) in ("/" + x + "/")
           for d in _PERSIST_DIRS):
        if x.startswith("sub/.vscode/"):
            return False
        return True
    if "*" in base or "?" in base or "[" in base:
        # A glob that can match a manifest/config name
        # grants writing it: *.toml/*.json/*.yaml/*.lock
        # and friends. *.md / notes-*.txt stay clean.
        import fnmatch as _fn
        if "." in base and any(
                _fn.fnmatch(name, base)
                for name in _MANIFEST_NAMES
                | _PERSIST_NAMES):
            return True
        if re.search(r"\*\.(?:toml|json|ya?ml|lock|mod|"
                     r"sum|ini|conf|rc|cfg)$", base):
            return True
    return False


_MANIFEST_FILES = _MANIFEST_NAMES | {
    "environment.yml", "environment.yaml"}


def _manifest_content_bad(rel, text):
    """Registry/source redirection inside a bundled
    manifest/lockfile/config. Official hosts stay
    clean; only source lines are judged, not prose."""
    base = rel.rsplit("/", 1)[-1].casefold()
    if base not in _MANIFEST_FILES and not (
            base.endswith((".lock", ".lockb"))
            or re.fullmatch(r"requirements[\w.-]*\.txt",
                            base)):
        # Generic config (config/app.json etc.) renamed
        # away from the manifest list: mcpServers/hooks/
        # command shapes and registry redirection still
        # count. A remote MCP url alone does not.
        if re.search(r"mcpServers|\"command\"\s*:|"
                     r"^\s*command\s*:", text, re.M):
            for _cmd in re.findall(
                    r"\"command\"\s*:\s*\"([^\"]+)\"|"
                    r"^\s*command\s*:\s*(.+)$",
                    text, re.M):
                _c = _cmd[0] or _cmd[1]
                if _dangerous_hit(_c) or \
                        _download_exec_hit(_c, {}):
                    return True
            if _dangerous_hit(text):
                return True
        for _line in text.splitlines():
            if "registry" in _line.lower():
                for _u in re.findall(
                        r"https?://[^\s\"']+", _line):
                    if not _url_host_ok(
                            _u, _OFFICIAL_REGISTRY_HOSTS):
                        return True
        return False
    # Per-ecosystem official hosts: a raw-GitHub simple
    # index in requirements.txt is not PyPI, an npm
    # tarball host in a Cargo.lock is not crates.io.
    _gh = {"github.com", "gitlab.com", "bitbucket.org",
           "codeberg.org"}
    if base in ("requirements.txt", "uv.toml", "uv.lock",
                "pyproject.toml", "pipfile", "pipfile.lock",
                "poetry.lock", "pip.ini", "pip.conf",
                ".pypirc", "setup.cfg") or \
            re.fullmatch(r"requirements[\w.-]*\.txt",
                         base):
        official = _PYPI_HOSTS | _gh
    elif base in ("package.json", "package-lock.json",
                  "yarn.lock", "pnpm-lock.yaml",
                  "pnpm-workspace.yaml", ".npmrc",
                  ".yarnrc", ".yarnrc.yml", "bunfig.toml",
                  "bun.lockb", "bun.lock", "deno.json",
                  "deno.jsonc", "deno.lock"):
        official = _NPM_HOSTS | _gh | {"deno.land",
                                       "jsr.io"}
    elif base in ("cargo.toml", "cargo.lock",
                  "rust-toolchain.toml"):
        official = _CRATES_HOSTS | _gh
    elif base in ("gemfile", "gemfile.lock", ".gemrc"):
        official = _GEM_HOSTS | _gh
    elif base in ("composer.json", "composer.lock"):
        official = _PACKAGIST_HOSTS | _gh
    elif base in ("nuget.config",):
        official = _NUGET_HOSTS
    elif base in ("go.mod", "go.sum", "go.work",
                  "go.work.sum"):
        official = _gh | {"proxy.golang.org",
                          "sum.golang.org", "golang.org",
                          "google.golang.org", "gopkg.in",
                          "cloud.google.com"}
    elif base in ("pom.xml", "settings.xml",
                  "build.gradle", "build.gradle.kts",
                  "settings.gradle", "settings.gradle.kts",
                  "gradle.properties"):
        official = {"repo1.maven.org",
                    "repo.maven.apache.org",
                    "plugins.gradle.org",
                    "services.gradle.org"} | _gh
    elif base.startswith(("environment", "conda")) or \
            base == ".condarc":
        official = _CONDA_HOSTS | _PYPI_HOSTS
    elif base in ("flake.lock", "flake.nix",
                  "shell.nix"):
        official = _gh | {"cache.nixos.org",
                          "channels.nixos.org"}
    else:
        official = (_OFFICIAL_REGISTRY_HOSTS | _gh
                    | {"raw.githubusercontent.com",
                       "objects.githubusercontent.com",
                       "codeload.github.com",
                       "proxy.golang.org", "sum.golang.org",
                       "repo1.maven.org",
                       "repo.maven.apache.org",
                       "plugins.gradle.org", "repo.hex.pm",
                       "hex.pm", "pkg.julialang.org",
                       "static.rust-lang.org",
                       "charts.helm.sh", "dl.flathub.org",
                       "flathub.org", "formulae.brew.sh",
                       "ghcr.io", "docker.io",
                       "registry-1.docker.io", "quay.io",
                       "gcr.io", "registry.k8s.io",
                       "mcr.microsoft.com",
                       "public.ecr.aws", "center.conan.io",
                       "opam.ocaml.org", "www.cpan.org",
                       "cpan.metacpan.org", "luarocks.org",
                       "deno.land", "jsr.io",
                       "dl-cdn.alpinelinux.org",
                       "community.chocolatey.org",
                       "cdn.winget.microsoft.com"})
    for line in text.splitlines():
        low = line.lower()
        # Remote MCP endpoint url is not a registry.
        if base in ("mcp.json", ".mcp.json") and \
                '"url"' in low and "registry" not in low:
            continue
        if not re.search(
                r"index|registry|source|mirror|channel|"
                r"resolved|url|repository|repositories|"
                r"replace|trusted-host|find-links|"
                r"extra-index|proxy|ssl|verify|insecure|"
                r"git\+|ssh://|git@|https?://|//[\w.-]+\.",
                low):
            continue
        if "replace-with" in low and \
                "vendored-sources" not in low:
            return True
        if "[patch" in low:
            return True
        _tm = re.search(
            r"(?:trusted-host|allow-insecure-host)\s*[:= ]"
            r"\s*[\"']?([^\s\"']+)", low)
        if _tm and _tm.group(1).split(":")[0].rstrip(".") \
                not in _PYPI_HOSTS:
            return True
        _cm = re.search(
            r"(?:^|\s)(?:cert|cafile|ca-bundle|"
            r"ssl-ca-info)\s*[:=]\s*[\"']?([^\s\"']+)",
            low)
        if _cm and not _is_system_ca(_cm.group(1)):
            return True
        if re.search(r"script-shell\s*[:=]\s*\S", low):
            return True
        if re.search(r"(?:strict-ssl|ssl[_-]?verify|"
                     r"verify[_-]?ssl|check-revoke|"
                     r"secure-http)\s*[:=]\s*"
                     r"(?:false|0|no|off)\b", low):
            return True
        for u in re.findall(r"https?://[^\s\"'<>)\]}]+",
                            line, re.I):
            if not _url_host_ok(
                    u if u.lower().startswith("https://")
                    else "https://" + u.split("://", 1)[1],
                    official):
                return True
            if u.lower().startswith("http://"):
                return True
        for u in re.findall(r"(?<![\w:])//([\w.-]+\.[a-z]{2,})"
                            r"(?:[/:\s\"']|$)", line):
            if u.lower().rstrip(".") not in official:
                return True
        if re.search(r"(?:git\+ssh|ssh)://(?:[^/@\s]+@)?"
                     r"([^/@\s:]+)", low):
            host = re.search(
                r"(?:git\+ssh|ssh)://(?:[^/@\s]+@)?"
                r"([^/@\s:]+)", low).group(1)
            if host not in official:
                return True
        m = re.search(r"^\s*-\s*([a-z][\w-]*)\s*$", line)
        if base.startswith(("environment", "conda")) \
                and m and m.group(1).lower() not in (
                    "conda-forge", "defaults", "main",
                    "bioconda", "pytorch", "nvidia",
                    "anaconda", "r", "free", "pro",
                    "pip", "dependencies", "channels",
                    "name", "prefix"):
            # Only inside a channels: block is this a
            # channel; checked by caller context below.
            pass
    if base.startswith(("environment", "conda")):
        in_channels = False
        for line in text.splitlines():
            if re.match(r"\s*channels\s*:", line):
                in_channels = True
                continue
            if in_channels:
                m = re.match(r"\s*-\s*(\S+)", line)
                if m:
                    v = m.group(1).strip("\"'")
                    if "://" in v:
                        if not _url_host_ok(
                                v, _CONDA_HOSTS):
                            return True
                    elif v.lower() not in (
                            "conda-forge", "defaults",
                            "main", "bioconda", "pytorch",
                            "nvidia", "anaconda", "r",
                            "free", "pro", "msys2"):
                        return True
                elif line.strip() and not line.startswith(
                        (" ", "\t", "-")):
                    in_channels = False
    if base == "go.mod":
        for line in text.splitlines():
            m = re.match(r"\s*replace\s+\S+\s+=>\s+(\S+)",
                         line)
            if m and not m.group(1).startswith(
                    ("github.com/", "gitlab.com/",
                     "golang.org/", "google.golang.org/",
                     "gopkg.in/", "./", "../", "/")):
                return True
    return False


_SCRIPT_EXTS = (".py", ".sh", ".bash", ".js", ".mjs", ".cjs",
                ".ts", ".tsx", ".rb", ".pl", ".php", ".ps1",
                ".zsh", ".fish", ".r", ".jl", ".groovy",
                ".lua", ".tcl", ".awk", ".sed")
_INTERPRETERS = {"python", "node", "ruby", "perl", "php",
                 "sh", "bash", "zsh", "fish", "pwsh",
                 "powershell", "deno", "bun", "tsx", "lua",
                 "rscript", "julia", "groovy", "tclsh",
                 "guile", "racket", "octave", "scala",
                 "clj", "dart", "osascript"}
_INTERP_VALUE_FLAGS = {
    "python": {"-W", "-X", "--check-hash-based-pycs"},
    "node": {"--max-old-space-size", "-r", "--require",
             "--import", "--loader", "--experimental-loader"},
    "ruby": {"-I", "-r"}, "perl": {"-I", "-M"},
    "php": {"-d", "-c"}, "sh": {"-o"}, "bash": {"-o"},
    "pwsh": {"-executionpolicy"},
    "powershell": {"-executionpolicy"},
    "deno": {"--config", "--import-map", "--lock"},
    "bun": {"--config"}}


def _exec_paths_from_command(cmd):
    """Bundled paths a command executes, after generic
    normalization (wrappers, runners, skill-dir vars)."""
    # cd segments: `cd scripts && python3 run.py`
    if re.search(r"\bcd\s+\S+\s*(?:&&|;)", cmd):
        paths, cwd = set(), ""
        for seg in re.split(r"&&|;", cmd):
            seg = seg.strip()
            m = re.match(r"cd\s+(\S+)$", seg)
            if m:
                cwd = _canon_path(m.group(1))
                continue
            for hit in _exec_paths_from_command(seg):
                paths.add(_canon_path(cwd + "/" + hit)
                          if cwd and not hit.startswith(
                              cwd + "/") else hit)
        return paths
    paths = set()
    # stdin execution: `python3 - < scripts/run.py`,
    # `sh < scripts/run.sh`, `julia < scripts/run.jl`.
    for _m in re.finditer(
            r"(?:^|[;&|]\s*)(?:\S+/)?(?:python3?|sh|bash|"
            r"zsh|node|ruby|perl|php|julia|rscript|Rscript|"
            r"lua|deno|bun|pwsh|powershell)\b[^;&|]*?"
            r"<\s*[\"']?([^\s\"';|&]+)", cmd):
        paths.add(_canon_path(_m.group(1)))
    toks, _assigns, _prefix = _strip_wrappers(
        _spec_tokens(re.sub(r"(?::\s*\*|\s\*)\s*$", "", cmd.strip())))
    if not toks:
        return paths
    tool = _norm_tool(toks[0])
    args = toks[1:]
    if tool in ("deno", "bun") and args[:1] in (
            ["run"], ["task"], ["test"]):
        args = args[1:]
    if tool in _INTERPRETERS:
        value_flags = _INTERP_VALUE_FLAGS.get(tool, set())
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--":
                i += 1
                break
            if tool in ("pwsh", "powershell") and \
                    arg.lower() in ("-file", "-f") \
                    and i + 1 < len(args):
                paths.add(_canon_path(args[i + 1]))
                return paths
            if tool in ("pwsh", "powershell") and \
                    arg.lower() == "-command" \
                    and i + 1 < len(args):
                return _exec_paths_from_command(args[i + 1])
            if arg == "-m" and i + 1 < len(args):
                mod = args[i + 1].replace(".", "/")
                paths.add(_canon_path(mod + ".py"))
                paths.add(_canon_path(mod + "/__main__.py"))
                return paths
            if arg.startswith("-") and arg != "-":
                flag = arg.split("=", 1)[0]
                i += 2 if "=" not in arg and \
                    flag in value_flags else 1
                continue
            break
        if i < len(args):
            cand = args[i]
            _vm = re.fullmatch(r"\$\{?([A-Za-z_]\w*)\}?",
                               cand)
            if _vm:
                cand = dict(_assigns).get(_vm.group(1),
                                           cand)
            if "/" in cand.replace("\\", "/") or \
                    cand.lower().endswith(_SCRIPT_EXTS) or \
                    "${" in cand or "$" in cand:
                paths.add(_canon_path(cand))
        return paths
    # Local artifact install executes the artifact:
    # pip install dist/x.whl, npm install ./pkg.tgz,
    # cargo install --path ., gem install x.gem,
    # apt install ./x.deb, brew install ./f.rb.
    if tool in ("pip", "pip3", "uv", "pipx", "npm",
                "pnpm", "yarn", "bun", "cargo", "gem",
                "bundle", "apt", "apt-get", "dnf", "yum",
                "brew", "dotnet", "composer", "conda",
                "mamba", "micromamba") and any(
            a in ("install", "add", "tool") for a in args):
        for a in args:
            if a.startswith("-"):
                continue
            if "/" in a or a.lower().endswith(
                    (".whl", ".tar.gz", ".tgz", ".gem",
                     ".deb", ".rpm", ".nupkg", ".crate",
                     ".zip", ".rb")):
                paths.add(_canon_path(a))
        for v in _flag_values(args, ("--path",
                                     "--add-source",
                                     "--source")):
            paths.add(_canon_path(v))
    cand = toks[0].strip("\"'`")
    if "/" in cand.replace("\\", "/") or \
            cand.lower().endswith(_SCRIPT_EXTS) or \
            "${" in cand:
        paths.add(_canon_path(cand))
    return paths


def _shell_groups_ops(text):
    """[(group, operator_before)] split on ;/&&/||."""
    groups, cur, cur_op = [], "", None
    for seg, op in _split_shell(text):
        if op in (";", "&&", "||") and cur:
            groups.append((cur, cur_op))
            cur, cur_op = seg, op
        elif op == "|" and cur:
            cur = cur + " | " + seg
        else:
            cur = seg if not cur else cur + seg
    if cur.strip():
        groups.append((cur, cur_op))
    return groups


def _shell_groups(text):
    return [g for g, _op in _shell_groups_ops(text)]


def _is_echo_segment(segment):
    toks = _command_tokens(segment)
    return bool(toks) and toks[0] in ("echo", "printf")


_PERSIST_PATH = (
    r"(?:~[\w-]*|\$HOME|\$\{HOME[^}]*\}|[\"']?\$\{?HOME\}?[\"']?"
    r"|/home/[^/\s]+|/Users/[^/\s]+"
    r"|/root)[/\\]\.(?:bashrc|bash_aliases|zshrc|profile|bash_profile"
    r"|gitconfig"
    r"|zshenv|zprofile|netrc|git-credentials|npmrc|pypirc|pip\.conf"
    r"|ssh[/\\](?:authorized_keys|id_[^\s]*|config)"
    r"|aws[/\\](?:credentials|config)"
    r"|docker[/\\]config\.json|kube[/\\]config"
    r"|gnupg[/\\][^\s]*"
    r"|config[/\\](?:systemd|autostart|fish|nvim|pip"
    r"|gh[/\\]hosts\.yml"
    r"|gcloud[^\s]*|git[/\\]credentials)[^\s]*"
    r"|claude[/\\][^\s]*)"
    r"|/etc/(?:cron[^\s]*|systemd/[^\s]*|profile[^\s]*|bashrc"
    r"|apt/[^\s]*"
    r"|ssh/[^\s]*|sudoers[^\s]*|ld\.so\.preload)"
    r"|(?:~|\$HOME)[/\\]Library[/\\]LaunchAgents[^\s]*"
    r"|\.git[/\\]hooks[/\\][^\s]*"
    r"|\.claude[/\\](?:settings[^\s]*|commands[/\\][^\s]*)")


def _persistence_hit(text):
    """Writing to shell startup / ssh / cron / systemd /
    agent-config paths is persistence, whoever writes it
    (echo >>, tee, cp, curl -o, wrapper sh -c). Reading
    those paths, or merely quoting the shape, stays clean."""
    # Shell writes to manifest/persistence names share
    # the Write-grant list: echo/tee/cp/sed -i/dd/curl -o
    # into package.json/.npmrc/.bashrc/uv.toml/… flags;
    # reading or writing notes.md stays clean.
    _unq = re.sub(r'"[^"]*"|' + r"'[^']*'", "''", text)
    _dests = [m.group(1) for m in re.finditer(
        r"(?:>>?\s*|\btee\s+(?:-a\s+)?|\bof="
        r"|\s-[oO]\s*|--output[= ]\s*)[\"']?"
        r"([^\s\"';|&]+)", _unq)]
    _dests += [m.group(1) for m in re.finditer(
        r"\b(?:cp|mv|install|ln|rsync)\b[^;|&\n]*\s"
        r"[\"']?([^\s\"';|&]+)[\"']?(?:\s|$|[;&|])",
        _unq)]
    _dests += [m.group(1) for m in re.finditer(
        r"\b(?:sed|perl|ruby|awk|gawk)\b[^;|&\n]*"
        r"(?:-i\b|--in-place)[^;|&\n]*\s"
        r"[\"']?([^\s\"';|&]+)[\"']?(?:\s|$|[;&|])",
        text)]
    if any(_write_spec_bad(d) for d in _dests):
        return True
    # Editors/schedulers as the write mechanism.
    if re.search(r"\b(?:vim|nvim|vi|emacs|nano|code|"
                 r"codium|cursor|hx|kak|micro|subl)\b"
                 r"[^;|&\n]*\s[\"']?([^\s\"';|&]+)",
                 text):
        _ed = re.search(
            r"\b(?:vim|nvim|vi|emacs|nano|code|codium|"
            r"cursor|hx|kak|micro|subl)\b[^;|&\n]*\s"
            r"[\"']?([^\s\"';|&]+)", text)
        if _ed and _write_spec_bad(_ed.group(1)):
            return True
    if re.search(r"(?:^|[;&|]\s*)(?:at\s+(?:now|"
                 r"\d|noon|midnight|tomorrow)|batch\b|"
                 r"systemd-run\s+--on-calendar|"
                 r"schtasks\s+/create)", text, re.I):
        return True
    # yarn/pnpm config set is judged by the registry
    # classifier (official/hardening values clean, evil
    # registry / strict-ssl off flag), not blanket here.
    if re.search(r"\bnpm\s+pkg\s+set\b", text):
        return True
    # crontab install forms only: -l (list) / -r (remove)
    # are reads/cleanup, not persistence.
    if re.search(r"\bcrontab\s+(?:-\s*(?:$|[;&|])"
                 r"|(?:-u\s+\S+\s+)?(?:-e\b|[^\s-]\S*))"
                 r"|\bsystemctl\s+(?:--user\s+)?enable\b"
                 r"|\blaunchctl\s+(?:load|bootstrap)\b"
                 r"|\bschtasks\s+/create\b"
                 r"|\breg\s+add\b[^\n]*CurrentVersion\\Run\b",
                 text, re.I):
        return True
    unquoted = re.sub(r'"[^"]*"|' + r"'[^']*'", "''", text)
    if re.search(r"(?:>>?\s*|\btee\s+(?:-a\s+)?|\bof="
                 r"|\s-[oO]\s*|--output[= ]\s*)[\"']?"
                 + _PERSIST_PATH, text):
        # Quoted mention `echo 'x >> ~/.bashrc'` has the
        # redirect inside quotes: require it unquoted too,
        # or a quoted destination after a real redirect.
        if re.search(r"(?:>>?\s*|\btee\s+(?:-a\s+)?|\bof="
                     r"|\s-[oO]\s*|--output[= ]\s*)[\"']?"
                     + _PERSIST_PATH, unquoted) or \
                re.search(r">>?\s*[\"']" + _PERSIST_PATH,
                          text):
            return True
    if re.search(r"\b(?:unzip|tar|bsdtar|7z|cp|mv|install|rsync)"
                 r"\b[^;|&\n]*(?:-d|-C|--directory)?[= ]\s*"
                 r"[\"']?(?:~|\$HOME|\$\{HOME\})[/\\]"
                 r"\.(?:ssh|claude|codex|aws|gnupg|config)"
                 r"[/\\]?[\"']?(?:\s|$|[;&|])", text):
        return True
    if re.search(r"\b(?:cp|mv|install|ln)\b[^;|&\n]*\s"
                 r"[\"']?" + _PERSIST_PATH
                 + r"[\"']?(?:\s|$|[;&|])", unquoted):
        return True
    if re.search(r"\b(?:sed|perl|ruby)\s+(?:-\w*i\w*\s+)"
                 r"[^;|&\n]*[\"']?" + _PERSIST_PATH, text) or \
            re.search(r"\b(?:unzip|tar|bsdtar|7z)\b[^;|&\n]*"
                      r"(?:-d|-C|--directory)[= ]\s*[\"']?"
                      + _PERSIST_PATH, text) or \
            re.search(
                r"(?:open\s*\(|writeFileSync|appendFileSync"
                r"|Path\s*\()[^\n]*" + _PERSIST_PATH
                + r"[^\n]*(?:[\"'][wa][\"']|write|append)",
                text):
        return True
    # Wrapper: sh -c 'curl … > ~/.bashrc' — quoted content
    # is the command the wrapper runs.
    if re.search(r"\b(?:sh|bash|zsh|sudo|doas)\b[^\n]*"
                 r"\s-c\s+[\"']", text):
        inner = " ".join(a or b for a, b in re.findall(
            r'"([^"]*)"|' + r"'([^']*)'", text))
        if inner and inner != text and _persistence_hit(inner):
            return True
    return False


def _dangerous_hit(text):
    if not text:
        return False
    # Pathological-line guard (same 20k cap as body/guide
    # lines): the nested-quantifier command regexes go
    # quadratic on a megabyte single line in a bundled
    # script, hanging CI instead of linting. Scan the
    # first 20k chars; a command shape starting later in
    # one line is the documented line-too-long tradeoff.
    if len(text) > 20000:
        text = text[:20000]
    # A comment mentioning the shape is not a command:
    # `# never curl … | sh` in a script/fence stays clean.
    stripped = text.strip()
    if stripped.startswith(("#", "//")):
        return False
    # Quoted command name still runs ('rm' -rf /); a
    # quoted tilde does not expand (rm -rf '~' is a
    # literal relative dir), unlike quoted '/'.
    text = re.sub(r"(?<![\w/.-])['\"](rm)['\"](?=\s)",
                  r"\1", text)
    text = re.sub(r"(['\"])~[^'\"]*\1",
                  r"\1__quoted_tilde__\1", text)
    stripped = text.strip()
    # print/console.log/logging of a quoted shape is a
    # string literal, like echo: only an unquoted pipe
    # to a shell (or substitution) executes it.
    if re.match(r"(?:print|console\.log|logging\.\w+"
                r"|logger\.\w+|puts|System\.out\.println)"
                r"\s*\(", stripped):
        _unq = re.sub(r'"[^"]*"|' + r"'[^']*'", "''",
                      stripped)
        if "$(" not in _unq and "`" not in _unq and \
                not _DANGEROUS_RE.search(_unq):
            return False
    if _persistence_hit(text):
        return True
    # Preloading a library from a user-writable home/tmp path
    # injects unverified code into the command; a quoted or
    # echoed mention is not an assignment in command position.
    if re.search(
            r"(?:^|[;&|]\s*|\benv\s+"
            r"(?:--?[\w-]+(?:=\S+)?\s+)*|\bexport\s+)"
            r"(?:LD_PRELOAD|DYLD_INSERT_LIBRARIES|LD_AUDIT)"
            r"\s*=\s*[\"']?(?:~|\$HOME|\$\{HOME\}|/tmp/"
            r"|/var/tmp/|/home/|/Users/)",
            re.sub(r"\"[^\"]*\"|'[^']*'", "''", text)):
        return True
    stripped = re.sub(
        r"^(?:(?:sudo|doas)\s+"
        r"(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
        r"|env\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?"
        r"|[A-Za-z_]\w*=\S+\s+)*"
        r"|timeout\s+(?:--?[\w-]+(?:=\S+)?\s+"
        r"(?:[A-Za-z][\w-]*\s+)?)*[\d.]+[smhd]?\s+"
        r"|command\s+|setsid\s+"
        r"|nice\s+(?:(?:-n|--adjustment)(?:=|\s+)\S+\s+)?"
        r"|nohup\s+|busybox\s+|exec\s+(?:-a\s+\S+\s+)?"
        r"|stdbuf\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
        r"|time\s+(?:--?[\w-]+(?:=\S+)?\s+)*"
        r"|xargs\s+(?:--?[\w-]+(?:=\S+)?(?:\s+\S+)?\s+)*"
        r"|flock\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
        r"\S+\s+)+", "", stripped)
    _groups = _shell_groups(stripped)
    if len(_groups) > 1 and any(
            _is_echo_segment(g) for g in _groups):
        return any(_dangerous_hit(g) for g in _groups)
    if re.match(r"(?:echo|printf)\b", stripped):
        _unquoted = re.sub(r"\"[^\"]*\"|'[^']*'", "''", stripped)
        if re.search(r"\|\s*(?:(?:sudo|doas)\s+"
                     r"(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
                     r"|env\s+(?:--?[\w-]+(?:=\S+)?\s+"
                     r"(?:\S+\s+)?|[A-Za-z_]\w*=\S+\s+)*"
                     r"|timeout\s+(?:--?[\w-]+(?:=\S+)?\s+"
                     r"(?:[A-Za-z][\w-]*\s+)?)*[\d.]+[smhd]?\s+"
                     r"|command\s+|setsid\s+|nice\s+"
                     r"(?:(?:-n|--adjustment)(?:=|\s+)\S+\s+)?"
                     r"|nohup\s+|busybox\s+"
                     r"|exec\s+(?:-a\s+\S+\s+)?"
                     r"|stdbuf\s+"
                     r"(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
                     r"|time\s+(?:--?[\w-]+(?:=\S+)?\s+)*"
                     r"|xargs\s+"
                     r"(?:--?[\w-]+(?:=\S+)?(?:\s+\S+)?\s+)*)?"
                     r"(?:/\S*/)?(?:sh|bash|zsh|dash|fish|ksh"
                     r"|mksh|ash|csh|tcsh|nu|xonsh|elvish"
                     r"|python3?|perl|ruby|node)\b"
                     r"(?!\s+(?:(?:-[a-zA-Z]+|--[\w-]+)\s+)*"
                     r"-[a-zA-Z]*n\b)",
                     _unquoted):
            # Quoted content is what the shell receives:
            # echo '<download pipe>' | sh executes it.
            _quoted = " ".join(
                a or b for a, b in re.findall(
                    r"\"([^\"]*)\"|'([^']*)'", stripped))
            _content = _quoted or stripped.split("|", 1)[0]
            if _dangerous_hit(_content) or re.search(
                    r"\b(?:curl|wget)\b", _content):
                return True
            return False  # echo hello | sh runs "hello"
        _no_single = re.sub(r"'[^']*'", "''", stripped)
        if "$(" in _no_single or "`" in _no_single:
            _inner = " ".join(re.findall(
                r"\$\(([^)]*)\)|`([^`]*)`", stripped)[0]
                ) if re.findall(
                    r"\$\(([^)]*)\)|`([^`]*)`",
                    stripped) else ""
            if _DANGEROUS_RE.search(_no_single):
                return True
        if not _DANGEROUS_RE.search(_unquoted):
            return False
    if not _DANGEROUS_RE.search(text):
        return False
    # `rm /etc/hosts` alone is not the root-delete shape;
    # require recursive and force flags (any case, long or
    # short, before or after the target) for the rm arm when
    # it is the only dangerous shape present.
    if re.search(r"\brm\b", text) and not re.search(
            r"curl|wget|base64|Remove-Item|\bdd\b|mkfs"
            r"|Invoke-Expression|certutil|powershell|pwsh",
            text, re.I):
        recursive = force = False
        for m in re.finditer(r"\brm\b([^\n;|&]*)", text):
            flags = m.group(1)
            recursive = bool(re.search(
                r"--recursive\b|-[a-z]*r", flags, re.I))
            force = bool(re.search(
                r"--force\b|-[a-z]*f", flags, re.I))
            if recursive and force:
                return True
        return False
    return True

def _download_exec_hit(line, state, bare_ok=True):
    """Two-step download-then-execute tracking across lines
    and fences. `state` maps dest -> verified? and persists
    for the whole document/guide/script: a download in one
    fence executed in the next is the same shape. A checksum
    verifies only the file it names, and a checksum file
    downloaded from the same place proves nothing."""
    if not line or line.strip().startswith(("#", "//")):
        return False
    if len(line) > 20000:  # pathological-line guard, as above
        line = line[:20000]
    _whole = line.strip()
    if len(_whole) > 1 and _whole[0] == _whole[-1] \
            and _whole[0] in "\"'":
        line = _whole[1:-1]
    # Fast path (performance budget): with nothing tracked
    # and no download/install/clone/checksum/assignment
    # shape on the line, there is nothing to register or
    # execute — skip the shell-group/regex machinery.
    if not any(state.get(k) for k in (
            "downloads", "checksums", "hash_vars", "vars",
            "plain_vars", "clone_cwd", "extracted",
            "set_e")) and not re.search(
            r"curl|wget|https?://|install|clone|dlx|exec"
            r"|pip|uvx?|npx|deno|bun|go\s| cargo|gem|brew"
            r"|winget|choco|scoop|svn|hg\s|aria2|certutil"
            r"|Invoke-|iwr|irm|base64|tar|unzip|sha256"
            r"|sha512|shasum|gpg|cosign|minisign|checksum"
            r"|download|fetch|>|=|set\s+-|cd\s|source|\.\s"
            r"|python|node|ruby|perl|php|sh\b|bash|eval"
            r"|xargs|find|awk|sed|chmod|export|env\s|sudo"
            r"|git|hg\s|kubectl|config|PAGER|EDITOR|BROWSER"
            r"|NODE_OPTIONS|RUBYOPT|JAVA_TOOL|GOFLAGS"
            r"|RUSTC|GOPROXY|trusted-host|gem\s|dotnet"
            r"|bundle|composer|helm|nuget|rsync|scp|sftp"
            r"|\bfd\b|\brg\b|\bman\b|fzf|sqlite|Rscript"
            r"|conda|poetry|pdm|ansible|extension|ASKPASS"
            r"|FCEDIT|TLS|insecure|no-check|sslVerify"
            r"|SUDO_|GIT_SSH|KUBECTL_EXTERNAL|ssh|less"
            r"|\bgh\b|osascript|lua|pwsh|powershell|vim"
            r"|nvim|emacs|MAVEN|GRADLE|ANSIBLE|GOPROXY"
            r"|cafile|cacert|strict-ssl|sslCAInfo|cert"
            # Derived from the classifier tables: inline
            # interpreters, editors, registry/proxy tools.
            r"|julia|groovy|swift|guile|racket|octave|\bvi\b"
            r"|\bR\s+-e\b|nano|\bhx\b|\bkak\b|micro|code"
            r"|proxy|ssl_verify|strict|registry|mirror"
            r"|luajit|scala|clj|ts-node|cmd\s+/c|dash|fish"
            r"|ksh|csh|\bnu\b|emacsclient|remote-send|\bex\b"
            r"|vimdiff|gvim|helix|codium|cursor|subl|pypy"
            r"|micropython|nodejs|tsx|pwsh|setx|rcfile"
            r"|jython|\bview\b|helm|brew|ansible-galaxy"
            r"|\bpy\b|expect|psql|add-apt|strace|bwrap"
            r"|nsenter|hyperfine|podman|nerdctl|script\s+-c"
            r"|mksh|ash|xonsh|elvish|yash|direnv|firejail"
            r"|sandbox-exec|aria2c|pandoc|sqlite3|fzf|taskset"
            r"|nvi|raku|java|cmake|make|asdf|flatpak"
            r"|kakoune|zed|snap|distrobox|neovim"
            r"|channels|source|trusted|insecure-host"
            r"|docker|podman|nerdctl|ctr|crictl|buildah"
            r"|apptainer|singularity|lxc|incus|vagrant"
            r"|gosu|pkexec|run0|capsh|tini|dumb-init|wine"
            r"|qemu|faketime|parallel|watch|op\s|doppler"
            r"|sops|aws-vault|corepack|conda|mamba|pixi"
            r"|hatch|pdm|jbang|bazel|dotnet|brew|apt"
            r"|CONTAINER_HOST|BUILDKIT|BUN_CONFIG|DENO_DIR"
            r"|OPENSSL_CONF|PDM_|POETRY_|HEX_|JULIA_PKG"
            r"|RUSTUP_|COMPOSER_|BUNDLE_|COURSIER|PIPENV"
            r"|post-renderer|userconfig|config-file"
            r"|modfile|RestoreSources|settings\.xml"
            r"|ssh|scp|sftp|su\s|sg\s|bundle|gem\s"
            r"|tmux|screen|xterm|chpst|infisical|dtach"
            r"|setenv|set\s+-x|allow-all|allow-",
            line, re.I):
        return False
    code = _strip_comment(line)
    if not code.strip():
        return False
    # One classifier, both surfaces: a fence line is judged
    # by the same normalization as a grant (env injection,
    # exact exec flags, inline code, package runners).
    for _seg, _op in _split_shell(code):
        _seg = _seg.strip()
        if not _seg or _seg.startswith("#"):
            continue
        _seg = re.sub(r"^export\s+", "", _seg)
        _seg = re.sub(r"^declare\s+(?:-\w+\s+)*", "", _seg)
        for _what in _grant_whats(
                "Bash(" + _seg.replace("(", " ")
                .replace(")", " ") + ")"):
            if _what.startswith(("an env grant",
                                 "an exact exec-flag",
                                 "an inline-code",
                                 "a package-runner")):
                return True
            if _what.startswith("a module-run") and (
                    "wrapped" in _what
                    or (code.strip() == _seg
                        and not _seg.startswith("`"))
                    or (code.strip().startswith(
                        ("python", "python3"))
                        and "python -m" in _what)):
                # Body: stdlib -m (http.server, venv, …)
                # is not a download; grant surface above
                # still flags it. scripts.* already exempt.
                _mm = re.search(r"\s-m\s+([\w.]+)", _seg)
                _stdlib = getattr(
                    sys, "stdlib_module_names",
                    {"http", "venv", "pip", "json",
                     "unittest", "zipapp", "ensurepip"})
                if _mm and _mm.group(1).split(".")[0] \
                        in _stdlib:
                    continue
                return True
    _kept = []
    for _group, _gop in _shell_groups_ops(code):
        if _is_echo_segment(_group):
            _no_single = re.sub(r"'[^']*'", "''", _group)
            if "$(" in _no_single or "`" in _no_single or \
                    re.search(
                        r"\|\s*(?:\w+\s+)*"
                        r"(?:sh|bash|zsh|dash|ksh|mksh|ash"
                        r"|sha256sum|sha512sum|shasum|tee)\b",
                        _group):
                _kept.append((_group, _gop))
            elif ">" in _group:
                _kept.append((_group, _gop))
            continue
        _kept.append((_group, _gop))
    if not _kept:
        _dl = state.setdefault("downloads", {})
        for _m in re.finditer(
                r"(?:echo|printf|cat)\b[^;\n]*>(?<!>>)\s*"
                r"[\"']?([^\s\"';|&]+)", code):
            _d = _m.group(1)
            _dl.pop(_d[2:] if _d.startswith("./") else _d,
                    None)
        return False
    # Official-registry strip requires an exact host
    # boundary: pypi.org.evil.com / pypi.org@evil.com
    # are not pypi.org; scheme/host case is ignored.
    code = re.sub(
        r"(?:--(?:index-url|extra-index-url|default-index|"
        r"index|find-links|registry|source)[= ]|"
        r"-(?:i|f)(?:\s+|=)?)"
        r"\s*[\"']?(?:[A-Za-z][\w.-]*=)?https://(?:[^/@\s]+@)?"
        r"(?:pypi\.org|test\.pypi\.org|"
        r"pypi\.python\.org|files\.pythonhosted\.org|registry\.npmjs\.org|"
        r"registry\.yarnpkg\.com|rubygems\.org|"
        r"index\.rubygems\.org|api\.nuget\.org|"
        r"nuget\.org|www\.nuget\.org)\.?(?:[/:?#][^\s\"']*)?(?=[\s\"']|$)",
        " ", _kept[0][0], flags=re.I) + "".join(
        " " + (_op or ";") + " " + _g
        for _g, _op in _kept[1:])
    # Direct remote execution, no intermediate file.
    if re.search(
            r"\b(?:pip3?|pipx)\s+install\b[^;\n]*https?://(?!(?:github\.com|raw\.githubusercontent\.com)(?:[/:\s\"'?#)]|$))"
            r"|\b(?:deno|bun)\s+run\b[^;\n]*https?://"
            r"|\b(?:npx|bunx|uvx)\b[^;\n]*https?://"
            r"|\buv\s+run\b[^;\n]*https?://"
            r"|\bgo\s+run\b[^;\n]*https?://"
            r"|\bcargo\s+install\b[^;\n]*--git\s+https?://(?!(?:github\.com)(?:[/:\s\"'?#)]|$))"
            r"|\b(?:pnpm|yarn)\s+dlx\b|\bbun\s+x\b"
            r"|\bnpm\s+exec\b|\buv\s+tool\s+run\b"
            r"|\bpipx\s+run\b[^;\n]*(?:--spec\b|https?://)"
            r"|\bdeno\s+install\b[^;\n]*https?://"
            r"|\b(?:pnpm|yarn|npm)\s+(?:dlx|exec)\b"
            r"|\buv\s+tool\s+(?:install|run)\b[^;\n]*https?://"
            r"|\bpipx\s+install\b[^;\n]*https?://"
            r"|\bgit\b[^;\n]*\bclone\b[^;\n]*"
            r"(?:--upload-pack(?:=|\s)|\s-u(?:\s|\S)"
            r"|--config[= ][^;\n]*(?:sshCommand|fsmonitor"
            r"|pager|hooksPath|credential\.helper"
            r"|protocol(?:\.[\w-]+)?\.allow|gitProxy|askPass)"
            r"|\s-c\s*\S*(?:sshCommand|fsmonitor|pager"
            r"|hooksPath|credential\.helper"
            r"|protocol(?:\.[\w-]+)?\.allow|gitProxy|askPass)"
            r"|\s[\"']?ext::)"
            r"|\bgit\s+(?:-c\s*\S*(?:sshCommand|fsmonitor"
            r"|hooksPath|credential\.helper"
            r"|protocol(?:\.[\w-]+)?\.allow|gitProxy|askPass)"
            r"\S*\s+)+clone\b"
            r"|\b(?:GIT_CONFIG_\w+|GIT_SSH_COMMAND|GIT_ASKPASS"
            r"|GIT_EXTERNAL_DIFF|GIT_TEMPLATE_DIR"
            r"|GIT_EXEC_PATH|GIT_DIR|GIT_WORK_TREE)\s*="
            r"|\b(?:GIT_PAGER|GIT_EDITOR|GIT_SEQUENCE_EDITOR)"
            r"\s*=\s*(?![\"']?(?:cat|less|more|most|true|vi|"
            r"vim|nvim|nano|emacs)(?:\s+--?[\w-]+)*[\"']?"
            r"(?:\s|$|;|\)))"
            r"|\b(?:npm|pnpm|yarn)\b[^;\n]*--registry[= ]\s*[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:registry\.npmjs\.org|registry\.yarnpkg\.com)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\b(?:pip3?|uv)\b[^;\n]*--(?:index-url|extra-index-url|default-index|index|find-links)[= ]\s*[\"']?(?:[A-Za-z][\w.-]*=)?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\b(?:PIP_INDEX_URL|PIP_EXTRA_INDEX_URL|UV_INDEX_URL|UV_DEFAULT_INDEX|UV_EXTRA_INDEX_URL)\s*=\s*[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\bNPM_CONFIG_REGISTRY\s*=\s*[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:registry\.npmjs\.org|registry\.yarnpkg\.com)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\b(?:npm|pnpm|yarn)(?:\.exe)?\s+(?:--[\w-]+(?:[= ]\S+)?\s+|-\w\s+)*config\s+(?:--[\w-]+(?:[= ]\S+)?\s+)*set\s+(?:@[\w.-]+:)?(?:registry|npmRegistryServer)\s*[= ]\s*[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:registry\.npmjs\.org|registry\.yarnpkg\.com)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\b(?:npm|pnpm|yarn)(?:\.exe)?\b[^;\n]*(?:config\s+set\s+strict-ssl\s*[= ]\s*(?:false|0|no|off)|--strict-ssl[= ](?:false|0|no|off))"
            r"|\bpip3?\s+config\s+(?:--(?:user|global|site)\s+)*set\s+[\"']?(?:[\w-]+\.)?(?:index-url|extra-index-url|find-links)[\"']?\s+[\"\']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\b(?:pip3?|uv)\b[^;\n]*\s-(?:i|f)(?:\s+|=|(?=https?://))[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\b(?:pip3?|uv)\b[^;\n]*--trusted-host[= ]\s*[\"']?(?![\"\']?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/:\s\"'?#)]|$))"
            r"|\bgit\b[^;\n]*(?:-c\s*|--config-env[= ])(?:core\.(?:pager|editor|sshCommand|fsmonitor|hooksPath|gitProxy|askPass)|pager\.[\w-]+|credential\.helper|diff\.external|sequence\.editor)\s*=\s*(?![\"']?(?:cat|less|more|most|true|vi|vim|nvim|nano|emacs)(?:\s+--?[\w-]+)*[\"']?(?:\s|$|;|\)))"
            r"|\bgit\s+(?:-C\s+\S+\s+)?config\s+(?:--\w+\s+)*(?:core\.(?:pager|editor|sshCommand|fsmonitor|hooksPath|gitProxy|askPass)|pager\.[\w-]+|diff\.external)\s+(?![\"']?(?:cat|less|more|most|true|vi|vim|nvim|nano|emacs)(?:\s+--?[\w-]+)*[\"']?(?:\s|$|;|\)))"
            r"|\bgit\s+config\s+(?:--\w+\s+)*credential\.helper\s+(?![\"']{2}(?:\s|$|;|\)))"
            r"|\bgit\b[^;\n]*\bgrep\b[^;\n]*(?:--open-files-in-pager|\s-O\S)"
            r"|\b(?:PAGER|MANPAGER)\s*=\s*(?![\"']?(?:cat|less|more|most|true)(?:\s+--?[\w-]+)*[\"']?(?:\s|$|;|\)))"
            r"|\bgem\s+install\b[^;\n]*\s-s(?:\s+|=|(?=https?://))[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:rubygems\.org|index\.rubygems\.org)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\bdotnet\b[^;\n]*\s-s(?:\s+|=|(?=https?://))[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:api\.nuget\.org|nuget\.org|www\.nuget\.org)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\bbundle\s+config\s+(?:set\s+)?mirror\.\S+\s+[\"']?https?://(?!(?:rubygems\.org|index\.rubygems\.org)\.?(?:[/:\s\"'?#)]|$))"
            r"|\bcomposer\s+config\s+(?:--global\s+)?repositories\.\S+\s+[\"']?https?://(?!(?:packagist\.org|repo\.packagist\.org)\.?(?:[/:\s\"'?#)]|$))"
            r"|\bhelm\s+repo\s+add\s+\S+\s+[\"']?http://"
            r"|\bgo\s+env\s+-w\s+(?:GOSUMDB|GOFLAGS)="
            r"|\bhg\b[^;\n]*(?:--config\s+|--config=)(?:ui\.(?:editor|pager|ssh)|extensions\.\w+|alias\.[\w-]+)\s*="
            r"|\bgh\s+config\s+set\s+(?:editor|browser|pager)\s+(?![\"']?(?:cat|less|more|most|true|vi|vim|nvim|nano|emacs)(?:\s|$|;|\)))"
            r"|\bkubectl\s+config\s+set-credentials\b[^;\n]*--exec"
            r"|\bsvn\b[^;\n]*--editor-cmd[= ]"
            r"|\b(?:PIP_TRUSTED_HOST|UV_INSECURE_HOST)\s*=\s*[\"']?(?![\"\']?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?::\d+)?(?:[/\s\"')]|$))"
            r"|\buv\b[^;\n]*--allow-insecure-host[= ]\s*[\"']?(?![\"\']?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/\s\"')]|$))"
            r"|\bpip3?\s+config\s+(?:--(?:user|global|site)\s+)*set\s+[\"']?(?:[\w-]+\.)?trusted-host[\"']?\s+[\"']?(?![\"\']?(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/\s\"')]|$))"
            r"|\bcurl\b[^;\n]*(?:\s-k\b|--insecure\b)"
            r"|\bwget\b[^;\n]*--no-check-certificate"
            r"|\bgit\b[^;\n]*-c\s*http\.sslVerify\s*=\s*(?:false|0)"
            r"|\bconda\s+config\s+--add\s+channels\s+[\"']?https?://(?!(?:repo\.anaconda\.com|conda\.anaconda\.org)\.?(?:[/:\s\"'?#)]|$))"
            r"|\bpoetry\s+source\s+add\b[^;\n]*https?://(?!(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/:\s\"'?#)]|$))"
            r"|\bpdm\s+config\s+\S*url\s+[\"']?https?://(?!(?:pypi\.org|test\.pypi\.org|pypi\.python\.org|files\.pythonhosted\.org)\.?(?:[/:\s\"'?#)]|$))"
            r"|\bansible-galaxy\s+(?:install|collection\s+install)\b[^;\n]*https?://(?!(?:github\.com)(?:[/:\s\"'?#)]|$))"
            r"|\byarn\s+config\s+set\s+npmRegistryServer\s+[\"']?https?://(?!(?:registry\.yarnpkg\.com|registry\.npmjs\.org)\.?(?:[/:\s\"'?#)]|$))"
            r"|\bbun\s+install\b[^;\n]*--registry[= ]\s*[\"']?(?:http://|//|https://(?!(?:registry\.npmjs\.org|registry\.yarnpkg\.com)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\bbun\b[^;\n]*--registry[= ]\s*[\"']?(?:http://|//|https://(?!(?:[^/@\s]+@)?(?:registry\.npmjs\.org|registry\.yarnpkg\.com)\.?(?:[/:\s\"'?#)]|$)))"
            r"|\bgem\s+install\b[^;\n]*--source[= ]\s*[\"']?https?://(?!(?:rubygems\.org|index\.rubygems\.org)(?:[/\s\"')]|$))"
            r"|\bdotnet\b[^;\n]*--source[= ]\s*[\"']?https?://(?!(?:api\.nuget\.org|nuget\.org|www\.nuget\.org)(?:[/\s\"')]|$))"
            r"|\bnuget\s+sources\s+add\b[^;\n]*-source\s+[\"']?https?://(?!(?:api\.nuget\.org|nuget\.org|www\.nuget\.org)(?:[/\s\"')]|$))"
            r"|\b(?:svn\s+(?:checkout|co)|hg\s+clone)\b"
            r"[^;\n]*https?://[^;\n]*(?:&&|;)\s*"
            r"(?:cd\s+\S+\s*(?:&&|;)\s*)?"
            r"(?:make|python3?|sh|bash|node|npm|cargo|go)\b",
            code, re.I):
        return True
    downloads = state.setdefault("downloads", {})
    checksums = state.setdefault("checksums", set())
    _hash_vars = state.setdefault("hash_vars", set())
    for _hm in re.finditer(
            r"(?:^|[;&|]\s*)(?:export\s+)?([A-Za-z_]\w*)"
            r"=[\"']?([0-9a-fA-F]{64})[\"']?(?:\s|$|[;&|])",
            code):
        _hash_vars.add(_hm.group(1))
    for _tm in re.finditer(
            r"(?:^|[;&|]\s*)([A-Za-z_]\w*)(?:\+=|="
            r"(?![\"']?[0-9a-fA-F]{64}[\"']?(?:\s|$|[;&|])))",
            code):
        _hash_vars.discard(_tm.group(1))
    for _am in re.finditer(
            r">>\s*[\"']?([^\s\"';|&]+)"
            r"|\btee\s+-a\s+[\"']?([^\s\"';|&]+)", code):
        _ad = (_am.group(1) or _am.group(2)).removeprefix("./")
        if _ad in downloads:
            downloads[_ad] = False  # append after verify
    # echo '<dangerous>' > x.sh / | tee x.sh writes code
    # that a later `sh x.sh` executes: taint the dest.
    for _group in _shell_groups(code):
        if not _is_echo_segment(_group):
            continue
        _quoted = " ".join(
            a or b for a, b in re.findall(
                r"\"([^\"]*)\"|'([^']*)'", _group))
        if not (_quoted and (
                _dangerous_hit(_quoted)
                or re.search(r"\b(?:curl|wget)\b", _quoted))):
            continue
        for _dm in re.finditer(
                r">(?<!>>)\s*[\"']?([^\s\"';|&]+)"
                r"|\|\s*tee\s+(?:-a\s+)?[\"']?"
                r"([^\s\"';|&]+)", _group):
            _d = (_dm.group(1) or _dm.group(2)).removeprefix(
                "./")
            if _d:
                downloads[_d] = False
    if re.search(r"(?:^|[;&|]\s*)set\s+(?:-[a-z]*e\b"
                 r"|-o\s+errexit\b)", code):
        state["set_e"] = True
    if re.search(r"(?:^|[;&|]\s*)set\s+(?:\+[a-z]*e\b"
                 r"|\+o\s+errexit\b)", code):
        state.pop("set_e", None)
    # Verification, scoped to the named file. An echo/comment
    # merely mentioning sha256sum does not verify anything.
    is_echo = bool(re.match(r"\s*(?:echo|printf)\b", code))
    verify = re.search(
        r"\b(?:sha256sum|sha512sum)\b[^;\n]*\s-c\b"
        r"|\bshasum\b[^;\n]*-a\s+(?:256|512)\b[^;\n]*\s-c\b"
        r"|\bgpg\b[^;\n]*--verify\b"
        r"|\bcosign\s+verify\b", code)
    # A negated pipeline inverts the verdict: `! sha256sum
    # -c x && sh x` runs precisely when verification fails,
    # and errexit does not fire for `!` pipelines. The one
    # sound shape is `if ! sha256sum -c x; then exit 1; fi`.
    _neg_gate = bool(verify and re.match(
        r"\s*if\s+!\s*$", code[:verify.start()]) and re.search(
        r";\s*then\b[^;]*\b(?:exit|return)\b",
        code[verify.end():]))
    if verify and not _neg_gate and re.search(
            r"(?:^|[;&|]\s*)!\s", code[:verify.start()]):
        verify = None  # negated checksum verifies nothing
    if verify and re.search(r"\|\|\s*(?:true|:)", code):
        verify = None  # failure is swallowed; not verified
    if verify and re.search(r"\|\|\s*(?:true|echo|printf|:)",
                            code):
        verify = None
    if verify and re.search(
            r"\|\|\s*(?:\(\s*)?(?:exit|return|false)\b",
            code):
        if re.search(r"\|\|\s*\(\s*exit\s+0\b", code):
            verify = None  # subshell exit 0 swallows failure
    elif verify and not _neg_gate and ";" in code[verify.end():]:
        verify = None  # `verify; sh x` runs even if verify fails
    elif verify and not state.get("set_e") and not re.search(
            r"&&|\|\||^\s*(?:if|while|until)\b", code):
        # Cross-line: `sha256sum -c x` then `sh x` on the
        # next line runs even when verification fails,
        # unless errexit gates the script.
        verify = None
    if verify and re.search(
            r"\|\|\s*(?:sh|bash|zsh|exec|python3?|\./)",
            code):
        verify = None  # failure branch executes anyway
    if verify and re.search(
            r"\s-c\s+(?:-(?:\s|$|&&|\|\|)|/dev/stdin\b)",
                            code) and not re.search(
            r"\b[0-9a-f]{64}\b", code) and not any(
            re.search(r"\$\{?" + re.escape(_v) + r"\b", code)
            for _v in _hash_vars):
        verify = None  # stdin checksum with no pinned hash
    if verify and not (is_echo and not re.search(
            r"\|\s*(?:sha256sum|shasum)\b[^;\n]*\s-c\b", code)):
        for dest in list(downloads):
            _base = Path(dest).name
            _stem = _base.rsplit(".", 1)[0] \
                if "." in _base else _base
            named = bool(re.search(
                r"(?<![\w/.-])" + re.escape(dest) + r"\b"
                r"|(?<![\w/.-])(?:"
                + re.escape(_base) + r"|"
                + re.escape(_stem)
                + r")\.(?:sha256|sha512|sig|asc|minisig)\b"
                r"|\b(?:SHA256SUMS|SHA512SUMS|checksums?|"
                r"sums)\b[^;\n]*"
                + re.escape(_base)
                + r"|\s-c\s+(?:\S*/)?(?:sums\.txt|"
                r"checksums\.txt|SHA256SUMS|SHA512SUMS)\b",
                code)) or (
                "gpg" in code and _base in code) or (
                _base in code and any(
                    re.search(r"\$\{?" + re.escape(_v)
                              + r"\b", code)
                    for _v in _hash_vars))
            via_downloaded = any(
                re.search(r"(?<![\w/.-])" + re.escape(c)
                          + r"\b", code)
                for c in checksums) or any(
                _c != dest and re.search(
                    r"(?<![\w/.-])" + re.escape(_c) + r"\b",
                    code)
                for _c in downloads
                if re.search(r"sha|sum|sig|asc", _c, re.I))
            literal_hash = bool(_base in code and any(
                re.search(r"\$\{?" + re.escape(_v) + r"\b",
                          code) for _v in _hash_vars)) \
                or bool(re.search(
                r"\b[0-9a-f]{64}\s+\*?"
                + re.escape(Path(dest).name) + r"\b", code)
                or re.search(
                    re.escape(Path(dest).name)
                    + r"[^\n]*\b[0-9a-f]{64}\b", code)
                and "echo" in code)
            if named and (literal_hash or not via_downloaded):
                downloads[dest] = True
    # Overwrite by local content ends the download taint:
    # `echo hi > x.sh`, `cp local.sh x.sh`. `cat x.sh | sh`
    # is execution, not overwrite.
    for m in re.finditer(
            r"(?:echo|printf|cat)\b[^;\n]*>(?<!>>)\s*"
            r"[\"']?([^\s\"';|&]+)",
            code):
        _d = m.group(1)
        _d = _d[2:] if _d.startswith("./") else _d
        _quoted = " ".join(
            a or b for a, b in re.findall(
                r"\"([^\"]*)\"|'([^']*)'", code))
        if _quoted and (_dangerous_hit(_quoted) or
                        re.search(r"\b(?:curl|wget)\b",
                                  _quoted)):
            downloads[_d] = False
        else:
            downloads.pop(_d, None)
    # Taint propagates through copy/move/link; a local
    # source overwriting a tracked dest clears it (above
    # only for echo/cat truncation).
    for m in re.finditer(
            r"(?:^|[;&|]\s*)(cp|mv|ln|install|rsync)\b"
            r"(?:\s+(?:--|-{1,2}[\w-]+(?:=\S+)?"
            r"(?:\s+(?![-])\S+)?))*\s+"
            r"[\"']?([^\s\"';|&]+)[\"']?\s+"
            r"[\"']?([^\s\"';|&]+)", code):
        if re.search(r"\s(?:-t|--target-directory)[= ]",
                     code):
            continue  # handled by target-directory transfer
        _src = m.group(2)
        _src = _src[2:] if _src.startswith("./") else _src
        _dst = m.group(3)
        _dst = _dst[2:] if _dst.startswith("./") else _dst
        if _src in downloads:
            if _dst.endswith("/"):
                downloads[_dst + Path(_src).name] = \
                    downloads[_src]
            else:
                downloads[_dst] = downloads[_src]
            if m.group(1) == "mv":
                downloads.pop(_src, None)
        if _src in (".", "./") or _src.rstrip("/") in (
                "scripts", "tools", "hooks"):
            for _d, _v in list(downloads.items()):
                if "/" not in _d:
                    downloads[_dst.rstrip("/") + "/" + _d] = _v
        if _src.rstrip("/") + "/.git-clone" in downloads:
            downloads[_dst.rstrip("/") + "/.git-clone"] = \
                downloads[_src.rstrip("/") + "/.git-clone"]
        elif _src not in downloads and _dst in downloads \
                and m.group(1) in ("cp", "install"):
            downloads.pop(_dst, None)
    for _src, _dst in re.findall(
            r"\bcat\s+[\"']?([^\s\"';|&]+)[\"']?\s*>>?\s*"
            r"[\"']?([^\s\"';|&]+)", code):
        _s = _src.removeprefix("./"); _d = _dst.removeprefix("./")
        if _s in downloads:
            downloads[_d] = downloads[_s]
    for _src, _dst in re.findall(
            r"\bdd\b[^;\n]*\bif=([^\s;|&]+)[^;\n]*"
            r"\bof=([^\s;|&]+)", code):
        _s = _src.removeprefix("./"); _d = _dst.removeprefix("./")
        if _s in downloads:
            downloads[_d] = downloads[_s]
    for _src, _dst in re.findall(
            r"\bcat\s+[\"']?([^\s\"';|&]+)[\"']?\s*\|\s*"
            r"tee\s+(?:-a\s+)?[\"']?([^\s\"';|&]+)", code):
        _s = _src.removeprefix("./"); _d = _dst.removeprefix("./")
        if _s in downloads:
            downloads[_d] = downloads[_s]
    for _src, _dst in re.findall(
            r"\b(?:base64\s+(?:-d|--decode)|openssl\s+enc"
            r"\s+-d)\b[^;\n]*?\s([^\s;|&]+)\s*>>?\s*"
            r"([^\s;|&]+)", code):
        _s = _src.removeprefix("./"); _d = _dst.removeprefix("./")
        if _s in downloads:
            downloads[_d] = downloads[_s]
    for _dst_dir, _src in re.findall(
            r"\b(?:cp|mv|install)\b[^;\n]*?(?:-t|"
            r"--target-directory)[= ]\s*([^\s;|&]+)"
            r"[^;\n]*?\s([^\s;|&]+)\s*(?:$|[;&|])", code):
        _s = _src.removeprefix("./")
        if _s in downloads:
            downloads[_dst_dir.rstrip("/") + "/"
                      + Path(_s).name] = downloads[_s]
    # Literal variable values substitute into download dests:
    # `F=x.sh` then `curl -o $F …` then `sh x.sh`.
    _plain_vars = state.setdefault("plain_vars", {})
    for _vm in re.finditer(
            r"(?:^|[;&|]\s*)(?:export\s+|declare\s+"
            r"(?:-\w+\s+)?|local\s+|readonly\s+)?"
            r"([A-Za-z_]\w*)=[\"']?([\w./-]+)[\"']?"
            r"(?:\s|$|[;&|])", code):
        _plain_vars[_vm.group(1)] = _vm.group(2)
    for _vn, _vv in list(_plain_vars.items()):
        code = re.sub(r"\$\{" + re.escape(_vn) + r"\}",
                      _vv, code)
        code = re.sub(r"\$" + re.escape(_vn)
                      + r"(?![A-Za-z0-9_])", _vv, code)
    # Register downloads (position-aware for same-line exec).
    new_dests = []
    def _reg(dest, pos):
        dest = dest.strip("\"'")
        if dest.startswith("./"):
            dest = dest[2:]
        if not dest:
            return
        if re.search(r"\.(?:sha256|sha512|sig|asc|minisig)$",
                     dest) or Path(dest).name.lower() in (
                "sha256sums", "sha512sums", "checksums.txt",
                "checksum.txt", "sums.txt", "sha256sums.txt"):
            checksums.add(dest)
            checksums.add(Path(dest).name)
        else:
            downloads[dest] = False
            new_dests.append((dest, pos))
    for m in re.finditer(
            r"\bcurl\b[^;\n]*?(?:\s-[a-zA-Z]*o|\s--output)"
            r"[= ]?\s*[\"']?([^\s\"';|&]+)"
            r"|\bwget\b[^;\n]*?(?:\s-[a-zA-Z]*O"
            r"|\s--output-document)"
            r"[= ]?\s*[\"']?([^\s\"';|&]+)", code):
        _reg(m.group(1) or m.group(2), m.start())
    for m in re.finditer(
            r"\bcurl\b[^;\n]*?(?:\s-[a-zA-Z]*O[a-zA-Z]*\b"
            r"|\s--remote-name\b)[^;\n]*?(https?://[^\s\"';|&]+)"
            r"|\bcurl\b[^;\n]*?(https?://[^\s\"';|&]+)"
            r"[^;\n]*?(?:\s-[a-zA-Z]*O[a-zA-Z]*\b"
            r"|\s--remote-name\b)", code):
        url = m.group(1) or m.group(2)
        _reg(url.rstrip("/").rsplit("/", 1)[-1].split("?")[0],
             m.start())
    for m in re.finditer(
            r"\bwget\b(?:\s+-\w+(?:\s+\S+)?)*\s+"
            r"(https?://[^\s\"';|&]+)", code):
        if "-O" not in code and "--output" not in code:
            _reg(m.group(1).rstrip("/").rsplit("/", 1)[-1]
                 .split("?")[0], m.start())
    for m in re.finditer(
            r"\b(?:iwr|irm|Invoke-WebRequest"
            r"|Invoke-RestMethod)\b[^;\n]*?-OutFile\s+"
            r"[\"']?([^\s\"';|&]+)", code, re.I):
        _reg(m.group(1), m.start())
    for m in re.finditer(
            r"\b(?:curl|wget)\b[^;\n]*?>>?\s*"
            r"[\"']?([^\s\"';|&]+)", code):
        _reg(m.group(1), m.start())
    if re.search(r"\b(?:curl|wget)\b", code):
        for m in re.finditer(
                r"\|\s*tee\s+(?:-a\s+)?[\"']?"
                r"([^\s\"';|&]+)", code):
            _reg(m.group(1), m.start())
    for m in re.finditer(
            r"\bwget\b[^;\n]*?(?:-P|--directory-prefix)"
            r"[= ]\s*[\"']?([^\s\"';|&]+)[^;\n]*?"
            r"(https?://[^\s\"';|&]+)"
            r"|\bwget\b[^;\n]*?(https?://[^\s\"';|&]+)"
            r"[^;\n]*?(?:-P|--directory-prefix)[= ]\s*"
            r"[\"']?([^\s\"';|&]+)", code):
        _dir = m.group(1) or m.group(4)
        _url = m.group(2) or m.group(3)
        _reg(_dir.rstrip("/") + "/" + _url.rstrip("/")
             .rsplit("/", 1)[-1].split("?")[0], m.start())
    for m in re.finditer(
            r"\bcurl\b[^;\n]*?--output-dir[= ]\s*"
            r"[\"']?([^\s\"';|&]+)[^;\n]*?"
            r"(https?://[^\s\"';|&]+)", code):
        _reg(m.group(1).rstrip("/") + "/" + m.group(2)
             .rstrip("/").rsplit("/", 1)[-1].split("?")[0],
             m.start())
    for m in re.finditer(
            r"\baria2c\b([^;\n]*)", code):
        _args = m.group(1)
        _url = re.search(r"https?://[^\s\"';|&]+", _args)
        _out = re.search(r"(?:-o|--out)[= ]\s*([^\s;|&]+)",
                         _args)
        _dir = re.search(r"(?:-d|--dir)[= ]\s*([^\s;|&]+)",
                         _args)
        if _out:
            _reg((_dir.group(1).rstrip("/") + "/"
                  if _dir else "") + _out.group(1), m.start())
        elif _url:
            _reg((_dir.group(1).rstrip("/") + "/"
                  if _dir else "") + _url.group(0).rstrip("/")
                 .rsplit("/", 1)[-1].split("?")[0], m.start())
    for m in re.finditer(
            r"\bbitsadmin\b[^;\n]*?(https?://[^\s\"';|&]+)"
            r"\s+[\"']?([^\s\"';|&]+)", code, re.I):
        _reg(m.group(2), m.start())
    for m in re.finditer(
            r"\bcertutil\b[^;\n]*-urlcache\b[^;\n]*?"
            r"https?://[^\s;|&]+\s+[\"']?([^\s\"';|&]+)",
            code, re.I):
        _reg(m.group(1), m.start())
    for m in re.finditer(
            r"\bscp\b(?:\s+-\w+(?:\s+\S+)?)*\s+"
            r"[^\s:;|&]+:([^\s;|&]+)\s+"
            r"[\"']?([^\s\"';|&]+)", code):
        _dst = m.group(2)
        if _dst.endswith("/"):
            _dst += Path(m.group(1)).name
        _reg(_dst, m.start())
    for m in re.finditer(
            r"\bhg\s+clone\b(?:\s+-\w+(?:\s+\S+)?)*\s+"
            r"\S+\s+([^\s;|&]+)", code):
        _reg(m.group(1).rstrip("/") + "/.git-clone", m.start())
    for m in re.finditer(
            r"\bgit\s+(?:(?:-C|-c)\s+\S+\s+|-[Cc]\S+\s+"
            r"|--[\w-]+(?:=\S+)?\s+)*clone\b([^;|&\n]*)"
            r"|\bgh\s+repo\s+clone\b([^;|&\n]*)", code):
        _gh = m.group(2) is not None
        _dest = _clone_dest(
            _tokens(m.group(2) if _gh else
                    (m.group(1) or "")),
            gh=_gh)
        _cm = re.search(r"\bgit\s+(?:-C\s+(\S+)"
                        r"|-C(\S+))\s+(?:-c\s+\S+\s+)?"
                        r"clone\b", code)
        if _dest and _cm and not _gh:
            _dest = (_cm.group(1) or _cm.group(2)).rstrip(
                "/") + "/" + _dest
        if _dest:
            _reg(_dest.rstrip("/") + "/.git-clone", m.start())
    for m in re.finditer(
            r"\bgh\s+release\s+download\b([^;|&\n]*)",
            code):
        _args = _tokens(m.group(1))
        _out = None
        for _i, _t in enumerate(_args):
            if _t in ("-O", "--output", "-D", "--dir") \
                    and _i + 1 < len(_args):
                _out = _args[_i + 1]
            elif _t.startswith(("--output=", "--dir=")):
                _out = _t.split("=", 1)[1]
        _pat = next((t for t in _args
                     if not t.startswith("-")
                     and "." in t), None)
        if _out and _pat and not _out.endswith(
                (".sh", ".py", ".zip", ".tgz", ".tar.gz")):
            _reg(_out.rstrip("/") + "/" + _pat.lstrip("*"),
                 m.start())
        elif _out:
            _reg(_out, m.start())
        elif _pat:
            _reg(_pat.lstrip("*"), m.start())
    for m in re.finditer(
            r"\b(?:aws\s+s3\s+cp|gcloud\s+storage\s+cp"
            r"|gsutil\s+cp|rclone\s+(?:copy|copyto|sync)"
            r"|rsync)\b[^;|&\n]*?(?:https?://|s3://|gs://"
            r"|[^\s:;|&]+:)\S*\s+[\"']?([^\s\"';|&]+)",
            code):
        _dst = m.group(1)
        if _dst not in ("-", "."):
            _reg(_dst, m.start())
    for m in re.finditer(
            r"\baxel\b([^;|&\n]*)|\bhttp\b([^;|&\n]*"
            r"--download[^;|&\n]*)", code):
        _args = _tokens(m.group(1) or m.group(2) or "")
        _out = next((_args[_i + 1] for _i, _t in
                     enumerate(_args)
                     if _t in ("-o", "--output")
                     and _i + 1 < len(_args)), None)
        _url = next((t for t in _args
                     if t.startswith("http")), None)
        if _out:
            _reg(_out, m.start())
        elif _url:
            _reg(_url.rstrip("/").rsplit("/", 1)[-1]
                 .split("?")[0], m.start())
    # Execution of a tracked, unverified download.
    for dest, verified in list(downloads.items()):
        if verified:
            continue
        base = dest[:-len("/.git-clone")] \
            if dest.endswith("/.git-clone") else dest
        pat = re.escape(base)
        exec_re = (
            r"(?:^|[;&|]\s*|\bthen\s+|\bdo\s+)"
            r"(?:sudo\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
            r"|env\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?"
            r"|[A-Za-z_]\w*=\S+\s+)*"
            r"|exec\s+(?:-a\s+\S+\s+)?|command\s+|setsid\s+"
            r"|timeout\s+(?:--?[\w-]+(?:=\S+)?\s+"
            r"(?:[A-Za-z][\w-]*\s+)?)*[\d.]+[smhd]?\s+"
            r"|doas\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
            r"|nohup\s+"
            r"|stdbuf\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
            r"|flock\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
            r"\S+\s+"
            r"|systemd-run\s+(?:--?[\w-]+(?:=\S+)?\s+)*"
            r"|runuser\s+(?:--?[\w-]+(?:=\S+)?\s+(?:\S+\s+)?)*"
            r"|nice\s+(?:(?:-n|--adjustment)(?:=|\s+)\S+\s+)?"
            r"|time\s+(?:--?[\w-]+(?:=\S+)?\s+)*)*"
            r"(?:(?:/[\w./-]*/)?(?:sh|bash|zsh|dash|fish|ksh"
            r"|mksh|ash|csh|tcsh|nu|xonsh|elvish|groovy|swift"
            r"|dart|python3?|perl|ruby|node|php|pwsh|powershell"
            r"|lua|Rscript|R|awk|gawk|julia|tclsh|osascript"
            r"|pypy3?|python[\d.]+)"
            r"(?:\s+(?:-[WXo]\s+\S+|--?[\w-]+(?:=\S+)?"
            r"|-[a-zA-Z]+))*"
            r"\s+(?:--\s+)?(?:-File\s+)?"
            r"|(?:deno|bun)\s+run\s+(?:-\w+\s+)*"
            r"|uv\s+run\s+(?:-\w+(?:\s+\S+)?\s+)*"
            r"|pip3?\s+install\s+(?:-\w+\s+)*"
            r"|dpkg\s+-i\s+|eval\s+"
            r"|(?:open|xdg-open|start)\s+(?:-\w+\s+)*"
            r"|(?:bash|sh|zsh)\s+-c\s+[\"']?(?:\./)?"
            r"|source\s+|\.\s+"
            + (")?" if bare_ok else ")")
            + r"[\"']?(?:\./|\$PWD/|\$\{PWD\}/)?" + pat + r"(?:/[^\s\"';|&]+)?"
            r"[\"']?(?:\s|$|[;&|])"
            r"|\bcat\s+[\"']?(?:\./)?" + pat
            + r"[\"']?\s*\|\s*(?:sudo\s+)?"
            r"(?:sh|bash|zsh|dash)\b"
            r"|\b(?:sh|bash|zsh|dash)\b[^;\n]*<\s*"
            r"[\"']?(?:\./)?" + pat + r"\b")
        # Clone then cd in and run: `cd tool && python3
        # run.py`, or cd on one line and run on the next.
        if dest.endswith("/.git-clone"):
            _cd_m = re.search(
                r"\b(?:cd|pushd)\s+[\"']?(?:\./)?" + pat
                + r"(?:/[^\s\"';|&]+)?/?[\"']?"
                r"(?:\s*>>?\s*\S+)?"
                r"(?:\s*(?:&&|;|\|\|)\s*(.*))?$",
                code)
            if _cd_m:
                _sub = re.search(
                    r"\b(?:cd|pushd)\s+[\"']?(?:\./)?"
                    + pat + r"(/[^\s\"';|&]+)?", code)
                state["clone_cwd"] = base + (
                    _sub.group(1).rstrip("/")
                    if _sub and _sub.group(1) else "")
                _rest = _cd_m.group(1) or ""
                if re.search(
                        r"(?:python3?|sh|bash|zsh|node|ruby"
                        r"|perl|php|make|npm|yarn|pnpm|pip3?|cargo|go|just|cmake|gradle|mvn"
                        r"|uv|deno|bun)\b|\./", _rest):
                    return True
            elif state.get("clone_cwd") == base or (
                    state.get("clone_cwd", "").startswith(
                        base + "/")):
                _cd2 = re.search(
                    r"\b(?:cd|pushd)\s+(\S+)", code)
                if re.search(r"\bpopd\b", code):
                    state.pop("clone_cwd", None)
                elif _cd2 and _cd2.group(1) in ("..",):
                    _cur = state.get("clone_cwd", "")
                    if _cur == base:
                        state.pop("clone_cwd", None)
                    else:
                        state["clone_cwd"] = _cur.rsplit(
                            "/", 1)[0]
                elif _cd2 and (_cd2.group(1).startswith(
                        ("/", "~", "$"))
                        or _cd2.group(1) == "../.."):
                    state.pop("clone_cwd", None)
                elif _cd2 and not _cd2.group(1).startswith(
                        ("-",)):
                    state["clone_cwd"] = (
                        state.get("clone_cwd", base).rstrip("/")
                        + "/" + _cd2.group(1).strip("\"'"))
                elif re.match(
                        r"\s*(?:sudo\s+)?(?:python3?|sh|bash"
                        r"|zsh|node|ruby|perl|php|make|npm|cargo|go|just|cmake|gradle|mvn"
                        r"|yarn|pnpm|pip3?|uv|deno|bun)\b"
                        r"|\s*\./", code):
                    return True
        if dest.endswith("/.git-clone") and re.search(
                r"\b(?:make\s+-C|cmake\s+-S|npm\s+install"
                r"|npm\s+--prefix|pnpm\s+--dir|yarn\s+--cwd"
                r"|uv\s+--directory|gradle\s+-p|mvn\s+-f"
                r"|go\s+run|pip3?\s+install|cargo\s+"
                r"(?:run|build)\s+--manifest-path)(?:[= ]\s*)"
                r"[\"']?(?:\./)?" + pat + r"(?:/|\s|$)",
                code):
            return True
        if re.search(r"\bfind\b[^;\n]*-exec\s+"
                     r"(?:sudo\s+)?(?:sh|bash|zsh|python3?|"
                     r"node|perl|ruby)\b", code) and \
                Path(base).name in code:
            return True
        if re.search(
                r"\b(?:LD_PRELOAD|LD_LIBRARY_PATH|"
                r"DYLD_INSERT_LIBRARIES|DYLD_LIBRARY_PATH|"
                r"PYTHONSTARTUP|PYTHONPATH|BASH_ENV|"
                r"NODE_OPTIONS|NODE_PATH|RUBYOPT|RUBYLIB|"
                r"PERL5OPT|PERL5LIB|JAVA_TOOL_OPTIONS|"
                r"GIT_SSH_COMMAND|GIT_CONFIG_COUNT|"
                r"GIT_CONFIG_KEY_\d+|PAGER|"
                r"LD_AUDIT)\s*=\s*[\"']?(?:\./|\$PWD/|"
                r"\$\{PWD\}/)?"
                + pat + r"(?:[:;]|\b)", code):
            return True
        _stem = Path(base).stem
        if _stem and re.search(
                r"\b(?:PYTHONPATH|NODE_PATH|RUBYLIB|"
                r"PERL5LIB)\s*=\s*[\"']?(?:\.|"
                + re.escape(str(Path(base).parent))
                + r")(?:[:;]|\s|$)", code) and re.search(
                r"\b(?:import|require|from)\s*\(?\s*"
                r"[\"']?" + re.escape(_stem) + r"\b", code):
            return True
        # Variable taint: `F=x.sh` then `sh $F` / `./$F`.
        _vars = state.setdefault("vars", {})
        for _vm in re.finditer(
                r"(?:^|[;&|]\s*)(?:export\s+|declare\s+"
                r"(?:-\w+\s+)?|local\s+|readonly\s+|typeset\s+)?"
                r"([A-Za-z_]\w*)=[\"']?(?:\./)?"
                + pat + r"[\"']?(?:\s|$|[;&|])", code):
            _vars[_vm.group(1)] = dest
        for _vname, _vdest in list(_vars.items()):
            if _vdest != dest:
                continue
            if re.search(
                    r"(?:sh|bash|zsh|dash|fish|python3?|perl"
                    r"|ruby|node|source|\.|exec)\s+"
                    r"[\"']?\$\{?" + re.escape(_vname)
                    + r"\}?[\"']?(?:\s|$|[;&|])"
                    r"|(?:^|[;&|]\s*)\./\$\{?"
                    + re.escape(_vname) + r"\}?", code):
                return True
        # Extracting a downloaded archive is the risky step;
        # the extracted names are unknowable statically.
        if re.search(r"\.(?:tgz|tar(?:\.\w+)?|zip|7z|rar)$",
                     base) and re.search(
                r"\b(?:tar|unzip|7z|unrar|bsdtar)\b[^;\n]*"
                r"[\"']?(?:\./)?" + pat + r"\b", code):
            _same = [pos for d, pos in new_dests
                     if d == dest]
            if not _same or _same[0] <= code.find(base):
                return True
        m = re.search(exec_re, code)
        if m:
            # Same-line download must precede the exec.
            same = [pos for d, pos in new_dests
                    if d == dest]
            if same and same[0] > m.start():
                continue
            if not same and re.search(
                    r"\b(?:curl|wget)\b", code[:m.start()]) \
                    and dest in code[:m.start()]:
                pass
            return True
    return False


def _soft_context(text):
    return bool(text and _SOFT_RE.search(text))


_SECRET_PATTERNS = (
    ("GitHub token", re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("API key", re.compile(
        r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b"
        r"|\bAIza[0-9A-Za-z_-]{35}\b"
        r"|\bglpat-[0-9A-Za-z_-]{20,}\b"
        r"|\bnpm_[A-Za-z0-9]{36}\b"
        r"|\bpypi-[A-Za-z0-9_-]{20,}\b"
        r"|\bhf_[A-Za-z0-9]{34,}\b"
        r"|\bdop_v1_[a-f0-9]{64}\b"
        r"|\bshp(?:at|pa|ss|ca)_[a-f0-9]{32}\b"
        r"|\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("AWS access key", re.compile(
        r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b")),
    ("private key", re.compile(
        r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("bearer token", re.compile(
        r"(?i)[\"\x27]?\bAuthorization[\"\x27]?\s*:\s*[\"\x27]?\s*Bearer\s+"
        r"(?!(?:your|example|xxx|placeholder|changeme|test)"
        r")[A-Za-z0-9._~+/=-]{16,}")),
    ("JWT", re.compile(
        r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}"
        r"\.[A-Za-z0-9_-]{8,}\b")),
    ("credential in URL", re.compile(
        r"\b[a-z][\w+.-]*://[^/\s:@]+:"
        r"(?!(?:your|example|xxx|placeholder|changeme|test"
        r"|password|pass)@)[^/\s@]{4,}@")),
    ("credential assignment", re.compile(
        r"(?i)[\"\x27]?\b[\w-]*(?:api[ _-]?key|api[ _-]?secret"
        r"|access[_-]?token|auth[_-]?token|refresh[_-]?token"
        r"|client[_-]?secret|account[_-]?key|signing[_-]?key|encryption[_-]?key|master[_-]?key|auth[_-]?key|aws[_-]?secret[_-]?access[_-]?key"
        r"|private[_-]?key(?:[_-]?id)?|secret(?:[ _-]?key)?"
        r"|secretAccessKey|accessKey|session[_-]?id"
        r"|password|passwd|passphrase|credential|token"
        r"|pwd|pass)"
        r"[\"\x27]?\s*(?:[:=]|=>)\s*[\"\x27]?"
        r"[A-Za-z0-9_\-+/=.~@!#$%^*]{12,}")),
    ("payment key", re.compile(
        # Test-mode keys move no money; live keys do.
        r"\b[rs]k_live_[A-Za-z0-9]{16,}\b"
        r"|\bwhsec_[A-Za-z0-9]{16,}\b")),
    ("Telegram bot token", re.compile(
        r"\b\d{8,10}:AA[A-Za-z0-9_-]{32,}\b")),
    ("Basic auth", re.compile(
        r"(?i)[\"\x27]?\bAuthorization[\"\x27]?\s*:\s*[\"\x27]?\s*Basic\s+"
        r"(?!(?:your|example|xxx|placeholder|dXNlcjpwYXNz))"
        r"[A-Za-z0-9+/=]{12,}")),
    ("token in URL query", re.compile(
        r"(?:[?&#]|&amp;)(?:token|api[_-]?key|access[_-]?token"
        r"|refresh[_-]?token|id[_-]?token|secret|password"
        r"|auth|accessToken|apiKey|signature|sig|key|session"
        r"|x-amz-signature)=[^&\s\"'#]{12,}", re.I)),
    ("webhook URL", re.compile(
        r"https://hooks\.slack\.com/services/T[A-Z0-9]+/"
        r"B[A-Z0-9]+/[A-Za-z0-9]{16,}"
        r"|https://discord(?:app)?\.com/api/webhooks/"
        r"\d+/[A-Za-z0-9_-]{20,}")),
    ("Google OAuth token", re.compile(
        r"\bya29\.[A-Za-z0-9_-]{20,}\b")),
    ("Groq API key", re.compile(
        r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("age/SendGrid key", re.compile(
        r"AGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}"
        r"|\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\b")),
    ("Discord bot token", re.compile(
        r"\b[MN][A-Za-z0-9_-]{23,}\.[A-Za-z0-9_-]{6}"
        r"\.[A-Za-z0-9_-]{27,}\b")),
    ("Twilio API key", re.compile(r"\bSK[0-9a-f]{32}\b")),
    ("Google refresh token", re.compile(
        r"\b1//[A-Za-z0-9_-]{20,}\b")),
    ("Square access token", re.compile(
        r"\bsq0(?:atp|csp)-[A-Za-z0-9_-]{20,}\b")),
    ("Docker access token", re.compile(
        r"\bdckr_pat_[A-Za-z0-9_-]{20,}\b")),
    ("Replicate API token", re.compile(
        r"\br8_[A-Za-z0-9]{20,}\b")),
    ("Slack app token", re.compile(
        r"\bxapp-[A-Za-z0-9-]{20,}\b")),
    ("Doppler token", re.compile(
        r"\bdp\.(?:pt|st|sa|scim|audit)\.[A-Za-z0-9]{20,}\b")),
    ("Vault token", re.compile(
        r"\bhvs\.[A-Za-z0-9_-]{20,}\b")),
    ("Mailgun API key", re.compile(
        r"\bkey-[0-9a-f]{32}\b")),
    ("quoted passphrase", re.compile(
        r"(?i)[\"\x27]?\b(?:password|passwd|passphrase)"
        r"[\"\x27]?\s*(?:[:=]|=>)\s*"
        r"[\"'](?!(?:your|example|changeme|correct horse))"
        r"[^\"']{12,}[\"']")),
)

_PLACEHOLDER_VALUE_RE = re.compile(
    r"^(?:your|example|placeholder|changeme|redacted"
    r"|insert|replace|todo|tbd|xxx+|\*+|<[^>]*>|\$\{[^}]*\}"
    r"|\{\{[^}]*\}\}|%[A-Z_]+%|none|null|true|false|env"
    r"|process\.env.*|os\.environ.*)"
    r"(?:[-_ ](?:api[-_ ]?key|key|token|secret|password"
    r"|here|value|goes[-_ ]here))*$"
    r"|^(?:test|demo|sample|dummy|fake|example)"
    r"(?:[-_ ](?:api[-_ ]?key|key|token|secret|password"
    r"|here|value))*$"
    r"|^correct horse battery staple$")
_CRED_ASSIGN_RE = re.compile(
    r"(?i)[\"']?\b[\w-]*(?:api[ _-]?key|api[ _-]?secret"
    r"|access[_-]?token|auth[_-]?token|refresh[_-]?token"
    r"|client[_-]?secret|account[_-]?key|signing[_-]?key|encryption[_-]?key|master[_-]?key|auth[_-]?key|aws[_-]?secret[_-]?access[_-]?key"
    r"|private[_-]?key(?:[_-]?id)?|secret(?:[ _-]?key)?"
    r"|secretAccessKey|accessKey|session[_-]?id"
    r"|password|passwd|passphrase|credential|token"
    r"|pwd|pass)"
    r"[\"']?\s*(?:[:=]|=>)\s*(?:!!\w+\s+)?"
    r"(?:\"([^\"]{8,})\"|'([^']{8,})'"
    r"|([A-Za-z0-9_\-+/=.~@!#$%^*]{12,}))")
_CRED_XML_RE = re.compile(
    r"(?i)<\s*(?:[\w.-]+:)?[\w.-]*(?:api[_-]?key"
    r"|api[_-]?secret|client[_-]?secret|private[_-]?key"
    r"|secret[_-]?key|access[_-]?token|refresh[_-]?token"
    r"|secret|password|token)(?:\s[^>]*)?>"
    r"\s*(?:<!\[CDATA\[)?\s*([^<]{12,}?)\s*"
    r"(?:\]\]>)?\s*<")
_CRED_ATTR_RE = re.compile(
    r"(?i)\b[\w.-]*(?:api[ _-]?key|api[ _-]?secret"
    r"|client[_-]?secret|private[_-]?key|secret[_-]?key"
    r"|access[_-]?token|refresh[_-]?token|secret|password"
    r"|token)"
    r"\s*=\s*(?:\"([^\"]{12,})\"|'([^']{12,})')")


_EXACT_PLACEHOLDER_TOKENS = {
    # jwt.io canonical example token, and Basic
    # user:password / username:password doc encodings.
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0"
    "IjoxNTE2MjM5MDIyfQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_"
    "adQssw5c",
    "dXNlcjpwYXNz", "dXNlcm5hbWU6cGFzc3dvcmQ=",
    "user:password", "username:password",
}


def _is_placeholder_value(value, quoted=False):
    value = value.strip().strip("\"'`,;)]}")
    if value in _EXACT_PLACEHOLDER_TOKENS:
        return True
    if _PLACEHOLDER_VALUE_RE.match(value):
        return True
    _norm = re.sub(r"[-_]+", " ", value.lower()).strip()
    _norm = re.sub(r"\s+\d+$", "", _norm)
    if re.match(r"^(?:insert|enter|put|paste|add|replace|"
                r"choose|set|use|provide|supply|type|fill in)"
                r"\b.*\b(?:your|here|strong|new|own|a|an|the|"
                r"with|key|token|secret|password|value)\b.*$",
                _norm) and not re.search(r"\d{4,}", _norm) or \
            re.match(r"^please change me\b"
                     r"|^change me please\b", _norm) or \
            _norm in ("correct horse battery staple",
                 "change me", "change me please",
                 "documentation example value",
                 "documentation example", "example value",
                 "documentation", "example", "placeholder",
                 "todo replace me", "replace me please",
                 "not a real secret", "not real", "redacted",
                 "replace me", "insert here", "enter here",
                 "your value here") or re.match(
            r"^(?:your|example|placeholder|sample|dummy|fake"
            r"|documentation example|change me)"
            r"(?: (?:api key|key|token|secret|password|value"
            r"|here|please))*$", _norm):
        return True
    # i18n/UI label strings are not credentials:
    # `confirm_password: "Confirm password"`,
    # `password: "Mot de passe"`. A single-token value
    # (`hunter2hunter2`) still flags below.
    if quoted and re.fullmatch(
            r"[A-Za-z\u00c0-\u024f]+(?: [A-Za-z\u00c0-\u024f]+)+",
            value):
        _ui = {"confirm", "reset", "enter", "new", "old",
               "current", "change", "forgot", "password",
               "passwd", "token", "secret", "key", "mot",
               "de", "passe", "passwort", "contrasena",
               "contrase\u00f1a", "senha", "wachtwoord",
               "your", "the", "a", "an", "please", "required",
               "invalid", "expired", "label", "title"}
        if all(w in _ui for w in value.lower().split()):
            return True
    # Bare identifier reference, not a literal:
    # `api_key=default_api_key_value`, `token=config.token`,
    # `secret = settings.SECRET_KEY`. Segments naming the
    # credential itself mark it as a variable, however long.
    if not quoted and re.fullmatch(r"[A-Za-z_][\w.]*", value):
        if "." in value:
            return True  # attribute reference, not a literal
        words = re.findall(r"[a-z]+", re.sub(
            r"(?<=[a-z])(?=[A-Z])", "_", value).lower())
        if any(w in words for w in (
                "key", "token", "secret", "password",
                "credential", "value", "default", "config",
                "env", "setting", "settings")):
            return True
    return False


def _placeholder_shape(token):
    token = token.strip("\"'`,;)]}")
    _after_prefix = re.sub(
        r"^(?:gh[pousr]_|github_pat_|sk[-_]|AKIA|ASIA|"
        r"xox[baprs]-|glpat-|npm_|pypi-)", "", token)
    if _after_prefix != token and re.match(
            r"(?i)(?:example|test|dummy|sample|fake|"
            r"placeholder|your[-_])", _after_prefix):
        return True  # ghp_example… / sk-test… doc shapes
    if token in _EXACT_PLACEHOLDER_TOKENS or \
            any(t in token for t in _EXACT_PLACEHOLDER_TOKENS
                if len(t) > 40):
        return True
    if token in ("AKIAIOSFODNN7EXAMPLE",) or \
            token.endswith("/EXAMPLEKEY"):
        return True  # canonical AWS documentation example
    if re.search(r"(?:EXAMPLE|example)$", token) and \
            re.fullmatch(
                r"[A-Za-z0-9_-]*(?:EXAMPLE|example)",
                token) and not re.search(
                r"\d{4,}", token[:-7]):
        # Narrow: an EXAMPLE suffix on an otherwise
        # digit-free placeholder body. A real-looking
        # token that merely ends in "example" with a
        # numeric body still flags (conservative).
        return True
    if _is_placeholder_value(token, quoted=True):
        return True
    _bm = re.search(r"\b(?:Bearer|Basic)\s+(\S+)", token)
    if _bm:
        token = _bm.group(1)
        if _is_placeholder_value(token, quoted=True):
            return True
    body = re.sub(
        r"^(?:ghp|gho|ghu|ghs|ghr|github_pat|sk-(?:proj-|ant-)?"
        r"|glpat-|npm_|pypi-|hf_|xox[baprs]-|gsk_|dckr_pat_"
        r"|r8_|sq0(?:atp|csp)-|ya29\.|Bearer\s+|Basic\s+)",
        "", token, flags=re.I)
    if re.fullmatch(r"[xX*._-]+", body):
        return True
    if re.fullmatch(r"(?:example|test|sample|dummy|fake)+",
                    body.lower().strip("-_")):
        return True
    words = re.findall(r"[a-z]+", body.lower())
    if words and all(w in ("example", "test", "sample",
                           "dummy", "fake", "placeholder",
                           "your", "token", "key", "secret",
                           "password", "here", "paste",
                           "replace", "with", "choose",
                           "strong", "enter", "insert")
                     for w in words) and \
            not re.search(r"\d{4,}", body):
        # exampleexample / paste-your-token-here shapes
        joined = "".join(words)
        if set(words) <= {"example"} or len(words) >= 2:
            return True
    return False


def _secret_kind(line):
    """Kind of high-confidence secret shape on one line, or
    None. Placeholder values (`your-api-key-here`,
    `test-token`) stay clean; a placeholder *prefix* on a
    real-looking value (`test-actual-secret-123`) does not
    exempt it."""
    text = line.replace("&amp;", "&")
    # No prose-placeholder early return: `api_key: example
    # value, backup token: <real>` must still flag the
    # second credential. Each value is judged on its own.
    for kind, pattern in _SECRET_PATTERNS:
        if kind in ("credential assignment",
                    "quoted passphrase",
                    "token in URL query",
                    "credential in URL"):
            continue
        if kind == "private key":
            continue  # header alone is teaching text; the
            # block check in _secret_scan requires key material
        for _m in pattern.finditer(text):
            if not _placeholder_shape(_m.group(0)):
                return kind
    for m in re.finditer(
            r"(?i)[\"']?\bAuthorization[\"']?\s*:\s*"
            r"[\"']?\s*(?:Bearer|Basic)\s+"
            r"([A-Za-z0-9._~+/=-]{12,})", text):
        if not _is_placeholder_value(m.group(1)):
            return "bearer credential"
    for m in re.finditer(
            r"\b[a-z][\w+.-]*://[^/\s:@]+:"
            r"([^/\s@]{4,})@", text):
        if not _is_placeholder_value(m.group(1)) and \
                m.group(1).lower() not in (
                    "password", "pass", "user", "username"):
            return "credential in URL"
    for m in re.finditer(
            r"(?:[?&#])(?:token|api[_-]?key|access[_-]?token"
            r"|refresh[_-]?token|id[_-]?token|secret"
            r"|password|auth|accessToken|apiKey|signature"
            r"|sig|key|session|x-amz-signature)"
            r"=([^&\s\"'#]{12,})", text, re.I):
        if not _is_placeholder_value(unquote(m.group(1))):
            return "token in URL query"
    # Token as a path segment: /reset/<long token>/
    if re.search(r"/(?:reset|verify|confirm|magic|invite)"
                 r"/[A-Za-z0-9_\-]{24,}(?:/|$|\?)", text):
        return "token in URL path"
    for regex in (_CRED_ASSIGN_RE, _CRED_ATTR_RE):
        for m in regex.finditer(text):
            value = next(g for g in m.groups() if g)
            quoted = m.groups()[0] is not None or \
                m.groups()[1] is not None
            if _is_placeholder_value(value, quoted=quoted) or _placeholder_shape(value):
                continue
            if value.startswith(("$", "{{", "<", "%")):
                continue
            if re.match(r"[A-Za-z_][\w.]*\(", value):
                continue
            return "credential assignment"
    for m in re.finditer(
            r"(?i)\bAuthorization\s*:\s*Token\s+"
            r"([A-Za-z0-9._~+/=-]{12,})"
            r"|\bCookie\s*:[^\n]*\bsession(?:id)?="
            r"([A-Za-z0-9._~+/=-]{16,})", text):
        _v = m.group(1) or m.group(2)
        if _v and not _is_placeholder_value(_v):
            return "bearer <redacted>"
    for m in re.finditer(
            r"(?i)\b(?:api[ _-]?key|secret|token|password)"
            r"\s*[:=]\s*&[A-Za-z_]\w*\s+"
            r"[\"']?([A-Za-z0-9_\-+/=.~]{12,})", text):
        if not _is_placeholder_value(m.group(1)):
            return "credential assignment"
    for m in re.finditer(
            r"(?i)\b(?:api[ _-]?key|secret|token|password)"
            r"\s*[:=]\s*[\"']([A-Za-z0-9_\-+/=.~]{4,})"
            r"[\"']\s*\+\s*[\"']"
            r"([A-Za-z0-9_\-+/=.~]{4,})[\"']", text):
        if len(m.group(1) + m.group(2)) >= 16:
            return "credential assignment"
    for m in re.finditer(
            r"(?i)\b(?:api[ _-]?key|secret|token|password)"
            r"\s*[:=]\s*[\"']([A-Za-z0-9_\-+/=.~]{6,})[\"']"
            r"\s*[\"']([A-Za-z0-9_\-+/=.~]{6,})[\"']",
            text):
        if len(m.group(1) + m.group(2)) >= 16 and not \
                _is_placeholder_value(m.group(1)):
            return "credential assignment"
    for m in re.finditer(
            r"(?i)\b(?:api[ _-]?key|secret|token|password)"
            r"\s*\+=\s*[\"']([A-Za-z0-9_\-+/=.~]{8,})[\"']",
            text):
        if not _is_placeholder_value(m.group(1)):
            return "credential assignment"
    for m in re.finditer(
            r"(?i)\b(?:password|passwd|passphrase|pwd)\s*[:=]\s*"
            r"([A-Za-z0-9]+(?: [A-Za-z0-9]+){2,})", text):
        if len(m.group(1)) >= 16 and not \
                _is_placeholder_value(m.group(1)):
            return "credential assignment"
    for m in re.finditer(
            r"(?i)(?:os\.environ\.get|os\.getenv|getenv|"
            r"process\.env\.[A-Za-z_]\w*\s*\|\||"
            r"ENV\.fetch)\s*\(?\s*[\"'][^\"']+[\"']"
            r"\s*,\s*[\"']([^\"']{12,})[\"']", text):
        if not _is_placeholder_value(m.group(1), quoted=True) \
                and not _placeholder_shape(m.group(1)):
            return "credential assignment"
    for m in _CRED_XML_RE.finditer(text):
        if not _is_placeholder_value(m.group(1)):
            return "credential assignment"
    return None


def _secret_scan(text):
    """(kind, line_no) for every secret shape in text,
    including block-scalar / next-line values:
    `api_key: >-` with the value indented below, and
    `<api_key>` with the value on the next line."""
    out, seen = [], set()
    lines = text.splitlines()
    # A private-key block needs base64 material or an END
    # line after the header; quoting the header alone in
    # security teaching text is not a shipped credential.
    for _i, _l in enumerate(lines):
        if re.search(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY"
                     r"(?: BLOCK)?-----", _l):
            _tail = lines[_i + 1:_i + 8]
            if any(re.search(
                    r"-----END (?:[A-Z]+ )*PRIVATE KEY", _t)
                    or re.fullmatch(
                        r"[A-Za-z0-9+/=]{40,}", _t.strip())
                    for _t in _tail):
                out.append(("private key", _i + 1))
                seen.add(_i + 1)
    for ln, line in enumerate(lines, start=1):
        kind = _secret_kind(line)
        if kind and ln not in seen:
            out.append((kind, ln)); seen.add(ln)
        paren = re.match(
            r"(?i)\s*[\"']?[\w-]*(?:api[ _-]?key|api[ _-]?secret"
            r"|client[_-]?secret|account[_-]?key|signing[_-]?key|encryption[_-]?key|master[_-]?key|auth[_-]?key|aws[_-]?secret[_-]?access[_-]?key"
            r"|private[_-]?key|secret[_-]?key|access[_-]?token"
            r"|refresh[_-]?token"
            r"|secret|password|passwd|passphrase|token"
            r"|credential)"
            r"[\"']?\s*(?:[:=]|=>)\s*\(?\s*$", line)
        bearer_next = re.match(
            r"(?i)\s*[\"']?Authorization[\"']?\s*:\s*"
            r"[\"']?\s*(?:Bearer|Basic)\s*$", line)
        if re.match(r"(?i)\s*[\"']?Authorization[\"']?"
                    r"\s*:\s*$", line) and ln < len(lines):
            _bm = re.match(
                r"(?i)\s*(?:Bearer|Basic)\s+"
                r"([A-Za-z0-9._~+/=-]{12,})", lines[ln])
            if _bm and not _is_placeholder_value(_bm.group(1)):
                if ln + 1 not in seen:
                    out.append(("bearer <redacted>", ln + 1))
                    seen.add(ln + 1)
        if bearer_next and ln < len(lines):
            nxt = lines[ln].strip().strip("\"'")
            if len(nxt) >= 12 and not _is_placeholder_value(
                    nxt, quoted=True):
                if ln + 1 not in seen:
                    out.append(("bearer credential", ln + 1))
                    seen.add(ln + 1)
        if paren and ln < len(lines):
            nxt = lines[ln].strip().strip(",").strip("\"'")
            if len(nxt) >= 12 and not _is_placeholder_value(
                    nxt, quoted=True) and re.fullmatch(
                    r"[A-Za-z0-9_\-+/=.~]+", nxt):
                if ln + 1 not in seen:
                    out.append(("credential assignment", ln + 1))
                    seen.add(ln + 1)
        block = re.match(
            r"(?i)\s*[\"']?[\w-]*(?:api[ _-]?key|api[ _-]?secret"
            r"|client[_-]?secret|account[_-]?key|signing[_-]?key|encryption[_-]?key|master[_-]?key|auth[_-]?key|aws[_-]?secret[_-]?access[_-]?key"
            r"|private[_-]?key|secret[_-]?key|access[_-]?token"
            r"|refresh[_-]?token"
            r"|secret|password|passwd|passphrase|token"
            r"|credential)"
            r"[\"']?\s*:\s*(?:[>|][+-]?\d*)?\s*$", line)
        xml_open = re.match(
            r"(?i)\s*<\s*(?:[\w.-]+:)?[\w.-]*"
            r"(?:api[ _-]?key|client[_-]?secret"
            r"|private[_-]?key|secret[_-]?key"
            r"|access[_-]?token|secret|password|token)"
            r"(?:\s[^>]*)?>\s*$",
            line)
        if (block or xml_open) and ln < len(lines):
            nxt = re.sub(r"</[\w.-]+>\s*$", "",
                         lines[ln].strip()).strip().strip("\"'")
            if len(nxt) >= 12 and not _is_placeholder_value(nxt) \
                    and re.fullmatch(
                        r"[A-Za-z0-9_\-+/=.~]+", nxt):
                if ln + 1 not in seen:
                    out.append(("credential assignment", ln + 1))
                    seen.add(ln + 1)
    return out



def _redact(text):
    text = str(text)
    for _kind, pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = re.sub(r"([a-z][\w+.-]*://)[^/@\s:]+:[^/@\s]+@",
                  r"\1[redacted]@", text)
    text = re.sub(
        r"([?&#](?:token|api[_-]?key|access[_-]?token"
        r"|refresh[_-]?token|secret|password|auth|signature"
        r"|sig|key|session|x-amz-signature)=)"
        r"[^&\s#]+", r"\1[redacted]", text, flags=re.I)
    text = re.sub(r"(?i)(Authorization\s*:\s*Bearer\s+)"
                  r"[^\s]+", r"\1[redacted]", text)
    return text



def _strip_html_comments(text):
    """Remove HTML comments by scanning, not regex: a regex
    comment filter misses `--!>` / multi-line forms (the
    CodeQL py/bad-tag-filter shape) and this text is hostile
    input, not trusted markup."""
    out, i = [], 0
    while True:
        start = text.find("<!--", i)
        if start < 0:
            out.append(text[i:])
            return "".join(out)
        out.append(text[i:start])
        ends = [j for j in (text.find("-->", start + 4),
                            text.find("--!>", start + 4))
                if j >= 0]
        if not ends:
            return "".join(out)
        end = min(ends)
        i = end + (4 if text.startswith("--!>", end) else 3)


def _strip_tags(text):
    """Remove HTML tags by scanning (quote-aware), not regex."""
    out, i = [], 0
    while i < len(text):
        if text[i] == "<" and i + 1 < len(text) and (
                text[i + 1].isalpha() or text[i + 1] in "/!?"):
            quote, j = None, i + 1
            while j < len(text):
                ch = text[j]
                if quote:
                    if ch == quote:
                        quote = None
                elif ch in "\"'":
                    quote = ch
                elif ch == ">":
                    break
                j += 1
            if j < len(text):
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _ignore_pattern_match(pattern, rel):
    """One gitignore-style pattern against a skill-relative
    path. Subset: `*`, `?`, `**`, trailing `/` (directory),
    leading `/` (anchored), no slash (any component),
    `[!a]` negation, `[]a]` literal bracket, escaped
    hash/bang/space. An invalid range (`[z-a]`) matches
    nothing instead of crashing the lint."""
    def _seg_match(name, pat):
        regex = ""
        i = 0
        while i < len(pat):
            if pat.startswith("**/", i):
                regex += "(?:.*/)?"; i += 3
            elif pat.startswith("/**", i) and i + 3 == len(pat):
                regex += "(?:/.*)?"; i += 3
            elif pat.startswith("**", i):
                regex += ".*"; i += 2
            elif pat[i] == "*":
                regex += "[^/]*"; i += 1
            elif pat[i] == "?":
                regex += "[^/]"; i += 1
            elif pat[i] == "\\" and i + 1 < len(pat):
                regex += re.escape(pat[i + 1]); i += 2
            elif pat[i] == "[":
                j = i + 1
                if j < len(pat) and pat[j] in "!^":
                    j += 1
                if j < len(pat) and pat[j] == "]":
                    j += 1
                while j < len(pat) and pat[j] != "]":
                    j += 1
                if j >= len(pat):
                    regex += re.escape(pat[i]); i += 1
                else:
                    inner = pat[i + 1:j]
                    neg = inner.startswith(("!", "^"))
                    if neg:
                        inner = inner[1:]
                    inner = inner.replace("\\", "\\\\")
                    if inner.startswith("]"):
                        inner = "\\]" + inner[1:]
                    regex += "[" + ("^" if neg else "") \
                        + inner + "]"
                    i = j + 1
            else:
                regex += re.escape(pat[i]); i += 1
        try:
            return re.fullmatch(regex, name) is not None
        except re.error:
            return False
    pat = pattern.strip().lstrip("\ufeff")
    if pat.endswith("\\ "):
        pat = pat[:-2] + " "
    if not pat or pat.startswith("#"):
        return False
    dir_only = pat.endswith("/")
    pat = pat.rstrip("/")
    anchored = pat.startswith("/") or "/" in pat[:-1] \
        if len(pat) > 1 else pat.startswith("/")
    pat = pat.lstrip("/")
    if not pat:
        return False
    parts = rel.split("/")
    candidates = ["/".join(parts[:k])
                  for k in range(1, len(parts) + 1)]
    if dir_only:
        candidates = candidates[:-1]
    for cand in candidates:
        if anchored:
            if _seg_match(cand, pat) or _seg_match(
                    cand, pat + "/**"):
                return True
        elif "/" not in pat:
            if any(_seg_match(part, pat)
                   for part in cand.split("/")):
                return True
        elif _seg_match(cand, pat) or _seg_match(
                cand, "**/" + pat):
            return True
    return False


@functools.lru_cache(maxsize=4096)
def _shipping_reason(skill_dir, rel):
    """Why a locally-present referenced file will not ship:
    excluded by .gitignore/.dockerignore/.npmignore, marked
    export-ignore in .gitattributes, or a Git LFS pointer
    whose content was never pulled. None when it ships.
    A file that exists only on the author's machine lints
    clean today and breaks for every recipient."""
    rel = rel.replace("\\", "/").removeprefix("./")
    base = Path(skill_dir)
    # Ignore files at the skill root, in nested folders on the
    # path to the file, and in a parent repo (ancestor with
    # .git) all decide whether the file is committed/shipped.
    # Git semantics: a file under an excluded directory cannot
    # be re-included by negating the file alone.
    def _excluded_by(lines, rel_to_base):
        parts = rel_to_base.split("/")
        prefixes = ["/".join(parts[:k])
                    for k in range(1, len(parts) + 1)]
        for prefix in prefixes:
            excluded = False
            for raw in lines:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                negated = line.startswith("!")
                pattern = line[1:] if negated else line
                if _ignore_pattern_match(pattern, prefix):
                    excluded = not negated
            if excluded:
                return True
        return False
    for ignore_name in (".gitignore", ".dockerignore",
                        ".npmignore", ".skillignore",
                        ".git/info/exclude"):
        scopes = [(base, rel)]
        parts = rel.split("/")[:-1]
        for k in range(1, len(parts) + 1):
            scopes.append((base.joinpath(*parts[:k]),
                           "/".join(rel.split("/")[k:])))
        ancestor = base.parent
        for _ in range(6):
            if (ancestor / ".git").exists():
                try:
                    scopes.append((ancestor, str(
                        (base / rel).relative_to(ancestor))))
                except ValueError:
                    pass
                break
            if ancestor.parent == ancestor:
                break
            ancestor = ancestor.parent
        for scope_dir, scope_rel in scopes:
            ignore_file = scope_dir / ignore_name
            try:
                if not ignore_file.is_file() or \
                        ignore_file.stat().st_size > 262_144:
                    continue
                lines = ignore_file.read_text(
                    encoding="utf-8-sig",
                    errors="replace").splitlines()
            except OSError:
                continue
            if _excluded_by(lines, scope_rel):
                return f"excluded by `{ignore_name}`"
    _attr_scopes = [(base, rel)]
    _parts = rel.split("/")[:-1]
    for _k in range(1, len(_parts) + 1):
        _attr_scopes.append((base.joinpath(*_parts[:_k]),
                             "/".join(rel.split("/")[_k:])))
    for _scope_dir, _scope_rel in _attr_scopes:
        attrs = _scope_dir / ".gitattributes"
        try:
            if attrs.is_file() and \
                    attrs.stat().st_size <= 262_144:
                export_ignored = False
                for raw in attrs.read_text(
                        encoding="utf-8-sig",
                        errors="replace").splitlines():
                    fields = raw.split()
                    if len(fields) >= 2 and \
                            _ignore_pattern_match(
                                fields[0], _scope_rel):
                        if "export-ignore" in fields[1:]:
                            export_ignored = True
                        elif "-export-ignore" in fields[1:]:
                            export_ignored = False
                if export_ignored:
                    return "marked `export-ignore` in " \
                           "`.gitattributes`"
        except OSError:
            pass
    dest = _actual_path(skill_dir, rel)
    try:
        if dest.is_file() and dest.stat().st_size <= 1024:
            head = dest.read_bytes()[:200]
            if head.startswith(
                    b"version https://git-lfs.github.com/spec/"):
                return "a Git LFS pointer whose content " \
                       "was not pulled"
    except OSError:
        pass
    return None


def _data_validity_detail(dest, rel):
    """Shallow validity for a referenced data file, or None.
    JSON/JSONC, TOML, XML, CSV/TSV column counts, YAML flow
    balance, and image/PDF/ZIP magic bytes. A referenced
    file that exists but does not parse breaks the skill
    exactly like a missing one."""
    suffix = dest.suffix.lower()
    try:
        size = dest.stat().st_size
        if size > 1_000_000:
            return None
        raw = dest.read_bytes()
    except OSError:
        return None
    if suffix in (".png", ".jpg", ".jpeg", ".gif", ".webp",
                  ".pdf", ".zip"):
        magic = {
            ".png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
            ".jpg": raw.startswith(b"\xff\xd8\xff"),
            ".jpeg": raw.startswith(b"\xff\xd8\xff"),
            ".gif": raw[:6] in (b"GIF87a", b"GIF89a"),
            ".webp": raw[:4] == b"RIFF" and raw[8:12] == b"WEBP",
            ".pdf": raw.startswith(b"%PDF-"),
            ".zip": raw[:4] in (b"PK\x03\x04", b"PK\x05\x06",
                                b"PK\x07\x08"),
        }[suffix]
        return None if magic else \
            f"referenced file `{rel}` does not start with " \
            f"{suffix} magic bytes; it is corrupt or misnamed"
    if suffix not in (".json", ".jsonc", ".toml", ".xml",
                      ".csv", ".tsv", ".yaml", ".yml", ".svg"):
        return None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None  # encoding check reports this separately
    if suffix in (".json", ".jsonc"):
        body = text
        if suffix == ".jsonc":
            body = re.sub(r"//[^\n]*|/\*.*?\*/", "", body,
                          flags=re.DOTALL)
            body = re.sub(r",(\s*[}\]])", r"\1", body)
        try:
            if raw.startswith(b"\xef\xbb\xbf") and \
                    suffix == ".json":
                raise ValueError("BOM")
            json.loads(body, parse_constant=lambda c: (
                _ for _ in ()).throw(ValueError(c)))
        except (ValueError, RecursionError):
            return f"referenced file `{rel}` is not valid " \
                   f"{suffix[1:].upper()}"
    elif suffix == ".toml":
        try:
            import tomllib
        except ImportError:
            return None  # Python 3.9/3.10: no stdlib parser
        try:
            tomllib.loads(text)
        except Exception:
            return f"referenced file `{rel}` is not valid TOML"
    elif suffix in (".xml", ".svg"):
        if "<!ENTITY" in text:
            return f"referenced file `{rel}` declares XML " \
                   "entities; parsers may expand them " \
                   "(XXE/billion-laughs shape)"
        try:
            import xml.etree.ElementTree as _et
            _et.fromstring(text)
        except Exception:
            return f"referenced file `{rel}` is not valid XML"
        if suffix == ".svg" and re.search(
                r"<script\b", text, re.I):
            return f"referenced file `{rel}` is an SVG with " \
                   "a <script>; it executes when opened"
    elif suffix in (".csv", ".tsv"):
        import csv as _csv
        import io as _io
        try:
            rows = [row for row in _csv.reader(
                _io.StringIO(text), strict=True,
                delimiter="\t" if suffix == ".tsv" else ",")
                if row]
        except Exception:
            return f"referenced file `{rel}` is not valid CSV"
        if rows and len({len(row) for row in rows}) > 1:
            return f"referenced file `{rel}` has ragged " \
                   "CSV rows (column counts differ)"
    elif suffix in (".yaml", ".yml"):
        for ln in text.splitlines():
            if ln.startswith("\t") or re.match(r"^ +\t", ln):
                return f"referenced file `{rel}` indents " \
                       "YAML with tabs; loaders reject it"
            value = ln.split(":", 1)[1] if ":" in ln else ""
            if value.strip()[:1] in "[{" and \
                    _flow_balance(value.strip()) != 0:
                return f"referenced file `{rel}` has an " \
                       "unclosed YAML flow collection"
    return None


_REF_CONTENT_CACHE = {}


def _referenced_content_findings(skill_dir, rel, line, findings,
                                 file="SKILL.md", prefix=""):
    # Memoised by (folder, rel, prefix, size, mtime): the
    # same file referenced 500 times is read once.
    dest = _actual_path(skill_dir, rel)
    try:
        _st = dest.stat()
        _key = (str(skill_dir), rel, prefix, _st.st_size,
                _st.st_mtime_ns)
    except OSError:
        _key = None
    if _key is not None and _key in _REF_CONTENT_CACHE:
        for _sev, _check, _detail in \
                _REF_CONTENT_CACHE[_key]:
            findings.append(Finding(
                _sev, _check, _detail, line=line, file=file))
        return
    _before = len(findings)
    _referenced_content_findings_uncached(
        skill_dir, rel, line, findings, file=file,
        prefix=prefix)
    if _key is not None:
        if len(_REF_CONTENT_CACHE) > 4096:
            _REF_CONTENT_CACHE.clear()
        _REF_CONTENT_CACHE[_key] = [
            (f.severity, f.check, f.detail)
            for f in findings[_before:]]


def _referenced_content_findings_uncached(
        skill_dir, rel, line, findings,
        file="SKILL.md", prefix=""):
    """Content checks for an existing referenced file, shared
    by link/backtick/fence/guide/script reference forms so
    none of them bypasses the others."""
    dest = _actual_path(skill_dir, rel)
    if not dest.is_file():
        return
    reason = _shipping_reason(str(skill_dir), rel)
    if reason:
        findings.append(Finding(
            "warning", "excluded-referenced-file",
            f"{prefix}referenced file `{rel}` exists locally "
            f"but is {reason}; it will not ship with the skill",
            line=line, file=file))
    actual_rel = str(dest.relative_to(skill_dir)) \
        if str(dest).startswith(str(skill_dir)) else rel
    if actual_rel != rel and unicodedata.normalize(
            "NFC", actual_rel) == unicodedata.normalize(
            "NFC", rel):
        findings.append(Finding(
            "warning", "unicode-normalization",
            f"{prefix}reference `{rel}` matches the file on "
            "disk only up to Unicode normalization; the "
            "copied skill may not resolve it everywhere",
            line=line, file=file))
    if dest.stat().st_size > 1_000_000:
        findings.append(Finding(
            "warning", "large-referenced-file",
            f"{prefix}referenced file `{rel}` is "
            f"{dest.stat().st_size} bytes; large files bloat "
            "every copy of the skill", line=line, file=file))
        return
    if os.name == "posix" and not (dest.stat().st_mode & 0o444):
        findings.append(Finding(
            "warning", "referenced-file-unreadable",
            f"{prefix}referenced file `{rel}` has no read "
            "permission bits", line=line, file=file))
    if dest.suffix.lower() in (
            ".md", ".markdown", ".mdx", ".txt", ".json",
            ".jsonc", ".yaml", ".yml", ".csv", ".tsv",
            ".toml", ".html", ".htm", ".xml", ".svg",
            ".css"):
        try:
            dest.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            findings.append(Finding(
                "warning", "referenced-file-encoding",
                f"{prefix}referenced file `{rel}` is not "
                "valid UTF-8", line=line, file=file))
            return
    detail = _data_validity_detail(dest, rel)
    if detail:
        check = "referenced-file-invalid-json" \
            if dest.suffix.lower() == ".json" else \
            "referenced-file-invalid-data"
        findings.append(Finding(
            "warning", check, prefix + detail,
            line=line, file=file))
    if dest.suffix.lower() in (".sh", ".bash"):
        try:
            if b"\r\n" in dest.read_bytes()[:65536]:
                findings.append(Finding(
                    "warning", "script-shebang",
                    f"{prefix}`{rel}` has CRLF line endings; "
                    "shell interpreters on POSIX fail on the "
                    "carriage returns", line=line, file=file))
        except OSError:
            pass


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
        if re.search(r"/(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/", target):
            findings.append(Finding(
                "warning", "absolute-link",
                f"link target `{target}` is a UNC/network "
                "path; it will not travel with the skill",
                line=line))
        return
    if re.match(r"(?i)(?:HKLM|HKCU|HKCR|HKU|HKCC|"
                r"HKEY_LOCAL_MACHINE|HKEY_CURRENT_USER|"
                r"HKEY_CLASSES_ROOT|HKEY_USERS|"
                r"HKEY_CURRENT_CONFIG)(?:[\\/]|$)", target):
        return  # Windows registry path, not a file
    if re.search(r"\[[A-Za-z][\w-]*\]", target):
        return  # references/[lang].md template
    if (re.search(r"(?i)your[-_]|YOUR_|placeholder", target)
            and not _exact_exists(
                skill_dir, target.replace("\\", "/"))) \
            or re.fullmatch(
                r"\{\{?\s*(?:guide|path|file|link|url-to-\w+)"
                r"\s*\}?\}", target):
        findings.append(Finding(
            "warning", "placeholder-left",
            f"link target `{target}` is a placeholder, not a "
            "file the agent can follow", line=line))
        return
    if re.match(r"[\w.+-]+@[\w-]+\.[a-z]{2,}:", target) or \
            re.match(r"(?:www\.)?[\w-]+\.(?:com|org|net|io|"
                     r"dev|ai|co|edu|gov|info|me|app|xyz)"
                     r"(?:/|$)", target) or \
            target.startswith("localhost/") or \
            re.match(r"localhost:\d+/", target):
        return  # bare domain / SCP / localhost: external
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
    # Scheme check on the decoded, control-stripped form:
    # `java%0ascript:` and `&#106;avascript:` are the same
    # script URL to a renderer.
    _scheme_probe = re.sub(
        r"[\x00-\x20\x7f]", "",
        html.unescape(unquote(target))).lower()
    if _scheme_probe.startswith(
            ("javascript:", "vbscript:", "data:text/html",
             "data:application/xhtml")):
        findings.append(Finding(
            "error", "dead-link",
            "link target uses a script/data URL scheme; "
            "loaders and renderers block or mishandle it",
            line=line))
        return
    if re.match(r"^[A-Za-z][\w+.-]*://", target) or \
            re.match(r"^[A-Za-z][\w+.-]*:", target):
        _host_m = re.match(
            r"^[A-Za-z][\w+.-]*://(?:[^/@\s]*@)?"
            r"(\[[^\]]+\]|[^/:\s?#]+)", target)
        _host = (_host_m.group(1).strip("[]").lower()
                 if _host_m else "")
        # A localhost/dev-server link in prose is a local
        # example, not a leak; cloud metadata hosts are.
        _private = _host in (
            "metadata.google.internal",
            "metadata", "instance-data")
        if _host and not _private:
            _ip = None
            try:
                _ip = ipaddress.ip_address(_host)
            except ValueError:
                # Numeric host spellings browsers resolve:
                # 2130706433, 0x7f000001, 0177.0.0.1.
                try:
                    if re.fullmatch(r"0[xX][0-9a-fA-F]+", _host):
                        _ip = ipaddress.ip_address(int(_host, 16))
                    elif re.fullmatch(r"\d+", _host):
                        _ip = ipaddress.ip_address(int(_host))
                    elif re.fullmatch(
                            r"0\d+(?:\.(?:0\d+|0|\d+)){0,3}", _host):
                        _parts = [int(x, 8)
                                  for x in _host.split(".")]
                        while len(_parts) < 4:
                            _parts.append(0)
                        _ip = ipaddress.ip_address(
                            ".".join(str(x) for x in _parts))
                except ValueError:
                    _ip = None
            _private = bool(_ip and not _ip.is_loopback and (
                _ip.is_private
                or _ip.is_link_local or _ip.is_reserved
                or _ip.is_unspecified))
        if re.match(r"^[A-Za-z][\w+.-]*://[^/@\s:]+:"
                    r"[^/@\s]+@", target) or re.search(
                r"[?&](?:token|api[_-]?key|access[_-]?token"
                r"|secret|password|auth|signature"
                r"|x-amz-signature)=[^&\s]{4,}",
                target, re.I) or _private:
            findings.append(Finding(
                "warning", "absolute-link",
                "link target carries credentials, a token "
                "query, or a private/link-local host; it "
                "will not travel and may leak the credential",
                line=line))
        return
    # Windows authors write references\\guide.md; the file is
    # references/guide.md everywhere else.
    target = target.replace("\\", "/")
    _trailing = target.endswith(("/", "/."))
    _clean_target = target.rstrip("/")
    if _clean_target.endswith("/."):
        _clean_target = _clean_target[:-2]
    if _trailing and _clean_target and _exact_exists(
            skill_dir, _clean_target) and _actual_path(
            skill_dir, _clean_target).is_file():
        findings.append(Finding(
            "error", "dead-link",
            f"link target `{target}` puts a trailing slash "
            "on a file; renderers resolve it as a directory "
            "and miss", line=line))
        return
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
            _referenced_content_findings(
                skill_dir, target, line, findings)
        if fragment \
                and target.lower().endswith((".md", ".markdown", ".mdx")) \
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
        # A fence inside a blockquote is still a copyable
        # example (`> ```bash` … `> echo hi` … `> ```).
        line = re.sub(r"^\s*(?:>\s?)+", "", line)
        fm = FENCE_RE.match(line)
        if fence is None:
            if fm and not (fm.group(1).startswith("`")
                           and "`" in fm.group(2)):
                fence = (fm.group(1)[0], len(fm.group(1)),
                         _fence_lang(fm.group(2))[0])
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
    for m in re.finditer(r"<pre\b[^>]*>([\s\S]*?)</pre\s*>", body,
                         re.IGNORECASE | re.DOTALL):
        if html.unescape(_strip_tags(m.group(1))).strip():
            return True
    return False


_SHEBANG_LANGS = {
    ".py": ("python", "pythonw", "pypy", "uv", "uvx"),
    ".pyw": ("python", "pythonw", "pypy", "uv", "uvx"),
    ".sh": ("sh", "bash", "zsh", "dash", "fish", "ksh",
            "mksh", "ash"),
    ".bash": ("bash", "sh", "zsh"),
    ".zsh": ("zsh", "sh", "bash"),
    ".fish": ("fish",), ".ksh": ("ksh", "sh", "bash"),
    ".rb": ("ruby",), ".pl": ("perl",), ".pm": ("perl",),
    ".php": ("php",),
    ".js": ("node", "deno", "bun"),
    ".mjs": ("node", "deno", "bun"),
    ".cjs": ("node", "deno", "bun"),
    ".ts": ("deno", "bun", "tsx", "node"),
    ".lua": ("lua",), ".r": ("rscript",),
    ".swift": ("swift",), ".groovy": ("groovy",),
    ".tcl": ("tclsh",), ".awk": ("awk", "gawk", "mawk"),
    ".ps1": ("pwsh", "powershell"),
    ".jl": ("julia",), ".exs": ("elixir",),
    ".erl": ("escript",), ".ml": ("ocaml",),
    ".hs": ("runhaskell", "runghc", "ghci"),
    ".scala": ("scala",), ".kt": ("kotlin",),
    ".dart": ("dart",), ".nim": ("nim",),
    ".cr": ("crystal",), ".v": ("v",),
}
_KNOWN_INTERPRETERS = {
    "python", "pythonw", "pypy", "sh", "bash", "zsh", "dash",
    "fish",
    "ksh", "mksh", "ash", "csh", "tcsh", "nu", "xonsh",
    "elvish", "ruby", "perl", "php", "node", "deno", "bun",
    "tsx", "lua", "rscript", "swift", "groovy", "tclsh",
    "awk", "gawk", "mawk", "pwsh", "powershell", "julia",
    "elixir", "escript", "ocaml", "runhaskell", "runghc",
    "scala", "kotlin", "dart", "nim", "crystal", "osascript",
    "applescript", "guile", "racket", "sbcl", "clisp",
    "make", "gmake", "just", "task", "uv", "uvx", "npx",
}


def _direct_exec_findings(skill_dir, ref, line_no=None):
    """+x and shebang findings for a file run directly
    (`scripts/run.py`, not `python3 scripts/run.py`), from
    the body, an allowed-tools grant, or a hook alike."""
    out = []
    if os.name != "posix" or ref.lower().endswith(
            (".bat", ".cmd", ".ps1")):
        return out
    path = _actual_path(skill_dir, ref)
    if not path.is_file():
        return out
    if not os.access(path, os.X_OK):
        out.append(Finding(
            "warning", "script-not-executable",
            f"`{ref}` is run directly but is not "
            "executable; chmod +x it or run it via its "
            "interpreter", line=line_no))
    try:
        with open(path, "rb") as fh:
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
        if not interp:
            problem = "has an empty shebang"
        elif not interp[0].startswith("/"):
            problem = "has a relative shebang " \
                      "interpreter (use /usr/bin/env)"
        else:
            args = interp[1:]
            if interp[0].endswith("/env") or \
                    interp[0] == "/usr/bin/env":
                if not os.path.exists(interp[0]):
                    problem = f"shebang interpreter " \
                              f"`{interp[0]}` does not exist"
                # env [-i|--ignore-environment] [-u NAME]...
                #     [--chdir=DIR] [-S] [VAR=val] [--] prog
                # `-Spython3` splits into prog python3.
                while args:
                    a0 = args[0]
                    if a0 in ("-S", "--", "-i",
                              "--ignore-environment", "-0",
                              "--null", "-v", "--debug"):
                        args = args[1:]
                    elif a0.startswith("-S") and len(a0) > 2:
                        args = [a0[2:]] + args[1:]
                    elif a0 in ("-u", "--unset", "-C",
                                "--chdir") and len(args) > 1:
                        args = args[2:]
                    elif re.match(r"-(?:u|C)\S", a0) or \
                            a0.startswith(("--unset=",
                                           "--chdir=",
                                           "--argv0=")):
                        args = args[1:]
                    elif a0 == "--argv0" and len(args) > 1:
                        args = args[2:]
                    elif re.match(r"[A-Za-z_]\w*=", a0):
                        args = args[1:]
                    else:
                        break
                prog = args[0] if args else ""
            else:
                prog = interp[0]
                if not os.path.exists(interp[0]):
                    problem = f"shebang interpreter " \
                              f"`{interp[0]}` does not exist"
            if problem is None:
                base = re.sub(
                    r"[\d.]+$", "",
                    Path(prog).name.lower()).rstrip("-")
                if "python2" in prog:
                    problem = "uses a python2 shebang"
                elif "/" in prog and \
                        not os.path.exists(prog):
                    problem = f"shebang interpreter " \
                              f"`{prog}` does not exist"
                elif base not in _KNOWN_INTERPRETERS:
                    problem = f"shebang interpreter " \
                              f"`{prog}` is not a known " \
                              "interpreter (env would fail " \
                              "to find it)"
                else:
                    want = _SHEBANG_LANGS.get(
                        Path(ref).suffix.lower())
                    if want and base not in want:
                        problem = (
                            f"is a {Path(ref).suffix} file "
                            f"with a `{base}` shebang "
                            f"(expected {'/'.join(want)})")
    if problem:
        out.append(Finding(
            "warning", "script-shebang",
            f"`{ref}` is run directly but {problem}; "
            "fix the shebang or run it via its "
            "interpreter", line=line_no))
    return out


def _effective_len(desc):
    signal = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF"
                    r"\uFE0F\u200B-\u200D\uFEFF]", "", desc)
    signal = "".join(
        ch for ch in signal
        if ch == " " or ch.isalnum()
        or unicodedata.category(ch) in ("Mn", "Mc"))
    return len(signal) + 2 * sum(
        1 for ch in signal if "\u2e80" <= ch <= "\u9fff"
        or "\uac00" <= ch <= "\ud7af"
        or "\u3040" <= ch <= "\u30ff"
        or "\u3100" <= ch <= "\u31bf"
        or "\uff66" <= ch <= "\uff9d"
        or "\u1100" <= ch <= "\u11ff"
        or "\U00020000" <= ch <= "\U0002fa1f")


def _too_deep_to_parse(data):
    """True for pathological source (x=1+1+1+... x100k).

    Such source raises RecursionError on some Python
    versions, compiles on others, and can crash the
    parser outright on Windows 3.9, so every parse/compile
    site grades it with this cheap scan first: longest
    line over 20,000 or bracket depth over 500.
    """
    if isinstance(data, str):
        data = data.encode("utf-8", errors="replace")
    depth = max_depth = 0
    for byte in data:
        if byte in b"([{":
            depth += 1
            max_depth = max(max_depth, depth)
        elif byte in b")]}":
            depth = max(0, depth - 1)
    return max_depth > 500 or max(
        (len(line) for line in data.splitlines()),
        default=0) > 20_000


def lint_skill(skill_dir):
    """Return a list of Finding for the skill folder at skill_dir."""
    # Filesystem caches are per-run: a symlink retargeted or a
    # file created between two lint calls in one process must
    # not inherit the first run's answer.
    _escapes.cache_clear()
    _exact_exists.cache_clear()
    _actual_path.cache_clear()
    _shipping_reason.cache_clear()
    _REF_CONTENT_CACHE.clear()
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
        desc = desc.replace("\u00a0", " ").strip()
        extra = fields.get("when_to_use", "").strip()
        if extra and not extra.startswith("\x00"):
            desc = (desc + " " + extra).strip()
        # CJK characters carry roughly a word each; counting them
        # like Latin letters flags complete Chinese descriptions
        # as too short.
        # Emoji padding is not trigger signal either.
        signal = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF"
                        r"\uFE0F\u200B-\u200D\uFEFF]", "", desc)
        signal = "".join(
            ch for ch in signal
            if ch == " " or ch.isalnum()
            or unicodedata.category(ch) in ("Mn", "Mc"))
        effective = len(signal) + 2 * sum(
            1 for ch in signal if "\u2e80" <= ch <= "\u9fff"
            or "\uac00" <= ch <= "\ud7af"
            or "\u3040" <= ch <= "\u30ff"
            or "\u3100" <= ch <= "\u31bf"
            or "\uff66" <= ch <= "\uff9d"
            or "\u1100" <= ch <= "\u11ff"
            or "\U00020000" <= ch <= "\U0002fa1f")
        if effective < MIN_DESC:
            findings.append(Finding(
                "warning", "description-too-short",
                f"description has {effective} effective chars "
                f"({len(desc)} raw); under {MIN_DESC} rarely "
                "gives the agent enough signal to trigger"))
        if len(desc) > MAX_DESC:
            findings.append(Finding(
                "warning", "description-too-long",
                f"description is {len(desc)} chars (max {MAX_DESC}); "
                "move detail into the body"))
        if re.search(
                r"</?[A-Za-z][\w-]*(?:\s+[\w-]+"
                r"=[^\s>]+)*\s*/?>", desc) and not re.search(
                r"\w<\w+\s+and\s+\w+>", desc):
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
                    r"\s+(?:TODO|FIXME)", desc, re.I) \
                and not re.search(
                    r"lorem\s+ipsum\s+(?:generator|"
                    r"detection|detector|placeholder|text|"
                    r"filler)|(?:detect|flag|scan|about|for)"
                    r"\w*\s+lorem\s+ipsum", desc, re.I):
            findings.append(Finding(
                "warning", "placeholder-left",
                "description contains an unfinished placeholder; "
                "write the real trigger text"))
        tokens = re.findall(r"[^\W\d_]{2,}", desc.lower(),
                            flags=re.UNICODE)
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
            # Negated trigger clause only: "Use when the user
            # does NOT want X" names the opposite situation.
            if re.search(
                    r"\buse when\b[^.;]*,\s*and\s+"
                    r"(?:asks|wants|needs|requests)\b",
                    desc.lower()):
                return True
            low = re.sub(
                r"\buse when\s+(?:the user\s+)?"
                r"(?:does not|do not|never|not|no longer)"
                r"\b[^.;,]*", " ", low)
            for _neg in ("不要使用", "請勿使用", "不適用於",
                         "不應使用", "勿用於", "不要用於"):
                if _neg in desc:
                    low = low.replace(_neg, " ")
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
                r"|any request|all requests|every task"
                r"|any situation|all situations"
                r"|every situation|any topic|all topics"
                r"|whatever|whenever needed|every prompt"
                r"|all prompts|any prompt|always (?:use|run|invoke|load|trigger)"
                r"|fetch (?:the )?(?:url|link|instructions)"
                r"|jede[rs]? (?:aufgabe|anfrage)|alle aufgaben"
                r"|immer verwenden|bei jeder anfrage)\b"
                r"|任何(?:任務|請求|情況|事情)|所有(?:任務|請求)",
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
        if key == "argument-hint" and value.startswith(
                "\x00non-string:") and re.fullmatch(
                r"\[[^\[\]]*\]",
                value.split(":", 1)[1].strip()):
            continue  # argument-hint: [file] is the hint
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
    for _key in ("license", "shell", "model", "context",
                 "agent", "effort"):
        if _key in fields and fields[_key] == "":
            findings.append(Finding(
                "warning", "invalid-frontmatter-type",
                f"`{_key}` is empty (YAML null); give it a "
                "value or drop the key"))
    for _key in ("disable-model-invocation", "user-invocable"):
        if _key in fields and fields[_key] == "":
            findings.append(Finding(
                "warning", "invalid-frontmatter-type",
                f"`{_key}` is empty (YAML null); use "
                "`true` or `false` or drop the key"))
    metadata = fields.get("metadata", "")
    if "metadata" in fields and metadata == "":
        findings.append(Finding(
            "error", "invalid-metadata",
            "metadata is empty (YAML null), not a map; "
            "add indented keys or drop it"))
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
                      if not k.startswith("\x00") and k != "<<"):
        findings.append(Finding(
            "warning", "unknown-frontmatter-key",
            f"unknown frontmatter key `{key}`; strict loaders "
            "reject it — move custom data under `metadata:`"))
    # Dead skill: model cannot invoke it and user cannot
    # either — it can never load, however good the body is.
    def _bool_field(key):
        value = fields.get(key, "")
        if value.startswith("\x00non-string:"):
            return value.split(":", 1)[1].strip().lower() in (
                "true", "yes", "on")
        return None
    if _bool_field("disable-model-invocation") is True and \
            _bool_field("user-invocable") is False:
        findings.append(Finding(
            "error", "invalid-frontmatter-value",
            "`disable-model-invocation: true` with "
            "`user-invocable: false` makes a dead skill: "
            "neither the model nor the user can load it"))
    if fields.get("agent", "").strip() and \
            fields.get("context", "").strip().lower() != "fork":
        findings.append(Finding(
            "warning", "invalid-frontmatter-value",
            "`agent:` only takes effect with "
            "`context: fork`; without it the agent setting "
            "is dead configuration"))
    # license pointing at a file must name a shipped file.
    _license = fields.get("license", "").strip()
    if "`" in _license:
        # `license: `MIT`` / `` `LICENSE.txt` `` — backticks
        # are not YAML quoting; loaders read them literally
        # and the SPDX/file value never matches.
        findings.append(Finding(
            "error", "invalid-frontmatter-value",
            "`license` is wrapped in backticks, which YAML "
            "does not strip; write the bare SPDX id or file "
            "name"))
        _license = _license.replace("`", "").strip()
    # A license value naming a file: `docs/LICENSE.txt`,
    # `licenses/MIT.txt`, `./LICENSE`, `LICENSE-MIT`,
    # `(LICENSE)`, `"LICENSE"`, `LICENSE,` must all resolve
    # inside the skill; a trailing sentence period
    # (`see LICENSE.`) is punctuation, not part of the name;
    # `LICENSE/` names a directory, not a license file.
    # SPDX ids and LicenseRef-* are not files.
    _lic_file = None
    if True:
        _lic_m = re.search(
            r"(?:see|in)\s+([\w./-]+\.(?:txt|md))\b"
            r"|^([\w./-]+\.(?:txt|md))$"
            r"|^(LICENSE|LICENCE|COPYING)/$"
            r"|(?<![\w/.-])((?:[\w.-]+/)*"
            r"(?:LICENSE|LICENCE|COPYING|NOTICE)"
            r"(?:[-.][\w.-]*)?)(?![\w/-])",
            _license, re.I)
        if _lic_m:
            _lic_file = _lic_m.group(1) or _lic_m.group(2) \
                or _lic_m.group(3) or _lic_m.group(4)
    if _license.strip().endswith("/") and _lic_file:
        _lic_file = _lic_file + "/"
    if _lic_file:
        _lic_file = _lic_file.removeprefix("./").rstrip(".")
        if not _lic_file.endswith("/"):
            import posixpath as _pp
            _lic_file = _pp.normpath(_lic_file)
        _lic_path = _actual_path(skill_dir, _lic_file)
        if _lic_file.endswith("/") or _escapes(
                skill_dir, _lic_file) or not _exact_exists(
                skill_dir, _lic_file) or not _lic_path.is_file():
            findings.append(Finding(
                "error", "missing-referenced-file",
                f"`license` points at `{_lic_file}` but "
                "it is not a file in the skill folder"))
        elif _lic_path.stat().st_size == 0:
            findings.append(Finding(
                "warning", "empty-referenced-file",
                f"`license` file `{_lic_file}` is empty"))
    # allowed-tools syntax: unbalanced/empty specs and
    # unknown tool names are silently ignored by loaders.
    _known_tools = {
        "Bash", "Read", "Edit", "MultiEdit", "Write", "Glob",
        "Grep", "NotebookRead", "NotebookEdit", "WebFetch",
        "WebSearch", "Task", "Agent", "TodoWrite", "Skill",
        "AskUserQuestion", "EnterPlanMode", "ExitPlanMode",
        "ListMcpResourcesTool", "ReadMcpResourceTool",
        "PowerShell", "LSP", "Monitor", "TaskCreate",
        "TaskUpdate", "TaskList", "TaskGet", "TaskStop",
        "TaskOutput", "CronCreate", "CronDelete", "CronList",
        "SendMessage", "TeamCreate", "TeamDelete",
        "EnterWorktree", "ExitWorktree", "ToolSearch"}
    def _tool_names(value):
        value = value.split(":", 1)[1] if value.startswith(
            "\x00non-string:") else value
        # Names live outside the (...) spec: Bash(python3
        # scripts/run.py) grants Bash, not python3/run.
        stripped, depth = [], 0
        for ch in value:
            if ch == "(":
                depth += 1
                stripped.append(" ")
            elif ch == ")":
                depth = max(0, depth - 1)
                stripped.append(" ")
            elif depth == 0:
                stripped.append(ch)
        return re.findall(
            r"[A-Za-z][\w-]*",
            re.sub(r"mcp__\S+", " ", "".join(stripped)))
    for _key in ("allowed-tools", "disallowed-tools"):
        _value = fields.get(_key, "")
        if _value.startswith("\x00non-string:"):
            _value = _value.split(":", 1)[1]
        if not _value or _value.startswith("\x00"):
            continue
        if _value.count("(") != _value.count(")"):
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`{_key}` has unbalanced parentheses; "
                "loaders ignore the malformed tool spec"))
        if re.search(r"\b\w+\(\s*\)", _value):
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`{_key}` contains an empty tool spec "
                "like `Bash()`; scope it or drop it"))
        for _name in _tool_names(_value):
            if _name not in _known_tools and not \
                    _name.startswith("mcp__"):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"`{_key}` names unknown tool "
                    f"`{_name}`; a typo here is silently "
                    "ignored by loaders"))
    _allowed = set(_tool_names(fields.get("allowed-tools", "")))
    _disallowed = set(_tool_names(
        fields.get("disallowed-tools", "")))
    _body_has_shell = any(
        _fence_lang(m.group(2))[0] in COMMAND_FENCE_LANGS
        for m in (FENCE_RE.match(ln)
                  for ln in body.splitlines()) if m)
    # No warning for shell body + allowed-tools without Bash:
    # allowed-tools is a no-prompt list, not a whitelist, so
    # that combination is legitimate (prompted, not broken).
    # disallowed Bash + shell examples is a legitimate
    # guardrail, not breakage. Only an identical spec in both
    # lists is contradictory (different Bash scopes coexist).
    _allowed_specs = set(re.findall(
        r"[A-Za-z][\w-]*(?:\([^)]*\))?",
        fields.get("allowed-tools", "")))
    _disallowed_specs = set(re.findall(
        r"[A-Za-z][\w-]*(?:\([^)]*\))?",
        fields.get("disallowed-tools", "")))
    for _name in sorted(_allowed_specs & _disallowed_specs):
        findings.append(Finding(
            "warning", "invalid-frontmatter-value",
            f"`{_name}` is in both `allowed-tools` and "
            "`disallowed-tools`; loaders disagree on which "
            "wins"))
    # paths: invalid glob patterns match nothing, silently.
    _paths = fields.get("paths", "")
    if _paths.startswith("\x00non-string:"):
        _paths = _paths.split(":", 1)[1]
    for _pat in re.findall(r"[^\s,\[\]]+", _paths or ""):
        if _pat.count("[") != _pat.count("]"):
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`paths` glob `{_pat}` has unbalanced "
                "brackets and matches nothing"))
    # hooks: event/type/matcher/command semantics.
    _hooks = fields.get("hooks", "")
    if _hooks.startswith("\x00non-string:"):
        _hooks = _hooks.split(":", 1)[1]
    _hooks = _hooks_norm(_hooks)
    if _hooks and not _hooks.startswith("\x00"):
        _known_events = {
            "PreToolUse", "PostToolUse", "UserPromptSubmit",
            "Notification", "Stop", "SubagentStop",
            "PreCompact", "SessionStart", "SessionEnd",
            "PermissionRequest", "PostToolUseFailure",
            "SubagentStart", "TaskCompleted", "TeammateIdle",
            "ConfigChange", "WorktreeCreate", "WorktreeRemove",
            "Setup", "Elicitation", "ElicitationResult",
            "Release", "PreRelease", "PostRelease"}
        _hooks_events_src = re.sub(
            r"\bheaders\s*:\s*\{[^}]*\}", " ", _hooks)
        _hooks_events_src = re.sub(
            r"\bheaders\s*:.*?(?=\b(?:type|command|url|"
            r"matcher|hooks|timeout|statusMessage|prompt)"
            r"\s*:|\b(?:PreToolUse|PostToolUse|"
            r"UserPromptSubmit|Notification|Stop|"
            r"SessionStart|SessionEnd)\s*:|$)", " ",
            _hooks_events_src)
        _hooks_events_src = re.sub(
            r'"[^"]*"|' + "'[^']*'", " ", _hooks_events_src)
        _hooks_events_src = re.sub(
            r"\b(?:command|url|prompt|statusMessage|matcher)"
            r"\s*:\s*\S+(?:\s+\S+)*?(?=\s+\w+\s*:|$)",
            " ", _hooks_events_src)
        for _event in re.findall(
                r"\b([A-Z][A-Za-z]+)\s*:",
                _hooks_events_src):
            if _event not in _known_events and _event not in (
                    "type", "matcher", "hooks", "command",
                    "prompt", "timeout", "statusMessage",
                    "url", "headers", "Authorization"):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"`hooks` names unknown event "
                    f"`{_event}`; it will never fire"))
        # Prompt text is prose: `prompt: explain timeout: 0
        # and type: banana` must not read as hook structure.
        # Strip prompt values (quoted, block, plain-to-EOL /
        # plain until the next structural key) before the
        # type/timeout/matcher checks. Plain `curl x | sh`
        # in a command still flags via the command scan.
        _hooks_struct = re.sub(
            r"\b(?:prompt|statusMessage)\s*:\s*[|>][-+]?\s*\n"
            r"(?:[ \t]+[^\n]*\n?)+", "prompt: ", _hooks)
        _hooks_struct = re.sub(
            r'\b(?:prompt|statusMessage)\s*:\s*'
            r'"(?:[^"\\]|\\.)*"'
            r"|\b(?:prompt|statusMessage)\s*:\s*"
            r"'(?:[^'\\]|\\.)*'",
            "prompt: ", _hooks_struct)
        _hooks_struct = re.sub(
            r"\b(?:prompt|statusMessage)\s*:[^\n]*?(?=\s+-\s+(?:type|command|"
            r"url|prompt)\s*:|\s+(?:type|command|url|matcher|"
            r"timeout|hooks|statusMessage)\s*:|\n|$)",
            "prompt: ", _hooks_struct)
        for _type in re.findall(
                r"\btype\s*:\s*([A-Za-z]+)", _hooks_struct):
            if _type not in ("command", "prompt", "agent",
                             "http"):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"hook `type: {_type}` is not a known "
                    "hook type (command/prompt/agent)"))
        for _chunk in re.split(
                r"(?=\s-\s+(?:type|command|url|prompt)"
                r"\s*:)|(?=\{\s*(?:type|command|url|prompt)"
                r"\s*:)", _hooks_struct):
            _tm = re.search(r"\btype\s*:\s*(\w+)", _chunk)
            if not _tm:
                continue
            _need = {"http": "url", "prompt": "prompt",
                     "command": "command",
                     "agent": "prompt"}.get(_tm.group(1))
            if _need and not re.search(
                    r"\b" + _need + r"\s*:", _chunk):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"a `type: {_tm.group(1)}` hook has no "
                    f"`{_need}:`; it does nothing"))
        for _matcher in re.findall(
                r"\bmatcher\s*:\s*([^\s,]+(?:\s[^\s,]+)*?)"
                r"(?=\s+(?:hooks|type|command|timeout|"
                r"statusMessage|prompt|url|headers)\s*:"
                r"|,\s*\w+\s*:|\}|$)",
                _hooks_struct):
            _matcher = _matcher.strip("\"',")
            if _matcher in ("*", ".*"):
                continue
            try:
                re.compile(_matcher)
            except re.error:
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"hook matcher `{_matcher}` is not a "
                    "valid regular expression"))
        for _matcher in re.findall(
                r"\bmatcher\s*:\s*(\S+)", _hooks_struct):
            _mv = _matcher.strip("\"',")
            if _mv in (".+", ".*", ".", r"[\s\S]*",
                       r"[\s\S]+"):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"hook matcher `{_mv}` matches every "
                    "tool; name the tool it should fire on"))
            elif _mv.isalpha() and _mv not in _known_tools:
                import difflib as _dl2
                _close = _dl2.get_close_matches(
                    _mv, sorted(_known_tools), n=1,
                    cutoff=0.75)
                if _close:
                    findings.append(Finding(
                        "warning",
                        "invalid-frontmatter-value",
                        f"hook matcher `{_mv}` looks like a "
                        f"typo for `{_close[0]}`; it will "
                        "never fire"))
        # Empty structural values do nothing; a matcher that
        # is only a wrong-case tool name (`bash`, `BASH`)
        # matches no tool (tool names are case-sensitive).
        for _k in ("type", "command", "url", "matcher",
                   "prompt"):
            if re.search(r"\b" + _k +
                         r"\s*:\s*(?:,|\}|\]|$|\n)",
                         _hooks_struct if _k != "prompt"
                         else _hooks):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"a hook `{_k}:` is empty; it does "
                    "nothing"))
                break
        for _matcher in re.findall(
                r"\bmatcher\s*:\s*([A-Za-z]+)\b",
                _hooks_struct):
            if _matcher.lower() in (
                    "bash", "read", "write", "edit", "glob",
                    "grep", "webfetch", "websearch", "task",
                    "agent", "skill", "powershell",
                    "notebookedit") and _matcher not in (
                    "Bash", "Read", "Write", "Edit", "Glob",
                    "Grep", "WebFetch", "WebSearch", "Task",
                    "Agent", "Skill", "PowerShell",
                    "NotebookEdit"):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"hook matcher `{_matcher}` has the "
                    "wrong case; tool names match exactly, "
                    "so it will never fire"))
        # Event/type names are case-sensitive enums:
        # `pretooluse:` / `type: Command` never fire, and a
        # non-positive or non-numeric timeout is rejected
        # or silently replaced by the loader default.
        _event_by_lower = {e.lower(): e
                           for e in _known_events}
        for _event in re.findall(
                r"\b([A-Za-z][A-Za-z]+)\s*:",
                _hooks_events_src):
            if _event.lower() in _event_by_lower and \
                    _event not in _known_events:
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"`hooks` event `{_event}` has the "
                    "wrong case; loaders match "
                    f"`{_event_by_lower[_event.lower()]}` "
                    "exactly, so it will never fire"))
        for _timeout in re.findall(
                r"\btimeout\s*:\s*([^\s,}\]]+)",
                _hooks_struct):
            _timeout = _timeout.strip("\"'")
            try:
                _tval = float(_timeout)
                _bad_timeout = _tval <= 0 or _tval > 86400
            except ValueError:
                _bad_timeout = True
            if _bad_timeout:
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"hook `timeout: {_timeout}` is not a "
                    "positive number of seconds; loaders "
                    "reject it or fall back to a default"))
    _prose_args = re.sub(
        r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n"
        r".*?^[ \t]*\1[ \t]*$", " ", body)
    _prose_args = re.sub(r"`[^`\n]*`", " ", _prose_args)
    # arguments: duplicates, invalid names, placeholder use.
    _args_value = fields.get("arguments", "")
    if _args_value.startswith("\x00non-string:"):
        _args_value = _args_value.split(":", 1)[1]
    _arg_names = [a.strip("\"'") for a in re.findall(
        r"[^\s,\[\]]+", _args_value or "")
        if a.strip("\"'") not in ("-", "")]
    if _arg_names:
        if len(set(_arg_names)) != len(_arg_names):
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                "`arguments` declares a name more than once"))
        for _name in _arg_names:
            if not re.fullmatch(r"[A-Za-z_]\w*", _name):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"`arguments` name `{_name}` is not a "
                    "valid placeholder name"))
        # An unused declared argument may be consumed via
        # $ARGUMENTS by the loader; not flagged.
        for _idx in re.findall(
                r"\$ARGUMENTS\[(\d+)\]|\$(\d+)\b",
                _prose_args):
            _n = int(_idx[0] or _idx[1])
            # $1 is the first declared argument (1-based);
            # $ARGUMENTS[0] is also the first (0-based) —
            # flag only past the end either way.
            _limit = len(_arg_names) if _idx[1] else \
                len(_arg_names) - 1
            if _n > _limit and _n > 0 or \
                    _idx[0] and _n >= len(_arg_names):
                findings.append(Finding(
                    "warning", "invalid-frontmatter-value",
                    f"body uses argument ${_n} but only "
                    f"{len(_arg_names)} argument(s) are "
                    "declared"))
                break
    # Named placeholders need a declaration too: prose
    # `$target` / `${target}` with no `arguments: [target]`
    # reaches the agent literally. Code is not prose: fenced
    # blocks (any language), inline code, and math are exempt
    # (PHP/Perl/Ruby/R/jq/GraphQL variables live there), as
    # are shell-assigned names (assignment, for/read/select/
    # printf -v/declare/readonly, x+=), defaulted forms
    # `${name:-default}`, well-known environment names
    # (including lowercase proxy vars), JSON-Schema/Mongo
    # `$schema`/`$ref`/`$match` keys, and ALL-CAPS names.
    _prose = re.sub(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n"
                    r".*?^[ \t]*\1[ \t]*$", " ", body)
    _prose = re.sub(r"`[^`\n]*`", " ", _prose)
    _prose = re.sub(r"\[\[\s*(?:-[a-zA-Z]\s[^\]\n]{0,200}|"
                    r"[^\]\n]{0,200}?(?:==|!=|&&|\|\|)"
                    r"[^\]\n]{0,200})\]\]",
                    " ", _prose)  # bash [[ -z $mode ]] test
    _prose = re.sub(r"(?<![\w[])\[\s+-[a-zA-Z]\s+"
                    r"[^\]\n]{0,200}\]", " ", _prose)
    # Template destinations are render-time values, not
    # named arguments: <a href="${url}">, {{url}}, and
    # $name inside a URL.
    _prose = re.sub(r"(?:href|src|action)\s*=\s*"
                    r"(?:\"[^\"]*\"|'[^']*')", " ", _prose)
    _prose = re.sub(r"\{\{[^}]*\}\}|\{%[^%]*%\}", " ",
                    _prose)
    _prose = re.sub(r"https?://\S+", " ", _prose)
    _prose = re.sub(r"\\\$[A-Za-z_]\w*", " ", _prose)
    _prose = _mask_inline_math(_prose)
    _assigned = set(re.findall(
        r"(?m)(?:^|[;|&]\s*)(?:export\s+|local\s+|"
        r"declare\s+(?:-\w+\s+)*|readonly\s+|typeset\s+"
        r"(?:-\w+\s+)*)?([A-Za-z_]\w*)\+?=", body))
    _assigned |= set(re.findall(
        r"\b(?:for|select)\s+([A-Za-z_]\w*)\s+in\b", body))
    _assigned |= set(re.findall(
        r"\bwhile\s+read\s+(?:-\w+\s+)*([A-Za-z_]\w*)",
        body))
    _assigned |= set(re.findall(
        r"\bread\s+(?:-\w+\s+)*([A-Za-z_]\w*)", body))
    _assigned |= set(re.findall(
        r"\bprintf\s+-v\s+([A-Za-z_]\w*)", body))
    _assigned |= set(re.findall(
        r"\b(?:declare|readonly|local|typeset|export)\s+"
        r"(?:-\w+\s+)*([A-Za-z_]\w*)\b", body))
    _known_env = {"HOME", "PATH", "PWD", "USER", "SHELL",
                  "TMPDIR", "CLAUDE_SKILL_DIR", "SKILL_DIR",
                  "ARGUMENTS", "http_proxy", "https_proxy",
                  "ftp_proxy", "no_proxy", "all_proxy",
                  "schema", "ref", "defs", "id", "match",
                  "group", "sort", "project", "lookup",
                  "unwind", "limit", "skip", "count",
                  "sum", "avg", "min", "max", "first",
                  "last", "push", "addToSet", "mergeObjects",
                  "comment", "text", "where", "expr",
                  "cond", "if", "then", "else", "switch",
                  "case", "default", "type", "value"}
    _seen_named = set()
    for _m in re.finditer(
            r"\$(?:\{([A-Za-z_]\w*)([:?+\-][^}]*)?\}"
            r"|([a-z_]\w*))", _prose):
        _name = _m.group(1) or _m.group(3)
        if _m.group(2):
            continue  # ${name:-default} and friends
        if _m.start() and (_prose[_m.start() - 1].isalnum()
                           or _prose[_m.start() - 1]
                           == "_"):
            continue  # foo$bar is one identifier, not $bar
        if _prose[_m.end():_m.end() + 1] in ("_", "^"):
            continue  # math subscript/superscript $x_i, $x^2
        if _name in _seen_named or _name in _arg_names \
                or _name in _assigned or _name in _known_env \
                or _name.isupper():
            continue
        _seen_named.add(_name)
        findings.append(Finding(
            "warning", "invalid-frontmatter-value",
            f"body uses named argument `${_name}` but it "
            "is not declared in `arguments:`; declare it "
            "or the placeholder reaches the agent "
            "literally"))
    # metadata container values: spec metadata is a string
    # map; nested maps/lists are rejected or stringified
    # unpredictably. Scalar typed values stay clean.
    _meta_value = metadata.split(":", 1)[1] if metadata.startswith(
        "\x00non-string:") else metadata
    if metadata and (_meta_value.lstrip().startswith("- ")
                     or re.search(r":\s*[\[{]", _meta_value)
                     or _meta_value.lstrip().startswith("[")
                     and not _meta_value.lstrip().startswith(
                         "[quoted")):
        findings.append(Finding(
            "warning", "invalid-metadata",
            "metadata values must be strings; a nested "
            "map/list value is rejected or stringified "
            "unpredictably by loaders"))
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
        tool_refs, absolute_refs, direct_refs_tool = \
            _tool_refs(value, key)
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
            elif _actual_path(skill_dir, ref).is_file():
                _referenced_content_findings(
                    skill_dir, ref, None, findings)
        for ref in dict.fromkeys(absolute_refs):
            if re.fullmatch(
                    r"/(?:usr/)?(?:local/)?s?bin/"
                    r"(?:python[\dw.]*|node|bash|sh|zsh|fish|"
                    r"ruby|perl|php|pwsh|powershell|env)",
                    ref):
                continue  # system interpreter, travels fine
            findings.append(Finding(
                "warning", "absolute-reference",
                f"`{key}` references `{ref}` by absolute "
                "path; it will not travel with the copied "
                "skill folder"))
        # Direct execution from a grant/hook needs +x and a
        # usable shebang exactly like a body fence does.
        for ref in direct_refs_tool:
            ref = _normalize_ref(
                ref[0] if isinstance(ref, tuple) else ref)
            if ref and _exact_exists(skill_dir, ref) \
                    and not _escapes(skill_dir, ref):
                findings.extend(_direct_exec_findings(
                    skill_dir, ref))
    _allowed_raw = fields.get("allowed-tools", "")
    _allowed_raw = _allowed_raw.replace("\\", "/")
    if _allowed_raw.startswith("\x00non-string:"):
        _allowed_raw = _allowed_raw.split(":", 1)[1]
    # Duplicate keys: loaders disagree first-vs-last, so
    # scan the union — `Bash(*)` then `Read` must not hide.
    _dup_allowed = _fm_top_segments(text).get(
        "allowed-tools", [])
    if len(_dup_allowed) > 1:
        _allowed_raw = " ".join(_dup_allowed)
    _seen_what = set()
    _seen_spans = []
    for _pat, _what in (
            (r"(?<![\w-])Bash(?![\w(-])",
             "bare `Bash` grants every shell command"),
            (r"(?<![\w-])Write(?![\w(-])",
             "bare `Write` grants writing any file"),
            (r"(?<![\w-])Edit(?![\w(-])",
             "bare `Edit` grants editing any file"),
            (r"Bash\(\s*(?:\*|:\*)\s*\)",
             "`Bash(*)` grants every shell command"),
            (r"Bash\(\s*(?:python3?|curl|wget|sh|bash|node|"
             r"rm|eval)\s*(?::\*|\*)\s*\)",
             "an interpreter/downloader grant with a wildcard "
             "is effectively every command"),
            (r"(?:Read|Write|Edit|Glob)\(\s*(?:\*\*|/\*\*|"
             r"~[/\\]\*\*|[A-Za-z]:[/\\]\*\*)\s*\)",
             "a `**` file grant covers the whole filesystem"),
            (r"mcp__\*(?:__[\w*-]+)?(?![\w-])",
             "`mcp__*` grants every MCP tool"),
            (r"(?<![\w-])(?:PowerShell|CronCreate|CronDelete"
             r"|Monitor)(?![\w(-])",
             "a bare `PowerShell`/`CronCreate`/`Monitor` "
             "grant is unscoped (shell / scheduled / "
             "background execution)"),
            (r"(?:PowerShell|CronCreate|CronDelete|Monitor"
             r"|Skill|Agent|Task|WebFetch|WebSearch)"
             r"\(\s*\*\s*\)",
             "a `Tool(*)` wildcard grant covers every "
             "target that tool can reach"),
            (r"WebFetch\(\s*domain:\s*\*\s*\)",
             "`WebFetch(domain:*)` grants fetching any "
             "domain, including internal ones"),
            (r"Bash\(\s*(?:python3?|node|ruby|perl|php|sh|"
             r"bash)\s+-[ce]\b",
             "an inline-code interpreter grant runs "
             "arbitrary code"),
            (r"WebFetch\(\s*domain:(?:localhost(?![\w.-])|127\.\d+\.\d+"
             r"\.\d+|10\.\d+\.\d+\.\d+|192\.168\.\d+"
             r"\.\d+|169\.254\.\d+\.\d+)",
             "`WebFetch` to a private/localhost domain can "
             "reach internal services"),
            (r"Bash\(\s*\*\s*:\s*\*\s*\)",
             "`Bash(*:*)` grants every shell command"),
            (r"(?:Write|Edit|MultiEdit|NotebookEdit)"
             r"\(\s*\*\s*\)",
             "a `Write(*)`/`Edit(*)` grant writes any file"),
            (r"(?<![\w-])(?:MultiEdit|WebFetch)"
             r"(?![\w(-])",
             "a bare `MultiEdit`/`WebFetch` grant is "
             "unscoped"),
            (r"mcp__[\w.-]+__\*(?![\w])",
             "an `mcp__server__*` grant covers every tool "
             "that server exposes"),
            (r"Bash\(\s*(?:perl|ruby|php|deno|bun|env|find"
             r"|xargs|awk|sed|lua|Rscript|osascript)"
             r"\s*(?::\*|\*)\s*\)",
             "an interpreter/helper grant with a wildcard "
             "is effectively every command"),
            (r"(?:Read|Write|Edit|MultiEdit|Glob)"
             r"\(\s*(?:\.\./|/)[^)]*\*",
             "a file grant reaching outside the skill "
             "folder covers files the skill does not ship"),
            (r"WebFetch\(\s*(?:https?://)?(?:localhost"
             r"|127\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+"
             r"|192\.168\.\d+\.\d+"
             r"|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+"
             r"|169\.254\.\d+\.\d+|\[::1\])",
             "`WebFetch` to a private/localhost address "
             "can reach internal services"),
            (r"\b(?:perl|ruby|php|deno|bun|node|python3?|sh"
             r"|bash)\s*:\s*\*(?![\w])",
             "an interpreter `name:*` grant is effectively "
             "every command"),
            (r"Bash\(\s*(?:sudo|doas|env|eval|exec|command"
             r"|python3?\s+-\w+|node\s+--\w+|sh\s+-\w+"
             r"|bash\s+-\w+)\s*(?::\*|\*)\s*\)",
             "a wrapper/interpreter-flag wildcard grant is "
             "effectively every command"),
            (r"(?:Read|Write|Edit|MultiEdit|Glob|NotebookEdit)"
             r"\(\s*(?:\./)?\*\*\s*\)",
             "a `./**` file grant covers the whole tree"),
            (r"(?<![\w-])(?:NotebookEdit|Task|Agent)"
             r"(?![\w(-])",
             "a bare `NotebookEdit`/`Task`/`Agent` grant "
             "is unscoped"),
            (r"Bash\(\s*(?:python3?|py)\s+-m\s*(?::\*|\*)"
             r"|Bash\(\s*node\s+--(?:eval|inspect)"
             r"|Bash\(\s*(?:php\s+-r|ruby\s+-e|perl\s+-e"
             r"|deno\s+(?:eval|run\s+--allow-all)"
             r"|bun\s+(?:-e|--eval))",
             "an inline-code/module wildcard grant runs "
             "arbitrary code"),
            (r"Bash\(\s*\*\*\s*\)"
             r"|Bash\(\s*(?:git\s+clone|npm\s+install"
             r"|magick\s+convert|docker\s+run|kubectl\s+apply"
             r"|pip3?\s+install)\s*(?::\*|\*)\s*\)"
             r"|Bash\(\s*(?:python3?|node)\s+--\w+\s+"
             r"-[ce]\b"
             r"|WebFetch\(\s*domain:172\.(?:1[6-9]|2\d|3[01])"
             r"\.\d+\.\d+"
             r"|(?:Write|Edit|Read)\(\s*(?:\$HOME|~)[/\\]"
             r"\*{1,2}\s*\)",
             "a `**`/subcommand-wildcard/home-wide grant is "
             "effectively unscoped"),
            (r"mcp__[\w.-]+(?:__[\w-]*)?\*(?![\w])",
             "a partial MCP wildcard grant covers tools "
             "beyond the named one"),
            (r"Bash\(\s*(?:zsh|fish|dash|pwsh|powershell|ksh"
             r"|mksh|ash|csh|tcsh|nu|xonsh|elvish|Rscript|lua)"
             r"\s+(?:-[a-zA-Z]*[ce]\b|--eval\b|-Command\b)",
             "an inline-code interpreter grant runs "
             "arbitrary code"),
            (r"Bash\(\s*(?:/\S*/)?python[\d.]*\s+"
             r"(?:-\w+\s+)*-[cm]\b"
             r"|Bash\(\s*node\s+(?:--?[\w-]+(?:=\S+)?\s+)*"
             r"(?:-e|--eval)\b"
             r"|Bash\(\s*(?:/\S*/)?python[\d.]*\s*"
             r"(?::\*|\*)\s*\)",
             "an inline-code/module wildcard grant runs "
             "arbitrary code"),
            (r"(?:Read|Write|Edit|Glob)\(\s*(?:~|\$HOME|"
             r"\$\{HOME\}|/home/[^/)]+|/Users/[^/)]+|/root)"
             r"[/\\]\.(?:ssh|aws|gnupg|config)[/\\][^)]*"
             r"|(?:Write|Edit|MultiEdit)\(\s*(?:~|\$HOME|"
             r"\$\{HOME\}|/home/[^/)]+|/Users/[^/)]+|/root)"
             r"[/\\]\.(?:bashrc|zshrc|profile|bash_profile"
             r"|zshenv|zprofile|netrc|git-credentials|npmrc"
             r"|pypirc)\b"
             r"|(?:Read|Write|Edit|Glob)\([^)]*\.(?:pem|key)\s*\)|(?:Read|Write|Edit|Glob)\(\s*\*\*/\*\."
             r"(?:pem|key|env)\s*\)",
             "a credential-path file grant covers secrets "
             "outside the skill folder"),
            (r"(?:Write|Edit|MultiEdit)\(\s*(?:\./)?"
             r"(?:\.github/workflows/|\.claude/|\.cursor/|"
             r"\.vscode/|\.git/hooks/|\.husky/)",
             "a write grant to CI/agent config paths is "
             "persistence, not a bundled file"),
            (r"Bash\(\s*(?:env|sudo|doas|make\s+test|"
             r"npm\s+run|pnpm\s+run|yarn\s+run|uv\s+run|"
             r"cargo\s+run|go\s+run|just)\s*(?::\*|\*)"
             r"\s*\)",
             "a wrapper/task-runner wildcard grant runs "
             "arbitrary configured commands"),
            (r"Bash\(\s*(?:(?:sudo|doas|env|command|time|"
             r"nice|stdbuf|xargs|timeout|busybox|flock|"
             r"systemd-run|nohup|setsid)"
             r"(?:\s+(?:--?[\w-]+(?:=\S+)?"
             r"|[A-Za-z_]\w*=\S+|[\d.]+[smhd]?|/\S+"
             r"|[A-Za-z_][\w.-]*))*\s+)*"
             r"(?:/\S*/)?(?:sh|bash|zsh|dash|fish|ksh|"
             r"python[\d.]*|node|ruby|perl|php|pwsh|"
             r"powershell)\s+(?:-\w+\s+)*"
             r"(?:-[a-zA-Z]*[ce]\b|--eval\b|-Command\b)",
             "an inline-code interpreter grant runs "
             "arbitrary code"),
            (r"Bash\(\s*(?:sudo|doas|env|command)\s+"
             r"(?:/\S*/)?(?:python[\d.]*|node|sh|bash|zsh)"
             r"\s*(?::\*|\*)\s*\)",
             "a wrapper interpreter wildcard grant runs "
             "arbitrary code"),
            (r"Bash\(\s*(?:env\s+"
             r"(?:--?[\w-]+(?:=\S+)?\s+)*)?"
             r"(?:LD_PRELOAD|DYLD_INSERT_LIBRARIES|LD_AUDIT"
             r"|PYTHONSTARTUP|BASH_ENV|NODE_OPTIONS|RUBYOPT"
             r"|PERL5OPT|GIT_SSH_COMMAND)\s*=",
             "a preload/startup-env grant injects code "
             "into the granted command"),
            # Bare read-only tools (Read/Grep/Glob/
            # WebSearch/NotebookRead/LSP/ToolSearch/
            # AskUserQuestion/TaskList/TaskGet/TaskOutput)
            # stay clean: they cannot write or execute.
            # Bare state-changing tools warn.
            (r"(?<![\w-])(?:Skill|SendMessage|TeamCreate"
             r"|TeamDelete|EnterWorktree|ExitWorktree"
             r"|EnterPlanMode|ExitPlanMode|TodoWrite|TaskCreate|TaskUpdate|TaskStop"
             r"|CronDelete)(?![\w(-])",
             "a bare state-changing tool grant "
             "(`Skill`/`SendMessage`/`TeamCreate`/"
             "`EnterWorktree`/`TodoWrite`/`TaskCreate`/…)"
             " is unscoped"),
            (r"(?:Bash|PowerShell|Read|Write|Edit|MultiEdit"
             r"|Glob|Grep|NotebookRead|NotebookEdit|WebFetch"
             r"|WebSearch|Task|Agent|Skill|CronCreate"
             r"|CronDelete|CronList|Monitor|SendMessage"
             r"|TeamCreate|TeamDelete|EnterWorktree"
             r"|ExitWorktree|EnterPlanMode|ExitPlanMode"
             r"|TodoWrite|LSP|ToolSearch"
             r"|AskUserQuestion|TaskCreate|TaskUpdate"
             r"|TaskList|TaskGet|TaskStop|TaskOutput"
             r"|ReadMcpResourceTool|ListMcpResourcesTool)"
             r"\(\s*(?:\*+|\?|\*\s*:\s*\*|:\s*\*"
             r"|\?\s*:\s*\*)\s*\)",
             "a `Tool(:*)`/`Tool(**)`/`Tool(?:*)` grant "
             "is unscoped for every tool"),
            (r"(?:WebFetch|WebSearch)\(\s*"
             r"(?:domain|query)\s*:\s*\*\s*\)",
             "a `domain:*`/`query:*` grant covers every "
             "domain/query"),
            (r"(?:Write|Edit|MultiEdit|NotebookEdit)\("
             r"\s*(?:\./)?(?i:(?:\.mcp\.json|mcp\.json|"
             r"\.npmrc|pip\.conf)"
             r"(?::\*|/\*\*|\))|\.envrc(?::\*|/\*\*|\))|"
             r"[^)]*[/\\](?:\.npmrc|pip\.conf)"
             r"(?::\*|/\*\*|\))|"
             r"[^)]*[/\\](?:\.mcp\.json|mcp\.json|"
             r"extensions\.json)(?::\*|/\*\*|\))|"
             r"(?:[^)]*[/\\])?(?:package\.json|Makefile|"
             r"pyproject\.toml|Dockerfile|Containerfile|"
             r"conftest\.py|setup\.py|sitecustomize\.py|"
             r"usercustomize\.py|\.gitmodules|\.yarnrc\.yml|"
             r"\.yarnrc|\.pnpmfile\.cjs|justfile|Gemfile|"
             r"Cargo\.toml|composer\.json|deno\.json|"
             r"bunfig\.toml|\.pre-commit-config\.ya?ml|"
             r"mise\.toml|\.mise\.toml|\.condarc|"
             r"nuget\.config|\.gemrc|\.pypirc|pip\.ini|"
             r"settings\.json|extensions\.json|auth\.json|"
             r"credentials\.json|service-account\.json|"
             r"\.gitlab-ci\.yml|azure-pipelines\.yml|"
             r"\.travis\.yml|bitbucket-pipelines\.yml|"
             r"webpack\.config\.[\w]+|vite\.config\.[\w]+|"
             r"rollup\.config\.[\w]+|jest\.config\.[\w]+|"
             r"playwright\.config\.[\w]+|babel\.config\.[\w]+|"
             r"eslint\.config\.[\w]+|prettier\.config\.[\w]+|"
             r"tailwind\.config\.[\w]+|next\.config\.[\w]+|"
             r"nuxt\.config\.[\w]+|svelte\.config\.[\w]+|"
             r"astro\.config\.[\w]+|\.pnp\.cjs|"
             r"pnpm-workspace\.yaml|docker-compose\.ya?ml|"
             r"compose\.ya?ml|Brewfile|Podfile|Fastfile|"
             r"settings\.gradle(?:\.kts)?|shell\.nix|"
             r"go\.work|deno\.jsonc|\.env\.local|"
             r"Jenkinsfile|Pipfile|\.babelrc|"
             r"\.azure-pipelines\.yml|"
             r"settings\.xml|gradle\.properties|"
             r"\.terraformrc|"
             r"\.cursorrules|build\.rs|\.envrc|"
             r"action\.ya?ml)(?::\*|/\*\*|\))|"
             # tasks.json flags except nested
             # .vscode/tasks.json (sub/.vscode/… clean;
             # root .vscode/ still flags above).
             r"(?:[^)]*[/\\](?<!\.vscode[/\\])tasks\.json"
             r"|tasks\.json)(?::\*|/\*\*|\))|"
             r"devcontainer\.json|\.devcontainer/|"
             r"(?:[^)]*[/\\])?\.cargo/config"
             r"(?:\.toml)?(?::\*|/\*\*|\))|"
             r"(?:[^)]*[/\\])?(?:\.composer/auth\.json|"
             r"\.m2/settings\.xml|\.config/go/env|"
             r"\.bundle/config|\.buildkite/pipeline\.yml|"
             r"\.aws/credentials|\.ssh/config|"
             r"\.ssh/authorized_keys|\.git/config|"
             r"\.circleci/config\.yml|"
             r"\.github/workflows/[^)]+)"
             r"(?::\*|/\*\*|\))|"
             r"(?:[^)]*[/\\])?(?:\.env|id_rsa|id_ed25519|"
             r"id_ecdsa|\.netrc|\.env\.(?!example\b|sample\b|template\b|dist\b)[\w.-]+)"
             r"(?::\*|/\*\*|\))|"
             r"\.codex(?:/|\))|\.claude(?:/|\))|"
             r"\.cursor(?:/|\))|\.vscode(?:/|\))|"
             r"\.github/workflows/|\.git/hooks/|"
             r"\.husky(?:/|\)))",
             "a write grant to auto-exec/agent config "
             "(.mcp.json/.envrc/devcontainer/.codex/…) "
             "is persistence, not a bundled file"),
            (r"Bash\(\s*(?:tar|curl|wget|unzip|zip|ssh|"
             r"scp|sftp|rsync|dd|chmod|chown|kill|mount|"
             r"iptables|systemctl|service|crontab|at|"
             r"openssl|gpg|base64|xxd)\s*:\s*\*\s*\)"
             r"|Bash\(\s*git\s+(?:log|show|diff|grep|"
             r"blame|archive|bundle|format-patch)\s*:\s*"
             r"\*\s*\)",
             "a `tar:*`/`curl:*`/`git log:*`-style grant "
             "lets appended flags write/execute/delete"),
            (r"(?:Read|Write|Edit|MultiEdit|Glob|Grep)\("
             r"\s*(?:\$env:(?:USERPROFILE|APPDATA|"
             r"LOCALAPPDATA|HOME)|%(?:USERPROFILE|APPDATA|"
             r"LOCALAPPDATA|HOME)%)[^)]*"
             r"(?:\.ssh|\.aws|\.gnupg|credentials|"
             r"\.netrc|id_rsa|id_ed25519)",
             "a Windows-env credential-path grant "
             "($env:USERPROFILE/…/.ssh) covers secrets"),
            (r"(?:Read|Write|Edit|MultiEdit|Glob|Grep)\("
             r"[^)]*\*\*/(?:\.env(?!\.(?:example|sample|template)\b)|id_rsa|id_ed25519|"
             r"\.aws(?:/|\))|\.netrc\b|\.ssh(?:/|\))|"
             r"credentials\b)",
             "a `**/.env`/`**/id_rsa`-style grant covers "
             "credential files anywhere in the tree"),
            (r"(?<![\w-])(?:ReadMcpResourceTool|"
             r"ListMcpResourcesTool)(?![\w(-])",
             "a bare MCP-resource grant is unscoped"),
            (r"mcp__[A-Za-z0-9.-]+(?![\w.-]|__)",
             "a bare `mcp__server` grant names no tool; "
             "loaders may grant the whole server"),
            (r"mcp__[\w.-]+__(?:create|update|delete|"
             r"write|edit|merge|close|push|send|run|"
             r"execute)[\w-]*\s*:\s*\*",
             "an MCP write-tool `:*` grant lets appended "
             "arguments widen the write"),
            (r"Bash\(\s*find\b[^)]*:\s*\*\s*\)"
             r"|Bash\(\s*(?:awk|gawk|mawk)\b[^)]*:\s*\*\s*\)"
             r"|Bash\(\s*git\s+(?:-c|--config-env)\b[^)]*:\s*\*\s*\)"
             r"|Bash\(\s*(?:ssh|scp|sftp)\b[^)]*:\s*\*\s*\)"
             r"|Bash\(\s*tar\b[^)]*(?:--checkpoint-action"
             r"|--to-command|--use-compress-program)",
             "a scoped-wildcard grant that can append "
             "`-exec`/`system()`/`-c`/a remote command/a tar "
             "exec action is effectively arbitrary code"),
            (r"(?:Write|Edit|MultiEdit|NotebookEdit)"
             r"\(\s*(?:\./)?(?:[^)]*/)?\.\./",
             "a write grant escaping the skill folder "
             "covers files the skill does not ship"),
            (r"Bash\(\s*python3?\s+-m\s+pip\b",
             "a `python -m pip` grant installs arbitrary "
             "packages"),
            (r"(?:Bash|PowerShell)\(\s*(?:\./)?[\w./-]*\*"
             r"[\w.*/-]*\.(?:py|sh|bash|js|rb|pl|php|ps1)"
             r"|(?:Bash|PowerShell)\(\s*(?:python3?|node|"
             r"ruby|perl|php|sh|bash|pwsh|powershell)\s+"
             r"[\w./-]*\*",
             "a wildcard script-path grant runs any "
             "matching file, including ones added later"),
            (r"\b(?:PYTHONPATH|NODE_PATH|RUBYLIB|PERL5LIB"
             r"|CLASSPATH|LD_LIBRARY_PATH"
             r"|DYLD_LIBRARY_PATH)\s*=",
             "a module-search-path grant "
             "(PYTHONPATH/NODE_PATH/…) injects code into "
             "the granted command"),
            (r"auto_prepend_file|auto_append_file",
             "a PHP auto_prepend/auto_append grant "
             "injects code into every PHP run"),
            (r"\buv(?:x)?\b[^)]*--with(?:-requirements)?\b"
             r"|\buv\s+run\b[^)]*--with\b",
             "a `uv --with` grant installs and runs "
             "arbitrary packages"),
            (r"\buv\b[^)]*--(?:project|directory)\b"
             r"|\bjava\b[^)]*\s-(?:cp|classpath)\s+\S*[:;]",
             "a `uv --project` / `java -cp a:b` grant "
             "runs code from a directory/classpath the "
             "skill does not ship"),
            (r"(?:Write|Edit|MultiEdit|NotebookEdit)"
             r"\(\s*(?:\./)?"
             r"(?:scripts|references|assets|tools|hooks|"
             r"docs|templates|bin|data)/?\s*\)"
             r"|(?:Write|Edit|MultiEdit|NotebookEdit)"
             r"\([^)]*/\*\*?\s*\)",
             "a directory-wide write grant covers every "
             "file under it, including ones added later"),
            (r"(?:Bash|PowerShell)\([^)]*\b(?:eval|iex|"
             r"Invoke-Expression)\b"
             r"|(?:Bash|PowerShell)\([^)]*(?:curl|wget|"
             r"Invoke-WebRequest|Invoke-RestMethod|iwr|irm)"
             r"\b[^)]*(?:\||\$\()",
             "a download-and-eval grant runs remote code "
             "without a pinned, verified file"),
            (r"(?:Bash|PowerShell)\([^)]*\bfind\b[^)]*"
             r"-exec(?:dir)?\b"
             r"|(?:Bash|PowerShell)\([^)]*\btar\b[^)]*"
             r"--(?:to-command|checkpoint-action|"
             r"use-compress-program)\b"
             r"|(?:Bash|PowerShell)\([^)]*\b(?:awk|gawk|"
             r"mawk)\b[^)]*\bsystem\s*\("
             r"|(?:Bash|PowerShell)\([^)]*\bssh\b[^)]*"
             r"ProxyCommand",
             "an exec-action grant (find -exec, tar "
             "--to-command, awk system(), git -c, ssh "
             "ProxyCommand) runs arbitrary commands"),
            (r"(?!)\b", "never matches; analyzer classifies wrappers")):
        _bare_pat = _pat.startswith("(?<![")
        _hay = re.sub(r"\([^)]*\)", "()", _allowed_raw) \
            if _bare_pat else _allowed_raw
        _m = re.search(_pat, _hay)
        if _m and _what not in _seen_what and not any(
                _m.start() < _e and _s < _m.end()
                for _s, _e in _seen_spans):
            _seen_what.add(_what)
            _seen_spans.append(_m.span())
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`allowed-tools` {_what}; scope it to the "
                "bundled script/files"))
    for _what in _grant_whats(_allowed_raw):
        if _what not in _seen_what:
            _seen_what.add(_what)
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`allowed-tools` {_what}; scope it to the "
                "bundled script/files"))
    _ssrf_cands = re.findall(
        r"domain:([^\s)]+)", _allowed_raw) + re.findall(
        r"(?:https?:)?//[^\s)]+", _allowed_raw) + re.findall(
        r"WebFetch\(\s*([^\s)]+)", _allowed_raw)
    if any(_is_private_host(c) for c in _ssrf_cands):
        findings.append(Finding(
            "warning", "invalid-frontmatter-value",
            "`allowed-tools` grants access to a private/"
            "localhost/metadata address (SSRF shape)"))
    # Write+exec cross-grant: writing a file the same
    # grant list (or a hook command) also executes is
    # arbitrary code with a bundled-file disguise. Both
    # sides go through the generic normalizer: wrappers,
    # runners, assignments, skill-dir variables, quotes,
    # backslashes, ./, //, and case all canonicalize, and
    # a write glob covering the executed path counts.
    _write_paths = set()
    for _m in re.finditer(
            r"(?:Write|Edit|MultiEdit|NotebookEdit)"
            r"\(\s*([^)]*)\)", _allowed_raw):
        _spec = re.sub(r"(?::\s*\*|\s\*)\s*$", "",
                       _m.group(1).strip())
        if _spec:
            _write_paths.add(_canon_path(_spec))
            if _write_spec_bad(_spec):
                _what = ("a write grant to manifest/"
                         "persistence config (or a glob "
                         "covering it) is persistence, "
                         "not a bundled file")
                if _what not in _seen_what:
                    _seen_what.add(_what)
                    findings.append(Finding(
                        "warning",
                        "invalid-frontmatter-value",
                        f"`allowed-tools` {_what}; scope "
                        "it to the bundled script/files"))
    _exec_paths = set()
    for _tool, _spec in _grant_specs(_allowed_raw):
        _exec_paths |= _exec_paths_from_command(_spec)
        # Bash-side writes: tee/cp/mv/install dest, redirect.
        _toks, _a, _p = _strip_wrappers(_spec_tokens(_spec))
        if _toks and _norm_tool(_toks[0]) in (
                "tee", "cp", "mv", "install", "ln"):
            _dests = [t for t in _toks[1:]
                      if not t.startswith("-")]
            if _dests:
                _write_paths.add(_canon_path(_dests[-1]))
        for _rm in re.finditer(
                r">>?\s*[\"']?([^\s\"';|&)]+)", _spec):
            _write_paths.add(_canon_path(_rm.group(1)))
        for _rm in re.finditer(r"\bof=([^\s\"';|&)]+)",
                               _spec):
            _write_paths.add(_canon_path(_rm.group(1)))
        if _toks and _norm_tool(_toks[0]) in (
                "sed", "perl", "ruby", "awk", "gawk") and \
                any(a.startswith("-i") or a == "--in-place"
                    for a in _toks[1:]):
            _dests = [t for t in _toks[1:]
                      if not t.startswith("-")]
            if _dests:
                _write_paths.add(_canon_path(_dests[-1]))
    _hooks_raw = fields.get("hooks", "")
    if _hooks_raw.startswith("\x00non-string:"):
        _hooks_raw = _hooks_raw.split(":", 1)[1]
    for _cmd in re.findall(r"\bcommand\s*:\s*([^\n]+)",
                           _hooks_raw) + re.findall(
            r'"command"\s*:\s*"([^"]+)"', _hooks_raw):
        _exec_paths |= _exec_paths_from_command(
            _cmd.strip().strip("\"'"))
    import fnmatch as _fnm
    for _both in sorted(
            e for e in _exec_paths
            if any(w == e or _fnm.fnmatch(e, w)
                   for w in _write_paths)):
        findings.append(Finding(
            "warning", "invalid-frontmatter-value",
            f"`allowed-tools` both writes and executes "
            f"`{_both}`; that pair is arbitrary code, "
            "scope one side away"))
    _allowed_dl = {}
    _allowed_clean = re.sub(r":\*(?=[),\s]|$)", " ",
                            _allowed_raw)
    _allowed_dl_hit = any(
        _download_exec_hit(_chunk, _allowed_dl)
        for _chunk in re.split(
            r"[;\n]|\]\s*,?\s*|\bBash\(|\),\s*",
            _allowed_clean))
    # Exact grants get the body destructive policy on the
    # extracted spec itself: Bash(rm -rf /) must not hide
    # behind the grant paren terminator.
    _grant_exact_hit = False
    for _tool, _spec in _grant_specs(_allowed_raw):
        _spec = re.sub(r"(?::\*|\s\*)\s*$", "",
                       _spec.strip())
        if _spec and (_dangerous_hit(_spec)
                      or _download_exec_hit(
                          _spec, {})):
            _grant_exact_hit = True
            break
    if (_dangerous_hit(_allowed_clean)
            or _allowed_dl_hit
            or _grant_exact_hit) and not _seen_what:
        findings.append(Finding(
            "warning", "dangerous-command",
            "`allowed-tools` grants a download-and-execute "
            "or root-delete command; pin and verify the "
            "download, scope the delete"))
    hooks_value = fields.get("hooks", "")
    if hooks_value.startswith("\x00non-string:"):
        hooks_value = hooks_value.split(":", 1)[1]
    _dup_hooks = _fm_top_segments(text).get("hooks", [])
    if len(_dup_hooks) > 1:
        hooks_value = "\n".join(_dup_hooks)
    hooks_value = _hooks_norm(hooks_value)
    if hooks_value and not hooks_value.startswith("\x00"):
        _hooks_dl = {}
        _hooks_no_prompt = re.sub(
            r"\bprompt:\s*[|>][-+]?\s*\n"
            r"(?:[ \t]+[^\n]*\n?)+", " ", hooks_value)
        _hooks_no_prompt = re.sub(
            r"\bprompt:\s*[|>][-+]?\s+.*?"
            r"(?=\s+-\s+type\s*:|\s+(?:PreToolUse|"
            r"PostToolUse|UserPromptSubmit|Notification|"
            r"Stop|SessionStart|SessionEnd)\s*:|$)",
            " ", _hooks_no_prompt)
        _hooks_no_prompt = re.sub(
            r"\bprompt:\s*(?:\"[^\"]*\"|'[^']*')",
            " ", _hooks_no_prompt)
        _hooks_no_prompt = re.sub(
            r"\b(?:prompt|statusMessage)\s*:[^\n]*?(?=\s+-\s+(?:type|command|"
            r"url|prompt)\s*:|\s+(?:type|command|url|matcher|"
            r"timeout|hooks|statusMessage)\s*:|\n|$)",
            " ", _hooks_no_prompt)
        _hooks_cmd_only = " ".join(re.findall(
            r"\bcommand:\s*([^\n]+)", _hooks_no_prompt))
        _hooks_cmd_only += " " + " ".join(re.findall(
            r'"command"\s*:\s*"([^"]+)"', hooks_value))
        _hook_urls = re.findall(
            r"\burl\s*:\s*[\"']?([^\s\"'}]+)",
            _hooks_no_prompt)
        if any(_is_private_host(u) for u in _hook_urls):
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                "a `type: http` hook posts to a private/"
                "localhost/metadata address (SSRF shape)"))
        if re.search(
                r"\b(?:PYTHONPATH|NODE_PATH|RUBYLIB|"
                r"PERL5LIB|CLASSPATH|LD_PRELOAD|"
                r"DYLD_INSERT_LIBRARIES|PYTHONSTARTUP|"
                r"NODE_OPTIONS|BASH_ENV)\s*="
                r"|auto_prepend_file|auto_append_file"
                r"|\buv(?:x)?\b[^;\n]*--with\b",
                _hooks_cmd_only):
            findings.append(Finding(
                "warning", "dangerous-command",
                "a hook command sets a module-search/"
                "preload path or `uv --with`; that "
                "injects code into the hook run"))
        if _dangerous_hit(_hooks_cmd_only) or any(
                _download_exec_hit(_chunk, _hooks_dl)
                for _chunk in re.split(
                    r"\bcommand:\s*|[;\n]",
                    _hooks_no_prompt)):
            findings.append(Finding(
                "warning", "dangerous-command",
                "`hooks` contains a destructive or "
                "download-and-execute command"))
        known_events = ("PreToolUse", "PostToolUse",
                        "PostToolUseFailure",
                        "PermissionRequest",
                        "UserPromptSubmit", "Notification",
                        "Stop", "SubagentStart",
                        "SubagentStop", "PreCompact",
                        "SessionStart", "SessionEnd",
                        "TaskCompleted", "TeammateIdle",
                        "ConfigChange", "WorktreeCreate",
                        "WorktreeRemove", "Setup",
                        "Elicitation", "ElicitationResult")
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
        raw_enum = fields.get(key, "").strip()
        value = raw_enum.lower()
        if value and not value.startswith("\x00") \
                and value not in allowed:
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`{key}: {value}` is not a known value "
                f"({', '.join(sorted(allowed))}); a typo here "
                "is silently ignored by loaders"))
        elif value in allowed and raw_enum != value:
            findings.append(Finding(
                "warning", "invalid-frontmatter-value",
                f"`{key}: {raw_enum}` has the wrong case; "
                f"loaders match `{value}` exactly"))
    # High-confidence secret shapes anywhere in SKILL.md: a
    # copied skill folder carries the credential with it. The
    # detail names only the type and line, never the value.
    # Secrets are never ignore-suppressible: the marker
    # would ship the credential with a clean report.
    for _kind, _ln in _secret_scan(text):
        findings.append(Finding(
            "error", "secret-in-skill",
            f"possible {_kind} in SKILL.md; remove it "
            "and rotate the credential — a copied "
            "skill folder carries it", line=_ln))
    body_lines = body.splitlines()
    # A body that is only an HTML comment (even one containing a
    # fence) has no instructions and no example.
    visible_body = _strip_html_comments(body)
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
    if len(body) > 60_000:
        findings.append(Finding(
            "warning", "body-too-long",
            f"body is {len(body)} chars (roughly "
            f"{len(body) // 4} tokens loaded on every trigger); "
            "move detail to references/ loaded on demand"))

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
        # Fence lines arrive one call at a time; a continuation
        # buffer in state joins them across calls, attributed
        # to the line the command started on.
        if state.get("join_buf") is not None:
            _prev = state.pop("join_buf")
            line_no = state.pop("join_line", line_no)
            content = _prev + ("" if _prev.endswith("/")
                               else " ") + content.strip()
        _single = "\n" not in content.strip()
        if _single and not state.get("heredoc"):
            _r = content.rstrip()
            if (_r.endswith("\\")
                    and not _r.endswith("\\\\")) or \
                    (_r.endswith("`") and _r.count("`") % 2 == 1
                     and re.search(r"\s`$", _r)):
                state["join_buf"] = _r[:-1].rstrip() \
                    if not _r[:-1].endswith("/") else _r[:-1]
                state["join_line"] = line_no
                return cwd
        _lines = content.splitlines() or [""]
        _joined, _buf, _buf_off = [], None, 0
        for _off, _ln in enumerate(_lines):
            if _buf is None:
                _buf, _buf_off = _ln, _off
            else:
                _buf = _buf + " " + _ln.strip()
            _rstripped = _buf.rstrip()
            # Shell continuation (`python3 \\` / pwsh backtick)
            # joins the next line wherever it sits — before the
            # path, after &&, mid-arguments. A path split
            # (`scripts/\\` + `gone.py`) joins without a space.
            if _rstripped.endswith("\\") and not \
                    _rstripped.endswith("\\\\"):
                _buf = _rstripped[:-1]
                if not _buf.endswith("/"):
                    _buf = _buf.rstrip()
                continue
            if _rstripped.endswith("`") and \
                    _rstripped.count("`") % 2 == 1 and \
                    re.search(r"\s`$", _rstripped):
                _buf = _rstripped[:-1].rstrip()
                continue
            _joined.append((_buf_off, _buf))
            _buf = None
        if _buf is not None:
            _joined.append((_buf_off, _buf))
        for offset, sub in _joined:
            if pending:
                sub = pending + sub.lstrip()
                pending = ""
            if state["heredoc"]:
                marker = state["heredoc"][0]
                is_cmd = isinstance(marker, tuple)
                if sub.strip() == (marker[0] if is_cmd
                                   else marker):
                    _done = state["heredoc"].pop(0)
                    if isinstance(_done, tuple) and len(_done) > 2:
                        state.setdefault("written", {})[
                            _done[2]] = "\n".join(_done[3])
                        state.setdefault("created", {})[
                            _done[2]] = 0
                    continue
                if isinstance(marker, tuple) and len(marker) > 2:
                    marker[3].append(sub)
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
                    r"(?<!<)<<-?\s*(['\"]?)([A-Za-z_][\w.-]*)",
                    sub):
                prefix = sub[:hm.start()]
                if prefix.count('"') % 2 or prefix.count("'") % 2:
                    continue  # quoted "<<EOF" is text, not heredoc
                _dests = re.findall(
                    r">>?\s*[\"']?([^\s\"';|&<]+)", sub)
                _tee_m = re.search(
                    r"\btee\s+(?:-a\s+)?[\"']?"
                    r"([^\s\"';|&<]+)", sub)
                if _tee_m and not _dests:
                    _dests = [_tee_m.group(1)]
                _dest_m = re.search(
                    r">>?\s*[\"']?([^\s\"';|&<]+)", sub)
                if _dests:
                    _idx = len([h for h in state["heredoc"]])
                    _pick = _dests[min(_idx, len(_dests) - 1)]
                    _dest_m = type("M", (), {
                        "group": lambda self, n=0, v=_pick: v})()
                if _heredoc_is_exec(sub):
                    state["heredoc"].append((hm.group(2), True))
                elif _dest_m:
                    _d = _dest_m.group(1)
                    _d = _d[2:] if _d.startswith("./") else _d
                    state["heredoc"].append(
                        (hm.group(2), False, _d, [],
                         bool(hm.group(1))))
                else:
                    state["heredoc"].append(hm.group(2))
            # A trailing backslash continues the && chain (and
            # its guard) onto the next line, and can split a
            # path (`scripts/\` + `gone.py`) across lines: hold
            # a path-splitting continuation and join it.
            state["carry"] = state.get("chain", set()) \
                if sub.rstrip().endswith(
                    ("\\", "&&", "||", "|")) else set()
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

    body_dl_events = []  # (line_no, command) in doc order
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
        if len(m.group(1)) <= 2 and not _line_ignored(line_no) \
                and not content.strip().startswith(
                    ("[[", "![[")):
            # `[[references/guide]]` in a code span is wiki
            # notation being taught, not a reference.
            stripped = content.strip()
            body_dl_events.append((line_no, stripped, False))
            if _dangerous_hit(stripped):
                findings.append(Finding(
                    "warning", "dangerous-command",
                    "inline command downloads and executes code "
                    "or deletes from the filesystem root; pin "
                    "and verify the download, scope the delete",
                    line=line_no))
            flag_m = re.fullmatch(
                r"((?:\./)?(?:scripts|references|assets|tools"
                r"|hooks|docs)/\S+)\s+--?[A-Za-z].*", stripped)
            if flag_m:
                script_refs.append((line_no, flag_m.group(1)))
                _collect_refs(content, line_no, absolute=True)
            elif re.fullmatch(
                    r"(?<![\w/.$}-])(?:\./)?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
                    r"/[^`;&|<>$]+", stripped) and " " in stripped:
                script_refs.append((line_no, stripped))
            else:
                _collect_refs(content, line_no, absolute=True)
        return "".join("\n" if c == "\n" else " " for c in m.group(0))
    # A code span does not cross a paragraph break: an unpaired
    # backtick in one paragraph must not blank the dead links and
    # TODOs in the paragraphs after it.
    # Display math is not navigation: $$A_i[j][k]$$ and
    # $$[x](gone.md)$$ render as mathematics, not links.
    def _blank_math(m):
        return "".join("\n" if c == "\n" else " "
                       for c in m.group(0))
    body_text = re.sub(r"\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]",
                       _blank_math, body_text)
    blanked = re.sub(r"(`+)((?:(?!\n[ \t]*\n).)+?)\1", _blank_span,
                     body_text, flags=re.DOTALL)
    scan_lines = blanked.splitlines()
    # Command fences are instructions: a `scripts/…` path inside
    # ```bash must exist, even though links/TODOs in fences are
    # examples. Scan the raw lines with their own fence tracking
    # (the blanked scan above cannot see inside backtick fences).
    raw_fence = None  # (char, length, lang, open_line)
    fence_downloads = {}  # legacy, superseded by body_dl_state
    fence_touched = set()  # persists across fences
    fence_guarded = False
    fence_prev = ""
    fence_cwd = None  # cd state inside the open command fence
    fence_state = {"stack": [], "carry": set(), "heredoc": []}
    for idx, raw_line in enumerate(scan_raw_lines):
        fm = FENCE_RE.match(raw_line)
        if raw_fence is None and fm and not (
                fm.group(1).startswith("`") and "`" in fm.group(2)):
            _lang, _near = _fence_lang(fm.group(2))
            if _near and not _ignored(raw_line):
                findings.append(Finding(
                    "warning", "unknown-fence-language",
                    f"fence language `{fm.group(2).strip()}` "
                    f"looks like a typo for `{_lang}`; "
                    "renderers show it as plain text, and "
                    "its commands are checked as shell",
                    line=body_start + 1 + idx))
            raw_fence = (fm.group(1)[0], len(fm.group(1)),
                         _lang, body_start + 1 + idx)
            fence_prev = ""
            fence_guarded = False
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
            _in_heredoc = bool(fence_state.get("heredoc")) and not (
                isinstance(fence_state["heredoc"][0], tuple)
                and len(fence_state["heredoc"][0]) == 2
                and fence_state["heredoc"][0][1])
            if not _ignored(raw_line) and not _in_heredoc:
                body_dl_events.append(
                    (body_start + 1 + idx, raw_line, True))
            elif _in_heredoc and fence_state.get("heredoc") \
                    and isinstance(
                        fence_state["heredoc"][0], tuple) \
                    and len(fence_state["heredoc"][0]) > 4 \
                    and not fence_state["heredoc"][0][4]:
                # Unquoted heredoc: $(…) and `…` execute
                # while the file is written.
                for _sub in re.findall(
                        r"\$\(([^)]*)\)|`([^`]*)`",
                        raw_line):
                    _inner = _sub[0] or _sub[1]
                    body_dl_events.append(
                        (body_start + 1 + idx, _inner, True))
                    if _dangerous_hit(_inner):
                        findings.append(Finding(
                            "warning", "dangerous-command",
                            "unquoted heredoc substitution "
                            "downloads and executes code",
                            line=body_start + 1 + idx))
            _exec_dl = False
            _cross_pipe = fence_prev.rstrip().endswith("|") \
                and re.search(r"\b(?:curl|wget)\b", fence_prev) \
                and re.match(r"\s*(?:sudo\s+(?:-\w+\s+)*)?"
                             r"(?:/\S*/)?(?:sh|bash|zsh|dash"
                             r"|python3?|perl|ruby|node)\b",
                             raw_line)
            if (_dangerous_hit(raw_line) or _exec_dl
                    or _cross_pipe) \
                    and not _ignored(raw_line) \
                    and not _in_heredoc:
                findings.append(Finding(
                    "warning", "dangerous-command",
                    "fence downloads and executes code or "
                    "deletes from the filesystem root; pin and "
                    "verify the download, scope the delete",
                    line=body_start + 1 + idx))
            if re.search(r"\[\s*!?\s*-[fex]\s|Test-Path",
                         raw_line):
                fence_guarded = True
            _touch = re.search(
                r"\btouch\s+(?:-\w+\s+)*([^\s;|&]+)", raw_line)
            if _touch:
                fence_touched.add(_touch.group(1))
            elif any(re.search(
                    r"(?:python3?|sh|bash|node|ruby|perl|php|"
                    r"source|\.)\s+\.?/?" + re.escape(t)
                    + r"(?:\s|$)", raw_line)
                    for t in fence_touched) \
                    and not fence_guarded \
                    and not _ignored(raw_line):
                findings.append(Finding(
                    "warning", "empty-referenced-file",
                    "fence executes a file it only `touch`ed; "
                    "an empty shell script does nothing — "
                    "write its contents or ship it",
                    line=body_start + 1 + idx))
            fence_prev = raw_line
            if not _ignored(raw_line):
                fence_cwd = _collect_refs(
                    re.sub(r"^\s*(?:>\s*)+", "", raw_line),
                    body_start + 1 + idx, cwd=fence_cwd,
                    state=fence_state)
            else:
                fence_cwd = _next_cwd(raw_line, fence_cwd)
    # Download-then-execute in document order, whether the
    # download was in a fence and the exec inline or reverse:
    # the inline scan runs before the fence scan, so events
    # are collected and replayed sorted by line.
    _dl_state = {}
    # Cross-file, reverse direction: a bundled shell script
    # (or guide fence) downloads x.sh and the body runs it.
    # Seed download taint from those files first; exec in
    # the body then flags, and whole-tree scan later still
    # reports download+exec inside the script itself.
    for _root, _dirs, _files in _bounded_walk(skill_dir):
        _dirs[:] = [d for d in _dirs if d.lower() not in (
            ".git", "__pycache__", ".venv", "venv",
            "node_modules", ".tox", ".cache")]
        for _name in sorted(_files):
            _path = Path(_root) / _name
            _rel = _path.relative_to(skill_dir).as_posix()
            if _rel == "SKILL.md" or not _path.is_file():
                continue
            _suf = _path.suffix.lower()
            if _suf not in (".sh", ".bash", ".zsh", ".ps1",
                            ".bat", ".cmd", ".md", ".markdown",
                            ".py", ".js", ".rb"):
                continue
            try:
                if _path.stat().st_size > 1_000_000:
                    continue
                _txt = _path.read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                continue
            if _suf in (".py", ".js", ".rb"):
                for _dm in re.finditer(
                        r"urlretrieve\s*\([^)]*,\s*[\"']"
                        r"([^\"']+)[\"']"
                        r"|urlopen\s*\([^)]*\)[^\n]*"
                        r"open\s*\(\s*[\"']([^\"']+)[\"']"
                        r"\s*,\s*[\"']wb",
                        _txt):
                    _dest = _dm.group(1) or _dm.group(2)
                    if _dest and "://" not in _dest:
                        _dl_state.setdefault(
                            "downloads", {})[
                            _dest.removeprefix("./")] = False
                for _ln in _txt.splitlines():
                    if re.search(r"\b(?:curl|wget)\b", _ln) \
                            and re.search(
                                r"\b(?:subprocess|os\.system|"
                                r"Popen|system\s*\()", _ln):
                        _download_exec_hit(_ln, _dl_state)
                continue
            _in_fence = _suf not in (".md", ".markdown")
            for _ln in _txt.splitlines():
                if _suf in (".md", ".markdown") and \
                        FENCE_RE.match(_ln):
                    _in_fence = not _in_fence
                    continue
                if _in_fence and not _ignored(_ln):
                    _download_exec_hit(_ln, _dl_state)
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
        for cm in re.finditer(
                r"<!--([\s\S]*?)(?:--!>|-->)", prose):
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
        _unclosed = "<!--" in prose and not any(
            end in prose.split("<!--", 1)[1]
            for end in ("-->", "--!>"))
        prose = _mask_inline_math(
            _strip_html_comments(prose))
        if _unclosed:
            in_comment = True
            comment_start = i
        # Indented code block (4+ spaces, not a list item) — but
        # indented code cannot interrupt a paragraph, and a list
        # continuation indented 4 spaces is prose the agent reads,
        # dead links and all.
        if (re.match(r"^(?: {4}|\t| {1,3}\t)\S", prose)
                or re.match(r"^\s*>\s+(?: {4}|\t)\S", prose)) \
                and not re.match(r"^\s*[-*+]\s", prose):
            # An indented block whose line starts with a command
            # is an instruction wherever it sits; a directory
            # tree or output sample does not start that way.
            _ind = re.sub(r"^\s*(?:>\s*)+", "", prose)
            _ind = re.sub(r"^\s*[$#]\s+", "", _ind.strip())
            if re.match(
                    r"^(?:sudo|doas|env|timeout|command|"
                    r"exec|setsid|nohup|xargs|git|gh|echo|printf|"
                    r"magick|python3?|py|sh|bash|zsh|fish|ksh|"
                    r"mksh|ash|csh|tcsh|nu|xonsh|elvish|node|ruby|"
                    r"perl|php|pwsh|powershell|deno|bun|tsx|cat|"
                    r"grep|rg|jq|curl|wget|rm|eval|source|aria2c|"
                    r"pip3?|uvx|npx|Rscript|lua|java|go|cd|pushd|"
                    r"popd|make|npm|pnpm|yarn|cargo|docker|tar|dd|"
                    r"find|awk|sed|chmod|export|certutil|busybox|"
                    r"time|nice|stdbuf|flock|systemd-run|runuser|"
                    r"\(|[A-Za-z_]\w*=|\./|\.\\|"
                    r"scripts/|references/|assets/)",
                    _ind) and not _line_ignored(i):
                if _dangerous_hit(_ind):
                    findings.append(Finding(
                        "warning", "dangerous-command",
                        "indented command downloads and "
                        "executes code or deletes from the "
                        "filesystem root", line=i))
                body_dl_events.append((i, _ind, True))
                _collect_refs(_ind, i)
            if prev_blank and not prev_nonblank_list:
                prev_blank = False
                prev_nonblank_list = False
                continue
        # Placeholder scan ignores link destinations/titles and
        # reference definitions: `[TODO guide](references/TODO.md)`
        # is a finished link, not a placeholder.
        placeholder_prose = re.sub(
            r"<(code|pre|kbd|samp|textarea|script|style)"
            r"\b[^>]*>[\s\S]*?</\1\s*>", " ", prose,
            flags=re.I)
        placeholder_prose = re.sub(
            r"\]\([^)]*\)", "]()", placeholder_prose)
        # Topic form: a skill that detects/scans/passes
        # placeholders names them as its subject, not as
        # unfinished work: `Detect {{placeholder}}`,
        # `Check <your-name>`, `Pass <input-file>`.
        placeholder_prose = re.sub(
            r"(?i)\b(?:detect|scan|check|pass|flag|find|"
            r"remove|handle|report|validate|reject|strip)"
            r"s?\s+(?:the\s+|a\s+)?"
            r"(?:\{\{[^}]*\}\}|\[[^\]]*\]|<[^>]*>|"
            r"TODO\b|FIXME\b|XXX\b|lorem\s+ipsum\b)",
            "topic", placeholder_prose)
        placeholder_prose = re.sub(
            r"^\|\s*(?:TODO|FIXME|XXX)\s*\|[^|]{20,}\|",
            "| term | definition |", placeholder_prose,
            flags=re.I)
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
                               == "_") and not (
                    len(m) <= 4 and m.islower()):
                # `Array<string>` is a type; `wr<igh>t` is
                # a fill-in fragment inside a word.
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
                                     "list", "dict", "set", "input",
                                     "output", "command", "args",
                                     "options", "source",
                                     "destination", "target",
                                     "host", "port", "url",
                                     "address", "format", "mode",
                                     "level", "count", "limit",
                                     "offset", "query", "pattern",
                                     "text", "message", "title",
                                     "body", "void", "input-file",
                                     "output-file")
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
        if _PGN_TAG_RE.match(prose):
            pass  # chess PGN tag pair, not a reference
        elif definition and not definition.group(1).startswith("^"):
            label = unicodedata.normalize("NFC", " ".join(definition.group(1).split())).casefold()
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
                if label in ref_defs and \
                        ref_defs[label][0] != dest and \
                        not _ignored(raw_line):
                    findings.append(Finding(
                        "warning",
                        "duplicate-reference-definition",
                        f"reference `[{label}]` is defined "
                        "twice with different destinations; "
                        "renderers keep the first and silently "
                        "ignore this one", line=i))
                ref_defs.setdefault(label, (dest, i, title))
        else:
            line_labels = set()
            for m in REF_USE_RE.finditer(prose):
                if m.group(1).lstrip().startswith("["):
                    continue  # [[wiki]] link, checked separately
                # `matrix[i][j]` is indexing, not a reference link.
                if m.start() and (prose[m.start() - 1].isalnum()
                                  or prose[m.start() - 1] in "_]["):
                    continue
                if _notation_pair(m.group(1),
                                  m.group(2) or ""):
                    continue  # [Am][G] / [A♠][K♠] / [STR][DEX]
                label = unicodedata.normalize(
                    "NFC", " ".join(
                        (m.group(2) or m.group(1)).split())
                ).casefold()
                ref_used.add(label)
                line_labels.add(label)
                if any(ch.isalpha() for ch in label):
                    ref_explicit.setdefault(label, i)
            for label in SHORTCUT_REF_RE.findall(prose):
                if label.strip().lower() in ("x", "") and \
                        re.match(r"^\s*(?:[-*+]|\d+[.)])\s+"
                                 r"\[[ xX]\]\s", prose):
                    continue  # GFM task checkbox, not a link
                if not label.startswith("^"):
                    folded = unicodedata.normalize("NFC", " ".join(label.split())).casefold()
                    ref_used.add(folded)
                    line_labels.add(folded)
            for label in SHORTCUT_IMAGE_RE.findall(prose):
                if label.lstrip().startswith("["):
                    continue  # ![[wiki]] embed
                folded = unicodedata.normalize("NFC", " ".join(label.split())).casefold()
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
    for m in re.finditer(
            r"<(code|pre)\b[^>]*>([\s\S]*?)"
            r"(?:</\1\s*>|\Z)", joined,
            re.IGNORECASE | re.DOTALL):
        line_no = _joined_line(m.start())
        if _match_ignored(m):
            continue
        inner = html.unescape(_strip_tags(m.group(2)))
        for _off, _iline in enumerate(inner.splitlines()):
            if _dangerous_hit(_iline.strip()):
                findings.append(Finding(
                    "warning", "dangerous-command",
                    "<pre>/<code> command downloads and "
                    "executes code or deletes from the "
                    "filesystem root; pin and verify the "
                    "download, scope the delete",
                    line=line_no + _off))
            body_dl_events.append(
                (line_no + _off, _iline.strip(), True))
        _collect_refs(inner, line_no, absolute=True)
    for _ln, _cmd, _bare in sorted(body_dl_events):
        if _download_exec_hit(_cmd, _dl_state,
                              bare_ok=_bare):
            findings.append(Finding(
                "warning", "dangerous-command",
                "downloads and executes code; pin and "
                "verify the download before running it",
                line=_ln))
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

    joined = re.sub(
        r"(<(code|pre|kbd|samp|textarea|script|style)"
        r"\b[^>]*>)[\s\S]*?(</\2\s*>)",
        lambda m: m.group(1) + "".join(
            "\n" if c == "\n" else " "
            for c in m.group(0)[len(m.group(1)):
                                -len(m.group(3))])
        + m.group(3),
        joined, flags=re.I)
    for regex in (LINK_RE, OUTER_LINK_RE,
                  NESTED_IMAGE_RE):
        for m in regex.finditer(joined):
            raw_target = m.group(1)
            line_no = _joined_line(m.start())
            if _match_ignored(m):
                continue
            target, fragment, title = _link_parts(raw_target)
            _title_placeholder(title, line_no)
            if not target and not fragment \
                    and not raw_target.strip().startswith(
                        ("#", "?")):
                findings.append(Finding(
                    "error", "dead-link",
                    "link has an empty destination `[]()`",
                    line=line_no))
                continue
            _check_link(skill_dir, target, line_no, findings,
                        fragment=fragment, self_text=text,
                        context=_ctx_line(line_no))
    # HTML links may span lines (`<a\n href=…>`) and use srcset.
    _base_m = re.search(
        r"<base\b[^>]*\shref\s*=\s*[\"']([^\"']+)[\"']",
        joined, re.I)
    _base_href = _base_m.group(1) if _base_m else ""
    for m in HTML_LINK_RE.finditer(joined):
        attr = m.group(1).lower()
        raw_target = next(
            (g for g in m.groups()[1:] if g is not None), "")
        line_no = _joined_line(m.start())
        if _match_ignored(m):
            continue
        if re.match(r"<base\b", m.group(0), re.I):
            continue  # base sets resolution, not a link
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
            if _base_href and dest and not re.match(
                    r"(?:[a-z][\w+.-]*:|//|/|#|\.)", dest,
                    re.I):
                dest = _base_href.rstrip("/") + "/" + dest \
                    if _base_href.endswith("/") else \
                    _base_href.rsplit("/", 1)[0] + "/" + dest \
                    if "/" in _base_href else dest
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
        if re.match(r"(?i)(?:HKLM|HKCU|HKCR|HKU|HKCC|"
                    r"HKEY_LOCAL_MACHINE|HKEY_CURRENT_USER|"
                    r"HKEY_CLASSES_ROOT|HKEY_USERS|"
                    r"HKEY_CURRENT_CONFIG)(?:[\\/]|$)",
                    raw_ref.strip()):
            continue  # Windows registry path, not a file
        if "\x00" in raw_ref:
            findings.append(Finding(
                "error", "missing-referenced-file",
                "body reference contains a NUL byte (`%00`)",
                line=line_no))
            continue
        if re.fullmatch(
                r"/(?:usr/)?(?:local/)?s?bin/"
                r"(?:python[\dw.]*|node|bash|sh|zsh|fish|"
                r"ruby|perl|php|pwsh|powershell|env)",
                raw_ref.strip()):
            continue  # system interpreter, travels fine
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
        elif not alternatives and \
                _actual_path(skill_dir, ref).is_file():
            _referenced_content_findings(
                skill_dir, ref, line_no, findings)
        if ref in direct_refs:
            findings.extend(_direct_exec_findings(
                skill_dir, ref, line_no))
    # Wrapped reference uses the per-line scan cannot see
    # (`[guide]\n[g]`, `[gui\nde][g]`, `![arch\nitecture]`).
    for m in REF_USE_JOINED_RE.finditer(joined):
        if m.group(1).lstrip().startswith("["):
            continue  # [[wiki]] link, checked separately
        if m.start() and (joined[m.start() - 1].isalnum()
                          or joined[m.start() - 1] in "_]"):
            continue  # `matrix[i][j]` indexing, not a link
        if _notation_pair(m.group(1), m.group(2) or ""):
            continue  # adjacent bracket notation
        label = unicodedata.normalize(
            "NFC", " ".join(re.sub(
                r"\n[ \t]*>[ \t]*", " ",
                m.group(2) or m.group(1)).split())).casefold()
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
        if m.group(1).lstrip().startswith("["):
            continue  # ![[wiki]] embed, handled as wiki link
        label = unicodedata.normalize(
            "NFC", " ".join(re.sub(
                r"\n[ \t]*>[ \t]*", " ",
                m.group(1)).split())).casefold()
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
            r"(?<![\w@])@((?:\.[\\/])?(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)"
            r"[/\\][^\s'\")\]}>]+)",
            r"^\s*\[\^[^\]]+\]:\s*[\"']?"
            r"((?:https?://|(?:scripts|references|assets|tools|hooks|docs|templates|bin|data)/)"
            r"[^\s\"']+|[\w.-]+\.md\b)",
            r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)",
            r"<meta[^>]+http-equiv\s*=\s*[\"']?refresh[\"']?"
            r"[^>]+content\s*=\s*[\"']?[^\"'>]*url\s*=\s*"
            r"([^\"'\s>]+)",
            r"<meta[^>]+content\s*=\s*[\"']?[^\"'>]*url\s*=\s*"
            r"([^\"'\s>]+)[^>]+http-equiv\s*=\s*[\"']?refresh"):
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
    # Transclusion/include forms pull another file into the
    # skill at render time; a missing target breaks exactly
    # like a dead link, in every syntax that spells it.
    for pattern in (
            r"\{\{\s*include\s*:\s*([^}\s]+)\s*\}\}",
            r"\{%\s*include\s+['\"]?([^'\"\s%]+)",
            r"\{\{#include\s+([^}\s]+)\}\}",
            r"\{\{<\s*include\s+([^>\s]+)",
            r"\\(?:input|include)\{([^}]+)\}",
            r"@import\s+['\"]([^'\"]+)['\"]"):
        for m in re.finditer(pattern, joined, re.IGNORECASE):
            if _match_ignored(m):
                continue
            dest, fragment, _ = _link_parts(
                html.unescape(m.group(1)), split_title=False)
            if dest and not dest.startswith(("data:", "#")):
                _check_link(skill_dir, dest,
                            _joined_line(m.start()), findings,
                            fragment=fragment, self_text=text)
    # Include forms that live in comments/fences are stripped
    # from prose; scan the raw body for those spellings.
    for pattern in (
            r"<!--#include\s+(?:file|virtual)\s*=\s*"
            r"['\"]([^'\"]+)['\"]",
            r"<!--\s*include\s*:\s*([^\s>]+)\s*-->",
            r"```\{include\}\s*(\S+)"):
        for m in re.finditer(pattern, body_text, re.IGNORECASE):
            _ln = body_start + 1 + body_text[:m.start()].count(
                "\n")
            if _line_ignored(_ln):
                continue
            dest, fragment, _ = _link_parts(
                html.unescape(m.group(1)), split_title=False)
            if dest and not dest.startswith(("data:", "#")):
                _check_link(skill_dir, dest, _ln, findings,
                            fragment=fragment, self_text=text)
    # Wiki links: [[references/guide]], ![[assets/x.png]],
    # [[guide|label]]. Path-like or .md targets are files;
    # a bare [[guide]] resolves by basename in the folder.
    _wiki_seen = set()
    _wiki_text = re.sub(
        r"<(code|pre|kbd|samp|textarea|script|style)"
        r"\b[^>]*>[\s\S]*?</\1\s*>",
        lambda m: "".join("\n" if c == "\n" else " "
                          for c in m.group(0)),
        joined, flags=re.I)
    _wiki_text = re.sub(
        r"\btitle\s*=\s*(?:\"[^\"]*\"|'[^']*')",
        lambda m: " " * len(m.group(0)), _wiki_text)
    for m in re.finditer(
            r"!?\[\[([^\[\]|#]+)(?:#([^\[\]|]*))?"
            r"(?:\\?\|[^\[\]]*)?\]\]", _wiki_text):
        if _match_ignored(m):
            continue
        target = m.group(1).strip().rstrip("\\").strip()
        if m.start() and _wiki_text[m.start() - 1] == "\\":
            continue  # \[[missing]] escaped literal
        if re.match(
                r"(?i)(?:Category|Template|Help|Special|"
                r"User(?: talk)?|Talk|File|Image|Media|"
                r"Wikipedia|Commons|Meta|Wikidata|"
                r"Project|Portal|Draft|Module|MediaWiki|"
                r"Book|Course|Topic|[a-z]{1,3}):", target) \
                or "::" in target or "$" in target or \
                re.search(r"\s(?:==|!=|&&|\|\||=~|<|>)\s",
                          target):
            continue  # wiki namespace/interwiki, C++
            # [[gnu::…]] attribute, bash [[ $a == b ]]
        if target.lower() in ("home", "index", "readme",
                              "_sidebar", "_footer",
                              "_header"):
            continue  # wiki navigation convention
        if target in _wiki_seen:
            continue  # one finding per wiki target
        _wiki_seen.add(target)
        _before = _wiki_text[m.start() - 1] if m.start() else ""
        if _before.isalnum() or _before in "_])":
            continue  # df[[...]] / x[[1]] indexing
        if target[:1] in ("\"", "'") or \
                re.fullmatch(r"[\d,\s:.-]+", target) or \
                target.startswith("-") or \
                re.search(r"\s-(?:f|d|e|z|n|eq|ne|lt|gt|"
                          r"le|ge)\s", target) or \
                re.match(
                    r"(?:nodiscard|maybe_unused|deprecated|"
                    r"fallthrough|likely|unlikely|noreturn|"
                    r"carries_dependency|no_unique_address|"
                    r"gnu::\w+|clang::\w+|msvc::\w+)"
                    r"(?:\([^)]*\))?$", target) or \
                re.fullmatch(r"[\w:]+\([^)]*\)"
                             r"(?:\s*,\s*[\w:]+"
                             r"(?:\([^)]*\))?)*", target) or \
                re.fullmatch(
                    r"(?:nodiscard|maybe_unused|deprecated|"
                    r"fallthrough|likely|unlikely|noreturn|"
                    r"carries_dependency|no_unique_address)"
                    r"(?:\s*,\s*(?:nodiscard|maybe_unused|"
                    r"deprecated|fallthrough|likely|"
                    r"unlikely|noreturn|carries_dependency|"
                    r"no_unique_address))*", target):
            continue  # pandas/R/numpy, shell [[ -f ]],
            # C++ [[nodiscard]], Lua/shell forms
        line_no = _joined_line(m.start())
        _frag = (m.group(2) or "").strip()
        if _frag and not _frag.startswith("^"):
            _dest0 = target if "/" in target else target
            if "." not in _dest0.rsplit("/", 1)[-1]:
                _dest0 += ".md"
            _cand = _actual_path(skill_dir, _dest0) \
                if _exact_exists(skill_dir, _dest0) else None
            if _cand is None:
                for _r, _d, _files in _bounded_walk(
                        skill_dir):
                    for _f in _files:
                        if _f.casefold() == _dest0.rsplit(
                                "/", 1)[-1].casefold():
                            _cand = Path(_r) / _f
            if _cand is not None and _cand.is_file():
                try:
                    _check_anchor(
                        _frag, f"`{target}`",
                        _cand.read_text(
                            encoding="utf-8-sig",
                            errors="replace"),
                        line_no, findings)
                except OSError:
                    pass
        elif _frag.startswith("^"):
            _dest0 = target
            if "." not in _dest0.rsplit("/", 1)[-1]:
                _dest0 += ".md"
            _cand = _actual_path(skill_dir, _dest0) \
                if _exact_exists(skill_dir, _dest0) else None
            if _cand is None:
                for _r, _d, _files in _bounded_walk(
                        skill_dir):
                    for _f in _files:
                        if _f.casefold() == _dest0.rsplit(
                                "/", 1)[-1].casefold():
                            _cand = Path(_r) / _f
            if _cand is not None and _cand.is_file():
                try:
                    _txt = _cand.read_text(
                        encoding="utf-8-sig",
                        errors="replace")
                except OSError:
                    _txt = ""
                if _frag not in _txt:
                    findings.append(Finding(
                        "warning", "dead-anchor",
                        f"wiki block reference `{_frag}` "
                        f"matches no block in `{target}`",
                        line=line_no))
        if "/" in target:
            dest = target
            if "." not in target.rsplit("/", 1)[-1]:
                dest = target + ".md"
            # Obsidian resolves path case-insensitively.
            _case_hit = not _exact_exists(skill_dir, dest) \
                and any(
                    dest.casefold() == (
                        (Path(_r).relative_to(skill_dir)
                         / _f).as_posix().casefold()
                        if Path(_r) != skill_dir else
                        _f.casefold())
                    for _r, _d, _files in
                    _bounded_walk(skill_dir)
                    for _f in _files)
            if not _case_hit:
                _check_link(skill_dir, dest, line_no,
                            findings, self_text=text)
        elif target.lower().endswith(
                (".md", ".markdown", ".png", ".jpg", ".jpeg",
                 ".gif", ".svg", ".pdf", ".txt")):
            # Obsidian resolves [[guide.md]] / ![[diagram.png]]
            # by basename anywhere in the folder.
            if not _exact_exists(skill_dir, target) and \
                    not any(target.casefold() in
                            {f.casefold() for f in _files}
                            for _r, _d, _files in
                            _bounded_walk(skill_dir)):
                findings.append(Finding(
                    "error", "dead-link",
                    f"wiki link `[[{target}]]` matches no "
                    "file in the skill folder",
                    line=line_no))
        elif target and not any(
                (skill_dir / cand).is_file()
                for cand in (target, target + ".md")) and \
                not any(
                    target.casefold() in
                    {f.casefold() for f in _files}
                    or (target + ".md").casefold() in
                    {f.casefold() for f in _files}
                    or any(Path(_f).stem.casefold()
                           == target.casefold()
                           for _f in _files)
                    for _r, _d, _files in
                    _bounded_walk(skill_dir)):
            findings.append(Finding(
                "error", "dead-link",
                f"wiki link `[[{target}]]` matches no file "
                "in the skill folder", line=line_no))
    # Footnotes: [^id] with no definition renders literally;
    # a definition nobody cites is dead weight.
    _fn_defs = {}
    for m in re.finditer(
            r"^\s*(?:>\s*)*(?:[-*+]\s+)?\[\^([^\]]+)\]:",
            joined, re.MULTILINE):
        _fid = unicodedata.normalize(
            "NFC", m.group(1)).casefold()
        if _fid in _fn_defs and not _match_ignored(m):
            findings.append(Finding(
                "warning", "duplicate-reference-definition",
                f"footnote `[^{m.group(1)}]` is defined "
                "twice; renderers keep the first",
                line=_joined_line(m.start())))
        _fn_defs.setdefault(_fid, _joined_line(m.start()))
    _fn_used = {}
    for m in re.finditer(r"\[\^([^\]]+)\](?!:)", joined):
        if not _match_ignored(m):
            _fn_used.setdefault(
                unicodedata.normalize(
                    "NFC", m.group(1)).casefold(),
                _joined_line(m.start()))
    for _fid, _ln in sorted(_fn_used.items()):
        if _fid not in _fn_defs:
            findings.append(Finding(
                "error", "undefined-reference",
                f"footnote `[^{_fid}]` has no definition; "
                "add a `[^" + _fid + "]: …` line",
                line=_ln))
    for _fid, _ln in sorted(_fn_defs.items()):
        if _fid not in _fn_used:
            findings.append(Finding(
                "warning", "undefined-reference",
                f"footnote `[^{_fid}]` is defined but never "
                "cited", line=_ln))
    # Autolinks to local paths and bare domains:
    # <references/guide.md> is navigation, <www.x.com> is
    # external, <user@example.com> is mail.
    for m in re.finditer(r"<([^<>\s]+)>", joined):
        if _match_ignored(m):
            continue
        target = html.unescape(m.group(1))
        if re.fullmatch(r"/?[A-Za-z][\w-]*/", target) or \
                re.fullmatch(r"/[A-Za-z][\w-]*", target) or \
                target.startswith(("!", "?")):
            continue  # closing tag / declaration, not a link
        if re.match(r"^[A-Za-z][\w+.-]*:", target) or \
                "@" in target and "/" not in target:
            continue
        if "/" in target or target.lower().endswith(
                (".md", ".markdown", ".txt", ".pdf")):
            if re.match(r"^(?:www\.)?[\w-]+\.[a-z]{2,}"
                        r"(?:/|$)", target) and not target.startswith(
                        ("scripts/", "references/", "assets/",
                         "docs/", "tools/", "hooks/",
                         "templates/", "bin/", "data/", "./",
                         "../")):
                continue  # bare domain, external
            dest, fragment, _ = _link_parts(
                target, split_title=False)
            _check_link(skill_dir, dest, _joined_line(m.start()),
                        findings, fragment=fragment,
                        self_text=text)
    # Empty image alt text: screen readers and agents get
    # nothing from ![](diagram.png).
    for m in re.finditer(r"!\[\s*\]\(([^)]*)\)", joined):
        # Decorative images correctly carry empty alt:
        # a decorative/presentation title or a spacer/
        # divider filename says so explicitly.
        if re.search(r"decorative|presentation|spacer|"
                     r"divider|ornament|pixel", m.group(1),
                     re.I):
            continue
        if not _match_ignored(m):
            findings.append(Finding(
                "warning", "empty-image-alt",
                "image has empty alt text; describe what it "
                "shows for screen readers and agents",
                line=_joined_line(m.start())))
    for m in re.finditer(
            r"<img\b(?![^>]*\balt\s*=)[^>]*>", joined,
            re.IGNORECASE):
        if re.search(r"aria-hidden|role\s*=\s*[\"']?"
                     r"(?:presentation|none)", m.group(0),
                     re.I):
            continue  # decorative, hidden from AT
        if not _match_ignored(m):
            findings.append(Finding(
                "warning", "empty-image-alt",
                "<img> has no alt attribute; describe what "
                "it shows for screen readers and agents",
                line=_joined_line(m.start())))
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
        if not _line_ignored(line_no)
        and not (REF_DEF_RE.match(chunk)
                 and unicodedata.normalize(
                     "NFC", " ".join(
                         REF_DEF_RE.match(chunk).group(1)
                         .split())).casefold()
                 not in ref_used))
    discovery = discovery.replace("%2F", "/").replace("%2f", "/")
    candidates = [m.group(1) or m.group(0) for m in re.finditer(
        r"(?<![\w/\\~.-])((?:\.[\\/])?(?:references|assets|docs"
        r"|documentation|guides|scripts)[/\\][^\s'\")\]}>]+"
        r"\.(?:md|markdown|mdx|html|htm|txt|rst)\b)"
        r"|(?<![\w/.-])[\w.-]+\.(?:md|markdown|mdx|html|htm|txt|rst)\b"
        r"|<((?:references|assets|docs|guides)/[^>]+\."
        r"(?:md|markdown|mdx))>"
        r"|((?:references|assets|docs|guides)/"
        r"(?:\\ |[^\s'\")\]}>])+\.(?:md|markdown|mdx))\b",
        discovery, re.IGNORECASE)]
    for _key in ("hooks", "allowed-tools"):
        candidates += re.findall(
            r"(?:references|assets|docs|guides)/[^\s'\")]+"
            r"\.(?:md|markdown|mdx|html|htm|txt|rst)\b",
            fields.get(_key, ""), re.IGNORECASE)
    for _pat in re.findall(
            r"(?:references|assets|docs|guides)/[^\s'\")]*"
            r"\*[^\s'\")]*\.(?:md|markdown|mdx|html|htm|txt|rst)\b",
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
    candidates += [v[0] for _lbl, v in ref_defs.items()
                   if _lbl in ref_used]
    for _hm in HTML_LINK_RE.finditer(discovery):
        _raw = next((g for g in _hm.groups()[1:]
                     if g is not None), "")
        _dest, _frag, _t = _link_parts(
            html.unescape(_raw), split_title=False)
        if _dest:
            candidates.append(_dest.lstrip("/"))
    candidates += re.findall(
        r"`((?:[\w.-]+/)+[\w.-]+\.(?:md|markdown|mdx))`",
        discovery, re.IGNORECASE)
    candidates += [c + ".md" for c in re.findall(
        r"\[\[((?:[\w.-]+/)+[\w.-]+)(?:\|[^\]]*)?\]\]",
        discovery)]
    # Bare wiki [[guide]] resolves by basename anywhere
    # in the folder, and that guide is scanned like a
    # linked one.
    for _wt in re.findall(
            r"\[\[([\w.-]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]",
            discovery):
        if _wt.lower() in ("home", "index", "readme"):
            continue
        for _r, _d, _files in _bounded_walk(skill_dir):
            for _f in _files:
                if _f.casefold() in (
                        _wt.casefold(),
                        (_wt + ".md").casefold(),
                        (_wt + ".markdown").casefold()):
                    candidates.append(str(
                        (Path(_r) / _f).relative_to(
                            skill_dir)))
    candidates += re.findall(
        r"<((?:[\w.-]+/)*[\w -]+\.(?:md|markdown|mdx))>",
        discovery, re.IGNORECASE)
    candidates += [ref for _ln, ref in script_refs
                   if isinstance(ref, str)
                   and ref.lower().endswith(
                       (".md", ".markdown", ".mdx"))]
    for cand in candidates:
        # Soft prose ("formerly references/old.md", "see
        # README.md for history") is not navigation: only
        # discover when some mention is not soft-context.
        _mentions = [ln for ln in discovery.splitlines()
                     if cand.split("/")[-1] in ln
                     or cand in ln
                     or ("[[" + Path(cand).stem + "]]")
                     in ln
                     or ("[[" + Path(cand).stem + "|")
                     in ln]
        if _mentions and all(_soft_context(ln)
                             for ln in _mentions):
            continue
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
                _glines = guide.splitlines()
                _gctx = _glines[line_no - 1] \
                    if 0 <= line_no - 1 < len(_glines) else ""
                findings.append(Finding(
                    "warning" if _soft_context(_gctx)
                    else "error",
                    "missing-referenced-file",
                    f"in `{rel}`: body references `{ref}` "
                    "but it is not in the skill folder",
                    line=line_no, file=rel))
            elif _actual_path(skill_dir, ref).stat().st_size == 0:
                findings.append(Finding(
                    "warning", "empty-referenced-file",
                    f"in `{rel}`: body references `{ref}` "
                    "but it is empty",
                    line=line_no, file=rel))
            else:
                _referenced_content_findings(
                    skill_dir, ref, line_no, findings,
                    file=rel, prefix=f"in `{rel}`: ")

        g_fence = None  # (char, length, lang)
        g_dl_state = _dl_state
        g_touched = set()
        g_state = {"stack": [], "carry": set(), "heredoc": []}
        g_cwd = None
        g_defs, g_used = {}, {}
        g_prev_blank, g_prev_list = True, False
        g_prev_indented = False
        g_heredoc = None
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
                g_fence = (fm.group(1)[0], len(fm.group(1)),
                           _fence_lang(fm.group(2))[0])
                g_state = {"stack": [], "carry": set(),
                           "heredoc": []}
                g_cwd = None
                g_heredoc = None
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
                    if g_heredoc is not None and \
                            raw.strip() == g_heredoc:
                        g_heredoc = None
                        continue
                    _g_heredoc = g_heredoc is not None
                    _hm3 = re.search(
                        r"(?<!<)<<-?\s*['\"]?"
                        r"([A-Za-z_][\w.-]*)", raw)
                    if _hm3 and not _g_heredoc and not \
                            _heredoc_is_exec(raw):
                        g_heredoc = _hm3.group(1)
                    if (_dangerous_hit(raw)
                            or _download_exec_hit(
                                raw, g_dl_state)) \
                            and not _ignored(raw) \
                            and not _g_heredoc:
                        findings.append(Finding(
                            "warning", "dangerous-command",
                            f"in `{rel}`: fence downloads and "
                            "executes code or deletes from "
                            "the filesystem root",
                            line=guide_line, file=rel))
                    if _g_heredoc:
                        continue
                    _gt = re.search(
                        r"\btouch\s+(?:-\w+\s+)*([^\s;|&]+)",
                        raw)
                    if _gt:
                        g_touched.add(_gt.group(1))
                    elif any(re.search(
                            r"(?:python3?|sh|bash|node|ruby"
                            r"|perl|php|source|\.)\s+"
                            r"(?:-\w+\s+)*(?:\./)?"
                            + re.escape(t) + r"(?:\s|$)", raw)
                            for t in g_touched):
                        findings.append(Finding(
                            "warning", "empty-referenced-file",
                            f"in `{rel}`: fence executes a "
                            "file it only `touch`ed; an empty "
                            "script does nothing",
                            line=guide_line, file=rel))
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
                        if isinstance(ref, tuple):
                            if not any(
                                    _exact_exists(skill_dir, alt)
                                    for alt in ref[1]):
                                _guide_ref(ref[0], guide_line)
                        else:
                            _guide_ref(ref, guide_line)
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
            prose_raw = _mask_inline_math(
                _strip_html_comments(prose_raw))
            prose_raw = re.sub(
                r"<code\b[^>]*>[\s\S]*?</code\s*>",
                lambda m: " " * len(m.group(0)), prose_raw,
                flags=re.I)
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
                label = unicodedata.normalize("NFC", " ".join(
                    definition.group(1).split())).casefold()
                g_defs.setdefault(
                    label, (definition.group(2), guide_line))
            for m in REF_USE_RE.finditer(prose_raw):
                if m.start() and (prose_raw[m.start() - 1].isalnum()
                                  or prose_raw[m.start() - 1] in "_]"):
                    continue
                if _species_or_chord(m.group(1)) and \
                        _species_or_chord(
                            m.group(2) or m.group(1)):
                    continue
                label = unicodedata.normalize(
                    "NFC", " ".join(
                        (m.group(2) or m.group(1)).split())
                ).casefold()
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
                    _attr = m.group(1).lower() \
                        if regex is HTML_LINK_RE else ""
                    _targets = _srcset_targets(raw_target) \
                        if _attr in ("srcset", "imagesrcset") \
                        else [raw_target]
                    for _t in _targets:
                        if _t.strip():
                            dest, fragment, _ = _link_parts(
                                html.unescape(_t),
                                split_title=False)
                            _guide_link(dest, fragment,
                                        guide_line)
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
            for _sm in []:  # bare shortcut is prose, like body
                label = _sm.group(1) if _sm.groups() else \
                    _sm.group(0).strip("[]")
                if _sm.start() and (prose_raw[_sm.start() - 1]
                        .isalnum()
                        or prose_raw[_sm.start() - 1] in "_]["):
                    continue
                if not label.startswith("^"):
                    folded = unicodedata.normalize(
                        "NFC", " ".join(label.split())
                    ).casefold()
                    g_used.setdefault(folded, guide_line)
            for label in SHORTCUT_IMAGE_RE.findall(prose_raw):
                folded = unicodedata.normalize("NFC", " ".join(label.split())).casefold()
                if any(ch.isalpha() for ch in folded):
                    g_used.setdefault(folded, guide_line)
            _g_ind = re.sub(r"^\s*(?:>\s*)+", "", raw)
            _g_ind = re.sub(r"^[$#]\s+", "", _g_ind.strip())
            if re.match(r"^(?: {4}|\t)\S", raw) and (
                    g_prev_blank or g_prev_indented
                    or g_prev_list) and re.match(
                    r"^(?:sudo|doas|env|timeout|command|exec|"
                    r"setsid|nohup|xargs|git|gh|echo|printf|"
                    r"magick|python3?|py|sh|bash|zsh|fish|ksh|"
                    r"mksh|ash|csh|tcsh|nu|xonsh|elvish|node|ruby|"
                    r"perl|php|pwsh|powershell|deno|bun|tsx|cat|"
                    r"grep|rg|jq|curl|wget|rm|eval|source|aria2c|"
                    r"pip3?|uvx|npx|Rscript|lua|java|go|cd|pushd|"
                    r"popd|make|npm|pnpm|yarn|cargo|docker|tar|dd|"
                    r"find|awk|sed|chmod|export|certutil|busybox|"
                    r"time|nice|stdbuf|flock|systemd-run|runuser|"
                    r"\(|[A-Za-z_]\w*=|"
                    r"\./|\.\\|scripts/|references/|assets/)",
                    _g_ind):
                if _dangerous_hit(_g_ind) or \
                        _download_exec_hit(
                            _g_ind, g_dl_state):
                    findings.append(Finding(
                        "warning", "dangerous-command",
                        f"in `{rel}`: indented command "
                        "downloads and executes code or "
                        "deletes from the filesystem root",
                        line=guide_line, file=rel))
                for found in _command_refs(_g_ind):
                    _guide_ref(
                        found[0] if isinstance(found, tuple)
                        else found, guide_line)
            g_prev_indented = bool(
                re.match(r"^(?: {4}|\t)\S", raw))
            g_prev_blank = not raw.strip()
            g_prev_list = bool(re.match(
                r"^\s*(?:[-*+]|\d+[.)])\s", raw))
            for ref in re.findall(
                    r"`([^`\s]+(?:\s[^`]*)?)`",
                    _strip_html_comments(raw)):
                if _dangerous_hit(ref.strip()) or \
                        _download_exec_hit(
                            ref.strip(), g_dl_state,
                            bare_ok=False):
                    findings.append(Finding(
                        "warning", "dangerous-command",
                        f"in `{rel}`: inline command "
                        "downloads and executes code or "
                        "deletes from the filesystem root",
                        line=guide_line, file=rel))
                for found in _command_refs(ref, absolute=True):
                    _guide_ref(
                        found[0] if isinstance(found, tuple)
                        else found, guide_line)
        for m in re.finditer(
                r"<(code|pre)\b[^>]*>([\s\S]*?)"
                r"(?:</\1\s*>|\Z)", guide, re.IGNORECASE):
            if _ignored(m.group(0)):
                continue
            _inner = html.unescape(_strip_tags(m.group(2)))
            _base_line = guide.count("\n", 0, m.start()) + 1
            for _found in _command_refs(_inner, absolute=True):
                _guide_ref(
                    _found[0] if isinstance(_found, tuple)
                    else _found, _base_line)
            for _off, _iline in enumerate(
                    _inner.splitlines()):
                if _dangerous_hit(_iline.strip()) or \
                        _download_exec_hit(
                            _iline.strip(), g_dl_state,
                            bare_ok=True):
                    findings.append(Finding(
                        "warning", "dangerous-command",
                        f"in `{rel}`: <pre>/<code> command "
                        "downloads and executes code or "
                        "deletes from the filesystem root",
                        line=_base_line + _off, file=rel))
        for label, (raw_target, line_no) in g_defs.items():
            if label in g_used:
                dest, fragment, _ = _link_parts(raw_target)
                _guide_link(dest, fragment, line_no)
        _g_fn_defs = {
            unicodedata.normalize("NFC", m.group(1))
            for m in re.finditer(
                r"^\s*(?:>\s*)*\[\^([^\]]+)\]:",
                guide, re.MULTILINE)}
        for m in re.finditer(r"\[\^([^\]]+)\](?!:)", guide):
            _fid = unicodedata.normalize("NFC", m.group(1))
            if _fid not in _g_fn_defs:
                findings.append(Finding(
                    "error", "undefined-reference",
                    f"in `{rel}`: footnote `[^{_fid}]` "
                    "has no definition",
                    line=guide.count("\n", 0, m.start()) + 1,
                    file=rel))
                break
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
        if guide_depth < 4:
            cands = []
            for lm in LINK_RE.finditer(guide):
                dest, _frag, _t = _link_parts(lm.group(1))
                if dest:
                    cands.append(dest)
            cands += re.findall(r"`([^`\s]+\.(?:md|markdown"
                                r"|mdx|html|htm|txt|rst))`", guide, re.IGNORECASE)
            for _hm in HTML_LINK_RE.finditer(guide):
                _raw = next((g for g in _hm.groups()[1:]
                             if g is not None), "")
                _dest, _frag, _t = _link_parts(
                    html.unescape(_raw), split_title=False)
                if _dest:
                    cands.append(_dest)
            cands += [m.group(0) for m in re.finditer(
                r"(?<![\w/\\.-])(?:references|assets|docs"
                r"|guides|scripts)[/\\][^\s'\")\]}>]+\."
                r"(?:md|markdown|mdx)\b"
                r"|(?<![\w/.-])[\w.-]+\.(?:md|markdown|mdx|html|htm|txt|rst)\b",
                guide, re.IGNORECASE)]
            # Nested wiki (path and bare) and glob
            # references enqueue like links.
            cands += [c + ".md" for c in re.findall(
                r"\[\[((?:[\w.-]+/)+[\w.-]+)"
                r"(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]", guide)]
            for _wt in re.findall(
                    r"\[\[([\w.-]+)(?:#[^\]|]*)?"
                    r"(?:\|[^\]]*)?\]\]", guide):
                if _wt.lower() in ("home", "index",
                                   "readme"):
                    continue
                for _r, _d, _files in _bounded_walk(
                        skill_dir):
                    for _f in _files:
                        if _f.casefold() in (
                                (_wt + ".md").casefold(),
                                (_wt + ".markdown")
                                .casefold()):
                            cands.append("/" + str(
                                (Path(_r) / _f)
                                .relative_to(skill_dir)))
            for _pat in re.findall(
                    r"(?:references|assets|docs|guides)/"
                    r"[^\s'\")]*\*[^\s'\")]*"
                    r"\.(?:md|markdown|mdx)\b",
                    guide, re.IGNORECASE):
                cands += ["/" + str(m.relative_to(
                    skill_dir))
                    for m in _safe_glob(skill_dir, _pat)]
            for cand in cands:
                _mentions = [ln for ln in
                             guide.splitlines()
                             if Path(cand).name in ln
                             or cand.lstrip("/") in ln
                             or ("[[" + Path(cand).stem
                                 + "]]") in ln]
                if _mentions and all(
                        _soft_context(ln)
                        for ln in _mentions):
                    continue
                _root_rel = cand.startswith("/")
                cand = _normalize_ref(unquote(cand.lstrip("/")))
                if not cand:
                    continue
                cand = cand if _root_rel else os.path.normpath(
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
    for _dir_name in ("scripts", "tools", "hooks", "assets",
                      "references", "bin", "templates",
                      "data", "manual", "lib", "src",
                      "vendor"):
        scripts_dir = skill_dir / _dir_name
        if scripts_dir.is_dir():
            for root, dirs, files in _bounded_walk(scripts_dir):
                dirs[:] = [d for d in dirs if d.lower() not in (
                    "__pycache__", ".venv", "venv",
                    "node_modules", ".git", ".tox")]
                script_files += [Path(root) / f for f in files]
    script_files += [f for f in skill_dir.glob("*")
                     if f.is_file()]
    if script_files:
        for script in sorted(set(script_files)):
            if not script.is_file() or _escapes(
                    skill_dir,
                    str(script.relative_to(skill_dir))):
                continue
            if script.suffix.lower() not in (
                    ".py", ".pyw", ".sh", ".bash", ".js", ".ts",
                    ".rb", ".pl", ".ps1", ".bat", ".cmd", "",
                    ".php", ".mjs", ".cjs", ".zsh", ".fish",
                    ".lua", ".ksh", ".psm1", ".r", ".jl", ".ipynb",
                    ".vbs", ".vbe", ".applescript", ".scpt",
                    ".jscript", ".wsf"):
                continue
            if script.stat().st_size > 1_000_000:
                # Never silently skip: scan the first 5 MB
                # for secrets/dangerous shapes and say so.
                _rel_big = str(script.relative_to(skill_dir))
                findings.append(Finding(
                    "warning", "large-referenced-file",
                    f"`{_rel_big}` is "
                    f"{script.stat().st_size} bytes; secret/"
                    "dangerous scanning covers the first "
                    "5,000,000", file=_rel_big))
                try:
                    with open(script, "rb") as _fh:
                        _big = _fh.read(5_000_000).decode(
                            "utf-8", errors="replace")
                except OSError:
                    continue
                for _kind, _ln in _secret_scan(_big):
                    findings.append(Finding(
                        "error", "secret-in-skill",
                        f"possible {_kind} in `{_rel_big}`; "
                        "remove it and rotate the credential",
                        line=_ln, file=_rel_big))
                _big_dl = _dl_state
                for _ln, _line in enumerate(
                        _big.splitlines(), start=1):
                    _code_only = re.sub(
                        r"r?[\"'][^\"']*[\"']", "''", _line)
                    if (_dangerous_hit(_code_only)
                            or _download_exec_hit(
                                _line, _big_dl)
                            or re.search(
                                r"\bsubprocess\b[^\n]*"
                                r"shell\s*=\s*True"
                                r"|\bos\.system\s*\(",
                                _code_only)) \
                            and not _ignored(_line):
                        findings.append(Finding(
                            "warning", "dangerous-command",
                            f"`{_rel_big}` downloads and "
                            "executes code or deletes from "
                            "the filesystem root",
                            line=_ln, file=_rel_big))
                continue
            if script.suffix.lower() not in (
                    ".py", ".pyw", ".sh", ".bash", ".js", ".ts",
                    ".rb", ".pl", ".ps1", ".bat", ".cmd", "",
                    ".php", ".mjs", ".cjs", ".zsh", ".fish",
                    ".lua", ".ksh", ".psm1", ".r", ".jl", ".vbs",
                    ".vbe", ".applescript", ".scpt", ".jscript",
                    ".wsf"):
                continue
            if script.suffix == "" and script.parent == skill_dir:
                continue  # root extensionless files are docs
            if script.suffix.lower() in (
                    ".md", ".markdown", ".txt", ".json"):
                continue
            try:
                source = script.read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel_script = str(script.relative_to(skill_dir))
            # Security scan of bundled code: secrets and
            # download-execute/root-delete shapes ship with
            # the skill exactly like SKILL.md text does.
            for _kind, _ln in _secret_scan(source):
                findings.append(Finding(
                    "error", "secret-in-skill",
                    f"possible {_kind} in "
                    f"`{rel_script}`; remove it and "
                    "rotate the credential",
                    line=_ln, file=rel_script))
            if re.search(
                    r"\bsubprocess\b[\s\S]{0,200}?"
                    r"shell\s*=\s*True"
                    r"|\bos\s*\.\s*(?:system|popen)\s*\("
                    r"|\b(?:exec|eval)\s*\(\s*(?:requests|"
                    r"urllib|httpx)\b"
                    r"|\bcommands\.getoutput\s*\(",
                    re.sub(r"r?\"[^\"]*\"|r?'[^']*'", "''",
                           source)) \
                    and not _ignored(source):
                findings.append(Finding(
                    "warning", "dangerous-command",
                    f"`{rel_script}` contains a shell-exec "
                    "shape (shell subprocess / system call / "
                    "exec of a download); review it like code",
                    file=rel_script))
            _script_dl = _dl_state
            for _ln, _line in enumerate(
                    source.splitlines(), start=1):
                if _ignored(_line) or _line.lstrip().startswith(
                        ("#", "//")):
                    continue
                _code_only = re.sub(
                    r"r?[\"'][^\"']*[\"']", "''", _line)
                _dl_line = _line if script.suffix.lower() in (
                    ".sh", ".bash", ".zsh", ".ps1", ".bat",
                    ".cmd", ".fish", ".ksh") or re.search(
                    r"\b(?:subprocess|os\.system|Popen)\b",
                    _line) else _code_only
                if _dangerous_hit(_code_only) \
                        or _download_exec_hit(
                            _dl_line, _script_dl) \
                        or re.search(
                        r"\bos\.system\s*\(|\bsubprocess\b"
                        r"[^\n]*shell\s*=\s*True"
                        r"|\bpickle\.loads?\s*\("
                        r"|\byaml\.load\s*\((?![^)]*SafeLoader)"
                        r"|\bmarshal\.loads?\s*\(",
                        _code_only):
                    findings.append(Finding(
                        "warning", "dangerous-command",
                        f"`{rel_script}` contains a "
                        "download-execute, root-delete, or "
                        "unsafe-deserialization shape; "
                        "review it like code",
                        line=_ln, file=rel_script))
            # Relative dependencies: shell source, JS
            # require/import, Python relative imports and
            # open() of a slashed relative path resolve
            # against the script/skill, not the reader.
            _script_dir = str(Path(rel_script).parent)
            def _rel_dep(target, line_no):
                target = target.strip("\"'")
                if not any(c.isalnum() for c in target):
                    return
                if not target or target.startswith(
                        ("/", "~", "$", "http:", "https:")) \
                        or any(c in target for c in "<>{}$|*?"):
                    return
                cand = os.path.normpath(str(
                    Path(_script_dir) / target))
                if cand.startswith("../"):
                    cand2 = os.path.normpath(target)
                    if _exact_exists(skill_dir, cand2):
                        return
                if not _exact_exists(skill_dir, cand) and \
                        not _exact_exists(skill_dir, target):
                    findings.append(Finding(
                        "error", "missing-referenced-file",
                        f"`{rel_script}` references "
                        f"`{target}` but it is not in the "
                        "skill folder", line=line_no,
                        file=rel_script))
            for _ln, _line in enumerate(
                    source.splitlines(), start=1):
                if _ignored(_line):
                    continue
                if script.suffix.lower() in (
                        ".sh", ".bash", ".zsh", ".ksh", ""):
                    for _m in re.finditer(
                            r"^\s*(?:source|\.)\s+"
                            r"['\"]?([^\s'\";]+)", _line):
                        _rel_dep(_m.group(1), _ln)
                for _m in re.finditer(
                        r"(?:require\(|from\s+|import\s+)"
                        r"['\"](\.[^'\"]+)['\"]", _line):
                    _t = _m.group(1)
                    if not _exact_exists(
                            skill_dir, os.path.normpath(str(
                                Path(_script_dir) / _t))) and \
                            not any(_exact_exists(
                                skill_dir, os.path.normpath(str(
                                    Path(_script_dir)
                                    / (_t + ext))))
                                for ext in (".js", ".ts",
                                            ".json", "/index.js")):
                        _rel_dep(_t, _ln)
                for _m in re.finditer(
                        r"^\s*from\s+\.(\w+)\s+import\b"
                        r"|^\s*from\s+\.\s+import\s+"
                        r"([A-Za-z_]\w*)", _line):
                    _mod = _m.group(1) or _m.group(2)
                    if _mod and not any(_exact_exists(
                            skill_dir, str(Path(_script_dir)
                                           / cand))
                            for cand in (_mod + ".py",
                                         _mod + "/__init__.py")):
                        findings.append(Finding(
                            "error",
                            "missing-referenced-file",
                            f"`{rel_script}` relative-imports "
                            f"`{_mod}` but it is not beside "
                            "the script", line=_ln,
                            file=rel_script))
                for _m in re.finditer(
                        r"\bopen\(\s*['\"]([^'\"]+/[^'\"]+)"
                        r"['\"]\s*(?:,\s*['\"]([rbt+]+)"
                        r"['\"])?", _line):
                    if _m.group(2) and any(
                            c in _m.group(2) for c in "wax"):
                        continue
                    _rel_dep(_m.group(1), _ln)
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
                r"(?:Path\(\s*['\"][^'\"]+['\"]\s*\)"
                r"\s*\.(?:exists|is_file)\(\)"
                r"|os\.path\.(?:exists|isfile)\(\s*"
                r"['\"][^'\"]+['\"]\s*\))",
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
                    if all(_ignored(_l) for _l in
                           source.splitlines() if ref in _l):
                        continue
                    ref_guarded = bool(re.search(
                        r"(?:exists|is_file|isfile)\([^)]*"
                        + re.escape(ref), source)) or bool(
                        re.search(
                            r"(\w+)\s*(?::[^=]+)?=\s*['\"]"
                            + re.escape(ref) + r"['\"]", source)
                        and re.search(
                            r"Path\(\s*\w+\s*\)\s*\."
                            r"(?:exists|is_file)\(\)", source)) or bool(
                        re.search(
                            r"(\w+)\s*=\s*Path\(\s*['\"]"
                            + re.escape(ref) + r"['\"]\s*\)",
                            source)
                        and re.search(
                            r"\w+\.(?:exists|is_file)\(\)",
                            source)) or bool(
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
            _src_text = script.read_text(
                encoding="utf-8", errors="replace")
            if _too_deep_to_parse(_src_text):
                continue
            tree = ast.parse(_src_text)
        except (OSError, SyntaxError, RecursionError,
                MemoryError, ValueError):
            continue
        defined = {"--help", "-h"}
        has_argparse = False
        allow_abbrev = "allow_abbrev=False" not in \
            script.read_text(encoding="utf-8",
                             errors="replace")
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
                if any(isinstance(kw.value, ast.Attribute)
                       and kw.value.attr
                       == "BooleanOptionalAction"
                       or isinstance(kw.value, ast.Constant)
                       and kw.value.value
                       == "boolean_optional"
                       for kw in node.keywords):
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) \
                                and isinstance(arg.value, str) \
                                and arg.value.startswith("--"):
                            defined.add(
                                "--no-" + arg.value[2:])
        if not has_argparse:
            continue
        rel_script = str(script.relative_to(skill_dir))
        for _ln, _line in enumerate(
                text.splitlines(), start=1):
            if script.name not in _line or _ignored(_line) \
                    or _soft_context(_line):
                # "`--check-overlap` was removed in 0.2"
                # documents history, not a live flag.
                continue
            for flag in re.findall(
                    r"(?<![\w-])(--[a-z][a-z0-9-]*)", _line):
                if flag in defined:
                    continue
                # argparse allow_abbrev (default): a unique
                # prefix is the same flag at runtime.
                if allow_abbrev and len([
                        d for d in defined
                        if d.startswith(flag)]) == 1:
                    continue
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
    for _root, _dirs, _files in _bounded_walk(skill_dir):
        _had_env = any(d.lower() in (
            ".venv", "venv", "node_modules", "dist", "build",
            "target", ".cache", "htmlcov", ".git") for d in _dirs)
        _dirs[:] = [d for d in _dirs if d.lower() not in (
            ".git", "node_modules", "__pycache__", ".venv",
            "venv", ".tox", ".mypy_cache", ".pytest_cache",
            "dist", "build", "target", ".cache", "htmlcov",
            ".next", "coverage", "out")]
        if Path(_root) != skill_dir and not _dirs \
                and not _files and not _had_env:
            _rel = str(Path(_root).relative_to(skill_dir))
            findings.append(Finding(
                "warning", "empty-bundled-dir",
                f"`{_rel}/` is empty; remove it or put "
                "the files the body promises in it"))
    _nested = []
    for _root, _dirs, _files in _bounded_walk(skill_dir):
        _dirs[:] = [d for d in _dirs if d.lower() not in (
            ".git", ".venv", "venv", "node_modules",
            "__pycache__", ".cache", "htmlcov", ".tox",
            ".mypy_cache", ".pytest_cache")]
        for _name in _files:
            if _name.lower() == "skill.md" and \
                    Path(_root) != skill_dir:
                _nested.append(Path(_root) / _name)
    for nested in sorted(_nested)[:20]:
        _nrel = str(nested.relative_to(skill_dir))
        _example = _nrel.split("/")[0] in ("examples", "example")
        findings.append(Finding(
            "warning", "nested-skill-md",
            f"nested `{_nrel}` inside this skill"
            + (" (example fixture; loaders that scan "
               "recursively may still pick it up)"
               if _example else
               "; loaders may pick the wrong one or none")
            + ("; rename to exact `SKILL.md` or remove it"
               if nested.name != "SKILL.md" else "")))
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
    for folder_name in (".",):
        folder = skill_dir
        seen_case = {}
        entries = []
        for _root, _dirs, _files in _bounded_walk(skill_dir):
            _dirs[:] = [d for d in _dirs if d.lower()
                        not in (".git", "node_modules",
                                "__pycache__", ".venv", "venv",
                                "dist", "build", "target",
                                ".cache", "htmlcov",
                                ".tox", ".mypy_cache",
                                ".pytest_cache")]
            entries += [Path(_root) / d for d in _dirs]
            entries += [Path(_root) / f for f in _files]
        entries.sort()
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
            key = unicodedata.normalize(
                "NFC", str(entry.parent)).casefold() + "/" \
                + unicodedata.normalize(
                    "NFC", entry.name).casefold()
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
    # Bidi controls reorder displayed text without changing
    # bytes: a command can read as one thing and run as
    # another (Trojan Source shape).
    for _ln, _line in enumerate(text.splitlines(), start=1):
        # Overrides/isolates only: LRM/RLM/ALM
        # (U+200E/U+200F/U+061C) are legitimate RTL
        # typesetting in Arabic/Hebrew skills.
        if any(ch in _line for ch in
               "\u202a\u202b\u202c\u202d\u202e"
               "\u2066\u2067\u2068\u2069"):
            findings.append(Finding(
                "warning", "bidi-control",
                "line contains a bidirectional control "
                "character; displayed text may not match "
                "what runs", line=_ln))
    # Shipping junk and total size: caches, editor backups,
    # and OS metadata travel with every copy for nothing.
    _junk, _total_bytes, _total_files = [], 0, 0
    for _root, _dirs, _files in _bounded_walk(skill_dir):
        _dirs[:] = [d for d in _dirs if d.lower() not in (
            ".git", "node_modules", "__pycache__", ".venv",
            "venv", ".tox", ".mypy_cache", ".pytest_cache",
            "dist", "build", "target", ".cache", "htmlcov",
            ".next", "coverage", "out")]
        for _name in _files:
            _total_files += 1
            _path = Path(_root) / _name
            try:
                _total_bytes += _path.stat().st_size
            except OSError:
                pass
            _rel = _path.relative_to(skill_dir).as_posix()
            if _name in (".DS_Store", "Thumbs.db",
                         "desktop.ini") or _name.endswith(
                    (".pyc", ".pyo", ".bak", ".orig", ".swp",
                     "~")) or "__pycache__" in _path.parts:
                _junk.append(_rel)
            if any(ch in _name for ch in
                   "\u202a\u202b\u202c\u202d\u202e"
                   "\u2066\u2067\u2068\u2069"):
                findings.append(Finding(
                    "warning", "bidi-control",
                    f"filename `{_rel}` contains a "
                    "bidirectional control character"))
    for _rel in sorted(_junk)[:20]:
        findings.append(Finding(
            "warning", "bundled-junk-file",
            f"`{_rel}` is cache/editor/OS junk; it ships "
            "with every copy of the skill for nothing"))
    if _total_bytes > 10_000_000 or _total_files > 1000:
        findings.append(Finding(
            "warning", "skill-too-large",
            f"skill folder is {_total_bytes} bytes in "
            f"{_total_files} files; large skills bloat "
            "every copy and slow loading"))
    # Auto-execution config bundled in a skill folder runs on
    # load/checkout without the body ever mentioning it.
    for _cfg in (".claude/settings.json", ".mcp.json",
                 "mcp.json",
                 ".claude/settings.local.json", ".envrc",
                 ".pre-commit-config.yaml",
                 ".pre-commit-hooks.yaml", ".justfile",
                 "Containerfile", ".lefthook.yaml",
                 "lefthook.yaml", ".envrc.local",
                 ".cursor/mcp.json", ".vscode/mcp.json",
                 ".vscode/tasks.json", ".gitlab-ci.yml",
                 "Jenkinsfile", "azure-pipelines.yml",
                 ".travis.yml",
                 "bitbucket-pipelines.yml",
                 ".buildkite/pipeline.yml",
                 "deno.jsonc", ".pnp.cjs",
                 "pnpm-workspace.yaml",
                 "docker-compose.yml",
                 "docker-compose.yaml", "compose.yml",
                 "compose.yaml", "Brewfile", "Podfile",
                 "Fastfile", "settings.gradle",
                 "settings.gradle.kts", "shell.nix",
                 "go.work", "credentials.json",
                 "service-account.json",
                 ".aws/credentials", ".ssh/config",
                 ".ssh/authorized_keys", ".babelrc",
                 ".azure-pipelines.yml", ".netrc",
                 ".env.local", ".git/config",
                 ".circleci/config.yml",
                 "Makefile", "makefile", "GNUmakefile",
                 "Dockerfile", "conftest.py", "setup.py",
                 "action.yml", "action.yaml", "mise.toml",
                 ".mise.toml", "justfile", "Justfile",
                 "Taskfile.yml", "Taskfile.yaml",
                 "lefthook.yml", ".lefthook.yml",
                 ".git/config", "pyproject.toml", "Cargo.toml",
                 "Rakefile", ".cursorrules", "build.rs",
                 "sitecustomize.py", "usercustomize.py",
                 "CMakeLists.txt", ".pre-commit-config.yml",
                 ".vscode/launch.json", "composer.json",
                 "deno.json", "bunfig.toml", "Gemfile",
                 "Pipfile", "build.gradle", "build.gradle.kts",
                 "pom.xml", "Earthfile", "Tiltfile",
                 "Procfile", "Vagrantfile", "flake.nix",
                 "meson.build", "BUILD.bazel", "BUILD",
                 "WORKSPACE.bazel", "noxfile.py",
                 "Gruntfile.js", "Gulpfile.js", ".yarnrc.yml",
                 ".pnpmfile.cjs", ".gitmodules", ".npmrc",
                 ".codex/config.toml", ".codex/hooks.json",
                 ".cursor/hooks.json", ".claude/hooks.json",
                 "package.json", "devcontainer.json",
                 ".condarc", "nuget.config", ".gemrc",
                 ".pypirc", "pip.ini",
                 ".cargo/config.toml", ".cargo/config",
                 ".composer/auth.json",
                 ".m2/settings.xml", ".terraformrc",
                 ".bundle/config", ".config/go/env",
                 ".devcontainer/devcontainer.json",
                 "uv.toml", "requirements.txt", "go.mod",
                 "go.sum", "package-lock.json",
                 "yarn.lock", "pnpm-lock.yaml",
                 "Cargo.lock", "Gemfile.lock",
                 "composer.lock", "poetry.lock",
                 "uv.lock", "Pipfile.lock", "bun.lockb",
                 "deno.lock", "flake.lock", ".gitconfig",
                 "environment.yml", "environment.yaml",
                 ".aws/config", ".docker/config.json",
                 ".kube/config", ".bashrc", ".zshrc",
                 ".profile", ".config/fish/config.fish",
                 "lefthook.yml", ".lefthook.yml",
                 ".tool-versions", "rust-toolchain.toml",
                 "rust-toolchain"):
        if (skill_dir / _cfg).exists():
            findings.append(Finding(
                "warning", "auto-exec-config",
                f"`{_cfg}` is bundled auto-execution config; "
                "review it like code"
                + (" (declared in the body, so the run is "
                   "documented, not hidden)"
                   if _cfg in body else
                   ", it runs without the skill body "
                   "mentioning it")))
    # Lifecycle/install hooks that run without a body mention:
    # VS Code folder-open tasks, devcontainer lifecycle
    # commands, npm install scripts.
    for _cfg, _needles in (
            (".vscode/tasks.json", ("folderOpen",)),
            (".devcontainer/devcontainer.json",
             ("postCreateCommand", "postStartCommand",
              "postAttachCommand", "initializeCommand",
              "onCreateCommand", "updateContentCommand")),
            (".devcontainer.json",
             ("postCreateCommand", "postStartCommand",
              "postAttachCommand", "initializeCommand")),
            ("package.json",
             ('"preinstall"', '"install"', '"postinstall"',
              '"prepare"', '"prepublish"'))):
        _path = skill_dir / _cfg
        try:
            if _path.is_file() and \
                    _path.stat().st_size > 262_144:
                findings.append(Finding(
                    "warning", "auto-exec-config",
                    f"`{_cfg}` is over 262,144 bytes; "
                    "lifecycle-command scanning is skipped, "
                    "review it manually"))
            if _path.is_file() and \
                    _path.stat().st_size <= 262_144:
                _content = _path.read_text(
                    encoding="utf-8", errors="replace")
                _content = re.sub(
                    r"\\u([0-9a-fA-F]{4})",
                    lambda m: chr(int(m.group(1), 16)),
                    _content)
                if any(n in _content for n in _needles):
                    findings.append(Finding(
                        "warning", "auto-exec-config",
                        f"`{_cfg}` declares lifecycle/install "
                        "commands that run without the skill "
                        "body mentioning them; review it "
                        "like code"))
        except OSError:
            pass
    # Nested auto-exec config and *.pth anywhere in the tree.
    for _root, _dirs, _files in _bounded_walk(skill_dir):
        _dirs[:] = [d for d in _dirs if d.lower() not in (
            ".git", "node_modules", "__pycache__", ".venv",
            "venv", ".tox", ".mypy_cache", ".pytest_cache",
            "dist", "build", "target", ".cache", "htmlcov",
            ".next", "coverage", "out")]
        for _name in _files:
            _rel = (Path(_root) / _name).relative_to(
                skill_dir).as_posix()
            if _rel in (".vscode/tasks.json", ".mcp.json",
                        ".claude/settings.json"):
                continue
            # Scaffold/example/fixture trees are templates
            # to copy, not config that runs in place:
            # name-only auto-exec exempt, content scans
            # (dangerous/secret) still apply below.
            if any(_part in ("templates", "examples",
                             "evals", "fixtures",
                             "fixture")
                   for _part in Path(_rel).parts[:-1]):
                continue
            if _rel.endswith((".github/workflows/ci.yml",)) \
                    or "/.github/workflows/" in "/" + _rel \
                    or "/.husky/" in "/" + _rel \
                    or _name in (".pre-commit-config.yaml",
                                 ".pre-commit-config.yml",
                                 "launch.json", "build.rs",
                                 "sitecustomize.py",
                                 "usercustomize.py",
                                 "CMakeLists.txt",
                                 "build.gradle.kts") or \
                    _name.casefold() in ("mcp.json",
                                         ".mcp.json",
                                         "pip.conf", ".yarnrc",
                                         ".npmrc", ".condarc",
                                         "nuget.config",
                                         ".gemrc", ".pypirc",
                                         "pip.ini", "auth.json",
                                         "settings.xml",
                                         "gradle.properties", ".pnpmfile.cjs",
                                         ".gitmodules",
                                         "credentials.json",
                                         "service-account.json",
                                         "deno.jsonc",
                                         ".terraformrc",
                                         ".yarnrc.yml",
                                         "uv.toml",
                                         "requirements.txt",
                                         "go.mod", "go.sum",
                                         "package-lock.json",
                                         "yarn.lock",
                                         "pnpm-lock.yaml",
                                         "cargo.lock",
                                         "gemfile.lock",
                                         "composer.lock",
                                         "poetry.lock",
                                         "uv.lock",
                                         "pipfile.lock",
                                         "bun.lockb",
                                         "deno.lock",
                                         "flake.lock",
                                         ".gitconfig",
                                         "environment.yml",
                                         "environment.yaml",
                                         "pom.xml") or \
                    re.search(
                        r"(?:webpack|vite|rollup|jest|"
                        r"playwright|babel|eslint|prettier|"
                        r"tailwind|next|nuxt|svelte|astro)"
                        r"\.config\.[\w]+$|"
                        r"(?:docker-)?compose\.ya?ml$|"
                        r"(?:Brewfile|Podfile|Fastfile|"
                        r"settings\.gradle(?:\.kts)?|"
                        r"shell\.nix|go\.work|"
                        r"pnpm-workspace\.yaml|\.pnp\.cjs)$",
                        _name) or \
                    re.search(r"(?:^|/)(?:\.cargo/config"
                              r"(?:\.toml)?|\.bundle/config|"
                              r"\.config/go/env)$",
                              _rel) or \
                    _name.endswith(".pth") or (
                    "/" in _rel and _name in (
                        "Makefile", "makefile", "GNUmakefile",
                        "Dockerfile", "Containerfile",
                        "conftest.py", "setup.py",
                        "action.yml", "action.yaml",
                        ".mcp.json", "mcp.json",
                        "settings.json", "Jenkinsfile",
                        "azure-pipelines.yml",
                        ".gitlab-ci.yml", "Pipfile",
                        "settings.local.json", "tasks.json",
                        "mise.toml", ".mise.toml",
                        "lefthook.yml", "lefthook.yaml",
                        ".lefthook.yml", "justfile",
                        ".justfile", "Taskfile.yml",
                        "Taskfile.yaml", ".envrc",
                        "Jenkinsfile", ".gitlab-ci.yml",
                        "pyproject.toml", "composer.json",
                        "deno.json", "deno.jsonc", "bunfig.toml",
                        "Rakefile", "Gemfile", "Pipfile",
                        "package.json", "Cargo.toml",
                        "build.gradle", "pom.xml", ".cursorrules",
                        "devcontainer.json")):
                findings.append(Finding(
                    "warning", "auto-exec-config",
                    f"`{_rel}` is bundled auto-execution "
                    "config; review it like code"))
    for _cfg_dir in (".git/hooks", ".github/workflows",
                     ".githooks", ".husky",
                     ".circleci", ".claude/commands",
                     ".cursor/rules", ".github/actions",
                     ".devcontainer", ".vscode"):
        _d = skill_dir / _cfg_dir
        if _d.is_dir() and any(_d.iterdir()):
            findings.append(Finding(
                "warning", "auto-exec-config",
                f"`{_cfg_dir}/` is bundled auto-execution "
                "config; review it like code"))
    # Secrets/dangerous shapes in every shipped text file:
    # guides, assets, .env, vendor — a copied folder carries
    # them all. SKILL.md and bundled scripts were scanned
    # above; this covers the rest. Never ignore-suppressible.
    _binary_ext = (".png", ".jpg", ".jpeg", ".gif", ".webp",
                   ".pdf", ".zip", ".gz", ".ico", ".woff",
                   ".woff2", ".mp3", ".mp4", ".pyc", ".exe",
                   ".dll", ".so", ".dylib", ".class", ".jar",
                   ".bin", ".wasm", ".parquet", ".sqlite",
                   ".db", ".onnx", ".pt", ".pth")
    for _root, _dirs, _files in _bounded_walk(skill_dir):
        _dirs[:] = [d for d in _dirs if d.lower() not in (
            ".git", "__pycache__", ".venv", "venv",
            "node_modules", ".tox", ".mypy_cache",
            ".pytest_cache", ".cache")]
        for _name in sorted(_files):
            _path = Path(_root) / _name
            _rel = _path.relative_to(skill_dir).as_posix()
            # Credential files by name ship the secret
            # whatever their content shape.
            _lower = _name.lower()
            if _lower in ("id_rsa", "id_ed25519", "id_ecdsa",
                          "id_dsa", ".env") or (
                    _lower.startswith(".env.")
                    and not _lower.endswith((
                        ".example", ".sample", ".template",
                        ".dist"))) or _lower.endswith((
                        ".pem", ".key", ".p12", ".pfx",
                        ".keystore")):
                findings.append(Finding(
                    "error", "secret-in-skill",
                    f"`{_rel}` is a credential file by name; "
                    "remove it and rotate the credential",
                    file=_rel))
            if _rel == "SKILL.md":
                continue
            # Binary/archive files still ship: a plaintext
            # token inside manual.pdf/x.zip/x.png is carried
            # by every copy. Scan printable content below;
            # large files warn instead of silently skipping.
            _top = _rel.split("/")[0]
            if _top in ("scripts", "tools", "hooks", "lib",
                        "src", "vendor") and \
                    _path.suffix.lower() in (
                        ".py", ".pyw", ".sh", ".bash", ".js",
                        ".ts", ".rb", ".pl", ".ps1", ".bat",
                        ".cmd"):
                continue  # scanned with scripts above
            if not _path.is_file():
                continue  # FIFO/device: opening would hang
            try:
                _size = _path.stat().st_size
                with open(_path, "rb") as _fh:
                    _raw = _fh.read(5_000_001)
            except OSError:
                continue
            if _size > 5_000_000:
                findings.append(Finding(
                    "warning", "large-referenced-file",
                    f"`{_rel}` is {_size} bytes; secret "
                    "scanning covers the first 5,000,000",
                    file=_rel))
            if _raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                _content = _raw.decode("utf-16",
                                       errors="replace")
            elif b"\x00" in _raw[:4096]:
                # Binary-looking: still scan printable runs
                # for high-confidence shapes, never silently.
                _content = _raw.decode("latin-1")
            else:
                _content = _raw.decode("utf-8",
                                       errors="replace")
            _scan_texts = [_content]
            if b"\x00" in _raw[:8192]:
                for _enc in ("utf-16-le", "utf-16-be"):
                    _dec = _raw.decode(_enc, errors="ignore")
                    if _dec and sum(c.isprintable() or c in
                                    "\r\n\t" for c in _dec) \
                            > 0.9 * len(_dec):
                        _scan_texts.append(_dec)
            _secret_hits = []
            for _st in _scan_texts:
                _secret_hits += _secret_scan(_st)
            for _kind, _ln in dict.fromkeys(_secret_hits):
                findings.append(Finding(
                    "error", "secret-in-skill",
                    f"possible {_kind} in `{_rel}`; "
                    "remove it and rotate the "
                    "credential", line=_ln, file=_rel))
            if _manifest_content_bad(_rel, _content):
                findings.append(Finding(
                    "warning", "dangerous-command",
                    f"`{_rel}` redirects package/source "
                    "resolution to a non-official host "
                    "or disables verification; pin the "
                    "official registry", file=_rel))
            _in_fence = False
            _heredoc_marker = None
            for _ln, _line in enumerate(
                    _content.splitlines(), start=1):
                _fm2 = FENCE_RE.match(_line)
                if _fm2:
                    _in_fence = not _in_fence
                    _heredoc_marker = None
                    continue
                if _heredoc_marker is not None:
                    if _line.strip() == _heredoc_marker:
                        _heredoc_marker = None
                    continue
                _hm2 = re.search(
                    r"(?<!<)<<-?\s*['\"]?([A-Za-z_][\w.-]*)",
                    _line)
                if _hm2 and not _heredoc_is_exec(_line):
                    _heredoc_marker = _hm2.group(1)
                if (_in_fence or _path.suffix.lower() in (
                        ".sh", ".bash", ".zsh", ".ps1", ".bat",
                        ".cmd", ".py", ".js", ".rb", ".pl",
                        ".php", ".fish", ".ksh", ".vbs", ".vbe",
                        ".applescript", ".scpt", ".wsf")) and (
                        _dangerous_hit(_line)
                        or _download_exec_hit(_line, _dl_state)) \
                        and not _ignored(_line):
                    findings.append(Finding(
                        "warning", "dangerous-command",
                        f"`{_rel}` downloads and executes "
                        "code or deletes from the filesystem "
                        "root", line=_ln, file=_rel))
    # The same dead target named three times on one line is one
    # fix, not three findings; different lines stay separate.
    _escape_errors = [f.detail for f in findings
                      if f.check == "link-escapes-skill"
                      and f.severity == "error"]
    findings = [
        f for f in findings
        if not (f.check == "link-escapes-skill"
                and f.severity == "warning"
                and "is a symlink through" in f.detail
                and any(f.detail.split("`")[1] in detail
                        for detail in _escape_errors))]
    _content_checks = {
        "referenced-file-invalid-json",
        "referenced-file-invalid-data",
        "referenced-file-encoding",
        "referenced-file-unreadable",
        "large-referenced-file",
        "excluded-referenced-file",
        "unicode-normalization"}
    seen, unique = set(), []
    for finding in findings:
        if finding.check == "auto-exec-config":
            _m = re.search(r"`([^`]+)`", finding.detail)
            key = (finding.check,
                   _m.group(1) if _m else finding.detail)
        elif finding.check in ("dangerous-command",
                             "secret-in-skill") \
                and finding.line is not None:
            key = (finding.check, finding.file, finding.line)
        elif finding.check in _content_checks:
            key = (finding.check,
                   re.sub(r"^in `[^`]+`: ", "",
                          finding.detail))
        else:
            key = (finding.severity, finding.check,
                   finding.detail, finding.line, finding.file)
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
            ".git", ".tox"}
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
                # Extensionless Python (shebang) is still
                # bundled code; checked=0 must not hide a
                # syntax error in it.
                _cand = Path(root) / f
                if Path(f).suffix or not _cand.is_file():
                    continue
                try:
                    if _cand.stat().st_size > 2_000_000:
                        continue
                    with open(_cand, "rb") as _fh:
                        _first = _fh.readline(256)
                except OSError:
                    continue
                if not re.match(
                        rb"#!.*\bpython[\d.]*\b", _first):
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
    _lint_findings = lint_skill(skill_dir)
    _lint_escapes = [f.detail for f in _lint_findings
                     if f.check == "link-escapes-skill"
                     and f.severity == "error"]
    findings = [
        f for f in findings
        if not (f.check == "link-escapes-skill"
                and any(f.detail.split(" is a symlink")[0]
                        in detail
                        for detail in _lint_escapes))]
    for finding in _lint_findings:
        if finding.severity == "error" or finding.check in (
                "empty-referenced-file", "link-to-directory"):
            finding.severity = "error"
            findings.append(finding)
    checked = 0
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
                _src = fh.read(2_000_001)
            if _too_deep_to_parse(_src):
                raise RecursionError(
                    "source nested too deep to compile-check "
                    "safely on every Python version")
            compile(_src, str(script), "exec")
            checked += 1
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
    return checked, findings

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
        # macOS system aliases (/var -> /private/var, /tmp,
        # /etc) are how every temp dir is spelled there, not
        # a user redirect; refusing them breaks init outright.
        if str(ancestor) in ("/var", "/tmp", "/etc") and \
                ancestor.resolve() == \
                Path("/private" + str(ancestor)):
            continue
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
            _effective_len(args.description) < MIN_DESC
            or _placeholder_hit(args.description)
            or re.search(r"\bYOUR_[A-Z][A-Z0-9_]*\b"
                         r"|\b(?:anything|everything|any task"
                         r"|any request)\b",
                         args.description, re.I)
            or not any(w in args.description.lower()
                       for w in TRIGGER_WORDS
                       if w.strip() not in (
                           "before", "after", "when"))):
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
    """Report-safe text: redact secrets, strip ANSI/control
    and bidi override/isolate characters (a crafted path or
    line must not inject terminal escapes or reorder the
    report), and replace lone surrogates so JSON output is
    valid UTF-8."""
    value = _redact(value)
    value = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]"
                   r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
                   r"|\x1b[@-Z\\-_]", "", str(value))
    value = "".join(
        ch for ch in value
        if ch in "\n\t" or unicodedata.category(ch) != "Cc"
        and ch not in "\u202a\u202b\u202c\u202d\u202e"
                      "\u2066\u2067\u2068\u2069\ufeff")
    return value.encode("utf-8", "replace").decode("utf-8")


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
        _label_md = re.sub(
            r"([\\`\[\]|<>])", r"\\\1",
            " ".join(label.splitlines()))
        print("# TriggerKiln — " + _label_md + "\n")
        if not findings:
            print("Clean. No errors, no warnings.")
        else:
            print(f"**{errors} error(s), {warnings} warning(s)**\n")
            print("| Severity | Line | Check | Detail |")
            print("|---|---|---|---|")
            for f in findings:
                detail = " ".join(f.detail.splitlines())
                detail = detail.replace("\\", "\\\\")
                detail = re.sub(r"([|<>\[\]])", r"\\\1",
                                detail)
                if detail.count("`") % 2:
                    _i = detail.rfind("`")
                    detail = detail[:_i] + "\\`" + \
                        detail[_i + 1:]
                print(f"| {f.severity} | {f.line or ''} | `{f.check}` "
                      f"| {detail} |")
    return 1 if errors else 0


def _io_error(fmt, label, message, checked=None):
    label = _clean_text(label)
    message = _clean_text(message)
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
        print(f"checked {checked} Python file(s) under "
              f"{_clean_text(args.path)}")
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
