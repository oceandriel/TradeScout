"""Lightweight HTML fetcher and contact email extractor."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from tradescout.search.base import extract_domain

EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,10}\b")

IGNORED_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "sentry.io",
        "wixpress.com",
        "wix.com",
        "squarespace.com",
        "schema.org",
        "w3.org",
        "yourdomain.com",
        "domain.com",
        "email.com",
        "test.com",
    }
)

IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".woff")

CONTACT_LINK_HINTS = (
    "contact",
    "about",
    "impressum",
    "kontakt",
    "contacto",
    "contatti",
    "get-in-touch",
    "reach-us",
    "inquiry",
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


@dataclass
class CrawledPage:
    """Structured content extracted from a candidate company website."""

    url: str
    domain: str
    title: str = ""
    meta_description: str = ""
    emails: list[str] = field(default_factory=list)
    text_excerpt: str = ""
    contact_url: str = ""
    fetch_ok: bool = False
    error: str = ""


def extract_emails(text: str, *, preferred_domain: str = "") -> list[str]:
    """Extract and deduplicate valid-looking business emails from text."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()

    for match in EMAIL_REGEX.findall(text):
        email = match.strip().strip(".,;:()[]<>\"'").lower()
        if len(email) > 120 or ".." in email:
            continue
        if email.endswith(IGNORED_EMAIL_EXTENSIONS):
            continue
        _, _, domain_part = email.partition("@")
        if not domain_part or domain_part in IGNORED_EMAIL_DOMAINS:
            continue
        if any(domain_part.endswith(f".{bad}") for bad in IGNORED_EMAIL_DOMAINS):
            continue
        if email not in seen:
            seen.add(email)
            found.append(email)

    if preferred_domain:
        preferred = preferred_domain.lower()
        found.sort(
            key=lambda e: (
                0 if e.endswith(f"@{preferred}") or e.endswith(f".{preferred}") else 1,
                0 if any(p in e for p in ("sales@", "info@", "export@", "contact@", "hello@")) else 1,
            )
        )
    return found


def _parse_html(html: str, base_url: str, domain: str) -> tuple[str, str, list[str], str, list[str]]:
    soup = BeautifulSoup(html, "html.parser")

    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    meta_desc = ""
    meta_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    if meta_tag and meta_tag.get("content"):
        meta_desc = str(meta_tag["content"]).strip()

    emails: list[str] = []
    contact_links: list[str] = []

    for a_tag in soup.find_all("a", href=True):
        href = str(a_tag["href"]).strip()
        if href.lower().startswith("mailto:"):
            addr = href[7:].split("?", 1)[0].strip()
            emails.extend(extract_emails(addr, preferred_domain=domain))
        else:
            href_lower = href.lower()
            anchor_text = a_tag.get_text(" ", strip=True).lower()
            if any(hint in href_lower or hint in anchor_text for hint in CONTACT_LINK_HINTS):
                abs_url = urljoin(base_url, href)
                parsed = urlparse(abs_url)
                if parsed.scheme in ("http", "https") and extract_domain(abs_url) == domain:
                    if abs_url not in contact_links:
                        contact_links.append(abs_url)

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    visible_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
    emails.extend(extract_emails(visible_text, preferred_domain=domain))

    # Deduplicate preserving priority order
    unique_emails: list[str] = []
    for email in emails:
        if email not in unique_emails:
            unique_emails.append(email)

    return title, meta_desc, unique_emails, visible_text[:3500], contact_links[:3]


def _fetch_html(url: str, timeout: int) -> tuple[str, str]:
    resp = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        timeout=timeout,
        allow_redirects=True,
    )
    resp.raise_for_status()
    content_type = (resp.headers.get("Content-Type") or "").lower()
    if "html" not in content_type and "text" not in content_type and content_type != "":
        raise ValueError(f"Unsupported content type: {content_type}")
    if resp.encoding is None or resp.encoding.lower() == "iso-8859-1":
        resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text[:400_000], resp.url


def fetch_company_page(url: str, timeout: int = 8) -> CrawledPage:
    """Fetch a company landing page and optionally one internal contact page for emails."""
    domain = extract_domain(url)
    page = CrawledPage(url=url, domain=domain)
    try:
        html, final_url = _fetch_html(url, timeout=timeout)
        page.url = final_url
        page.domain = extract_domain(final_url) or domain
        title, meta_desc, emails, excerpt, contact_links = _parse_html(html, final_url, page.domain)
        page.title = title
        page.meta_description = meta_desc
        page.emails = emails
        page.text_excerpt = excerpt
        page.fetch_ok = True

        # Follow up to 1 contact page if homepage had no email
        if not page.emails and contact_links:
            contact_url = contact_links[0]
            try:
                c_html, c_final = _fetch_html(contact_url, timeout=timeout)
                _, _, c_emails, c_excerpt, _ = _parse_html(c_html, c_final, page.domain)
                if c_emails:
                    page.emails = c_emails
                page.contact_url = c_final
                if c_excerpt:
                    page.text_excerpt = f"{page.text_excerpt}\n[Contact Page]: {c_excerpt[:1500]}".strip()
            except Exception:
                pass

    except Exception as exc:
        page.error = str(exc)

    return page
