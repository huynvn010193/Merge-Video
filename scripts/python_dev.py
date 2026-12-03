"""Run the same WSGI functions used by Vercel, bound to loopback for development."""
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from api.health import app as health_app
from api.youtube import app as youtube_app
from lib.youtube_api import json_response


def app(environ, start_response):
    path = environ.get("PATH_INFO")
    if path == "/api/youtube":
        return youtube_app(environ, start_response)
    if path == "/api/health":
        return health_app(environ, start_response)
    return json_response(start_response, {"error": "Không tìm thấy API."}, 404)


class LocalServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


if __name__ == "__main__":
    with make_server("127.0.0.1", 4002, app, server_class=LocalServer) as server:
        print("Python API: http://127.0.0.1:4002/api/health", flush=True)
        server.serve_forever()
