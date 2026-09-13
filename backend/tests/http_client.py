from fastapi.testclient import TestClient as BaseTestClient


class TestClient(BaseTestClient):
    __test__ = False

    def __init__(self, *args, **kwargs):
        kwargs["headers"] = {"X-VoCare-CSRF": "1", **kwargs.get("headers", {})}
        super().__init__(*args, **kwargs)
