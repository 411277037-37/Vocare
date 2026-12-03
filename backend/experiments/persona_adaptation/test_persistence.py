"""Runtime profile checks with a disposable in-memory database."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles, deregister
from sqlalchemy.orm import sessionmaker

from app.models import Base, ConversationProfile, FamilyMember, Message, MessageDataConsent, Senior, SeniorFamilyLink
from app.schemas import AuthUser
from app.services import AuthorizationError, VoCareService

from experiments.persona_adaptation.fixtures import fixture


def test_explicit_rebuild_and_revoke_do_not_mix_pairs():
    @compiles(JSONB, "sqlite")
    def sqlite_jsonb(element, compiler, **kwargs):
        return "JSON"

    engine = create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(engine, tables=[model.__table__ for model in (
            Senior, FamilyMember, SeniorFamilyLink, Message, MessageDataConsent, ConversationProfile,
        )])
        sessions = sessionmaker(engine)
        service = VoCareService(sessions)

        def actor(role, item_id):
            return AuthUser(account_id=item_id, profile_id=item_id, role=role, name="虛構人物",
                            email=f"test{item_id}@example.com", is_active=True, email_verified=True,
                            created_at=datetime(2026, 10, 1, tzinfo=timezone.utc))

        owner, other_owner = actor("senior", 901), actor("senior", 911)
        family, other_family = actor("family", 902), actor("family", 912)
        pairs = ((owner, family, "drift"), (owner, other_family, "brief"), (other_owner, family, "humor"))
        with sessions.begin() as db:
            db.add_all([Senior(id=id, name="虛構長者") for id in (901, 911)])
            db.add_all([FamilyMember(id=id, name="虛構家屬", relationship_label="家人") for id in (902, 912)])
            for i, (senior, member, persona) in enumerate(pairs):
                pair = (senior.profile_id, member.profile_id)
                db.add(SeniorFamilyLink(senior_id=pair[0], family_member_id=pair[1], can_use_messages=True))
                db.add_all(fixture(persona, offset=i * 10000, pair=pair))
        flags = {"history_retrieval": True, "personalization_analysis": True, "input_timing": True}
        for senior, member, _ in pairs:
            pair = (senior.profile_id, member.profile_id)
            service.message_data_consent(senior, *pair, flags)
            with pytest.raises(AuthorizationError):
                service.conversation_profile(senior, *pair, recompute=True)
            service.message_data_consent(member, *pair, flags)
            assert service.conversation_profile(senior, *pair, recompute=True)["sample_count"] == 48
        with pytest.raises(AuthorizationError):
            service.conversation_profile(other_owner, 901, 902)

        with sessions.begin() as db:
            db.add_all(fixture("drift", 24, start=12))
        assert service.conversation_profile(owner, 901, 902)["sample_count"] == 48
        updated = service.conversation_profile(owner, 901, 902, recompute=True)
        assert updated["sample_count"] == 144
        assert updated["language_profile"]["authenticated_submission"]["family"]["length_chars"]["median"] == 18
        assert service.conversation_profile(owner, 901, 912)["sample_count"] == 48
        assert service.conversation_profile(other_owner, 911, 902)["sample_count"] == 48
        service.message_data_consent(family, 901, 902, {"history_retrieval": False})
        with pytest.raises(AuthorizationError):
            service.conversation_profile(owner, 901, 902, recompute=True)
        with sessions() as db:
            assert db.get(ConversationProfile, (901, 902)) is None
            assert db.get(ConversationProfile, (911, 902)) is not None
    finally:
        engine.dispose()
        deregister(JSONB)
