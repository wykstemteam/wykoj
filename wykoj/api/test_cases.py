"""Access to task test cases.

Native/Docker deployments read ``test_cases/<task_id>/`` from disk.  Serverless
deployments (Vercel) have a read-only filesystem and no checkout of the
(very large) test-cases repository, so files are fetched per task from the
GitHub repository configured in ``TEST_CASES_GITHUB`` and cached under the OS
temp directory.  Only the files a page actually needs are downloaded.
"""

from __future__ import annotations

import asyncio
import base64
import json as std_json
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from io import BytesIO
from itertools import count
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from zipfile import ZIP_DEFLATED, ZipFile

import aiofiles
import ujson as json
from aiocache import cached
from aiohttp import ClientResponseError, ClientTimeout
from quart import current_app
from quart.utils import run_sync

from wykoj.config import REPO_ROOT
from wykoj.constants import ALLOWED_LANGUAGES

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
_LISTING_FILE = "_listing.json"
_OVERRIDE_ROOT = "wykoj-test-case-overrides"
_TOMBSTONES = "_deleted.json"

_generation = 0
_locks: Dict[str, asyncio.Lock] = {}


@dataclass(frozen=True)
class SampleTestCase:
    input: str
    output: str
    description: Optional[str] = None


def invalidate_caches() -> None:
    """Force listings to be re-fetched on the next access (webhook)."""
    global _generation
    _generation += 1


def _lock_for(key: str) -> asyncio.Lock:
    lock = _locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _locks[key] = lock
    return lock


def _check_task_id(task_id: str) -> None:
    if not task_id or task_id in (".", "..") or "/" in task_id or "\\" in task_id:
        raise FileNotFoundError(task_id)


def _local_root() -> Path:
    configured = current_app.config.get("TEST_CASES_DIR")
    return Path(configured) if configured else REPO_ROOT / "test_cases"


def _local_task_dir(task_id: str) -> Optional[Path]:
    try:
        _check_task_id(task_id)
    except FileNotFoundError:
        return None
    path = _local_root() / task_id
    return path if path.is_dir() else None


def _github_repo() -> Optional[Tuple[str, str]]:
    url = str(current_app.config.get("TEST_CASES_GITHUB") or "").strip().rstrip("/")
    if not url:
        return None
    if url.startswith("git@github.com:"):
        url = "https://github.com/" + url[len("git@github.com:"):]
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if url.startswith(prefix):
            path = url[len(prefix):]
            break
    else:
        return None
    if path.endswith(".git"):
        path = path[:-4]
    parts = [p for p in path.split("/") if p]
    return (parts[0], parts[1]) if len(parts) >= 2 else None


def _cache_task_dir(task_id: str, owner: str, repo: str) -> Path:
    root = Path(tempfile.gettempdir()) / "wykoj-test-cases" / f"{owner}__{repo}"
    return root / task_id


def _override_dir(task_id: str) -> Path:
    """Temp workspace for edited test cases (before committing them)."""
    return Path(tempfile.gettempdir()) / _OVERRIDE_ROOT / task_id


def _valid_case_name(name: str) -> bool:
    return bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name


def _override_names(task_id: str) -> Set[str]:
    directory = _override_dir(task_id)
    if not directory.is_dir():
        return set()
    return {p.name for p in directory.iterdir() if p.is_file() and p.name != _TOMBSTONES}


def _read_tombstones(task_id: str) -> Set[str]:
    path = _override_dir(task_id) / _TOMBSTONES
    try:
        data = std_json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return set(data) if isinstance(data, list) else set()


def _write_tombstones(task_id: str, names: Set[str]) -> None:
    path = _override_dir(task_id) / _TOMBSTONES
    if not names:
        try:
            path.unlink()
        except OSError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(std_json.dumps(sorted(names)), encoding="utf-8")


def _ref() -> str:
    return str(current_app.config.get("TEST_CASES_REF") or "")


def _auth_headers(accept: str) -> dict:
    headers = {
        "Accept": accept,
        "User-Agent": "wykoj-frontend",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = current_app.config.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def _fetch(
    url: str, *, accept: str, params: Optional[dict] = None, timeout: float = 60.0
) -> bytes:
    async with current_app.session.get(
        url,
        headers=_auth_headers(accept),
        params=params or {},
        timeout=ClientTimeout(total=timeout),
    ) as resp:
        return await resp.read()


async def _fetch_raw(url: str, timeout: float = 120.0) -> bytes:
    """Download a file from raw.githubusercontent.com (private repos need the token)."""
    headers = {"User-Agent": "wykoj-frontend", "Accept": "*/*"}
    token = current_app.config.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with current_app.session.get(
        url, headers=headers, timeout=ClientTimeout(total=timeout)
    ) as resp:
        return await resp.read()


def _read_meta(path: Path) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = std_json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_meta(path: Path, meta: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(std_json.dumps(meta), encoding="utf-8")
    os.replace(tmp, path)


async def _remote_listing(task_id: str) -> Optional[dict]:
    """Directory listing of one task directory on GitHub (cached to /tmp)."""
    repo = _github_repo()
    if repo is None:
        return None
    owner, repo_name = repo
    task_cache = _cache_task_dir(task_id, owner, repo_name)
    meta_path = task_cache / _LISTING_FILE
    ttl = int(current_app.config.get("TEST_CASES_REFRESH_SECONDS", 300))

    async with _lock_for(f"listing:{task_id}"):
        meta = _read_meta(meta_path)
        now = time.time()
        fresh = (
            meta is not None
            and meta.get("generation") == _generation
            and meta.get("ref") == _ref()
            and (ttl <= 0 or now - float(meta.get("fetched_at", 0)) < ttl)
        )
        if fresh:
            return meta

        url = f"{GITHUB_API}/repos/{owner}/{repo_name}/contents/{task_id}"
        params = {"ref": _ref()} if _ref() else {}
        try:
            raw = await _fetch(url, accept="application/vnd.github+json", params=params)
        except ClientResponseError as exc:
            if exc.status == 404:
                return None
            raise
        try:
            entries = std_json.loads(raw)
        except ValueError:
            return None
        if not isinstance(entries, list):
            return None

        files: Dict[str, dict] = {}
        dirs: List[str] = []
        for entry in entries:
            if entry.get("type") == "file":
                files[entry["name"]] = {
                    "sha": entry.get("sha"),
                    "size": entry.get("size"),
                    "url": entry.get("download_url"),
                }
            elif entry.get("type") == "dir":
                dirs.append(entry["name"])
        meta = {
            "fetched_at": now,
            "ref": _ref(),
            "generation": _generation,
            "files": files,
            "dirs": dirs,
        }
        _write_meta(meta_path, meta)
        return meta


async def list_task_files(task_id: str) -> Set[str]:
    """Names of the files in a task's test-case directory."""
    deleted = _read_tombstones(task_id)
    local = _local_task_dir(task_id)
    if local is not None:
        names = {p.name for p in local.iterdir() if p.is_file()}
        if (local / "package").is_dir():
            names.add("package/")
        return (names - deleted) | (_override_names(task_id) - deleted)
    meta = await _remote_listing(task_id)
    if meta is None:
        return _override_names(task_id) - deleted
    names = set(meta.get("files", {}).keys())
    if "package" in meta.get("dirs", []):
        names.add("package/")
    return (names - deleted) | (_override_names(task_id) - deleted)


async def _remote_read(task_id: str, name: str, entry: dict) -> str:
    owner, repo_name = _github_repo()
    task_cache = _cache_task_dir(task_id, owner, repo_name)
    path = task_cache / name
    sha_marker = task_cache / (name + ".sha")
    sha = str(entry.get("sha") or "")

    async with _lock_for(f"file:{task_id}/{name}"):
        if path.is_file() and sha:
            try:
                recorded = sha_marker.read_text(encoding="utf-8")
            except OSError:
                recorded = None
            if recorded == sha:
                async with aiofiles.open(path, encoding="utf-8", errors="replace") as f:
                    return await f.read()
        url = entry.get("url")
        if not url:
            raise FileNotFoundError(name)
        data = await _fetch_raw(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        if sha:
            sha_marker.write_text(sha, encoding="utf-8")
        return data.decode("utf-8", errors="replace")


async def read_task_file(task_id: str, name: str) -> str:
    """Read one file of a task's test-case directory."""
    _check_task_id(task_id)
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise FileNotFoundError(name)
    if name in _read_tombstones(task_id):
        raise FileNotFoundError(name)
    override = _override_dir(task_id) / name
    if override.is_file():
        async with aiofiles.open(override, encoding="utf-8", errors="replace") as f:
            return await f.read()
    local = _local_task_dir(task_id)
    if local is not None:
        path = local / name
        if not path.is_file():
            raise FileNotFoundError(name)
        async with aiofiles.open(path, encoding="utf-8", errors="replace") as f:
            return await f.read()
    meta = await _remote_listing(task_id)
    if meta is None:
        raise FileNotFoundError(name)
    entry = meta.get("files", {}).get(name)
    if not entry:
        raise FileNotFoundError(name)
    return await _remote_read(task_id, name, entry)


async def list_task_file_info(task_id: str) -> List[dict]:
    """Every file of a task's test-case folder: name, size, overridden."""
    info: Dict[str, dict] = {}
    local = _local_task_dir(task_id)
    if local is not None:
        for path in local.iterdir():
            if path.is_file():
                info[path.name] = {
                    "name": path.name,
                    "size": path.stat().st_size,
                    "overridden": False,
                }
    else:
        meta = await _remote_listing(task_id)
        if meta is not None:
            for name, entry in meta.get("files", {}).items():
                info[name] = {
                    "name": name,
                    "size": int(entry.get("size") or 0),
                    "overridden": False,
                }
    for name in _override_names(task_id):
        path = _override_dir(task_id) / name
        info[name] = {
            "name": name,
            "size": path.stat().st_size,
            "overridden": True,
        }
    for name in _read_tombstones(task_id):
        info.pop(name, None)
    return [info[name] for name in sorted(info)]


def clear_task_test_case_overrides(task_id: str) -> int:
    """Discard every temp-workspace edit for one task."""
    _check_task_id(task_id)
    directory = _override_dir(task_id)
    if not directory.is_dir():
        return 0
    removed = 0
    for path in directory.iterdir():
        if path.is_file():
            if path.name != _TOMBSTONES:
                removed += 1
            path.unlink()
    try:
        directory.rmdir()
    except OSError:
        pass
    return removed


async def _commit_github(
    task_id: str, changes: Dict[str, Union[str, bytes]], message: str,
    deletions: Optional[Set[str]] = None,
) -> dict:
    """Commit changed files into the test-cases repo in one atomic commit.

    Uses the Git Data API (blob -> tree -> commit -> ref) so a batch edit
    lands as a single commit instead of one per file.
    """
    repo = _github_repo()
    if repo is None:
        raise RuntimeError("TEST_CASES_GITHUB is not configured")
    owner, repo_name = repo
    token = current_app.config.get("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN is not configured")
    base = f"{GITHUB_API}/repos/{owner}/{repo_name}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "wykoj-frontend",
        "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {token}",
    }
    session = current_app.session
    branch = _ref()
    if not branch:
        resp = await session.get(base, headers=headers, timeout=ClientTimeout(total=30))
        branch = (await resp.json()).get("default_branch") or "master"
    resp = await session.get(
        f"{base}/git/ref/heads/{branch}", headers=headers,
        timeout=ClientTimeout(total=30),
    )
    head_sha = (await resp.json())["object"]["sha"]
    resp = await session.get(
        f"{base}/git/commits/{head_sha}", headers=headers,
        timeout=ClientTimeout(total=30),
    )
    base_tree = (await resp.json())["tree"]["sha"]
    entries = []
    for name in sorted(deletions or ()):
        entries.append({
            "path": f"{task_id}/{name}",
            "mode": "100644",
            "type": "blob",
            "sha": None,
        })
    for name, content in changes.items():
        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        resp = await session.post(
            f"{base}/git/blobs", headers=headers,
            json={"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"},
            timeout=ClientTimeout(total=60),
        )
        blob = await resp.json()
        entries.append({
            "path": f"{task_id}/{name}",
            "mode": "100644",
            "type": "blob",
            "sha": blob["sha"],
        })
    resp = await session.post(
        f"{base}/git/trees", headers=headers,
        json={"base_tree": base_tree, "tree": entries},
        timeout=ClientTimeout(total=60),
    )
    tree_sha = (await resp.json())["sha"]
    resp = await session.post(
        f"{base}/git/commits", headers=headers,
        json={"message": message, "tree": tree_sha, "parents": [head_sha]},
        timeout=ClientTimeout(total=60),
    )
    commit = await resp.json()
    await session.patch(
        f"{base}/git/refs/heads/{branch}", headers=headers,
        json={"sha": commit["sha"], "force": False},
        timeout=ClientTimeout(total=60),
    )
    return {
        "sha": commit["sha"],
        "branch": branch,
        "url": f"https://github.com/{owner}/{repo_name}/commit/{commit['sha']}",
    }


async def save_test_case_changes(
    task_id: str,
    changes: Dict[str, Union[str, bytes]],
    target: str = "temp",
    message: str = "",
    deletions: Optional[Set[str]] = None,
) -> dict:
    """Write edited test-case files to the temp workspace or commit them.

    target="temp" keeps them in the temp workspace only (useful for
    testing); target="commit" writes them into the GitHub repo (or the
    local checkout when running with TEST_CASES_DIR on disk).
    """
    _check_task_id(task_id)
    cleaned: Dict[str, Union[str, bytes]] = {}
    for name, content in changes.items():
        if not _valid_case_name(name):
            raise ValueError(f"invalid test case file name: {name!r}")
        if name in (deletions or ()):
            continue
        cleaned[name] = content
    rem = set(deletions or ())
    for name in rem:
        if not _valid_case_name(name):
            raise ValueError(f"invalid test case file name: {name!r}")
    if not cleaned and not rem:
        return {"mode": target, "written": [], "deleted": []}
    local = _local_task_dir(task_id)
    if local is not None:
        for name in rem:
            path = local / name
            if path.is_file():
                path.unlink()
        for name, content in cleaned.items():
            path = local / name
            if isinstance(content, str):
                path.write_text(content, encoding="utf-8")
            else:
                path.write_bytes(bytes(content))
        invalidate_caches()
        return {"mode": "local", "written": sorted(cleaned), "deleted": sorted(rem)}
    if target == "commit":
        result = await _commit_github(
            task_id, cleaned, message.strip() or f"Update test cases for {task_id}",
            deletions=rem,
        )
        for name in set(cleaned) | rem:
            path = _override_dir(task_id) / name
            if path.is_file():
                path.unlink()
        if rem:
            tombstones = _read_tombstones(task_id) - rem
            _write_tombstones(task_id, tombstones)
        invalidate_caches()
        return {"mode": "commit", "written": sorted(cleaned), "deleted": sorted(rem), **result}
    directory = _override_dir(task_id)
    directory.mkdir(parents=True, exist_ok=True)
    tombstones = _read_tombstones(task_id)
    for name in rem:
        path = directory / name
        if path.is_file():
            path.unlink()
        tombstones.add(name)
    for name, content in cleaned.items():
        tombstones.discard(name)
        path = directory / name
        if isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            path.write_bytes(bytes(content))
    _write_tombstones(task_id, tombstones)
    invalidate_caches()
    return {"mode": "temp", "written": sorted(cleaned), "deleted": sorted(rem)}


def _zip_folder(path: Path) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as zf:
        for file in sorted(path.rglob("*")):
            if file.is_file():
                zf.write(file, arcname=str(file.relative_to(path)))
    return buffer.getvalue()


def _zip_files(files: List[Tuple[str, bytes]]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as zf:
        for name, data in files:
            zf.writestr(name, data)
    return buffer.getvalue()


async def _collect_remote_dir(
    owner: str, repo_name: str, path: str
) -> List[Tuple[str, bytes]]:
    url = f"{GITHUB_API}/repos/{owner}/{repo_name}/contents/{path}"
    params = {"ref": _ref()} if _ref() else {}
    raw = await _fetch(url, accept="application/vnd.github+json", params=params)
    entries = std_json.loads(raw)
    collected: List[Tuple[str, bytes]] = []
    for entry in entries:
        if entry.get("type") == "file":
            download_url = entry.get("download_url")
            if download_url:
                collected.append((entry["name"], await _fetch_raw(download_url)))
        elif entry.get("type") == "dir":
            for name, data in await _collect_remote_dir(owner, repo_name, entry["path"]):
                collected.append((f"{entry['name']}/{name}", data))
    return collected


async def fetch_package_bytes(task_id: str) -> Optional[bytes]:
    """The downloadable task package as a zip archive, or None."""
    local = _local_task_dir(task_id)
    if local is not None:
        zip_path = local / "package.zip"
        if zip_path.is_file():
            return await run_sync(zip_path.read_bytes)()
        folder = local / "package"
        if folder.is_dir():
            return await run_sync(_zip_folder)(folder)
        return None

    meta = await _remote_listing(task_id)
    if meta is None:
        return None
    files = meta.get("files", {})
    if "package.zip" in files:
        url = files["package.zip"].get("url")
        return await _fetch_raw(url) if url else None
    if "package" in meta.get("dirs", []):
        repo = _github_repo()
        if repo is None:
            return None
        owner, repo_name = repo
        collected = await _collect_remote_dir(owner, repo_name, f"{task_id}/package")
        return await run_sync(_zip_files)(collected)
    return None


class TestCaseAPI:
    @staticmethod
    async def get_package_bytes(task_id: str) -> Optional[bytes]:
        return await fetch_package_bytes(task_id)

    @staticmethod
    @cached(ttl=5)
    async def get_config(task_id: str) -> Optional[Dict[str, Any]]:
        try:
            config = json.loads(await read_task_file(task_id, "config.json"))
            num_subtasks = len(config.get("points", [100]))

            assert "grader" in config and "batched" in config
            if config["batched"]:
                assert "points" in config and sum(config["points"]) == 100
            if config["grader"]:
                assert "grader_file" in config and "grader_language" in config
                assert config["grader_language"] in ALLOWED_LANGUAGES
                config["grader_source_code"] = await read_task_file(
                    task_id, config["grader_file"]
                )
            if "dependencies" in config:
                assert isinstance(config["dependencies"], dict)
                for subtask, required_subtask_list in config["dependencies"].items():
                    assert isinstance(required_subtask_list, list)
                    assert subtask.isdigit() and int(subtask) in range(1, num_subtasks + 1)
                    assert all(
                        st.isdigit() and int(st) in range(1, int(subtask))
                        for st in required_subtask_list
                    )
            return config
        except (FileNotFoundError, OSError, ValueError, AssertionError, ClientResponseError):
            # ValueError for ujson, JSONDecodeError for json
            return None

    @staticmethod
    @cached(ttl=5)
    async def check_test_cases_ready(task_id: str) -> bool:
        config = await TestCaseAPI.get_config(task_id)
        if not config:
            return False

        files = await list_task_files(task_id)
        if config["grader"]:
            return "1.1.in" in files
        else:
            return "1.1.in" in files and "1.1.out" in files

    @staticmethod
    @cached(ttl=5)
    async def package_exists(task_id: str) -> bool:
        files = await list_task_files(task_id)
        if not files:
            return False
        return "package.zip" in files or "package/" in files

    @staticmethod
    @cached(ttl=5)
    async def get_sample_test_cases(task_id: str) -> List[SampleTestCase]:
        cases = []
        files = await list_task_files(task_id)

        for i in count(1):
            if f"0.{i}.in" not in files or f"0.{i}.out" not in files:
                break

            case_in = await read_task_file(task_id, f"0.{i}.in")
            case_out = await read_task_file(task_id, f"0.{i}.out")
            if case_in.endswith("\n"):
                case_in = case_in[:-1]
            if case_out.endswith("\n"):
                case_out = case_out[:-1]
            # Replace \n with <br> to be displayed correctly in HTML
            case_in = case_in.replace("\n", "<br>")
            case_out = case_out.replace("\n", "<br>")

            if f"0.{i}.txt" in files:
                desc = await read_task_file(task_id, f"0.{i}.txt")
            else:
                desc = None

            cases.append(SampleTestCase(input=case_in, output=case_out, description=desc))

        return cases
