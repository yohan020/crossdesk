"""Update validation and real child-process activation without native input."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import psutil
import pytest

from crossdesk import update_helper
from crossdesk.update_core import (MANIFEST, Release, ReleaseClient, UpdateError, active_runtime,
    dependency_profile, safe_name, unpack_bundle, verify_bundle, version_tuple, write_json, GitHubRedirect)
from .helpers import eventually


def make_runtime(root, version="0.8.1", broken=False):
    (root / "crossdesk").mkdir(parents=True)
    (root / "crossdesk/__init__.py").write_text(f'__version__ = "{version}"\n')
    main = '''import argparse,json,os,time
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--data-dir')
p.add_argument('--update-health')
p.add_argument('--resume-sharing',action='store_true')
a=p.parse_args()
d=Path(a.data_dir)
d.mkdir(parents=True,exist_ok=True)
(d/'launched-VERSION').write_text(str(os.getpid()))
if a.update_health: Path(a.update_health).write_text(json.dumps({'version':'VERSION'}))
time.sleep(30)
'''.replace("VERSION", version)
    broken_main = "from pathlib import Path\nimport sys\nPath(sys.argv[sys.argv.index('--data-dir')+1], 'settings.json').write_text('changed by failed update')\nraise RuntimeError('test startup failure')"
    (root / "crossdesk/__main__.py").write_text(broken_main if broken else main)
    for name in ("app", "update_core", "update_helper"):
        (root / f"crossdesk/{name}.py").write_text("# test fixture\n")
    (root / "pyproject.toml").write_text(f'[project]\nversion="{version}"\nrequires-python=">=3.11"\ndependencies=[]\n')
    files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*") if p.is_file()}
    write_json(root / MANIFEST, {"schema": 1, "version": version, "files": files})
    return root


def zip_runtime(root, target, extra=None):
    with ZipFile(target, "w", ZIP_DEFLATED) as bundle:
        for path in root.rglob("*"):
            if path.is_file():
                bundle.write(path, "CrossDesk/" + path.relative_to(root).as_posix())
        if extra:
            bundle.writestr(*extra)
    return target


@pytest.mark.parametrize("value", ["../x", "/x", "crossdesk/../x.py", "crossdesk\\x.py", "C:/x", ".crossdesk/settings.json",
    "crossdesk/.secret.py", "crossdesk/CON.py", "crossdesk/nuL.py", "crossdesk//app.py", "crossdesk/app.py:secret"])
def test_unsafe_paths_are_rejected(value):
    with pytest.raises(UpdateError):
        safe_name(value)


@pytest.mark.parametrize("value", ["1.2", "v1.2.3", "01.2.3", "1.2.3-rc1", "../0.8.0", None])
def test_nonrelease_versions_are_rejected(value):
    with pytest.raises(UpdateError):
        version_tuple(value)


def test_verified_archive_roundtrip_and_tampered_runtime_rejected(tmp_path):
    source = make_runtime(tmp_path / "source")
    archive = zip_runtime(source, tmp_path / "download.zip")
    target = unpack_bundle(archive, tmp_path / "runtime", "0.8.1")
    assert verify_bundle(target)["version"] == "0.8.1"
    (target / "crossdesk/app.py").write_text("tampered")
    with pytest.raises(UpdateError):
        verify_bundle(target)


@pytest.mark.parametrize("extra", [("CrossDesk/../escape.py", "bad"), ("CrossDesk/.crossdesk/settings.json", "bad"),
    ("CrossDesk/crossdesk/APP.py", "duplicate case"), ("CrossDesk/crossdesk/extra.py", "unlisted")])
def test_archive_cannot_escape_or_add_unlisted_files(tmp_path, extra):
    source = make_runtime(tmp_path / "source")
    archive = zip_runtime(source, tmp_path / "download.zip", extra)
    with pytest.raises(UpdateError):
        unpack_bundle(archive, tmp_path / "runtime", "0.8.1")
    assert not (tmp_path / "escape.py").exists()


def test_symlink_archive_is_rejected(tmp_path):
    source = make_runtime(tmp_path / "source")
    archive = zip_runtime(source, tmp_path / "download.zip")
    with ZipFile(archive, "a") as bundle:
        info = ZipInfo("CrossDesk/crossdesk/link.py")
        info.create_system, info.external_attr = 3, 0o120777 << 16
        bundle.writestr(info, "../../outside")
    with pytest.raises(UpdateError):
        unpack_bundle(archive, tmp_path / "runtime", "0.8.1")


def test_mismatched_package_version_is_rejected(tmp_path):
    root = make_runtime(tmp_path / "runtime")
    with pytest.raises(UpdateError):
        verify_bundle(root, "0.8.2")
    manifest = json.loads((root / MANIFEST).read_text())
    manifest["version"] = "0.8.2"
    write_json(root / MANIFEST, manifest)
    with pytest.raises(UpdateError):
        verify_bundle(root)


def test_release_metadata_requires_asset_digest_and_stable_version():
    payload = {"tag_name": "v0.8.1", "body": "notes", "assets": [{"id": 12, "name": "CrossDesk-0.8.1-update.zip",
               "size": 100, "digest": "sha256:" + "a" * 64}]}
    opener = SimpleNamespace(open=lambda *a, **kw: io.BytesIO(json.dumps(payload).encode()))
    client = ReleaseClient(opener)
    assert client.latest() == Release("0.8.1", 12, 100, "a" * 64, "notes")
    payload["assets"][0].pop("digest")
    with pytest.raises(UpdateError):
        client.latest()


def test_download_verifies_length_digest_and_cancellation(tmp_path):
    content = b"update data"
    client = ReleaseClient(SimpleNamespace(open=lambda *a, **kw: io.BytesIO(content)))
    release = Release("0.8.1", 12, len(content), hashlib.sha256(content).hexdigest(), "")
    target = tmp_path / "download.zip"
    client.download(release, target)
    assert target.read_bytes() == content
    with pytest.raises(UpdateError):
        client.download(Release("0.8.1", 12, len(content), "0" * 64, ""), target)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(UpdateError):
        client.download(release, target, cancel)


@pytest.mark.parametrize("url", ["http://api.github.com/x", "https://evil.example/x", "https://api.github.com:444/x"])
def test_download_redirect_stays_on_trusted_https_hosts(url):
    with pytest.raises(UpdateError):
        GitHubRedirect().redirect_request(None, None, 302, "", {}, url)


def make_job(tmp_path, broken=False, previous=False):
    root = make_runtime(tmp_path / "original", "0.8.0")
    data = tmp_path / "personal-data"
    job = data / "updates/jobs/test-job"
    job.mkdir(parents=True)
    make_runtime(job / "runtime", broken=broken)
    (data / "settings.json").write_text("original personal settings")
    (data / "pairings").mkdir()
    (data / "pairings/test.json").write_text("original pairing")
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(.2)"], stdout=subprocess.DEVNULL)
    started = psutil.Process(parent.pid).create_time()
    write_json(job / "plan.json", {"root": str(root), "data": str(data), "version": "0.8.1",
                                   "parent_pid": parent.pid, "parent_started": started, "resume": False})
    if previous:
        write_json(data / "updates/active.json", {"version": "0.8.0"})
    return root, data, job, parent


def stop_fixture_children(data):
    for marker in data.glob("launched-*"):
        try:
            process = psutil.Process(int(marker.read_text()))
            process.terminate()
            process.wait(timeout=5)
        except psutil.NoSuchProcess:
            pass


def test_real_child_activation_preserves_original_and_personal_files(tmp_path):
    root, data, job, parent = make_job(tmp_path)
    original = (root / "crossdesk/app.py").read_bytes()
    try:
        result = update_helper.install(job)
        assert result["ok"] and (job / "ready.json").exists()
        assert active_runtime(data).name == "0.8.1"
        assert (root / "crossdesk/app.py").read_bytes() == original
        assert (data / "settings.json").read_text() == "original personal settings"
        assert (data / "pairings/test.json").read_text() == "original pairing"
        assert not (data / "updates/install.lock").exists()
    finally:
        parent.wait(timeout=5)
        stop_fixture_children(data)


@pytest.mark.parametrize("previous", [False, True])
def test_failed_new_app_restores_previous_pointer_and_restarts_old_app(tmp_path, previous):
    root, data, job, parent = make_job(tmp_path, broken=True, previous=previous)
    try:
        with pytest.raises(UpdateError):
            update_helper.install(job)
        eventually(lambda: (data / "launched-0.8.0").exists())
        active = data / "updates/active.json"
        assert json.loads(active.read_text()) == {"version": "0.8.0"} if previous else not active.exists()
        assert (data / "settings.json").read_text() == "original personal settings"
    finally:
        parent.wait(timeout=5)
        stop_fixture_children(data)


def test_dependency_change_is_rejected_before_old_app_is_asked_to_close(tmp_path):
    root, data, job, parent = make_job(tmp_path)
    profile = root / "pyproject.toml"
    profile.write_text(profile.read_text().replace("dependencies=[]", 'dependencies=["unexpected-dependency"]'))
    try:
        with pytest.raises(UpdateError):
            update_helper.install(job)
        assert not (job / "ready.json").exists()
    finally:
        parent.wait(timeout=5)


def test_live_install_lock_does_not_close_parent_or_change_pointer(tmp_path):
    root, data, job, parent = make_job(tmp_path)
    lock = data / "updates/install.lock"
    write_json(lock, {"pid": psutil.Process().pid, "started": psutil.Process().create_time()})
    try:
        with pytest.raises(UpdateError):
            update_helper.install(job)
        assert not (job / "ready.json").exists() and lock.exists()
    finally:
        parent.wait(timeout=5)


@pytest.mark.parametrize("scenario", ["newer", "corrupt", "older", "override", "health"])
def test_bootstrap_redirects_only_to_verified_newer_runtime(tmp_path, monkeypatch, scenario):
    from crossdesk import update_core
    root = make_runtime(tmp_path / "original", "0.8.0")
    data = tmp_path / "data"
    version = "0.7.9" if scenario == "older" else "0.8.1"
    target = make_runtime(data / "updates/versions" / version, version)
    write_json(data / "updates/active.json", {"version": version})
    if scenario == "corrupt":
        (target / "crossdesk/app.py").write_text("corrupt")
    arguments = ["crossdesk", "--data-dir", str(data), "--smoke-test"]
    if scenario == "override":
        arguments += ["--no-update-redirect"]
    if scenario == "health":
        arguments += ["--update-health", str(tmp_path / "health.json")]
    monkeypatch.setattr(update_core, "__file__", str(root / "crossdesk/update_core.py"))
    monkeypatch.setattr(sys, "argv", arguments)
    changes, launches = [], []
    monkeypatch.setattr(update_core.os, "chdir", changes.append)
    monkeypatch.setattr(update_core.os, "execv", lambda *args: launches.append(args))
    update_core.redirect_if_needed()
    if scenario == "newer":
        assert changes == [target] and len(launches) == 1
        assert "--smoke-test" in launches[0][1] and launches[0][1][-2:] == ["--data-dir", str(data.resolve())]
    else:
        assert not changes and not launches


def test_cancel_marker_prevents_activation(tmp_path):
    root, data, job, parent = make_job(tmp_path)
    (job / "cancel").touch()
    try:
        with pytest.raises(UpdateError):
            update_helper.install(job)
        assert not (data / "updates/active.json").exists()
        assert not list(data.glob("launched-*"))
    finally:
        parent.wait(timeout=5)


def test_expansion_budget_is_checked_before_unpacking(tmp_path, monkeypatch):
    from crossdesk import update_core
    source = make_runtime(tmp_path / "source")
    archive = zip_runtime(source, tmp_path / "download.zip")
    monkeypatch.setattr(update_core, "MAX_EXPANDED", 10)
    with pytest.raises(UpdateError):
        unpack_bundle(archive, tmp_path / "runtime", "0.8.1")


def test_newer_installed_pointer_cannot_be_downgraded_by_stale_window(tmp_path):
    root, data, job, parent = make_job(tmp_path)
    write_json(data / "updates/active.json", {"version": "0.9.0"})
    try:
        with pytest.raises(UpdateError):
            update_helper.install(job)
        assert not (job / "ready.json").exists()
        assert json.loads((data / "updates/active.json").read_text())["version"] == "0.9.0"
    finally:
        parent.wait(timeout=5)


def test_gui_entry_point_consults_bootstrap_before_creating_ui(monkeypatch):
    import crossdesk.app as app
    from crossdesk import update_core
    def intercepted():
        raise SystemExit("bootstrap called")
    monkeypatch.setattr(update_core, "redirect_if_needed", intercepted)
    with pytest.raises(SystemExit, match="bootstrap called"):
        app.main()


def test_real_crossdesk_ui_reports_health_from_isolated_runtime(tmp_path, monkeypatch):
    """Actual App/Windows process; hidden UI, no tray, capture or auto-connect."""
    import shutil
    import crossdesk
    root = Path(crossdesk.__file__).resolve().parent.parent
    data = tmp_path / "real-app-data"
    job = data / "updates/jobs/real-app"
    stage = job / "runtime"
    (stage / "crossdesk").mkdir(parents=True)
    for path in (root / "crossdesk").glob("*.py"):
        shutil.copy2(path, stage / "crossdesk" / path.name)
    shutil.copytree(root / "crossdesk/assets", stage / "crossdesk/assets")
    shutil.copy2(root / "pyproject.toml", stage / "pyproject.toml")
    (stage / "crossdesk/__init__.py").write_text('__version__ = "99.0.0"\n')
    project = stage / "pyproject.toml"
    project.write_text(project.read_text().replace('version = "' + crossdesk.__version__ + '"', 'version = "99.0.0"'))
    files = {path.relative_to(stage).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in stage.rglob("*") if path.is_file()}
    write_json(stage / MANIFEST, {"schema": 1, "version": "99.0.0", "files": files})
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(.2)"], stdout=subprocess.DEVNULL)
    write_json(job / "plan.json", {"root": str(root), "data": str(data), "version": "99.0.0",
        "parent_pid": parent.pid, "parent_started": psutil.Process(parent.pid).create_time()})
    children = []
    script = '''import sys,tkinter as tk
from pathlib import Path
from crossdesk import __version__
from crossdesk.app import App
from crossdesk.update_core import write_json
r=tk.Tk();r.withdraw()
a=App(r,Path(sys.argv[1]),enable_tray=False,allow_autoconnect=False)
r.after(300,lambda:write_json(Path(sys.argv[2]),{'version':__version__}))
r.mainloop()
'''
    def launch_hidden(runtime, directory, health=None, resume=False):
        child = subprocess.Popen([sys.executable, "-c", script, str(directory), str(health)], cwd=runtime,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        children.append(child)
        return child
    monkeypatch.setattr(update_helper, "launch", launch_hidden)
    try:
        result = update_helper.install(job)
        assert result["ok"] and active_runtime(data).name == "99.0.0"
    finally:
        parent.wait(timeout=5)
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def test_detached_helper_snapshot_runs_without_importing_installed_app(tmp_path):
    import shutil
    from crossdesk import update_core
    root, data, job, parent = make_job(tmp_path)
    shutil.copy2(Path(update_core.__file__), job / "update_core.py")
    shutil.copy2(Path(update_helper.__file__), job / "update_helper.py")
    try:
        completed = subprocess.run([sys.executable, str(job / "update_helper.py")], cwd=job,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=35)
        assert completed.returncode == 0, completed.stderr.decode(errors="replace")
        result = json.loads((job / "result.json").read_text())
        assert result["ok"] and result["version"] == "0.8.1"
        assert json.loads((data / "updates/result.json").read_text()) == result
    finally:
        parent.wait(timeout=5)
        stop_fixture_children(data)
