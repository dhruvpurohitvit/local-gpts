import os
import tempfile

# Tests run against a throwaway database, never the real one in storage/.
os.environ.setdefault("SOVEREIGN_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="sovereign-test-"), "test.db"))

import pytest  # noqa: E402

from backend.auth import hash_password  # noqa: E402
from backend.db import db  # noqa: E402

TEST_USER = "tester"
TEST_PASSWORD = "test-password-123"

if not db.user_exists(TEST_USER):
    db.create_user(TEST_USER, "Test User", "tester@example.com", hash_password(TEST_PASSWORD))


@pytest.fixture(autouse=True)
def authenticate_api_test_client(request):
    from fastapi.testclient import TestClient

    client = getattr(request.module, "client", None)
    if isinstance(client, TestClient):
        response = client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        assert response.status_code == 200


@pytest.fixture
def session_id():
    session_id = db.create_session(user_id=TEST_USER)
    db.save_message(
        session_id=session_id,
        role="user",
        content="Fixture session message",
        model_used=None,
    )
    return session_id
