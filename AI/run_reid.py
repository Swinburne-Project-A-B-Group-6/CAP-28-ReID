import argparse
import json
import os
import re
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread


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
    parser.add_argument("--fps", type=int, default=9, help="frames analyzed per second (default: %(default)s)")
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto",
                        help="device for person detection (default: %(default)s)")
    parser.add_argument("--cancel-on-stdin-close", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--ground-plane", type=json.loads, help=argparse.SUPPRESS)
    parser.add_argument("--match-threshold", type=float, default=0.65,
                        help="cross-camera similarity threshold (default: %(default)s)")
    args = parser.parse_args()
    if len(args.camera) < 2 or len({name.lower() for name, _ in args.camera}) != len(args.camera):
        parser.error("supply at least two cameras with distinct IDs")
    if len(args.camera) > 3:
        parser.error("live tracking supports up to three cameras")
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


def build_session(cameras, global_ids, fps, reviewed=None):
    tracks = {}
    for camera in cameras:
        if reviewed is not None:
            tracks[camera.id] = reviewed[camera.id]
            continue
        boxes = defaultdict(dict)
        tracks[camera.id] = boxes
        for track in camera.tracks:
            if not track.boxes:
                continue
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


def prepare_cuda_runtime():
    if sys.platform != "win32":
        return

    packages = ROOT / ".runtime" / "gpu1060"
    python_tag = f"Tag: cp{sys.version_info.major}{sys.version_info.minor}-"
    if any(python_tag in wheel.read_text(encoding="utf-8")
           for wheel in packages.glob("onnxruntime_gpu-*.dist-info/WHEEL")):
        sys.path.insert(0, str(packages))

    import onnxruntime as ort

    if "CUDAExecutionProvider" in ort.get_available_providers() and hasattr(ort, "preload_dlls"):
        ort.preload_dlls(directory="" if str(packages) in sys.path else None)


def run(args):
    if args.device != "cpu":
        prepare_cuda_runtime()

    from elasticid import create_tracker
    from live_tracking import LiveTracking
    from reidentify import associate

    live = LiveTracking(args.camera, args.fps, args.match_threshold, args.ground_plane)
    if args.cancel_on_stdin_close:
        def watch_connection():
            os.read(sys.stdin.fileno(), 1)
            live.stop()

        Thread(target=watch_connection, daemon=True).start()
    threads = max(1, (os.cpu_count() or 1) * 4 // 5)
    print(f"AI model: ElasticID ({threads} ONNX threads)", file=sys.stderr, flush=True)
    tracker = create_tracker(threads, args.fps, live, device=args.device)

    def analyze_camera(camera_input):
        camera_id, source = camera_input
        print(f"{camera_id}: tracking {source.name} at {args.fps} FPS", file=sys.stderr, flush=True)
        try:
            camera = tracker(camera_id, source)
        except Exception:
            live.stop()
            raise
        print(f"{camera_id}: {camera.frame_count} frames, {len(camera.tracks)} local tracks", file=sys.stderr, flush=True)
        return camera

    with ThreadPoolExecutor(max_workers=min(3, len(args.camera))) as workers:
        cameras = list(workers.map(analyze_camera, args.camera))

    for camera in cameras[1:]:
        if camera.frame_count != cameras[0].frame_count:
            raise ValueError(f"{camera.id}: expected {cameras[0].frame_count} synchronized frames, "
                             f"decoded {camera.frame_count}")

    local_tracks = [track for camera in cameras for track in camera.tracks]
    if live.review_frames:
        live.repair_frames(min(live.latest_frames.values()))
    global_ids = {} if live.repaired else associate(local_tracks, args.match_threshold, spatial_links=live.spatial_links)
    reviewed = live.reviewed_tracks() if live.repaired else None
    data = build_session(cameras, global_ids, args.fps, reviewed)
    args.tracking.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".reid-", dir=args.tracking.parent) as tracking_temp:
        staged_tracking = Path(tracking_temp) / "tracking.json"
        staged_tracking.write_text(format_tracking(data), encoding="utf-8")
        if os.name == "nt":
            staged_tracking.rename(args.tracking)
        else:
            os.link(staged_tracking, args.tracking)

    live.send({"type": "reconciled", "redirects": {} if live.repaired else live.final_redirects(global_ids)})
    identity_count = len({identity for tracks in data["tracks"].values() for identity in tracks})
    print(f"Tracking ({identity_count} global IDs): {args.tracking}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    try:
        run(parse_args())
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(f"Re-ID failed: {error}")
