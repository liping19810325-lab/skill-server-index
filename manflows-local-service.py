#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
漫流 AI 剪辑台 · 本机小服务（跨平台 / Python 3 标准库 / 零 pip 依赖）

只监听 127.0.0.1:8788，供 https://www.manflows.com 的 editor.html 调用：
  GET  /api/ping            探测服务、平台、FFmpeg 状态
  GET  /api/guide           中文帮助
  GET  /api/ffmpeg-install  按需自动准备静态 FFmpeg
  GET/POST /api/resolve     把分享链接/直链解析成可播放地址
  GET  /api/media?u=...     流式代理媒体（Range / 防盗链 Referer）
  POST /api/export          FFmpeg 转码导出 / 抽音频 / 生成 GIF / action=remux 把 MKV 转封装成可预览 MP4
  POST /api/probe           探测素材时长 / 音视频流（无 ffprobe 也能用）
  POST /api/transcribe      抽音轨 + 分段 + 本机/第三方转写（绕开浏览器 CORS）
  POST /api/silences        独立静音检测：Whisper 失败时仍可列出可删区间
  POST /api/render          逐片段真渲染：分段变速/倒放/删除区间后重编码（异步任务）
  GET  /api/render/status   查询渲染进度与结果
  POST /api/burn-subtitles  字幕硬烧录到成片像素
  POST /api/ai/chat         LLM 代理：转发 Claude/GPT 等模型请求（含 tools 工具调用），
                            浏览器把已有算力配置随请求传入，由本机转发以绕开 CORS 并避免 Key 暴露
  POST /api/web-search      公网搜索中转：豆包搜索 / 博查，按 provider 选择，前端传入各自的 Key 与关键词，
                            服务端代调并缓存结果（7天），供剧本创作台「参考剧目情报增强」使用；Key 只存用户本机浏览器

所有响应都带 CORS 与 Chrome Private Network Access 头；错误一律返回 JSON，
不向外抛裸异常。被代理目标做基本 SSRF 防护。
"""

import base64
import ipaddress
import gzip
import json
import os
import platform
import re
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import urllib.error
import urllib.request
import urllib.parse
import wave
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

# ----------------------------------------------------------------------------
# 常量
# ----------------------------------------------------------------------------
HOST = "127.0.0.1"
PORT = 8788
VERSION = "1.5.4"

TIMEOUT_FETCH = 10        # 解析网页 / API 请求
TIMEOUT_DOWNLOAD = 15     # 下载静态 FFmpeg（socket 无数据超时）
TIMEOUT_MEDIA = 30        # 媒体流式代理
TIMEOUT_TRANSCODE = 600   # 转码 10 分钟
TIMEOUT_ASR = 180         # 单段语音转写
TIMEOUT_AI = 180          # LLM 单次工具循环请求
TIMEOUT_ASR_PROBE = 1.2   # 探测本机 faster-whisper
ASR_LOCAL_BASE = "http://127.0.0.1:9000"
# 自动化 SSE 流式的本机上游目标：必须用本机回环（不是公网隧道域名），
# 否则 /api/ai/cancel shutdown 的是"本机→CF 隧道"这段，断连被缓冲，Strata 不会停。
# 换端口时用环境变量 MF_STREAM_LOCAL_TARGET 覆盖即可。
STREAM_LOCAL_TARGET = os.environ.get("MF_STREAM_LOCAL_TARGET", "http://127.0.0.1:8080/v1/chat/completions")
ASR_CHUNK_SEC = 60        # 每段 60 秒（16k/mono WAV ≈ 1.9MB，远低于模型 20MB 上限）
RENDER_CHUNK_SEC = 2.0    # 真渲染每段最长 2 秒：reverse 只缓存单段帧，长视频不爆内存
RENDER_MAX_SEGMENTS = 600 # 单个渲染任务最多段数（约 20 分钟）
RENDER_TIMEOUT_SEG = 180  # 单段 FFmpeg 超时
RENDER_JOB_TTL = 1800     # 渲染结果保留 30 分钟
CHUNK = 64 * 1024
MAX_BODY = 300 * 1024 * 1024  # 300MB 请求体上限

UA_DESKTOP = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1")

FFMPEG_GUIDE = {
    "mac": "https://brew.sh/ 与 https://evermeet.cx/ffmpeg/",
    "windows": "https://www.gyan.dev/ffmpeg/builds/",
    "linux": "sudo apt install ffmpeg",
}

# 给导出弹窗用的「可点开」三平台安装指引：每个用户用自己电脑上的 FFmpeg，
# 不依赖开发者机器；服务启动时也会自动准备静态版到 ~/.manflows/bin/。
FFMPEG_INSTALL_GUIDE = {
    "mac": {
        "title": "macOS",
        "urls": ["https://brew.sh/", "https://evermeet.cx/ffmpeg/"],
        "cmd": "brew install ffmpeg",
        "note": "装完重开「启动本机服务.command」；或点导出弹窗里的自动安装。Apple Silicon 可用 evermeet 静态版。"
    },
    "windows": {
        "title": "Windows",
        "urls": ["https://www.gyan.dev/ffmpeg/builds/",
                 "https://github.com/BtbN/FFmpeg-Builds/releases"],
        "cmd": "winget install --id Gyan.FFmpeg",
        "note": "或下载 ffmpeg-release-essentials.zip 解压，把 bin\\ffmpeg.exe 放到 C:\\ffmpeg\\bin\\ 并加入 PATH；"
                "也可直接点自动安装，服务会下载到用户目录 ~/.manflows/bin/ffmpeg.exe。"
    },
    "linux": {
        "title": "Linux",
        "urls": ["https://ffmpeg.org/download.html"],
        "cmd": "sudo apt install ffmpeg",
        "note": "Fedora 用 sudo dnf install ffmpeg；装完重启本机服务。"
    }
}

ASR_INSTALL_GUIDE = (
    "本机没检测到 faster-whisper，也没有可用的第三方转写接口。"
    "最省事的做法是在本机终端执行一次：pip install faster-whisper-server "
    "（或 pip install faster-whisper && pip install uvicorn），"
    "再用默认 9000 端口启动 OpenAI 兼容的 /v1/audio/transcriptions；"
    "也可以改用提供 whisper-1 / gpt-4o-transcribe 通道的第三方 API，"
    "在创作台/画布「算力总控 → 第三方API」里填好地址与密钥即可（由本服务转发，不受浏览器跨域限制）。"
)

COMMON_FFMPEG = [
    "/opt/homebrew/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
    "/usr/bin/ffmpeg",
    r"C:\ffmpeg\bin\ffmpeg.exe",
    r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
]

MEDIA_EXT_KIND = {
    "mp4": "video", "m4v": "video", "webm": "video", "mov": "video",
    "mkv": "video", "avi": "video", "m3u8": "video", "mpd": "video",
    "mp3": "audio", "m4a": "audio", "wav": "audio", "aac": "audio",
    "flac": "audio", "ogg": "audio", "opus": "audio",
    "jpg": "image", "jpeg": "image", "png": "image", "webp": "image",
    "gif": "image", "bmp": "image",
}

CT_BY_EXT = {
    "mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/quicktime",
    "webm": "video/webm", "mkv": "video/x-matroska", "avi": "video/x-msvideo",
    "m3u8": "application/vnd.apple.mpegurl", "mpd": "application/dash+xml",
    "mp3": "audio/mpeg", "m4a": "audio/mp4", "wav": "audio/wav",
    "aac": "audio/aac", "flac": "audio/flac", "ogg": "audio/ogg",
    "opus": "audio/ogg", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "png": "image/png", "webp": "image/webp", "gif": "image/gif",
    "bmp": "image/bmp",
}

EXT_RE = re.compile(
    r"\.(mp4|m4v|webm|mov|mkv|avi|m3u8|mpd|mp3|m4a|wav|aac|flac|ogg|opus|"
    r"jpg|jpeg|png|webp|gif|bmp)(?=[?#&/]|$)", re.I)

HINT_WEBPAGE = (
    "请粘贴以 .mp4/.webm/.mov/.mp3/.m4a/.wav/.jpg/.png 等结尾的媒体直链；"
    "获取直链的方法：在浏览器中打开视频 → 按 F12 打开开发者工具 → "
    "网络(Network)面板筛选 media → 复制该请求的 URL；"
    "抖音/B站的分享链接也可直接粘贴进来由本服务尝试解析。"
)

# ----------------------------------------------------------------------------
# 通用小工具
# ----------------------------------------------------------------------------
def _fail(reason, hint=""):
    return {"ok": False, "reason": reason, "hint": hint}


def _short(e):
    s = str(e).strip().replace("\n", " ")
    return s[:200] if s else e.__class__.__name__


def _plat():
    s = platform.system().lower()
    if s == "darwin":
        return "mac"
    if s == "windows":
        return "windows"
    return "linux"


def _arch():
    m = (platform.machine() or "").lower()
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m in ("x86_64", "amd64"):
        return "x86_64"
    return platform.machine() or "unknown"


def _python_ver():
    return platform.python_version()


def _scrub(text, ff="", td=""):
    if td:
        text = text.replace(td, "<tmp>")
    if ff:
        text = text.replace(ff, "ffmpeg")
    return text


def _scrub_cmd(cmd, ff, td):
    parts = []
    for c in cmd:
        c = _scrub(str(c), ff, td)
        parts.append('"%s"' % c if (" " in c and not c.startswith('"')) else c)
    return " ".join(parts)


# ----------------------------------------------------------------------------
# SSRF 基本防护
# ----------------------------------------------------------------------------
def is_allowed_target(url):
    """只允许公网 http/https；拒绝本机/回环/内网/保留地址与非 http(s) 协议。"""
    try:
        p = urlparse(url)
    except Exception:
        return False, "URL 格式无法解析"
    scheme = (p.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, "只允许 http/https 协议（拒绝 file://、gopher://、ftp:// 等）"
    if p.username or p.password:
        return False, "URL 中不允许携带用户名/密码"
    host = (p.hostname or "").lower().rstrip(".")
    if not host:
        return False, "缺少主机名"
    if host == "localhost" or host.endswith(".localhost"):
        return False, "禁止访问本机/回环地址（localhost）"
    if host in ("metadata.google.internal", "metadata", "169.254.169.254"):
        return False, "禁止访问云元数据/内网地址"
    # 纯数字形式的 IP（如 2130706433 == 127.0.0.1）也拒绝
    if re.fullmatch(r"\d+", host):
        try:
            if 0 <= int(host) <= 0xFFFFFFFF:
                return False, "禁止使用数字形式的内网/回环地址"
        except ValueError:
            pass
    # IP 字面量：回环 / 私有 / 链路本地 / 保留 / 组播 / 未指定，一律拒绝
    try:
        ip = ipaddress.ip_address(host)
        if (ip.is_loopback or ip.is_private or ip.is_link_local or
                ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return False, "禁止访问内网/保留/回环地址：%s" % host
    except ValueError:
        pass  # 普通域名（抖音、B站、CDN 等公网域名）放行
    return True, ""


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """每一跳重定向都做同样检查，防止 302 把请求带进内网。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ok, why = is_allowed_target(newurl)
        if not ok:
            raise urllib.error.URLError("重定向被拒绝：%s" % why)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_SSL_UNVERIFIED = False


def _unverified_ctx():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _build_opener(unverified=False):
    handlers = [_SafeRedirectHandler()]
    if unverified:
        handlers.append(urllib.request.HTTPSHandler(context=_unverified_ctx()))
    return urllib.request.build_opener(*handlers)


def _is_cert_error(e):
    s = str(e).lower()
    if any(k in s for k in ("certificate_verify_failed", "certificate verify failed",
                            "unable to get local issuer", "self signed certificate",
                            "self-signed certificate")):
        return True
    return type(getattr(e, "reason", None)).__name__ == "SSLCertVerificationError"


def _open_url(url, headers=None, timeout=TIMEOUT_FETCH):
    """正常校验 TLS；仅当本机环境证书链不全 / 代理 MITM 导致校验失败时，
    才降级为不校验重试，以保证 macOS 自带或企业代理环境下也能正常取流。"""
    global _SSL_UNVERIFIED
    ok, why = is_allowed_target(url)
    if not ok:
        raise ValueError(why)
    h = {"User-Agent": UA_DESKTOP, "Accept": "*/*"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    try:
        return _build_opener(_SSL_UNVERIFIED).open(req, timeout=timeout)
    except urllib.error.URLError as e:
        if not _SSL_UNVERIFIED and _is_cert_error(e):
            _SSL_UNVERIFIED = True
            print("[提示] 本机 HTTPS 证书校验失败，已自动降级为不校验以保证取流可用；"
                  "在不可信网络下请注意。", file=sys.stderr)
            return _build_opener(True).open(req, timeout=timeout)
        raise


# ----------------------------------------------------------------------------
# FFmpeg 检测 / 自动安装
# ----------------------------------------------------------------------------
_FFMPEG_CACHE = None


def _parse_encoders(text):
    names = []
    for line in text.splitlines():
        m = re.match(r"^\s*[VAS][.A-Z]{5}\s+([A-Za-z0-9_][\w.\-]*)\s", line)
        if m:
            names.append(m.group(1))
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _ffmpeg_info(path):
    version, encoders = "", []
    try:
        p = subprocess.run([path, "-version"], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=15)
        out = (p.stdout + p.stderr).decode("utf-8", "replace")
        m = re.search(r"version\s+([0-9][^\s]*)", out)
        version = m.group(1) if m else (out.splitlines()[0][:80] if out else "")
    except Exception:
        pass
    try:
        p = subprocess.run([path, "-hide_banner", "-encoders"], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=15)
        encoders = _parse_encoders((p.stdout + p.stderr).decode("utf-8", "replace"))
    except Exception:
        pass
    return version, encoders


def detect_ffmpeg():
    """shutil.which → ~/.manflows/bin → 常见路径 → found:false。找到即用缓存。"""
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE and _FFMPEG_CACHE.get("found"):
        return _FFMPEG_CACHE
    exe = "ffmpeg.exe" if _plat() == "windows" else "ffmpeg"
    candidates = []
    w = shutil.which("ffmpeg")
    if w:
        candidates.append(w)
    candidates.append(str(Path.home() / ".manflows" / "bin" / exe))
    candidates.extend(COMMON_FFMPEG)
    path = ""
    for c in candidates:
        try:
            if c and os.path.isfile(c) and (_plat() == "windows" or os.access(c, os.X_OK)):
                path = c
                break
        except Exception:
            pass
    if not path:
        return {"found": False, "path": "", "version": "", "encoders": []}
    version, encoders = _ffmpeg_info(path)
    res = {"found": True, "path": path, "version": version, "encoders": encoders}
    _FFMPEG_CACHE = res
    return res


def _download_binary(url, path, timeout=TIMEOUT_DOWNLOAD):
    """下载静态 FFmpeg：依次尝试「直连 → 环境变量代理 → 常见本地 VPN 端口」。
    某些本机环境的内置代理对 GitHub release 返回 502，而用户的本地 VPN
    端口可用；多通道重试可以让自动安装在两种网络环境下都尽量成功。"""
    ok, why = is_allowed_target(url)
    if not ok:
        raise ValueError(why)
    channels = [None]
    # 常见本地 VPN 端口优先于环境变量代理：不少开发环境注入的内置代理
    # 对 GitHub release 返回 502，而用户本机的 7890/7891 是可用的。
    for port in (7890, 7891, 1087):
        v = "http://127.0.0.1:%d" % port
        if v not in channels:
            channels.append(v)
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = os.environ.get(var)
        if v and v not in channels:
            channels.append(v)
    errs = []
    for px in channels:
        try:
            handlers = [_SafeRedirectHandler(),
                        urllib.request.ProxyHandler({} if px is None else {"http": px, "https": px})]
            if _SSL_UNVERIFIED:
                handlers.append(urllib.request.HTTPSHandler(context=_unverified_ctx()))
            op = urllib.request.build_opener(*handlers)
            req = urllib.request.Request(url, headers={"User-Agent": UA_DESKTOP, "Accept": "*/*"})
            with op.open(req, timeout=timeout) as r, open(path, "wb") as f:
                while True:
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
            if os.path.getsize(path) < 100 * 1024:
                raise RuntimeError("下载内容异常小，可能不是可执行文件")
            return px or "直连"
        except Exception as e:
            errs.append("%s:%s" % (px or "直连", _short(e)))
            try: os.remove(path)
            except OSError: pass
    raise RuntimeError("所有下载通道均失败 → " + " | ".join(errs[-3:]))


def _download_to(url, path, timeout=TIMEOUT_DOWNLOAD):
    """兼容旧调用，内部走多通道下载。"""
    return _download_binary(url, path, timeout)


def api_ffmpeg_install():
    """仅在本接口被调用时才尝试联网下载，不在启动时强制安装。
       Mac 用 ffmpeg-static 的 darwin 原生二进制（.gz ~19MB），Windows 用
       gyan.dev 的 essentials zip；Mac 另有 evermeet 新 release API 作为备用。"""
    global _FFMPEG_CACHE
    info = detect_ffmpeg()
    if info["found"]:
        return {"ok": True, "path": info["path"], "version": info["version"],
                "hint": "本机已检测到 FFmpeg，无需安装。"}
    p = _plat()
    if p == "linux":
        return {"ok": False, "reason": "Linux 平台不提供自动下载，请用系统包管理器安装",
                "guide": FFMPEG_GUIDE,
                "hint": "请在终端执行 sudo apt install ffmpeg（或对应发行版命令）后重启本服务"}
    try:
        bin_dir = Path.home() / ".manflows" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        exe = "ffmpeg.exe" if p == "windows" else "ffmpeg"
        dest = bin_dir / exe
        urls = []
        if p == "windows":
            urls = ["https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"]
        else:
            tag = "b6.1.1"
            arch = "arm64" if _arch() == "arm64" else "x64"
            urls.append("https://github.com/eugeneware/ffmpeg-static/releases/download/%s/ffmpeg-darwin-%s.gz" % (tag, arch))
            try:
                with _open_url("https://evermeet.cx/ffmpeg/info/ffmpeg/release", timeout=8) as r:
                    meta = json.loads(r.read().decode("utf-8", "replace"))
                alt = ((meta.get("download") or {}).get("zip") or {}).get("url")
                if alt:
                    urls.append(alt)
            except Exception:
                pass
        last, done = "", False
        for url in urls:
            try:
                part = dest.with_name(dest.name + ".part")
                via = _download_binary(url, str(part), timeout=TIMEOUT_DOWNLOAD)
                low = url.lower()
                if low.endswith(".gz"):
                    with gzip.open(str(part), "rb") as gsrc, open(str(dest), "wb") as out:
                        shutil.copyfileobj(gsrc, out, CHUNK)
                    try: os.remove(str(part))
                    except OSError: pass
                elif low.endswith(".zip"):
                    zp = dest.with_suffix(".zip")
                    os.replace(str(part), str(zp))
                    with zipfile.ZipFile(str(zp)) as zf:
                        member = None
                        for n in zf.namelist():
                            if n.replace("\\", "/").rsplit("/", 1)[-1].lower() in ("ffmpeg", "ffmpeg.exe"):
                                member = n
                                break
                        if not member:
                            raise RuntimeError("zip 中未找到 ffmpeg 可执行文件")
                        with zf.open(member) as src, open(str(dest), "wb") as out:
                            shutil.copyfileobj(src, out, CHUNK)
                    try: os.remove(str(zp))
                    except OSError: pass
                else:
                    os.replace(str(part), str(dest))
                if p != "windows":
                    os.chmod(str(dest), 0o755)
                done = True
                print("[本机服务] FFmpeg 已通过 %s 下载：%s" % (via, url), file=sys.stderr)
                break
            except Exception as e:
                last = _short(e)
                for f in (dest.with_name(dest.name + ".part"), dest.with_suffix(".zip")):
                    try: os.remove(str(f))
                    except OSError: pass
        if not done:
            raise RuntimeError("多源下载均失败（%s）" % last[:180])
        _FFMPEG_CACHE = None
        info = detect_ffmpeg()
        if not info["found"] or not info["path"]:
            raise RuntimeError("下载完成但 FFmpeg 仍不可用（可能被安全软件拦截、架构不匹配或文件损坏）")
        return {"ok": True, "path": info["path"], "version": info["version"],
                "hint": "FFmpeg 已安装到 %s，现在可以导出成片了。" % info["path"]}
    except Exception as e:
        return {"ok": False, "reason": "自动安装失败：%s" % _short(e),
                "guide": FFMPEG_GUIDE, "hint": "请手动安装 ffmpeg 后重启本服务"}


# ----------------------------------------------------------------------------
# /api/ping  /api/guide
# ----------------------------------------------------------------------------
def api_ping():
    info = detect_ffmpeg()
    if info["found"]:
        hint = "已检测到 FFmpeg（%s），可直接导出成片。" % (info["version"] or info["path"])
    else:
        hint = "未检测到 FFmpeg：点『导出成片』时会自动尝试安装，也可手动安装后重启本服务。"
    return {"ok": True, "port": PORT, "platform": _plat(), "arch": _arch(),
            "python": _python_ver(), "version": VERSION,
            "ffmpeg": info, "guide": FFMPEG_GUIDE, "hint": hint,
        "ffmpegInstall": FFMPEG_INSTALL_GUIDE, "render": True, "remux": True,
            "asrLocal": _asr_probe_local(), "asrGuide": ASR_INSTALL_GUIDE}


def api_guide():
    return {
        "ok": True,
        "service": "漫流 AI 剪辑台 · 本机服务",
        "version": VERSION,
        "port": PORT,
        "base": "http://127.0.0.1:%d" % PORT,
        "start": {
            "mac": "双击『启动本机服务.command』；若提示无法打开，右键选『打开』，或先执行 chmod +x 启动本机服务.command。",
            "windows": "双击『启动本机服务.bat』；若被安全软件拦截，选『仍要运行』。",
            "linux": "在终端执行：python3 manflows-local-service.py",
        },
        "keep": "启动后会出现一个终端窗口，请保持它开着；关闭窗口或按 Ctrl+C 即停止服务。浏览器里点『导出成片』会自动探测本服务。",
        "ffmpeg": {
            "mac": ["https://brew.sh/（装 Homebrew 后 brew install ffmpeg）",
                    "https://evermeet.cx/ffmpeg/（静态版）"],
            "windows": "https://www.gyan.dev/ffmpeg/builds/",
            "linux": "sudo apt install ffmpeg（或 yum/dnf/pacman 对应命令）",
            "auto": "也可直接点『导出成片』，服务会按需尝试下载静态 FFmpeg 到 ~/.manflows/bin/；失败请按上方链接手动安装后重启本服务。",
        },
        "resolve": {
            "direct": "最稳妥：粘贴以 .mp4/.webm/.mov/.mp3/.m4a/.wav/.jpg/.png 等结尾的媒体直链。",
            "douyin": "粘贴 v.douyin.com 短链、www.iesdouyin.com/share/video/... 或 www.douyin.com/video/... 分享链接，服务尝试从页面解析视频直链；抖音改版频繁，可能失效。",
            "bilibili": "粘贴含 BV 号的视频页链接或 b23.tv 短链，服务通过 B站公开接口取 cid 与播放直链，并带 Referer 通过防盗链。",
            "howto": "如何获取直链：浏览器打开视频 → F12 开发者工具 → 网络(Network) → 筛选 media → 复制该请求 URL 粘贴到输入框。",
        },
        "render": {
            "what": "POST /api/render 提交分段表，后台线程用本机 FFmpeg 逐段解码 / 重排帧 / 重编码；"
                    "GET /api/render/status?jobId=... 查进度与结果。",
            "why": "倒放(reverse+areverse)与变速(setpts+atempo 保音调)必须真正写进文件，"
                   "不能用 video.playbackRate 冒充成品效果。",
            "chunk": "每段最长 %g 秒，reverse 只缓存单段帧，长视频峰值内存恒定。" % RENDER_CHUNK_SEC,
            "fade": "导出时在整条成片的首尾各加 30ms afade 淡入淡出，避免开头/结尾爆音；预览不受影响。（渲染按 2 秒内部小段进行，逐段加淡入淡出会每 2 秒产生音量凹陷，故只在成片首尾加。）",
        },
        "burn": {
            "what": "POST /api/burn-subtitles 把字幕用 FFmpeg libass/subtitles 滤镜真正烧进画面（硬字幕）。",
            "why": "浏览器只能录屏合成，无法把文字写进画面像素；烧录在导出阶段由本机 FFmpeg 完成，任何播放器都能看到。字段 ass 含每条字幕独立 Style，套预设只影响选中的那一条；缺省时回退到 SRT + 统一 subStyle。",
            "input": "dataBase64=已合成视频，ass=ASS 字幕（优先），srt=SRT 文本（兜底），subStyle=统一样式（兜底），filename=导出文件名；返回 dataBase64。",
        },
        "mkv": {
            "what": "POST /api/export 带 action=remux：把 .mkv / Matroska 用 FFmpeg 转封装成浏览器可播放的 MP4（优先 -c copy 无损流拷贝，不兼容时自动改 H.264 重编码）。",
            "why": "Chrome / Edge 已原生支持 MKV，无需转换；Safari 等不原生支持 Matroska 的浏览器才走这条兜底，只为预览生成一份副本，原始 MKV 仍用于真渲染 / 导出 / 字幕 / 静音检测。",
            "input": "本地文件：dataBase64=<MKV 原始字节> + filename=<xxx.mkv>；在线直链：sourceUrl=<公网 http/https 直链>（由本机下载，仍做 SSRF 校验）；返回 dataBase64=<MP4>。",
            "limit": "浏览器单次请求受 300MB 请求体上限约束，超大 MKV 建议直接用 Chrome / Edge 导入。",
        },
        "ai": {
            "what": "POST /api/ai/chat 是真正 AI 剪辑的模型代理：浏览器把「算力总控」里已配置的 endpoint/model/key 随请求交给本机，由本机转发给 Claude / GPT 等模型，绕开浏览器 CORS 且 Key 不暴露在网页。",
            "why": "AI 剪辑需要模型通过 tools 工具调用真实修改时间轴。浏览器直连会被 CORS 拦截且 Key 暴露在页面里；本机代理同时兼容 OpenAI 兼容接口与 Anthropic /v1/messages。",
            "input": "endpoint/model/key/messages 必填，tools 选填（用 OpenAI 格式，Anthropic 自动转换）；jobId 选填（用于停止）。返回统一 {ok, content, tool_calls:[{id,type,function:{name,arguments}}], stop_reason, usage}。",
            "flow": "网页发一轮 → 模型返回 tool_calls → 网页执行工具并回注结果 → 再发一轮，直到模型给出最终答复。所有编辑只生成提案，用户确认后才落时间轴，可 Ctrl+Z 撤销。",
            "stop": "POST /api/ai/cancel 带 {jobId} 可精确中断一个正在输出的模型请求；{jobId:'all'} 或 {} 取消全部。做法是关闭本机转发连接，让上游模型因断连而立即停止生成；被取消的请求返回 {ok:false, cancelled:true}。网页点「⛔ 停止任务」时自动调用。",
        },
        "transcribe": {
            "what": "AI字幕 / 智能剪口播 的语音识别：网页把素材交给本服务，本服务用 FFmpeg 抽成 16kHz 单声道 WAV、按 60 秒切片，再逐段转发给转写接口并合并时间码。",
            "why": "浏览器直连第三方 API 会被 CORS 拦截（Failed to fetch），且整段 mp4 太大无法塞给模型；由本机服务转发与切片后这两个问题都不存在。",
            "engines": ["① 本机 faster-whisper（默认 127.0.0.1:9000，纯本地免费）",
                        "② 创作台/画布里填的第三方 OpenAI 兼容 /v1/audio/transcriptions（需 whisper-1 / gpt-4o-transcribe 通道）",
                        "③ 两者都没有时给出安装指引，绝不生成假字幕"],
            "install": ASR_INSTALL_GUIDE,
            "note": "Claude / 普通 GPT 对话模型不是语音转写模型，走的是 /v1/chat/completions；它们能跑 AI剪辑，但不能直接用来做 AI字幕。",
        },
        "privacy": "本服务只监听 127.0.0.1（本机回环地址），不对局域网/公网开放，不会上传任何媒体内容或个人信息；解析/播放时代理会访问对应的公网视频服务器，导出转码全程由本机 FFmpeg 在本机完成，AI字幕的音频也会在你选择第三方转写接口时才发往该接口，临时文件用完自动清理。",
        "errors": {
            "端口被占用": "8788 已被其它程序（很可能是另一个本服务实例）占用，先关闭旧窗口再启动。",
            "探测不到服务": "确认终端窗口还开着、浏览器是 https://www.manflows.com 的剪辑台页面、且未被安全软件拦截本机回环请求。",
            "提示安装 FFmpeg": "按 ffmpeg 里的链接安装后重启本服务，或让服务自动安装。",
            "上游 403/防盗链": "直链已过期或需要 Referer/Cookie，重新解析获取新直链。",
            "解析失败": "抖音/B站接口改版或风控，改用 .mp4 直链最稳。",
            "转码失败": "降低分辨率/码率，或换 H.264 + MP4；确认录制的中间文件可正常播放。",
        },
        "hint": "保持此窗口开着；浏览器里点『导出成片』会自动探测本服务。",
    }


# ----------------------------------------------------------------------------
# /api/resolve
# ----------------------------------------------------------------------------
def _proxy_url(u):
    return "http://127.0.0.1:%d/api/media?u=%s" % (PORT, quote(u, safe=""))


def _filename_title(url):
    p = urlparse(url)
    name = unquote((p.path or "").rstrip("/").split("/")[-1])
    return name[:80] if name else (p.hostname or "媒体")


def _looks_like_direct(url):
    """返回 (是否直链, kind)。路径扩展名或明显媒体查询参数命中即视为直链。"""
    p = urlparse(url)
    path = unquote(p.path or "")
    query = unquote(p.query or "")
    m = EXT_RE.search(path) or EXT_RE.search(query)
    if m:
        return True, MEDIA_EXT_KIND.get(m.group(1).lower(), "video")
    if re.search(r"(mime|format|type|suffix|fname|filename|file)=[^&]*"
                 r"(video|audio|mp4|mp3|m3u8|webm|mov)", query, re.I):
        return True, "video"
    return False, "text"


def _direct_result(url, kind):
    return {"ok": True, "kind": kind, "title": _filename_title(url),
            "via": "direct", "directUrl": url, "playUrl": _proxy_url(url),
            "note": "识别为媒体直链；播放仍经由本机 /api/media 代理，以统一处理跨域与防盗链。"}


def _find_first_str(node, keys):
    keys = set(k.lower() for k in keys)
    if isinstance(node, dict):
        for k, v in node.items():
            if str(k).lower() in keys and isinstance(v, str) and v.strip():
                return v.strip()
        for v in node.values():
            r = _find_first_str(v, keys)
            if r:
                return r
    elif isinstance(node, list):
        for it in node:
            r = _find_first_str(it, keys)
            if r:
                return r
    return ""


_MEDIA_KEYS = {"play_addr", "download_addr", "playapi", "play_addr_h264",
               "play_addr_265", "url_list", "backup_url", "play_url",
               "video_url", "main_url", "download_url"}


def _walk_urls(node, found, prefer=False):
    if isinstance(node, dict):
        for k, v in node.items():
            _walk_urls(v, found, prefer or str(k).lower() in _MEDIA_KEYS)
    elif isinstance(node, list):
        for it in node:
            _walk_urls(it, found, prefer)
    elif isinstance(node, str):
        s = node.strip()
        if s.startswith("http://") or s.startswith("https://"):
            found.append((s, prefer))


def _pick_video_url(found):
    ordered = [u for u, p in found if p] + [u for u, p in found if not p]
    hint = ("aweme/v1/play", "/play/", "playwm", "video", ".mp4", "m3u8",
            "snssdk", "douyinvod", "bytecdn", "ixigua", "videocdn")
    videoish = [u for u in ordered if any(h in u for h in hint)]
    pool = videoish or ordered
    clean = [u for u in pool if "playwm" not in u]
    if clean:
        return clean[0]
    wm = [u for u in pool if "playwm" in u]
    if wm:
        return wm[0].replace("playwm", "play")
    return pool[0] if pool else None


def _extract_douyin_json(html):
    objs = []
    idx = html.find("_ROUTER_DATA")
    if idx >= 0:
        eq = html.find("=", idx)
        brace = html.find("{", eq)
        if brace >= 0:
            try:
                obj, _ = json.JSONDecoder().raw_decode(html[brace:])
                objs.append(obj)
            except Exception:
                pass
    m = re.search(r'id=["\']RENDER_DATA["\'][^>]*>(.*?)</script>', html, re.I | re.S)
    if m:
        raw = unquote(m.group(1).strip())
        try:
            objs.append(json.JSONDecoder().raw_decode(raw.lstrip())[0])
        except Exception:
            try:
                objs.append(json.loads(raw))
            except Exception:
                pass
    return objs


def _resolve_douyin(url):
    html, last_err = "", ""
    # 桌面 UA 优先；失败或页面无有效数据时换手机 UA 再试一次（缩短超时，
    # 避免前端 12s 解析超时前一直等待）。
    attempts = ((UA_DESKTOP, TIMEOUT_FETCH), (UA_MOBILE, 5))
    for ua, to in attempts:
        try:
            with _open_url(url, headers={"User-Agent": ua,
                                         "Accept-Language": "zh-CN,zh;q=0.9"},
                           timeout=to) as r:
                html = r.read(3 * 1024 * 1024).decode("utf-8", "replace")
            if html and any(k in html for k in
                            ("_ROUTER_DATA", "RENDER_DATA", "play_addr", "playwm",
                             "aweme/v1/play")):
                break
        except urllib.error.HTTPError as e:
            last_err = "抖音页面返回 HTTP %s（可能触发反爬或需要登录）" % e.code
            try:
                e.close()
            except Exception:
                pass
        except Exception as e:
            last_err = _short(e)
    objs = _extract_douyin_json(html)
    found = []
    for obj in objs:
        _walk_urls(obj, found)
    candidate = _pick_video_url(found)
    title = "抖音视频"
    for obj in objs:
        t = _find_first_str(obj, ("desc", "title", "share_title", "nickname"))
        if t:
            title = t[:80]
            break
    if title == "抖音视频":
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        if m:
            title = (re.sub(r"\s+", " ", m.group(1)).strip()[:80] or title)
    if not candidate:
        return _fail("未能从抖音页面解析出视频直链" + ("（%s）" % last_err if last_err else ""),
                     "抖音页面结构或接口经常改版，本服务的解析规则可能失效。请在浏览器打开该视频，"
                     "按 F12 → 网络(Network) → 筛选 media，复制以 .mp4 结尾的直链粘贴；或改用抖音网页版分享链接。")
    direct = candidate.replace("playwm", "play")
    note = "已解析出抖音视频直链"
    if direct != candidate:
        note += "（已尝试去水印 playwm→play）"
    note += "；播放经由本机代理并带抖音 Referer。"
    return {"ok": True, "kind": "video", "title": title, "via": "douyin",
            "directUrl": direct, "playUrl": _proxy_url(direct), "note": note}


def _resolve_bilibili(url):
    bv = ""
    m = re.search(r"(BV[0-9A-Za-z]{8,12})", url)
    if m:
        bv = m.group(1)
    host = (urlparse(url).hostname or "").lower()
    if not bv or "b23.tv" in host:
        try:
            with _open_url(url, headers={"User-Agent": UA_DESKTOP,
                                         "Referer": "https://www.bilibili.com/"},
                           timeout=TIMEOUT_FETCH) as r:
                final = r.geturl()
                m2 = re.search(r"(BV[0-9A-Za-z]{8,12})", final)
                if m2:
                    bv = m2.group(1)
                elif not bv:
                    head = r.read(512 * 1024).decode("utf-8", "replace")
                    m2 = re.search(r"(BV[0-9A-Za-z]{8,12})", head)
                    if m2:
                        bv = m2.group(1)
        except Exception as e:
            return _fail("无法跟随 B站短链获取 BV 号：%s" % _short(e),
                         "请直接粘贴完整视频页链接（含 BV 号），例如 https://www.bilibili.com/video/BVxxxxxxxxxx")
    if not bv:
        return _fail("未能从链接中提取到 B站 BV 号",
                     "请使用形如 https://www.bilibili.com/video/BV1xx411c7mD 的视频页链接或 b23.tv 短链。")
    hdr = {"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/"}
    try:
        with _open_url("https://api.bilibili.com/x/web-interface/view?bvid=" + quote(bv, safe=""),
                       headers=hdr, timeout=TIMEOUT_FETCH) as r:
            view = json.loads(r.read(1024 * 1024).decode("utf-8", "replace"))
    except Exception as e:
        return _fail("请求 B站视频信息失败：%s" % _short(e),
                     "可能是网络不通或 B站接口临时不可用，请稍后重试。")
    if view.get("code") != 0 or not isinstance(view.get("data"), dict):
        return _fail("B站接口返回异常：code=%s %s" % (view.get("code"), view.get("message", "")),
                     "该视频可能不存在、需要登录或受地区限制；也可改用 .mp4 直链。")
    cid = view["data"].get("cid")
    title = view["data"].get("title") or "B站视频"
    if not cid:
        return _fail("B站视频信息里缺少 cid",
                     "该视频可能是合集/分 P 或接口改版，请换用 .mp4 直链。")
    api = ("https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&qn=64&fnval=0"
           % (quote(bv, safe=""), quote(str(cid), safe="")))
    try:
        with _open_url(api, headers=hdr, timeout=TIMEOUT_FETCH) as r:
            pu = json.loads(r.read(1024 * 1024).decode("utf-8", "replace"))
    except Exception as e:
        return _fail("请求 B站播放地址失败：%s" % _short(e),
                     "可能是接口风控或网络问题，请稍后重试。")
    durl = (pu.get("data") or {}).get("durl") or []
    play = ""
    if isinstance(durl, list) and durl and isinstance(durl[0], dict):
        play = durl[0].get("url") or ""
        if not play:
            backup = durl[0].get("backup_url") or []
            if backup and isinstance(backup[0], str):
                play = backup[0]
    if not play:
        return _fail("B站未返回可直连的播放地址（可能仅提供 DASH 流或需要登录/大会员）",
                     "请降低清晰度重试，或在浏览器开发者工具里复制 .mp4 直链；也可粘贴已获取的视频直链。")
    ok, why = is_allowed_target(play)
    if not ok:
        return _fail("B站返回的播放地址不被允许：%s" % why, "请改用其它来源的媒体直链。")
    return {"ok": True, "kind": "video", "title": str(title)[:80], "via": "bilibili",
            "directUrl": play, "playUrl": _proxy_url(play),
            "note": "已解析 B站视频直链；本机代理播放会带 Referer: https://www.bilibili.com/ 以通过防盗链。"}


def api_resolve(url):
    url = (url or "").strip()
    if not url:
        return _fail("缺少 url 参数", "请传入要解析的链接，例如 {\"url\":\"https://.../a.mp4\"}")
    ok, why = is_allowed_target(url)
    if not ok:
        return _fail("链接不被允许：%s" % why,
                     "仅支持公网 http/https 链接；禁止本机/内网/回环地址。")
    direct, kind = _looks_like_direct(url)
    if direct:
        return _direct_result(url, kind)
    host = (urlparse(url).hostname or "").lower()
    if any(k in host for k in ("douyin", "iesdouyin", "snssdk", "amemv", "ixigua")):
        return _resolve_douyin(url)
    if any(k in host for k in ("bilibili", "b23.tv", "bilivideo")):
        return _resolve_bilibili(url)
    return _fail("这是网页不是媒体文件，无法直接解析为可播放的媒体直链", HINT_WEBPAGE)


# ----------------------------------------------------------------------------
# /api/media 的辅助
# ----------------------------------------------------------------------------
def _guess_content_type(url, upstream=""):
    p = urlparse(url)
    seg = p.path.rsplit("/", 1)[-1]
    ext = seg.rsplit(".", 1)[-1].lower() if "." in seg else ""
    if ext in CT_BY_EXT:
        return CT_BY_EXT[ext]
    if upstream:
        return upstream.split(";")[0].strip() or "application/octet-stream"
    return "application/octet-stream"


def _referer_for(url):
    host = (urlparse(url).hostname or "").lower()
    if any(k in host for k in ("douyin", "iesdouyin", "snssdk", "aweme", "amemv",
                               "douyinvod", "bytecdn", "ixigua", "toutiao")):
        return "https://www.douyin.com/"
    if any(k in host for k in ("bilibili", "bilivideo", "biliapi", "hdslb",
                               "upos", "akamaized", "bili")):
        return "https://www.bilibili.com/"
    p = urlparse(url)
    return "%s://%s/" % (p.scheme, p.netloc)


# ----------------------------------------------------------------------------
# /api/export 的辅助
# ----------------------------------------------------------------------------
def _safe_stem(filename):
    base = os.path.basename(str(filename or "")).strip()
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]", "_", stem)
    return (stem or "export")[:60]


def _input_ext(filename):
    base = os.path.basename(str(filename or ""))
    if "." in base:
        ext = "." + base.rsplit(".", 1)[-1].lower()
        if re.fullmatch(r"\.[a-z0-9]{1,5}", ext):
            return ext
    return ".webm"


def _even(v, default=None):
    try:
        n = int(v)
    except Exception:
        return default
    if n < 2 or n > 7680:
        return default
    return n if n % 2 == 0 else n + 1


def _fps(v, default=30):
    try:
        n = float(v)
    except Exception:
        return "%g" % default
    if n <= 0 or n > 240:
        return "%g" % default
    return "%g" % n


def _bitrate(v):
    s = str(v or "").strip()
    return s if re.fullmatch(r"[0-9]{1,6}[kKmMgG]?", s) else "8M"


def _pick_encoder(candidates, avail, fallback):
    if avail:
        for c in candidates:
            if c in avail:
                return c, ""
    return fallback, ""


# ---- 视频硬解（解码侧 GPU 加速）----
# 只对"解码+重编码"的重路径启用：导出转码 / GIF / 逐片段真渲染。
# 纯音频抽取、探测、silencedetect 只解音频或读元数据，硬解无收益且可能出错，一律不加。
# 硬解后的帧会由 FFmpeg 自动交回系统内存供 CPU 滤镜（scale/lut3d/reverse）使用——
# 已在本机 videotoolbox 上逐一验证 scale/setpts/reverse/lut3d 四种滤镜均正常。
# 失败兜底：_run_with_hwdec() 先带 -hwaccel 试跑，失败自动去掉硬解重试一次，
# 保证任何显卡/驱动组合下都不会因为硬解导致导出失败。
# 环境变量 MF_HWDEC=off 可全局关闭（逃生开关）。
def _hwdec_args():
    """返回该平台放在 -i 之前的视频硬解参数列表；不支持/被关闭时返回 []。"""
    try:
        if os.environ.get("MF_HWDEC", "").strip().lower() in ("off", "0", "false", "no"):
            return []
    except Exception:
        pass
    p = _plat()
    if p == "mac":
        return ["-hwaccel", "videotoolbox"]
    if p == "windows":
        return ["-hwaccel", "d3d11va"]
    return []   # Linux 上显卡环境各异，默认不硬解


def _insert_hwdec(cmd, hwdec):
    """把 -hwaccel 参数插到第一个 -i 之前（FFmpeg 要求硬解参数在输入前）。"""
    if not hwdec:
        return cmd
    out = list(cmd)
    try:
        idx = out.index("-i")
    except ValueError:
        return cmd
    return out[:idx] + list(hwdec) + out[idx:]


def _run_with_hwdec(cmd_with_hw, cmd_plain, timeout, **kw):
    """先跑带硬解的命令；失败则用无硬解命令重试一次。返回 (proc, used_hwdec)。"""
    if cmd_with_hw == cmd_plain:
        return subprocess.run(cmd_plain, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, **kw), False
    try:
        p = subprocess.run(cmd_with_hw, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout, **kw)
        if p.returncode == 0:
            return p, True
    except Exception:
        pass
    # 硬解不可用/失败：无硬解重试，功能绝不退化
    return subprocess.run(cmd_plain, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout, **kw), False


def _sibling_bin(ff, name):
    try:
        cand = os.path.join(os.path.dirname(ff),
                            name + (".exe" if _plat() == "windows" else ""))
        return cand if os.path.isfile(cand) else None
    except Exception:
        return None


def _probe_has_audio(ff, in_path):
    """返回 True/False；无法探测（没有 ffprobe）返回 None。"""
    ffprobe = _sibling_bin(ff, "ffprobe") or shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        p = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", in_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        return bool((p.stdout or b"").strip())
    except Exception:
        return None


def _ok_file(path, filename, cmd_display, notes):
    with open(path, "rb") as f:
        out = f.read()
    res = {"ok": True, "filename": filename,
           "dataBase64": base64.b64encode(out).decode("ascii"),
           "bytes": len(out), "cmd": cmd_display}
    if notes:
        res["note"] = "；".join(notes)
    return res


def _run_video(ff, td, in_path, data, stem, avail):
    p = _plat()
    container = str(data.get("container") or "mp4").lower()
    if container not in ("mp4", "mov", "webm"):
        container = "mp4"
    vcodec = str(data.get("vcodec") or "h264").lower()
    if vcodec not in ("h264", "hevc", "prores", "av1"):
        vcodec = "h264"
    notes = []
    if vcodec == "h264":
        if p == "mac":
            cands = ["h264_videotoolbox", "h264_nvenc", "libx264"]
        elif p == "windows":
            cands = ["h264_nvenc", "h264_videotoolbox", "libx264"]
        else:
            cands = ["h264_nvenc", "libx264"]
        venc, n = _pick_encoder(cands, avail, "libx264")
    elif vcodec == "hevc":
        cands = (["hevc_videotoolbox", "hevc_nvenc", "libx265"] if p == "mac"
                 else ["hevc_nvenc", "libx265"])
        venc, n = _pick_encoder(cands, avail, "libx265")
    elif vcodec == "prores":
        venc, n = "prores_ks", ""
        container = "mov"  # ProRes 容器强制 mov
    else:  # av1
        picked = next((c for c in ("libsvtav1", "libaom-av1")
                       if (not avail or c in avail)), None)
        if picked:
            venc, n = picked, ""
        else:
            venc, n = "libx264", "本机 FFmpeg 不含 libsvtav1/libaom-av1，AV1 已回退到 H.264（libx264）"
    if n:
        notes.append(n)

    ext = container
    out_path = os.path.join(td, "output." + ext)
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", in_path]
    if vcodec == "prores":
        cmd += ["-c:v", "prores_ks", "-profile:v", "3"]  # HQ 10-bit，与烧录路径一致
    else:
        cmd += ["-c:v", venc]
    w = _even(data.get("width"), None)
    h = _even(data.get("height"), None)
    if w and h:
        cmd += ["-vf", "scale=%d:%d:flags=lanczos" % (w, h)]
    if data.get("fps") is not None:
        cmd += ["-r", _fps(data.get("fps"))]
    # 画质档位：软件编码器用 CRF 控制视觉质量（与烧录路径同一套语义），
    # 硬件编码器靠码率，因此仍给出 -b:v；prores 用 profile 控制质量。
    quality = str(data.get("quality") or "high").lower()
    hw_enc = "videotoolbox" in venc or "nvenc" in venc
    # lossless=CRF0 真无损编码；high=CRF14（码流较原先 17 提高约一倍）
    crf_map = {"lossless": "0", "high": "14", "medium": "21", "low": "25"}
    crf = crf_map.get(quality, "14")
    if vcodec == "prores":
        notes.append("画质：Apple ProRes HQ（profile 3）")
    elif hw_enc:
        cmd += ["-b:v", _bitrate(data.get("bitrate") or "16M")]
        notes.append("画质：%s（硬件编码按码率 %s）" % (quality, _bitrate(data.get("bitrate") or "16M")))
    else:
        cmd += ["-preset", "medium", "-crf", crf]
        br = str(data.get("bitrate") or "").strip()
        # 真无损（CRF 0）不能被 maxrate 限死，否则不再是无损；其余档位仍尊重用户所选码率上限
        if quality != "lossless" and br and br not in ("recommend", "high", "low"):
            cmd += ["-maxrate", _bitrate(br), "-bufsize", _bitrate(br)]
        notes.append("画质：%s（CRF %s）" % (
            {"lossless":"无损", "high":"高画质", "medium":"标准", "low":"较小体积"}.get(quality, "高画质"), crf))

    acodec = str(data.get("acodec") or "").lower()
    ac_map = {"aac": "aac", "mp3": "libmp3lame", "wav": "pcm_s16le"}
    has_audio = _probe_has_audio(ff, in_path)
    if has_audio is False:
        cmd += ["-an"]
    else:
        aenc = ac_map.get(acodec) or {"mov": "aac", "mp4": "aac",
                                      "webm": "libopus"}.get(container, "aac")
        if avail and aenc not in avail and aenc != "aac":
            aenc = "aac"
            notes.append("所选音频编码器不可用，已回退到 aac")
        cmd += ["-c:a", aenc]
        # 所有视频输出统一高保真音质：lossy 编码给足码率，PCM 保持原样
        if aenc == "aac":
            cmd += ["-b:a", "320k"]
        elif aenc == "libmp3lame":
            cmd += ["-b:a", "320k"]
        elif aenc == "libopus":
            cmd += ["-b:a", "256k"]
        notes.append("音质：高保真（%s）" % aenc)
    if container == "mov":
        cmd += ["-f", "mov"]
    elif container == "mp4":
        # 网络播放优化：尊重用户选择，不再无条件写入 +faststart
        if str(data.get("faststart", True)).lower() not in ("false", "0", "no"):
            cmd += ["-movflags", "+faststart"]
    cmd += [out_path]

    # 视频硬解：在 -i 前插入 -hwaccel，失败自动回退软解（见 _run_with_hwdec）
    hwdec = _hwdec_args()
    cmd_hw = _insert_hwdec(cmd, hwdec)
    proc, used_hw = _run_with_hwdec(cmd_hw, cmd, TIMEOUT_TRANSCODE)
    if used_hw:
        notes.append("解码：GPU 硬件加速（%s）" % hwdec[1])
    if proc.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        err = _scrub((proc.stderr or b"").decode("utf-8", "replace"), ff, td)[-600:]
        return _fail("FFmpeg 转码失败：%s" % (err or "未生成输出文件"),
                     "可尝试换用 H.264 + MP4，或降低分辨率/码率；并确认中间文件本身可播放。")
    return _ok_file(out_path, stem + "." + ext, _scrub_cmd(cmd_hw if used_hw else cmd, ff, td), notes)


def _run_audio(ff, td, in_path, data, stem):
    # (编码器, 扩展名, 码率参数)；FLAC/ALAC/WAV 为无损，MP3/AAC 给足码率避免发闷
    conf = {"mp3":  ("libmp3lame", ".mp3", ["-b:a", "320k"]),
            "wav":  ("pcm_s16le",  ".wav", []),
            "m4a":  ("aac",        ".m4a", ["-b:a", "320k"]),
            "flac": ("flac",       ".flac", []),
            "alac": ("alac",       ".m4a", [])}
    acodec = str(data.get("acodec") or "mp3").lower()
    if acodec not in conf:
        acodec = "mp3"
    aenc, ext, rate = conf[acodec]
    out_path = os.path.join(td, "output" + ext)
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", in_path,
           "-vn", "-c:a", aenc] + rate + [out_path]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=TIMEOUT_TRANSCODE)
    if proc.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        err = _scrub((proc.stderr or b"").decode("utf-8", "replace"), ff, td)[-600:]
        return _fail("FFmpeg 抽取音频失败：%s" % (err or "未生成输出文件"),
                     "请确认中间文件含有音轨；或改用其它音频格式。")
    return _ok_file(out_path, stem + ext, _scrub_cmd(cmd, ff, td), [])


def _run_gif(ff, td, in_path, data, stem):
    w = _even(data.get("width"), 480)
    fps = _fps(data.get("fps"), 12)
    out_path = os.path.join(td, "output.gif")
    fc = ("[0:v] fps=%s,scale=%d:-2:flags=lanczos,split [a][b];"
          "[a] palettegen=stats_mode=diff [p];"
          "[b][p] paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle") % (fps, w)
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", in_path,
           "-filter_complex", fc, "-loop", "0", out_path]
    cmd_hw = _insert_hwdec(cmd, _hwdec_args())
    proc, _used = _run_with_hwdec(cmd_hw, cmd, TIMEOUT_TRANSCODE)
    if proc.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        err = _scrub((proc.stderr or b"").decode("utf-8", "replace"), ff, td)[-600:]
        return _fail("FFmpeg 生成 GIF 失败：%s" % (err or "未生成输出文件"),
                     "请确认中间文件含视频画面；或降低宽度/帧率后重试。")
    return _ok_file(out_path, stem + ".gif", _scrub_cmd(cmd_hw if _used else cmd, ff, td), [])



# ----------------------------------------------------------------------------
# /api/transcribe —— 音视频转字幕（含 VAD 静音区间，供「智能剪口播」使用）
# ----------------------------------------------------------------------------
_ASR_PROBE_CACHE = {"ts": 0, "ok": False}


def _asr_probe_local():
    """探测本机 faster-whisper / OpenAI 兼容转写服务（默认 9000），结果缓存 60 秒。"""
    import time
    now = time.time()
    if now - _ASR_PROBE_CACHE["ts"] < 60:
        return _ASR_PROBE_CACHE["ok"]
    ok = False
    for path in ("/v1/models", "/docs", "/"):
        try:
            req = urllib.request.Request(ASR_LOCAL_BASE + path,
                                         headers={"User-Agent": "manflows-local/1.0"})
            with urllib.request.urlopen(req, timeout=TIMEOUT_ASR_PROBE) as r:
                if getattr(r, "status", 200) < 500:
                    ok = True
                    break
        except Exception:
            continue
    _ASR_PROBE_CACHE["ts"] = now
    _ASR_PROBE_CACHE["ok"] = ok
    return ok


def _asr_endpoint_ok(ep):
    """转写接口白名单：仅允许本机 9000 与公网地址，避免把本机服务当 SSRF 跳板。"""
    try:
        u = urlparse(str(ep or ""))
        host = (u.hostname or "").lower()
        if u.scheme not in ("http", "https") or not host:
            return False
        if host in ("127.0.0.1", "localhost", "::1"):
            return (u.port or 80) == 9000
        ok, _why = is_allowed_target(str(ep))
        return ok
    except Exception:
        return False


def _extract_mono_wav(ff, in_path, td, clip_start, clip_duration):
    """从任意音视频里抽出 16kHz / 单声道 / s16le WAV，可只取片段对应的区间。"""
    out = os.path.join(td, "mono.wav")
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error"]
    cs = max(0.0, float(clip_start or 0))
    cd = max(0.0, float(clip_duration or 0))
    if cs > 0.02:
        cmd += ["-ss", "%.3f" % cs]
    cmd += ["-i", in_path]
    if cd > 0.05:
        cmd += ["-t", "%.3f" % cd]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", out]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=TIMEOUT_TRANSCODE)
    if proc.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) < 44:
        err = _scrub((proc.stderr or b"").decode("utf-8", "replace"), ff, td)[-400:]
        raise RuntimeError("FFmpeg 抽取音轨失败：%s" % (err or "素材可能没有声音轨"))
    return out


def _detect_silences(ff, wav_path):
    """FFmpeg silencedetect 找出气口 / 长停顿，返回相对该音频开头的秒数区间。"""
    cmd = [ff, "-hide_banner", "-i", wav_path,
           "-af", "silencedetect=noise=-35dB:d=0.45", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=TIMEOUT_TRANSCODE)
        txt = (proc.stderr or b"").decode("utf-8", "replace")
    except Exception:
        return []
    starts = [float(x) for x in re.findall(r"silence_start:\s*([\d.]+)", txt)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", txt)]
    out = []
    for i, st in enumerate(starts):
        en = ends[i] if i < len(ends) else (st + 0.5)
        if en > st:
            out.append({"start": round(st, 3), "end": round(en, 3),
                        "duration": round(en - st, 3)})
    return out[:600]



def _media_to_file(data, td):
    """把前端提交的素材（原始字节 / dataBase64 / 公网直链）落到临时文件，供探测/静音/转写共用。"""
    raw_bytes = data.get("__raw_media__")
    if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
        ext = ".mp4"
        fname = _safe_stem(str(data.get("filename") or "audio.mp4"))
        if "." in os.path.basename(fname):
            e2 = "." + os.path.basename(fname).rsplit(".", 1)[-1].lower()
            if re.fullmatch(r"\.[a-z0-9]{1,5}", e2):
                ext = e2
        path = os.path.join(td, "input" + ext)
        with open(path, "wb") as f:
            f.write(raw_bytes)
        return path, ext
    b64 = str(data.get("dataBase64") or "")
    if "," in b64 and b64.strip().lower().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    url = str(data.get("url") or "").strip()
    fname = _safe_stem(str(data.get("filename") or "audio.wav"))
    ext = ".mp4"
    m = re.search(r"\.([a-z0-9]{1,5})(?:\?|$)", url.lower())
    if m:
        ext = "." + m.group(1)
    if "." in os.path.basename(fname):
        e2 = "." + os.path.basename(fname).rsplit(".", 1)[-1].lower()
        if re.fullmatch(r"\.[a-z0-9]{1,5}", e2):
            ext = e2
    path = os.path.join(td, "input" + ext)
    if b64:
        raw = base64.b64decode(b64, validate=False)
        if not raw:
            raise RuntimeError("dataBase64 为空，没有可识别的音视频数据")
        with open(path, "wb") as f:
            f.write(raw)
    elif url:
        ok, why = is_allowed_target(url)
        if not ok:
            raise RuntimeError("素材地址不被允许：" + why)
        with _open_url(url, headers={"User-Agent": UA_DESKTOP,
                                     "Referer": _referer_for(url)},
                       timeout=TIMEOUT_MEDIA) as r, open(path, "wb") as f:
            shutil.copyfileobj(r, f, CHUNK)
        if os.path.getsize(path) < 16:
            raise RuntimeError("在线素材下载为空")
    else:
        raise RuntimeError("缺少素材：请提供 dataBase64 或 url")
    return path, ext


def _probe_media_text(ff, path):
    """静态 ffmpeg 包常不带 ffprobe；解析 ffmpeg -i 的 stderr 得到时长与流信息。"""
    p = subprocess.run([ff, "-hide_banner", "-i", path],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    txt = (p.stderr or b"").decode("utf-8", "replace")
    duration = 0.0
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", txt)
    if m:
        try:
            duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            duration = 0.0
    width = height = 0
    fps = 0.0
    m = re.search(r"Video:[^\n]*?(\d{2,5})x(\d{2,5})", txt)
    if m:
        width, height = int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+(?:\.\d+)?)\s+fps", txt)
    if m:
        fps = float(m.group(1))
    return {"duration": round(duration, 3), "durationMs": int(round(duration * 1000)),
            "hasVideo": "Video:" in txt, "hasAudio": "Audio:" in txt,
            "width": width, "height": height, "fps": fps}


def api_probe(body):
    """浏览器 media 元素读不到时长（大 MOV / moov 在尾部）时用本机 FFmpeg 兜底。"""
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception as e:
        return _fail("请求体不是合法 JSON：%s" % _short(e))
    if not isinstance(data, dict):
        return _fail("请求体必须是 JSON 对象")
    info = detect_ffmpeg()
    if not info["found"]:
        return {"ok": False, "reason": "本机未找到 FFmpeg，无法探测素材时长",
                "guide": FFMPEG_GUIDE, "hint": FFMPEG_GUIDE.get(_plat(), "")}
    with tempfile.TemporaryDirectory(prefix="manflows-probe-") as td:
        try:
            path, _ext = _media_to_file(data, td)
            meta = _probe_media_text(info["path"], path)
        except Exception as e:
            return _fail("探测素材失败：%s" % _short(e),
                         "请确认素材可播放；在线直链可能需要本机服务代理。")
    meta["ok"] = True
    meta["engine"] = "本机 FFmpeg %s" % (info.get("version") or "")
    meta["log"] = ["已用本机 FFmpeg 读取容器元数据",
                   "时长 %s 秒 · 视频 %s · 音频 %s" %
                   (meta["duration"], "有" if meta["hasVideo"] else "无",
                    "有" if meta["hasAudio"] else "无")]
    return meta


def _silence_params(data):
    """静音检测参数：默认 -35dB、停顿 >= 0.5s、切口留白 0.12s。"""
    def num(key, default, lo, hi):
        try:
            v = float(data.get(key, default))
        except Exception:
            v = default
        return max(lo, min(hi, v))
    return {"db": num("silenceDb", -35.0, -80.0, 0.0),
            "minSec": num("silenceMin", 0.5, 0.1, 10.0),
            "pad": num("keepPad", 0.12, 0.0, 2.0)}


def _silence_detect_once(ff, wav_path, db, minsec, pad):
    """按给定阈值跑一次 silencedetect，返回 (可删区间列表, 原始事件, ffmpeg stderr)。"""
    cmd = [ff, "-hide_banner", "-i", wav_path,
           "-af", "silencedetect=noise=%.1fdB:d=%.3f" % (db, minsec),
           "-f", "null", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=TIMEOUT_TRANSCODE)
    txt = (proc.stderr or b"").decode("utf-8", "replace")
    starts = [float(x) for x in re.findall(r"silence_start:\s*([\d.]+)", txt)]
    ends = []
    for x in re.findall(r"silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", txt):
        ends.append((float(x[0]), float(x[1])))
    if not ends:
        ends = [(float(x), 0.0) for x in re.findall(r"silence_end:\s*([\d.]+)", txt)]
    events = [{"type": "start", "t": round(v, 3)} for v in starts]
    events += [{"type": "end", "t": round(t, 3), "duration": round(d, 3)} for t, d in ends]
    out = []
    for i, st in enumerate(starts):
        en, dur = ends[i] if i < len(ends) else (st + minsec, minsec)
        if dur <= 0:
            dur = en - st
        if en <= st or dur < minsec:
            continue
        cs, ce = st + pad, en - pad
        out.append({"start": round(st, 3), "end": round(en, 3),
                    "startMs": int(round(st * 1000)), "endMs": int(round(en * 1000)),
                    "duration": round(dur, 3),
                    "cutStart": round(cs, 3), "cutEnd": round(ce, 3),
                    "keepPad": pad, "canCut": ce > cs + 0.15})
    return out[:600], events, txt


def _detect_silences_ex(ff, wav_path, params=None):
    """FFmpeg silencedetect 找出气口；返回可删区间 + 原始事件，供日志面板展示。

    自适应阈值：先用用户设定阈值；若 0 段（常见于带背景音乐/环境底噪的素材，
    噪声底一直高于 -35dB），则依次放宽到 -30/-25/-20/-16dB，取第一个检出
    合理停顿的档位。避免"有声音却一段都检不出"的假阴性。返回里标注实际阈值。"""
    pa = params or _silence_params({})
    db, minsec, pad = pa["db"], pa["minSec"], pa["pad"]
    auto = pa.get("auto", True)
    # 放宽档位：只在默认阈值 0 段时逐档尝试，且不超过 -16dB（再高会把正常语音判成静音）
    ladder = [db] + [d for d in (-30, -25, -20, -16) if d > db]
    used_db, out, events, txt, err = db, [], [], "", None
    for level in ladder:
        try:
            out, events, txt = _silence_detect_once(ff, wav_path, level, minsec, pad)
            err = None
        except subprocess.TimeoutExpired:
            raise
        except Exception as e:
            err = _short(e)
            out, events, txt = [], [], ""
        if out:
            used_db = level
            break
    if err is not None and not out:
        return {"silences": [], "raw": {"events": [], "error": err,
                "filter": "silencedetect=noise=%.1fdB:d=%.3f" % (db, minsec),
                "noiseDb": db, "minSec": minsec}}
    raw = {"events": events[:1200], "filter": "silencedetect=noise=%.1fdB:d=%.3f" % (used_db, minsec),
           "noiseDb": used_db, "requestedDb": db, "autoAdjusted": used_db != db,
           "minSec": minsec, "keepPad": pad,
           "detected": len(out), "stderrTail": _scrub(txt, ff)[-500:]}
    result = {"silences": out, "raw": raw, "usedDb": used_db,
              "autoAdjusted": used_db != db}
    return result


def api_silences(body):
    """独立静音检测：不依赖 Whisper / 任何转写接口，素材有声音即可用。"""
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception as e:
        return _fail("请求体不是合法 JSON：%s" % _short(e))
    if not isinstance(data, dict):
        return _fail("请求体必须是 JSON 对象")
    info = detect_ffmpeg()
    if not info["found"]:
        return {"ok": False, "reason": "本机未找到 FFmpeg，无法分析音量",
                "guide": FFMPEG_GUIDE, "hint": FFMPEG_GUIDE.get(_plat(), "")}
    pa = _silence_params(data)
    with tempfile.TemporaryDirectory(prefix="manflows-sil-") as td:
        try:
            path, _ext = _media_to_file(data, td)
            wav = _extract_mono_wav(info["path"], path, td,
                                    data.get("clipStart", 0), data.get("clipDuration", 0))
            det = _detect_silences_ex(info["path"], wav, pa)
        except subprocess.TimeoutExpired:
            return _fail("抽取音轨超时（超过 10 分钟）", "请换短一点的素材再试。")
        except Exception as e:
            return _fail(_short(e), "请确认素材含有声音轨、且 ffmpeg 可读取该格式。")
    det["ok"] = True
    det["engine"] = "本机 FFmpeg silencedetect"
    used = det.get("usedDb", pa["db"])
    log = []
    if det.get("autoAdjusted"):
        log.append("设定阈值 %g dB 未检出停顿（素材底噪较高），已自动放宽到 %g dB" % (pa["db"], used))
    log.append("静音检测参数：%g dB / 最短 %.2f 秒 / 切口留白 %.2f 秒" %
               (used, pa["minSec"], pa["pad"]))
    log.append("检测到 %d 段静音（其中 %d 段可删）" %
               (len(det["silences"]), sum(1 for z in det["silences"] if z.get("canCut"))))
    det["log"] = log
    det["hint"] = "本结果不依赖语音转写；即使 Whisper 失败也能作为智能剪口播候选。"
    return det


def _split_wav(wav_path, td, chunk_sec=ASR_CHUNK_SEC):
    """纯标准库按固定秒数切 16k/mono WAV，不依赖任何额外编码器。"""
    with wave.open(wav_path, "rb") as w:
        rate, width, ch = w.getframerate(), w.getsampwidth(), w.getnchannels()
        total = w.getnframes()
        raw = w.readframes(total)
    size = rate * width * ch
    per = max(1, int(rate * chunk_sec)) * (width * ch)
    out = []
    idx = 0
    for off in range(0, len(raw), per):
        piece = raw[off:off + per]
        if not piece:
            break
        p = os.path.join(td, "chunk_%03d.wav" % idx)
        with wave.open(p, "wb") as o:
            o.setnchannels(ch); o.setsampwidth(width); o.setframerate(rate)
            o.writeframes(piece)
        out.append({"path": p, "start": off / float(size),
                    "duration": len(piece) / float(size)})
        idx += 1
    return out, total / float(rate or 16000)


def _post_asr(ep, key, model, language, chunk_path, log=None):
    """multipart/form-data 上传到 OpenAI 兼容 /v1/audio/transcriptions。"""
    boundary = "----ManflowsASR" + os.urandom(8).hex()
    parts = []
    for k, v in (("model", model or "whisper-1"),
                 ("response_format", "verbose_json"),
                 ("language", language or "zh")):
        if not v:
            continue
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                      % (boundary, k, v)).encode("utf-8"))
    with open(chunk_path, "rb") as f:
        filedata = f.read()
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                  "filename=\"chunk.wav\"\r\nContent-Type: audio/wav\r\n\r\n"
                  % boundary).encode("utf-8") + filedata + b"\r\n")
    parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(parts)
    headers = {"Content-Type": "multipart/form-data; boundary=" + boundary,
               "User-Agent": UA_DESKTOP, "Accept": "*/*",
               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if key:
        headers["Authorization"] = "Bearer " + str(key)
    req = urllib.request.Request(ep, data=body, headers=headers, method="POST")
    try:
        with _build_opener(unverified=True).open(req, timeout=TIMEOUT_ASR) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(300).decode("utf-8", "replace")
        except Exception:
            detail = ""
        raise RuntimeError("转写接口 HTTP %d：%s" % (e.code, detail.strip()[:200]))
    except Exception as e:
        raise RuntimeError("连接转写接口失败：%s" % _short(e))
    try:
        j = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        raise RuntimeError("转写接口返回的不是 JSON：%s" % raw[:120].decode("utf-8", "replace"))
    # 本机 faster-whisper 会把逐级降级（字级时间戳→关字级→关 VAD）写进 diagnostics，
    # 透传到前端「处理日志」：0 句时能分辨是 word alignment 丢句还是 VAD 全过滤，而非笼统归咎素材。
    diag = j.get("diagnostics")
    if log is not None and isinstance(diag, list) and diag:
        log.append("转写诊断：" + " → ".join(str(x) for x in diag))
    segs = j.get("segments")
    if not isinstance(segs, list) or not segs:
        segs = ((j.get("result") or {}).get("segments")
                if isinstance(j.get("result"), dict) else None)
    if not isinstance(segs, list) or not segs:
        txt = str(j.get("text") or "").strip()
        return [{"start": 0.0, "end": 0.0, "text": txt}] if txt else []
    out = []
    for x in segs:
        if not isinstance(x, dict):
            continue
        t = str(x.get("text") or "").strip()
        if not t:
            continue
        st = float(x.get("start") or 0)
        en = float(x.get("end") or (st + 2))
        # 字级时间戳（verbose_json 的 words / faster-whisper 的 words）：AI博主字幕动效依赖它。
        words = []
        raw_words = x.get("words")
        if isinstance(raw_words, list):
            for w in raw_words:
                if not isinstance(w, dict):
                    continue
                wt = str(w.get("word") or "").strip()
                if not wt:
                    continue
                words.append({"word": wt, "start": float(w.get("start") or 0), "end": float(w.get("end") or 0)})
        out.append({"start": st, "end": en, "text": t, "words": words})
    return out


def api_transcribe(body, raw_media=None):
    """抽音轨 → 静音检测（必做）→ 转写（尽力而为）；转写失败也返回静音数据。
    raw_media：可选的 dict，含原始媒体字节(__raw_media__)与参数，走二进制上传路径。"""
    if raw_media is not None:
        data = raw_media
    else:
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except Exception as e:
            return _fail("请求体不是合法 JSON：%s" % _short(e))
    if not isinstance(data, dict):
        return _fail("请求体必须是 JSON 对象")

    info = detect_ffmpeg()
    if not info["found"]:
        return {"ok": False, "reason": "本机未找到 FFmpeg，无法从视频里抽取音轨",
                "guide": FFMPEG_GUIDE,
                "hint": "请安装 FFmpeg（%s）后重启本服务；点一次『导出成片』也会自动尝试安装。" %
                        FFMPEG_GUIDE.get(_plat(), "")}
    ff = info["path"]
    log = ["本机 FFmpeg：%s" % (info.get("version") or "已就绪")]

    # 选后端：① 本机 faster-whisper ② 第三方 OpenAI 兼容转写接口；都失败也继续做静音检测
    local_ok = _asr_probe_local()
    third = str(data.get("endpoint") or "").strip()
    ep, key, model, engine, asr_error = None, "", "whisper-1", "none", ""
    if local_ok:
        ep = ASR_LOCAL_BASE + "/v1/audio/transcriptions"
        engine = "本机 faster-whisper（127.0.0.1:9000）"
        log.append("转写后端：本机 faster-whisper（探测成功）")
    elif third and _asr_endpoint_ok(third):
        ep = third
        key = str(data.get("key") or "").strip()
        model = str(data.get("model") or "whisper-1").strip() or "whisper-1"
        engine = "第三方 OpenAI 兼容转写接口（本机服务转发）"
        log.append("转写后端：第三方接口 " + third[:100])
    elif third:
        asr_error = "转写接口地址不被允许：%s" % third[:120]
        log.append("转写后端不可用：" + asr_error + "（仅影响字幕，静音检测继续）")
    else:
        asr_error = ASR_INSTALL_GUIDE
        log.append("未发现可用转写后端（仅影响字幕，静音检测继续）")

    pa = _silence_params(data)
    clip_start = max(0.0, float(data.get("clipStart") or 0))
    clip_duration = max(0.0, float(data.get("clipDuration") or 0))
    log.append("静音参数：%g dB / 最短 %.2f 秒 / 切口留白 %.2f 秒" %
               (pa["db"], pa["minSec"], pa["pad"]))

    # 临时目录必须活到转写循环结束（下面的 _post_asr 要读 chunk 文件）。
    # 旧版用 with TemporaryDirectory 在抽音轨后就销毁，导致有转写后端时 chunk_000.wav 不存在。
    td = tempfile.mkdtemp(prefix="manflows-asr-")
    try:
        in_path, _ext = _media_to_file(data, td)
        # 大文件场景：浏览器端已把素材抽成 16k 单声道 WAV（并已按保留区间拼接、
        # 已裁掉 clip 区间），这里直接用它，避免对 WAV 再做一次 -ss 抽取导致时间码错位。
        already_wav = bool(data.get("alreadyWav")) or _ext.lower() == ".wav"
        if already_wav:
            wav = in_path
            # 浏览器端已按保留区间裁剪拼接成 16k WAV，无需 FFmpeg 再抽一次。
            # 注意：WAV 起点对应片段在源素材的 offset，下面时间码仍叠加 clip_start(=offset)，
            # 与「服务端自己抽轨」路径返回同一套「源素材绝对时间」，前端映射逻辑无需改动。
            log.append("收到浏览器已抽取的 16k 单声道 WAV，跳过 FFmpeg 重复抽轨")
        else:
            wav = _extract_mono_wav(ff, in_path, td, clip_start, clip_duration)
        chunks, duration = _split_wav(wav, td)
        det = _detect_silences_ex(ff, wav, pa)
        # 诊断：记录待转写 WAV 的时长与音量峰值，判断「0 句」是否因抽出的音轨本身是静音。
        try:
            import audioop as _ao
            with wave.open(wav, "rb") as _wf:
                _n = _wf.getnframes(); _rate = _wf.getframerate()
                _data = _wf.readframes(_n)
            _peak = _ao.max(_data, 2) if _data else 0
            log.append("待转写WAV诊断：时长 %.2fs · 采样率 %d · 音量峰值 %d/32768（<500 视为近乎静音）"
                       % (_n / float(_rate or 16000), _rate, _peak))
            if _peak < 500:
                # 静音时把这段 WAV 额外留一份到桌面，便于人工确认浏览器抽轨是否抽错区间
                try:
                    _dbg = os.path.join(os.path.expanduser("~"), "Desktop", "asr_debug_silent.wav")
                    shutil.copyfile(wav, _dbg)
                    log.append("疑似静音，已留存样本：~/Desktop/asr_debug_silent.wav")
                except Exception:
                    pass
        except Exception:
            pass
    except subprocess.TimeoutExpired:
        shutil.rmtree(td, ignore_errors=True)
        return _fail("抽取音轨超时（超过 10 分钟）", "请换短一点的素材再试。")
    except Exception as e:
        shutil.rmtree(td, ignore_errors=True)
        return _fail(_short(e), "请确认素材含有声音轨、且 ffmpeg 可读取该格式。")

    silences = []
    for z in det["silences"]:
        st = round(z["start"] + clip_start, 3)
        en = round(z["end"] + clip_start, 3)
        cs = round(z.get("cutStart", z["start"]) + clip_start, 3)
        ce = round(z.get("cutEnd", z["end"]) + clip_start, 3)
        silences.append({"start": st, "end": en, "startMs": int(round(st * 1000)),
                         "endMs": int(round(en * 1000)), "duration": z["duration"],
                         "cutStart": cs, "cutEnd": ce, "keepPad": z.get("keepPad", pa["pad"]),
                         "canCut": ce > cs + 0.15})
    log.append("静音检测事件 %d 个 → 区间 %d 段" %
               (len(det["raw"].get("events") or []), len(silences)))

    segments, errors = [], []
    if ep and chunks:
        for i, c in enumerate(chunks):
            try:
                got = _post_asr(ep, key, model,
                                str(data.get("language") or "zh"), c["path"], log)
                log.append("第 %d/%d 段转写成功，返回 %d 句" % (i + 1, len(chunks), len(got)))
            except Exception as e:
                msg = "第 %d 段：%s" % (i + 1, _short(e))
                errors.append(msg)
                log.append(msg + "（仅影响字幕，静音检测已保留）")
                if i == 0:
                    break
                continue
            for g in got:
                st = c["start"] + float(g.get("start") or 0) + clip_start
                en = c["start"] + float(g.get("end") or 0) + clip_start
                if en <= st:
                    en = st + max(1.0, len(str(g.get("text") or "")) * 0.18)
                # 字级时间戳：把段内相对时间映射到时间轴绝对秒，供 AI博主字幕动效绑定
                words = []
                for w in (g.get("words") or []):
                    ws = c["start"] + float(w.get("start") or 0) + clip_start
                    we = c["start"] + float(w.get("end") or 0) + clip_start
                    words.append({"word": str(w.get("word") or ""), "start": round(ws, 3), "end": round(we, 3)})
                segments.append({"start": round(st, 3), "end": round(en, 3),
                                 "startMs": int(round(st * 1000)),
                                 "endMs": int(round(en * 1000)),
                                 "text": str(g.get("text") or "").strip(), "words": words})
        if errors and not segments:
            asr_error = "语音转写失败：" + errors[0]
    elif not ep:
        asr_error = asr_error or "没有可用的语音转写后端"
    segments.sort(key=lambda x: x["start"])

    hint = ("已由本机服务抽成 16k 单声道音频并分 %d 段识别，时间码已合并；"
            "未调用任何云端 VIP 功能。" % len(chunks)) if segments else ""
    if asr_error:
        hint = ("字幕转写未成功（%s），但静音/气口检测已独立完成，智能剪口播仍可使用。" %
                asr_error[:160])
    shutil.rmtree(td, ignore_errors=True)   # 转写完成后才清理临时音频
    return {"ok": True, "engine": engine, "asrOk": bool(segments),
            "asrError": str(asr_error)[:600], "chunks": len(chunks),
            "duration": round(duration, 2),
            "segments": segments[:2000], "silences": silences,
            "silencesRaw": det["raw"], "log": log,
            "partialErrors": errors[:5], "hint": hint}



# ----------------------------------------------------------------------------
# /api/render —— 逐片段真渲染
#
# 浏览器只负责「合成预览」：倒放 / 变速不允许用 video.playbackRate 冒充成品。
# 这里由用户自己电脑上的 FFmpeg 重新解码 → 重排帧 / 重算 PTS → 重编码：
#   · 视频：setpts=(PTS-STARTPTS)/speed 重算每帧时间戳；reverse 完整反转帧顺序
#   · 音频：atempo 链时间拉伸保音调；areverse 整段采样反向；可选 asetrate 变调
#   · 长视频按 RENDER_CHUNK_SEC 分段，每段只缓存 2 秒帧，峰值内存恒定
#   · 分段结果按「输出时间顺序」concat；倒放时前端把段顺序整体反转
# 全程在后台线程执行，前端 fetch 后立即拿 jobId，再轮询进度，页面不阻塞。
# ----------------------------------------------------------------------------
_RENDER_JOBS = {}
_RENDER_LOCK = threading.Lock()


def _render_set_job(jid, **kw):
    with _RENDER_LOCK:
        job = _RENDER_JOBS.get(jid)
        if job:
            job.update(kw)


def _render_cleanup():
    now = time.time()
    with _RENDER_LOCK:
        for k in [k for k, v in _RENDER_JOBS.items()
                  if now - v.get("touched", now) > RENDER_JOB_TTL]:
            _RENDER_JOBS.pop(k, None)


def _atempo_expr(speed, pitch):
    """atempo 只接受 0.5~2.0，超出范围自动串联；pitch=True 时按剪映式变调。"""
    s = max(0.1, min(8.0, float(speed)))
    if pitch:
        # 先统一到 48k，再改采样率实现「变速同时变调」，最后重采样回 48k
        return "aresample=48000,asetrate=%d,aresample=48000" % int(round(48000 * s))
    parts, v = [], s
    while v > 2.0 + 1e-6:
        parts.append("atempo=2.0")
        v /= 2.0
    while v < 0.5 - 1e-6:
        parts.append("atempo=0.5")
        v /= 0.5
    parts.append("atempo=%.6f" % v)
    return ",".join(parts)


def _video_filter(seg, w, h, fps, lut_path="", lut_adj=None):
    s = max(0.1, min(8.0, float(seg["speed"])))
    flt = "setpts=(PTS-STARTPTS)/%.6f" % s
    if seg.get("reverse"):
        # reverse 反转帧顺序但保留旧 PTS，必须再重排一次时间戳
        flt += ",reverse,setpts=PTS-STARTPTS"
    flt += ",fps=%s" % _fps(fps)
    if w and h:
        flt += (",scale=%d:%d:force_original_aspect_ratio=decrease:flags=lanczos,"
                "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1" % (w, h, w, h))
    if lut_path:
        flt += ",lut3d=file='%s'" % str(lut_path).replace("'", "\\'")
        adj = lut_adj or {}
        try:
            inten = max(0.0, min(1.0, float(adj.get("intensity", 1) or 1)))
        except Exception:
            inten = 1.0
        eqp = []
        for key, param in (("brightness", "brightness"), ("contrast", "contrast"),
                           ("saturate", "saturation")):
            try:
                v = float(adj.get(key, 0) or 0) * inten
            except Exception:
                v = 0.0
            if abs(v) > 0.01:
                eqp.append("%s=%.4f" % (param, (1.0 + v / 100.0) if param == "contrast" else (v / 100.0)))
        if eqp:
            flt += ",eq=" + ":".join(eqp)
        try:
            temp = float(adj.get("temperature", 0) or 0) * inten
        except Exception:
            temp = 0.0
        if abs(temp) > 0.01:
            v = abs(temp) / 100.0 * 0.3
            flt += (",colorbalance=rs=%.4f:bs=-%.4f" % (v, v)) if temp > 0 else \
                  (",colorbalance=rs=-%.4f:bs=%.4f" % (v, v))
    flt += ",format=yuv420p"
    return flt


def _af_num(d, key, default=0.0):
    try:
        return float((d or {}).get(key, default) or default)
    except Exception:
        return float(default)


def _audio_filter(seg, pitch, seg_index=0, seg_total=1, fade_ms=0.0):
    """声音面板参数写进 FFmpeg 滤镜链：变调 / 倒放 / 变速 + 音量 / 片段淡入淡出 /
    降噪 / 三段均衡 / 响度归一化。顺序：先时长与音调类，再音质与音量类。
    淡入淡出按「片段内秒数」作用到每个分段：首段淡入、末段淡出，中间段不重复淡入淡出。"""
    flt = _atempo_expr(seg["speed"], pitch)
    au = seg.get("audio") or {}

    # 变声（音调偏移，半音）：在 atempo 之前的 asetrate 由 _atempo_expr(pitch) 处理；
    # 这里额外叠加声音面板的 voicePitch，用 asetrate+aresample 改音调并保持时长。
    vp = _af_num(au, "voicePitch", 0.0)
    if abs(vp) > 0.01:
        ratio = 2.0 ** (vp / 12.0)
        flt += ",asetrate=48000*%.6f,aresample=48000" % ratio

    if seg.get("reverse"):
        flt += ",areverse,asetpts=PTS-STARTPTS"

    # 降噪（afftdn：频域阈值降噪，强度映射到 nf 值，越大降噪越狠）
    if (au.get("denoise")):
        lvl = _af_num(au, "denoiseLevel", 50.0)
        nf = -12.0 - (max(0.0, min(100.0, lvl)) / 100.0) * 28.0   # -12dB ~ -40dB
        flt += ",afftdn=nf=%.2f" % nf

    # 三段均衡器（lowshelf / peaking / highshelf，单位 dB）
    lo, mid, hi = _af_num(au, "eqLow"), _af_num(au, "eqMid"), _af_num(au, "eqHigh")
    if abs(lo) > 0.01:
        flt += ",equalizer=f=200:t=q:w=0.7:g=%.2f" % lo
    if abs(mid) > 0.01:
        flt += ",equalizer=f=1000:t=q:w=0.9:g=%.2f" % mid
    if abs(hi) > 0.01:
        flt += ",equalizer=f=4000:t=q:w=0.7:g=%.2f" % hi

    # 响度归一化（loudnorm：目标 -16 LUFS，剪映/播客常用响度）
    if au.get("loudnorm"):
        flt += ",loudnorm=I=-16:TP=-1.5:LRA=11"

    # 片段音量（百分比，100 = 原音量）
    vol = _af_num(au, "volume", 100.0)
    if abs(vol - 100.0) > 0.01:
        flt += ",volume=%.6f" % (max(0.0, vol) / 100.0)

    # 片段淡入 / 淡出（秒，作用于片段时间轴；每个分段按其 outLen 只加一次，
    # 首段加淡入、末段加淡出，避免每 2 秒内部小段都产生音量凹陷）
    try:
        fin = max(0.0, _af_num(au, "fadeIn"))
        fout = max(0.0, _af_num(au, "fadeOut"))
        out_len = max(0.04, float(seg.get("outLen", 0.04)))
    except Exception:
        fin, fout, out_len = 0.0, 0.0, 0.04
    if fin > 0 and seg_index == 0:
        flt += ",afade=t=in:st=0:d=%.3f" % min(fin, out_len)
    if fout > 0 and seg_index == seg_total - 1:
        flt += ",afade=t=out:st=%.3f:d=%.3f" % (max(0.0, out_len - fout), min(fout, out_len))

    return flt + ",aresample=48000"


def _probe_streams(ff, path):
    """静态 ffmpeg 包常不带 ffprobe；用 ffmpeg -i 的 stderr 判断有无视频/音频流。"""
    try:
        p = subprocess.run([ff, "-hide_banner", "-i", path],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        txt = (p.stderr or b"").decode("utf-8", "replace")
        return "Video:" in txt, "Audio:" in txt
    except Exception:
        return None, None


def _render_segments(ff, td, in_path, segs, opt, jid):
    """逐段渲染并 concat；返回最终文件路径。"""
    kind = opt["kind"]
    w, h = opt["width"], opt["height"]
    fps = opt["fps"]
    has_video, has_audio = _probe_streams(ff, in_path)
    if has_audio is None:
        has_audio = _probe_has_audio(ff, in_path)
    if has_audio is None:
        has_audio = True
    pure_audio = (kind == "audio")
    if pure_audio and has_audio is False:
        raise RuntimeError("该素材没有音轨，无法作为音频片段渲染")
    if not pure_audio and has_video is False:
        raise RuntimeError("该素材没有视频轨，无法作为画面片段渲染")
    seg_dir = os.path.join(td, "segs")
    os.makedirs(seg_dir, exist_ok=True)
    made = []
    lut_path = ""
    lut_adj = opt.get("lut") or {}
    if lut_adj and lut_adj.get("cube"):
        try:
            lut_path = os.path.join(td, "grade.cube")
            with open(lut_path, "w", encoding="utf-8") as lf:
                lf.write(lut_adj.get("cube", ""))
            lut_path = lut_path.replace("\\", "/")
        except Exception:
            lut_path = ""

    for i, seg in enumerate(segs):
        pitch = bool(seg.get("pitch"))
        out_len = max(0.04, float(seg["outLen"]))
        seg_path = os.path.join(seg_dir, "seg_%04d.mp4" % i)
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error",
               "-ss", "%.6f" % float(seg["srcStart"]),
               "-t", "%.6f" % float(seg["srcLen"]), "-i", in_path]
        af = _audio_filter(seg, pitch, seg_index=i, seg_total=len(segs))
        fade = float(opt.get("fade") or 0)
        if fade > 0:
            # 只在整段渲染的首段/末段加淡入淡出，等价于片段边界的 30ms 防爆音，
            # 不会在每个 2 秒内部小段都产生不必要的音量抖动。
            if i == 0:
                af += ",afade=t=in:st=0:d=%.3f" % fade
            if i == len(segs) - 1:
                af += ",afade=t=out:st=%.3f:d=%.3f" % (max(0.0, out_len - fade), fade)
        if pure_audio:
            cmd += ["-vn", "-af", af,
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
        else:
            cmd += ["-vf", _video_filter(seg, w, h, fps, lut_path, lut_adj)]
            if has_audio:
                cmd += ["-af", af,
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
            else:
                cmd += ["-an"]
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-r", _fps(fps)]
        cmd += ["-t", "%.6f" % out_len, "-movflags", "+faststart", seg_path]
        # 视频硬解：纯音频段无画面可解，不加；视频段加 -hwaccel 并保留软解回退
        cmd_hw = _insert_hwdec(cmd, [] if pure_audio else _hwdec_args())
        p, used_hw = _run_with_hwdec(cmd_hw, cmd, RENDER_TIMEOUT_SEG)
        if p.returncode != 0 or not os.path.isfile(seg_path) or os.path.getsize(seg_path) < 128:
            err = _scrub((p.stderr or b"").decode("utf-8", "replace"), ff, td)[-420:]
            raise RuntimeError("第 %d/%d 段渲染失败：%s" % (i + 1, len(segs), err or "未生成输出"))
        made.append(seg_path)
        _render_set_job(jid, progress=(i + 1) / float(len(segs)) * 0.92,
                        stage="重排帧并重新编码 %d/%d 段" % (i + 1, len(segs)),
                        touched=time.time())

    if not made:
        raise RuntimeError("没有生成任何渲染分段")
    if len(made) == 1:
        return made[0]

    list_path = os.path.join(td, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for p in made:
            f.write("file '%s'\n" % p.replace("\\", "/").replace("'", "'\\''"))
    out_path = os.path.join(td, "rendered.mp4")
    base = [ff, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", list_path]
    # 先尝试无损拼接；个别编码参数不一致时回退到一次轻量的重新编码
    for extra in (["-c", "copy"],
                  ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]):
        cmd = base + extra + ["-movflags", "+faststart", out_path]
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=TIMEOUT_TRANSCODE)
        if p.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 128:
            _render_set_job(jid, progress=0.98, stage="拼接分段", touched=time.time())
            return out_path
    err = _scrub((p.stderr or b"").decode("utf-8", "replace"), ff, td)[-420:]
    raise RuntimeError("分段拼接失败：%s" % (err or "未生成输出"))


def _render_worker(jid, td, in_path, data, opt, segs):
    try:
        info = detect_ffmpeg()
        ff = info["path"]
        _render_set_job(jid, state="running", stage="正在解码素材", touched=time.time())
        out = _render_segments(ff, td, in_path, segs, opt, jid)
        ext = ".m4a" if opt["kind"] == "audio" else ".mp4"
        res = _ok_file(out, _safe_stem(data.get("filename") or "rendered") + ext,
                       "ffmpeg 分段真渲染（%d 段）" % len(segs),
                       ["每段 %g 秒，逐段解码/重排帧/重编码后按输出顺序拼接" % RENDER_CHUNK_SEC])
        res["engine"] = "本机 FFmpeg %s（逐片段真渲染）" % (info.get("version") or "")
        _render_set_job(jid, state="done", progress=1.0, stage="渲染完成",
                        result=res, touched=time.time())
    except Exception as e:
        _render_set_job(jid, state="error", reason=_short(e),
                        hint="请确认素材可播放、已安装 FFmpeg，或降低导出分辨率后重试",
                        touched=time.time())
    finally:
        try:
            shutil.rmtree(td, ignore_errors=True)
        except Exception:
            pass


def _render_opt(data):
    segs = data.get("segments")
    if not isinstance(segs, list) or not (1 <= len(segs) <= RENDER_MAX_SEGMENTS):
        raise ValueError("segments 必须是 1~%d 段的分段表" % RENDER_MAX_SEGMENTS)
    out = []
    for z in segs:
        if not isinstance(z, dict):
            raise ValueError("分段表格式不正确")
        try:
            item = {
                "srcStart": max(0.0, min(86400.0, float(z.get("srcStart") or 0))),
                "srcLen": max(0.02, min(120.0, float(z.get("srcLen") or 0))),
                "outLen": max(0.02, min(120.0, float(z.get("outLen") or 0))),
                "speed": max(0.1, min(8.0, float(z.get("speed") or 1))),
                "reverse": bool(z.get("reverse")),
                "pitch": bool(z.get("pitch")),
            }
        except Exception:
            raise ValueError("分段表里有非数字参数")
        out.append(item)
    kind = str(data.get("kind") or "video").lower()
    if kind not in ("video", "audio"):
        kind = "video"
    w = _even(data.get("width"), None)
    h = _even(data.get("height"), None)
    lut_in = data.get("lut")
    lut_opt = None
    if isinstance(lut_in, dict):
        cube = str(lut_in.get("cube") or "")[:500000]
        if "LUT_3D_SIZE" in cube.upper() and len(cube) > 50:
            ad = lut_in.get("adjust") or {}
            def num(key, default, lo, hi):
                try:
                    return max(lo, min(hi, float(ad.get(key, default) or default)))
                except Exception:
                    return default
            lut_opt = {"cube": cube,
                       "intensity": num("intensity", 1.0, 0.0, 1.0),
                       "brightness": num("brightness", 0.0, -50.0, 50.0),
                       "contrast": num("contrast", 0.0, -50.0, 50.0),
                       "saturate": num("saturate", 0.0, -50.0, 50.0),
                       "temperature": num("temperature", 0.0, -50.0, 50.0)}
    try:
        # 导出接缝防爆音：毫秒转秒，限制 0~300ms；预览不走 /api/render，因此完全不受影响
        fade = max(0.0, min(0.3, float(data.get("fadeMs", 0) or 0) / 1000.0))
    except Exception:
        fade = 0.0
    return out, {"kind": kind, "width": w, "height": h,
                 "fps": _fps(data.get("fps"), 30), "lut": lut_opt, "fade": fade}


def api_render(body):
    """立即返回 jobId；大素材先落临时文件，渲染放后台线程。"""
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception as e:
        return _fail("请求体不是合法 JSON：%s" % _short(e))
    if not isinstance(data, dict):
        data = {}
    info = detect_ffmpeg()
    if not info["found"]:
        return {"ok": False, "reason": "本机未找到 FFmpeg，无法做逐片段真渲染",
                "ffmpegInstall": FFMPEG_INSTALL_GUIDE,
                "guide": FFMPEG_GUIDE,
                "hint": "点击导出弹窗里的「自动安装 FFmpeg」，或按平台指引安装后重启本机服务。"}
    try:
        segs, opt = _render_opt(data)
    except Exception as e:
        return _fail("渲染参数不合法：%s" % _short(e),
                     "倒放 / 变速分段表由剪辑台自动生成，请勿手工构造请求。")

    b64 = str(data.get("dataBase64") or "")
    if "," in b64 and b64.strip().lower().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    url = str(data.get("url") or "").strip()
    td = tempfile.mkdtemp(prefix="manflows-render-")
    ext = ".mp4"
    m = re.search(r"\.([a-z0-9]{1,5})(?:\?|$)", url.lower())
    if m:
        ext = "." + m.group(1)
    fname = str(data.get("filename") or "source.mp4")
    if "." in os.path.basename(fname):
        e2 = "." + os.path.basename(fname).rsplit(".", 1)[-1].lower()
        if re.fullmatch(r"\.[a-z0-9]{1,5}", e2):
            ext = e2
    in_path = os.path.join(td, "input" + ext)
    try:
        if b64:
            raw = base64.b64decode(b64, validate=False)
            if len(raw) < 16:
                raise ValueError("素材为空")
            with open(in_path, "wb") as f:
                f.write(raw)
        elif url:
            ok, why = is_allowed_target(url)
            if not ok:
                raise ValueError(why)
            with _open_url(url, timeout=TIMEOUT_MEDIA) as r, open(in_path, "wb") as f:
                shutil.copyfileobj(r, f, CHUNK)
            if os.path.getsize(in_path) < 16:
                raise ValueError("在线素材下载为空")
        else:
            raise ValueError("缺少素材：需要 dataBase64 或 url")
    except Exception as e:
        shutil.rmtree(td, ignore_errors=True)
        return _fail("读取素材失败：%s" % _short(e),
                     "在线素材建议先下载到本地再导入；跨域受限的链接可交给本服务代理。")

    jid = uuid.uuid4().hex[:16]
    with _RENDER_LOCK:
        _RENDER_JOBS[jid] = {"state": "queued", "progress": 0.0,
                             "stage": "排队中", "total": len(segs),
                             "result": None, "touched": time.time()}
    th = threading.Thread(target=_render_worker,
                          args=(jid, td, in_path, data, opt, segs), daemon=True)
    th.start()
    return {"ok": True, "jobId": jid, "segments": len(segs),
            "engine": "本机 FFmpeg %s" % (info.get("version") or ""),
            "hint": "已在后台线程分段解码/重排帧/重编码，页面可继续操作；用 /api/render/status 查进度。"}


def api_render_status(jid):
    _render_cleanup()
    with _RENDER_LOCK:
        job = _RENDER_JOBS.get(jid)
        if not job:
            return _fail("渲染任务不存在或已过期", "请重新导出以创建新任务。")
        job["touched"] = time.time()
        res = {"ok": True, "jobId": jid, "state": job["state"],
               "progress": round(job["progress"], 4), "stage": job["stage"],
               "segments": job["total"]}
        if job["state"] == "done" and job.get("result"):
            res.update(job["result"])
        elif job["state"] == "error":
            res["reason"] = job.get("reason") or "渲染失败"
            res["hint"] = job.get("hint") or ""
        return res


def _run_remux(ff, td, in_path, stem):
    """MKV / Matroska → 浏览器可播放的 MP4（优先无损流拷贝，失败再轻量重编码）。

    只用于「浏览器原生不支持 Matroska」时的预览兜底；页面仍保留原始 MKV，
    FFmpeg 真渲染 / 转写 / 静音检测 / 导出全部走原文件，画质与原有链路不变。
    """
    out_path = os.path.join(td, "preview.mp4")
    notes = ["只保留首条视频与首条音频，丢弃字幕 / 附件 / 数据流"]
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", in_path,
           "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", out_path]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=TIMEOUT_TRANSCODE)
    first_err = _scrub((proc.stderr or b"").decode("utf-8", "replace"), ff, td)[-300:]
    if proc.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 1024:
        notes.append("流拷贝不兼容，已自动改为 H.264 重编码（首次预览会慢一些）")
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", in_path,
               "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
               "-movflags", "+faststart", out_path]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=TIMEOUT_TRANSCODE)
        if proc.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 1024:
            tail = _scrub((proc.stderr or b"").decode("utf-8", "replace"), ff, td)[-400:]
            raise RuntimeError("转封装与重编码均失败：%s" % (tail or first_err))
    return _ok_file(out_path, stem + ".mp4",
                    "ffmpeg -i <mkv> -map 0:v:0 -map 0:a:0? -c:v copy -c:a aac -movflags +faststart",
                    notes)


def api_export(body):
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception as e:
        return _fail("请求体不是合法 JSON：%s" % _short(e),
                     "请以 application/json 发送参数。")
    if not isinstance(data, dict):
        data = {}

    info = detect_ffmpeg()
    if not info["found"]:
        cur = FFMPEG_GUIDE.get(_plat(), "")
        return {"ok": False, "reason": "本机未找到 FFmpeg，无法转码导出",
                "guide": FFMPEG_GUIDE, "url": cur,
                "hint": "请安装 FFmpeg（%s）后重启本服务，或服务会自动尝试安装。" % cur}

    ff = info["path"]
    avail = set(info.get("encoders") or [])
    action = str(data.get("action") or "export").lower()

    b64 = data.get("dataBase64") or ""
    if isinstance(b64, str) and "," in b64 and b64.strip().lower().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception as e:
        return _fail("dataBase64 解码失败：%s" % _short(e),
                     "请确认传入的是纯 base64 字符串。")
    # remux 允许由本机服务直接下载公网 MKV 直链（仍走 is_allowed_target 的 SSRF 校验）
    src_url = str(data.get("sourceUrl") or "").strip() if action == "remux" else ""
    if src_url:
        ok, why = is_allowed_target(src_url)
        if not ok:
            return _fail("素材地址不被允许：%s" % why, "请改用「上传本地文件」导入 MKV。")
    elif not raw or len(raw) < 16:
        return _fail("dataBase64 为空或过小，没有可转码的媒体数据",
                     "请先在浏览器里录制/生成中间文件再导出。")

    fname = str(data.get("filename") or "export.mp4")
    stem = _safe_stem(fname)
    with tempfile.TemporaryDirectory(prefix="manflows-") as td:
        in_path = os.path.join(td, "input" + _input_ext(fname))
        if src_url and not raw:
            try:
                resp = _open_url(src_url,
                                 headers={"Referer": _referer_for(src_url)},
                                 timeout=TIMEOUT_MEDIA)
                with resp, open(in_path, "wb") as f:
                    shutil.copyfileobj(resp, f)
            except Exception as e:
                return _fail("下载 MKV 直链失败：%s" % _short(e),
                             "请改用「上传本地文件」导入，或检查直链是否仍有效。")
        else:
            with open(in_path, "wb") as f:
                f.write(raw)
        try:
            if action == "remux":
                result = _run_remux(ff, td, in_path, stem)
            elif action == "audio":
                result = _run_audio(ff, td, in_path, data, stem)
            elif action == "gif":
                result = _run_gif(ff, td, in_path, data, stem)
            else:
                result = _run_video(ff, td, in_path, data, stem, avail)
        except subprocess.TimeoutExpired:
            return _fail("FFmpeg 转码超时（超过 10 分钟）",
                         "请缩短片段、降低分辨率/码率后重试。")
        except Exception as e:
            return _fail("转码过程出错：%s" % _short(e),
                         "请确认录制的中间文件可正常播放，或降低导出参数后重试。")
        return result


# ----------------------------------------------------------------------------
# HTTP Handler
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# /api/burn-subtitles —— 把字幕轨真正烧录进成片（硬字幕）
#
# 合成录制在浏览器里完成，字幕烧录必须走后端 FFmpeg 的 libass/subtitles 滤镜：
# 网页把已合成的视频 Blob 与 SRT 文本一起提交，服务写成 UTF-8 SRT 后烧进画面。
# 这样导出的每条字幕都成为画面像素，任何播放器都能看到，不依赖外挂字幕文件。
# ----------------------------------------------------------------------------
def api_burn_subtitles(body):
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception as e:
        return _fail("请求体不是合法 JSON：%s" % _short(e))
    if not isinstance(data, dict):
        return _fail("请求体格式不正确")
    info = detect_ffmpeg()
    if not info["found"]:
        return {"ok": False, "reason": "本机未找到 FFmpeg，无法烧录字幕",
                "ffmpegInstall": FFMPEG_INSTALL_GUIDE, "guide": FFMPEG_GUIDE}
    srt = str(data.get("srt") or "")[:2000000].replace("\r\n", "\n").replace("\r", "\n")
    if "-->" not in srt:
        return _fail("字幕内容不是有效的 SRT 文本", "请先在剪辑台生成 AI 字幕或导入字幕")
    b64 = str(data.get("dataBase64") or "")
    if "," in b64 and b64.strip().lower().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    if not b64:
        return _fail("缺少已合成的视频数据")
    td = tempfile.mkdtemp(prefix="manflows-burn-")
    try:
        raw = base64.b64decode(b64, validate=False)
        if len(raw) < 16:
            raise ValueError("视频数据为空")
        in_path = os.path.join(td, "input.mp4")
        srt_path = os.path.join(td, "subs.srt")
        with open(in_path, "wb") as f:
            f.write(raw)
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write("\ufeff" + srt if not srt.startswith("\ufeff") else srt)
        # 优先用剪辑台逐条生成的 ASS：每条字幕独立 Style，套预设只影响选中的那一条。
        # 老版本剪辑台不传 ass 时，回退到「带覆盖标签的 SRT + 统一 subStyle」的旧逻辑。
        ass = str(data.get("ass") or "")[:2000000].replace("\r\n", "\n").replace("\r", "\n")
        use_ass = ("[Events]" in ass) and ("Dialogue:" in ass) and ("[V4+ Styles]" in ass)
        if use_ass:
            ass_path = os.path.join(td, "subs.ass")
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(ass if ass.lstrip("\ufeff").startswith("[Script Info]")
                        else ("[Script Info]\nScriptType: v4.00+\nWrapStyle: 2\n" + ass))
            vf = "subtitles=filename='%s'" % ass_path.replace("\\", "/")
            burn_notes = ["字幕已按每条独立样式烧进画面像素，套预设只影响选中的那一条"]
            engine_kind = "libass ASS 逐条样式"
        else:
            # 读取剪辑台传来的统一字幕样式（兜底），烧录与预览规格一致
            ss = data.get("subStyle") if isinstance(data.get("subStyle"), dict) else {}
            def _ass_color(val, alpha=0):
                """#RRGGBB -> libass &HAABBGGRR（AA=透明度 0 不透明）。"""
                hx = str(val or "").lstrip("#")
                if len(hx) != 6:
                    return "&H00FFFFFF"
                try:
                    r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
                except ValueError:
                    return "&H00FFFFFF"
                return "&H%02X%02X%02X%02X" % (int(alpha) & 255, b, g, r)
            def _num(v, default, lo, hi):
                try:
                    return max(lo, min(hi, float(v)))
                except (TypeError, ValueError):
                    return default
            cn_font = str(ss.get("font") or ("Microsoft YaHei" if _plat() == "windows" else "PingFang SC"))
            size = _num(ss.get("size"), 22, 8, 200)
            color = _ass_color(ss.get("color", "#ffffff"))
            outline_color = _ass_color(ss.get("stroke", "#000000"))
            outline = _num(ss.get("strokeW"), 2, 0, 12)
            shadow = _num(ss.get("shadow"), 0, 0, 20)
            bold = -1 if ss.get("bold", True) else 0
            italic = -1 if ss.get("italic") else 0
            spacing = _num(ss.get("spacing"), 0, -10, 40)
            bg_opacity = _num(ss.get("bgOpacity"), 0, 0, 100)
            back = _ass_color(ss.get("bg", "#000000"), int((100 - bg_opacity) * 255 / 100))
            border_style = 3 if bg_opacity > 0 else 1
            style = ("FontName=%s,FontSize=%d,PrimaryColour=%s,OutlineColour=%s,BackColour=%s,"
                     "BorderStyle=%d,Outline=%g,Shadow=%g,Bold=%d,Italic=%d,Spacing=%g,"
                     "WrapStyle=2,Alignment=2,MarginV=32") % (
                         cn_font, int(round(size)), color, outline_color, back,
                         border_style, outline, shadow, bold, italic, spacing)
            vf = "subtitles=filename='%s':force_style='%s'" % (
                srt_path.replace("\\", "/"), style.replace("'", "\\'"))
            burn_notes = ["字幕已烧进画面像素，不依赖播放器外挂字幕"]
            engine_kind = "libass SRT 硬字幕"
        # ---- 编码参数：跟随剪辑台的画质/编码选择，避免固定 veryfast/crf18 造成明显画质损失 ----
        avail = set(info.get("encoders") or [])
        vcodec = str(data.get("vcodec") or "h264").lower()
        if vcodec not in ("h264", "hevc", "prores", "av1"):
            vcodec = "h264"
        container = str(data.get("container") or "mp4").lower()
        if container not in ("mp4", "mov", "webm"):
            container = "mp4"
        p = _plat()
        if vcodec == "h264":
            cands = (["h264_videotoolbox", "h264_nvenc", "libx264"] if p == "mac"
                     else ["h264_nvenc", "h264_videotoolbox", "libx264"])
            venc, vn = _pick_encoder(cands, avail, "libx264")
        elif vcodec == "hevc":
            cands = (["hevc_videotoolbox", "hevc_nvenc", "libx265"] if p == "mac"
                     else ["hevc_nvenc", "libx265"])
            venc, vn = _pick_encoder(cands, avail, "libx265")
        elif vcodec == "prores":
            venc, vn = "prores_ks", ""
            container = "mov"
        else:  # av1
            picked = next((c for c in ("libsvtav1", "libaom-av1")
                           if (not avail or c in avail)), None)
            venc, vn = (picked, "") if picked else ("libx264", "本机 FFmpeg 不含 AV1 编码器，已回退 H.264")
        if vn:
            burn_notes.append(vn)

        # 画质：优先用 crf（视觉质量稳定），crf 越小画质越高；quality=lossless 走真无损（CRF0）。
        quality = str(data.get("quality") or "high").lower()
        hw_enc = "videotoolbox" in venc or "nvenc" in venc
        cmd = [info["path"], "-y", "-hide_banner", "-loglevel", "error",
               "-i", in_path, "-vf", vf]
        hwdec = _hwdec_args()
        if hwdec:
            burn_notes.append("解码：GPU 硬件加速（%s）" % hwdec[1])
        if vcodec == "prores":
            cmd += ["-c:v", "prores_ks", "-profile:v", "3"]  # HQ 10-bit 保留更多层次
        elif hw_enc:
            # 硬件编码速度快但画质/压缩率略低，给足码率弥补
            cmd += ["-c:v", venc, "-b:v", _bitrate(data.get("bitrate") or "16M")]
        else:
            cmd += ["-c:v", venc]
            if quality == "lossless":
                crf = "0"   # 真正无损编码（CRF0）；高画质原 CRF17 → 14，码流约翻倍
            elif quality == "medium":
                crf = "21"
            elif quality == "low":
                crf = "25"
            else:  # high（默认）
                crf = "14"
            cmd += ["-preset", "medium", "-crf", crf]
            # 用户显式选了具体码率时，用 -maxrate 约束上限；真无损不能被限死，否则不再是无损
            br = str(data.get("bitrate") or "").strip()
            if quality != "lossless" and br and br not in ("recommend", "high", "low"):
                cmd += ["-maxrate", _bitrate(br), "-bufsize", _bitrate(br)]
        if container == "webm" and vcodec != "prores":
            cmd += ["-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "256k"]
        else:
            cmd += ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "320k"]  # 高保真音质
        if container == "mov":
            cmd += ["-f", "mov"]
        elif container == "mp4" and vcodec != "prores":
            # 网络播放优化：尊重用户在导出面板的选择
            if str(data.get("faststart", True)).lower() not in ("false", "0", "no"):
                cmd += ["-movflags", "+faststart"]
        ext = "mov" if vcodec == "prores" else container
        out_path = os.path.join(td, "burned." + ext)
        cmd += [out_path]
        burn_notes.append("画质：%s（%s）" % (
            {"lossless":"无损", "high":"高画质", "medium":"标准", "low":"较小体积"}.get(quality, "高画质"),
            ("真无损 CRF0" if (quality == "lossless" and not hw_enc and vcodec != "prores")
             else ("CRF " + (crf if not hw_enc and vcodec != "prores" else (vn or venc))))))
        burn_notes.append("音质：高保真（AAC 320k / Opus 256k）")
        cmd_hw = _insert_hwdec(cmd, hwdec)
        p, used_hw = _run_with_hwdec(cmd_hw, cmd, TIMEOUT_TRANSCODE)
        if not used_hw and hwdec:
            burn_notes = [n for n in burn_notes if not n.startswith("解码：GPU")]
            burn_notes.append("解码：GPU 硬解不可用，已自动回退软解")
        if p.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) < 128:
            err = _scrub((p.stderr or b"").decode("utf-8", "replace"), info["path"], td)[-420:]
            return _fail("字幕烧录失败：%s" % (err or "未生成输出"),
                         "请确认字幕为 UTF-8 字幕、系统已安装中文字体，并重试")
        out_name = _safe_stem(data.get("filename") or "burned") + "." + ext
        res = _ok_file(out_path, out_name,
                       "ffmpeg -vf subtitles（%s）" % engine_kind, burn_notes)
        res["engine"] = "本机 FFmpeg %s（libass 字幕烧录）" % (info.get("version") or "")
        return res
    except Exception as e:
        return _fail("字幕烧录失败：%s" % _short(e))
    finally:
        try:
            shutil.rmtree(td, ignore_errors=True)
        except Exception:
            pass


def _ai_style(endpoint):
    e = (endpoint or "").lower()
    if "anthropic.com" in e or "/v1/messages" in e:
        return "anthropic"
    return "openai"


def _anthropic_msgs(messages):
    """把 OpenAI 风格 messages 转成 Anthropic /v1/messages 风格：
       system 拆出；assistant.tool_calls → tool_use 块；role=tool → user.tool_result；
       image_url(data:...) → image/source.base64。合并连续同角色消息以符合接口约束。"""
    system = ""
    msgs = []

    def to_blocks(content):
        if isinstance(content, str):
            return [{"type": "text", "text": content}] if content else []
        out = []
        if not isinstance(content, list):
            return out
        for b in content:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text":
                out.append({"type": "text", "text": str(b.get("text") or "")})
            elif t in ("image_url", "image"):
                iu = b.get("image_url") if t == "image_url" else b.get("source")
                url = iu.get("url") if isinstance(iu, dict) else (iu if isinstance(iu, str) else "")
                if isinstance(url, str) and url.startswith("data:"):
                    try:
                        head, data = url.split(",", 1)
                        mt = "image/jpeg"
                        if ";" in head:
                            mt = head.split(":", 1)[1].split(";")[0] or mt
                        out.append({"type": "image", "source": {
                            "type": "base64", "media_type": mt, "data": data}})
                    except Exception:
                        pass
        return out

    pending_tr = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "system":
            c = m.get("content")
            system += (c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)) + "\n"
            continue
        if role == "tool":
            tr_content = m.get("content")
            pending_tr.append({
                "type": "tool_result",
                "tool_call_id": str(m.get("tool_call_id") or ""),
                "content": tr_content if isinstance(tr_content, str) else json.dumps(tr_content, ensure_ascii=False),
            })
            continue
        blocks = to_blocks(m.get("content"))
        if role == "assistant":
            for tc in (m.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                arg = fn.get("arguments") or "{}"
                try:
                    inp = json.loads(arg) if isinstance(arg, str) else arg
                except Exception:
                    inp = {}
                blocks.append({"type": "tool_use", "id": str(tc.get("id") or uuid.uuid4().hex),
                               "name": str(fn.get("name") or ""), "input": inp})
        if pending_tr:
            msgs.append({"role": "user", "content": pending_tr})
            pending_tr = []
        msgs.append({"role": role, "content": blocks})
    if pending_tr:
        msgs.append({"role": "user", "content": pending_tr})

    merged = []
    for m in msgs:
        if merged and merged[-1].get("role") == m.get("role") == "user":
            merged[-1]["content"] = merged[-1]["content"] + m["content"]
        else:
            merged.append(m)
    return system.strip(), merged


# 正在进行的 LLM 请求登记表：jobId -> {"event": threading.Event, "resp": <urlopen 响应>,
#                                        "sock": <底层 socket>, "ts": 时间}
# 前端点「停止」时调用 /api/ai/cancel，本服务 shutdown 对应上游 socket，
# 让阻塞中的 read() 瞬间抛错 —— 连接断开同时让模型侧（llama-server）停止生成。
_AI_JOBS = {}
_AI_JOBS_LOCK = threading.Lock()


def _upstream_socket(resp):
    """从 urllib 响应对象取出底层 socket，供 cancel 时 shutdown。
       urllib → http.client.HTTPResponse → BufferedReader → SocketIO → socket。"""
    try:
        return resp.fp.raw._sock
    except Exception:
        try:
            return resp.fp.raw
        except Exception:
            return None


def api_ai_cancel(body):
    """取消正在转发的 LLM 请求。
       请求体 {"jobId":"xxx"} 精确取消；{"jobId":"all"} 或空 / {"all":true} 取消全部。
       做法：置取消事件 + 关闭 urlopen 响应对象 → 阻塞中的 r.read() 立即抛错，
       api_ai_chat 捕获后返回 {ok:false, cancelled:true}，上游模型因连接断开而停止生成。"""
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    jid = str(data.get("jobId") or data.get("job") or "").strip()
    cancel_all = (not jid) or (jid.lower() == "all") or bool(data.get("all"))
    targets = []
    with _AI_JOBS_LOCK:
        if cancel_all:
            targets = list(_AI_JOBS.items())
        elif jid in _AI_JOBS:
            targets = [(jid, _AI_JOBS[jid])]
        for _k, job in targets:
            try:
                job["event"].set()
            except Exception:
                pass
    # shutdown 底层 socket 让阻塞中的 read() 瞬间返回/抛错（比单纯 resp.close() 快得多），
    # 在锁外做，避免持锁阻塞其它请求。连接断开会同时被上游模型感知 → 停止生成。
    for _k, job in targets:
        sock = job.get("sock")
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
        resp = job.get("resp")
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
    return {"ok": True, "cancelled": len(targets), "scope": "all" if cancel_all else jid}


# ----------------------------------------------------------------------------
# 公网搜索中转：豆包搜索（火山引擎）/ 博查 Bocha（供创作台「参考剧目情报增强」使用）
#   · 服务商由前端传 provider=doubao|bocha 决定，默认 doubao；老前端不传仍走 bocha。
#   · Key 由前端传入，仅用于本次上游请求，绝不落盘、不写日志；每位用户自己的 Key 只存在自己浏览器。
#   · 结果按 provider+query 做磁盘缓存（~/.manflows/web_search_cache.json，TTL 7 天），
#     同一部剧不重复扣费；额度不足/Key 无效等错误如实回传并给中文指引。
# ----------------------------------------------------------------------------
BOCHA_SEARCH_URL = "https://api.bochaai.com/v1/web-search"
DOUBAO_SEARCH_URL = "https://open.feedcoopapi.com/search_api/web_search"
_SEARCH_CACHE_FILE = str(Path.home() / ".manflows" / "web_search_cache.json")
_SEARCH_CACHE_TTL = 7 * 24 * 3600   # 7 天
_SEARCH_CACHE = None
_SEARCH_CACHE_LOCK = threading.Lock()


def _search_cache_load():
    global _SEARCH_CACHE
    if _SEARCH_CACHE is not None:
        return _SEARCH_CACHE
    cache = {}
    try:
        if os.path.isfile(_SEARCH_CACHE_FILE):
            with open(_SEARCH_CACHE_FILE, "r", encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict):
                cache = obj
    except Exception:
        cache = {}
    _SEARCH_CACHE = cache
    return cache


def _search_cache_save(cache):
    try:
        os.makedirs(os.path.dirname(_SEARCH_CACHE_FILE), exist_ok=True)
        with open(_SEARCH_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    except Exception:
        pass


def api_web_search(body):
    """公网搜索中转：前端传入 provider(key) + query，服务端代调豆包搜索/博查并返回统一结构。
       成功与空结果都缓存（TTL 7 天），避免同一部剧重复扣费。"""
    global _SSL_UNVERIFIED
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception as e:
        return _fail("请求体不是合法 JSON：%s" % _short(e))
    if not isinstance(data, dict):
        return _fail("请求体格式不正确")

    provider = str(data.get("provider") or "bocha").strip().lower()
    if provider not in ("doubao", "bocha"):
        provider = "doubao"
    pname = "豆包搜索" if provider == "doubao" else "博查"
    query = str(data.get("query") or "").strip()
    key = str(data.get("key") or "").strip()
    if not query:
        return _fail("缺少搜索关键词")
    if len(query) > 200:
        query = query[:200]
    if not key:
        return _fail("缺少" + pname + " API Key",
                     "请在创作台「公网搜索」设置里填入" + pname + " API Key（只存本机浏览器，不上传服务器）。")

    try:
        count = max(1, min(20, int(data.get("count") or 8)))
    except Exception:
        count = 8

    now = time.time()
    cache = _search_cache_load()
    ck = provider + "|" + query + "|" + str(count)
    with _SEARCH_CACHE_LOCK:
        hit = cache.get(ck)
        if (isinstance(hit, dict) and isinstance(hit.get("ts"), (int, float))
                and now - hit["ts"] < _SEARCH_CACHE_TTL and "results" in hit):
            return {"ok": True, "query": query, "results": hit["results"],
                    "cached": True, "provider": provider, "total": len(hit["results"])}

    if provider == "doubao":
        payload = json.dumps({"Query": query, "SearchType": "web", "Count": count,
                              "Filter": {"NeedContent": False, "NeedUrl": True},
                              "QueryControl": {"QueryRewrite": False}},
                             ensure_ascii=False).encode("utf-8")
        search_url = DOUBAO_SEARCH_URL
    else:
        payload = json.dumps({"query": query, "summary": True,
                              "freshness": "noLimit", "count": count},
                             ensure_ascii=False).encode("utf-8")
        search_url = BOCHA_SEARCH_URL
    headers = {"Content-Type": "application/json",
               "Authorization": "Bearer " + key,
               "User-Agent": UA_DESKTOP, "Accept": "*/*"}
    try:
        req = urllib.request.Request(search_url, data=payload,
                                     headers=headers, method="POST")
        try:
            resp = _build_opener(_SSL_UNVERIFIED).open(req, timeout=TIMEOUT_FETCH)
        except urllib.error.URLError as e:
            if not _SSL_UNVERIFIED and _is_cert_error(e):
                _SSL_UNVERIFIED = True
                resp = _build_opener(True).open(req, timeout=TIMEOUT_FETCH)
            else:
                raise
        raw = resp.read().decode("utf-8", "ignore")
        try:
            obj = json.loads(raw)
        except Exception:
            return _fail(pname + "返回的不是合法 JSON：%s" % raw[:200])
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            err_raw = e.read().decode("utf-8", "ignore")[:300]
        except Exception:
            err_raw = ""
        if provider == "doubao":
            if code in (401, 403):
                return _fail("豆包搜索 API Key 无效或未开通（HTTP %s）" % code,
                             "请确认是在火山引擎 search-infinity 控制台创建的【搜索专用】Key（不是方舟聊天 Key），复制完整后重试。")
            if code == 429:
                return _fail("豆包搜索免费额度已用完或被限流（HTTP 429）",
                             "每账号每月约 500 次免费，到 https://console.volcengine.com/search-infinity 查看用量，或开通按量/套餐。")
            return _fail("豆包搜索接口返回 HTTP %s" % code, err_raw[:200] or "请稍后重试。")
        if code == 403 or (code == 400 and "quota" in err_raw.lower()):
            return _fail("博查账户额度不足或套餐未开通（HTTP %s）" % code,
                         "Key 有效，但账户余额/套餐额度为 0。请到 https://open.bochaai.com 充值或开通套餐后重试。")
        if code in (401, 402):
            return _fail("博查 API Key 无效或不可用（HTTP %s）" % code,
                         "请检查 Key 是否复制完整，并到 https://open.bochaai.com 确认账户状态。")
        return _fail("博查搜索接口返回 HTTP %s" % code, err_raw[:200] or "请稍后重试。")
    except Exception as e:
        return _fail("连接" + pname + "失败：%s" % _short(e),
                     "请检查本机网络（如需代理请确认代理可用）。")

    if not isinstance(obj, dict):
        return _fail(pname + "返回格式异常")

    results = []
    if provider == "doubao":
        # 豆包：错误可能写在 HTTP 200 的 ResponseMetadata.Error 里，先检查
        meta = obj.get("ResponseMetadata") if isinstance(obj.get("ResponseMetadata"), dict) else {}
        err = meta.get("Error") if isinstance(meta.get("Error"), dict) else {}
        if err and err.get("Code"):
            code = str(err.get("Code"))
            msg = str(err.get("Message") or "")
            if "quota" in code.lower() or "limit" in msg.lower() or "429" in code:
                return _fail("豆包搜索免费额度已用完", "到火山引擎 search-infinity 控制台查看用量，或开通按量/套餐后重试。")
            return _fail("豆包搜索返回错误（%s）：%s" % (code, msg[:120]),
                         "请确认用的是搜索专用 Key 且账户已开通豆包搜索。")
        result = obj.get("Result") if isinstance(obj.get("Result"), dict) else {}
        vals = result.get("WebResults", []) if isinstance(result.get("WebResults"), list) else []
        for v in vals[:count]:
            if not isinstance(v, dict):
                continue
            results.append({
                "name": str(v.get("Title") or ""),
                "url": str(v.get("Url") or ""),
                "snippet": str(v.get("Snippet") or ""),
                "summary": str(v.get("Summary") or v.get("Snippet") or ""),
                "siteName": str(v.get("SiteName") or ""),
            })
    else:
        holder = obj.get("data") if isinstance(obj.get("data"), dict) else obj
        pages = holder.get("webPages", {}) if isinstance(holder, dict) else {}
        vals = pages.get("value", []) if isinstance(pages, dict) else []
        for v in vals[:count]:
            if not isinstance(v, dict):
                continue
            results.append({
                "name": str(v.get("name") or ""),
                "url": str(v.get("url") or ""),
                "snippet": str(v.get("snippet") or ""),
                "summary": str(v.get("summary") or ""),
                "siteName": str(v.get("siteName") or ""),
            })
    with _SEARCH_CACHE_LOCK:
        cache[ck] = {"ts": now, "results": results}
        _search_cache_save(cache)
    return {"ok": True, "query": query, "results": results,
            "cached": False, "provider": provider, "total": len(results)}


def api_ai_chat(body):
    """LLM 代理：浏览器把「算力总控」里已配置的 endpoint/model/key 随请求传给本机，
       由本机转发给 Claude / GPT 等模型，解决浏览器 CORS 并避免 Key 暴露给第三方页面。

       统一接收 OpenAI 格式的 tools/messages，自动适配 Anthropic /v1/messages；
       返回统一结构 {ok, content, tool_calls:[{id,type,function:{name,arguments}}], ...}，
       前端 Agent 循环只处理这一种格式。"""
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except Exception as e:
        return _fail("请求体不是合法 JSON：%s" % _short(e))
    if not isinstance(data, dict):
        return _fail("请求体格式不正确")

    endpoint = str(data.get("endpoint") or "").strip()
    model = str(data.get("model") or "").strip()
    key = str(data.get("key") or "").strip()
    messages = data.get("messages")
    tools = data.get("tools") or []
    if not endpoint or not model:
        return _fail("缺少接口地址或模型名", "请先在剪辑台「算力总控」配置接口地址与模型名")
    if not isinstance(messages, list) or not messages:
        return _fail("缺少 messages 数组")
    u = urlparse(endpoint)
    if u.scheme not in ("http", "https") or not u.netloc:
        return _fail("接口地址不是合法的 http(s) URL：%s" % endpoint[:120])
    if tools and not isinstance(tools, list):
        return _fail("tools 必须是数组")

    # 登记本次请求，供 /api/ai/cancel 精确掐断（jobId 为空则不登记，行为与旧版一致）
    job_id = str(data.get("jobId") or "").strip()
    job = None
    if job_id:
        job = {"event": threading.Event(), "resp": None, "ts": time.time(), "model": model}
        with _AI_JOBS_LOCK:
            _AI_JOBS[job_id] = job

    try:
        timeout = max(10, min(600, int(data.get("timeout") or TIMEOUT_AI)))
    except Exception:
        timeout = TIMEOUT_AI
    try:
        temp = float(data.get("temperature")) if data.get("temperature") is not None else 0.3
    except Exception:
        temp = 0.3
    try:
        max_tokens = int(data.get("maxTokens") or 4096)
    except Exception:
        max_tokens = 4096

    style = _ai_style(endpoint)
    if style == "anthropic":
        system, msgs = _anthropic_msgs(messages)
        payload = {"model": model, "messages": msgs,
                   "max_tokens": max_tokens, "temperature": temp}
        if system:
            payload["system"] = system
        at = []
        for t in tools:
            if not isinstance(t, dict):
                continue
            fn = t.get("function") if t.get("type") == "function" else t
            if not isinstance(fn, dict) or not fn.get("name"):
                continue
            at.append({"name": fn.get("name"), "description": fn.get("description") or "",
                       "input_schema": fn.get("parameters") or {"type": "object", "properties": {}}})
        if at:
            payload["tools"] = at
        headers = {"Content-Type": "application/json", "x-api-key": key,
                   "anthropic-version": "2023-06-01",
                   "User-Agent": UA_DESKTOP, "Accept": "*/*",
                   "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    else:
        payload = {"model": model, "messages": messages, "temperature": temp}
        if tools:
            payload["tools"] = tools
        payload[str(data.get("maxTokensField") or "max_tokens")] = max_tokens
        headers = {"Content-Type": "application/json",
                   "User-Agent": UA_DESKTOP, "Accept": "*/*",
                   "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
        if key:
            headers["Authorization"] = "Bearer " + key

    def _is_cancelled():
        return bool(job and job["event"].is_set())

    try:
        if _is_cancelled():
            return {"ok": False, "cancelled": True, "reason": "已停止"}
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            # 把响应对象 + 底层 socket 交给登记表：/api/ai/cancel 会 shutdown socket，
            # 使阻塞中的 read() 瞬间抛错，并让上游模型因连接断开而停止生成。
            if job:
                with _AI_JOBS_LOCK:
                    job["resp"] = r
                    job["sock"] = _upstream_socket(r)
            if _is_cancelled():
                try:
                    r.close()
                except Exception:
                    pass
                return {"ok": False, "cancelled": True, "reason": "已停止"}
            raw = r.read().decode("utf-8", "replace")   # 取消时这里会抛 OSError（连接被关闭）
        if _is_cancelled():
            return {"ok": False, "cancelled": True, "reason": "已停止"}
        j = json.loads(raw)
    except urllib.error.HTTPError as e:
        if _is_cancelled():
            return {"ok": False, "cancelled": True, "reason": "已停止"}
        detail = e.read().decode("utf-8", "replace")[:1200]
        return _fail("模型接口返回 HTTP %s：%s" % (e.code, detail[:600]))
    except Exception as e:
        if _is_cancelled():
            return {"ok": False, "cancelled": True, "reason": "已停止"}
        return _fail("调用模型接口失败：%s" % _short(e),
                     "请检查接口地址、模型名与 Key 是否正确，并确认本机网络可访问该地址")
    finally:
        if job:
            with _AI_JOBS_LOCK:
                if _AI_JOBS.get(job_id) is job:
                    _AI_JOBS.pop(job_id, None)

    content = ""
    tool_calls = []
    stop = ""
    if style == "anthropic":
        for b in (j.get("content") or []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                content += str(b.get("text") or "")
            elif b.get("type") == "tool_use":
                tool_calls.append({
                    "id": b.get("id") or uuid.uuid4().hex, "type": "function",
                    "function": {"name": b.get("name") or "",
                                 "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}})
        stop = j.get("stop_reason") or ""
    else:
        ch = (j.get("choices") or [{}])[0] if isinstance(j.get("choices"), list) else {}
        msg = ch.get("message") or ch.get("delta") or {}
        c = msg.get("content")
        if isinstance(c, list):
            content = "".join(str(x.get("text") or "") if isinstance(x, dict) else str(x) for x in c)
        else:
            content = str(c or "")
        if not content:
            content = str(j.get("output_text") or j.get("text") or "")
        for tc in (msg.get("tool_calls") or []):
            fn = tc.get("function") or {} if isinstance(tc, dict) else {}
            tool_calls.append({
                "id": tc.get("id") or uuid.uuid4().hex, "type": "function",
                "function": {"name": fn.get("name") or "", "arguments": fn.get("arguments") or "{}"}})
        stop = ch.get("finish_reason") or ""

    return {"ok": True, "content": content, "tool_calls": tool_calls,
            "stop_reason": stop, "style": style, "model": model,
            "usage": j.get("usage") or {}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ManflowsLocal/%s" % VERSION

    def _cors(self):
        origin = self.headers.get("Origin")
        return {
            "Access-Control-Allow-Origin": origin if origin else "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, Range, *",
            "Access-Control-Allow-Private-Network": "true",
            "Access-Control-Expose-Headers":
                "Content-Length, Content-Range, Accept-Ranges, Content-Disposition",
            "Vary": "Origin",
        }

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        for k, v in self._cors().items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _send_preflight(self):
        self.send_response(204)
        for k, v in self._cors().items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def _send_sse(self, endpoint, key, model, messages, temperature, top_p,
                  max_tokens, extra_fields, job_id):
        """SSE 流式转发 OpenAI 兼容模型：每收到上游一行就立刻写出，保留创作台实时吐字。
           同时把上游 socket/resp 登记到 _AI_JOBS，供 /api/ai/cancel shutdown 掐断——
           这是「中转插在链路里 + 本机回环断连」能让 Strata 立即停的关键。
           客户端断开（浏览器 abort）或 cancel 触发时，写 wfile 抛错 / readline 抛错，均安全收尾。"""
        job = None
        if job_id:
            job = {"event": threading.Event(), "resp": None, "sock": None,
                   "ts": time.time(), "model": model}
            with _AI_JOBS_LOCK:
                _AI_JOBS[job_id] = job
        req_headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if key:
            req_headers["Authorization"] = "Bearer " + key
        payload = {"model": model, "messages": messages, "temperature": temperature,
                   "top_p": top_p, "stream": True}
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if isinstance(extra_fields, dict):
            for k, v in extra_fields.items():
                if k not in payload:
                    payload[k] = v
        try:
            req = urllib.request.Request(
                endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=req_headers, method="POST")
            with urllib.request.urlopen(req, timeout=TIMEOUT_AI) as r:
                if job:
                    with _AI_JOBS_LOCK:
                        job["resp"] = r
                        job["sock"] = _upstream_socket(r)
                if job and job["event"].is_set():
                    return
                self.send_response(200)
                for k, v in self._cors().items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    if job and job["event"].is_set():
                        break
                    line = r.readline()          # cancel shutdown socket → 这里立即抛 OSError
                    if not line:
                        break
                    self.wfile.write(line)       # 逐行透传上游 SSE（data: {...}\n）
                    self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True         # 浏览器断开/cancel：正常收尾
        except Exception as e:
            try:
                self.wfile.write(("data: " + json.dumps(
                    {"error": {"message": _short(e)}}, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
            except Exception:
                pass
        finally:
            if job:
                with _AI_JOBS_LOCK:
                    if _AI_JOBS.get(job_id) is job:
                        _AI_JOBS.pop(job_id, None)

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            return b"", _fail("Content-Length 非法")
        if length <= 0:
            return b"", None
        if length > MAX_BODY:
            self.close_connection = True
            return b"", _fail(
                "请求体过大（约 %d MB），超过 %d MB 上限" %
                (length // (1024 * 1024), MAX_BODY // (1024 * 1024)),
                "请缩短片段或降低录制分辨率/码率后重试。")
        try:
            return self.rfile.read(length), None
        except Exception as e:
            return b"", _fail("读取请求体失败：%s" % _short(e))

    def _handle_media(self, u):
        u = (u or "").strip()
        if not u:
            self._send_json(_fail("缺少 u 参数", "用法：/api/media?u=<urlencoded 直链>"))
            return
        ok, why = is_allowed_target(u)
        if not ok:
            self._send_json(_fail("被代理地址不被允许：%s" % why,
                                  "仅允许公网 http/https 直链；禁止本机/内网/回环地址（防 SSRF 与自激）。"))
            return
        headers = {"User-Agent": UA_DESKTOP, "Accept": "*/*",
                   "Referer": _referer_for(u)}
        rng = self.headers.get("Range")
        if rng:
            headers["Range"] = rng
        try:
            resp = _open_url(u, headers=headers, timeout=TIMEOUT_MEDIA)
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                e.close()
            except Exception:
                pass
            if code in (401, 403):
                self._send_json(_fail(
                    "上游返回 HTTP %s，可能是防盗链（Referer/Cookie 校验）或直链已过期" % code,
                    "请重新解析获取新的直链，或把来源平台的分享链接粘贴进解析框重试。"))
            elif code == 404:
                self._send_json(_fail("上游返回 HTTP 404，媒体直链不存在或已失效",
                                      "请重新解析或粘贴有效的 .mp4/.mp3 直链。"))
            else:
                self._send_json(_fail("上游返回 HTTP %s，无法获取媒体" % code,
                                      "请检查直链是否有效，或稍后重试。"))
            return
        except Exception as e:
            self._send_json(_fail("连接上游媒体失败：%s" % _short(e),
                                  "可能是网络不通、超时或直链失效。"))
            return
        try:
            status = getattr(resp, "status", None) or resp.getcode() or 200
            if status >= 400:
                self._send_json(_fail("上游返回 HTTP %s" % status,
                                      "媒体直链可能已失效或存在防盗链。"))
                return
            ctype = _guess_content_type(u, resp.headers.get("Content-Type"))
            clen = resp.headers.get("Content-Length")
            crange = resp.headers.get("Content-Range")
            self.send_response(status)
            for k, v in self._cors().items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            if crange:
                self.send_header("Content-Range", crange)
            if clen:
                self.send_header("Content-Length", clen)
            else:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            written = 0
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
                written += len(chunk)
            if clen:
                try:
                    if written != int(clen):
                        self.close_connection = True
                except ValueError:
                    self.close_connection = True
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True  # 客户端断开，正常结束，不再写 JSON
        except Exception:
            self.close_connection = True  # 已经开始发送二进制流，避免再塞 JSON
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def do_OPTIONS(self):
        self._send_preflight()

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            path, q = parsed.path, parse_qs(parsed.query)
            if path == "/api/ping":
                self._send_json(api_ping())
            elif path == "/api/ffmpeg-install":
                self._send_json(api_ffmpeg_install())
            elif path == "/api/guide":
                self._send_json(api_guide())
            elif path == "/api/resolve":
                self._send_json(api_resolve(q.get("url", [""])[0]))
            elif path == "/api/media":
                self._handle_media(q.get("u", [""])[0])
            elif path == "/api/render/status":
                self._send_json(api_render_status(q.get("jobId", [""])[0]))
            elif path == "/":
                self._send_json({"ok": True, "service": "漫流 AI 剪辑台 · 本机服务",
                                 "version": VERSION, "port": PORT,
                                 "hint": "服务已就绪；可用接口见 /api/guide"})
            else:
                self._send_json(_fail("未知接口：%s" % path,
                                      "可用接口：/api/ping、/api/guide、/api/ffmpeg-install、"
                                      "/api/resolve、/api/media、/api/export、/api/probe、"
                                      "/api/transcribe、/api/silences、/api/render、/api/render/status、"
                                      "/api/burn-subtitles、/api/ai/chat"))
        except Exception as e:
            try:
                self._send_json(_fail("服务内部错误：%s" % _short(e),
                                      "请重启本服务后重试；若持续出现请把此信息反馈给开发者。"))
            except Exception:
                self.close_connection = True

    def do_POST(self):
        try:
            path = urlparse(self.path).path
            body, err = self._read_body()
            if err is not None:
                self._send_json(err)
                return
            if path == "/api/resolve":
                try:
                    data = json.loads(body.decode("utf-8")) if body else {}
                except Exception:
                    data = {}
                url = data.get("url", "") if isinstance(data, dict) else ""
                self._send_json(api_resolve(url))
            elif path == "/api/export":
                self._send_json(api_export(body))
            elif path == "/api/transcribe/file":
                # 二进制上传：原始媒体字节作为 body（不经 base64，避免大视频膨胀超限），
                # 参数走请求头。用 FFmpeg 抽轨，绕开浏览器 decodeAudioData 对某些视频解出静音的问题。
                try:
                    _h = self.headers
                    _data = {
                        "filename": urllib.parse.unquote(_h.get("X-Filename", "audio.mp4")),
                        "endpoint": _h.get("X-Endpoint", ""), "key": _h.get("X-Key", ""),
                        "model": _h.get("X-Model", "whisper-1"),
                        "language": _h.get("X-Language", "zh"),
                        "clipStart": _h.get("X-ClipStart", "0"),
                        "clipDuration": _h.get("X-ClipDuration", "0"),
                        "silenceDb": _h.get("X-SilenceDb", "-35"),
                        "silenceMin": _h.get("X-SilenceMin", "0.5"),
                        "keepPad": _h.get("X-KeepPad", "0.12"),
                        "__raw_media__": body,
                    }
                except Exception:
                    _data = {"__raw_media__": body}
                result = api_transcribe(None, raw_media=_data)
                self._send_json(result)
                return
            elif path == "/api/transcribe":
                result = api_transcribe(body)
                # 诊断日志：把本次转写的入参摘要与返回句数落到文件，便于定位「0 句」的真实原因
                try:
                    _d = json.loads(body.decode("utf-8")) if body else {}
                    sys.stderr.write("[ASR-LOG] name=%s alreadyWav=%s clipStart=%s clipDur=%s url=%s "
                                     "-> ok=%s asrOk=%s engine=%s segs=%s chunks=%s err=%s\n" % (
                        _d.get("filename"), _d.get("alreadyWav"), _d.get("clipStart"),
                        _d.get("clipDuration"), str(_d.get("url") or "")[:60],
                        result.get("ok"), result.get("asrOk"), result.get("engine"),
                        len(result.get("segments") or []), result.get("chunks"),
                        str(result.get("asrError") or "")[:120]))
                    sys.stderr.flush()
                except Exception:
                    pass
                self._send_json(result)
            elif path == "/api/silences":
                self._send_json(api_silences(body))
            elif path == "/api/probe":
                self._send_json(api_probe(body))
            elif path == "/api/render":
                self._send_json(api_render(body))
            elif path == "/api/burn-subtitles":
                self._send_json(api_burn_subtitles(body))
            elif path == "/api/ai/chat":
                self._send_json(api_ai_chat(body))
            elif path == "/api/ai/stream":
                # 自动化专用：SSE 流式透传 + jobId 登记，供 /api/ai/cancel 本机断连
                try:
                    d = json.loads(body.decode("utf-8")) if body else {}
                except Exception:
                    d = {}
                if not isinstance(d, dict):
                    d = {}
                self._send_sse(
                    str(d.get("endpoint") or "").strip() or STREAM_LOCAL_TARGET,
                    str(d.get("key") or "").strip(),
                    str(d.get("model") or "local").strip(),
                    d.get("messages") or [],
                    d.get("temperature") if d.get("temperature") is not None else 0.3,
                    d.get("top_p") if d.get("top_p") is not None else 1.0,
                    d.get("max_tokens"),
                    d.get("extra_fields"),
                    str(d.get("jobId") or "").strip())
            elif path == "/api/ai/cancel":
                self._send_json(api_ai_cancel(body))
            elif path == "/api/web-search":
                self._send_json(api_web_search(body))
            else:
                self._send_json(_fail("未知接口：%s" % path,
                                      "可用的 POST 接口：/api/resolve、/api/export、/api/probe、"
                                      "/api/transcribe、/api/silences、/api/render、/api/burn-subtitles、"
                                      "/api/ai/chat、/api/ai/cancel、/api/web-search"))
        except Exception as e:
            try:
                self._send_json(_fail("服务内部错误：%s" % _short(e),
                                      "请重启本服务后重试；若持续出现请把此信息反馈给开发者。"))
            except Exception:
                self.close_connection = True

    def log_message(self, fmt, *args):
        # 精简日志：只打印方法与去掉查询串的路径，避免刷屏与泄露直链
        try:
            path = (self.path or "").split("?", 1)[0]
            sys.stderr.write("%s %s %s\n" %
                             (self.log_date_time_string(), self.command, path))
        except Exception:
            pass


class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ----------------------------------------------------------------------------
# 启动
# ----------------------------------------------------------------------------
def main():
    info = detect_ffmpeg()
    print("=" * 62)
    print("  漫流 AI 剪辑台 · 本机服务  v%s" % VERSION)
    print("  平台：%s %s | Python %s" % (_plat(), _arch(), _python_ver()))
    print("  监听：http://127.0.0.1:%d  （仅本机回环，不对外网开放）" % PORT)
    if info["found"]:
        print("  FFmpeg：已就绪（%s）" % (info["version"] or info["path"]))
    else:
        print("  FFmpeg：未检测到 —— 点『导出成片』时会自动尝试安装")
        print("  安装指引：%s" % FFMPEG_GUIDE.get(_plat(), ""))
    print("  浏览器里点『导出成片』会自动探测本服务；保持此窗口开着")
    print("  停止服务：按 Ctrl+C 或关闭本窗口")
    print("=" * 62, flush=True)
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as e:
        print("")
        # 双保险：端口占用时先探测是否『本服务已在运行』，避免给用户误报启动失败
        already = False
        try:
            import urllib.request as _ur
            with _ur.urlopen("http://127.0.0.1:%d/api/ping" % PORT, timeout=2) as _r:
                _body = _r.read()
            already = (b'"ok": true' in _body) or (b'"ok":true' in _body)
        except Exception:
            pass
        if already:
            print("【本机服务已在运行】检测到 127.0.0.1:%d 上已有本服务在正常工作。" % PORT)
            print("  这通常是因为你之前启动的服务窗口仍在运行——无需重复启动。")
            print("  请直接回到剪辑台使用（功能一切正常）；若确实要重启，先关闭那个窗口再启动。")
            sys.exit(0)
        print("【启动失败】无法监听 127.0.0.1:%d，端口被其它程序占用（或没有权限）。" % PORT)
        print("  若某个『漫流本机服务』正在运行但探测异常，请先关闭它的窗口再重新启动。")
        print("  详细错误：%s" % _short(e))
        sys.exit(1)
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n本机服务已停止。")
    finally:
        try:
            server.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
