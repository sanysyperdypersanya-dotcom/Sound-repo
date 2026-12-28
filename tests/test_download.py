from __future__ import annotations

import socket
import threading
from pathlib import Path

import pytest

from sound2mp3.download import MAX_BYTES, stream_to_file
from sound2mp3.errors import Cancelled, UserError


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_download_audio_with_progress(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "download.bin"
    progress: list[tuple[int, int | None]] = []
    accepted: list[tuple[str, str]] = []

    def accept(content_type, headers, final_url):
        accepted.append((content_type, final_url))

    result = stream_to_file(
        fixture_server.url("/files/sine.wav"), dest, cancel=threading.Event(),
        accept=accept, on_progress=lambda done, total: progress.append((done, total)),
    )

    assert result.content_type == "audio/wav"
    assert result.total_bytes == dest.stat().st_size > 1000
    assert result.total_bytes == result.content_length
    assert accepted and accepted[0][0] == "audio/wav"
    assert progress and progress[-1] == (result.total_bytes, result.total_bytes)
    assert dest.read_bytes()[:4] == b"RIFF"


def test_download_without_content_length_reports_unknown_total(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "download.bin"
    progress: list[tuple[int, int | None]] = []
    result = stream_to_file(
        fixture_server.url("/no-length.wav"), dest, cancel=threading.Event(),
        accept=lambda *a: None, on_progress=lambda done, total: progress.append((done, total)),
    )
    assert result.content_length is None
    assert result.total_bytes > 1000
    assert progress and all(total is None for _, total in progress)


def test_download_follows_redirects_and_reports_final_url(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "download.bin"
    seen: list[str] = []
    result = stream_to_file(
        fixture_server.url("/redirect/My%20Track.wav"), dest, cancel=threading.Event(),
        accept=lambda ctype, headers, final_url: seen.append(final_url),
    )
    assert result.content_type == "audio/wav"
    assert seen and seen[0].endswith("/files/My%20Track.wav")
    assert result.final_url.endswith("/files/My%20Track.wav")


def test_download_strips_auth_header_after_redirect(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "download.bin"
    fixture_server.records.clear()
    result = stream_to_file(
        fixture_server.url("/redirect-auth"), dest, cancel=threading.Event(),
        accept=lambda *a: None,
        headers={"Authorization": "OAuth test-token"},
        strip_auth_on_redirect=True,
    )
    assert result.content_type == "audio/wav"
    first = fixture_server.records_for("auth-redirect")
    target = fixture_server.records_for("auth-target")
    assert first and first[-1][1] == "OAuth test-token"
    assert target and target[-1][1] is None


def test_download_keeps_auth_header_when_not_stripping(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "download.bin"
    fixture_server.records.clear()
    stream_to_file(
        fixture_server.url("/redirect-auth"), dest, cancel=threading.Event(),
        accept=lambda *a: None,
        headers={"Authorization": "OAuth test-token"},
        strip_auth_on_redirect=False,
    )
    assert fixture_server.records_for("auth-target")[-1][1] == "OAuth test-token"


def test_accept_callback_can_reject_content(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "download.bin"

    def reject(*_args):
        raise UserError("not audio", title="Не те")

    with pytest.raises(UserError, match="not audio"):
        stream_to_file(fixture_server.url("/html"), dest, cancel=threading.Event(), accept=reject)
    assert not dest.exists()
    assert fixture_server.url("/html").startswith("http://127.0.0.1:")


@pytest.mark.parametrize(
    ("path", "fragment"),
    [
        ("/404", "404"),
        ("/403", "403"),
        ("/500", "500"),
    ],
)
def test_http_errors_become_user_errors(fixture_server, tmp_path: Path, path: str, fragment: str) -> None:
    with pytest.raises(UserError) as excinfo:
        stream_to_file(
            fixture_server.url(path), tmp_path / "x.bin", cancel=threading.Event(), accept=lambda *a: None,
        )
    assert excinfo.value.title == "Не вдалося завантажити файл"
    assert fragment in excinfo.value.message
    assert excinfo.value.details.startswith("HTTP ")


def test_network_error_message(tmp_path: Path) -> None:
    port = _free_port()
    with pytest.raises(UserError) as excinfo:
        stream_to_file(
            f"http://127.0.0.1:{port}/song.wav", tmp_path / "x.bin",
            cancel=threading.Event(), accept=lambda *a: None, timeout=2.0,
        )
    assert excinfo.value.title == "Не вдалося завантажити файл"
    assert excinfo.value.message == "Не вдалося завантажити файл. Перевірте інтернет і спробуйте ще раз."
    assert excinfo.value.details


def test_empty_response_is_rejected(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "empty.bin"
    with pytest.raises(UserError) as excinfo:
        stream_to_file(fixture_server.url("/empty.wav"), dest, cancel=threading.Event(), accept=lambda *a: None)
    assert "порожній файл" in excinfo.value.message
    assert dest.exists() and dest.stat().st_size == 0


def test_max_bytes_from_content_length(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "big.bin"
    with pytest.raises(UserError) as excinfo:
        stream_to_file(
            fixture_server.url("/files/sine.wav"), dest, cancel=threading.Event(), accept=lambda *a: None,
            max_bytes=100,
        )
    assert "завеликий" in excinfo.value.message
    assert not dest.exists()
    assert MAX_BYTES == 500 * 1024 * 1024


def test_max_bytes_while_streaming_without_length(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "big.bin"
    with pytest.raises(UserError) as excinfo:
        stream_to_file(
            fixture_server.url("/no-length.wav"), dest, cancel=threading.Event(), accept=lambda *a: None,
            max_bytes=1000,
        )
    assert "завеликий" in excinfo.value.message


def test_cancel_during_download_raises_and_stops(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "slow.bin"
    cancel = threading.Event()
    progress: list[tuple[int, int | None]] = []

    def on_progress(done: int, total: int | None) -> None:
        progress.append((done, total))
        cancel.set()

    with pytest.raises(Cancelled):
        stream_to_file(
            fixture_server.url("/slow.wav"), dest, cancel=cancel, accept=lambda *a: None, on_progress=on_progress,
        )
    assert progress, "прогрес має бути до скасування"
    assert progress[0][1] is not None and progress[0][1] > progress[0][0]
    size_at_cancel = dest.stat().st_size
    assert size_at_cancel < progress[0][1]


def test_already_cancelled_download_never_opens_file(fixture_server, tmp_path: Path) -> None:
    dest = tmp_path / "never.bin"
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        stream_to_file(fixture_server.url("/files/sine.wav"), dest, cancel=cancel, accept=lambda *a: None)
    assert not dest.exists()
