"""Local preview server that never lets the browser cache, so replaced images and videos show up on reload.

    python -I tools/serve.py [port]      (default 8787, serves site/)
"""
import functools, http.server, os, sys

SITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'site')


class NoCache(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Cache-Control', 'no-store, must-revalidate')
        super().end_headers()


port = int(sys.argv[1]) if len(sys.argv) > 1 else 8787
http.server.ThreadingHTTPServer(('127.0.0.1', port), functools.partial(NoCache, directory=SITE)).serve_forever()
