import os
import tempfile

# Must be set before the app modules are imported (settings are read at import time).
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="ma-test-")
os.environ["TRANSCRIPT_CLEANUP"] = "true"
os.environ["LLM_MODEL"] = "test-model"
os.environ["LLM_BASE_URL"] = "http://llm.test/v1"
os.environ["APP_PASSWORD"] = ""

from app.pipeline import llm as _llm  # noqa: E402

_llm.RETRY_BACKOFF = (0, 0)

# Accounts: create the admin once and log every TestClient in by default with a session cookie.
os.environ.setdefault("APP_USERNAME", "admin")
from app import accounts as _accounts, db as _db  # noqa: E402
from app.config import settings as _settings  # noqa: E402

_settings.app_password = "test-admin-password"
_db.init_db()
_accounts.bootstrap()
with _db.get_session() as _s:
    ADMIN_ID = _s.query(_db.User).filter(_db.User.username == "admin").first().id
ADMIN_SESSION = _accounts.create_session(ADMIN_ID)

from starlette.testclient import TestClient as _TC  # noqa: E402

_orig_init = _TC.__init__


def _init(self, *args, login=True, **kwargs):
    _orig_init(self, *args, **kwargs)
    if login:
        self.cookies.set(_accounts.SESSION_COOKIE, ADMIN_SESSION)


_TC.__init__ = _init
