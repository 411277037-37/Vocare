"""Independent ephemeral credentials; never load deployment secrets in tests."""
import os
from secrets import token_urlsafe

os.environ["JWT_SECRET"] = token_urlsafe(64)
os.environ["PASSWORD_RESET_EXPOSE_TOKEN"] = "false"

import pytest
from unittest.mock import patch

@pytest.fixture(autouse=True)
def verified_service_fixtures(request):
    # Service-only regression tests model existing verified users. API tests
    # complete the actual verification endpoint in their fixture client.
    if request.module.__name__ != "tests.test_services":
        yield
        return
    from app.services import VoCareService
    from app.models import UserAccount
    original_senior = VoCareService.register_senior
    original_family = VoCareService.register_family
    def wrapper(original):
        def register(service, payload):
            result = original(service, payload)
            with service.session_factory.begin() as db:
                db.get(UserAccount, result["account_id"]).email_verified = True
            return result
        return register
    with patch.object(VoCareService, "register_senior", wrapper(original_senior)), patch.object(VoCareService, "register_family", wrapper(original_family)):
        yield
