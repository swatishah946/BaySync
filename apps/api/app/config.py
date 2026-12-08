from __future__ import annotations

import os
from functools import lru_cache


def _bool(v: str | None, default: bool) -> bool:
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


class Settings:
    def __init__(self):
        self.env = os.getenv("APP_ENV", "development")
        self.database_url = os.getenv("DATABASE_URL", "postgresql+psycopg://tek:tek@localhost:5432/tekqubit")
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.jwt_secret = os.getenv("JWT_SECRET", "dev-only-change-me-0123456789abcdef")
        self.jwt_ttl_minutes = int(os.getenv("JWT_TTL_MINUTES", "480"))
        self.login_max_failures = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
        self.login_lockout_minutes = int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15"))
        # One product mode: the platform always runs on real server time. TQ_TEST_CLOCK is a hook for the automated
        # test harness only (pytest / e2e); it is refused in production and has no UI.
        self.test_clock = _bool(os.getenv("TQ_TEST_CLOCK"), False)
        self.offer_hold_minutes = int(os.getenv("OFFER_HOLD_MINUTES", "120"))
        self.handover_min = int(os.getenv("HANDOVER_MIN", "5"))
        self.auto_apply_default = _bool(os.getenv("AUTO_APPLY_LOW_RISK"), False)
        self.timezone_default = os.getenv("DEALERSHIP_TIMEZONE", "Asia/Kolkata")
        # AI: Gemini Developer API (backend only; the key never reaches the browser, logs or the ZIP)
        self.ai_api_key = os.getenv("GEMINI_API_KEY") or None
        self.ai_provider = os.getenv("AI_PROVIDER", "gemini" if self.ai_api_key else "none").lower()
        self.ai_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        self.ai_vision_model = os.getenv("GEMINI_VISION_MODEL", "") or self.ai_model
        self.ai_timeout_s = float(os.getenv("AI_TIMEOUT_S", "15"))
        self.ai_base_url = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com")
        self.ai_max_calls_per_min = int(os.getenv("AI_MAX_CALLS_PER_MIN", "10"))
        self.ai_cache_ttl_s = int(os.getenv("AI_CACHE_TTL_S", "300"))
        self.upload_dir = os.getenv("UPLOAD_DIR", os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "uploads")))
        self.max_upload_bytes = int(os.getenv("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024)))
        self.cors_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",") if o.strip()]
        self.monitor_interval_s = float(os.getenv("MONITOR_INTERVAL_S", "10"))
        self.planner_debounce_s = float(os.getenv("PLANNER_DEBOUNCE_S", "2.5"))
        self.solver_time_limit_s = float(os.getenv("SOLVER_TIME_LIMIT_S", "1.5"))
        self.risk_samples = int(os.getenv("RISK_SAMPLES", "500"))
        # minutes a manager has to review a proposal before its first (re)scheduled move becomes due
        self.review_buffer_min = int(os.getenv("REVIEW_BUFFER_MIN", "10"))
        self.urgent_review_buffer_min = int(os.getenv("URGENT_REVIEW_BUFFER_MIN", "5"))
        self.pickup_notice_threshold_min = int(os.getenv("PICKUP_NOTICE_THRESHOLD_MIN", "10"))
        self.pickup_notice_coalesce_s = float(os.getenv("PICKUP_NOTICE_COALESCE_S", "60"))
        self.no_show_grace_min = int(os.getenv("NO_SHOW_GRACE_MIN", "15"))
        self.overrun_grace_min = int(os.getenv("OVERRUN_GRACE_MIN", "5"))
        self.run_workers_in_api = _bool(os.getenv("RUN_WORKERS_IN_API"), False)
        # Demo environment: create the fictional practice dealership automatically (empty database only) and keep
        # an upcoming practice scenario on the real calendar. Never touches a real dealership.
        self.demo_mode = _bool(os.getenv("DEMO_MODE"), False)
        self.demo_reset_id = os.getenv("DEMO_RESET_ID")          # change the value once to rebuild PRACTICE data
        # DEMO_DATA=starter (default): workshop set-up only — manager, parts counter, technicians, bays, services,
        #   parts in stock; no customers, bookings or scenarios (nothing that can go stale).
        # DEMO_DATA=full: the full practice story (bookings, Priya's leave request, rolling scenario days).
        self.demo_data = (os.getenv("DEMO_DATA") or "starter").strip().lower()
        self.demo_refresh_minutes = float(os.getenv("DEMO_REFRESH_MINUTES", "15"))
        # DEMO_MODE: fictional practice customers' cars arrive at their booked time (no flood of no-show cases)
        self.demo_simulate_arrivals = _bool(os.getenv("DEMO_SIMULATE_ARRIVALS"), True)
        self.bootstrap_manager_email = os.getenv("BOOTSTRAP_MANAGER_EMAIL")
        self.bootstrap_manager_password = os.getenv("BOOTSTRAP_MANAGER_PASSWORD")
        if self.env == "production" and (self.jwt_secret.startswith("dev-only") or len(self.jwt_secret) < 32):
            raise RuntimeError("JWT_SECRET must be set to a random value of at least 32 characters in production")
        if self.env == "production" and self.test_clock:
            raise RuntimeError("TQ_TEST_CLOCK is a test-harness setting and is refused in production")


@lru_cache
def get_settings() -> Settings:
    return Settings()
