"""Generate a priced buy list of cards missing from a full playset.

Reads the inventory spreadsheet (the same tabs main.py maintains), finds
every card with fewer than PLAYSET copies, prices the missing copies via
TCGplayer (tcgcsv.com), and prints a buy list to the console (or writes
it to a file with -o).

Leaders and bases are skipped by default (you rarely need a playset of
those); pass --all to include them. Blank Count cells are ignored — blank
means "not tracked", so a wanted card owned zero times gets an explicit 0.

Usage:
    uv run python generate_buy_list.py                  # every set tab found
    uv run python generate_buy_list.py law ash          # specific sets
    uv run python generate_buy_list.py --all            # include leaders/bases
    uv run python generate_buy_list.py --max-price 2.00 # only cards at/under $2.00 (low price)
    uv run python generate_buy_list.py --max-count 1    # target 1 copy instead of a playset
    uv run python generate_buy_list.py -o wants.txt     # write to a file instead
    uv run python generate_buy_list.py --cart           # open a TCGplayer Mass Entry cart
    uv run python generate_buy_list.py --prestige       # 1 prestige per card with a blank column E

--prestige builds a different list: one copy of every prestige card whose
column E (variant ownership) cell is blank, priced at the cheapest of its
Prestige (P1), Prestige Foil (P2) and Serialized (P3) printings.
"""

import datetime as dt
import sys
import webbrowser
from urllib.parse import quote_plus

import lib.swudb as swudb
import lib.tcgcsv as tcgcsv
from main import get_spreadsheet
from prestige_prices import collect_prestige

PLAYSET = 3

# Row/column layout of each set tab (see main.py / CLAUDE.md)
HEADER_ROWS = 2  # data starts at row 3
COL_NUMBER, COL_NAME, COL_COUNT, COL_RARITY, COL_VARIANTS = 0, 1, 2, 3, 4

# Prestige tiers as (collect_prestige key, column E code, TCGplayer name tag)
PRESTIGE_TIERS = (
    ('prestige', 'P1', '(Prestige)'),
    ('foil', 'P2', '(Prestige Foil)'),
    ('serialized', 'P3', '(Serialized)'),
)

# TCGplayer Mass Entry pre-fills its item box from the URL (the same link
# SWUDB's "Market Price" button builds); the user still clicks Add to Cart.
MASS_ENTRY_URL = 'https://www.tcgplayer.com/massentry?productline=Star+Wars+Unlimited&c='
MAX_URL_LENGTH = 4000  # split long buy lists across several Mass Entry pages


def parse_count(raw):
    """Owned-copy count from a sheet cell, or None when blank/junk.

    A blank Count cell means the card isn't tracked (not needed) — an
    explicit 0 is entered when a card is owned zero times but wanted.
    """
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def leader_base_numbers(set_name):
    """3-digit card numbers of the Leaders and Bases in a set.

    Uses the cached swu-db card data (fetched on first miss). Returns an
    empty set if the data is unavailable, so filtering degrades to a no-op.
    """
    set_df = swudb.get_swu_list(set_name)
    if set_df is None or 'Type' not in set_df.columns:
        return set()
    mask = set_df['Type'].isin(('Leader', 'Base'))
    return set(set_df.loc[mask, 'Number'].astype(str).str.zfill(3))


def missing_cards_for_sheet(sheet, skip_numbers=frozenset(), target=PLAYSET):
    """Scan one set tab and return rows for cards short of target copies.

    Rows with a blank Count cell are ignored (blank = not tracked; an
    explicit 0 marks a wanted card that's owned zero times). Rows whose
    3-digit number is in skip_numbers (e.g. leaders/bases) are excluded.
    Returns (missing, blanks, skipped): missing is a list of dicts
    {number, name, rarity, need}; blanks is how many rows were ignored for
    a blank count; skipped is how many short-of-playset rows were excluded
    via skip_numbers.
    """
    values = sheet.get_all_values()
    card_count = int(values[0][7])  # H1

    missing = []
    blanks = 0
    skipped = 0
    for row in values[HEADER_ROWS:HEADER_ROWS + card_count]:
        count = parse_count(row[COL_COUNT])
        if count is None:
            blanks += 1
            continue
        need = target - count
        if need > 0:
            if row[COL_NUMBER].zfill(3) in skip_numbers:
                skipped += 1
                continue
            missing.append({
                'number': row[COL_NUMBER],
                'name': row[COL_NAME],
                'rarity': row[COL_RARITY],
                'need': need,
            })
    return missing, blanks, skipped


def format_money(value):
    return f'${value:,.2f}' if value is not None else '   n/a'


def build_set_section(set_name, missing, price_map, blanks=0, over_limit=0):
    """Format one set's buy-list section. Returns (lines, market_total, low_total)."""
    lines = [f'=== {set_name.upper()} — {tcgcsv.get_set_display_name(set_name)} ===']
    if blanks:
        lines.append(f'  note: {blanks} cards with a blank count were ignored '
                     f'(blank = not tracked)')
    if over_limit:
        lines.append(f'  note: {over_limit} cards over the price limit were excluded')
    market_total = low_total = 0.0

    for card in missing:
        entry = (price_map or {}).get(card['number'].zfill(3))
        market = entry['market'] if entry else None
        low = entry['low'] if entry else None
        if market is not None:
            market_total += card['need'] * market
        if low is not None:
            low_total += card['need'] * low
        lines.append(
            f"  {card['need']}x {card['number']:>3} "
            f"{card['name']:<40.40} ({card['rarity'] or '?'})  "
            f"market {format_money(market):>8}  low {format_money(low):>8}"
        )

    copies = sum(c['need'] for c in missing)
    lines.append(f'  subtotal: {len(missing)} cards / {copies} copies — '
                 f'market {format_money(market_total)}, low {format_money(low_total)}')
    lines.append('')
    return lines, market_total, low_total


def filter_by_price(missing, price_map, max_price):
    """Split missing cards into (kept, over_limit_count) by low price.

    Uses the low price, falling back to market when there's no low. Cards
    with neither (n/a, e.g. presale) are kept — the limit only excludes
    cards known to cost more than max_price.
    """
    kept = []
    over_limit = 0
    for card in missing:
        entry = (price_map or {}).get(card['number'].zfill(3))
        price = comparable_price(entry)
        if price is not None and price > max_price:
            over_limit += 1
        else:
            kept.append(card)
    return kept, over_limit


def cart_items(set_name, missing, price_map):
    """Mass Entry lines ('3 Filthy Dianoga [HMW]') for one set's missing cards.

    Uses TCGplayer's own product name from the price map so the line matches
    its catalog; our set abbreviations equal TCGplayer's set codes. Returns
    (items, unlisted): unlisted cards have no TCGplayer product to add.
    """
    items, unlisted = [], []
    for card in missing:
        number = card['number'].zfill(3)
        entry = (price_map or {}).get(number)
        if entry is None:
            unlisted.append(f"{set_name.upper()} {number} - {card['name']}")
        else:
            items.append(f"{card['need']} {entry['name']} [{set_name.upper()}]")
    return items, unlisted


def mass_entry_urls(items):
    """Encode Mass Entry lines into one or more URLs under MAX_URL_LENGTH."""
    urls, chunk = [], []
    for item in items:
        candidate = chunk + [item]
        if chunk and len(MASS_ENTRY_URL + quote_plus('||'.join(candidate))) > MAX_URL_LENGTH:
            urls.append(MASS_ENTRY_URL + quote_plus('||'.join(chunk)))
            candidate = [item]
        chunk = candidate
    if chunk:
        urls.append(MASS_ENTRY_URL + quote_plus('||'.join(chunk)))
    return urls


def open_cart(items, unlisted):
    """Print and open the Mass Entry page(s) for the buy list."""
    print()
    if unlisted:
        print(f'Not on TCGplayer (left out of the cart): {len(unlisted)} cards')
        for line in unlisted:
            print(f'    {line}')
    if not items:
        print('No cards to add to a TCGplayer cart.')
        return
    urls = mass_entry_urls(items)
    print(f'TCGplayer Mass Entry: {len(items)} cards on {len(urls)} page(s) '
          f'— click Add to Cart on each')
    for url in urls:
        print(f'  {url}')
        webbrowser.open(url)


def comparable_price(entry):
    """Low price, falling back to market when a printing has no low."""
    if entry is None:
        return None
    return entry['low'] if entry['low'] is not None else entry['market']


def cheapest_prestige_tier(card):
    """Pick the cheapest priced tier of a prestige card.

    Returns (code, tag, entry), or (None, None, None) when no tier has a
    price on TCGplayer.
    """
    priced = [(comparable_price(card[key]), code, tag, card[key])
              for key, code, tag in PRESTIGE_TIERS
              if comparable_price(card.get(key)) is not None]
    if not priced:
        return None, None, None
    _, code, tag, entry = min(priced, key=lambda p: p[0])
    return code, tag, entry


def missing_prestige_for_sheet(sheet, cards):
    """Prestige cards whose column E cell is blank on a set tab.

    cards come from prestige_prices.collect_prestige for that set. Any text
    in column E counts as owning something. Returns a list of dicts
    {number, name, rarity, code, tag, entry}; code/tag/entry are None when no tier
    is priced.
    """
    values = sheet.get_all_values()
    missing = []
    for card in cards:
        if not card['original']:
            continue
        row_idx = HEADER_ROWS + int(card['original']) - 1
        row = values[row_idx] if row_idx < len(values) else []
        if len(row) > COL_VARIANTS and row[COL_VARIANTS].strip():
            continue
        code, tag, entry = cheapest_prestige_tier(card)
        rarity = row[COL_RARITY] if len(row) > COL_RARITY else ''
        missing.append({'number': card['original'], 'name': card['name'],
                        'rarity': rarity, 'code': code, 'tag': tag, 'entry': entry})
    return missing


def emit_lines(lines, output_path):
    """Print the buy list, or write it to output_path."""
    if output_path:
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        print(f'\nBuy list written to {output_path}')
        print(lines[-1])
    else:
        print()
        print('\n'.join(lines))


def generate_prestige_buy_list(set_names, output_path=None, max_price=None,
                               cart=False):
    """Buy list of 1 prestige per card with a blank column E, cheapest tier."""
    spreadsheet = get_spreadsheet()
    tab_titles = {ws.title for ws in spreadsheet.worksheets()}
    if not set_names:
        set_names = [s for s in swudb.VALID_SETS
                     if s.upper() in tab_titles and s in tcgcsv.GROUPS]

    today = dt.date.today().isoformat()
    lines = [
        f'SWU Prestige Buy List — generated {today}',
        '1 copy of each prestige card with a blank column E, at the cheapest of '
        'P1 (Prestige) / P2 (Prestige Foil) / P3 (Serialized).',
        'Prices: TCGplayer via tcgcsv.com (low, or market when no low).',
    ]
    if max_price is not None:
        lines.append(f'Price limit: cards over {format_money(max_price)} excluded.')
    lines.append('')

    prestige_by_set = collect_prestige(
        [s.lower() for s in set_names if s.upper() in tab_titles],
        include_serialized=True)
    grand_total = 0.0
    grand_cards = 0
    all_items, all_unlisted = [], []

    for set_name, cards in prestige_by_set.items():
        sheet = spreadsheet.worksheet(set_name.upper())
        missing = missing_prestige_for_sheet(sheet, cards)
        over_limit = 0
        if max_price is not None:
            kept = [c for c in missing
                    if c['entry'] is None or comparable_price(c['entry']) <= max_price]
            over_limit = len(missing) - len(kept)
            missing = kept
        note = f' ({over_limit} over the price limit)' if over_limit else ''
        print(f'{set_name.upper()}: {len(missing)} of {len(cards)} prestige cards '
              f'with a blank column E{note}')
        if not missing:
            continue

        lines.append(f'=== {set_name.upper()} — {tcgcsv.get_set_display_name(set_name)} ===')
        if over_limit:
            lines.append(f'  note: {over_limit} cards over the price limit were excluded')
        set_total = 0.0
        for card in missing:
            entry = card['entry']
            price = comparable_price(entry)
            if price is not None:
                set_total += price
            market = entry['market'] if entry else None
            low = entry['low'] if entry else None
            version = (f"{card['code']} {card['tag'].strip('()')}"
                       if card['code'] else 'no price')
            lines.append(
                f"  1x {card['number']:>3} {card['name']:<40.40} "
                f"{card['rarity'] or '?'}  {version:<17}  market {format_money(market):>9}  "
                f"low {format_money(low):>9}"
            )
            if cart:
                if entry is None:
                    all_unlisted.append(f"{set_name.upper()} {card['number']} - {card['name']}")
                else:
                    all_items.append(f"1 {entry['name']} {card['tag']} [{set_name.upper()}]")
        lines.append(f'  subtotal: {len(missing)} cards — {format_money(set_total)}')
        lines.append('')
        grand_total += set_total
        grand_cards += len(missing)

    lines.append(f'=== TOTAL: {grand_cards} prestige cards — {format_money(grand_total)} ===')
    emit_lines(lines, output_path)
    if cart:
        open_cart(all_items, all_unlisted)


def generate_buy_list(set_names, output_path=None, include_leaders_bases=False,
                      max_price=None, cart=False, target=PLAYSET):
    spreadsheet = get_spreadsheet()

    if not set_names:
        # Every tab whose title is a known set, in release order
        tab_titles = {ws.title for ws in spreadsheet.worksheets()}
        set_names = [s for s in swudb.VALID_SETS if s.upper() in tab_titles]
        if not set_names:
            print('No set tabs found in the spreadsheet.')
            return

    today = dt.date.today().isoformat()
    lines = [
        f'SWU Buy List — generated {today}',
        f'Target: {target} copies per card. '
        f'Prices: TCGplayer via tcgcsv.com (Normal printing).',
    ]
    if not include_leaders_bases:
        lines.append('Leaders and bases excluded (run with --all to include them).')
    if max_price is not None:
        lines.append(f'Price limit: cards with a low price over '
                     f'{format_money(max_price)} excluded.')
    lines.append('')
    grand_market = grand_low = 0.0
    grand_cards = grand_copies = 0
    all_items, all_unlisted = [], []

    for set_name in set_names:
        set_name = set_name.lower()
        try:
            sheet = spreadsheet.worksheet(set_name.upper())
        except Exception:
            print(f'Skipping {set_name.upper()}: no tab in the spreadsheet')
            continue

        skip = set() if include_leaders_bases else leader_base_numbers(set_name)
        missing, blanks, skipped = missing_cards_for_sheet(sheet, skip, target)
        price_map = tcgcsv.get_price_map(set_name) if missing else None
        over_limit = 0
        if max_price is not None:
            missing, over_limit = filter_by_price(missing, price_map, max_price)
        notes = []
        if blanks:
            notes.append(f'{blanks} blank-count cards ignored')
        if skipped:
            notes.append(f'skipped {skipped} leaders/bases')
        if over_limit:
            notes.append(f'{over_limit} over the price limit')
        note = f" ({'; '.join(notes)})" if notes else ''
        print(f'{set_name.upper()}: {len(missing)} cards short of {target} copies{note}')
        if not missing:
            continue

        section, market_total, low_total = build_set_section(
            set_name, missing, price_map, blanks, over_limit)
        lines.extend(section)
        if cart:
            items, unlisted = cart_items(set_name, missing, price_map)
            all_items.extend(items)
            all_unlisted.extend(unlisted)
        grand_market += market_total
        grand_low += low_total
        grand_cards += len(missing)
        grand_copies += sum(c['need'] for c in missing)

    lines.append(f'=== TOTAL: {grand_cards} cards / {grand_copies} copies — '
                 f'market {format_money(grand_market)}, low {format_money(grand_low)} ===')

    emit_lines(lines, output_path)
    if cart:
        open_cart(all_items, all_unlisted)


if __name__ == '__main__':
    args = sys.argv[1:]
    output = None
    max_price = None
    include_all = '--all' in args
    if include_all:
        args.remove('--all')
    cart = '--cart' in args
    if cart:
        args.remove('--cart')
    prestige = '--prestige' in args
    if prestige:
        args.remove('--prestige')
    if '-o' in args:
        idx = args.index('-o')
        try:
            output = args[idx + 1]
        except IndexError:
            print('Error: -o requires a file path')
            sys.exit(1)
        del args[idx:idx + 2]
    if '--max-price' in args:
        idx = args.index('--max-price')
        try:
            max_price = float(args[idx + 1].lstrip('$'))
        except (IndexError, ValueError):
            print('Error: --max-price requires a dollar amount (e.g. --max-price 2.00)')
            sys.exit(1)
        del args[idx:idx + 2]
    target = PLAYSET
    if '--max-count' in args:
        idx = args.index('--max-count')
        try:
            target = int(args[idx + 1])
            if target < 1:
                raise ValueError
        except (IndexError, ValueError):
            print('Error: --max-count requires a positive whole number (e.g. --max-count 1)')
            sys.exit(1)
        del args[idx:idx + 2]

    if prestige:
        generate_prestige_buy_list(args, output, max_price=max_price, cart=cart)
        sys.exit(0)
    generate_buy_list(args, output, include_leaders_bases=include_all,
                      max_price=max_price, cart=cart, target=target)
