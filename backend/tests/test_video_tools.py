import sys

from investos.services import video_tools


def test_the_included_downloader_runs_through_prophets_interpreter(monkeypatch):
    monkeypatch.setattr(video_tools.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(video_tools.shutil, "which", lambda name: None)

    assert video_tools.downloader_command("yt-dlp") == [sys.executable, "-m", "yt_dlp"]
    assert video_tools.downloader_command("") == [sys.executable, "-m", "yt_dlp"]


def test_another_downloader_is_found_on_the_path(monkeypatch):
    monkeypatch.setattr(video_tools.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(video_tools.shutil, "which", lambda name: f"/tools/{name}")

    assert video_tools.downloader_command("custom-dl") == ["/tools/custom-dl"]


def test_without_the_package_the_path_is_used_and_absence_is_none(monkeypatch):
    monkeypatch.setattr(video_tools.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(video_tools.shutil, "which", lambda name: None)

    assert video_tools.downloader_command("yt-dlp") is None
