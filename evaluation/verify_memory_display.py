"""Isolated VoCare acceptance using only synthetic accounts and phrases."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
import wave

import httpx
import psycopg

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--agent-root', type=Path, required=True)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
root = args.agent_root.resolve()
demo = Path(__file__).resolve().parents[1]
python = Path(sys.executable)
out = args.output.resolve()
out.mkdir(parents=True, exist_ok=True)
with (out/'display-integration.json').open('x') as handle:
    handle.write('{}\n')
sys.path.insert(0, str(root))
pg=Path('/opt/homebrew/opt/postgresql@17/bin')
work=Path(tempfile.mkdtemp(prefix='vocare-display-',dir='/private/tmp'))
print('Isolated stack logs:',work,flush=True)
front=work/'frontend'
shutil.copytree(demo/'frontend',front,ignore=shutil.ignore_patterns('node_modules','dist','.env*','.wrangler','.next','test-results','playwright-report'))
(front/'node_modules').symlink_to(demo/'frontend/node_modules',target_is_directory=True)
ports={'db':55575,'agent':5300,'backend':8120,'front':5280}
origin=f'http://localhost:{ports["front"]}'
agent=f'http://127.0.0.1:{ports["agent"]}'
backend=f'http://127.0.0.1:{ports["backend"]}'
passkey=secrets.token_urlsafe(36)
rolepass=secrets.token_urlsafe(36)
dsn=f'postgresql://vocare_runtime:{rolepass}@127.0.0.1:{ports["db"]}/vocare_acceptance_test'
assert dsn.endswith('/vocare_acceptance_test')
env={k:v for k,v in os.environ.items() if not k.endswith('_FILE') and not k.startswith('PG')}
env.update(APP_ENV='development',VOCARE_SKIP_DOTENV='1',DATABASE_URL=dsn.replace('postgresql:', 'postgresql+psycopg:'),
    JWT_SECRET=secrets.token_urlsafe(48),VOCARE_AGENT_TOKEN=passkey,VOCARE_AGENT_URL=agent,VOCARE_ASSISTANT_PROVIDER='agent',
    ACCESS_TOKEN_EXPIRE_MINUTES='60',
    VOCARE_BACKEND_PROXY_TARGET=backend,VITE_API_BASE_URL='/api/v1',ALLOWED_ORIGINS=origin,
    TRUSTED_HOSTS='localhost,127.0.0.1,testserver',PUBLIC_FRONTEND_URL=origin,APP_PUBLIC_URL=origin,
    REFRESH_COOKIE_SECURE='false',MEMORY_STORAGE_BACKEND='local',MEMORY_STORAGE_LOCAL_DIR=str(work/'images'),
    WRANGLER_SEND_METRICS='false',WRANGLER_WRITE_LOGS='false',VOCARE_TEST_PASSWORD=secrets.token_urlsafe(30),
    VOCARE_ACCEPT_ORIGIN=origin,VOCARE_ACCEPT_FRONTEND=str(demo/'frontend'),HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VOCARE_STT_PROVIDER='local',VOCARE_TTS_PROVIDER='local')
env['MIGRATION_DATABASE_URL']=env['DATABASE_URL']
processes=[]
result={'scope':'Synthetic accounts, real Groq with PostgreSQL and Vite proxy. Real Chrome automated. No human operation.',
        'checks':{},'agent_source_sha256': {p:hashlib.sha256((root/p).read_bytes()).hexdigest() for p in
         ('app/agent/executor.py','app/memory/storage.py','app/memory/save_blocks.py','app/integration/server.py','app/reminiscence/runtime.py')}}

def run(name,command,**kwargs):
    with (work/name).open('w') as log:
        subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,check=True,env=env,**kwargs)

def launch(name,command,cwd):
    with (work/name).open('w') as log:
        process = subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,env=env,cwd=cwd)
        processes.append(process)
    return process

def mark(label,value=True):
    result['checks'][label]=value
    (out/'display-integration.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(label, value, flush=True)

client=httpx.Client(timeout=250,headers={'Origin':origin,'X-VoCare-CSRF':'1'})
def wait(url,headers=None):
    deadline=time.monotonic()+110
    while time.monotonic()<deadline:
        if any(proc.poll() is not None for proc in processes):raise RuntimeError('Display child failed to start; see isolated logs')
        try:
            response=client.get(url,headers=headers,timeout=2)
            if response.status_code==200:return response
        except httpx.RequestError:pass
        time.sleep(.35)
    raise TimeoutError(url)

def call(path,token=None,*,method='GET',body=None,expect=200):
    headers={'Authorization':'Bearer '+token} if token else {}
    response=client.request(method,origin+'/api/v1/'+path,headers=headers,json=body)
    if response.status_code!=expect:
        raise AssertionError((method,path.split('?')[0],response.status_code,response.json().get('detail')))
    return response.json()

def login(email):
    data=call('auth/login',method='POST',body={'email':email,'password':env['VOCARE_TEST_PASSWORD']})
    return data['user']['profile_id'],data['access_token']

def memories(account):
    senior,token=account
    return call(f'assistant/memories?senior_id={senior}',token)

def change(account,**fields):
    senior,token=account
    return call('assistant/memories',token,method='PATCH',body={'senior_id':senior,**fields})

def say(account,message):
    senior,token=account
    request_id = str(uuid4())
    response = client.post(origin+'/api/v1/assistant/respond', headers={'Authorization': 'Bearer '+token},
        json={'senior_id': senior, 'message': message, 'request_id': request_id})
    if response.status_code == 503:
        result.setdefault('reply_transport_errors', []).append({'status':503, 'synthetic_input':message})
        # Ask for the existing result. Replaying the chat can cause duplicate actions.
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            receipt = client.get(origin+f'/api/v1/assistant/requests/{request_id}?senior_id={senior}',
                                     headers={'Authorization':'Bearer '+token}, timeout=10)
            if receipt.is_success:
                payload = receipt.json()
                if payload['state'] == 'completed':
                    result['reply_transport_errors'][-1]['recovered_from_receipt'] = True
                    return payload['result']['reply']
                if payload['state'] in {'missing', 'uncertain'}:
                    break
            time.sleep(2)
    assert response.is_success, (response.status_code, response.json().get('detail'))
    payload = response.json()
    assert payload['status'] == 'completed', (message,payload['status'])
    return payload['reply']

def flush(account):
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        page=memories(account)
        if not page['pending_count']:return page
        time.sleep(.4)
    raise AssertionError('Memory extraction not drained')

def prefs(page,name):
    return [row for row in page['entries'] if row['status']=='active' and row['type']=='preference' and name in row['content']]

try:
    run('initdb.log',[pg/'initdb','-D',work/'pg','-U','vocare_owner','--auth-local=trust','--auth-host=scram-sha-256','--no-locale','-E','UTF8'])
    (work/'socket').mkdir()
    run('startup.log',[pg/'pg_ctl','-D',work/'pg','-l',work/'postgres.log','-o',f'-h 127.0.0.1 -p {ports["db"]} -k {work}/socket -c timezone=UTC','-w','start'])
    from psycopg import sql
    with psycopg.connect(host=str(work/'socket'),port=ports['db'],dbname='postgres',user='vocare_owner',autocommit=True) as connection:
        connection.execute(sql.SQL('CREATE ROLE vocare_runtime LOGIN NOSUPERUSER PASSWORD {}').format(sql.Literal(rolepass)))
        connection.execute('CREATE DATABASE vocare_acceptance_test OWNER vocare_runtime')
    run('migration.log',[python,'-m','alembic','upgrade','head'],cwd=demo/'backend')
    run('accounts.log',[python,'-c', '''import os
from sqlalchemy import text
from app.services import VoCareService
from app.database import transaction
for suffix,name in [('a','合成驗收甲'),('b','合成驗收乙')]:
    email=f'memory-accept-{suffix}@example.com'
    VoCareService().register_senior(dict(name=name,preferred_language='zh-TW',email=email,password=os.environ['VOCARE_TEST_PASSWORD']))
    with transaction() as db:db.execute(text('UPDATE user_accounts SET email_verified=true WHERE email=:email'),{'email':email})'''],cwd=demo/'backend')
    # Production stack and production LLM, with only the idle delay shortened in this isolated process.
    (work/'accept_agent.py').write_text('''import os
from app.integration.server import Registry, create_app
from app.integration.postgres import Database
class DemoAcceptanceRegistry(Registry):
    def _arguments(self):
        args=super()._arguments()
        args.memory_idle_seconds=1.0
        return args
app=create_app(DemoAcceptanceRegistry(Database(os.environ['DATABASE_URL'])))
''')
    env['PYTHONPATH']=str(work)+os.pathsep+str(root)
    agent_cmd=[python,'-m','uvicorn','accept_agent:app','--host','127.0.0.1','--port',str(ports['agent'])]
    agent_process=launch('agent.log',agent_cmd,root)
    wait(agent+'/health',{'Authorization':'Bearer '+passkey})
    launch('backend.log',[python,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(ports['backend'])],demo/'backend')
    wait(backend+'/health/ready')
    launch('frontend.log',['npm','run','dev','--','--host','127.0.0.1','--port',str(ports['front']),'--strictPort'],front)
    wait(origin)
    assert wait(origin+'/health/ready').json()['checks']=={'database':'ok','migration':'ok'}
    mark('frontend_backend_agent_postgresql_ready')
    a=login('memory-accept-a@example.com'); b=login('memory-accept-b@example.com')
    assert a[0]!=b[0] and not memories(a)['entries'] and not memories(b)['entries']
    mark('two_empty_synthetic_accounts')
    say(a,'請記住，我喜歡喝豆漿。')
    [original]=prefs(flush(a),'豆漿')
    assert original['can_block_resaving'] and not memories(b)['entries']
    mark('create_from_chat')
    assert '豆漿' in say(a,'你記得我喜歡喝什麼飲料嗎？')
    mark('recall_from_chat')
    try:
        clip=work/'input.wav'
        run('voice-input.log',['say','-v','Tingting','-o',str(work/'input.aiff'),'你記得我喜歡喝什麼飲料嗎？'])
        run('voice-format.log',['afconvert','-f','WAVE','-d','LEI16@16000',str(work/'input.aiff'),str(clip)])
        def transcribe(audio):
            response=client.post(origin+f'/api/v1/assistant/transcribe?senior_id={a[0]}',
                headers={'Authorization':'Bearer '+a[1],'Content-Type':'audio/wav'},content=audio)
            assert response.status_code==200,(response.status_code,response.text)
            return response.json()['text']
        transcript=transcribe(clip.read_bytes())
        assert '飲料' in transcript or '饮料' in transcript,transcript
        request_id=str(uuid4())
        answer=call('assistant/respond',a[1],method='POST',body={'senior_id':a[0],'message':transcript,'request_id':request_id})
        assert answer['status']=='completed' and '豆漿' in answer['reply'],answer
        audio=client.post(origin+'/api/v1/assistant/speech',headers={'Authorization':'Bearer '+a[1]},
            json={'senior_id':a[0],'request_id':request_id})
        assert audio.status_code==200 and audio.headers['content-type']=='audio/wav',(audio.status_code,audio.text[:120])
        import numpy as np
        with wave.open(io.BytesIO(audio.content)) as output:
            duration=output.getnframes()/output.getframerate()
            pcm=np.frombuffer(output.readframes(output.getnframes()),dtype='<i2').astype(float)
            assert duration>0.5 and np.sqrt(np.mean(pcm**2))>100
        spoken=transcribe(audio.content)
        assert '豆漿' in spoken or '豆浆' in spoken,spoken
        mark('wav_stt_agent_memory_tts_wav',{'stt':'local','tts':'local','audio_seconds':round(duration,3),
            'heard_preference_in_output':True,'microphone_or_speaker_used':False})
    except (AssertionError, subprocess.CalledProcessError, httpx.RequestError) as exc:
        mark('wav_stt_agent_memory_tts_wav',{'passed':False,'type':type(exc).__name__,'detail':str(exc)})
    flush(a)
    agent_process.terminate()
    agent_process.wait(timeout=35)
    processes.remove(agent_process)
    launch('agent-reloaded.log',agent_cmd,root)
    wait(agent+'/health',{'Authorization':'Bearer '+passkey})
    a=login('memory-accept-a@example.com')
    assert prefs(memories(a),'豆漿')[0]['id']==original['id']
    mark('postgresql_memory_survived_restart_with_same_id')
    try:
        assert '豆漿' in say(a,'你記得我喜歡喝什麼飲料嗎？')
        flush(a)
        reply=say(a,'照我的飲料偏好幫我選一杯。')
        flush(a)
        mark('new_login_and_agent_restart_natural_recall','豆漿' in reply)
    except AssertionError as exc:
        mark('new_login_and_agent_restart_natural_recall',{'passed':False,'detail':str(exc)})
    from app.integration.postgres import Database, PostgresMemoryStore
    database = Database(env['DATABASE_URL'])
    with database.transaction(a[0]) as connection:
        assert connection.execute('UPDATE memories SET expires_at=? WHERE id=?',
            ('2025-01-01T00:00:00+00:00',original['id'])).rowcount==1
    store = PostgresMemoryStore(database, a[0])
    assert all(row['id'] != original['id'] for row in store.retrieve_active())
    expired=memories(a)
    assert not prefs(expired,'豆漿') and any(row['id']==original['id'] and row['status']=='expired' for row in expired['entries'])
    mark('postgresql_expiry_visible_in_memory_center')
    say(a,'請記住，我喜歡喝豆漿。')
    assert prefs(flush(a),'豆漿')
    # Public context omission is asserted at the provider boundary in test_executor.py.
    mark('public_query_completes',bool(say(a,'請計算三十六除以四。')))
    flush(a)
    [original]=prefs(memories(a),'豆漿')
    change(a,memory_id=original['id'],expected_updated_at=original['updated_at'],content='使用者平常喜歡喝豆漿')
    [edited]=prefs(memories(a),'豆漿')
    assert edited['source_kind']=='user_edit' and edited['id']==original['id']
    mark('owner_preference_edit')
    env['VOCARE_TEST_EMAIL']='memory-accept-a@example.com'
    run('browser.log',['node',str(Path(__file__).with_name('browser_memory_check.mjs'))])
    mark('automated_chrome',json.loads((work/'browser.log').read_text()))
    page=memories(a)
    [rule]=page['save_blocks']
    assert not prefs(page,'豆漿') and page['enabled'] and set(rule)=={'id','created_at'}
    b=login('memory-accept-b@example.com')
    call(f'assistant/memories?senior_id={a[0]}',b[1],expect=403)
    call('assistant/memories',b[1],method='PATCH',body={'senior_id':a[0],'release_save_block_id':rule['id']},expect=403)
    call('assistant/memories',b[1],method='PATCH',body={'senior_id':b[0],'release_save_block_id':rule['id']},expect=404)
    mark('cross_account_read_and_release_rejected')
    say(a,'請記住，我平常愛喝的是豆漿。')
    say(b,'請記住，我最喜歡的飲料是豆漿。')
    assert not prefs(flush(a),'豆漿') and prefs(flush(b),'豆漿')
    mark('paraphrase_blocked_only_for_owner')
    assert change(a,release_save_block_id=rule['id'])['save_block_released']
    assert not prefs(memories(a),'豆漿')
    say(a,'請記住，我喜歡喝豆漿。')
    [restored]=prefs(flush(a),'豆漿')
    mark('release_allows_new_memory')
    say(a,'我現在不喜歡喝豆漿了，以後不要推薦給我。')
    updated=flush(a)
    assert any(row['status']=='superseded' and row['id']==restored['id'] for row in updated['entries'])
    [negative]=prefs(updated,'豆漿')
    assert '不喜歡' in negative['content'] or '不再喜歡' in negative['content']
    mark('preference_conflict_update')
    assert change(a,memory_id=negative['id'],expected_updated_at=negative['updated_at'],delete=True,pause_after_delete=True)['pause_applied']
    say(a,'請記住，我喜歡喝桂花烏龍茶。')
    paused=flush(a)
    assert not paused['enabled'] and not prefs(paused,'桂花')
    assert memories(b)['enabled'] and prefs(memories(b),'豆漿')
    assert change(a,enabled=True)['committed'] and not prefs(memories(a),'桂花')
    mark('delete_pause_and_resume_without_backfill')
    mark('complete')
    assert all(value is not False and (not isinstance(value, dict) or value.get('passed') is not False)
               for value in result['checks'].values()), 'A completed run contains a failed check'
except BaseException as exc:
    mark('failure',{'type':type(exc).__name__,'detail':str(exc)})
    raise
finally:
    client.close()
    for process in reversed(processes):process.terminate()
    for process in reversed(processes):
        try:process.wait(timeout=12)
        except subprocess.TimeoutExpired:process.kill();process.wait()
    if (work/'pg/postmaster.pid').exists():
        run('shutdown.log',[pg/'pg_ctl','-D',work/'pg','-m','fast','-w','stop'])
