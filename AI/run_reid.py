import argparse
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent


def parse_camera(value):
    camera_id, equals, name = value.partition("=")
    if not equals or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", camera_id):
        raise argparse.ArgumentTypeError("camera must be CAMERA-ID=PATH")
    path = Path(name).resolve()
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"video does not exist: {path}")
    return camera_id, path


def parse_args():
    parser = argparse.ArgumentParser(description="Track people across synchronized video files.")
    parser.add_argument("--camera", action="append", type=parse_camera, required=True,
                        help="CAMERA-ID=PATH, repeat once per synchronized video")
    parser.add_argument("--tracking", type=Path, help="new JSON file (default: AI/output/<time>.json)")
    parser.add_argument("--fps", type=int, default=12, help="frames analyzed per second (default: 12)")
    parser.add_argument("--match-threshold", type=float, default=0.65,
                        help="cross-camera similarity threshold (default: %(default)s)")
    args = parser.parse_args()
    if len(args.camera) < 2 or len({name.lower() for name, _ in args.camera}) != len(args.camera):
        parser.error("supply at least two cameras with distinct IDs")
    if args.fps <= 0:
        parser.error("--fps must be positive")
    if not 0 <= args.match_threshold <= 1:
        parser.error("--match-threshold must be between 0 and 1")
    args.tracking = (args.tracking or ROOT / "output" / datetime.now().strftime("%Y%m%d-%H%M%S.json")).resolve()
    if args.tracking.suffix.lower() != ".json":
        parser.error("--tracking must be a .json file")
    if args.tracking.exists():
        parser.error(f"tracking file already exists: {args.tracking}")
    return args


def build_session(cameras, global_ids, fps):
    tracks = {}
    for camera in cameras:
        boxes = defaultdict(dict)
        tracks[camera.id] = boxes
        for track in camera.tracks:
            global_id = global_ids[camera.id, track.local_id]
            if not boxes[global_id].keys().isdisjoint(track.boxes):
                raise ValueError(f"{camera.id}: overlapping tracks for Global ID {global_id}")
            boxes[global_id].update(track.boxes)
    return {
        "version": 1,
        "fps": fps,
        "cameras": [
            {"id": camera.id, "file": camera.file, "width": camera.width, "height": camera.height,
             "frameCount": camera.frame_count}
            for camera in cameras
        ],
        "tracks": tracks,
    }


def format_tracking(data):
    text = json.dumps(data, indent=2, allow_nan=False)
    return re.sub(r"\[\n\s*(-?\d+),\s+(-?\d+),\s+(-?\d+),\s+(-?\d+)\s*\]",
                  r"[\1, \2, \3, \4]", text) + "\n"


def run(args):
    from elasticid import create_tracker
    from reidentify import associate

    print("AI model: ElasticID", flush=True)
    tracker = create_tracker(min(8, os.cpu_count() or 1), args.fps)
    cameras = []
    for camera_id, source in args.camera:
        print(f"{camera_id}: tracking {source.name} at {args.fps} FPS", flush=True)
        camera = tracker(camera_id, source)
        if cameras and camera.frame_count != cameras[0].frame_count:
            raise ValueError(f"{camera_id}: expected {cameras[0].frame_count} synchronized frames, "
                             f"decoded {camera.frame_count}")
        cameras.append(camera)
        print(f"{camera_id}: {camera.frame_count} frames, {len(camera.tracks)} local tracks", flush=True)

    local_tracks = [track for camera in cameras for track in camera.tracks]
    global_ids = associate(local_tracks, args.match_threshold)
    data = build_session(cameras, global_ids, args.fps)
    args.tracking.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".reid-", dir=args.tracking.parent) as tracking_temp:
        staged_tracking = Path(tracking_temp) / "tracking.json"
        staged_tracking.write_text(format_tracking(data), encoding="utf-8")
        if os.name == "nt":
            staged_tracking.rename(args.tracking)
        else:
            os.link(staged_tracking, args.tracking)

    print(f"Tracking ({len(set(global_ids.values()))} global IDs): {args.tracking}", flush=True)


if __name__ == "__main__":
    try:
        run(parse_args())
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(f"Re-ID failed: {error}")
