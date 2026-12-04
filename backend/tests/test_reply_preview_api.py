from dataclasses import replace
from unittest.mock import AsyncMock, patch

from tests import test_family_contact_settings as fixtures
from tests.http_client import TestClient

from app import main, reply_preview
from app.schemas import AuthUser


def test_reply_preview_authorization_isolation_no_send_and_inflight_withdrawal():
    fixture = fixtures.FamilyContactSettingsTest()
    fixtures.FamilyContactSettingsTest.setUpClass()
    try:
        fixture.setUp()
        with TestClient(main.app) as client:
            sid, owner, _, families = fixture.accounts(client)
            (fid, family), (other_fid, other_family), _ = families
            pair = {"senior_id": sid, "family_member_id": fid}
            other_pair = {"senior_id": sid, "family_member_id": other_fid}
            for f in (fid, other_fid):
                assert client.patch(f"/api/v1/family-links/{sid}/{f}", headers=owner,
                                    json={"can_use_messages": True}).status_code == 200

            def send(participants, message, actor=owner, role="senior"):
                response = client.post("/api/v1/messages", headers=actor, json={
                    **participants, "sender_role": role, "content": message,
                })
                assert response.status_code == 201, response.text
                return response.json()["id"]

            foreign = send(other_pair, "他人對話識別字")
            send(pair, "前一輪提到散步")
            target = send(pair, "今天看了海邊照片")
            payload = {**pair, "message_id": target}
            path = "/api/v1/messages/reply-preview"
            consent = "/api/v1/messages/data-consent"
            flags = {"history_retrieval": True, "personalization_analysis": True, "reply_preview": True}
            assert client.post(path, headers=family, json=payload).status_code == 404
            configured = replace(main.settings, reply_preview_enabled=True)
            with patch.object(main, "settings", configured), patch.object(
                reply_preview, "request_natural", AsyncMock(return_value=reply_preview.NaturalReply(
                    intent="life_update", messages=["那片海有沒有浪花？"], confidence=.8,
                )),
            ) as model, patch.object(reply_preview, "request_review", AsyncMock(
                return_value=reply_preview.SafetyReview(decision="allow", issues=[])
            )) as review:
                assert client.post(path, headers=family, json=payload).status_code == 403
                for actor in (owner, family):
                    assert client.patch(consent, params=pair, headers=actor, json=flags).status_code == 200
                assert client.post(path, headers=owner, json=payload).status_code == 403
                assert client.post(path, headers=other_family, json=payload).status_code == 403
                assert client.post(path, headers=family, json={**payload, "message_id": foreign}).status_code == 404
                model.assert_not_awaited()

                before = client.get("/api/v1/messages", headers=family, params=pair).json()
                result = client.post(path, headers=family, json=payload)
                assert result.status_code == 200, result.text
                assert result.headers["cache-control"] == "no-store"
                response = result.json()
                assert response["suggested_messages"] == ["那片海有沒有浪花？"]
                assert response["source"] == "ai_generated"
                assert response["requires_human_confirmation"] and response["profile_version"] is None
                provider_context = model.await_args.args[0]
                assert [row["text"] for row in provider_context["recent_messages"]] == ["前一輪提到散步"]
                assert "他人對話識別字" not in repr(provider_context)
                assert client.get("/api/v1/messages", headers=family, params=pair).json() == before
                actor = AuthUser(**client.get("/api/v1/auth/me", headers=owner).json())

                async def withdraw(_context, _observe):
                    main.service.message_data_consent(actor, sid, fid, {"reply_preview": False})
                    return reply_preview.NaturalReply(intent="life_update", messages=["看看浪花吧"], confidence=.8)

                model.side_effect = withdraw
                assert client.post(path, headers=family, json=payload).status_code == 403
                assert client.post(path, headers=family, json=payload).status_code == 403
                assert model.await_count == 2
                review.assert_awaited_once()
    finally:
        fixtures.FamilyContactSettingsTest.tearDownClass()
