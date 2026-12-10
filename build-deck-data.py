#!/usr/bin/env python3
"""Write /decks/data/<slug>.json for every deck page and keep card counts in sync.

Run this after any generate-*.py script, or after editing a deck page by hand:

    python3 build-deck-data.py

Why it exists: deck pages used to put the whole deck inside the import link,
which made links too long for servers and QR codes. Now each deck is a small
JSON file the app downloads from the short link /import?deck=<slug>.

The deck page's visible card list is the source of truth. This script reads
it and then:
  1. writes decks/data/<slug>.json in the exact format the app imports
  2. corrects the card counts shown on the deck page, in decks.html and in
     decks/catalog.json

Deck and card ids are created once and then reused on every later run, so a
deck keeps the same identity in the app no matter how often this is run.
"""
import glob, html, json, os, re, sys, uuid
from urllib.parse import quote
import base64

# Relative to this file so the script works from any clone of the site.
SITE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(SITE, "decks", "data")
SHORT_LINK = "https://stackedflashcards.com/import?deck={slug}"
# Must match FULL_LINK_LIMIT in the deck page script.
FULL_LINK_LIMIT = 6000

CARD_RE = re.compile(
    r'<div class="card-item"><div class="card-front">(.*?)</div><div class="card-back">(.*?)</div></div>',
    re.DOTALL,
)


def hex_to_color(hex_color):
    h = hex_color.lstrip("#")
    return {k: round(int(h[i:i + 2], 16) / 255, 3) for k, i in (("red", 0), ("green", 2), ("blue", 4))}


def normalize_color(color):
    """Return the color in the app's {red, green, blue} shape, or None.

    One generator wrote {hex, r, g, b} instead, which the app cannot read.
    """
    if not isinstance(color, dict):
        return None
    for keys in (("red", "green", "blue"), ("r", "g", "b")):
        if all(isinstance(color.get(k), (int, float)) for k in keys):
            return {name: float(color[k]) for name, k in zip(("red", "green", "blue"), keys)}
    if isinstance(color.get("hex"), str):
        return hex_to_color(color["hex"])
    return None


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    catalog_path = os.path.join(SITE, "decks", "catalog.json")
    catalog = read_json(catalog_path, [])
    catalog_by_slug = {d["slug"]: d for d in catalog}
    counts = {}
    problems = []

    for page_path in sorted(glob.glob(os.path.join(SITE, "decks", "*.html"))):
        slug = os.path.basename(page_path)[:-5]
        with open(page_path, encoding="utf-8") as f:
            page = f.read()

        cards = [(html.unescape(a), html.unescape(b)) for a, b in CARD_RE.findall(page)]
        if not cards or len(cards) != page.count('class="card-item"'):
            problems.append(f"{slug}: could not read every card from the page, skipped")
            continue

        data_path = os.path.join(DATA_DIR, f"{slug}.json")
        old = read_json(data_path, {}) or {}
        # Pages generated before the short-link scheme still carry the deck inline.
        inline = re.search(r"const deckData = (\{.*\});\n", page)
        inline = json.loads(inline.group(1)) if inline else {}

        h1 = re.search(r"<h1>(.*?)</h1>", page, re.DOTALL)
        title = old.get("title") or inline.get("title") or (html.unescape(h1.group(1)).strip() if h1 else slug)
        color = normalize_color(old.get("color")) or normalize_color(inline.get("color"))
        if not color:
            color = hex_to_color(catalog_by_slug.get(slug, {}).get("color", "#007AFF"))

        # Reuse ids so re-running never changes a deck's or a card's identity.
        old_cards = old.get("cards", [])
        by_both = {(c["front"], c["back"]): c["id"] for c in old_cards}
        by_front = {c["front"]: c["id"] for c in old_cards}
        used, out_cards = set(), []
        for front, back in cards:
            card_id = by_both.get((front, back)) or by_front.get(front)
            if not card_id or card_id in used:
                card_id = str(uuid.uuid4())
            used.add(card_id)
            out_cards.append({"id": card_id, "front": front, "back": back})

        deck = {"id": old.get("id") or str(uuid.uuid4()), "title": title, "cards": out_cards, "color": color}
        text = json.dumps(deck, ensure_ascii=False, separators=(",", ":"))
        if text != json.dumps(old, ensure_ascii=False, separators=(",", ":")):
            with open(data_path, "w", encoding="utf-8") as f:
                f.write(text + "\n")

        # Keep the counts printed on the page honest.
        n = len(cards)
        counts[slug] = n
        fixed = re.sub(r"\d+ Cards — Free", f"{n} Cards — Free", page)
        fixed = re.sub(r"<h2>All \d+ Cards</h2>", f"<h2>All {n} Cards</h2>", fixed)
        if fixed != page:
            with open(page_path, "w", encoding="utf-8") as f:
                f.write(fixed)

        encoded = quote(base64.b64encode(text.encode("utf-8")).decode("ascii"), safe="")
        full = len(SHORT_LINK.format(slug=slug) + "&stack=" + encoded)
        link = "deck+stack" if full < FULL_LINK_LIMIT else "deck only"
        print(f"✅ {slug}.json — {n} cards, import link: {link}")

    # catalog.json
    changed = False
    for entry in catalog:
        n = counts.get(entry["slug"])
        if n is not None and entry.get("card_count") != n:
            entry["card_count"] = n
            changed = True
    if changed:
        with open(catalog_path, "w", encoding="utf-8") as f:
            json.dump(catalog, f, indent=2)
    for slug in sorted(set(counts) - set(catalog_by_slug)):
        problems.append(f"{slug}: has a page but no entry in decks/catalog.json")

    # decks.html listing
    listing_path = os.path.join(SITE, "decks.html")
    with open(listing_path, encoding="utf-8") as f:
        listing = f.read()

    def fix_listing(match):
        n = counts.get(match.group(2))
        return match.group(0) if n is None else f"{match.group(1)}{n} cards{match.group(4)}"

    fixed = re.sub(
        r'(<a class="deck-card" href="/decks/([a-z0-9-]+)\.html".*?<span class="deck-count">)(\d+) cards(</span>)',
        fix_listing, listing, flags=re.DOTALL,
    )
    if fixed != listing:
        with open(listing_path, "w", encoding="utf-8") as f:
            f.write(fixed)

    # A data file without a page would be an orphan the app could still download.
    for path in glob.glob(os.path.join(DATA_DIR, "*.json")):
        if os.path.basename(path)[:-5] not in counts:
            problems.append(f"{os.path.basename(path)}: no matching deck page")

    print(f"\n🎉 {len(counts)} decks, {sum(counts.values())} cards")
    for p in problems:
        print(f"⚠️  {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
