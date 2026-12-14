import json

import pytest

from pdfmrc import i18n, updates


def test_versions_compare_as_numbers():
    assert updates.is_newer("0.10.0", "0.9.9")
    assert updates.is_newer("v1.0", "0.9.9")
    assert not updates.is_newer("0.2.0", "0.2.0")
    assert not updates.is_newer("0.2.0-beta", "0.2.0")
    assert updates.version_key("v0.3.1") == (0, 3, 1)


def test_release_from_github_answer():
    data = json.dumps({"tag_name": "v0.3.0", "html_url": "https://github.com/x/y/releases/tag/v0.3.0",
                       "body": "notes"}).encode()
    r = updates.parse_release(data)
    assert (r.version, r.url, r.notes) == ("0.3.0", "https://github.com/x/y/releases/tag/v0.3.0", "notes")
    with pytest.raises(updates.UpdateError):
        updates.parse_release(b"{}")


def test_check_remembers_time_and_finds_newer(monkeypatch):
    monkeypatch.setattr(updates, "latest", lambda timeout=8: updates.Release("99.0.0", "u", ""))
    assert updates.due()
    assert updates.check().version == "99.0.0"
    assert not updates.due()
    assert updates.due(now=i18n.app_settings()["last_update_check"] + updates.EVERY)
    monkeypatch.setattr(updates, "latest", lambda timeout=8: updates.Release("0.0.1", "u", ""))
    assert updates.check() is None


def test_automatic_check_can_be_turned_off():
    i18n.save_app_setting("check_updates", False)
    assert not updates.auto_enabled() and not updates.due()
    i18n.save_language("en")
    assert i18n.app_settings() == {"check_updates": False, "language": "en"}
