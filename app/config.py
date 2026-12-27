import hmac
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from app.voice import VoiceConfig


def load_local_env():
    path = Path(__file__).resolve().parents[1] / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and name.strip().isidentifier():
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


load_local_env()


def _bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    return default if value is None else value.strip().lower() in {"1", "true", "yes", "on"}


def brand_rules():
    rules = json.loads(os.getenv("BRAND_RULES_JSON") or "{}")
    if not isinstance(rules, dict):
        raise ValueError("Expected a JSON object for brand rules")
    for policy in rules.values():
        if not isinstance(policy, dict) or policy.get("tone", "standard") not in ("standard", "formal"):
            raise ValueError("Invalid brand tone")
        for name, allowed in (("languages", {"en", "hi", "ta", "hinglish"}),
                              ("actions", {"reschedule", "address", "prepaid", "refusal"})):
            if name in policy and (not isinstance(policy[name], list) or not set(policy[name]) <= allowed):
                raise ValueError("Invalid brand languages or actions")
    return rules


@dataclass(frozen=True)
class Settings:
    voice: VoiceConfig | None = field(default_factory=VoiceConfig.from_env)
    pilot_cost_inr: float | None = float(os.environ["PILOT_COST_INR"]) if os.getenv("PILOT_COST_INR") else None
    brands: dict = field(default_factory=brand_rules)
    app_env: str = os.getenv("APP_ENV", "development")
    log_file: str = os.getenv("LOG_FILE") or "./logs/dellivery.log"
    log_level: str = os.getenv("LOG_LEVEL") or "INFO"
    database_path: str = os.getenv("DATABASE_PATH", "./data/dellivery.sqlite3")
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "").strip(), repr=False)
    eval_enabled: bool = _bool("EVAL_ENABLED", False)
    ops_api_token: str = field(default_factory=lambda: os.getenv("OPS_API_TOKEN", "").strip(), repr=False)
    reviewer_api_token: str = field(default_factory=lambda: os.getenv("REVIEWER_API_TOKEN", "").strip(), repr=False)
    public_chat_base_url: str = os.getenv("PUBLIC_CHAT_BASE_URL", "").strip().rstrip("/")
    tms_base_url: str = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
    tms_api_key: str = os.getenv("TMS_API_KEY", "")
    tms_auth_header: str = os.getenv("TMS_AUTH_HEADER", "Authorization")
    tms_auth_scheme: str = os.getenv("TMS_AUTH_SCHEME", "Bearer")
    tms_idempotency_header: str = os.getenv("TMS_IDEMPOTENCY_HEADER", "Idempotency-Key")
    tms_idempotency_confirmed: bool = _bool("TMS_IDEMPOTENCY_CONFIRMED", True)
    tms_openapi_path: str = os.getenv("TMS_OPENAPI_PATH", "/openapi.json")
    tms_shipment_route: str = os.getenv("TMS_SHIPMENT_ROUTE", "GET:/v1/shipments/{awb}")
    tms_ndr_route: str = os.getenv("TMS_NDR_ROUTE", "GET:/v1/ndr")
    tms_reschedule_route: str = os.getenv("TMS_RESCHEDULE_ROUTE", "POST:/v1/shipments/{awb}/reattempt")
    tms_address_route: str = os.getenv("TMS_ADDRESS_ROUTE", "POST:/v1/shipments/{awb}/address")
    tms_refusal_route: str = os.getenv("TMS_REFUSAL_ROUTE", "POST:/v1/shipments/{awb}/rto")
    tms_prepaid_route: str = os.getenv("TMS_PREPAID_ROUTE", "POST:/v1/shipments/{awb}/payment-mode")
    tms_opt_out_route: str = os.getenv("TMS_OPT_OUT_ROUTE", "POST:/v1/shipments/{awb}/opt-out")
    tms_pincode_route: str = os.getenv("TMS_PINCODE_ROUTE", "GET:/v1/pincodes/{pincode}")
    tms_sandbox_ndr_route: str = os.getenv("TMS_SANDBOX_NDR_ROUTE", "POST:/v1/sandbox/ndr")
    tms_ndr_page_size: int = max(1, min(50, int(os.getenv("TMS_NDR_PAGE_SIZE", "50"))))
    tms_rate_limit_per_minute: int = max(1, int(os.getenv("TMS_RATE_LIMIT_PER_MINUTE", "30")))
    tms_timeout_seconds: float = max(1.0, float(os.getenv("TMS_TIMEOUT_SECONDS", "12")))
    llm_base_url: str = os.getenv("LLM_BASE_URL", "").rstrip("/")
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "")
    reminder_after_seconds: int = max(1, int(os.getenv("REMINDER_AFTER_SECONDS", "86400")))
    ndr_poll_interval_seconds: int = max(0, int(os.getenv("NDR_POLL_INTERVAL_SECONDS", "300")))

    def __post_init__(self):
        if (self.ops_api_token and self.reviewer_api_token
                and hmac.compare_digest(self.ops_api_token.encode(), self.reviewer_api_token.encode())):
            raise ValueError("OPS_API_TOKEN and REVIEWER_API_TOKEN must be different")


settings = Settings()
