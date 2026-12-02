"""Request-local database selection, shared by authentication and all sessions."""
from contextvars import ContextVar

database_id = ContextVar("icms_database_id", default=None)
database_engine = ContextVar("icms_database_engine", default=None)
institute_name = ContextVar("icms_institute_name", default=None)
