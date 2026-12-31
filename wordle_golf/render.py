"""Scorecard output: the daily text card, the daily PNG and round-summary PNGs."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from wordle_golf.scoring import (
    HOLES_PER_ROUND,
    attempts_label,
    format_relative_score,
    score_name,
    standings,
)
from wordle_golf.store import Hole, atomic_target

RECENT_HOLES_TO_SHOW = 4

Font = ImageFont.FreeTypeFont | ImageFont.ImageFont

_SANS_REGULAR = (
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)
_SANS_BOLD = (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)

# Daily card palette.
_FELT = "#0B281A"
_FELT_LIGHT = "#17472F"
_PANEL = "#103B25"
_GOLD = "#D6B25E"
_CREAM = "#F7E7B4"
_PAPER = "#F4EBD5"
_WHITE = "#FFFFFF"

# Zero-width joiner and the emoji variation selector: invisible glue that is
# meaningless once the emoji around it are gone.
_EMOJI_GLUE = {"\u200d", "\ufe0f"}

# Text that shrinks to fit never goes below a size that is still readable.
_MIN_HEADER_SIZE = 12

# Player names in the Recent Holes panel: font size and the room before the score.
_RECENT_NAME_SIZE = 18
_RECENT_NAME_WIDTH = 110
# Ten wide letters need a smaller floor than headers do, and more so in the
# wider fallback font used where the system fonts are missing.
_RECENT_NAME_MINIMUM = 7


def find_font(candidates: Sequence[str], size: int) -> Font:
    """Load the first available font, falling back to Pillow's built-in one."""
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def fitted_font(
    text: str,
    candidates: Sequence[str],
    size: int,
    max_width: int,
    minimum: int = _MIN_HEADER_SIZE,
) -> Font:
    """The largest font up to ``size`` at which ``text`` fits in ``max_width`` pixels.

    Headers contain the league's own competition and player names, so their
    length is not known in advance; Pillow would clip an overlong line silently.
    """
    font = find_font(candidates, size)
    while size > minimum and font.getlength(text) > max_width:
        size -= 1
        font = find_font(candidates, size)
    return font


def image_text(text: str) -> str:
    """Drop emoji and other symbols that the image fonts draw as empty boxes.

    The text card keeps its emoji; only PNG output goes through this.
    """
    kept = (
        char
        for char in text
        if char not in _EMOJI_GLUE and unicodedata.category(char) not in {"So", "Cs", "Co", "Cn"}
    )
    return " ".join("".join(kept).split())


def score_to_color(score: int) -> str:
    """Colour for a score relative to par, from green (under) to red (over)."""
    if score <= -2:
        return "#0E9F6E"
    if score == -1:
        return "#2A7E4F"
    if score == 0:
        return "#D5C8A7"
    if score == 1:
        return "#D98841"
    return "#C0392B"


def _save_png(image: Image.Image, path: Path) -> Path:
    """Write the image in one step, so a failed save keeps any existing file."""
    with atomic_target(path) as temp_path:
        image.save(temp_path, format="PNG")
    return path


# --------------------------------------------------------------------------
# Daily text card
# --------------------------------------------------------------------------


def leaders_first(hole: Hole) -> list[str]:
    """The players as a leaderboard lists them: lowest running total at the top.

    Players level on total are in name order, as in the standings.
    """
    return [player for _, player, _ in standings(hole.totals)]


def daily_text_card(hole: Hole, tournament: str) -> str:
    """The plain-text scorecard for one hole, the tournament's leader first."""
    lines = [
        f"🏌️ {tournament.upper()} - Hole {hole.number}/{HOLES_PER_ROUND}",
        f"📅 {hole.date}",
        "",
        f"{'Player':<10} | Attempts | Score           | Total",
        "-" * 49,
    ]
    for player in leaders_first(hole):
        attempts = hole.attempts[player]
        score_text = f"{format_relative_score(hole.scores[player], '0')} ({score_name(attempts)})"
        lines.append(
            f"{player:<10} | {attempts_label(attempts):^8} | {score_text:<15} | "
            f"{format_relative_score(hole.totals[player]):>3}"
        )
    lines.extend(["", hole.commentary])
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# Daily PNG
# --------------------------------------------------------------------------

_DAILY_SIZE = (1600, 900)


def _draw_green_icon(draw: ImageDraw.ImageDraw, origin: tuple[int, int]) -> None:
    """A small putting green with a flag, for the image header."""
    x, y = origin
    draw.ellipse((x, y + 40, x + 160, y + 120), fill="#3FAE49", outline="#146C2E", width=4)
    draw.ellipse((x + 45, y + 58, x + 115, y + 93), fill="#8ADE78", outline="#2F8C3E", width=2)
    draw.line((x + 92, y + 6, x + 92, y + 78), fill="#FFF4CC", width=5)
    draw.polygon([(x + 92, y + 8), (x + 145, y + 28), (x + 92, y + 48)], fill="#F44336")


def _draw_daily_table(draw: ImageDraw.ImageDraw, hole: Hole, header: Font, body: Font) -> None:
    """The main block: one row per player for today's hole, the leader at the top."""
    left, top, row_height = 90, 220, 90
    columns = (left, 440, 700, 1050, 1320)

    draw.rounded_rectangle((70, 190, 1530, 610), radius=24, fill=_PANEL, outline=_GOLD, width=3)
    for x, title in zip(columns, ("Player", "Attempts", "Today", "Golf", "Total"), strict=True):
        draw.text((x, top), title, font=header, fill=_CREAM)
    draw.line((left, top + 42, 1490, top + 42), fill=_GOLD, width=2)

    for row, player in enumerate(leaders_first(hole)):
        y = top + 70 + row * row_height
        attempts, score = hole.attempts[player], hole.scores[player]
        color = score_to_color(score)
        cells = (
            (player, _WHITE),
            (attempts_label(attempts), _WHITE),
            (score_name(attempts), color),
            (format_relative_score(score, "0"), color),
            (format_relative_score(hole.totals[player]), _WHITE),
        )
        for x, (text, fill) in zip(columns, cells, strict=True):
            draw.text((x, y), text, font=body, fill=fill)
        if row < len(hole.attempts) - 1:
            draw.line((left, y + 52, 1490, y + 52), fill="#27563D", width=1)


def _draw_recent_holes(
    draw: ImageDraw.ImageDraw, recent: Sequence[Hole], header: Font, small: Font
) -> None:
    """A compact panel with the latest holes of the round, oldest first.

    Every column lists the players in the order of the main table (the
    standings after the latest hole), so a player stays on one line across it.
    """
    draw.rounded_rectangle((70, 650, 1530, 840), radius=24, fill=_PAPER, outline=_GOLD, width=3)
    draw.text((95, 675), "Recent Holes", font=header, fill=_PANEL)

    # The score starts 120 px after the name; a wide name is drawn smaller
    # rather than running underneath it.
    name_fonts = {
        player: fitted_font(
            player, _SANS_REGULAR, _RECENT_NAME_SIZE, _RECENT_NAME_WIDTH, _RECENT_NAME_MINIMUM
        )
        for latest in recent[-1:]
        for player in latest.attempts
    }
    for index, hole in enumerate(recent[-RECENT_HOLES_TO_SHOW:]):
        x = 340 + index * 270
        draw.text((x, 680), f"H{hole.number}  {hole.date}", font=small, fill="#6B5A32")
        for row, player in enumerate(leaders_first(recent[-1])):
            y = 720 + row * 28
            score = hole.scores[player]
            summary = (
                f"{attempts_label(hole.attempts[player])} / {format_relative_score(score, '0')}"
            )
            draw.text((x, y), player, font=name_fonts[player], fill=_PANEL)
            draw.text((x + 120, y), summary, font=small, fill=score_to_color(score))


def render_daily_png(hole: Hole, recent: Sequence[Hole], path: Path, tournament: str) -> Path:
    """Render the shareable PNG for one hole.

    ``recent`` is the round so far up to and including ``hole``; only the last
    few holes are drawn.
    """
    width, height = _DAILY_SIZE
    title = fitted_font(tournament, _SANS_BOLD, 52, width - 300 - 60)
    subtitle = find_font(_SANS_REGULAR, 26)
    header = find_font(_SANS_BOLD, 24)
    body = find_font(_SANS_REGULAR, 24)
    small = find_font(_SANS_REGULAR, 18)

    image = Image.new("RGB", _DAILY_SIZE, _FELT)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((25, 25, width - 25, height - 25), radius=36, outline=_GOLD, width=4)
    draw.ellipse((-220, -260, 520, 280), fill=_FELT_LIGHT)
    draw.ellipse((1120, 640, 1820, 1160), fill=_FELT_LIGHT)
    draw.rectangle((0, 150, width, 190), fill="#0F3321")

    _draw_green_icon(draw, (110, 40))
    draw.text((300, 55), tournament, font=title, fill=_CREAM)
    draw.text(
        (304, 120),
        f"Hole {hole.number}/{HOLES_PER_ROUND}  |  {hole.date}  |  Leaderboard to Par",
        font=subtitle,
        fill="#E9DFC5",
    )
    draw.text((90, 156), image_text(hole.commentary), font=body, fill=_CREAM)

    _draw_daily_table(draw, hole, header, body)
    _draw_recent_holes(draw, recent, header, small)

    return _save_png(image, path)


# --------------------------------------------------------------------------
# Round summary PNGs
# --------------------------------------------------------------------------

_SUMMARY_BG = "#0a3d0a"
_SUMMARY_BAND = "#1a5d1a"
_MEDALS = ("#ffd700", "#c0c0c0", "#cd7f32")
_SUMMARY_SCORE_COLORS = {
    -3: "#ff00ff",
    -2: "#00ffff",
    -1: "#00ff00",
    0: "#ffff00",
    1: "#ff6600",
}
_SUMMARY_WORSE = "#ff0000"


def player_card_path(directory: Path, player: str, round_start: str) -> Path:
    return directory / f"player_{player.lower()}_{round_start}.png"


def leaderboard_path(directory: Path, round_start: str) -> Path:
    return directory / f"leaderboard_{round_start}.png"


def _round_label(holes: Sequence[Hole]) -> str:
    """Say honestly whether the round is finished."""
    if holes[-1].completes_round:
        return "Final"
    return f"After {len(holes)} of {HOLES_PER_ROUND} holes"


def render_player_card(player: str, holes: Sequence[Hole], path: Path, tournament: str) -> Path:
    """Render one player's hole-by-hole card for a round (``holes`` not empty)."""
    width = 1400
    row_height = 40
    height = 200 + row_height * len(holes) + 120
    heading = f"{player}'s Scorecard - {tournament}"
    title = fitted_font(heading, _SANS_BOLD, 48, width - 100)
    header = find_font(_SANS_BOLD, 32)
    body = find_font(_SANS_REGULAR, 24)
    small = find_font(_SANS_REGULAR, 18)
    gold = _MEDALS[0]

    image = Image.new("RGB", (width, height), _SUMMARY_BG)
    draw = ImageDraw.Draw(image)
    draw.text((50, 30), heading, fill=gold, font=title)
    draw.text((50, 95), f"{holes[0].date} to {holes[-1].date}", fill=_WHITE, font=small)

    columns = (60, 180, 420, 620, 820)
    draw.rectangle((40, 140, width - 40, 190), fill=_SUMMARY_BAND)
    for x, heading in zip(columns, ("Hole", "Date", "Attempts", "Score", "Total"), strict=True):
        draw.text((x, 148), heading, fill=_WHITE, font=header)

    y = 200
    for hole in holes:
        score = hole.scores[player]
        color = _SUMMARY_SCORE_COLORS.get(score, _SUMMARY_WORSE)
        cells = (
            (str(hole.number), _WHITE),
            (hole.date, _WHITE),
            (attempts_label(hole.attempts[player]), color),
            (format_relative_score(score), color),
            (format_relative_score(hole.totals[player]), _WHITE),
        )
        for x, (text, fill) in zip(columns, cells, strict=True):
            draw.text((x, y), text, fill=fill, font=body)
        y += row_height

    y += 20
    draw.rectangle((40, y, width - 40, y + 60), fill=_SUMMARY_BAND)
    draw.text((60, y + 12), f"{_round_label(holes)}:", fill=gold, font=header)
    draw.text(
        (620, y + 12), format_relative_score(holes[-1].totals[player]), fill=gold, font=header
    )

    return _save_png(image, path)


def render_leaderboard(holes: Sequence[Hole], path: Path, tournament: str) -> Path:
    """Render the standings after the last hole in ``holes`` (not empty)."""
    subtitle = f"{tournament} - {_round_label(holes)}"
    title = find_font(_SANS_BOLD, 48)
    header = fitted_font(subtitle, _SANS_REGULAR, 32, 800 - 100)
    body = find_font(_SANS_BOLD, 32)

    image = Image.new("RGB", (800, 600), _SUMMARY_BG)
    draw = ImageDraw.Draw(image)
    draw.text((50, 30), "LEADERBOARD", fill=_MEDALS[0], font=title)
    draw.text((50, 95), subtitle, fill=_WHITE, font=header)

    y = 190
    for position, player, total in standings(holes[-1].totals):
        color = _MEDALS[position - 1] if position <= len(_MEDALS) else _WHITE
        draw.text((60, y), f"{position}.", fill=color, font=body)
        draw.text((140, y), player, fill=color, font=body)
        draw.text((500, y), format_relative_score(total), fill=color, font=body)
        y += 70

    return _save_png(image, path)
