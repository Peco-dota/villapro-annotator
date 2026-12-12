#!/usr/bin/env bash
# VisionQ – inštalácia na NVIDIA Jetson (JetPack 6).
# Spustite v priečinku s dodanými súbormi:   bash install.sh
# Skript sa dá bezpečne spustiť znova – nič neprepíše, iba doplní, čo chýba.
set -uo pipefail
cd "$(dirname "$0")"

# Port: like docker compose – shell first, then .env (so a re-run checks the port the app really uses).
PORT="${VISIONQ_PORT:-$(sed -n 's/^VISIONQ_PORT=//p' .env 2>/dev/null | tail -1)}"; PORT="${PORT:-8000}"
DATA_DIR="$PWD/villapro-data"
IMAGE_GB=24  # rozbalený obraz aplikácie (prvá inštalácia)
UPDATE_GB=8  # nová verzia – veľké základné vrstvy obrazu už na disku sú
DATA_GB=16   # rozbalené modely a dáta

step() { echo; echo -e "\033[1;36m==> $*\033[0m"; }
ok()   { echo -e "    \033[32mOK\033[0m  $*"; }
warn() { echo -e "    \033[1;33mPOZOR\033[0m  $*"; }
fail() { echo; echo -e "\033[1;31mCHYBA:\033[0m $*"; echo "Inštalácia sa zastavila. Nič sa nepokazilo – po odstránení problému spustite skript znova."; exit 1; }

IMAGE_FILE=$(ls visionq-jetson-*.tar.gz 2>/dev/null | sort -V | tail -1)
DATA_FILE=$(ls visionq-data-*.tar.gz 2>/dev/null | sort | tail -1)
[ -f docker-compose.jetson.yml ] || fail "V tomto priečinku chýba súbor docker-compose.jetson.yml."
if [ -n "$IMAGE_FILE" ]; then
  VERSION="${IMAGE_FILE#visionq-jetson-}"; VERSION="${VERSION%.tar.gz}"
else
  # inštalačné súbory mohli byť po inštalácii zmazané (manuál 5.4) – opakované spustenie použije načítanú verziu
  VERSION=$(sed -n 's/^VISIONQ_IMAGE=visionq-jetson://p' .env 2>/dev/null | tail -1)
  { [ -n "$VERSION" ] && docker image inspect "visionq-jetson:$VERSION" >/dev/null 2>&1; } \
    || fail "V tomto priečinku chýba súbor visionq-jetson-<verzia>.tar.gz."
fi
MARK="$DATA_DIR/.rozbalene-$(basename "${DATA_FILE:-none}" .tar.gz)"
PARTIAL="$DATA_DIR/.rozbaluje-sa"

# ── 1. Kontrola zariadenia ───────────────────────────────────────────────────
step "1/6  Kontrola zariadenia"
if [ "${VISIONQ_SKIP_TEGRA_CHECK:-0}" != 1 ]; then   # iba pre testovanie mimo Jetsonu
  grep -q "R36" /etc/nv_tegra_release 2>/dev/null \
    || fail "Toto zariadenie nemá JetPack 6 (Jetson Linux R36). Verziu zistíte príkazom: cat /etc/nv_tegra_release"
  # aplikácia je postavená na Jetson Linux 36.4 (JetPack 6.1/6.2); staršie 36.x nie sú vyskúšané
  grep -qE "REVISION: ([4-9]|[1-9][0-9])\." /etc/nv_tegra_release \
    || warn "Zariadenie má starší JetPack 6 ($(grep -o 'REVISION: [0-9.]*' /etc/nv_tegra_release)). Odporúčame JetPack 6.1 alebo novší."
fi
ok "JetPack 6"
command -v docker >/dev/null || fail "Docker nie je nainštalovaný. Postup je v inštalačnom manuáli, časť 2."
docker info >/dev/null 2>&1 || fail "Docker nebeží alebo naň nemáte oprávnenie. Skúste:  sudo bash install.sh"
ok "Docker"
docker info 2>/dev/null | grep -qi "nvidia" || fail "Docker nemá podporu grafického čipu (NVIDIA runtime). Postup je v inštalačnom manuáli, časť 2."
ok "Podpora grafického čipu (NVIDIA)"
docker compose version >/dev/null 2>&1 || fail "Chýba doplnok 'docker compose'. Postup je v inštalačnom manuáli, časť 2."
ok "Docker Compose"
# Miesto: obraz ide do priečinka Dockeru, dáta do tohto priečinka – môžu byť na rôznych diskoch.
NEED_IMG=0
if ! docker image inspect "visionq-jetson:$VERSION" >/dev/null 2>&1; then
  NEED_IMG=$IMAGE_GB
  [ -n "$(docker image ls -q visionq-jetson 2>/dev/null)" ] && NEED_IMG=$UPDATE_GB
fi
NEED_DATA=0; [ -n "$DATA_FILE" ] && [ ! -e "$MARK" ] && NEED_DATA=$DATA_GB
DOCKER_DIR=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null); [ -d "$DOCKER_DIR" ] || DOCKER_DIR=/var/lib/docker
need_space() {  # <priečinok> <GB>
  local free; free=$(df -Pk "$1" 2>/dev/null | awk 'NR==2 {print int($4/1024/1024)}')
  [ "${free:-0}" -ge "$2" ] || fail "Na disku ($1) je voľných iba ${free:-0} GB, potrebných je aspoň $2 GB. Miesto uvoľníte podľa inštalačného manuálu, časť 5.4."
  ok "Voľné miesto na disku ($1): ${free:-0} GB"
}
if [ "$(stat -c %d "$DOCKER_DIR" 2>/dev/null)" = "$(stat -c %d .)" ]; then
  need_space . $((NEED_IMG + NEED_DATA))
else
  need_space . $NEED_DATA
  need_space "$DOCKER_DIR" $NEED_IMG
fi

# ── 2. Načítanie aplikácie ───────────────────────────────────────────────────
step "2/6  Načítanie aplikácie (verzia $VERSION)"
if docker image inspect "visionq-jetson:$VERSION" >/dev/null 2>&1; then
  ok "Aplikácia je už načítaná"
else
  echo "    Trvá to 5 až 15 minút. Počkajte, kým sa objaví ďalší krok."
  docker load -i "$IMAGE_FILE" >/dev/null || fail "Súbor $IMAGE_FILE sa nepodarilo načítať. Je možno poškodený (stiahnite ho znova) alebo je na disku málo miesta (df -h)."
  ok "Aplikácia načítaná"
fi

# ── 3. Modely a dáta ─────────────────────────────────────────────────────────
step "3/6  Modely a trénovacie dáta"
mkdir -p "$DATA_DIR"
if [ -z "$DATA_FILE" ]; then
  ok "Balík dát nebol dodaný – preskakujem"
elif [ -e "$MARK" ]; then
  ok "Dáta sú už rozbalené"
else
  echo "    Rozbaľujem $DATA_FILE – trvá to 5 až 20 minút."
  # Predošlé rozbaľovanie sa prerušilo → jeho súbory môžu byť neúplné, prepíšu sa. Inak sa existujúce nemenia.
  KEEP=--skip-old-files; [ -e "$PARTIAL" ] && KEEP=--overwrite
  touch "$PARTIAL"
  tar -xzf "$DATA_FILE" -C "$DATA_DIR" $KEEP || fail "Balík dát sa nepodarilo rozbaliť. Je možno poškodený (stiahnite ho znova) alebo je na disku málo miesta (df -h)."
  touch "$MARK"; rm -f "$PARTIAL"
  ok "Dáta rozbalené do $DATA_DIR"
fi

# ── 4. Nastavenia ────────────────────────────────────────────────────────────
step "4/6  Nastavenia"
if [ -f .env ]; then
  # Aktualizácia: ponechá tajný kľúč a cesty, iba prepne na najnovšiu dodanú verziu.
  sed -i "s|^VISIONQ_IMAGE=.*|VISIONQ_IMAGE=visionq-jetson:$VERSION|" .env
  ok "Súbor .env už existuje – ponechávam ho (verzia nastavená na $VERSION)"
else
  SECRET=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  cat > .env <<EOF
# Vytvorené inštalačným skriptom. VISIONQ_SECRET nikomu neposielajte.
COMPOSE_FILE=docker-compose.jetson.yml
VISIONQ_IMAGE=visionq-jetson:$VERSION
VISIONQ_SECRET=$SECRET
VISIONQ_DATA_DIR=$DATA_DIR
VISIONQ_PORT=$PORT
EOF
  chmod 600 .env
  # spustené cez sudo → .env patrí skutočnému používateľovi, aby fungovali bežné príkazy docker compose
  [ -n "${SUDO_USER:-}" ] && chown "$SUDO_USER": .env
  ok "Vytvorený súbor .env s náhodným tajným kľúčom"
fi

# ── 5. Spustenie a overenie ──────────────────────────────────────────────────
step "5/6  Spustenie"
app_scheme() {  # vypíše http alebo https podľa toho, ako aplikácia odpovedá (HTTPS sa dá zapnúť v Settings → Server)
  python3 - "$PORT" <<'PY' 2>/dev/null
import ssl, sys, urllib.request
for s in ("http", "https"):
    try:
        urllib.request.urlopen(f"{s}://localhost:{sys.argv[1]}/login", timeout=3, context=ssl._create_unverified_context())
        print(s); break
    except Exception:
        pass
PY
}
wait_app() {
  echo "    Čakám, kým sa aplikácia spustí (najviac 3 minúty)..."
  for _ in $(seq 1 36); do SCHEME=$(app_scheme); [ -n "$SCHEME" ] && return 0; sleep 5; done
  return 1
}
docker compose up -d >/dev/null 2>&1 || fail "Aplikáciu sa nepodarilo spustiť. Podrobnosti zobrazí príkaz:  docker compose logs"
wait_app || fail "Aplikácia nereaguje. Podrobnosti zobrazí príkaz:  docker compose logs"
ok "Aplikácia beží"

# ── 6. Kontrola grafického čipu a TensorRT na tomto zariadení ────────────────
step "6/6  Kontrola grafického čipu a TensorRT"
STAMP="$DATA_DIR/.kontrola-$VERSION"
if grep -q '^VYSLEDOK: OK' "$STAMP" 2>/dev/null; then
  CHECK=$(grep '^VYSLEDOK:' "$STAMP" | tail -1)
  ok "Kontrola pre verziu $VERSION už raz prešla – neopakujem ju"
else
echo "    Na tomto zariadení vyskúšam výpočet, detekciu a prevod modelu na TensorRT."
echo "    Trvá to 5 až 20 minút. Aplikáciu na ten čas zastavím, aby mala kontrola celý grafický čip a pamäť."
# aplikácia sa znova spustí aj vtedy, keď sa kontrola preruší (Ctrl+C, chyba)
trap 'docker compose up -d >/dev/null 2>&1' EXIT
docker compose stop >/dev/null 2>&1
docker rm -f visionq-kontrola >/dev/null 2>&1   # zvyšok po prerušenej kontrole
# Po rozbalení dát je RAM plná cache súborov a na L4T r36.4.7 si GPU (nvmap) pamäť z cache neuvoľní
# → "NvMapMemAllocInternalTagged ... error 12". Vyprázdnime cache; cez docker, aby netreba sudo.
docker run --rm --privileged --entrypoint sh "visionq-jetson:$VERSION" -c 'sync; echo 3 > /proc/sys/vm/drop_caches' >/dev/null 2>&1 || true
SC_OUT=$(mktemp)
docker compose run --rm -T --no-deps --name visionq-kontrola visionq python3 - <<'PY' | tee "$SC_OUT"
# Hardware self-check: proves PyTorch, the .pt model, TensorRT conversion and the TensorRT
# engine all work on THIS device. Runs in a one-off container while the app is stopped;
# on failure its log is kept in /villapro-data/kontrola-log.txt.
import glob, itertools, os, shutil, sys, threading, time
W = "/tmp/vq-selfcheck"
shutil.rmtree(W, ignore_errors=True); os.makedirs(W)
out = os.fdopen(os.dup(1), "w", buffering=1)          # our lines → terminal
log = open(f"{W}/log.txt", "w")
os.dup2(log.fileno(), 1); os.dup2(log.fileno(), 2)    # library noise → log

def mem_used():
    m = {k: int(v.split()[0]) for k, v in (l.split(":", 1) for l in open("/proc/meminfo"))}
    return (m["MemTotal"] - m["MemAvailable"]) / 1048576, m["MemTotal"] / 1048576
TOTAL = mem_used()[1]
peak, worst = [0.0], [0.0]
def sample():
    while True:
        peak[0] = max(peak[0], mem_used()[0]); time.sleep(0.1)
threading.Thread(target=sample, daemon=True).start()

def step(n, title, fn):
    out.write(f"    [{n}/4] {title} ... ")
    peak[0] = mem_used()[0]; t = time.time()
    try:
        info = fn()
    except Exception as e:
        log.flush()
        out.write(f"CHYBA\n          {type(e).__name__}: {e}\n")
        for line in open(f"{W}/log.txt", errors="replace").read().splitlines()[-15:]:
            out.write(f"          | {line}\n")
        shutil.copy(f"{W}/log.txt", "/villapro-data/kontrola-log.txt")
        out.write(f"VYSLEDOK: CHYBA v kroku {n} ({title}) – záznam: villapro-data/kontrola-log.txt\n")
        os._exit(1)
    worst[0] = max(worst[0], peak[0])
    out.write(f"OK  ({time.time() - t:.0f} s, pamäť max {peak[0]:.1f} z {TOTAL:.1f} GB)  {info}\n")
    return time.time() - t

R = {}
def gpu():
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError("PyTorch nevidí grafický čip (torch.cuda.is_available() = False)")
    a, b = torch.rand(1024, 1024), torch.rand(1024, 1024)
    if not torch.allclose((a.cuda() @ b.cuda()).cpu(), a @ b, rtol=1e-2, atol=1e-1):
        raise RuntimeError("výsledok výpočtu na grafickom čipe nesedí s procesorom")
    R["gpu"] = torch.cuda.get_device_name(0)
    return f"{R['gpu']}, PyTorch {torch.__version__}"

# ponytail: newest trained run's best.pt, else the smallest delivered .pt
runs = sorted(glob.glob("/villapro-data/models/*/weights/best.pt"), key=os.path.getmtime)
loose = sorted(glob.glob("/villapro-data/models/*.pt"), key=os.path.getsize)
SRC = (runs[-1:] or loose[:1] or [None])[0]
CANDS = list(itertools.islice(glob.iglob("/villapro-data/datasets/**/*.jpg", recursive=True), 40))
IMG = None

def bench(path):
    from ultralytics import YOLO
    m = YOLO(path, task="detect")
    m.predict(IMG, device=0, verbose=False)            # warm-up
    t = time.time()
    for _ in range(20):
        r = m.predict(IMG, device=0, verbose=False)
    return 20 / (time.time() - t), len(r[0].boxes)

def pt():
    global IMG
    if not SRC:
        raise RuntimeError("v /villapro-data/models nie je žiadny model .pt")
    from ultralytics import YOLO
    from ultralytics.utils import ASSETS
    shutil.copy(SRC, f"{W}/model.pt")
    # a picture the model finds something in, so step 4 really compares .pt with TensorRT
    m = YOLO(f"{W}/model.pt", task="detect")
    cands = CANDS or [str(ASSETS / "bus.jpg")]
    IMG = next((c for c in cands if len(m.predict(c, device=0, verbose=False)[0].boxes)), cands[0])
    del m
    R["pt"], R["pt_n"] = bench(f"{W}/model.pt")
    return f"{R['pt']:.0f} snímok/s, {R['pt_n']} objektov ({os.path.relpath(SRC, '/villapro-data')})"

def convert():
    import tensorrt
    from ultralytics import YOLO
    R["engine"] = YOLO(f"{W}/model.pt").export(format="engine", half=True, device=0)  # same call as the app
    return f"TensorRT {tensorrt.__version__}"

def trt():
    R["trt"], n = bench(R["engine"])
    if R["pt_n"] and not n:
        raise RuntimeError(f"model .pt našiel {R['pt_n']} objektov, TensorRT žiadny")
    return f"{R['trt']:.0f} snímok/s, {n} objektov"

step(1, "Výpočet na grafickom čipe (PyTorch)", gpu)
step(2, "Detekcia modelom .pt", pt)
conv = step(3, "Prevod modelu na TensorRT", convert)
step(4, "Detekcia modelom TensorRT", trt)
shutil.rmtree(W, ignore_errors=True)
out.write(f"VYSLEDOK: OK | {R['gpu']} | .pt {R['pt']:.0f} sn/s | TensorRT {R['trt']:.0f} sn/s | "
          f"prevod {conv:.0f} s | pamäť max {worst[0]:.1f}/{TOTAL:.1f} GB\n")
os._exit(0)
PY
CHECK=$(grep '^VYSLEDOK:' "$SC_OUT" | tail -1); rm -f "$SC_OUT"
docker compose up -d >/dev/null 2>&1; trap - EXIT
wait_app || fail "Aplikácia sa po kontrole znova nespustila. Podrobnosti zobrazí príkaz:  docker compose logs"
case "$CHECK" in
  "VYSLEDOK: OK"*) echo "$CHECK" > "$STAMP" 2>/dev/null
                   rm -f "$DATA_DIR/kontrola-log.txt" 2>/dev/null   # záznam z predošlej neúspešnej kontroly
                   ok "Grafický čip, PyTorch a TensorRT na tomto zariadení fungujú" ;;
  *) echo -e "    \033[1;31mCHYBA\033[0m  Kontrola neprešla. Aplikácia beží, ale detekcia na grafickom čipe nemusí fungovať."
     echo "           Pošlite celý tento výpis dodávateľovi."
     [ -n "$CHECK" ] || CHECK="VYSLEDOK: CHYBA – kontrola sa nespustila" ;;
esac
fi

# Staršie verzie aplikácie (po aktualizácii) – nová už beží, staré by len zaberali miesto (8+ GB každá).
OLD_IMAGES=$(docker image ls visionq-jetson --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -vxF -e "visionq-jetson:$VERSION" -e "visionq-jetson:<none>")
if [ -n "$OLD_IMAGES" ]; then
  # shellcheck disable=SC2086  # jeden názov na riadok, bez medzier
  docker image rm $OLD_IMAGES >/dev/null 2>&1 && ok "Staršia verzia aplikácie zmazaná – uvoľnilo sa miesto na disku" \
    || warn "Staršiu verziu aplikácie sa nepodarilo zmazať. Nevadí, len zaberá miesto na disku."
fi

# adresa v sieti: tá, cez ktorú ide predvolená trasa (nie docker0 ani USB 192.168.55.1)
IP=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}')
[ -n "$IP" ] || IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo -e "\033[1;32mHotovo.\033[0m  Otvorte v prehliadači:  ${SCHEME:-http}://${IP:-<IP-adresa-zariadenia>}:$PORT"
echo "Prihlásenie: meno admin, heslo villapro-2026. Ďalšie účty vytvoríte v Settings → Users."
if [ -n "${SUDO_USER:-}" ] && ! id -nG "$SUDO_USER" 2>/dev/null | grep -qw docker; then
  echo "Inštalácia bežala cez sudo: príkazy docker z inštalačného manuálu píšte tiež so sudo na začiatku, napr.  sudo docker compose ps"
fi
echo
echo "Kontrolný výpis pre dodávateľa:"
echo "  VisionQ $VERSION | $(grep -o 'R36[^,]*, REVISION: [0-9.]*' /etc/nv_tegra_release 2>/dev/null || echo 'L4T ?') | $(tr -d '\0' 2>/dev/null < /proc/device-tree/model || echo '?')"
echo "  ${CHECK#VYSLEDOK: }"
