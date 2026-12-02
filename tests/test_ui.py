import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon.extensions.html import parse as telegram_parse
from telethon.tl.types import (
    MessageEntityBlockquote, MessageEntityBold, MessageEntityCode, MessageEntityItalic, MessageEntityPre,
)

from gramharbor import admin, progress
from gramharbor.branding import Branding
from gramharbor.config import Config
from gramharbor.core import App
from gramharbor.db import Database
from gramharbor.ui import (
    CAPTION_LIMIT, GENERATED, TEXT_LIMIT, Presentation, code, fits, lines, paragraphs, pre, quote,
    units, wire,
)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.sqlite")
    yield database
    database.connection.close()


def event():
    return SimpleNamespace(id=17, chat_id=1, reply=AsyncMock())


def response(event):
    markup = event.reply.await_args.args[0]
    assert event.reply.await_args.kwargs["parse_mode"] == "html"
    return telegram_parse(markup)


def test_html_entities_escape_brands_filenames_and_untrusted_text():
    ui = Presentation(name="Harbor <b> & 🛟", tagline="Personal <assistant>", prefix="!")
    body = paragraphs(ui.header(tagline=True), ui.command("dl", "<url>&"),
                      quote("</blockquote><i>untrusted</i>"), pre("A | B\n1 | 2"))
    markup, mode = wire(body)
    accepted, entities = telegram_parse(markup)
    assert mode == "html" and accepted == GENERATED + body.plain
    assert "&lt;b&gt; &amp;" in markup and "&lt;/blockquote&gt;" in markup
    assert [type(entity) for entity in entities] == [
        MessageEntityBold, MessageEntityItalic, MessageEntityCode, MessageEntityBlockquote,
        MessageEntityPre,
    ]
    assert all(e.offset > 0 and e.offset + e.length <= units(accepted) for e in entities)
    assert "<code>!dl &lt;url&gt;&amp;</code>" in markup


def test_utf16_text_and_caption_budgets_preserve_entities_and_exact_pages():
    body = lines(code("🧩<&" * 2200), quote("A & B"))
    assert not fits(body, CAPTION_LIMIT)
    for budget in (CAPTION_LIMIT, TEXT_LIMIT):
        markup, _ = wire(body, budget)
        accepted, entities = telegram_parse(markup)
        assert units(accepted) <= budget and accepted.endswith("…")
        assert markup.endswith("</code>")
        assert all(e.offset + e.length <= units(accepted) for e in entities)
    pages = body.pages()
    assert len(pages) == 3 and "".join(page.plain for page in pages) == body.plain
    assert all(fits(page, TEXT_LIMIT) for page in pages)
    assert all(telegram_parse(wire(page)[0])[0].startswith(GENERATED) for page in pages)
    border = code("a" * (CAPTION_LIMIT - 1))
    assert fits(border, CAPTION_LIMIT) and units(telegram_parse(wire(border, CAPTION_LIMIT)[0])[0]) == CAPTION_LIMIT


@pytest.mark.asyncio
async def test_plain_replies_stay_plain_and_generated_html_does_not_route(db):
    app = App(Config({}), db, None, 1)
    ping = AsyncMock()
    app.registry.add("ping", "core", "", "", ping)
    item = event()
    await app.reply(item, "<b>.ping</b>")
    assert item.reply.await_args.args == (GENERATED + "<b>.ping</b>",)
    assert item.reply.await_args.kwargs["parse_mode"] is None
    await app.reply(item, code(".ping"))
    accepted, _ = response(item)
    await app.route(SimpleNamespace(raw_text=accepted))
    ping.assert_not_called()


@pytest.mark.asyncio
async def test_theme_is_persistent_and_help_filters_by_current_registry(db, tmp_path):
    client = SimpleNamespace(is_connected=lambda: True)
    app = App(Config({"STATE_DIR": str(tmp_path)}), db, client, 1)
    app.branding = Branding(app)
    admin.install(app)
    assert app.ui.theme == "modern"
    item = event()
    theme = app.registry.commands["theme"].handler
    await theme(item, "terminal")
    assert "terminal is active" in response(item)[0]
    fresh = Database(tmp_path / "test.sqlite")
    try:
        assert App(app.config, fresh, client, 1).ui.theme == "terminal"
    finally:
        fresh.connection.close()
    await theme(item, "minimal")
    assert app.ui.theme == "minimal"
    assert "✦" not in response(item)[0]
    with pytest.raises(admin.UserError):
        await theme(item, "invented")
    assert app.ui.theme == "minimal"
    app.db.set("brand.name", "A < B")
    app.db.set("brand.tagline", "Cloud & media")
    app.registry.add("mirror", "drive", "LINK", "...", AsyncMock(), available=lambda: False)
    app.registry.add("dl", "downloads", "URL", "Download & send", AsyncMock(), aliases=("leech",))
    app.registry.add("downloads", "downloads", "", "Read engine status", AsyncMock())
    help_command = app.registry.commands["help"].handler
    await help_command(item, "")
    text, _ = response(item)
    assert "A < B" in text and ".help downloads" in text and "Google Drive" not in text
    await help_command(item, "downloads")
    assert ".dl  Download & send" in response(item)[0]
    await help_command(item, ".downloads")
    assert "Read engine status" in response(item)[0]
    with pytest.raises(admin.UserError):
        await help_command(item, "mirror")
    await app.registry.commands["start"].handler(item, "")
    text, _ = response(item)
    assert "Cloud & media" in text and "1 service online" in text
    assert ".dl" in text and ".mirror" not in text


@pytest.mark.asyncio
async def test_cover_uses_formatted_caption_and_falls_back_by_visible_length(db, tmp_path, monkeypatch):
    file = tmp_path / "cover.jpg"
    file.touch()
    client = SimpleNamespace(send_file=AsyncMock())
    app = App(Config({"STATE_DIR": str(tmp_path)}), db, client, 1)
    branding = Branding(app)
    monkeypatch.setattr(branding, "read", lambda _: b"fixture")
    item = event()
    view = paragraphs(app.ui.header(tagline=True), code("<&" * 230))
    await branding.present(item, "branding", view)
    call = client.send_file.await_args.kwargs
    assert call["parse_mode"] == "html" and telegram_parse(call["caption"])[0] == GENERATED + view.plain
    item.reply.assert_not_awaited()
    await branding.present(item, "help", code("🧩" * 600))
    caption = client.send_file.await_args.kwargs["caption"]
    assert units(telegram_parse(caption)[0]) <= CAPTION_LIMIT and "GramHarbor" in caption
    assert response(item)[0] == GENERATED + "🧩" * 600
    file.unlink()
    await branding.present(item, "start", app.ui.header("Welcome"))
    assert "Welcome" in response(item)[0] and client.send_file.await_count == 2


@pytest.mark.asyncio
async def test_progress_reuses_one_message_and_distinguishes_unknown_and_failed(db, tmp_path, monkeypatch):
    client = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(id=42)),
                             edit_message=AsyncMock())
    app = App(Config({"STATE_DIR": str(tmp_path)}), db, client, 1)
    for control in ("pause", "resume", "cancel", "retry"):
        app.registry.add(control, "downloads", "", "", AsyncMock())
    task = db.create("download", engine="qbit", source="https://example.com/sample%3C%26.zip",
                     metrics={"current": 30, "total": 0, "state": "metaDL"})
    key = task["id"]
    db.update(key, "downloading")
    view = progress.render(app, db.task(key))
    assert "Fetching torrent metadata" in view.plain and "Total size unknown" in view.plain
    assert "%" not in view.plain and "sample<&.zip" in view.plain

    async def stop(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(progress.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await progress.monitor(app)
    first = client.send_message.await_args
    assert first.kwargs["parse_mode"] == "html" and first.args[1].startswith(GENERATED)
    db.update(key, "failed", error="Engine refused <part>", reported=0)
    with pytest.raises(asyncio.CancelledError):
        await progress.monitor(app)
    final = client.edit_message.await_args
    accepted, entities = telegram_parse(final.args[2])
    assert final.args[:2] == ("me", 42) and final.kwargs["parse_mode"] == "html"
    assert "Task failed" in accepted and "<part>" in accepted and f".retry {key}" in accepted
    assert "Any local files left in place" in accepted
    assert any(isinstance(entity, MessageEntityBlockquote) for entity in entities)
    assert client.send_message.await_count == 1 and db.task(key)["data"]["progress_done"]
