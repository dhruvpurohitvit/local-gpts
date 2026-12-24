import secrets

import pytest

from backend.auth import hash_password
from backend.db import db


@pytest.fixture(autouse=True)
def authenticate_api_test_client(request):
    client = getattr(request.module, "client", None)
    if client is not None:
        account = {"username": "tester", "password": secrets.token_urlsafe(12)}
        db.create_user("tester", "Tester", "tester@example.com", hash_password(account["password"])) \
            if not db.user_exists("tester") else db.update_user_password("tester", hash_password(account["password"]))
        response = client.post("/auth/login", json=account)
        assert response.status_code == 200


@pytest.fixture
def session_id():
    session_id = db.create_session(user_id="admin")
    db.save_message(
        session_id=session_id,
        role="user",
        content="Fixture session message",
        model_used=None,
    )
    return session_id