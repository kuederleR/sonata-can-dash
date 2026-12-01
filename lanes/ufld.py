"""CULane Ultra-Fast-Lane-Detection (ResNet-18) row-anchor detector.

The network predicts a lane position on each row anchor in image space.
Coordinates are mapped back onto the frame that was passed in. Homography
is not used here.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn as nn
from torchvision.models import resnet18

# Row indices in the 288x800 network input (CULane).
CULANE_ROW_ANCHOR = (
    121, 131, 141, 150, 160, 170, 180, 189, 199, 209,
    219, 228, 238, 248, 258, 267, 277, 287,
)
GRIDING_NUM = 200
NUM_LANES = 4
INPUT_H = 288
INPUT_W = 800

_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


class _ResNet18(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        model = resnet18(weights=None)
        self.conv1 = model.conv1
        self.bn1 = model.bn1
        self.relu = model.relu
        self.maxpool = model.maxpool
        self.layer1 = model.layer1
        self.layer2 = model.layer2
        self.layer3 = model.layer3
        self.layer4 = model.layer4

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        x = self.conv1(x)
        x = self.bn1(x)
        x = self.relu(x)
        x = self.maxpool(x)
        x = self.layer1(x)
        x2 = self.layer2(x)
        x3 = self.layer3(x2)
        x4 = self.layer4(x3)
        return x2, x3, x4


class ParsingNet(nn.Module):
    """UFLD classification head. Aux segmentation is unused at inference."""

    def __init__(self, cls_dim: tuple[int, int, int] = (GRIDING_NUM + 1, 18, NUM_LANES)) -> None:
        super().__init__()
        self.cls_dim = cls_dim
        self.model = _ResNet18()
        self.pool = nn.Conv2d(512, 8, 1)
        self.cls = nn.Sequential(
            nn.Linear(1800, 2048),
            nn.ReLU(),
            nn.Linear(2048, int(np.prod(cls_dim))),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        _x2, _x3, fea = self.model(x)
        fea = self.pool(fea).view(-1, 1800)
        return self.cls(fea).view(-1, *self.cls_dim)


def _pick_device() -> torch.device:
    if torch.backends.mps.is_available():
        return torch.device("mps")
    if torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


class UfldDetector:
    """Decode four CULane lanes as image-space polylines."""

    def __init__(self, weights: str | Path, device: str | None = None) -> None:
        path = Path(weights)
        if not path.is_file():
            raise FileNotFoundError(
                f"UFLD weights not found at {path}. Download the CULane ResNet-18 "
                "checkpoint (Google Drive id 1zXBRTw50WOzvUp6XKsi8Zrk3MUC3uFuq) to that path."
            )
        self.device = torch.device(device) if device else _pick_device()
        self.net = ParsingNet().to(self.device)
        blob = torch.load(path, map_location="cpu", weights_only=False)
        state = blob["model"] if isinstance(blob, dict) and "model" in blob else blob
        cleaned = {}
        for key, value in state.items():
            name = key[7:] if key.startswith("module.") else key
            if name.startswith("aux_"):
                continue
            cleaned[name] = value
        missing, unexpected = self.net.load_state_dict(cleaned, strict=False)
        bad = [k for k in missing if not k.startswith("aux_")]
        if bad:
            raise RuntimeError(f"UFLD checkpoint missing keys: {bad[:8]}")
        if unexpected:
            raise RuntimeError(f"UFLD checkpoint has unexpected keys: {unexpected[:8]}")
        self.net.eval()
        self.row_anchor = np.asarray(CULANE_ROW_ANCHOR, dtype=np.float64)
        col_sample = np.linspace(0, INPUT_W - 1, GRIDING_NUM)
        self.col_sample_w = float(col_sample[1] - col_sample[0])

    @torch.inference_mode()
    def detect(self, frame_bgr: np.ndarray) -> np.ndarray:
        """Return lane points shaped (4, 18, 2). Invalid anchors are NaN.

        Axis 1 is bottom-to-top (nearest row first), matching the flipped
        row order used by the official demo.
        """
        img_h, img_w = frame_bgr.shape[:2]
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        resized = cv2.resize(rgb, (INPUT_W, INPUT_H), interpolation=cv2.INTER_LINEAR)
        x = resized.astype(np.float32) / 255.0
        x = (x - _MEAN) / _STD
        tensor = torch.from_numpy(np.ascontiguousarray(x.transpose(2, 0, 1)[None]))
        tensor = tensor.to(self.device)
        cls = self.net(tensor)[0].detach().float().cpu().numpy()  # (201, 18, 4)

        # Flip row anchors so index 0 is the bottom of the image.
        flipped = cls[:, ::-1, :]
        logits = flipped[:-1, :, :]
        logits = logits - logits.max(axis=0, keepdims=True)
        exp = np.exp(logits)
        prob = exp / np.clip(exp.sum(axis=0, keepdims=True), 1e-6, None)
        idx = np.arange(1, GRIDING_NUM + 1, dtype=np.float64).reshape(-1, 1, 1)
        loc = np.sum(prob * idx, axis=0)  # (18, 4)
        argmax = np.argmax(flipped, axis=0)
        loc[argmax == GRIDING_NUM] = 0.0

        n_rows = loc.shape[0]
        lanes = np.full((NUM_LANES, n_rows, 2), np.nan, dtype=np.float64)
        for lane in range(NUM_LANES):
            if int(np.sum(loc[:, lane] > 0)) <= 2:
                continue
            for k in range(n_rows):
                if loc[k, lane] <= 0:
                    continue
                u = loc[k, lane] * self.col_sample_w * img_w / INPUT_W - 1.0
                v = img_h * (self.row_anchor[n_rows - 1 - k] / INPUT_H) - 1.0
                lanes[lane, k, 0] = u
                lanes[lane, k, 1] = v
        return lanes
