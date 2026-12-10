from bisect import bisect_right
from collections import defaultdict
from itertools import combinations
from math import ceil, dist
from statistics import median

import numpy as np

from reidentify import similarity


def project_feet(view, camera, bounds, box, *, allow_horizontal_clip=False):
    left, _, right, bottom = box
    if bottom >= camera["height"] - 1:
        return None
    if not allow_horizontal_clip and (left <= 0 or right >= camera["width"] - 1):
        return None

    image_width, image_height = view["image"]
    x = (left + right) / 2 * image_width / camera["width"]
    y = bottom * image_height / camera["height"]
    if "intrinsics" in view:
        fx, fy, cx, cy = view["intrinsics"]
        k1, k2 = view["radial"]
        a, b = (x - cx) / fx, (y - cy) / fy
        x, y = a, b
        for _ in range(8):
            radius_squared = x * x + y * y
            scale = 1 + k1 * radius_squared + k2 * radius_squared ** 2
            x, y = a / scale, b / scale

    a, b, c, d, e, f, g, h, i = view["matrix"]
    w = g * x + h * y + i
    if abs(w) < 1e-10:
        return None
    x, y = (a * x + b * y + c) / w, (d * x + e * y + f) / w
    min_x, min_y, width, height = bounds
    if min_x <= x <= min_x + width and min_y <= y <= min_y + height:
        return x, y


class SpatialMatcher:
    def __init__(self, calibration, fps, threshold):
        self.bounds = calibration["bounds"]
        self.views = calibration["views"]
        self.window = max(3, ceil(fps * 0.5))
        self.distance_limit = 0.10 * min(self.bounds[2:])
        self.appearance_threshold = max(0.62, threshold - 0.03)
        self.consensus_window = ceil(fps * 1.5)
        self.consensus_frames = max(3, ceil(fps * 0.85))
        self.consensus_appearance = max(0.54, threshold - 0.11)
        self.single_subject_frames = max(3, ceil(fps * 0.7))

    def observations(self, tracks, cameras, frame, window, synchronized=False, allow_horizontal_clip=False):
        points = {}
        appearance = {}
        for track in tracks:
            camera = track.camera_id
            if camera not in self.views:
                continue
            recent = {index: track.boxes[index] for index in range(frame - window + 1, frame + 1)
                      if index in track.boxes}
            if not recent:
                continue

            key = camera, track.local_id
            end = bisect_right(track.embedding_frames, frame) if synchronized else len(track.embeddings)
            if not end:
                continue
            appearance[key] = np.stack(track.embeddings[max(0, end - 6):end])
            points[key] = {
                index: point for index, box in recent.items()
                if (point := project_feet(self.views[camera], cameras[camera], self.bounds, box,
                                          allow_horizontal_clip=allow_horizontal_clip)) is not None
            }
        return points, appearance

    def single_subject(self, tracks, cameras, frame):
        points, appearance = self.observations(tracks, cameras, frame, self.consensus_window,
                                               synchronized=True, allow_horizontal_clip=True)
        clear, _ = self.observations(tracks, cameras, frame, self.consensus_window, synchronized=True)
        supported = set()
        reliable_pair = False
        for first, second in combinations(points, 2):
            shared = points[first].keys() & points[second].keys()
            if len(shared) < self.single_subject_frames or frame - max(shared) > 2:
                continue
            nearby = [index for index in shared if dist(points[first][index], points[second][index]) <= 1.15 * self.distance_limit]
            if len(nearby) < 0.75 * len(shared) or similarity(appearance[first], appearance[second]) < 0.55:
                continue
            supported.update((first, second))
            # A clipped view can support the match after two clear views agree.
            if sum(index in clear[first] and index in clear[second] for index in nearby) >= self.single_subject_frames:
                reliable_pair = True
        if reliable_pair and len(supported) == len(tracks):
            return points, appearance
        return {}, {}

    def pairs(self, tracks, cameras, frame, eligible):
        points, appearance = self.observations(tracks, cameras, frame, self.window)
        scores = {}
        alternatives = defaultdict(dict)
        for first, second in combinations(points, 2):
            if first[0] == second[0]:
                continue
            shared = sorted(points[first].keys() & points[second].keys())[-3:]
            if len(shared) < 3 or frame - shared[-1] > 2 or any(
                dist(points[first][index], points[second][index]) > self.distance_limit for index in shared
            ):
                continue

            score = similarity(appearance[first], appearance[second])
            scores[first, second] = score
            alternatives[first, second[0]][second] = score
            alternatives[second, first[0]][first] = score

        margin = 0.12
        return [
            (first, second) for (first, second), score in scores.items()
            if first in eligible and second in eligible and score >= self.appearance_threshold
            and all(
                other <= score - margin
                for source, target in ((first, second), (second, first))
                for key, other in alternatives[source, target[0]].items() if key != target
            )
        ]

    def consensus(self, tracks, cameras, frame, ids):
        points, appearance = self.observations(tracks, cameras, frame, self.consensus_window)
        neighbors = defaultdict(list)
        for first, second in combinations(points, 2):
            if first[0] == second[0]:
                continue
            shared = points[first].keys() & points[second].keys()
            if len(shared) < self.consensus_frames or frame - max(shared) > 2:
                continue
            close = sum(dist(points[first][index], points[second][index]) <= self.distance_limit for index in shared)
            if close >= 0.75 * len(shared):
                neighbors[first, second[0]].append(second)
                neighbors[second, first[0]].append(first)

        support = defaultdict(list)
        for (first, _), matches in neighbors.items():
            if len(matches) != 1:
                continue
            second, = matches
            if len(neighbors[second, first[0]]) == 1 and ids[first] != ids[second]:
                if similarity(appearance[first], appearance[second]) >= self.consensus_appearance:
                    support[first, ids[second]].append(second)

        # Two different views must independently point to the same ID.
        return [(key, identity, matches) for (key, identity), matches in support.items() if len(matches) >= 2]

    def repair_matches(self, tracks, cameras, frame, ids, fps):
        reference = next(iter(cameras))
        points, appearance = self.observations(tracks, cameras, frame, self.consensus_window, synchronized=True)
        distances = {}
        choices = defaultdict(list)
        for first, second in combinations(points, 2):
            if first[0] == second[0]:
                continue
            shared = points[first].keys() & points[second].keys()
            if len(shared) < max(3, ceil(fps * 0.75)) or frame - max(shared) > 3:
                continue
            gaps = [dist(points[first][index], points[second][index]) for index in shared]
            typical_gap = median(gaps)
            distances[first, second] = distances[second, first] = typical_gap
            close = sum(gap <= self.distance_limit for gap in gaps) / len(gaps)
            if typical_gap > self.distance_limit or close < 0.7:
                continue
            score = similarity(appearance[first], appearance[second])
            if score < max(0.60, self.consensus_appearance):
                continue
            rank = score - 0.35 * typical_gap / self.distance_limit
            choices[first, second[0]].append((rank, second, score, close))
            choices[second, first[0]].append((rank, first, score, close))

        best = {}
        for key, options in choices.items():
            options.sort(reverse=True)
            if len(options) == 1 or options[0][0] - options[1][0] >= 0.08:
                best[key] = options[0][1:]

        repairs = {}
        for (key, camera), (anchor, score, close) in best.items():
            if camera != reference or ids[key] == ids[anchor]:
                continue
            if best.get((anchor, key[0]), (None,))[0] != key:
                continue
            other = next(camera for camera in cameras if camera not in (reference, key[0]))
            support = best.get((anchor, other))
            corroborated = support is not None and best.get((key, other), (None,))[0] == support[0]
            old_anchor = next((view for view in points if view[0] == reference and ids[view] == ids[key]), None)
            contradicted = distances.get((key, old_anchor), 0) > 1.5 * self.distance_limit
            if corroborated or (contradicted and score >= 0.72 and close >= 0.8):
                repairs[key] = anchor, corroborated
        return repairs, points
