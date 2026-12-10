import json
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from itertools import combinations
from math import ceil, dist
from threading import Barrier, Event, Lock
from time import monotonic

import numpy as np

from reidentify import appearance_samples, associate, similarity
from spatial_reidentify import SpatialMatcher


class LiveTracking:
    def __init__(self, cameras, fps, threshold, ground_plane=None):
        self.cameras = {camera_id: {"id": camera_id, "file": path.name} for camera_id, path in cameras}
        self.fps = fps
        self.buffer_frames = ceil(fps * 1.8)
        self.threshold = threshold
        self.spatial = SpatialMatcher(ground_plane, fps, threshold) if ground_plane else None
        self.lock = Lock()
        self.ready = Barrier(len(cameras), action=self.start)
        self.cancelled = Event()
        self.started = 0
        self.ids = {}
        self.people = {}
        self.tracks = {}
        self.next_id = 1
        self.latest_frames = {camera_id: -1 for camera_id in self.cameras}
        self.review_interval = max(1, round(fps * 0.5))
        self.next_review = self.review_interval
        self.previous_matches = set()
        self.spatial_links = set()
        self.review_frames = {camera_id: {} for camera_id in self.cameras} if self.spatial and len(self.cameras) == 3 else {}
        self.redirects = {}
        self.repaired = False
        self.continuations = {}
        self.recent_repairs = {}
        self.single_subject_links = {}

    def start(self):
        self.send({
            "type": "start", "fps": self.fps, "bufferFrames": self.buffer_frames,
            "cameras": list(self.cameras.values()),
        })
        self.started = monotonic()

    def camera_ready(self, camera_id, width, height):
        self.cameras[camera_id].update(width=width, height=height)
        self.ready.wait()

    def stop(self):
        self.cancelled.set()
        self.ready.abort()

    def should_analyze(self, frame):
        wait = self.started + frame / self.fps - monotonic()
        if self.cancelled.wait(max(0, wait)):
            raise InterruptedError("Live tracking was cancelled.")
        return wait >= -0.4

    def frame(self, camera_id, frame, detections):
        with self.lock:
            for track, box, embedding in detections:
                track.boxes[frame] = box
                if embedding is not None:
                    track.embeddings.append(embedding)
                    track.embedding_frames.append(frame)
                key = track.camera_id, track.local_id
                self.tracks[key] = track
                if embedding is not None or key not in self.ids:
                    self.identify(track, frame)

            self.latest_frames[camera_id] = frame
            watermark = min(self.latest_frames.values())
            review = watermark >= self.next_review
            if review:
                if len(self.people) > 1:
                    self.reconcile()
                self.next_review = watermark + self.review_interval

            boxes = [
                {"id": self.ids.get((camera_id, track.local_id)), "trackId": track.local_id, "box": box}
                for track, box, _ in detections
            ]
            if self.review_frames:
                self.continue_ids(camera_id, frame, boxes)
                self.review_frames[camera_id][frame] = boxes
            self.send({"type": "frame", "cameraId": camera_id, "frame": frame, "boxes": boxes})
            if review and self.review_frames:
                self.repair_frames(watermark)

    def identify(self, track, frame):
        key = (track.camera_id, track.local_id)
        global_id = self.ids.get(key)
        if len(track.embeddings) < 3 or frame - next(iter(track.boxes)) < self.fps * 1.25:
            return
        samples = appearance_samples(track)
        if global_id is None:
            matches = sorted(
                (max(similarity(samples, view) for view in views.values()), other_id)
                for other_id, views in self.people.items() if track.camera_id not in views
            )
            if matches and matches[-1][0] >= self.threshold:
                if len(matches) > 1 and matches[-1][0] - matches[-2][0] < 0.05:
                    return
                global_id = matches[-1][1]
            else:
                if self.people and len(track.embeddings) < 5:
                    return
                global_id = self.next_id
                self.next_id += 1
                self.people[global_id] = {}
            self.ids[key] = global_id
            from_frame = max(0, frame - self.buffer_frames)
            for index in range(from_frame, frame):
                for detection in self.review_frames.get(track.camera_id, {}).get(index, []):
                    if detection["trackId"] == track.local_id and detection["id"] is None:
                        detection["id"] = global_id
            self.send({
                "type": "assign", "cameraId": track.camera_id, "trackId": track.local_id, "id": global_id,
                "fromFrame": from_frame, "frame": frame,
            })
        self.people[global_id][track.camera_id] = samples

    def reconcile(self):
        # Appearance-only merges require two reviews. Spatial matches have checks across multiple frames.
        ready_tracks = [self.tracks[key] for key in self.ids if len(self.tracks[key].embeddings) >= 5]
        groups = associate(ready_tracks, self.threshold, use_recent=True)
        memberships = defaultdict(set)
        for key, global_id in self.ids.items():
            memberships[global_id].add(groups.get(key))
        by_group = defaultdict(list)
        for global_id, matches in memberships.items():
            if len(matches) == 1 and None not in matches:
                by_group[next(iter(matches))].append(global_id)

        candidates = {pair for ids in by_group.values() for pair in combinations(sorted(ids), 2)}
        if self.spatial:
            eligible = {key for key, global_id in self.ids.items() if len(self.people[global_id]) == 1}
            watermark = min(self.latest_frames.values())
            spatial_pairs = {
                tuple(sorted((self.ids[first], self.ids[second])))
                for first, second in self.spatial.pairs(ready_tracks, self.cameras, watermark, eligible)
            }
        else:
            spatial_pairs = set()
        confirmed = candidates & self.previous_matches
        redirects = {}
        for keep, merge in sorted(confirmed | spatial_pairs):
            first, second = self.people.get(keep), self.people.get(merge)
            # A live ID can only own one track per camera.
            if first is None or second is None or first.keys() & second.keys():
                continue
            if (keep, merge) not in confirmed and (len(first) != 1 or len(second) != 1):
                continue
            self.merge(keep, merge, redirects)

        if self.spatial:
            for key, keep, matches in self.spatial.consensus(ready_tracks, self.cameras, watermark, self.ids):
                merge = self.ids[key]
                if keep not in self.people or len(self.people[merge]) != 1 or key[0] in self.people[keep]:
                    continue
                if self.merge(keep, merge, redirects):
                    self.spatial_links.update(tuple(sorted((key, match))) for match in matches)
        self.previous_matches = candidates
        if redirects:
            self.send({"type": "merge", "redirects": redirects})

    def merge(self, keep, merge, redirects):
        if self.repaired:
            for frames in self.review_frames.values():
                for boxes in frames.values():
                    present = {self.current_id(box["id"]) for box in boxes}
                    if keep in present and merge in present:
                        return False
        self.people[keep].update(self.people.pop(merge))
        for key, global_id in self.ids.items():
            if global_id == merge:
                self.ids[key] = keep
        redirects[merge] = [keep]
        self.redirects[merge] = keep
        return True

    def current_id(self, identity):
        while identity in self.redirects:
            identity = self.redirects[identity]
        return identity

    def continue_ids(self, camera, frame, boxes):
        occupied = {box["id"] for box in boxes}
        for box in boxes:
            key = camera, box["trackId"]
            anchor = self.continuations.get(key)
            # Keep a recently verified ID through a clipped view or camera exit.
            if len(boxes) == 1 and key in self.single_subject_links:
                confirmed_anchor, _, confirmed = self.single_subject_links[key]
                if frame - confirmed <= 3 * self.fps:
                    anchor = confirmed_anchor
            elif len(boxes) > 1:
                self.single_subject_links.pop(key, None)
            if anchor is not None and self.ids[anchor] not in occupied:
                box["id"] = self.ids[anchor]
                occupied.add(box["id"])
                self.repaired = True

    def is_continuation(self, key, anchor, frame):
        if len(self.people[self.ids[key]]) != 1:
            return False
        start = min(self.tracks[key].boxes)
        if frame - start > self.buffer_frames + self.spatial.consensus_window:
            return False
        previous = [track for other, track in self.tracks.items()
                    if other != key and other[0] == key[0] and self.ids.get(other) == self.ids[anchor]]
        return bool(previous) and all(max(track.boxes) < start for track in previous)

    def ground_position(self, key, frame, points):
        positions = points.get(key, {})
        if frame in positions or frame in self.tracks[key].boxes:
            return positions.get(frame)
        before = max((index for index in positions if index < frame), default=frame)
        after = min((index for index in positions if index > frame), default=frame)
        if before < frame < after and after - before <= max(2, round(self.fps * 0.3)):
            fraction = (frame - before) / (after - before)
            return tuple(a + (b - a) * fraction for a, b in zip(positions[before], positions[after]))

    def single_subject_repair(self, frame):
        keys = []
        for camera, frames in self.review_frames.items():
            boxes = next((frames[index] for index in range(frame, frame - 3, -1) if index in frames), [])
            if not boxes:
                continue
            key = camera, boxes[0]["trackId"]
            if len(boxes) != 1 or key not in self.ids or bisect_right(self.tracks[key].embedding_frames, frame) < 5:
                return None, {}
            keys.append(key)
        ids = {self.ids[key] for key in keys}
        if len(ids) < 2:
            return None, {}

        points, samples = self.spatial.single_subject([self.tracks[key] for key in keys], self.cameras, frame)
        if not points:
            return None, {}
        previous = set()
        for key in keys:
            anchor, confirmed = self.recent_repairs.get(key, (None, 0))
            if anchor in keys and frame - confirmed <= ceil(self.fps):
                previous.add(anchor)
        if len(previous) == 1:
            return next(iter(previous)), points

        scores = defaultdict(dict)
        for key, track in self.tracks.items():
            identity = self.ids.get(key)
            start_samples = min(12, bisect_right(track.embedding_frames, frame))
            if identity not in ids or start_samples < 5:
                continue
            history = np.stack(track.embeddings[:start_samples])
            score = max(similarity(history, values) for other, values in samples.items() if key[0] != other[0])
            scores[identity][key[0]] = max(scores[identity].get(key[0], 0), score)
        # Two earlier camera views must support the identity independently.
        ranked = sorted((sorted(views.values())[-2], identity) for identity, views in scores.items() if len(views) >= 2)
        if not ranked or ranked[-1][0] < 0.64 or len(ranked) > 1 and ranked[-1][0] - ranked[-2][0] < 0.07:
            return None, {}
        return next(key for key in keys if self.ids[key] == ranked[-1][1]), points

    def repair_frames(self, frame):
        tracks = [self.tracks[key] for key in self.ids if len(self.tracks[key].embeddings) >= 5]
        repairs, points = self.spatial.repair_matches(tracks, self.cameras, frame, self.ids, self.fps)
        anchor, single_subject = self.single_subject_repair(frame)
        if anchor is not None:
            for key in single_subject:
                if self.ids[key] != self.ids[anchor]:
                    repairs[key] = anchor, False
                    previous_anchor, start, confirmed = self.single_subject_links.get(key, (None, frame, frame))
                    if previous_anchor != anchor or frame - confirmed > 3 * self.fps:
                        start = frame
                    self.single_subject_links[key] = anchor, start, frame
            points.update(single_subject)
        for key, (anchor, corroborated) in repairs.items():
            if key in self.single_subject_links and self.single_subject_links[key][0] != anchor:
                del self.single_subject_links[key]
            if key in self.continuations and self.continuations[key] != anchor:
                del self.continuations[key]
            if corroborated and self.is_continuation(key, anchor, frame):
                self.continuations[key] = anchor
            self.recent_repairs[key] = anchor, frame
        max_gap = ceil(self.fps * 1.25)
        self.recent_repairs = {key: value for key, value in self.recent_repairs.items() if frame - value[1] <= max_gap}
        start = max(0, frame - self.spatial.consensus_window + 1)
        self.single_subject_links = {key: value for key, value in self.single_subject_links.items()
                                     if value[2] + 3 * self.fps >= start}
        if not self.recent_repairs and not self.single_subject_links:
            return
        for camera, frames in self.review_frames.items():
            links = {key[1]: value for key, value in self.recent_repairs.items() if key[0] == camera}
            single_links = {key[1]: value for key, value in self.single_subject_links.items() if key[0] == camera}
            if not links and not single_links:
                continue
            for index in range(start, frame + 1):
                boxes = frames.get(index, [])
                before = {box["trackId"]: self.current_id(box["id"]) for box in boxes}
                proposals = {}
                for local_id, (anchor, confirmed) in links.items():
                    if local_id not in before:
                        continue
                    position = self.ground_position((camera, local_id), index, points)
                    target = self.ground_position(anchor, index, points)
                    if position is not None and target is not None:
                        if dist(position, target) > self.spatial.distance_limit:
                            continue
                    elif not confirmed < index <= confirmed + max_gap:
                        continue
                    proposals[local_id] = anchor, target
                if len(boxes) == 1:
                    local_id = boxes[0]["trackId"]
                    anchor, first_confirmed, confirmed = single_links.get(local_id, (None, 0, 0))
                    if anchor is not None and first_confirmed <= index <= confirmed + 3 * self.fps:
                        proposals.setdefault(local_id, (anchor, None))
                after = self.review_identities(camera, index, before, proposals, points)
                if after != before:
                    self.repaired = True
                    replacements = [dict(box, id=after[box["trackId"]]) for box in boxes]
                    frames[index] = replacements
                    self.send({"type": "frame", "replace": True, "cameraId": camera, "frame": index, "boxes": replacements})

    def review_identities(self, camera, frame, before, proposals, points):
        claims = Counter(self.ids[anchor] for anchor, _ in proposals.values())
        proposals = {key: value for key, value in proposals.items() if claims[self.ids[value[0]]] == 1}
        owners = {identity: key for key, identity in before.items() if identity is not None}
        # Remove a move if its target is still held by a plausible observation.
        displaced = set()
        while proposals:
            blocked = []
            displaced.clear()
            for key, (anchor, target) in proposals.items():
                owner = owners.get(self.ids[anchor])
                if owner is None or owner == key or owner in proposals:
                    continue
                position = points.get((camera, owner), {}).get(frame)
                if position is not None and target is not None and dist(position, target) > 1.5 * self.spatial.distance_limit:
                    displaced.add(owner)
                else:
                    blocked.append(key)
            if not blocked:
                break
            for key in blocked:
                del proposals[key]
        after = before.copy()
        if proposals:
            after.update({key: None for key in displaced})
            after.update({key: self.ids[anchor] for key, (anchor, _) in proposals.items()})
        return after

    def reviewed_tracks(self):
        tracks = {}
        for camera, frames in self.review_frames.items():
            people = tracks[camera] = defaultdict(dict)
            for frame, boxes in frames.items():
                for box in boxes:
                    identity = self.current_id(box["id"])
                    if identity is not None:
                        people[identity][frame] = box["box"]
        return tracks

    def final_redirects(self, global_ids):
        redirects = defaultdict(set)
        for key, previous in self.ids.items():
            redirects[previous].add(global_ids[key])
        return {previous: sorted(ids) for previous, ids in redirects.items()}

    @staticmethod
    def send(message):
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()
