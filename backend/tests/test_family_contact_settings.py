import unittest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.database import transaction
from app.models import SeniorFamilyLink
from tests import test_api as fixtures
from tests.http_client import TestClient
import app.main as main

class FamilyContactSettingsTest(unittest.TestCase):
    setUpClass = classmethod(fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = fixtures.VoCareApiTest.setUp

    def accounts(self, client):
        def register(role,n):
            result=client.post('/api/v1/auth/register/'+role,json={'name':f'Synthetic {n}','email':f'{n}@example.com','password':'SyntheticPassword123!','relationship_label':'家人'} if role=='family' else {'name':f'Synthetic {n}','email':f'{n}@example.com','password':'SyntheticPassword123!'}).json()
            return result['user']['profile_id'],{'Authorization':'Bearer '+result['access_token']}
        sid,owner=register('senior','owner');other,outsider=register('senior','other')
        families=[register('family',str(i)) for i in range(3)]
        for fid,headers in families:
            invite=client.post(f'/api/v1/seniors/{sid}/family-invitations',json={},headers=owner).json()
            assert client.post('/api/v1/family-invitations/redeem',json={'invitation_code':invite['invitation_code']},headers=headers).status_code==200
        return sid,owner,outsider,families

    def test_independent_permissions_and_atomic_rank_replacement(self):
        with TestClient(main.app) as client:
            sid,owner,_,families=self.accounts(client)
            url=lambda fid:f'/api/v1/family-links/{sid}/{fid}'
            a,b,c=[row[0] for row in families]
            self.assertEqual(client.patch(url(a),headers=owner,json={'can_view_health':True,'emergency_priority':1}).status_code,200)
            self.assertEqual(client.patch(url(b),headers=owner,json={'emergency_priority':2}).status_code,200)
            self.assertFalse(client.get(url(b),headers=owner).json()['can_view_health'])
            self.assertEqual(client.patch(url(c),headers=owner,json={'emergency_priority':1}).status_code,200)
            self.assertIsNone(client.get(url(a),headers=owner).json()['emergency_priority'])
            self.assertTrue(client.get(url(a),headers=owner).json()['can_view_health'])
            client.patch(url(c),headers=owner,json={'emergency_priority':2})
            self.assertIsNone(client.get(url(b),headers=owner).json()['emergency_priority'])
            client.patch(url(c),headers=owner,json={'emergency_priority':None})
            self.assertIsNone(client.get(url(c),headers=owner).json()['emergency_priority'])
            client.patch(url(a),headers=owner,json={'emergency_priority':1})
            with transaction(self.session_factory) as db:
                self.assertEqual(db.get(SeniorFamilyLink,(sid,a)).emergency_priority,1)
                with self.assertRaises(IntegrityError),db.begin_nested():
                    db.get(SeniorFamilyLink,(sid,b)).emergency_priority=1;db.flush()
                with self.assertRaises(IntegrityError),db.begin_nested():
                    db.get(SeniorFamilyLink,(sid,b)).emergency_priority=3;db.flush()

    def test_identity_and_validation_cannot_escalate(self):
        with TestClient(main.app) as client:
            sid,owner,outsider,families=self.accounts(client);fid,family=families[0]
            url=f'/api/v1/family-links/{sid}/{fid}'
            for headers,code in [({},401),(family,403),(outsider,403)]:
                self.assertEqual(client.patch(url,headers=headers,json={'emergency_priority':1,'can_view_health':True}).status_code,code)
            self.assertEqual(client.get(url,headers=families[1][1]).status_code,403)
            self.assertEqual(client.get(url,headers=family).status_code,200)
            for invalid in [0,3,-1,True,'1',1.5]:
                self.assertEqual(client.patch(url,headers=owner,json={'emergency_priority':invalid}).status_code,422)
            self.assertEqual(client.patch(url,headers=owner,json={'can_view_health':None}).status_code,422)
            self.assertEqual(client.delete(url,headers=owner).status_code,204)
            self.assertEqual(client.patch(url,headers=owner,json={'emergency_priority':1}).status_code,404)
            self.assertEqual(client.patch(f'/api/v1/family-links/{sid}/999999',headers=owner,json={'emergency_priority':1}).status_code,404)

    def test_help_record_survives_denied_message_and_private_target_isolated(self):
        with TestClient(main.app) as client:
            sid,owner,_,families=self.accounts(client)
            target,family=families[0]
            record=client.post('/api/v1/check-ins',headers=owner,json={'senior_id':sid,'status':'need_help','help_type':'family_assistance'})
            self.assertEqual(record.status_code,201)
            payload={'senior_id':sid,'family_member_id':target,'sender_role':'senior','content':'Synthetic assistance request'}
            self.assertEqual(client.post('/api/v1/messages',headers=owner,json=payload).status_code,403)
            records=client.get(f'/api/v1/seniors/{sid}/check-ins',headers=owner).json()
            self.assertIn(record.json()['id'],[r['id'] for r in records])
            client.patch(f'/api/v1/family-links/{sid}/{target}',headers=owner,json={'can_use_messages':True})
            self.assertEqual(client.post('/api/v1/messages',headers=owner,json=payload).status_code,201)
            own=client.get('/api/v1/messages',headers=family,params={'senior_id':sid,'family_member_id':target})
            self.assertEqual(len(own.json()),1)
            for other,headers in families[1:]:
                client.patch(f'/api/v1/family-links/{sid}/{other}',headers=owner,json={'can_use_messages':True})
                self.assertEqual(client.get('/api/v1/messages',headers=headers,params={'senior_id':sid,'family_member_id':other}).json(),[])
                self.assertEqual(client.get('/api/v1/messages',headers=headers,params={'senior_id':sid,'family_member_id':target}).status_code,403)
