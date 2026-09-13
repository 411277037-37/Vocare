from fastapi.testclient import TestClient as BaseTestClient


class TestClient(BaseTestClient):
    __test__ = False

    def __init__(self, *args, **kwargs):
        kwargs["headers"] = {"X-VoCare-CSRF": "1", **kwargs.get("headers", {})}
        super().__init__(*args, **kwargs)

    def post(self, url, **kwargs):
        # Existing business regression fixtures now complete the real email
        # verification flow before returning an authenticated fixture.
        from unittest.mock import patch
        from app import mailer
        captured = []
        def capture(email, token, purpose, minutes):
            captured.append((token, purpose))
        with patch.object(mailer, "validate_mail_settings"), patch.object(mailer, "send_account_email", side_effect=capture):
            response = super().post(url, **kwargs)
        if str(url).startswith("/api/v1/auth/register") and response.status_code == 201:
            token = next(token for token, purpose in captured if purpose == "verify_email")
            confirmation = super().post("/api/v1/auth/email-verification/confirm", json={"token": token})
            assert confirmation.status_code == 204
            credentials = kwargs["json"]
            response = super().post("/api/v1/auth/login", json={"email": credentials["email"], "password": credentials["password"]})
            assert response.status_code == 200
            response.status_code = 201
        self.last_mail_tokens = captured
        return response
