"""Native WSGI YouTube API shared by Vercel Functions and the local HTTP server."""
import http.client
import heapq
from functools import partial
import ipaddress
import json
import logging
import math
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from pathlib import Path

CONFIG = json.loads((Path(__file__).resolve().parent.parent / "youtube.config.json").read_text())
MAX_BYTES = CONFIG["maxBytes"]
MAX_HEIGHT = CONFIG["maxHeight"]
TIMEOUT_SECONDS = CONFIG["timeoutSeconds"]
REQUEST_MAX_BYTES = CONFIG["requestMaxBytes"]
CHUNK_BYTES = 64 * 1024
IMPORT_LOCK = threading.Lock()
NETWORK_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "googlevideo.com",
                 "ytimg.com", "youtubei.googleapis.com", "jnn-pa.googleapis.com")
LOGGER = logging.getLogger(__name__)


class ImportRejected(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def check_deadline(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ImportRejected("Tải YouTube quá lâu. Hãy chọn video ngắn hơn hoặc thử lại.", 504)
    return min(15, remaining)


def youtube_video_id(value):
    if not isinstance(value, str) or len(value) > REQUEST_MAX_BYTES:
        return None
    try:
        url = urllib.parse.urlsplit(value.strip())
        if url.scheme not in ("http", "https") or url.username or url.password or url.port:
            return None
        host = url.hostname
        video_id = None
        if host in ("youtu.be", "www.youtu.be"):
            video_id = url.path[1:]
        elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
            if url.path == "/watch":
                video_id = urllib.parse.parse_qs(url.query).get("v", [None])[0]
            else:
                match = re.fullmatch(r"/(?:shorts|embed|live)/([^/]+)/?", url.path)
                video_id = match.group(1) if match else None
        return video_id if video_id and re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id) else None
    except ValueError:
        return None


def validate_network_url(value):
    scheme, host, port, reason = "", "", None, "malformed"
    try:
        url = urllib.parse.urlsplit(value)
        scheme, host = url.scheme, url.hostname or ""
        port = url.port
        allowed = any(host == item or host.endswith("." + item) for item in NETWORK_HOSTS)
        if url.scheme != "https":
            reason = "scheme"
        elif url.username or url.password:
            reason = "credentials"
        elif port not in (None, 443):
            reason = "port"
        elif not allowed:
            reason = "hostname"
        elif any(ord(character) < 32 for character in value):
            reason = "control characters"
        else:
            return url
    except (ValueError, TypeError):
        pass
    # Hostname and reason are sufficient for diagnostics. Signed query strings stay private.
    LOGGER.warning("YouTube network URL rejected: reason=%s scheme=%r hostname=%r port=%r",
                   reason, scheme[:16], host[:253], port)
    raise ImportRejected(
        f"Địa chỉ tải do YouTube trả về chưa được máy chủ hỗ trợ ({scheme[:16]}://{host[:253]}). Vui lòng thử video khác.", 400,
    )


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, deadline=None, **kwargs):
        self.deadline = deadline
        super().__init__(*args, **kwargs)

    def connect(self):
        # Resolve once and connect to those exact addresses to prevent DNS rebinding.
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ImportRejected("Địa chỉ mạng nội bộ bị từ chối.", 400)
        last_error = None
        for family, kind, protocol, _, address in addresses:
            timeout = check_deadline(self.deadline) if self.deadline is not None else self.timeout
            connection = socket.socket(family, kind, protocol)
            try:
                connection.settimeout(timeout)
                connection.connect(address)
                self.sock = self._context.wrap_socket(connection, server_hostname=self.host)
                return
            except OSError as error:
                connection.close()
                last_error = error
        raise last_error or OSError("No public address reachable")


class SafeHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context, deadline):
        super().__init__(context=context)
        self.deadline = deadline

    def https_open(self, request):
        validate_network_url(request.full_url)
        return self.do_open(partial(PinnedHTTPSConnection, deadline=self.deadline), request, context=self._context)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = 5
    max_repeats = 2

    def redirect_request(self, request, response, code, message, headers, new_url):
        try:
            validate_network_url(new_url)
        except ImportRejected:
            if response is not None:
                response.close()
            raise
        return super().redirect_request(request, response, code, message, headers, new_url)


def safe_opener(cookiejar=None, deadline=None):
    import certifi
    handlers = [
        urllib.request.ProxyHandler({}),
        SafeHTTPSHandler(context=ssl.create_default_context(cafile=certifi.where()), deadline=deadline),
        SafeRedirectHandler(),
    ]
    if cookiejar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(cookiejar))
    return urllib.request.build_opener(*handlers)


class BoundedMetadata:
    """Bound metadata reads as well as media downloads."""
    def __init__(self, response, deadline):
        self.response = response
        self.deadline = deadline
        self.remaining = 8 * 1024 * 1024

    @property
    def closed(self):
        return self.response.closed

    def readable(self):
        return True

    def read(self, amount=None):
        check_deadline(self.deadline)
        requested = self.remaining + 1 if amount is None or amount < 0 else min(amount, self.remaining + 1)
        data = self.response.read(requested)
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ImportRejected("Thông tin video vượt quá giới hạn xử lý.", 413)
        return data

    def close(self):
        self.response.close()


class QuietLogger:
    def debug(self, message):
        pass

    def warning(self, message):
        pass

    def error(self, message):
        # yt-dlp errors may contain temporary media URLs. Return a safe message below.
        pass


def extract_video(url, deadline):
    from yt_dlp import YoutubeDL
    from yt_dlp.networking import Request, Response
    from yt_dlp.networking.exceptions import HTTPError, TransportError
    from yt_dlp.utils import DownloadError
    from yt_dlp.version import __version__

    class SafeYoutubeDL(YoutubeDL):
        def urlopen(self, request):
            if isinstance(request, str):
                request = Request(request)
            validate_network_url(request.url)
            headers = dict(self.params.get("http_headers", {}))
            headers.update(request.headers)
            headers["Accept-Encoding"] = "identity"
            native_request = urllib.request.Request(
                request.url, data=request.data, headers=headers, method=request.method,
            )
            try:
                response = self.safe_http.open(native_request, timeout=check_deadline(deadline))
            except urllib.error.HTTPError as error:
                raise HTTPError(Response(error, error.url, error.headers, error.code)) from None
            except (OSError, urllib.error.URLError) as error:
                raise TransportError(cause=error) from None
            return Response(BoundedMetadata(response, deadline), response.url, response.headers, response.status)

    options = {
        "quiet": True, "noprogress": True, "logger": QuietLogger(),
        "noplaylist": True, "cachedir": False, "skip_download": True,
        "socket_timeout": 15, "retries": 0, "extractor_retries": 0,
        "js_runtimes": {}, "remote_components": set(),
        "format": (
            f"bv[ext=mp4][vcodec^=avc1][protocol=https][height<={MAX_HEIGHT}]"
            "+ba[ext=m4a][protocol=https]/"
            f"b[ext=mp4][vcodec^=avc1][acodec!=none][protocol=https][height<={MAX_HEIGHT}]"
        ),
    }
    try:
        with SafeYoutubeDL(options) as downloader:
            downloader.safe_http = safe_opener(downloader.cookiejar, deadline)
            info = downloader.extract_info(url, download=False, ie_key="Youtube")
    except DownloadError as error:
        check_deadline(deadline)
        detail = re.sub(r"https?://\S+", "[URL removed]", str(error), flags=re.IGNORECASE)
        LOGGER.warning("yt-dlp extraction failed (yt-dlp=%s python=%s): %s",
                       __version__, sys.version.split()[0], detail.replace("\n", " ")[:1200])
        if "Requested format is not available" in str(error):
            raise ImportRejected("Video này không có luồng H.264/AAC phù hợp. Hãy chọn video khác hoặc tải tệp từ máy.") from None
        message = str(error).lower()
        reasons = [
            (("not a bot", "unusual traffic"), "YouTube yêu cầu xác minh người dùng đối với kết nối từ máy chủ nên chưa thể tải video này. Hãy chọn tệp video có sẵn trên máy để tiếp tục cắt."),
            (("confirm your age", "age-restricted"), "YouTube yêu cầu xác minh độ tuổi để tải video này."),
            (("this video is private", "private video"), "Video YouTube này là riêng tư và yêu cầu quyền truy cập."),
            (("not available in your country", "not made this video available in your country"), "Video YouTube này bị giới hạn tại khu vực của máy chủ."),
            (("http error 429", "too many requests"), "YouTube đang giới hạn số lượt tải từ máy chủ. Vui lòng thử lại sau."),
            (("http error 403", "403 forbidden"), "YouTube từ chối quyền tải video từ máy chủ hiện tại (HTTP 403)."),
        ]
        for patterns, description in reasons:
            if any(pattern in message for pattern in patterns):
                raise ImportRejected(description) from None
        raise ImportRejected("Không lấy được video. YouTube có thể yêu cầu đăng nhập, chặn IP máy chủ hoặc giới hạn truy cập.") from None

    check_deadline(deadline)
    if not info or info.get("_type") in ("playlist", "multi_video"):
        raise ImportRejected("Hãy chọn một video YouTube hợp lệ.", 400)
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise ImportRejected("Hãy chọn video đã đăng hoàn tất để cắt.")
    selected = info.get("requested_formats") or [info]
    if (len(selected) not in (1, 2)
            or not any(str(stream.get("vcodec", "")).startswith("avc1") for stream in selected)
            or not any(str(stream.get("acodec", "")).startswith("mp4a") for stream in selected)):
        raise ImportRejected("Video không có luồng H.264/AAC phù hợp.")
    expected_size = 0
    for stream in selected:
        if stream.get("ext") not in ("mp4", "m4a") or stream.get("protocol") != "https":
            raise ImportRejected("Định dạng video không phù hợp. Hãy chọn video khác.")
        validate_network_url(stream.get("url", ""))
        size = stream.get("filesize") or stream.get("filesize_approx") or 0
        if not isinstance(size, (int, float)) or not math.isfinite(size) or size < 0:
            raise ImportRejected("Dung lượng video không hợp lệ.")
        expected_size += size
    if expected_size > MAX_BYTES:
        raise ImportRejected(f"Video YouTube vượt quá {MAX_BYTES // (1024 * 1024)} MB.", 413)
    return info


def download_source(info, output, deadline, remaining_bytes):
    url = info["url"]
    validate_network_url(url)
    headers = dict(info.get("http_headers") or {})
    # Never forward extractor-supplied Host/auth/proxy headers to media requests.
    headers = {key: value for key, value in headers.items()
               if key.lower() in ("user-agent", "accept", "accept-language", "referer", "origin")}
    headers["Accept-Encoding"] = "identity"
    request = urllib.request.Request(url, headers=headers)
    with safe_opener(deadline=deadline).open(request, timeout=check_deadline(deadline)) as response:
        if response.headers.get_content_type() not in ("video/mp4", "audio/mp4", "application/octet-stream"):
            raise ImportRejected("YouTube không trả về video MP4 hợp lệ.")
        expected = response.headers.get("Content-Length")
        expected = int(expected) if expected is not None else None
        if expected is not None and (expected <= 0 or expected > remaining_bytes):
            raise ImportRejected(f"Video YouTube vượt quá {MAX_BYTES // (1024 * 1024)} MB.", 413)
        received = 0
        with output.open("wb") as destination:
            while True:
                check_deadline(deadline)
                chunk = response.read(CHUNK_BYTES)
                if not chunk:
                    break
                received += len(chunk)
                if received > remaining_bytes:
                    raise ImportRejected(f"Video YouTube vượt quá {MAX_BYTES // (1024 * 1024)} MB.", 413)
                destination.write(chunk)
        if not received or (expected is not None and received != expected):
            raise ImportRejected("Video tải chưa hoàn tất. Vui lòng thử lại.")
    with output.open("rb") as source:
        if source.read(12)[4:8] != b"ftyp":
            raise ImportRejected("YouTube không trả về tệp MP4 hợp lệ.")
    return received


def prepare_video(info, directory, deadline):
    selected = info.get("requested_formats") or [info]
    output = directory / "source.mp4"
    downloaded = 0
    inputs = []
    for index, stream in enumerate(selected):
        path = directory / f"stream-{index}.mp4"
        downloaded += download_source(stream, path, deadline, MAX_BYTES - downloaded)
        inputs.append(path)
    if len(inputs) == 1:
        inputs[0].rename(output)
        return output

    import av

    def packets(container, stream):
        for packet in container.demux(stream):
            check_deadline(deadline)
            if packet.size:
                yield packet

    # Copy compressed packets in timestamp order, keeping muxing memory bounded.
    with ExitStack() as stack:
        sources = [stack.enter_context(av.open(str(path), format="mp4", options={"protocol_whitelist": "file"}))
                   for path in inputs]
        target = stack.enter_context(av.open(str(output), "w", format="mp4", options={"movflags": "+faststart"}))
        streams = [sources[0].streams.video[0], sources[1].streams.audio[0]]
        target_streams = {stream.type: target.add_stream_from_template(stream) for stream in streams}
        packet_lists = [packets(container, stream) for container, stream in zip(sources, streams)]
        for packet in heapq.merge(*packet_lists, key=lambda item: (item.dts if item.dts is not None else item.pts or 0) * item.time_base):
            packet.stream = target_streams[packet.stream.type]
            target.mux(packet)
            if output.stat().st_size > MAX_BYTES:
                raise ImportRejected(f"Video YouTube vượt quá {MAX_BYTES // (1024 * 1024)} MB.", 413)
    if output.stat().st_size > MAX_BYTES:
        raise ImportRejected(f"Video YouTube vượt quá {MAX_BYTES // (1024 * 1024)} MB.", 413)
    for path in inputs:
        path.unlink()
    return output


class VideoStream:
    def __init__(self, output, directory, deadline):
        self.output = output
        self.directory = directory
        self.deadline = deadline
        self.source = None
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise StopIteration
        try:
            check_deadline(self.deadline)
            if self.source is None:
                self.source = self.output.open("rb")
            chunk = self.source.read(CHUNK_BYTES)
            if not chunk:
                self.close()
                raise StopIteration
            return chunk
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.source is not None:
                self.source.close()
            self.directory.cleanup()
        finally:
            IMPORT_LOCK.release()


def json_response(start_response, data, status=200):
    from http import HTTPStatus
    body = json.dumps(data, ensure_ascii=True).encode()
    start_response(f"{status} {HTTPStatus(status).phrase}", [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
    ])
    return [body]


def youtube_app(environ, start_response):
    deadline = time.monotonic() + TIMEOUT_SECONDS
    if environ.get("REQUEST_METHOD") != "POST":
        return json_response(start_response, {"error": "Hãy gửi yêu cầu POST."}, 405)
    if environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json":
        return json_response(start_response, {"error": "Yêu cầu phải dùng JSON."}, 415)
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
        if length <= 0:
            raise ImportRejected("Thiếu độ dài dữ liệu JSON.", 411)
        if length > REQUEST_MAX_BYTES:
            raise ImportRejected("Link quá dài.", 413)
        body = json.loads(environ["wsgi.input"].read(length))
        video_id = youtube_video_id(body.get("url")) if isinstance(body, dict) else None
        if not video_id:
            raise ImportRejected("Hãy nhập link video YouTube hoặc Shorts hợp lệ.", 400)
    except (ValueError, UnicodeError):
        return json_response(start_response, {"error": "Dữ liệu JSON không hợp lệ."}, 400)
    except ImportRejected as error:
        return json_response(start_response, {"error": str(error)}, error.status)
    if not IMPORT_LOCK.acquire(blocking=False):
        return json_response(start_response, {"error": "Đang tải một video YouTube. Vui lòng thử lại sau."}, 503)
    directory = None
    handed_off = False
    try:
        directory = tempfile.TemporaryDirectory(prefix="clipjoin-youtube-")
        info = extract_video(f"https://www.youtube.com/watch?v={video_id}", deadline)
        output = prepare_video(info, Path(directory.name), deadline)
        check_deadline(deadline)
        from urllib.parse import quote
        start_response("200 OK", [
            ("Content-Type", "video/mp4"), ("Content-Length", str(output.stat().st_size)),
            ("Content-Disposition", 'attachment; filename="youtube.mp4"'),
            ("X-Video-Title", quote(str(info.get("title") or "YouTube video")[:200], safe="")),
            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
        ])
        response = VideoStream(output, directory, deadline)
        handed_off = True
        return response
    except ImportError:
        return json_response(start_response, {"error": "Python API cần cài các gói trong requirements.txt."}, 503)
    except Exception as error:
        if isinstance(error, ImportRejected):
            return json_response(start_response, {"error": str(error)}, error.status)
        if isinstance(error, (TimeoutError, socket.timeout)) or time.monotonic() >= deadline:
            return json_response(start_response, {"error": "Tải YouTube quá lâu. Vui lòng thử lại."}, 504)
        LOGGER.warning("YouTube import failed (%s)", type(error).__name__)
        return json_response(start_response, {"error": "Không tải được video YouTube. Vui lòng thử lại."}, 502)
    finally:
        if not handed_off:
            try:
                if directory is not None:
                    directory.cleanup()
            finally:
                IMPORT_LOCK.release()


def health_app(environ, start_response):
    if environ.get("REQUEST_METHOD") != "GET":
        return json_response(start_response, {"error": "Hãy gửi yêu cầu GET."}, 405)
    try:
        import certifi
        import av
        from yt_dlp.version import __version__
        available = bool(Path(certifi.where()).is_file())
    except ImportError:
        __version__ = None
        available = False
    return json_response(start_response, {
        "status": "ok" if available else "error",
        "runtime": "python", "python": sys.version.split()[0], "ytDlp": __version__,
        "limits": CONFIG, "muxer": "pyav",
    }, 200 if available else 503)
