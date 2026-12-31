"""华利弗的秘密花园：组件检测、下载、校验与热更新。

只使用 Python 标准库，既能被 run_garden.py 调用，也能被 publish_github.py 复用。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

OWNER = "flyk182"
REPO = "valefor-secret-garden"
BRANCH = "main"
MANIFEST_URL = (
    "https://raw.githubusercontent.com/%s/%s/%s/hot-update/manifest.json"
    % (OWNER, REPO, BRANCH)
)
MANIFEST_API_URL = (
    "https://api.github.com/repos/%s/%s/contents/hot-update/manifest.json?ref=%s"
    % (OWNER, REPO, BRANCH)
)
USER_AGENT = "HLFSecretGarden/1.0"
PART_LIMIT = 90 * 1024 * 1024  # 沿用 90MB 分卷，上传稳定且兼容已有分卷缓存

COMPONENTS = {
    "master": {
        "dir": "华利弗的小黑屋",
        "label": "小黑屋",
        "entry": "run_gui.py",
        "preserve": ("logs", "data", "state.json"),
    },
    "secret1": {
        "dir": "华利弗的秘密小屋1",
        "label": "1P 脚本",
        "entry": "run.py",
        "preserve": ("logs",),
    },
    "secret2": {
        "dir": "华利弗的秘密小屋2",
        "label": "2P 脚本",
        "entry": "run.py",
        "preserve": ("logs",),
    },
    "client1": {
        "dir": "CraveSaga-0.1.8-win-x64",
        "label": "1P 客户端",
        "entry": "Crave Saga.exe",
        "preserve": ("user-data-9223", "user-data-9224", "logs"),
        "extra_dirs": ("F:/CraveSaga-0.1.8-win-x64",),
    },
    "client2": {
        "dir": "CraveSaga-0.1.6-win-x64",
        "label": "2P 客户端",
        "entry": "Crave Saga.exe",
        "preserve": ("user-data-9223", "user-data-9224", "logs"),
        "extra_dirs": ("F:/CraveSaga-0.1.6-win-x64",),
    },
}


class UpdateError(RuntimeError):
    """下载或更新失败，消息可直接显示给用户。"""


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def components_root() -> Path:
    return app_dir() / "components"


def component_dir(key: str) -> Path:
    """优先使用已存在的组件目录；都不存在时默认放到 components/<名称>。"""
    info = COMPONENTS[key]
    name = info["dir"]
    env_root = os.environ.get("HLF_COMPONENTS_ROOT", "").strip()
    if env_root:
        return Path(env_root) / name
    here = app_dir()
    candidates = [here / "components" / name]
    if here.parent != here:
        candidates.append(here.parent / name)
    for extra in info.get("extra_dirs", ()):
        candidates.append(Path(extra))
    candidates.append(Path("G:/") / name)
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[0]


def find_component_entry(key: str) -> str | None:
    folder = component_dir(key)
    if not folder.is_dir():
        return None
    candidates = [COMPONENTS[key]["entry"]]
    if key == "master":
        candidates += ["run.py", "华利弗的小黑屋.exe"]
    else:
        suffix = "1" if key == "secret1" else "2"
        candidates += [
            "华利弗的秘密小屋%s.exe" % suffix,
            "run_gui.py",
            "main.py",
        ]
    for name in candidates:
        path = folder / name
        if path.is_file():
            return str(path)
    return None


def read_local_version(key: str) -> str | None:
    path = component_dir(key) / ".garden_version"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ver = str(data.get("version") or "").strip()
        return ver or None
    except Exception:
        return None


def _write_local_version(folder: Path, key: str, version: str) -> None:
    payload = {
        "version": version,
        "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "component": key,
    }
    (folder / ".garden_version").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(version or "")))


def has_update(local_version: str | None, remote_version: str) -> bool:
    if not local_version:
        return True
    return version_key(remote_version) > version_key(local_version)


def _open_url(url: str, headers: dict | None = None, timeout: float = 30):
    hdr = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, headers=hdr)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except Exception as e:
        msg = str(e).lower()
        # 部分云电脑/代理环境缺少中间证书，Python 自带证书库校验会失败。
        # 仅在证书校验失败时降级为不校验证书；下载包仍会做清单里的 SHA-256 校验。
        if "certificate_verify_failed" in msg or "certificate verify failed" in msg:
            ctx = ssl._create_unverified_context()
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        raise


def fetch_manifest(timeout: float = 20.0) -> dict:
    stamp = int(time.time() * 1000)
    errors = []

    def _pick(data):
        if not isinstance(data, dict) or not isinstance(data.get("components"), dict):
            raise UpdateError("更新清单格式不正确")
        return data

    # GitHub raw 可能存在缓存，优先走 API contents 拿最新内容。
    try:
        url = "%s&t=%d" % (MANIFEST_API_URL, stamp)
        with _open_url(url, headers={"Accept": "application/vnd.github+json"}, timeout=timeout) as resp:
            outer = json.loads(resp.read().decode("utf-8-sig"))
        if not isinstance(outer, dict) or not outer.get("content"):
            raise UpdateError("API 返回内容为空")
        raw = base64.b64decode(outer["content"])
        return _pick(json.loads(raw.decode("utf-8-sig")))
    except Exception as e:
        errors.append("API: %s" % e)

    try:
        url = "%s?t=%d" % (MANIFEST_URL, stamp)
        with _open_url(url, timeout=timeout) as resp:
            raw = resp.read()
        return _pick(json.loads(raw.decode("utf-8-sig")))
    except Exception as e:
        errors.append("Raw: %s" % e)

    raise UpdateError("读取更新清单失败：%s" % "；".join(errors))


def manifest_version(manifest: dict, key: str) -> str | None:
    entry = (manifest.get("components") or {}).get(key) or {}
    ver = entry.get("version")
    return str(ver) if ver else None


def get_component_status(key: str, manifest: dict | None = None) -> dict:
    local = read_local_version(key)
    installed = find_component_entry(key) is not None
    remote = manifest_version(manifest, key) if manifest else None
    return {
        "key": key,
        "label": COMPONENTS[key]["label"],
        "dir": str(component_dir(key)),
        "installed": installed,
        "local_version": local,
        "remote_version": remote,
        "update_available": bool(
            remote and installed and has_update(local, remote)
        ),
    }


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _remove_file(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _download_part(
    url: str,
    dest: Path,
    expected_size: int | None,
    expected_sha: str | None,
    progress_cb=None,
    base_done: int = 0,
    total_all: int | None = None,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err = None
    for attempt in range(1, 4):
        try:
            existing = dest.stat().st_size if dest.exists() else 0
            if expected_size and existing == expected_size:
                if not expected_sha or _sha256_file(dest) == expected_sha:
                    if progress_cb:
                        progress_cb(base_done + existing, total_all)
                    return
                _remove_file(dest)
                existing = 0

            headers = {}
            if existing and expected_size and existing < expected_size:
                headers["Range"] = "bytes=%d-" % existing
            with _open_url(url, headers=headers, timeout=45) as resp:
                status = getattr(resp, "status", 200)
                append = bool(existing and status == 206)
                if not append:
                    existing = 0
                mode = "ab" if append else "wb"
                with dest.open(mode) as f:
                    done = existing
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if progress_cb:
                            progress_cb(base_done + done, total_all)

            actual_size = dest.stat().st_size
            if expected_size and actual_size != expected_size:
                raise UpdateError(
                    "大小不符（期望 %d，实际 %d）" % (expected_size, actual_size)
                )
            if expected_sha:
                actual_sha = _sha256_file(dest)
                if actual_sha.lower() != expected_sha.lower():
                    _remove_file(dest)
                    raise UpdateError("SHA-256 校验失败")
            if progress_cb:
                progress_cb(base_done + actual_size, total_all)
            return
        except Exception as e:
            last_err = e
            if attempt < 3:
                time.sleep(1.5 * attempt)
    raise UpdateError("下载失败：%s（%s）" % (url, last_err))


def _safe_extract(zip_path: Path, target_dir: Path) -> None:
    target_dir = target_dir.resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if not name or name.endswith("/"):
                continue
            # 拒绝绝对路径、盘符、上一级目录
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise UpdateError("压缩包包含非法路径：%s" % name)
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise UpdateError("压缩包包含非法路径：%s" % name)
            out = target_dir.joinpath(*parts).resolve()
            try:
                out.relative_to(target_dir)
            except ValueError:
                raise UpdateError("压缩包路径越界：%s" % name)
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)


def _preserve_old_data(old_dir: Path, new_dir: Path, preserve: tuple[str, ...]) -> None:
    if not old_dir.is_dir():
        return
    for rel in preserve:
        src = old_dir / rel
        if not src.exists():
            continue
        dst = new_dir / rel
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)


def install_component(key: str, manifest: dict, progress_cb=None) -> dict:
    """下载并安装指定组件，返回 {key, version, dir}。"""
    if key not in COMPONENTS:
        raise UpdateError("未知组件：%s" % key)
    entry = (manifest.get("components") or {}).get(key)
    if not isinstance(entry, dict):
        raise UpdateError("更新清单中没有 %s" % key)
    version = str(entry.get("version") or "").strip()
    parts = entry.get("parts") or []
    if not version or not isinstance(parts, list) or not parts:
        raise UpdateError("%s 的更新信息不完整" % COMPONENTS[key]["label"])

    total_all = sum(int(p.get("size") or 0) for p in parts)
    cache_dir = app_dir() / ".update_cache" / ("%s-%s" % (key, version))
    cache_dir.mkdir(parents=True, exist_ok=True)

    downloaded: list[Path] = []
    base_done = 0
    for idx, part in enumerate(parts, 1):
        part_name = os.path.basename(str(part.get("name") or ""))
        url = str(part.get("url") or "")
        if not part_name or not url:
            raise UpdateError("%s 第 %d 个分卷信息不完整" % (key, idx))
        dest = cache_dir / part_name
        size = int(part.get("size") or 0) or None
        sha = str(part.get("sha256") or "") or None
        if progress_cb:
            progress_cb(
                base_done,
                total_all,
                "正在下载%s（%d/%d）" % (COMPONENTS[key]["label"], idx, len(parts)),
            )
            cb = lambda done, total, _msg="正在下载%s" % COMPONENTS[key]["label"], _cb=progress_cb: _cb(done, total, _msg)
        else:
            cb = None
        _download_part(url, dest, size, sha, cb, base_done, total_all)
        downloaded.append(dest)
        base_done += dest.stat().st_size

    archive = cache_dir / ("%s-%s.assembled.zip" % (key, version))
    h = hashlib.sha256()
    with archive.open("wb") as out:
        for part_path in downloaded:
            with part_path.open("rb") as src:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
    archive_sha = str(entry.get("archive_sha256") or "").strip().lower()
    if archive_sha and h.hexdigest().lower() != archive_sha:
        _remove_file(archive)
        raise UpdateError("%s 整包 SHA-256 校验失败" % COMPONENTS[key]["label"])

    target = component_dir(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging_parent = Path(
        tempfile.mkdtemp(prefix=".hlf_new_%s_" % key, dir=str(target.parent))
    )
    backup = None
    try:
        if progress_cb:
            progress_cb(total_all, total_all, "正在解压%s" % COMPONENTS[key]["label"])
        _safe_extract(archive, staging_parent)
        new_dir = staging_parent / target.name
        if not new_dir.is_dir():
            dirs = [p for p in staging_parent.iterdir() if p.is_dir()]
            if len(dirs) == 1:
                new_dir = dirs[0]
            else:
                raise UpdateError("压缩包目录结构不正确")
        _preserve_old_data(target, new_dir, COMPONENTS[key]["preserve"])
        _write_local_version(new_dir, key, version)

        if target.exists():
            backup = target.parent / (
                ".hlf_old_%s_%d" % (key, int(time.time() * 1000))
            )
            try:
                os.replace(target, backup)
            except OSError as e:
                raise UpdateError(
                    "%s 正在运行或被占用，请先关闭后再更新（%s）"
                    % (COMPONENTS[key]["label"], e)
                ) from e
        try:
            os.replace(new_dir, target)
        except Exception:
            if backup and backup.exists() and not target.exists():
                os.replace(backup, target)
                backup = None
            raise UpdateError("替换旧组件失败，已尝试恢复")
        if backup:
            shutil.rmtree(backup, ignore_errors=True)
            backup = None
        return {"key": key, "version": version, "dir": str(target)}
    finally:
        shutil.rmtree(staging_parent, ignore_errors=True)
        if backup and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        if target.is_dir() and (target / ".garden_version").is_file():
            shutil.rmtree(cache_dir, ignore_errors=True)


def update_installed_components(manifest: dict, progress_cb=None) -> list[dict]:
    """更新所有“已安装且远端版本更新”的组件。"""
    results = []
    for key in ("secret1", "secret2", "master", "client1", "client2"):
        st = get_component_status(key, manifest)
        if st["installed"] and st["update_available"]:
            results.append(install_component(key, manifest, progress_cb))
    return results


def get_launcher_status(local_version: str | None, manifest: dict | None = None) -> dict:
    """只看清单里的 launcher 区块，不检查任何组件。"""
    entry = (manifest or {}).get("launcher") or {}
    remote = str(entry.get("version") or "").strip() or None
    local = str(local_version or "").strip() or None
    return {
        "local_version": local,
        "remote_version": remote,
        "update_available": bool(remote and has_update(local, remote)),
    }


def download_launcher_update(manifest: dict, progress_cb=None) -> Path:
    """下载并校验秘密花园启动器 EXE，返回下载后的文件路径。"""
    entry = (manifest or {}).get("launcher")
    if not isinstance(entry, dict):
        raise UpdateError("更新清单中没有启动器信息")
    version = str(entry.get("version") or "").strip()
    url = str(entry.get("url") or "").strip()
    name = os.path.basename(str(entry.get("name") or "").strip()) or "华利弗的秘密花园.exe"
    if not version or not url:
        raise UpdateError("启动器更新信息不完整")
    size = int(entry.get("size") or 0) or None
    sha = str(entry.get("sha256") or "").strip() or None
    cache_dir = app_dir() / ".update_cache" / ("launcher-%s" % version)
    dest = cache_dir / name
    cb = None
    if progress_cb:
        cb = lambda done, total: progress_cb(
            done, total, "正在下载秘密花园启动器"
        )
    _download_part(url, dest, size, sha, cb)
    return dest


def apply_launcher_update(downloaded_exe: Path | str, target_exe: Path | str) -> Path | None:
    """用已下载的新 EXE 替换启动器，返回旧 EXE 备份路径。

    Windows 允许重命名正在运行的 EXE，所以当前进程可以先把自己的 EXE
    改名为 .old，再把 .new 放回原位；新进程启动后由下次启动清理 .old。
    """
    src = Path(downloaded_exe)
    target = Path(target_exe).resolve()
    if not src.is_file():
        raise UpdateError("启动器安装包不存在")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(target.name + ".new")
    try:
        if staging.exists():
            _remove_file(staging)
        shutil.copy2(src, staging)
    except OSError as e:
        raise UpdateError("准备新启动器失败：%s" % e) from e

    backup = None
    if target.exists():
        backup = target.with_name(target.name + ".old")
        if backup.exists():
            try:
                _remove_file(backup)
            except OSError:
                backup = target.with_name(
                    target.name + ".old.%d" % int(time.time())
                )
        try:
            os.replace(target, backup)
        except OSError as e:
            try:
                _remove_file(staging)
            except Exception:
                pass
            raise UpdateError("无法替换启动器（文件可能正被占用）：%s" % e) from e

    try:
        os.replace(staging, target)
    except Exception as e:
        try:
            if target.exists():
                _remove_file(target)
            if backup and backup.exists():
                os.replace(backup, target)
        except Exception:
            pass
        raise UpdateError("安装新启动器失败，已尝试恢复旧版：%s" % e) from e
    # 新版已经写到目标位置，下载缓存（.update_cache/launcher-<版本>/）不再需要
    try:
        if (src.parent.name.startswith("launcher-")
                and src.parent.parent.name == ".update_cache"):
            shutil.rmtree(src.parent, ignore_errors=True)
    except Exception:
        pass
    return backup


def restore_launcher_backup(backup_exe: Path | str | None, target_exe: Path | str) -> None:
    """新启动器拉起失败时，把旧 EXE 恢复回去。"""
    if not backup_exe:
        return
    backup = Path(backup_exe)
    target = Path(target_exe)
    if not backup.is_file():
        return
    try:
        if target.exists():
            _remove_file(target)
        os.replace(backup, target)
    except OSError:
        pass


def cleanup_update_cache(max_age_days: float = 1.0) -> int:
    """清理 .update_cache 里超过保留时间的旧分卷/残留下载目录。

    下载中的目录 mtime 会不断刷新，不会在更新过程中被误删；
    成功安装的组件缓存本来就会立即删除，这里只兜底失败或旧版本的残留。
    """
    root = app_dir() / ".update_cache"
    if not root.is_dir():
        return 0
    cutoff = time.time() - max(0.0, float(max_age_days)) * 86400
    removed = 0
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    for p in entries:
        try:
            if p.is_dir() and p.stat().st_mtime < cutoff:
                shutil.rmtree(p, ignore_errors=True)
                removed += 1
            elif p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def cleanup_own_mei_leftovers(min_age_seconds: float = 3600.0) -> int:
    """清理本启动器以前被强杀时留在系统临时目录的 PyInstaller 解包目录。

    只处理带本启动器打包资源（secret_garden.ico / garden_icon_256.png）的
    _MEI* 目录，跳过当前正在运行的解包目录；用先改名再删除的方式避开
    仍被其他实例占用的目录。"""
    cur = os.path.abspath(getattr(sys, "_MEIPASS", "") or "")
    base = tempfile.gettempdir()
    now = time.time()
    removed = 0
    try:
        names = os.listdir(base)
    except OSError:
        return 0
    for name in names:
        if not name.startswith("_MEI"):
            continue
        p = os.path.join(base, name)
        try:
            if not os.path.isdir(p):
                continue
            if cur and os.path.abspath(p) == cur:
                continue
            if now - os.path.getmtime(p) < min_age_seconds:
                continue
            # 确认是「华利弗的秘密花园」自己的解包目录，不动其他程序
            if not (os.path.isfile(os.path.join(p, "secret_garden.ico"))
                    and os.path.isfile(os.path.join(p, "garden_icon_256.png"))):
                continue
            tmp = p + ".deleting"
            os.rename(p, tmp)
        except OSError:
            continue
        shutil.rmtree(tmp, ignore_errors=True)
        removed += 1
    return removed


def cleanup_launcher_leftovers(target_exe: Path | str) -> int:
    """清理更新过程留下的 .new / .old 文件，返回仍未清掉的残留数量。

    失败不影响启动；旧进程退出稍慢时文件会被占用，由调用方稍后重试。"""
    target = Path(target_exe)
    patterns = (
        target.name + ".new",
        target.name + ".old",
        target.name + ".old.*",
    )
    for pattern in patterns:
        for path in target.parent.glob(pattern):
            try:
                path.unlink()
            except OSError:
                pass
    remaining = 0
    for pattern in patterns:
        try:
            remaining += sum(1 for _ in target.parent.glob(pattern))
        except OSError:
            pass
    return remaining