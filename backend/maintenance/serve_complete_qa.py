"""Disposable QA server. Never reads the live database or starts a worker."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
root = prepare(demo=True)
from database import seed, engine
from domain_seed import seed_domain
from institutes import ensure_registry
seed()
seed_domain()
ensure_registry()
from main import app
app.router.on_startup.clear()
print('QA_READY: disposable SQLite fixture; external credentials disabled; no worker; port 8936', flush=True)
import uvicorn
try:
    uvicorn.run(app, host='127.0.0.1', port=8936)
finally:
    engine.dispose()
