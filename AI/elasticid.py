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
    embedding_frames: list[int] = field(default_factory=list)


@dataclass
class Camera:
    id: str
    file: str
    width: int
    height: int
    frame_count: int
    tracks: list[Track]


def create_tracker(threads, fps, live, device="auto"):
    for model in (DET_MODEL, REID_MODEL):
        if not model.is_file():
            raise FileNotFoundError(f"ElasticID model missing: {model}. Copy both ONNX files into AI/models.")

    detector, encoder = load_models(device=device, threads=threads, encoder_device="cpu")
    detector_device = "CUDA" if "CUDAExecutionProvider" in detector.session.get_providers() else "CPU"
    print(f"Detector: {detector_device}. Re-ID encoder: CPU.", flush=True)

    def track(camera_id, video):
        pipeline = Pipeline(detector, encoder, fps=fps)
        return track_recording(camera_id, video, pipeline, fps, live)

    return track


def track_recording(camera_id, video, pipeline, fps, live):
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
        live.camera_ready(camera_id, width, height)
        for frame, pixels in enumerate(frames):
            frame_count = frame + 1
            if not live.should_analyze(frame):
                continue
            image = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 3)
            people = pipeline.step(image)
            detections = []
            # Reuse the clean crop embeddings already computed by the tracker.
            active = {state.tid: state for state in pipeline.tracker.tracks}
            for local_id, (x1, y1, x2, y2) in people:
                box = (max(0, round(x1)), max(0, round(y1)), min(width, round(x2)), min(height, round(y2)))
                if box[0] >= box[2] or box[1] >= box[3]:
                    continue
                if local_id not in tracks:
                    tracks[local_id] = Track(camera_id, local_id)
                track = tracks[local_id]
                recent = active[local_id].recent
                embedding = None
                if recent and frame - last_sample.get(local_id, -sample_interval) >= sample_interval:
                    sample = recent[-1]
                    is_new = not track.embeddings or sample is not track.embeddings[-1]
                    if is_new and np.isfinite(sample).all() and sample.any():
                        embedding = sample
                        last_sample[local_id] = frame
                detections.append((track, box, embedding))
            live.frame(camera_id, frame, detections)
    if frame_count == 0:
        raise ValueError(f"{camera_id}: no video frames could be decoded")
    return Camera(camera_id, video.name, width, height, frame_count, list(tracks.values()))
