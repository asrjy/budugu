import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from budugu.bridge import Handler
from budugu.clients import OpenRouter


ZONE = ZoneInfo('Asia/Kolkata')
SNAPSHOT = datetime(2026,12,19,10,13,tzinfo=ZONE)


class ClockContextTests(unittest.TestCase):
    def test_live_gateway_anchors_current_date_even_with_older_conversation_context(self):
        handler = Handler.__new__(Handler)
        handler.server = Mock(api_key='fixture',budget_path=':memory:')
        handler.send_json = Mock()
        system = 'Conversation started: Thursday, June 18, 2026'
        original = [{'role':'system','content':system},
                    {'role':'user','content':'Give me today’s news from the past 24–48 hours.'}]
        with patch('budugu.bridge.datetime') as clock, patch('requests.Session.post') as post:
            clock.now.return_value = SNAPSHOT
            upstream = post.return_value.__enter__.return_value
            upstream.status_code = 200
            upstream.json.return_value = {'usage':{'cost':0.001}}
            handler.complete({'model':OpenRouter.MODEL,'messages':original,'stream':False})
            sent = post.call_args.kwargs['json']['messages']
            self.assertEqual(post.call_args.kwargs['json']['model'],OpenRouter.MODEL)
            self.assertEqual(post.call_args.kwargs['json']['reasoning']['effort'],OpenRouter.AGENT_REASONING)
            self.assertIn('Authoritative current time',sent[0]['content'])
            self.assertIn('2026-12-19',sent[0]['content'])
            self.assertIn('Past 24 hours: 2026-12-18T10:13+05:30 through 2026-12-19T10:13+05:30',
                          sent[0]['content'])
            self.assertIn('Past 48 hours: 2026-12-17T10:13+05:30 through 2026-12-19T10:13+05:30',
                          sent[0]['content'])
            self.assertIn(system,sent[0]['content'])
            self.assertEqual(sent[1],original[1])
            self.assertEqual(original[0]['content'],system)

    def test_search_has_same_clock_and_keeps_explicit_historical_queries(self):
        client = OpenRouter('fixture',':memory:')
        self.addCleanup(client.db.close)
        self.addCleanup(client.session.close)
        query = 'Find the releases published June 17–18, 2026.'
        with patch('budugu.clients.datetime',create=True) as clock, patch.object(client.session,'post') as post:
            clock.now.return_value = SNAPSHOT
            post.return_value.status_code = 200
            post.return_value.json.return_value = {
                'usage':{'cost':0.002,'server_tool_use_details':{'web_search_requests':1}},
                'choices':[{'message':{'content':'A historical release.','annotations':[
                    {'type':'url_citation','url':'https://example.org/release'},
                ]}}]}
            client.search('2026-12',query,[])
            sent = post.call_args.kwargs['json']['messages']
            self.assertIn('2026-12-19',sent[0]['content'])
            self.assertIn('2026-12-17',sent[0]['content'])
            self.assertEqual(sent[1]['content'],query)

    def test_midnight_rollover_is_resolved_in_indian_time(self):
        handler = Handler.__new__(Handler)
        handler.server = Mock(api_key='fixture',budget_path=':memory:')
        handler.send_json = Mock()
        with patch('budugu.bridge.datetime') as clock, patch('requests.Session.post') as post:
            clock.now.return_value = datetime(2026,12,19,18,30,tzinfo=ZoneInfo('UTC')).astimezone(ZONE)
            post.return_value.__enter__.return_value.status_code = 200
            post.return_value.__enter__.return_value.json.return_value = {'usage':{'cost':0.001}}
            handler.complete({'model':OpenRouter.MODEL,'messages':[{'role':'user','content':'Today?'}]})
            sent = post.call_args.kwargs['json']['messages']
            self.assertEqual(sent[0]['role'],'system')
            self.assertIn('2026-12-20',sent[0]['content'])
            self.assertIn('Sunday',sent[0]['content'])
