#!/usr/bin/env bash
# Start a throw-away VisionQ server for the live tests (run inside WSL / on the Docker host):
#   bash tests/e2e/server.sh [image] [port]        defaults: visionq:latest 8030
# Stop it with:  docker stop vq-e2e               (the container removes itself)
#
# Fixture data is copied from $VISIONQ_SRC_DATA (default ~/villapro-data) into a fresh temp dir:
# two models, the largest gate recording, and a tiny 40+10 image dataset for a quick training run.
set -euo pipefail
IMAGE=${1:-visionq:latest}
PORT=${2:-8030}
SRC=${VISIONQ_SRC_DATA:-$HOME/villapro-data}
D=$(mktemp -d /tmp/vq-e2e.XXXX)

mkdir -p "$D/models" "$D/videos"
cp "$SRC/models/yolo26n.pt" "$SRC/models/ultimate_best_yolo26n.pt" "$D/models/"
cp "$(ls -S "$SRC"/recordings/gate1_ultimate_states_only/*.mp4 | head -1)" "$D/videos/gate.mp4"

N="$SRC/datasets/novum_dataset_new"
for spec in train:40 val:10; do
  split=${spec%%:*}; count=${spec##*:}
  mkdir -p "$D/datasets/tiny/$split/images" "$D/datasets/tiny/$split/labels"
  for img in $(ls "$N/$split/images" | head -"$count"); do
    cp "$N/$split/images/$img" "$D/datasets/tiny/$split/images/"
    cp "$N/$split/labels/${img%.*}.txt" "$D/datasets/tiny/$split/labels/" 2>/dev/null || true
  done
done
cat > "$D/datasets/tiny/data.yaml" <<EOF
path: /villapro-data/datasets/tiny
train: train/images
val: val/images
nc: 2
names: ['car', 'car_rear']
EOF

docker stop vq-e2e >/dev/null 2>&1 || true
GPU=""
docker info 2>/dev/null | grep -qi nvidia && GPU="--gpus all"
docker run -d --rm --name vq-e2e $GPU --shm-size 1g -p "$PORT:8000" -p 5590:5590/udp \
  -e VISIONQ_DATA=/villapro-data -e VISIONQ_SECRET=e2e-secret -v "$D:/villapro-data" "$IMAGE" >/dev/null
for _ in $(seq 1 90); do curl -sf -o /dev/null "http://localhost:$PORT/login" && break; sleep 2; done
curl -sf -o /dev/null "http://localhost:$PORT/login" || { echo "server did not start"; docker logs vq-e2e | tail -20; exit 1; }

# Small JPEGs (< 64 KB) for the UDP packet input / frame cache test
docker exec vq-e2e python3 -c "
import cv2, glob, os
os.makedirs('/villapro-data/udp_frames', exist_ok=True)
for i, f in enumerate(sorted(glob.glob('/villapro-data/datasets/tiny/val/images/*.jpg'))):
    im = cv2.imread(f); im = cv2.resize(im, (640, int(im.shape[0] * 640 / im.shape[1])))
    cv2.imwrite(f'/villapro-data/udp_frames/{i:02d}.jpg', im, [cv2.IMWRITE_JPEG_QUALITY, 70])
"
echo "VisionQ test server: http://localhost:$PORT   image: $IMAGE   data: $D"
