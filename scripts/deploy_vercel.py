"""
mreavideo Cloud Deployer (deploy_vercel.py)
Builds the Web Cloud Dist bundle (`dist/`) via `scripts/build_cockpit.py --web-dist`,
syncs all static & forensic assets to Vercel Content-Addressable Storage (CAS) using
config-first credentials from `.env.local`, triggers a Production deployment, polls
until READY, and mechanically verifies HTTP 200 OK + SSL across primary routes.
"""

import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.build_cockpit import build_cockpit, build_web_dist


def load_local_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for fname in (".env.local", ".env"):
        p = ROOT_DIR / fname
        if p.exists():
            for line in p.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k not in env and v:
                        env[k] = v
    return env


def mask_token(tok: str) -> str:
    if len(tok) <= 8:
        return "***"
    return f"{tok[:4]}...{tok[-4:]}"


def deploy_to_vercel() -> int:
    env = load_local_env()
    token = env.get("VERCEL_TOKEN", "")
    proj_name = env.get("VERCEL_PROJECT_NAME", "mreavideo")
    if not token:
        print("[FAIL] Missing VERCEL_TOKEN in .env.local!", file=sys.stderr)
        return 1

    print("=" * 64)
    print(f"🚀 mreavideo Vercel Cloud Deployment (Project: {proj_name})")
    print(f"🔑 Auth Token (Config-First Masked): {mask_token(token)}")
    print("=" * 64)

    # 1. Build both local standalone cockpit and web cloud dist
    cockpit_path = build_cockpit()
    print(f"[BUILD] Local Offline Cockpit intact: {cockpit_path.name} ({cockpit_path.stat().st_size} bytes)")
    dist_root = build_web_dist()
    all_files = sorted([f for f in dist_root.rglob("*") if f.is_file()])
    total_mb = round(sum(f.stat().st_size for f in all_files) / (1024 * 1024), 2)
    print(f"[BUILD] Web Cloud Bundle ready: {len(all_files)} files ({total_mb} MB) in dist/")

    # 2. Sync files to Vercel CAS
    files_manifest = []
    for fpath in all_files:
        rel_posix = fpath.relative_to(dist_root).as_posix()
        raw = fpath.read_bytes()
        sha1 = hashlib.sha1(raw).hexdigest()
        size = len(raw)
        files_manifest.append({"file": rel_posix, "sha": sha1, "size": size})

        for attempt in range(3):
            req = urllib.request.Request(
                "https://api.vercel.com/v2/files",
                data=raw,
                method="POST",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/octet-stream",
                    "x-vercel-digest": sha1,
                    "Content-Length": str(size),
                    "User-Agent": "mreavideo-deployer/1.0",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=45):
                    break
            except urllib.error.HTTPError as e:
                if e.code == 409:
                    break
                if attempt == 2:
                    print(f"[FAIL] Upload {rel_posix} failed: HTTP {e.code}", file=sys.stderr)
                    return 1
                time.sleep(1)
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(1)

    print(f"[SYNC] Synced {len(files_manifest)} files to Vercel CAS.")

    # 3. Create Production Deployment
    payload = {
        "name": proj_name,
        "files": files_manifest,
        "projectSettings": {
            "framework": None,
            "buildCommand": None,
            "outputDirectory": None,
        },
        "target": "production",
    }

    req_dep = urllib.request.Request(
        "https://api.vercel.com/v13/deployments?skipAutoDetectionConfirmation=1",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "mreavideo-deployer/1.0",
        },
    )

    with urllib.request.urlopen(req_dep, timeout=45) as r:
        dep = json.loads(r.read().decode("utf-8"))
        dep_id = dep.get("id")
        dep_url = dep.get("url")
        state = dep.get("readyState")
        print(f"[DEPLOY] Created ID={dep_id} | State={state} | Preview=https://{dep_url}")

    aliases: list[str] = []
    for _ in range(30):
        if state in ("READY", "ERROR", "CANCELED"):
            break
        time.sleep(2)
        req_chk = urllib.request.Request(
            f"https://api.vercel.com/v13/deployments/{dep_id}",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "mreavideo-deployer/1.0"},
        )
        with urllib.request.urlopen(req_chk, timeout=20) as rc:
            dchk = json.loads(rc.read().decode("utf-8"))
            state = dchk.get("readyState")
            aliases = dchk.get("alias", [])
            print(f"  -> Remote Build State: {state} | Aliases: {aliases}")

    if state != "READY":
        print(f"[FAIL] Deployment ended with state: {state}", file=sys.stderr)
        return 1

    prod_domain = aliases[0] if aliases else dep_url
    prod_url = f"https://{prod_domain}"
    print(f"[READY] Production Live URL: {prod_url}")

    # 4. Verify Live Routes (HTTP 200 OK + SSL)
    test_routes = [
        "/",
        "/outputs/r1/report.html",
        "/outputs/r1/stems/music.mp3",
        "/outputs/r1/sfx/sfx_01.wav",
        "/outputs/sample_test/HANDOFF_BLUEPRINT.md",
    ]
    for route in test_routes:
        full_url = f"{prod_url}{route}"
        req_v = urllib.request.Request(full_url, method="HEAD", headers={"User-Agent": "mreavideo-verifier/1.0"})
        with urllib.request.urlopen(req_v, timeout=20) as rv:
            print(f"  ✓ HTTP {rv.status} OK | {rv.headers.get('Content-Type')} | {full_url}")

    print("=" * 64)
    print(f"✅ VERCEL PRODUCTION DEPLOY & LIVE VERIFICATION COMPLETE: {prod_url}")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(deploy_to_vercel())
