"""
Abuja Estate Manager Contact Scraper
Scrapes estate/facility manager contact info from Nigerian property sites and Google.
Output: abuja_estate_contacts.csv
"""

import csv
import re
import time
import logging
from dataclasses import dataclass, fields
from urllib.parse import urlencode, urljoin, urlparse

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
PHONE_RE = re.compile(
    r"(?:\+?234|0)[\s\-]?(?:7|8|9|1)(?:0|1)[\s\-]?\d{4}[\s\-]?\d{4}"
)

# Emails to exclude (site infrastructure, not contacts)
EMAIL_BLOCKLIST = {
    "example.com", "sentry.io", "wixpress.com", "googleapis.com",
    "cloudflare.com", "schema.org",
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


def fetch(url: str, session: requests.Session) -> BeautifulSoup | None:
    try:
        resp = session.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        return BeautifulSoup(resp.text, "html.parser")
    except requests.RequestException as exc:
        log.warning("Skipping %s — %s", url, exc)
        return None


def extract_emails(text: str) -> list[str]:
    return [e for e in EMAIL_RE.findall(text) if is_valid_email(e)]


def extract_phones(text: str) -> list[str]:
    return PHONE_RE.findall(text)


def clean_phone(phone: str) -> str:
    return re.sub(r"[\s\-]", "", phone)


# ---------------------------------------------------------------------------
# Nigeria Property Centre
# ---------------------------------------------------------------------------

NPC_BASE = "https://www.nigeriapropertycentre.com"
NPC_SEARCH = "/properties/for-sale/abuja"  # estate listings in Abuja


def scrape_npc_listing(url: str, session: requests.Session) -> list[Contact]:
    """Extract contact info from a single NPC property detail page."""
    soup = fetch(url, session)
    if not soup:
        return []
    time.sleep(REQUEST_DELAY)

    text = soup.get_text(" ", strip=True)
    emails = extract_emails(text)
    phones = [clean_phone(p) for p in extract_phones(text)]

    # Estate/company name — usually in .company-name or the agent card
    estate = ""
    for selector in [".company-name", ".agent-company", ".listing-company"]:
        el = soup.select_one(selector)
        if el:
            estate = el.get_text(strip=True)
            break
    if not estate:
        title_el = soup.select_one("h1")
        if title_el:
            estate = title_el.get_text(strip=True)[:80]

    # Agent name
    name = ""
    for selector in [".agent-name", ".poster-name", "[itemprop='name']"]:
        el = soup.select_one(selector)
        if el:
            name = el.get_text(strip=True)
            break

    if not emails:
        return []

    contacts = []
    for email in set(emails):
        contacts.append(Contact(
            name=name,
            email=email,
            estate_company=estate,
            phone=phones[0] if phones else "",
            source_url=url,
        ))
    return contacts


def scrape_npc(session: requests.Session, max_pages: int = 5) -> list[Contact]:
    log.info("Scraping NigeriaPropertyCentre...")
    contacts: list[Contact] = []

    for page in range(1, max_pages + 1):
        params = {"page": page}
        url = NPC_BASE + NPC_SEARCH + "?" + urlencode(params)
        soup = fetch(url, session)
        if not soup:
            break
        time.sleep(REQUEST_DELAY)

        # Collect listing links
        listing_links = []
        for a in soup.select("a[href]"):
            href = a["href"]
            if "/properties/" in href and href != NPC_SEARCH:
                full = urljoin(NPC_BASE, href)
                if full not in listing_links:
                    listing_links.append(full)

        if not listing_links:
            log.info("NPC: no listings on page %d, stopping.", page)
            break

        log.info("NPC page %d: %d listings", page, len(listing_links))
        for link in listing_links:
            contacts.extend(scrape_npc_listing(link, session))
            time.sleep(REQUEST_DELAY)

    log.info("NPC: collected %d contacts", len(contacts))
    return contacts


# ---------------------------------------------------------------------------
# PropertyPro
# ---------------------------------------------------------------------------

PP_BASE = "https://www.propertypro.ng"
PP_SEARCH = "/property-for-sale/in-abuja"


def scrape_pp_listing(url: str, session: requests.Session) -> list[Contact]:
    soup = fetch(url, session)
    if not soup:
        return []
    time.sleep(REQUEST_DELAY)

    text = soup.get_text(" ", strip=True)
    emails = extract_emails(text)
    phones = [clean_phone(p) for p in extract_phones(text)]

    estate = ""
    for selector in [".company-name", ".agent-company", "h1", ".listing-title"]:
        el = soup.select_one(selector)
        if el:
            estate = el.get_text(strip=True)[:80]
            break

    name = ""
    for selector in [".agent-name", ".poster-name", ".contact-name"]:
        el = soup.select_one(selector)
        if el:
            name = el.get_text(strip=True)
            break

    if not emails:
        return []

    contacts = []
    for email in set(emails):
        contacts.append(Contact(
            name=name,
            email=email,
            estate_company=estate,
            phone=phones[0] if phones else "",
            source_url=url,
        ))
    return contacts


def scrape_propertypro(session: requests.Session, max_pages: int = 5) -> list[Contact]:
    log.info("Scraping PropertyPro...")
    contacts: list[Contact] = []

    for page in range(1, max_pages + 1):
        # PropertyPro uses offset-based pagination
        offset = (page - 1) * 24
        url = PP_BASE + PP_SEARCH + f"?page={page}&offset={offset}"
        soup = fetch(url, session)
        if not soup:
            break
        time.sleep(REQUEST_DELAY)

        listing_links = []
        for a in soup.select("a[href]"):
            href = a["href"]
            # detail pages contain a numeric ID segment
            if re.search(r"/[a-z\-]+/\d+", href):
                full = urljoin(PP_BASE, href)
                if full not in listing_links and PP_BASE in full:
                    listing_links.append(full)

        if not listing_links:
            log.info("PropertyPro: no listings on page %d, stopping.", page)
            break

        log.info("PropertyPro page %d: %d listings", page, len(listing_links))
        for link in listing_links:
            contacts.extend(scrape_pp_listing(link, session))
            time.sleep(REQUEST_DELAY)

    log.info("PropertyPro: collected %d contacts", len(contacts))
    return contacts


# ---------------------------------------------------------------------------
# Google Search (via HTML scraping — no API key required)
# ---------------------------------------------------------------------------

GOOGLE_QUERIES = [
    '"estate manager" "Abuja" "gated estate" email contact',
    '"facility manager" "Abuja" "gated estate" email',
    '"estate manager" Abuja contact "@gmail.com" OR "@yahoo.com"',
]


def scrape_google_result(url: str, session: requests.Session) -> list[Contact]:
    """Visit a page linked from Google and extract contacts."""
    # Skip non-HTTP links and Google-internal links
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return []
    if "google.com" in parsed.netloc:
        return []

    soup = fetch(url, session)
    if not soup:
        return []
    time.sleep(REQUEST_DELAY)

    text = soup.get_text(" ", strip=True)
    emails = extract_emails(text)
    phones = [clean_phone(p) for p in extract_phones(text)]

    if not emails:
        return []

    # Best-effort: site title as estate/company name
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


def scrape_google(session: requests.Session, results_per_query: int = 10) -> list[Contact]:
    log.info("Scraping Google results...")
    contacts: list[Contact] = []
    visited: set[str] = set()

    for query in GOOGLE_QUERIES:
        params = {"q": query, "num": results_per_query, "hl": "en"}
        url = "https://www.google.com/search?" + urlencode(params)
        soup = fetch(url, session)
        if not soup:
            time.sleep(REQUEST_DELAY)
            continue
        time.sleep(REQUEST_DELAY)

        # Extract result links — Google wraps them in <a> with /url?q= or direct hrefs
        result_links: list[str] = []
        for a in soup.select("a[href]"):
            href = a["href"]
            # Google redirect links
            if href.startswith("/url?q="):
                from urllib.parse import parse_qs
                qs = parse_qs(href[len("/url?q="):].split("&")[0])
                actual = list(qs.keys())[0] if qs else ""
                if actual.startswith("http"):
                    result_links.append(actual)
            elif href.startswith("http") and "google.com" not in href:
                result_links.append(href)

        # Also scan the SERP page itself for emails
        serp_text = soup.get_text(" ", strip=True)
        for email in extract_emails(serp_text):
            phones_found = [clean_phone(p) for p in extract_phones(serp_text)]
            contacts.append(Contact(
                email=email,
                phone=phones_found[0] if phones_found else "",
                source_url=url,
            ))

        log.info("Google query '%s': %d result links", query[:50], len(result_links))
        for link in result_links:
            if link in visited:
                continue
            visited.add(link)
            contacts.extend(scrape_google_result(link, session))
            time.sleep(REQUEST_DELAY)

    log.info("Google: collected %d contacts", len(contacts))
    return contacts


# ---------------------------------------------------------------------------
# Deduplication & CSV output
# ---------------------------------------------------------------------------

def deduplicate(contacts: list[Contact]) -> list[Contact]:
    seen: set[str] = set()
    unique: list[Contact] = []
    for c in contacts:
        key = c.email.lower()
        if key and key not in seen:
            seen.add(key)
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
    all_contacts.extend(scrape_propertypro(session))
    all_contacts.extend(scrape_google(session))

    unique = deduplicate(all_contacts)
    log.info("Total unique contacts: %d", len(unique))
    save_csv(unique, OUTPUT_FILE)


if __name__ == "__main__":
    main()
