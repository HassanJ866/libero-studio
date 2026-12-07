# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONUNBUFFERED=1 \
    MOSAICO_POLICY_PYTHON=/opt/policy/bin/python \
    LIBERO_CONFIG_PATH=/opt/libero-config \
    MUJOCO_GL=osmesa

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates ffmpeg git libegl1 libgl1 libgl1-mesa-dri libgomp1 libosmesa6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY mosaico/mosaico-sdk-py /tmp/mosaico-sdk-py
COPY libero_native/alchemy-sdk.patch /tmp/alchemy-sdk.patch
COPY dashboard/requirements.txt /tmp/studio-requirements.txt
# Alchemy's TensorFlow dependencies are only used by its RLDS reader. LIBERO
# reads HDF5 and uses the protobuf version required by the vendored SDK.
RUN git init -q /tmp/alchemy \
    && git -C /tmp/alchemy fetch -q --depth=1 https://github.com/mosaico-labs/mosaico-alchemy.git 1b702ce60a3f8a04327948f2d0c3c842c7ccc130 \
    && git -C /tmp/alchemy checkout -q FETCH_HEAD \
    && git -C /tmp/alchemy apply /tmp/alchemy-sdk.patch \
    && sed -i -E '/^(tensorflow|tensorflow-datasets|protobuf) = /d' /tmp/alchemy/pyproject.toml \
    && python -m pip install /tmp/mosaico-sdk-py /tmp/alchemy -r /tmp/studio-requirements.txt \
         "h5py==3.16.0" "mujoco==3.8.0" scipy \
    && python -c "from mosaico_alchemy.manipulation.runner.runner import ManipulationRunner; from mosaicolabs import MosaicoClient" \
    && rm -rf /tmp/mosaico-sdk-py /tmp/alchemy /tmp/alchemy-sdk.patch /tmp/studio-requirements.txt

RUN python -m venv /opt/policy \
    && /opt/policy/bin/pip install --index-url https://download.pytorch.org/whl/cpu "torch==2.10.0" "torchvision==0.25.0" \
    && git init -q /opt/libero \
    && git -C /opt/libero fetch -q --depth=1 https://github.com/Lifelong-Robot-Learning/LIBERO.git 8f1084e3132a39270c3a13ebe37270a43ece2a01 \
    && git -C /opt/libero checkout -q FETCH_HEAD \
    && /opt/policy/bin/pip install -e /opt/libero \
         "lerobot[dataset,smolvla] @ git+https://github.com/huggingface/lerobot.git@d656da8ccca5989ff0a2207e81fbfa2c2d5bafb1" \
         "robosuite==1.4.0" "mujoco==3.8.0" "bddl==1.0.1" "easydict==1.9" "h5py==3.16.0" "numpy==2.2.6"

RUN mkdir -p "$LIBERO_CONFIG_PATH" /opt/libero/libero/datasets && cat > "$LIBERO_CONFIG_PATH/config.yaml" <<'EOF'
benchmark_root: /opt/libero/libero/libero
bddl_files: /opt/libero/libero/libero/bddl_files
init_states: /opt/libero/libero/libero/init_files
datasets: /opt/libero/libero/datasets
assets: /opt/libero/libero/libero/assets
EOF

# LIBERO's editable distribution omits its outer namespace and several runtime dependencies.
RUN /opt/policy/bin/pip install "future==1.0.0" "matplotlib==3.10.8" "gym==0.26.2" \
    && printf '/opt/libero\n' > /opt/policy/lib/python3.12/site-packages/libero-source.pth \
    && /opt/policy/bin/python -c "from lerobot.envs.libero import LiberoEnv; from lerobot.policies.smolvla.modeling_smolvla import SmolVLAPolicy"

COPY dashboard ./dashboard
COPY libero_native ./libero_native
COPY deploy/archive.json deploy/seed_archive.py ./deploy/

EXPOSE 8771
CMD ["python", "-B", "dashboard/server.py", "--host", "mosaicod", "--listen-host", "0.0.0.0", "--listen-port", "8771"]
