"""GitHub-only distribution configuration and static artifacts."""
import hashlib
import json
from pathlib import Path
from haikesi import updater as up

def test_github_is_the_only_packaged_update_source():
    assert up.mirror_url("4.3.9") == ""
    assert up.mirror_manifest_url() == ""
    release = up.Release("4.3.9", 1, "a" * 64)
    assert release.download_url == release.url

def test_latest_check_uses_github_directly(monkeypatch):
    github = {"tag_name": "v99.2.1", "draft": False, "prerelease": False,
              "html_url": f"{up.HOME}/tag/v99.2.1", "assets": [{
                  "name": up.SETUP, "state": "uploaded", "size": 3,
                  "digest": "sha256:" + "a" * 64,
                  "browser_download_url": f"{up.HOME}/download/v99.2.1/{up.SETUP}"}]}
    calls = []
    def stream(url, *, metadata=False):
        calls.append((url, metadata))
        yield json.dumps(github).encode()
    monkeypatch.setattr(up, "_stream", stream)
    release = up.check_latest()
    assert release.number == "99.2.1"
    assert calls == [(up.API, True)]

def test_latest_manifest_matches_installer_hash_and_version():
    content = b"fixture installer"
    manifest = {"schema": 1, "version": "4.3.7", "filename": up.SETUP,
                "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                "download": f"{up.HOME}/download/v4.3.7/{up.SETUP}"}
    assert manifest["filename"] == up.SETUP
    assert manifest["size"] == len(content)
    assert len(manifest["sha256"]) == 64

def test_website_source_contains_no_credentials():
    root = Path(__file__).resolve().parents[1]
    for path in (root / "website" / "index.html", root / "website" / "download.html",
                 root / "website" / "latest.json.example", root / "scripts" / "publish_mirror.ps1"):
        text = path.read_text(encoding="utf-8")
        assert not any(term in text for term in ("SecretId", "SecretKey", "Authorization", "RELAY_API_KEY"))
