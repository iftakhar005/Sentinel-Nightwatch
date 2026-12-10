#!/usr/bin/env python3
"""Run the service with mocked models, to replay Night 0 without spending quota.

    python tools/serve_offline.py [port]

Only the practice night's rules can be compiled; any other ruleset gets 422.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402

from app import providers  # noqa: E402
from app.main import app  # noqa: E402
from tests.mock_models import mock_call  # noqa: E402

for provider in providers.PROVIDERS.values():
    os.environ.pop(provider.key_env, None)
    os.environ.pop(provider.key_env + "S", None)
os.environ["GEMINI_API_KEY"] = "offline"  # makes the pool non-empty; it is never sent anywhere
providers.call = mock_call

uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8000, workers=1)
