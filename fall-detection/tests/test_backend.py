import io
import os
import tempfile
import unittest

import backend.app as app_module


class FakeTTS:
    def __init__(self):
        self.calls = []

    def tts_to_file(self, **kwargs):
        self.calls.append(kwargs)
        with open(kwargs["file_path"], "wb") as output:
            output.write(b"RIFF-test")


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = self.temp_dir.name
        self.originals = {
            "DB_PATH": app_module.DB_PATH,
            "IMAGE_DIR": app_module.IMAGE_DIR,
            "VOICE_DIR": app_module.VOICE_DIR,
            "AUDIO_DIR": app_module.AUDIO_DIR,
            "API_TOKEN": app_module.API_TOKEN,
            "tts_model": app_module.tts_model,
        }
        app_module.DB_PATH = os.path.join(root, "carebot.db")
        app_module.IMAGE_DIR = os.path.join(root, "images")
        app_module.VOICE_DIR = os.path.join(root, "voices")
        app_module.AUDIO_DIR = os.path.join(root, "audio")
        app_module.API_TOKEN = ""
        app_module.tts_model = FakeTTS()
        app_module._initialized_db_paths.clear()
        os.makedirs(app_module.IMAGE_DIR)
        os.makedirs(app_module.VOICE_DIR)
        os.makedirs(app_module.AUDIO_DIR)
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()

    def tearDown(self):
        for name, value in self.originals.items():
            setattr(app_module, name, value)
        app_module._initialized_db_paths.clear()
        self.temp_dir.cleanup()

    def test_fresh_database_is_initialized_on_first_api_request(self):
        response = self.client.get("/api/events")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), [])
        self.assertTrue(os.path.exists(app_module.DB_PATH))

    def test_event_fields_are_validated(self):
        response = self.client.post(
            "/api/events",
            json={"risk": "not-a-risk", "status": "anything"},
        )

        self.assertEqual(response.status_code, 400)

    def test_voice_path_traversal_is_rejected(self):
        response = self.client.post(
            "/api/voice/speak",
            json={"text": "test", "voice_filename": "/etc/hosts"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(app_module.tts_model.calls, [])

    def test_latest_registered_voice_is_used_and_url_uses_request_host(self):
        voice_name = "family.wav"
        with open(os.path.join(app_module.VOICE_DIR, voice_name), "wb") as voice:
            voice.write(b"RIFF-voice")

        response = self.client.post(
            "/api/voice/speak",
            json={"text": "你好"},
            base_url="http://carebot.local:5001",
        )

        body = response.get_json()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(body["voice_filename"], voice_name)
        self.assertTrue(body["audio_url"].startswith("http://carebot.local:5001/"))
        self.assertEqual(len(app_module.tts_model.calls), 1)

    def test_api_token_is_enforced_when_configured(self):
        app_module.API_TOKEN = "secret"

        unauthorized = self.client.get("/api/events")
        authorized = self.client.get(
            "/api/events",
            headers={"Authorization": "Bearer secret"},
        )

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(authorized.status_code, 200)

    def test_voice_samples_are_not_public_static_files(self):
        with open(os.path.join(app_module.VOICE_DIR, "private.wav"), "wb") as voice:
            voice.write(b"private")

        response = self.client.get("/static/voices/private.wav")
        self.assertEqual(response.status_code, 404)

    def test_voice_upload_rejects_unsupported_extension(self):
        response = self.client.post(
            "/api/voice/register",
            data={"file": (io.BytesIO(b"text"), "voice.txt")},
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()

