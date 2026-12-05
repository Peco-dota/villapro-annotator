"""Live API test against a running test server (start it with tests/e2e/server.sh).

Covers what the in-process tests can't: a real detection service running on video with a real model,
API tokens reading live streams / controlling services / being kept out, the counter, the frame cache,
a Data user creating a project, and a Training-only user running a real (1-epoch) training.

Run:  python tests/test_live_api.py [base_url]        (stdlib only; default http://localhost:8030)
Leaves the server with users and a finished training run for tests/e2e/ui.js to continue from.
"""
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8030"
UDP_HOST = os.environ.get("UDP_HOST", "localhost")   # where the server's UDP port 5590 is reachable
SVC, CNT = "e2e_gate", "e2e_gate_counter"
passed = failed = 0


def check(cond, msg):
    global passed, failed
    print(("PASS " if cond else "FAIL ") + msg)
    passed, failed = passed + bool(cond), failed + (not cond)


def call(method, path, tok=None, body=None, query_token=False, timeout=30):
    url = BASE + path + (("&" if "?" in path else "?") + "token=" + tok if query_token and tok else "")
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if tok and not query_token:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, raw
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:300]


def first_stream_line(path, tok, prefix, query_token=True, limit=60):
    """Open a streaming endpoint and return (status, first line starting with prefix) within `limit` s."""
    url = BASE + path + ("?token=" + tok if query_token else "")
    req = urllib.request.Request(url)
    if not query_token:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=limit) as r:
            end = time.time() + limit
            while time.time() < end:
                line = r.readline().decode(errors="replace").strip()
                if line.startswith(prefix):
                    return r.status, line
            return r.status, None
    except urllib.error.HTTPError as e:
        return e.code, None


def login(u, p):
    s, b = call("POST", "/api/auth/login", body={"username": u, "password": p})
    assert s == 200, (u, s, b)
    return b["access_token"]


def wait(fn, timeout, every=2):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(every)
    return None


ADM = login("admin", "villapro-2026")

# ── setup: users, a video detection service with counter + frame cache, tokens ──
for name, perms in [("viewer", ["detection_view"]), ("operator", ["detection_view", "detection_control"]),
                    ("dataman", ["data"]), ("trainer", ["train"])]:
    call("POST", "/api/auth/users", ADM, {"username": name, "password": "secret1", "permissions": perms})
VIEW, OPER, DATA, TRAIN = (login(u, "secret1") for u in ("viewer", "operator", "dataman", "trainer"))

s, _ = call("POST", "/api/detection/services", ADM, {
    "name": SVC, "input_mode": "video", "video_path": "/villapro-data/videos/gate.mp4", "video_loop": True,
    "model_path": "/villapro-data/models/ultimate_best_yolo26n.pt", "conf_threshold": 0.4})
check(s == 201, f"admin creates video service ({s})")
s, _ = call("POST", "/api/counting/services", ADM, {"name": CNT, "source_service": SVC})
check(s == 201, f"admin creates counter ({s})")
s, _ = call("POST", "/api/detection/services", ADM, {"name": "e2e_other", "input_mode": "http",
                                                     "model_path": "/villapro-data/models/yolo26n.pt"})

def token(label, services, perms):
    s, b = call("POST", "/api/system/tokens", ADM, {"label": label, "services": services, "permissions": perms})
    assert s == 201, (s, b)
    return b["token"]

T_ALL = token("all", [], ["stream", "results", "control"])
T_RO = token("readonly", [SVC], ["stream", "results"])
T_OTHER = token("other-camera", ["e2e_other"], ["stream", "results", "control"])

# ── users: start/stop rights on a real service ──
check(call("POST", f"/api/detection/services/{SVC}/start", VIEW)[0] == 403, "viewer cannot start the service")
s, b = call("POST", f"/api/detection/services/{SVC}/start", OPER)
check(s == 200, f"operator starts the service ({s} {b})")
running = wait(lambda: call("GET", f"/api/detection/services/{SVC}/status", VIEW)[1].get("state") == "running", 120)
check(running, "service reaches 'running' (viewer can read status)")
check(call("POST", f"/api/counting/services/{CNT}/start", OPER)[0] == 200, "operator starts the counter")

# ── live results: real detections flow to a viewer and to tokens ──
s, line = first_stream_line(f"/api/detection/services/{SVC}/stream", VIEW, "data:")
check(s == 200 and line and SVC in line, f"viewer receives live SSE detections ({s})")
s, line = first_stream_line(f"/api/detection/services/{SVC}/stream", T_ALL, "data:")
check(s == 200 and line and SVC in line, f"API token receives live SSE detections ({s})")
s, line = first_stream_line(f"/api/detection/services/{SVC}/stream/ndjson", T_RO, "{", query_token=False)
check(s == 200 and line and SVC in line, f"read-only token receives NDJSON with Authorization header ({s})")
s, b = call("GET", f"/api/detection/services/{SVC}/result", T_RO)
check(s == 200, f"read-only token polls last result ({s})")
s, line = first_stream_line(f"/api/counting/services/{CNT}/stream", T_ALL, ":", limit=15)
check(s == 200, f"API token opens the counter SSE stream ({s})")
check(call("GET", f"/api/counting/services/{CNT}/status", T_RO)[0] == 200, "read-only token (scoped to camera) reads its counter")

# ── tokens: kept out where they should be ──
check(call("POST", f"/api/detection/services/{SVC}/stop", T_RO)[0] == 403, "read-only token cannot stop the service")
check(call("POST", f"/api/counting/services/{CNT}/reset", T_RO)[0] == 403, "read-only token cannot reset the counter")
check(call("GET", f"/api/detection/services/{SVC}/status", T_OTHER)[0] == 403, "token for another camera cannot read this one")
check(first_stream_line(f"/api/detection/services/{SVC}/stream", T_OTHER, "data:", limit=5)[0] == 403,
      "token for another camera cannot stream this one")
check(call("GET", f"/api/counting/services/{CNT}/status", T_OTHER)[0] == 403, "token for another camera cannot read this counter")
s, b = call("GET", "/api/detection/services", T_OTHER)
check(s == 200 and [x["name"] for x in b] == ["e2e_other"], "scoped token lists only its own service")
s, b = call("GET", "/api/detection/results/all", T_OTHER)
check(s == 200 and SVC not in b, "scoped token does not see other services in results/all")
for path in ["/api/datasets/train/history", "/api/fs/browse?path=/", "/api/auth/users", "/api/recordings",
             "/api/system/tokens", "/api/projects/recent"]:
    check(call("GET", path, T_ALL)[0] in (401, 403), f"API token kept out of {path.split('?')[0]}")
check(call("POST", "/api/detection/services", T_ALL, {"name": "x", "model_path": "x"})[0] == 403,
      "API token cannot create services")

# ── control through a token on the running service ──
check(call("POST", f"/api/counting/services/{CNT}/reset", T_ALL)[0] == 200, "control token resets the counter")
check(call("POST", f"/api/detection/services/{SVC}/video/pause", T_ALL)[0] == 200, "control token pauses the video")
check(call("POST", f"/api/detection/services/{SVC}/video/pause", T_ALL)[0] == 200, "control token resumes the video")
check(call("POST", f"/api/detection/services/{SVC}/video/pause", VIEW)[0] == 403, "viewer cannot pause the video")

# ── frame cache (UDP packet input only; own secret in the URL, no login) ──
UDP = "e2e_udp"
s, _ = call("POST", "/api/detection/services", ADM, {
    "name": UDP, "input_mode": "udp_packet", "udp_port": 5590, "cache_enabled": True,
    "model_path": "/villapro-data/models/ultimate_best_yolo26n.pt", "conf_threshold": 0.4})
check(s == 201, f"admin creates a UDP packet service with frame cache ({s})")
check(call("POST", f"/api/detection/services/{UDP}/start", OPER)[0] == 200, "operator starts the UDP service")
wait(lambda: call("GET", f"/api/detection/services/{UDP}/status", ADM)[1].get("state") == "running", 120)
frames = [call("GET", f"/api/fs/download?path=/villapro-data/udp_frames/{i:02d}.jpg", ADM)[1] for i in range(10)]
check(all(isinstance(f, bytes) and len(f) < 65000 for f in frames), "fixture frames fit in one UDP packet")
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for _ in range(3):
    for f in frames:
        sock.sendto(f, (UDP_HOST, 5590))
        time.sleep(0.2)
s, cfg = call("GET", f"/api/detection/services/{UDP}", ADM)
ct = cfg.get("cache_token", "")
s, img = call("GET", f"/api/detection/services/{UDP}/cache/latest?token={ct}")
check(s == 200 and isinstance(img, bytes) and img[:2] == b"\xff\xd8", f"frame cache returns a JPEG with its token, no login ({s} {str(img)[:80]})")
check(call("GET", f"/api/detection/services/{UDP}/cache/latest?token=wrong")[0] == 403, "frame cache rejects a wrong token")
call("POST", f"/api/detection/services/{UDP}/stop", ADM)

# ── revoked token stops working ──
check(call("DELETE", f"/api/system/tokens/{T_ALL}", ADM)[0] == 200, "admin revokes the token")
check(call("GET", f"/api/detection/services/{SVC}/status", T_ALL)[0] == 401, "revoked token is rejected")

# ── Data user: annotate project from a folder; others kept out ──
proj = {"name": "e2e_proj", "image_folders": ["/villapro-data/datasets/tiny/val/images"], "classes": ["car", "car_rear"],
        "save_path": "/villapro-data/e2e_proj.annotatex"}
check(call("POST", "/api/projects/create", TRAIN, proj)[0] == 403, "trainer cannot create an annotation project")
s, b = call("POST", "/api/projects/create", DATA, proj)
check(s == 201, f"data user creates an annotation project ({s} {str(b)[:120]})")
s, b = call("GET", "/api/projects/images?path=/villapro-data/e2e_proj.annotatex", DATA)
check(s == 200, f"data user lists the project's images ({s})")
s, b = call("GET", "/api/fs/browse?path=/villapro-data/datasets", DATA)
check(s == 200, f"data user can browse folders for the file picker ({s})")
check(call("GET", "/api/fs/browse?path=/", VIEW)[0] == 403, "viewer cannot browse server folders")

# ── Training user: real 1-epoch training on the tiny dataset ──
check(call("POST", "/api/datasets/train", DATA, {"data_yaml": "x"})[0] == 403, "data user cannot start training")
s, b = call("POST", "/api/datasets/train", TRAIN, {
    "data_yaml": "/villapro-data/datasets/tiny/data.yaml", "model": "/villapro-data/models/yolo26n.pt",
    "epochs": 1, "batch": 4, "imgsz": 320, "run_name": "e2e_train"})
check(s == 200, f"trainer starts a training run ({s} {str(b)[:120]})")
job = b.get("job_id") if isinstance(b, dict) else None
done = wait(lambda: (call("GET", f"/api/datasets/jobs/{job}", TRAIN)[1] or {}).get("status") in ("done", "failed"), 900, 5)
st, jb = call("GET", f"/api/datasets/jobs/{job}", TRAIN)
check(done and jb.get("status") == "done", f"training finishes ({jb.get('status')} {str(jb.get('error'))[:200]})")
s, hist = call("GET", "/api/datasets/train/history", TRAIN)
best = next((h.get("best_model") for h in hist if h.get("run_name", "").startswith("e2e_train")), "") if s == 200 else ""
check(best.endswith(".pt"), f"training history has the trained model ({best})")

call("POST", f"/api/counting/services/{CNT}/stop", ADM)
call("POST", f"/api/detection/services/{SVC}/stop", ADM)
print(f"\ntest_live_api: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
