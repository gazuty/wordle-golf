"""One line of light commentary on a day's scores."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence

PREFIX = "💬 "


def join_names(names: Sequence[str]) -> str:
    """'A', 'A and B' or 'A, B and C'."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def generate_commentary(scores: Mapping[str, int], rng: random.Random | None = None) -> str:
    """Pick a comment that fits the day's scores (relative to par).

    The choice among fitting comments is random; pass ``rng`` to make it
    repeatable. Tied players are always named together, so nobody is singled
    out for a result they shared.
    """
    chooser = rng or random.Random()  # noqa: S311 - flavour text, not security
    best, worst = min(scores.values()), max(scores.values())
    leaders = [player for player, score in scores.items() if score == best]
    trailers = [player for player, score in scores.items() if score == worst]
    eagles = [player for player, score in scores.items() if score == -2]
    top, bottom = join_names(leaders), join_names(trailers)

    if best <= -3:
        comments = [
            f"🎯 Hole in one for {top}! Check the scorecard twice.",
            f"⭐ An ace from {top}. That does not happen often.",
        ]
    elif len(eagles) > 1:
        comments = [
            f"🦅🦅 {len(eagles)} eagles today! The course is playing soft.",
            "🔥 Eagles flying everywhere. Is this still difficult mode?",
        ]
    elif best == -2:
        comments = [
            f"🦅 {top} with the eagle! Someone's been practicing.",
            f"🎯 {top} absolutely crushed it. Two-attempt magic.",
            f"⭐ {top} making it look easy out there.",
        ]
    elif best >= 1:
        comments = [
            "📉 Nobody made par. Tough word today.",
            "🤷 Everyone struggling. Must be a tricky one.",
        ]
    elif worst >= 2:
        comments = [
            f"😬 Tough day for {bottom}. We've all been there.",
            f"🙈 A trip to the practice range beckons for {bottom}.",
            f"💀 The scenic route today for {bottom}.",
        ]
    elif best == worst:
        comments = [
            "🤝 All square today. Nothing between them.",
            "📊 Identical cards all round. Anyone's game!",
        ]
    else:
        comments = [
            f"⛳ Solid round. Low score of the day: {top}.",
            f"🎯 {top} out in front today, but it's tight.",
            "📊 Competitive round. Anyone's game!",
        ]

    return f"{PREFIX}{chooser.choice(comments)}"
