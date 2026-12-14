"""Quoted replies: how they are written into outgoing HTML, and how they are folded away when a message is shown."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

QUOTE_START = re.compile(r"(?m)^(?:On .{1,200} wrote:|-{5,} Forwarded message -{5,})[ \t]*$")
_REPLY_START = re.compile(r"(?m)^On .{1,200} wrote:[ \t]*\r?\n(?=>)")
_PRE = "white-space:pre-wrap"
_BAR = "margin:4px 0 0;padding:0 0 0 12px;border-left:2px solid #ccc"
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


def split_reply(text: str) -> tuple[str, str]:
    """(what the person wrote, the quoted reply below it). No split if there is nothing above the quote."""
    m = _REPLY_START.search(text or "")
    if not m or not text[: m.start()].strip():
        return text, ""
    return text[: m.start()].rstrip(), text[m.start() :]


def _levels(lines: list[str]) -> str:
    """Turn '>' prefixed lines into nested blockquotes."""
    out, plain, deeper = [], [], []

    def flush() -> None:
        if plain:
            out.append(f'<div style="{_PRE}">{html.escape(chr(10).join(plain))}</div>')
            plain.clear()
        if deeper:
            out.append(f'<blockquote style="{_BAR}">{_levels(deeper)}</blockquote>')
            deeper.clear()

    for line in lines:
        if line.startswith(">"):
            if plain:
                flush()
            deeper.append(line[2:] if line.startswith("> ") else line[1:])
        else:
            if deeper:
                flush()
            plain.append(line)
    flush()
    return "".join(out)


def quote_html(quoted: str) -> str:
    """HTML for a quoted reply or forward. Replies use Gmail's class, so other mail apps fold them too."""
    lines = quoted.replace("\r\n", "\n").strip("\n").split("\n")
    if lines[0].startswith("-----"):
        return f'<div class="ark-forward" style="{_PRE}">{html.escape(chr(10).join(lines))}</div>'
    return f'<div class="gmail_quote ark-quote"><div>{html.escape(lines[0])}</div>{_levels(lines[1:])}</div>'


# Replies sent by Ark Mail up to 1.1.1 put the quote inside a plain pre-wrap <div>.
_OLD_WHOLE = re.compile(r'\A<div style="white-space:pre-wrap;font-family:Arial[^"]*">([^<]*)</div>\Z')
_OLD_AFTER_SIG = re.compile(r'<div style="white-space:pre-wrap;margin:0 0 16px">(On [^<\n]{1,200} wrote:\r?\n&gt;[^<]*)</div>')


def upgrade_old(raw: str) -> str:
    m = _OLD_WHOLE.match((raw or "").strip())
    if m:
        mine, quoted = split_reply(html.unescape(m.group(1)).replace("\r\n", "\n"))
        if not quoted:
            return raw
        return (
            f'<div style="{_PRE};font-family:Arial,sans-serif;font-size:14px">{html.escape(mine)}</div><br>{quote_html(quoted)}'
        )
    return _OLD_AFTER_SIG.sub(lambda q: quote_html(html.unescape(q.group(1))), raw or "")


class _Fold(HTMLParser):
    """Wraps each outermost reply quote in a closed <details>, so it shows as a "•••" button (no script needed)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self._tag = ""
        self._depth = 0
        self._seen = False  # something visible came before: a message that is only a quote stays open

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if self._tag:
            self._depth += tag == self._tag
        elif self._seen and ("gmail_quote" in a.get("class", "").split() or (tag == "blockquote" and a.get("type") == "cite")):
            self._tag, self._depth = tag, 1
            self.out.append('<details class="ark-fold"><summary title="Show quoted text">•••</summary>')
        self._seen = self._seen or tag == "img"
        self.out.append(self.get_starttag_text() or "")

    def handle_startendtag(self, tag, attrs):
        self.out.append(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        if tag not in _VOID:
            self.out.append(f"</{tag}>")
        if tag == self._tag:
            self._depth -= 1
            if not self._depth:
                self._tag = ""
                self.out.append("</details>")

    def handle_data(self, data):
        self._seen = self._seen or bool(data.strip())
        self.out.append(data)

    def handle_entityref(self, name):
        self._seen = self._seen or name != "nbsp"
        self.out.append(f"&{name};")

    def handle_charref(self, name):
        self.out.append(f"&#{name};")


def fold_quotes(safe_html: str) -> str:
    """Run on already sanitised HTML only."""
    parser = _Fold()
    parser.feed(safe_html)
    parser.close()
    return "".join(parser.out) + ("</details>" if parser._tag else "")
