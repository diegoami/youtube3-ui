"""The youtube3 operations behind the UI.

Each action takes plain JSON parameters and returns a view the browser
renders: a line of text, a table, and buttons that start the next job.
worker.py runs one action per process; server.py checks the parameters
before it starts one.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import shutil
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from youtube3 import YoutubeClient, channel, likes, page, profiles
from youtube3 import download as ytd
from youtube3.auth import write_private
from youtube3.cli.download_options import rate_limit
from youtube3.download_batch import download_batch, retry_plan
from youtube3.subtitle_batch import (
    SubtitleBatchPlan,
    download_subtitle_batch,
    plan_channel_subtitles,
    plan_liked_subtitles,
)

# The most table rows a view carries; the browser says how many there were.
MAX_ROWS = 1000
# Columns whose text is long: the browser lets these wrap, the others stay on one line.
WRAPPED = {"title", "file", "vcodec", "acodec"}


# Views


def view(text, *, columns=None, rows=(), buttons=(), **extra):
    """What a job shows: text, an optional table, and buttons for the next job."""
    result = {"text": text, **extra}
    if columns:
        result["table"] = {
            "columns": [{"key": key, "label": label, "wrap": key in WRAPPED} for key, label in columns.items()],
            "rows": [{key: _cell(row.get(key)) for key in columns} for row in rows[:MAX_ROWS]],
            "total": len(rows),
        }
    if buttons:
        result["buttons"] = list(buttons)
    return result


def button(label, action, params, *, options=()):
    """A button in a view that starts another job."""
    return {"label": label, "action": action, "params": params, "options": list(options)}


def checkbox(name, label):
    """A checkbox a button offers, whose value is added to the job's parameters."""
    return {"name": name, "label": label, "default": False}


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _count(number, noun):
    """A count with its noun: "1 video", "2 videos"."""
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


# Status and titles


def default_secrets() -> Path:
    """Where the youtube3 command keeps the OAuth client secrets."""
    return profiles.config_dir().parent / "client_secrets.json"


def default_folder() -> Path:
    """Where downloads and exports go until another folder is chosen."""
    return Path.home() / "youtube3"


def status(secrets) -> dict:
    """What the UI shows before anything runs: profiles and installed tools."""
    return {
        "secrets": {"path": str(secrets), "installed": Path(secrets).is_file()},
        "profiles": profiles.list_profiles(),
        "tools": {
            "yt_dlp": importlib.util.find_spec("yt_dlp") is not None,
            "ffmpeg": shutil.which("ffmpeg") is not None,
            "ffprobe": shutil.which("ffprobe") is not None,
            "js_runtime": next((name for name in ("deno", "node", "qjs") if shutil.which(name)), None),
        },
        "default_folder": str(default_folder()),
    }


def describe(action: str, params: dict) -> str:
    """A short job title from an action and its parameters."""

    def short(value, limit=60):
        text = str(value or "").strip()
        return text if len(text) <= limit else text[: limit - 1] + "…"

    plan = params.get("plan") or {}
    source = params.get("source")
    subject = {"likes": "my likes", "my_channel": "my channel"}.get(source) or (
        params.get("video") or params.get("channel") or params.get("export"))
    titles = {
        "login": f"Log in: {short(params.get('profile'))}",
        "whoami": f"Check login: {short(params.get('profile'))}",
        "install_secrets": "Install OAuth client secrets",
        "download_video": f"{'Preview' if params.get('dry_run') else 'Download'} video {short(params.get('video'))}",
        "preview_playlist": f"Preview playlist {short(params.get('playlist'))}",
        "download_playlist": f"Download playlist: {short(plan.get('title'))}",
        "retry_report": f"Retry failed downloads: {short(Path(str(params.get('report'))).name)}",
        "formats": f"List formats: {short(params.get('video'))}",
        "preview_subtitles": f"Select subtitles: {short(subject)}",
        "download_subtitles": f"Download subtitles: {_count(len(plan.get('video_ids') or []), 'video')}",
        "export_likes": f"Export likes: {short(params.get('profile'))}",
        "build_page": f"Build likes page: {short(Path(str(params.get('export'))).name)}",
        "channel_videos": f"Channel videos: {short(params.get('profile'))}",
        "playlist_items": f"Playlist videos: {short(params.get('playlist'))}",
        "subscriptions": f"Subscriptions: {short(params.get('profile'))}",
        "verify_video": f"Check video {short(params.get('video'))} in {short(params.get('country'), 8)}",
    }
    return titles.get(action, action)


def progress_total(action: str, params: dict) -> int | None:
    """How many items a job works through, for its progress line.

    Only a playlist download reports where it is: each video's file name
    appears in the log as it starts.
    """
    if action == "download_playlist":
        entries = (params.get("plan") or {}).get("entries") or []
        return sum(1 for entry in entries if not entry.get("skip_reason"))
    return None


# Options from the download form


def _whole(name, value, *, minimum=0):
    """A whole number from a form field; blank means "not set"."""
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: expected a whole number") from None
    if number < minimum:
        raise ValueError(f"{name}: must be {minimum} or more")
    return number


def _media(options=None, quality=None):
    """The library's MediaOptions and the height limit, from the form's media fields."""
    options = options or {}
    height = _whole("quality", quality, minimum=1)
    languages = tuple(code.strip() for code in str(options.get("subtitles") or "").split(",") if code.strip())
    chosen = ytd.MediaOptions(
        audio_only=bool(options.get("audio_only")),
        audio_format=options.get("audio_format") or None,
        subtitles=languages,
        auto_subtitles=bool(options.get("auto_subtitles")),
        write_metadata=bool(options.get("write_metadata")),
        write_thumbnail=bool(options.get("write_thumbnail")),
        format_id=str(options.get("format_id") or "").strip() or None,
    )
    return chosen, height


def _transfer(options=None):
    options = options or {}
    limit = options.get("limit_rate")
    return ytd.TransferOptions(
        limit_rate=rate_limit(str(limit).strip()) if limit not in (None, "") else None,
        retries=_whole("retries", options.get("retries")),
        fragment_retries=_whole("fragment retries", options.get("fragment_retries")),
        sleep_interval=_whole("sleep interval", options.get("sleep_interval")),
    )


def _access(options=None):
    options = options or {}
    return ytd.AccessOptions(
        cookies=options.get("cookies") or None,
        browser=options.get("browser") or None,
        browser_profile=options.get("browser_profile") or None,
    )


def _printed(call):
    """What call() printed, without passing it on."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        call()
    return printed.getvalue().strip()


def _new_report(folder: Path, stem: str) -> Path:
    """A report path that does not exist yet."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = folder / f"{stem}-{stamp}.json"
    counter = 2
    while path.exists():
        path = folder / f"{stem}-{stamp}-{counter}.json"
        counter += 1
    return path


# Account


def _require_secrets(secrets):
    if not Path(secrets).is_file():
        raise ValueError(f"{secrets}: no OAuth client secrets; install them in the Account tab")


def _client(secrets, profile):
    if not profile:
        raise ValueError("Choose a channel profile first (Account tab)")
    _require_secrets(secrets)
    return YoutubeClient(secrets, profile=profile)


def login(profile: str, secrets: str):
    """Log in to a profile in the browser; an existing profile keeps its channel."""
    _require_secrets(secrets)
    print("Waiting for the Google login in your browser…", flush=True)
    signed_in = YoutubeClient(secrets, profile=profile, new_login=True).signed_in_channel()
    return view(f"Signed in as {signed_in['title']} ({signed_in['id']})", channel=signed_in)


def whoami(profile: str, secrets: str):
    """Check that a profile's saved login still belongs to its channel."""
    signed_in = _client(secrets, profile).signed_in_channel()
    return view(f"{profile}: {signed_in['title']} ({signed_in['id']})", channel=signed_in)


def install_secrets(source: str, secrets: str, overwrite: bool = False):
    """Install an OAuth client secrets file where the youtube3 command expects it."""
    source = Path(source).expanduser()
    target = Path(secrets)
    if not source.is_file():
        raise ValueError(f"{source}: no such file")
    if target.exists() and not overwrite:
        raise ValueError(f"{target} already exists")
    profiles.make_folder(target.parent)
    write_private(target, source.read_text(encoding="utf-8"))
    return view(f"OAuth client secrets installed at {target}")


# Downloads: no Google login


def download_video(video: str, output: str, *, quality=None, dry_run: bool = False,
                   media: dict | None = None, transfer: dict | None = None, access: dict | None = None):
    """Download one public video; a dry run only prints what would be downloaded."""
    chosen, height = _media(media, quality)
    destination = Path(output).expanduser()
    pace, cookies = _transfer(transfer), _access(access)
    plan = _printed(lambda: ytd.download_video(
        video, destination, quality=height, dry_run=True, media=chosen, transfer=pace, access=cookies))
    if dry_run:
        print(plan, flush=True)
        return view(plan or "Preview only: nothing was downloaded.", folder=str(destination))
    if plan.startswith("Skip "):
        print(plan, flush=True)
        return view(f"Already downloaded: {plan}", folder=str(destination))
    print(f"Plan: {plan.removeprefix('Dry run: ')}", flush=True)
    ytd.download_video(video, destination, quality=height, media=chosen, transfer=pace, access=cookies)
    return view(f"Downloaded {ytd.video_url(video)} to {destination}.", folder=str(destination))


def preview_playlist(playlist: str, output: str, *, start=1, end=None, quality=None,
                     media: dict | None = None, transfer: dict | None = None, access: dict | None = None):
    """Read a public playlist and fix the selection, without downloading anything."""
    chosen, height = _media(media, quality)
    plan = ytd.preview_playlist(
        playlist, output, start=_whole("start", start, minimum=1) or 1, end=_whole("end", end, minimum=1),
        media=chosen, transfer=_transfer(transfer), access=_access(access))
    entries = [asdict(entry) for entry in plan.entries]
    pending = sum(entry["skip_reason"] is None for entry in entries)
    text = (f"{plan.title}: {_count(len(entries), 'video')} selected, {pending} to download, "
            f"{len(entries) - pending} skipped. Media: {plan.media.description(height)}. "
            f"Transfer: {plan.transfer.description()}.")
    params = {
        "plan": {"url": plan.url, "title": plan.title, "output": str(plan.output), "archive": str(plan.archive),
                 "requires_cookies": plan.requires_cookies, "entries": entries},
        "quality": height, "media": media or {}, "transfer": transfer or {}, "access": access or {},
    }
    buttons = [button(f"Download {_count(pending, 'video')}", "download_playlist", params,
                      options=[checkbox("continue_on_error", "Continue after failures")])] if pending else []
    return view(text, columns={"position": "#", "video_id": "Video ID", "title": "Title", "action": "Action"},
                rows=[{**entry, "action": f"skip: {entry['skip_reason']}" if entry["skip_reason"] else "download"}
                      for entry in entries],
                buttons=buttons, folder=str(plan.output))


def download_playlist(selection: dict, *, continue_on_error: bool = False, report: str | None = None):
    """Download exactly the videos a preview selected, and save a report of the run.

    selection is the parameters of a preview's download button: its plan, and
    the media, transfer and cookie options the preview was made with.
    """
    plan = selection["plan"]
    chosen, height = _media(selection.get("media"), selection.get("quality"))
    entries = tuple(ytd.PlaylistEntry(int(entry["position"]), entry.get("video_id"), str(entry["title"]),
                                      entry.get("skip_reason")) for entry in plan["entries"])
    frozen = ytd.PlaylistPlan(
        ytd.playlist_url(plan["url"]), str(plan["title"]), Path(plan["output"]), Path(plan["archive"]), entries,
        chosen, _transfer(selection.get("transfer")), _access(selection.get("access")),
        bool(plan.get("requires_cookies")))
    path = Path(report).expanduser() if report else _new_report(frozen.output / ".youtube3-reports", "playlist")
    result = download_batch(frozen, quality=height, continue_on_error=continue_on_error, report=path)
    buttons = []
    if result.failed:
        buttons.append(button(f"Retry {result.failed} failed", "retry_report",
                              {"report": str(path), "access": selection.get("access") or {}},
                              options=[checkbox("continue_on_error", "Continue after failures")]))
    return view(f"{frozen.title}: {result.summary()}. Report: {path}",
                columns={"position": "#", "video_id": "Video ID", "title": "Title", "status": "Status",
                         "reason": "Reason"},
                rows=[asdict(entry) for entry in result.entries], buttons=buttons, folder=str(frozen.output))


def retry_report(report: str, *, continue_on_error: bool = False, access: dict | None = None):
    """Download again the failed entries of a playlist report."""
    source = Path(report).expanduser()
    plan, height = retry_plan(source)
    plan = replace(plan, access=_access(access))
    path = _new_report(source.parent, f"{source.stem}-retry")
    result = download_batch(plan, quality=height, continue_on_error=continue_on_error, report=path)
    buttons = []
    if result.failed:
        buttons.append(button(f"Retry {result.failed} failed", "retry_report",
                              {"report": str(path), "access": access or {}},
                              options=[checkbox("continue_on_error", "Continue after failures")]))
    return view(f"{plan.title}: {result.summary()}. Report: {path}",
                columns={"position": "#", "video_id": "Video ID", "title": "Title", "status": "Status",
                         "reason": "Reason"},
                rows=[asdict(entry) for entry in result.entries], buttons=buttons, folder=str(plan.output))


def formats(video: str, *, access: dict | None = None):
    """List the formats of a public video, without downloading media."""
    rows = ytd.list_formats(video, access=_access(access))
    for row in rows:
        row["resolution"] = _resolution(row)
        row["size"] = _size(row)
    return view(f"{_count(len(rows), 'format')} for {ytd.video_url(video)}",
                columns={"format_id": "ID", "ext": "Container", "resolution": "Resolution", "vcodec": "Video codec",
                         "acodec": "Audio codec", "size": "Size"},
                rows=rows)


def _resolution(item):
    if item["resolution"]:
        return item["resolution"]
    if item["height"]:
        return f"{item['height']}p"
    if item["vcodec"] == "none" and item["acodec"] not in {None, "none"}:
        return "audio only"
    return "unknown"


def _size(item):
    size = item["filesize"] or item["filesize_approx"]
    if size is None:
        return "unknown"
    label = f"{size / 1048576:.1f} MiB"
    return label if item["filesize"] is not None else "~" + label


# Subtitles


def preview_subtitles(output: str, languages: str, *, source: str = "video", video: str | None = None,
                      profile: str | None = None, secrets: str | None = None, export: str | None = None,
                      channel: str | None = None, after: str | None = None, before: str | None = None,
                      only_channel: str | None = None, auto_subtitles: bool = False,
                      transfer: dict | None = None, access: dict | None = None):
    """Fix a subtitle selection from one video, likes or a channel's uploads.

    source: "video", "likes" (the profile's current likes), "export" (a saved
    likes export), "channel" (public uploads of an ID or @handle) or
    "my_channel" (uploads of the profile's channel). after and before are
    UTC dates, on the like or the publication.
    """
    codes = tuple(code.strip() for code in languages.split(",") if code.strip())
    pace, cookies = _transfer(transfer), _access(access)
    destination = Path(output).expanduser()
    required = {"video": "a video URL or ID", "export": "a likes export file", "channel": "a channel ID or @handle"}
    if source in required and not {"video": video, "export": export, "channel": channel}[source]:
        raise ValueError(f"Enter {required[source]} first")
    if source == "video":
        single = ytd.plan_subtitles(video, destination, codes, auto_subtitles=auto_subtitles,
                                    transfer=pace, access=cookies)
        plan = SubtitleBatchPlan((single.video_id,), (None,), "Single video", None, None, single.output,
                                 single.languages, single.auto_subtitles, single.transfer, single.access)
    elif source == "likes":
        plan = plan_liked_subtitles(_liked_records(secrets, profile), output=destination, languages=codes,
                                    auto_subtitles=auto_subtitles, liked_after=after or None,
                                    liked_before=before or None, only_channel=only_channel or None,
                                    transfer=pace, access=cookies)
    elif source == "export":
        plan = plan_liked_subtitles(export=export or None, output=destination, languages=codes,
                                    auto_subtitles=auto_subtitles, liked_after=after or None,
                                    liked_before=before or None, only_channel=only_channel or None,
                                    transfer=pace, access=cookies)
    elif source in ("channel", "my_channel"):
        plan = plan_channel_subtitles(lambda: _client(secrets, profile),
                                      channel=channel if source == "channel" else None,
                                      my_channel=source == "my_channel", output=destination, languages=codes,
                                      auto_subtitles=auto_subtitles, published_after=after or None,
                                      published_before=before or None, transfer=pace, access=cookies)
    else:
        raise ValueError(f"{source!r}: unknown subtitle source")
    rows = [{"video_id": video_id, "date": date} for video_id, date in zip(plan.video_ids, plan.dates, strict=True)]
    tracks = len(rows) * len(plan.languages)
    text = (f"{plan.source}: {_count(len(rows), 'video')}, {_count(tracks, 'subtitle track')} in "
            f"{', '.join(plan.languages)}; {plan.unavailable} unavailable, {plan.missing_dates} without a date.")
    params = {
        "plan": {"video_ids": list(plan.video_ids), "dates": list(plan.dates), "source": plan.source,
                 "output": str(plan.output), "languages": list(plan.languages),
                 "auto_subtitles": plan.auto_subtitles, "transfer": asdict(plan.transfer)},
        "access": access or {},
    }
    return view(text, columns={"video_id": "Video ID", "date": "Date (UTC)"}, rows=rows,
                buttons=[button(f"Download {tracks} subtitle tracks", "download_subtitles", params,
                                options=[checkbox("continue_on_error", "Continue after failures")])],
                folder=str(plan.output))


def _liked_records(secrets, profile):
    yield from _client(secrets, profile).iterate_liked_videos()


def download_subtitles(plan: dict, *, access: dict | None = None, continue_on_error: bool = False,
                       report: str | None = None):
    """Download the subtitle tracks a preview selected, and save a report of the run."""
    video_ids = tuple(plan["video_ids"])
    frozen = SubtitleBatchPlan(
        video_ids, tuple(plan.get("dates") or (None,) * len(video_ids)), str(plan.get("source") or ""), None, None,
        Path(plan["output"]), tuple(plan["languages"]), bool(plan.get("auto_subtitles")),
        ytd.TransferOptions(**plan["transfer"]), _access(access))
    path = Path(report).expanduser() if report else _new_report(frozen.output / ".youtube3-reports", "subtitles")
    result = download_subtitle_batch(frozen, continue_on_error=continue_on_error, report=path)
    return view(f"{result.summary()}. Report: {path}",
                columns={"video_id": "Video ID", "language": "Language", "status": "Status", "file": "File"},
                rows=[{"video_id": entry.video_id, "language": entry.language,
                       "status": entry.status.replace("_", " ") + (" (rate limit or bot challenge)" if entry.blocked
                                                                  else ""),
                       "file": entry.path.name if entry.path else ""} for entry in result.entries],
                folder=str(frozen.output))


# The signed-in channel's library


def export_likes(profile: str, secrets: str, folder: str):
    """Export every liked video of the profile's channel to a JSON file."""
    path = Path(folder).expanduser() / profiles.output_name("liked", ".json", profile)
    change = likes.export_liked_videos(_client(secrets, profile), path)
    text = (f"{_count(change['count'], 'liked video')} saved to {path}. Since the previous export: "
            f"{len(change['added'])} added, {len(change['removed'])} removed.")
    return view(text, buttons=[button("Build the likes page", "build_page", {"export": str(path)})],
                folder=str(path.parent))


def build_page(export: str, out: str | None = None, title: str | None = None):
    """Turn a likes export into one self-contained web page."""
    source = Path(export).expanduser()
    path = page.build_page(source, Path(out).expanduser() if out else source.with_suffix(".html"),
                           title=title or "Liked videos")
    return view(f"Likes page written to {path}.", page=str(path.resolve()))


def channel_videos(profile: str, secrets: str, folder: str):
    """List every video uploaded to the profile's channel, newest first."""
    videos = list(_client(secrets, profile).iterate_channel_videos())
    path = Path(folder).expanduser() / profiles.output_name("channel", ".json", profile)
    channel.write_export(path, videos)
    return view(f"{_count(len(videos), 'video')} saved to {path}.",
                columns={"video_id": "Video ID", "published_at": "Published", "privacy": "Privacy", "views": "Views",
                         "duration": "Duration", "title": "Title"},
                rows=videos, folder=str(path.parent))


def playlist_items(profile: str, secrets: str, playlist: str):
    """List the videos in a playlist."""
    client = _client(secrets, profile)
    rows = []
    for page_of_items in client.iterate_videos_in_playlist(playlist):
        for item in page_of_items["items"]:
            rows.append({"position": len(rows) + 1, "video_id": item["contentDetails"]["videoId"],
                         "title": item["snippet"]["title"]})
    return view(f"{client.playlist_name(playlist) or playlist}: {_count(len(rows), 'video')}",
                columns={"position": "#", "video_id": "Video ID", "title": "Title"}, rows=rows)


def subscriptions(profile: str, secrets: str):
    """List the channels the profile is subscribed to."""
    rows = list(_client(secrets, profile).iterate_subscriptions_in_channel())
    return view(_count(len(rows), "subscription"), columns={"title": "Channel", "id": "Channel ID"}, rows=rows)


def verify_video(profile: str, secrets: str, video: str, country: str = "DE"):
    """Say whether a video exists and can be watched in a country."""
    available = _client(secrets, profile).verify_video(video, country=country)
    return view(f"{video} {'can' if available else 'cannot'} be watched in {country}.")


ACTIONS: dict[str, Callable[..., dict]] = {
    "login": login,
    "whoami": whoami,
    "install_secrets": install_secrets,
    "download_video": download_video,
    "preview_playlist": preview_playlist,
    "download_playlist": download_playlist,
    "retry_report": retry_report,
    "formats": formats,
    "preview_subtitles": preview_subtitles,
    "download_subtitles": download_subtitles,
    "export_likes": export_likes,
    "build_page": build_page,
    "channel_videos": channel_videos,
    "playlist_items": playlist_items,
    "subscriptions": subscriptions,
    "verify_video": verify_video,
}
