from __future__ import annotations

import json
import logging
import re

from fastapi.testclient import TestClient

from agronomy_agent.server.app import create_app
from agronomy_agent.server.services import chat_service
from agronomy_agent.server.settings import build_settings

OWNER = {'X-Agronomy-User-Email': 'synthetic-repair-owner@example.test'}


def test_opaque_stream_failure_binds_public_reference_to_safe_diagnostic(tmp_path, monkeypatch, caplog):
    settings = build_settings(db_path=tmp_path / 'failure.sqlite3', artifact_root=tmp_path / 'artifacts', network_mode='offline')
    canary = 'SYNTHETIC PRIVATE PATH /synthetic/private/secret'

    def fail(*args, **kwargs):
        raise RuntimeError(canary)

    monkeypatch.setattr(chat_service, '_build_mlx_generator', fail)
    caplog.set_level(logging.ERROR)
    with TestClient(create_app(settings)) as client:
        session = client.post('/api/sessions', headers=OWNER, json={'title': 'Synthetic failure', 'consent': {}}).json()
        response = client.post('/api/sessions/' + session['session_id'] + '/turns/stream', headers=OWNER, json={
            'message': 'Explain crop rotation.',
            'mode': 'agronomic_rag',
            'model_id': settings.default_model_id,
            'rag_config': 'configs/rag.yaml',
        })
        errors = [block for block in response.text.split('\n\n') if block.startswith('event: error\n')]
        assert response.status_code == 200 and len(errors) == 1
        event = json.loads(errors[0].split('data: ', 1)[1])
        assert event['code'] == 'generation_failed'
        assert re.fullmatch('[0-9a-f]{32}', event['failure_id'])
        assert 'Refresh the conversation' in event['message']
        assert canary not in response.text and canary not in caplog.text
        assert 'failure_id=' + event['failure_id'] in caplog.text
        assert 'exception_type=RuntimeError' in caplog.text
        assert client.get('/api/sessions/' + session['session_id'], headers=OWNER).json()['turns'] == []
