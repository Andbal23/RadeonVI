#!/usr/bin/env python3
"""Offline unit tests for scripts/fsr4-provision.py (runnable with python3 -I)."""

import hashlib
import importlib.util
import json
import lzma
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

MOD_PATH = Path(__file__).resolve().parents[1] / "fsr4-provision.py"
SPEC = importlib.util.spec_from_file_location("fsr4_provision", MOD_PATH)
assert SPEC and SPEC.loader
fsr4_prov = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fsr4_prov)


class TestFsr4Provision(unittest.TestCase):
    def test_validate_url_allowlist(self) -> None:
        ok = fsr4_prov.validate_url("https://loathingkernel.github.io/proton-upscalers/manifest.json")
        self.assertTrue(ok.startswith("https://loathingkernel.github.io/"))
        with self.assertRaises(ValueError):
            fsr4_prov.validate_url("http://loathingkernel.github.io/proton-upscalers/manifest.json")
        with self.assertRaises(ValueError):
            fsr4_prov.validate_url("https://evil.example.com/amdxcffx64.dll.xz")

    def test_provision_pinned_and_atomic_symlink_replace(self) -> None:
        dll_bytes = b"MZ" + b"\x90" * 2048
        xz_bytes = lzma.compress(dll_bytes)
        dll_md5 = hashlib.md5(dll_bytes).hexdigest()
        dll_sha = hashlib.sha256(dll_bytes).hexdigest()
        xz_md5 = hashlib.md5(xz_bytes).hexdigest()

        manifest = {
            "fsr_40_drv": [
                {
                    "version": "4.1.1",
                    "download_url": "https://loathingkernel.github.io/proton-upscalers/amdxcffx64-4.1.1.dll.xz",
                    "is_dev_file": False,
                    "md5_hash": dll_md5,
                    "zip_md5_hash": xz_md5,
                }
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compat = root / "compat"
            pfx = compat / "pfx"
            cache = root / "cache"
            sys32 = pfx / "drive_c" / "windows" / "system32"
            sys32.mkdir(parents=True)
            stale = root / "stale_target"
            stale.write_bytes(b"stale")
            (sys32 / "amdxcffx64.dll").symlink_to(stale)

            def fake_fetch(url: str, timeout: int = 20) -> bytes:
                if url.endswith("manifest.json"):
                    return json.dumps(manifest).encode("utf-8")
                return xz_bytes

            with (
                patch.dict(fsr4_prov.PINNED_SHA256, {"4.1.1": dll_sha}),
                patch.object(fsr4_prov, "fetch_bytes", side_effect=fake_fetch),
            ):
                dst = fsr4_prov.provision(pfx, compat, version="4.1.1", cache_dir=cache)

            self.assertFalse(dst.is_symlink())
            self.assertEqual(dst.read_bytes(), dll_bytes)
            self.assertEqual(stale.read_bytes(), b"stale")

            tracked = json.loads((compat / "upscaler_files").read_text(encoding="utf-8"))
            self.assertEqual(
                tracked["fsr4_files"]["drive_c/windows/system32/amdxcffx64.dll"]["version"],
                "4.1.1",
            )
            self.assertEqual(
                tracked["fsr4_files"]["drive_c/windows/system32/amdxcffx64.dll"]["md5_hash"],
                dll_md5.upper(),
            )

    def test_rejects_md5_and_unpinned_sha256(self) -> None:
        dll_bytes = b"MZ" + b"\x00" * 1024
        xz_bytes = lzma.compress(dll_bytes)
        dll_md5 = hashlib.md5(dll_bytes).hexdigest()
        xz_md5 = hashlib.md5(xz_bytes).hexdigest()

        manifest = {
            "fsr_40_drv": [
                {
                    "version": "9.9.9",
                    "download_url": "https://loathingkernel.github.io/proton-upscalers/amdxcffx64-9.9.9.dll.xz",
                    "is_dev_file": False,
                    "md5_hash": dll_md5,
                    "zip_md5_hash": xz_md5,
                }
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compat = root / "compat"
            pfx = compat / "pfx"
            cache = root / "cache"

            def fake_fetch(url: str, timeout: int = 20) -> bytes:
                if url.endswith("manifest.json"):
                    return json.dumps(manifest).encode("utf-8")
                return xz_bytes

            with patch.object(fsr4_prov, "fetch_bytes", side_effect=fake_fetch):
                # Unpinned version refused by default
                with self.assertRaises(RuntimeError):
                    fsr4_prov.provision(pfx, compat, version="9.9.9", allow_unpinned=False, cache_dir=cache)

                # Allowed with allow_unpinned=True
                dst = fsr4_prov.provision(pfx, compat, version="9.9.9", allow_unpinned=True, cache_dir=cache)
                self.assertEqual(dst.read_bytes(), dll_bytes)

            # Bad SHA-256 for pinned 4.1.1
            manifest["fsr_40_drv"][0]["version"] = "4.1.1"
            with patch.object(fsr4_prov, "fetch_bytes", side_effect=fake_fetch):
                with self.assertRaises(RuntimeError):
                    fsr4_prov.provision(pfx, compat, version="4.1.1", cache_dir=cache)


if __name__ == "__main__":
    unittest.main()
