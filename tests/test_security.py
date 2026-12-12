"""Security regressions found in the 2026-12 review. Run:  python tests/test_security.py  (server deps + httpx)

Each block is one finding: it fails if that hole opens again.
"""
import os
import sys
import tempfile

DATA = os.path.realpath(tempfile.mkdtemp())
os.environ["VISIONQ_DATA"] = DATA
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from app.config import get_config  # noqa: E402
from app.db import DB_PATH, create_user  # noqa: E402
from app.detection_service import ServiceConfig, get_registry  # noqa: E402
from app.routers import detection  # noqa: E402

c = TestClient(main.app, raise_server_exceptions=False)


def login(u, p):
    r = c.post("/api/auth/login", json={"username": u, "password": p})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


A = login("admin", "villapro-2026")
for perm in ("detection_view", "detection_manage", "data", "files", "train"):
    create_user("u_" + perm, "secret1", "user", ["detection_view", perm] if perm == "detection_manage" else [perm])
V, M, D, F, T = (login("u_" + p, "secret1") for p in ("detection_view", "detection_manage", "data", "files", "train"))


def svc(name, **kw):
    get_registry().upsert_config(ServiceConfig(name=name, model_path="x.pt", input_host="", input_port=0,
                                               output_host="", output_port=0, **kw))


svc("gateA", input_mode="rtsp", rtsp_user="cam", rtsp_password="CAM-PW", cache_enabled=True, cache_token="CACHE-KEY")
svc("gateB")
tok = get_config().create_token("stream-A", services=["gateA"], permissions=["stream"])
TS = {"Authorization": "Bearer " + tok}

# 1. result injection needs admin (it reaches TCP-push gate controllers and counters)
forged = {"service_name": "gateA", "gate_open": True}
assert c.post("/api/detection/results/buffer", json=forged).status_code == 401
assert c.post("/api/detection/results", json=forged, headers=V).status_code == 403
assert "gateA" not in detection._result_buffer
assert c.post("/api/detection/results/buffer", json=forged, headers=A).status_code == 200

# 2/3. non-admins stay inside the data folder and away from accounts, configs, tokens
secrets = [str(DB_PATH), str(get_config().path)]
get_config().save()
for path in secrets + ["/etc/passwd"]:
    assert c.get("/api/fs/download", headers=F, params={"path": path}).status_code == 403, path
    assert c.request("DELETE", "/api/fs/delete", headers=F, json={"path": path}).status_code == 403, path
assert os.path.isfile(DB_PATH)
assert c.get("/api/fs/download", headers=A, params={"path": str(DB_PATH)}).status_code == 200  # admin unrestricted
up = lambda who, dest, name: c.post("/api/fs/upload", headers=who, params={"dest": dest},  # noqa: E731
                                    files={"file": (name, b"x")}).status_code
assert up(D, "/usr/local/lib", "evil.pth") == 403                       # outside data folder
assert up(D, os.path.join(DATA, "config"), "x.jpg") == 403              # account/config folder
assert up(D, os.path.join(DATA, "models"), "best.pt") == 403            # model files: trusted users only
assert up(F, os.path.join(DATA, "models"), "best.pt") == 403
assert up(T, os.path.join(DATA, "models"), "best.pt") == 201
assert up(D, os.path.join(DATA, "datasets"), "img.jpg") == 201          # normal work still fine
r = c.post("/api/fs/move", headers=F, json={"src": os.path.join(DATA, "datasets", "img.jpg"),
                                               "dest": os.path.join(DATA, "models", "evil.pt")})
assert r.status_code == 403, (r.status_code, r.text)
assert c.post("/api/fs/move", headers=F, json={"src": os.path.join(DATA, "models", "best.pt"),
                                               "dest": os.path.join(DATA, "models", "old.pt")}).status_code == 200
assert c.request("DELETE", "/api/fs/delete", headers=F, json={"path": os.path.join(DATA, "models", "old.pt")}).status_code == 200
b = c.get("/api/fs/browse", headers=D).json()
assert b["cwd"] == DATA and b["parent"] is None and "datasets" in b["dirs"]
assert c.get("/api/fs/browse", headers=D, params={"path": "/"}).status_code == 403
assert c.get("/api/fs/browse", headers=A, params={"path": "/"}).status_code == 200
# project image endpoint took absolute filenames → any file
r = c.post("/api/projects/create", headers=D, json={"name": "p", "image_folders": [os.path.join(DATA, "datasets")]})
assert r.status_code == 201, r.text
proj = r.json()["path"]
assert c.get("/api/projects/images/file", headers=D, params={"path": proj, "filename": str(DB_PATH)}).status_code == 403
assert c.get("/api/projects/images/file", headers=D, params={"path": proj, "filename": "img.jpg"}).status_code == 200
assert c.post("/api/projects/save-as", headers=D, json={"path": proj, "new_path": str(DB_PATH)}).status_code == 403
assert c.post("/api/projects/create", headers=D, json={"name": "../../config/x", "image_folders": [DATA]}).status_code == 403
assert c.post("/api/datasets/export/yolo", headers=D, json={"project_path": proj, "output_dir": "/usr/local/lib"}).status_code == 403
assert c.post("/api/datasets/export/yolo", headers=D, json={"project_path": proj, "output_dir": os.path.join(DATA, "exp")}).status_code == 200

# 4. camera password and cache key only for people who may edit services
def secrets_seen(who):
    return {(s["rtsp_password"], s["cache_token"]) for s in c.get("/api/detection/services", headers=who).json()} - {("", "")}


assert secrets_seen(V) == set() and secrets_seen(TS) == set()
assert c.get("/api/detection/services/gateA", headers=V).json()["rtsp_password"] == ""
assert secrets_seen(M) == {("CAM-PW", "CACHE-KEY")} and secrets_seen(A) == {("CAM-PW", "CACHE-KEY")}

# 5. a new password ends old sessions; the person who changed it keeps working
old = login("u_train", "secret1")
r = c.post("/api/auth/change-password", headers=T, json={"current_password": "secret1", "new_password": "secret2"})
assert r.status_code == 200
assert c.get("/api/auth/me", headers=old).status_code == 401
assert c.get("/api/auth/me", headers={"Authorization": "Bearer " + r.json()["access_token"]}).status_code == 200
assert c.patch("/api/auth/users/u_data", headers=A, json={"password": "secret3"}).status_code == 200
assert c.get("/api/auth/me", headers=D).status_code == 401              # admin reset logs the user out
r = c.patch("/api/auth/users/admin", headers=A, json={"password": "newadmin"})
assert c.get("/api/auth/me", headers={"Authorization": "Bearer " + r.json()["access_token"]}).status_code == 200

# 14. TCP status only for the token's own services
detection.get_tcp_registry().get_status = lambda: [{"service": "gateA"}, {"service": "gateB"}]
TR = {"Authorization": "Bearer " + get_config().create_token("results-A", services=["gateA"], permissions=["results"])}
assert [s["service"] for s in c.get("/api/detection/tcp/status", headers=TR).json()] == ["gateA"]
assert c.get("/api/detection/tcp/status", headers=TS).json() == []    # same scope as service status

print("test_security: all checks passed")
