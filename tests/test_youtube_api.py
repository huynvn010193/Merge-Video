import io
import json
import socket
import tempfile
import time
import unittest
import urllib.request
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch

from lib import youtube_api as api
from yt_dlp.YoutubeDL import YoutubeDL


VIDEO_ID = "jNQXAC9IVRw"
VIDEO_URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"
MEDIA_URL = "https://r1---sn-test.googlevideo.com/videoplayback?id=test"
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 40


def request(body, method="POST", content_type="application/json", length=None):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return {
        "REQUEST_METHOD": method, "CONTENT_TYPE": content_type,
        "CONTENT_LENGTH": str(len(data) if length is None else length),
        "wsgi.input": io.BytesIO(data),
    }


def call_app(environ, application=api.youtube_app):
    response = {}
    def start_response(status, headers):
        response["status"] = int(status.split()[0])
        response["headers"] = dict(headers)
    stream = application(environ, start_response)
    try:
        response["body"] = b"".join(stream)
    finally:
        if hasattr(stream, "close"):
            stream.close()
    return response


class URLSecurityTests(unittest.TestCase):
    def test_supported_video_links(self):
        for url in [VIDEO_URL, f"https://youtu.be/{VIDEO_ID}?si=test",
                    f"https://m.youtube.com/shorts/{VIDEO_ID}",
                    f"https://youtube.com/embed/{VIDEO_ID}",
                    f"https://www.youtube.com/live/{VIDEO_ID}"]:
            self.assertEqual(api.youtube_video_id(url), VIDEO_ID)
        self.assertEqual(api.youtube_video_id(VIDEO_URL + "&list=ignored"), VIDEO_ID)

    def test_timestamp_parameter_is_accepted(self):
        self.assertEqual(api.youtube_video_id(
            "https://www.youtube.com/watch?v=fqCDsNDaBvg&t=3s",
        ), "fqCDsNDaBvg")

    def test_rejected_network_logs_omit_signed_query_and_credentials(self):
        value = "https://untrusted.example/videoplayback?token=private-signature"
        with patch.object(api.LOGGER, "warning") as warning:
            with self.assertRaises(api.ImportRejected) as error:
                api.validate_network_url(value)
        self.assertIn("untrusted.example", str(error.exception))
        self.assertNotIn("private-signature", str(error.exception))
        self.assertNotIn("videoplayback", str(error.exception))
        logged = str(warning.call_args)
        self.assertIn("untrusted.example", logged)
        self.assertNotIn("private-signature", logged)
        self.assertNotIn("videoplayback", logged)

    def test_rejects_untrusted_inputs(self):
        for url in [None, "", f"https://youtube.com.evil.test/watch?v={VIDEO_ID}",
                    f"https://youtube.com@127.0.0.1/watch?v={VIDEO_ID}",
                    "file:///etc/passwd", "http://169.254.169.254/latest/meta-data",
                    "https://youtube.com/playlist?list=test", "https://youtu.be/bad",
                    f"https://youtube.com:444/watch?v={VIDEO_ID}"]:
            self.assertIsNone(api.youtube_video_id(url), url)

    def test_redirects_cannot_escape_allowed_network_hosts(self):
        handler = api.SafeRedirectHandler()
        original = urllib.request.Request(VIDEO_URL)
        for target in ["https://127.0.0.1/", "http://www.youtube.com/", "https://evil.test/",
                       "https://googlevideo.com.evil.test/", "https://user@www.youtube.com/"]:
            with self.assertRaises(api.ImportRejected):
                handler.redirect_request(original, None, 302, "Found", {}, target)

    def test_dns_rejects_private_and_mixed_answers(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))
        for address in ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fd00::1"]:
            private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
            with patch.object(api.socket, "getaddrinfo", return_value=[public, private]), \
                 patch.object(api.socket, "socket") as create_socket:
                with self.assertRaises(api.ImportRejected):
                    api.PinnedHTTPSConnection("www.youtube.com").connect()
                create_socket.assert_not_called()

    def test_dns_is_pinned_to_the_verified_address(self):
        address = ("8.8.8.8", 443)
        connection = api.PinnedHTTPSConnection("www.youtube.com")
        connection._context = Mock()
        connection_socket = Mock()
        with patch.object(api.socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", address),
        ]) as resolve, patch.object(api.socket, "socket", return_value=connection_socket):
            connection.connect()
        resolve.assert_called_once()
        connection_socket.connect.assert_called_once_with(address)
        connection._context.wrap_socket.assert_called_once_with(connection_socket, server_hostname="www.youtube.com")


class RequestAndLifecycleTests(unittest.TestCase):
    def test_json_validation(self):
        cases = [
            (request({}, method="GET"), 405),
            (request({}, content_type="text/plain"), 415),
            (request(b"{broken"), 400),
            (request({"url": "https://127.0.0.1"}), 400),
            (request({"url": VIDEO_URL}, length=api.REQUEST_MAX_BYTES + 1), 413),
            (request({"url": VIDEO_URL}, length=0), 411),
        ]
        with patch.object(api, "extract_video") as extract:
            for environ, status in cases:
                self.assertEqual(call_app(environ)["status"], status)
            extract.assert_not_called()

    def test_per_instance_lock(self):
        api.IMPORT_LOCK.acquire()
        try:
            response = call_app(request({"url": VIDEO_URL}))
            self.assertEqual(response["status"], 503)
            self.assertIn("error", json.loads(response["body"]))
        finally:
            api.IMPORT_LOCK.release()

    def test_error_releases_lock_and_removes_temporary_directory(self):
        directories = []
        def reject(url, deadline):
            raise api.ImportRejected("Lỗi thử nghiệm.", 422)
        original = tempfile.TemporaryDirectory
        def make_directory(*args, **kwargs):
            directory = original(*args, **kwargs)
            directories.append(Path(directory.name))
            return directory
        with patch.object(api.tempfile, "TemporaryDirectory", side_effect=make_directory), \
             patch.object(api, "extract_video", side_effect=reject):
            response = call_app(request({"url": VIDEO_URL}))
        self.assertEqual(response["status"], 422)
        self.assertFalse(api.IMPORT_LOCK.locked())
        self.assertTrue(all(not path.exists() for path in directories))

    def test_contract_and_stream_close_cleanup(self):
        directories = []
        def prepare(info, directory, deadline):
            directories.append(directory)
            output = directory / "source.mp4"
            output.write_bytes(MP4)
            return output
        with patch.object(api, "extract_video", return_value={"title": "Đoạn thử nghiệm"}), \
             patch.object(api, "prepare_video", side_effect=prepare):
            response = call_app(request({"url": VIDEO_URL}))
        self.assertEqual(response["status"], 200)
        self.assertEqual(response["headers"]["Content-Type"], "video/mp4")
        self.assertEqual(response["headers"]["Content-Length"], str(len(MP4)))
        self.assertIn("X-Video-Title", response["headers"])
        self.assertEqual(response["body"], MP4)
        self.assertFalse(api.IMPORT_LOCK.locked())
        self.assertFalse(directories[0].exists())

    def test_disconnect_before_first_chunk_cleans_up(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = tempfile.TemporaryDirectory(dir=parent)
            output = Path(directory.name) / "source.mp4"
            output.write_bytes(MP4)
            api.IMPORT_LOCK.acquire()
            stream = api.VideoStream(output, directory, time.monotonic() + 10)
            stream.close()
            stream.close()
            self.assertFalse(api.IMPORT_LOCK.locked())
            self.assertFalse(output.parent.exists())

    def test_timeout(self):
        with self.assertRaises(api.ImportRejected) as error:
            api.check_deadline(time.monotonic() - 1)
        self.assertEqual(error.exception.status, 504)

    def test_health(self):
        result = call_app(request({}, method="GET"), api.health_app)
        self.assertEqual(result["status"], 200)
        self.assertEqual(json.loads(result["body"])["runtime"], "python")

    def test_verification_preserves_error_contract_and_does_not_download(self):
        from yt_dlp.utils import DownloadError
        from yt_dlp.version import __version__
        for upstream in ("Sign in to confirm you're not a bot.", "Unusual traffic from your computer network."):
            with self.subTest(upstream=upstream), \
                 patch.object(YoutubeDL, "extract_info", side_effect=DownloadError(
                     upstream + " https://media.example/?token=private-signature",
                 )) as extract, patch.object(api, "prepare_video") as prepare, \
                 self.assertLogs(api.LOGGER, level="WARNING") as logs:
                response = call_app(request({"url": VIDEO_URL}))
            self.assertEqual(response["status"], 422)
            self.assertEqual(response["headers"]["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(response["headers"]["Cache-Control"], "no-store")
            data = json.loads(response["body"])
            self.assertEqual(set(data), {"error"})
            self.assertIn("xác minh", data["error"])
            self.assertIn("chọn tệp video", data["error"])
            self.assertNotIn("private-signature", data["error"])
            logged = " ".join(logs.output)
            self.assertIn(upstream, logged)
            self.assertIn(f"yt-dlp={__version__}", logged)
            self.assertIn("python=", logged)
            self.assertNotIn("private-signature", logged)
            extract.assert_called_once()
            prepare.assert_not_called()
            self.assertFalse(api.IMPORT_LOCK.locked())


class DownloadTests(unittest.TestCase):
    def response(self, body, length=None):
        response = io.BytesIO(body)
        response.headers = Message()
        response.headers["Content-Type"] = "video/mp4"
        if length is not None:
            response.headers["Content-Length"] = str(length)
        return response

    def test_actual_bytes_are_limited_without_content_length(self):
        opener = Mock()
        opener.open.return_value = self.response(MP4)
        with tempfile.TemporaryDirectory() as directory, patch.object(api, "safe_opener", return_value=opener):
            with self.assertRaises(api.ImportRejected) as error:
                api.download_source({"url": MEDIA_URL}, Path(directory) / "out.mp4", time.monotonic() + 10, 8)
        self.assertEqual(error.exception.status, 413)

    def test_oversized_header_is_rejected_before_reading(self):
        response = self.response(MP4, api.MAX_BYTES + 1)
        opener = Mock()
        opener.open.return_value = response
        with tempfile.TemporaryDirectory() as directory, patch.object(api, "safe_opener", return_value=opener):
            with self.assertRaises(api.ImportRejected) as error:
                api.download_source({"url": MEDIA_URL}, Path(directory) / "out.mp4", time.monotonic() + 10, api.MAX_BYTES)
        self.assertEqual(error.exception.status, 413)

    def test_incomplete_download_is_rejected(self):
        opener = Mock()
        opener.open.return_value = self.response(MP4, len(MP4) + 20)
        with tempfile.TemporaryDirectory() as directory, patch.object(api, "safe_opener", return_value=opener):
            with self.assertRaises(api.ImportRejected):
                api.download_source({"url": MEDIA_URL}, Path(directory) / "out.mp4", time.monotonic() + 10, api.MAX_BYTES)

    def test_successful_download(self):
        opener = Mock()
        opener.open.return_value = self.response(MP4, len(MP4))
        with tempfile.TemporaryDirectory() as directory, patch.object(api, "safe_opener", return_value=opener):
            output = Path(directory) / "out.mp4"
            count = api.download_source({"url": MEDIA_URL}, output, time.monotonic() + 10, api.MAX_BYTES)
            self.assertEqual(count, len(MP4))
            self.assertEqual(output.read_bytes(), MP4)


class MetadataAndMuxTests(unittest.TestCase):
    def info(self):
        return {
            "title": "Test", "ext": "mp4",
            "requested_formats": [
                {"url": MEDIA_URL, "ext": "mp4", "protocol": "https", "vcodec": "avc1.42001e",
                 "acodec": "none", "filesize": 10},
                {"url": MEDIA_URL, "ext": "m4a", "protocol": "https", "vcodec": "none",
                 "acodec": "mp4a.40.2", "filesize": 10},
            ],
        }

    def test_upstream_errors_are_classified_without_signed_urls(self):
        from yt_dlp.utils import DownloadError
        cases = [
            ("Sign in to confirm you're not a bot", "xác minh người dùng"),
            ("Sign in to confirm your age", "độ tuổi"),
            ("This video is private", "riêng tư"),
            ("Video not available in your country", "khu vực"),
            ("HTTP Error 429: Too Many Requests", "giới hạn số lượt"),
            ("HTTP Error 403: Forbidden", "HTTP 403"),
        ]
        for upstream, expected in cases:
            with self.subTest(upstream=upstream), patch.object(api.LOGGER, "warning") as warning, \
                 patch.object(YoutubeDL, "extract_info", side_effect=DownloadError(
                     upstream + " https://media.example/?token=private-signature",
                 )):
                with self.assertRaises(api.ImportRejected) as error:
                    api.extract_video(VIDEO_URL, time.monotonic() + 10)
                self.assertIn(expected, str(error.exception))
                self.assertNotIn("private-signature", str(error.exception))
                self.assertIn(upstream, str(warning.call_args))
                self.assertNotIn("private-signature", str(warning.call_args))

    def test_live_stream_is_rejected(self):
        info = self.info()
        info["is_live"] = True
        with patch.object(YoutubeDL, "extract_info", return_value=info):
            with self.assertRaises(api.ImportRejected):
                api.extract_video(VIDEO_URL, time.monotonic() + 10)

    def test_total_format_size_is_checked_before_download(self):
        info = self.info()
        info["requested_formats"][0]["filesize"] = api.MAX_BYTES
        with patch.object(YoutubeDL, "extract_info", return_value=info):
            with self.assertRaises(api.ImportRejected) as error:
                api.extract_video(VIDEO_URL, time.monotonic() + 10)
        self.assertEqual(error.exception.status, 413)

    def test_extractor_cannot_return_a_private_media_url(self):
        info = self.info()
        info["requested_formats"][0]["url"] = "https://127.0.0.1/secret"
        with patch.object(YoutubeDL, "extract_info", return_value=info):
            with self.assertRaises(api.ImportRejected):
                api.extract_video(VIDEO_URL, time.monotonic() + 10)

    def test_split_audio_video_mux_without_subprocess(self):
        import av
        import shutil
        import subprocess
        from fractions import Fraction

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video_path, audio_path = root / "fixture-video.mp4", root / "fixture-audio.m4a"
            with av.open(str(video_path), "w") as container:
                stream = container.add_stream("libx264", rate=30)
                stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
                for index in range(20):
                    frame = av.VideoFrame(64, 64, "yuv420p")
                    for plane in frame.planes:
                        plane.update(bytes([128]) * plane.buffer_size)
                    frame.pts, frame.time_base = index, Fraction(1, 30)
                    for packet in stream.encode(frame):
                        container.mux(packet)
                for packet in stream.encode():
                    container.mux(packet)
            with av.open(str(audio_path), "w", format="mp4") as container:
                stream = container.add_stream("aac", rate=48000)
                stream.layout = "stereo"
                for index in range(32):
                    frame = av.AudioFrame(format="fltp", layout="stereo", samples=1024)
                    for plane in frame.planes:
                        plane.update(bytes(plane.buffer_size))
                    frame.sample_rate = 48000
                    frame.pts, frame.time_base = index * 1024, Fraction(1, 48000)
                    for packet in stream.encode(frame):
                        container.mux(packet)
                for packet in stream.encode():
                    container.mux(packet)
            paths = iter([video_path, audio_path])
            def download(info, output, deadline, remaining_bytes):
                source = next(paths)
                shutil.copyfile(source, output)
                return source.stat().st_size
            with patch.object(api, "download_source", side_effect=download), \
                 patch.object(subprocess, "Popen", side_effect=AssertionError("Subprocess forbidden")):
                output = api.prepare_video(self.info(), root, time.monotonic() + 10)
            with av.open(str(output)) as container:
                self.assertEqual([stream.codec_context.name for stream in container.streams], ["h264", "aac"])
                self.assertGreater(container.duration, 600000)
                self.assertEqual(sum(1 for _ in container.decode(video=0)), 20)
            self.assertFalse((root / "stream-0.mp4").exists())
            self.assertFalse((root / "stream-1.mp4").exists())


if __name__ == "__main__":
    unittest.main()
