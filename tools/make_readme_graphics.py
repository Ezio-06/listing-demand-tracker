"""Builds the README graphics (light + dark SVG). Plain string templates, no dependencies.

Every number drawn here comes from samples/ (report 2026-11-12, coverage 2026-11-23) or from the rules
written in src/report.py. Run: python tools/make_readme_graphics.py
"""
import math
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "assets"
OUT.mkdir(parents=True, exist_ok=True)
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, monospace"

T = {
    "light": dict(bg="#ffffff", card="#f6f8fa", line="#d1d9e0", ink="#1f2328", ink2="#59636e",
                  accent="#2a78d6", accent_bg="#eaf2fc", red="#d1242f", red_bg="#fdeeee",
                  green="#1a7f37", green_bg="#e9f6ec", arrow="#818b98", amber="#9a6700", amber_bg="#fff8e1"),
    "dark": dict(bg="#0d1117", card="#151b23", line="#3d444d", ink="#f0f6fc", ink2="#9198a1",
                 accent="#4493f8", accent_bg="#13233a", red="#f85149", red_bg="#2a1517",
                 green="#3fb950", green_bg="#12261a", arrow="#656c76", amber="#d29922", amber_bg="#2a2111"),
}


def svg(w, h, body, t):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'font-family="{FONT}">\n<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
            f'fill="{t["arrow"]}"/></marker></defs>\n<rect width="{w}" height="{h}" rx="12" fill="{t["bg"]}"/>\n'
            f'{body}\n</svg>\n')


def txt(x, y, lines, size, color, weight=400, anchor="start", lh=1.35, family=None):
    if isinstance(lines, str):
        lines = [lines]
    fam = f' font-family="{family}"' if family else ""
    out = []
    for i, ln in enumerate(lines):
        ln = ln.replace("&", "&amp;").replace("<", "&lt;")
        out.append(f'<text x="{x}" y="{y + i * size * lh:.1f}" font-size="{size}" fill="{color}" '
                   f'font-weight="{weight}" text-anchor="{anchor}"{fam}>{ln}</text>')
    return "\n".join(out)


def box(x, y, w, h, t, fill=None, stroke=None, rx=10):
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill or t["card"]}" '
            f'stroke="{stroke or t["line"]}" stroke-width="1.2"/>')


def arrow(x1, y1, x2, y2, t, dash=False, both=False):
    d = ' stroke-dasharray="4 4"' if dash else ""
    start = ' marker-start="url(#ah)"' if both else ""
    return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{t["arrow"]}" stroke-width="1.6"'
            f'{d} marker-end="url(#ah)"{start}/>')


def write(name, w, h, body_fn):
    for mode, t in T.items():
        (OUT / f"{name}-{mode}.svg").write_text(svg(w, h, body_fn(t), t), encoding="utf-8")


# ---------------------------------------------------------------- banner
def banner(t):
    pts = []
    v = 150.0
    for i in range(97):                       # deterministic wobbly line, drifting up
        v += math.sin(i * 1.7) * 3.2 + math.cos(i * 0.6) * 2.4 - 0.45
        pts.append(f"{i * 10},{v:.1f}")
    stats = [("3", "marketplace categories"), ("5 min", "between snapshots"),
             ("98%", "of snapshots captured"), ("40M", "snapshot rows stored")]
    b = [f'<polyline points="{" ".join(pts)}" fill="none" stroke="{t["accent"]}" stroke-width="2" opacity="0.18"/>',
         txt(40, 82, "listing-demand-tracker", 42, t["ink"], 800, family=MONO),
         txt(42, 116, "Works out what sells on a marketplace by watching public listing pages, and only calls a trend when it can back it up.",
             15.5, t["ink2"], 500)]
    for i, (big, small) in enumerate(stats):
        x = 42 + i * 225
        b.append(txt(x, 182, big, 28, t["accent"], 800))
        b.append(txt(x, 206, small, 12.5, t["ink2"]))
    return "\n".join(b)


# ---------------------------------------------------------------- pipeline
STEPS = [
    ("1", "Snapshot", ["Every 5 minutes, save", "each category page", "(raw copy kept)."]),
    ("2", "Store", ["Every offer's price,", "stock and seller go", "into SQLite."]),
    ("3", "Spot drops", ["Stock fell between", "two snapshots? That", "may be a sale."]),
    ("4", "Filter", ["Throw out edits and", "drops across a gap", "in collection."]),
    ("5", "Count", ["Distinct offers sold,", "per hour the collector", "was really running."]),
    ("6", "Vote", ["5 signals vote. A trend", "needs them to agree", "and beat the noise."]),
]


def pipeline(t):
    bw, gap, x0, y0, bh = 140, 18, 21, 64, 104
    b = [txt(24, 34, "From a web page to a trend", 17, t["ink"], 700)]
    for i, (n, title, cap) in enumerate(STEPS):
        x = x0 + i * (bw + gap)
        hot = i >= 3
        b.append(box(x, y0, bw, bh, t, t["accent_bg"] if hot else t["card"], t["accent"] if hot else t["line"]))
        b.append(f'<circle cx="{x + 18}" cy="{y0 + 20}" r="10" fill="{t["accent"] if hot else t["arrow"]}"/>')
        b.append(txt(x + 18, y0 + 24, n, 11, "#ffffff", 700, "middle"))
        b.append(txt(x + 34, y0 + 25, title, 13.5, t["ink"], 700))
        b.append(txt(x + 12, y0 + 52, cap, 11, t["ink2"]))
        if i < len(STEPS) - 1:
            b.append(arrow(x + bw + 2, y0 + bh / 2, x + bw + gap - 2, y0 + bh / 2, t))
    gx = x0 + 3 * (bw + gap)
    gw = 3 * bw + 2 * gap
    b.append(arrow(gx + gw / 2, y0 + bh + 2, gx + gw / 2, 226, t, dash=True))
    b.append(box(gx, 230, gw, 72, t, t["amber_bg"], t["amber"]))
    b.append(txt(gx + 16, 256, "?  Not sure → say so", 13, t["amber"], 700))
    b.append(txt(gx + 16, 280, "Too little data shows \"?\" or \"not enough data\". Never a guess.", 11, t["ink2"]))
    b.append(txt(x0, 252, ["Steps 1-3 collect", "the evidence.", "Steps 4-6 decide", "what it's worth."], 11, t["ink2"], lh=1.4))
    return "\n".join(b)


# ---------------------------------------------------------------- one bad edit
def edit_vs_sale(t):
    b = [txt(24, 34, "Why v2 counts events, not dollars", 17, t["ink"], 700)]
    cols = [
        (24, "A real sale", t["green"], t["green_bg"], ["Stock 12 → 11", "A buyer took 1 unit."],
         ["v1 (dollars): +1 unit's price", "v2 (events): 1 offer sold"]),
        (336, "A seller edits the number", t["red"], t["red_bg"],
         ["Stock 10,000 → 1,000 overnight", "Nobody bought 9,000 units."],
         ["v1 (dollars): one fake $2,591 \"sale\"", "v2 (events): ignored, it's an edit"]),
        (648, "The collector was off", t["amber"], t["amber_bg"],
         ["Stock 40 → 25 across a gap", "Sale or edit? Can't tell."],
         ["v1: counted it anyway", "v2: skipped, and says so"]),
    ]
    for x, title, c, bg, seen, result in cols:
        b.append(box(x, 56, 288, 190, t, bg, c))
        b.append(txt(x + 16, 84, title, 14, c, 700))
        b.append(txt(x + 16, 112, "What the data shows", 11, t["ink2"], 700))
        b.append(txt(x + 16, 132, seen, 12.5, t["ink"]))
        b.append(txt(x + 16, 178, "What each version does", 11, t["ink2"], 700))
        b.append(txt(x + 16, 198, result, 12.5, t["ink"], lh=1.5))
    b.append(txt(24, 276, "The $2,591 figure comes from the notes on the original v1 report. One row like that was enough to flip a whole ranking.",
                 11.5, t["ink2"]))
    return "\n".join(b)


# ---------------------------------------------------------------- architecture
def architecture(t):
    b = [txt(24, 34, "Two devices, one database", 17, t["ink"], 700)]
    b.append(box(24, 60, 210, 80, t, t["accent_bg"], t["accent"]))
    b.append(txt(40, 86, "PC collector", 14, t["ink"], 700))
    b.append(txt(40, 108, ["Every 5 min while the PC", "is on. Main collector."], 11, t["ink2"]))
    b.append(box(24, 190, 210, 80, t))
    b.append(txt(40, 216, "Phone collector (backup)", 14, t["ink"], 700))
    b.append(txt(40, 238, ["Takes over after 6 min of", "no PC heartbeat."], 11, t["ink2"]))
    b.append(arrow(110, 142, 110, 188, t))
    b.append(txt(122, 170, "heartbeat every minute", 10.5, t["ink2"]))
    b.append(arrow(190, 188, 190, 142, t))
    b.append(txt(202, 160, "snapshots merged in", 10.5, t["ink2"], anchor="start"))
    b.append(box(330, 100, 230, 110, t, t["card"], t["line"]))
    b.append(txt(346, 128, "SQLite + raw pages", 14, t["ink"], 700))
    b.append(txt(346, 150, ["offers, sellers, runs, and", "a gzipped copy of every", "page, so bugs can be re-parsed"], 11, t["ink2"]))
    b.append(arrow(236, 100, 328, 130, t))
    b.append(arrow(236, 230, 328, 190, t, dash=True))
    b.append(box(660, 60, 276, 64, t, t["green_bg"], t["green"]))
    b.append(txt(676, 86, "report.py", 14, t["green"], 700))
    b.append(txt(676, 106, "todo.md (plain words) + numbers.csv", 11, t["ink2"]))
    b.append(box(660, 142, 276, 64, t))
    b.append(txt(676, 168, "coverage.py", 14, t["ink"], 700))
    b.append(txt(676, 188, "Did every 5-minute slot get filled?", 11, t["ink2"]))
    b.append(box(660, 224, 276, 64, t))
    b.append(txt(676, 250, "housekeeping.py (daily)", 14, t["ink"], 700))
    b.append(txt(676, 270, "Delete old, compress unchanged rows", 11, t["ink2"]))
    for y in (92, 174, 256):
        b.append(arrow(562, 155, 658, y, t))
    return "\n".join(b)


# ---------------------------------------------------------------- coverage
COVER = [("Steal An Egg", 97.9, 282, 288, "10 PC + 272 phone"),
         ("Murder Mystery 2", 98.3, 283, 288, "9 PC + 273 phone"),
         ("Anime Adventures", 98.3, 283, 288, "9 PC + 273 phone")]


def coverage(t):
    b = [txt(24, 34, "Did it actually collect? 24 hours to 2026-11-23", 17, t["ink"], 700),
         txt(24, 56, "Expected: one snapshot per category every 5 minutes = 288 slots a day.", 11.5, t["ink2"])]
    x0, bw = 190, 560
    for i, (name, pct, filled, total, who) in enumerate(COVER):
        y = 86 + i * 62
        b.append(txt(24, y + 20, name, 13, t["ink"], 700))
        b.append(f'<rect x="{x0}" y="{y}" width="{bw}" height="28" rx="6" fill="{t["red_bg"]}" stroke="{t["red"]}" stroke-width="1"/>')
        b.append(f'<rect x="{x0}" y="{y}" width="{bw * pct / 100:.1f}" height="28" rx="6" fill="{t["green"]}" opacity="0.85"/>')
        b.append(txt(x0 + bw + 14, y + 19, f"{pct}%", 15, t["ink"], 800))
        b.append(txt(x0, y + 46, f"{filled} of {total} slots filled · good runs: {who}", 11, t["ink2"]))
    b.append(txt(24, 280, "Red = slots missed (5-6 per category, in 4 gaps of 10-16 min; every failed attempt was a name-resolution (DNS) error).", 11.5, t["ink2"]))
    return "\n".join(b)


# ---------------------------------------------------------------- what sells
SELLS = [("egg", 79, 3923), ("script", 50, 958), ("gamepass", 24, 277), ("other", 18, 827),
         ("afk stand", 10, 794), ("farm on account", 8, 271), ("guide", 8, 283)]


def what_sells(t):
    b = [txt(24, 34, "What the report says sells: Steal An Egg, 24 h to 2026-11-12", 17, t["ink"], 700),
         txt(24, 56, "Distinct offers that sold, with how many of that kind were on the page.", 11.5, t["ink2"])]
    x0, bw, mx = 150, 470, 79
    for i, (name, sold, seen) in enumerate(SELLS):
        y = 80 + i * 34
        b.append(txt(24, y + 17, name, 12.5, t["ink"], 600))
        b.append(f'<rect x="{x0}" y="{y}" width="{bw * sold / mx:.1f}" height="22" rx="5" fill="{t["accent"]}"/>')
        b.append(txt(x0 + bw * sold / mx + 10, y + 16, f"{sold}", 13, t["ink"], 800))
        b.append(txt(x0 + bw + 70, y + 16, f"of {seen:,} seen", 11, t["ink2"]))
    b.append(txt(24, 336, "Eggs lead on volume but a typical egg order is about $0.26; gamepasses sell far less often at about $2.27. Counting events keeps both visible.",
                 11.5, t["ink2"]))
    return "\n".join(b)


# ---------------------------------------------------------------- votes
SIGNALS = [("Sales", "offers whose stock fell", "1 vote"), ("Restocks", "stock back up after selling", "1 vote"),
           ("New listings", "brand-new offer ids", "1 vote"), ("List price", "median now vs before", "1 vote"),
           ("Seller reviews", "weakest: covers all their games", "½ vote")]


def votes(t):
    b = [txt(24, 34, "A trend needs the signals to agree", 17, t["ink"], 700)]
    for i, (name, what, vote) in enumerate(SIGNALS):
        y = 56 + i * 52
        half = vote.startswith("½")
        b.append(box(24, y, 400, 42, t, t["card"], t["line"]))
        b.append(txt(40, y + 18, name, 13, t["ink"], 700))
        b.append(txt(40, y + 34, what, 10.5, t["ink2"]))
        b.append(txt(408, y + 26, vote, 12, t["amber"] if half else t["accent"], 700, "end"))
        b.append(arrow(426, y + 21, 506, 176, t))
    b.append(box(510, 100, 426, 150, t, t["accent_bg"], t["accent"]))
    b.append(txt(530, 128, "Verdict, per product / location / rarity", 13.5, t["ink"], 700))
    b.append(txt(530, 154, ["RISING: 2.5+ votes up and sales not down", "FALLING: the same, downward",
                            "Otherwise: steady or mixed", "Too little data: \"not enough data\""], 12, t["ink"], lh=1.55))
    b.append(txt(530, 236, "Each signal moves only past ~2 standard errors of noise.", 10.5, t["ink2"]))
    return "\n".join(b)


if __name__ == "__main__":
    (OUT / "diagrams").mkdir(exist_ok=True)
    (OUT / "charts").mkdir(exist_ok=True)
    jobs = [("diagrams/banner", 960, 250, banner), ("diagrams/pipeline", 960, 330, pipeline),
            ("diagrams/architecture", 960, 310, architecture), ("diagrams/signals", 960, 330, votes),
            ("charts/edit_vs_sale", 960, 300, edit_vs_sale), ("charts/coverage", 960, 306, coverage),
            ("charts/what_sells", 960, 360, what_sells)]
    for name, w, h, fn in jobs:
        write(name, w, h, fn)
    print("wrote", len(jobs) * 2, "svg files to", OUT)
