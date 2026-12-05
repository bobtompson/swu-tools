#!/usr/bin/env python3
"""
Validate a SWUDB deck for Premier, Eternal, and Twin Suns legality.
"""

import argparse
from collections import Counter
from urllib.parse import urlparse

import requests

import lib.swudb as swudb

# SWUDB deckFormat enum (from the site's own code): 1=Premier, 2=TwinSuns,
# 3=Trilogy. There is no Eternal code — Eternal decks are saved as Premier
# format, and only legality checks can tell them apart. Code 3 is deliberately
# NOT mapped here: detect_deck_type then falls back to the structural check,
# so a deck saved as Trilogy format is treated as Premier-style — which is
# what trilogy_validator's per-deck validation expects.
DECK_FORMATS = {
    1: "Premier-style constructed",
    2: "Twin Suns",
}

# Format-legality constants and rules live in lib/swudb.py — single source of
# truth for set lists, rotation, pre-release flips, and suspensions.
from lib import swuforge  # noqa: E402
from lib.swudb import (  # noqa: E402
    PREMIER_LEGAL_SETS,
    BASE_MIN_DECK_SIZE_MODIFIERS,
    CONSTRUCTED_MIN_DECK_SIZE,
    ETERNAL_BANNED_CARDS,
    LIMITED_MIN_DECK_SIZE,
    TWIN_SUNS_MIN_DECK_SIZE,
    PREMIER_SUSPENDED_CARDS,
    get_sets_catalog,
    set_legality,
)

HEROISM_ASPECT_ID = 5
VILLAINY_ASPECT_ID = 6
ALIGNMENT_ASPECT_IDS = {
    HEROISM_ASPECT_ID: "Heroism",
    VILLAINY_ASPECT_ID: "Villainy",
}

# Full SWUDB aspect id -> name mapping (ids appear in frontsideAspects and
# the deck-level 'aspects' list).
ASPECT_NAMES = {
    1: "Aggression",
    2: "Command",
    3: "Cunning",
    4: "Vigilance",
    5: "Heroism",
    6: "Villainy",
}


def aspect_names(aspect_ids):
    """Sorted, de-duplicated aspect names for a list of SWUDB aspect ids."""
    return [ASPECT_NAMES[a] for a in sorted(set(aspect_ids or [])) if a in ASPECT_NAMES]


def is_swudb_url(input_str):
    """Check if input is a SWUDB deck URL."""
    try:
        parsed = urlparse(input_str)
        return parsed.netloc in ("swudb.com", "www.swudb.com") and "/deck/" in parsed.path
    except Exception:
        return False


def is_deck_url(input_str):
    """Check if input is a deck URL from a supported site (SWUDB or SWU Forge)."""
    return is_swudb_url(input_str) or swuforge.is_swuforge_url(input_str)


def extract_deck_id(url):
    """Extract the deck ID from a SWUDB or SWU Forge deck URL."""
    if swuforge.is_swuforge_url(url):
        return swuforge.extract_deck_id(url)
    parsed = urlparse(url)
    path_parts = parsed.path.strip("/").split("/")
    if len(path_parts) >= 2 and path_parts[0] == "deck":
        return path_parts[1]
    return None


def fetch_deck_from_url(url):
    """Fetch a deck as a SWUDB-shaped payload.

    SWUDB URLs return the site's own API response; SWU Forge URLs are
    converted to the same shape by lib.swuforge (card details come from the
    local swu-db cache).
    """
    if swuforge.is_swuforge_url(url):
        return swuforge.fetch_deck(url)

    deck_id = extract_deck_id(url)
    if not deck_id:
        raise ValueError(f"Could not extract deck ID from URL: {url}")

    api_url = f"https://www.swudb.com/api/deck/{deck_id}"
    response = requests.get(api_url, timeout=30)
    if response.status_code == 404:
        raise ValueError(
            f"Deck not found at {api_url} (404). "
            "If the deck page loads in a browser, it is likely set to Private — "
            "the SWUDB API only serves Public or Unlisted decks. "
            "Open the deck on swudb.com and change visibility to Unlisted."
        )
    response.raise_for_status()
    return response.json()


def format_card_name(card_data):
    """Format a card name with title if present."""
    name = card_data.get("cardName", "")
    title = card_data.get("title", "")
    if title:
        return f"{name} - {title}"
    return name


def card_printing_label(card_data):
    """Format a card with set/number for human-readable errors."""
    card_name = format_card_name(card_data)
    set_abbr = card_data.get("defaultExpansionAbbreviation", "?")
    number = str(card_data.get("defaultCardNumber", "?")).zfill(3)
    return f"{card_name} ({set_abbr} {number})"


def extract_alignment(card_data):
    """Return Heroism/Villainy from a leader's front-side aspects, if present."""
    frontside_aspects = card_data.get("frontsideAspects") or []
    alignments = [
        ALIGNMENT_ASPECT_IDS[aspect_id]
        for aspect_id in frontside_aspects
        if aspect_id in ALIGNMENT_ASPECT_IDS
    ]
    return alignments[0] if alignments else None


def normalize_deck(data):
    """Normalize SWUDB deck payload into structures used by validation."""
    leaders = [card for card in [data.get("leader"), data.get("secondLeader")] if card]
    base = data.get("base")

    mainboard = []
    sideboard = []

    for entry in data.get("shuffledDeck", []):
        card = entry.get("card")
        if not card:
            continue

        count = entry.get("count", 0) or 0
        sideboard_count = entry.get("sideboardCount", 0) or 0

        if count > 0:
            mainboard.append(
                {
                    "card": card,
                    "quantity": count,
                    "card_id": card.get("cardId"),
                    "name": format_card_name(card),
                    "set": card.get("defaultExpansionAbbreviation", ""),
                }
            )

        if sideboard_count > 0:
            sideboard.append(
                {
                    "card": card,
                    "quantity": sideboard_count,
                    "card_id": card.get("cardId"),
                    "name": format_card_name(card),
                    "set": card.get("defaultExpansionAbbreviation", ""),
                }
            )

    return {
        "title": data.get("deckName", "Unknown Deck"),
        "url": data.get("deckUrl") or f"https://www.swudb.com/deck/{data.get('deckId', '')}",
        "deck_format_code": data.get("deckFormat"),
        "leaders": leaders,
        "base": base,
        "mainboard": mainboard,
        "sideboard": sideboard,
        "aspects": data.get("aspects") or [],
        # Format the deck's owner picked, when the source says (SWU Forge).
        "declared_format": data.get("declaredFormat"),
    }


def is_limited(deck):
    """True when a deck is a Limited (draft / sealed) deck.

    A source that states the format decides it (SWU Forge, or a sorted .md
    file's Format line). Otherwise it is inferred: a one-leader deck too small
    for constructed but big enough for Limited can only be a Limited deck.
    """
    declared = deck.get("declared_format")
    if declared:
        return declared == "Limited"
    if len(deck["leaders"]) != 1:
        return False
    count = sum(card["quantity"] for card in deck["mainboard"])
    return (
        min_deck_size(deck, LIMITED_MIN_DECK_SIZE)
        <= count
        < min_deck_size(deck, CONSTRUCTED_MIN_DECK_SIZE)
    )


def detect_deck_type(deck):
    """Detect deck type: Limited first, then SWUDB metadata, then structure."""
    if is_limited(deck):
        return "Limited"

    deck_format_code = deck["deck_format_code"]
    if deck_format_code in DECK_FORMATS:
        return DECK_FORMATS[deck_format_code]

    leader_count = len(deck["leaders"])
    if leader_count == 2:
        return "Twin Suns"
    if leader_count == 1:
        return "Premier-style constructed"
    return "Unknown / malformed"


def get_premier_reprint_names():
    """Build the set of full card names printed in Premier-legal sets.

    Names use format_card_name's "Name - Subtitle" shape (lowercased) so
    unique cards match their reprints — a reprint shares both name and
    subtitle (e.g. Chopper Base - Atollon, SOR 030 reprinted as JTL 029).
    """
    premier_names = set()
    for set_abbr in PREMIER_LEGAL_SETS:
        set_df = swudb.get_swu_list(set_abbr.lower())
        if set_df is None:
            continue
        for _, row in set_df.iterrows():
            name = row.get("Name")
            if not isinstance(name, str) or not name.strip():
                continue
            subtitle = row.get("Subtitle")
            # A missing Subtitle is NaN, which is truthy — hence isinstance.
            subtitle = subtitle.strip() if isinstance(subtitle, str) else ""
            full_name = f"{name.strip()} - {subtitle}" if subtitle else name.strip()
            premier_names.add(full_name.lower())
    return premier_names


def min_deck_size(deck, format_minimum):
    """Minimum main-deck size for a deck: the format minimum (50 constructed,
    80 Twin Suns) adjusted by the base's text (Thermal Oscillator -5, Data
    Vault +10). Decks may always go over the minimum."""
    base = deck.get("base") or {}
    name = (base.get("cardName") or "").strip()
    return format_minimum + BASE_MIN_DECK_SIZE_MODIFIERS.get(name, 0)


def min_deck_size_reason(deck, format_minimum, label="Main deck"):
    """Failure text when the main deck is under its minimum size, else None."""
    count = sum(card["quantity"] for card in deck["mainboard"])
    minimum = min_deck_size(deck, format_minimum)
    if count >= minimum:
        return None
    base_note = ""
    if minimum != format_minimum:
        base_note = f" (minimum is {minimum} with {deck['base']['cardName']})"
    return f"{label} must contain at least {minimum} cards; found {count}.{base_note}"


def validate_constructed_structure(deck, max_copies):
    """Validate the shared one-leader constructed structure."""
    reasons = []

    if len(deck["leaders"]) != 1:
        reasons.append(f"Expected exactly 1 leader; found {len(deck['leaders'])}.")

    if deck["base"] is None:
        reasons.append("Expected exactly 1 base; found 0.")

    size_reason = min_deck_size_reason(deck, CONSTRUCTED_MIN_DECK_SIZE)
    if size_reason:
        reasons.append(size_reason)

    sideboard_count = sum(card["quantity"] for card in deck["sideboard"])
    if sideboard_count > 10:
        reasons.append(f"Sideboard can contain at most 10 cards; found {sideboard_count}.")

    copies_by_card = Counter()
    for entry in deck["mainboard"]:
        key = entry["card_id"] or entry["name"]
        copies_by_card[key] += entry["quantity"]

    for entry in deck["sideboard"]:
        key = entry["card_id"] or entry["name"]
        copies_by_card[key] += entry["quantity"]

    for entry in deck["mainboard"] + deck["sideboard"]:
        key = entry["card_id"] or entry["name"]
        total = copies_by_card[key]
        if total > max_copies:
            reasons.append(
                f"{card_printing_label(entry['card'])} exceeds the {max_copies}-copy limit with {total} copies."
            )
            copies_by_card[key] = -1

    return reasons


def validate_premier(deck, premier_reprint_names, catalog=None):
    """Validate Premier legality.

    For each printing, checks:
      - card-name bans (PREMIER_SUSPENDED_CARDS)
      - the printing's set legality via set_legality() (which handles
        promo/OP-set parent inheritance, rotation, exclusion, and the
        pre-release auto-flip)
      - reprint-by-name fallback so a card printed in a non-legal set still
        passes if it also exists in any Premier-legal main set
    """
    reasons = validate_constructed_structure(deck, max_copies=3)
    if catalog is None:
        catalog = get_sets_catalog()

    # Leaders and bases live outside the main deck, so check them separately:
    # the same suspension, set-legality, and reprint rules apply to them.
    for card in deck["leaders"] + ([deck["base"]] if deck["base"] else []):
        name = format_card_name(card)
        set_abbr = (card.get("defaultExpansionAbbreviation") or "").upper()
        if name in PREMIER_SUSPENDED_CARDS:
            reasons.append(f"{card_printing_label(card)} is suspended in Premier.")
        elif not set_legality(set_abbr, catalog)["premier"] and (
            name.strip().lower() not in premier_reprint_names
        ):
            reasons.append(
                f"{card_printing_label(card)} is from {set_abbr}, which is not "
                f"Premier-legal, and the card has no sourced Premier-legal reprint."
            )

    for entry in deck["mainboard"] + deck["sideboard"]:
        card = entry["card"]
        set_abbr = entry["set"]
        name = entry["name"]
        lower_name = name.strip().lower()

        if name in PREMIER_SUSPENDED_CARDS:
            reasons.append(f"{card_printing_label(card)} is suspended in Premier.")
            continue

        # The printing itself is Premier-legal — accept and move on. This also
        # auto-accepts promo / OP / prerelease printings whose parent set is legal.
        if set_legality(set_abbr, catalog)["premier"]:
            continue

        # Non-legal printing. Allow it through only if the card name is sourced
        # from a Premier-legal main set (the reprint rule).
        if lower_name in premier_reprint_names:
            continue

        reasons.append(
            f"{card_printing_label(card)} is from {set_abbr}, which is not "
            f"Premier-legal, and the card has no sourced Premier-legal reprint."
        )

    return dedupe_reasons(reasons)


def eternal_ban(card):
    """The ETERNAL_BANNED_CARDS note for a card, or None if it's legal.

    Matches the full "Name - Subtitle" or the bare name, since bases are keyed
    by name alone (SWUDB gives them the planet as a subtitle).
    """
    full_name = format_card_name(card)
    bare_name = (card.get("cardName") or "").strip()
    return ETERNAL_BANNED_CARDS.get(full_name) or ETERNAL_BANNED_CARDS.get(bare_name)


def validate_eternal(deck):
    """Validate Eternal legality: constructed structure (same as Premier) plus
    card-name bans (ETERNAL_BANNED_CARDS). No rotation — every set
    is legal."""
    reasons = validate_constructed_structure(deck, max_copies=3)
    cards = deck["leaders"] + ([deck["base"]] if deck["base"] else [])
    cards += [entry["card"] for entry in deck["mainboard"] + deck["sideboard"]]
    for card in cards:
        note = eternal_ban(card)
        if note:
            reasons.append(f"{card_printing_label(card)} is banned in Eternal {note}.")
    return dedupe_reasons(reasons)


def validate_limited(deck):
    """Validate Limited (draft / sealed) legality.

    1 leader, 1 base, and a 30-card minimum main deck (adjusted by the base
    like any other format). Every card is legal — no rotation, no suspensions
    — and there is no limit on copies of a card or on sideboard size, since
    the pool is whatever was opened.
    """
    reasons = []

    if len(deck["leaders"]) != 1:
        reasons.append(f"Expected exactly 1 leader; found {len(deck['leaders'])}.")

    if deck["base"] is None:
        reasons.append("Expected exactly 1 base; found 0.")

    size_reason = min_deck_size_reason(deck, LIMITED_MIN_DECK_SIZE)
    if size_reason:
        reasons.append(size_reason)

    return dedupe_reasons(reasons)


def validate_twin_suns(deck):
    """Validate Twin Suns legality; no cards are currently suspended here."""
    reasons = []

    leader_count = len(deck["leaders"])
    if leader_count != 2:
        reasons.append(f"Twin Suns requires exactly 2 leaders; found {leader_count}.")

    if deck["base"] is None:
        reasons.append("Twin Suns requires exactly 1 base; found 0.")

    size_reason = min_deck_size_reason(deck, TWIN_SUNS_MIN_DECK_SIZE, label="Twin Suns main deck")
    if size_reason:
        reasons.append(size_reason)

    if leader_count == 2:
        leader_alignments = [extract_alignment(leader) for leader in deck["leaders"]]
        explicit = [a for a in leader_alignments if a is not None]
        if len(explicit) == 2 and explicit[0] != explicit[1]:
            reasons.append(
                "Twin Suns leaders must not mix Heroism and Villainy on their front side."
            )

    copies_by_card = Counter()
    for entry in deck["mainboard"] + deck["sideboard"]:
        key = entry["card_id"] or entry["name"]
        copies_by_card[key] += entry["quantity"]

    for entry in deck["mainboard"] + deck["sideboard"]:
        key = entry["card_id"] or entry["name"]
        total = copies_by_card[key]
        card_max = entry["card"].get("alternativeDeckMaximum")
        max_copies = card_max if isinstance(card_max, int) and card_max > 0 else 1
        if total > max_copies:
            reasons.append(
                f"{card_printing_label(entry['card'])} exceeds the Twin Suns limit of {max_copies} with {total} copies."
            )
            copies_by_card[key] = -1

    return dedupe_reasons(reasons)


def dedupe_reasons(reasons):
    """Preserve order while removing duplicate reason strings."""
    return list(dict.fromkeys(reasons))


def print_status(label, reasons):
    """Print a validation result section."""
    if reasons:
        print(f"{label}: INVALID")
        for reason in reasons:
            print(f"  - {reason}")
    else:
        print(f"{label}: VALID")


def main():
    parser = argparse.ArgumentParser(
        description="Validate a SWUDB or SWU Forge deck for Premier, Eternal, Twin Suns, and Limited legality."
    )
    parser.add_argument("url", help="SWUDB or SWU Forge deck URL")
    args = parser.parse_args()

    if not is_deck_url(args.url):
        print(f"Error: Invalid SWUDB / SWU Forge deck URL: {args.url}")
        raise SystemExit(1)

    try:
        deck_data = fetch_deck_from_url(args.url)
    except requests.RequestException as exc:
        print(f"Error fetching deck: {exc}")
        raise SystemExit(1) from exc
    except ValueError as exc:
        print(f"Error: {exc}")
        raise SystemExit(1) from exc

    deck = normalize_deck(deck_data)
    detected_deck_type = detect_deck_type(deck)
    premier_reprint_names = get_premier_reprint_names()

    premier_reasons = validate_premier(deck, premier_reprint_names)
    eternal_reasons = validate_eternal(deck)
    twin_suns_reasons = validate_twin_suns(deck)
    limited_reasons = validate_limited(deck)

    print(f"# {deck['title']}")
    print(f"URL: {args.url}")
    print(f"Detected deck type: {detected_deck_type}")
    print()
    print_status("Premier", premier_reasons)
    print()
    print_status("Eternal", eternal_reasons)
    print()
    print_status("Twin Suns", twin_suns_reasons)
    print()
    print_status("Limited", limited_reasons)


if __name__ == "__main__":
    main()
