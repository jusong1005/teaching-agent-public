"""把 API Key 加密后再落盘（Windows DPAPI）。

为什么是 DPAPI 而不是自己做 AES
--------------------------------
- 标准库没有 AES，引第三方加密库违背"核心零依赖"；
- 自己管主密钥还得回答"主密钥放哪"——放磁盘上等于没加密；
- DPAPI 的主密钥由 Windows 按**当前登录用户**托管：同一台机器换个用户、
  或者把数据库文件拷到别的电脑，都解不开。这正是桌面单用户场景要的。

密文格式：`dpapi:v1:<base64>`。带版本前缀是为了以后能换方案而不必猜旧数据是什么。

非 Windows 平台直接报 `SecretStoreUnavailable`——宁可明说存不了，也不退回明文。
（借鉴 wenflow 的做法：密文带版本前缀、发送前确认不是密文、界面只给尾号。）
"""

from __future__ import annotations

import base64
import sys

PREFIX = "dpapi:v1:"

#: 附加熵：把密文绑在"这个应用的服务商 Key"这个用途上，别的程序拿同一用户身份
#: 调 DPAPI 也得知道它才能解。不是秘密，只是防误用。
#: 里面的 teaching-agent 是改名 Lectio 之前的旧名，**不要跟着改**：一改，已经存进库的 Key 全都解不开。
_ENTROPY = b"teaching-agent/provider-key/v1"


class SecretStoreUnavailable(RuntimeError):
    """这台机器上没有可用的系统级加密（不是 Windows）。"""


def available() -> bool:
    return sys.platform == "win32"


def is_ciphertext(value: str) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def _crypt(data: bytes, protect: bool) -> bytes:
    if not available():
        raise SecretStoreUnavailable("API Key 的加密存储目前只支持 Windows（DPAPI）")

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

    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), None, ctypes.byref(entropy), None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), None, ctypes.byref(entropy), None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.get_last_error() or 0,
                      "DPAPI 加密失败" if protect else
                      "DPAPI 解密失败（数据是别的 Windows 用户或别的电脑上存的？）")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(plaintext: str) -> str:
    """明文 → `dpapi:v1:…`。"""
    return PREFIX + base64.b64encode(_crypt(plaintext.encode("utf-8"), True)).decode("ascii")


def unprotect(ciphertext: str) -> str:
    """`dpapi:v1:…` → 明文。格式不对或解不开都抛异常，绝不返回半成品。"""
    if not is_ciphertext(ciphertext):
        raise ValueError("不是本应用写的密文")
    return _crypt(base64.b64decode(ciphertext[len(PREFIX):]), False).decode("utf-8")


def tail(plaintext: str, n: int = 4) -> str:
    """界面上能显示的只有尾号；太短的 Key 连尾号也不给。"""
    value = (plaintext or "").strip()
    return value[-n:] if len(value) >= 8 else ""
