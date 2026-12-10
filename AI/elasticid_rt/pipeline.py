"""Run detection, Re-ID, motion compensation and tracking for one camera."""

import numpy as np

from .config import DEFAULT_DIM, DEFAULT_PRECISION, DET_MODEL, NESTED_DIMS, PRECISIONS, REID_MODEL, TrackerConfig
from .detector import PersonDetector
from .reid import ReIDEncoder, budget
from .tracker import GMC, ElasticTracker


def load_models(det_path=DET_MODEL, reid_path=REID_MODEL, device='auto', threads=0, encoder_device=None):
    """Load both ONNX models once; share them between Pipelines (ONNX Runtime sessions are thread-safe)."""
    detector = PersonDetector(det_path, device=device, threads=threads)
    encoder = ReIDEncoder(reid_path, device=encoder_device or device, threads=threads)
    return detector, encoder


class Pipeline:
    def __init__(self, detector, encoder, cfg=None, dim=DEFAULT_DIM, precision=DEFAULT_PRECISION, fps=30.0):
        if dim not in NESTED_DIMS:
            raise ValueError(f'dim must be one of {NESTED_DIMS}')
        if precision not in PRECISIONS or (precision == 'binary' and dim < 128):
            raise ValueError(f'precision must be one of {PRECISIONS} (binary needs dim >= 128)')
        self.detector, self.encoder = detector, encoder
        self.cfg = cfg or TrackerConfig()
        self.dim, self.precision = dim, precision
        self.tracker = ElasticTracker(self.cfg, use_reid=True, fps=fps or 30.0)
        self.gmc = GMC(self.cfg.gmc_downscale) if self.cfg.use_gmc else None

    def step(self, img_bgr):
        """Return the local IDs and boxes of confirmed tracks in the next frame."""
        c = self.cfg
        boxes, scores = self.detector(img_bgr, conf=c.track_low_thresh, iou=c.nms_iou, max_det=c.max_det)
        feats = np.zeros((len(boxes), self.dim), np.float32)
        hi = scores >= c.track_high_thresh
        if hi.any():
            feats[hi] = budget(self.encoder.embed_boxes(img_bgr, boxes[hi]), self.dim, self.precision)
        warp = self.gmc.apply(img_bgr) if self.gmc is not None else None
        tracks = self.tracker.update(boxes, scores, feats, warp=warp, frame_width=img_bgr.shape[1])
        return [
            (int(track.tid), [round(float(value), 1) for value in track.det_box])
            for track in tracks
            if not track.relink_pending and track.hits >= c.min_hits_display
        ]
