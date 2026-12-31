"""Reading the league's Wordle results straight from a Slack channel.

With a user token: the tool reads the channel as its owner can. Each message
carries its author's Slack user ID, so a result is credited by ID and never
by parsing names out of text. It posts only when the league asks for it or
``--post`` is used, and then only a day's scorecard image, under the token
owner's name.

The token is a secret. It is read from the macOS Keychain (or an environment
variable), sent only to slack.com in a request header, and never printed,
logged or put into an error message.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from wordle_golf import shares

HISTORY_URL = "https://slack.com/api/conversations.history"
UPLOAD_URL_URL = "https://slack.com/api/files.getUploadURLExternal"
COMPLETE_UPLOAD_URL = "https://slack.com/api/files.completeUploadExternal"
TOKEN_VARIABLE = "WORDLE_GOLF_SLACK_TOKEN"  # noqa: S105 - the variable's name, not a token
KEYCHAIN_SERVICE = "wordle-golf-slack"

_PAGE_SIZE = 200
# 10,000 messages: far more than a league posts between two runs. Reaching it
# means something is wrong, and a partial read must never be scored.
_MAX_PAGES = 50
_TIMEOUT_SECONDS = 30
_LONGEST_RATE_LIMIT_WAIT = 60

# What a Slack token looks like. Anything else (two tokens pasted together, a
# stray newline) is refused here, because further on a malformed header value
# is quoted in full in the standard library's error.
_TOKEN_SHAPE = re.compile(r"xox[a-z]-[A-Za-z0-9-]+")
_KEYCHAIN_NOT_FOUND = 44
_KEYCHAIN_TIMEOUT_SECONDS = 30

_HINTS = {
    "invalid_auth": "The token is wrong or was revoked: install the Slack app again.",
    "token_revoked": "The token was revoked: install the Slack app again.",
    "account_inactive": "The token's account is deactivated.",
    "missing_scope": "The Slack app lacks a permission: {scope}.",
    "channel_not_found": "Check 'channel' in league.json, and that you are in the channel.",
    "not_in_channel": "Join the channel in Slack first.",
}

# Errors that report a failure inside Slack, not a decision to refuse.
_SERVER_FAILURES = frozenset(
    {"internal_error", "fatal_error", "service_unavailable", "request_timeout"}
)

# Refusals of the request that makes a post visible which are known to mean
# that nothing was posted. Any other answer, a code this tool has not met
# included, leaves it unknown: a wrong "nothing was posted" invites a second copy.
_NOTHING_POSTED = frozenset(
    {
        "invalid_auth",
        "not_authed",
        "token_revoked",
        "token_expired",
        "account_inactive",
        "missing_scope",
        "no_permission",
        "channel_not_found",
        "not_in_channel",
        "is_archived",
        "ratelimited",
    }
)

Opener = Callable[..., Any]


class SlackError(RuntimeError):
    """Slack could not be read from or posted to.

    After a failed read nothing can be concluded about who posted.
    """


class PostUncertain(SlackError):
    """The request that makes a post visible got no clear answer: it may have been posted."""


class SlackRefusal(SlackError):
    """Slack answered, and the answer was no. ``code`` is Slack's name for the reason."""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Message:
    user: str
    text: str
    posted: datetime  # local time
    # An image, file or forwarded message came with it: content this tool cannot read.
    has_media: bool = False
    # The days whose scorecards, as this tool posts them, are in the message.
    scorecards: tuple[str, ...] = ()


_READ_SCOPE = "channels:history (or groups:history for a private channel)"
_POST_SCOPE = "files:write (add it to the app, then install the app again)"

# The file name of a scorecard this tool posted. A message made only of such
# files is the tool's own post, not something a player posted in place of a
# result.
_OWN_FILE = re.compile(r"wordle-golf-scorecard-(\d{4}-\d{2}-\d{2})\.png")


def scorecard_file_name(day: str) -> str:
    return f"wordle-golf-scorecard-{day}.png"


def read_token(environ: Mapping[str, str] | None = None) -> str:
    """The Slack user token: from ``$WORDLE_GOLF_SLACK_TOKEN``, else the macOS Keychain."""
    from_environment = (os.environ if environ is None else environ).get(TOKEN_VARIABLE, "").strip()
    if from_environment:
        return _checked(from_environment, f"${TOKEN_VARIABLE}")
    security = shutil.which("security")
    if security is None:
        raise SlackError(
            f"No Slack token: set {TOKEN_VARIABLE} (the Keychain is only available on macOS)."
        )
    try:
        result = subprocess.run(  # noqa: S603 - fixed command
            [security, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            check=False,
            capture_output=True,
            text=True,
            # A locked Keychain can put up a dialog nobody is there to answer.
            timeout=_KEYCHAIN_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        # Not chained: the exception carries whatever the command had printed.
        raise SlackError(
            "The Keychain did not answer (it may be locked and waiting for a password)."
        ) from None
    except OSError as exc:
        raise SlackError(f"The Keychain could not be read: {exc}.") from exc
    if result.returncode == _KEYCHAIN_NOT_FOUND:
        raise SlackError(
            f"No Slack token in the Keychain under '{KEYCHAIN_SERVICE}'. Store it with: "
            f'security add-generic-password -s {KEYCHAIN_SERVICE} -a "$USER" -w'
        )
    if result.returncode != 0:
        raise SlackError(
            f"The Keychain could not be read (security exit {result.returncode}); it may be locked."
        )
    token = result.stdout.strip()
    if not token:
        raise SlackError(f"The Keychain entry '{KEYCHAIN_SERVICE}' is empty.")
    return _checked(token, f"the Keychain entry '{KEYCHAIN_SERVICE}'")


def _checked(token: str, origin: str) -> str:
    """``token`` if it has a Slack token's shape; the error never shows the value."""
    if not _TOKEN_SHAPE.fullmatch(token):
        raise SlackError(
            f"What {origin} holds is not a Slack token (one line starting xoxp-). Store it again."
        )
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
        url = f"{HISTORY_URL}?{urllib.parse.urlencode(parameters)}"
        page = _call(token, url, None, opener, sleep, scope=_READ_SCOPE)
        if page.get("is_limited"):
            # A free workspace hides older messages: what came back is not everything.
            raise SlackError(
                f"Slack is hiding part of the channel's history since {oldest:%Y-%m-%d} "
                "(the workspace's plan limit). Nothing was read: enter the older days by "
                "hand, or move 'start_date' in league.json forward."
            )
        raw_messages = page.get("messages")
        if not isinstance(raw_messages, list):
            raise SlackError("Slack's answer had no list of messages.")
        messages.extend(message for raw in raw_messages if (message := _message(raw)) is not None)
        metadata = page.get("response_metadata")
        cursor = str(metadata.get("next_cursor") or "") if isinstance(metadata, dict) else ""
        if not cursor:
            if page.get("has_more"):
                raise SlackError("Slack said there are more messages but gave no way to read them.")
            return messages
    raise SlackError(
        f"The channel has more than {_MAX_PAGES * _PAGE_SIZE:,} messages since "
        f"{oldest:%Y-%m-%d}. Nothing was read; record the older days by hand first."
    )


def _message(raw: object) -> Message | None:
    """A person's message from Slack's JSON; None for one with no author (a bot, a notice)."""
    if not isinstance(raw, dict):
        raise SlackError("Slack sent something that is not a message.")
    if not isinstance(raw.get("user"), str):
        return None
    try:
        posted = datetime.fromtimestamp(float(raw["ts"]))
    except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
        raise SlackError("Slack sent a message without a readable time.") from exc
    # A scorecard this tool posted is not a player's unreadable result. Only
    # the file is discounted: whatever the message says is still read.
    days = [_own_scorecard_day(file) for file in raw.get("files") or []]
    has_media = any(day is None for day in days) or any(
        not _is_link_preview(attachment) for attachment in raw.get("attachments") or []
    )
    scorecards = tuple(day for day in days if day is not None)
    return Message(raw["user"], str(raw.get("text") or ""), posted, has_media, scorecards)


def _own_scorecard_day(file: object) -> str | None:
    """The day of a scorecard this tool posted, from its file name; None for any other file."""
    named = _OWN_FILE.fullmatch(str(file.get("name") or "")) if isinstance(file, dict) else None
    return named.group(1) if named else None


def _is_link_preview(attachment: object) -> bool:
    """Whether an attachment is only Slack's preview of a link in the message's own text.

    A forwarded message is also an attachment, and its content is not in the
    text, so it is not treated as a preview.
    """
    if not isinstance(attachment, dict):
        return False
    forwarded = attachment.get("is_share") or attachment.get("is_msg_unfurl")
    return not forwarded and bool(attachment.get("from_url") or attachment.get("original_url"))


def post_scorecard(
    token: str,
    channel: str,
    image: Path,
    day: str,
    comment: str,
    *,
    opener: Opener = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Post a day's scorecard image in ``channel`` as the token's owner.

    Slack takes a file in three requests: ask where to send it, send the
    bytes, then say where it is to appear. Until the third succeeds nothing
    is visible in the channel, so a failure before it, or its refusal, is
    reported as nothing posted. Only a third request that got no clear answer
    leaves it unknown, and that alone raises ``PostUncertain``.
    """
    try:
        content = image.read_bytes()
    except OSError as exc:
        raise SlackError(
            f"The scorecard {image.name} could not be read: {exc}. Nothing was posted."
        ) from exc
    try:
        file_id = _upload(token, scorecard_file_name(day), content, opener, sleep)
    except SlackError as exc:
        raise SlackError(f"{exc} Nothing was posted.") from exc
    completion = {
        "files": json.dumps([{"id": file_id, "title": comment}]),
        "channel_id": channel,
        "initial_comment": comment,
    }
    try:
        _call(token, COMPLETE_UPLOAD_URL, completion, opener, sleep, scope=_POST_SCOPE)
    except SlackError as exc:
        if isinstance(exc, SlackRefusal) and exc.code in _NOTHING_POSTED:
            raise SlackRefusal(f"{exc} Nothing was posted.", exc.code) from exc
        raise PostUncertain(
            f"{exc} The scorecard for {day} may or may not have been posted. Slack can "
            "take a few minutes to show a post: wait, then look in the channel."
        ) from exc


def _upload(
    token: str, name: str, content: bytes, opener: Opener, sleep: Callable[[float], None]
) -> str:
    """Hand Slack a file's bytes; the ID to complete the upload with."""
    ticket = _call(
        token,
        UPLOAD_URL_URL,
        {"filename": name, "length": str(len(content))},
        opener,
        sleep,
        scope=_POST_SCOPE,
    )
    upload_url, file_id = ticket.get("upload_url"), ticket.get("file_id")
    if (
        not isinstance(file_id, str)
        or not isinstance(upload_url, str)
        or not _is_slack_upload_url(upload_url)
    ):
        raise SlackError("Slack did not say where to send the scorecard.")
    # The upload address is its own authority: the token is not sent to it.
    _send(urllib.request.Request(upload_url, data=content), opener, sleep)  # noqa: S310
    return file_id


def _is_slack_upload_url(url: str) -> bool:
    """Whether ``url`` is an https address at slack.com: the image goes nowhere else."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == "slack.com" or host.endswith(".slack.com"))


def _call(
    token: str,
    url: str,
    form: Mapping[str, str] | None,
    opener: Opener,
    sleep: Callable[[float], None],
    *,
    scope: str,
) -> dict[str, Any]:
    """One call of Slack's Web API: a GET, or a POST of ``form``. Its answer, if Slack said ok.

    ``scope`` is the permission the call needs, named when Slack says it is missing.
    """
    data = None if form is None else urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=data)  # noqa: S310 - fixed https URLs
    # Unredirected: if anything answers with a redirect, the token is not sent on.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    body = _send(request, opener, sleep)
    try:
        page = json.loads(body)
    except ValueError as exc:
        raise SlackError("Slack's answer was not valid JSON.") from exc
    if isinstance(page, dict) and page.get("ok") is True:
        return page
    error = page.get("error") if isinstance(page, dict) else None
    if not isinstance(error, str) or page.get("ok") is not False:
        raise SlackError("Slack's answer was not one this tool understands.")
    if error in _SERVER_FAILURES:
        # Slack's own failure: part of the request may have taken effect.
        raise SlackError(f"Slack failed while handling the request ({error}).")
    hint = _HINTS.get(error, "").format(scope=scope)
    raise SlackRefusal(f"Slack refused the request ({error}). {hint}".rstrip(), error)


def _send(request: urllib.request.Request, opener: Opener, sleep: Callable[[float], None]) -> bytes:
    """Send a request and return the body, waiting once if Slack asks for a pause."""
    for attempt in (1, 2):
        try:
            with opener(request, timeout=_TIMEOUT_SECONDS) as response:
                body: bytes = response.read()
            return body
        except urllib.error.HTTPError as exc:
            if exc.code == _TOO_MANY_REQUESTS and attempt == 1:
                sleep(_rate_limit_wait(exc))
                continue
            raise SlackError(f"Slack answered with HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise SlackError(f"Slack could not be reached: {reason}.") from exc
        except http.client.HTTPException as exc:  # a dropped or garbled response
            raise SlackError(
                f"Slack's answer was cut short or unreadable ({type(exc).__name__})."
            ) from exc
    raise AssertionError("unreachable: the second attempt returns or raises")


_TOO_MANY_REQUESTS = 429


def _rate_limit_wait(error: urllib.error.HTTPError) -> float:
    try:
        asked = float(error.headers.get("Retry-After", "1"))
    except (TypeError, ValueError):
        asked = 1.0
    return min(max(asked, 0.0), _LONGEST_RATE_LIMIT_WAIT)


def results_from_messages(
    messages: Sequence[Message], users: Mapping[str, str], grace_hours: float
) -> shares.ParsedText:
    """The Wordle results in ``messages``; ``users`` maps a Slack user ID to a player.

    A message from anyone else is ignored: its author is known, and is not in
    the league. Only the game's own share line is scored. Anything else of a
    player's that may be a result is reported, never scored and never
    ignored, so that its day is stopped rather than its author scored X.
    """
    found: dict[shares.Share, None] = {}
    unscored: list[shares.Unattributed] = []
    for message in messages:
        player = users.get(message.user)
        if player is not None:
            _read_message(message, player, grace_hours, found, unscored)
    return shares.ParsedText(tuple(found), tuple(unscored))


def _read_message(
    message: Message,
    player: str,
    grace_hours: float,
    found: dict[shares.Share, None],
    unscored: list[shares.Unattributed],
) -> None:
    """Add one player's message to the results found and the posts left unscored.

    Lines that read like a result ("wordle #2020: 4/6") are filed under their
    puzzle's day. What is left may still be a result of unknown puzzle: an
    image or forwarded message (perhaps a screenshot), another score, a grid
    that is not the one under a share line, or a result-like line whose puzzle
    number cannot be right. That is filed under every day the post may be
    for, except the days the message's own result lines already account for.
    """
    scored: dict[shares.Share, None] = {}
    near_misses: list[shares.Unattributed] = []
    stray_evidence = False
    # After the game's own share line, the grid rows that follow are its grid.
    in_own_grid = False
    for raw_line in message.text.splitlines():
        line = raw_line.strip()
        counts = len(scored), len(near_misses)
        shares.collect_result(line, player, scored, near_misses)
        if len(scored) > counts[0]:
            in_own_grid = True
        elif len(near_misses) > counts[1]:
            in_own_grid = False
            # "Bo got Wordle 2,019 2/6, I got 3/6": the second score is someone's result.
            stray_evidence |= bool(_SCORE.search(shares.without_results(line)))
        elif _GRID_ROW.search(line):
            stray_evidence |= not in_own_grid
        elif line:
            in_own_grid = False
            stray_evidence |= bool(_SCORE.search(line))
    found.update(scored)
    unscored.extend(
        shares.Unattributed(f"{player} wrote: {result.line}", result.date) for result in near_misses
    )

    may_be_for = _days_it_may_be_for(message.posted, grace_hours)
    if message.has_media:
        what = "posted an image or forwarded message"
    elif stray_evidence or any(result.date not in may_be_for for result in near_misses):
        what = "posted something that may be a result"
    else:
        return
    accounted_for = {share.date for share in scored} | {result.date for result in near_misses}
    unscored.extend(
        shares.Unattributed(f"{player} {what} at {message.posted:%H:%M}", day)
        for day in may_be_for
        if day not in accounted_for
    )


# A score: "4/6", "X / 6", "_4/6_" (Slack's italics).
_SCORE = re.compile(r"(?<![A-Za-z0-9/])[1-6xX]\s*/\s*6(?![A-Za-z0-9/])")
# A row of a Wordle grid: five squares on one line, as emoji or as the names
# Slack returns, in the normal or the high-contrast colours. Other games use
# the same squares but not five to a row (Connections has four).
_GRID_ROW = re.compile(
    r"(?:(?::(?:black|white)_large_square:|:large_(?:yellow|green|orange|blue)_square:"
    r"|[\u2b1b\u2b1c\U0001f7e6-\U0001f7e9]\ufe0f?)[ \t]*){5}"
)


def _days_it_may_be_for(posted: datetime, grace_hours: float) -> list[str]:
    """The puzzle days a post of unknown puzzle may belong to, oldest first."""
    day = posted.date()
    days = [day.isoformat()]
    # Every earlier day whose cutoff had not passed (more than one only when
    # the grace period is longer than a day).
    while posted < shares.cutoff_for((day - timedelta(days=1)).isoformat(), grace_hours):
        day -= timedelta(days=1)
        days.insert(0, day.isoformat())
    return days
