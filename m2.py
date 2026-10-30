#!/usr/bin/env python3
"""Pywikibot script for Swahili Wikipedia maintenance and citation-language detection."""

from __future__ import annotations

import os
import re
import json
import time
import hashlib
import base64
from pathlib import Path
from typing import List, Tuple, Optional

import pywikibot
import requests
import mwparserfromhell

from bs4 import BeautifulSoup
from langdetect import detect, DetectorFactory
from pywikibot.exceptions import NoPageError, IsRedirectPageError

DetectorFactory.seed = 0


# ============================================================
# MAINTENANCE CONFIGURATION
# ============================================================

SITE_CODE = "sw"
FAMILY = "wikipedia"

REPORT_PAGE = "Maalum:MarejeoMadogo"

DRY_RUN = False
LIMIT = 50

EDIT_SUMMARY_PREFIX = "Bot: "

MAREJEO_TEMPLATE = "{{Marejeo}}"
NO_SOURCES_TEMPLATE = "{{Kigezo:Vyanzo}}"
NO_SOURCES_TEMPLATES = ["Kigezo:Vyanzo"]

TANBIHI_HEADING = "Tanbihi"
MAREJEO_HEADING = "Marejeo"
VYANZO_HEADING = "Vyanzo"

ADD_IMAGE_FROM_WIKIDATA = False
ADD_REFERENCE_FROM_WIKIDATA = False


# ============================================================
# CITATION-LANGUAGE CONFIGURATION
# ============================================================

CITATION_BOT_VERSION = "1.0.0"

LANGUAGE_REVIEW_PAGE = (
    "Mtumiaji:Gayle-Bot/Ukaguzi wa lugha ya marejeo"
)

LANGUAGE_QUEUE_FILE = Path(
    "citation_language_queue.json"
)

MAX_REVIEW_ARTICLES = 100

AUTO_EDIT_THRESHOLD = 70
REVIEW_THRESHOLD = 50

REQUEST_TIMEOUT = 15

USER_AGENT = "Gayle-Bot Citation Language Maintenance/1.0.0"


# English citation templates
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


# Swahili citation templates
SWAHILI_TEMPLATES = [
    "Rejea tovuti",
    "Rejea habari",
    "Rejea jarida",
]


SUPPORTED_CITATION_TEMPLATES = (
    ENGLISH_TEMPLATES + SWAHILI_TEMPLATES
)


# Weighted language-detection methods
LANGUAGE_WEIGHTS = {
    "cld3": 35,
    "langdetect": 25,
    "html": 20,
    "http": 15,
    "script": 5,
}


# ============================================================
# EXISTING MAINTENANCE FUNCTIONS
# ============================================================

HEADING_RE = re.compile(
    r"^(={2,6})\s*(.*?)\s*\1\s*$",
    re.MULTILINE
)


def normalize_heading_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def section_titles(wikitext: str) -> List[str]:
    titles = []

    for match in HEADING_RE.finditer(wikitext):
        titles.append(
            normalize_heading_text(match.group(2))
        )

    return titles


def has_section(wikitext: str, title: str) -> bool:

    target = normalize_heading_text(title).casefold()

    return any(
        section.casefold() == target
        for section in section_titles(wikitext)
    )


def count_refs(wikitext: str) -> int:

    return len(
        re.findall(
            r"<ref\b[^>]*?>",
            wikitext,
            flags=re.IGNORECASE
        )
    )


def has_image_markup(wikitext: str) -> bool:

    return bool(
        re.search(
            r"\[\[(?:File|Image):",
            wikitext,
            flags=re.IGNORECASE
        )
    )


def top_no_sources_present(wikitext: str) -> bool:

    first_chunk = wikitext[:500]

    for template in NO_SOURCES_TEMPLATES:

        if re.search(
            r"{{\s*" + re.escape(template) + r"\b",
            first_chunk,
            flags=re.IGNORECASE
        ):
            return True

    return False


def remove_existing_no_sources_templates(wikitext: str) -> str:

    for template in NO_SOURCES_TEMPLATES:

        pattern = re.compile(
            r"{{\s*" + re.escape(template) + r"\b[^}]*}}\n?",
            re.IGNORECASE
        )

        wikitext = pattern.sub("", wikitext)

    return wikitext.lstrip()


def rename_tanbihi_to_marejeo(
    wikitext: str
) -> Tuple[str, bool]:

    changed = False

    def replace_heading(match):

        nonlocal changed

        level = match.group(1)

        title = normalize_heading_text(
            match.group(2)
        )

        if title.casefold() == TANBIHI_HEADING.casefold():

            changed = True

            return (
                f"{level} "
                f"{MAREJEO_HEADING} "
                f"{level}"
            )

        return match.group(0)

    new_text = HEADING_RE.sub(
        replace_heading,
        wikitext
    )

    return new_text, changed


def add_marejeo_section_if_needed(
    wikitext: str
) -> Tuple[str, bool]:

    if (
        has_section(wikitext, MAREJEO_HEADING)
        or has_section(wikitext, VYANZO_HEADING)
        or has_section(wikitext, TANBIHI_HEADING)
    ):
        return wikitext, False

    if count_refs(wikitext) == 0:
        return wikitext, False

    addition = (
        f"\n\n== {MAREJEO_HEADING} ==\n"
        f"{MAREJEO_TEMPLATE}\n"
    )

    return wikitext.rstrip() + addition, True


def add_no_sources_template_at_top(
    wikitext: str
) -> Tuple[str, bool]:

    if (
        has_section(wikitext, MAREJEO_HEADING)
        or has_section(wikitext, VYANZO_HEADING)
        or has_section(wikitext, TANBHI_HEADING)
    ):
        return wikitext, False

    if top_no_sources_present(wikitext):
        return wikitext, False

    cleaned = remove_existing_no_sources_templates(
        wikitext
    )

    return f"{NO_SOURCES_TEMPLATE}\n\n{cleaned}", True


def get_wikidata_item(page):

    try:

        item = pywikibot.ItemPage.fromPage(page)

        item.get()

        return item

    except Exception:

        return None


def add_image_from_wikidata(
    wikitext: str,
    item
) -> Tuple[str, bool]:

    if not item or has_image_markup(wikitext):
        return wikitext, False

    try:

        claims = item.claims.get("P18")

        if not claims:
            return wikitext, False

        for claim in claims:

            target = claim.getTarget()

            if isinstance(target, str) and target.strip():

                filename = target.strip()

                insertion = (
                    f"[[File:{filename}|thumb|upright=1.1]]"
                    "\n\n"
                )

                return insertion + wikitext.lstrip(), True

    except Exception:

        return wikitext, False

    return wikitext, False


def add_reference_from_wikidata(
    wikitext: str,
    item
) -> Tuple[str, bool]:

    return wikitext, False


# ============================================================
# LANGUAGE DETECTION
# ============================================================

def normalize_language(language: Optional[str]):

    if not language:
        return None

    language = language.strip().lower()

    language = language.replace("_", "-")

    language = language.split("-")[0]

    aliases = {
        "iw": "he",
        "in": "id",
        "ji": "yi",
    }

    return aliases.get(language, language)


def detect_cld3(text: str):

    try:

        import gcld3

        detector = gcld3.NNetLanguageIdentifier(
            min_num_bytes=0,
            max_num_bytes=1000
        )

        result = detector.FindLanguage(text)

        if result.is_reliable:
            return normalize_language(result.language)

    except Exception:
        pass

    return None


def detect_langdetect(text: str):

    try:

        return normalize_language(
            detect(text)
        )

    except Exception:

        return None


def detect_html_language(soup):

    html = soup.find("html")

    if html:

        language = html.get("lang")

        if language:
            return normalize_language(language)

    return None


def detect_http_language(response):

    language = response.headers.get(
        "Content-Language"
    )

    if language:

        return normalize_language(
            language.split(",")[0].strip()
        )

    return None


def detect_script_language(text: str):

    if re.search(r"[\u3040-\u30FF]", text):
        return "ja"

    if re.search(r"[\uAC00-\uD7AF]", text):
        return "ko"

    if re.search(r"[\u4E00-\u9FFF]", text):
        return "zh"

    return None


def calculate_language_confidence(results):

    scores = {}

    for method, language in results.items():

        if not language:
            continue

        weight = LANGUAGE_WEIGHTS[method]

        scores[language] = (
            scores.get(language, 0) + weight
        )

    if not scores:
        return None, 0

    language = max(
        scores,
        key=scores.get
    )

    confidence = scores[language]

    return language, confidence


def analyse_website(url: str):

    headers = {
        "User-Agent": USER_AGENT
    }

    try:

        response = requests.get(
            url,
            headers=headers,
            timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()

        content_type = response.headers.get(
            "Content-Type",
            ""
        ).lower()

        if "html" not in content_type:
            return None, 0, None, False

        soup = BeautifulSoup(
            response.text,
            "html.parser"
        )

        html_language = detect_html_language(
            soup
        )

        http_language = detect_http_language(
            response
        )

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

        language, confidence = (
            calculate_language_confidence(results)
        )

        cld3_language = results["cld3"]
        langdetect_language = results["langdetect"]

        disagreement = (
            cld3_language is not None
            and langdetect_language is not None
            and cld3_language != langdetect_language
        )

        return (
            language,
            confidence,
            results,
            disagreement
        )

    except Exception as error:

        print(
            f"[LANGUAGE ERROR] {url}: {error}"
        )

        return None, 0, None, False


# ============================================================
# CITATION TEMPLATE PROCESSING
# ============================================================

def normalize_template_name(template):

    name = str(template.name).strip()

    return re.sub(
        r"\s+",
        " ",
        name
    ).casefold()


NORMALIZED_TEMPLATE_NAMES = {
    re.sub(r"\s+", " ", name).casefold()
    for name in SUPPORTED_CITATION_TEMPLATES
}


def citation_template_url(template):

    if not template.has("url"):
        return None

    url = str(
        template.get("url").value
    ).strip()

    url = url.replace("&amp;", "&")

    if not url.startswith(("http://", "https://")):
        return None

    return url


def citation_identifier(article, template_name, url):

    raw = (
        f"{article}|{template_name}|{url}"
    )

    return hashlib.sha1(
        raw.encode("utf-8")
    ).hexdigest()[:12]


# ============================================================
# LANGUAGE REVIEW QUEUE
# ============================================================

def load_language_queue():

    if not LANGUAGE_QUEUE_FILE.exists():

        return {
            "pending": {},
            "overflow": {},
            "rejected": []
        }

    try:

        with open(
            LANGUAGE_QUEUE_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            queue = json.load(file)

        queue.setdefault("pending", {})
        queue.setdefault("overflow", {})
        queue.setdefault("rejected", [])

        return queue

    except Exception as error:

        print(
            f"[QUEUE ERROR] Could not load queue: {error}"
        )

        return {
            "pending": {},
            "overflow": {},
            "rejected": []
        }


def save_language_queue(queue):

    with open(
        LANGUAGE_QUEUE_FILE,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            queue,
            file,
            indent=4,
            ensure_ascii=False
        )


def add_language_review(
    queue,
    article,
    citation
):

    citation_id = citation["id"]

    if citation_id in queue["rejected"]:
        return

    for section in ("pending", "overflow"):

        article_data = queue[section].get(article)

        if article_data:

            if any(
                item["id"] == citation_id
                for item in article_data["citations"]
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
        {
            "citations": []
        }
    )

    destination[article]["citations"].append(
        citation
    )


def fill_review_slots(queue):

    available = (
        MAX_REVIEW_ARTICLES
        - len(queue["pending"])
    )

    if available <= 0:
        return

    for article in list(queue["overflow"].keys())[:available]:

        queue["pending"][article] = (
            queue["overflow"].pop(article)
        )


# ============================================================
# MANUAL REVIEW PAGE
# ============================================================

def encode_article_title(title):

    return base64.urlsafe_b64encode(
        title.encode("utf-8")
    ).decode("ascii").rstrip("=")


def decode_article_title(token):

    padding = "=" * (
        (4 - len(token) % 4) % 4
    )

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

        status_match = re.search(
            r"(?im)^\|\s*(Pending|Approved|Confirmed|Rejected)\s*$",
            row
        )

        if not marker or not status_match:
            continue

        try:

            article = decode_article_title(
                marker.group(1)
            )

            status = status_match.group(1).capitalize()

            decisions[article] = status

        except Exception:
            continue

    return decisions


def apply_reviewed_citations(
    site,
    article,
    citations
):

    page = pywikibot.Page(
        site,
        article
    )

    try:

        original = page.get()

    except (NoPageError, IsRedirectPageError):

        return False

    code = mwparserfromhell.parse(original)

    modified = False

    citation_templates = list(
        code.filter_templates()
    )

    for citation in citations:

        expected_name = citation["template"].casefold()

        expected_url = citation["url"]

        for template in citation_templates:

            if normalize_template_name(template) != expected_name:
                continue

            if citation_template_url(template) != expected_url:
                continue

            if template.has("lang"):
                continue

            template.add(
                "lang",
                citation["language"],
                preserve_spacing=True
            )

            modified = True

    if modified:

        page.text = str(code)

        languages = sorted({
            citation["language"]
            for citation in citations
        })

        summary = (
            EDIT_SUMMARY_PREFIX
            + f"v{CITATION_BOT_VERSION} "
            + "added reviewed citation language "
            + f"({', '.join(languages)})"
        )

        if not DRY_RUN:

            page.save(
                summary=summary,
                minor=False,
                botflag=True
            )

        else:

            print(
                f"[DRY RUN] Would apply reviewed citations "
                f"to {article}"
            )

    return True


def process_review_decisions(
    site,
    queue,
    review_wikitext
):

    decisions = read_review_decisions(
        review_wikitext
    )

    for article, status in decisions.items():

        if article not in queue["pending"]:
            continue

        citations = queue["pending"][article]["citations"]

        if status in ("Approved", "Confirmed"):

            print(
                f"[APPROVED] Applying citations for {article}"
            )

            try:

                successful = apply_reviewed_citations(
                    site,
                    article,
                    citations
                )

                if successful:

                    del queue["pending"][article]

            except Exception as error:

                print(
                    f"[REVIEW ERROR] {article}: {error}"
                )

        elif status == "Rejected":

            print(
                f"[REJECTED] {article}"
            )

            for citation in citations:

                if citation["id"] not in queue["rejected"]:

                    queue["rejected"].append(
                        citation["id"]
                    )

            del queue["pending"][article]


def update_language_review_page(
    site,
    queue
):

    page = pywikibot.Page(
        site,
        LANGUAGE_REVIEW_PAGE
    )

    lines = [
        "<!-- Citation Language Bot review page -->",
        "<!-- Set the final column to Pending, Approved, Confirmed or Rejected. -->",
        "<!-- Approved/Confirmed applies the suggested languages. Rejected prevents re-queueing. -->",
        '{| class="wikitable sortable"',
        "! Article",
        "! Citations awaiting review",
        "! Manual review",
    ]

    for article, data in queue["pending"].items():

        token = encode_article_title(
            article
        )

        citations = []

        for citation in data["citations"]:

            safe_url = (
                citation["url"]
                .replace(" ", "%20")
                .replace("|", "%7C")
            )

            citations.append(
                f"<code>{citation['id']}</code> "
                f"[{safe_url} {safe_url}] "
                f"({citation['language']}; "
                f"{citation['confidence']}%)"
            )

        lines.extend([
            "|-",
            f"| [[{article}]] <!--CLB:{token}-->",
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

        print(
            "[DRY RUN] Language review page would be updated."
        )

        return

    page.text = new_text

    page.save(
        summary=(
            f"v{CITATION_BOT_VERSION} "
            "Bot updated citation language review queue"
        ),
        minor=False,
        botflag=True
    )


# ============================================================
# INTEGRATED CITATION-LANGUAGE PROCESSOR
# ============================================================

def add_citation_languages(
    wikitext,
    article,
    queue
):

    if mwparserfromhell is None:

        print(
            "[WARNING] mwparserfromhell is unavailable."
        )

        return wikitext, 0, {}

    code = mwparserfromhell.parse(
        wikitext
    )

    modified = False

    automatic_edits = {}

    for template in code.filter_templates():

        template_name = normalize_template_name(
            template
        )

        if template_name not in NORMALIZED_TEMPLATE_NAMES:
            continue

        if template.has("lang"):
            continue

        url = citation_template_url(
            template
        )

        if not url:
            continue

        original_template_name = str(
            template.name
        ).strip()

        language, confidence, results, disagreement = (
            analyse_website(url)
        )

        if not language:
            continue

        identifier = citation_identifier(
            article,
            original_template_name,
            url
        )

        # Strong disagreement between CLD3 and langdetect
        # prevents automatic editing.

        if (
            confidence >= AUTO_EDIT_THRESHOLD
            and not disagreement
        ):

            template.add(
                "lang",
                language,
                preserve_spacing=True
            )

            modified = True

            automatic_edits[language] = (
                automatic_edits.get(language, 0) + 1
            )

            print(
                f"[LANGUAGE ADDED] {article}: "
                f"{language} ({confidence}%)"
            )

        elif confidence >= REVIEW_THRESHOLD:

            citation = {
                "id": identifier,
                "template": original_template_name,
                "url": url,
                "language": language,
                "confidence": confidence,
                "disagreement": disagreement,
            }

            add_language_review(
                queue,
                article,
                citation
            )

            print(
                f"[LANGUAGE REVIEW] {article}: "
                f"{language} ({confidence}%)"
            )

        else:

            print(
                f"[LANGUAGE SKIPPED] {article}: "
                f"confidence {confidence}%"
            )

    if modified:

        return str(code), sum(automatic_edits.values()), automatic_edits

    return wikitext, 0, automatic_edits


# ============================================================
# INTEGRATED PAGE PROCESSING
# ============================================================

def process_page(
    page,
    queue
):

    try:

        text = page.get()

    except (NoPageError, IsRedirectPageError):

        return False, "skipped"

    original = text

    maintenance_changes = []

    # Rename Tanbihi to Marejeo
    text, did_rename = rename_tanbihi_to_marejeo(
        text
    )

    if did_rename:
        maintenance_changes.append("renamed Tanbihi")


    # Add Marejeo section
    text, did_add = add_marejeo_section_if_needed(
        text
    )

    if did_add:
        maintenance_changes.append("added Marejeo section")


    # Add missing-source template
    text, did_nosrc = add_no_sources_template_at_top(
        text
    )

    if did_nosrc:
        maintenance_changes.append("added sources template")


    # Wikidata image
    item = None

    if ADD_IMAGE_FROM_WIKIDATA:

        item = get_wikidata_item(
            page
        )

        text, did_img = add_image_from_wikidata(
            text,
            item
        )

        if did_img:
            maintenance_changes.append("added Wikidata image")


    # Wikidata reference
    if ADD_REFERENCE_FROM_WIKIDATA:

        text, did_reference = add_reference_from_wikidata(
            text,
            item
        )

        if did_reference:
            maintenance_changes.append("added Wikidata reference")


    # Citation-language processing is integrated here.
    # It operates on the same page text as the maintenance functions.

    text, language_count, language_edits = (
        add_citation_languages(
            text,
            page.title(),
            queue
        )
    )

    # Save all changes together in one page edit.

    if text == original:

        if language_count == 0 and not maintenance_changes:
            return False, "no change"

    summary_parts = []

    if maintenance_changes:

        summary_parts.append(
            "fixed references"
        )

    if language_count:

        languages = ", ".join(
            sorted(language_edits.keys())
        )

        summary_parts.append(
            f"v{CITATION_BOT_VERSION} "
            f"added citation language ({languages})"
        )

    summary = (
        EDIT_SUMMARY_PREFIX
        + "; ".join(summary_parts)
    )

    if not DRY_RUN:

        page.text = text

        page.save(
            summary=summary,
            minor=False,
            botflag=True
        )

    else:

        print(
            f"[DRY RUN] Would edit {page.title()}"
        )

    if maintenance_changes or language_count:

        return True, summary

    return False, "review queued or no change"


# ============================================================
# EXISTING PAGE GENERATOR
# ============================================================

def build_pages_from_report(site):

    from pywikibot.data import api

    req = api.Request(
        site=site,
        parameters={
            "action": "query",
            "list": "querypage",
            "qppage": "Fewestrevisions",
            "qplimit": LIMIT
        }
    )

    data = req.submit()

    pages = []

    for result in (
        data.get("query", {})
        .get("querypage", {})
        .get("results", [])
    ):

        title = result.get("title", "")

        if title:

            pages.append(
                pywikibot.Page(site, title)
            )

    return pages


# ============================================================
# MAIN
# ============================================================

def main():

    username = os.getenv(
        "WIKI_USERNAME",
        "Gayle-Bot"
    )

    password = os.getenv(
        "WIKI_PASSWORD"
    )

    site = pywikibot.Site(
        SITE_CODE,
        FAMILY
    )

    # Authenticate without storing credentials in the script.

    if password:

        from pywikibot.login import ClientLoginManager

        login_manager = ClientLoginManager(
            site=site,
            user=username
        )

        login_manager.password = password

        login_manager.login()

    else:

        site.login()

    print(
        f"Maintenance Bot started on {SITE_CODE}.wikipedia.org"
    )

    # Load persistent language review queue.

    queue = load_language_queue()

    # Read existing manual review decisions.

    review_page = pywikibot.Page(
        site,
        LANGUAGE_REVIEW_PAGE
    )

    if review_page.exists():

        try:

            review_text = review_page.get()

        except Exception:

            review_text = ""

    else:

        review_text = ""

    # Process approvals, confirmations and rejections.

    process_review_decisions(
        site,
        queue,
        review_text
    )

    # Fill any available review-page slots from overflow.

    fill_review_slots(
        queue
    )

    save_language_queue(
        queue
    )

    # Load maintenance articles.

    pages = build_pages_from_report(
        site
    )

    if LIMIT:
        pages = pages[:LIMIT]

    print(
        f"Loaded {len(pages)} pages."
    )

    done = 0

    for page in pages:

        try:

            changed, status = process_page(
                page,
                queue
            )

            print(
                f"{page.title()}: {status}"
            )

            if changed:
                done += 1

            # Save the queue as the bot processes articles.

            save_language_queue(
                queue
            )

        except Exception as error:

            print(
                f"{page.title()}: error: {error}"
            )

    # Transfer overflow entries into the review page.

    fill_review_slots(
        queue
    )

    save_language_queue(
        queue
    )

    # Update the dedicated language-review page.

    update_language_review_page(
        site,
        queue
    )

    print(
        f"Finished. Changed {done} pages."
    )

    print(
        f"Articles awaiting language review: "
        f"{len(queue['pending'])}"
    )

    print(
        f"Articles in overflow queue: "
        f"{len(queue['overflow'])}"
    )


if __name__ == "__main__":

    main()
