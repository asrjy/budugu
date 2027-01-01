import hmac
import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, Full, Queue
from threading import Thread

import requests

from .app import ZONE
from .config import bridge_port
from .audio import MAX_AUDIO_BYTES, audio_upload, audio_duration
from .clients import BudgetExceeded, OpenRouter, RemoteError, messages_with_current_time
from .integrations import Connections
from .ledger import dispatch
from . import learning
from .nutrition import calculate_portions, lookup_food_nutrition
from .nutrition_cache import lookup as cached_food_lookup
from pathlib import Path
from .spend import openrouter_key_usage


log = logging.getLogger('budugu.bridge')
PORT = 18769
PAYLOAD_LIMIT = 20_000_000
MODEL_RESERVATION = 150_000


class Bridge(ThreadingHTTPServer):
    def __init__(self, secret, api_key, budget_path, credential_directory=None, *, port=None):
        super().__init__(('127.0.0.1',bridge_port(PORT) if port is None else port), Handler)
        self.secret = secret.encode()
        self.api_key = api_key
        self.budget_path = budget_path
        self.nutrition_cache_path = Path(budget_path).parent/'nutrition-cache.sqlite'
        self.connections = Connections(credential_directory)
        self.jobs = Queue(maxsize=16)

    def process_one(self, assistant, workbook=None, notion=None):
        try:
            job,request = self.jobs.get(timeout=1)
        except Empty:
            return
        if not job.set_running_or_notify_cancel():
            return
        try:
            with assistant.db:
                response = dispatch(assistant,request,datetime.now(ZONE),workbook,notion,
                                    nutrition_cache_path=self.nutrition_cache_path)
        except (ValueError,KeyError,TypeError) as exc:
            job.set_result({'error':str(exc)[:250]})
        except (RemoteError,requests.RequestException) as exc:
            self.remember_failure(assistant,request,exc)
            error = str(exc) if isinstance(exc,RemoteError) else 'Google Sheets could not be reached.'
            job.set_result({'error':error})
        except Exception as exc:
            self.remember_failure(assistant,request,exc)
            log.exception('Ledger action failed.')
            job.set_result({'error':'The tracker could not complete this action.'})
        else:
            job.set_result({'data':response})

    @staticmethod
    def remember_failure(assistant,request,error):
        method=request.get('method','unknown')
        # Retain only structured, redacted evidence of an unexpected failure.
        try:
            with assistant.db:
                learning.failure(assistant.store,{'name':f'Ledger {method}','evidence':type(error).__name__},datetime.now(ZONE))
        except Exception:
            log.warning('Could not retain tracker failure evidence.')

    def start(self):
        Thread(target=self.serve_forever,daemon=True).start()

    def request_ledger(self, body):
        job = Future()
        try:
            self.jobs.put_nowait((job,body))
            return 200, job.result(timeout=45)
        except (Full,TimeoutError):
            job.cancel()
            return 503, {'error':'Tracker busy. Check the current entry before retrying.'}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def authorized(self):
        scheme, _, token = self.headers.get('Authorization','').partition(' ')
        return scheme=='Bearer' and hmac.compare_digest(token.encode(),self.server.secret)

    def send_json(self,status,data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):
            pass

    def do_GET(self):
        if not self.authorized():
            self.send_json(401,{'error':{'message':'Unknown credential.'}})
            return
        if self.path=='/v1/models':
            self.send_json(200,{'object':'list','data':[{'id':OpenRouter.MODEL,'object':'model','owned_by':'openai'}]})
        elif self.path=='/v1/key':
            try:
                self.send_json(200,{'data':openrouter_key_usage(self.server.api_key)})
            except RemoteError as exc:
                self.send_json(502,{'error':{'message':str(exc)}})
        else:
            self.send_json(404,{'error':{'message':'Unknown endpoint.'}})

    def do_POST(self):
        if not self.authorized():
            self.send_json(401,{'error':{'message':'Unknown credential.'}})
            return
        if self.path=='/v1/audio/transcriptions':
            self.transcribe()
            return
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0<length<=PAYLOAD_LIMIT:
                raise ValueError('Request size outside allowed range.')
            self.connection.settimeout(15)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body,dict):
                raise ValueError('Expected a JSON object.')
        except (ValueError,TimeoutError,OSError):
            self.send_json(400,{'error':{'message':'Invalid request body.'}})
            return
        if self.path=='/ledger':
            self.ledger(body)
        elif self.path=='/v1/chat/completions':
            self.complete(body)
        else:
            self.send_json(404,{'error':{'message':'Unknown endpoint.'}})

    def transcribe(self):
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0<length<=MAX_AUDIO_BYTES+65536:
                raise ValueError('Audio upload size outside allowed range.')
            self.connection.settimeout(15)
            payload = self.rfile.read(length)
            if len(payload)!=length:
                raise ValueError('Incomplete audio upload.')
            model,audio_format,audio = audio_upload(self.headers.get('Content-Type',''),payload)
            if model!=OpenRouter.TRANSCRIPTION_MODEL:
                raise ValueError('Use the configured speech-to-text model.')
            duration = audio_duration(audio,audio_format)
        except (ValueError,TimeoutError,OSError,UnicodeError) as exc:
            self.send_json(400,{'error':{'message':str(exc)[:200] or 'Invalid audio upload.'}})
            return
        budget = OpenRouter(self.server.api_key,self.server.budget_path)
        try:
            result = budget.transcribe(datetime.now(ZONE).strftime('%Y-%m'),audio_format,audio,duration)
        except BudgetExceeded:
            self.send_json(402,{'error':{'message':'Budugu has reached its AI budget or OpenRouter balance.'}})
        except RemoteError as exc:
            self.send_json(502,{'error':{'message':str(exc)}})
        else:
            log.info('Transcribed %.1f seconds of audio with %s.',duration,model)
            self.send_json(200,result)
        finally:
            budget.session.close()
            budget.db.close()

    def ledger(self,body):
        if body.get('method')=='get_openrouter_usage':
            try:
                self.send_json(200,{'data':openrouter_key_usage(self.server.api_key)})
            except RemoteError as exc:
                self.send_json(200,{'error':str(exc)})
            return
        if body.get('method')=='search_web':
            budget = OpenRouter(self.server.api_key,self.server.budget_path)
            try:
                now = datetime.now(ZONE)
                result = budget.search(now.strftime('%Y-%m'),body.get('query'),body.get('domains',[]),now=now)
            except BudgetExceeded:
                self.send_json(200,{'error':'Web search has paused for the AI budget or OpenRouter balance.'})
            except (ValueError,RemoteError) as exc:
                self.send_json(200,{'error':str(exc)})
            else:
                self.send_json(200,{'data':result})
            finally:
                budget.session.close()
                budget.db.close()
            return
        if body.get('method')=='lookup_food_nutrition':
            self.send_json(200,self.lookup_food(body))
            return
        if body.get('method')=='calculate_portions':
            try:
                self.send_json(200,{'data':calculate_portions(body.get('items'))})
            except (ValueError,OverflowError) as exc:
                self.send_json(200,{'error':str(exc)})
            return
        if body.get('method')=='list_connections':
            self.send_json(200,{'data':self.server.connections.list()})
            return
        if body.get('method')=='get_connected_api':
            try:
                data = self.server.connections.get(body['connection'],body['path'],body.get('query',{}))
            except (ValueError,KeyError,TypeError,RemoteError) as exc:
                self.send_json(200,{'error':str(exc)[:250]})
            else:
                self.send_json(200,{'data':data})
            return
        self.send_json(*self.server.request_ledger(body))

    def lookup_food(self, body):
        def find(food):
            try:
                result = cached_food_lookup(self.server.nutrition_cache_path,food,
                                            lambda name:lookup_food_nutrition(name,cached=False),
                                            body.get('refresh') is True)
            except (ValueError,RemoteError) as exc:
                return {'error':str(exc)}
            if body.get('compact') is True:
                matches = [{'fdc_id':int(match['source'].split('/')[-2]),'food':match['food']}
                           for match in result['matches']]
                return {'matches':matches}
            return result

        food = body.get('food')
        if isinstance(food,list):
            if not 1<=len(food)<=6 or not all(isinstance(name,str) for name in food):
                return {'error':'Provide one to six food names.'}
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(find,food))
            return {'data':{'foods':[{'food':name,**result} for name,result in zip(food,results)]}}
        result = find(food)
        return result if 'error' in result else {'data':result}

    def complete(self,body):
        messages = body.get('messages')
        if body.get('model')!=OpenRouter.MODEL or not isinstance(messages,list):
            self.send_json(400,{'error':{'message':f'Use the configured chat model {OpenRouter.MODEL}.'}})
            return
        fields = ('messages','tools','tool_choice','parallel_tool_calls','response_format','stream')
        request = {key:body[key] for key in fields if key in body}
        now = datetime.now(ZONE)
        request['messages'] = messages_with_current_time(messages,now)
        request.update(model=OpenRouter.MODEL,max_tokens=12288,reasoning={'effort':OpenRouter.AGENT_REASONING},
                       provider={'require_parameters':True,'max_price':{'prompt':0.12,'completion':0.60}},
                       usage={'include':True})
        if request.get('stream'):
            request['stream_options'] = {'include_usage':True}
        budget = OpenRouter(self.server.api_key,self.server.budget_path)
        try:
            try:
                held = budget.reserve(now.strftime('%Y-%m'),MODEL_RESERVATION)
            except BudgetExceeded:
                self.send_json(402,{'error':{'message':f'Budugu has reached its ${budget.limit/1_000_000:g} monthly AI budget.'}})
                return
            try:
                upstream = budget.session.post('https://openrouter.ai/api/v1/chat/completions',json=request,
                    headers={'Authorization':f'Bearer {self.server.api_key}'},stream=True,timeout=(8,85))
            except requests.RequestException:
                self.send_json(502,{'error':{'message':'OpenRouter could not be reached.'}})
                return
            with upstream:
                if upstream.status_code in (400,401,402,403,404,429):
                    budget.release(held)
                if upstream.ok and request.get('stream'):
                    self.relay_stream(upstream,budget,held)
                else:
                    try:
                        payload = upstream.json()
                    except (ValueError,requests.RequestException):
                        self.send_json(502,{'error':{'message':'OpenRouter returned an unreadable response.'}})
                        return
                    budget.settle(held,(payload.get('usage') or {}).get('cost'))
                    self.send_json(upstream.status_code,payload)
        finally:
            budget.session.close()
            budget.db.close()

    def relay_stream(self,upstream,budget,held):
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.send_header('Cache-Control','no-cache')
        self.end_headers()
        connected = True
        try:
            for line in upstream.iter_lines(chunk_size=128):
                if line.startswith(b'data:') and line[5:].strip()!=b'[DONE]':
                    try:
                        usage = json.loads(line[5:]).get('usage') or {}
                        budget.settle(held,usage.get('cost'))
                    except ValueError:
                        pass
                if connected:
                    try:
                        self.wfile.write(line+b'\n')
                        self.wfile.flush()
                    except OSError:
                        connected = False
        except requests.RequestException:
            log.warning('OpenRouter stream interrupted.')
