"""
tracker tagging: turns a free-text marketplace offer title into labels we can group by.

    tag_offer(title, f_type, f_method) -> {"product": ..., "location": ..., "rarity": ..., "qty": ...,
                                           "hours": ..., "delivery": ...}

Everything here is keyword rules built from real Steal An Egg titles (2026-10-11).
When new locations or products appear, add a line to the lists below.
report.py prints the best-selling titles that came out as "other", so you can see what's missing.
"""

import re

# the marketplace's data-f-type values (Russian) -> English
MARKETPLACE_TYPES = {
    "услуги": "services",
    "предметы": "items",
    "аккаунты": "accounts",
    "гайды": "guides",
    "gamepass": "gamepass",
}

# The marketplace appends the type (and method) to every title: "..., Items, Trade". Strip it before matching.
SUFFIX = re.compile(r",\s*(Items|Services|Accounts|Guides|Gamepass)(,\s*(Trade|Mail|Other))?\s*$")

# ---------------------------------------------------------------- product
# Checked top to bottom; the first match wins. Order matters: a title like
# "SCRIPT for autofarm eggs" should count as a script, not an egg.
PRODUCT_RULES = [
    ("script",          r"\bscripts?\b|\bskripts?\b|injector|executor|\bdelta\b|\bxeno\b|\besp\b|no key|without a key|auto ?theft|\bhub\b"),
    ("afk stand",       r"treadmill|stand(ing)? (in |for |on )|on (your|the|any) (path|road|track)|your track|\bafk\b"),
    ("farm on account", r"farm(ing)?\b.{0,40}(account|hour)|on your account|autofarm|\[farm\]"),
    ("pets",            r"\bpets?\b|\d+(\.\d+)?\s?[mbk]?/s\b.{0,20}kg"),
    ("boost",           r"\bboost|income"),
    ("event farm",      r"potion|tokens?\b|scramble|crystal"),
    ("private server",  r"private server"),
    ("egg",             r"\begg|\beggs\b|яйц|yaico"),
]

# ---------------------------------------------------------------- location
LOCATION_RULES = [
    ("enchanted forest", r"enc?h?ant[a-z]*\s*forest|butterfly"),
    ("angels & demons",  r"angel|demon|demos"),
    ("titan temple",     r"titan|temple"),
    ("cherry blossom",   r"cherry|blossom|sakura"),
    ("cosmic",           r"cosmic|from space"),
    ("extinction",       r"extinction"),
    ("prehistoric",      r"prehistoric|phehistoric"),
    ("abyss ocean",      r"ocean|abyss"),
    ("hell / heaven",    r"\bhell\b|heaven"),
]
LATEST_UNNAMED = r"(last|latest|new|final|penultimate)\s+(new\s+)?(location|biome|world|zone)"
ANY_LOCATION = r"any location|all locations|any egg"

# ---------------------------------------------------------------- rarity
RARITY_RULES = [
    ("eternal",  r"eternal|enternal"),
    ("secret",   r"secret|sekret"),
    ("divine",   r"divine"),
    ("infected", r"infected"),
]

# ---------------------------------------------------------------- quantity per unit
# "price for 10 eggs", "25 EGGS", "50pcs", "x50", "10x EXTINCTION EGG"
QTY_PATTERNS = [
    r"price (?:per|for) (\d+)\s*(?:eggs?|pcs|pieces?)",
    r"\b(1)\s*(?:egg|pc|piece)\b",
    r"(\d+)\s*(?:eggs?|pcs|pieces?)\b",
    r"\bx\s?(\d+)\b",
    r"\b(\d+)\s?x\b",
]
HOURS_PATTERN = r"(\d+)\s*-?\s*(?:hours?|h)\b"

# ---------------------------------------------------------------- delivery (eggs)
# "I'll bring you an egg" = the seller joins your game and hands it over. Many of these are filed
# under Items instead of Services, so the title wording decides first, the marketplace's own fields second.
BRING_EGG = r"(i'?ll|i will|we'?ll|we will)\s+(bring|deliver|give|get|come)|\bbring(ing)?\b.{0,25}\beggs?\b|come to (you|your)"
MARKETPLACE_METHODS = {"трейд": "trade", "почта": "mail", "прочее": "other"}


def clean_title(title):
    return SUFFIX.sub("", title or "").strip()


def first_match(rules, text):
    for label, pattern in rules:
        if re.search(pattern, text):
            return label
    return None


SINGLE_EGG = r"\b(an?|one)\s+((secret|eternal|divine|infected)\s+)?egg\b|per (1 )?piece|price for 1\b"


def parse_qty(text):
    for pattern in QTY_PATTERNS:
        m = re.search(pattern, text)
        if m:
            n = int(m.group(1))
            if 1 <= n <= 10000:  # ignore things like "999999" or speed numbers
                return n
    if re.search(SINGLE_EGG, text):
        return 1
    return None


def tag_offer(title, f_type=None, f_method=None):
    text = clean_title(title).lower()
    marketplace_type = MARKETPLACE_TYPES.get(f_type, f_type or "unknown")
    brings = re.search(BRING_EGG, text) is not None

    # "I'll bring an egg with 150M/s income" / "...using a script" is still an egg delivery,
    # so it beats the script and boost keywords. ("I'll bring pet eggs" stays a pet.)
    if brings and re.search(r"\beggs?\b", text) and not re.search(r"\bpets?\b", text) \
            and marketplace_type not in ("accounts", "gamepass"):
        product = "egg"
    # the marketplace's own type is reliable for accounts and gamepasses, except that some sellers file
    # scripts under "gamepass"; a script is a script wherever it's listed.
    elif re.search(PRODUCT_RULES[0][1], text):
        product = "script"
    elif marketplace_type == "accounts":
        product = "account"
    elif marketplace_type == "gamepass":
        product = "gamepass"
    else:
        product = first_match(PRODUCT_RULES, text)
        if product is None:
            product = "guide" if marketplace_type == "guides" else "other"

    rarity = first_match(RARITY_RULES, text) or "-"
    location = first_match(LOCATION_RULES, text)
    if location is None:
        if re.search(LATEST_UNNAMED, text):
            location = "latest (unnamed)"
        elif re.search(ANY_LOCATION, text):
            location = "any"
        else:
            location = "-"

    # "I'll bring eternal from Enchanted Forest" never says "egg", but a location or rarity means it's one.
    if product == "other" and (location not in ("-", "any") or rarity != "-"):
        product = "egg"

    hours = None
    if product in ("afk stand", "farm on account"):
        m = re.search(HOURS_PATTERN, text)
        hours = int(m.group(1)) if m else None

    if brings or marketplace_type == "services":
        delivery = "seller comes to you"
    else:
        delivery = MARKETPLACE_METHODS.get(f_method, "other")

    return {
        "marketplace_type": marketplace_type,
        "delivery": delivery,
        "product": product,
        "location": location,
        "rarity": rarity,
        "qty": parse_qty(text) if product in ("egg", "gamepass") else None,
        "hours": hours,
    }


# ================================================================ Murder Mystery 2 (lots/925)
# Built from ~4,000 live MM2 titles (2026-10-18). MM2 is traded item by item, so the useful labels
# are the item's name, its type (knife / gun / set / pet) and its rarity tier.

MM2_SCRIPT = r"\bscripts?\b|injector|executor|\bdelta\b|\bxeno executor|codex|killaura|\besp\b|\bhubs?\b|aimbot|\bmacro"
MM2_SERVICE_RULES = [
    ("coin farm",      r"\bfarm(ing)?\b.{0,30}\bcoins?\b|\bcoins?\b.{0,30}\bfarm|price for \d+ coins"),
    ("leveling",       r"\blevel(ing)?\b.{0,25}(up|pump|boost|price)|pumping|\bboost(ing)?\b.{0,15}\b(level|lvl|account)"),
    ("vip server",     r"vip server|private server"),
    ("item service",   r"(i can|i will|i'll) (trade|give|get|bring|craft)|any (chroma|godly|item|knife|gun)"),
]
MM2_SET = r"\bset\b|bundle|\bknife\s*\+\s*\w*\s*gun|\+\s*\w+\s*(gun|knife)\b|collection"
MM2_GUN = (r"\bguns?\b|pistol|luger|revolver|blaster|shot\b|\w+shot\b|cannon|\bbeam\b|\w+beam\b|crossbow|raygun|"
           r"laser|lightbringer|darkbringer|\bsugar\b|watergun|jinglegun|hallowgun|\bbow\b|phaser|spectre|"
           r"\bheat\b|swirl pistol|traveler'?s? gun|blizzard|snowstorm|ocean\b|\bwand\b")
MM2_KNIFE = (r"knif(e|es|s)\b|\bsword\b|blade\b|\w+blade\b|\baxe\b|battleaxe|scythe|\bseer\b|\bsaw\b|dagger|"
             r"\bfang\b|elderwood|harvester|icebreaker|icepiercer|icewing|batwing|candleflame|logchopper|"
             r"darksword|slasher|\bedge\b|cane\b|\w+cane\b|iceflake|frostbite|constellation|celestial|corrupt|"
             r"heartblade|bioblade|boneblade|flowerwood|deathshard|\bshard\b")
MM2_PET = r"\bpets?\b|elitey|pumpking|\bdog\b"

# rarity, best first (a "chroma godly" counts as chroma). Taken from the title's own words first;
# only if the title names no tier is it inferred from a few well-known items.
MM2_RARITY_RULES = [
    ("chroma",    r"chroma|choma"),
    ("ancient",   r"\bancient"),
    ("unique",    r"\bunique"),
    ("vintage",   r"vintage|classic rarity"),
    ("unusual",   r"unusual"),
    ("godly",     r"\bgodl(y|ey)\b"),
    ("legendary", r"legendary"),
    ("rare",      r"\brare\b"),
    ("uncommon",  r"uncommon"),
    ("common",    r"\bcommon\b"),
]
MM2_RARITY_BY_NAME = [
    ("ancient",   r"harvester|icebreaker|swirly axe|batwing|icewing|hallowscythe|logchopper|elderwood scythe"),
    ("unique",    r"corrupt"),
    ("legendary", r"\bseer\b"),
]

# item names, checked in order (longer / more specific names first). label, pattern
MM2_ITEMS = [
    ("elderwood", r"elderwood"), ("harvester", r"harvester"), ("icebreaker", r"icebreaker"),
    ("icepiercer", r"icepiercer"), ("icewing", r"icewing"), ("iceblaster", r"iceblaster"),
    ("iceflake", r"iceflake"), ("icebeam", r"icebeam"), ("swirly", r"swirly"), ("batwing", r"batwing"),
    ("hallow set", r"hallowscythe|hallowgun|hallow set"), ("logchopper", r"logchopper"),
    ("celestial", r"celestial"), ("constellation", r"constellation"), ("corrupt", r"corrupt"),
    ("lightbringer", r"light ?bringer"), ("darkbringer", r"dark ?bringer"), ("luger", r"luger(?!cane)"),
    ("lugercane", r"lugercane"), ("eternalcane", r"eternalcane"), ("gingerscope", r"gingerscope"),
    ("gingerblade", r"gingerblade"), ("ginger set", r"ginger"), ("sugar", r"\bsugar\b"),
    ("candleflame", r"candleflame"), ("candy", r"\bcandy\b"), ("heartblade", r"heartblade"),
    ("heart wand", r"heart wand"), ("flowerwood", r"flowerwood"), ("bioblade", r"bioblade"),
    ("boneblade", r"boneblade"), ("deathshard", r"deathshard"), ("makeshift", r"makeshift"),
    ("darksword", r"darksword"), ("darkshot", r"darkshot"), ("xeno set", r"xenoshot|xenoknife|\bxeno\b"),
    ("amerilaser", r"amerilaser"), ("america set", r"america"), ("snowcannon", r"snow ?cannon"),
    ("watergun", r"watergun"), ("plasma", r"plasma"), ("alienbeam", r"alienbeam"), ("raygun", r"raygun"),
    ("frostbite", r"frostbite"), ("blizzard", r"blizzard"), ("snowstorm", r"snowstorm"),
    ("borealis/australis", r"borealis|australis"), ("sakura", r"sakura"), ("sunset", r"sunset"),
    ("sunrise", r"sunrise"), ("ocean", r"\bocean\b"), ("beachy", r"beachy|\bbeach\b"),
    ("icecream", r"ice ?cream"), ("sweet", r"\bsweet\b"), ("vampire", r"vampire"), ("bat", r"\bbat\b"),
    ("shark", r"\bshark\b"), ("pearlshine", r"pearlshine|\bpearl\b"), ("spirit", r"\bspirit\b"),
    ("soul", r"\bsoul\b"), ("traveler's gun", r"traveler"), ("jinglegun", r"jinglegun"),
    ("evergreen", r"evergreen"), ("phantom", r"phantom"), ("rainbow", r"rainbow"), ("seer", r"\bseer\b"),
    ("swirl pistol", r"swirl"), ("pumpkin", r"pumpkin|pumpking"), ("elite", r"elite"),
]


# words that never name an item: product words, rarity words, seller noise
MM2_NOISE = set("""mm2 murder mystery roblox items item trade services mail other fast faster fastest quick quickly
instant instantly delivery issue issuance issuy issues auto autodelivery automatic distribution give giving out
price prices best cheap cheapest top new old good great high quality low tasty profitable sale sell selling buy
godly godley chroma ancient unique vintage legendary rare uncommon common unusual classic rarity knife knifes knives
gun guns set sets pet pets skin skins weapon weapons pistol sword blade bundle collection full not
reviews review bonus gift for the and with from your you yours will per pcs piece year more profile stock
guaranteed guarantee very big all any only just my our value""".split())


def mm2_name_from_title(text):
    """Fallback item name: the first one or two real words of the title once the noise is gone."""
    words = list(dict.fromkeys(w for w in re.findall(r"[a-z]+", text) if len(w) > 2 and w not in MM2_NOISE))
    return " ".join(words[:2]) if words else None  # dict.fromkeys drops repeats ("Tides | Tides")


def tag_mm2(title, f_type=None, f_method=None):
    text = clean_title(title).lower()
    marketplace_type = MARKETPLACE_TYPES.get(f_type, f_type or "unknown")

    if re.search(MM2_SCRIPT, text):
        product = "script"
    elif marketplace_type == "accounts":
        product = "account"
    elif marketplace_type in ("services", "guides") and (first_match(MM2_SERVICE_RULES, text)):
        product = first_match(MM2_SERVICE_RULES, text)
    elif marketplace_type == "guides" or re.search(r"\bguide|optimi[sz]ation|\bfps\b|voice chat|promo ?codes?", text):
        product = "guide"
    elif marketplace_type == "services":
        product = first_match(MM2_SERVICE_RULES, text) or "other service"
    elif re.search(MM2_SET, text):
        product = "set"
    elif re.search(MM2_PET, text):
        product = "pet"
    elif re.search(MM2_GUN, text):
        product = "gun"
    elif re.search(MM2_KNIFE, text):
        product = "knife"
    else:
        product = "item (unnamed type)" if marketplace_type == "items" else "other"

    is_item = product in MM2_ITEM_PRODUCTS
    rarity = (first_match(MM2_RARITY_RULES, text) or first_match(MM2_RARITY_BY_NAME, text) or "-") if is_item else "-"
    item = (first_match(MM2_ITEMS, text) or mm2_name_from_title(text) or "-") if is_item else "-"
    if is_item and item != "-" and rarity == "chroma":
        item = "chroma " + item

    return {
        "marketplace_type": marketplace_type,
        "delivery": MARKETPLACE_METHODS.get(f_method, "other"),
        "product": product,
        "rarity": rarity,
        "item": item,
        "location": "-",
        "qty": None,
        "hours": None,
    }


MM2_ITEM_PRODUCTS = {"knife", "gun", "set", "pet", "item (unnamed type)"}


# ================================================================ Anime Adventures (lots/4753)
# Built from 4,942 real titles (aa_titles.csv, 7 Nov 2026). Items are mostly units (characters), sold
# evolved ("evo") or not ("unevo"), sometimes "shiny", sometimes with rolled stats (SSS dmg / spa / range).
# Services are event-currency farms, gems/level farming, story / raid help. Gamepasses are gifted.
AA_SCRIPT = r"\bscripts?\b|injector|executor|\bmacro\b|\bhub\b|\bdelta\b|\bxeno\b|solara"
AA_SERVICE_RULES = [
    ("promo codes / guide",   r"promo ?codes?|\bguide\b|optimi[sz]ation|\bfps\b|voice ?chat"),
    ("event currency farm",   r"pearls?|april|apricoins|event coins|summer|\bcurrency\b|candy|candies|\btokens?\b|halloween|christmas|winter"),
    ("gems farm",             r"\bgems?\b"),
    ("level farm",            r"\blvl\b|\blevels?\b|\bxp\b"),
    ("private server",        r"vip server|private server"),
    ("get a unit / evo for you", r"(get|getting|obtain).{0,40}(to|for|on) your account|\bevo\b|evolve|evolution|unit"),
    ("progress help",         r"story|raid|portal|stage|infinit[ey]|\binf\b|help|anything|dungeon|tower|castle|mansion|floors?|challenge|farm|\d+\s*hours?|\bafk\b|24/7"),
]
AA_PASS_RULES = [
    ("any gamepass (per robux)", r"any ?game ?pass|1 ?(pcs|unit|x) ?= ?1 ?robux|price for 1 robux|1x = 1"),
    ("premium / battle pass", r"premium pass|battle ?pass"),
    ("bundle",                r"bundle"),
    ("gems",                  r"\bgems?\b"),
    ("event currency",        r"apri ?coins|april ?coins|pearls?|event"),
    ("trait rerolls",         r"trait|reroll"),
    ("display units",         r"display"),
    ("unit storage",          r"storage"),
    ("skip levels",           r"skip"),
    ("vip",                   r"\bvip\b"),
]
AA_SKIN = r"\bskins?\b|\[(summer|christmas|halloween|winter|spring|easter) 20\d\d\]|(halloween|christmas) 20\d\d"
AA_STAT_ONLY = r"^\W*(full )?(sss|ss|s\+?|s-)\s*(dmg|damage|spa|range|rng|stat)"
AA_UNEVO = r"\bun ?evo|\bno ?evo|\bnon ?evo|\bnot evo|\bunevolved"
AA_EVO = r"\bevo\b|\bevl\b|\bevolved?\b|\bevolute\b|\(evo\)"
AA_STATS = r"\bs[s\+\-]?\b.{0,3}\b[abs][s\+\-]?\b|\b(dmg|damage|spa|rng|range)\b|\d+(\.\d+)?%|good stats|perfect"
# unit name -> every way sellers write it (both names of a unit, its evolved name)
AA_UNITS = [
    ("dark mage",            r"dark mage|fallen star"),
    ("shadowgirl / homura",  r"shadow ?girl|homur[aou]|time travell?er"),
    ("umbra / cid",          r"umbra|\bcid\b|nuclear"),
    ("illusionist / aizen",  r"illusionist|aizen|transcended"),
    ("switchblade",          r"switchblade|deception"),
    ("elf mage / frieren",   r"elf mage|frieren"),
    ("golden king / gilgamesh", r"golden king|gilgamesh|lord of heroes"),
    ("sea god / poseidon",   r"sea god|poseidon|tyrant of the seas"),
    ("enlightened / buddha", r"enlightened|buddha|nirvana"),
    ("cream / vanilla ice",  r"\bcream\b|vanilla ice"),
    ("siren",                r"\bsiren"),
    ("dracula / alucard",    r"dracula|alucard|unholy king"),
    ("inhuman / dazai",      r"inhuman|dazai|nullifier"),
    ("ice queen / esdeath",  r"ice queen|esdeath|empire'?s strongest"),
    ("vengeful swordsman / chihiro", r"vengeful swordsman|chihiro"),
    ("legendary assassin / sakamoto", r"legendary ass?ass?in|sakamoto"),
    ("somber / buzzsaw",     r"somber|buzzsaw"),
    ("chuuni",               r"chuuni"),
    ("idol / ai",            r"\bidol\b|hoshino"),
    ("death ninja / immortal butcher", r"death ninja|immortal butcher"),
    ("toad sensei",          r"toad (sensei|sage)"),
    ("millie / mamy",        r"millie|\bmamy\b"),
    ("green alien",          r"green alien"),
    ("skeleton knight / skull knight", r"skeleton knight|skull knight"),
    ("skeleton king",        r"skeleton king|soul king|\bbrook\b"),
    ("killstreak",           r"killstreak"),
    ("deer-tan",             r"deer[ -]?tan|nakatan"),
    ("nagumo",               r"nagumo"),
    ("stringy / doflamingo", r"stringy|doflamingo"),
    ("pain / raukai",        r"raukai|\bpain\b|agony"),
    ("violentine",           r"violentine"),
    ("snow reaper / rukia",  r"snow reaper|rukia"),
    ("spirit reaper",        r"spirit reaper|full hollow"),
    ("puppet girl / yoshino", r"puppet girl|yoshin[oa]"),
    ("fiend girl / hinami",  r"fiend girl|hinami"),
    ("blood / power",        r"\bblood \(|\bpower\b|unleashed"),
    ("curse / aki",          r"\bcurse\b|\baki\b"),
    ("weather girl",         r"weather girl"),
    ("mangaka / rohan",      r"mangaka|rohan"),
    ("pirate king / roger",  r"pirate king|\broger\b"),
    ("gravity mage",         r"gravity mage"),
    ("hammerhead",           r"hammerhead|shark empress"),
    ("robot / mechamaru",    r"\brobot\b|mechamaru"),
    ("fiery commander / yamamoto", r"fiery commander|yamamoto|hellfire"),
    ("bubblegum",            r"bubblegum"),
    ("crusader",             r"crusader|cruader"),
    ("ice lily / emilia",    r"ice lily|emilia"),
    ("flash ninja / minato", r"flash ninja|minato"),
]
AA_NOISE = set("""anime adventures adventure roblox items item trade services mail other fast faster quick instant
instantly delivery issue issuance issued auto automatic price prices best cheap cheapest top new good great low sale
sell selling buy evo evl evolved evolute unevo unevolved non not shiny full sss spa dmg damage range rng stat stats
unit units the and for with from your you will per pcs piece all any only just very limited secret mythic legendary
update pre order trading""".split())


def aa_name_from_title(text):
    words = list(dict.fromkeys(w for w in re.findall(r"[a-z]+", text) if len(w) > 2 and w not in AA_NOISE))
    return " ".join(words[:2]) if words else None


def tag_aa(title, f_type=None, f_method=None):
    text = clean_title(title).lower()
    marketplace_type = MARKETPLACE_TYPES.get(f_type, f_type or "unknown")
    unit = first_match(AA_UNITS, text)
    pass_name = "-"

    if re.search(AA_SCRIPT, text):
        product = "script"
    elif marketplace_type == "accounts":
        product = "account"
    elif marketplace_type == "gamepass":
        product = "gamepass"
        pass_name = first_match(AA_PASS_RULES, text) or "other pass"
    elif marketplace_type == "guides":
        # a few sellers file units under Guides; a named unit is still a unit
        product = "unit" if unit else "promo codes / guide"
    elif marketplace_type == "services" or re.search(r"help (you )?with anything|i can (help|get through)", text):
        product = first_match(AA_SERVICE_RULES, text) or "other service"
    elif re.search(AA_SKIN, text):
        product = "skin"
    elif re.search(r"fodder", text):
        product = "fodder unit"
    elif unit is None and re.search(AA_STAT_ONLY, text):
        product = "stat roll (no unit named)"
    else:
        product = "unit"

    is_unit = product == "unit"
    if is_unit:
        evo = "unevo" if re.search(AA_UNEVO, text) else ("evo" if re.search(AA_EVO, text) else "-")
        shiny = "shiny" if "shiny" in text else "normal"
        stats = "SSS" if re.search(r"\bsss\b", text) else ("rolled" if re.search(AA_STATS, text) else "-")
        item = unit or aa_name_from_title(text) or "-"
    else:
        evo = shiny = stats = item = "-"

    return {
        "marketplace_type": marketplace_type,
        "delivery": MARKETPLACE_METHODS.get(f_method, "other"),
        "product": product,
        "evo": evo,
        "shiny": shiny,
        "stats": stats,
        "item": item,
        "pass": pass_name,
        "rarity": "-",
        "location": "-",
        "qty": None,
        "hours": None,
    }


GAME_TAGGERS = {4490: tag_offer, 925: tag_mm2, 4753: tag_aa}


def tag_for(category_id, title, f_type=None, f_method=None):
    """Pick the right tagger for a marketplace category."""
    return GAME_TAGGERS.get(category_id, tag_offer)(title, f_type, f_method)
