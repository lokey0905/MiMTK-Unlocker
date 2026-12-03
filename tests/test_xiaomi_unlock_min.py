from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import xiaomi_unlock_min as unlock


class XiaomiUnlockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.private_key = rsa.generate_private_key(
            public_exponent=unlock.RSA_PUBLIC_EXPONENT,
            key_size=unlock.RSA_BYTES * 8,
        )
        self.private_path = self.root / "private.key"
        self.public_path = self.root / "public.pem"
        self.private_path.write_bytes(
            self.private_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        self.public_path.write_bytes(
            self.private_key.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write_manifest(self) -> Path:
        stock = self.root / "stock.img"
        patched = self.root / "patched.img"
        stock.write_bytes(b"stock-data")
        patched.write_bytes(b"patch-data")
        manifest = self.root / "manifest.json"
        value = {
            "schema_version": unlock.MANIFEST_SCHEMA,
            "lkpatcher_commit": unlock.LKPATCHER_COMMIT,
            "cert_bypass_mode": "override",
            "stock_lk": {
                "name": stock.name,
                "size": stock.stat().st_size,
                "sha256": unlock.sha256_file(stock),
            },
            "patched_lk": {
                "file": patched.name,
                "size": patched.stat().st_size,
                "size_delta": patched.stat().st_size - stock.stat().st_size,
                "sha256": unlock.sha256_file(patched),
            },
            "unlock_key": {
                "fingerprint_algorithm": "sha256-rsa-modulus-be",
                "modulus_sha256": unlock.load_public_key_fingerprint(
                    self.public_path
                ),
                "modulus_bits": unlock.RSA_BYTES * 8,
                "public_exponent": unlock.RSA_PUBLIC_EXPONENT,
            },
        }
        manifest.write_text(json.dumps(value), encoding="utf-8")
        return manifest

    def test_modulus_fingerprint_matches_public_and_private(self) -> None:
        public_fingerprint = unlock.load_public_key_fingerprint(self.public_path)
        private_fingerprint = unlock.rsa_modulus_sha256(
            self.private_key.public_key().public_numbers()
        )
        spki = self.private_key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.assertEqual(public_fingerprint, private_fingerprint)
        self.assertNotEqual(public_fingerprint, hashlib.sha256(spki).hexdigest())

    def test_signature_rejects_wrong_manifest_key(self) -> None:
        signature = self.root / "signature.bin"
        with self.assertRaisesRegex(RuntimeError, "fingerprint"):
            unlock.sign_and_verify(
                "QUJDRA==",
                self.private_path,
                signature,
                expected_public_key_sha256="0" * 64,
            )
        self.assertFalse(signature.exists())

    def test_manifest_binds_private_key_and_patched_image(self) -> None:
        manifest = self.write_manifest()
        loaded = unlock.load_unlock_manifest(manifest, self.private_path)
        self.assertEqual(
            loaded["patched_lk"]["sha256"],
            unlock.sha256_file(self.root / "patched.img"),
        )
        (self.root / "patched.img").write_bytes(b"other-data")
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            unlock.load_unlock_manifest(manifest, self.private_path)

    def test_manifest_rejects_path_traversal(self) -> None:
        manifest = self.write_manifest()
        value = json.loads(manifest.read_text(encoding="utf-8"))
        value["patched_lk"]["file"] = "../patched.img"
        manifest.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "不得包含路徑"):
            unlock.load_unlock_manifest(manifest, self.private_path)

    def test_manifest_rejects_wrong_private_key(self) -> None:
        manifest = self.write_manifest()
        wrong = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        wrong_path = self.root / "wrong.key"
        wrong_path.write_bytes(
            wrong.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        with self.assertRaisesRegex(RuntimeError, "不符"):
            unlock.load_unlock_manifest(manifest, wrong_path)

    def test_unlock_validates_manifest_before_fastboot(self) -> None:
        with patch("xiaomi_unlock_min.find_fastboot") as find_fastboot:
            result = unlock.unlock_device(self.root / "missing.json", self.private_path)
        self.assertEqual(result, 1)
        find_fastboot.assert_not_called()

    def test_unlock_without_manifest_goes_to_fastboot(self) -> None:
        with patch(
            "xiaomi_unlock_min.find_fastboot", side_effect=RuntimeError("no fastboot")
        ) as find_fastboot:
            result = unlock.unlock_device(None, self.private_path)
        self.assertEqual(result, 1)
        find_fastboot.assert_called_once()

    def test_default_manifest_is_used_only_when_present(self) -> None:
        default = self.root / "default-manifest.json"
        explicit = self.root / "explicit.json"
        with patch.object(unlock, "DEFAULT_MANIFEST", default):
            self.assertIsNone(unlock.resolve_unlock_manifest(None))
            self.assertEqual(unlock.resolve_unlock_manifest(explicit), explicit)
            default.write_text("{}", encoding="utf-8")
            self.assertEqual(unlock.resolve_unlock_manifest(None), default)

    def test_write_public_key_matches_private_key(self) -> None:
        derived = self.root / "derived.pem"
        fingerprint = unlock.write_public_key(self.private_path, derived)
        self.assertEqual(fingerprint, unlock.load_public_key_fingerprint(derived))
        self.assertEqual(
            fingerprint, unlock.load_public_key_fingerprint(self.public_path)
        )

    def test_prepare_derives_public_key_from_private_key(self) -> None:
        stock = self.root / "stock-derive.img"
        stock.write_bytes(b"stock-data")
        output = self.root / "patched-derive.img"
        manifest = self.root / "manifest-derive.json"
        used_keys: list[str] = []

        def fake_run(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if "-o" in command:
                key_path = Path(command[command.index("--xiaomi-unlock-key") + 1])
                used_keys.append(unlock.load_public_key_fingerprint(key_path))
                Path(command[command.index("-o") + 1]).write_bytes(b"patch-data")
            return subprocess.CompletedProcess(command, 0, "", "")

        with (
            patch("xiaomi_unlock_min.validate_lkpatcher_source"),
            patch("xiaomi_unlock_min.run", side_effect=fake_run),
        ):
            result = unlock.main(
                [
                    "prepare",
                    str(stock),
                    "--private-key",
                    str(self.private_path),
                    "-o",
                    str(output),
                    "--manifest",
                    str(manifest),
                ]
            )
        self.assertEqual(result, 0)
        expected = unlock.load_public_key_fingerprint(self.public_path)
        self.assertEqual(used_keys, [expected])
        value = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(value["unlock_key"]["modulus_sha256"], expected)

    def test_unlock_rejects_wrong_key_before_fastboot(self) -> None:
        manifest = self.write_manifest()
        wrong = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        wrong_path = self.root / "wrong-unlock.key"
        wrong_path.write_bytes(
            wrong.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        with patch("xiaomi_unlock_min.find_fastboot") as find_fastboot:
            result = unlock.unlock_device(manifest, wrong_path)
        self.assertEqual(result, 1)
        find_fastboot.assert_not_called()

    def test_prepare_creates_atomic_output_and_manifest(self) -> None:
        stock = self.root / "stock.img"
        stock.write_bytes(b"stock-data")
        output = self.root / "patched.img"
        manifest = self.root / "manifest.json"

        def fake_run(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if "-o" in command:
                partial = Path(command[command.index("-o") + 1])
                partial.write_bytes(b"patch-data")
            return subprocess.CompletedProcess(command, 0, "ok", "")

        with (
            patch("xiaomi_unlock_min.validate_lkpatcher_source"),
            patch("xiaomi_unlock_min.run", side_effect=fake_run),
        ):
            value = unlock.prepare_lk(
                stock,
                self.public_path,
                output,
                manifest,
                "override",
            )
        self.assertTrue(output.is_file())
        self.assertTrue(manifest.is_file())
        self.assertEqual(value["patched_lk"]["sha256"], unlock.sha256_file(output))
        self.assertFalse((self.root / ".patched.img.partial").exists())

    def test_prepare_failure_leaves_no_artifact(self) -> None:
        stock = self.root / "stock-fail.img"
        stock.write_bytes(b"stock-data")
        output = self.root / "patched-fail.img"
        manifest = self.root / "manifest-fail.json"

        def failed_run(command: list[str], **_kwargs: object) -> None:
            if "-o" in command:
                Path(command[command.index("-o") + 1]).write_bytes(b"partial")
            raise RuntimeError("patch failed")

        with (
            patch("xiaomi_unlock_min.validate_lkpatcher_source"),
            patch("xiaomi_unlock_min.run", side_effect=failed_run),
            self.assertRaisesRegex(RuntimeError, "patch failed"),
        ):
            unlock.prepare_lk(
                stock,
                self.public_path,
                output,
                manifest,
                "override",
            )
        self.assertFalse(output.exists())
        self.assertFalse(manifest.exists())
        self.assertFalse((self.root / ".patched-fail.img.partial").exists())

    def test_prepare_rejects_invalid_cert_mode_before_running(self) -> None:
        stock = self.root / "stock-invalid-mode.img"
        stock.write_bytes(b"stock-data")
        with patch("xiaomi_unlock_min.run") as run_command:
            with self.assertRaisesRegex(RuntimeError, "cert bypass mode"):
                unlock.prepare_lk(
                    stock,
                    self.public_path,
                    self.root / "patched-invalid-mode.img",
                    self.root / "manifest-invalid-mode.json",
                    "invalid",
                )
        run_command.assert_not_called()

    def test_wrapped_token_is_validated(self) -> None:
        output = "(bootloader) token: QUJD\n(bootloader) token: RA==\n"
        self.assertEqual(unlock.parse_token(output), "QUJDRA==")
        with self.assertRaisesRegex(RuntimeError, "Base64"):
            unlock.parse_token("token: A===")


if __name__ == "__main__":
    unittest.main()
