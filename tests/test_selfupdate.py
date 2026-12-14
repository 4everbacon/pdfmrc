import hashlib
import http.server
import json
import threading
import zipfile
from pathlib import Path

import pytest

from pdfmrc import selfupdate, updates

VERSION = "9.9.9"


def release_json(digest="sha256:" + "ab" * 32, name=None):
    return json.dumps({
        "tag_name": f"v{VERSION}", "html_url": "https://github.com/x/y/releases/tag/v9.9.9", "body": "нове",
        "assets": [
            {"name": "notes.txt", "browser_download_url": "https://example.com/n", "size": 1},
            {"name": name or updates.asset_name(VERSION), "size": 1234, "digest": digest,
             "browser_download_url": f"{updates.DOWNLOADS}v{VERSION}/{updates.asset_name(VERSION)}"},
        ]}).encode()


def test_parse_release_picks_windows_archive():
    r = updates.parse_release(release_json())
    assert r.version == VERSION and r.asset_size == 1234 and r.digest == "ab" * 32
    assert r.asset_url.endswith(updates.asset_name(VERSION))


def test_release_without_archive_cannot_self_update(tmp_path):
    r = updates.parse_release(release_json(name="other.zip"))
    assert r.asset_url == "" and r.digest == ""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / selfupdate.GUI_EXE).write_bytes(b"")
    assert "архіву" in selfupdate.why_not(r, tmp_path / "app")


def test_why_not_from_source():
    assert selfupdate.install_dir() is None
    assert selfupdate.why_not(updates.parse_release(release_json())) is not None


def test_why_not_ok(tmp_path):
    app = tmp_path / "Мої програми" / "pdfmrc"
    app.mkdir(parents=True)
    (app / selfupdate.GUI_EXE).write_bytes(b"")
    assert selfupdate.why_not(updates.parse_release(release_json()), app) is None


def test_only_github_downloads(monkeypatch):
    selfupdate.check_source(f"{updates.DOWNLOADS}v1/x.zip")
    for url in ("http://github.com/4everbacon/pdfmrc/releases/download/x", "https://evil.example/x.zip",
                "http://127.0.0.1:8000/x.zip"):
        with pytest.raises(selfupdate.UpdateFailed):
            selfupdate.check_source(url)
    monkeypatch.setenv("PDFMRC_UPDATE_API", "http://127.0.0.1:1/api")
    selfupdate.check_source("http://127.0.0.1:8000/x.zip")


def make_zip(path: Path, names: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in names.items():
            z.writestr(name, data)
    return path


GOOD = {"pdfmrc/pdfmrc-gui.exe": b"new gui", "pdfmrc/pdfmrc.exe": b"new cli",
        "pdfmrc/_internal/pdfmrc/presets.toml": b"[balanced]\n", "pdfmrc/presets.toml": b"[balanced]\n"}


@pytest.mark.parametrize("bad", ["../evil.txt", "pdfmrc/../../evil.txt", "C:/evil.txt", "/evil.txt",
                                 "other/pdfmrc-gui.exe", "pdfmrc\\..\\..\\evil.txt"])
def test_extract_rejects_paths_outside(tmp_path, bad):
    z = make_zip(tmp_path / "a.zip", {**GOOD, bad: b"x"})
    with pytest.raises(selfupdate.UpdateFailed):
        selfupdate.extract(z, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_extract_requires_program(tmp_path):
    z = make_zip(tmp_path / "a.zip", {"pdfmrc/readme.txt": b"x"})
    with pytest.raises(selfupdate.UpdateFailed):
        selfupdate.extract(z, tmp_path / "out")


def test_extract_backslash_names(tmp_path):
    z = make_zip(tmp_path / "a.zip", {k.replace("/", "\\"): v for k, v in GOOD.items()})
    new = selfupdate.extract(z, tmp_path / "out")
    assert (new / "pdfmrc-gui.exe").read_bytes() == b"new gui"
    assert (new / "_internal" / "pdfmrc" / "presets.toml").is_file()


@pytest.fixture
def server(tmp_path):
    """Локальний сервер, що віддає файли з tmp_path/www."""
    www = tmp_path / "www"
    www.mkdir()
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(www), **k)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.RequestHandlerClass.log_message = lambda *a: None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield www, f"http://127.0.0.1:{httpd.server_address[1]}/"
    httpd.shutdown()


def local_release(www, url, data: bytes, digest: str | None = None):
    (www / updates.asset_name(VERSION)).write_bytes(data)
    return updates.Release(VERSION, url, "", url + updates.asset_name(VERSION), len(data),
                           digest or hashlib.sha256(data).hexdigest())


def test_stage_downloads_checks_and_unpacks(tmp_path, server, monkeypatch):
    monkeypatch.setenv("PDFMRC_UPDATE_API", "http://127.0.0.1:1/api")
    www, url = server
    data = make_zip(tmp_path / "src.zip", GOOD).read_bytes()
    app = tmp_path / "Програми" / "pdfmrc"
    app.mkdir(parents=True)
    seen = []
    new = selfupdate.stage(local_release(www, url, data), lambda *a: seen.append(a), threading.Event(), app)
    assert new == app.parent / selfupdate.STAGING / "new" / "pdfmrc"
    assert (new / "pdfmrc-gui.exe").read_bytes() == b"new gui"
    assert seen[0][0] == "download" and seen[-1][0] == "extract"
    assert not (app.parent / selfupdate.STAGING / updates.asset_name(VERSION)).exists()


def test_stage_rejects_wrong_checksum(tmp_path, server, monkeypatch):
    monkeypatch.setenv("PDFMRC_UPDATE_API", "http://127.0.0.1:1/api")
    www, url = server
    data = make_zip(tmp_path / "src.zip", GOOD).read_bytes()
    app = tmp_path / "pdfmrc"
    app.mkdir()
    with pytest.raises(selfupdate.UpdateFailed, match="контрольна"):
        selfupdate.stage(local_release(www, url, data, "00" * 32), lambda *a: None, threading.Event(), app)
    assert not (app.parent / selfupdate.STAGING / "new").exists()


def test_stage_can_be_cancelled(tmp_path, server, monkeypatch):
    monkeypatch.setenv("PDFMRC_UPDATE_API", "http://127.0.0.1:1/api")
    www, url = server
    data = make_zip(tmp_path / "src.zip", GOOD).read_bytes()
    stop = threading.Event()
    stop.set()
    with pytest.raises(selfupdate.Cancelled):
        selfupdate.stage(local_release(www, url, data), lambda *a: None, stop, tmp_path)


def fake_install(root: Path, gui: bytes, presets: bytes, shipped: bytes) -> Path:
    (root / "_internal" / "pdfmrc").mkdir(parents=True)
    (root / selfupdate.GUI_EXE).write_bytes(gui)
    (root / "presets.toml").write_bytes(presets)
    (root / "_internal" / "pdfmrc" / "presets.toml").write_bytes(shipped)
    return root


def test_apply_replaces_folder_and_keeps_user_files(tmp_path):
    install = fake_install(tmp_path / "Мої програми" / "pdfmrc", b"old", b"[mine]\n", b"[old default]\n")
    (install / "мої нотатки.txt").write_text("лишити", encoding="utf-8")
    (install / "_internal" / "only_old.dll").write_bytes(b"")
    new = fake_install(tmp_path / "stage" / "pdfmrc", b"new", b"[new default]\n", b"[new default]\n")
    selfupdate.apply(install, pid=0, new=new)
    assert (install / selfupdate.GUI_EXE).read_bytes() == b"new"
    assert (install / "presets.toml").read_bytes() == b"[mine]\n"              # змінений користувачем
    assert (install / "presets.default.toml").read_bytes() == b"[new default]\n"
    assert (install / "мої нотатки.txt").read_text(encoding="utf-8") == "лишити"
    assert not (install / "_internal" / "only_old.dll").exists()               # старі бібліотеки не тягнемо
    assert selfupdate.old_dir(install).exists()
    assert not install.with_name("pdfmrc.old").exists()                       # поруч нічого не з'являється
    selfupdate.cleanup(install).join(10)
    assert not selfupdate.staging_dir(install).exists()


def test_cleanup_leaves_user_backup(tmp_path):
    install = fake_install(tmp_path / "pdfmrc", b"", b"", b"")
    backup = tmp_path / "pdfmrc.old"
    backup.mkdir()
    assert selfupdate.cleanup(install) is None
    assert backup.exists()


def test_apply_untouched_presets_take_new_default(tmp_path):
    install = fake_install(tmp_path / "pdfmrc", b"old", b"[old default]\n", b"[old default]\n")
    new = fake_install(tmp_path / "stage" / "pdfmrc", b"new", b"[new default]\n", b"[new default]\n")
    selfupdate.apply(install, pid=0, new=new)
    assert (install / "presets.toml").read_bytes() == b"[new default]\n"
    assert not (install / "presets.default.toml").exists()


def test_apply_keeps_old_version_when_folder_is_busy(tmp_path, monkeypatch):
    install = fake_install(tmp_path / "pdfmrc", b"old", b"", b"")
    new = fake_install(tmp_path / "stage" / "pdfmrc", b"new", b"", b"")
    monkeypatch.setattr(selfupdate, "_rename", lambda *a, **k: (_ for _ in ()).throw(PermissionError("busy")))
    with pytest.raises(selfupdate.UpdateFailed, match="зайняті"):
        selfupdate.apply(install, pid=0, new=new)
    assert (install / selfupdate.GUI_EXE).read_bytes() == b"old"


def test_apply_rolls_back_when_copy_fails(tmp_path, monkeypatch):
    install = fake_install(tmp_path / "pdfmrc", b"old", b"", b"")
    new = fake_install(tmp_path / "stage" / "pdfmrc", b"new", b"", b"")

    def broken(src, dst, **k):
        Path(dst).mkdir()
        (Path(dst) / "half").write_bytes(b"")
        raise OSError("disk full")
    monkeypatch.setattr(selfupdate.shutil, "copytree", broken)
    with pytest.raises(selfupdate.UpdateFailed, match="disk full"):
        selfupdate.apply(install, pid=0, new=new)
    assert (install / selfupdate.GUI_EXE).read_bytes() == b"old"
    assert not (install / "half").exists()


def test_handle_argv_ignores_normal_start():
    from pdfmrc import update_dialog
    assert not update_dialog.handle_argv(["скан.pdf"])
    assert not update_dialog.handle_argv([])
