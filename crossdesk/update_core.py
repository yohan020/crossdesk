"""Bounded GitHub release downloads and immutable, verified runtime bundles."""

import ast
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from zipfile import ZipFile

REPOSITORY = "yohan020/crossdesk"
API = f"https://api.github.com/repos/{REPOSITORY}"
MAX_DOWNLOAD, MAX_EXPANDED = 32 * 1024**2, 64 * 1024**2
MANIFEST = "update_manifest.json"


class UpdateError(Exception):
    pass


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", value):
        raise UpdateError("업데이트 버전 형식이 올바르지 않습니다.")
    return tuple(map(int, value.split(".")))


def safe_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", name):
        raise UpdateError("업데이트 파일 경로가 올바르지 않습니다.")
    path = PurePosixPath(name)
    if path.is_absolute() or path.as_posix() != name or any(p in (".", "..") or p.startswith(".") for p in path.parts):
        raise UpdateError("업데이트 파일 경로가 올바르지 않습니다.")
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    if any(part.split(".")[0].upper() in reserved for part in path.parts):
        raise UpdateError("예약된 업데이트 파일 이름입니다.")
    allowed = name in ("README.md", "pyproject.toml", "start_mac.command", "start_windows.bat")
    allowed |= (len(path.parts) == 2 and path.parts[0] == "crossdesk" and path.suffix == ".py")
    allowed |= (len(path.parts) == 3 and path.parts[:2] == ("crossdesk", "assets") and path.suffix in (".png", ".ico", ".icns"))
    allowed |= (len(path.parts) == 2 and path.parts[0] == "docs" and path.suffix == ".md")
    if not allowed:
        raise UpdateError("배포 대상이 아닌 파일이 포함되어 있습니다.")
    return name


def read_json(path, limit=256 * 1024):
    if path.stat().st_size > limit:
        raise UpdateError("업데이트 정보가 너무 큽니다.")
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def dependency_profile(root):
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return project.get("requires-python"), sorted(project.get("dependencies", []))


def project_version(root):
    return tomllib.loads((Path(root) / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def verify_bundle(root, expected=None):
    root = Path(root)
    if root.is_symlink() or (root / MANIFEST).is_symlink():
        raise UpdateError("업데이트 파일 목록 경로가 올바르지 않습니다.")
    manifest = read_json(root / MANIFEST)
    if not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != 1:
        raise UpdateError("지원하지 않는 업데이트 패키지입니다.")
    version_tuple(manifest.get("version"))
    if expected is not None and manifest["version"] != expected:
        raise UpdateError("배포 버전과 패키지 버전이 다릅니다.")
    files = manifest.get("files")
    required = {"crossdesk/__init__.py", "crossdesk/__main__.py", "crossdesk/app.py",
                "crossdesk/update_core.py", "crossdesk/update_helper.py", "pyproject.toml"}
    if not isinstance(files, dict) or not 1 <= len(files) <= 1000 or not required <= files.keys():
        raise UpdateError("필수 업데이트 파일이 없습니다.")
    seen, total = set(), 0
    for name, digest in files.items():
        safe_name(name)
        if name.casefold() in seen or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise UpdateError("업데이트 파일 목록이 올바르지 않습니다.")
        seen.add(name.casefold())
        path = root / name
        if any(p.is_symlink() for p in (path, *path.parents) if p != root.parent):
            raise UpdateError("심볼릭 링크가 있는 업데이트 경로는 사용할 수 없습니다.")
        total += path.stat().st_size
        if total > MAX_EXPANDED or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise UpdateError("업데이트 파일의 무결성을 확인할 수 없습니다.")
    tree = ast.parse((root / "crossdesk/__init__.py").read_text(encoding="utf-8"))
    versions = [ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets)]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if versions != [manifest["version"]] or project.get("version") != manifest["version"]:
        raise UpdateError("패키지 내부의 버전 정보가 다릅니다.")
    return manifest


def unpack_bundle(archive, destination, expected):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    with ZipFile(archive) as bundle:
        entries, total = {}, 0
        if len(bundle.infolist()) > 1001:
            raise UpdateError("업데이트 파일이 너무 많습니다.")
        for entry in bundle.infolist():
            if not entry.filename.startswith("CrossDesk/") or entry.is_dir():
                raise UpdateError("업데이트 압축 구조가 올바르지 않습니다.")
            name = entry.filename[len("CrossDesk/"):]
            if name != MANIFEST:
                safe_name(name)
            if name.casefold() in entries or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG):
                raise UpdateError("중복 파일이나 특수 파일이 포함되어 있습니다.")
            total += entry.file_size
            if total > MAX_EXPANDED or entry.file_size > MAX_DOWNLOAD:
                raise UpdateError("업데이트 압축 크기가 제한을 초과했습니다.")
            entries[name.casefold()] = (name, entry)
        if MANIFEST not in entries:
            raise UpdateError("업데이트 파일 목록이 없습니다.")
        for name, entry in entries.values():
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(entry) as source, target.open("wb") as output:
                remaining = entry.file_size
                while remaining:
                    chunk = source.read(min(65536, remaining))
                    if not chunk:
                        raise UpdateError("업데이트 압축이 잘렸습니다.")
                    output.write(chunk)
                    remaining -= len(chunk)
            target.chmod(0o755 if name == "start_mac.command" else 0o644)
    manifest = verify_bundle(destination, expected)
    if {name for name, _ in entries.values()} != set(manifest["files"]) | {MANIFEST}:
        raise UpdateError("목록에 없는 업데이트 파일이 포함되어 있습니다.")
    return destination


class GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlsplit
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username or parsed.hostname not in {
                "api.github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}:
            raise UpdateError("허용되지 않은 업데이트 다운로드 주소입니다.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class Release:
    version: str
    asset_id: int
    size: int
    digest: str
    notes: str


class ReleaseClient:
    def __init__(self, opener=None):
        self.opener = opener or urllib.request.build_opener(GitHubRedirect())

    def _open(self, path, accept):
        request = urllib.request.Request(API + path, headers={"Accept": accept,
            "User-Agent": "CrossDesk-Updater", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            return self.opener.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise UpdateError("아직 배포된 업데이트가 없거나 저장소에 접근할 수 없습니다.") from None
            if error.code in (403, 429):
                raise UpdateError("GitHub 요청 한도에 도달했습니다. 잠시 후 다시 확인하세요.") from None
            raise UpdateError("업데이트 서버에 연결할 수 없습니다.") from None
        except (OSError, urllib.error.URLError):
            raise UpdateError("인터넷 연결을 확인한 뒤 다시 시도하세요.") from None

    def latest(self):
        with self._open("/releases/latest", "application/vnd.github+json") as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise UpdateError("배포 정보가 너무 큽니다.")
        value = json.loads(raw)
        version = value.get("tag_name", "").removeprefix("v")
        version_tuple(version)
        if value.get("draft") or value.get("prerelease"):
            raise UpdateError("정식 배포 버전이 아닙니다.")
        assets = [a for a in value.get("assets", []) if a.get("name") == f"CrossDesk-{version}-update.zip"]
        if len(assets) != 1:
            raise UpdateError("자동 업데이트용 파일이 아직 준비되지 않았습니다.")
        asset = assets[0]
        digest = asset.get("digest", "")
        if (type(asset.get("id")) is not int or asset["id"] <= 0
                or type(asset.get("size")) is not int or not 0 < asset["size"] <= MAX_DOWNLOAD
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
            raise UpdateError("배포 파일의 크기 또는 무결성 정보가 올바르지 않습니다.")
        return Release(version, asset["id"], asset["size"], digest[7:], str(value.get("body") or "")[:4000])

    def download(self, release, target, cancel=None):
        digest, size = hashlib.sha256(), 0
        deadline = time.monotonic() + 120
        with self._open(f"/releases/assets/{release.asset_id}", "application/octet-stream") as response, Path(target).open("wb") as output:
            while True:
                if cancel is not None and cancel.is_set():
                    raise UpdateError("업데이트 다운로드를 취소했습니다.")
                if time.monotonic() > deadline:
                    raise UpdateError("업데이트 다운로드 시간이 초과되었습니다. 다시 시도하세요.")
                chunk = (response.read1 if hasattr(response, "read1") else response.read)(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > release.size or size > MAX_DOWNLOAD:
                    raise UpdateError("배포 파일이 크기 제한을 초과했습니다.")
                output.write(chunk)
                digest.update(chunk)
        if size != release.size or digest.hexdigest() != release.digest:
            raise UpdateError("다운로드 파일의 무결성을 확인할 수 없습니다. 다시 시도하세요.")


def active_runtime(data):
    updates = Path(data).resolve() / "updates"
    record = read_json(updates / "active.json", 4096)
    version = record["version"]
    version_tuple(version)
    target = updates / "versions" / version
    verify_bundle(target, version)
    return target


def redirect_if_needed():
    """Original launchers remain a stable bootstrap; source/venv are untouched."""
    import argparse
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--data-dir", type=Path, default=Path.cwd() / ".crossdesk")
    parser.add_argument("--update-health")
    parser.add_argument("--no-update-redirect", action="store_true")
    args, _ = parser.parse_known_args()
    if args.no_update_redirect or args.update_health:
        return
    root = Path(__file__).resolve().parent.parent
    data = args.data_dir.resolve()
    try:
        target = active_runtime(data)
        current = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        if target == root or version_tuple(target.name) <= version_tuple(current):
            return
        if dependency_profile(root) != dependency_profile(target):
            return
    except (OSError, ValueError, KeyError, TypeError, AttributeError, UpdateError, SyntaxError):
        return  # A corrupt/incompatible runtime falls back to the original app.
    os.chdir(target)
    os.execv(sys.executable, [sys.executable, "-m", "crossdesk", *sys.argv[1:], "--data-dir", str(data)])
