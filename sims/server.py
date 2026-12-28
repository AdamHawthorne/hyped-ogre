import hmac
import json
import os
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer


def simulate(data):
    request = {"baseRequest": data["profile"]}
    if "bags" in data:
        items = data["bags"]["items"]
        items = [item for item in items if item.get("id", 0) > 0]
        if not 1 <= len(items) <= 40:
            raise ValueError
        request["bulkSettings"] = {"items": items}
    result = subprocess.run(["/engine"], input=json.dumps(request).encode(),
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=100)
    if result.returncode == 4:
        return {"error": "Select fewer items or check for usable upgrades (1 to 200 combinations)."}
    result.check_returncode()
    out = json.loads(result.stdout)
    if "dps" in out:
        return out
    return {"dps": out["baseline"]["dpsMetrics"]["avg"],
            "sets": [{"dps": row["dpsMetrics"]["avg"], "items": row["gear"]["items"]}
                     for row in out["topResults"]]}


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def do_POST(self):
        if self.path != "/sim" or not hmac.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + os.environ["SIM_TOKEN"]):
            self.send_error(403)
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 524288:
                raise ValueError
            response = simulate(json.loads(self.rfile.read(size)))
        except subprocess.TimeoutExpired:
            response = {"error": "Timed out. Try fewer items."}
        except (ValueError, TypeError, KeyError, AttributeError, subprocess.CalledProcessError):
            response = {"error": "Check your single-target RaidSimRequest and bag export (up to 40 items)."}
        body = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if len(os.environ.get("SIM_TOKEN", "")) < 32:
        raise SystemExit("Set SIM_TOKEN")
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
