#!/usr/bin/env python3
"""Minimal unlock helper for a self-owned Xiaomi/MTK development device.

This tool is only applicable when the device LK contains the public key that
corresponds to the locally held private.key.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_der_private_key,
    load_der_public_key,
    load_pem_private_key,
    load_pem_public_key,
)

BASE_DIR = Path(__file__).resolve().parent
PRIVATE_KEY = BASE_DIR / "private.key"
SIGNATURE_FILE = BASE_DIR / "signature.bin"
LKPATCHER_DIR = BASE_DIR / "tools" / "lkpatcher"
OUTPUT_DIR = BASE_DIR / "unlock-output"
DEFAULT_MANIFEST = OUTPUT_DIR / "xiaomi-unlock-manifest.json"
LKPATCHER_COMMIT = "270937fbb550ba663587b58909c98d1e065bb12c"
MANIFEST_SCHEMA = 1
RSA_BYTES = 256  # 2048-bit RSA, same as the original implementation
RSA_PUBLIC_EXPONENT = 65537
UTC = timezone.utc


def fail(message: str) -> NoReturn:
    raise RuntimeError(message)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.partial")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def find_fastboot() -> str:
    local = BASE_DIR / "fastboot.exe"
    if local.is_file():
        return str(local)
    found = shutil.which("fastboot")
    if not found:
        fail("找不到 fastboot.exe；請放在腳本目錄或加入 PATH。")
    return found


def run(
    command: Sequence[str],
    *,
    check: bool = True,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        list(command),
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        fail(f"指令失敗 ({result.returncode})：{' '.join(command)}\n{detail}")
    return result


def select_single_device(fastboot: str) -> str:
    result = run([fastboot, "devices"])
    devices = [line.split()[0] for line in result.stdout.splitlines() if line.split()]
    if not devices:
        fail("沒有偵測到 fastboot 裝置。")
    if len(devices) != 1:
        fail(f"偵測到多個 fastboot 裝置：{', '.join(devices)}；請只保留一台。")
    return devices[0]


def clean_line(line: str) -> str:
    line = re.sub(
        r"^\(bootloader\)\s*", "", line.strip(), flags=re.IGNORECASE
    )
    line = re.sub(r"^INFO\s*", "", line, flags=re.IGNORECASE)
    return line.strip()


def getvar(fastboot: str, serial: str, name: str) -> str | None:
    result = run([fastboot, "-s", serial, "getvar", name], check=False)
    for raw in (result.stdout + "\n" + result.stderr).splitlines():
        match = re.match(
            rf"^{re.escape(name)}\s*[:=]\s*(\S+)",
            clean_line(raw),
            re.IGNORECASE,
        )
        if match:
            return match.group(1)
    return None


def get_codename(fastboot: str, serial: str) -> str:
    codename = getvar(fastboot, serial, "product") or getvar(
        fastboot, serial, "codename"
    )
    if not codename:
        fail("無法讀取裝置 codename/product，為避免操作錯誤裝置已停止。")
    return codename


def get_unlock_state(fastboot: str, serial: str) -> bool:
    value = getvar(fastboot, serial, "unlocked")
    if value is None:
        fail("無法讀取 fastboot getvar unlocked；基於安全考量已停止。")

    normalized = value.strip().lower()
    if normalized in {"yes", "true", "1", "unlocked"}:
        return True
    if normalized in {"no", "false", "0", "locked"}:
        return False
    fail(f"無法辨識 bootloader 解鎖狀態：{value!r}；已停止。")


def parse_token(output: str) -> str | None:
    fragments: list[str] = []
    for raw in output.splitlines():
        match = re.match(
            r"^token\s*[:=]\s*([A-Za-z0-9+/=]+)\s*$",
            clean_line(raw),
            re.IGNORECASE,
        )
        if match:
            fragments.append(match.group(1))
    if not fragments:
        return None

    token = "".join(fragments)
    try:
        base64.b64decode(token, validate=True)
    except Exception as exc:
        raise RuntimeError("裝置回傳的 token 不是有效 Base64。") from exc
    return token


def get_token(fastboot: str, serial: str) -> str:
    for command in (["oem", "get_token"], ["getvar", "token"]):
        result = run([fastboot, "-s", serial, *command], check=False)
        token = parse_token(result.stdout + "\n" + result.stderr)
        if token:
            return token
    fail("無法從 oem get_token 或 getvar token 取得有效 token。")


def load_rsa_key(path: Path) -> rsa.RSAPrivateKey:
    if not path.is_file():
        fail(f"找不到私鑰：{path}")
    data = path.read_bytes()
    try:
        key = load_pem_private_key(data, password=None)
    except (TypeError, ValueError):
        try:
            key = load_der_private_key(data, password=None)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("private.key 格式無效或私鑰有密碼。") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        fail("private.key 不是 RSA 私鑰。")
    validate_rsa_public_numbers(key.public_key().public_numbers(), "private key")
    return key


def validate_rsa_public_numbers(
    numbers: rsa.RSAPublicNumbers, label: str
) -> None:
    if numbers.n.bit_length() != RSA_BYTES * 8:
        fail(f"{label} 必須是 2048-bit RSA，實際為 {numbers.n.bit_length()}-bit。")
    if numbers.e != RSA_PUBLIC_EXPONENT:
        fail(f"{label} RSA exponent 必須是 {RSA_PUBLIC_EXPONENT}，實際為 {numbers.e}。")


def rsa_modulus_sha256(numbers: rsa.RSAPublicNumbers) -> str:
    validate_rsa_public_numbers(numbers, "RSA key")
    modulus = numbers.n.to_bytes(RSA_BYTES, "big")
    return hashlib.sha256(modulus).hexdigest()


def load_public_key_fingerprint(path: Path) -> str:
    if not path.is_file():
        fail(f"找不到 public key：{path}")
    data = path.read_bytes()
    try:
        key = load_pem_public_key(data)
    except (TypeError, ValueError):
        try:
            key = load_der_public_key(data)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("public key 格式無效。") from exc
    if not isinstance(key, rsa.RSAPublicKey):
        fail("public key 不是 RSA 公鑰。")
    return rsa_modulus_sha256(key.public_numbers())


def sign_and_verify(
    token: str,
    private_key: Path,
    signature_file: Path = SIGNATURE_FILE,
    *,
    expected_public_key_sha256: str | None = None,
) -> bytes:
    token_bytes = token.encode("ascii")
    if b"\x00" in token_bytes:
        fail("token 內含 NUL。")

    key = load_rsa_key(private_key)
    numbers = key.private_numbers()
    public = numbers.public_numbers
    public_fingerprint = rsa_modulus_sha256(public)
    if (
        expected_public_key_sha256 is not None
        and public_fingerprint != expected_public_key_sha256.lower()
    ):
        fail("private key 與修補 LK 的 public key fingerprint 不符。")

    padding_length = RSA_BYTES - len(token_bytes) - 3
    if padding_length < 8:
        fail(f"token 過長，PKCS#1 type-1 padding 只剩 {padding_length} bytes。")

    encoded = b"\x00\x01" + (b"\xff" * padding_length) + b"\x00" + token_bytes
    message_int = int.from_bytes(encoded, "big")
    if message_int >= public.n:
        fail("encoded message 超出 RSA modulus。")

    signature = pow(message_int, numbers.d, public.n).to_bytes(RSA_BYTES, "big")
    recovered = pow(int.from_bytes(signature, "big"), public.e, public.n).to_bytes(
        RSA_BYTES, "big"
    )
    if recovered != encoded or len(signature) != RSA_BYTES:
        fail("RSA 本機簽章驗證失敗。")

    signature_file.parent.mkdir(parents=True, exist_ok=True)
    signature_file.write_bytes(signature)
    return signature


def validate_lkpatcher_source() -> None:
    if not (LKPATCHER_DIR / "pyproject.toml").is_file():
        fail("找不到 tools/lkpatcher；請先執行 install_dependencies.bat。")
    git = shutil.which("git")
    if git and (LKPATCHER_DIR / ".git").exists():
        commit = run(
            [git, "-C", str(LKPATCHER_DIR), "rev-parse", "HEAD"]
        ).stdout.strip()
        if commit != LKPATCHER_COMMIT:
            fail(
                "lkpatcher commit 不符："
                f"預期 {LKPATCHER_COMMIT}，實際 {commit}。"
            )
        dirty = run(
            [
                git,
                "-C",
                str(LKPATCHER_DIR),
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ]
        ).stdout.strip()
        if dirty:
            fail("tools/lkpatcher 含未提交或未追蹤變更；拒絕建立映像。")
        return
    marker = LKPATCHER_DIR / ".source-commit"
    marker_commit = (
        marker.read_text(encoding="ascii").strip() if marker.is_file() else ""
    )
    if marker_commit != LKPATCHER_COMMIT:
        fail("無法證明 ZIP 版 lkpatcher 的來源 commit。")


def prepare_lk(
    stock_lk: Path,
    public_key: Path,
    output: Path,
    manifest_path: Path,
    cert_bypass_mode: str,
    *,
    force_output: bool = False,
) -> dict[str, Any]:
    if cert_bypass_mode not in {"override", "wrap"}:
        fail("cert bypass mode 必須是 override 或 wrap。")
    stock_lk = stock_lk.resolve()
    public_key = public_key.resolve()
    output = output.resolve()
    manifest_path = manifest_path.resolve()
    if not stock_lk.is_file():
        fail(f"找不到 Stock LK：{stock_lk}")
    if output == stock_lk:
        fail("輸出路徑不得覆蓋 Stock LK。")
    if output.parent != manifest_path.parent:
        fail("manifest 必須和 patched LK 位於同一目錄。")
    if (output.exists() or manifest_path.exists()) and not force_output:
        fail("輸出或 manifest 已存在；請改路徑或使用 --force-output。")

    validate_lkpatcher_source()
    public_fingerprint = load_public_key_fingerprint(public_key)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(f".{output.name}.partial")
    if partial.exists():
        if not force_output:
            fail(f"暫存輸出已存在：{partial}")
        partial.unlink()

    command = [
        sys.executable,
        "-m",
        "lkpatcher",
        str(stock_lk),
        "--xiaomi-unlock-key",
        str(public_key),
        "--cert-bypass",
        cert_bypass_mode,
        "-o",
        str(partial),
    ]
    try:
        result = run(command, cwd=LKPATCHER_DIR)
        if result.stdout.strip():
            print(result.stdout.strip())
        if result.stderr.strip():
            print(result.stderr.strip(), file=sys.stderr)
        if not partial.is_file():
            fail("lkpatcher 沒有建立暫存輸出。")
        parse_result = run(
            [
                sys.executable,
                "-m",
                "lkpatcher",
                str(partial),
                "--partition-info",
                "lk",
            ],
            cwd=LKPATCHER_DIR,
        )
        if parse_result.stdout.strip():
            print(parse_result.stdout.strip())

        stock_size = stock_lk.stat().st_size
        patched_size = partial.stat().st_size
        stock_hash = sha256_file(stock_lk)
        patched_hash = sha256_file(partial)
        if patched_size <= 0:
            fail("patched LK 大小無效。")
        if patched_hash == stock_hash:
            fail("patched LK 與 Stock LK SHA-256 相同；拒絕發布空修補。")

        partial.replace(output)
        manifest: dict[str, Any] = {
            "schema_version": MANIFEST_SCHEMA,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "lkpatcher_commit": LKPATCHER_COMMIT,
            "cert_bypass_mode": cert_bypass_mode,
            "stock_lk": {
                "name": stock_lk.name,
                "size": stock_size,
                "sha256": stock_hash,
            },
            "patched_lk": {
                "file": output.name,
                "size": patched_size,
                "size_delta": patched_size - stock_size,
                "sha256": patched_hash,
            },
            "unlock_key": {
                "fingerprint_algorithm": "sha256-rsa-modulus-be",
                "modulus_sha256": public_fingerprint,
                "modulus_bits": RSA_BYTES * 8,
                "public_exponent": RSA_PUBLIC_EXPONENT,
            },
        }
        atomic_write_json(manifest_path, manifest)
        print(f"Patched LK       : {output}")
        print(f"Patched SHA-256  : {patched_hash}")
        print(f"Key fingerprint  : {public_fingerprint}")
        print(f"Manifest         : {manifest_path}")
        return manifest
    finally:
        if partial.exists():
            partial.unlink()


def load_unlock_manifest(
    manifest_path: Path,
    private_key: Path,
) -> dict[str, Any]:
    manifest_path = manifest_path.resolve()
    if not manifest_path.is_file():
        fail(f"找不到 unlock manifest：{manifest_path}；請先執行 prepare。")
    try:
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("unlock manifest 不是有效 JSON。") from exc
    if not isinstance(value, dict) or value.get("schema_version") != MANIFEST_SCHEMA:
        fail("unlock manifest schema 不相容。")
    if value.get("lkpatcher_commit") != LKPATCHER_COMMIT:
        fail("unlock manifest 的 lkpatcher commit 不符。")
    if value.get("cert_bypass_mode") not in {"override", "wrap"}:
        fail("unlock manifest 的 cert bypass mode 無效。")

    stock = value.get("stock_lk")
    patched = value.get("patched_lk")
    key_info = value.get("unlock_key")
    if not all(isinstance(item, dict) for item in (stock, patched, key_info)):
        fail("unlock manifest 缺少必要 object。")
    assert isinstance(stock, dict)
    assert isinstance(patched, dict)
    assert isinstance(key_info, dict)

    try:
        stock_size = int(stock["size"])
        patched_size = int(patched["size"])
        size_delta = int(patched["size_delta"])
        stock_hash = str(stock["sha256"]).lower()
        patched_hash = str(patched["sha256"]).lower()
        patched_name = str(patched["file"])
        expected_key_hash = str(key_info["modulus_sha256"]).lower()
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("unlock manifest 欄位不完整。") from exc

    for label, digest in (
        ("Stock LK", stock_hash),
        ("patched LK", patched_hash),
        ("unlock key", expected_key_hash),
    ):
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            fail(f"unlock manifest 的 {label} SHA-256 無效。")
    if stock_size <= 0 or patched_size <= 0:
        fail("unlock manifest 的 Stock/patched LK size 無效。")
    if size_delta != patched_size - stock_size:
        fail("unlock manifest 的 patched LK size_delta 不符。")
    if patched_hash == stock_hash:
        fail("unlock manifest 的 patched LK 與 Stock LK hash 相同。")
    if (
        key_info.get("fingerprint_algorithm") != "sha256-rsa-modulus-be"
        or key_info.get("modulus_bits") != RSA_BYTES * 8
        or key_info.get("public_exponent") != RSA_PUBLIC_EXPONENT
    ):
        fail("unlock manifest 的 RSA key metadata 不相容。")
    if not patched_name or Path(patched_name).name != patched_name:
        fail("unlock manifest 的 patched LK file 不得包含路徑。")
    patched_path = manifest_path.parent / patched_name
    if not patched_path.is_file():
        fail(f"manifest 對應的 patched LK 不存在：{patched_path}")
    if patched_path.stat().st_size != patched_size:
        fail("manifest 對應的 patched LK size 已改變。")
    if sha256_file(patched_path) != patched_hash:
        fail("manifest 對應的 patched LK SHA-256 已改變。")

    key = load_rsa_key(private_key)
    private_fingerprint = rsa_modulus_sha256(key.public_key().public_numbers())
    if private_fingerprint != expected_key_hash:
        fail("private.key 與 prepare manifest 的 unlock public key 不符。")
    value["manifest_path"] = str(manifest_path)
    value["patched_lk_path"] = str(patched_path)
    return value


def write_public_key(private_key: Path, destination: Path) -> str:
    """Write the RSA public key PEM for private_key; return its modulus SHA-256."""
    key = load_rsa_key(private_key)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    return rsa_modulus_sha256(key.public_key().public_numbers())


def resolve_unlock_manifest(manifest: Path | None) -> Path | None:
    """An explicit --manifest is required to exist; the default one is optional."""
    if manifest is not None:
        return manifest
    return DEFAULT_MANIFEST if DEFAULT_MANIFEST.is_file() else None


def unlock_device(manifest_path: Path | None, private_key: Path) -> int:
    try:
        key = load_rsa_key(private_key)
        key_hash = rsa_modulus_sha256(key.public_key().public_numbers())
        expected_key_hash: str | None = None
        patched_hash: str | None = None
        if manifest_path is not None:
            manifest = load_unlock_manifest(manifest_path, private_key)
            expected_key_hash = str(manifest["unlock_key"]["modulus_sha256"])
            patched_hash = str(manifest["patched_lk"]["sha256"])

        fastboot = find_fastboot()
        serial = select_single_device(fastboot)
        codename = get_codename(fastboot, serial)
        is_unlocked = get_unlock_state(fastboot, serial)

        print("=" * 60)
        print(f"SN         : {serial}")
        print(f"Codename   : {codename}")
        print(f"Bootloader : {'UNLOCKED' if is_unlocked else 'LOCKED'}")
        print(f"Key SHA-256: {key_hash}")
        if patched_hash:
            print(f"LK SHA-256 : {patched_hash}（manifest 已核對）")
        else:
            print("Manifest   : 無，略過本機 LK 與金鑰核對")
        print("=" * 60)

        if is_unlocked:
            print("裝置目前已是解鎖狀態，已停止；不會重新取得 Token 或送出解鎖指令。")
            return 0

        token = get_token(fastboot, serial)
        signature = sign_and_verify(
            token,
            private_key,
            expected_public_key_sha256=expected_key_hash,
        )
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        print(f"Token SHA-256     : {token_hash}")
        print(f"Signature SHA-256 : {hashlib.sha256(signature).hexdigest()}")
        print("本機 RSA 驗證成功。")

        print("\n[重要警告]")
        print("1. 僅限自行持有的開發裝置，且 LK 內必須是自行持有私鑰所對應的公鑰。")
        print("2. 解鎖通常會清除 userdata，請先完成備份。")
        print("3. 解鎖可能影響 OTA、DRM、裝置完整性與保固狀態。")
        print("4. 請確認上方 SN 與 Codename 確實是目標開發裝置。")
        print("5. 請確保具備原廠映像、可用救磚模式與穩定 USB 連線。")

        answer = input('確認後輸入 yes 才會送出 "stage + oem unlock"：')
        if answer.strip().lower() != "yes":
            print("已取消；未向裝置傳送解鎖指令。")
            return 0

        # Re-check immediately before the destructive operation.
        if get_unlock_state(fastboot, serial):
            print("裝置已變成解鎖狀態，已停止；不會重複送出解鎖指令。")
            return 0
        if get_codename(fastboot, serial) != codename:
            fail("人工確認期間裝置 codename/product 已改變。")

        run([fastboot, "-s", serial, "stage", str(SIGNATURE_FILE)])
        run([fastboot, "-s", serial, "oem", "unlock"])
        print("解鎖指令已送出，請查看裝置畫面與 fastboot 回應。")
        return 0

    except (OSError, RuntimeError) as exc:
        print(f"\n[ERROR] {exc}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare a Xiaomi/MTK LK and run the matching OEM unlock flow."
    )
    subparsers = parser.add_subparsers(dest="command")

    prepare = subparsers.add_parser(
        "prepare", help="patch exact Stock LK and create a key-bound manifest"
    )
    prepare.add_argument("stock_lk", type=Path)
    key_source = prepare.add_mutually_exclusive_group()
    key_source.add_argument(
        "--private-key",
        type=Path,
        default=PRIVATE_KEY,
        help="derive the unlock public key from this key (default: private.key)",
    )
    key_source.add_argument(
        "--public-key", type=Path, help="use this RSA-2048 public key instead"
    )
    prepare.add_argument("-o", "--output", type=Path)
    prepare.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    prepare.add_argument(
        "--cert-bypass", choices=("override", "wrap"), default="override"
    )
    prepare.add_argument("--force-output", action="store_true")

    unlock = subparsers.add_parser(
        "unlock", help="sign the token and run fastboot OEM unlock"
    )
    unlock.add_argument(
        "--manifest",
        type=Path,
        help="manifest to check before unlocking "
        "(default: unlock-output/xiaomi-unlock-manifest.json if it exists)",
    )
    unlock.add_argument("--private-key", type=Path, default=PRIVATE_KEY)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        arguments = ["unlock"]
    parser = build_parser()
    args = parser.parse_args(arguments)
    try:
        if args.command == "prepare":
            output = args.output
            if output is None:
                output = OUTPUT_DIR / f"{args.stock_lk.stem}-xiaomi-unlock.img"
            if args.public_key is not None:
                prepare_lk(
                    args.stock_lk,
                    args.public_key,
                    output,
                    args.manifest,
                    args.cert_bypass,
                    force_output=args.force_output,
                )
                return 0
            with tempfile.TemporaryDirectory() as temporary:
                public_key = Path(temporary) / "public.pem"
                write_public_key(args.private_key, public_key)
                prepare_lk(
                    args.stock_lk,
                    public_key,
                    output,
                    args.manifest,
                    args.cert_bypass,
                    force_output=args.force_output,
                )
            return 0
        if args.command == "unlock":
            manifest = resolve_unlock_manifest(args.manifest)
            return unlock_device(manifest, args.private_key)
        parser.error("請指定 prepare 或 unlock。")
    except (OSError, RuntimeError) as exc:
        print(f"\n[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
