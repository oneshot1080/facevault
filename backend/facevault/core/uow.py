# facevault/core/uow.py
from sqlalchemy.orm import sessionmaker, Session
from facevault.core.event_log_repo import EventLogRepository

class UnitOfWork:
    def __init__(self, session_factory: sessionmaker):
        self.session_factory = session_factory
        self.session: Session = None

    def __enter__(self):
        self.session = self.session_factory()
        self.event_log = EventLogRepository(self.session)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.rollback()
        self.session.close()

    def commit(self):
        self.session.commit()

    def rollback(self):
        if self.session is not None:
            self.session.rollback()
