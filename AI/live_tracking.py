import json
import sys
from collections import defaultdict
from itertools import combinations
from threading import Barrier, Event, Lock
from time import monotonic

from reidentify import appearance_samples, associate, similarity


class LiveTracking:
    def __init__(self, cameras, fps, threshold):
        self.cameras = {camera_id: {"id": camera_id, "file": path.name} for camera_id, path in cameras}
        self.fps = fps
        self.threshold = threshold
        self.lock = Lock()
        self.ready = Barrier(len(cameras), action=self.start)
        self.cancelled = Event()
        self.started = 0
        self.ids = {}
        self.people = {}
        self.tracks = {}
        self.next_id = 1
        self.latest_frames = {camera_id: -1 for camera_id in self.cameras}
        self.next_review = fps * 3
        self.previous_matches = set()

    def start(self):
        self.send({"type": "start", "fps": self.fps, "cameras": list(self.cameras.values())})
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
                self.tracks[track.camera_id, track.local_id] = track
                self.identify(track, frame)

            self.latest_frames[camera_id] = frame
            watermark = min(self.latest_frames.values())
            if watermark >= self.next_review:
                self.reconcile()
                self.next_review = watermark + self.fps * 2

            boxes = [
                {"id": self.ids.get((camera_id, track.local_id)), "box": box}
                for track, box, _ in detections
            ]
            self.send({"type": "frame", "cameraId": camera_id, "frame": frame, "boxes": boxes})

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
        self.people[global_id][track.camera_id] = samples

    def reconcile(self):
        # Only merge displayed IDs whose entire groups agree in two reviews.
        ready_tracks = [self.tracks[key] for key in self.ids if len(self.tracks[key].embeddings) >= 6]
        groups = associate(ready_tracks, self.threshold)
        memberships = defaultdict(set)
        for key, global_id in self.ids.items():
            memberships[global_id].add(groups.get(key))
        by_group = defaultdict(list)
        for global_id, matches in memberships.items():
            if len(matches) == 1 and None not in matches:
                by_group[next(iter(matches))].append(global_id)

        candidates = {pair for ids in by_group.values() for pair in combinations(sorted(ids), 2)}
        redirects = {}
        for keep, merge in sorted(candidates & self.previous_matches):
            first, second = self.people.get(keep), self.people.get(merge)
            # A live ID can only own one track per camera.
            if first is None or second is None or first.keys() & second.keys():
                continue
            first.update(self.people.pop(merge))
            for key, global_id in self.ids.items():
                if global_id == merge:
                    self.ids[key] = keep
            redirects[merge] = [keep]
        self.previous_matches = candidates
        if redirects:
            self.send({"type": "merge", "redirects": redirects})

    def final_redirects(self, global_ids):
        redirects = defaultdict(set)
        for key, previous in self.ids.items():
            redirects[previous].add(global_ids[key])
        return {previous: sorted(ids) for previous, ids in redirects.items()}

    @staticmethod
    def send(message):
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()
