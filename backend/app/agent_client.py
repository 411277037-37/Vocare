"""FastAPI gateway to the authenticated, Mac-local production Agent."""
import httpx
from fastapi import HTTPException
from app.config import settings


async def agent_request(path, *, method='POST', content_type=None, **kwargs):
    if settings.assistant_provider != 'agent' or len(settings.agent_token) < 32:
        raise HTTPException(503, '尚未啟用本機 Agent 整合服務')
    headers = {'Authorization': 'Bearer ' + settings.agent_token}
    if content_type:
        headers['Content-Type'] = content_type
    try:
        # Never retry: an interrupted response can follow a committed tool action.
        async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=5), trust_env=False) as client:
            response = await client.request(method, settings.agent_url + path, headers=headers, **kwargs)
    except httpx.HTTPError:
        raise HTTPException(503, '本機 AI 服務暫時無法連線；若已送出對話，請查詢原請求結果') from None
    if not response.is_success:
        code = response.status_code if response.status_code in {400,404,409,413,422} else 503
        messages = {400: '錄音內容或格式不正確，請重新錄製',
                    404: '找不到這張照片，可能已經刪除' if path == '/respond' else '找不到這次回覆',
                    409: '這次操作結果尚未確認，請查詢原請求', 413: '錄音超過 8 MB',
                    422: '請求欄位不正確',
                    503: ('語音辨識暫時無法使用，請稍後再試或改用文字輸入' if path == '/transcribe'
                          else '語音朗讀暫時無法使用，仍可閱讀文字回覆' if path in {'/speech', '/anam/speech'}
                          else '本機 AI 服務暫時無法完成，仍可使用其他功能')}
        raise HTTPException(code, messages[code])
    return response


async def agent_json(path, payload=None, *, method='POST', params=None):
    response = await agent_request(path, method=method, json=payload, params=params)
    return response.json()
