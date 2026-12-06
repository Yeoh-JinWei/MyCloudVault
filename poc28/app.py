"""Read-only proof endpoints. Not the final CloudVault application."""
import json, pathlib
from flask import Flask, jsonify

def create_app(proof_path='/var/lib/cloudvault-poc/proof.json'):
    app=Flask(__name__)
    @app.after_request
    def headers(response):
        response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        return response
    @app.get('/health')
    def health():
        # Readiness requires the completed one-off startup proof; no storage calls on health checks.
        try: ready=json.loads(pathlib.Path(proof_path).read_text()).get('all_pass') is True
        except (OSError,ValueError): ready=False
        return jsonify(status='ready' if ready else 'pending'),200 if ready else 503
    @app.get('/proof')
    def proof():
        try: data=json.loads(pathlib.Path(proof_path).read_text())
        except (OSError,ValueError):return jsonify(status='pending'),503
        public={k:data.get(k) for k in ('s3_roundtrip','dynamodb_roundtrip','restricted_read_denied','instance_profile_credentials','shared_persistence','all_pass','node_token')}
        return jsonify(public),200 if public['all_pass'] is True else 503
    return app
