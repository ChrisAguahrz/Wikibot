#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Citation Language Bot v1.1.0
Swahili Wikipedia

Detects citation languages and adds missing |lang= parameters.
Uncertain results are sent to a manual review queue.
"""

from __future__ import annotations

import os
import re
import json
import time
import hashlib
from pathlib import Path

import pywikibot
import requests
import mwparserfromhell

from bs4 import BeautifulSoup
from langdetect import detect, DetectorFactory

DetectorFactory.seed = 0


# ============================================================
# CONFIGURATION
# ============================================================

VERSION = "1.1.0"

SITE_CODE = "sw"
FAMILY = "wikipedia"

USERNAME = os.getenv("WIKI_USERNAME", "Gayle-Bot")
PASSWORD = os.getenv("WIKI_PASSWORD")

DRY_RUN = False

LIMIT = 50

EDIT_SUMMARY = (
    f"v{VERSION} Bot added citation language"
)

REVIEW_PAGE = (
    "Mtumiaji:Gayle-Bot/Ukaguzi wa lugha ya marejeo"
)

QUEUE_FILE = Path("citation_language_queue.json")

MAX_REVIEW_ARTICLES = 100

AUTO_THRESHOLD = 70
REVIEW_THRESHOLD = 50

REQUEST_TIMEOUT = 15

USER_AGENT = "Gayle-Bot Citation Language Bot/1.1.0"


# ============================================================
# CITATION TEMPLATES
# ============================================================

ENGLISH_TEMPLATES = [
    "Cite arXiv",
    "Cite AV media",
    "Cite AV media notes",
    "Cite bioRxiv",
    "Cite book",
    "Cite conference",
    "Cite citeseerx",
    "Cite document",
    "Cite encyclopedia",
    "Cite episode",
    "Cite interview",
    "Cite journal",
    "Cite mailing list",
    "Cite magazine",
    "Cite map",
    "Cite medRxiv",
    "Cite news",
    "Cite newsgroup",
    "Cite podcast",
    "Cite press release",
    "Cite report",
    "Cite serial",
    "Cite sign",
    "Cite speech",
    "Cite ssrn",
    "Cite techreport",
    "Cite thesis",
    "Cite web",
]

SWAHILI_TEMPLATES = [
    "Rejea tovuti",
    "Rejea habari",
    "Rejea jarida",
]

SUPPORTED_TEMPLATES = {
    re.sub(r"\s+", " ", name).strip().casefold()
    for name in ENGLISH_TEMPLATES + SWAHILI_TEMPLATES
}


# ============================================================
# LANGUAGE DETECTION WEIGHTS
# ============================================================

WEIGHTS = {
    "cld3": 35,
    "langdetect": 25,
    "html": 20,
    "http": 15,
    "script": 5,
}


def normalize_language(language):

    if not language:
        return None

    language = language.strip().lower()
    language = language.replace("_", "-").split("-")[0]

    aliases = {
        "iw": "he",
        "in": "id",
        "ji": "yi",
    }

    return aliases.get(language, language)


def detect_cld3(text):

    try:

        import gcld3

        detector = gcld3.NNetLanguageIdentifier(
            min_num_bytes=0,
            max_num_bytes=1000
        )

        result = detector.FindLanguage(text)

        if result.is_reliable:
            return normalize_language(result.language)

    except Exception as error:

        print(f"[CLD3] {error}")

    return None


def detect_langdetect(text):

    try:
        return normalize_language(detect(text))

    except Exception:
        return None


def detect_html_language(soup):

    html = soup.find("html")

    if html:
        return normalize_language(html.get("lang"))

    return None


def detect_http_language(response):

    language = response.headers.get("Content-Language")

    if language:
        return normalize_language(language.split(",")[0])

    return None


def detect_script_language(text):

    if re.search(r"[\u3040-\u30FF]", text):
        return "ja"

    if re.search(r"[\uAC00-\uD7AF]", text):
        return "ko"

    if re.search(r"[\u4E00-\u9FFF]", text):
        return "zh"

    return None


def calculate_confidence(results):

    scores = {}

    for method, language in results.items():

        if language:
            scores[language] = (
                scores.get(language, 0)
                + WEIGHTS[method]
            )

    if not scores:
        return None, 0

    language = max(scores, key=scores.get)

    return language, scores[language]


# ============================================================
# WEBSITE ANALYSIS
# ============================================================

def analyse_website(url):

    try:

        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()

        if "html" not in response.headers.get(
            "Content-Type", ""
        ).lower():

            return None, 0, None, False

        soup = BeautifulSoup(
            response.text,
            "html.parser"
        )

        html_language = detect_html_language(soup)
        http_language = detect_http_language(response)

        for element in soup([
            "script",
            "style",
            "noscript",
            "svg",
            "nav",
            "footer",
            "header"
        ]):
            element.decompose()

        text = soup.get_text(
            separator=" ",
            strip=True
        )

        if len(text) < 200:
            return None, 0, None, False

        text = text[:15000]

        results = {
            "cld3": detect_cld3(text),
            "langdetect": detect_langdetect(text),
            "html": html_language,
            "http": http_language,
            "script": detect_script_language(text),
        }

        language, confidence = calculate_confidence(results)

        cld3_language = results["cld3"]
        langdetect_language = results["langdetect"]

        disagreement = (
            cld3_language is not None
            and langdetect_language is not None
            and cld3_language != langdetect_language
        )

        return language, confidence, results, disagreement

    except Exception as error:

        print(f"[WEBSITE ERROR] {url}: {error}")

        return None, 0, None, False


# ============================================================
# CITATION EXTRACTION
# ============================================================

def normalize_template_name(template):

    return re.sub(
        r"\s+",
        " ",
        str(template.name).strip()
    ).casefold()


def extract_citations(wikitext):

    code = mwparserfromhell.parse(wikitext)

    for template in code.filter_templates():

        if normalize_template_name(template) not in SUPPORTED_TEMPLATES:
            continue

        if template.has("lang"):
            continue

        if not template.has("url"):
            continue

        url = str(
            template.get("url").value
        ).strip().replace("&amp;", "&")

        if url.startswith(("http://", "https://")):

            yield template, url


def citation_identifier(article, template_name, url):

    value = f"{article}|{template_name}|{url}"

    return hashlib.sha1(
        value.encode("utf-8")
    ).hexdigest()[:12]


# ============================================================
# REVIEW QUEUE
# ============================================================

def load_queue():

    if not QUEUE_FILE.exists():

        return {
            "pending": {},
            "overflow": {},
            "rejected": []
        }

    try:

        with open(QUEUE_FILE, encoding="utf-8") as file:
            queue = json.load(file)

        queue.setdefault("pending", {})
        queue.setdefault("overflow", {})
        queue.setdefault("rejected", [])

        return queue

    except Exception as error:

        print(f"[QUEUE ERROR] {error}")

        return {
            "pending": {},
            "overflow": {},
            "rejected": []
        }


def save_queue(queue):

    with open(
        QUEUE_FILE,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            queue,
            file,
            indent=4,
            ensure_ascii=False
        )


def add_to_review(queue, article, citation):

    identifier = citation["id"]

    if identifier in queue["rejected"]:
        return

    for section in ("pending", "overflow"):

        existing = queue[section].get(article)

        if existing and any(
            item["id"] == identifier
            for item in existing["citations"]
        ):
            return

    if (
        article in queue["pending"]
        or len(queue["pending"]) < MAX_REVIEW_ARTICLES
    ):

        destination = queue["pending"]

    else:

        destination = queue["overflow"]

    destination.setdefault(
        article,
        {"citations": []}
    )

    destination[article]["citations"].append(citation)


def fill_review_slots(queue):

    available = MAX_REVIEW_ARTICLES - len(queue["pending"])

    for article in list(queue["overflow"])[:max(0, available)]:

        queue["pending"][article] = (
            queue["overflow"].pop(article)
        )


# ============================================================
# REVIEW PAGE
# ============================================================

def encode_title(title):

    import base64

    return base64.urlsafe_b64encode(
        title.encode("utf-8")
    ).decode("ascii").rstrip("=")


def decode_title(token):

    import base64

    padding = "=" * ((4 - len(token) % 4) % 4)

    return base64.urlsafe_b64decode(
        token + padding
    ).decode("utf-8")


def read_review_decisions(wikitext):

    decisions = {}

    rows = re.split(
        r"(?m)^\|-\s*$",
        wikitext
    )

    for row in rows:

        marker = re.search(
            r"<!--CLB:([A-Za-z0-9_-]+)-->",
            row
        )

        status = re.search(
            r"(?im)^\|\s*(Pending|Approved|Confirmed|Rejected)\s*$",
            row
        )

        if marker and status:

            try:

                article = decode_title(marker.group(1))

                decisions[article] = status.group(1).capitalize()

            except Exception:
                pass

    return decisions


def apply_approved_citations(site, article, citations):

    page = pywikibot.Page(site, article)

    try:
        original = page.get()

    except (pywikibot.exceptions.NoPageError,
            pywikibot.exceptions.IsRedirectPageError):

        return False

    code = mwparserfromhell.parse(original)

    modified = False

    for citation in citations:

        expected_name = citation["template"].casefold()

        for template in code.filter_templates():

            if normalize_template_name(template) != expected_name:
                continue

            if template.has("lang") or not template.has("url"):
                continue

            current_url = str(
                template.get("url").value
            ).strip().replace("&amp;", "&")

            if current_url != citation["url"]:
                continue

            template.add(
                "lang",
                citation["language"],
                preserve_spacing=True
            )

            modified = True

            break

    if modified:

        if not DRY_RUN:

            page.text = str(code)

            languages = sorted({
                citation["language"]
                for citation in citations
            })

            page.save(
                summary=(
                    f"v{VERSION} Bot added reviewed citation language "
                    f"({', '.join(languages)})"
                ),
                minor=False,
                botflag=True
            )

        else:

            print(f"[DRY RUN] Approved citations: {article}")

    return True


def process_review_decisions(site, queue, wikitext):

    decisions = read_review_decisions(wikitext)

    for article, status in decisions.items():

        if article not in queue["pending"]:
            continue

        citations = queue["pending"][article]["citations"]

        if status in ("Approved", "Confirmed"):

            print(f"[APPROVED] {article}")

            try:

                if apply_approved_citations(
                    site,
                    article,
                    citations
                ):

                    del queue["pending"][article]

            except Exception as error:

                print(f"[APPROVAL ERROR] {article}: {error}")

        elif status == "Rejected":

            print(f"[REJECTED] {article}")

            queue["rejected"].extend(
                citation["id"]
                for citation in citations
            )

            del queue["pending"][article]


def update_review_page(site, queue):

    page = pywikibot.Page(
        site,
        REVIEW_PAGE
    )

    lines = [
        "<!-- Citation Language Bot review page -->",
        '{| class="wikitable sortable"',
        "! Article",
        "! Citations awaiting review",
        "! Manual review",
    ]

    for article, data in queue["pending"].items():

        marker = encode_title(article)

        citations = []

        for citation in data["citations"]:

            url = citation["url"].replace("|", "%7C")

            citations.append(
                f"<code>{citation['id']}</code> "
                f"[{url} {citation['language']}] "
                f"({citation['confidence']}%)"
            )

        lines.extend([
            "|-",
            f"| [[{article}]] <!--CLB:{marker}-->",
            "| " + "<br>".join(citations),
            "| Pending",
        ])

    lines.append("|}")

    new_text = "\n".join(lines)

    if page.exists():

        try:
            old_text = page.get()
        except Exception:
            old_text = ""

    else:
        old_text = ""

    if old_text == new_text:
        return

    if DRY_RUN:
        print("[DRY RUN] Review page would be updated.")
        return

    page.text = new_text

    page.save(
        summary=f"v{VERSION} Bot updated citation review queue",
        minor=False,
        botflag=True
    )


# ============================================================
# MAIN CITATION PROCESSOR
# ============================================================

def process_page(page, queue):

    try:
        original = page.get()

    except (
        pywikibot.exceptions.NoPageError,
        pywikibot.exceptions.IsRedirectPageError
    ):
        return False

    code = mwparserfromhell.parse(original)

    modified = False
    language_counts = {}

    for template in code.filter_templates():

        if normalize_template_name(template) not in SUPPORTED_TEMPLATES:
            continue

        if template.has("lang"):
            continue

        url = None

        if template.has("url"):

            url = str(
                template.get("url").value
            ).strip().replace("&amp;", "&")

        if not url or not url.startswith(("http://", "https://")):
            continue

        language, confidence, results, disagreement = (
            analyse_website(url)
        )

        if not language:
            continue

        template_name = str(template.name).strip()

        identifier = citation_identifier(
            page.title(),
            template_name,
            url
        )

        if confidence >= AUTO_THRESHOLD and not disagreement:

            template.add(
                "lang",
                language,
                preserve_spacing=True
            )

            modified = True

            language_counts[language] = (
                language_counts.get(language, 0) + 1
            )

            print(
                f"[ADDED] {page.title()}: "
                f"{language} ({confidence}%)"
            )

        elif confidence >= REVIEW_THRESHOLD:

            citation = {
                "id": identifier,
                "template": template_name,
                "url": url,
                "language": language,
                "confidence": confidence,
            }

            add_to_review(
                queue,
                page.title(),
                citation
            )

            print(
                f"[REVIEW] {page.title()}: "
                f"{language} ({confidence}%)"
            )

        else:

            print(
                f"[SKIPPED] {page.title()}: "
                f"{confidence}% confidence"
            )

    if not modified:
        return False

    if DRY_RUN:

        print(f"[DRY RUN] Would edit {page.title()}")

        return False

    page.text = str(code)

    languages = ", ".join(
        sorted(language_counts.keys())
    )

    summary = (
        f"{EDIT_SUMMARY} ({languages})"
    )

    page.save(
        summary=summary,
        minor=False,
        botflag=True
    )

    return True


# ============================================================
# ARTICLE GENERATOR
# ============================================================

def build_pages(site):

    from pywikibot.data import api

    request = api.Request(
        site=site,
        parameters={
            "action": "query",
            "list": "querypage",
            "qppage": "Fewestrevisions",
            "qplimit": LIMIT,
        }
    )

    data = request.submit()

    pages = []

    results = (
        data.get("query", {})
        .get("querypage", {})
        .get("results", [])
    )

    for result in results:

        title = result.get("title")

        if title:
            pages.append(pywikibot.Page(site, title))

    return pages


# ============================================================
# MAIN
# ============================================================

def main():

    site = pywikibot.Site(
        SITE_CODE,
        FAMILY
    )

    if PASSWORD:

        from pywikibot.login import ClientLoginManager

        login_manager = ClientLoginManager(
            site=site,
            user=USERNAME
        )

        login_manager.password = PASSWORD
        login_manager.login()

    else:

        site.login()

    print(
        f"Citation Language Bot v{VERSION} started."
    )

    queue = load_queue()

    review_page = pywikibot.Page(
        site,
        REVIEW_PAGE
    )

    if review_page.exists():

        try:
            review_text = review_page.get()
        except Exception:
            review_text = ""

    else:
        review_text = ""

    process_review_decisions(
        site,
        queue,
        review_text
    )

    fill_review_slots(queue)

    pages = build_pages(site)

    print(
        f"Loaded {len(pages)} articles."
    )

    changed = 0

    for page in pages:

        try:

            if process_page(page, queue):
                changed += 1

        except Exception as error:

            print(
                f"[ERROR] {page.title()}: {error}"
            )

        save_queue(queue)

        time.sleep(1)

    fill_review_slots(queue)

    save_queue(queue)

    update_review_page(
        site,
        queue
    )

    print("--------------------------------")

    print(
        f"Articles edited: {changed}"
    )

    print(
        f"Awaiting review: {len(queue['pending'])}"
    )

    print(
        f"Overflow articles: {len(queue['overflow'])}"
    )

    print("Bot completed.")


if __name__ == "__main__":
    main()
