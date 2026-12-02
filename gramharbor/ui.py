"""Telegram-native layout primitives. Plain strings enter each span as data."""

from dataclasses import dataclass
from html import escape

from telethon.helpers import add_surrogate, del_surrogate

GENERATED = "\u2060"
TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024
THEMES = {
    "modern": "Clear headings and restrained symbols",
    "minimal": "Understated typography and spacing",
    "terminal": "Monospace headings and compact status labels",
}

STATES = {
    "success": ("✓", "ok"),
    "warning": ("△", "warn"),
    "error": ("×", "error"),
    "queued": ("◷", "queued"),
    "paused": ("Ⅱ", "paused"),
    "cancelled": ("⊘", "cancelled"),
    "active": ("●", "active"),
    "idle": ("○", "idle"),
}

TAGS = {"b", "i", "code", "pre", "blockquote", "u", "s"}


def units(text):
    return len(add_surrogate(text))


def shorten(text, limit):
    raw = add_surrogate(text)
    if len(raw) <= limit:
        return text
    if limit <= 0:
        return ""
    # Drop a high surrogate if the cut divided a supplementary character.
    piece = raw[:limit - 1]
    if piece and 0xD800 <= ord(piece[-1]) <= 0xDBFF:
        piece = piece[:-1]
    return del_surrogate(piece) + "…"


@dataclass(frozen=True)
class Message:
    spans: tuple[tuple[str, str], ...] = ()

    @property
    def plain(self):
        return "".join(text for _, text in self.spans)

    def html(self, limit=TEXT_LIMIT - 1):
        output = []
        for tag, value in self.spans:
            if limit <= 0:
                break
            text = escape(shorten(value, limit), quote=False)
            output.append(f"<{tag}>{text}</{tag}>" if tag and text else text)
            limit -= units(value)
        return "".join(output)

    def pages(self):
        """Split an exact listing into complete messages without eliding text."""
        pages, page = [], []
        capacity = TEXT_LIMIT - units(GENERATED)
        remaining = capacity
        for tag, text in self.spans:
            value = add_surrogate(text)
            if remaining < len(value) <= capacity and page:
                pages.append(Message(tuple(page)))
                page, remaining = [], capacity
            while len(value) > remaining:
                cut = remaining
                if cut and 0xD800 <= ord(value[cut - 1]) <= 0xDBFF:
                    cut -= 1
                if cut:
                    page.append((tag, del_surrogate(value[:cut])))
                pages.append(Message(tuple(page)))
                page, remaining, value = [], capacity, value[cut:]
            if value:
                page.append((tag, del_surrogate(value)))
                remaining -= len(value)
        if page:
            pages.append(Message(tuple(page)))
        return pages


def span(value, tag=""):
    if tag and tag not in TAGS:
        raise ValueError("Unsupported Telegram HTML tag.")
    # Some filesystems can surface path names with undecodable bytes.
    text = str(value).encode("utf-8", errors="replace").decode("utf-8")
    return Message(((tag, text),))


def join(*parts, sep=""):
    spans = []
    for part in parts:
        if part is None:
            continue
        item = part if isinstance(part, Message) else span(part)
        if not item.plain:
            continue
        if spans and sep:
            spans.extend(span(sep).spans)
        spans.extend(item.spans)
    return Message(tuple(spans))


def wire(content, limit=TEXT_LIMIT):
    """Return transport text and parse mode; only typed Messages opt in to HTML."""
    budget = limit - units(GENERATED)
    if isinstance(content, Message):
        return GENERATED + content.html(budget), "html"
    safe = span(content).plain
    return GENERATED + shorten(safe, budget), None


def fits(content, limit):
    text = content.plain if isinstance(content, Message) else span(content).plain
    return units(text) + units(GENERATED) <= limit


def code(value):
    return span(value, "code")


def pre(value):
    return span(value, "pre")


def quote(value):
    return span(value, "blockquote")


def italic(value):
    return span(value, "i")


def bold(value):
    return span(value, "b")


def lines(*contents):
    return join(*contents, sep="\n")


def paragraphs(*contents):
    return join(*contents, sep="\n\n")


class Presentation:
    def __init__(self, theme="modern", name="GramHarbor", tagline="", prefix="."):
        self.theme = theme if theme in THEMES else "modern"
        self.name, self.tagline, self.prefix = name, tagline, prefix

    def heading(self, title):
        return code(title) if self.theme == "terminal" else bold(title)

    def header(self, subtitle="", *, tagline=False):
        title = f"✦ {self.name}" if self.theme == "modern" else self.name
        # Keep branded headings bold across themes.
        return lines(bold(title), italic(self.tagline) if tagline and self.tagline else None,
                     self.heading(subtitle) if subtitle else None)

    def section(self, title, content, description=""):
        return lines(self.heading(title), italic(description) if description else None, content)

    def separator(self):
        return span({"modern": "──────────", "terminal": "----------", "minimal": ""}[self.theme])

    def row(self, label, value, *, mono=False):
        name = code(label) if self.theme == "terminal" else bold(label)
        rendered = value if isinstance(value, Message) else (code(value) if mono else span(value))
        return join(name, "  ", rendered)

    def status(self, kind, label):
        symbol, terminal = STATES[kind]
        if self.theme == "terminal":
            return join(code(f"[{terminal}]"), " ", span(label))
        return bold(f"{symbol} {label}" if self.theme == "modern" else label)

    def command(self, name, args=""):
        return code(self.prefix + name + (" " + args if args else ""))

    def command_row(self, name, description, args=""):
        return join(self.command(name, args), "  ", span(description))

    def bar(self, fraction, *, indeterminate="Progress unavailable"):
        if fraction is None:
            return italic(indeterminate)
        ratio = min(1.0, max(0.0, fraction))
        # Filled cells represent complete tenths; the label retains precise progress.
        count = 10 if ratio == 1 else int(ratio * 10)
        full, empty = ("#", "-") if self.theme == "terminal" else ("▰", "▱")
        return join(code(full * count + empty * (10 - count)), "  ", bold(f"{ratio:.1%}"))

    def notice(self, kind, title, detail="", *, reference=None):
        actions = reference if isinstance(reference, Message) else None
        content = detail if isinstance(detail, Message) else span(detail)
        return paragraphs(lines(self.status(kind, title), content), actions)

    def queued(self, task_ids, label="Task queued"):
        ids = tuple(task_ids)
        controls = self.command("status", ids[0]) if len(ids) == 1 else self.command("status")
        return self.notice("queued", label, join(*(code(key) for key in ids), sep="  "),
                           reference=controls)

    def pagination(self, command, page, previous="", next_page=""):
        return lines(italic(f"Page {page}"), join(
            self.command(command, previous) if previous else None,
            self.command(command, next_page) if next_page else None, sep="  ",
        ))

    def footer(self, version):
        return lines(self.separator(), italic(f"Powered by GramHarbor · v{version}"))
