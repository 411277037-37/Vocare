"""Synthetic measurements only; API tests use the isolated test database fixture."""
import pytest
from pydantic import ValidationError
from app.schemas import SeniorSettingsUpdate
import unittest
from tests import test_api as api_fixtures
from tests.http_client import TestClient
import app.main as main_module

@pytest.mark.parametrize("field,bad", [(field, value) for field in ("height_cm", "weight_kg") for value in (None, True, "65", 0, -1, 1000, float("inf"), float("nan"))])
def test_invalid_measurements(field, bad):
    with pytest.raises(ValidationError):
        SeniorSettingsUpdate(**{field: bad})

def test_decimal_measurements_and_omitted_fields():
    assert SeniorSettingsUpdate(height_cm=170.5, weight_kg=65.5).weight_kg == 65.5
    assert SeniorSettingsUpdate(camera_enabled=True).model_dump(exclude_unset=True) == {"camera_enabled": True}

class HealthSettingsApiTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def test_owner_persistence(self):
        with TestClient(main_module.app) as client:
            def account(role, email):
                body={"name":"Synthetic settings", "email":email,"password":"SyntheticPassword123!"}
                if role=="family": body["relationship_label"]="family"
                result=client.post(f"/api/v1/auth/register/{role}",json=body).json()
                return result["user"]["profile_id"], {"Authorization":f"Bearer {result['access_token']}"}
            sid, owner=account("senior","settings-owner@example.com")
            _, other=account("senior","settings-other@example.com")
            _, family=account("family","settings-family@example.com")
            url=f"/api/v1/seniors/{sid}/settings"
            assert client.get(url,headers=owner).json()["weight_kg"] is None
            values={"height_cm":170.5,"weight_kg":65.5}
            assert client.patch(url,headers=owner,json=values).status_code==200
            for key,value in values.items(): assert client.get(url,headers=owner).json()[key]==value
            invitation=client.post(f"/api/v1/seniors/{sid}/family-invitations",headers=owner,json={}).json()
            assert client.post("/api/v1/family-invitations/redeem",headers=family,json={"invitation_code":invitation["invitation_code"]}).status_code==200
            for headers in (other,family):
                assert client.get(url,headers=headers).status_code==403
                assert client.patch(url,headers=headers,json=values).status_code==403
            assert client.patch(url,json=values).status_code==401
            assert client.patch(url,headers=owner,json={"weight_kg":0}).status_code==422
            assert client.get(url,headers=owner).json()["weight_kg"]==65.5
