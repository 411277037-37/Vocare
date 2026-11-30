"""Device health (Apple 健康) in the companion's health state: minimal, consented, and never alone."""
import asyncio
import json

from app.health.device import CompositeHealthStateProvider, TurnDeviceHealthProvider, minimal_summary


class _Trend:
    async def summarize(self, user_text):
        return json.dumps({"topics": [{"category": "sleep", "summary": "最近說睡不好"}]}, ensure_ascii=False)


def test_turn_summary_is_cleared_and_restricted_to_known_keys():
    provider = TurnDeviceHealthProvider()
    provider.set_turn({"今日步數": 3200, "原始樣本": [1, 2, 3], "device": "iPhone 15", "使用原則": "隨便"})
    assert provider.current() == {"今日步數": 3200, "使用原則": provider.current()["使用原則"]}
    assert "不可判讀為疾病" in provider.current()["使用原則"]
    provider.set_turn(None)
    assert provider.current() is None
    assert minimal_summary({"來源": "Apple 健康"}) is None  # nothing measured, nothing to say


def test_composite_adds_device_summary_next_to_conversation_trends():
    device = TurnDeviceHealthProvider()
    composite = CompositeHealthStateProvider(_Trend(), device)
    plain = asyncio.run(composite.summarize("我昨天睡得怎樣"))
    assert "裝置健康摘要" not in plain
    device.set_turn({"昨晚睡眠小時": 6.5, "最近血壓": {"mmHg": "128/82", "量測時間": "11/29 08:10"}})
    state = json.loads(asyncio.run(composite.summarize("我昨天睡得怎樣")))
    assert state["topics"][0]["category"] == "sleep"
    assert state["裝置健康摘要"]["昨晚睡眠小時"] == 6.5
