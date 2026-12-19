"""Генерация математической капчи с картинкой (Pillow)."""
from __future__ import annotations

import asyncio
import io
import random
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 380, 150

FONT_CANDIDATES = [
    "DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "arialbd.ttf",
]

DIGIT_COLORS = [
    (214, 40, 40),
    (0, 119, 182),
    (46, 125, 50),
    (123, 31, 162),
    (230, 126, 0),
    (0, 150, 136),
    (194, 24, 91),
    (40, 53, 147),
]


@dataclass
class Captcha:
    question: str  # «2 + 97 = ?»
    answer: int
    options: list[int]
    image: bytes  # PNG


def _load_font(size: int) -> ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)  # Pillow >= 10.1
    except TypeError:
        return ImageFont.load_default()


def _rand_color(lo: int = 60, hi: int = 220) -> tuple[int, int, int]:
    return (random.randint(lo, hi), random.randint(lo, hi), random.randint(lo, hi))


def _noise_lines(draw: ImageDraw.ImageDraw, count: int, width_range: tuple[int, int]) -> None:
    for _ in range(count):
        x1, y1 = random.randint(0, WIDTH), random.randint(0, HEIGHT)
        x2, y2 = random.randint(0, WIDTH), random.randint(0, HEIGHT)
        draw.line([(x1, y1), (x2, y2)], fill=_rand_color(), width=random.randint(*width_range))


def _render_image(text: str) -> bytes:
    bg = (random.randint(225, 250), random.randint(225, 250), random.randint(225, 250))
    img = Image.new("RGB", (WIDTH, HEIGHT), bg)
    draw = ImageDraw.Draw(img)

    # Шум под текстом
    _noise_lines(draw, 14, (1, 3))
    for _ in range(350):
        draw.point((random.randint(0, WIDTH - 1), random.randint(0, HEIGHT - 1)), fill=_rand_color(100, 230))
    for _ in range(10):
        x, y, r = random.randint(0, WIDTH), random.randint(0, HEIGHT), random.randint(3, 9)
        draw.ellipse([x - r, y - r, x + r, y + r], outline=_rand_color(120, 230), width=1)

    # Символы по одному: свой цвет, размер и наклон
    glyphs: list[tuple[Image.Image, int]] = []
    for ch in text:
        if ch == " ":
            glyphs.append((None, 16))  # type: ignore[arg-type]
            continue
        size = random.randint(58, 70)
        font = _load_font(size)
        tile = size + 30
        layer = Image.new("RGBA", (tile, tile), (0, 0, 0, 0))
        color = random.choice(DIGIT_COLORS) if ch.isdigit() else (70, 70, 70)
        ImageDraw.Draw(layer).text((tile // 5, tile // 8), ch, font=font, fill=color)
        layer = layer.rotate(random.uniform(-22, 22), resample=Image.BICUBIC)
        glyphs.append((layer, int(tile * 0.58)))

    total = sum(adv for _, adv in glyphs)
    x = max(10, (WIDTH - total) // 2 - 12)
    for layer, adv in glyphs:
        if layer is not None:
            y = (HEIGHT - layer.height) // 2 + random.randint(-8, 8)
            img.paste(layer, (x, y), layer)
        x += adv

    # Шум поверх текста
    over = ImageDraw.Draw(img)
    _noise_lines(over, 6, (1, 2))
    for _ in range(120):
        over.point((random.randint(0, WIDTH - 1), random.randint(0, HEIGHT - 1)), fill=_rand_color(0, 180))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_options(answer: int) -> list[int]:
    options = {answer}
    while len(options) < 4:
        candidate = answer + random.choice((-1, 1)) * random.randint(1, 12)
        if candidate >= 0:
            options.add(candidate)
    result = list(options)
    random.shuffle(result)
    return result


def _generate_sync() -> Captcha:
    a, b = random.randint(10, 99), random.randint(10, 99)
    if random.random() < 0.5:
        op, answer = "+", a + b
    else:
        a, b = max(a, b), min(a, b)  # результат всегда неотрицательный
        op, answer = "-", a - b
    expr = f"{a} {op} {b}"
    return Captcha(
        question=f"{expr} = ?",
        answer=answer,
        options=_make_options(answer),
        image=_render_image(expr),
    )


async def generate_captcha() -> Captcha:
    """Генерация в отдельном потоке, чтобы не блокировать event loop."""
    return await asyncio.to_thread(_generate_sync)
