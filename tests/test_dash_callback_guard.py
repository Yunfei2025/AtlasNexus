from collections import Counter

import pytest
from dash import Dash, Input, Output, State, html

from web.services.dash_callback_guard import register_callback_guard
from web.tabs.alpha.callbacks import register_alpha_callbacks


@pytest.fixture
def dash_client():
    app = Dash(__name__, url_base_pathname='/dashboard/')
    app.layout = html.Div([html.Div(id='output'), html.Button(id='input'), html.Div(id='state')])
    register_callback_guard(app)

    @app.callback(Output('output', 'children'), Input('input', 'n_clicks'), State('state', 'children'))
    def update(clicks, state):
        return f'{clicks}: {state}'

    return app.server.test_client()


def test_valid_callback_dispatches(dash_client):
    result = dash_client.post('/dashboard/_dash-update-component', json={
        'output': 'output.children', 'outputs': {'id': 'output', 'property': 'children'},
        'inputs': [{'id': 'input', 'property': 'n_clicks', 'value': 2}],
        'state': [{'id': 'state', 'property': 'children', 'value': 'ok'}],
        'changedPropIds': ['input.n_clicks'],
    })
    assert result.status_code == 200
    assert result.get_json()['response']['output']['children'] == '2: ok'


@pytest.mark.parametrize('count', [1, 3])
def test_stale_callback_returns_actionable_conflict(dash_client, caplog, count):
    inputs = [{'id': 'input', 'property': 'n_clicks', 'value': 'private-value'}] * count
    result = dash_client.post('/dashboard/_dash-update-component', json={
        'output': 'output.children', 'inputs': inputs, 'state': [],
    })
    assert result.status_code == 409
    assert result.headers['X-AtlasNexus-Callback-Mismatch'] == '1'
    assert result.get_json()['error'] == 'callback_dependencies_changed'
    assert 'private-value' not in caplog.text


def test_alpha_callbacks_are_registered_once():
    app = Dash(__name__)
    register_alpha_callbacks(app)
    counts = Counter(entry['output'] for entry in app._callback_list)
    assert all(count == 1 for count in counts.values())
    assert any('alpha-book-positions-store.data' in key for key in counts)