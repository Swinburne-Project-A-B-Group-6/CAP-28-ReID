"""YOLO26m person detector (ONNX). Input: a BGR frame of any size. Output: person boxes (x1, y1, x2, y2) in frame pixels
and confidences. Letterbox to the model's input size (grey 114 padding), convert to RGB, normalize by 255,
then decode (cx, cy, w, h, score) for each anchor and apply class-agnostic NMS."""
import cv2
import numpy as np
import onnxruntime as ort

from .config import DET_MODEL, providers_for


def nms(boxes, scores, iou_thr):
    """Greedy NMS: a box is removed when its IoU with a higher-scoring kept box is > iou_thr. Returns kept indices."""
    if len(boxes) == 0:
        return np.zeros(0, int)
    x1, y1, x2, y2 = boxes.T
    areas = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    order = np.argsort(-scores, kind='stable')
    keep = []
    while order.size:
        i = order[0]
        keep.append(i)
        rest = order[1:]
        if rest.size == 0:
            break
        w = np.clip(np.minimum(x2[i], x2[rest]) - np.maximum(x1[i], x1[rest]), 0, None)
        h = np.clip(np.minimum(y2[i], y2[rest]) - np.maximum(y1[i], y1[rest]), 0, None)
        inter = w * h
        iou = inter / (areas[i] + areas[rest] - inter + 1e-9)
        order = rest[iou <= iou_thr]
    return np.asarray(keep, int)


class PersonDetector:
    def __init__(self, path=DET_MODEL, device='auto', threads=0):
        so = ort.SessionOptions()
        if threads:
            so.intra_op_num_threads = int(threads)
            so.add_session_config_entry('session.intra_op.allow_spinning', '0')
        providers = [
            (provider, {'cudnn_conv_algo_search': 'HEURISTIC', 'cudnn_conv_use_max_workspace': '1'})
            if provider == 'CUDAExecutionProvider' else provider
            for provider in providers_for(device)
        ]
        self.session = ort.InferenceSession(str(path), so, providers=providers)
        if device == 'cuda' and 'CUDAExecutionProvider' not in self.session.get_providers():
            raise RuntimeError('CUDA could not start. Check the installed NVIDIA driver and CUDA libraries.')
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        h, w = inp.shape[2], inp.shape[3]
        self.size = (h if isinstance(h, int) else 1280, w if isinstance(w, int) else 1280)   # (H, W) of the network input
        self.output_name = self.session.get_outputs()[0].name

    def letterbox(self, img_bgr):
        """Resize keeping the aspect ratio and pad to the network size, centred. Returns (tensor, scale, (pad_x, pad_y))."""
        H, W = self.size
        h, w = img_bgr.shape[:2]
        r = min(H / h, W / w)
        nh, nw = int(round(h * r)), int(round(w * r))
        img = cv2.resize(img_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR) if (nh, nw) != (h, w) else img_bgr
        dh, dw = (H - nh) / 2, (W - nw) / 2
        top, left = int(round(dh - 0.1)), int(round(dw - 0.1))
        canvas = np.full((H, W, 3), 114, np.uint8)
        canvas[top:top + nh, left:left + nw] = img
        x = np.ascontiguousarray(canvas[..., ::-1].transpose(2, 0, 1))[None].astype(np.float32) / 255.0
        return x, r, (left, top)

    def __call__(self, img_bgr, conf=0.1, iou=0.7, max_det=1000):
        """Person boxes (N, 4) float32 xyxy in frame pixels and scores (N,) float32, highest score first."""
        x, r, (px, py) = self.letterbox(img_bgr)
        out = self.session.run([self.output_name], {self.input_name: x})[0][0]      # (5, A)
        if out.shape[0] != 5 and out.shape[-1] == 5:
            out = out.T
        scores = out[4]
        m = scores >= conf
        if not m.any():
            return np.zeros((0, 4), np.float32), np.zeros(0, np.float32)
        cx, cy, w, h, scores = out[0][m], out[1][m], out[2][m], out[3][m], scores[m]
        boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], 1)
        boxes[:, [0, 2]] = (boxes[:, [0, 2]] - px) / r
        boxes[:, [1, 3]] = (boxes[:, [1, 3]] - py) / r
        H, W = img_bgr.shape[:2]
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, W)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, H)
        keep = nms(boxes, scores, iou)[:max_det]
        return boxes[keep].astype(np.float32), scores[keep].astype(np.float32)
