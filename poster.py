"""Рисование постера состава BW GM средствами Pillow (браузер не нужен).  Developed by Narek."""
import io
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

W, PAD, S = 1200, 60, 2            # логическая ширина, поля, масштаб (ширина PNG = W * S)
RED, DEEP = (225, 6, 0), (143, 10, 10)
FONTS = Path(__file__).parent / "fonts"
_FILES = {"title": "Anton-Regular.ttf", "head": "LiberationSansNarrow-Bold.ttf", "body": "LiberationSans-Bold.ttf"}
_cache = {}


# ───────────────────────── утилиты ─────────────────────────
def font(kind, size):
    key = (kind, int(size))
    if key not in _cache:
        _cache[key] = ImageFont.truetype(str(FONTS / _FILES[kind]), int(size * S))
    return _cache[key]


def width(t, f, ls=0):
    return f.getlength(t) + ls * S * max(len(t) - 1, 0)


def put(d, x, y, t, kind, size, fill, anchor="l", ls=0, bold=False):
    """Текст по базовой линии. anchor: l / m / r. bold = утолщение обводкой (как у Impact)."""
    f = font(kind, size)
    w = width(t, f, ls)
    x0 = x * S - (w if anchor == "r" else w / 2 if anchor == "m" else 0)
    sw = S if bold else 0
    if ls == 0:
        d.text((x0, y * S), t, font=f, fill=fill, anchor="ls", stroke_width=sw, stroke_fill=fill)
        return
    for ch in t:
        d.text((x0, y * S), ch, font=f, fill=fill, anchor="ls", stroke_width=sw, stroke_fill=fill)
        x0 += f.getlength(ch) + ls * S


def fit(t, maxw, size, kind, ls=0):
    while size > 12 and width(t, font(kind, size), ls) > maxw * S:
        size -= 2
    return size


def rect(d, x, y, w, h, fill):
    d.rectangle([x * S, y * S, (x + w) * S - 1, (y + h) * S - 1], fill=fill)


def box(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])]


def radial(img, cx, cy, rx, ry, color, alpha):
    """Мягкое пятно: в центре alpha (0–255), к краю 0."""
    w, h = max(2, int(2 * rx * S)), max(2, int(2 * ry * S))
    # у radial_gradient на середине края значение ~180 (255 только в углах): обнуляем пятно именно там
    m = Image.radial_gradient("L").resize((w, h), Image.BILINEAR)
    m = m.point(lambda v: max(0, 255 - v * 255 // 180) * alpha // 255)
    img.paste(color, (int(cx * S - w / 2), int(cy * S - h / 2)), m)


def bez(p0, p1, p2, p3, n=18):
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0],
                    u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]))
    return out


# ───────────────────────── фон: город, вертолёт, машины ─────────────────────────
def skyline(d, base, color, hmin, hmax, seed, windows):
    r = random.Random(seed)
    x = -20.0
    while x < W:
        w, h = 36 + r.random() * 60, hmin + r.random() * (hmax - hmin)
        rect(d, x, base - h, w, h, color)
        if r.random() < .18:
            rect(d, x + w / 2 - 1.5, base - h - 26, 3, 26, color)
        if windows:
            yy = base - h + 12
            while yy < base - 14:
                xx = x + 6
                while xx < x + w - 8:
                    if r.random() < .1:
                        rect(d, xx, yy, 4, 6, (225, 6, 0, 100))
                    xx += 12
                yy += 16
        x += w + r.random() * 8


def heli(d, x, y, s):
    T = lambda px, py: (x * S + px * s * S, y * S + py * s * S)
    lw = lambda w: max(1, int(w * s * S))
    dark = (4, 4, 4, 255)
    d.ellipse(box(T(-215, -63), T(215, -49)), fill=(5, 5, 5, 72))          # размытый винт
    d.ellipse(box(T(-78, -34), T(78, 34)), fill=dark)                       # кабина
    d.polygon([T(50, -16), T(215, -26), T(218, -14), T(55, 18)], fill=dark)  # хвост
    d.polygon([T(198, -24), T(226, -58), T(238, -56), T(220, -12)], fill=dark)
    d.rectangle(box(T(-8, -50), T(8, -28)), fill=dark)
    d.line([T(-205, -54), T(205, -58)], fill=dark, width=lw(5))              # винт
    d.line([T(228, -78), T(234, -38)], fill=dark, width=lw(4))               # хвостовой винт
    for a, b in (((-72, 56), (72, 56)), ((-34, 30), (-40, 56)), ((34, 30), (40, 56))):
        d.line([T(*a), T(*b)], fill=dark, width=lw(5))                       # шасси
    d.ellipse(box(T(-70, -22), T(-18, 10)), fill=(225, 6, 0, 153))           # блик кабины


def car(img, d, x, base, s, flip):
    k = -1 if flip else 1
    T = lambda px, py: (x * S + k * px * s * S, base * S + py * s * S)
    lw = lambda w: max(1, int(w * s * S))
    cx, cy = T(145, -2)
    radial(img, cx / S, cy / S, 165 * s, 14 * s, RED, 90)                    # красная подсветка снизу
    body = [(0, -18), (10, -32)]
    body += bez((10, -32), (50, -36), (80, -40), (110, -56))
    body += bez((110, -56), (140, -74), (190, -74), (214, -56))
    body += bez((214, -56), (240, -48), (262, -42), (282, -36))
    body += [(290, -20), (280, -8), (4, -8)]
    d.polygon([T(*p) for p in body], fill=(27, 27, 27, 255), outline=(255, 255, 255, 36))
    win = [(120, -54)] + bez((120, -54), (145, -68), (185, -68), (205, -54))
    d.polygon([T(*p) for p in win], fill=(7, 7, 7, 255))
    for wx in (62, 230):
        d.ellipse(box(T(wx - 19, -29), T(wx + 19, 9)), fill=(4, 4, 4, 255))
        d.ellipse(box(T(wx - 10, -20), T(wx + 10, 0)), outline=RED + (255,), width=lw(3))
    for grow, a in ((6, 25), (3, 50)):                                       # свечение стоп-сигнала
        d.rectangle(box(T(280 - grow, -30 - grow), T(290 + grow, -24 + grow)), fill=RED + (a,))
    d.rectangle(box(T(280, -30), T(290, -24)), fill=(255, 42, 26, 255))
    d.rectangle(box(T(0, -26), T(8, -22)), fill=(255, 255, 255, 190))


def background(img, d, H, credit):
    radial(img, 920, 150, 620, 620, RED, 97)                                 # красное зарево
    for i in range(-H, W, 26):                                               # диагональные полосы
        d.line([(i * S, H * S), ((i + H) * S, 0)], fill=(255, 255, 255, 6), width=S)
    skyline(d, H - 50, (21, 21, 21, 255), 70, 210, 7, False)
    skyline(d, H - 50, (12, 12, 12, 255), 40, 130, 21, True)

    bx0, by0, bx1, by1 = 380, 178, 905, 620                                  # луч прожектора
    bw, bh = (bx1 - bx0) * S, (by1 - by0) * S
    tri = Image.new("L", (bw, bh), 0)
    ImageDraw.Draw(tri).polygon([((905 - bx0) * S, 0), (0, (590 - by0) * S), ((700 - bx0) * S, (620 - by0) * S)], fill=255)
    fade = ImageOps.invert(Image.linear_gradient("L").resize((bw, bh)))
    img.paste((255, 255, 255), (bx0 * S, by0 * S), ImageChops.multiply(tri, fade).point(lambda v: v * 40 // 255))

    heli(d, 930, 150, .95)
    rect(d, 0, H - 50, W, 50, (4, 4, 4, 255))                                # дорога
    rect(d, 0, H - 50, W, 3, RED + (255,))
    car(img, d, 60, H - 40, .85, False)
    car(img, d, 640, H - 40, .75, True)
    car(img, d, 1140, H - 40, .95, True)
    put(d, W / 2, H - 10, "BW GM  •  GRAND MOBILE  •  " + credit.upper(), "body", 14, (112, 112, 112), "m", 5)

    vig = Image.radial_gradient("L").resize((W * S, H * S), Image.BILINEAR)  # виньетка
    img.paste((0, 0, 0), (0, 0), vig.point(lambda v: max(0, v - 100) * 150 // 155))
    rect(d, 0, 0, W, 8, RED + (255,))


# ───────────────────────── блоки постера ─────────────────────────
def title(img, d):
    put(d, PAD, 58, "GRAND MOBILE  •  КАПТ", "body", 20, RED, "l", 6)
    size, y = 150, 200
    f = font("title", size)
    gap = f.getlength("BW ") / S
    layer = Image.new("RGBA", (W * S, 300 * S), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    put(ld, PAD, y, "BW", "title", size, (255, 255, 255, 255))
    glow = Image.new("RGBA", (W * S, 300 * S), (0, 0, 0, 0))
    put(ImageDraw.Draw(glow), PAD + gap, y, "GM", "title", size, RED + (255,))
    put(ld, PAD + gap, y, "GM", "title", size, RED + (255,))
    shear = (1, .16, -32 * S, 0, 1, 0)                                       # наклон как у постера
    layer = layer.transform(layer.size, Image.AFFINE, shear, Image.BICUBIC)
    glow = glow.transform(glow.size, Image.AFFINE, shear, Image.BICUBIC).filter(ImageFilter.GaussianBlur(14 * S))
    img.paste((225, 6, 0), (0, 0), glow.getchannel("A").point(lambda v: v * 180 // 255))
    img.paste(layer, (0, 0), layer)
    put(d, PAD, 240, "СОСТАВ НА КАПТ", "body", 28, (220, 220, 220), "l", 8)
    rect(d, PAD, 252, 150, 5, RED + (255,))


def chips(d, data, y):
    filled = len(data["all"]) if data["map"].upper() == "СВАЛКА" else len(data["drg"]) + len(data["les"])
    items = [("СЕРВЕР", data["server"], True, False), ("ВРЕМЯ", data["time"], True, False),
             ("КАРТА", data["map"], True, False), ("СЖ", "ДА" if data["sj"] else "НЕТ", data["sj"], False),
             ("ХИЛЛ", "ДА" if data["hill"] else "НЕТ", data["hill"], False),
             ("СОСТАВ", f"{filled}/{data['count']}", True, True)]
    gap, h = 12, 96
    w = (W - PAD * 2 - gap * 5) / 6
    for i, (label, val, on, accent) in enumerate(items):
        x = PAD + i * (w + gap)
        rect(d, x, y, w, h, RED + (255,) if accent else (20, 20, 20, 235))
        rect(d, x, y, 6, h, (10, 10, 10, 255) if accent else RED + (255,))
        put(d, x + 22, y + 30, label, "body", 14, (255, 255, 255, 217) if accent else (138, 138, 138), "l", 3)
        val = str(val)
        put(d, x + 22, y + 78, val, "head", fit(val, w - 34, 50, "head"), (255, 255, 255) if on else (102, 102, 102), bold=True)


def banner(img, d, name, y):
    h, bx, bw = 96, PAD, W - PAD * 2
    pw, ph = bw * S, h * S
    grad = Image.linear_gradient("L").transpose(Image.ROTATE_90).resize((pw, ph))   # слева красный → справа тёмный
    plate = Image.new("RGB", (pw, ph), RED)
    plate.paste(DEEP, (0, 0), grad)
    shape = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(shape).polygon([(26 * S, 0), (pw, 0), (pw - 26 * S, ph), (0, ph)], fill=255)
    img.paste(plate, (bx * S, y * S), shape)
    kind = "title" if name.isascii() else "head"
    put(d, W / 2, y + 72, name, kind, fit(name, bw - 160, 78, kind, 6), (255, 255, 255), "m", 6, bold=kind == "head")


def column(d, x, y, w, name, names, light):
    hh, rh, pitch = 64, 62, 68
    fill = (236, 236, 236, 255) if light else RED + (255,)
    ink = (10, 10, 10) if light else (255, 255, 255)
    rect(d, x, y, w, hh, fill)
    put(d, x + 24, y + 50, name, "head", 50, ink, "l", 5, bold=True)
    put(d, x + w - 24, y + 40, f"{len(names)} чел.", "body", 20, (51, 51, 51) if light else (255, 255, 255, 224), "r", 2)
    for i, n in enumerate(names):
        ry = y + hh + 8 + i * pitch
        rect(d, x, ry, w, rh, (14, 14, 14, 230))
        rect(d, x, ry, 62, rh, fill)
        put(d, x + 31, ry + 45, str(i + 1), "head", 38, ink, "m", bold=True)
        put(d, x + 86, ry + 40, n, "body", fit(n, w - 62 - 44, 30, "body"), (255, 255, 255))
        rect(d, x + 62, ry + rh - 2, w - 62, 2, (255, 255, 255, 18))


def reserve_bar(d, names, y):
    w = W - PAD * 2
    rect(d, PAD, y, w, 62, (14, 14, 14, 230))
    rect(d, PAD, y, 150, 62, RED + (255,))
    put(d, PAD + 75, y + 43, "ЗАПАС", "head", 34, (255, 255, 255), "m", 3, bold=True)
    t = "   •   ".join(names)
    put(d, PAD + 174, y + 41, t, "body", fit(t, w - 150 - 40, 28, "body"), (255, 255, 255))


# ───────────────────────── сборка ─────────────────────────
def norm(raw):
    clean = lambda lst: [str(x).strip() for x in (lst or []) if str(x).strip()]
    return {"server": str(raw.get("server", "—")), "time": str(raw.get("time", "—")),
            "map": str(raw.get("map", "—")).upper(), "sj": bool(raw.get("sj")), "hill": bool(raw.get("hill")),
            "squad": str(raw.get("squad", "—")), "count": int(raw.get("count") or 6),
            "drg": clean(raw.get("drg")), "les": clean(raw.get("les")), "all": clean(raw.get("all")),
            "reserve": clean(raw.get("reserve")),
            "credit": str(raw.get("credit", "Developed by Narek"))}


def render_poster(raw):
    """Принимает словарь с данными капта, возвращает байты PNG."""
    data = norm(raw)
    svalka = data["map"].upper() == "СВАЛКА"
    rows = len(data["all"]) if svalka else max(len(data["drg"]), len(data["les"]))
    cols_y = 540
    res_h = 76 if data["reserve"] else 0
    H = round(cols_y + 72 + rows * 68 + res_h + 260)
    img = Image.new("RGB", (W * S, H * S), (8, 8, 8))
    d = ImageDraw.Draw(img, "RGBA")
    background(img, d, H, data["credit"])
    title(img, d)
    chips(d, data, 282)
    banner(img, d, data["squad"], 406)
    if svalka:
        column(d, PAD, cols_y, W - PAD * 2, "СОСТАВ", data["all"], False)
    else:
        cw = (W - PAD * 2 - 30) / 2
        column(d, PAD, cols_y, cw, "ДРГ", data["drg"], False)
        column(d, PAD + cw + 30, cols_y, cw, "ЛЕС", data["les"], True)
    if data["reserve"]:
        reserve_bar(d, data["reserve"], cols_y + 72 + rows * 68 + 6)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


if __name__ == "__main__":      # быстрая проверка: python poster.py -> test.png
    Path("test.png").write_bytes(render_poster(dict(
        server=20, time="19:00", map="ЛСП", sj=True, hill=True, squad="Napakoe", count=6,
        drg=["Вася", "Петя", "Коля"], les=["Игрок 4", "Игрок 5", "Игрок 6"])))
    print("test.png готов")
