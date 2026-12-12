# VisionQ tests

Developer tests. Not part of any Docker image (`tests/` is in `.dockerignore`) and not shipped to customers.

## 1. In-process (fast, no server needed)

Run inside the app image so all server dependencies are present:

```bash
# from WSL, in the repo root
docker run --rm -v "$PWD":/repo -w /repo --entrypoint sh visionq:latest -c \
  "python3 tests/test_users.py && python3 tests/test_permissions.py && python3 tests/test_security.py"
```

| File | What it checks |
|---|---|
| `test_users.py` | default `admin / villapro-2026`, create/edit/delete users, validation, last-admin protection, password reset, permission changes apply without re-login, old `customer` rows migrated |
| `test_security.py` | one check per hole from the 2026-12 review: result injection needs admin, non-admins stay in the data folder (no accounts/configs/tokens, no new model files unless Training / Detection create-edit), camera password and cache key hidden from viewers and tokens, a new password ends old sessions, TCP status per token scope |
| `test_permissions.py` | **every** API endpoint (read from the OpenAPI schema) × logged out / admin / one user per permission / no-permission user / API token. Fails on any wrong allow/deny **and on any endpoint not classified in its `EXPECTED` table** — add new endpoints there. |

## 2. Live (real server, GPU, video, model)

```bash
# WSL: start a throw-away server with fixture data copied from ~/villapro-data
bash tests/e2e/server.sh [image] [port]          # default visionq:latest 8030 (+ UDP 5590)

# WSL (UDP must reach the server): API test — tokens on a running service, counter,
# frame cache over UDP, data user project, trainer runs a real 1-epoch training
python3 tests/test_live_api.py http://localhost:8030

# Windows (needs Chrome): browser test — every kind of user in the real UI, Users screen,
# TensorRT conversion by a Training-only user; fails if the UI ever gets a 403 for an allowed module
cd tests/e2e && npm install && node ui.js http://localhost:8030 <screenshot-dir>

docker stop vq-e2e                                 # container removes itself
```

Use a **fresh** server for each live run (`server.sh` again): a CUDA error poisons the server process.
For the Jetson image under arm64 emulation: `bash tests/e2e/server.sh visionq-jetson:1.0 8030`
and `SLOW=4 SKIP_TRT=1 node ui.js …` (no GPU under emulation).

`gpu_coexist.py A|B` — diagnostic: training after / alongside a running detection service.
