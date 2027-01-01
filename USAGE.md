# Wordle Golf usage

All commands run from the repository root and act on the league in the data
directory (`$WORDLE_GOLF_DATA`, otherwise `../wordle-golf-data`; see the README).
The player options below are the ones from `league.example.json`; yours are
named after your own players.

## Recording a day

```bash
.venv/bin/python wordle-golf.py --dmitri 4 --cara 3 --aj 5 --bo X
```

- Attempts are `1` to `7`, or `X`. `X` and `7` both mean a failed Wordle (+3).
- `--date YYYY-MM-DD` sets the day; without it the date is today.
- Give every player's score or none. With none, the tool asks for each one
  (`--date` then pre-fills the date prompt).

The run prints the scorecard, writes `scorecards/DATE.txt` and
`scorecards/DATE.png`, and updates `data/`. On hole 18 it also prints the final
standings, and the next day recorded starts a new round.

Refused, with nothing written:

- a date that already has scores
- a date earlier than the latest recorded hole, or in the future
- an invalid date or attempt count

## Recording from a chat

If the players post their Wordle shares in a chat (for example
`Wordle 2,020 4/6` followed by the grid), copy the messages and let the tool
read them:

1. In the chat's desktop app, select the day's messages, from the first
   player's name to the end of the last share, and copy them.
2. Run `.venv/bin/python wordle-golf.py --paste`.
3. Check the preview and answer `y`.
4. Paste into the chat: the scorecard image is on the clipboard.

```text
Wordle results found:
  2026-12-30  Wordle 2,020   Dmitri 4   Cara 4   Aj 3   Bo X (no post)
Record these? [y/N]
```

How it reads the text:

- The date comes from the puzzle number, not from when the message was posted.
- A result belongs to the author named above it, so copy whole messages,
  including each name and time. A player's chat display name must match their
  name in `league.json`, or be listed under `chat_names`.
- A result is never guessed. Only a player's name followed by a time starts
  that player's message: the time on the next line, or on the same line after
  a tab or at least two spaces, or in brackets. Any other line with a clock
  time in it might be the start of someone else's message, so a result below
  it has no known author and the preview says `Seen but not scored`.
  This also catches a player's own message that mentions a time ("see you at
  8:30") above their result: enter that day by hand.
- Only the game's own share line, alone on its line, is scored. A result
  with other words around it ("Finally! Wordle 2,020 4/6", or one player
  quoting another) or typed by hand ("wordle #2020: 4/6") is listed as
  `Seen but not scored`.
- Text copied with no times at all has no message boundaries, so a result
  counts only when the player's name is the line directly above it.
- What the text cannot show, so check the preview for these:
  - a message from someone outside the league whose header has no time in it;
  - a quoted reply copied with the quoted player's name and time, or a
    message that is nothing but another player's name followed by a
    timestamp: what follows is read as that player's;
  - a result written in words that do not resemble `Wordle NUMBER N/6` at
    all: it is not seen, and after the cutoff its author shows as `(no post)`.
- Other messages, other games and the grids are ignored. `X/6` is a failed
  Wordle; the `*` of hard mode is ignored.
- Several days can be pasted at once; they are recorded oldest first. Days
  already recorded are left alone.
- Holes are entered in date order. A day older than the latest recorded hole
  is reported as `NOT recorded and cannot be added`.

When someone has not posted:

- Until the cutoff (the end of the day plus `grace_hours`, by default noon the
  next day) the day waits, and so do any later days. Paste again later.
- After the cutoff the missing player is scored X. The preview marks them
  `(no post)`, so check that you copied the whole day before answering `y`.
- A day nobody posted for is not a hole. But the text may simply not have
  included it, and recording a later day closes it for good, so the preview
  lists such days (`NOTE: no results here for ...`). Answering `y` accepts
  the gap; `--yes` refuses it. Do not fill a gap by hand before recording an
  earlier ready day: holes go in date order, so that would close the earlier
  one.

A day cannot be scored from the text when:

- a player has two different results for it; or
- it has a result with no known author and a player with no post, who would
  be scored X although the result may be theirs.

The preview then says `STOPPED at DATE` with the reason. The ready days before
it are still offered; that day and any later ones are left alone. Enter the
day by hand (after the earlier days are recorded, since holes go in date
order), then paste again for the rest.

`--paste FILE` reads a text file instead of the clipboard, and `--yes` skips
the question. `--paste -` reads standard input and needs `--yes`, because the
question could not be answered.

## Recording from Slack

`--slack` reads the league's channel itself. No bot joins the channel: the
tool uses a token for your own Slack account. Each post carries its author's
Slack user ID, so results are credited by ID, and a post by anyone outside
the league is ignored. It only reads, unless you turn on posting the
scorecards back (below) or run `--post`.

### Setting it up (once)

1. At `https://api.slack.com/apps?new_app=1` choose **From a manifest**, pick
   the workspace, and paste:

   ```yaml
   display_information:
     name: Wordle Golf
   oauth_config:
     scopes:
       user:
         - channels:history
         - groups:history
         - files:write   # only for posting the scorecards back
   settings:
     org_deploy_enabled: false
     socket_mode_enabled: false
     token_rotation_enabled: false
   ```

2. **Install to Workspace**, then copy the **User OAuth Token** (`xoxp-...`)
   from **OAuth & Permissions**. The app-level token (`xapp-...`) is not used.
3. Store the token in the macOS Keychain. The command asks for it, so it is
   never in your shell history:

   ```bash
   security add-generic-password -s wordle-golf-slack -a "$USER" -w
   ```

   Elsewhere, set `WORDLE_GOLF_SLACK_TOKEN`. The token is a secret: it never
   goes in `league.json` or any repository.
4. Add a `slack` section to `league.json` (see `league.example.json`):
   - `channel`: the channel's ID, at the bottom of the channel's About tab;
   - `users`: every player's Slack user ID (a profile's "Copy member ID");
   - `start_date`: the first puzzle day to collect. Older posts are ignored,
     so the first run does not turn months of history into holes.
   - `skip_dates` (optional): days to leave out for good, whatever was
     posted then. Use it for a stopped day that nobody actually played.
   - `post_scorecards` (optional, `true` or `false`): whether the daily run
     posts each recorded day's scorecard in the channel. Off unless set.

### Posting the scorecards back

With `"post_scorecards": true`, `daily-run.py --slack` ends by posting the
scorecard image of each day it recorded, oldest first, in the channel. The
posts appear under your own name, because the token is yours. The app needs
the `files:write` permission: add it under **OAuth & Permissions**, install
the app again, and store the token again if Slack shows a new one.

- Only days read from the channel are posted, never a day typed in by hand
  or recorded with `--paste`: those are yours to post, with `--post DATE`
  or by pasting the scorecard.
- `--skip-post` leaves posting out for one run. The days it records are not
  posted by a later run either.
- `wordle-golf.py --post DATE` posts a saved scorecard on its own, for a day
  entered by hand or after a failed post.
- If Slack fails at the last moment, the error says the scorecard may or may
  not have been posted. Wait a few minutes and look in the channel. Running
  `--post DATE` then is safe: it refuses while the answer is unknown.
- Two rules keep a scorecard from being posted twice, by the daily run or
  by `--post`:
  - The channel is read first. If that day's scorecard is already there
    (as a top-level post, by its file name or its caption) it is not posted
    again, and if the channel cannot be read nothing is posted.
  - Before anything is sent, a note that posting has begun is written to
    `data/slack-posts/DATE` in the data directory. While the note exists and
    the channel does not show the scorecard, posting is refused: Slack can
    take a few minutes to show a post, and another run may be posting at
    that moment. The note is removed only when it is certain that nothing
    was posted.
- If a post is refused for that reason and the scorecard still has not
  appeared after a few minutes, `wordle-golf.py --post DATE --again` posts
  it. The channel is still read first. Do not use `--again` while another
  run may still be posting.
- To replace a scorecard, delete its message in Slack, then use
  `--post DATE --again`.
- The notes are per computer. Keep `data/slack-posts/` out of Git (add it to
  the data directory's `.gitignore`); the daily run never commits it.
- A day whose part of the channel's history Slack hides (a free workspace
  hides older posts) cannot be checked, so it cannot be posted by the tool.
- A run that records a day notes that its scorecard is owed
  (`data/slack-posts/DATE.owed`). If the post then fails for certain, or the
  run ends before reaching it, the next `--slack --yes` run posts it, and
  goes on trying until it is up. A post that may have happened is not
  retried: look in the channel, then use `--post DATE --again` if it is
  missing. A run that asks before recording posts only the days you have
  just agreed to.
- The tool recognises its own scorecard posts by their file name and does
  not mistake them for a player's image. To remove one, delete the whole
  message, not only the file.

### Running it on a schedule (macOS)

A launchd agent can run the daily command every hour. A day is recorded as
soon as every player has posted, and otherwise at its cutoff. With
`--from-hour 8` the hourly job is quiet when there is nothing to look for:

- each day's checks begin at 8:00 and go on hourly until the day is recorded
  and its scorecard posted;
- then the channel is not read again until 8:00 the next morning;
- a day still open from yesterday or earlier is checked at every hour,
  through the night, until it is recorded or its cutoff has passed (a day
  nobody played is given up two hours after its cutoff). With a grace period
  of several hours this means that while yesterday is unrecorded the job
  reads the channel at every hour;
- a scorecard still owed to the channel is tried again every hour. Before
  8:00 such a run only posts: it does not start recording the new day.

A quiet run prints `Nothing is due: the channel was not read.` and does
nothing else. A sketch of `~/Library/LaunchAgents/NAME.plist` (use full
paths):

```xml
<key>ProgramArguments</key>
<array>
  <string>/path/to/wordle-golf/.venv/bin/python</string>
  <string>/path/to/wordle-golf/daily-run.py</string>
  <string>--slack</string><string>--yes</string><string>--skip-photos</string>
  <string>--from-hour</string><string>8</string>
</array>
<key>StartCalendarInterval</key>
<dict><key>Minute</key><integer>0</integer></dict>
<key>StandardOutPath</key><string>/path/to/wordle-golf.log</string>
<key>StandardErrorPath</key><string>/path/to/wordle-golf.log</string>
```

The job reads the token from the login Keychain, so the Mac must be logged
in. launchd does not read your shell profile: if the data directory is set
with `WORDLE_GOLF_DATA`, give it under `EnvironmentVariables` too. Players
in other time zones play each puzzle on their own date: raise `grace_hours`
(24 covers every time zone west of yours) so their posts arrive before the
cutoff.

### Using it

```bash
.venv/bin/python wordle-golf.py --slack         # preview, then ask
.venv/bin/python daily-run.py --slack --yes     # for a scheduled job
```

The preview, the cutoff, `(no post)`, `STOPPED` and `Waiting` work as
described under "Recording from a chat", with these differences:

- The channel is read from the latest recorded hole (or the start date)
  onward, all of it or not at all: if Slack cannot be read, nothing is
  recorded and the error says why.
- A player's post that reads like a result without being the game's own
  share line ("Finally! Wordle 2,020 4/6") is listed as `Seen but not
  scored: NAME wrote: ...`. So is a player's post with a score or a Wordle
  grid in it that cannot be read as a result, and a player's image or
  forwarded message, which may be a screenshot of one.
- Such a post counts towards the day it was posted, and towards each
  earlier day whose cutoff had not passed, except a day the same message
  gives a result for. If any player has no result for a day with such a
  post, the day is stopped for you to enter by hand instead of scoring
  them X.
- Slack's preview of a link is not treated as an image.
- A free Slack workspace hides older history. If part of the period to read
  is hidden, nothing is recorded and the error says so.
- A share line is credited to whoever posted it. A player who posts someone
  else's share line, alone on its line, is credited with it.
- A day nobody posted for is passed over once its cutoff has gone, even with
  `--yes`, because the whole channel was read. It is still shown in the
  preview. Until its cutoff it waits like any other day.
- A player who never posts is scored X every day once the cutoff passes. Take
  them out of `players` (see "Known limits" in the README first) if they
  are not playing.
- Only top-level posts are seen; a result posted as a reply in a thread is not.

Run on a schedule, `daily-run.py --slack --yes` exits 0 when it recorded the
ready days or there was nothing ready, and 1 when something needs you: the
channel or the Keychain could not be read, or a day was stopped. Ready days
before a stopped day are still recorded, committed and pushed first; the run
then ends with `Error: DATE was not recorded and needs entering by hand`.
A scorecard that could not be posted also ends the run with 1, after the
days were recorded, committed and pushed.

## Tournament names

A tournament is one round of 18 holes. When the 18th hole is recorded the
tournament is over, and the next hole recorded is hole 1 of a new one.

Give the league a word of its own in `league.json` and every tournament is
named for the time it is played, after a classic golf tournament or the
season:

```json
"tournament_word": "Example"
```

| Played around | Days 1-15 | Day 16 onward |
|---------------|-----------|---------------|
| January | The Example New Year Open | The Example Desert Classic |
| February | The Example Pro-Am | The Example Invitational |
| March | The Example Players Championship | The Example Match Play |
| April | The Example Masters | The Example Heritage |
| May | The Example Colonial | The Example PGA Championship |
| June | The Example Memorial | The Example US Open |
| July | The Example Scottish Open | The Example Open Championship |
| August | The Example Playoffs | The Example Tour Championship |
| September | The Example Walker Cup | The Example Ryder Cup |
| October | The Example Links Championship | The Example Halloween Classic |
| November | The Example Tour Finale | The Example Skins Game |
| December | The Example Australian Open | The Example Christmas Classic |

- "Played around" is the ninth day after the tournament's first hole, the
  middle of a round with no days missed. A tournament that tees off on 31
  December is the New Year Open.
- The name is worked out from the first hole's date, so a tournament keeps
  its name however long it takes, and two played back to back never share
  one.
- To choose a name yourself, give it against the date of the tournament's
  first hole. It wins over the calendar, for that tournament only:

  ```json
  "tournament_names": { "2027-03-31": "The Example Invitational Fours" }
  ```

- A chosen name applies only if its date is the date of a tournament's first
  hole. A name given in advance against a date on which no hole 1 is then
  recorded (a day was missed) is not used, and nothing says so: check the
  first scorecard.
- With `tournament_word` set, `tournament` is no longer used. Without the
  word or a chosen name, every tournament is called `tournament`.
- Setting or changing the word renames every tournament, the one under way
  and those already finished, because names are worked out and not stored.
  Scorecards already written keep their text until rebuilt, but
  `--regenerate` and `--round-summary` would use the new name. To keep an
  earlier tournament's name, give it in `tournament_names` against its
  first hole's date. Best to set the word between tournaments, or accept
  the new name and rebuild the cards of the one under way with
  `--regenerate DATE`.

## Viewing

```bash
.venv/bin/python wordle-golf.py --leaderboard          # or --show
.venv/bin/python wordle-golf.py --scorecard 2026-03-25
```

## Round summary images

```bash
.venv/bin/python wordle-golf.py --round-summary                 # the most recent round
.venv/bin/python wordle-golf.py --round-summary 2026-03-25      # the round that started on this date
.venv/bin/python wordle-golf.py --round-summary --photos        # and import them into Apple Photos
```

This writes `scorecards/player_<name>_<round start>.png` for each player and
`scorecards/leaderboard_<round start>.png`. A round still in progress is
labelled "After N of 18 holes" rather than "Final". These images are ignored
by Git if the data directory has the `.gitignore` from the README, and can be
rebuilt at any time.

## The daily routine

```bash
.venv/bin/python daily-run.py --dmitri 4 --cara 3 --aj 5 --bo X
```

In order:

1. check that the data directory is its own Git repository, and run the unit
   tests (so a misplaced data directory or a broken checkout records nothing)
2. record the scores for **yesterday** (`--date` overrides) and print the leaderboard
3. commit the five files the run wrote, and only those, in the data directory's
   Git repository
4. `git push` from there
5. import the day's PNG into Apple Photos
6. with `--slack`, if the league has `post_scorecards` on: post each recorded
   day's scorecard in the Slack channel (and, with `--yes`, any scorecard an
   earlier run still owes)

`daily-run.py --slack` takes the scores from the league's Slack channel (see
"Recording from Slack") and otherwise behaves like `--paste` below, without
touching the clipboard.

`daily-run.py --paste` takes the scores from copied chat messages instead of
the player options (see "Recording from a chat"). It records every day that is
ready, commits them together in one commit, imports each scorecard into
Photos, and leaves the latest scorecard image on the clipboard (also when a
later step fails, so the scorecard can still be posted). If no day is ready it
stops there, having changed nothing. If recording fails part-way through
several days, the summary names the days that were recorded:

```text
Done: scores recorded for 2026-12-30.
NOT done: scores recorded for 2026-12-31, committed, pushed, imported into Apple Photos.
```

Skip steps with `--skip-tests`, `--skip-commit` (which also skips the push),
`--skip-push`, `--skip-photos` and, with `--slack`, `--skip-post`.

The run stops at the first step that fails and prints two lines, for example:

```text
Done: scores recorded, committed.
NOT done: pushed, imported into Apple Photos.
```

Finish the remaining steps by hand. Do not run `daily-run.py` again for the
same date: once "scores recorded" is under "Done", the tool will refuse the
duplicate.

| NOT done | Finish with |
|----------|-------------|
| scores recorded for DATE (other days done) | finish the days under "Done" by hand as below (commit, push, Photos, posting in Slack), then run `daily-run.py --paste` again with the same text (or `--slack` again): recorded days are left alone |
| scorecard files written for DATE | `.venv/bin/python wordle-golf.py --regenerate DATE`, then the commit below |
| committed | in the data directory: `git add data/scores.db data/scores.json data/current.json scorecards/DATE.txt scorecards/DATE.png && git commit -m "Add Wordle Golf results for DATE"` |
| pushed | `git push` in the data directory |
| imported into Apple Photos | drag `scorecards/DATE.png` into Photos |
| scorecards posted in Slack | `.venv/bin/python wordle-golf.py --post DATE` for each recorded day (a scorecard already in the channel, or one whose posting was begun, is not posted again) |

Later daily runs commit only their own date's files, so a day finished by hand
must be committed by hand too.

## If a scorecard file was not written

The scores are saved to the database first. If the tool then reports that
writing the scorecard files failed, fix the cause (disk space, permissions) and
run:

```bash
.venv/bin/python wordle-golf.py --regenerate 2026-03-25
```

This rebuilds `data/scores.json`, `data/current.json` and both scorecards for
that date from the database. It is also the way to restore any of those files
if one is deleted or edited by mistake.

## Exit status

`0` success; `1` the request could not be carried out (the reason is printed
on one line; `daily-run.py` adds the Done / NOT done lines); `2` the command
line itself was wrong.

If `data/scores.db` is missing while `data/scores.json` still lists holes, the
tool refuses to record and asks for the database to be restored
(`git checkout -- data/scores.db` in the data directory), rather than starting again at hole 1.
