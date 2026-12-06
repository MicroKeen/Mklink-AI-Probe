import importlib.util
import json
import tomllib
import zipfile
from pathlib import Path

import pytest


SCRIPT_PATH = Path(__file__).resolve().parents[3] / "scripts" / "skill_update.py"


@pytest.fixture
def updater():
    spec = importlib.util.spec_from_file_location("mklink_skill_update", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('platform', [None, 'windows-x86_64'])
@pytest.mark.parametrize('failure', [None, 'offline', 'corrupt'])
def test_payload_download_uses_tencent_then_verified_github(updater, monkeypatch, tmp_path, platform, failure):
    import hashlib
    import io
    content = b'complete package bytes'
    metadata = {'version': '0.5.0', 'url': 'https://download.microkeenai.com/mklink/releases/0.5.0/package.zip',
                'sha256': hashlib.sha256(content).hexdigest(), 'size': len(content)}
    github = {**metadata, 'url': 'https://github.com/MicroKeen/Mklink-AI-Probe/releases/download/v0.5.0/package.zip'}
    def manifest(asset):
        return {'version': '0.5.0', 'skill': asset, 'platforms': {'windows-x86_64': asset}}
    calls = []
    def get(request, timeout):
        url = request.full_url
        calls.append(url)
        if url == metadata['url']:
            if failure == 'offline':
                raise OSError('Tencent unavailable')
            return io.BytesIO(b'wrong bytes' if failure == 'corrupt' else content)
        if url == updater.DEFAULT_MANIFEST_URLS[1]:
            return io.BytesIO(json.dumps(manifest(github)).encode())
        assert url == github['url']
        return io.BytesIO(content)
    monkeypatch.setattr(updater.urllib.request, 'urlopen', get)
    destination = tmp_path/'package.zip'
    updater.download_update_asset(manifest(metadata), metadata, destination, platform=platform)
    assert destination.read_bytes() == content
    assert calls == ([metadata['url']] if failure is None else
                     [metadata['url'], updater.DEFAULT_MANIFEST_URLS[1], github['url']])


@pytest.mark.parametrize('field,value', [('version', '0.4.3'), ('sha256', 'b'*64), ('size', 42),
    ('url', 'https://gitee.com/old/package.zip')])
def test_payload_fallback_rejects_mismatched_or_retired_asset(updater, monkeypatch, tmp_path, field, value):
    metadata = {'version': '0.5.0', 'url': 'https://download.microkeenai.com/package.zip',
                'sha256': 'a'*64, 'size': 123}
    github = {**metadata, 'url': 'https://github.com/MicroKeen/Mklink-AI-Probe/releases/download/v0.5.0/package.zip', field: value}
    monkeypatch.setattr(updater, 'download_verified', lambda *a: (_ for _ in ()).throw(OSError('offline')))
    monkeypatch.setattr(updater, 'fetch_manifest', lambda urls: ({'version': '0.5.0', 'skill': github}, urls[0]))
    with pytest.raises(RuntimeError, match='GitHub fallback'):
        updater.download_update_asset({'version': '0.5.0'}, metadata, tmp_path/'package.zip')


def make_root(path: Path, version: str, skill_text: str = "old") -> Path:
    (path / ".claude-plugin").mkdir(parents=True)
    (path / "pyproject.toml").write_text(
        f'[project]\nname = "mklink"\nversion = "{version}"\n', encoding="utf-8"
    )
    (path / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "mklink-flash", "version": version}), encoding="utf-8"
    )
    (path / "SKILL.md").write_text(skill_text, encoding="utf-8")
    return path


def make_archive(path: Path, source: Path, prefix: str = "Mklink-AI-Probe-v0.1.3") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for file in source.rglob("*"):
            if file.is_file():
                archive.write(file, f"{prefix}/{file.relative_to(source).as_posix()}")
    return path


def test_version_comparison_handles_stable_and_prerelease(updater):
    from mklink import update_check
    versions = ['0.1.2', '0.1.3-1', '0.1.3-alpha', '0.1.3-alpha.1', '0.1.3-alpha.beta',
                '0.1.3-beta', '0.1.3-beta.2', '0.1.3-beta.11', '0.1.3-rc.2', '0.1.3-rc.10',
                '0.1.3', '0.1.4-alpha']
    for checker in (updater, update_check):
        keys = [checker.version_key(v) for v in versions]
        assert all(a < b for a, b in zip(keys, keys[1:]))
        for value in ('0.1.3', '0.1.3-rc.10'):
            assert checker.version_key(value) == checker.version_key(value + '+local.001')
        for invalid in ('latest', '01.0.0', '1.00.0', '1.0.01', '1.0.0-01', '1.0.0-rc..1',
                        '1.0.0-', '1.0.0+', '1.0.0+a.', '1.0.0+bad_value', '１.0.0'):
            with pytest.raises(ValueError, match='unsupported version'):
                checker.version_key(invalid)


@pytest.mark.parametrize('current,latest,available', [
    ('1.2.3+client.1', '1.2.3+server.2', False),
    ('1.2.3-rc.2', '1.2.3-rc.10+new', True),
    ('1.2.3-rc.10', '1.2.3-rc.2', False),
    ('1.2.3-rc.10', '1.2.3', True),
    ('1.2.3', '1.2.3-rc.10', False),
])
def test_update_checks_only_offer_strictly_newer_versions(updater, monkeypatch, tmp_path, current, latest, available):
    from mklink import update_check
    root = make_root(tmp_path / 'installed', current)
    manifest = {'version': latest, 'skill': {'version': latest}}
    monkeypatch.setattr(update_check, 'current_version', lambda: current)
    for checker in (updater, update_check):
        monkeypatch.setattr(checker, 'fetch_manifest', lambda *args, **kwargs: (manifest, 'fixture'))
        options = {'root': root} if checker is updater else {}
        result = checker.check_for_update(cache_file=tmp_path / 'cache.json', force=True, **options)
        assert result['status'] == 'ok' and result['update_available'] is available
        assert (result['current_version'], result['latest_version']) == (current, latest)
    if not available:
        monkeypatch.setattr(updater, '_installed_app', lambda: ('installed', current))
        assert updater.install_update(root=root, manifest=manifest, install_skill=True, install_app=True)['status'] == 'current'


def test_standalone_update_check_works_without_site_packages_or_importing_mklink(tmp_path, monkeypatch):
    import shutil
    import subprocess
    import sys
    root = make_root(tmp_path / 'installed', '1.2.3-rc.2')
    (root / 'scripts').mkdir()
    (root / 'mklink').mkdir()
    script = root / 'scripts' / 'skill_update.py'
    shutil.copyfile(SCRIPT_PATH, script)
    shutil.copyfile(SCRIPT_PATH.parents[1] / 'mklink/release_version.py', root / 'mklink/release_version.py')
    (root / 'mklink/__init__.py').write_text("raise RuntimeError('standalone updater imported mklink')", encoding='utf-8')
    index = tmp_path / 'manifest.json'
    index.write_text(json.dumps({'version': '1.2.3-rc.10+build.9'}), encoding='utf-8')
    monkeypatch.setenv('MKLINK_CACHE_DIR', str(tmp_path / 'cache'))
    output = subprocess.check_output([sys.executable, '-I', '-S', '-B', str(script), 'check', '--force',
                                      '--manifest-url', index.as_uri(), '--json'], cwd=tmp_path)
    assert json.loads(output)['update_available'] is True


def test_invalid_cached_version_is_refetched_before_use(updater, monkeypatch, tmp_path):
    root = make_root(tmp_path / 'installed', '1.2.3')
    cache = tmp_path / 'cache.json'
    urls = ('https://example.test/latest.json',)
    updater._write_cache(cache, {'version': '1.2.3-rc.01'}, urls[0], urls)
    monkeypatch.setattr(updater, 'fetch_manifest', lambda *_: ({'version': '1.2.3+repack'}, urls[0]))
    result = updater.check_for_update(root=root, urls=urls, cache_file=cache)
    assert result['status'] == 'ok' and result['cached'] is False and result['update_available'] is False
    assert updater._read_cache(cache, 24, urls)[0]['version'] == '1.2.3+repack'


def test_independent_skill_version_does_not_install_an_older_payload(updater, monkeypatch, tmp_path):
    root = make_root(tmp_path / 'installed', '1.2.3')
    manifest = {'version': '9.0.0', 'skill': {'version': '1.2.2'}}
    result = updater.update_result(root=root, manifest=manifest, manifest_url='fixture', cached=False)
    assert result['update_available'] is False
    assert result['desktop_latest_version'] == '9.0.0'
    monkeypatch.setattr(updater, 'download_verified', lambda *args: pytest.fail('must not downgrade Skill'))
    assert updater.install_update(root=root, manifest=manifest, install_skill=True, install_app=False)['status'] == 'current'


def test_skill_update_cache_uses_explicit_task_cache(updater, monkeypatch, tmp_path):
    cache_root = tmp_path / "task-cache"
    monkeypatch.setenv("MKLINK_CACHE_DIR", str(cache_root))

    assert updater.default_cache_file() == (
        cache_root / "mklink-ai-probe" / "skill-update-check.json"
    )


def test_repository_plugin_version_matches_package(updater):
    root = SCRIPT_PATH.parents[1]
    plugin = json.loads(
        (root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
    )

    assert plugin["version"] == updater.current_version(root)


def test_release_gui_versions_match_package(updater):
    root = SCRIPT_PATH.parents[1]
    package_version = updater.current_version(root)
    main_cargo = tomllib.loads(
        (root / "gui" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
    )
    site_agent_cargo = tomllib.loads(
        (root / "site-agent-gui" / "src-tauri" / "Cargo.toml").read_text(
            encoding="utf-8"
        )
    )
    main_tauri = json.loads(
        (root / "gui" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    site_agent_tauri = json.loads(
        (root / "site-agent-gui" / "src-tauri" / "tauri.conf.json").read_text(
            encoding="utf-8"
        )
    )

    assert {
        main_cargo["package"]["version"],
        site_agent_cargo["package"]["version"],
        main_tauri["version"],
        site_agent_tauri["version"],
    } == {package_version}


def test_manifest_sources_prefer_tencent_and_fall_back_to_github(
    updater, monkeypatch,
):
    tencent, github = updater.DEFAULT_MANIFEST_URLS
    assert tencent == "https://download.microkeenai.com/mklink/stable/latest.json"
    assert github == (
        "https://raw.githubusercontent.com/MicroKeen/"
        "Mklink-AI-Probe/release/latest.json"
    )

    calls = []

    def request(url):
        calls.append(url)
        if url == tencent:
            raise OSError("Tencent unavailable")
        return json.dumps({"version": "0.1.6"}).encode("utf-8")

    monkeypatch.setattr(updater, "_request_bytes", request)

    manifest, manifest_url = updater.fetch_manifest(updater.DEFAULT_MANIFEST_URLS)

    assert manifest == {"version": "0.1.6"}
    assert manifest_url == github
    assert calls == [tencent, github]


def test_check_uses_24_hour_cache_without_hiding_newer_version(
    updater, monkeypatch, tmp_path,
):
    root = make_root(tmp_path / "root", "0.1.2")
    cache = tmp_path / "cache.json"
    manifest = {"version": "0.1.3", "notes": "New release"}
    calls = []
    monkeypatch.setattr(
        updater,
        "fetch_manifest",
        lambda urls: calls.append(tuple(urls)) or (manifest, "https://example/latest.json"),
    )

    first = updater.check_for_update(root=root, cache_file=cache)
    second = updater.check_for_update(root=root, cache_file=cache)

    assert first["update_available"] is True and first["cached"] is False
    assert second["update_available"] is True and second["cached"] is True
    assert len(calls) == 1


def test_extract_rejects_path_traversal(updater, tmp_path):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("../outside.txt", "bad")
    with pytest.raises(RuntimeError, match="unsafe path"):
        updater.extract_skill_archive(archive, tmp_path / "stage")


def test_shared_cache_tracks_channel_and_source_priority(updater, monkeypatch, tmp_path):
    from mklink import update_check

    root = make_root(tmp_path / "root", "0.3.5")
    cache = tmp_path / "cache.json"
    stable = "https://example.test/stable/latest.json"
    preview = "https://example.test/preview/latest.json"
    mirror = "https://mirror.test/latest.json"
    calls = []

    def fetch(urls, **kwargs):
        calls.append(tuple(urls))
        return {"version": "0.3.6" if urls[0] == preview else "0.3.5"}, urls[0]

    monkeypatch.setattr(updater, "fetch_manifest", fetch)
    monkeypatch.setattr(update_check, "fetch_manifest", fetch)
    monkeypatch.setattr(update_check, "current_version", lambda: "0.3.5")
    for urls in ((stable, mirror), (preview, mirror), (stable, mirror), (mirror, stable)):
        result = updater.check_for_update(root=root, urls=urls, cache_file=cache)
        assert result["cached"] is False
        assert result["manifest_url"] == urls[0]
        assert result["update_available"] is (urls[0] == preview)
        shared = update_check.check_for_update(urls=urls, cache_file=cache)
        assert shared["cached"] is True
        assert shared["manifest_url"] == urls[0]
    assert len(calls) == 4


def test_legacy_cache_without_sources_is_refetched(updater, monkeypatch, tmp_path):
    import time

    root = make_root(tmp_path / "root", "0.3.5")
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({
        "checked_at_epoch": time.time(),
        "manifest_url": "https://example.test/preview/latest.json",
        "manifest": {"version": "0.3.6"},
    }), encoding="utf-8")
    monkeypatch.setattr(updater, "fetch_manifest", lambda urls:
                        ({"version": "0.3.5"}, urls[0]))
    result = updater.check_for_update(root=root, cache_file=cache)
    assert result["cached"] is False
    assert result["update_available"] is False


@pytest.mark.parametrize("invalid", [None, [], 123, "not an object"])
def test_non_object_cache_cannot_break_update_checks(updater, monkeypatch, tmp_path, invalid):
    from mklink import update_check

    root = make_root(tmp_path / "root", "0.3.5")
    cache = tmp_path / "cache.json"
    monkeypatch.setattr(updater, "fetch_manifest", lambda urls:
                        ({"version": "0.3.6"}, urls[0]))
    monkeypatch.setattr(update_check, "fetch_manifest", lambda urls, **kwargs:
                        ({"version": "0.3.6"}, urls[0]))
    monkeypatch.setattr(update_check, "current_version", lambda: "0.3.5")
    for check in (lambda: updater.check_for_update(root=root, cache_file=cache),
                  lambda: update_check.check_for_update(cache_file=cache)):
        cache.write_text(json.dumps(invalid), encoding="utf-8")
        result = check()
        assert result["status"] == "ok" and not result["cached"]
        assert result["update_available"] is True


def test_preview_channel_is_explicit_and_shared(updater, monkeypatch, tmp_path):
    from mklink import update_check

    root = make_root(tmp_path / "root", "0.3.5")
    cache = tmp_path / "cache.json"
    monkeypatch.setattr(update_check, "current_version", lambda: "0.3.5")
    monkeypatch.setattr(update_check, "fetch_manifest", lambda urls, **kwargs:
                        ({"version": "0.3.6"}, urls[0]))
    monkeypatch.setenv("MKLINK_UPDATE_CHANNEL", "preview")
    assert updater.configured_manifest_urls() == update_check.configured_manifest_urls()
    result = update_check.check_for_update(cache_file=cache)
    assert result["manifest_url"] == "https://download.microkeenai.com/mklink/preview/latest.json"
    assert updater.check_for_update(root=root, cache_file=cache)["cached"] is True
    monkeypatch.delenv("MKLINK_UPDATE_CHANNEL")
    assert updater.configured_manifest_urls() == update_check.DEFAULT_MANIFEST_URLS
    stable = update_check.check_for_update(cache_file=cache)
    assert stable["cached"] is False
    assert stable["manifest_url"] == update_check.DEFAULT_MANIFEST_URLS[0]


def test_skill_activation_check_force_bypasses_recent_cache(updater, monkeypatch, tmp_path):
    root = make_root(tmp_path / "root", "1.2.3")
    cache = tmp_path / "cache.json"
    manifest = {"version": "1.2.3"}
    monkeypatch.setattr(updater, "fetch_manifest", lambda urls:
                        (dict(manifest), "https://example.test/latest.json"))
    assert updater.check_for_update(root=root, cache_file=cache)["update_available"] is False
    manifest["version"] = "1.2.4"
    args = updater._parser().parse_args(["check", "--force", "--json"])
    result = updater.check_for_update(root=root, cache_file=cache, force=args.force)
    assert result["cached"] is False
    assert result["latest_version"] == "1.2.4"
    assert result["update_available"] is True


def test_copy_installed_skill_is_backed_up_and_replaced(
    updater, monkeypatch, tmp_path,
):
    root = make_root(tmp_path / "installed", "0.1.2")
    source = make_root(tmp_path / "source", "0.1.3", skill_text="new skill")
    archive = make_archive(tmp_path / "skill.zip", source)
    cache = tmp_path / "cache" / "skill-update-check.json"
    monkeypatch.setattr(updater, "default_cache_file", lambda: cache)

    result = updater.install_skill_archive(
        root=root,
        archive_path=archive,
        expected_version="0.1.3",
        source_commit="a" * 40,
    )

    assert updater.current_version(root) == "0.1.3"
    assert (root / "SKILL.md").read_text(encoding="utf-8") == "new skill"
    assert Path(result["backup"]).is_file()
    marker = json.loads((root / ".mklink-skill-install.json").read_text(encoding="utf-8"))
    assert marker["version"] == "0.1.3"
    assert marker["source_commit"] == "a" * 40


def test_copy_installed_skill_removes_files_absent_from_new_archive(
    updater, monkeypatch, tmp_path,
):
    root = make_root(tmp_path / "installed", "0.1.2")
    stale = root / "gui" / "dist" / "assets" / "old-hash.js"
    stale.parent.mkdir(parents=True)
    stale.write_text("old", encoding="utf-8")
    (root / ".mklink-skill-install.json").write_text(json.dumps({
        "files": ["gui/dist/assets/old-hash.js", "../outside.txt"],
    }), encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    source = make_root(tmp_path / "source", "0.1.3", skill_text="new skill")
    archive = make_archive(tmp_path / "skill.zip", source)
    cache = tmp_path / "cache" / "skill-update-check.json"
    monkeypatch.setattr(updater, "default_cache_file", lambda: cache)

    updater.install_skill_archive(
        root=root,
        archive_path=archive,
        expected_version="0.1.3",
        source_commit="a" * 40,
    )

    assert not stale.exists()
    assert outside.read_text(encoding="utf-8") == "keep"


def test_copy_installed_skill_removes_untracked_stale_web_assets(
    updater, monkeypatch, tmp_path,
):
    root = make_root(tmp_path / "installed", "0.1.2")
    stale = root / "gui" / "dist" / "assets" / "pre_manifest_hash.js"
    stale.parent.mkdir(parents=True)
    stale.write_text("old", encoding="utf-8")
    (root / ".mklink-skill-install.json").write_text(
        json.dumps({"files": []}), encoding="utf-8"
    )
    outside = root / "user-note.txt"
    outside.write_text("keep", encoding="utf-8")
    source = make_root(tmp_path / "source", "0.1.3", skill_text="new skill")
    archive = make_archive(tmp_path / "skill.zip", source)
    cache = tmp_path / "cache" / "skill-update-check.json"
    monkeypatch.setattr(updater, "default_cache_file", lambda: cache)

    updater.install_skill_archive(
        root=root,
        archive_path=archive,
        expected_version="0.1.3",
        source_commit="a" * 40,
    )

    assert not stale.exists()
    assert outside.read_text(encoding="utf-8") == "keep"


def test_copy_installed_skill_removes_legacy_maintainer_context(
    updater, monkeypatch, tmp_path,
):
    root = make_root(tmp_path / "installed", "0.1.2")
    legacy_files = [
        root / "_maintainer" / "testing" / "test_private.py",
        root / ".pytest_cache" / "README.md",
        root / "commands" / "maintainer.md",
        root / "docs" / "ai" / "project-memory.json",
        root / "MK-Firmware" / "HPMLink_V4.3.7.uf2",
        root / "mklink.egg-info" / "PKG-INFO",
        root / "native" / "stcp_bridge" / "main.go",
        root / "skills" / "maintaining-mklink-ai-probe" / "SKILL.md",
        root / "AGENTS.md",
        root / "CLAUDE.md",
        root / "GEMINI.md",
    ]
    for path in legacy_files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("maintainer only", encoding="utf-8")
    user_file = root / "user-note.txt"
    user_file.write_text("keep", encoding="utf-8")
    source = make_root(tmp_path / "source", "0.1.3", skill_text="new skill")
    archive = make_archive(tmp_path / "skill.zip", source)
    cache = tmp_path / "cache" / "skill-update-check.json"
    monkeypatch.setattr(updater, "default_cache_file", lambda: cache)

    updater.install_skill_archive(
        root=root,
        archive_path=archive,
        expected_version="0.1.3",
        source_commit="a" * 40,
    )

    assert not any(path.exists() for path in legacy_files)
    assert not (root / "mklink.egg-info").exists()
    assert user_file.read_text(encoding="utf-8") == "keep"


def test_git_checkout_is_never_overwritten(updater, tmp_path):
    root = make_root(tmp_path / "checkout", "0.1.2")
    (root / ".git").mkdir()
    source = make_root(tmp_path / "source", "0.1.3")
    archive = make_archive(tmp_path / "skill.zip", source)

    with pytest.raises(RuntimeError, match="Git checkout"):
        updater.install_skill_archive(
            root=root,
            archive_path=archive,
            expected_version="0.1.3",
            source_commit="a" * 40,
        )


def test_desktop_update_is_not_skipped_when_skill_is_already_current(
    updater, monkeypatch, tmp_path,
):
    root = make_root(tmp_path / "installed", "0.1.3")
    observed = []
    monkeypatch.setattr(updater, "_installed_app", lambda: (tmp_path / "app", "0.1.2"))
    monkeypatch.setattr(
        updater,
        "download_verified",
        lambda url, destination, sha256, size: destination.write_bytes(b"installer"),
    )
    monkeypatch.setattr(
        updater,
        "install_desktop",
        lambda installer: observed.append(installer) or {"installed": True},
    )
    manifest = {
        "version": "0.1.3",
        "platforms": {
            "windows-x86_64": {
                "url": "https://example/setup.exe",
                "sha256": "a" * 64,
                "size": 9,
            }
        },
    }

    result = updater.install_update(
        root=root, manifest=manifest, install_skill=True, install_app=True,
    )

    assert result["status"] == "updated"
    assert result["desktop"] == {"installed": True}
    assert len(observed) == 1
    assert "skill" not in result


def test_desktop_installer_uses_its_per_machine_default(updater, monkeypatch, tmp_path):
    installer = tmp_path / "setup.exe"
    installer.write_bytes(b"installer")
    calls = []
    monkeypatch.setattr(updater, "_port_in_use", lambda _port: False)
    monkeypatch.setattr(updater, "_installed_app", lambda: (tmp_path / "Program Files", "0.1.8"))
    monkeypatch.setattr(
        updater.subprocess,
        "run",
        lambda arguments, check=False: calls.append((arguments, check))
        or type("Completed", (), {"returncode": 0})(),
    )

    result = updater.install_desktop(installer)

    assert calls == [([str(installer), "/S"], False)]
    assert result["install_location"] == str(tmp_path / "Program Files")


def test_skill_instructions_require_proactive_check_and_user_approval():
    text = (SCRIPT_PATH.parents[1] / "SKILL.md").read_text(encoding="utf-8")
    install = (SCRIPT_PATH.parents[1] / "references" / "install.md").read_text(
        encoding="utf-8"
    )
    assert "background_update_check=True" in text
    assert "skill_update.py check --force --json" in install
    assert "不自动安装" in text
    assert "(references/install.md)" in text
    assert "install --yes --json" in install
    assert install.index("只有用户明确同意后") < install.index("install --yes --json")
