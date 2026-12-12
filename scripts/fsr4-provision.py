#!/usr/bin/env python3
"""Provision amdxcffx64.dll for FSR 4 driver-upgrade mode (WP-B).

Stdlib-only; safe to run with `python3 -I`.
Fetches from the protonfixes upscaler manifest (host allowlist:
loathingkernel.github.io), verifies MD5 + pinned SHA-256, shares the
protonfixes cache, writes atomically to `<prefix>/drive_c/windows/system32/amdxcffx64.dll`,
and updates `<compat_dir>/upscaler_files` ("fsr4_files").
"""

import argparse
import hashlib
import json
import lzma
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

MANIFEST_URL = "https://loathingkernel.github.io/proton-upscalers/manifest.json"
ALLOWED_HOSTS = frozenset({"loathingkernel.github.io"})

PINNED_SHA256 = {
    "4.1.1": "4e7dc37aebea3a90e3d3cc43e24cb2b54176b2535315f20dbe63b3b7cfc56b1e",
}


def validate_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError(
            f"Refusing URL outside allowlist ({', '.join(sorted(ALLOWED_HOSTS))}): {url}"
        )
    return url


def default_cache_dir() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "protonfixes" / "upscalers"


def fetch_bytes(url: str, timeout: int = 20) -> bytes:
    validate_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "RadeonVI-fsr4-provision/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def load_manifest(cache_dir: Path, manifest_url: str = MANIFEST_URL) -> dict:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_manifest = cache_dir / "manifest.json"
    try:
        raw = fetch_bytes(manifest_url, timeout=10)
        data = json.loads(raw.decode("utf-8"))
        atomic_write_bytes(cached_manifest, json.dumps(data).encode("utf-8"))
        return data
    except Exception as exc:
        if cached_manifest.is_file():
            try:
                return json.loads(cached_manifest.read_text(encoding="utf-8"))
            except Exception:
                pass
        raise RuntimeError(f"Failed to load manifest from {manifest_url}: {exc}") from exc


def select_entry(manifest: dict, version: str) -> dict:
    entries = manifest.get("fsr_40_drv") or []
    entries = [e for e in entries if not e.get("is_dev_file", False)]
    if not entries:
        raise RuntimeError("Manifest has no non-dev fsr_40_drv entries")
    for entry in reversed(entries):
        if version in str(entry.get("version", "")):
            return entry
    raise RuntimeError(f"Requested FSR 4 driver version '{version}' not found in manifest")


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest().lower()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        target.unlink()
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def extract_dll(archive_bytes: bytes, url_path: str) -> bytes:
    lower = url_path.lower()
    if lower.endswith(".xz"):
        return lzma.decompress(archive_bytes)
    if lower.endswith(".zip"):
        import io
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            for name in zf.namelist():
                if Path(name).name.lower() == "amdxcffx64.dll":
                    return zf.read(name)
            raise RuntimeError("amdxcffx64.dll not found in zip archive")
    return archive_bytes


def verify_dll_hashes(dll_bytes: bytes, entry: dict, version: str, allow_unpinned: bool) -> None:
    expected_md5 = str(entry.get("md5_hash", "")).lower()
    actual_md5 = md5_hex(dll_bytes)
    if expected_md5 and actual_md5 != expected_md5:
        raise RuntimeError(f"DLL MD5 mismatch: got {actual_md5}, expected {expected_md5}")

    actual_sha = sha256_hex(dll_bytes)
    pinned = PINNED_SHA256.get(version)
    if pinned:
        if actual_sha != pinned.lower():
            raise RuntimeError(
                f"DLL SHA-256 mismatch for {version}: got {actual_sha}, expected {pinned}"
            )
    elif not allow_unpinned:
        raise RuntimeError(
            f"Unpinned FSR 4 driver version '{version}' (sha256={actual_sha}); "
            "set LARP_FSR4_ALLOW_UNPINNED=1 to allow"
        )


def update_upscaler_files(compat_dir: Path, entry: dict, dll_md5: str) -> None:
    tracking_file = compat_dir / "upscaler_files"
    data = {}
    if tracking_file.is_file():
        try:
            data = json.loads(tracking_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
    data["fsr4_files"] = {
        "drive_c/windows/system32/amdxcffx64.dll": {
            "version": str(entry.get("version", "")),
            "md5_hash": str(entry.get("md5_hash") or dll_md5).upper(),
        }
    }
    atomic_write_bytes(tracking_file, json.dumps(data, indent=2).encode("utf-8"))


def provision(
    prefix_dir: Path,
    compat_dir: Path,
    version: str = "4.1.1",
    allow_unpinned: bool = False,
    cache_dir: Path | None = None,
    manifest_url: str = MANIFEST_URL,
) -> Path:
    cache = cache_dir or default_cache_dir()
    target_dll = prefix_dir / "drive_c" / "windows" / "system32" / "amdxcffx64.dll"

    # Fast path: already provisioned and matches pinned SHA-256
    pinned = PINNED_SHA256.get(version)
    if pinned and target_dll.is_file() and not target_dll.is_symlink():
        existing = target_dll.read_bytes()
        if sha256_hex(existing) == pinned.lower():
            return target_dll

    manifest = load_manifest(cache, manifest_url=manifest_url)
    entry = select_entry(manifest, version)

    dl_url = validate_url(str(entry["download_url"]))
    url_path = urllib.parse.unquote(urllib.parse.urlparse(dl_url).path)
    archive_name = Path(url_path).name or f"amdxcffx64-{version}.xz"
    cached_archive = cache / archive_name

    zip_md5 = str(entry.get("zip_md5_hash", "")).lower()
    archive_bytes = None
    if cached_archive.is_file():
        candidate = cached_archive.read_bytes()
        if not zip_md5 or md5_hex(candidate) == zip_md5:
            archive_bytes = candidate
        else:
            cached_archive.unlink(missing_ok=True)

    if archive_bytes is None:
        archive_bytes = fetch_bytes(dl_url, timeout=60)
        if zip_md5 and md5_hex(archive_bytes) != zip_md5:
            raise RuntimeError(
                f"Archive MD5 mismatch: got {md5_hex(archive_bytes)}, expected {zip_md5}"
            )
        atomic_write_bytes(cached_archive, archive_bytes)

    dll_bytes = extract_dll(archive_bytes, url_path)
    verify_dll_hashes(dll_bytes, entry, version, allow_unpinned)
    atomic_write_bytes(target_dll, dll_bytes)
    update_upscaler_files(compat_dir, entry, md5_hex(dll_bytes))
    return target_dll


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision amdxcffx64.dll for FSR 4")
    default_compat = Path(
        os.environ.get(
            "STEAM_COMPAT_DATA_PATH",
            Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
            / "vodka-linux-amd"
            / "proton_compat",
        )
    )
    default_prefix = Path(os.environ.get("WINEPREFIX", default_compat / "pfx"))
    parser.add_argument("--prefix", type=Path, default=default_prefix, help="Wine prefix path")
    parser.add_argument("--compat-dir", type=Path, default=default_compat, help="Proton compat dir")
    parser.add_argument(
        "--version",
        default=os.environ.get("LARP_FSR4_DRIVER_VERSION", "4.1.1"),
        help="amdxcffx64.dll version (default: 4.1.1)",
    )
    parser.add_argument(
        "--allow-unpinned",
        action="store_true",
        default=os.environ.get("LARP_FSR4_ALLOW_UNPINNED", "0") == "1",
        help="Allow versions without a pinned SHA-256",
    )
    args = parser.parse_args(argv)

    try:
        dst = provision(
            prefix_dir=args.prefix,
            compat_dir=args.compat_dir,
            version=args.version,
            allow_unpinned=args.allow_unpinned,
        )
        print(f"fsr4-provision: ready at {dst} (version {args.version})")
        return 0
    except Exception as exc:
        print(f"fsr4-provision: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
