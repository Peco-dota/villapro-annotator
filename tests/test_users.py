"""Self-check for accounts and permissions.  Run:  python test_users.py   (needs the server deps + httpx)"""
import os
import sqlite3
import sys
import tempfile

os.environ["VISIONQ_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import DB_PATH, init_db
from app.routers import auth, datasets, detection, fs

# A database from before permissions existed: old schema with the fixed 'customer' account.
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(DB_PATH)
con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, "
            "hashed_password TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'customer', "
            "created_at TEXT NOT NULL DEFAULT (datetime('now')))")
con.commit(); con.close()
init_db()  # migrates; table is empty so it seeds admin
app = FastAPI()
for r in (auth, datasets, detection, fs):
    app.include_router(r.router)
c = TestClient(app)


def login(u, p):
    r = c.post("/api/auth/login", json={"username": u, "password": p})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, r.json()


A, body = login("admin", "villapro-2026")
assert body["role"] == "admin" and "train" in body["permissions"]
assert c.post("/api/auth/login", json={"username": "customer", "password": "customer123"}).status_code == 401

# create a viewer: may watch detection, nothing else
r = c.post("/api/auth/users", headers=A, json={"username": "operator", "password": "secret1",
                                                "permissions": ["detection_view"]})
assert r.status_code == 201, r.text
assert c.post("/api/auth/users", headers=A, json={"username": "operator", "password": "secret1"}).status_code == 409
assert c.post("/api/auth/users", headers=A, json={"username": "x y", "password": "secret1"}).status_code == 400
assert c.post("/api/auth/users", headers=A, json={"username": "bad", "password": "secret1",
                                                  "permissions": ["root"]}).status_code == 400
O, body = login("operator", "secret1")
assert body["permissions"] == ["detection_view"]
assert c.get("/api/detection/services", headers=O).status_code == 200
assert c.post("/api/detection/services/x/start", headers=O).status_code == 403      # needs control
assert c.get("/api/datasets/train/history", headers=O).status_code == 403            # needs train
assert c.request("DELETE", "/api/fs/delete", headers=O, json={"path": "/tmp/x"}).status_code == 403  # needs files
assert c.get("/api/fs/browse", headers=O, params={"path": "/"}).status_code == 403   # picker only for modules that use it
assert c.get("/api/auth/users", headers=O).status_code == 403                        # admin only
assert c.get(f"/api/detection/services/x/stream?token={O['Authorization'][7:]}").status_code == 404  # auth ok, no service

# change takes effect without re-login
assert c.patch("/api/auth/users/operator", headers=A, json={"permissions": ["train"]}).status_code == 200
assert c.get("/api/datasets/train/history", headers=O).status_code == 200
assert c.get("/api/detection/services", headers=O).status_code == 403
assert c.get(f"/api/detection/services/x/stream?token={O['Authorization'][7:]}").status_code == 403

# admin resets password; old one stops working
assert c.patch("/api/auth/users/operator", headers=A, json={"password": "newpass"}).status_code == 200
assert c.post("/api/auth/login", json={"username": "operator", "password": "secret1"}).status_code == 401
login("operator", "newpass")

# last-admin and self protection
assert c.delete("/api/auth/users/admin", headers=A).status_code == 400
assert c.patch("/api/auth/users/admin", headers=A, json={"role": "user"}).status_code == 400

# deleted user loses access immediately
assert c.delete("/api/auth/users/operator", headers=A).status_code == 200
assert c.get("/api/datasets/train/history", headers=O).status_code == 401

# an old 'customer' row keeps its old abilities after migration
con = sqlite3.connect(DB_PATH)
con.execute("INSERT INTO users (username, hashed_password, role) VALUES ('legacy', "
            "(SELECT hashed_password FROM users WHERE username='admin'), 'customer')")
con.commit(); con.close()
L, body = login("legacy", "villapro-2026")
assert body["permissions"] == ["detection_view", "detection_control"]

print("test_users: all checks passed")
