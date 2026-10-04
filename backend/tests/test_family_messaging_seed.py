"""Only disposable PostgreSQL and synthetic identities; no real accounts."""
import unittest
from dataclasses import replace
from unittest.mock import patch
from sqlalchemy import select, func
from app.database import transaction
from app.models import UserAccount, FamilyMember, SeniorFamilyLink, Message
from scripts import seed_family_messaging as seed
from tests import test_api as fixtures
import app.main as main_module

class FamilyMessagingSeedTest(unittest.TestCase):
    setUpClass = classmethod(fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = fixtures.VoCareApiTest.setUp

    def run_seed(self):
        with patch.object(seed, 'settings', replace(seed.settings, app_env='test', demo_mode=True)):
            return seed.ensure_family_messaging(self.session_factory)

    def test_three_rooms_idempotent_and_isolated(self):
        main_module.service.register_senior(dict(name='Synthetic senior', email='senior@vocare.demo', password='SyntheticTesting123!'))
        self.assertEqual(self.run_seed(),3)
        self.assertEqual(self.run_seed(),3)
        with transaction(self.session_factory) as db:
            members=list(db.scalars(select(FamilyMember)))
            self.assertEqual(len(members),3)
            self.assertEqual(sorted(m.relationship_label for m in members),['兒子','兒子','女兒'])
            self.assertEqual(len({m.id for m in members}),3)
            self.assertEqual(len({m.email for m in members}),3)
            self.assertEqual(db.scalar(select(func.count()).select_from(UserAccount)),4)
            self.assertEqual(db.scalar(select(func.count()).select_from(Message)),3)
            for member in members:
                messages=list(db.scalars(select(Message).where(Message.family_member_id==member.id)))
                self.assertEqual(len(messages),1)
                self.assertIn(member.name,messages[0].content)

    def test_existing_synthetic_daughter_and_unrelated_account_preserved(self):
        main_module.service.register_senior(dict(name='Synthetic senior',email='senior@vocare.demo',password='SyntheticTesting123!'))
        main_module.service.register_family(dict(name='Existing synthetic daughter',relationship_label='女兒',email='family@vocare.demo',password='SyntheticTesting123!'))
        main_module.service.register_family(dict(name='Unrelated synthetic',relationship_label='家人',email='unrelated@example.com',password='SyntheticTesting123!'))
        with transaction(self.session_factory) as db:
            before={a.email:(a.id,a.password_hash) for a in db.scalars(select(UserAccount))}
        self.run_seed()
        with transaction(self.session_factory) as db:
            for account in db.scalars(select(UserAccount)):
                if account.email in before:self.assertEqual((account.id,account.password_hash),before[account.email])
            member=db.scalar(select(FamilyMember).where(FamilyMember.email=='family@vocare.demo'))
            self.assertEqual(member.name,'Existing synthetic daughter')
            unrelated=db.scalar(select(FamilyMember).where(FamilyMember.email=='unrelated@example.com'))
            self.assertIsNone(db.scalar(select(SeniorFamilyLink).where(SeniorFamilyLink.family_member_id==unrelated.id)))

    def test_production_and_disabled_demo_rejected_before_database_access(self):
        for env,demo in [('production',True),('test',False),('staging',True)]:
            with patch.object(seed,'settings',replace(seed.settings,app_env=env,demo_mode=demo)):
                with self.assertRaises(RuntimeError):seed.ensure_family_messaging(lambda: self.fail('Database must not be opened'))

    def test_missing_synthetic_senior_does_not_create_accounts(self):
        with self.assertRaises(RuntimeError):self.run_seed()
        with transaction(self.session_factory) as db:self.assertEqual(db.scalar(select(func.count()).select_from(UserAccount)),0)

    def test_remote_database_is_rejected(self):
        with patch.object(seed,'settings',replace(seed.settings,app_env='development',demo_mode=True,database_url='postgresql://example.com/demo')):
            with self.assertRaises(RuntimeError):seed.ensure_family_messaging(lambda: self.fail('Database must not be opened'))

    def test_rerun_preserves_permissions_and_emergency_rank(self):
        main_module.service.register_senior(dict(name='Synthetic senior',email='senior@vocare.demo',password='SyntheticTesting123!'))
        self.run_seed()
        with transaction(self.session_factory) as db:
            link=db.scalar(select(SeniorFamilyLink).order_by(SeniorFamilyLink.family_member_id))
            identity=(link.senior_id,link.family_member_id)
            link.can_use_messages=False;link.can_view_health=False;link.emergency_priority=1
        self.run_seed()
        with transaction(self.session_factory) as db:
            link=db.get(SeniorFamilyLink,identity)
            self.assertFalse(link.can_use_messages);self.assertFalse(link.can_view_health);self.assertEqual(link.emergency_priority,1)
