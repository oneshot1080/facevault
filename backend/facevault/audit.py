"""Centralised audit logging system for FaceVault."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from facevault.db.models import AuditLog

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
    """Log an audit event to both the audit.log file and the database."""
    details_str = json.dumps(details_dict, ensure_ascii=False)
    
    # 1. Log to the database using an isolated session
    from facevault.db.database import get_session
    try:
        session = get_session()
        try:
            log_entry = AuditLog(
                event_type=event_type,
                details=details_str,
                timestamp=datetime.now(timezone.utc)
            )
            session.add(log_entry)
            session.commit()
        except Exception as e:
            logging.getLogger(__name__).error(f"Failed to write audit log to database: {e}")
        finally:
            session.close()
    except Exception as e:
         logging.getLogger(__name__).error(f"Failed to obtain session for audit log: {e}")

    # 2. Log to the file
    msg = f"[{event_type.upper()}] {details_str}"
    _audit_logger.info(msg)
