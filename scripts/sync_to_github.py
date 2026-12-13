#!/usr/bin/env python3
"""
將香港本地擷取的八大指數及青衣三房以上 24 小時盤源（28Hse + 中原 + 美聯 + 縮圖）
靜默同步推送到 GitHub Pages (`gh-pages` 分支)。

憑證安全存放於倉庫外部的 %LOCALAPPDATA%\\hk-property-tracker\\gh_token.dpapi，
並使用 Windows DPAPI 綁定目前登入使用者加密保存。
"""

from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import requests

HKT = timezone(timedelta(hours=8))
CLIENT_ID = "178c6fc778ccc68e1d6a"
OWNER = "applegreentea2023"
REPO = "hk-property-tracker"

PROJECT_DIR = Path(__file__).resolve().parent.parent
PUBLIC_DIR = PROJECT_DIR / "public"
FETCH_SCRIPT = PROJECT_DIR / "scripts" / "fetch_data.py"

STATE_DIR = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "hk-property-tracker"
TOKEN_DPAPI_PATH = STATE_DIR / "gh_token.dpapi"
DEVICE_PATH = STATE_DIR / "gh_device.json"
LOG_PATH = STATE_DIR / "sync.log"


# --- Windows DPAPI helpers (zero external dependency) ---
class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _bytes_to_blob(raw: bytes) -> tuple[DATA_BLOB, ctypes.Array[ctypes.c_byte]]:
    buf = (ctypes.c_byte * len(raw)).from_buffer_copy(raw)
    return DATA_BLOB(len(raw), buf), buf


def dpapi_encrypt(plaintext: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _keep = _bytes_to_blob(plaintext)
    out_blob = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), "hk-property-tracker", None, None, None, 0, ctypes.byref(out_blob)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(ciphertext: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _keep = _bytes_to_blob(ciphertext)
    out_blob = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def append_log(msg: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S HKT")
    line = f"[{ts}] {msg}"
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line)


def gh_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def load_token() -> str:
    if not TOKEN_DPAPI_PATH.exists():
        raise FileNotFoundError(f"找不到授權憑證 {TOKEN_DPAPI_PATH}，請先執行 --start-auth 及 --save-token")
    return dpapi_decrypt(TOKEN_DPAPI_PATH.read_bytes()).decode("utf-8").strip()


def start_auth() -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    resp = requests.post(
        "https://github.com/login/device/code",
        headers={"Accept": "application/json"},
        data={"client_id": CLIENT_ID, "scope": "repo workflow"},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    DEVICE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"VERIFICATION_URI={data.get('verification_uri')}")
    print(f"USER_CODE={data.get('user_code')}")
    print(f"EXPIRES_IN={data.get('expires_in')}")
    return 0


def save_token() -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if not DEVICE_PATH.exists():
        raise FileNotFoundError("找不到暫存裝置授權狀態，請先執行 --start-auth")
    state = json.loads(DEVICE_PATH.read_text(encoding="utf-8"))
    device_code = state["device_code"]
    interval = int(state.get("interval") or 5)

    token = None
    for _ in range(18):
        resp = requests.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": CLIENT_ID,
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            timeout=20,
        )
        payload = resp.json()
        if "access_token" in payload:
            token = payload["access_token"]
            break
        err = payload.get("error")
        if err == "authorization_pending":
            time.sleep(interval)
            continue
        if err == "slow_down":
            interval += 5
            time.sleep(interval)
            continue
        raise RuntimeError(f"OAuth 失敗：{err} ({payload.get('error_description', '')})")

    if not token:
        raise TimeoutError("等待 GitHub 授權逾時")

    u_resp = requests.get("https://api.github.com/user", headers=gh_headers(token), timeout=20)
    u_resp.raise_for_status()
    login = u_resp.json()["login"]

    TOKEN_DPAPI_PATH.write_bytes(dpapi_encrypt(token.encode("utf-8")))
    try:
        DEVICE_PATH.unlink()
    except OSError:
        pass
    append_log(f"AUTH_SAVED={login} (encrypted to {TOKEN_DPAPI_PATH})")
    return 0


def upload_blobs(hdrs: dict[str, str], files: list[tuple[str, bytes]]) -> list[dict[str, str]]:
    """平行上傳 Git blobs 並回傳 tree entries"""
    url = f"https://api.github.com/repos/{OWNER}/{REPO}/git/blobs"

    def _one(item: tuple[str, bytes]) -> dict[str, str]:
        rel_path, raw = item
        resp = requests.post(
            url,
            headers=hdrs,
            json={"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"},
            timeout=30,
        )
        resp.raise_for_status()
        return {
            "path": rel_path,
            "mode": "100644",
            "type": "blob",
            "sha": resp.json()["sha"],
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_one, files))


def ensure_pages_gh_pages(hdrs: dict[str, str]) -> None:
    pages_url = f"https://api.github.com/repos/{OWNER}/{REPO}/pages"
    body = {"build_type": "legacy", "source": {"branch": "gh-pages", "path": "/"}}
    r = requests.put(pages_url, headers=hdrs, json=body, timeout=20)
    if r.status_code in (200, 201, 204):
        return
    if r.status_code == 404:
        r2 = requests.post(pages_url, headers=hdrs, json={"source": {"branch": "gh-pages", "path": "/"}}, timeout=20)
        r2.raise_for_status()
        return
    r.raise_for_status()


def sync_gh_pages() -> int:
    append_log("開始本機抓取三網數據及同步 gh-pages...")
    proc = subprocess.run(
        [sys.executable, str(FETCH_SCRIPT)],
        cwd=str(PROJECT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        append_log(f"fetch_data.py 失敗 (code={proc.returncode}): {proc.stderr or proc.stdout}")
        return proc.returncode

    data_file = PUBLIC_DIR / "data" / "dashboard-data.json"
    summary = json.loads(data_file.read_text(encoding="utf-8"))
    src_summary = ", ".join(f"{s['name']}:{s['matched24h']}" for s in summary["meta"]["sources"])

    token = load_token()
    hdrs = gh_headers(token)

    files: list[tuple[str, bytes]] = [(".nojekyll", b"")]
    for p in sorted(PUBLIC_DIR.rglob("*")):
        if p.is_file():
            rel = p.relative_to(PUBLIC_DIR).as_posix()
            files.append((rel, p.read_bytes()))

    entries = upload_blobs(hdrs, files)

    tree_resp = requests.post(
        f"https://api.github.com/repos/{OWNER}/{REPO}/git/trees",
        headers=hdrs,
        json={"tree": entries},
        timeout=30,
    )
    tree_resp.raise_for_status()
    tree_sha = tree_resp.json()["sha"]

    commit_msg = f"Sync HK property snapshot ({summary['meta']['generatedAtDisplay']} | {src_summary})"
    commit_resp = requests.post(
        f"https://api.github.com/repos/{OWNER}/{REPO}/git/commits",
        headers=hdrs,
        json={"message": commit_msg, "tree": tree_sha, "parents": []},
        timeout=20,
    )
    commit_resp.raise_for_status()
    commit_sha = commit_resp.json()["sha"]

    ref_url = f"https://api.github.com/repos/{OWNER}/{REPO}/git/refs/heads/gh-pages"
    chk = requests.get(ref_url, headers=hdrs, timeout=20)
    if chk.status_code == 200:
        upd = requests.patch(ref_url, headers=hdrs, json={"sha": commit_sha, "force": True}, timeout=20)
        upd.raise_for_status()
    else:
        crt = requests.post(
            f"https://api.github.com/repos/{OWNER}/{REPO}/git/refs",
            headers=hdrs,
            json={"ref": "refs/heads/gh-pages", "sha": commit_sha},
            timeout=20,
        )
        crt.raise_for_status()

    ensure_pages_gh_pages(hdrs)
    b_resp = requests.post(f"https://api.github.com/repos/{OWNER}/{REPO}/pages/builds", headers=hdrs, timeout=20)
    append_log(f"同步完成 sha={commit_sha[:8]} files={len(files)} ({src_summary}) pages_build={b_resp.status_code}")
    return 0


def update_main_repo() -> int:
    token = load_token()
    hdrs = gh_headers(token)

    ref_resp = requests.get(f"https://api.github.com/repos/{OWNER}/{REPO}/git/ref/heads/main", headers=hdrs, timeout=20)
    ref_resp.raise_for_status()
    head_sha = ref_resp.json()["object"]["sha"]

    c_resp = requests.get(f"https://api.github.com/repos/{OWNER}/{REPO}/git/commits/{head_sha}", headers=hdrs, timeout=20)
    c_resp.raise_for_status()
    base_tree = c_resp.json()["tree"]["sha"]

    rels = [
        "README.md",
        "requirements.txt",
        ".gitignore",
        "server.mjs",
        "scripts/fetch_data.py",
        "scripts/sync_to_github.py",
        "public/index.html",
        "public/styles.css",
        "public/app.js",
        ".github/workflows/update-and-deploy.yml",
    ]
    files = [(rel, (PROJECT_DIR / rel).read_bytes()) for rel in rels]
    entries = upload_blobs(hdrs, files)

    t_resp = requests.post(
        f"https://api.github.com/repos/{OWNER}/{REPO}/git/trees",
        headers=hdrs,
        json={"base_tree": base_tree, "tree": entries},
        timeout=20,
    )
    t_resp.raise_for_status()

    nc_resp = requests.post(
        f"https://api.github.com/repos/{OWNER}/{REPO}/git/commits",
        headers=hdrs,
        json={
            "message": "Filter 600+ sqft and default estate checkboxes (Tierra Verde & Villa Esplanada)",
            "tree": t_resp.json()["sha"],
            "parents": [head_sha],
        },
        timeout=20,
    )
    nc_resp.raise_for_status()
    new_sha = nc_resp.json()["sha"]

    upd = requests.patch(
        f"https://api.github.com/repos/{OWNER}/{REPO}/git/refs/heads/main",
        headers=hdrs,
        json={"sha": new_sha},
        timeout=20,
    )
    upd.raise_for_status()
    append_log(f"MAIN_UPDATED={new_sha[:8]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HK Property Tracker GitHub Pages 同步工具")
    parser.add_argument("--start-auth", action="store_true")
    parser.add_argument("--save-token", action="store_true")
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--update-main", action="store_true")
    args = parser.parse_args()

    if args.start_auth:
        return start_auth()
    if args.save_token:
        return save_token()
    if args.sync:
        return sync_gh_pages()
    if args.update_main:
        return update_main_repo()
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
