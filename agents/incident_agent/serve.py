"""
Production entry point: the Flask app under waitress (the Docker image runs this).

    python -m agents.incident_agent.serve [--port 8000] [--threads 16]

waitress removes X-Forwarded-* headers from requests unless the proxy is configured as trusted, so the app
never saw the client address set by the host's nginx (the login limiter counted every user as the Docker
gateway). Here waitress keeps the headers and the app's ProxyFix (AGENT_PROXY_HOPS) reads them. That is safe
because the API port is bound to 127.0.0.1 (deploy/docker-compose.yml), only the local nginx can reach it,
and nginx appends the real client address that ProxyFix takes (the last hop), so a client cannot spoof it.
"""
from __future__ import annotations

import argparse

from waitress import serve

from .flask_app import create_app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--threads", type=int, default=16, help="a streamed agent turn holds its thread for minutes")
    args = parser.parse_args()
    serve(create_app(), host=args.host, port=args.port, threads=args.threads, clear_untrusted_proxy_headers=False)


if __name__ == "__main__":
    main()
