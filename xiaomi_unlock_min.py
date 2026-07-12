#!/usr/bin/env python3
"""Minimal unlock helper for a self-owned Xiaomi/MTK development device.

This tool is only applicable when the device LK contains the public key that
corresponds to the locally held private.key.
"""

from __future__ import annotations

import base64
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn, Optional

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    load_der_private_key,
    load_pem_private_key,
)

BASE_DIR = Path(__file__).resolve().parent
PRIVATE_KEY = BASE_DIR / "private.key"
SIGNATURE_FILE = BASE_DIR / "signature.bin"
RSA_BYTES = 256  # 2048-bit RSA, same as the original implementation


def fail(message: str) -> NoReturn:
    raise RuntimeError(message)


def find_fastboot() -> str:
    local = BASE_DIR / "fastboot.exe"
    if local.is_file():
        return str(local)
    found = shutil.which("fastboot")
    if not found:
        fail("找不到 fastboot.exe；請放在腳本目錄或加入 PATH。")
    return found


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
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
    line = re.sub(r"^\(bootloader\)\s*", "", line.strip(), flags=re.I)
    line = re.sub(r"^INFO\s*", "", line, flags=re.I)
    return line.strip()


def getvar(fastboot: str, serial: str, name: str) -> Optional[str]:
    result = run([fastboot, "-s", serial, "getvar", name], check=False)
    for raw in (result.stdout + "\n" + result.stderr).splitlines():
        match = re.match(rf"^{re.escape(name)}\s*[:=]\s*(\S+)", clean_line(raw), re.I)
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


def parse_token(output: str) -> Optional[str]:
    fragments: list[str] = []
    for raw in output.splitlines():
        match = re.match(
            r"^token\s*[:=]\s*([A-Za-z0-9+/=]+)\s*$",
            clean_line(raw),
            re.I,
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
    return key


def sign_and_verify(token: str, private_key: Path) -> bytes:
    token_bytes = token.encode("ascii")
    if b"\x00" in token_bytes:
        fail("token 內含 NUL。")

    key = load_rsa_key(private_key)
    numbers = key.private_numbers()
    public = numbers.public_numbers
    key_bytes = (public.n.bit_length() + 7) // 8
    if key_bytes != RSA_BYTES:
        fail(f"RSA 金鑰必須是 2048-bit，實際為 {public.n.bit_length()}-bit。")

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

    SIGNATURE_FILE.write_bytes(signature)
    return signature


def main() -> int:
    try:
        fastboot = find_fastboot()
        serial = select_single_device(fastboot)
        codename = get_codename(fastboot, serial)
        is_unlocked = get_unlock_state(fastboot, serial)

        print("=" * 60)
        print(f"SN         : {serial}")
        print(f"Codename   : {codename}")
        print(f"Bootloader : {'UNLOCKED' if is_unlocked else 'LOCKED'}")
        print("=" * 60)

        if is_unlocked:
            print("裝置目前已是解鎖狀態，已停止；不會重新取得 Token 或送出解鎖指令。")
            return 0

        token = get_token(fastboot, serial)
        signature = sign_and_verify(token, PRIVATE_KEY)
        print(f"Token SHA-256     : {hashlib.sha256(token.encode('ascii')).hexdigest()}")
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

        run([fastboot, "-s", serial, "stage", str(SIGNATURE_FILE)])
        run([fastboot, "-s", serial, "oem", "unlock"])
        print("解鎖指令已送出，請查看裝置畫面與 fastboot 回應。")
        return 0

    except (OSError, RuntimeError) as exc:
        print(f"\n[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
