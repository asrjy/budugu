import json
import os
import re
import time
from pathlib import Path
from threading import Lock

import requests

from .clients import RemoteError


CONNECTIONS = {
    'hevy': {'base_url':'https://api.hevyapp.com', 'credential':'hevy-api-key', 'header':'api-key'},
    'garmin': {'base_url':'https://personal.connectapi.garmin.com', 'credential':'garmin-api-key',
               'header':'Authorization'},
}
GARMIN_TOKEN_PATH = '/personalapitoken-service/personal-api/personal-api-key/token'
RESPONSE_LIMIT = 512_000


class Connections:
    def __init__(self, directory):
        self.directory = Path(directory) if directory else None
        self.garmin_token = None
        self.garmin_token_until = 0
        self.garmin_lock = Lock()

    def list(self):
        return [{'name':name,'base_url':config['base_url'],'methods':['GET'],
                 'configured':self.credential(config) is not None}
                for name,config in CONNECTIONS.items()]

    def credential(self, config):
        if self.directory is not None:
            try:
                token = (self.directory/config['credential']).read_text().strip()
                if token:
                    return token
            except FileNotFoundError:
                pass
        return os.environ.get(config['credential'].upper().replace('-','_')) or None

    def garmin_authorization(self, key):
        with self.garmin_lock:
            if self.garmin_token and time.monotonic()<self.garmin_token_until:
                return 'Bearer '+self.garmin_token
            try:
                with requests.post(CONNECTIONS['garmin']['base_url']+GARMIN_TOKEN_PATH,
                                   headers={'Authorization':'ApiKey '+key},
                                   allow_redirects=False,timeout=(5,10)) as response:
                    if response.status_code!=200:
                        raise RemoteError(f'garmin token exchange returned HTTP {response.status_code}.')
                    token = response.text.strip()
                    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,16384}',token):
                        raise RemoteError('Garmin returned an unreadable access token.')
            except requests.RequestException as exc:
                raise RemoteError('Garmin authentication could not be reached.') from exc
            self.garmin_token = token
            self.garmin_token_until = time.monotonic()+23*3600
            return 'Bearer '+token

    def get(self, connection, path, query):
        config = CONNECTIONS.get(connection)
        if config is None:
            raise ValueError('Unknown API connection. Check the list of connections.')
        pattern = (r'/[a-z][a-z0-9-]*-service/[A-Za-z0-9_/-]+' if connection=='garmin'
                   else r'/v1/[A-Za-z0-9_/-]+')
        if not isinstance(path,str) or not re.fullmatch(pattern,path) or '//' in path:
            raise ValueError('Provide a documented API path and pass query parameters separately.')
        if not isinstance(query,dict) or len(query)>12 or any(
            not isinstance(value,(str,int,float,bool)) or len(str(value))>200 for value in query.values()
        ):
            raise ValueError('Provide up to 12 simple query parameters.')
        token = self.credential(config)
        if not token:
            raise ValueError(f'The {connection} connection needs a credential.')
        if connection=='garmin':
            token = self.garmin_authorization(token)
        try:
            response = requests.get(config['base_url']+path,params=query,
                                    headers={config['header']:token},allow_redirects=False,
                                    stream=True,timeout=(5,10))
            with response:
                if connection=='garmin' and response.status_code==204:
                    return None
                if connection=='garmin' and response.status_code==401:
                    with self.garmin_lock:
                        self.garmin_token_until = 0
                if response.status_code != 200:
                    raise RemoteError(f'{connection} returned HTTP {response.status_code}.')
                body = bytearray()
                for chunk in response.iter_content(chunk_size=8192):
                    body.extend(chunk)
                    if len(body)>RESPONSE_LIMIT:
                        raise ValueError('API response is too large. Request a smaller page.')
                return json.loads(body)
        except requests.RequestException as exc:
            raise RemoteError(f'{connection} could not be reached.') from exc
        except (UnicodeDecodeError,json.JSONDecodeError) as exc:
            raise RemoteError(f'{connection} returned an unreadable response.') from exc
