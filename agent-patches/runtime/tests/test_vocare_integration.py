"""Integration against a disposable PostgreSQL database migrated by the web repo."""
import asyncio
from datetime import date, datetime, timedelta
import os
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

DSN = os.getenv('VOCARE_INTEGRATION_TEST_DATABASE_URL', '')
pytestmark = pytest.mark.skipif(not DSN, reason='Disposable PostgreSQL integration database not configured')


@pytest.fixture
def users():
    import psycopg
    from app.integration.postgres import Database
    assert DSN.rsplit('/', 1)[-1].endswith('_test')
    database = Database(DSN)
    with psycopg.connect(database.dsn) as connection:
        ids = [connection.execute("INSERT INTO public.seniors(name) VALUES ('整合測試長者') RETURNING id").fetchone()[0] for _ in range(2)]
    yield database, ids
    with psycopg.connect(database.dsn) as connection:
        connection.execute('DELETE FROM public.seniors WHERE id=ANY(%s)', (ids,))


def candidate(content='使用者喜歡散步'):
    return dict(type='preference', content=content, confidence='high', sensitive='none',
                personalization={'score':2},future_relevance={'score':2},persistence={'score':2})


def test_memory_postgres_isolation_and_durable_outbox(users):
    from app.integration.postgres import PostgresMemoryStore
    database, (a,b) = users
    one, two = [PostgresMemoryStore(database, user) for user in (a,b)]
    one.initialize();two.initialize()
    identifier = one.save_memory(candidate(),6,'我喜歡散步')
    assert one.retrieve_active()[0]['id'] == identifier
    assert two.all_memories() == []
    one.enqueue_turn('我喜歡散步','好啊',turn_id='durable-turn')
    assert PostgresMemoryStore(database,a).pending_turns()[0]['user_text'] == '我喜歡散步'
    assert two.pending_turns() == []
    with two.transaction() as connection:
        assert connection.execute('SELECT * FROM memories WHERE id=?',(identifier,)).fetchone() is None
        assert connection.raw.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()['rolsuper'] is False
    one.set_memory_enabled(False)
    assert one.pending_turns() == []
    assert two.memory_enabled() is True


def test_memory_relations_embeddings_and_health(users):
    import numpy as np
    from app.integration.postgres import PostgresMemoryStore,PostgresHealthStore
    from app.memory.semantic import MemorySemanticRetriever
    database,(a,b) = users
    store=PostgresMemoryStore(database,a);store.initialize()
    identifier=store.save_memory(candidate(),6,'喜歡散步')
    updated=candidate('使用者喜歡早上散步');updated.update(relation='update',target_memory_id=identifier)
    assert store.save_memory(updated,6,'早上散步') == identifier
    class Embedder:
        model_name='test-model'
        def embed_queries(self,texts):return np.array([[1.,0.] for _ in texts],dtype=np.float32)
    # Exercise the exact binary INSERT/ON CONFLICT used by semantic retrieval.
    with store.transaction() as connection:
        connection.execute('INSERT INTO memory_embeddings (memory_id,content,embedding,embedding_dim,embedding_model,embedding_kind,updated_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(memory_id) DO UPDATE SET content=excluded.content',
            (identifier,updated['content'],memoryview(np.array([1.,0.],dtype='<f4').tobytes()),2,'test-model','query',datetime.now().astimezone().isoformat()))
    health=PostgresHealthStore(database,a)
    value=candidate('最近睡不好');value.update(type='health',sensitive='health')
    assert health.append_candidate(value,memory_id=identifier,source_text='最近睡不好')
    assert health.count()==1 and PostgresHealthStore(database,b).count()==0
    original=store.all_memories()[0]
    store.manage_memory(identifier,expected_updated_at=original['updated_at'],delete=True)
    assert health.count()==0 and store.count()==0


def test_atomic_delete_pause_http_is_owner_scoped_and_strict(users):
    from fastapi.testclient import TestClient
    from app.integration.postgres import PostgresMemoryStore
    from app.integration.server import Registry, create_app
    database,(a,b)=users
    one,two=[PostgresMemoryStore(database,senior) for senior in (a,b)]
    one.initialize();two.initialize()
    identifier=one.save_memory(candidate(),6,'合成偏好')
    other=two.save_memory(candidate('第二位合成偏好'),6,'第二位原話')
    one.enqueue_turn('合成待整理','好的',turn_id='queued-before-delete')
    secret='integration-test-token-01234567890'
    headers={'Authorization':'Bearer '+secret}
    with TestClient(create_app(Registry(database,stack_factory=lambda *a:None),secret)) as client:
        row=one.all_memories()[0]
        payload=dict(senior_id=a,memory_id=identifier,expected_updated_at=row['updated_at'],delete=True,pause_after_delete=True)
        assert client.patch('/memories',json={**payload,'pause_after_delete':'true'},headers=headers).status_code==422
        assert client.patch('/memories',json={**payload,'expected_updated_at':'stale'},headers=headers).status_code==409
        assert one.memory_enabled() and one.count()==1
        assert client.patch('/memories',json={**payload,'senior_id':b},headers=headers).status_code==404
        saved=client.patch('/memories',json=payload,headers=headers)
        assert saved.status_code==200 and saved.json()['committed'] and saved.json()['pause_applied']
        assert one.count()==0 and not one.memory_enabled() and one.pending_turns()==[]
        assert two.count()==1 and two.memory_enabled()
        other_row=two.all_memories()[0]
        unchecked=client.patch('/memories',json=dict(senior_id=b,memory_id=other,
            expected_updated_at=other_row['updated_at'],delete=True,pause_after_delete=False),headers=headers)
        assert unchecked.status_code==200 and two.memory_enabled() and two.count()==0
        assert client.patch('/memories',json={'senior_id':a,'enabled':True},headers=headers).status_code==200
        assert one.memory_enabled() and one.pending_turns()==[]


def test_preference_save_block_http_isolated_even_with_known_rule_id(users):
    from fastapi.testclient import TestClient
    from app.integration.postgres import PostgresMemoryStore
    from app.integration.server import Registry, create_app

    database, (owner, other) = users
    store = PostgresMemoryStore(database, owner)
    store.initialize()
    row_id = store.save_memory(candidate('使用者喜歡喝烏龍茶'), 6, '我喜歡喝烏龍茶')
    secret = 'integration-test-token-01234567890'
    headers = {'Authorization': 'Bearer ' + secret}
    with TestClient(create_app(Registry(database, stack_factory=lambda *args: None), secret)) as client:
        payload = {'senior_id': owner, 'memory_id': row_id, 'expected_updated_at': store.all_memories()[0]['updated_at'],
                   'delete': True, 'block_resaving': True}
        response = client.patch('/memories', json=payload, headers=headers)
        assert response.status_code == 200 and response.json()['block_applied'] is True
        [rule] = client.get('/memories', params={'senior_id': owner}, headers=headers).json()['save_blocks']
        assert client.get('/memories', params={'senior_id': other}, headers=headers).json()['save_blocks'] == []
        release = {'senior_id': other, 'release_save_block_id': rule['id']}
        assert client.patch('/memories', json=release, headers=headers).status_code == 404
        assert len(store.management_page()['save_blocks']) == 1
        response = client.patch('/memories', json={**release, 'senior_id': owner}, headers=headers)
        assert response.status_code == 200 and response.json()['save_block_released'] is True
        assert store.count() == 0 and store.management_page()['save_blocks'] == []


def test_personalization_and_trace_are_isolated(users):
    from app.integration.postgres import PostgresPersonalizationStore,PostgresTraceStore
    from app.decision_trace import DecisionTraceRecorder
    database,(a,b)=users
    store=PostgresPersonalizationStore(database,a)
    arms=store.load_arms()
    assert len(arms)>0 and all(arm.pull_count==0 for arm in arms)
    assert PostgresPersonalizationStore(database,b).list_interactions()==[]
    traces=PostgresTraceStore(database,a)
    recorder=DecisionTraceRecorder(traces)
    identifier=recorder.start_turn(conversation_id='integration')
    assert traces.get(identifier) is not None
    assert PostgresTraceStore(database,b).get(identifier) is None


def test_reminder_tools_use_the_web_rows_and_cas(users):
    from app.integration.reminders import PostgresReminderStore
    from app.reminders.tools import ReminderTools
    from app.reminders.storage import ReminderConflictError
    database,(a,b)=users
    store=PostgresReminderStore(database,a)
    when=datetime(2026,11,16,10,tzinfo=ZoneInfo('Asia/Taipei'))
    tools=ReminderTools(store,now_provider=lambda:when)
    result=asyncio.run(tools.set_reminder('明天下午三點提醒我去散步'))
    assert result.success
    identifier=result.data['reminder_id']
    original=store.get(identifier)
    assert PostgresReminderStore(database,b).get(identifier) is None
    with database.transaction(a) as connection:
        assert connection.raw.execute('SELECT senior_id,title FROM public.reminders WHERE id=%s',(identifier,)).fetchone()['senior_id']==a
        connection.raw.execute('UPDATE public.reminders SET scheduled_at=scheduled_at+interval \'1 hour\',updated_at=clock_timestamp() WHERE id=%s',(identifier,))
    with pytest.raises(ReminderConflictError):
        store.reschedule(identifier,when+timedelta(days=3),expected_remind_at=original.remind_at)
    updated=store.get(identifier)
    with database.transaction(a) as connection:
        connection.raw.execute("INSERT INTO public.reminder_notifications (senior_id,reminder_id,scheduled_at,due_at,notified_at,action) VALUES (%s,%s,%s,%s,now(),'notified')",
                               (a, identifier, datetime.fromisoformat(updated.remind_at), datetime.fromisoformat(updated.remind_at)))
    store.resolve(identifier,'cancel',expected_remind_at=updated.remind_at,expected_status='active',expected_title=updated.title,expected_revision=updated.revision)
    assert store.list(status='active')==[]
    with database.transaction(a) as connection:
        assert connection.raw.execute('SELECT action FROM public.reminder_notifications WHERE reminder_id=%s',(identifier,)).fetchone()['action']=='skipped'


def test_recurring_creation_edit_cancel_and_idempotency(users):
    from app.integration.reminders import PostgresReminderStore
    database,(a,b)=users
    store=PostgresReminderStore(database,a)
    values=dict(request_id=uuid4().hex,confirm=True,title='散步',remind_at='2026-11-17T15:00:00+08:00',recurrence='daily')
    result=store.manage_schedule('create',values)
    assert store.manage_schedule('create',values)==result
    current=store.get(result['reminder']['id'])
    assert current.recurrence=='daily'
    edited=store.manage_schedule('edit',dict(request_id=uuid4().hex,confirm=True,id=current.id,expected_revision=current.revision,title='散步',remind_at='2026-11-18T16:00:00+08:00',recurrence='weekly'))
    assert store.get(current.id).status=='cancelled'
    replacement=store.get(edited['reminder']['id'])
    stopped=store.manage_schedule('stop_series',dict(request_id=uuid4().hex,confirm=True,id=replacement.id,expected_revision=replacement.revision))
    assert stopped['reminder']['recurrence_active'] is False
    assert store.list(status='active')==[]


@pytest.fixture
def bridge(users):
    from fastapi.testclient import TestClient
    from app.integration.server import Registry,create_app
    from app.llm.provider import ConversationHistory
    from app.integration.reminders import PostgresReminderStore
    database,ids=users
    calls=[]
    async def noop():pass
    class Session:
        def __init__(self,senior,memory):
            self.senior=senior;self.history=ConversationHistory('test')
            self.memory=SimpleNamespace(store=memory,shutdown=noop)
        async def respond(self,text,*,deliver,memory_turn_id):
            calls.append((self.senior,text))
            if text=='fail':raise RuntimeError('synthetic failure')
            reminder=PostgresReminderStore(database,self.senior).create('測試提醒',datetime.now().astimezone()+timedelta(hours=1))
            deliver(SimpleNamespace(text='已建立測試提醒',spoken_text='已建立測試提醒',status='completed',route='action',sources=(),tool_result=None))
    async def factory(senior,memory):
        memory.initialize()
        return SimpleNamespace(session=Session(senior,memory),groq=SimpleNamespace(close=noop))
    class Speech:
        async def transcribe(self,data,media_type):return '辨識測試'
        async def speech_wav(self,text,voice=None):return b'RIFF'+text.encode()
    registry=Registry(database,stack_factory=factory,speech=Speech())
    with TestClient(create_app(registry,'integration-test-token-01234567890')) as client:
        yield client,registry,ids,calls


def test_bridge_auth_idempotency_receipts_and_audio(bridge):
    client,registry,(a,b),calls=bridge
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    payload=dict(senior_id=a,message='提醒測試',request_id=str(uuid4()))
    assert client.post('/respond',json=payload).status_code==401
    first=client.post('/respond',json=payload,headers=headers)
    assert first.status_code==200,first.text
    assert client.post('/respond',json=payload,headers=headers).json()==first.json()
    assert len(calls)==1
    assert client.post('/respond',json={**payload,'message':'different'},headers=headers).status_code==409
    receipt=client.get('/receipts/'+payload['request_id'],params={'senior_id':a},headers=headers).json()
    assert receipt['state']=='completed'
    assert client.get('/receipts/'+payload['request_id'],params={'senior_id':b},headers=headers).json()['state']=='missing'
    audio=client.post('/speech',json={'senior_id':a,'request_id':payload['request_id']},headers=headers)
    assert audio.status_code==200 and audio.content.startswith(b'RIFF')
    assert client.post('/speech',json={'senior_id':b,'request_id':payload['request_id']},headers=headers).status_code==409
    assert client.post('/transcribe',content=b'audio',headers={**headers,'Content-Type':'audio/webm'}).json()=={'text':'辨識測試'}


def test_failed_turn_is_never_automatically_replayed(bridge):
    client,registry,(a,b),calls=bridge
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    payload=dict(senior_id=a,message='fail',request_id=str(uuid4()))
    assert client.post('/respond',json=payload,headers=headers).status_code==503
    assert client.post('/respond',json=payload,headers=headers).status_code==409
    assert len(calls)==1
    assert client.get('/receipts/'+payload['request_id'],params={'senior_id':a},headers=headers).json()['state']=='uncertain'


def test_reminder_times_are_worded_in_taiwan_time(users):
    # The web rows come back in UTC. Without a fixed clock the tools word a time in the offset it is
    # stored with: 「明天下午三點」 was confirmed as 「早上 7:00」 over the web path on 2026-11-17.
    from app.integration.reminders import PostgresReminderStore
    from app.reminders.tools import ReminderTools
    database,(a,b)=users
    store=PostgresReminderStore(database,a)
    tools=ReminderTools(store)
    created=asyncio.run(tools.set_reminder('明天下午三點提醒我去看牙醫'))
    assert created.success and '下午 3:00，去看牙醫' in created.message
    assert store.get(created.data['reminder_id']).remind_at.endswith('T15:00:00+08:00')
    assert '下午 3:00，去看牙醫' in asyncio.run(tools.list_reminders()).message
    moved=asyncio.run(tools.update_reminder('把看牙醫的提醒改到下午四點'))
    assert moved.success and '下午 4:00，去看牙醫' in moved.message
    daily=asyncio.run(tools.set_reminder('每天早上八點提醒我吃血壓藥'))
    assert daily.success and '每天早上 8:00，吃血壓藥' in daily.message
    with database.transaction(a) as connection:
        stored=connection.raw.execute('SELECT scheduled_at FROM public.reminders WHERE id=%s',(created.data['reminder_id'],)).fetchone()['scheduled_at']
    assert stored.astimezone(ZoneInfo('Asia/Taipei')).hour==16


def test_a_turn_that_reached_no_tool_ends_with_a_reply_and_can_be_repeated(users):
    from fastapi.testclient import TestClient
    from app.integration.server import NOTHING_DONE_REPLY,Registry,create_app
    from app.llm.provider import ConversationHistory
    database,(a,b)=users
    async def noop():pass
    reached=[]
    class Session:
        def __init__(self,memory):
            self.history=ConversationHistory('test')
            self.memory=SimpleNamespace(store=memory,shutdown=noop)
            self.executor=SimpleNamespace(tools={'set_reminder':reached.append})
        async def respond(self,text,*,deliver,memory_turn_id):
            if text=='tool then failure':self.executor.tools['set_reminder'](text)
            if text!='works':raise RuntimeError('synthetic planner failure')
            deliver(SimpleNamespace(text='好的',spoken_text='好的',status='completed',route='chat',sources=(),tool_result=None))
    async def factory(senior,memory):
        memory.initialize()
        return SimpleNamespace(session=Session(memory),groq=SimpleNamespace(close=noop))
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    with TestClient(create_app(Registry(database,stack_factory=factory),'integration-test-token-01234567890')) as client:
        failed=dict(senior_id=a,message='planner failure',request_id=str(uuid4()))
        first=client.post('/respond',json=failed,headers=headers)
        assert first.status_code==200 and first.json()['status']=='failed' and first.json()['reply']==NOTHING_DONE_REPLY
        assert client.get('/receipts/'+failed['request_id'],params={'senior_id':a},headers=headers).json()['state']=='completed'
        assert client.post('/respond',json=failed,headers=headers).json()==first.json()
        again=client.post('/respond',json=dict(senior_id=a,message='works',request_id=str(uuid4())),headers=headers)
        assert again.status_code==200 and again.json()['status']=='completed'
        # Once a tool was reached, nothing is claimed about the outcome.
        unsure=dict(senior_id=a,message='tool then failure',request_id=str(uuid4()))
        assert client.post('/respond',json=unsure,headers=headers).status_code==503
        assert client.get('/receipts/'+unsure['request_id'],params={'senior_id':a},headers=headers).json()['state']=='uncertain'
        assert reached==['tool then failure']
    # The fixed reply is not conversation: it is not restored as history after a restart.
    registry=Registry(database,stack_factory=factory)
    stack=asyncio.run(registry.stack(a))
    assert [turn['content'] for turn in stack.session.history.turns]==['works','好的']



def test_a_spoken_sentence_that_would_set_or_move_a_reminder_only_asks_until_it_is_sent_again(users):
    """Call-style voice chat (2026-11-19): the page sends what it heard without the senior reading it first."""
    from fastapi.testclient import TestClient
    from app.integration.server import Registry,create_app
    from app.llm.provider import ConversationHistory
    from app.tools.schemas import ToolResult
    database,(a,b)=users
    async def noop():pass
    written=[]
    def tool(name):
        def handler(text):
            written.append((name,text))
            return ToolResult(tool=name,success=True,message=f'{name} 完成',final=True)
        return handler
    originals={name:tool(name) for name in ('set_reminder','update_reminder','cancel_reminder','list_reminders')}
    plans={'明天下午三點提醒我吃藥':'set_reminder','把吃藥提醒改到四點':'update_reminder','取消吃藥提醒':'cancel_reminder',
           '我有哪些提醒':'list_reminders','你好':None}
    class Session:
        def __init__(self,memory):
            self.history=ConversationHistory('test');self.memory=SimpleNamespace(store=memory,shutdown=noop)
            self.executor=SimpleNamespace(tools=dict(originals))
        async def respond(self,text,*,deliver,memory_turn_id):
            name=plans[text]
            if name is None:
                return deliver(SimpleNamespace(text='你好呀',spoken_text='你好呀',status='completed',route='chat',sources=(),tool_result=None))
            result=self.executor.tools[name](text)  # what the executor does with the planner's tool
            deliver(SimpleNamespace(text=result.message,spoken_text=result.message,status='completed' if result.success else 'tool_failed',
                                    route='action',sources=(),tool_result=result))
    async def factory(senior,memory):
        memory.initialize()
        return SimpleNamespace(session=Session(memory),groq=SimpleNamespace(close=noop))
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    registry=Registry(database,stack_factory=factory)
    def say(message,confirm,request_id=None):
        body=dict(senior_id=a,message=message,request_id=request_id or str(uuid4()),confirm_reminders=confirm)
        return client.post('/respond',json=body,headers=headers)
    with TestClient(create_app(registry,'integration-test-token-01234567890')) as client:
        asked=say('明天下午三點提醒我吃藥',True)
        assert asked.status_code==200 and asked.json()['status']=='needs_confirmation'
        assert '要幫您設定這個提醒嗎' in asked.json()['reply'] and '「明天下午三點提醒我吃藥」' in asked.json()['spoken_text']
        assert written==[]
        moved=say('把吃藥提醒改到四點',True).json()
        assert moved['status']=='needs_confirmation' and '要幫您修改這個提醒嗎' in moved['reply'] and written==[]
        # Only for that turn: the tools are the stack's own again, and the same sentence sent again is carried out.
        stack=asyncio.run(registry.stack(a))
        kept=dict(stack.session.executor.tools)
        assert say('把吃藥提醒改到四點',True).json()['status']=='needs_confirmation'
        assert stack.session.executor.tools==kept and written==[]
        done=say('明天下午三點提醒我吃藥',False).json()
        assert done['status']=='completed' and written==[('set_reminder','明天下午三點提醒我吃藥')]
        # Cancelling already asks for 「確定」, reading the list changes nothing, and chat is answered at once.
        assert say('取消吃藥提醒',True).json()['status']=='completed'
        assert say('我有哪些提醒',True).json()['status']=='completed'
        assert say('你好',True).json()['reply']=='你好呀'
        assert [name for name,_ in written]==['set_reminder','cancel_reminder','list_reminders']
        # The flag is part of the request: the same id cannot come back as a sentence that runs at once.
        identifier=str(uuid4())
        assert say('明天下午三點提醒我吃藥',True,identifier).json()['status']=='needs_confirmation'
        assert say('明天下午三點提醒我吃藥',False,identifier).status_code==409
    # A question that was never answered is not conversation for the next turn.
    restarted=asyncio.run(Registry(database,stack_factory=factory).stack(a))
    assert '要幫您設定這個提醒嗎' not in ''.join(turn['content'] for turn in restarted.session.history.turns)

@pytest.fixture
def photo_bridge(users):
    """A bridge whose fake session records the photo context and history each turn was given."""
    from fastapi.testclient import TestClient
    from app.integration.server import Registry,create_app
    from app.llm.provider import ConversationHistory
    database,(a,b)=users
    seen=[]
    async def noop():pass
    class Session:
        def __init__(self,memory):
            self.history=ConversationHistory('test');self.memory=SimpleNamespace(store=memory,shutdown=noop)
            self.executor=SimpleNamespace(tools={})
        async def respond(self,text,*,deliver,memory_turn_id,photo_context=None):
            seen.append(dict(text=text,photo=photo_context,history=[t['content'] for t in self.history.turns]))
            if text=='edit while replying':
                with database.transaction(a) as connection:
                    connection.raw.execute("UPDATE public.memory_moments SET description='改過的描述',updated_at=clock_timestamp() WHERE id=%s",(photos[0],))
            reply='聊照片' if photo_context is not None else '一般聊天'
            deliver(SimpleNamespace(text=f'{reply}：{text}',spoken_text=reply,status='completed',route='chat',sources=(),tool_result=None))
    async def factory(senior,memory):
        memory.initialize()
        return SimpleNamespace(session=Session(memory),groq=SimpleNamespace(close=noop))
    with database.transaction(a) as connection:
        photos=[connection.raw.execute(
            "INSERT INTO public.memory_moments (senior_id,title,description,memory_date,created_by_role,created_by_name,image_status) "
            "VALUES (%s,%s,%s,%s,'family','家屬','pending') RETURNING id",(senior,title,'全家一起去日月潭',date(2019,2,5))).fetchone()['id']
            for senior,title in ((a,'日月潭全家福'),(b,'別人的照片'))]
    with TestClient(create_app(Registry(database,stack_factory=factory),'integration-test-token-01234567890')) as client:
        yield client,database,(a,b),photos,seen


def test_a_photo_turn_gets_the_photo_and_only_that_photo_s_history(photo_bridge):
    from app.integration.postgres import PostgresMemoryStore
    client,database,(a,b),(mine,other),seen=photo_bridge
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    send=lambda message,photo=None:client.post('/respond',headers=headers,json=dict(
        senior_id=a,message=message,request_id=str(uuid4()),**({'photo_id':photo} if photo else {})))
    assert send('今天天氣好').json()['reply']=='一般聊天：今天天氣好'
    first=send('這是過年拍的',mine)
    assert first.status_code==200 and first.json()['reply']=='聊照片：這是過年拍的'
    context=seen[-1]['photo']
    assert context.photo_id==str(mine) and context.title=='日月潭全家福' and context.notes=='全家一起去日月潭；這張照片由家屬「家屬」放進相簿'
    assert seen[-1]['history']==[]                      # general chat is not this photo's history
    send('我們坐了船',mine)
    assert seen[-1]['history']==['這是過年拍的','聊照片：這是過年拍的']
    send('晚上吃什麼好')
    assert seen[-1]['photo'] is None and seen[-1]['history']==['今天天氣好','一般聊天：今天天氣好']
    # The photo is linked to what is waiting for Memory, so its life stories are found with it later.
    outbox={row['user_text']:row['photo_id'] for row in PostgresMemoryStore(database,a).pending_turns()}
    assert outbox['這是過年拍的']==str(mine) and outbox['今天天氣好'] is None


def test_another_senior_s_photo_or_a_missing_one_is_not_found_and_not_recorded(photo_bridge):
    client,database,(a,b),(mine,other),seen=photo_bridge
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    for photo in (other,999999):
        identifier=str(uuid4())
        response=client.post('/respond',headers=headers,json=dict(senior_id=a,message='這是誰',request_id=identifier,photo_id=photo))
        assert response.status_code==404
        assert client.get('/receipts/'+identifier,params={'senior_id':a},headers=headers).json()['state']=='missing'
    assert seen==[]


def test_the_same_request_id_cannot_be_reused_for_another_photo(photo_bridge):
    client,database,(a,b),(mine,other),seen=photo_bridge
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    payload=dict(senior_id=a,message='這是過年拍的',request_id=str(uuid4()),photo_id=mine)
    first=client.post('/respond',headers=headers,json=payload).json()
    assert client.post('/respond',headers=headers,json=payload).json()==first
    assert client.post('/respond',headers=headers,json={k:v for k,v in payload.items() if k!='photo_id'}).status_code==409
    assert len(seen)==1


def test_a_reply_written_for_an_edited_photo_is_not_saved(photo_bridge):
    from app.integration.photos import PHOTO_CHANGED_REPLY
    from app.integration.postgres import PostgresMemoryStore
    client,database,(a,b),(mine,other),seen=photo_bridge
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    response=client.post('/respond',headers=headers,json=dict(senior_id=a,message='edit while replying',request_id=str(uuid4()),photo_id=mine))
    assert response.status_code==200 and response.json()['status']=='failed' and response.json()['reply']==PHOTO_CHANGED_REPLY
    assert PostgresMemoryStore(database,a).pending_turns()==[]
    client.post('/respond',headers=headers,json=dict(senior_id=a,message='再說一次',request_id=str(uuid4()),photo_id=mine))
    assert seen[-1]['photo'].notes.startswith('改過的描述；') and seen[-1]['history']==[]


def test_health_observations_are_listed_per_senior_without_the_senior_s_words(users):
    from fastapi.testclient import TestClient
    from app.integration.postgres import PostgresMemoryStore,PostgresHealthStore
    from app.integration.server import Registry,create_app
    database,(a,b)=users
    store=PostgresMemoryStore(database,a);store.initialize()
    identifier=store.save_memory(candidate('使用者最近膝蓋痛'),6,'我最近膝蓋好痛，走路都會痛')
    value=candidate('使用者最近膝蓋痛');value.update(type='health',sensitive='health')
    assert PostgresHealthStore(database,a).append_candidate(value,memory_id=identifier,source_text='我最近膝蓋好痛，走路都會痛')
    headers={'Authorization':'Bearer integration-test-token-01234567890'}
    with TestClient(create_app(Registry(database,stack_factory=lambda *a:None),'integration-test-token-01234567890')) as client:
        mine=client.get('/health-observations',params={'senior_id':a},headers=headers).json()
        assert mine['total']==1 and mine['days']==30
        entry=mine['entries'][0]
        from app.reminiscence.overview import HEALTH_LABELS
        assert entry['content']=='最近膝蓋痛' and entry['label']==HEALTH_LABELS[entry['category']] and entry['state_label']=='提到'
        assert entry['observed_at'].endswith('+08:00')
        assert '走路都會痛' not in str(mine)
        assert client.get('/health-observations',params={'senior_id':b},headers=headers).json()['total']==0
        assert client.get('/health-observations',params={'senior_id':a,'days':0},headers=headers).status_code==422
        assert client.get('/health-observations',params={'senior_id':a}).status_code==401
        # A planned appointment whose memory is no longer active (moved or cancelled) is not listed.
        visit_id=store.save_memory(candidate('使用者明天下午三點去看牙醫'),6,'明天下午三點提醒我去看牙醫')
        with database.transaction(a) as connection:
            connection.raw.execute("INSERT INTO health_observations (memory_id,category,content,source_text,confidence,state,observed_at,created_at) "
                "VALUES (%s,'appointment','使用者明天下午三點去看牙醫','明天下午三點提醒我去看牙醫','high','scheduled',%s,%s)",
                (visit_id,datetime.now(ZoneInfo('UTC')).isoformat(),datetime.now(ZoneInfo('UTC')).isoformat()))
        listed=lambda:[entry['state'] for entry in client.get('/health-observations',params={'senior_id':a},headers=headers).json()['entries']]
        assert sorted(listed())==['present','scheduled']
        with database.transaction(a) as connection:
            connection.raw.execute("UPDATE memories SET status='expired' WHERE id=%s",(visit_id,))
        assert listed()==['present']
        with database.transaction(a) as connection:
            connection.raw.execute("DELETE FROM health_observations WHERE memory_id=%s",(visit_id,))
            connection.raw.execute("DELETE FROM memories WHERE id=%s",(visit_id,))
        # Deleting the memory takes the observation with it.
        store.manage_memory(identifier,expected_updated_at=store.all_memories()[0]['updated_at'],delete=True)
        assert client.get('/health-observations',params={'senior_id':a},headers=headers).json()['total']==0


def test_memory_care_state_is_isolated_and_follows_deletion_in_postgres(users):
    """Memory-driven care (2026-11-30) through the PostgreSQL adapter: one senior's follow-up state, preferences
    and trace stay theirs, and deleting a memory removes its state."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from app.care.service import MemoryCareService
    from app.decision_trace.schemas import DecisionTrace
    from app.integration.postgres import PostgresMemoryStore, PostgresTraceStore
    database, (a, b) = users
    now = datetime(2026, 12, 3, 10, tzinfo=ZoneInfo('Asia/Taipei'))
    said = now - timedelta(days=2)
    one, two = [PostgresMemoryStore(database, user) for user in (a, b)]
    one.initialize(); two.initialize()
    sleep = dict(type='fact', content='使用者最近晚上睡不好', confidence='high', sensitive='health',
                 personalization={'score': 2}, future_relevance={'score': 2}, persistence={'score': 1},
                 observed_at=said.isoformat())
    memory_id = one.save_memory(sleep, 5, '我最近晚上睡不好', now=said)
    care_one, care_two = MemoryCareService(one), MemoryCareService(two)
    decision = care_one.evaluate('早安', now=now, route='chat')
    assert decision.triggered and decision.candidate.memory_id == memory_id
    assert care_one.mark_delivered(decision, '早安！最近睡得怎麼樣？', now=now)
    assert care_two.states() == {} and care_two.evaluate('早安', now=now, route='chat').candidates == ()
    care_one.observe('好多了', now=now + timedelta(minutes=1))
    assert care_one.states()[memory_id].followup_status == 'resolved'
    assert care_one.set_preferences(frequency='low').frequency == 'low'
    assert care_two.preferences().frequency == 'normal'
    assert one.management_page()['entries'][0]['care_status'] == 'resolved'
    traces = PostgresTraceStore(database, a)
    traces.insert(DecisionTrace('care-pg-trace', 'c', 'care-pg-turn', now.isoformat(), now.isoformat(),
                                memory_care=decision.trace()))
    assert traces.get('care-pg-trace').memory_care['decision']['memory_id'] == memory_id
    assert PostgresTraceStore(database, b).get('care-pg-trace') is None
    row = one.all_memories()[0]
    one.manage_memory(memory_id, expected_updated_at=row['updated_at'], delete=True)
    assert care_one.states() == {}


def test_a_barge_in_report_takes_back_care_and_feedback_in_postgres(users):
    """Voice barge-in through the registry (2026-12-01): owner's turn only, once, and the trace says so."""
    import asyncio
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from app.care.service import MemoryCareService
    from app.decision_trace.schemas import DecisionTrace
    from app.integration.postgres import PostgresMemoryStore, PostgresPersonalizationStore, PostgresTraceStore
    from app.integration.server import Registry
    from app.personalization.context import ContextFeatureBuilder
    from app.personalization.service import PersonalizationService
    from app.integration.postgres import PostgresHealthStore
    database, (a, b) = users
    now = datetime.now(ZoneInfo('Asia/Taipei'))
    memory = PostgresMemoryStore(database, a)
    memory.initialize()
    said = now - timedelta(days=2)
    memory.save_memory(dict(type='fact', content='使用者最近晚上睡不好', confidence='high', sensitive='health',
                            personalization={'score': 2}, future_relevance={'score': 2}, persistence={'score': 1},
                            observed_at=said.isoformat()), 5, '我最近晚上睡不好', now=said)
    care_service = MemoryCareService(memory)
    decision = care_service.evaluate('早安', now=now, route='chat')
    assert care_service.mark_delivered(decision, '早安！最近睡得好嗎？', now=now)
    service = PersonalizationService(store=PostgresPersonalizationStore(database, a), context_builder=ContextFeatureBuilder(
        memory_store=memory, health_store=PostgresHealthStore(database, a)))
    selection = service._select_sync('早安', care_need=0.7, care_receptivity=0.5, care_triggered=True)
    service.store.mark_delivered(selection.selection_id)
    request_id = '7d9d3c8e-1111-4a5b-9c2d-0123456789ab'
    PostgresTraceStore(database, a).insert(DecisionTrace('pg-barge', 'c', request_id, now.isoformat(), now.isoformat(),
                                                         memory_care=decision.trace()))
    registry = Registry(database)
    registry._remember_turn(a, request_id, decision, selection.selection_id)
    assert asyncio.run(registry.playback_interrupted(b, request_id))['reason'] == 'unknown_or_expired'   # not b's
    result = asyncio.run(registry.playback_interrupted(a, request_id))
    assert result == {'care_reverted': True, 'feedback_closed': True}
    assert care_service.states() == {}
    [trace] = PostgresTraceStore(database, a).list_by_turn(request_id)
    assert trace.memory_care['decision']['delivered'] is False and trace.memory_care['decision']['interrupted_before_heard']
    assert asyncio.run(registry.playback_interrupted(a, request_id))['reason'] == 'unknown_or_expired'   # only once


def test_safety_state_is_per_senior_survives_new_connections_and_keeps_no_words(users):
    """Migration 0028 (2026-12-02): forced RLS by senior; a new store (a restarted Agent) reads the same state."""
    import psycopg
    from app.agent.safety_state import SafetyStateStore
    from app.integration.postgres import PostgresMemoryStore
    database, (one_id, two_id) = users
    now = datetime(2026, 12, 2, 10, tzinfo=ZoneInfo('Asia/Taipei'))
    one, two = (SafetyStateStore(PostgresMemoryStore(database, senior)) for senior in (one_id, two_id))
    assert one.enter('self_harm', 'emergency', now=now).active
    assert two.load() is None
    assert SafetyStateStore(PostgresMemoryStore(database, one_id)).load().category == 'self_harm'   # restarted
    two.enter('physical', 'urgent', now=now)
    assert one.load().category == 'self_harm' and two.load().category == 'physical'
    assert one.resolve('caregiver_cleared', now=now).exit_reason == 'caregiver_cleared'
    assert two.load().active
    with psycopg.connect(database.dsn) as connection:
        assert connection.execute('SELECT count(*) FROM vocare_agent.safety_states').fetchone()[0] == 0   # no senior set
        columns = [row[0] for row in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='vocare_agent' "
            "AND table_name='safety_states' ORDER BY ordinal_position")]
    assert columns == ['id', 'category', 'severity', 'phase', 'started_at', 'last_event_at', 'followup_count',
                       'resolved_at', 'exit_reason', 'updated_at', 'senior_id']
    with pytest.raises(Exception):
        with database.transaction(one_id) as connection:   # another senior's row cannot be written from here
            connection.raw.execute("INSERT INTO safety_states (id, category, severity, phase, started_at, last_event_at,"
                                   " updated_at, senior_id) VALUES (1,'physical','urgent','active','t','t','t',%s)", (two_id,))


def test_a_health_reply_lists_each_article_once_in_the_answer_and_its_receipt(users):
    # 「長輩要怎麼預防跌倒？」 listed one article three times and the reply cited it as [1][3] (2026-12-03).
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from app.agent.test_executor import _result
    from app.integration.server import Registry, create_app
    from app.llm.provider import ConversationHistory
    database, (a, b) = users
    template = _result()
    def passage(source_id, title):
        return replace(template, chunk=replace(template.chunk, source_id=source_id, title=title,
                                               source_url=f'https://www.hpa.gov.tw/{source_id}'))
    passages = (passage('hpa-20033', '預防長輩跌倒'), passage('hpa-20033', '預防長輩跌倒'),
                passage('hpa-20033', '預防長輩跌倒'), passage('hpa-19872', '防跌五招'), passage('hpa-19872', '防跌五招'))
    async def noop(): pass
    class Session:
        def __init__(self, memory):
            self.history = ConversationHistory('test')
            self.memory = SimpleNamespace(store=memory, shutdown=noop)
            self.executor = SimpleNamespace(tools={})
        async def respond(self, text, *, deliver, memory_turn_id):
            deliver(SimpleNamespace(text='保持光線明亮、地面乾燥。[1][3] 每週規律運動。[4]', spoken_text='保持光線明亮、地面乾燥。每週規律運動。',
                                    status='completed', route='health_education', sources=passages, tool_result=None))
    async def factory(senior, memory):
        memory.initialize()
        return SimpleNamespace(session=Session(memory), groq=SimpleNamespace(close=noop))
    token = 'integration-test-token-01234567890'
    headers = {'Authorization': 'Bearer ' + token}
    with TestClient(create_app(Registry(database, stack_factory=factory), token)) as client:
        request = dict(senior_id=a, message='長輩要怎麼預防跌倒？', request_id=str(uuid4()))
        answer = client.post('/respond', json=request, headers=headers).json()
        assert answer['reply'] == '保持光線明亮、地面乾燥。[1] 每週規律運動。[2]'
        assert answer['spoken_text'] == '保持光線明亮、地面乾燥。每週規律運動。'
        assert [(s['number'], s['source_id'], s['title']) for s in answer['sources']] == [
            (1, 'hpa-20033', '預防長輩跌倒'), (2, 'hpa-19872', '防跌五招')]
        receipt = client.get('/receipts/' + request['request_id'], params={'senior_id': a}, headers=headers).json()
        assert receipt['state'] == 'completed' and receipt['result'] == answer
