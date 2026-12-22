import json
import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path


class EventFormatter(logging.Formatter):
    def format(self, record):
        timestamp = datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="seconds")
        fields = record.msg if isinstance(record.msg, dict) else {"event": record.getMessage()}
        return json.dumps({"timestamp": timestamp, "level": record.levelname, **fields}, ensure_ascii=False)


def configure_logging(logger, filename, level="INFO"):
    path = Path(filename).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    logger.setLevel(level.upper())
    logger.propagate = False
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    handler.setFormatter(EventFormatter())
    logger.addHandler(handler)
