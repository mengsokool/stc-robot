#!/usr/bin/env bash
# Downloads the YuNet face detector (OpenCV Zoo, MIT license) and verifies its checksum.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${ROOT}/daemon/models/face_detection_yunet_2023mar.onnx"
URL="https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
SHA256="8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"

mkdir -p "$(dirname "${DEST}")"
if [ -f "${DEST}" ] && echo "${SHA256}  ${DEST}" | sha256sum -c --status -; then
  echo "YuNet model already present."
  exit 0
fi

curl -fsSL -o "${DEST}.tmp" "${URL}"
echo "${SHA256}  ${DEST}.tmp" | sha256sum -c -
mv "${DEST}.tmp" "${DEST}"
echo "Downloaded ${DEST}"
