"""lectio —— 课件驱动的教学资源衍生（桌面端后端）

PPT → 讲义与讲稿 → 音频 → 字幕 → 视频，以及出题。各模块的说明见 backend/README.md。
"""

from __future__ import annotations

import os
import ssl
import sys

__version__ = "0.3.11"


def _find_ca_bundle() -> str | None:
    """按 环境变量 → certifi 包 → PyInstaller _MEIPASS → 系统根证书 顺序查找可用 CA 证书链。"""
    env_file = os.environ.get("SSL_CERT_FILE", "").strip()
    if env_file and os.path.isfile(env_file):
        return env_file
    try:
        import certifi  # type: ignore[import-not-found]

        cpath = certifi.where()
        if cpath and os.path.isfile(cpath):
            return cpath
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = os.path.join(str(meipass), "certifi", "cacert.pem")
        if os.path.isfile(bundled):
            return bundled
    for sys_ca in (
        "/etc/ssl/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
    ):
        if os.path.isfile(sys_ca):
            return sys_ca
    return None


def ensure_ssl_certs() -> str | None:
    """修复 macOS / PyInstaller 独立 Python 因找不到编译期 OpenSSL cert.pem 导致 HTTPS 校验证书失败。"""
    verify_paths = ssl.get_default_verify_paths()
    if verify_paths.cafile and os.path.isfile(verify_paths.cafile):
        return verify_paths.cafile

    # Windows 下 create_default_context() 会自动读取系统 CryptoAPI 根证书库，无需强覆盖
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        return None

    cafile = _find_ca_bundle()
    if not cafile:
        return None

    if not os.environ.get("SSL_CERT_FILE", "").strip():
        os.environ["SSL_CERT_FILE"] = cafile
    if not os.environ.get("REQUESTS_CA_BUNDLE", "").strip():
        os.environ["REQUESTS_CA_BUNDLE"] = cafile

    def _verified_https_context(*args, **kwargs):
        ctx = ssl.create_default_context(*args, **kwargs)
        try:
            if ctx.cert_store_stats().get("x509_ca", 0) == 0:
                ctx.load_verify_locations(cafile=cafile)
        except Exception:
            ctx.load_verify_locations(cafile=cafile)
        return ctx

    ssl._create_default_https_context = _verified_https_context  # type: ignore[assignment]
    return cafile


ensure_ssl_certs()

__all__ = [
    "__version__",
    "ensure_ssl_certs",
    "cache",
    "config",
    "io",
    "llm",
    "models",
    "paths",
    "pipeline",
    "ppt",
    "prompts",
    "quality",
    "textutil",
]
