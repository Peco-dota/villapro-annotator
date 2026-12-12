"""Permission matrix: every API endpoint × every kind of caller.

For each route of the real app it calls the endpoint as: logged out, admin, a user holding exactly
one permission (one user per permission), a user with no permissions, and an API token. It asserts
the caller is let in (any status except 401/403) or kept out (401/403) exactly as EXPECTED says.
A route missing from EXPECTED fails the test, so new endpoints must be classified here.

Run (needs the server deps + httpx; uses a throw-away data dir):  python tests/test_permissions.py
"""
import os
import re
import sys
import tempfile

os.environ["VISIONQ_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402  (builds the app; no lifespan → no services start)
from app.auth import PERMISSIONS  # noqa: E402
from app.config import get_config  # noqa: E402
from app.db import create_user  # noqa: E402

OPEN, ANY, ADMIN = "open", "any", "admin"   # no login / any login (incl. token) / admin only
D, T = {"data"}, {"train"}
V, C, M = {"detection_view"}, {"detection_control"}, {"detection_manage"}
REC, F = {"recordings"}, {"files"}
PICKER = {"data", "train", "detection_manage", "files"}

# (METHOD, path regex) → requirement. First match wins.
EXPECTED = [
    ("POST", r"/api/auth/login", OPEN),
    ("GET", r"/api/auth/me", ANY),
    ("POST", r"/api/auth/change-password", ANY),
    ("*", r"/api/auth/(users.*|permissions)", ADMIN),
    ("GET", r"/api/system/(info|settings)", ANY),
    ("*", r"/api/system/(tokens.*|settings)", ADMIN),
    ("*", r"/api/(projects|annotations)/.*", D),
    # detection
    ("GET", r"/api/detection/services/\{name\}/cache/.*", OPEN),        # own cache token
    ("POST", r"/api/detection/results(/buffer)?", ADMIN),               # injects results → gates, counters
    ("POST", r"/api/detection/services(/\{name\}/(duplicate|debug/.*|dataset/.*|tcp/.*))?", M),
    ("DELETE", r"/api/detection/services/\{name\}", M),
    ("POST", r"/api/detection/services/\{name\}/preview/(start|stop)", V),
    ("POST", r"/api/detection/services/\{name\}/.*", C),                # start/stop/restart/recording/video
    ("DELETE", r"/api/detection/results/.*", C),
    ("GET", r"/api/detection/.*", V),
    # counting
    ("POST", r"/api/counting/services", M),
    ("DELETE", r"/api/counting/services/\{name\}", M),
    ("POST", r"/api/counting/services/\{name\}/tcp/.*", M),
    ("POST", r"/api/counting/services/\{name\}/(start|stop|reset)", C),
    ("GET", r"/api/counting/.*", V),
    # datasets
    ("*", r"/api/datasets/jobs/.*", D | T),
    ("*", r"/api/datasets/(train.*|export-tensorrt)", T),
    ("*", r"/api/datasets/.*", D),
    # files
    ("*", r"/api/fs/(home|browse|mkdir|upload)", PICKER),
    ("*", r"/api/fs/.*", F),
    ("*", r"/api/(recordings|debug-logs).*", REC),
]


def expected_for(method, path):
    for m, pat, req in EXPECTED:
        if (m == "*" or m == method) and re.fullmatch(pat, path):
            return req
    return None


def allowed(req, who):
    """who: 'anon' | 'admin' | 'token' | 'none' | <permission>"""
    if req == OPEN:
        return True
    if who == "anon":
        return False
    if req == ANY:
        return True
    if who == "admin":
        return True
    if req == ADMIN:
        return False
    if who == "token":
        return bool(req & {"detection_view", "detection_control"})
    return who in req


client = TestClient(main.app, raise_server_exceptions=False)  # a 500 still proves the caller got in
tokens = {"anon": None}
tokens["admin"] = client.post("/api/auth/login", json={"username": "admin", "password": "villapro-2026"}).json()["access_token"]
for p in PERMISSIONS + ["none"]:
    create_user(f"u_{p}", "secret1", "user", [] if p == "none" else [p])
    tokens[p] = client.post("/api/auth/login", json={"username": f"u_{p}", "password": "secret1"}).json()["access_token"]
tokens["token"] = get_config().create_token("matrix", services=[], permissions=["stream", "results", "control"])

# every endpoint, from the app's own OpenAPI schema (includes nested routers)
routes = [(m.upper(), path) for path, ops in main.app.openapi()["paths"].items() if path.startswith("/api/") for m in ops]
assert len(routes) > 100, f"only {len(routes)} endpoints found — route discovery is broken"
failures, unclassified, checked = [], [], 0
for method, path in sorted(routes):
        req = expected_for(method, path)
        if req is None:
            unclassified.append(f"{method} {path}")
            continue
        url = re.sub(r"\{[^}]+\}", "zz_none", path)
        for who, tok in tokens.items():
            params = {"token": tok} if tok else {}
            headers = {"Authorization": f"Bearer {tok}"} if tok else {}
            kw = {} if method == "GET" else {"json": {}}
            status = client.request(method, url, params=params, headers=headers, **kw).status_code
            got_in = status not in (401, 403)
            checked += 1
            if got_in != allowed(req, who):
                failures.append(f"{method} {path} as {who}: status {status}, expected "
                                f"{'access' if allowed(req, who) else 'denied'}")

print(f"routes: {len(routes)}, calls checked: {checked}")
for u in unclassified:
    print("UNCLASSIFIED", u)
for f in failures:
    print("FAIL", f)
assert not unclassified and not failures, f"{len(unclassified)} unclassified, {len(failures)} failures"
print("test_permissions: all checks passed")
