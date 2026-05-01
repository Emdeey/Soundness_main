"""
Abuja Estate Manager Contact Scraper
Sources:
  - NigeriaPropertyCentre (NPC): phones + company names (emails not exposed in HTML)
  - DuckDuckGo HTML search: visits result pages to extract emails, phones, names
Output: abuja_estate_contacts.csv
"""

import csv
import re
import time
import logging
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger(__name__)

OUTPUT_FILE = "abuja_estate_contacts.csv"
REQUEST_DELAY = 2  # seconds between requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:\+?234|0)[\s\-]?(?:7|8|9|1)(?:0|1)[\s\-]?\d{4}[\s\-]?\d{4}")

EMAIL_BLOCKLIST = {
    "example.com", "sentry.io", "wixpress.com", "googleapis.com",
    "cloudflare.com", "schema.org", "w3.org", "openstreetmap.org",
    "jquery.com", "bootstrapcdn.com", "duckduckgo.com",
}

# Pages unlikely to contain direct estate-manager contact info
SKIP_DOMAINS = {
    "glassdoor.com", "linkedin.com", "indeed.com", "jobberman.com",
    "jooble.org", "ziprecruiter.com", "salary.com", "twitter.com",
    "youtube.com", "wikipedia.org", "instagram.com",
}


@dataclass
class Contact:
    name: str = ""
    email: str = ""
    estate_company: str = ""
    phone: str = ""
    source_url: str = ""


def is_valid_email(email: str) -> bool:
    domain = email.split("@")[-1].lower()
    return not any(blocked in domain for blocked in EMAIL_BLOCKLIST)


def should_skip_domain(url: str) -> bool:
    host = urlparse(url).netloc.lower().lstrip("www.")
    return any(skip in host for skip in SKIP_DOMAINS)


def fetch(url: str, session: requests.Session, **kwargs) -> BeautifulSoup | None:
    try:
        resp = session.get(url, headers=HEADERS, timeout=15, **kwargs)
        resp.raise_for_status()
        return BeautifulSoup(resp.text, "html.parser")
    except requests.RequestException as exc:
        log.warning("Skipping %s — %s", url, exc)
        return None


def fetch_post(url: str, data: dict, session: requests.Session) -> BeautifulSoup | None:
    try:
        resp = session.post(
            url,
            data=data,
            headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
            timeout=15,
        )
        resp.raise_for_status()
        return BeautifulSoup(resp.text, "html.parser")
    except requests.RequestException as exc:
        log.warning("POST failed %s — %s", url, exc)
        return None


def extract_emails(text: str) -> list[str]:
    return [e for e in EMAIL_RE.findall(text) if is_valid_email(e)]


def clean_phone(phone: str) -> str:
    """Strip whitespace/dashes and normalise to local 0XXXXXXXXXX format."""
    p = re.sub(r"[\s\-]", "", phone)
    # +2348012345678 or 2348012345678 -> 08012345678
    p = re.sub(r"^\+?234", "0", p)
    return p


def extract_phones_from_inputs(soup: BeautifulSoup) -> list[str]:
    seen: set[str] = set()
    phones: list[str] = []
    for inp in soup.find_all("input"):
        val = inp.get("value", "")
        if val and PHONE_RE.search(val):
            # Input value may be comma-separated (e.g. "0801..., 0802...")
            for raw in val.split(","):
                raw = raw.strip()
                if PHONE_RE.search(raw):
                    cleaned = clean_phone(raw)
                    if cleaned not in seen:
                        seen.add(cleaned)
                        phones.append(cleaned)
    return phones


# ---------------------------------------------------------------------------
# Nigeria Property Centre
# NPC hides emails behind JS; we collect phone + company name only.
# ---------------------------------------------------------------------------

NPC_BASE = "https://www.nigeriapropertycentre.com"


def scrape_npc_listing(url: str, session: requests.Session) -> list[Contact]:
    soup = fetch(url, session)
    if not soup:
        return []
    time.sleep(REQUEST_DELAY)

    # Phone: hidden in <input value="..."> by showPhoneNumbers() JS
    phones = extract_phones_from_inputs(soup)
    if not phones:
        text = soup.get_text(" ", strip=True)
        phones = [clean_phone(p) for p in PHONE_RE.findall(text)]

    # Company/agent: link to /property-owners/<slug> or /agents/<slug>
    owner_link = soup.find("a", href=re.compile(r"/property-owners/|/agents/|/developers/"))
    estate = ""
    if owner_link:
        # Prefer the <strong> child (company name) over the link's full text
        strong = owner_link.find("strong")
        estate = (strong or owner_link).get_text(strip=True)

    # Fall back: scan "Marketed by" block for a <strong> company name
    if not estate or estate.lower().startswith("view all"):
        marketed = soup.find(string=re.compile(r"Marketed by", re.I))
        if marketed:
            block = marketed.find_parent()
            if block:
                strong = block.find("strong")
                estate = strong.get_text(strip=True) if strong else ""

    # Deduplicate phones; normalise to local format
    unique_phones = list(dict.fromkeys(phones))

    # No email available from NPC HTML — still worth recording phone contacts
    if not unique_phones:
        return []

    return [Contact(
        name="",
        email="",
        estate_company=estate,
        phone=", ".join(unique_phones),
        source_url=url,
    )]


def scrape_npc(session: requests.Session, max_pages: int = 5) -> list[Contact]:
    log.info("Scraping NigeriaPropertyCentre (phones/companies)...")
    contacts: list[Contact] = []
    seen_listings: set[str] = set()

    for page in range(1, max_pages + 1):
        url = f"{NPC_BASE}/for-sale/abuja?page={page}"
        soup = fetch(url, session)
        if not soup:
            break
        time.sleep(REQUEST_DELAY)

        # Listing links: contain "abuja" and a 5+ digit ID
        listing_links = list({
            a["href"] for a in soup.select("a[href]")
            if "abuja" in a["href"].lower() and re.search(r"\d{5,}", a["href"])
        })

        if not listing_links:
            log.info("NPC: no listings on page %d, stopping.", page)
            break

        log.info("NPC page %d: %d listings", page, len(listing_links))
        for href in listing_links:
            if href in seen_listings:
                continue
            seen_listings.add(href)
            full_url = urljoin(NPC_BASE, href)
            contacts.extend(scrape_npc_listing(full_url, session))
            time.sleep(REQUEST_DELAY)

    log.info("NPC: collected %d contacts", len(contacts))
    return contacts


# ---------------------------------------------------------------------------
# DuckDuckGo HTML search — visits result pages to find emails
# ---------------------------------------------------------------------------

DDG_URL = "https://html.duckduckgo.com/html/"

DDG_QUERIES = [
    '"estate manager" "Abuja" "gated estate" email contact',
    '"facility manager" "Abuja" estate email',
    '"estate manager" Abuja "@gmail.com" OR "@yahoo.com" contact',
    'site:nigeriapropertycentre.com OR site:jiji.ng "estate manager" Abuja email',
    '"Abuja" "gated estate" "estate manager" phone email',
]


def scrape_page_for_contacts(url: str, session: requests.Session) -> list[Contact]:
    """Visit a page and extract all email+phone contacts found."""
    if should_skip_domain(url):
        log.info("Skipping domain: %s", url)
        return []

    soup = fetch(url, session)
    if not soup:
        return []
    time.sleep(REQUEST_DELAY)

    text = soup.get_text(" ", strip=True)
    emails = extract_emails(text)
    phones = [clean_phone(p) for p in PHONE_RE.findall(text)]

    if not emails:
        return []

    estate = ""
    title_el = soup.find("title")
    if title_el:
        estate = title_el.get_text(strip=True)[:80]

    contacts = []
    for email in set(emails):
        contacts.append(Contact(
            name="",
            email=email,
            estate_company=estate,
            phone=phones[0] if phones else "",
            source_url=url,
        ))
    return contacts


def ddg_search(query: str, session: requests.Session) -> tuple[list[str], list[str]]:
    """
    Returns (result_urls, snippet_emails) from a DuckDuckGo HTML search.
    snippet_emails are emails visible in the SERP snippet text itself.
    """
    soup = fetch_post(DDG_URL, {"q": query, "kl": "us-en"}, session)
    if not soup:
        return [], []

    # Deduplicate: same URL appears 3-4 times per result (title, display, snippet links)
    seen: set[str] = set()
    result_urls: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("http") and "duckduckgo.com" not in href:
            if href not in seen:
                seen.add(href)
                result_urls.append(href)

    # Emails visible in snippet text (DDG sometimes shows them)
    snippet_emails = extract_emails(soup.get_text(" ", strip=True))

    return result_urls, snippet_emails


def scrape_duckduckgo(session: requests.Session) -> list[Contact]:
    log.info("Searching via DuckDuckGo...")
    contacts: list[Contact] = []
    visited: set[str] = set()

    for query in DDG_QUERIES:
        log.info("DDG query: %s", query[:60])
        result_urls, snippet_emails = ddg_search(query, session)
        time.sleep(REQUEST_DELAY)

        # Record any emails found directly in SERP snippets
        for email in snippet_emails:
            contacts.append(Contact(email=email, source_url=DDG_URL))

        log.info("  %d result URLs, %d snippet emails", len(result_urls), len(snippet_emails))

        for url in result_urls:
            if url in visited:
                continue
            visited.add(url)
            contacts.extend(scrape_page_for_contacts(url, session))
            time.sleep(REQUEST_DELAY)

    log.info("DuckDuckGo: collected %d contacts", len(contacts))
    return contacts


# ---------------------------------------------------------------------------
# Deduplication & CSV output
# ---------------------------------------------------------------------------

def primary_phone(phone_field: str) -> str:
    """Return the first phone number from a comma-separated phone field, normalised."""
    first = phone_field.split(",")[0].strip()
    # Strip leading country code so 2348012345678 == 08012345678
    return re.sub(r"^\+?234", "0", first)


def deduplicate(contacts: list[Contact]) -> list[Contact]:
    """
    Deduplicate by email when present; otherwise by primary phone number.
    This collapses multiple listings from the same NPC agent into one row.
    """
    seen_emails: set[str] = set()
    seen_phones: set[str] = set()
    unique: list[Contact] = []

    for c in contacts:
        if c.email:
            key = c.email.lower()
            if key not in seen_emails:
                seen_emails.add(key)
                unique.append(c)
        elif c.phone:
            key = primary_phone(c.phone)
            if key not in seen_phones:
                seen_phones.add(key)
                # Use company name from owner link if the current one looks like a property title
                unique.append(c)

    return unique


def save_csv(contacts: list[Contact], path: str) -> None:
    col_names = ["name", "email", "estate_company", "phone", "source_url"]
    headers = ["Name", "Email", "Estate/Company", "Phone", "Source URL"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=col_names)
        writer.writerow(dict(zip(col_names, headers)))
        for c in contacts:
            writer.writerow({
                "name": c.name,
                "email": c.email,
                "estate_company": c.estate_company,
                "phone": c.phone,
                "source_url": c.source_url,
            })
    log.info("Saved %d contacts to %s", len(contacts), path)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    session = requests.Session()
    session.headers.update(HEADERS)

    all_contacts: list[Contact] = []
    all_contacts.extend(scrape_npc(session))
    all_contacts.extend(scrape_duckduckgo(session))

    unique = deduplicate(all_contacts)
    log.info("Total unique contacts: %d", len(unique))
    save_csv(unique, OUTPUT_FILE)
    print(f"\nDone. {len(unique)} contacts written to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
