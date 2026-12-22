# youtube3-ui

A small local web UI for the [youtube3](https://github.com/diegoami/youtube3) library: log in to a
channel, download videos, playlists and subtitles into a folder, and browse your likes, channel
and playlists — without remembering command-line options.

It is a thin front end: every action calls the library, and the library's own previews, dry runs
and reports are what you see.

## Status

Work in progress. The Library actions (likes export, channel videos, playlists,
subscriptions) and the batch downloads of playlists and subtitles have not been
run against a real account yet; expect rough edges.

## Install and run

Python 3.11 or newer. The UI needs the library with its download extra, FFmpeg and ffprobe to
merge streams and convert audio, and a JavaScript runtime (Deno, or Node 22+) on the PATH for
YouTube extraction.

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/youtube3-ui
```

The command prints the address (`http://127.0.0.1:8767`) and opens it in your browser. To use a
checkout of the library instead of the published one, install that first:

```bash
.venv/bin/pip install -e "~/projects/youtube3[download]"
```

Without installing, `python -m youtube3_ui` works from this directory with any interpreter that
already has `youtube3[download]`.

| option | meaning |
|---|---|
| `--port PORT` | local port (default `8767`; `0` picks a free one) |
| `--client-secrets FILE` | OAuth client secrets (default: where `youtube3 setup` puts them) |
| `--no-browser` | do not open the UI in a browser |
| `--verbose` | log every HTTP request |

## Using it

- **Channel** (top left) is the saved login that account actions use; **Folder** is where
  downloads and exports are saved.
- **Download** — one video, a playlist (a range of positions), subtitles (one video, your likes,
  a likes export or a channel's uploads), or the list of a video's formats. Video and playlist
  downloads are public and need no login. Options cover quality, audio-only, exact format IDs,
  sidecar subtitles, metadata, thumbnails, speed limits, retries and cookies.
- **Library** — export your likes and build the likes page, list your channel's videos, a
  playlist or your subscriptions, and check whether a video can be watched in a country.
- **Files** — the current folder and what is in it. Opening a folder makes it the current one.
- **Account** — install the OAuth client secrets and manage channel profiles: log in to a new
  profile, log in again, or check that a saved login still belongs to its channel.

Every action becomes a job in **Activity**, with its progress, log and result. Jobs run one at a
time, each in its own process, and can be stopped.

Downloads that change nothing before you agree — playlists and subtitle batches — show a
selection first, and the job's button downloads exactly that selection. A playlist or subtitle
run saves a report in `<folder>/.youtube3-reports/`, and a playlist report with failed entries
offers to retry them.

Account features need OAuth client secrets and a profile, as the `youtube3` command does: create
a Desktop app OAuth client in the Google Cloud console, enable the YouTube Data API v3, download
its client secrets file, install it on the Account tab, then log in. Logging in opens your
browser to choose the account or brand channel; if no browser opens, the log shows the URL to
visit.

## What it does not do

It reads your account and downloads public media. It does not change anything on your account:
no liking or unliking, no uploads or publishing, no playlist edits. Use the `youtube3` command
for those.

## How it is protected

The server listens on `127.0.0.1` only. It answers a request only when the `Host` header names
the port it serves, and it runs a job or lists a folder only when the request carries the token
that the page it served holds. Other websites your browser visits therefore cannot make it act.

Tokens, client secrets and cookies never reach the page: the server sends profile names and
channel titles, and nothing else from the library's files.

## Development

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/ruff check
```

The tests run offline, with dry runs and fakes, and never touch a Google account or YouTube.
