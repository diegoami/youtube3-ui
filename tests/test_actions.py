"""The library operations, offline: no network and no Google account."""

import os

import pytest

from youtube3 import download as ytd
from youtube3.download_batch import BatchEntry, BatchResult
from youtube3.subtitle_batch import SubtitleBatchResult

from youtube3_ui import actions

VIDEO = "jNQXAC9IVRw"


def test_view_caps_rows_and_formats_cells():
    rows = [{"n": index, "flag": index % 2 == 0, "missing": None} for index in range(actions.MAX_ROWS + 5)]
    table = actions.view("text", columns={"n": "N", "flag": "Flag", "missing": "Missing"}, rows=rows)["table"]
    assert table["total"] == actions.MAX_ROWS + 5
    assert len(table["rows"]) == actions.MAX_ROWS
    assert table["rows"][0] == {"n": "0", "flag": "yes", "missing": ""}
    assert table["rows"][1]["flag"] == "no"
    assert [column["wrap"] for column in table["columns"]] == [False, False, False]


def test_dry_run_download_writes_nothing(tmp_path):
    result = actions.download_video(VIDEO, tmp_path / "videos", dry_run=True)
    assert result["text"].startswith(f"Dry run: download https://www.youtube.com/watch?v={VIDEO}")
    assert not (tmp_path / "videos").exists()


def test_download_rejects_a_bad_video_and_bad_media(tmp_path):
    with pytest.raises(ValueError, match="11-character"):
        actions.download_video(f"https://example.com/watch?v={VIDEO}", tmp_path, dry_run=True)
    with pytest.raises(ValueError, match="audio-format"):
        actions.download_video(VIDEO, tmp_path, dry_run=True, media={"audio_format": "mp3"})


def test_archived_video_is_not_downloaded_again(tmp_path):
    (tmp_path / ".youtube3-download-archive.txt").write_text(f"youtube {VIDEO}\n", encoding="utf-8")
    result = actions.download_video(VIDEO, tmp_path)
    assert result["text"].startswith(f"Already downloaded: Skip https://www.youtube.com/watch?v={VIDEO}")


def test_playlist_preview_then_download(tmp_path, monkeypatch):
    plan = ytd.PlaylistPlan(
        "https://www.youtube.com/playlist?list=PL1234567890", "Demo", tmp_path,
        tmp_path / ".youtube3-download-archive.txt",
        (ytd.PlaylistEntry(1, VIDEO, "Me at the zoo", None), ytd.PlaylistEntry(2, None, "Gone", "unavailable")),
        ytd.MediaOptions(), ytd.TransferOptions(), ytd.AccessOptions())
    monkeypatch.setattr(actions.ytd, "preview_playlist", lambda *args, **kwargs: plan)
    preview = actions.preview_playlist("PL1234567890", tmp_path, quality="720")
    assert "1 to download, 1 skipped" in preview["text"]
    assert [row["action"] for row in preview["table"]["rows"]] == ["download", "skip: unavailable"]
    (spec,) = preview["buttons"]
    assert spec["action"] == "download_playlist"

    captured = {}

    def fake_batch(frozen, *, quality=None, continue_on_error=False, report=None):
        captured.update(plan=frozen, quality=quality, continue_on_error=continue_on_error, report=report)
        return BatchResult(tuple(BatchEntry(entry.position, entry.video_id, entry.title, "downloaded")
                                 for entry in frozen.entries))

    monkeypatch.setattr(actions, "download_batch", fake_batch)
    result = actions.download_playlist(spec["params"], continue_on_error=True)
    assert captured["plan"].entries == plan.entries
    assert captured["quality"] == 720 and captured["continue_on_error"] is True
    assert captured["report"].parent == tmp_path / ".youtube3-reports" and not captured["report"].exists()
    assert "2 downloaded" in result["text"]


def test_single_video_subtitle_preview(tmp_path):
    preview = actions.preview_subtitles(tmp_path, "de, en", video=f"https://youtu.be/{VIDEO}")
    assert preview["table"]["rows"] == [{"video_id": VIDEO, "date": ""}]
    (spec,) = preview["buttons"]
    assert spec["label"] == "Download 2 subtitle tracks"
    assert spec["params"]["plan"]["languages"] == ["de", "en"]


def test_subtitle_download_rebuilds_the_plan(tmp_path, monkeypatch):
    captured = {}

    def fake_batch(plan, *, continue_on_error=False, report=None):
        captured.update(plan=plan, continue_on_error=continue_on_error, report=report)
        return SubtitleBatchResult((ytd.SubtitleResult(VIDEO, "de", "saved", tmp_path / f"{VIDEO}.de.vtt"),))

    monkeypatch.setattr(actions, "download_subtitle_batch", fake_batch)
    plan = {"video_ids": [VIDEO], "dates": [None], "source": "Single video", "output": str(tmp_path),
            "languages": ["de"], "auto_subtitles": False,
            "transfer": {"limit_rate": None, "retries": None, "fragment_retries": None, "sleep_interval": 5}}
    result = actions.download_subtitles(plan)
    assert captured["plan"].video_ids == (VIDEO,)
    assert captured["plan"].transfer.sleep_interval == 5
    assert result["table"]["rows"] == [{"video_id": VIDEO, "language": "de", "status": "saved",
                                        "file": f"{VIDEO}.de.vtt"}]


def test_subtitle_preview_needs_its_source(tmp_path):
    with pytest.raises(ValueError, match="Enter a video URL or ID"):
        actions.preview_subtitles(tmp_path, "de", source="video")
    with pytest.raises(ValueError, match="unknown subtitle source"):
        actions.preview_subtitles(tmp_path, "de", source="everything")


def test_account_actions_need_a_profile_and_secrets(tmp_path):
    with pytest.raises(ValueError, match="Choose a channel profile"):
        actions.whoami("", str(tmp_path / "client_secrets.json"))
    with pytest.raises(ValueError, match="no OAuth client secrets"):
        actions.whoami("diego", str(tmp_path / "client_secrets.json"))


class FakeClient:
    def iterate_liked_videos(self):
        yield {"video_id": VIDEO, "item_id": "item", "title": "Me at the zoo", "channel_id": "UC4QZ2sQAJ8y3GkM2vL6qXRA",
               "channel_title": "jawed", "liked_at": "2026-01-01T00:00:00Z", "published_at": "2005-04-23T20:31:54Z",
               "thumbnail": None, "available": True}


def test_export_likes_names_the_file_after_the_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "_client", lambda secrets, profile: FakeClient())
    result = actions.export_likes("diego", "unused", tmp_path)
    assert (tmp_path / "liked-diego.json").is_file()
    assert "1 liked video saved" in result["text"]
    assert result["buttons"][0]["params"] == {"export": str(tmp_path / "liked-diego.json")}
    built = actions.build_page(result["buttons"][0]["params"]["export"])
    assert (tmp_path / "liked-diego.html").is_file()
    assert built["page"] == str(tmp_path / "liked-diego.html")


def test_install_secrets_copies_once(tmp_path):
    source = tmp_path / "downloaded.json"
    source.write_text('{"installed": {"client_id": "x"}}', encoding="utf-8")
    target = tmp_path / "config" / "client_secrets.json"
    actions.install_secrets(str(source), str(target))
    assert target.read_text(encoding="utf-8") == '{"installed": {"client_id": "x"}}'
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="already exists"):
        actions.install_secrets(str(source), str(target))
    actions.install_secrets(str(source), str(target), overwrite=True)


def test_titles_name_the_job():
    assert actions.describe("download_video", {"video": VIDEO, "dry_run": True}) == f"Preview video {VIDEO}"
    plan = {"title": "Demo", "entries": [{"skip_reason": "archived"}, {}]}
    assert actions.describe("download_playlist", {"plan": plan}) == "Download playlist: Demo"
    assert actions.progress_total("download_playlist", {"plan": plan}) == 1
    assert actions.progress_total("formats", {"video": VIDEO}) is None


def test_status_lists_profiles_and_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(actions.profiles, "list_profiles", lambda: [{"name": "diego", "id": "UC1", "title": "Diego"}])
    status = actions.status(tmp_path / "client_secrets.json")
    assert status["secrets"] == {"path": str(tmp_path / "client_secrets.json"), "installed": False}
    assert status["profiles"][0]["name"] == "diego"
    assert set(status["tools"]) == {"yt_dlp", "ffmpeg", "ffprobe", "js_runtime"}
