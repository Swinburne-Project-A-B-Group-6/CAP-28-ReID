"""ElasticTracker: the BoT-SORT-style tracker measured in the notebook (§9), copied unchanged except that GMC takes a
BGR frame. Stages per frame: (1) confident boxes vs. tracks, IoU + gated appearance; (2) low-score boxes vs. the tracks
left, IoU only; (3) unconfirmed tracks; (4) new tracks; (5) re-link: a new track that matches a recently lost person
(appearance + time + place + size gates, mutual best with a margin) takes that person's ID."""
import math
from collections import deque

import cv2
import numpy as np
import scipy.linalg
from scipy.optimize import linear_sum_assignment

from .config import TrackerConfig


class KalmanFilterXYWH:
    """BoT-SORT's constant-velocity Kalman filter on (cx, cy, w, h) and their velocities."""
    scale_idx, freeze_idx = (2, 3, 6, 7), (6, 7)    # state entries scaled by camera zoom / zeroed while a track is lost

    def __init__(self):
        self.F = np.eye(8)
        for i in range(4):
            self.F[i, 4 + i] = 1.0
        self.Hm = np.eye(4, 8)
        self.wp, self.wv = 1 / 20, 1 / 160

    def initiate(self, z):
        w, h = z[2], z[3]
        std = [2 * self.wp * w, 2 * self.wp * h, 2 * self.wp * w, 2 * self.wp * h,
               10 * self.wv * w, 10 * self.wv * h, 10 * self.wv * w, 10 * self.wv * h]
        return np.r_[z, np.zeros(4)], np.diag(np.square(std))

    def predict(self, mean, cov):
        w, h = mean[2], mean[3]
        q = np.diag(np.square([self.wp * w, self.wp * h, self.wp * w, self.wp * h,
                               self.wv * w, self.wv * h, self.wv * w, self.wv * h]))
        return self.F @ mean, self.F @ cov @ self.F.T + q

    def update(self, mean, cov, z):
        w, h = mean[2], mean[3]
        r = np.diag(np.square([self.wp * w, self.wp * h, self.wp * w, self.wp * h]))
        S = self.Hm @ cov @ self.Hm.T + r
        chol = scipy.linalg.cho_factor(S, lower=True, check_finite=False)
        K = scipy.linalg.cho_solve(chol, (cov @ self.Hm.T).T, check_finite=False).T
        mean = mean + (z - self.Hm @ mean) @ K.T
        return mean, cov - K @ S @ K.T

    def to_z(self, box):
        b = np.asarray(box, float)
        return np.array([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2, b[2] - b[0], b[3] - b[1]])

    def to_box(self, mean):
        w, h = abs(mean[2]), abs(mean[3])
        return np.array([mean[0] - w / 2, mean[1] - h / 2, mean[0] + w / 2, mean[1] + h / 2])


def iou_matrix(a, b):
    a, b = np.asarray(a, float).reshape(-1, 4), np.asarray(b, float).reshape(-1, 4)
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    tl = np.maximum(a[:, None, :2], b[None, :, :2])
    br = np.minimum(a[:, None, 2:], b[None, :, 2:])
    inter = np.prod(np.clip(br - tl, 0, None), axis=2)
    area_a = np.prod(a[:, 2:] - a[:, :2], axis=1)
    area_b = np.prod(b[:, 2:] - b[:, :2], axis=1)
    return inter / (area_a[:, None] + area_b[None, :] - inter + 1e-9)


def same_edge_detection(first, second, width):
    same_edge = max(first[0], second[0]) <= 1 or min(first[2], second[2]) >= width - 1
    if not same_edge:
        return False
    intersection = np.prod(np.maximum(0, np.minimum(first[2:], second[2:]) - np.maximum(first[:2], second[:2])))
    smaller_area = min(np.prod(first[2:] - first[:2]), np.prod(second[2:] - second[:2]))
    return smaller_area > 0 and intersection >= 0.85 * smaller_area


def linear_assignment(cost, thresh):
    n, m = cost.shape
    if n == 0 or m == 0:
        return [], list(range(n)), list(range(m))
    r, c = linear_sum_assignment(cost)
    matches = [(i, j) for i, j in zip(r, c) if cost[i, j] <= thresh]
    mr, mc = {i for i, _ in matches}, {j for _, j in matches}
    return matches, [i for i in range(n) if i not in mr], [j for j in range(m) if j not in mc]


def relink_match(new_desc, old_desc, allowed, thresh, margin):
    """Re-link decisions between new tracklets (rows) and lost people (columns) from their mean features (unit vectors),
    only where `allowed`. A pair is linked if each is the other's best option, (1 - cos)/2 <= thresh, and every other
    allowed option of either side is worse by >= margin (when two people look alike, nobody gets the ID)."""
    D = np.where(allowed, (1 - np.asarray(new_desc) @ np.asarray(old_desc).T) / 2, np.inf)
    out = []
    for i in range(D.shape[0]):
        j = int(np.argmin(D[i]))
        if not np.isfinite(D[i, j]) or D[i, j] > thresh or int(np.argmin(D[:, j])) != i:
            continue
        others = np.r_[np.delete(D[i], j), np.delete(D[:, j], i)]
        if others.size and others.min() < D[i, j] + margin:
            continue
        out.append((i, j))
    return out


def unit_mean(feats):
    f = np.mean(np.asarray(feats, np.float32), 0)
    return f / (np.linalg.norm(f) + 1e-12)


_e = np.eye(3, dtype=np.float32)                                     # fail-fast checks of the decision rule
assert relink_match(_e[:2], _e[:2], np.ones((2, 2), bool), 0.2, 0.05) == [(0, 0), (1, 1)]
assert relink_match(_e[:1], np.stack([_e[0], _e[0]]), np.ones((1, 2), bool), 0.2, 0.05) == []      # ambiguous
assert relink_match(_e[:1], _e[:1], np.zeros((1, 1), bool), 0.2, 0.05) == []                         # gated out
del _e


class GMC:
    """Global motion compensation (BoT-SORT 'sparseOptFlow'): 2x3 affine mapping frame t-1 to frame t."""
    def __init__(self, downscale=4):
        self.ds, self.prev, self.prev_pts = downscale, None, None

    def apply(self, img_bgr):
        g = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        g = cv2.resize(g, (g.shape[1] // self.ds, g.shape[0] // self.ds))
        H = np.eye(2, 3)
        if self.prev is not None and self.prev.shape != g.shape:     # resolution changed: start over
            self.prev, self.prev_pts = None, None
        if self.prev_pts is not None and len(self.prev_pts) >= 10:
            nxt, st, _ = cv2.calcOpticalFlowPyrLK(self.prev, g, self.prev_pts, None)
            ok = st.ravel() == 1
            if ok.sum() >= 10:
                A, _ = cv2.estimateAffinePartial2D(self.prev_pts[ok], nxt[ok], method=cv2.RANSAC)
                if A is not None:
                    H = A.copy()
                    H[:, 2] *= self.ds
        self.prev = g
        self.prev_pts = cv2.goodFeaturesToTrack(g, maxCorners=1000, qualityLevel=0.01, minDistance=1, blockSize=3)
        return H


class Track:
    def __init__(self, kf, box, feat, frame, clean=True, k=10):
        self.kf = kf
        self.mean, self.cov = kf.initiate(kf.to_z(box))
        self.feat = feat
        self.tid, self.state, self.activated = None, 'tracked', False
        self.start_frame = self.last_frame = frame
        self.det_box, self.hits = np.asarray(box, float), 1
        self.recent = deque([feat] if feat is not None and clean else [], maxlen=k)   # clean crops, for re-linking
        self.anchor = self.det_box.copy()     # last detection box, moved with the camera while the track is unseen
        self.relink_pending = False           # a new track waiting for its re-link decision

    def descriptor(self):
        return unit_mean(self.recent) if self.recent else self.feat / (np.linalg.norm(self.feat) + 1e-12)

    def warp_anchor(self, H):
        p = np.array([[self.anchor[0], self.anchor[1]], [self.anchor[2], self.anchor[3]]]) @ H[:2, :2].T + H[:2, 2]
        self.anchor = np.r_[p.min(0), p.max(0)]

    @property
    def xyxy(self):
        """Kalman box (prediction / filtered state): used for association."""
        return self.kf.to_box(self.mean)

    def predict(self, kf):
        if self.state != 'tracked':
            self.mean[list(kf.freeze_idx)] = 0.0
        self.mean, self.cov = kf.predict(self.mean, self.cov)

    def apply_warp(self, H):
        """Move the state with the camera: rotate position and velocity, scale the size entries by the zoom."""
        R = H[:2, :2]
        s = math.sqrt(abs(np.linalg.det(R)))
        T8 = np.eye(8)
        T8[:2, :2] = T8[4:6, 4:6] = R
        for i in self.kf.scale_idx:
            T8[i, i] = s
        self.mean = T8 @ self.mean
        self.mean[:2] += H[:2, 2]
        self.cov = T8 @ self.cov @ T8.T
        self.warp_anchor(H)

    def update(self, kf, box, feat, frame, ema, clean=False):
        self.mean, self.cov = kf.update(self.mean, self.cov, kf.to_z(box))
        if feat is not None:
            self.feat = feat if self.feat is None else ema * self.feat + (1 - ema) * feat
            self.feat = self.feat / (np.linalg.norm(self.feat) + 1e-12)
            if clean:
                self.recent.append(feat)
        self.state, self.last_frame = 'tracked', frame
        self.det_box, self.hits = np.asarray(box, float), self.hits + 1
        self.anchor = self.det_box.copy()


class ElasticTracker:
    """update(boxes, scores, feats, warp) once per frame -> the tracks matched in this frame."""

    def __init__(self, cfg=None, use_reid=True, fps=30.0):
        cfg = cfg or TrackerConfig()
        self.cfg, self.use_reid, self.fps = cfg, use_reid, float(fps)
        self.relink = use_reid and cfg.relink
        self.kf = KalmanFilterXYWH()
        self.tracks, self.pool, self.frame, self.next_id = [], [], 0, 1

    def _relink(self, frame_width=None):
        """Compare each new track with nearby lost tracks of similar box height.

        Allow a short overlap when two detections cover the same person at the image edge.
        """
        c = self.cfg
        due = [t for t in self.tracks if t.relink_pending and t.activated and t.last_frame == self.frame and t.hits >= c.relink_hits]
        if not due:
            return
        for t in due:
            t.relink_pending = False
        cands = [L for L in self.tracks + self.pool if L.state in ('lost', 'pool') and L.hits >= c.relink_min_hits
                 and L.feat is not None and (self.frame - L.last_frame) <= c.relink_max_gap_s * self.fps]
        if not cands:
            return
        ctr = lambda b: np.array([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2])
        new_descriptors = np.stack([track.descriptor() for track in due])
        old_descriptors = np.stack([track.descriptor() for track in cands])
        allowed = np.zeros((len(due), len(cands)), bool)
        for i, t in enumerate(due):
            h_t = t.det_box[3] - t.det_box[1]
            for j, L in enumerate(cands):
                h_l = max(L.anchor[3] - L.anchor[1], 1e-6)
                if not 0.5 <= h_t / h_l <= 2.0:
                    continue
                if L.last_frame >= t.start_frame:
                    # The new track has not been shown yet. At the image edge a
                    # clipped person can briefly have two nested detections.
                    overlap_frames = L.last_frame - t.start_frame + 1
                    if overlap_frames > max(1, round(0.35 * self.fps)) or frame_width is None:
                        continue
                    if not same_edge_detection(L.det_box, t.det_box, frame_width):
                        continue
                    appearance_distance = (1 - new_descriptors[i] @ old_descriptors[j]) / 2
                    if appearance_distance > c.relink_thresh - c.relink_margin:
                        continue
                reach = (c.relink_base + c.relink_speed * (self.frame - L.last_frame) / self.fps) * max(h_t, h_l)
                allowed[i, j] = np.linalg.norm(ctr(t.det_box) - ctr(L.anchor)) <= reach
        for i, j in relink_match(new_descriptors, old_descriptors, allowed, c.relink_thresh, c.relink_margin):
            t, L = due[i], cands[j]
            t.tid, t.hits = L.tid, t.hits + L.hits          # the new track carries the old ID from now on
            L.state = 'removed'
        self.pool = [L for L in self.pool if L.state == 'pool']

    def _activate(self, t):
        if t.tid is None:
            t.tid = self.next_id
            self.next_id += 1
        t.activated = True

    def _cost(self, tracks, boxes, feats):
        iou_d = 1 - iou_matrix([t.xyxy for t in tracks], boxes)
        if not self.use_reid or len(tracks) == 0 or len(boxes) == 0:
            return iou_d
        # Motion predictions can drift while a person is hidden. Use the last
        # observed box as a second position reference when recovering the track.
        lost = [i for i, track in enumerate(tracks) if track.state == 'lost']
        if lost:
            anchor_d = 1 - iou_matrix([tracks[i].anchor for i in lost], boxes)
            iou_d[lost] = np.minimum(iou_d[lost], anchor_d)
        emb_d = (1 - np.stack([t.descriptor() for t in tracks]) @ feats.T) / 2
        far = iou_d > self.cfg.proximity_thresh
        if self.cfg.app_weight > 0:          # weighted fusion; appearance only counts for nearby boxes
            w = self.cfg.app_weight
            return np.where(far, iou_d, (1 - w) * iou_d + w * emb_d)
        gated = np.where((emb_d > self.cfg.appearance_thresh) | far, 1.0, emb_d)   # BoT-SORT: min(IoU, gated appearance)
        return np.minimum(iou_d, gated)

    def update(self, boxes, scores, feats=None, warp=None, *, frame_width=None):
        c, self.frame = self.cfg, self.frame + 1
        boxes = np.asarray(boxes, float).reshape(-1, 4)
        scores = np.asarray(scores, float).reshape(-1)
        if feats is None:
            feats = np.zeros((len(boxes), 1), np.float32)
        hi = np.where(scores >= c.track_high_thresh)[0]
        lo = np.where((scores >= c.track_low_thresh) & (scores < c.track_high_thresh))[0]
        ov = iou_matrix(boxes, boxes)
        np.fill_diagonal(ov, 0)
        clean = ov.max(1, initial=0) <= c.relink_max_iou      # crops showing one person: they describe that person

        confirmed = [t for t in self.tracks if t.activated and t.state in ('tracked', 'lost')]
        unconfirmed = [t for t in self.tracks if not t.activated]
        for t in self.tracks:
            t.predict(self.kf)
            if warp is not None:
                t.apply_warp(warp)
        if warp is not None:
            for t in self.pool:
                t.warp_anchor(warp)

        # 1. confident detections vs. confirmed tracks: IoU + appearance
        m1, u_trk, u_hi = linear_assignment(self._cost(confirmed, boxes[hi], feats[hi]), c.match_thresh)
        for ti, di in m1:
            d = hi[di]
            confirmed[ti].update(self.kf, boxes[d], feats[d] if self.use_reid else None, self.frame, c.feat_ema,
                                 clean=bool(clean[d]))

        # 2. low-score detections vs. tracks still unmatched: IoU only, no appearance update
        rest = [confirmed[i] for i in u_trk if confirmed[i].state == 'tracked']
        m2, u_rest, _ = linear_assignment(1 - iou_matrix([t.xyxy for t in rest], boxes[lo]), 0.5)
        for ti, di in m2:
            d = lo[di]
            rest[ti].update(self.kf, boxes[d], None, self.frame, c.feat_ema)
        for i in u_rest:
            rest[i].state = 'lost'

        # 3. unconfirmed tracks vs. the confident detections left (confirmed on their second match)
        hi_left = hi[np.asarray(u_hi, int)]
        m3, u_unc, u_hi2 = linear_assignment(self._cost(unconfirmed, boxes[hi_left], feats[hi_left]), 0.7)
        for ti, di in m3:
            d = hi_left[di]
            unconfirmed[ti].update(self.kf, boxes[d], feats[d] if self.use_reid else None, self.frame, c.feat_ema,
                                   clean=bool(clean[d]))
            self._activate(unconfirmed[ti])
        for i in u_unc:
            unconfirmed[i].state = 'removed'

        # 4. new tracks
        for d in hi_left[np.asarray(u_hi2, int)]:
            if scores[d] >= c.new_track_thresh:
                t = Track(self.kf, boxes[d], feats[d] if self.use_reid else None, self.frame,
                          clean=bool(clean[d]), k=c.relink_k)
                if self.frame == 1:
                    self._activate(t)
                else:
                    t.relink_pending = self.relink
                self.tracks.append(t)

        # 5. re-link
        if self.relink:
            self._relink(frame_width)

        for t in self.tracks:
            if t.state == 'lost' and self.frame - t.last_frame > c.track_buffer:
                t.state = 'pool' if self.relink and t.activated and t.hits >= c.relink_min_hits else 'removed'
                if t.state == 'pool':
                    self.pool.append(t)
        self.tracks = [t for t in self.tracks if t.state not in ('removed', 'pool')]
        self.pool = [t for t in self.pool if self.frame - t.last_frame <= c.relink_max_gap_s * self.fps]
        return [t for t in self.tracks if t.state == 'tracked' and t.activated and t.last_frame == self.frame]
