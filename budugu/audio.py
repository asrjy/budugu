"""Validate OpenAI-compatible audio uploads and measure their duration."""

import json
import math
import subprocess
import tempfile
from email import policy
from email.parser import BytesParser
from pathlib import Path


MAX_AUDIO_BYTES = 25*1024*1024
AUDIO_FORMATS = {'mp3','mp4','mpeg','mpga','m4a','wav','webm','ogg','aac','flac'}


def audio_upload(content_type,body):
    if not content_type.lower().startswith('multipart/form-data;'):
        raise ValueError('Send audio as a multipart file upload.')
    message = BytesParser(policy=policy.default).parsebytes(
        b'Content-Type: '+content_type.encode('ascii')+b'\r\nMIME-Version: 1.0\r\n\r\n'+body
    )
    if not message.is_multipart():
        raise ValueError('Invalid multipart audio upload.')
    parts = {}
    for part in message.iter_parts():
        name = part.get_param('name',header='content-disposition')
        if name in ('file','model','response_format'):
            if name in parts:
                raise ValueError('Duplicate audio upload field.')
            parts[name] = part
    try:
        file = parts['file']
        audio = file.get_payload(decode=True)
        audio_format = Path(file.get_filename() or '').suffix.lower().lstrip('.')
        model = parts['model'].get_payload(decode=True).decode('utf-8').strip()
    except (KeyError,AttributeError,UnicodeError) as exc:
        raise ValueError('Provide an audio file and transcription model.') from exc
    if audio_format not in AUDIO_FORMATS or not audio or len(audio)>MAX_AUDIO_BYTES:
        raise ValueError('Provide a supported audio file up to 25 MB.')
    return model,audio_format,audio


def audio_duration(audio,audio_format):
    """Use the installed ffprobe utility to reserve the appropriate AI budget."""
    with tempfile.NamedTemporaryFile(suffix='.'+audio_format) as temporary:
        temporary.write(audio)
        temporary.flush()
        try:
            result = subprocess.run(
                ['ffprobe','-v','error','-protocol_whitelist','file,pipe','-select_streams','a:0',
                 '-show_entries','stream=codec_type:format=duration','-of','json',temporary.name],
                capture_output=True,check=True,timeout=8,
            )
            data = json.loads(result.stdout)
            duration = float(data['format']['duration'])
            if not data.get('streams') or not math.isfinite(duration) or duration<=0:
                raise ValueError()
        except (OSError,subprocess.SubprocessError,ValueError,KeyError,TypeError) as exc:
            raise ValueError('Could not determine the audio duration. Send a valid voice note or audio file.') from exc
    return duration
