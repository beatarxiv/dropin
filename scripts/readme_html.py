"""Turn a target's README into HTML that is safe to publish.

This covers the Markdown that the READMEs use: headings, paragraphs, lists, tables, block quotes,
fenced code, code spans, links, bold and italics. Everything else, HTML included, is shown as the
text it is. Links go through a function that the caller supplies, and a link it refuses becomes
plain text.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass

LinkResolver = Callable[[str], str | None]

_HEADING_RE = re.compile(r"(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*")
_FENCE_RE = re.compile(r"(`{3,}|~{3,})[^`]*")
_ITEM_RE = re.compile(r"( {0,3})([-*+]|\d{1,9}[.)])( +)(?=\S)")
_TABLE_RULE_RE = re.compile(r"\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*")
_CELL_BREAK_RE = re.compile(r"(?<!\\)\|")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
_INLINE_RE = re.compile(
    r"""
    (?P<ticks>(?<!`)`+(?!`))(?P<code>.+?)(?<!`)(?P=ticks)(?!`)
    | \\(?P<escaped>[!-/:-@\[-`{-~])
    | !?\[(?P<label>(?:[^\[\]`]|`[^`]*`)*)\]\((?P<url>[^()\s]+)\)
    | <(?P<auto>https?://[^\s<>]+)>
    | \*\*(?P<bold>\S(?:.*?\S)?)\*\*
    | (?<![\w*])\*(?P<italic>[^*\s](?:[^*]*[^*\s])?)\*(?![\w*])
    """,
    re.VERBOSE | re.DOTALL,
)


@dataclass(frozen=True)
class Readme:
    """A README split into the paragraph under its title and everything after that."""

    lead: str
    rest: str

    @classmethod
    def split(cls, text: str) -> Readme:
        lines = text.splitlines()
        while lines and (not lines[0].strip() or re.match(r"#[ \t]", lines[0])):
            lines.pop(0)
        end = 0
        while end < len(lines) and lines[end].strip() and not _HEADING_RE.fullmatch(lines[end]):
            end += 1
        return cls(" ".join(line.strip() for line in lines[:end]), "\n".join(lines[end:]))

    @property
    def first_sentence(self) -> str:
        return _SENTENCE_END_RE.split(self.lead, maxsplit=1)[0]


def render_inline(text: str, resolve: LinkResolver) -> str:
    """Render one paragraph's worth of text."""
    out, position = [], 0
    for match in _INLINE_RE.finditer(text):
        out.append(html.escape(text[position : match.start()]))
        position = match.end()
        if match["code"] is not None:
            code = match["code"]
            if code.strip() and code.startswith(" ") and code.endswith(" "):
                code = code[1:-1]
            out.append(f"<code>{html.escape(code)}</code>")
        elif match["escaped"] is not None:
            out.append(html.escape(match["escaped"]))
        elif match["label"] is not None:
            out.append(_link(match["url"], render_inline(match["label"], resolve), resolve))
        elif match["auto"] is not None:
            out.append(_link(match["auto"], html.escape(match["auto"]), resolve))
        elif match["bold"] is not None:
            out.append(f"<strong>{render_inline(match['bold'], resolve)}</strong>")
        else:
            out.append(f"<em>{render_inline(match['italic'], resolve)}</em>")
    out.append(html.escape(text[position:]))
    return "".join(out)


def plain_text(text: str) -> str:
    """Return the words of one paragraph without any markup."""
    return html.unescape(re.sub(r"<[^>]*>", "", render_inline(text, lambda _: None)))


def _link(url: str, label: str, resolve: LinkResolver) -> str:
    target = resolve(url)
    return f'<a href="{html.escape(target)}">{label}</a>' if target else label


def _cells(line: str) -> list[str]:
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") and not line.endswith("\\|") else line
    return [cell.strip().replace("\\|", "|") for cell in _CELL_BREAK_RE.split(line)]


def _table(rows: list[str], resolve: LinkResolver) -> str:
    head, rule, *body = rows
    styles = [' class="num"' if cell.endswith(":") else "" for cell in _cells(rule)]

    def row(line: str, tag: str) -> str:
        values = [render_inline(cell, resolve) for cell in _cells(line)]
        values += [""] * (len(styles) - len(values))
        cells = [f"<{tag}{style}>{value}</{tag}>" for style, value in zip(styles, values)]
        return f"<tr>{''.join(cells)}</tr>"

    body_html = "".join(row(line, "td") for line in body)
    return (
        f'<div class="table-wrap" tabindex="0"><table><thead>{row(head, "th")}</thead>'
        f"<tbody>{body_html}</tbody></table></div>"
    )


def render_blocks(text: str, resolve: LinkResolver, *, heading_shift: int = 0) -> str:
    """Render a document. `heading_shift` moves its headings under those of the page around it."""
    lines = text.expandtabs(4).splitlines()
    out: list[str] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            out.append(f"<p>{render_inline(' '.join(paragraph), resolve)}</p>")
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            flush()
            index += 1
        elif heading := _HEADING_RE.fullmatch(line):
            flush()
            level = min(len(heading[1]) + heading_shift, 6)
            out.append(f"<h{level}>{render_inline(heading[2], resolve)}</h{level}>")
            index += 1
        elif fence := _FENCE_RE.fullmatch(line.strip()):
            flush()
            end = index + 1
            while end < len(lines) and not lines[end].strip().startswith(fence[1]):
                end += 1
            code = html.escape("\n".join(lines[index + 1 : end]))
            out.append(f'<pre tabindex="0"><code>{code}</code></pre>')
            index = end + 1
        elif "|" in line and index + 1 < len(lines) and _is_table_rule(line, lines[index + 1]):
            flush()
            end = index + 2
            while end < len(lines) and "|" in lines[end]:
                end += 1
            out.append(_table(lines[index:end], resolve))
            index = end
        elif line.startswith(">"):
            flush()
            end = index
            while end < len(lines) and lines[end].startswith(">"):
                end += 1
            quoted = "\n".join(re.sub(r"^> ?", "", item) for item in lines[index:end])
            out.append(f"<blockquote>{render_blocks(quoted, resolve, heading_shift=heading_shift)}</blockquote>")
            index = end
        elif (item := _ITEM_RE.match(line)) and not (paragraph and item[2][0] in "023456789"):
            # A line of a paragraph can begin with a year or a version number.
            flush()
            rendered, index = _list(lines, index, item[2], resolve)
            out.append(rendered)
        else:
            paragraph.append(line.strip())
            index += 1
    flush()
    return "\n".join(out)


def _is_table_rule(head: str, rule: str) -> bool:
    return bool(_TABLE_RULE_RE.fullmatch(rule)) and len(_cells(head)) == len(_cells(rule))


def _list(lines: list[str], index: int, marker: str, resolve: LinkResolver) -> tuple[str, int]:
    """Render the list that starts at `index`, and return the line after it."""
    ordered = marker[0].isdigit()
    items: list[list[str]] = []
    indent = 0
    while index < len(lines):
        line = lines[index]
        match = _ITEM_RE.match(line)
        depth = len(line) - len(line.lstrip())
        if match and (not items or depth < indent):
            if match[2][0].isdigit() is not ordered:
                break
            indent = match.end()
            items.append([line[indent:]])
        elif line.strip() and depth >= indent:
            items[-1].append(line[indent:])
        elif not line.strip():
            following = next((later for later in lines[index + 1 :] if later.strip()), "")
            if not following or (len(following) - len(following.lstrip()) < indent and not _ITEM_RE.match(following)):
                break
            items[-1].append("")
        elif items[-1][-1].strip() and not _HEADING_RE.fullmatch(line):
            items[-1].append(line.strip())
        else:
            break
        index += 1
    body = []
    for item in items:
        content = render_blocks("\n".join(item), resolve)
        simple = re.fullmatch(r"<p>((?:(?!</?p>).)*)</p>(.*)", content, re.DOTALL)
        body.append(f"<li>{simple[1] + simple[2] if simple else content}</li>")
    tag = "ol" if ordered else "ul"
    return f"<{tag}>{''.join(body)}</{tag}>", index
