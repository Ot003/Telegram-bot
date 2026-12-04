"""Rental listing search: Craigslist plus Facebook Marketplace (through ScrapeCreators).

Finds cheap studios and 1-bedrooms near a home area, ranks lower units and private
landlords first, and remembers what each chat has already been shown so daily alerts
only mention new listings.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from .config import Settings
from .storage import Storage

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
SCRAPECREATORS_SEARCH = "https://api.scrapecreators.com/v1/facebook/marketplace/search"
MAX_DETAIL_FETCHES = 20  # Craigslist post pages read per search, to learn beds / floor / landlord

LOWER_RE = re.compile(r"\blower\b|first[- ]floor|1st[- ]floor|ground[- ]floor|main[- ]floor|downstairs|"
                      r"main[- ]level|lower[- ]level", re.I)
UPPER_RE = re.compile(r"\bupper\b|second[- ]floor|2nd[- ]floor|upstairs|third[- ]floor|3rd[- ]floor", re.I)
COMPANY_RE = re.compile(r"\bapartments\b|\bmanagement\b|\bproperty\b|\bproperties\b|\bllc\b|\binc\b|leasing|"
                        r"\bcommunity\b|\bresidences\b|\bcomplex\b|appfolio|rentcafe|apply online|office hours|"
                        r"professionally managed|on-site manager|onsite manager|\brealty\b|\brealtors?\b", re.I)
PRIVATE_RE = re.compile(r"\bowner\b|\bduplex\b|\bi live\b|\bmy (?:house|home|duplex|property)\b|"
                        r"\bfamily[- ]owned\b|\bprivate landlord\b|\bsmall landlord\b|\bcondo\b|\bfourplex\b|"
                        r"\b4[- ]plex\b|\btwo[- ]family\b", re.I)
NOT_RENTAL_RE = re.compile(r"for sale|lot rent|mobile home|manufactured home|\bwanted\b|\bseeking\b|"
                           r"looking for (?:a |an )?(?:place|apartment|room)|storage unit|garage for rent|"
                           r"parking spot|office space|retail space|commercial", re.I)
RENTAL_HINT_RE = re.compile(r"\d\s*(?:beds?|br|bd|bdrm|bedrooms?)\b|\bstudio\b|\bapartment\b|\bapt\b|\bduplex\b|"
                            r"\bfor rent\b|\bcondo\b|\btownhome\b|\btownhouse\b|\bunit\b|\befficiency\b|"
                            r"\blower\b|\bupper\b|\bhouse\b|\bflat\b", re.I)
BEDS_RE = re.compile(r"(\d)\s*(?:beds?|br\b|bd\b|bdrm|bedrooms?|-bedroom|\s?bedroom)", re.I)
STUDIO_RE = re.compile(r"\bstudio\b|\befficiency\b|\b0\s*br\b", re.I)


@dataclass
class Listing:
    id: str
    source: str            # "Craigslist" or "Facebook"
    title: str
    url: str
    price: int | None = None
    beds: int | None = None   # 0 = studio
    location: str = ""
    posted: str = ""          # ISO date if known
    text: str = ""            # body / extra text used for classification
    floor: str = ""           # "lower", "upper" or ""
    landlord: str = ""        # "private", "company" or ""
    tier: str = ""            # "A" = first choice, "B" = close call
    area_match: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Prefs:
    max_price: int = 1000      # first choice ceiling
    stretch_price: int = 1100  # option B ceiling for studios / 1BR
    max_beds: int = 1          # first choice: studio or 1BR
    stretch_beds: int = 2      # option B: 2BR up to max_price + 50


# ---------------------------------------------------------------- parsing

def parse_price(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"\$\s*([\d,]+)", text)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_beds(text: str) -> int | None:
    if STUDIO_RE.search(text):
        return 0
    m = BEDS_RE.search(text)
    if m:
        return int(m.group(1))
    if re.search(r"\bone[- ]bed(?:room)?\b", text, re.I):
        return 1
    if re.search(r"\btwo[- ]bed(?:room)?\b", text, re.I):
        return 2
    if re.search(r"\bthree[- ]bed(?:room)?\b", text, re.I):
        return 3
    return None


def _strip_tags(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>|<p[^>]*>|</li>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", s)).strip()


def parse_craigslist_search(page: str) -> list[Listing]:
    """Parse the no-JavaScript result list Craigslist serves with every search page."""
    out: list[Listing] = []
    for block in re.findall(r'<li class="cl-static-search-result".*?</li>', page, re.S):
        url = re.search(r'href="([^"]+)"', block)
        title = re.search(r'<div class="title">(.*?)</div>', block, re.S)
        if not url or not title:
            continue
        price = re.search(r'<div class="price">(.*?)</div>', block, re.S)
        loc = re.search(r'<div class="location">(.*?)</div>', block, re.S)
        href = html.unescape(url.group(1))
        out.append(Listing(
            id="cl:" + href.rstrip("/").rsplit("/", 1)[-1].split(".")[0],
            source="Craigslist",
            title=_strip_tags(title.group(1)),
            url=href,
            price=parse_price(price.group(1) if price else None),
            location=_strip_tags(loc.group(1)) if loc else "",
        ))
    return out


def parse_craigslist_post(page: str, listing: Listing) -> None:
    """Fill in beds, address, date and description from a Craigslist post page."""
    housing = re.search(r'<span class="housing">(.*?)</span>', page, re.S)
    attrs = " ".join(_strip_tags(a) for a in re.findall(r'<div class="attrgroup">.*?</div>', page, re.S))
    body = re.search(r'<section id="postingbody">(.*?)</section>', page, re.S)
    body_text = _strip_tags(body.group(1)) if body else ""
    body_text = re.sub(r"QR Code Link to This Post", "", body_text).strip()
    addr = re.search(r'<div class="mapaddress">(.*?)</div>', page, re.S)
    posted = re.search(r'<time class="date timeago" datetime="([^"]+)"', page)

    beds_src = (_strip_tags(housing.group(1)) if housing else "") + " " + attrs
    beds = parse_beds(beds_src)
    if beds is not None:
        listing.beds = beds
    if addr:
        address = _strip_tags(addr.group(1))
        listing.location = f"{address}, {listing.location}".strip(", ") if listing.location else address
    if posted:
        listing.posted = posted.group(1)[:10]
    if listing.price is None:
        listing.price = parse_price(re.search(r'<span class="price">(.*?)</span>', page).group(1)
                                    if re.search(r'<span class="price">', page) else None)
    listing.text = f"{attrs}\n{body_text}"[:3000]
    listing.extra["details"] = True


def parse_marketplace(data: dict[str, Any]) -> list[Listing]:
    out: list[Listing] = []
    for item in data.get("listings") or []:
        if item.get("is_sold") or item.get("is_pending") or item.get("is_hidden"):
            continue
        price = (item.get("price") or {})
        amount = price.get("amount")
        loc = item.get("location") or {}
        created = item.get("creation_time") or ""
        out.append(Listing(
            id=f"fb:{item.get('id')}",
            source="Facebook",
            title=str(item.get("title") or "").strip(),
            url=item.get("url") or f"https://www.facebook.com/marketplace/item/{item.get('id')}/",
            price=int(amount) if isinstance(amount, (int, float)) else parse_price(price.get("formatted_amount")),
            location=loc.get("display_name") or ", ".join(x for x in (loc.get("city"), loc.get("state")) if x),
            posted=created[:10] if created else "",
            text=item.get("listing_date_text") or "",
        ))
    return out


# ---------------------------------------------------------------- ranking

def floor_of(text: str) -> str:
    """'lower' or 'upper' when the text clearly says which; '' when it says neither or both."""
    lower = bool(LOWER_RE.search(text)) and not re.search(r"\blower (?:rent|price|cost)", text, re.I)
    upper = bool(UPPER_RE.search(text))
    return "lower" if lower and not upper else "upper" if upper and not lower else ""


def classify(listing: Listing, prefs: Prefs, area_words: list[str]) -> Listing | None:
    """Work out beds / floor / landlord / tier. Returns None if the listing doesn't qualify."""
    blob = f"{listing.title}\n{listing.location}\n{listing.text}"
    if NOT_RENTAL_RE.search(listing.title) or not (RENTAL_HINT_RE.search(blob) or listing.source == "Craigslist"):
        return None
    if listing.beds is None:
        listing.beds = parse_beds(f"{listing.title}\n{listing.text}")
    listing.floor = floor_of(listing.title) or floor_of(f"{listing.location}\n{listing.text}")
    if COMPANY_RE.search(listing.title) or COMPANY_RE.search(listing.text):
        listing.landlord = "company"
    elif PRIVATE_RE.search(blob):
        listing.landlord = "private"
    lowered = blob.lower()
    listing.area_match = any(w in lowered for w in area_words)

    price, beds = listing.price, listing.beds
    if price is None or price < 200:  # "$1" / "$0" placeholders and room shares
        return None
    small = beds is None or beds <= prefs.max_beds
    if price <= prefs.max_price and small:
        listing.tier = "A"
    elif small and price <= prefs.stretch_price:
        listing.tier = "B"
    elif beds is not None and beds <= prefs.stretch_beds and price <= prefs.max_price + 50:
        listing.tier = "B"
    else:
        return None
    return listing


def rank_key(l: Listing) -> tuple:
    return (
        l.tier != "A",
        l.floor != "lower",
        l.landlord == "company",
        not l.area_match,
        l.landlord != "private",
        l.beds is None,
        l.price or 0,
    )


# ---------------------------------------------------------------- formatting

def describe(l: Listing) -> str:
    beds = "Studio" if l.beds == 0 else (f"{l.beds}BR" if l.beds is not None else "")
    bits = [f"<b>${l.price:,}</b>" if l.price is not None else "<b>price?</b>"]
    if beds:
        bits.append(beds)
    if l.floor:
        bits.append(l.floor)
    if l.landlord == "private":
        bits.append("private owner")
    elif l.landlord == "company":
        bits.append("company")
    if l.tier == "B":
        bits.append("<i>option B</i>")
    line2 = f'<a href="{html.escape(l.url, quote=True)}">{html.escape(l.title[:90] or "Listing")}</a>'
    meta = [x for x in (l.location, l.source, f"posted {l.posted}" if l.posted else "") if x]
    return " · ".join(bits) + "\n" + line2 + ("\n" + html.escape(" · ".join(meta)) if meta else "")


def format_results(listings: list[Listing], heading: str, limit: int = 10, notes: list[str] | None = None) -> str:
    parts = [f"<b>{html.escape(heading)}</b>"]
    if not listings:
        parts.append("Nothing matching right now.")
    for l in listings[:limit]:
        parts.append(describe(l))
    if len(listings) > limit:
        parts.append(f"<i>…and {len(listings) - limit} more. Send /rentals all to see everything.</i>")
    for n in notes or []:
        parts.append(f"<i>{html.escape(n)}</i>")
    return "\n\n".join(parts)


def summary_for_model(listings: list[Listing], notes: list[str], limit: int = 15) -> str:
    """Compact plain-text result for the assistant's tool call."""
    lines = []
    for l in listings[:limit]:
        beds = "studio" if l.beds == 0 else (f"{l.beds}BR" if l.beds is not None else "beds?")
        lines.append(f"- ${l.price} {beds} {l.floor or 'floor?'} {l.landlord or 'landlord?'} tier {l.tier} | "
                     f"{l.title} | {l.location} | {l.source} {l.posted} | {l.url}")
    if not lines:
        lines.append("No matching listings right now.")
    return "\n".join(lines + [f"Note: {n}" for n in notes])


# ---------------------------------------------------------------- searching

class RentalFinder:
    def __init__(self, settings: Settings, storage: Storage, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self.storage = storage
        self.http = http or httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA})

    def prefs(self, chat_id: int) -> Prefs:
        max_price = int(self.storage.get_setting(chat_id, "rentals_max_price",
                                                 str(self.settings.rentals_max_price)) or 1000)
        return Prefs(max_price=max_price, stretch_price=max_price + 100)

    async def search(self, chat_id: int, *, read_details: bool = True) -> tuple[list[Listing], list[str]]:
        """Search every source. Returns (ranked matching listings, notes about sources that failed)."""
        prefs = self.prefs(chat_id)
        notes: list[str] = []
        results = await asyncio.gather(self._craigslist(prefs, read_details, chat_id),
                                       self._marketplace(prefs), return_exceptions=True)
        raw: list[Listing] = []
        for name, res in zip(("Craigslist", "Facebook Marketplace"), results):
            if isinstance(res, Exception):
                log.warning("%s search failed: %r", name, res)
                notes.append(f"{name} didn't answer this time ({type(res).__name__}).")
            elif isinstance(res, str):
                notes.append(res)
            else:
                raw.extend(res)

        seen_ids: set[str] = set()
        seen_titles: set[tuple] = set()
        matches: list[Listing] = []
        for l in raw:
            key = (re.sub(r"\W+", "", l.title.lower())[:40], l.price)
            if l.id in seen_ids or key in seen_titles:
                continue
            seen_ids.add(l.id)
            seen_titles.add(key)
            if classify(l, prefs, self.settings.rentals_area_words):
                matches.append(l)
        matches.sort(key=rank_key)
        return matches, notes

    async def _craigslist(self, prefs: Prefs, read_details: bool, chat_id: int) -> list[Listing]:
        s = self.settings
        params = {"max_price": prefs.stretch_price, "sort": "date", "max_bedrooms": prefs.stretch_beds}
        if s.rentals_postal:
            params.update(postal=s.rentals_postal, search_distance=s.rentals_radius_miles)
        resp = await self.http.get(f"https://{s.craigslist_site}.craigslist.org/search/apa", params=params)
        resp.raise_for_status()
        listings = parse_craigslist_search(resp.text)
        if read_details:
            already = self.storage.seen_rentals(chat_id)
            todo = [l for l in listings if l.id not in already and not NOT_RENTAL_RE.search(l.title)]
            await asyncio.gather(*(self._read_post(l) for l in todo[:MAX_DETAIL_FETCHES]))
        return listings

    async def _read_post(self, listing: Listing) -> None:
        try:
            resp = await self.http.get(listing.url)
            resp.raise_for_status()
            parse_craigslist_post(resp.text, listing)
        except Exception as e:
            log.info("Could not read %s: %s", listing.url, e)

    async def _marketplace(self, prefs: Prefs) -> list[Listing] | str:
        s = self.settings
        if not s.scrapecreators_api_key:
            return "Facebook Marketplace is off: add a SCRAPECREATORS_API_KEY to turn it on."
        out: list[Listing] = []
        errors = 0
        for query in s.rentals_fb_queries:
            try:
                resp = await self.http.get(SCRAPECREATORS_SEARCH, headers={"x-api-key": s.scrapecreators_api_key},
                                           params={"query": query, "lat": s.rentals_lat, "lng": s.rentals_lng,
                                                   "radius_km": round(s.rentals_radius_miles * 1.609, 1),
                                                   "max_price": prefs.stretch_price, "min_price": 200,
                                                   "sort_by": "creation_time_descend", "availability": "available"})
                if resp.status_code in (401, 403):
                    return "Facebook Marketplace: the ScrapeCreators API key was refused."
                if resp.status_code == 402:
                    return "Facebook Marketplace: the ScrapeCreators account is out of credits."
                resp.raise_for_status()
                out.extend(parse_marketplace(resp.json()))
            except Exception as e:
                errors += 1
                log.warning("Marketplace search %r failed: %r", query, e)
        if errors and not out:
            raise RuntimeError("all Marketplace searches failed")
        return out

    async def close(self) -> None:
        await self.http.aclose()


def today_local(tz) -> str:
    return datetime.now(tz).date().isoformat()
