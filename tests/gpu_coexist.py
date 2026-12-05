"""Does training work next to detection on the same GPU?   python tests/gpu_coexist.py <A|B> [base_url]

A: run a video detection service for 20 s, stop it, then train 1 epoch.
B: train 1 epoch while the video detection service keeps running.
Needs a fresh test server (tests/e2e/server.sh) — a CUDA crash poisons the server process.
"""
import json
import sys
import time
import urllib.error
import urllib.request

MODE = sys.argv[1]
BASE = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8030"


def call(m, p, t=None, b=None):
    r = urllib.request.Request(BASE + p, method=m, data=json.dumps(b).encode() if b is not None else None,
                               headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + t} if t else {})})
    try:
        with urllib.request.urlopen(r, timeout=30) as x:
            return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200]


a = call("POST", "/api/auth/login", b={"username": "admin", "password": "villapro-2026"})[1]["access_token"]
call("POST", "/api/detection/services", a, {
    "name": "gate", "input_mode": "video", "video_path": "/villapro-data/videos/gate.mp4", "video_loop": True,
    "model_path": "/villapro-data/models/ultimate_best_yolo26n.pt"})
call("POST", "/api/detection/services/gate/start", a)
for _ in range(60):
    if call("GET", "/api/detection/services/gate/status", a)[1].get("state") == "running":
        break
    time.sleep(2)
time.sleep(20)
if MODE == "A":
    call("POST", "/api/detection/services/gate/stop", a)
    time.sleep(5)
s, b = call("POST", "/api/datasets/train", a, {"data_yaml": "/villapro-data/datasets/tiny/data.yaml",
            "model": "/villapro-data/models/yolo26n.pt", "epochs": 1, "batch": 4, "imgsz": 320, "run_name": "coexist"})
job = b["job_id"]
for _ in range(180):
    j = call("GET", f"/api/datasets/jobs/{job}", a)[1]
    if j.get("status") in ("done", "failed"):
        break
    time.sleep(5)
state = call("GET", "/api/detection/services/gate/status", a)[1].get("state")
print(f"mode {MODE}: training {j.get('status')} | detection service now: {state} | {str(j.get('error'))[:160]}")
