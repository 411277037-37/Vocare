"""Gateway contracts: identity, receipts, audio, and shared recurring rows."""
from dataclasses import replace
from datetime import datetime, timezone
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

import app.main as main
import app.agent_client as agent
from app.dependencies import get_current_user
from app.schemas import AuthUser
from app.services import AuthorizationError


@pytest.fixture
def gateway(monkeypatch):
    user=AuthUser(account_id=1,email='synthetic@example.com',name='測試長者',role='senior',profile_id=3,
                  is_active=True,email_verified=True,created_at=datetime.now(timezone.utc))
    class Service:
        def authorize_senior_access(self,current,senior_id,*args):
            if current.profile_id != senior_id: raise AuthorizationError('無權存取')
    monkeypatch.setattr(main,'service',Service())
    settings=replace(main.settings,assistant_provider='agent',agent_url='https://agent.test',agent_token='synthetic-test-secret-0123456789012345')
    monkeypatch.setattr(main,'settings',settings);monkeypatch.setattr(agent,'settings',settings)
    calls=[]
    async def handle(request):
        calls.append(request)
        assert request.headers['Authorization']=='Bearer '+settings.agent_token
        if request.url.path=='/respond':
            value=json.loads(request.content)
            return httpx.Response(200,json=dict(reply='已建立提醒',spoken_text='已建立提醒',request_id=value['request_id'],status='completed',route='action',sources=[]))
        if request.url.path.startswith('/receipts/'):
            return httpx.Response(200,json={'state':'completed','result':{'reply':'已建立提醒'}})
        if request.url.path=='/transcribe':
            assert request.headers['content-type']=='audio/webm'
            return httpx.Response(200,json={'text':'測試辨識內容'})
        if request.url.path=='/speech':return httpx.Response(200,content=b'RIFFsynthetic-audio')
        if request.url.path=='/anam':return httpx.Response(200,json={'configured':True,'avatars':[{'key':'hana','label':'Hana（女性）'}],'default':'hana'})
        if request.url.path=='/anam/session':return httpx.Response(200,json={'session_token':'synthetic-session'})
        if request.url.path.startswith('/anam/poster/'):return httpx.Response(200,content=b'\xff\xd8jpeg',headers={'content-type':'image/jpeg'})
        if request.url.path=='/anam/speech':return httpx.Response(200,json={'audio':'AAAA','seconds':0.1,'part':0,'parts':1,'text':'你好。'})
        if request.url.path=='/health-observations':
            return httpx.Response(200,json={'days':int(request.url.params['days']),'total':1,'entries':[{'id':1,'category':'pain','label':'疼痛','content':'最近膝蓋痛','state':'present','state_label':'提到','confidence':'high','observed_at':'2026-11-17T14:00:00+08:00'}]})
        return httpx.Response(200,json={'entries':[],'total':0,'enabled':True,'pending_count':0,'offset':0,'limit':50})
    original=httpx.AsyncClient
    monkeypatch.setattr(agent.httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handle),**kwargs))
    main.app.dependency_overrides[get_current_user]=lambda:user
    yield TestClient(main.app),calls,user
    main.app.dependency_overrides.clear()


def test_chat_routes_to_agent_with_identity_and_request_id(gateway):
    client,calls,user=gateway
    identifier=str(uuid4())
    response=client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'明天提醒我散步','request_id':identifier})
    assert response.status_code==200,response.text
    assert response.json()['request_id']==identifier
    assert json.loads(calls[0].content)['senior_id']==3
    assert client.post('/api/v1/assistant/respond',json={'senior_id':4,'message':'別人的資料'}).status_code==403
    assert len(calls)==1


def test_a_spoken_sentence_asks_the_agent_to_confirm_reminder_changes(gateway):
    client,calls,user=gateway
    identifier=str(uuid4())
    assert client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'明天提醒我散步','request_id':identifier,'confirm_reminders':True}).status_code==200
    assert json.loads(calls[-1].content)['confirm_reminders'] is True
    assert client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'明天提醒我散步'}).status_code==200
    assert json.loads(calls[-1].content)['confirm_reminders'] is False
    count=len(calls)
    assert client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'明天提醒我散步','confirm_reminders':'yes'}).status_code==422
    assert len(calls)==count

def test_receipt_lookup_is_read_only_and_audio_stays_authenticated(gateway):
    client,calls,user=gateway
    identifier=str(uuid4())
    assert client.get(f'/api/v1/assistant/requests/{identifier}?senior_id=3').json()['state']=='completed'
    assert calls[-1].method=='GET' and calls[-1].url.params['senior_id']=='3'
    transcript=client.post('/api/v1/assistant/transcribe?senior_id=3',content=b'webm',headers={'Content-Type':'audio/webm'})
    assert transcript.json()['text']=='測試辨識內容'
    response=client.post('/api/v1/assistant/speech',json={'senior_id':3,'request_id':identifier})
    assert response.content.startswith(b'RIFF') and response.headers['cache-control']=='no-store'
    count=len(calls)
    assert client.post('/api/v1/assistant/speech',json={'senior_id':4,'request_id':identifier}).status_code==403
    assert len(calls)==count


def test_the_chosen_reply_voice_reaches_the_agent_and_unknown_voices_stop_here(gateway):
    client,calls,user=gateway
    identifier=str(uuid4())
    assert client.post('/api/v1/assistant/speech',json={'senior_id':3,'request_id':identifier}).status_code==200
    assert json.loads(calls[-1].content)=={'senior_id':3,'request_id':identifier}
    assert client.post('/api/v1/assistant/speech',json={'senior_id':3,'request_id':identifier,'voice':'zm_yunjian'}).status_code==200
    assert json.loads(calls[-1].content)=={'senior_id':3,'request_id':identifier,'voice':'zm_yunjian'}
    assert client.post('/api/v1/assistant/companion/speech',json={'senior_id':3,'request_id':identifier,'part':1,'voice':'zf_xiaoyi'}).status_code==200
    assert json.loads(calls[-1].content)=={'senior_id':3,'request_id':identifier,'part':1,'voice':'zf_xiaoyi'}
    count=len(calls)
    for voice in ('zf_xiaoni','en_heart',''):
        assert client.post('/api/v1/assistant/speech',json={'senior_id':3,'request_id':identifier,'voice':voice}).status_code==422
        assert client.post('/api/v1/assistant/companion/speech',json={'senior_id':3,'request_id':identifier,'voice':voice}).status_code==422
    assert len(calls)==count

def test_memory_management_is_owner_only(gateway):
    client,calls,user=gateway
    assert client.get('/api/v1/assistant/memories?senior_id=3').status_code==200
    assert client.get('/api/v1/assistant/memories?senior_id=4').status_code==403
    family=user.model_copy(update={'role':'family'})
    main.app.dependency_overrides[get_current_user]=lambda:family
    assert client.patch('/api/v1/assistant/memories',json={'senior_id':3,'enabled':False}).status_code==403


def test_delete_pause_is_forwarded_in_one_owner_authorized_request(gateway):
    client,calls,user=gateway
    payload={'senior_id':3,'memory_id':7,'expected_updated_at':'synthetic-version','delete':True,'pause_after_delete':True}
    assert client.patch('/api/v1/assistant/memories',json=payload).status_code==200
    assert len(calls)==1 and calls[0].method=='PATCH' and json.loads(calls[0].content)==payload
    assert client.patch('/api/v1/assistant/memories',json={**payload,'senior_id':4}).status_code==403
    assert len(calls)==1


def test_family_cannot_execute_tools_through_the_chat_gateway(gateway):
    client,calls,user=gateway
    family=user.model_copy(update={'role':'family'})
    main.app.dependency_overrides[get_current_user]=lambda:family
    assert client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'建立提醒'}).status_code==403
    assert client.get(f'/api/v1/assistant/requests/{uuid4()}?senior_id=3').status_code==403
    assert client.post('/api/v1/assistant/transcribe?senior_id=3',content=b'audio').status_code==403
    assert calls==[]


def test_audio_body_is_bounded_before_it_reaches_agent(gateway):
    client,calls,user=gateway
    response=client.post('/api/v1/assistant/transcribe?senior_id=3',content=b'x'*(8*1024*1024+1),headers={'Content-Type':'audio/webm'})
    assert response.status_code==413 and calls==[]


def test_agent_transport_never_retries_a_failed_action(gateway,monkeypatch):
    client,calls,user=gateway
    attempts=[]
    async def fail(request):
        attempts.append(request)
        raise httpx.ReadTimeout('synthetic timeout')
    original=httpx.AsyncClient
    # fixture wrapped AsyncClient; restore from the wrapper's transport-independent class.
    from httpx import _client
    monkeypatch.setattr(agent.httpx,'AsyncClient',lambda **kwargs:_client.AsyncClient(transport=httpx.MockTransport(fail),**kwargs))
    response=client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'建立提醒','request_id':str(uuid4())})
    assert response.status_code==503 and len(attempts)==1


def test_a_photo_chat_forwards_the_photo_and_a_missing_photo_is_named(gateway,monkeypatch):
    client,calls,user=gateway
    response=client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'這是過年拍的','request_id':str(uuid4()),'photo_id':7})
    assert response.status_code==200 and json.loads(calls[-1].content)['photo_id']==7
    assert client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'x','photo_id':0}).status_code==422
    original=httpx.AsyncClient
    from httpx import _client
    monkeypatch.setattr(agent.httpx,'AsyncClient',lambda **kwargs:_client.AsyncClient(
        transport=httpx.MockTransport(lambda request:httpx.Response(404,json={'detail':'找不到這張照片'})),**kwargs))
    missing=client.post('/api/v1/assistant/respond',json={'senior_id':3,'message':'這是誰','photo_id':99})
    assert missing.status_code==404 and '找不到這張照片' in missing.text


def test_conversation_health_needs_the_health_permission_and_every_view_is_logged(gateway,monkeypatch):
    client,calls,user=gateway
    checks,logged=[],[]
    class Service:
        def authorize_senior_access(self,current,senior_id,permission=None,resource_type=None,*args):
            checks.append((current.role,senior_id,permission,resource_type))
            if current.role=='family' and not current.email.startswith('allowed'):raise AuthorizationError('長者尚未授權查看這項資料')
            if current.profile_id!=senior_id and current.role=='senior':raise AuthorizationError('無權存取')
        def record_data_access(self,current,senior_id,resource_type,**kwargs):logged.append((current.role,senior_id,resource_type))
    monkeypatch.setattr(main,'service',Service())
    response=client.get('/api/v1/seniors/3/conversation-health')
    assert response.status_code==200 and response.json()['entries'][0]['content']=='最近膝蓋痛'
    assert calls[-1].url.path=='/health-observations' and calls[-1].url.params['senior_id']=='3' and calls[-1].url.params['days']=='30'
    assert checks[-1]==('senior',3,'health','conversation_health') and logged==[('senior',3,'conversation_health')]
    family=user.model_copy(update={'role':'family','profile_id':8})
    main.app.dependency_overrides[get_current_user]=lambda:family
    count=len(calls)
    assert client.get('/api/v1/seniors/3/conversation-health').status_code==403 and len(calls)==count
    allowed=family.model_copy(update={'email':'allowed-family@example.com'})
    main.app.dependency_overrides[get_current_user]=lambda:allowed
    assert client.get('/api/v1/seniors/3/conversation-health?days=7').status_code==200
    assert calls[-1].url.params['days']=='7' and logged[-1]==('family',3,'conversation_health')
    assert client.get('/api/v1/seniors/3/conversation-health?days=0').status_code==422


def test_the_companion_face_is_the_senior_s_own(gateway):
    client,calls,user=gateway
    assert client.get('/api/v1/assistant/companion').json()['default']=='hana'
    assert client.post('/api/v1/assistant/companion/session',json={'avatar':'hana'}).json()=={'session_token':'synthetic-session'}
    assert json.loads(calls[-1].content)=={'avatar':'hana'}
    poster=client.get('/api/v1/assistant/companion/poster/hana')
    assert poster.status_code==200 and poster.headers['content-type']=='image/jpeg' and poster.content.startswith(b'\xff\xd8')
    identifier=str(uuid4())
    speech=client.post('/api/v1/assistant/companion/speech',json={'senior_id':3,'request_id':identifier,'part':0})
    assert speech.json()['text']=='你好。' and json.loads(calls[-1].content)=={'senior_id':3,'request_id':identifier,'part':0}
    assert client.post('/api/v1/assistant/companion/speech',json={'senior_id':4,'request_id':identifier}).status_code==403
    assert client.post('/api/v1/assistant/companion/session',json={'avatar':'../x'}).status_code==422
    family=user.model_copy(update={'role':'family'})
    main.app.dependency_overrides[get_current_user]=lambda:family
    count=len(calls)
    for response in (client.get('/api/v1/assistant/companion'),client.post('/api/v1/assistant/companion/session',json={'avatar':'hana'}),
                     client.get('/api/v1/assistant/companion/poster/hana')):
        assert response.status_code==403
    assert len(calls)==count


def test_the_adaptive_analysis_is_only_for_the_senior_themself(gateway):
    client,calls,user=gateway
    assert client.get('/api/v1/assistant/adaptive?senior_id=3&limit=10').status_code==200
    assert calls[-1].url.path=='/adaptive' and calls[-1].url.params['limit']=='10'
    count=len(calls)
    assert client.get('/api/v1/assistant/adaptive?senior_id=4').status_code==403
    assert client.get('/api/v1/assistant/adaptive?senior_id=3&limit=500').status_code==422
    assert len(calls)==count


def test_a_barge_in_report_is_only_for_the_senior_themself(gateway):
    client,calls,user=gateway
    identifier=str(uuid4())
    assert client.post(f'/api/v1/assistant/requests/{identifier}/interrupted?senior_id=3').status_code==200
    assert calls[-1].url.path==f'/turns/{identifier}/interrupted' and calls[-1].url.params['senior_id']=='3'
    count=len(calls)
    assert client.post(f'/api/v1/assistant/requests/{identifier}/interrupted?senior_id=4').status_code==403
    assert client.post('/api/v1/assistant/requests/not-a-uuid/interrupted?senior_id=3').status_code==422
    assert len(calls)==count
