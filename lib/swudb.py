import datetime as dt
import json
import os

import pandas as pd
import requests

# Main numbered booster sets in release order — "set 1" (SOR) through "set 9"
# (HMW, Homeworlds, 10/9/26), then "set 10" SKY (Legacy of Skywalker,
# 2/12/27). Supplemental products go in SUB_SETS instead.
# Rest of the 2027 schedule (codes TBD — add each here once announced):
# System Overload (set 11, 5/7/27), Icons 2028 (a sub set, likely IC28,
# August 2027), Galaxy at War (set 12, October 2027). Also announced: starting with set 10, every main set ships
# with two Twin Suns decks, following the TS26 model — the sub set code holds
# only the new Twin Suns-exclusive cards (Premier-excluded, like TS26), and
# the rest of each deck is reprints carrying their own sets' codes.
MAIN_SETS = ['sor', 'shd', 'twi', 'jtl', 'lof', 'sec', 'law', 'ash', 'hmw', 'sky']

# Sub sets — supplemental products between main sets, in release order.
# IBH (Intro Battle: Hoth, 10/3/25) and IC27 (Icons 2027 Edition, 11/21/26)
# are Premier-legal; TS26 (Twin Suns 2026 pre-con cards, 5/8/26) is
# Twin Suns / Eternal only. Premier legality lives in the PREMIER_* sets below.
SUB_SETS = ['ibh', 'ts26', 'ic27']

# Supported set abbreviations for card lookups
VALID_SETS = MAIN_SETS + SUB_SETS

# Uppercase versions for scripts that work with SWUDB deck/set identifiers
MAIN_SETS_UPPER = [set_name.upper() for set_name in MAIN_SETS]
SUB_SETS_UPPER = [set_name.upper() for set_name in SUB_SETS]
VALID_SETS_UPPER = [set_name.upper() for set_name in VALID_SETS]

# Directory for cached card data
CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'card_data')

# Threshold (in card count) above which a parent-less set is considered a
# main-class release (main set or sub set) rather than a promo / convention /
# store-showdown product. Captures main booster sets (~250+ cards), TS26 (84),
# and IBH (104); excludes promo bundles (≤48 cards).
MAIN_SET_CARD_THRESHOLD = 80

# ===== Format legality =====
#
# Edit the four PREMIER_* sets below when sets release, rotate, or are
# announced. Eternal and Twin Suns have no rotation (Eternal's only bans are
# card-name bans in ETERNAL_BANNED_CARDS), so they are not
# configured per-set; everything in /sets is legal there.
# Promo/OP-set parent inheritance and the pre-release auto-flip are derived by
# set_legality() from the /sets catalog and today's date.

# Currently Premier-legal sets (main sets and sub sets). Update on rotation:
# sets rotate a whole block at a time (see ROTATION_BLOCKS). Block A (JTL,
# LOF, SEC) rotates out when Legacy of Skywalker (set 10, first 2027 set)
# releases.
PREMIER_LEGAL_SETS = {"JTL", "LOF", "IBH", "SEC", "LAW", "ASH", "HMW"}

# Upcoming sets that auto-flip Premier-legal at (release_date - PRERELEASE_DAYS),
# or at their PREMIER_LEGAL_DATE_OVERRIDES date when one is set.
# After release, optionally move to PREMIER_LEGAL_SETS for clarity.
PREMIER_PENDING_SETS = {"IC27", "SKY"}

# Sets explicitly rotated out of Premier (legal in Eternal / Twin Suns only).
PREMIER_ROTATED_SETS = {"SOR", "SHD", "TWI"}

# Main-class sets that are never Premier-legal (currently TS26 — Twin-Suns-only).
PREMIER_EXCLUDED_SETS = {"TS26"}

# Rotation block per set — the letter printed in the rotation symbol at the
# bottom of each card. Premier-only: a whole block rotates out together when
# the first set of the year releases. '' = the original, unlettered block
# (already rotated). Sets absent from the map (TS26 — Twin Suns / Eternal
# only) have no block. Promo / OP sets inherit their parent's block.
ROTATION_BLOCKS = {
    "SOR": "", "SHD": "", "TWI": "",
    "JTL": "A", "LOF": "A", "SEC": "A",
    "IBH": "B", "LAW": "B", "ASH": "B", "HMW": "B", "IC27": "B",
    "SKY": "C",
}


def rotation_block(set_id, catalog=None):
    """Return a set's rotation block: 'A' / 'B' / 'C', '' for the unlettered first
    block, or None when blocks don't apply (TS26, unknown sets).

    Pass the /sets catalog to resolve promo / OP sets through parentSetId.
    """
    set_id = (set_id or '').upper()
    if set_id not in ROTATION_BLOCKS and catalog:
        info = next((s for s in catalog if s.get('setId') == set_id), None)
        set_id = (info or {}).get('parentSetId') or set_id
    return ROTATION_BLOCKS.get(set_id)


# Days before release that pre-release events make a pending set Premier-legal.
PRERELEASE_DAYS = 7

# Release-date overrides ("M/D/YY") for sets whose swu-db catalog date is wrong
# or missing. ASH released 7/17/26 (catalog says 7/27/26) — display-only now
# that ASH is in PREMIER_LEGAL_SETS. HMW (Homeworlds) releases 10/9/26 ->
# Premier-legal 10/2/26. IC27 releases 11/21/26 (Premier date: see below).
# TS26 released 5/8/26 (catalog says 7/11/26) — display-only, Premier-excluded.
# SKY (Legacy of Skywalker) releases 2/12/27 -> Premier-legal 2/5/27; it isn't
# in swu-db's /sets catalog yet.
RELEASE_DATE_OVERRIDES = {
    "ASH": "7/17/26",
    "HMW": "10/9/26",
    "IC27": "11/21/26",
    "SKY": "2/12/27",
    "TS26": "5/8/26",
}

# Explicit Premier-legal dates ("M/D/YY") for pending sets that don't follow
# the release - PRERELEASE_DAYS rule. IC27 releases 11/21/26 but is only
# Premier-legal from 11/27/26 (no pre-release window for Icons).
PREMIER_LEGAL_DATE_OVERRIDES = {
    "IC27": "11/27/26",
}

# Bases whose text changes the minimum deck size (card name -> cards added to
# the format minimum: 50 for Premier / Eternal, 80 for Twin Suns). Both are
# JTL: Thermal Oscillator (025) "decreased by 5", Data Vault (024) "increased
# by 10". There is no maximum deck size.
BASE_MIN_DECK_SIZE_MODIFIERS = {
    "Thermal Oscillator": -5,
    "Data Vault": 10,
}

# Limited (draft / sealed): decks are built from 3-8 opened booster packs.
# 1 leader, 1 base, a smaller minimum deck, every card legal, and no limit on
# copies of a card (you play what you opened).
LIMITED_MIN_DECK_SIZE = 30
CONSTRUCTED_MIN_DECK_SIZE = 50
TWIN_SUNS_MIN_DECK_SIZE = 80

# Card-name bans in Premier (independent of set legality).
PREMIER_SUSPENDED_CARDS = {
    # Suspended 8/2026 — the ASH 011 leader (other Cad Bane printings are legal).
    "Cad Bane - Still Faster Than You",
    # Suspended 11/9/26 (Premier Format Update: November 2026).
    "Chimaera - A Frightening Reality",
    "Koska Reeves - Warrior of Mandalore",
    "Neel - The Cutest Boy",
    "Aggressive Negotiations",
}

# Card-name bans in Eternal (mirrored in swudecktools' legality.ts), keyed by
# card name like BASE_MIN_DECK_SIZE_MODIFIERS (bases match on name alone; units / leaders use
# "Name - Subtitle"). Value = when the ban ends, for the error message.
# Lift dates are approximate, so remove entries by hand when they end.
ETERNAL_BANNED_CARDS = {
    # JTL 024 base. Banned in Eternal until Icons 2028 releases (August 2027).
    "Data Vault": "until Icons 2028 releases (August 2027)",
}

# On-disk cache of the /sets payload — keeps validator runs offline-capable.
SETS_CATALOG_PATH = os.path.join(CACHE_DIR, '_sets.json')


def fetch_remote_sets(timeout=30):
    """Fetch the full set catalog from the SWUDB API.

    Returns a list of dicts with keys like setId, parentSetId, numberCards,
    fullName, releaseDate. Raises requests.RequestException on network errors.
    """
    response = requests.get('https://api.swu-db.com/sets', timeout=timeout)
    response.raise_for_status()
    return response.json()


def is_main_set(set_info):
    """Heuristic for whether a /sets entry is a main-class release (main set
    or sub set) vs. a promo."""
    if set_info.get('parentSetId'):
        return False
    return (set_info.get('numberCards') or 0) >= MAIN_SET_CARD_THRESHOLD


def parse_release_date(raw):
    """Parse the SWUDB API's 'M/D/YY' release date format. Returns date or None."""
    if not raw:
        return None
    try:
        month, day, year = (int(x) for x in raw.split('/'))
        return dt.date(2000 + year, month, day)
    except (ValueError, AttributeError):
        return None


def get_sets_catalog(force_refresh=False):
    """Return the /sets payload, caching to card_data/_sets.json.

    On a clean clone, the first call hits the API and writes the cache; later
    calls (and offline runs) read the cache. Pass force_refresh=True to update.
    Returns [] if both the cache and the live API are unavailable.
    """
    if not force_refresh and os.path.exists(SETS_CATALOG_PATH):
        try:
            with open(SETS_CATALOG_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass  # fall through to live fetch

    try:
        catalog = fetch_remote_sets()
    except requests.RequestException as exc:
        print(f"Warning: /sets unreachable and no cached catalog: {exc}")
        return []

    os.makedirs(CACHE_DIR, exist_ok=True)
    try:
        with open(SETS_CATALOG_PATH, 'w', encoding='utf-8') as f:
            json.dump(catalog, f, indent=2)
    except IOError as exc:
        print(f"Warning: could not write sets catalog cache: {exc}")
    return catalog


def premier_legal_date(set_id, catalog_release=None):
    """Date a pending set becomes Premier-legal, or None if unknown.

    PREMIER_LEGAL_DATE_OVERRIDES wins; otherwise release date (override, then
    catalog) minus PRERELEASE_DAYS.
    """
    explicit = parse_release_date(PREMIER_LEGAL_DATE_OVERRIDES.get(set_id))
    if explicit:
        return explicit
    release = parse_release_date(RELEASE_DATE_OVERRIDES.get(set_id) or catalog_release)
    return release - dt.timedelta(days=PRERELEASE_DAYS) if release else None


def set_legality(set_id, catalog, today=None):
    """Return {'premier': bool, 'eternal': bool, 'twin_suns': bool} for set_id.

    Logic:
        - Eternal and Twin Suns: every set is legal (no rotation; Eternal's
          card bans are checked separately via ETERNAL_BANNED_CARDS).
        - Premier: legal if the set's effective parent (parentSetId or self) is
          in PREMIER_LEGAL_SETS, OR is in PREMIER_PENDING_SETS and today
          has reached that parent's premier_legal_date().
        - Unknown sets (not in catalog): assumed Premier-illegal, Eternal/TS legal.
    """
    today = today or dt.date.today()
    info = next((s for s in catalog if s.get('setId') == set_id), None)
    if info is None:
        # swu-db's catalog lags on new sets; a pending set with an override
        # date can still flip Premier-legal on schedule.
        if set_id in PREMIER_PENDING_SETS:
            legal_from = premier_legal_date(set_id)
            if legal_from:
                return {'premier': today >= legal_from, 'eternal': True, 'twin_suns': True}
        return {'premier': False, 'eternal': True, 'twin_suns': True}

    effective_parent = info.get('parentSetId') or set_id

    if effective_parent in PREMIER_EXCLUDED_SETS or effective_parent in PREMIER_ROTATED_SETS:
        premier = False
    elif effective_parent in PREMIER_LEGAL_SETS:
        premier = True
    elif effective_parent in PREMIER_PENDING_SETS:
        parent_info = next((s for s in catalog if s.get('setId') == effective_parent), info)
        legal_from = premier_legal_date(effective_parent, parent_info.get('releaseDate'))
        premier = bool(legal_from and today >= legal_from)
    else:
        premier = False

    return {'premier': premier, 'eternal': True, 'twin_suns': True}


def get_cache_path(set_name):
    """Get the path to the cached JSON file for a set."""
    return os.path.join(CACHE_DIR, f'{set_name.lower()}.json')


def load_from_cache(set_name):
    """Load card data from local cache if available."""
    cache_path = get_cache_path(set_name)
    if os.path.exists(cache_path):
        try:
            with open(cache_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            print(f"{set_name.upper()} Card List Loaded from cache")
            return pd.DataFrame(data)
        except (json.JSONDecodeError, IOError) as e:
            print(f"Warning: Could not load cache for {set_name.upper()}: {e}")
    return None


def save_to_cache(set_name, data):
    """Save card data to local cache."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    cache_path = get_cache_path(set_name)
    try:
        with open(cache_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        print(f"{set_name.upper()} Card List Saved to cache")
    except IOError as e:
        print(f"Warning: Could not save cache for {set_name.upper()}: {e}")


# swudb.com (a different site from swu-db.com) usually has a new set's full
# card list weeks before swu-db does. Its search API returns every printing of
# a set in one request; these enums translate its ids into swu-db's strings.
SWUDB_COM_SEARCH_URL = 'https://swudb.com/api/search/set:{set_id}'
SWUDB_COM_SOURCE = 'swudb.com'
SWUDB_COM_RARITIES = {1: 'Common', 2: 'Uncommon', 3: 'Rare', 4: 'Legendary', 5: 'Special'}
SWUDB_COM_TYPES = {0: 'Leader', 1: 'Base', 2: 'Unit', 3: 'Event', 4: 'Upgrade'}
SWUDB_COM_ASPECTS = {1: 'Aggression', 2: 'Command', 3: 'Cunning',
                     4: 'Vigilance', 5: 'Heroism', 6: 'Villainy'}
SWUDB_COM_ARENAS = {0: 'Ground', 1: 'Space'}
SWUDB_COM_VARIANTS = {1: 'Normal', 2: 'Hyperspace', 3: 'Showcase',
                      4: 'OP', 5: 'Promo', 6: 'Prestige'}


def _normalize_number(number):
    """'38' / '038' -> '038'; non-numeric numbers ('T01') pass through."""
    number = str(number)
    return number.zfill(3) if number.isdigit() else number


def _swudb_com_row(set_id, printing):
    """Convert one swudb.com search printing into a swu-db-shaped card dict.

    Only the fields swudb.com's search carries are filled: no card text,
    keywords, cid, or tcgplayerId, and bases have no Subtitle (swudb.com
    doesn't list their planet). The Source key marks the row as a fill-in.
    """
    card_type = SWUDB_COM_TYPES.get(printing.get('cardType'), '')
    if printing.get('isToken'):
        card_type = f'Token {card_type}'.strip()
    variant = SWUDB_COM_VARIANTS.get(printing.get('variantType'), 'Normal')
    # swu-db splits foils into their own variant types; showcases are always foil
    if printing.get('foil') and variant in ('Hyperspace', 'Prestige'):
        variant += ' Foil'

    row = {
        'Set': set_id,
        'Number': str(printing.get('cardNumber', '')),
        'Name': printing.get('cardName') or '',
    }
    if printing.get('cardTitle'):
        row['Subtitle'] = printing['cardTitle']
    row['Type'] = card_type
    row['Aspects'] = [SWUDB_COM_ASPECTS[a] for a in printing.get('aspectIds') or []
                      if a in SWUDB_COM_ASPECTS]
    row['Traits'] = [t.strip().upper() for t in (printing.get('traits') or '').split(',')
                     if t.strip()]
    if printing.get('arena') in SWUDB_COM_ARENAS:
        row['Arenas'] = [SWUDB_COM_ARENAS[printing['arena']]]
    for key, field in (('Cost', 'cost'), ('Power', 'power'), ('HP', 'hp')):
        if printing.get(field) is not None:
            row[key] = str(printing[field])
    row['DoubleSided'] = bool(printing.get('backImagePath'))
    row['Rarity'] = SWUDB_COM_RARITIES.get(printing.get('rarity'), '')
    row['Unique'] = bool(printing.get('isUnique'))
    row['Artist'] = printing.get('artist') or ''
    row['VariantType'] = variant
    row['Source'] = SWUDB_COM_SOURCE
    return row


def fetch_swudb_com_cards(set_name, timeout=30):
    """Fetch a set's card list (every printing) from swudb.com's search API,
    converted to swu-db-shaped dicts. Raises requests.RequestException or
    ValueError on failure."""
    set_id = set_name.upper()
    response = requests.get(
        SWUDB_COM_SEARCH_URL.format(set_id=set_id),
        params={'grouping': 'printings', 'sortorder': 'setno', 'sortdir': 'asc'},
        headers={'User-Agent': 'swu-tools'},
        timeout=timeout,
    )
    response.raise_for_status()
    return [_swudb_com_row(set_id, printing)
            for printing in response.json().get('printings', [])
            if printing.get('expansionAbbreviation', set_id).upper() == set_id]


def _missing_numbered_cards(rows, card_count):
    """How many of the numbered cards 1..card_count are absent from rows."""
    present = {int(n) for n in (str(r.get('Number', '')) for r in rows) if n.isdigit()}
    return sum(1 for n in range(1, card_count + 1) if n not in present)


def fill_from_swudb_com(set_name, rows, timeout=30):
    """Append swudb.com rows for every card number swu-db doesn't have yet.

    swu-db rows are kept as-is (they carry card text and tcgplayerIds); only
    absent numbers are added, tagged Source='swudb.com'. Returns the merged
    list sorted by number, or the original rows if swudb.com can't be reached.
    """
    try:
        extra = fetch_swudb_com_cards(set_name, timeout=timeout)
    except (requests.RequestException, ValueError) as exc:
        print(f"Warning: could not fill {set_name.upper()} gaps from swudb.com: {exc}")
        return rows

    have = {_normalize_number(r.get('Number', '')) for r in rows}
    # Some sub set lists use unpadded numbers ('38'); match the existing style
    unpadded = any(str(r.get('Number', '')).isdigit() and len(str(r['Number'])) < 3
                   for r in rows)
    added = []
    for row in extra:
        if _normalize_number(row['Number']) in have:
            continue
        if unpadded and row['Number'].isdigit():
            row['Number'] = str(int(row['Number']))
        added.append(row)
    if not added:
        return rows

    print(f"{set_name.upper()}: swu-db is incomplete — filled {len(added)} "
          f"printing(s) from swudb.com")

    def sort_key(row):
        number = str(row.get('Number', ''))
        return (0, int(number), '') if number.isdigit() else (1, 0, number)

    return sorted(rows + added, key=sort_key)


def fetch_remote_cards(set_name, timeout=30, fill_gaps=True):
    """Fetch a set's card list (every printing) from the SWUDB API, bypassing
    the cache. Returns a list of card dicts; raises requests.RequestException
    or ValueError on failure.

    When swu-db is missing some of the set's numbered cards (it lags during
    spoiler season), the gaps are filled from swudb.com — see
    fill_from_swudb_com. Pass fill_gaps=False for swu-db's list alone.

    Promo sets (anything outside VALID_SETS, e.g. P26) grow all season and
    their catalog numberCards is stale, so gaps can't be detected — they are
    always merged with swudb.com's list.
    """
    response = requests.get(f'https://api.swu-db.com/cards/{set_name.lower()}',
                            timeout=timeout)
    response.raise_for_status()
    rows = response.json().get('data', [])

    if fill_gaps:
        if set_name.lower() not in VALID_SETS:
            return fill_from_swudb_com(set_name, rows, timeout=timeout)
        info = next((s for s in get_sets_catalog()
                     if s.get('setId') == set_name.upper()), None)
        card_count = (info or {}).get('numberCards')
        if card_count and _missing_numbered_cards(rows, card_count):
            rows = fill_from_swudb_com(set_name, rows, timeout=timeout)
    return rows


def get_swu_list(set_name, force_refresh=False, allow_unknown=False):
    """
    Get card list for a set. Checks local cache first, then fetches from API.

    Args:
        set_name: Set abbreviation (e.g. sor, shd, twi, jtl, lof, ibh, sec, law, ts26)
        force_refresh: If True, skip cache and fetch from API
        allow_unknown: If True, skip the VALID_SETS check and attempt the fetch
            anyway. Use for refresh-only callers that have already validated the
            setId against the SWUDB /sets catalog. Downstream scripts that key
            off VALID_SETS will not recognize the resulting cache file.

    Returns:
        DataFrame with card data, or None if failed
    """
    set_name = set_name.lower()

    if not allow_unknown and set_name not in VALID_SETS:
        print(f"Invalid set: {set_name}. Valid sets: {', '.join(VALID_SETS)}")
        return None

    # Check cache first (unless force refresh)
    if not force_refresh:
        cached_df = load_from_cache(set_name)
        if cached_df is not None:
            return cached_df

    try:
        card_data = fetch_remote_cards(set_name)

        if not card_data:
            print(f"Warning: No card data returned for {set_name.upper()}")
            return None

        print(f"{set_name.upper()} Card List Retrieved from API")

        # Save to cache
        save_to_cache(set_name, card_data)

        return pd.DataFrame(card_data)

    except requests.Timeout:
        print(f"Error: Request timed out for {set_name.upper()}")
        return None
    except requests.RequestException as e:
        print(f"Error: Could not fetch {set_name.upper()} from API: {e}")
        return None
    except (json.JSONDecodeError, KeyError) as e:
        print(f"Error: Invalid response for {set_name.upper()}: {e}")
        return None

def get_card_name(list_df, num):
# Returns the string of card name in a card list
    match = list_df[list_df['Number'] == num]
    if not match.empty:
        name = str(list_df[list_df['Number'] == num].iloc[0]['Name'])
        # print(f"Card {num}: {name}")
    else:
        name = ""

    return name


def get_card_rarity(list_df, num):
# Returns the string of card rarity in a card list
    match = list_df[list_df['Number'] == num]
    if not match.empty:
        rarity = str(list_df[list_df['Number'] == num].iloc[0]['Rarity'])
        # print(f"Card {num}: {name}")
    else:
        rarity = ""
    return rarity[:1]

def get_card(list_df, num):
    match = list_df[list_df['Number'] == num]
    if not match.empty:
        card = list_df[list_df['Number'] == num].iloc[0]
    else:
        card = "Not Found"
    print(card)
