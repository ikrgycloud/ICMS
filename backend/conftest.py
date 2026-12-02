import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.abspath(__file__))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)


from isolated_test_environment import prepare

# No application imports or implicit writes to backend/.env's database.
# tests/conftest.py owns its seeded API fixture; tenant tests own theirs.
prepare(demo=True)
