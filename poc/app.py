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
        # Liveness is independent of storage dependencies to avoid replacement storms.
        return jsonify(status='alive')
    @app.get('/proof')
    def proof():
        try: data=json.loads(pathlib.Path(proof_path).read_text())
        except (OSError,ValueError):return jsonify(status='pending'),503
        public={k:data.get(k) for k in ('s3_roundtrip','dynamodb_roundtrip','restricted_read_denied','instance_profile_credentials','all_pass','node_token')}
        return jsonify(public),200 if public['all_pass'] is True else 503
    return app
