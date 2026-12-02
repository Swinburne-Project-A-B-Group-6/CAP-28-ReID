from contextlib import closing
from dataclasses import dataclass, field

from imageio_ffmpeg import read_frames
import numpy as np

from elasticid_rt import DET_MODEL, REID_MODEL, Pipeline, load_models


@dataclass
class Track:
    camera_id: str
    local_id: int
    boxes: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)
    embeddings: list[np.ndarray] = field(default_factory=list)


@dataclass
class Camera:
    id: str
    file: str
    width: int
    height: int
    frame_count: int
    tracks: list[Track]


def create_tracker(threads, fps):
    for model in (DET_MODEL, REID_MODEL):
        if not model.is_file():
            raise FileNotFoundError(f"ElasticID model missing: {model}. Copy both ONNX files into AI/models.")

    detector, encoder = load_models(threads=threads)

    def track(camera_id, video):
        pipeline = Pipeline(detector, encoder, fps=fps)
        return track_recording(camera_id, video, pipeline, fps)

    return track


def track_recording(camera_id, video, pipeline, fps):
    tracks = {}
    last_sample = {}
    sample_interval = max(1, round(fps / 3))
    frame_count = 0
    # Round source timestamps up to align samples with the playback clock.
    frames = read_frames(
        str(video), pix_fmt="bgr24",
        output_params=["-map", "0:v:0", "-an", "-sn", "-dn",
                       "-vf", f"fps={fps}:start_time=0:round=up", "-threads", "1"],
    )
    with closing(frames):
        width, height = next(frames)["size"]
        for frame, pixels in enumerate(frames):
            frame_count = frame + 1
            image = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 3)
            people = pipeline.step(image)
            # Reuse the clean crop embeddings already computed by the tracker.
            active = {state.tid: state for state in pipeline.tracker.tracks}
            for local_id, (x1, y1, x2, y2) in people:
                box = (max(0, round(x1)), max(0, round(y1)), min(width, round(x2)), min(height, round(y2)))
                if box[0] >= box[2] or box[1] >= box[3]:
                    continue
                if local_id not in tracks:
                    tracks[local_id] = Track(camera_id, local_id)
                track = tracks[local_id]
                track.boxes[frame] = box
                recent = active[local_id].recent
                if not recent or frame - last_sample.get(local_id, -sample_interval) < sample_interval:
                    continue
                embedding = recent[-1]
                if track.embeddings and embedding is track.embeddings[-1]:
                    continue
                if np.isfinite(embedding).all() and embedding.any():
                    track.embeddings.append(embedding)
                    last_sample[local_id] = frame
            if frame_count % 250 == 0:
                print(f"  {camera_id}: {frame_count} frames", flush=True)
    if frame_count == 0:
        raise ValueError(f"{camera_id}: no video frames could be decoded")
    return Camera(camera_id, video.name, width, height, frame_count, list(tracks.values()))
