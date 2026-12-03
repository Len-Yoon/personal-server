"""Private Prometheus endpoint for the read-only collection status."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from .ledger import _collection_status, _path


def metrics(now):
    status = _collection_status(_path(), now) or {}
    gauges = (
        ("trade_collection_last_apply_timestamp_seconds", "Last successful collection apply.", "last_success"),
        ("trade_collection_source_updated_timestamp_seconds", "Last observed MT4 file update.", "source_updated_at"),
    )
    lines = []
    for name, description, key in gauges:
        stamp = status.get(key)
        lines.extend((
            f"# HELP {name} {description} Zero means unknown.",
            f"# TYPE {name} gauge",
            f"{name} {int(stamp.timestamp()) if stamp is not None else 0}",
        ))
    return ("\n".join(lines) + "\n").encode("ascii")


class MetricsHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        body = metrics(datetime.now(timezone.utc))
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


if __name__ == "__main__":
    with HTTPServer(("0.0.0.0", 9102), MetricsHandler) as server:
        server.serve_forever()
