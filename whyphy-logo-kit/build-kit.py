"""WhyPhy logo kit builder. Writes SVGs into ./kit and PNG/ICO exports."""
import io, os, subprocess
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.transformPen import TransformPen
from PIL import Image

OUT = "/home/claude/kit"
os.makedirs(OUT, exist_ok=True)
RED, BLUE, WHITE = "#AB0520", "#0C234B", "#FFFFFF"

THEMES = {
    # for Arizona Blue / dark backgrounds
    "dark":  dict(people=WHITE, link=WHITE, outline=WHITE, card=WHITE, card_stroke=None, hw=WHITE, why=BLUE),
    # for white / light backgrounds (line-icon card like the NIC references)
    "light": dict(people=BLUE,  link=BLUE,  outline=WHITE, card=WHITE, card_stroke=BLUE, hw=BLUE,  why=BLUE),
}

def n(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")

# ---------- text to paths ----------
class Font:
    def __init__(self, path):
        self.f = TTFont(path); self.gs = self.f.getGlyphSet()
        self.cmap = self.f.getBestCmap(); self.hm = self.f["hmtx"]
        self.upm = self.f["head"].unitsPerEm
    def layout(self, text, track=0):
        x = 0; items = []
        for ch in text:
            g = self.cmap[ord(ch)]; items.append((g, x)); x += self.hm[g][0] + track
        return items
    def bounds(self, items):
        bp = BoundsPen(self.gs)
        for g, x in items: self.gs[g].draw(TransformPen(bp, (1, 0, 0, 1, x, 0)))
        return bp.bounds
    def path(self, items, s, tx, ty):
        out = ""
        for g, x in items:
            pen = SVGPathPen(self.gs, ntos=n)
            self.gs[g].draw(TransformPen(pen, (s, 0, 0, -s, tx + x * s, ty)))
            out += pen.getCommands()
        return out

XB = Font("/home/claude/Montserrat-ExtraBold.ttf")
SB = Font("/home/claude/Montserrat-SemiBold.ttf")

# ---------- components (native 512-space coordinates) ----------
_uid = [0]
def uid(p):
    _uid[0] += 1; return f"{p}{_uid[0]}"

def people(t, link_w=8, node_r=12, node_sw=7):
    """Three students joined by peaked network links. Uses a mask knockout so it
    works on any background (no background-coloured keyline)."""
    m = uid("ko")
    center = '<circle cx="256" cy="318" r="35"/><path d="M194 444 A62 62 0 0 1 318 444 Z"/>'
    return f'''<defs><mask id="{m}" maskUnits="userSpaceOnUse" x="0" y="0" width="512" height="512">
  <rect width="512" height="512" fill="#fff"/>
  <g fill="#000" stroke="#000" stroke-width="26" stroke-linejoin="round">{center}</g>
</mask></defs>
<g fill="{t['people']}" mask="url(#{m})">
  <circle cx="160" cy="350" r="27"/><path d="M114 444 A46 46 0 0 1 206 444 Z"/>
  <circle cx="352" cy="350" r="27"/><path d="M306 444 A46 46 0 0 1 398 444 Z"/>
</g>
<g fill="none" stroke="{t['link']}" stroke-width="{link_w}" stroke-linecap="round" stroke-linejoin="round">
  <polyline points="168,418 204,364 256,424"/><polyline points="256,424 308,364 344,418"/>
</g>
<g fill="{RED}" stroke="{t['outline']}" stroke-width="10" stroke-linejoin="round" paint-order="stroke">{center}</g>
<g fill="{RED}" stroke="{t['outline']}" stroke-width="{node_sw}">
  <circle cx="204" cy="364" r="{node_r}"/><circle cx="308" cy="364" r="{node_r}"/>
</g>'''
PEOPLE_BOX = (114, 278, 398, 449)   # x0,y0,x1,y1 of the people mark (outline included, bottom clipped at 449)

def card(t, leg=226):
    """NIC expansion card carrying the WhyPhy wordmark."""
    CX, CY, CW, CH = 94, 92, 370, 100
    items = XB.layout("WhyPhy")
    xmin, ymin, xmax, ymax = XB.bounds(items)
    TX0, TW = 118, 250
    s = TW / (xmax - xmin); tx = TX0 - xmin * s; ty = CY + CH / 2 + (ymin + ymax) / 2 * s
    why, phy = XB.path(items[:3], s, tx, ty), XB.path(items[3:], s, tx, ty)
    fy = CY + CH - 2; fingers = []
    for x0, x1 in ((128, 258), (286, 440)):
        x = x0
        while x + 9 <= x1:
            fingers.append(f'<rect x="{x}" y="{fy}" width="9" height="16" rx="1.5"/>'); x += 15
    cx, cy, cs = 418, CY + CH / 2, 40
    chip = [f'<rect x="{cx-cs/2}" y="{cy-cs/2}" width="{cs}" height="{cs}" rx="4"/>']
    for k in (-12, 0, 12):
        chip += [f'<rect x="{cx+k-2.5}" y="{cy-cs/2-9}" width="5" height="9"/>',
                 f'<rect x="{cx+k-2.5}" y="{cy+cs/2}" width="5" height="9"/>',
                 f'<rect x="{cx-cs/2-9}" y="{cy+k-2.5}" width="9" height="5"/>',
                 f'<rect x="{cx+cs/2}" y="{cy+k-2.5}" width="9" height="5"/>']
    stroke = f' stroke="{t["card_stroke"]}" stroke-width="7"' if t["card_stroke"] else ""
    return f'''<path d="M50 78 H{CX-4} V{leg}" fill="none" stroke="{t['hw']}" stroke-width="16" stroke-linecap="round" stroke-linejoin="round"/>
<g fill="{t['hw']}">{''.join(fingers)}</g>
<rect x="{CX}" y="{CY}" width="{CW}" height="{CH}" rx="10" fill="{t['card']}"{stroke}/>
<g fill="{BLUE}">{''.join(chip)}</g>
<rect x="{cx-9}" y="{cy-9}" width="18" height="18" rx="2" fill="{WHITE}"/>
<path fill="{t['why']}" d="{why}"/>
<path fill="{RED}" d="{phy}"/>'''
CARD_BOX = (42, 70, 468, 234)
CARD_BOX_SHORT = (42, 70, 468, 214)   # header variant: bracket leg ends with the connector

def place(frag, box, x, y, h):
    """Scale fragment so its box is h tall, with top-left at (x, y). Returns (svg, width)."""
    x0, y0, x1, y1 = box; s = h / (y1 - y0)
    return (f'<g transform="translate({n(x)} {n(y)}) scale({n(s)}) translate({-x0} {-y0})">\n{frag}\n</g>',
            (x1 - x0) * s)

def svg(w, h, body, title, bg=None, rx=0):
    b = f'<rect width="{n(w)}" height="{n(h)}" rx="{rx}" fill="{bg}"/>\n' if bg else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n(w)} {n(h)}" width="{n(w)}" height="{n(h)}">\n'
            f'<title>{title}</title>\n{b}{body}\n</svg>\n')

def write(name, content):
    open(f"{OUT}/{name}", "w").write(content); return f"{OUT}/{name}"

def png(svgfile, out, w=None, h=None):
    args = ["rsvg-convert", svgfile, "-o", out]
    if w: args += ["-w", str(w)]
    if h: args += ["-h", str(h)]
    subprocess.run(args, check=True)

# ---------- 1. Horizontal lockup (transparent) ----------
def horizontal(t):
    H = 200; pad = 16
    ph = H * 1.0; ch = H * 0.86
    p, pw = place(people(t), PEOPLE_BOX, pad, pad, ph)
    c, cw = place(card(t), CARD_BOX, pad + pw + 44, pad + (ph - ch) / 2, ch)
    return pad + pw + 44 + cw + pad, H + 2 * pad, p + "\n" + c
for th in THEMES:
    w, h, body = horizontal(THEMES[th])
    write(f"whyphy-logo-horizontal-{th}.svg", svg(w, h, body, f"WhyPhy logo — horizontal ({th} backgrounds)"))

# ---------- 2. Header logo (card wordmark only; transparent) ----------
for th in THEMES:
    H = 120; pad = 6
    c, cw = place(card(THEMES[th], leg=206), CARD_BOX_SHORT, pad, pad, H)
    write(f"whyphy-header-{th}.svg", svg(cw + 2 * pad, H + 2 * pad, c, f"WhyPhy header logo ({th} backgrounds)"))

# ---------- 3. Stacked badge (the full icon, v5) ----------
def stacked(rx):
    t = THEMES["dark"]
    c, cw = place(card(t), CARD_BOX, 42, 70 + 0, 164)          # native position
    p, pw = place(people(t), PEOPLE_BOX, 0, 0, 1)                # placeholder, replaced below
    # people at the v5 position: native group scaled 1.12 about (256,444), shifted -24
    p = f'<g transform="translate(0 -24) translate(256 444) scale(1.12) translate(-256 -444)">\n{people(t)}\n</g>'
    return svg(512, 512, c + "\n" + p, "WhyPhy badge", bg=BLUE, rx=rx)
write("whyphy-badge.svg", stacked(112))

# ---------- 4. Favicon (people mark only; heavier links for tiny sizes) ----------
def favicon(rx, scale_frac=0.80, heavy=True):
    t = THEMES["dark"]
    frag = people(t, link_w=14 if heavy else 8, node_r=17 if heavy else 12, node_sw=8)
    x0, y0, x1, y1 = PEOPLE_BOX
    s = 512 * scale_frac / (x1 - x0); w = (x1 - x0) * s; h = (y1 - y0) * s
    body = f'<g transform="translate({n((512-w)/2)} {n((512-h)/2 + 8)}) scale({n(s)}) translate({-x0} {-y0})">\n{frag}\n</g>'
    return svg(512, 512, body, "WhyPhy favicon", bg=BLUE, rx=rx)
fav = write("favicon.svg", favicon(112))
touch = write("apple-touch-icon-src.svg", favicon(0, 0.70))   # full-bleed; iOS rounds corners itself

# ---------- 5. Open Graph / social share image ----------
def og():
    W, H = 1200, 630
    t = THEMES["dark"]
    LH = 230
    p, pw = place(people(t), PEOPLE_BOX, 0, 0, LH)
    c, cw = place(card(t), CARD_BOX, 0, 0, LH * 0.86)
    total = pw + 60 + cw; x = (W - total) / 2; y = 150
    p, _ = place(people(t), PEOPLE_BOX, x, y, LH)
    c, _ = place(card(t), CARD_BOX, x + pw + 60, y + LH * 0.07, LH * 0.86)
    # tagline + url
    def line(font, text, size, cy, fill):
        items = font.layout(text); xmin, ymin, xmax, ymax = font.bounds(items)
        s = size / font.upm; tx = (W - (xmax - xmin) * s) / 2 - xmin * s
        return f'<path fill="{fill}" d="{font.path(items, s, tx, cy)}"/>'
    tag = line(SB, "Crowdsourced Wi-Fi scores for every campus building", 34, 470, WHITE)
    url = line(XB, "whyphy.app", 30, 530, WHITE)
    return svg(W, H, "\n".join([p, c, tag, url]), "WhyPhy — social share image", bg=BLUE)
ogf = write("og-image.svg", og())

# ---------- raster exports ----------
png(ogf, f"{OUT}/og-image.png", w=1200)
png(touch, f"{OUT}/apple-touch-icon.png", w=180)
for sz in (192, 512):
    png(fav, f"{OUT}/icon-{sz}.png", w=sz)
ims = []
for sz in (16, 32, 48):
    png(fav, f"/tmp/f{sz}.png", w=sz); ims.append(Image.open(f"/tmp/f{sz}.png").convert("RGBA"))
ims[-1].save(f"{OUT}/favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=ims[:-1])
for th in THEMES:
    png(f"{OUT}/whyphy-header-{th}.svg", f"{OUT}/whyphy-header-{th}@2x.png", h=96)
    png(f"{OUT}/whyphy-logo-horizontal-{th}.svg", f"{OUT}/whyphy-logo-horizontal-{th}.png", h=400)
os.remove(touch)
print("\n".join(sorted(os.listdir(OUT))))
