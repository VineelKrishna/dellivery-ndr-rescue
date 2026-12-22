import io
import json
import logging
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from app.logging_setup import configure_logging


class LoggingTests(unittest.TestCase):
    def test_file_logging_and_rotation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "logs" / "server.log"
            logger = logging.getLogger("test-server")
            console = io.StringIO()
            try:
                with redirect_stderr(console):
                    configure_logging(logger, path)
                    logger.info({"event": "server_started"})
                    configure_logging(logger, path, "warning")
                    logger.info({"event": "ignored"})
                    logger.warning({"event": "tms_poll_failed"})
                    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
                    self.assertEqual(["server_started", "tms_poll_failed"], [row["event"] for row in rows])
                    self.assertEqual("WARNING", rows[1]["level"])
                    self.assertIn("timestamp", rows[0])
                    logger.handlers[0].maxBytes = 1
                    for n in range(7):
                        logger.error({"event": "request_failed", "index": n})
                    self.assertEqual(5, len(list(path.parent.glob("server.log.*"))))
                    self.assertEqual(6, json.loads(path.read_text(encoding="utf-8"))["index"])
                    self.assertEqual(5, json.loads((path.parent / "server.log.1").read_text(encoding="utf-8"))["index"])
                self.assertEqual("", console.getvalue())
            finally:
                for handler in logger.handlers[:]:
                    logger.removeHandler(handler)
                    handler.close()
