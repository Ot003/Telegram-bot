import asyncio
from datetime import datetime

import httpx
import pytest

from assistant.bot import Bot
from assistant.brain import Brain
from assistant.config import Settings
from assistant.rentals import (Listing, Prefs, RentalFinder, classify, parse_craigslist_post,
                               parse_craigslist_search, parse_marketplace)
from assistant.storage import Storage

from test_assistant import FakeClient, FakeTelegram

SEARCH_PAGE = """
<ol class="cl-static-search-results">
<li class="cl-static-search-result" title="Lower 1 bedroom duplex near Humboldt">
    <a href="https://www.craigslist.org/view/d/green-bay-lower-bedroom/AAA111">
        <div class="title">Lower 1 bedroom duplex near Humboldt</div>
        <div class="details"><div class="price">$850</div><div class="location">
            Green Bay
        </div></div>
    </a>
</li>
<li class="cl-static-search-result" title="Sunny Apartments - 1BR">
    <a href="https://www.craigslist.org/view/d/green-bay-sunny/BBB222">
        <div class="title">Sunny Apartments - 1BR</div>
        <div class="details"><div class="price">$1,050</div></div>
    </a>
</li>
<li class="cl-static-search-result" title="$55,000 Mobile Home For Sale + Lot Rent">
    <a href="https://www.craigslist.org/view/d/green-bay-mobile/CCC333">
        <div class="title">$55,000 Mobile Home For Sale + Lot Rent</div>
        <div class="details"><div class="price">$700</div></div>
    </a>
</li>
</ol>"""

POST_PAGE = """
<span id="titletextonly">Lower 1 bedroom duplex near Humboldt</span>
<span class="price">$850</span><span class="housing">/ 1br - 700ft<sup>2</sup> - </span>
<div class="mapaddress">Humboldt Rd near Mount Mary Dr</div>
<time class="date timeago" datetime="2026-12-02T09:00:00-0600">
<div class="attrgroup"><span class="attr important">1BR / 1Ba</span></div>
<section id="postingbody"><div class="print-information"><p>QR Code Link to This Post</p></div>
Owner occupied duplex, lower unit, heat included. No smoking.</section>
"""

MARKETPLACE = {
    "success": True,
    "listings": [
        {"id": "111", "url": "https://www.facebook.com/marketplace/item/111/", "title": "1 Bed 1 Bath Apartment",
         "price": {"formatted_amount": "$900", "amount": 900}, "location": {"city": "Green Bay", "state": "WI"},
         "is_sold": False, "is_pending": False, "is_hidden": False},
        {"id": "222", "url": "https://www.facebook.com/marketplace/item/222/", "title": "Queen bed frame",
         "price": {"formatted_amount": "$80", "amount": 80}, "location": {"city": "Green Bay", "state": "WI"}},
        {"id": "333", "title": "Studio for rent", "price": {"amount": 700}, "location": {}, "is_sold": True},
    ],
    "has_next_page": False,
}


def handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "scrapecreators" in url:
        assert request.headers["x-api-key"] == "k"
        return httpx.Response(200, json=MARKETPLACE)
    if "/search/apa" in url:
        assert request.url.params["postal"] == "54311"
        return httpx.Response(200, text=SEARCH_PAGE)
    if "AAA111" in url:
        return httpx.Response(200, text=POST_PAGE)
    return httpx.Response(200, text="<html></html>")


@pytest.fixture
def settings(tmp_path):
    return Settings(telegram_token="x", db_path=str(tmp_path / "r.db"), default_timezone="America/Chicago",
                    allowed_user_ids={42}, scrapecreators_api_key="k", rental_alert_chat_ids=set())


def make_bot(settings):
    storage = Storage(settings.db_path)
    tg = FakeTelegram()
    brain = Brain(settings, storage, client=FakeClient([]))
    brain.rentals = RentalFinder(settings, storage, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return Bot(settings, storage=storage, telegram=tg, brain=brain), storage, tg


def test_parse_craigslist_search_and_post():
    rows = parse_craigslist_search(SEARCH_PAGE)
    assert [r.price for r in rows] == [850, 1050, 700]
    assert rows[0].id == "cl:AAA111" and rows[0].location == "Green Bay"
    parse_craigslist_post(POST_PAGE, rows[0])
    assert rows[0].beds == 1 and rows[0].posted == "2026-12-02"
    assert rows[0].location.startswith("Humboldt Rd near Mount Mary Dr")
    assert "Owner occupied" in rows[0].text and "QR Code" not in rows[0].text


def test_marketplace_parsing_skips_sold():
    rows = parse_marketplace(MARKETPLACE)
    assert [r.id for r in rows] == ["fb:111", "fb:222"]
    assert rows[0].price == 900 and rows[0].location == "Green Bay, WI"


def test_classify_tiers_floor_and_landlord():
    prefs, area = Prefs(), ["humboldt"]
    lower = classify(Listing("a", "Craigslist", "Lower 1BR duplex near Humboldt", "u", price=850), prefs, area)
    assert (lower.tier, lower.floor, lower.landlord, lower.area_match) == ("A", "lower", "private", True)
    close = classify(Listing("b", "Craigslist", "Sunny Apartments 1BR", "u", price=1050), prefs, area)
    assert (close.tier, close.landlord) == ("B", "company")
    two = classify(Listing("c", "Craigslist", "2 bed upper", "u", price=1040), prefs, area)
    assert (two.tier, two.floor) == ("B", "upper")
    assert classify(Listing("d", "Craigslist", "2 bed upper", "u", price=1080), prefs, area) is None
    assert classify(Listing("e", "Facebook", "Queen bed frame", "u", price=250), prefs, area) is None
    assert classify(Listing("f", "Craigslist", "Mobile home for sale", "u", price=700), prefs, area) is None
    # title wins over a body that mentions both floors
    mixed = Listing("g", "Craigslist", "Upper unit east side", "u", price=900, beds=1,
                    text="3 bed lower with 1 bed upper")
    assert classify(mixed, prefs, area).floor == "upper"


def test_search_ranks_and_merges_sources(settings):
    _, storage, _ = make_bot(settings)
    finder = RentalFinder(settings, storage, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    matches, notes = asyncio.run(finder.search(7))
    assert [l.id for l in matches] == ["cl:AAA111", "fb:111", "cl:BBB222"]
    assert matches[0].floor == "lower" and matches[0].landlord == "private"
    assert notes == []


def test_rentals_command_and_daily_alert_only_sends_new(settings):
    bot, storage, tg = make_bot(settings)
    asyncio.run(bot.handle_command(7, "/rentals"))
    assert "3 rentals" in tg.sent[-1][1] and "Lower 1 bedroom duplex" in tg.sent[-1][1]

    storage.set_setting(7, "rentals_alert", "on")
    storage.set_setting(7, "rentals_hour", "0")
    tg.sent.clear()
    assert asyncio.run(bot.send_due_rental_alerts()) == 0  # everything already seen: stay quiet
    assert tg.sent == []
    assert storage.get_setting(7, "rentals_last_alert") == datetime.now(bot_tz(bot, 7)).date().isoformat()

    storage.set_setting(7, "rentals_last_alert", "2000-01-01")
    storage._exec("DELETE FROM rentals_seen WHERE listing_id='fb:111'")
    assert asyncio.run(bot.send_due_rental_alerts()) == 1
    assert "1 new rental listing today" in tg.sent[-1][1] and "1 Bed 1 Bath" in tg.sent[-1][1]
    assert asyncio.run(bot.send_due_rental_alerts()) == 0  # once a day


def test_rentals_settings_commands(settings):
    bot, storage, tg = make_bot(settings)
    asyncio.run(bot.handle_command(7, "/rentals max 900"))
    assert storage.get_setting(7, "rentals_max_price") == "900"
    asyncio.run(bot.handle_command(7, "/rentals off"))
    assert 7 not in bot.rental_alert_chats()
    asyncio.run(bot.handle_command(7, "/rentals on 9"))
    assert storage.get_setting(7, "rentals_hour") == "9" and 7 in bot.rental_alert_chats()


def test_env_alert_chats_respect_off(settings):
    from dataclasses import replace
    bot, storage, _ = make_bot(replace(settings, rental_alert_chat_ids={42}))
    assert bot.rental_alert_chats() == {42}
    storage.set_setting(42, "rentals_alert", "off")
    assert bot.rental_alert_chats() == set()


def bot_tz(bot, chat_id):
    from assistant.tools import user_tz
    return user_tz(bot.storage, chat_id, bot.settings.default_timezone)
