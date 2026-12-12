
import os
import re
import pywikibot
from datetime import datetime, timedelta, timezone
from pywikibot.login import ClientLoginManager

username = os.getenv('WIKI_USERNAME', 'Gayle-Bot')
password = os.getenv('WIKI_PASSWORD', 'MaintBot@ps2kuijk7vaoinj58lof543cg4nhhs8o')

site = pywikibot.Site("sw", "wikipedia")

login_manager = ClientLoginManager(site=site, user=username)
login_manager.password = password
login_manager.login()

# Get articles created within the previous 3 days
now = datetime.now(timezone.utc)
cutoff = now - timedelta(days=31)

params = {
    "action": "query",
    "list": "recentchanges",
    "rctype": "new",
    "rcnamespace": 0,
    "rcstart": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    "rcend": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
    "rcdir": "older",
    "rclimit": "max"
}

pages = {}

while True:
    data = site.simple_request(**params).submit()

    for result in data.get("query", {}).get("recentchanges", []):
        title = result["title"]
        pages[title] = pywikibot.Page(site, title)

    if "continue" not in data:
        break

    params.update(data["continue"])

print(f"Loaded {len(pages)} new articles.")

replacements = {
    "{{Cite web": "{{Rejea tovuti",
    "{{Cite journal": "{{Rejea jarida",
    "{{Cite book": "{{Rejea kitabu",
    "{{Cite news": "{{Rejea habari"
}

for page in pages.values():
    try:
        # Never edit redirects
        if page.isRedirectPage():
            print(f"Skipped redirect: {page.title()}")
            continue

        text = page.text
        newtext = text
        count = 0

        # Rename Tanbihi to Marejeo
        newtext = re.sub(
            r"^(={2,6})\s*Tanbihi\s*\1$",
            r"\1 Marejeo \1",
            newtext,
            flags=re.IGNORECASE | re.MULTILINE
        )

        # Replace English citation templates
        for old, new in replacements.items():
            c = newtext.count(old)
            newtext = newtext.replace(old, new)
            count += c

        # Check existing sections
        sections = re.findall(
            r"^={2,6}\s*(.*?)\s*={2,6}$",
            newtext,
            flags=re.MULTILINE
        )

        has_refs_section = any(
            s.strip().casefold() in
            ["marejeo", "vyanzo", "tanbihi"]
            for s in sections
        )

        # Add Marejeo if references exist
        if not has_refs_section and re.search(r"<ref\b", newtext, re.I):
            newtext = newtext.rstrip() + "\n\n== Marejeo ==\n{{Marejeo}}\n"

        # Add Vyanzo template if no references section
        elif not has_refs_section:
            if "{{Kigezo:Vyanzo}}" not in newtext[:500]:
                newtext = "{{Kigezo:Vyanzo}}\n\n" + newtext.lstrip()

        if newtext != text:
            page.text = newtext
            page.save(
                summary=f"Bot: maintenance and {count} citation templates converted",
                minor=False,
                botflag=True
            )
            print(f"Edited: {page.title()} ({count} templates replaced)")

    except Exception as e:
        print(f"Skipped {page.title()} because {e}")
