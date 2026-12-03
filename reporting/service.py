"""Run the reporting service against the lending snapshot API."""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock

from load_quarterly import connect, fetch_source_snapshot, load


def make_server(port, lending_url, warehouse, quarters, extract_token, run_token):
    loading = Lock()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data):
            body = json.dumps(data, default=str).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            supplied = self.headers.get('Authorization', '').encode()
            if hmac.compare_digest(supplied, f'Bearer {run_token}'.encode()):
                return True
            self.reply(401, {'error': {'code': 'NOT_AUTHENTICATED'}})
            return False

        def do_GET(self):
            if self.path == '/healthz':
                self.reply(200, {'service': 'reporting'})
            elif self.path == '/v1/quarters':
                if not self.authorized():
                    return
                try:
                    with connect('micro_lending_reporting', 'BI') as db, db.cursor() as cursor:
                        cursor.execute('SELECT * FROM PublishedQuarterly ORDER BY quarter')
                        columns = [column[0] for column in cursor.description]
                        report = [dict(zip(columns, row)) for row in cursor.fetchall()]
                except Exception as error:
                    logging.error('Published report unavailable (%s)', type(error).__name__)
                    self.reply(503, {'error': {'code': 'REPORT_UNAVAILABLE'}})
                    return
                self.reply(200, {'quarters': report})
            else:
                self.reply(404, {'error': {'code': 'NOT_FOUND'}})

        def do_POST(self):
            if self.path != '/v1/loads':
                self.reply(404, {'error': {'code': 'NOT_FOUND'}})
                return
            if not self.authorized():
                return
            if self.headers.get('Content-Length', '0') != '0' or self.headers.get('Transfer-Encoding'):
                self.reply(400, {'error': {'code': 'INVALID_INPUT'}})
                return
            if not loading.acquire(blocking=False):
                self.reply(409, {'error': {'code': 'LOAD_IN_PROGRESS'}})
                return
            try:
                load(warehouse, quarters,
                     get_snapshot=lambda: fetch_source_snapshot(lending_url, extract_token))
            except Exception as error:
                logging.error('Reporting load failed (%s)', type(error).__name__)
                self.reply(503, {'error': {'code': 'LOAD_FAILED'}})
                return
            finally:
                loading.release()
            self.reply(200, {'status': 'published'})

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8767)
    parser.add_argument('--lending-url', default='http://127.0.0.1:8765')
    parser.add_argument('--warehouse', type=Path, required=True)
    parser.add_argument('--quarters', nargs='+', required=True)
    args = parser.parse_args()
    if (str(args.warehouse) == ':memory:' or len(set(args.quarters)) != len(args.quarters)
            or any(not re.fullmatch(r'[1-9][0-9]{3}-Q[1-4]', q) for q in args.quarters)):
        parser.error('Provide a persistent warehouse file and unique YYYY-QN quarters')
    extract_token = os.environ.get('REPORTING_EXTRACT_TOKEN')
    run_token = os.environ.get('REPORTING_RUN_TOKEN')
    if not extract_token or not run_token or extract_token == run_token:
        parser.error('Configure separate REPORTING_EXTRACT_TOKEN and REPORTING_RUN_TOKEN secrets')
    with make_server(args.port, args.lending_url, args.warehouse, sorted(args.quarters),
                     extract_token, run_token) as server:
        server.serve_forever()
