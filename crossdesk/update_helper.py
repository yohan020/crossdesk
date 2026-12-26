"""Detached installer. Copied beside update_core.py before the old app exits."""

import json
import os
from pathlib import Path
import subprocess
import stat
import sys
import time

import psutil

try:
    from .update_core import UpdateError, dependency_profile, project_version, read_json, verify_bundle, version_tuple, write_json
except ImportError:  # Snapshot executed outside the running package.
    from update_core import UpdateError, dependency_profile, project_version, read_json, verify_bundle, version_tuple, write_json


def launch(root, data, health=None, resume=False):
    arguments = [sys.executable, "-m", "crossdesk", "--data-dir", str(data)]
    if health:
        arguments += ["--update-health", str(health)]
    if resume:
        arguments += ["--resume-sharing"]
    log = (data / "updates" / "restart.log").open("ab")
    try:
        return subprocess.Popen(arguments, cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}))
    finally:
        log.close()


def install(job):
    plan = read_json(job / "plan.json", 8192)
    data, previous_root = Path(plan["data"]).resolve(), Path(plan["root"]).resolve()
    if job.resolve().parent != data / "updates" / "jobs":
        raise UpdateError("업데이트 작업 폴더가 올바르지 않습니다.")
    version = plan["version"]
    version_tuple(version)
    updates, stage = data / "updates", job / "runtime"
    verify_bundle(stage, version)
    if dependency_profile(previous_root) != dependency_profile(stage):
        raise UpdateError("필수 구성 요소가 변경된 버전입니다. 새 설치 파일을 사용해주세요.")
    if updates.is_symlink() or (updates / "versions").is_symlink():
        raise UpdateError("업데이트 설치 경로를 확인해주세요.")
    active = updates / "active.json"
    if active.is_symlink():
        raise UpdateError("업데이트 실행 정보 경로를 확인해주세요.")
    previous = read_json(active, 4096) if active.exists() else None
    lock = updates / "install.lock"
    if lock.exists():
        observed = lock.stat()
        try:
            owner = read_json(lock, 4096)
            process = psutil.Process(owner["pid"])
            stale = abs(process.create_time() - owner["started"]) >= .01
        except psutil.NoSuchProcess:
            stale = True
        except (OSError, ValueError, KeyError, psutil.AccessDenied):
            stale = time.time() - lock.stat().st_mtime > 120
        if stale and lock.stat() == observed:
            lock.unlink(missing_ok=True)
    try:
        handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise UpdateError("다른 업데이트가 진행 중입니다.") from None
    with os.fdopen(handle, "w") as stream:
        json.dump({"pid": os.getpid(), "started": psutil.Process().create_time()}, stream)
    child, changed, parent_finished = None, False, False
    settings_backup, settings_modes = {}, {}
    try:
        previous = read_json(active, 4096) if active.exists() else None
        if (version_tuple(version) <= version_tuple(project_version(previous_root)) or
                (previous and version_tuple(version) <= version_tuple(previous["version"]))):
            raise UpdateError("이미 같은 버전 또는 더 최신 버전이 설치되어 있습니다.")
        write_json(job / "ready.json", {"ready": True})
        try:
            parent = psutil.Process(plan["parent_pid"])
            if abs(parent.create_time() - plan["parent_started"]) < .01:
                parent.wait(timeout=45)
        except psutil.NoSuchProcess:
            pass
        except psutil.TimeoutExpired:
            raise UpdateError("기존 앱이 종료되지 않아 업데이트를 중단했습니다.") from None
        parent_finished = True
        if (job / "cancel").exists():
            raise UpdateError("업데이트를 취소했습니다.")
        for name in ("settings.json", "connections.json"):
            path = data / name
            if path.is_symlink() or (path.exists() and path.stat().st_size > 2 * 1024**2):
                raise UpdateError("기존 설정 파일을 안전하게 백업할 수 없습니다.")
            settings_backup[name] = path.read_bytes() if path.exists() else None
            if settings_backup[name] is not None:
                settings_modes[name] = stat.S_IMODE(path.stat().st_mode)
                backup = job / "backup" / name
                backup.parent.mkdir(exist_ok=True, mode=0o700)
                backup.write_bytes(settings_backup[name])
                backup.chmod(0o600)
        versions = updates / "versions"
        versions.mkdir(exist_ok=True)
        target = versions / version
        if target.exists():
            verify_bundle(target, version)
            if read_json(target / "update_manifest.json") != read_json(stage / "update_manifest.json"):
                raise UpdateError("같은 버전의 다른 설치가 있습니다. 설치 폴더를 확인해주세요.")
        else:
            os.replace(stage, target)
        # Pointer switch is atomic; no application/configuration files are replaced.
        write_json(active, {"version": version})
        changed = True
        health = job / "health.json"
        if health.exists():
            health.unlink()
        child = launch(target, data, health, plan.get("resume") is True)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and child.poll() is None:
            if health.exists():
                try:
                    if read_json(health, 4096).get("version") == version:
                        return {"ok": True, "version": version, "pid": child.pid}
                except (OSError, ValueError):
                    pass
            time.sleep(.1)
        raise UpdateError("새 버전의 시작 확인에 실패해 이전 버전으로 복구했습니다.")
    except Exception as error:
        if child and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        if changed:
            if previous is None:
                active.unlink(missing_ok=True)
            else:
                write_json(active, previous)
            for name, content in settings_backup.items():
                if content is None:
                    (data / name).unlink(missing_ok=True)
                else:
                    temporary = job / ("restore-" + name)
                    temporary.write_bytes(content)
                    temporary.chmod(settings_modes[name])
                    os.replace(temporary, data / name)
        if parent_finished and not (job / "cancel").exists():
            launch(previous_root, data, resume=plan.get("resume") is True)
            error.restarted = True
        raise
    finally:
        lock.unlink(missing_ok=True)


def main():
    job = Path(__file__).resolve().parent
    try:
        result = install(job)
    except Exception as error:
        try:
            plan = read_json(job / "plan.json", 8192)
            if (job / "ready.json").exists() and not (job / "cancel").exists() and not getattr(error, "restarted", False):
                parent_alive = psutil.pid_exists(plan["parent_pid"])
                if not parent_alive:
                    launch(Path(plan["root"]), Path(plan["data"]), resume=plan.get("resume") is True)
        except Exception:
            pass
        result = {"ok": False, "message": str(error) if isinstance(error, UpdateError) else
                  "업데이트를 완료하지 못했습니다. 기존 버전은 보존되어 있습니다."}
    write_json(job / "result.json", result)
    plan = read_json(job / "plan.json", 8192)
    write_json(Path(plan["data"]) / "updates" / "result.json", result)


if __name__ == "__main__":
    main()
