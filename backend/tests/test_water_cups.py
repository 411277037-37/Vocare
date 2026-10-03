"""Synthetic owner water operations on the isolated test database."""
import unittest
from datetime import datetime, timezone
from uuid import uuid4
from unittest.mock import patch
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from tests import test_api as fixtures
from tests.http_client import TestClient
import app.main as main_module
from app.schemas import SeniorSettingsUpdate

@pytest.mark.parametrize('value',[0,-1,201,200.0,'200',True,None,400])
def test_invalid_cup(value):
    with pytest.raises(ValidationError): SeniorSettingsUpdate(water_cup_ml=value)

class WaterCupTest(unittest.TestCase):
    setUpClass=classmethod(fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass=classmethod(fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp=fixtures.VoCareApiTest.setUp

    def test_owner_cups_history_idempotence_latest_only_and_permissions(self):
        with TestClient(main_module.app) as c:
            def account(role,name):
                body={'name':'Synthetic water','email':name+'@example.com','password':'SyntheticPassword123!'}
                if role=='family': body['relationship_label']='family'
                d=c.post('/api/v1/auth/register/'+role,json=body).json()
                return d['user']['profile_id'],{'Authorization':'Bearer '+d['access_token']}
            sid,owner=account('senior','cup-owner');_,other=account('senior','cup-other');fid,family=account('family','cup-family')
            base=f'/api/v1/seniors/{sid}'; settings=base+'/settings';water=base+'/water-intake'
            assert c.get(settings,headers=owner).json()['water_cup_ml']==200
            assert c.patch(settings,headers=owner,json={'height_cm':170,'weight_kg':65}).status_code==200
            for v in (150,200,240,250,300):
                assert c.patch(settings,headers=owner,json={'water_cup_ml':v}).status_code==200
                assert c.get(settings,headers=owner).json()['water_cup_ml']==v
            assert c.get(settings,headers=owner).json()['weight_kg']==65
            invitation=c.post(base+'/family-invitations',headers=owner,json={}).json()
            assert c.post('/api/v1/family-invitations/redeem',headers=family,json={'invitation_code':invitation['invitation_code']}).status_code==200
            assert c.patch(f'/api/v1/family-links/{sid}/{fid}',headers=owner,json={'can_view_life_status':True,'can_view_health':True}).status_code==200
            for h in (other,family):
                assert c.patch(settings,headers=h,json={'water_cup_ml':200}).status_code==403
                assert c.get(water,headers=h).status_code==403
                assert c.delete(water+'/1',headers=h).status_code==403
            assert c.patch(settings,json={'water_cup_ml':200}).status_code==401
            assert c.delete(water+'/1').status_code==401
            assert c.patch(settings,headers=owner,json={'water_cup_ml':201}).status_code==422
            def add(amount,quick=True):
                payload={'senior_id':sid,'category':'hydration','amount_ml':amount}
                if quick: payload['quick_event_id']=str(uuid4())
                response=c.post('/api/v1/life-statuses',headers=owner,json=payload)
                assert response.status_code==201
                return response.json()['id'],payload
            with patch('app.services.utc_now',return_value=datetime(2026,10,2,15,59,tzinfo=timezone.utc)):
                first,payload=add(200)
                assert c.post('/api/v1/life-statuses',headers=owner,json=payload).json()['id']==first
                assert c.post('/api/v1/life-statuses',headers=owner,json={**payload,'amount_ml':100}).status_code==409
                second,_=add(100)
                assert c.get(water,headers=owner).json()['total_ml']==300
                assert c.delete(water+f'/{first}',headers=owner).status_code==409
                assert c.delete(water+f'/{second}',headers=owner).json()['total_ml']==200
                assert c.delete(water+f'/{second}',headers=owner).status_code==409
                legacy,_=add(333,False)
                assert c.get(water,headers=owner).json()['undo_id'] is None
                assert c.delete(water+f'/{legacy}',headers=owner).status_code==409
                assert c.delete(water+f'/{first}',headers=owner).status_code==409
                assert c.patch(settings,headers=owner,json={'water_cup_ml':250}).status_code==200
                assert c.get(water,headers=owner).json()['total_ml']==533
            with patch('app.services.utc_now',return_value=datetime(2026,10,2,16,0,tzinfo=timezone.utc)):
                assert c.get(water,headers=owner).json()['total_ml']==0
                assert c.delete(water+f'/{first}',headers=owner).status_code==409
            with self.engine.connect() as db:
                assert db.scalar(text('SELECT amount_ml FROM life_statuses WHERE id=:id'),{'id':legacy})==333
