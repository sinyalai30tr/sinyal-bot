"""Kanal marka görselleri: simge, profil fotoğrafı, YouTube kapağı.

Sinyal       : yayın dalgası (bir noktadan yayılan üç renkli yay)
Manga Masası : hız çizgileri önünde, içinde "!?" olan manga konuşma balonu
Logolar kodla çizilir.
Çalıştır:  python -m trendbot.brand   ->  assets/logo/ altına PNG'leri yazar.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import ROOT

LOGO_DIR = ROOT / "assets" / "logo"
FONT_DIR = ROOT / "assets" / "fonts"

NIGHT = (18, 13, 34)
WHITE = (243, 240, 250)
DARK_ARCS = [(255, 77, 61), (255, 214, 10), (61, 220, 255)]   # Koyu zemin: kırmızı, sarı, camgöbeği
LIGHT_ARCS = [(232, 56, 42), (242, 154, 0), (10, 156, 196)]   # Açık zemin: bir ton koyu


def draw_icon(size: int, arcs=DARK_ARCS, dot=WHITE, bg=None, pad: float = 0.0) -> Image.Image:
    """Simgeyi `size` piksel kare olarak çizer (4x büyük çizip küçültür = pürüzsüz kenarlar).
    Geometri logodaki SVG ile aynı: 120 birimlik alanda merkez (28,92), yarıçaplar 82/58/34."""
    ss = 4
    S = size * ss
    img = Image.new("RGBA", (S, S), bg + (255,) if bg else (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    inner = S * (1 - 2 * pad)
    k = inner / 120.0
    ox = oy = S * pad
    cx, cy = ox + 28 * k, oy + 92 * k
    width = 12 * k
    for r, color in zip((82, 58, 34), arcs):
        rr = r * k
        box = [cx - rr - width / 2, cy - rr - width / 2, cx + rr + width / 2, cy + rr + width / 2]
        d.arc(box, start=270, end=360, fill=color, width=int(width))
        for px, py in ((cx, cy - rr), (cx + rr, cy)):  # Yuvarlak uçlar
            d.ellipse([px - width / 2, py - width / 2, px + width / 2, py + width / 2], fill=color)
    dr = 11 * k
    d.ellipse([cx - dr, cy - dr, cx + dr, cy + dr], fill=dot)
    return img.resize((size, size), Image.LANCZOS)


def _font(size: int, weight: int, name: str = "Unbounded-Variable.ttf") -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(FONT_DIR / name), size)
    try:
        f.set_variation_by_axes([weight])
    except Exception:  # noqa: BLE001
        pass
    return f


def profile_picture(size: int = 1080) -> Image.Image:
    """Instagram / YouTube profil fotoğrafı. Platformlar daire kırptığı için simge ortada ve küçük."""
    img = Image.new("RGB", (size, size), NIGHT)
    icon = draw_icon(int(size * 0.62))
    off = (size - icon.width) // 2
    img.paste(icon, (off - int(size * 0.02), off + int(size * 0.01)), icon)
    return img


def youtube_banner() -> Image.Image:
    """2560x1440 kanal kapağı. Her cihazda görünen güvenli alan ortadaki 1546x423."""
    W, H = 2560, 1440
    img = Image.new("RGB", (W, H), NIGHT)
    d = ImageDraw.Draw(img)
    # Arka planda çok soluk büyük dalgalar (dekor)
    big = draw_icon(1500, arcs=[(40, 28, 70), (34, 25, 60), (29, 22, 52)], dot=(29, 22, 52))
    img.paste(big, (W - 1250, -160), big)
    # Güvenli alan içinde logo + slogan
    icon = draw_icon(300)
    word = _font(210, 700)
    tag = _font(58, 500, "Montserrat-Variable.ttf")
    text = "sinyal"
    tw = d.textbbox((0, 0), text, font=word)
    w_word = tw[2] - tw[0]
    total = 300 + 50 + w_word
    x0 = (W - total) // 2
    yc = H // 2 - 30
    img.paste(icon, (x0, yc - 170), icon)
    d.text((x0 + 350, yc - 40), text, font=word, fill=WHITE, anchor="ls")
    d.text((x0 + 356, yc + 60), "Yapay zekâ gündemi, 30 saniyede", font=tag, fill=(201, 194, 221), anchor="ls")
    return img


def build_all() -> list[Path]:
    LOGO_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    p = LOGO_DIR / "sinyal-profil-1080.png"
    profile_picture().save(p, optimize=True)
    out.append(p)
    p = LOGO_DIR / "sinyal-youtube-kapak-2560x1440.png"
    youtube_banner().save(p, optimize=True)
    out.append(p)
    p = LOGO_DIR / "sinyal-simge-512.png"          # Şeffaf zeminli simge (koyu zemin için)
    draw_icon(512).save(p, optimize=True)
    out.append(p)
    p = LOGO_DIR / "sinyal-simge-acik-zemin-512.png"
    draw_icon(512, arcs=LIGHT_ARCS, dot=NIGHT).save(p, optimize=True)
    out.append(p)
    return out


# =====================================================================
#  Manga Masası
# =====================================================================
MANGA_BG = (22, 10, 16)          # Mürekkep siyahına yakın bordo
MANGA_RED = (240, 46, 58)
MANGA_PAPER = (252, 248, 240)    # Manga kâğıdı beyazı
MANGA_INK = (16, 12, 14)


def _bubble_points(cx: float, cy: float, rx: float, ry: float, tail: tuple, n: int = 160):
    """Elips konuşma balonu + sol alta inen sivri kuyruk (çokgen noktaları)."""
    import math
    pts = []
    t0, t1 = math.radians(118), math.radians(146)  # Kuyruğun balondan çıktığı aralık
    for i in range(n):
        a = i / n * 2 * math.pi
        if t0 <= a <= t1:
            if not pts or pts[-1] != tail:
                pts.append(tail)
            continue
        pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    return pts


def draw_manga_icon(size: int, bg=None, pad: float = 0.0, lines: bool = True) -> Image.Image:
    """Manga Masası simgesi: kırmızı hız çizgileri, beyaz balon, kalın siyah kontur, içinde '!?'."""
    import math
    ss = 4
    S = size * ss
    img = Image.new("RGBA", (S, S), bg + (255,) if bg else (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    inner = S * (1 - 2 * pad)
    k = inner / 120.0
    o = S * pad
    cx, cy = o + 64 * k, o + 54 * k
    if lines:  # Balonun arkasından fışkıran hız çizgileri
        for i in range(16):
            a = i / 16 * 2 * math.pi + 0.1
            r0, r1 = 40 * k, 62 * k
            w = 4.2 * k
            x0, y0 = cx + r0 * math.cos(a), cy + r0 * math.sin(a) * 0.92
            x1, y1 = cx + r1 * math.cos(a), cy + r1 * math.sin(a) * 0.92
            nx, ny = -math.sin(a) * w, math.cos(a) * w
            d.polygon([(x0 - nx, y0 - ny), (x0 + nx, y0 + ny), (x1, y1)], fill=MANGA_RED)
    tail = (o + 22 * k, o + 106 * k)
    outer = _bubble_points(cx, cy, 44 * k, 36 * k, tail)
    d.polygon(outer, fill=MANGA_INK)
    tail_in = (tail[0] + 7 * k, tail[1] - 9 * k)
    d.polygon(_bubble_points(cx, cy, 36.5 * k, 28.5 * k, tail_in), fill=MANGA_PAPER)
    f = ImageFont.truetype(str(FONT_DIR / "Anton-Regular.ttf"), int(46 * k))
    d.text((cx + 1 * k, cy + 1 * k), "!?", font=f, fill=MANGA_RED, anchor="mm",
           stroke_width=int(2.2 * k), stroke_fill=MANGA_INK)
    return img.resize((size, size), Image.LANCZOS)


def manga_profile_picture(size: int = 1080) -> Image.Image:
    img = Image.new("RGB", (size, size), MANGA_BG)
    _halftone(img, (60, 22, 34), step=36)
    icon = draw_manga_icon(int(size * 0.66))
    off = (size - icon.width) // 2
    img.paste(icon, (off + int(size * 0.01), off + int(size * 0.02)), icon)
    return img


def _halftone(img: Image.Image, color, step: int = 40, region=None) -> None:
    """Manga baskısındaki gibi nokta deseni (sağ üstte büyük, sol altta küçük noktalar)."""
    d = ImageDraw.Draw(img)
    W, H = img.size
    for y in range(0, H + step, step):
        for x in range(0, W + step, step):
            t = (x / W + (1 - y / H)) / 2
            r = step * 0.42 * t
            if r > 1:
                d.ellipse([x - r, y - r, x + r, y + r], fill=color)


def manga_youtube_banner() -> Image.Image:
    W, H = 2560, 1440
    img = Image.new("RGB", (W, H), MANGA_BG)
    _halftone(img, (52, 20, 30), step=48)
    d = ImageDraw.Draw(img)
    icon = draw_manga_icon(330)
    word = _font(170, 700)
    tag = _font(58, 500, "Montserrat-Variable.ttf")
    text = "manga masası"
    tw = d.textbbox((0, 0), text, font=word)
    w_word = tw[2] - tw[0]
    total = 330 + 40 + w_word
    x0 = (W - total) // 2
    yc = H // 2 - 20
    img.paste(icon, (x0, yc - 190), icon)
    d.text((x0 + 370, yc - 30), text, font=word, fill=MANGA_PAPER, anchor="ls")
    d.text((x0 + 376, yc + 66), "Anime ve manga gündemi, 30 saniyede", font=tag, fill=(236, 170, 176), anchor="ls")
    return img


def icon_for(theme: str, size: int) -> Image.Image:
    """Videonun köşesindeki küçük marka simgesi."""
    if theme == "manga":
        return draw_manga_icon(size)
    return draw_icon(size)


def build_manga() -> list[Path]:
    LOGO_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for name, im in (("manga-masasi-profil-1080.png", manga_profile_picture()),
                     ("manga-masasi-youtube-kapak-2560x1440.png", manga_youtube_banner()),
                     ("manga-masasi-simge-512.png", draw_manga_icon(512))):
        p = LOGO_DIR / name
        im.save(p, optimize=True)
        out.append(p)
    return out


if __name__ == "__main__":
    for path in build_all() + build_manga():
        print("yazıldı:", path)
