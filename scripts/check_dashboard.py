"""Run the built console against synthetic browser fixtures with an installed Chromium browser."""
import os
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
CHECK = Path(__file__).with_name("dashboard_checks.js")


class Preview(SimpleHTTPRequestHandler):
    def __init__(self, *args):
        super().__init__(*args, directory=str(DIST))

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/preview/"):
            _, _, width, height, mode = self.path.split("/")
            if not width.isdecimal() or not height.isdecimal() or mode not in {"local", "public", "denied"}:
                return self.send_error(400)
            data = (f'<!doctype html><title>Running</title><iframe src="/?test={mode}" '
                    f'width="{width}" height="{height}" style="border:none"></iframe>').encode()
        elif self.path.startswith("/?test"):
            html = (DIST / "index.html").read_text(encoding="utf-8")
            script = CHECK.read_text(encoding="utf-8")
            data = html.replace("</head>", f"<script>{script}</script></head>").encode()
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    browser = os.getenv("CHROME_BIN") or shutil.which("chromium") or shutil.which("google-chrome")
    browser = browser or r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    if not Path(browser).is_file() or not (DIST / "index.html").is_file():
        raise SystemExit("Build frontend first and set CHROME_BIN to an installed Chromium browser.")
    with ThreadingHTTPServer(("127.0.0.1", 0), Preview) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for size, mode in [("1440,900", "local"), ("1024,768", "public"), ("390,844", "denied"), ("320,640", "local")]:
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
                    run = subprocess.run([
                        browser, "--headless", "--no-first-run", "--disable-background-networking",
                        "--disable-extensions", "--user-data-dir=" + profile, "--window-size=" + size,
                        "--virtual-time-budget=6000", "--dump-dom",
                        f"http://127.0.0.1:{server.server_port}/preview/{size.replace(',', '/')}/{mode}"
                    ], capture_output=True, timeout=40)
                    match = re.search(r'<title>([^<]+)</title>', run.stdout.decode(errors="replace"))
                    result = match[1] if match else "Browser did not render the test"
                    print(size, mode, result, flush=True)
                    if result != "PASS " + size.split(",")[0] + "px":
                        raise SystemExit(1)
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
