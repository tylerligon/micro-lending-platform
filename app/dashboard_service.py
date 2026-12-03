"""Serve the dashboard UI and forward its allowlisted API calls to lending."""
import argparse
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

GET_PATHS = {'/session'}
POST_PATHS = {'/login', '/logout', '/dashboard/summary', '/dashboard/requests',
              '/dashboard/loans', '/dashboard/funded-principal', '/dashboard/repayments'}


def make_server(port, lending_url):
    upstream = urlsplit(lending_url)
    if (upstream.scheme != 'http' or upstream.hostname not in ('127.0.0.1', 'localhost')
            or upstream.path not in ('', '/') or upstream.username or upstream.query or upstream.fragment):
        raise ValueError('Lending must be a local HTTP origin')
    page = Path(__file__).with_name('dashboard.html').read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data, content_type='application/json', cookie=None):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()
            self.wfile.write(data)

        def proxy(self):
            headers = {name: self.headers[name] for name in ('Cookie', 'X-CSRF-Token', 'Content-Type')
                       if name in self.headers}
            # Never rewrite a foreign origin into a trusted one.
            host = self.headers.get('Host')
            origin = self.headers.get('Origin')
            if origin and origin != f'http://{host}':
                self.reply(403, b'{"error":{"code":"INVALID_INPUT"}}')
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 <= length <= 8192 or self.headers.get('Transfer-Encoding'):
                    raise ValueError()
            except ValueError:
                self.reply(400, b'{"error":{"code":"INVALID_INPUT"}}')
                return
            body = self.rfile.read(length) if length else None
            connection = HTTPConnection(upstream.hostname, upstream.port, timeout=15)
            try:
                connection.request(self.command, self.path, body=body, headers=headers)
                response = connection.getresponse()
                result = response.read()
            except (OSError, HTTPException):
                self.reply(503, b'{"error":{"code":"LENDING_UNAVAILABLE"}}')
                return
            finally:
                connection.close()
            self.reply(response.status, result, response.getheader('Content-Type', 'application/json'),
                       response.getheader('Set-Cookie'))

        def do_GET(self):
            if self.path == '/healthz':
                self.reply(200, b'{"service":"dashboard"}')
            elif self.path in ('/', '/dashboard'):
                self.reply(200, page, 'text/html; charset=utf-8')
            elif self.path in GET_PATHS:
                self.proxy()
            else:
                self.reply(404, b'{"error":{"code":"NOT_FOUND"}}')

        def do_POST(self):
            if urlsplit(self.path).path in POST_PATHS and self.path.startswith('/'):
                self.proxy()
            else:
                self.reply(404, b'{"error":{"code":"NOT_FOUND"}}')

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--lending-url', default='http://127.0.0.1:8765')
    args = parser.parse_args()
    with make_server(args.port, args.lending_url) as server:
        server.serve_forever()
