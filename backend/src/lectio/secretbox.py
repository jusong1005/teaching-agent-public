"""把 API Key 加密后再落盘（Windows DPAPI / macOS 用户级主密钥认证加密）。

设计原则
--------
- 标准库优先，不引入第三方加密依赖；
- Windows 使用系统级 DPAPI（`dpapi:v1:<base64>`），主密钥由 Windows 当前登录用户托管；
- macOS 使用保存在用户应用支持目录（`~/Library/Application Support/com.lectio.desktop/master.key`，权限 `0600`，
  位于 `workspace/` 之外）的 32 字节随机主密钥，配合随机 Nonce + SHA256-CTR + HMAC-SHA256 认证加密
  （`macbox:v1:<base64>`）。既保证把 `workspace/` 拷到别的电脑或换系统用户无法解密，又避免未公证应用每次升级
  触发 macOS 钥匙串重复弹密码框；
- 其他未适配平台直接报 `SecretStoreUnavailable`——宁可明说存不了，也不退回明文。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from pathlib import Path
import struct
import sys

DPAPI_PREFIX = "dpapi:v1:"
MACBOX_PREFIX = "macbox:v1:"
PREFIX = DPAPI_PREFIX if sys.platform == "win32" else MACBOX_PREFIX

#: 附加熵：把密文绑在"这个应用的服务商 Key"这个用途上。
#: 里面的 teaching-agent 是改名 Lectio 之前的旧名，**不要跟着改**：一改，已经存进库的 Key 全都解不开。
_ENTROPY = b"teaching-agent/provider-key/v1"
_NONCE_LEN = 16
_TAG_LEN = 32


class SecretStoreUnavailable(RuntimeError):
    """这台机器上没有可用的本地加密存储。"""


def _keyfile_override() -> str:
    """读取显式主密钥文件路径；Windows 打包生产版禁止通过环境变量静默绕过 DPAPI。"""
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        return ""
    return os.environ.get("LECTIO_KEYFILE", "").strip()


def available() -> bool:
    return sys.platform in ("win32", "darwin") or bool(_keyfile_override())


def storage_backend() -> str:
    """当前实际启用的加密后端标识（与 protect() 保持一致）。"""
    if sys.platform == "win32" and not _keyfile_override():
        return "dpapi"
    if available():
        return "keyfile"
    return "none"


def is_ciphertext(value: str) -> bool:
    return isinstance(value, str) and (value.startswith(DPAPI_PREFIX) or value.startswith(MACBOX_PREFIX))


def _dpapi_crypt(data: bytes, protect_mode: bool) -> bytes:
    if sys.platform != "win32":
        raise SecretStoreUnavailable("DPAPI 仅在 Windows 上可用")

    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes) -> tuple[DATA_BLOB, ctypes.Array]:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]

    source, _keep1 = blob(data)
    entropy, _keep2 = blob(_ENTROPY)
    out = DATA_BLOB()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1

    if protect_mode:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), None, ctypes.byref(entropy), None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), None, ctypes.byref(entropy), None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.get_last_error() or 0,
                      "DPAPI 加密失败" if protect_mode else
                      "DPAPI 解密失败（数据是别的 Windows 用户或别的电脑上存的？）")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def _mac_keyfile_path() -> Path:
    override = _keyfile_override()
    if override:
        return Path(override)
    return Path.home() / "Library" / "Application Support" / "com.lectio.desktop" / "master.key"


def _read_existing_keyfile(target: Path) -> bytes:
    """安全读取既有主密钥文件：POSIX 下拒绝符号链接、非当前用户属主与过宽权限，并校验严格 32 字节。"""
    import stat

    open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), open_flags)
    except OSError as exc:
        raise OSError(f"无法安全读取主密钥文件：{target}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"主密钥路径不是普通文件：{target}")
        if os.name == "posix":
            if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
                raise PermissionError(f"主密钥文件属主不匹配：{target}")
            if st.st_mode & 0o077:
                try:
                    os.fchmod(fd, 0o600)
                except OSError as exc:
                    raise PermissionError(f"主密钥文件权限过宽（需 0600）：{target}") from exc
        raw = os.read(fd, 64)
    finally:
        os.close(fd)
    if len(raw) != 32:
        raise ValueError(f"主密钥文件长度异常（需 32 字节）：{target}")
    return raw


def _load_or_create_master_key(key_path: Path | None = None) -> bytes:
    target = key_path or _mac_keyfile_path()
    if target.exists() or target.is_symlink():
        return _read_existing_keyfile(target)

    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass

    fresh = os.urandom(32)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), flags, 0o600)
        try:
            written = 0
            while written < len(fresh):
                written += os.write(fd, fresh[written:])
        finally:
            os.close(fd)
        return fresh
    except FileExistsError:
        return _read_existing_keyfile(target)


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    needed = length
    while needed > 0:
        blk = hmac.new(enc_key, nonce + struct.pack(">I", counter), hashlib.sha256).digest()
        blocks.append(blk)
        needed -= len(blk)
        counter += 1
    return b"".join(blocks)[:length]


def _macbox_encrypt(plaintext: bytes, key_path: Path | None = None) -> bytes:
    master = _load_or_create_master_key(key_path)
    enc_key = hmac.new(master, b"enc:" + _ENTROPY, hashlib.sha256).digest()
    mac_key = hmac.new(master, b"mac:" + _ENTROPY, hashlib.sha256).digest()
    nonce = os.urandom(_NONCE_LEN)
    stream = _keystream(enc_key, nonce, len(plaintext))
    body = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, nonce + body, hashlib.sha256).digest()
    return nonce + body + tag


def _macbox_decrypt(blob: bytes, key_path: Path | None = None) -> bytes:
    if len(blob) < _NONCE_LEN + _TAG_LEN:
        raise ValueError("密文长度不合法")
    key_file = key_path or _mac_keyfile_path()
    if not key_file.is_file():
        raise OSError("解密失败：未找到本机主密钥（数据是别的电脑或别的账户存的？）")
    master = _load_or_create_master_key(key_file)
    enc_key = hmac.new(master, b"enc:" + _ENTROPY, hashlib.sha256).digest()
    mac_key = hmac.new(master, b"mac:" + _ENTROPY, hashlib.sha256).digest()

    nonce = blob[:_NONCE_LEN]
    body = blob[_NONCE_LEN:-_TAG_LEN]
    got_tag = blob[-_TAG_LEN:]
    expect_tag = hmac.new(mac_key, nonce + body, hashlib.sha256).digest()
    if not hmac.compare_digest(got_tag, expect_tag):
        raise OSError("解密失败：密钥不匹配或密文已损坏（数据是别的电脑存的？）")
    stream = _keystream(enc_key, nonce, len(body))
    return bytes(a ^ b for a, b in zip(body, stream))


def protect(plaintext: str) -> str:
    """明文 → `dpapi:v1:…`（Windows）或 `macbox:v1:…`（macOS）。"""
    raw = plaintext.encode("utf-8")
    if sys.platform == "win32" and not _keyfile_override():
        return DPAPI_PREFIX + base64.b64encode(_dpapi_crypt(raw, True)).decode("ascii")
    if available():
        return MACBOX_PREFIX + base64.b64encode(_macbox_encrypt(raw)).decode("ascii")
    raise SecretStoreUnavailable("API Key 的加密存储目前仅支持 Windows 与 macOS")


def unprotect(ciphertext: str) -> str:
    """密文 → 明文。格式不对或解不开都抛异常，绝不返回半成品。"""
    if not is_ciphertext(ciphertext):
        raise ValueError("不是本应用写的密文")
    if ciphertext.startswith(DPAPI_PREFIX):
        raw_b64 = ciphertext[len(DPAPI_PREFIX):]
        return _dpapi_crypt(base64.b64decode(raw_b64), False).decode("utf-8")
    if ciphertext.startswith(MACBOX_PREFIX):
        raw_b64 = ciphertext[len(MACBOX_PREFIX):]
        return _macbox_decrypt(base64.b64decode(raw_b64)).decode("utf-8")
    raise ValueError("不支持的密文版本")


def tail(plaintext: str, n: int = 4) -> str:
    """界面上能显示的只有尾号；太短的 Key 连尾号也不给。"""
    value = (plaintext or "").strip()
    return value[-n:] if len(value) >= 8 else ""
