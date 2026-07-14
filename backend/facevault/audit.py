"""Centralised audit logging system for FaceVault."""
from __future__ import annotations

import logging
from pathlib import Path

# Configure a dedicated audit log file
_AUDIT_LOG_PATH = Path.home() / ".facevault" / "audit.log"
_AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

# Standard Python logger specifically for audit
_audit_logger = logging.getLogger("facevault.audit")
_audit_logger.setLevel(logging.INFO)

# Clear existing handlers if any to avoid duplicates
if not _audit_logger.handlers:
    _handler = logging.FileHandler(_AUDIT_LOG_PATH, encoding="utf-8")
    _handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    _audit_logger.addHandler(_handler)

def log_audit_event(event_type: str, details_dict: dict) -> None:
    """Log an audit event through the canonical event_log and file logger."""
    import json
    details_str = json.dumps(details_dict, ensure_ascii=False, sort_keys=True)

    from facevault.db.database import get_session
    try:
        session = get_session()
        try:
            from facevault.core.event_log_repo import EventLogRepository
            EventLogRepository(session).add_log(
                event_type=event_type,
                actor="system",
                target_type="system",
                target_id=0,
                trigger_reason={"reason": "service_audit", "details": details_dict},
                after_state=details_dict,
            )
            session.commit()
        except Exception as e:
            logging.getLogger(__name__).error(f"Failed to write audit log to database: {e}")
        finally:
            session.close()
    except Exception as e:
         logging.getLogger(__name__).error(f"Failed to obtain session for audit log: {e}")

    msg = f"[{event_type.upper()}] {details_str}"
    _audit_logger.info(msg)
