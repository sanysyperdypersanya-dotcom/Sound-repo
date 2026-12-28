from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import FakeSoundCloud, offline_opener
from sound2mp3.config import Settings
from sound2mp3.convert import find_ffmpeg
from sound2mp3.errors import Cancelled, Notice, UserError
from sound2mp3.pipeline import Pipeline
from sound2mp3.providers import INVALID_MESSAGE
from sound2mp3.soundcloud import SoundCloud, SoundCloudAuthRequired, SoundCloudUnavailable


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("Не дочекалися потрібного стану за відведений час")


def probe(ffmpeg: str, path: Path) -> str:
    result = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True)
    return result.stderr.decode("utf-8", "replace")


@pytest.fixture
def out_dir(settings: Settings) -> Path:
    return settings.output_dir


# ------------------------------------------------------------------ перевірка посилань


def test_invalid_link_is_rejected_immediately(settings: Settings) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    response = pipeline.start("це взагалі не посилання")
    assert response == {"accepted": False, "kind": "invalid", "message": INVALID_MESSAGE}
    assert pipeline.status() == {"state": "idle"}


@pytest.mark.parametrize(
    ("url", "service"),
    [
        ("https://open.spotify.com/track/abc", "Spotify"),
        ("https://music.youtube.com/watch?v=abc", "YouTube Music"),
        ("https://www.youtube.com/watch?v=abc", "YouTube"),
    ],
)
def test_streaming_services_get_honest_notice(settings: Settings, url: str, service: str) -> None:
    fake = FakeSoundCloud()
    pipeline = Pipeline(settings, fake)
    response = pipeline.start(url)
    assert response["accepted"] is False
    assert response["kind"] == "notice"
    assert f"{service} не дає завантажити аудіо." in response["message"]
    assert "пряме посилання на аудіофайл" in response["message"]
    assert fake.resolved == []
    assert not settings.output_dir.exists()


# ------------------------------------------------------------------ прямі посилання


def test_direct_wav_is_downloaded_and_converted(settings: Settings, fixture_server, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    response = pipeline.start(fixture_server.url("/files/My%20Track.wav"))
    assert response == {"accepted": True}

    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["title"] == "My Track"
    assert final["file_name"] == "My Track.mp3"
    saved = out_dir / "My Track.mp3"
    assert Path(final["path"]) == saved
    assert saved.is_file()
    assert final["reencoded"] is True
    assert final["quality"] == "MP3 · 320 kbps"
    assert final["size_bytes"] == saved.stat().st_size > 1000
    assert Path(final["folder"]) == out_dir
    assert final["folder_display"]
    assert [p.name for p in out_dir.iterdir()] == ["My Track.mp3"]

    info = probe(find_ffmpeg(), saved)
    assert "Audio: mp3" in info
    assert "320 kb/s" in info


def test_redirect_uses_final_url_for_name(settings: Settings, fixture_server, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/redirect/My%20Track.wav")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["file_name"] == "My Track.mp3"
    assert final["title"] == "My Track"


def test_content_disposition_unicode_name_collision_and_flac_tags(
    media, fixture_server, settings: Settings, out_dir: Path
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = out_dir / "Пісня.mp3"
    existing.write_bytes(b"old file must survive")

    pipeline = Pipeline(settings, FakeSoundCloud())
    url = fixture_server.base + "/download?file=tagged.flac&name=" + "%D0%9F%D1%96%D1%81%D0%BD%D1%8F.flac"
    assert pipeline.start(url) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["title"] == "Пісня"
    assert final["file_name"] == "Пісня (2).mp3"
    assert final["reencoded"] is True
    saved = out_dir / "Пісня (2).mp3"
    assert saved.is_file()
    assert existing.read_bytes() == b"old file must survive"

    info = probe(find_ffmpeg(), saved)
    assert "Audio: mp3" in info and "320 kb/s" in info
    assert "title           : Тестова назва" in info
    assert "artist          : Тестовий виконавець" in info
    assert "album           : Тестовий альбом" in info
    assert sorted(p.name for p in out_dir.iterdir()) == ["Пісня (2).mp3", "Пісня.mp3"]


def test_unicode_url_filename(settings: Settings, fixture_server, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/files/Пісня.wav")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["title"] == "Пісня"
    assert (out_dir / "Пісня.mp3").is_file()


def test_already_mp3_is_saved_without_reencoding(media, fixture_server, settings: Settings, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/files/fake.mp3")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["file_name"] == "fake.mp3"
    assert final["reencoded"] is False
    assert final["quality"] == "MP3 · без перекодування"
    saved = out_dir / "fake.mp3"
    assert saved.read_bytes() == media["fake_mp3"].read_bytes()


def test_generic_octet_stream_mp3_with_extension_is_passthrough(
    media, fixture_server, settings: Settings, out_dir: Path
) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/raw/fake.mp3")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["reencoded"] is False
    assert (out_dir / "fake.mp3").read_bytes() == media["fake_mp3"].read_bytes()


@pytest.mark.parametrize("path", ["/html", "/json", "/raw/page.html"])
def test_non_audio_links_produce_notice(settings: Settings, fixture_server, out_dir: Path, path: str) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url(path)) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "notice", final
    assert final["message"] == "За посиланням немає аудіофайлу. Перевірте, що воно веде прямо на файл."
    assert not out_dir.exists() or not any(out_dir.iterdir())


def test_404_becomes_retryable_error(settings: Settings, fixture_server, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/404")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "error", final
    assert final["title"] == "Не вдалося завантажити файл"
    assert "404" in final["message"]
    assert final["details"].startswith("HTTP 404")
    assert final["retry"] is True
    assert not out_dir.exists() or not any(out_dir.iterdir())


def test_corrupt_mp3_fails_conversion_with_details(settings: Settings, fixture_server, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/raw/bad.mp3")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "error", final
    assert final["title"] == "Не вдалося конвертувати файл"
    assert final["details"]
    assert final["retry"] is True
    assert not any(out_dir.iterdir())


# ------------------------------------------------------------------ локальні файли


def test_local_wav_is_converted_to_mp3_320(settings: Settings, media, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    response = pipeline.start(str(media["my_track"]))
    assert response == {"accepted": True}

    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["title"] == "My Track"
    assert final["file_name"] == "My Track.mp3"
    saved = out_dir / "My Track.mp3"
    assert Path(final["path"]) == saved and saved.is_file()
    assert final["quality"] == "MP3 · 320 kbps" and final["reencoded"] is True
    assert final["size_bytes"] == saved.stat().st_size > 1000
    assert final["folder_display"]
    info = probe(find_ffmpeg(), saved)
    assert "Audio: mp3" in info and "320 kb/s" in info
    assert media["my_track"].is_file(), "оригінал не має зникати"
    assert [p.name for p in out_dir.iterdir()] == ["My Track.mp3"]


def test_local_flac_tags_survive_conversion(settings: Settings, media, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(str(media["tagged_flac"])) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["file_name"] == "tagged.mp3"
    saved = out_dir / "tagged.mp3"
    info = probe(find_ffmpeg(), saved)
    assert "Audio: mp3" in info and "320 kb/s" in info
    assert "title           : Тестова назва" in info
    assert "artist          : Тестовий виконавець" in info
    assert "album           : Тестовий альбом" in info


def test_local_mp3_is_copied_without_reencoding(settings: Settings, media, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(str(media["fake_mp3"])) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["file_name"] == "fake.mp3"
    assert final["reencoded"] is False
    assert final["quality"] == "MP3 · без перекодування"
    assert (out_dir / "fake.mp3").read_bytes() == media["fake_mp3"].read_bytes()


def test_local_mp3_in_output_folder_gets_numbered_copy(settings: Settings, media, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    source = out_dir / "Пісня.mp3"
    original = media["fake_mp3"].read_bytes()
    source.write_bytes(original)

    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(str(source)) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["file_name"] == "Пісня (2).mp3"
    assert source.read_bytes() == original, "джерело в теці виводу не перезаписується"
    assert (out_dir / "Пісня (2).mp3").read_bytes() == original


def test_local_path_quoted_like_copy_as_path(settings: Settings, media, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(f'"{media["pisnya"]}"') == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["title"] == "Пісня"
    assert final["file_name"] == "Пісня.mp3"


def test_local_file_url_is_accepted(settings: Settings, media, out_dir: Path) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(media["sine"].resolve().as_uri()) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["file_name"] == "sine.mp3"


@pytest.mark.parametrize(
    ("name", "content", "fragment"),
    [
        ("nope.wav", None, "не знайдено"),
        ("folder.wav", "DIR", "тека"),
        ("notes.txt", b"hello", "не аудіофайл"),
        ("empty.wav", b"", "порожній"),
    ],
)
def test_local_precheck_errors_are_field_errors(
    settings: Settings, tmp_path: Path, name: str, content, fragment: str
) -> None:
    target = tmp_path / name
    if content == "DIR":
        target.mkdir()
    elif content is not None:
        target.write_bytes(content)

    pipeline = Pipeline(settings, FakeSoundCloud())
    response = pipeline.start(str(target))
    assert response["accepted"] is False and response["kind"] == "invalid"
    assert fragment in response["message"].lower()
    assert pipeline.status() == {"state": "idle"}
    assert not settings.output_dir.exists()


def test_local_precheck_rejects_too_big_file(settings: Settings, media, monkeypatch) -> None:
    monkeypatch.setattr("sound2mp3.pipeline.MAX_BYTES", 10)
    pipeline = Pipeline(settings, FakeSoundCloud())
    response = pipeline.start(str(media["sine"]))
    assert response["accepted"] is False and response["kind"] == "invalid"
    assert "завеликий" in response["message"]
    assert pipeline.status() == {"state": "idle"}


def test_local_file_vanished_before_encoding_is_read_error(
    settings: Settings, media, out_dir: Path, tmp_path: Path, monkeypatch
) -> None:
    # Копія в tmp_path, а не спільний файл фікстур: інші тести ще користуються оригіналом.
    source = tmp_path / "sine.wav"
    shutil.copyfile(media["sine"], source)
    pipeline = Pipeline(settings, FakeSoundCloud())
    real_precheck = Pipeline._local_precheck

    def precheck_then_remove(path_str: str):
        result = real_precheck(path_str)
        Path(path_str).unlink(missing_ok=True)
        return result

    monkeypatch.setattr(Pipeline, "_local_precheck", staticmethod(precheck_then_remove))
    assert pipeline.start(str(source)) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "error", final
    assert final["title"] == "Не вдалося прочитати файл"
    assert "не знайдено" in final["message"]
    assert not out_dir.exists() or not any(out_dir.iterdir())


# ------------------------------------------------------------------ скасування й черга


def test_cancel_during_download_cleans_temp_and_output(
    settings: Settings, fixture_server, out_dir: Path, tmp_path: Path, monkeypatch
) -> None:
    work = tmp_path / "job-temp"
    monkeypatch.setattr(
        "sound2mp3.pipeline.tempfile.mkdtemp",
        lambda **kwargs: (work.mkdir(exist_ok=True), str(work))[1],
    )
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/slow.wav")) == {"accepted": True}
    wait_until(
        lambda: (s := pipeline.status()).get("phase") == "downloading" and s.get("percent") is not None,
        timeout=10,
    )

    assert pipeline.cancel() is True
    final = pipeline.wait(timeout=10)
    assert final == {"state": "idle", "cancelled": True}
    assert not out_dir.exists() or not any(out_dir.iterdir())
    assert not work.exists()
    assert pipeline.cancel() is False


def test_second_start_while_busy_is_rejected(settings: Settings, fixture_server) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud())
    assert pipeline.start(fixture_server.url("/slow.wav")) == {"accepted": True}
    wait_until(lambda: pipeline.status().get("phase") == "downloading")
    assert pipeline.start(fixture_server.url("/files/sine.wav")) == {"accepted": False, "kind": "busy"}
    assert pipeline.cancel() is True
    final = pipeline.wait(timeout=10)
    assert final == {"state": "idle", "cancelled": True}


def test_cancel_during_conversion_removes_partial(settings: Settings, fixture_server, out_dir: Path) -> None:
    started: list[dict] = []

    def fake_encode(src, dst, *, cancel, metadata=None, ffmpeg=None):
        dst.write_bytes(b"partial mp3 data")
        started.append({"src": src, "dst": dst, "metadata": metadata})
        cancel.wait(timeout=10)
        raise Cancelled()

    pipeline = Pipeline(settings, FakeSoundCloud(), encode=fake_encode)
    assert pipeline.start(fixture_server.url("/files/sine.wav")) == {"accepted": True}
    wait_until(lambda: pipeline.status().get("phase") == "converting")
    assert started and started[0]["dst"].name.endswith(".part.mp3")
    assert pipeline.cancel() is True
    final = pipeline.wait(timeout=10)
    assert final == {"state": "idle", "cancelled": True}
    assert not any(out_dir.iterdir())


def test_encode_error_removes_partial_and_returns_error(settings: Settings, fixture_server, out_dir: Path) -> None:
    def failing_encode(src, dst, *, cancel, metadata=None, ffmpeg=None):
        dst.write_bytes(b"partial mp3 data")
        raise UserError("Збій кодування", title="Не вдалося конвертувати файл", details="stack")

    pipeline = Pipeline(settings, FakeSoundCloud(), encode=failing_encode)
    assert pipeline.start(fixture_server.url("/files/sine.wav")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "error"
    assert final["message"] == "Збій кодування"
    assert final["details"] == "stack"
    assert final["retry"] is True
    assert not any(out_dir.iterdir())


def test_unexpected_exception_becomes_generic_error(settings: Settings, fixture_server, out_dir: Path) -> None:
    def exploding_encode(src, dst, *, cancel, metadata=None, ffmpeg=None):
        dst.write_bytes(b"partial")
        raise RuntimeError("kaboom")

    pipeline = Pipeline(settings, FakeSoundCloud(), encode=exploding_encode)
    assert pipeline.start(fixture_server.url("/files/sine.wav")) == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "error"
    assert final["title"] == "Не вдалося"
    assert final["message"] == "Щось пішло не так. Спробуйте ще раз."
    assert "RuntimeError: kaboom" in final["details"]
    assert final["retry"] is True
    assert not any(out_dir.iterdir())


# ------------------------------------------------------------------ SoundCloud


def _sc_settings(tmp_path: Path) -> Settings:
    return Settings(
        output_dir=tmp_path / "out",
        settings_file=tmp_path / "settings.json",
        soundcloud_client_id="cid",
        soundcloud_client_secret="secret",
    )


def test_soundcloud_not_configured_returns_notice(tmp_path: Path) -> None:
    settings = Settings(output_dir=tmp_path / "out", settings_file=tmp_path / "settings.json")
    sc = SoundCloud(settings, token_path=tmp_path / "token.json", opener=offline_opener)
    pipeline = Pipeline(settings, sc)
    response = pipeline.start("https://soundcloud.com/artist/track")
    assert response["accepted"] is False and response["kind"] == "notice"
    assert response["title"] == "SoundCloud не підключено"
    # Заголовок уже каже «не підключено» — у тексті не повторюємо це вдруге.
    assert response["message"].startswith("Додайте ключі застосунку")
    assert "не підключено" not in response["message"]
    assert ".env" in response["message"]
    assert "аудіофайл" in response["message"]


@pytest.mark.parametrize(
    "url",
    [
        "https://soundcloud.com/discover/sets/charts-top:all-music",
        "https://soundcloud.com/artist/sets/playlist",
        "https://soundcloud.com/artist",
        "https://soundcloud.com/you/likes",
    ],
)
def test_soundcloud_non_track_page_is_explained_before_keys_or_login(tmp_path: Path, url: str) -> None:
    # Без ключів: причина — «це не трек», а не «не підключено».
    settings = Settings(output_dir=tmp_path / "out", settings_file=tmp_path / "settings.json")
    pipeline = Pipeline(settings, SoundCloud(settings, token_path=tmp_path / "token.json", opener=offline_opener))
    response = pipeline.start(url)
    assert response["accepted"] is False and response["kind"] == "notice"
    assert response["title"] == "Це не окремий трек"
    assert "не підключено" not in response["message"]

    # З ключами, але без входу: причина та сама, а не «потрібно увійти».
    settings2 = _sc_settings(tmp_path)
    pipeline2 = Pipeline(settings2, SoundCloud(settings2, token_path=tmp_path / "missing-token.json", opener=offline_opener))
    response2 = pipeline2.start(url)
    assert response2["accepted"] is False and response2["kind"] == "notice"
    assert response2["title"] == "Це не окремий трек"


def test_soundcloud_disconnected_returns_notice(tmp_path: Path) -> None:
    settings = _sc_settings(tmp_path)
    sc = SoundCloud(settings, token_path=tmp_path / "missing-token.json", opener=offline_opener)
    pipeline = Pipeline(settings, sc)
    response = pipeline.start("https://soundcloud.com/artist/track")
    assert response["accepted"] is False and response["kind"] == "notice"
    assert response["title"] == "Потрібно увійти в SoundCloud"
    assert "«Увійти»" in response["message"]


def test_soundcloud_login_pending_returns_notice(settings: Settings) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud(state="pending"))
    response = pipeline.start("https://soundcloud.com/artist/track")
    assert response["accepted"] is False and response["kind"] == "notice"
    assert response["title"] == "Вхід ще не завершено"


# ----------------------------------------------- короткі посилання й публічні дані треку


def test_short_link_to_track_explains_author_disabled_downloads_without_keys(settings: Settings) -> None:
    fake = FakeSoundCloud(
        state="not_configured",
        short_target="https://soundcloud.com/iayzeofficial/fuck-iayze-the-odyssey-p?si=1",
        info={"title": "fuck iayze the odyssey p. willback", "artist": "Jace! (@iayze)", "download_allowed": False},
    )
    pipeline = Pipeline(settings, fake)
    response = pipeline.start("https://on.soundcloud.com/M2wbpfnfuA90k39BkI")
    assert response["accepted"] is False and response["kind"] == "notice"
    assert response["title"] == "Завантаження вимкнено"
    assert "«fuck iayze the odyssey p. willback» — Jace! (@iayze)" in response["message"]
    assert "вимкнув завантаження" in response["message"]
    assert "не підключено" not in response["message"].lower()
    # Публічну інформацію питали вже про розгорнуту адресу треку, а не про коротке посилання.
    assert fake.info_requests == ["https://soundcloud.com/iayzeofficial/fuck-iayze-the-odyssey-p?si=1"]
    assert fake.resolved == []
    assert pipeline.status() == {"state": "idle"}


def test_short_link_to_track_with_downloads_enabled_points_to_official_button(settings: Settings) -> None:
    fake = FakeSoundCloud(
        state="not_configured",
        short_target="https://soundcloud.com/artist/track",
        info={"title": "Пісня", "artist": "Виконавець", "download_allowed": True},
    )
    pipeline = Pipeline(settings, fake)
    response = pipeline.start("https://on.soundcloud.com/abc123")
    assert response["kind"] == "notice" and response["title"] == "SoundCloud не підключено"
    assert "«Пісня» — Виконавець" in response["message"]
    assert "Download file" in response["message"]
    assert "soundcloud.com" in response["message"] and ".env" in response["message"]


def test_short_link_with_unknown_download_flag_mentions_both_routes(settings: Settings) -> None:
    fake = FakeSoundCloud(
        state="not_configured",
        short_target="https://soundcloud.com/artist/track",
        info={"title": "Пісня", "artist": "", "download_allowed": None},
    )
    response = Pipeline(settings, fake).start("https://on.soundcloud.com/abc123")
    assert response["title"] == "SoundCloud не підключено"
    assert "«Пісня»" in response["message"]
    assert "Download file" in response["message"] and ".env" in response["message"]


@pytest.mark.parametrize(
    "target",
    [
        "https://soundcloud.com/discover/sets/charts-top:all-music",
        "https://soundcloud.com/artist/sets/playlist",
        "https://soundcloud.com/artist",
    ],
)
def test_short_link_to_non_track_page_is_explained(settings: Settings, target: str) -> None:
    fake = FakeSoundCloud(state="not_configured", short_target=target, info={"title": "X", "download_allowed": True})
    response = Pipeline(settings, fake).start("https://on.soundcloud.com/abc123")
    assert response["accepted"] is False and response["kind"] == "notice"
    assert response["title"] == "Це не окремий трек"
    assert fake.info_requests == [], "для не-треків публічні дані не питаємо"


def test_short_link_expansion_failure_falls_back_to_generic_notice(settings: Settings) -> None:
    fake = FakeSoundCloud(state="not_configured", short_target=None, info=None)
    response = Pipeline(settings, fake).start("https://on.soundcloud.com/abc123")
    assert response["kind"] == "notice" and response["title"] == "SoundCloud не підключено"
    assert response["message"].startswith("Додайте ключі застосунку")
    assert fake.info_requests == []


def test_short_link_with_keys_but_logged_out_still_reports_disabled_downloads(tmp_path: Path) -> None:
    settings = _sc_settings(tmp_path)
    fake = FakeSoundCloud(
        state="disconnected",
        short_target="https://soundcloud.com/artist/track",
        info={"title": "Пісня", "artist": "Виконавець", "download_allowed": False},
    )
    response = Pipeline(settings, fake).start("https://on.soundcloud.com/abc123")
    assert response["title"] == "Завантаження вимкнено"
    assert "«Пісня» — Виконавець" in response["message"]


def test_short_link_with_keys_logged_out_and_allowed_downloads_asks_to_log_in(tmp_path: Path) -> None:
    settings = _sc_settings(tmp_path)
    fake = FakeSoundCloud(
        state="disconnected",
        short_target="https://soundcloud.com/artist/track",
        info={"title": "Пісня", "artist": "Виконавець", "download_allowed": True},
    )
    response = Pipeline(settings, fake).start("https://on.soundcloud.com/abc123")
    assert response["title"] == "Потрібно увійти в SoundCloud"
    assert "«Увійти»" in response["message"]


def test_public_track_info_is_not_asked_when_connected(settings: Settings) -> None:
    fake = FakeSoundCloud(state="connected", info={"title": "X", "artist": "", "download_allowed": False})
    pipeline = Pipeline(settings, fake)
    assert pipeline.start("https://soundcloud.com/artist/track") == {"accepted": True}
    pipeline.cancel()
    pipeline.wait(timeout=10)
    assert fake.info_requests == []


def _track(fixture_server, **overrides) -> dict:
    data = {
        "kind": "track",
        "id": 1,
        "title": "Пісня",
        "artist": "Виконавець",
        "display_title": "Виконавець — Пісня",
        "downloadable": True,
        "download_url": fixture_server.url("/sc-track"),
        "duration": 60000,
    }
    data.update(overrides)
    return data


def test_soundcloud_downloadable_track_is_saved_with_tags(
    fixture_server, settings: Settings, out_dir: Path
) -> None:
    fixture_server.records.clear()
    fake = FakeSoundCloud(_track(fixture_server))
    pipeline = Pipeline(settings, fake)
    assert pipeline.start("https://soundcloud.com/artist/track") == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "done", final
    assert final["title"] == "Виконавець — Пісня"
    assert final["file_name"] == "Виконавець — Пісня.mp3"
    assert final["reencoded"] is True
    assert final["quality"] == "MP3 · 320 kbps"
    saved = out_dir / "Виконавець — Пісня.mp3"
    assert saved.is_file()
    assert fake.resolved == ["https://soundcloud.com/artist/track"]
    assert fake.auth_calls == 1

    info = probe(find_ffmpeg(), saved)
    assert "title           : Пісня" in info
    assert "artist          : Виконавець" in info
    assert "320 kb/s" in info

    first = fixture_server.records_for("sc-track")
    second = fixture_server.records_for("sc-file.wav")
    assert first and first[-1][1] == "OAuth test-token"
    assert second and second[-1][1] is None, "заголовок Authorization не має текти на CDN після редіректу"


def test_soundcloud_download_disabled_is_notice(fixture_server, settings: Settings, out_dir: Path) -> None:
    fake = FakeSoundCloud(_track(fixture_server, downloadable=False))
    pipeline = Pipeline(settings, fake)
    assert pipeline.start("https://soundcloud.com/artist/track") == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "notice", final
    assert final["title"] == "Завантаження вимкнено"
    assert final["message"] == "Автор вимкнув завантаження для цього треку. Спробуйте інше посилання."
    assert fake.auth_calls == 0
    assert not out_dir.exists() or not any(out_dir.iterdir())


def test_soundcloud_missing_download_url_is_notice(fixture_server, settings: Settings) -> None:
    fake = FakeSoundCloud(_track(fixture_server, downloadable=True, download_url=None))
    pipeline = Pipeline(settings, fake)
    assert pipeline.start("https://soundcloud.com/artist/track") == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == "notice"
    assert final["title"] == "Завантаження вимкнено"


@pytest.mark.parametrize(
    ("exception", "expected_state", "title"),
    [
        (
            Notice("Це набір треків", "Це набір треків. Вставте посилання на окремий трек."),
            "notice",
            "Це набір треків",
        ),
        (SoundCloudAuthRequired(), "notice", "Потрібно увійти в SoundCloud"),
        (SoundCloudUnavailable("timeout"), "error", "Не вдалося отримати трек"),
    ],
)
def test_soundcloud_resolve_failures_map_to_ui_states(
    settings: Settings, exception: BaseException, expected_state: str, title: str
) -> None:
    pipeline = Pipeline(settings, FakeSoundCloud(exception))
    assert pipeline.start("https://soundcloud.com/artist/playlist") == {"accepted": True}
    final = pipeline.wait(timeout=30)
    assert final["state"] == expected_state, final
    assert final["title"] == title
    if expected_state == "error":
        assert final["message"] == "SoundCloud зараз недоступний. Перевірте інтернет і спробуйте ще раз."
        assert final["details"] == "timeout"
        assert final["retry"] is True
    else:
        assert final["message"]
