"""打包「华利弗的小黑屋 / 秘密小屋1 / 秘密小屋2」并发布到 GitHub。

用法：
    python publish_github.py build                 # 只打包，不上传
    python publish_github.py publish               # 打包并上传、生成发行版、更新清单
    python publish_github.py publish --version 2027.1.16

令牌读取顺序：环境变量 GITHUB_TOKEN -> %USERPROFILE%/.config/hlf_secret_garden/github_token.txt
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

from garden_updater import (
    BRANCH,
    COMPONENTS,
    MANIFEST_URL,
    OWNER,
    PART_LIMIT,
    REPO,
    USER_AGENT,
    component_dir,
    fetch_manifest,
    version_key,
)

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
EXCLUDED_ROOT_DIRS = {"logs", "data", "refs", "_icons_原版备份"}
EXCLUDED_ANY_DIRS = {"__pycache__", ".git", ".pytest_cache"}
EXCLUDED_REL_DIRS = {
    "tools/gabu_invite/data",
    "tools/gabu_invite/workspace",
}
EXCLUDED_ROOT_FILES = {"state.json"}
CLIENT_ROOT_SKIP_DIRS = {"cache", "logs"}
CLIENT_ROOT_SKIP_FILES = {
    "fix.ps1",
    "restore.ps1",
    "修复登录器.bat",
    "还原登录器.bat",
}

RELEASE_ROOT = Path(__file__).resolve().parent / "_release"


def read_token() -> str:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return token
    p = Path.home() / ".config" / "hlf_secret_garden" / "github_token.txt"
    if p.is_file():
        return p.read_text(encoding="utf-8").strip()
    raise SystemExit("找不到 GitHub 令牌：请设置 GITHUB_TOKEN 或写入 %s" % p)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _excluded_dir(rel: str) -> bool:
    rel = rel.replace("\\", "/").strip("/")
    if rel in EXCLUDED_REL_DIRS:
        return True
    for x in EXCLUDED_REL_DIRS:
        if rel.startswith(x + "/"):
            return True
    return False


def build_zip(key: str, version: str, out_dir: Path) -> Path:
    src = component_dir(key)
    if not src.is_dir():
        raise SystemExit("找不到组件目录：%s" % src)
    top = COMPONENTS[key]["dir"]
    is_client = key in ("client1", "client2")
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / ("%s-%s.zip" % (KEY_SLUG[key], version))
    count = 0
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zf:
        for dirpath, dirnames, filenames in os.walk(src):
            rel_dir = os.path.relpath(dirpath, src)
            if rel_dir == ".":
                rel_dir = ""
            rel_dir = rel_dir.replace("\\", "/")

            kept = []
            for d in dirnames:
                rel = (rel_dir + "/" + d).strip("/")
                low_d = d.lower()
                if d in EXCLUDED_ANY_DIRS:
                    continue
                if is_client:
                    if not rel_dir and (
                        low_d in CLIENT_ROOT_SKIP_DIRS
                        or low_d.startswith("user-data")
                    ):
                        continue
                else:
                    if rel_dir == "tools" and d != "gabu_invite":
                        continue
                    if not rel_dir and d in EXCLUDED_ROOT_DIRS:
                        continue
                    if _excluded_dir(rel):
                        continue
                kept.append(d)
            dirnames[:] = kept

            for fn in filenames:
                rel = (rel_dir + "/" + fn).strip("/")
                low_fn = fn.lower()
                if fn == ".garden_version":
                    continue
                if is_client:
                    if fn in CLIENT_ROOT_SKIP_FILES:
                        continue
                    if low_fn.endswith((".log", ".lnk")):
                        continue
                    if low_fn.startswith(("app.asar.bak-", "app.asar.backup-")):
                        continue
                else:
                    if rel_dir == "tools":
                        continue
                    if not rel_dir and fn in EXCLUDED_ROOT_FILES:
                        continue
                    if fn.endswith((".pyc", ".pyo", ".log")):
                        continue
                full = Path(dirpath) / fn
                if not full.is_file():
                    continue
                arcname = top + "/" + rel
                zf.write(full, arcname)
                count += 1
    if count == 0:
        raise SystemExit("打包结果为空：%s" % src)
    print("  打包 %-12s -> %s（%.1f MB，%d 个文件）" % (
        key, zip_path.name, zip_path.stat().st_size / 1024 / 1024, count
    ))
    return zip_path


KEY_SLUG = {
    "master": "master",
    "secret1": "secret1",
    "secret2": "secret2",
    "client1": "client1",
    "client2": "client2",
}
DEFAULT_BUILD_KEYS = ("secret1", "secret2", "master", "client1", "client2")


def split_archive(zip_path: Path, out_dir: Path) -> list[dict]:
    size = zip_path.stat().st_size
    if size <= PART_LIMIT:
        return [{
            "name": zip_path.name,
            "local": str(zip_path),
            "size": size,
            "sha256": _sha256(zip_path),
        }]
    parts = []
    index = 1
    with zip_path.open("rb") as src:
        while True:
            chunk = src.read(PART_LIMIT)
            if not chunk:
                break
            part_name = "%s.part%03d" % (zip_path.name, index)
            part_path = out_dir / part_name
            part_path.write_bytes(chunk)
            parts.append({
                "name": part_name,
                "local": str(part_path),
                "size": part_path.stat().st_size,
                "sha256": _sha256(part_path),
            })
            index += 1
    return parts


def build_all(version: str, keys: list[str] | None = None,
              notes: str = "") -> tuple[Path, dict]:
    selected = list(keys) if keys else list(DEFAULT_BUILD_KEYS)
    unknown = [k for k in selected if k not in KEY_SLUG and k != "launcher"]
    if unknown:
        raise SystemExit("未知组件：%s" % ", ".join(unknown))
    component_keys = [k for k in selected if k in KEY_SLUG]
    out_dir = RELEASE_ROOT / version
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": 1,
        "version": version,
        "publishedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "components": {},
    }
    if notes:
        manifest["announcement"] = {
            "version": version,
            "notes": notes,
            "publishedAt": manifest["publishedAt"],
        }
    print("开始打包版本 %s（%s）" % (version, "、".join(selected)))
    for key in component_keys:
        zip_path = build_zip(key, version, out_dir)
        parts = split_archive(zip_path, out_dir)
        manifest["components"][key] = {
            "version": version,
            "archive_name": zip_path.name,
            "archive_size": zip_path.stat().st_size,
            "archive_sha256": _sha256(zip_path),
            "parts": [
                {
                    "name": p["name"],
                    "url": "",
                    "size": p["size"],
                    "sha256": p["sha256"],
                }
                for p in parts
            ],
        }
        for p in parts:
            p["component"] = key
            p["tag"] = "v" + version
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "parts.json").write_text(
        json.dumps(
            [p for k in component_keys
             for p in _parts_for_key(out_dir, k, manifest)],
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    return out_dir, manifest


def _parts_for_key(out_dir: Path, key: str, manifest: dict) -> list[dict]:
    # split_archive 已经写出了分卷；从清单还原本地路径
    out = []
    entry = manifest["components"][key]
    for i, part in enumerate(entry["parts"], 1):
        out.append({
            "name": part["name"],
            "local": str(out_dir / part["name"]),
            "size": part["size"],
            "sha256": part["sha256"],
            "component": key,
            "tag": "v" + manifest["version"],
        })
    return out


def _request(method: str, path: str, token: str, fields: dict | None = None,
             timeout: float = 60):
    url = API + path
    params = dict(fields or {})
    last_err = None
    for attempt in range(1, 4):
        data = None
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": "Bearer " + token,
        }
        req_url = url
        if method.upper() == "GET":
            if params:
                sep = "&" if "?" in req_url else "?"
                req_url = req_url + sep + urllib.parse.urlencode(params)
        elif params:
            data = json.dumps(params, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(
            req_url, data=data, headers=headers, method=method.upper()
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            if not raw:
                return None
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                return raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            last_err = "HTTP %s %s" % (e.code, body[:400])
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 * attempt)
                continue
            raise RuntimeError("GitHub API %s %s 失败：%s" % (method, path, last_err))
        except Exception as e:
            last_err = str(e)
            if attempt < 3:
                time.sleep(2 * attempt)
                continue
    raise RuntimeError("GitHub API %s %s 失败：%s" % (method, path, last_err))


class _Multipart:
    """带进度的小型 multipart 上传（避免把 90MB 整个读进内存）。"""

    def __init__(self, fields: dict[str, str], file_path: Path, field_name: str = "file"):
        self.boundary = "----HLF" + uuid.uuid4().hex
        parts = []
        for k, v in fields.items():
            parts.append(
                ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                 % (self.boundary, k, v)).encode("utf-8")
            )
        mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        parts.append(
            ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
             "Content-Type: %s\r\n\r\n"
             % (self.boundary, field_name, file_path.name, mime)).encode("utf-8")
        )
        self.head = b"".join(parts)
        self.file_path = file_path
        self.tail = ("\r\n--%s--\r\n" % self.boundary).encode("utf-8")
        self.total = len(self.head) + file_path.stat().st_size + len(self.tail)


def upload_asset(token: str, release_id, file_path: Path, asset_name: str | None = None,
                 timeout: float = 600):
    """上传单个附件到 GitHub Release；asset_name 可指定 ASCII 文件名。"""
    import http.client

    name = urllib.parse.quote(asset_name or file_path.name)
    url = "%s/repos/%s/%s/releases/%s/assets?name=%s" % (
        UPLOADS, OWNER, REPO, release_id, name
    )
    size = file_path.stat().st_size
    mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    u = urllib.parse.urlparse(url)
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout)
    conn.putrequest("POST", u.path + ("?" + u.query if u.query else ""))
    conn.putheader("User-Agent", USER_AGENT)
    conn.putheader("Authorization", "Bearer " + token)
    conn.putheader("Accept", "application/vnd.github+json")
    conn.putheader("Content-Type", mime)
    conn.putheader("Content-Length", str(size))
    conn.endheaders()
    with file_path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            conn.send(chunk)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    if resp.status < 200 or resp.status >= 300:
        raise RuntimeError("上传失败 HTTP %s：%s" % (resp.status, raw[:500]))
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return raw.decode("utf-8", "replace")


def ensure_release(token: str, tag: str, version: str, notes: str = "") -> dict:
    try:
        rel = _request("GET", "/repos/%s/%s/releases/tags/%s" % (OWNER, REPO, tag), token)
        if isinstance(rel, dict) and rel.get("id"):
            print("  使用已有发行版 %s（id=%s）" % (tag, rel.get("id")))
            return rel
    except Exception as e:
        if "HTTP 404" not in str(e):
            raise
    body = notes or ("华利弗的秘密花园组件更新 %s" % version)
    rel = _request("POST", "/repos/%s/%s/releases" % (OWNER, REPO), token, {
        "tag_name": tag,
        "name": "v" + version,
        "body": body,
        "target_commitish": BRANCH,
        "draft": False,
        "prerelease": False,
    })
    print("  创建发行版 %s（id=%s）" % (tag, rel.get("id")))
    return rel


def _asset_url(asset: dict, tag: str, filename: str) -> str:
    v = asset.get("browser_download_url") if isinstance(asset, dict) else None
    if v and str(v).startswith("http"):
        return str(v)
    return "https://github.com/%s/%s/releases/download/%s/%s" % (
        OWNER, REPO, tag, urllib.parse.quote(filename)
    )


def _asset_name(asset_or_resp, fallback: str) -> str:
    if isinstance(asset_or_resp, dict):
        return str(asset_or_resp.get("name") or fallback)
    if isinstance(asset_or_resp, list) and asset_or_resp:
        return _asset_name(asset_or_resp[-1], fallback)
    return fallback


def upload_release(token: str, version: str, out_dir: Path, manifest: dict,
                   keys: list[str] | None = None, upload_exe: bool = False,
                   notes: str = "") -> dict:
    tag = "v" + version
    selected_raw = list(keys) if keys is not None else list(DEFAULT_BUILD_KEYS)
    selected = [k for k in selected_raw if k in KEY_SLUG]
    rel = ensure_release(token, tag, version, notes=notes)
    release_id = rel.get("id")
    if not release_id:
        raise SystemExit("创建发行版失败：%s" % rel)

    existing = {}
    for a in rel.get("assets") or []:
        if isinstance(a, dict) and a.get("name"):
            existing[str(a["name"])] = a

    for key in selected:
        entry = manifest["components"][key]
        for part in entry["parts"]:
            local = out_dir / part["name"]
            if not local.is_file():
                raise SystemExit("缺少分卷：%s" % local)
            print("  上传 %s（%.1f MB）..." % (part["name"], local.stat().st_size / 1024 / 1024))
            if part["name"] in existing:
                asset = existing[part["name"]]
                print("    已存在，跳过上传")
            else:
                resp = upload_asset(token, release_id, local)
                if isinstance(resp, list):
                    asset = resp[-1] if resp else {}
                else:
                    asset = resp if isinstance(resp, dict) else {}
            part["url"] = _asset_url(asset, tag, part["name"])

    remote = {}
    try:
        remote = fetch_manifest(timeout=20)
    except Exception as e:
        if set(selected) != set(DEFAULT_BUILD_KEYS):
            raise SystemExit("无法读取现有清单，不能只发布部分组件：%s" % e)

    merged_components = dict(remote.get("components") or {})
    merged_components.update(manifest["components"])
    merged = {
        "schema": 1,
        "version": version,
        "publishedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "components": merged_components,
    }
    if remote.get("launcher") and not upload_exe:
        merged["launcher"] = remote["launcher"]

    announcements = dict(remote.get("announcements") or {})
    if notes:
        entry = {
            "version": version,
            "notes": notes,
            "publishedAt": merged["publishedAt"],
        }
        announcements[version] = entry
        merged["announcement"] = entry
    elif remote.get("announcement"):
        merged["announcement"] = remote["announcement"]
    if announcements:
        merged["announcements"] = announcements

    if upload_exe:
        exe_path = Path(__file__).resolve().parent / "_exe" / "dist" / "华利弗的秘密花园.exe"
        if not exe_path.is_file():
            raise SystemExit("找不到 EXE：%s" % exe_path)
        name = exe_path.name
        asset_name = "ValeforSecretGarden-%s.exe" % version
        print("  上传 %s（%.1f MB）..." % (name, exe_path.stat().st_size / 1024 / 1024))
        if asset_name in existing:
            asset = existing[asset_name]
            print("    已存在，跳过上传")
        else:
            resp = upload_asset(token, release_id, exe_path, asset_name)
            asset = resp if isinstance(resp, dict) else {}
        merged["launcher"] = {
            "version": version,
            "name": name,
            "url": _asset_url(asset, tag, asset_name),
            "size": exe_path.stat().st_size,
            "sha256": _sha256(exe_path),
        }

    text = json.dumps(merged, ensure_ascii=False, indent=2)
    upsert_file(token, "hot-update/manifest.json", text.encode("utf-8"),
                "更新组件清单 %s" % version)
    (out_dir / "manifest.json").write_text(text, encoding="utf-8")
    print("  清单已更新：%s" % MANIFEST_URL)
    return merged


def _get_file_sha(token: str, path: str) -> str | None:
    try:
        data = _request(
            "GET",
            "/repos/%s/%s/contents/%s?ref=%s" % (
                OWNER, REPO, urllib.parse.quote(path, safe="/"), BRANCH),
            token,
        )
        if isinstance(data, dict):
            return data.get("sha")
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("path") == path:
                    return item.get("sha")
    except Exception as e:
        if "HTTP 404" in str(e):
            return None
        raise
    return None


def upsert_file(token: str, path: str, content: bytes, message: str) -> None:
    sha = _get_file_sha(token, path)
    fields = {
        "content": base64.b64encode(content).decode("ascii"),
        "message": message,
        "branch": BRANCH,
    }
    if sha:
        fields["sha"] = sha
    _request(
        "PUT",
        "/repos/%s/%s/contents/%s" % (OWNER, REPO, urllib.parse.quote(path, safe="/")),
        token,
        fields,
    )


def _next_version(remote_version: str) -> str:
    """递增版本号：在线上当前版本最后一段数字 +1（不再按日期生成）。"""
    nums = re.findall(r"\d+", str(remote_version or ""))
    if not nums:
        return ""
    out = list(nums)
    out[-1] = str(int(out[-1]) + 1)
    return ".".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("action", nargs="?", default="publish", choices=("build", "publish"))
    ap.add_argument("--version", default="", help="递增版本号；不填则读取线上版本最后一段 +1")
    ap.add_argument("--notes", default="", help="简要更新概要：写入发行版说明与更新公告")
    ap.add_argument("--only", default="", help="只打包/发布这些组件，逗号分隔，如 client1,client2")
    ap.add_argument("--with-exe", action="store_true", help="同时上传最新独立 EXE 并写入清单")
    args = ap.parse_args(argv)
    version = args.version.strip()
    if not version:
        try:
            remote_now = fetch_manifest(timeout=20)
            version = _next_version(str(remote_now.get("version") or ""))
        except Exception as e:
            raise SystemExit("无法读取线上版本自动递增，请用 --version 指定递增版本号：%s" % e)
        if not version:
            raise SystemExit("线上版本号格式无法递增，请用 --version 指定递增版本号")
    notes = args.notes.strip()
    if args.action == "publish" and not notes:
        raise SystemExit("发布新版本时必须用 --notes 写一条简要更新概要。")
    keys = [x.strip() for x in args.only.split(",") if x.strip()] or None
    if keys and "launcher" in keys and not args.with_exe:
        raise SystemExit("发布 launcher 时必须同时加 --with-exe")
    out_dir, manifest = build_all(version, keys, notes=notes)
    if args.action == "build":
        print("打包完成：%s" % out_dir)
        return 0
    token = read_token()
    upload_release(token, version, out_dir, manifest, keys=keys,
                   upload_exe=args.with_exe, notes=notes)
    print("发布完成：%s" % out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())