"""Action-policy adapters. Heavy ML dependencies belong in the rollout process."""

from collections import deque
from hashlib import file_digest
from pathlib import Path
from typing import Protocol


def snapshot(repo, revision, patterns, required):
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    for offline in (True, False):
        try:
            path = Path(
                snapshot_download(repo, revision=revision, allow_patterns=patterns, local_files_only=offline)
            )
        except LocalEntryNotFoundError:
            if offline:
                continue
            raise
        if all((path / name).is_file() for name in required):
            return path
    raise FileNotFoundError(f"Incomplete checkpoint {repo}@{revision}")


class ActionPolicy(Protocol):
    device: str
    predictions: int

    def act(self, observation: dict, instruction: str):
        """Return one 7-D LIBERO relative OSC pose and gripper command."""
        ...


class SmolVLA:
    def __init__(self, model):
        import torch
        from lerobot.configs.policies import PreTrainedConfig
        from lerobot.policies.factory import make_pre_post_processors
        from lerobot.policies.smolvla.modeling_smolvla import SmolVLAPolicy
        from lerobot.processor.env_processor import LiberoProcessorStep

        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        files = [
            "config.json",
            "model.safetensors",
            "policy_preprocessor.json",
            "policy_postprocessor.json",
            "policy_preprocessor_step_5_normalizer_processor.safetensors",
            "policy_postprocessor_step_0_unnormalizer_processor.safetensors",
        ]
        path = snapshot(model["repo"], model["revision"], files, files)
        with (path / "model.safetensors").open("rb") as weights:
            if file_digest(weights, "sha256").hexdigest() != model["weights_sha256"]:
                raise ValueError("The downloaded SmolVLA weights failed checksum verification")
        backbone = snapshot(
            model["backbone"],
            model["backbone_revision"],
            ["*.json", "*.txt", "*.model"],
            [
                "config.json",
                "tokenizer.json",
                "tokenizer_config.json",
                "processor_config.json",
                "preprocessor_config.json",
                "special_tokens_map.json",
            ],
        )
        cfg = PreTrainedConfig.from_pretrained(str(path))
        cfg.device = self.device
        cfg.vlm_model_name = str(backbone)
        cfg.load_vlm_weights = False  # All trained VLM tensors are in the verified policy checkpoint.
        cfg.n_action_steps = model["action_steps"]
        cfg.num_steps = model["denoising_steps"]
        self.network = SmolVLAPolicy.from_pretrained(str(path), config=cfg, strict=True).eval()
        self.pre, self.post = make_pre_post_processors(
            cfg,
            pretrained_path=str(path),
            preprocessor_overrides={
                "device_processor": {"device": self.device},
                "tokenizer_processor": {"tokenizer_name": str(backbone)},
            },
            postprocessor_overrides={"device_processor": {"device": "cpu"}},
        )
        self.env_processor = LiberoProcessorStep()
        self.chunk_length = cfg.n_action_steps
        self.pending = deque()
        self.predictions = 0
        self.network.reset()

    def act(self, observation, instruction):
        import torch
        from lerobot.envs.utils import preprocess_observation

        if not self.pending:
            robot = observation["robot_state"]
            # The official processor consumes vector-environment (batch, feature) tensors.
            state = {
                "eef": {key: robot["eef"][key][None] for key in ("pos", "quat")},
                "gripper": {"qpos": robot["gripper"]["qpos"][None]},
            }
            with torch.inference_mode():
                batch = self.env_processor.observation(
                    preprocess_observation({"pixels": observation["pixels"], "robot_state": state})
                )
                batch["task"] = [instruction]
                chunk = self.network.predict_action_chunk(self.pre(batch))[0, : self.chunk_length]
                self.pending.extend(self.post(chunk).float().cpu().numpy())
                self.predictions += 1
        return self.pending.popleft()


# Every action adapter consumes the same measured observation and task string.
# The simulator, recording format and replay never depend on a particular policy.
ADAPTERS: dict[str, type[ActionPolicy]] = {"smolvla": SmolVLA}
