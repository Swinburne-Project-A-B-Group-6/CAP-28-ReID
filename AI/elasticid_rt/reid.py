"""Elastic Re-ID encoder (ONNX, INT8). Input: person crops resized to 256 x 128, RGB in [0, 1] (mean/std normalisation is
inside the graph). Output: a 512-d embedding per crop (post-BatchNorm, not normalised). The device keeps the first d
values (d = 32, 64, 128, 256 or 512), L2-normalises them and stores them in the chosen precision (`budget`)."""
import math

import cv2
import numpy as np
import onnxruntime as ort

from .config import PRECISIONS, REID_MODEL, providers_for


def crop(img_rgb, box, size=(256, 128)):
    """One person crop as the network expects it: exactly the notebook's crop_tensor (int box, clipped, bilinear)."""
    h, w = size
    H, W = img_rgb.shape[:2]
    x1, y1 = max(0, int(box[0])), max(0, int(box[1]))
    x2, y2 = min(W, int(box[2])), min(H, int(box[3]))
    if x2 - x1 < 2 or y2 - y1 < 2:
        return np.zeros((3, h, w), np.float32)
    c = cv2.resize(img_rgb[y1:y2, x1:x2], (w, h), interpolation=cv2.INTER_LINEAR)
    return c.transpose(2, 0, 1).astype(np.float32) / 255.0


def budget(full, dim=128, precision='int8'):
    """What the device stores and compares: first `dim` values -> L2 norm -> quantise -> unit vectors (float32).
    Two embeddings are compared by their dot product (cosine similarity)."""
    if precision not in PRECISIONS:
        raise ValueError(f'precision must be one of {PRECISIONS}')
    x = np.asarray(full, np.float32)[:, :dim]
    if len(x) == 0:
        return np.zeros((0, dim), np.float32)
    x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-12)
    if precision == 'fp32':
        return x
    if precision == 'binary':
        return np.where(x >= 0, 1.0, -1.0).astype(np.float32) / math.sqrt(dim)
    qmax = {'int8': 127, 'int4': 7}[precision]
    scale = np.maximum(np.abs(x).max(1, keepdims=True), 1e-8) / qmax
    q = np.clip(np.round(x / scale), -qmax, qmax) * scale
    return (q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-12)).astype(np.float32)


class ReIDEncoder:
    def __init__(self, path=REID_MODEL, device='auto', threads=0, batch=32):
        so = ort.SessionOptions()
        if threads:
            so.intra_op_num_threads = int(threads)
            so.add_session_config_entry('session.intra_op.allow_spinning', '0')
        self.session = ort.InferenceSession(str(path), so, providers=providers_for(device))
        inp, out = self.session.get_inputs()[0], self.session.get_outputs()[0]
        self.input_name, self.output_name = inp.name, out.name
        self.size = (inp.shape[2] if isinstance(inp.shape[2], int) else 256, inp.shape[3] if isinstance(inp.shape[3], int) else 128)
        self.full_dim = out.shape[1] if isinstance(out.shape[1], int) else 512
        self.batch = int(batch)

    def run(self, x):
        """Network on a prepared batch (N, 3, 256, 128) float32 in [0, 1] -> (N, 512) float32."""
        if len(x) == 0:
            return np.zeros((0, self.full_dim), np.float32)
        out = [self.session.run([self.output_name], {self.input_name: np.ascontiguousarray(x[i:i + self.batch], np.float32)})[0]
               for i in range(0, len(x), self.batch)]
        return np.concatenate(out).astype(np.float32)

    def embed_boxes(self, img_bgr, boxes):
        """Full 512-d embeddings of the people in `boxes` (xyxy, frame pixels) of a BGR frame."""
        if len(boxes) == 0:
            return np.zeros((0, self.full_dim), np.float32)
        rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        return self.run(np.stack([crop(rgb, b, self.size) for b in boxes]))
