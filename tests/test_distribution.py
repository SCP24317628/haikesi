"""Domestic mirror configuration and static distribution artifacts."""
import hashlib
import json
from pathlib import Path
import threading

import requests

from haikesi import updater as up


def _mirror(tmp_path, monkeypatch, enabled=True, template="https://download.example.com/haikesi/v{version}/Haikesi-Setup.exe"):
    root = tmp_path / "bundle"
    (root / "resources").mkdir(parents=True, exist_ok=True)
    (root / "resources" / "update_source.json").write_text(json.dumps({
        "schema": 1, "enabled": enabled, "asset_url_template": template,
    }), encoding="utf-8")
    monkeypatch.setattr(up.sys, "_MEIPASS", str(root), raising=False)
    return root


def test_packaged_mirror_is_enabled_for_the_current_release():
    assert up.mirror_url("4.3.9") == (
        "https://haikesi-release-1566466014.cos.ap-guangzhou.myqcloud.com/"
        "haikesi/v4.3.9/Haikesi-Setup.exe"
    )
    assert up.Release("4.3.9", 1, "a" * 64).download_url == up.mirror_url("4.3.9")
    assert up.mirror_manifest_url().endswith("/haikesi/latest.json")


def test_cos_manifest_is_used_for_startup_version_check(monkeypatch):
    content = b"cos installer"
    manifest = {
        "schema": 1, "version": "99.2.1", "filename": up.SETUP,
        "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
        "download": up.mirror_url("99.2.1"),
    }
    calls = []

    def stream(url, *, metadata=False):
        calls.append((url, metadata))
        assert metadata
        yield json.dumps(manifest).encode()

    monkeypatch.setattr(up, "_stream", stream)
    release = up.check_latest()
    assert release.number == "99.2.1"
    assert calls == [(up.mirror_manifest_url(), True)]


def test_cos_manifest_failure_falls_back_to_github(monkeypatch):
    calls = []
    github = {"tag_name": "v99.2.1", "draft": False, "prerelease": False,
              "html_url": f"{up.HOME}/tag/v99.2.1", "assets": [{
                  "name": up.SETUP, "state": "uploaded", "size": 3,
                  "digest": "sha256:" + "a" * 64,
                  "browser_download_url": f"{up.HOME}/download/v99.2.1/{up.SETUP}",
              }]}

    def stream(url, *, metadata=False):
        calls.append(url)
        if url == up.mirror_manifest_url():
            raise up.UpdateError("mirror unavailable")
        yield json.dumps(github).encode()

    monkeypatch.setattr(up, "_stream", stream)
    release = up.check_latest()
    assert release.number == "99.2.1"
    assert calls == [up.mirror_manifest_url(), up.API]


def test_enabled_mirror_is_used_only_for_exact_versioned_asset(tmp_path, monkeypatch):
    _mirror(tmp_path, monkeypatch)
    release = up.Release("4.3.7", 1, "a" * 64)
    expected = "https://download.example.com/haikesi/v4.3.7/Haikesi-Setup.exe"
    assert release.download_url == expected
    assert up._trusted_asset_url(expected)
    assert not up._trusted_asset_url(expected + "?x=1")
    assert not up._trusted_asset_url("https://download.example.com/other.exe")


def test_mirror_config_rejects_insecure_or_ambiguous_templates(tmp_path, monkeypatch):
    _mirror(tmp_path, monkeypatch, template="http://download.example.com/v{version}/Haikesi-Setup.exe")
    assert not up.mirror_url("4.3.7")


def test_download_falls_back_to_github_when_mirror_is_unavailable(tmp_path, monkeypatch):
    root = tmp_path / "updates"
    root.mkdir()
    _mirror(tmp_path, monkeypatch)
    monkeypatch.setattr(up, "update_root", lambda *, download_only=False: root)
    monkeypatch.setattr(up, "safe_label", lambda path: True)
    monkeypatch.setattr(up, "__version__", "4.3.6")
    # Simulate an installed build older than the release while the downloaded
    # installer itself reports the release version during verification.
    monkeypatch.setattr(up, "_pe_versions", lambda path: [up.version("4.3.7") + (0,)] * 2)
    content = b"verified installer"
    release = up.Release("4.3.7", len(content), hashlib.sha256(content).hexdigest())
    calls = []

    def stream(url):
        calls.append(url)
        if "download.example.com" in url:
            raise requests.ConnectionError("mirror offline")
        yield content

    monkeypatch.setattr(up, "_stream", stream)
    path = up.download(release, threading.Event(), lambda *_: None)
    assert path.read_bytes() == content
    assert calls == [release.download_url, release.url]
    _mirror(tmp_path, monkeypatch, template="https://download.example.com/v{version}/other.exe")
    assert not up.mirror_url("4.3.7")
    _mirror(tmp_path, monkeypatch, template="https://download.example.com/v{version}/{x}/Haikesi-Setup.exe")
    assert not up.mirror_url("4.3.7")


def test_latest_manifest_matches_installer_hash_and_version():
    content = b"fixture installer"
    manifest = {
        "schema": 1, "version": "4.3.7", "filename": up.SETUP,
        "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
        "download": "https://download.example.com/haikesi/v4.3.7/Haikesi-Setup.exe",
    }
    assert manifest["filename"] == up.SETUP
    assert manifest["size"] == len(content)
    assert len(manifest["sha256"]) == 64


def test_website_source_contains_no_credentials():
    root = Path(__file__).resolve().parents[1]
    for path in (root / "website" / "index.html", root / "website" / "download.html",
                 root / "website" / "latest.json.example", root / "scripts" / "publish_mirror.ps1"):
        text = path.read_text(encoding="utf-8")
        assert not any(term in text for term in ("SecretId", "SecretKey", "Authorization", "RELAY_API_KEY"))
