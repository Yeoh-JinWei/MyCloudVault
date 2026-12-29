"""Start the disposable demo on loopback. Its two random passwords stay in this terminal."""

import secrets

from app import create_app
from app.local import demo

if __name__ == "__main__":
    with demo(True) as (store, passwords):
        print("Local synthetic data resets on exit. Keep this terminal private.")
        for name, p in passwords.items():
            print(name, p)
        print("Open http://127.0.0.1:5050 in two separate browser profiles.")
        create_app(store, secrets.token_hex(32), local=True).run(
            host="127.0.0.1", port=5050, debug=False, use_reloader=False, threaded=False
        )
