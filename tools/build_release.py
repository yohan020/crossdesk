"""Build source/bootstrap and verified runtime assets for GitHub Releases."""

from pathlib import Path
import hashlib
import json
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from crossdesk import __version__
from crossdesk.update_core import safe_name


def build(root, output):
    runtime = [root / name for name in ("README.md", "pyproject.toml", "start_mac.command", "start_windows.bat")]
    for pattern in ("crossdesk/*.py", "crossdesk/assets/*", "docs/*.md"):
        runtime.extend(p for p in root.glob(pattern) if p.is_file())
    runtime = sorted(set(runtime))
    files = {safe_name(p.relative_to(root).as_posix()): hashlib.sha256(p.read_bytes()).hexdigest() for p in runtime}
    manifest = json.dumps({"schema": 1, "version": __version__, "files": files}, ensure_ascii=False, indent=2).encode()
    source = set(runtime) | {root / ".gitignore", root / ".gitattributes"}
    for pattern in ("tests/*.py", "tools/*.py"):
        source.update(p for p in root.glob(pattern) if p.is_file())
    output.mkdir(parents=True, exist_ok=True)
    for kind, paths in (("update", runtime), ("source", sorted(source))):
        archive = output / f"CrossDesk-{__version__}-{kind}.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
            for path in paths:
                name = path.relative_to(root).as_posix()
                info = ZipInfo.from_file(path, "CrossDesk/" + name)
                if name == "start_mac.command":
                    info.create_system, info.external_attr = 3, 0o100755 << 16
                bundle.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
            bundle.writestr("CrossDesk/update_manifest.json", manifest)
        with ZipFile(archive) as bundle:
            assert bundle.testzip() is None
        print(f"{archive.name}: {archive.stat().st_size} bytes")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    build(root, root / "dist")
