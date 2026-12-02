"""Configure disposable test storage before importing any application module."""
import atexit
import os
import tempfile
import sys
from pathlib import Path

_root = None


def _cleanup():
    # Windows cannot remove a SQLite file while a connection pool owns it.
    from sqlalchemy.orm import close_all_sessions
    close_all_sessions()
    database = sys.modules.get('database')
    if database is not None:
        database.engine.dispose()
    institutes = sys.modules.get('institutes')
    if institutes is not None:
        for engine in list(institutes._engines.values()):
            engine.dispose()
    if _root is not None:
        _root.cleanup()


def prepare(*, demo=False):
    global _root
    if _root is None:
        _root = tempfile.TemporaryDirectory(prefix='icms-tests-')
        atexit.register(_cleanup)
        directory = Path(_root.name)
        os.environ['DATABASE_URL'] = os.environ.get('ICMS_INSTITUTE_TEST_POSTGRES_URL') or f'sqlite:///{directory.as_posix()}/management.sqlite3'
        os.environ['INSTITUTE_DATABASE_DIR'] = str(directory / 'institutes')
        os.environ['ICMS_ENVIRONMENT'] = 'test'
        os.environ['JWT_SECRET'] = 'isolated-icms-test-secret'
        os.environ['SMTP_HOST'] = ''
        os.environ['SMTP_FROM'] = ''
        # Test fixtures must never inherit configured external senders/gateways.
        for name in ('SMTP_USERNAME', 'SMTP_PASSWORD', 'TWILIO_ACCOUNT_SID', 'TWILIO_AUTH_TOKEN',
                     'RAZORPAY_KEY_ID', 'RAZORPAY_KEY_SECRET', 'RAZORPAYX_KEY_ID', 'RAZORPAYX_KEY_SECRET',
                     'RAZORPAYX_ACCOUNT_NUMBER', 'RAZORPAYX_DATABASE_ID', 'SALARY_GATEWAY_URL', 'SALARY_GATEWAY_TOKEN'):
            os.environ[name] = ''
    os.environ['DEMO_DATA_ENABLED'] = 'true' if demo else 'false'
    return _root
