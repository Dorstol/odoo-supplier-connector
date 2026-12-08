"""Forward requests to the supplier API, but lose the answer to the first order.

The supplier has saved the order by then, and Odoo can't know: the worst moment for a connection to break.
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = sys.argv[1]


class LossyProxy(BaseHTTPRequestHandler):
    lost_answers = 0

    def forward(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))) or None
        headers = {name: self.headers[name] for name in ("Content-Type", "X-API-Key") if name in self.headers}
        request = urllib.request.Request(UPSTREAM + self.path, data=body, headers=headers, method=self.command)
        try:
            with urllib.request.urlopen(request) as response:
                status, answer = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, answer = error.code, error.read()
        if self.command == "POST" and self.path.endswith("/orders") and not LossyProxy.lost_answers:
            LossyProxy.lost_answers += 1
            self.log_message("lost the answer %s to %s", status, self.path)
            self.close_connection = True
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    do_GET = do_POST = forward


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8000), LossyProxy).serve_forever()
