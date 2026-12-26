"""网络层安全小工具（G-审计 安全细节 / R18 中-10）。

集中容易被各处写歪的三件事：
1. base_url 是否安全——自定义端点误配 `http://` 会把 API key 明文发上公网；
   回环地址（本机 Ollama / vLLM 等）不受此限，其它一律要求 https://。
   （R18-M10：旧版手工切串——`https://` 无主机名也返回 True，
    `http://evil.com\\@127.0.0.1` 被 rsplit("@") 误判为回环。改用 urlsplit。）
2. multipart 文本字段清洗——model / language 等值直插报文头，若含 CR/LF
   可注入额外表单字段。
3. safe_urlopen：带 Authorization 的请求禁止跨源/降级重定向——标准库
   HTTPRedirectHandler 会把原 headers（含 Bearer key）原样带到新地址，
   https→http 即明文泄露（R18-M10「推测」项，按最坏情况防御）。
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_secure_url(base_url: str, schemes: tuple = ("https", "http")) -> bool:
    """TLS scheme 且主机名非空即安全；明文 scheme 仅回环主机放行。

    schemes 默认 ("https","http")；WS 侧传 ("wss","ws")（R20-M8：
    统一校验，补齐 realtime_client 手写版漏拦的反斜杠/CRLF）。"""
    raw = (base_url or "").strip()
    if not raw or "\\" in raw or "\r" in raw or "\n" in raw:
        return False   # 反斜杠/CRLF 在解析器间语义分歧或可注入头：直接拒
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return False
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if not host:
        return False
    secure, plain = schemes
    if scheme == secure:
        return True
    if scheme == plain:
        return host in _LOOPBACK_HOSTS
    return False


def is_secure_ws_url(ws_url: str) -> bool:
    """WS 端点校验（R20-M8）：wss:// 恒安全；ws:// 仅回环。"""
    return is_secure_url(ws_url, schemes=("wss", "ws"))


def clean_multipart_value(value: str) -> str:
    """multipart 普通文本字段值：CR/LF 替换为空格，防报文头注入。"""
    return (str(value) if value is not None else "").replace("\r", " ").replace("\n", " ")


def clean_header_value(value: str) -> str:
    """HTTP 头值：只去掉 CR/LF（防头注入），不改内容本身。"""
    return (str(value) if value is not None else "").replace("\r", "").replace("\n", "")


def strip_url_suffixes(base_url: str, suffixes: tuple[str, ...]) -> str:
    """归一化端点 base_url：去空白与尾斜杠，并按顺序剥离已带的已知路径后缀。"""
    u = (base_url or "").strip().rstrip("/")
    for sfx in suffixes:
        if u.endswith(sfx):
            u = u[: -len(sfx)].rstrip("/")
            break
    return u


class _NoCrossOriginRedirect(urllib.request.HTTPRedirectHandler):
    """拒绝降级/跨源重定向（带 key 的请求只允许同 scheme+host 内跳转）。"""

    @staticmethod
    def _norm_port(scheme: str, port) -> int | None:
        # R19 低-16：显式默认端口与缺省视为同源（:443 vs 缺省）；
        # 坏端口（"bad"）不抛 ValueError，按不同源拒绝
        if port is None:
            return {"https": 443, "http": 80}.get(scheme)
        try:
            return int(port)
        except (TypeError, ValueError):
            return -1

    @staticmethod
    def _safe_port(parts) -> object:
        # R19：urlsplit().port 对坏端口（":bad"）本身就抛 ValueError——
        # 先安全取值再交给 _norm_port
        try:
            return parts.port
        except ValueError:
            return "bad"

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        same = (old.scheme.lower(), (old.hostname or "").lower(),
                self._norm_port(old.scheme.lower(), self._safe_port(old))) == (
            new.scheme.lower(), (new.hostname or "").lower(),
            self._norm_port(new.scheme.lower(), self._safe_port(new)))
        if not same:
            raise urllib.error.HTTPError(
                newurl, code, "拒绝跨源重定向（防 API key 泄露）", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoCrossOriginRedirect)


def safe_urlopen(req, timeout: float):
    """urlopen 替身：不跟随跨源/降级重定向。"""
    return build_opener().open(req, timeout=timeout)
