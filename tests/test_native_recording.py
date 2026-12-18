import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from server.sessions import Sessions


class NativeRecordingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        token = secrets.token_urlsafe(24)
        self.enterContext(patch.dict(os.environ, SHENGXU_TOKEN=token, SHENGXU_DATA=str(self.root)))
        from server import app
        self.app = app
        self.sessions = Sessions(self.root, token)
        self.enterContext(patch.multiple(app, DATA=self.root, TOKEN=token, sessions=self.sessions))
        self.client = self.enterContext(TestClient(app.app, base_url='https://testserver'))
        self.headers = {'X-ShengXu-Session': self.sessions.issue(False)[0], 'X-ShengXu-Recording': secrets.token_hex(16)}

    def create(self, **kwargs):
        return self.client.post('/api/meetings', headers=self.headers, json={'topic': '原生錄音'}, **kwargs)

    def test_retry_reuses_the_same_owner_scoped_meeting(self):
        first = self.create()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()['id'], self.headers['X-ShengXu-Recording'])
        self.assertEqual(self.create().json()['id'], first.json()['id'])
        self.assertEqual(len(self.client.get('/api/meetings', headers=self.headers).json()), 1)

    def test_simultaneous_retries_do_not_create_duplicates(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: self.create(), range(2)))
        self.assertTrue(all(r.status_code == 200 for r in responses))
        self.assertEqual(len({r.json()['id'] for r in responses}), 1)

    def test_changed_settings_or_existing_web_recording_are_rejected(self):
        self.assertEqual(self.create().status_code, 200)
        self.assertEqual(self.create(params={'stream': 'true'}).status_code, 409)
        web = self.client.post('/api/meetings', headers={'X-ShengXu-Session': self.headers['X-ShengXu-Session']}).json()
        self.headers['X-ShengXu-Recording'] = web['id']
        self.assertEqual(self.create().status_code, 409)

    def test_native_retry_requires_authentication_and_a_valid_identifier(self):
        self.assertEqual(self.client.post('/api/meetings', headers={'X-ShengXu-Recording': self.headers['X-ShengXu-Recording']}).status_code, 401)
        self.headers['X-ShengXu-Recording'] = '../outside'
        self.assertEqual(self.create().status_code, 400)

    def test_capability_is_authenticated(self):
        with patch.object(self.app.local_models, 'settings', return_value={'configured': False}):
            self.assertTrue(self.client.get('/api/transcription', headers=self.headers).json()['native_recording'])
            self.assertEqual(self.client.get('/api/transcription').status_code, 401)

    def test_same_identifier_is_still_isolated_by_account(self):
        first = self.create().json()
        other = "b" * 32
        with patch.object(self.app, "auth", return_value=other):
            second = self.create()
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()['id'], first['id'])
        self.assertNotEqual(self.app.recording_root('shengxu'), self.app.recording_root(other))
        self.assertTrue((self.app.recording_root(other) / first['id'] / 'meeting.json').exists())

    def test_retry_does_not_require_the_model_to_still_be_online(self):
        settings = {'configured': True, 'summary': False, 'realtime': True, 'message': ''}
        with patch.object(self.app.local_models, 'settings', return_value=settings):
            first = self.create(params={'provider':'local','transcribe':'true','stream':'true'})
        self.assertEqual(first.status_code, 200, first.text)
        with patch.object(self.app.local_models, 'settings', side_effect=AssertionError('must return existing recording')):
            retry = self.create(params={'provider':'local','transcribe':'true','stream':'true'})
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()['id'], first.json()['id'])
