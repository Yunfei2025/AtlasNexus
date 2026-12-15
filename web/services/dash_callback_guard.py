"""Detect callback requests from clients with incompatible dependency graphs."""

from flask import jsonify, request


def register_callback_guard(app):
    """Reject incompatible Dash POSTs before Dash attempts to group their arguments.

    A stale page may use the same output key as a newer callback but submit a
    different number of dependencies. Never log the submitted component values.
    """
    endpoint = app.config.routes_pathname_prefix + '_dash-update-component'

    @app.server.before_request
    def check_callback_dependencies():
        if request.method != 'POST' or request.path != endpoint:
            return None
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get('output'), str):
            return None
        callback = app.callback_map.get(body['output'])
        inputs, states = body.get('inputs'), body.get('state')
        if callback is None or not isinstance(inputs, list) or not isinstance(states, list):
            return None
        expected = len(callback['inputs']) + len(callback['state'])
        received = len(inputs) + len(states)
        if received == expected:
            return None
        app.server.logger.warning(
            'Dash callback dependency count mismatch: output=%s expected=%d received=%d',
            body['output'], expected, received,
        )
        response = jsonify(error='callback_dependencies_changed',
                           message='Dashboard dependencies changed. Save any edits and reload the page.')
        response.status_code = 409
        response.headers['X-AtlasNexus-Callback-Mismatch'] = '1'
        return response