import asyncio
import io
import json

import pytest
from pypdf import PdfReader

from assistant.bot import Bot
from assistant.brain import Brain
from assistant.config import Settings
from assistant.forms import DOCX_MIME, FormDesk, FormError, inspect_pdf, mask
from assistant.storage import Storage
from tests.test_assistant import FakeClient, FakeTelegram, make_response


def fillable_pdf() -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.drawString(72, 720, "Full name:")
    c.acroForm.textfield(name="full_name", tooltip="Full legal name", x=150, y=710, width=250, height=20)
    c.drawString(72, 680, "Date of birth:")
    c.acroForm.textfield(name="dob", x=150, y=670, width=120, height=20)
    c.drawString(72, 640, "US citizen")
    c.acroForm.checkbox(name="citizen", x=150, y=635, size=14)
    c.save()
    return buf.getvalue()


def flat_pdf() -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.drawString(72, 720, "Name:")
    c.line(120, 718, 400, 718)
    c.drawString(72, 690, "Phone:")
    c.line(120, 688, 400, 688)
    c.save()
    return buf.getvalue()


def word_form() -> bytes:
    import docx

    d = docx.Document()
    d.add_paragraph("Tenant name: ______________")
    d.add_paragraph("☐ I have pets")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "Employer"
    t.cell(1, 0).text = "Monthly income"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


@pytest.fixture
def settings(tmp_path):
    return Settings(telegram_token="x", db_path=str(tmp_path / "t.db"), default_timezone="UTC",
                    allowed_user_ids={42}, forms_dir=str(tmp_path / "forms"))


@pytest.fixture
def desk(settings):
    return FormDesk(Storage(settings.db_path), settings.forms_dir)


def test_fillable_pdf_inspect_prepare_and_fill(desk):
    d = desk.save_upload(1, "application.pdf", "application/pdf", fillable_pdf())
    info = desk.inspect(1, d["id"])
    names = {f["name"]: f for f in info["fillable_fields"]}
    assert names["full_name"]["label"] == "Full legal name"
    assert names["citizen"]["type"] == "checkbox"
    assert any("Date of birth" in l["text"] for l in info["text_lines"])

    with pytest.raises(FormError, match="No such fields"):
        desk.prepare(1, {"document_id": d["id"], "fields": [{"name": "fullname", "value": "x"}]})

    msg = desk.prepare(1, {"document_id": d["id"], "fields": [
        {"name": "full_name", "value": "Jordan Lee"}, {"name": "dob", "value": "01/02/1990"},
        {"name": "citizen", "value": "yes"}], "still_needed": ["signature"]})
    assert "Approve" in msg
    [out] = desk.outbox[1]
    assert "Jordan Lee" in out.text and "signature" in out.text

    path, info = desk.execute(1, out.fill_id)
    values = {k: v.get("/V") for k, v in PdfReader(str(path)).get_fields().items()}
    assert values["full_name"] == "Jordan Lee"
    assert values["dob"] == "01/02/1990"
    assert values["citizen"] != "/Off"
    with pytest.raises(FormError, match="already done"):
        desk.execute(1, out.fill_id)
    assert desk.storage.get_document(1, info["document_id"])["name"].endswith("filled.pdf")


def test_flat_pdf_stamps_text_where_asked(desk):
    d = desk.save_upload(1, "flat.pdf", "application/pdf", flat_pdf())
    info = desk.inspect(1, d["id"])
    assert info["fillable_fields"] == []
    assert any(b["kind"] == "line" for b in info["blanks"])
    name_line = next(l for l in info["text_lines"] if l["text"] == "Name:")
    desk.prepare(1, {"document_id": d["id"], "placements": [
        {"page": 1, "x": name_line["x1"] + 8, "y": name_line["bottom"], "text": "Jordan Lee"}]})
    path, _ = desk.execute(1, desk.outbox[1][0].fill_id)
    text = PdfReader(str(path)).pages[0].extract_text()
    assert "Jordan Lee" in text

    with pytest.raises(FormError, match="Page 3"):
        desk.prepare(1, {"document_id": d["id"], "placements": [{"page": 3, "x": 1, "y": 1, "text": "x"}]})


def test_photo_of_form_becomes_pdf(desk):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (850, 1100), "white").save(buf, "JPEG")
    d = desk.save_upload(1, "photo.jpg", "image/jpeg", buf.getvalue())
    assert d["kind"] == "pdf"
    assert "scan" in desk.inspect(1, d["id"])["how_to_fill"]


def test_word_form(desk):
    d = desk.save_upload(1, "lease.docx", DOCX_MIME, word_form())
    info = desk.inspect(1, d["id"])
    assert any(p.get("blank") for p in info["paragraphs"])
    with pytest.raises(FormError, match="not found"):
        desk.prepare(1, {"document_id": d["id"], "replacements": [{"find": "Landlord", "replace": "x"}]})
    desk.prepare(1, {"document_id": d["id"],
                     "replacements": [{"find": "______________", "replace": "Jordan Lee"},
                                      {"find": "☐ I have pets", "replace": "☒ I have pets"}],
                     "cells": [{"table": 0, "row": 0, "col": 1, "text": "Acme Co"}]})
    path, _ = desk.execute(1, desk.outbox[1][0].fill_id)
    import docx

    out = docx.Document(str(path))
    assert out.paragraphs[0].text == "Tenant name: Jordan Lee"
    assert out.paragraphs[1].text.startswith("☒")
    assert out.tables[0].cell(0, 1).text == "Acme Co"


def test_new_proposal_replaces_old(desk):
    d = desk.save_upload(1, "a.pdf", "application/pdf", fillable_pdf())
    desk.prepare(1, {"document_id": d["id"], "fields": [{"name": "dob", "value": "1"}]})
    desk.prepare(1, {"document_id": d["id"], "fields": [{"name": "dob", "value": "2"}]})
    first, second = desk.outbox[1]
    assert desk.storage.get_fill(1, first.fill_id)["status"] == "replaced"
    assert desk.storage.latest_pending_fill(1)["id"] == second.fill_id


def test_download_refuses_private_hosts(desk):
    with pytest.raises(FormError, match="public"):
        asyncio.run(desk.download(1, "http://127.0.0.1/form.pdf"))
    with pytest.raises(FormError):
        asyncio.run(desk.download(1, "file:///etc/passwd"))


def test_mask():
    assert mask("123-45-6789") == "•••••••6789"


class FakeTG(FakeTelegram):
    def __init__(self):
        super().__init__()
        self.buttons = []
        self.docs = []

    async def send_text(self, chat_id, text, reply_to=None, buttons=None):
        self.sent.append((chat_id, text))
        self.buttons.append(buttons)

    async def send_document(self, chat_id, path, filename, caption=""):
        self.docs.append((chat_id, path, filename))

    async def answer_callback(self, callback_id, text=""):
        pass

    async def clear_buttons(self, chat_id, message_id):
        pass

    async def download_file(self, file_id):
        return fillable_pdf()


def test_end_to_end_upload_approve_and_send(settings):
    """User sends a PDF, the assistant proposes a fill, the user taps Approve, the file comes back."""
    storage = Storage(settings.db_path)
    storage.set_profile(42, "full_name", "Jordan Lee")
    client = FakeClient([
        make_response([{"function_call": {"name": "inspect_form", "args": {"document_id": 1}}}]),
        make_response([{"function_call": {"name": "prepare_fill", "args": {
            "document_id": 1, "fields": [{"name": "full_name", "value": "Jordan Lee"}]}}}]),
        make_response([{"text": "Here's what I'll put in. Tap Approve if it looks right."}]),
    ])
    tg = FakeTG()
    bot = Bot(settings, storage=storage, telegram=tg, brain=Brain(settings, storage, client=client))
    asyncio.run(bot.handle_update({"update_id": 1, "message": {
        "message_id": 5, "chat": {"id": 42}, "from": {"id": 42, "first_name": "J"}, "caption": "fill this out",
        "document": {"file_id": "f", "file_name": "app.pdf", "mime_type": "application/pdf", "file_size": 999}}}))

    first_turn = json.dumps(client.aio.models.calls[0]["contents"], default=str)
    assert "document #1" in first_turn
    assert "Tap Approve" in tg.sent[0][1]
    assert "Jordan Lee" in tg.sent[1][1]
    [[approve, cancel]] = tg.buttons[1]
    assert approve[1].startswith("fill:ok:")
    assert not tg.docs  # nothing written before approval

    # someone else's tap is ignored
    asyncio.run(bot.handle_update({"update_id": 2, "callback_query": {
        "id": "x", "from": {"id": 7}, "data": approve[1], "message": {"message_id": 9, "chat": {"id": 42}}}}))
    assert not tg.docs

    asyncio.run(bot.handle_update({"update_id": 3, "callback_query": {
        "id": "y", "from": {"id": 42}, "data": approve[1], "message": {"message_id": 9, "chat": {"id": 42}}}}))
    [(chat, path, filename)] = tg.docs
    assert chat == 42 and filename.endswith(".pdf")
    assert PdfReader(path).get_fields()["full_name"]["/V"] == "Jordan Lee"
    assert "approved" in storage.pop_events(42)[0]


def test_profile_and_forms_commands(settings):
    storage = Storage(settings.db_path)
    tg = FakeTG()
    bot = Bot(settings, storage=storage, telegram=tg, brain=Brain(settings, storage, client=FakeClient([])))
    storage.set_profile(3, "ssn", "123456789")
    storage.set_profile(3, "full_name", "Jordan Lee")
    asyncio.run(bot.handle_command(3, "/profile"))
    assert "Jordan Lee" in tg.sent[-1][1] and "123456789" not in tg.sent[-1][1]
    asyncio.run(bot.handle_command(3, "/profile forget ssn"))
    assert "ssn" not in storage.get_profile(3)
    asyncio.run(bot.handle_command(3, "/forms"))
    assert "No forms yet" in tg.sent[-1][1]
    asyncio.run(bot.handle_command(3, "/cancel"))
    assert "no form waiting" in tg.sent[-1][1]
