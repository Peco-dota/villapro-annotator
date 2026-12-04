#!/usr/bin/env bash
# VisionQ – inštalácia na NVIDIA Jetson (JetPack 6).
# Spustite v priečinku s dodanými súbormi:   bash install.sh
# Skript sa dá bezpečne spustiť znova – nič neprepíše, iba doplní, čo chýba.
set -uo pipefail
cd "$(dirname "$0")"

PORT="${VISIONQ_PORT:-8000}"
DATA_DIR="$PWD/villapro-data"
NEED_GB=40   # obraz aplikácie + rozbalené dáta + rezerva

step() { echo; echo -e "\033[1;36m==> $*\033[0m"; }
ok()   { echo -e "    \033[32mOK\033[0m  $*"; }
fail() { echo; echo -e "\033[1;31mCHYBA:\033[0m $*"; echo "Inštalácia sa zastavila. Nič sa nepokazilo – po odstránení problému spustite skript znova."; exit 1; }

IMAGE_FILE=$(ls visionq-jetson-*.tar.gz 2>/dev/null | sort -V | tail -1)
DATA_FILE=$(ls visionq-data-*.tar.gz 2>/dev/null | sort | tail -1)
[ -n "$IMAGE_FILE" ] || fail "V tomto priečinku chýba súbor visionq-jetson-<verzia>.tar.gz."
[ -f docker-compose.jetson.yml ] || fail "V tomto priečinku chýba súbor docker-compose.jetson.yml."
VERSION="${IMAGE_FILE#visionq-jetson-}"; VERSION="${VERSION%.tar.gz}"

# ── 1. Kontrola zariadenia ───────────────────────────────────────────────────
step "1/5  Kontrola zariadenia"
if [ "${VISIONQ_SKIP_TEGRA_CHECK:-0}" != 1 ]; then   # iba pre testovanie mimo Jetsonu
  grep -q "R36" /etc/nv_tegra_release 2>/dev/null \
    || fail "Toto zariadenie nemá JetPack 6 (Jetson Linux R36). Verziu zistíte príkazom: cat /etc/nv_tegra_release"
fi
ok "JetPack 6"
command -v docker >/dev/null || fail "Docker nie je nainštalovaný. Postup je v inštalačnom manuáli, časť 2."
docker info >/dev/null 2>&1 || fail "Docker nebeží alebo naň nemáte oprávnenie. Skúste:  sudo bash install.sh"
ok "Docker"
docker info 2>/dev/null | grep -qi "nvidia" || fail "Docker nemá podporu grafického čipu (NVIDIA runtime). Postup je v inštalačnom manuáli, časť 2."
ok "Podpora grafického čipu (NVIDIA)"
docker compose version >/dev/null 2>&1 || fail "Chýba doplnok 'docker compose'. Postup je v inštalačnom manuáli, časť 2."
ok "Docker Compose"
FREE_GB=$(df -Pk . | awk 'NR==2 {print int($4/1024/1024)}')
if ! docker image inspect "visionq-jetson:$VERSION" >/dev/null 2>&1 && [ "$FREE_GB" -lt "$NEED_GB" ]; then
  fail "Na disku je voľných iba $FREE_GB GB, potrebných je aspoň $NEED_GB GB."
fi
ok "Voľné miesto na disku: $FREE_GB GB"

# ── 2. Načítanie aplikácie ───────────────────────────────────────────────────
step "2/5  Načítanie aplikácie (verzia $VERSION)"
if docker image inspect "visionq-jetson:$VERSION" >/dev/null 2>&1; then
  ok "Aplikácia je už načítaná"
else
  echo "    Trvá to 5 až 15 minút. Počkajte, kým sa objaví ďalší krok."
  docker load -i "$IMAGE_FILE" >/dev/null || fail "Súbor $IMAGE_FILE sa nepodarilo načítať. Je možno poškodený – stiahnite ho znova."
  ok "Aplikácia načítaná"
fi

# ── 3. Modely a dáta ─────────────────────────────────────────────────────────
step "3/5  Modely a trénovacie dáta"
mkdir -p "$DATA_DIR"
MARK="$DATA_DIR/.rozbalene-$(basename "${DATA_FILE:-none}" .tar.gz)"
if [ -z "$DATA_FILE" ]; then
  ok "Balík dát nebol dodaný – preskakujem"
elif [ -e "$MARK" ]; then
  ok "Dáta sú už rozbalené"
else
  echo "    Rozbaľujem $DATA_FILE – trvá to 5 až 20 minút."
  tar -xzf "$DATA_FILE" -C "$DATA_DIR" --skip-old-files || fail "Balík dát sa nepodarilo rozbaliť. Je možno poškodený – stiahnite ho znova."
  touch "$MARK"
  ok "Dáta rozbalené do $DATA_DIR"
fi

# ── 4. Nastavenia ────────────────────────────────────────────────────────────
step "4/5  Nastavenia"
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
step "5/5  Spustenie"
docker compose up -d >/dev/null 2>&1 || fail "Aplikáciu sa nepodarilo spustiť. Podrobnosti zobrazí príkaz:  docker compose logs"
echo "    Čakám, kým sa aplikácia spustí (najviac 3 minúty)..."
for _ in $(seq 1 36); do
  python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:$PORT/login', timeout=3)" 2>/dev/null && break
  sleep 5
done
python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:$PORT/login', timeout=3)" 2>/dev/null \
  || fail "Aplikácia nereaguje. Podrobnosti zobrazí príkaz:  docker compose logs"
ok "Aplikácia beží"

GPU=$(docker exec visionq python3 -c "import torch, tensorrt; print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NONE', '| TensorRT', tensorrt.__version__)" 2>/dev/null | tail -1)
case "$GPU" in
  ""|NONE*) echo -e "    \033[33mPOZOR\033[0m  Grafický čip nie je dostupný – detekcia pobeží pomaly. Pošlite tento výpis dodávateľovi." ;;
  *)        ok "Grafický čip: $GPU" ;;
esac

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo -e "\033[1;32mHotovo.\033[0m  Otvorte v prehliadači:  http://${IP:-<IP-adresa-zariadenia>}:$PORT"
echo "Prihlásenie: meno admin, heslo villapro-2026. Ďalšie účty vytvoríte v Settings → Users."
echo
echo "Kontrolný výpis pre dodávateľa:"
echo "  VisionQ $VERSION | $(grep -o 'R36[^,]*, REVISION: [0-9.]*' /etc/nv_tegra_release 2>/dev/null || echo 'L4T ?') | GPU: ${GPU:-žiadny} | RAM: $(free -g | awk '/Mem/ {print $2}') GB"
