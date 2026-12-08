"""统一出网安全防护与敏感信息脱敏工具。

职责：
1. URL 规范化、源站（Origin）提取与协议/私网拦截；
2. 禁止跨源重定向转发 `Authorization` / `Cookie` 头，禁止 HTTPS→HTTP 降级或非 HTTP(S) 重定向；
3. 为 HTTP 正常响应体与错误体提供显式字节上限读取，防止恶意上游耗尽内存；
4. 对日志与报错文本中的疑似 API Key / Bearer Token 执行脱敏。
"""

from __future__ import annotations

import ipaddress
import re
import socket
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urljoin, urlsplit

_ORIG_URLOPEN = urllib.request.urlopen

#: 默认最大 JSON / 文本响应体（16 MB）
DEFAULT_MAX_JSON_BYTES = 16 * 1024 * 1024
#: 默认最大单句音频响应体（32 MB）
DEFAULT_MAX_AUDIO_BYTES = 32 * 1024 * 1024
#: 默认最大错误体读取上限（64 KB）
DEFAULT_MAX_ERROR_BYTES = 64 * 1024

_SECRET_PATTERNS = (
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-~+/=]{8,}"), r"\1***"),
    (re.compile(r"(?i)(api[_-]?key\s*[=:]\s*)['\"]?[A-Za-z0-9._\-~+/=]{8,}['\"]?"), r"\1***"),
    (re.compile(r"\bsk-[A-Za-z0-9._\-]{8,}\b"), "sk-***"),
)


def is_loopback_host(host: str) -> bool:
    """严格判断主机名是否为本机回环地址（禁止 `startswith('127.')` 类域名前缀绕过）。"""
    h = (host or "").strip().lower()
    if not h:
        return False
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def origin_of(url: str) -> tuple[str, str, int] | None:
    """提取规范化源站 `(scheme, hostname, port)`；非法 URL 返回 `None`。"""
    raw = str(url or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            return None
        port = parts.port or (443 if scheme == "https" else 80)
        return (scheme, host, port)
    except ValueError:
        return None


def validate_http_url(
    url: str,
    *,
    require_https_non_loopback: bool = False,
    allowed_hosts: tuple[str, ...] | None = None,
    block_private_ips: bool = False,
) -> str:
    """校验出网 HTTP(S) URL：拒绝非 http/https、嵌入式 userinfo，并按需校验 HTTPS/域名/私网。"""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("服务地址不能为空")
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        _ = parts.port
    except ValueError as exc:
        raise ValueError("服务地址格式不正确") from exc
    if scheme not in ("http", "https") or not host:
        raise ValueError("服务地址必须使用 http:// 或 https:// 且包含有效主机名")
    if parts.username or parts.password:
        raise ValueError("服务地址不允许在 URL 中嵌入账号或密码")
    if require_https_non_loopback and scheme != "https" and not is_loopback_host(host):
        raise ValueError("非本机服务地址必须使用 https:// 加密传输")
    if allowed_hosts is not None:
        if not any(host == h or host.endswith("." + h) for h in allowed_hosts):
            raise ValueError(f"目标域名不在允许范围：{host}")
    if block_private_ips:
        _assert_public_host(host)
    return raw


def _is_non_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _assert_public_host(host: str) -> None:
    if host == "localhost":
        raise ValueError("目标地址不允许指向本机或内网主机")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if _is_non_public_ip(ip_obj):
            raise ValueError("目标地址不允许指向本机或内网网段")
        return
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return
    for info in infos:
        addr = info[4][0]
        try:
            resolved = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_non_public_ip(resolved):
            raise ValueError("目标域名解析到了本机或内网地址，已拦截")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """安全重定向处理器：拦截非 HTTP(S) 与 HTTPS→HTTP 降级，跨源时剥离认证头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        target = urljoin(req.full_url, newurl)
        src_origin = origin_of(req.full_url)
        dst_origin = origin_of(target)
        if dst_origin is None:
            raise urllib.error.HTTPError(target, code, "Blocked redirect to non-HTTP(S) URL", headers, fp)
        if src_origin and src_origin[0] == "https" and dst_origin[0] != "https":
            raise urllib.error.HTTPError(target, code, "Blocked HTTPS to HTTP redirect downgrade", headers, fp)
        new_req = super().redirect_request(req, fp, code, msg, headers, target)
        if new_req is None:
            return None
        if src_origin != dst_origin:
            for hdr in ("Authorization", "Proxy-Authorization", "Cookie"):
                new_req.remove_header(hdr)
                new_req.unredirected_hdrs.pop(hdr.capitalize(), None)
                new_req.unredirected_hdrs.pop(hdr, None)
        return new_req


_SAFE_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def safe_urlopen(req: urllib.request.Request | str, *, timeout: float) -> Any:
    """安全发起 HTTP(S) 请求；若测试 monkeypatch 了 `urllib.request.urlopen` 则透明兼容。"""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    validate_http_url(url)
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    return _SAFE_OPENER.open(req, timeout=timeout)


def read_limited(resp: Any, max_bytes: int = DEFAULT_MAX_JSON_BYTES, label: str = "上游响应") -> bytes:
    """带字节上限地读取响应体，超出上限立即抛错，防止上游返回超大包引发 OOM。"""
    try:
        raw = resp.read(max_bytes + 1)
    except TypeError:
        raw = resp.read()
    if len(raw) > max_bytes:
        mb = max(1, max_bytes // (1024 * 1024))
        raise RuntimeError(f"{label}体积超过上限（>{mb} MB），已中止读取")
    return raw


def read_error_body(err: urllib.error.HTTPError, max_bytes: int = DEFAULT_MAX_ERROR_BYTES) -> bytes:
    """限长读取 HTTPError 响应体。"""
    try:
        return err.read(max_bytes)
    except TypeError:
        try:
            return err.read()[:max_bytes]
        except Exception:
            return b""
    except Exception:
        return b""


def redact_secrets(text: str) -> str:
    """脱敏报错或日志中可能回显的 Bearer Token / sk- 密钥 / api_key 参数。"""
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out
