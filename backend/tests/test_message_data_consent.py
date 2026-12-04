from datetime import datetime, timedelta, timezone

from tests import test_family_contact_settings as fixtures
from tests.http_client import TestClient
import app.main as main


def test_message_consent_permissions_provenance_reference_and_timing():
    # Reuse registration and invitation fixtures without changing a live database.
    fixture = fixtures.FamilyContactSettingsTest()
    fixtures.FamilyContactSettingsTest.setUpClass()
    try:
        fixture.setUp()
        with TestClient(main.app) as client:
            senior, owner, _, families = fixture.accounts(client)
            (family, family_headers), (other, other_headers), _ = families
            for recipient in (family, other):
                result = client.patch(f"/api/v1/family-links/{senior}/{recipient}", headers=owner,
                                      json={"can_use_messages": True})
                assert result.status_code == 200, result.text
            base = "/api/v1/messages"
            pair = {"senior_id": senior, "family_member_id": family}
            consent = f"{base}/data-consent"
            body = dict(pair, sender_role="senior", content="虛構留言")
            first = client.post(base, headers=owner, json={**body, "source": "human"})
            assert first.status_code == 201 and first.json()["source"] == "human"
            template = client.post(base, headers=owner, json={
                **body, "source": "ai_generated", "template_key": "family_help",
            }).json()
            assert client.post(base, headers=family_headers, json={
                **body, "sender_role": "family", "template_key": "family_help",
            }).status_code == 403
            assert template["source"] == "template" and template["content"] == "我需要協助，請來幫我。"
            assert client.get(consent, params=pair, headers=other_headers).status_code == 403
            assert not any(client.get(consent, params=pair, headers=owner).json()["effective"].values())
            assert client.patch(consent, params=pair, headers=owner, json={"input_timing": None}).status_code == 422
            own = client.patch(consent, params=pair, headers=owner, json={
                "input_timing": True, "history_retrieval": True, "personalization_analysis": True,
            }).json()
            assert own["own"]["input_timing"] and not own["effective"]["input_timing"]
            stamp = datetime.now(timezone.utc)
            timing = {"input_started_at": stamp.isoformat(), "input_duration_ms": 0, "input_method": "paste"}
            assert client.post(base, headers=owner, json={**body, **timing}).json()["input_started_at"] is None

            effective = client.patch(consent, params=pair, headers=family_headers,
                                     json={"input_timing": True, "history_retrieval": True}).json()
            assert effective["effective"] == {
                "input_timing": True, "history_retrieval": True, "personalization_analysis": False, "unknown_supplement": False, "reply_preview": False,
            }
            assert client.post(base, headers=owner, json={**body, **timing}).json()["input_duration_ms"] is None
            timing["input_started_at"] = datetime.now(timezone.utc).isoformat()
            timed = client.post(base, headers=owner, json={
                **body, **timing, "reply_to_message_id": first.json()["id"],
            }).json()
            assert timed["input_duration_ms"] == 0 and timed["input_method"] == "paste"
            assert timed["reply_to_message_id"] == first.json()["id"]
            assert client.post(base, headers=owner, json={**body, **timing, "input_duration_ms": -1}).status_code == 422
            impossible = {**timing, "input_started_at": (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat()}
            assert client.post(base, headers=owner, json={**body, **impossible}).json()["input_started_at"] is None
            assert client.post(base, headers=owner, json={
                **body, "family_member_id": other, "reply_to_message_id": first.json()["id"],
            }).status_code == 409

            revoked = client.patch(consent, params=pair, headers=family_headers, json={"input_timing": False}).json()
            assert not revoked["effective"]["input_timing"] and revoked["effective"]["history_retrieval"]
            history = client.get(base, params=pair, headers=owner).json()
            stored = next(row for row in history if row["id"] == timed["id"])
            assert stored["content"] == body["content"] and stored["reply_to_message_id"] == first.json()["id"]
            assert stored["input_duration_ms"] is None and stored["input_method"] == "unknown"
            assert client.post(base, headers=owner, json={**body, **timing}).status_code == 201
            assert client.patch(f"/api/v1/family-links/{senior}/{family}", headers=owner,
                                json={"can_use_messages": False}).status_code == 200
            assert client.patch(consent, params=pair, headers=owner,
                                json={"history_retrieval": False}).status_code == 200
            assert client.patch(consent, params=pair, headers=owner,
                                json={"history_retrieval": True}).status_code == 403
    finally:
        fixtures.FamilyContactSettingsTest.tearDownClass()
