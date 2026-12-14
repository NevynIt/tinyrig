"""Loopback provider for exercising the installed Codex without an account."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tinyrig import codex


class CaptureProvider(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        if not self.path.endswith(('/responses', '/images/generations')):
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers['content-length'])))
        if self.path.endswith('/images/generations') and self.server.image_response is not None:
            self.server.image_requests.append((payload, self.headers.get('Authorization')))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(self.server.image_response).encode())
            return
        self.server.captures.append(payload)
        n = len(self.server.captures)
        item = self.server.response_item(n) or {
            'id': f'msg_{n}', 'type': 'message', 'role': 'assistant', 'status': 'completed',
            'content': [{'type': 'output_text', 'text': 'pong', 'annotations': []}],
        }
        response = {
            'id': f'resp_{n}', 'object': 'response', 'created_at': 1,
            'status': 'completed', 'model': payload['model'], 'output': [item],
            'usage': {
                'input_tokens': 9, 'input_tokens_details': {'cached_tokens': 0},
                'output_tokens': 2, 'output_tokens_details': {'reasoning_tokens': 0},
                'total_tokens': 11,
            },
        }
        events = [
            ('response.created', {'response': {**response, 'status': 'in_progress', 'output': []}}),
            ('response.output_item.added', {'output_index': 0, 'item': {**item, 'status': 'in_progress'}}),
            ('response.output_item.done', {'output_index': 0, 'item': item}),
            ('response.completed', {'response': response}),
        ]
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Connection', 'close')
        self.end_headers()
        for name, value in events:
            data = json.dumps({'type': name, **value})
            self.wfile.write(f'event: {name}\ndata: {data}\n\n'.encode())


@pytest.fixture
def native_provider(monkeypatch):
    with ThreadingHTTPServer(('127.0.0.1', 0), CaptureProvider) as provider:
        provider.captures = []
        provider.response_item = lambda _: None
        provider.requires_openai_auth = False
        provider.image_response = None
        provider.image_requests = []
        worker = threading.Thread(target=provider.serve_forever, daemon=True)
        worker.start()
        render = codex.render_config

        def isolated_test_config(cwd, seats, local_inference=None):
            port = provider.server_address[1]
            config = render(cwd, seats, local_inference)
            if provider.image_response:
                config = config.replace('[features]\n', '[features]\nenable_request_compression = false\n')
            return (f'model_provider = "probe"\nchatgpt_base_url = "http://127.0.0.1:{port}/backend-api/"\n'
                    + config + f'''
[model_providers.probe]
name = "{'OpenAI' if provider.image_response else 'TinyRig protocol capture'}"
base_url = "http://127.0.0.1:{port}"
wire_api = "responses"
supports_websockets = false
requires_openai_auth = {str(provider.requires_openai_auth).lower()}
request_max_retries = 0
stream_max_retries = 0
''')

        monkeypatch.setattr(codex, 'render_config', isolated_test_config)
        try:
            yield provider
        finally:
            provider.shutdown()
            worker.join(timeout=2)
