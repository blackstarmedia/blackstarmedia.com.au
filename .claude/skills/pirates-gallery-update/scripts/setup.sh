#!/usr/bin/env bash
# Install the face/blur pipeline's Python packages and models into $WORK/models.
# Safe to re-run: skips anything already present.
set -euo pipefail
WORK="${WORK:-pirates-run}"
mkdir -p "$WORK/models"
cd "$WORK/models"

python3 -m pip install -q dlib-bin onnxruntime pillow numpy 2>&1 | grep -v WARNING | tail -2 || true

[ -s yolo11n.onnx ] || curl -sSL -o yolo11n.onnx \
  https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx

if [ ! -s dlib_face_recognition_resnet_model_v1.dat ] || [ ! -s shape_predictor_5_face_landmarks.dat ]; then
  rm -rf dl && mkdir dl
  python3 -m pip download -q --no-deps --no-binary :all: -d dl face_recognition_models 2>&1 | tail -1 || true
  tar xzf dl/face_recognition_models-*.tar.gz -C dl
  find dl \( -name dlib_face_recognition_resnet_model_v1.dat -o -name shape_predictor_5_face_landmarks.dat \) \
    -exec cp {} . \;
  rm -rf dl
fi

python3 -c "import dlib, onnxruntime, PIL, numpy; print('packages ok')"
ls -la "$PWD"
