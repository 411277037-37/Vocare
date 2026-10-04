"""Synthetic daily answers; never use the application database."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from tests import test_api as api_fixtures
from tests.http_client import TestClient
import app.main as main_module
from app.schemas import DailySelfReportUpdate

@pytest.mark.parametrize("changes", [
    {}, {"sleep_status":"great"}, {"sleep_status":True}, {"physical_status":0},
    {"physical_status":"bad"}, {"has_eaten":"false"}, {"has_eaten":1},
    {"senior_id":12}, {"report_date":"2026-01-01"},
])
def test_daily_invalid_values(changes):
    with pytest.raises(ValidationError): DailySelfReportUpdate(**changes)

def test_nulls_and_partial_schema():
    assert DailySelfReportUpdate(has_eaten=False).model_dump(exclude_unset=True)=={"has_eaten":False}
    assert DailySelfReportUpdate(sleep_status=None).model_dump(exclude_unset=True)=={"sleep_status":None}

class DailySelfReportApiTest(unittest.TestCase):
    setUpClass=classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass=classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp=api_fixtures.VoCareApiTest.setUp

    def test_owner_partial_updates_unique_date_and_rollover(self):
        with TestClient(main_module.app) as client:
            def account(role, email):
                body={"name":"Synthetic daily report", "email":email,"password":"SyntheticPassword123!"}
                if role=="family": body["relationship_label"]="family"
                data=client.post(f"/api/v1/auth/register/{role}",json=body).json()
                return data["user"]["profile_id"], {"Authorization":f"Bearer {data['access_token']}"}
            sid, owner=account("senior","daily-owner@example.com")
            _, other=account("senior","daily-other@example.com")
            fid, family=account("family","daily-family@example.com")
            url=f"/api/v1/seniors/{sid}/daily-self-report"
            invitation=client.post(f"/api/v1/seniors/{sid}/family-invitations",headers=owner,json={}).json()
            assert client.post('/api/v1/family-invitations/redeem',headers=family,json={"invitation_code":invitation['invitation_code']}).status_code==200
            assert client.patch(f'/api/v1/family-links/{sid}/{fid}',headers=owner,json={'can_view_health':True}).status_code==200
            for headers in (other,family):
                assert client.get(url,headers=headers).status_code==403
                assert client.patch(url,headers=headers,json={"has_eaten":True}).status_code==403
            assert client.patch(url,json={"has_eaten":True}).status_code==401
            # Clock is frozen only after login: auth expiration remains real.
            with patch('app.services.utc_now',return_value=datetime(2026,1,1,15,59,tzinfo=timezone.utc)):
                empty=client.get(url,headers=owner).json()
                assert empty['report_date']=='2026-01-01'
                assert all(empty[key] is None for key in ('sleep_status','physical_status','has_eaten'))
                for field,value in [('sleep_status','good'),('physical_status','normal'),('has_eaten',False),('sleep_status','poor')]:
                    assert client.patch(url,headers=owner,json={field:value}).status_code==200
                result=client.get(url,headers=owner).json()
                assert (result['sleep_status'],result['physical_status'],result['has_eaten'])==('poor','normal',False)
                assert result['day_ends_at'].startswith('2026-01-02T00:00:00+08:00')
                assert client.patch(url,headers=owner,json={'has_eaten':'false'}).status_code==422
                with self.engine.connect() as db:
                    assert db.scalar(text('SELECT count(*) FROM daily_self_reports WHERE senior_id=:id'),{'id':sid})==1
            with patch('app.services.utc_now',return_value=datetime(2026,1,1,16,0,tzinfo=timezone.utc)):
                fresh=client.get(url,headers=owner).json()
                assert fresh['report_date']=='2026-01-02' and fresh['sleep_status'] is None
                assert client.patch(url,headers=owner,json={'has_eaten':True}).status_code==200
                with self.engine.connect() as db:
                    assert db.scalar(text('SELECT count(*) FROM daily_self_reports WHERE senior_id=:id'),{'id':sid})==2
