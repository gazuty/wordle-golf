"""Reading the league's Wordle results straight from a Slack channel.

Read-only, with a user token: the tool reads the channel as its owner can and
posts nothing. Each message carries its author's Slack user ID, so a result is
credited by ID and never by parsing names out of text.

The token is a secret. It is read from the macOS Keychain (or an environment
variable), sent only to slack.com in a request header, and never printed,
logged or put into an error message.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from wordle_golf import shares

HISTORY_URL = "https://slack.com/api/conversations.history"
TOKEN_VARIABLE = "WORDLE_GOLF_SLACK_TOKEN"  # noqa: S105 - the variable's name, not a token
KEYCHAIN_SERVICE = "wordle-golf-slack"

_PAGE_SIZE = 200
# 10,000 messages: far more than a league posts between two runs. Reaching it
# means something is wrong, and a partial read must never be scored.
_MAX_PAGES = 50
_TIMEOUT_SECONDS = 30
_LONGEST_RATE_LIMIT_WAIT = 60

_HINTS = {
    "invalid_auth": "The token is wrong or was revoked: install the Slack app again.",
    "token_revoked": "The token was revoked: install the Slack app again.",
    "account_inactive": "The token's account is deactivated.",
    "missing_scope": "The Slack app needs the channels:history (or groups:history) scope.",
    "channel_not_found": "Check 'channel' in league.json, and that you are in the channel.",
    "not_in_channel": "Join the channel in Slack first.",
}

Opener = Callable[..., Any]


class SlackError(RuntimeError):
    """The channel could not be read. Nothing can be concluded about who posted."""


@dataclass(frozen=True)
class Message:
    user: str
    text: str


def read_token(environ: Mapping[str, str] | None = None) -> str:
    """The Slack user token: from ``$WORDLE_GOLF_SLACK_TOKEN``, else the macOS Keychain."""
    from_environment = (os.environ if environ is None else environ).get(TOKEN_VARIABLE, "").strip()
    if from_environment:
        return from_environment
    security = shutil.which("security")
    if security is None:
        raise SlackError(
            f"No Slack token: set {TOKEN_VARIABLE} (the Keychain is only available on macOS)."
        )
    try:
        result = subprocess.run(  # noqa: S603 - fixed command
            [security, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (subprocess.CalledProcessError, OSError) as exc:
        raise SlackError(
            f"No Slack token in the Keychain under '{KEYCHAIN_SERVICE}'. Store it with: "
            f'security add-generic-password -s {KEYCHAIN_SERVICE} -a "$USER" -w'
        ) from exc
    token = result.stdout.strip()
    if not token:
        raise SlackError(f"The Keychain entry '{KEYCHAIN_SERVICE}' is empty.")
    return token


def fetch_messages(
    token: str,
    channel: str,
    oldest: datetime,
    *,
    opener: Opener = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Message]:
    """Every message a person posted in ``channel`` since ``oldest`` (local time).

    All of them or an error: scoring from part of a channel's history would
    give an X to a player whose post was on a page that was not read.
    """
    messages: list[Message] = []
    cursor = ""
    for _ in range(_MAX_PAGES):
        parameters = {
            "channel": channel,
            "oldest": f"{oldest.timestamp():.6f}",
            "limit": str(_PAGE_SIZE),
        }
        if cursor:
            parameters["cursor"] = cursor
        page = _get(token, parameters, opener, sleep)
        for raw in page.get("messages", []):
            if isinstance(raw, dict) and isinstance(raw.get("user"), str):
                messages.append(Message(raw["user"], str(raw.get("text", ""))))
        metadata = page.get("response_metadata")
        cursor = str(metadata.get("next_cursor", "")) if isinstance(metadata, dict) else ""
        if not cursor:
            if page.get("has_more"):
                raise SlackError("Slack said there are more messages but gave no way to read them.")
            return messages
    raise SlackError(
        f"The channel has more than {_MAX_PAGES * _PAGE_SIZE:,} messages since "
        f"{oldest:%Y-%m-%d}. Nothing was read; record the older days by hand first."
    )


def _get(
    token: str, parameters: Mapping[str, str], opener: Opener, sleep: Callable[[float], None]
) -> dict[str, Any]:
    """One page of the channel's history, waiting once if Slack asks for a pause."""
    request = urllib.request.Request(  # noqa: S310 - fixed https URL
        f"{HISTORY_URL}?{urllib.parse.urlencode(parameters)}",
        headers={"Authorization": f"Bearer {token}"},
    )
    for attempt in (1, 2):
        try:
            with opener(request, timeout=_TIMEOUT_SECONDS) as response:
                body = response.read()
            break
        except urllib.error.HTTPError as exc:
            if exc.code == _TOO_MANY_REQUESTS and attempt == 1:
                sleep(_rate_limit_wait(exc))
                continue
            raise SlackError(f"Slack answered with HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise SlackError(f"Slack could not be reached: {reason}.") from exc
    try:
        page = json.loads(body)
    except ValueError as exc:
        raise SlackError("Slack's answer was not valid JSON.") from exc
    if not isinstance(page, dict) or page.get("ok") is not True:
        error = str(page.get("error", "unknown error")) if isinstance(page, dict) else "bad answer"
        hint = _HINTS.get(error, "")
        raise SlackError(f"Slack refused the request ({error}). {hint}".rstrip())
    return page


_TOO_MANY_REQUESTS = 429


def _rate_limit_wait(error: urllib.error.HTTPError) -> float:
    try:
        asked = float(error.headers.get("Retry-After", "1"))
    except (TypeError, ValueError):
        asked = 1.0
    return min(max(asked, 0.0), _LONGEST_RATE_LIMIT_WAIT)


def results_from_messages(
    messages: Sequence[Message], users: Mapping[str, str]
) -> shares.ParsedText:
    """The Wordle results in ``messages``; ``users`` maps a Slack user ID to a player.

    A message from anyone else is ignored: its author is known, and is not in
    the league. A player's line that reads like a result without being the
    game's own share line is reported, never scored and never ignored.
    """
    found: dict[shares.Share, None] = {}
    unscored: list[shares.Unattributed] = []
    for message in messages:
        player = users.get(message.user)
        if player is None:
            continue
        for raw_line in message.text.splitlines():
            line = raw_line.strip()
            own: list[shares.Unattributed] = []
            shares.collect_result(line, player, found, own)
            unscored.extend(
                shares.Unattributed(f"{player} wrote: {result.line}", result.date) for result in own
            )
    return shares.ParsedText(tuple(found), tuple(unscored))
