import base64
import io
import shutil
import unittest
import wave
from unittest.mock import patch

import requests

from budugu.audio import audio_duration, audio_upload
from budugu.clients import BudgetExceeded, OpenRouter, RemoteError


class AudioUploadTests(unittest.TestCase):
    def test_openai_style_multipart_upload_preserves_binary_audio(self):
        audio = b'OggS\x00\xff\r\n\x80\x00'
        request = requests.Request('POST','http://localhost/v1/audio/transcriptions',
                                   data={'model':OpenRouter.TRANSCRIPTION_MODEL,'response_format':'json'},
                                   files={'file':('voice.ogg',audio,'audio/ogg')}).prepare()
        self.assertEqual(audio_upload(request.headers['Content-Type'],request.body),
                         (OpenRouter.TRANSCRIPTION_MODEL,'ogg',audio))

    @unittest.skipUnless(shutil.which('ffprobe'),'ffprobe is unavailable')
    def test_audio_duration_is_measured_from_the_uploaded_file(self):
        output = io.BytesIO()
        with wave.open(output,'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b'\x00\x00'*16000)
        self.assertAlmostEqual(audio_duration(output.getvalue(),'wav'),1.0)
        with self.assertRaises(ValueError):
            audio_duration(b'not a recording','wav')


class TranscriptionBudgetTests(unittest.TestCase):
    def setUp(self):
        self.client = OpenRouter('test',':memory:')
        self.addCleanup(self.client.db.close)
        self.addCleanup(self.client.session.close)

    def test_transcription_uses_existing_key_and_actual_usage(self):
        with patch.object(self.client.session,'post') as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {'text':'Example note','usage':{'cost':0.00003}}
            result = self.client.transcribe('2026-12','ogg',b'fixture',7.5)
            self.assertEqual(result['text'],'Example note')
            self.assertEqual(self.client.used('2026-12'),30)
            body = post.call_args.kwargs['json']
            self.assertEqual(body['model'],OpenRouter.TRANSCRIPTION_MODEL)
            self.assertEqual(base64.b64decode(body['input_audio']['data']),b'fixture')
            self.assertEqual(body['input_audio']['format'],'ogg')

    def test_transcription_respects_the_monthly_budget_and_releases_rejected_requests(self):
        with patch.object(self.client.session,'post') as post:
            post.return_value.status_code = 400
            post.return_value.ok = False
            post.return_value.json.return_value = {'error':{'message':'Invalid file'}}
            with self.assertRaises(RemoteError):
                self.client.transcribe('2026-12','ogg',b'fixture',1)
            self.assertEqual(self.client.used('2026-12'),0)
            self.client.reserve('2026-12',self.client.LIMIT-100)
            with self.assertRaises(BudgetExceeded):
                self.client.transcribe('2026-12','ogg',b'fixture',1)
            self.assertEqual(post.call_count,1)
