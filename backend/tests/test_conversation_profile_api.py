from tests import test_family_contact_settings as fixtures
from tests.http_client import TestClient
from sqlalchemy import select

from app import main
from app.models import ConversationProfile, Message
from app.schemas import AuthUser


def test_profile_api_isolates_pairs_and_removes_derived_features_on_withdrawal():
    fixture = fixtures.FamilyContactSettingsTest()
    fixtures.FamilyContactSettingsTest.setUpClass()
    try:
        fixture.setUp()
        with TestClient(main.app) as client:
            sid, owner, stranger, families = fixture.accounts(client)
            (fid, family), (other_fid, other_family), _ = families
            stranger_profile = client.get("/api/v1/auth/me", headers=stranger).json()
            other_sid = stranger_profile["profile_id"]
            invitation = client.post(f"/api/v1/seniors/{other_sid}/family-invitations", headers=stranger, json={}).json()
            assert client.post("/api/v1/family-invitations/redeem", headers=family,
                               json={"invitation_code": invitation["invitation_code"]}).status_code == 200
            profile = "/api/v1/messages/conversation-profile"
            consent = "/api/v1/messages/data-consent"
            pairs = [
                (sid, fid, owner, family, "媽媽早安媽媽"),
                (sid, other_fid, owner, other_family, "哥哥喝茶哥哥"),
                (other_sid, fid, stranger, family, "妹妹散步妹妹"),
            ]
            for s, f, senior_headers, family_headers, content in pairs:
                params = {"senior_id": s, "family_member_id": f}
                assert client.patch(f"/api/v1/family-links/{s}/{f}", headers=senior_headers,
                                    json={"can_use_messages": True}).status_code == 200
                assert client.post(profile, params=params, headers=senior_headers).status_code == 403
                flags = {"history_retrieval": True, "personalization_analysis": True}
                assert client.patch(consent, params=params, headers=senior_headers, json=flags).status_code == 200
                assert client.get(profile, params=params, headers=senior_headers).status_code == 403
                assert client.patch(consent, params=params, headers=family_headers, json=flags).status_code == 200
                assert client.get(profile, params=params, headers=family_headers).status_code == 404
                base = {**params, "sender_role": "family", "content": content}
                for _ in range(5):
                    sent = client.post("/api/v1/messages", headers=family_headers,
                                       json={**base, "source": "ai_generated"}).json()
                    assert sent["source"] == "human"
                for _ in range(5):
                    old = main.service.create_message({**base, "content": "舊有用語"})
                    assert old["source"] == "unknown"
                actor = AuthUser(**client.get("/api/v1/auth/me", headers=family_headers).json())
                assert main.service.create_generated_message(base, approved_by=actor)["source"] == "ai_assisted"
                assert main.service.create_generated_message(base)["source"] == "ai_generated"
                server = client.post("/api/v1/messages", headers=senior_headers, json={
                    **base, "sender_role": "senior", "template_key": "family_help",
                }).json()
                assert server["source"] == "template"
                first = client.post(profile, params=params, headers=senior_headers)
                assert first.status_code == 200, first.text
                first = first.json()
                assert first["sample_count"] == 5 and first["confidence_level"] == "low"
                assert "unknown_supplement" not in first["language_profile"]
                lang = first["language_profile"]["authenticated_submission"]
                assert lang["family"]["addresses"][0]["text"] == content[:2]
                assert lang["senior"]["confidence_level"] == "insufficient_data"
                second = client.post(profile, params=params, headers=family_headers).json()
                assert {k: v for k, v in first.items() if k != "analyzed_at"} == {
                    k: v for k, v in second.items() if k != "analyzed_at"
                }

            params = {"senior_id": sid, "family_member_id": fid}
            assert client.get(profile, params=params, headers=other_family).status_code == 403
            assert client.post(profile, params=params, headers=stranger).status_code == 403
            for actor in (owner, family):
                assert client.patch(consent, params=params, headers=actor,
                                    json={"unknown_supplement": True}).status_code == 200
            expanded = client.post(profile, params=params, headers=owner).json()
            supplement = expanded["language_profile"]["unknown_supplement"]["family"]
            assert supplement["confidence_level"] == "low" and supplement["sample_count"] == 5
            assert expanded["sample_count"] == 5
            assert client.patch(consent, params=params, headers=owner,
                                json={"unknown_supplement": False}).status_code == 200
            assert client.get(profile, params=params, headers=owner).status_code == 404
            assert client.post(profile, params=params, headers=owner).status_code == 200
            assert client.patch(consent, params=params, headers=family,
                                json={"history_retrieval": False}).status_code == 200
            assert client.get(profile, params=params, headers=owner).status_code == 403
            assert client.post(profile, params=params, headers=owner).status_code == 403
            with main.service.session_factory() as db:
                assert db.get(ConversationProfile, (sid, fid)) is None
                assert db.get(ConversationProfile, (sid, other_fid)) is not None
                assert db.get(ConversationProfile, (other_sid, fid)) is not None
                saved_sources = db.scalars(select(Message.source).where(
                    Message.senior_id == sid, Message.family_member_id == fid)).all()
                assert saved_sources.count("unknown") == 5
    finally:
        fixtures.FamilyContactSettingsTest.tearDownClass()
