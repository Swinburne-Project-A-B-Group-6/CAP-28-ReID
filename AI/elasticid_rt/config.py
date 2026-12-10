"""ElasticID-KD Run 7 settings."""
from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
MODELS_DIR = PACKAGE_DIR.parent / 'models'

DET_MODEL = MODELS_DIR / 'det_mix_yolo26m_640.onnx'      # YOLO26m person detector, fixed input 1x3x640x640
REID_MODEL = MODELS_DIR / 'reid_student_int8.onnx'       # MobileNetV4 Re-ID student (student_site), INT8, Bx3x256x128 -> Bx512

DEFAULT_DIM = 128            # embedding budget: first 128 of the 512 dims (nested; 32 / 64 / 128 / 256 / 512 all valid)
DEFAULT_PRECISION = 'int8'   # how embeddings are stored: fp32 | int8 | int4 | binary (binary needs dim >= 128)
NESTED_DIMS = (32, 64, 128, 256, 512)
PRECISIONS = ('fp32', 'int8', 'int4', 'binary')


@dataclass
class TrackerConfig:
    # detections
    track_high_thresh: float = 0.5    # stage-1 boxes (IoU + appearance); the only boxes that get a Re-ID embedding
    track_low_thresh: float = 0.1     # stage-2 boxes (IoU only, keep existing tracks alive); detector confidence floor
    new_track_thresh: float = 0.6     # a new track starts only from a box at least this confident
    nms_iou: float = 0.7              # class-agnostic NMS on the detector output
    max_det: int = 1000
    # association
    match_thresh: float = 0.8         # max fused cost of a stage-1 match
    proximity_thresh: float = 0.75    # consider appearance when IoU with the predicted or last seen box is at least 0.25
    appearance_thresh: float = 0.25   # appearance distance (1 - cos) / 2 above this is ignored (cos < 0.5)
    app_weight: float = 0.0           # 0 = BoT-SORT min(IoU, gated appearance); > 0 = weighted fusion
    feat_ema: float = 0.9             # smoothing of each track's appearance feature
    track_buffer: int = 60            # frames a lost track can still be matched by motion + appearance
    # re-link (a returning person gets their old ID back)
    relink: bool = True
    relink_hits: int = 5              # a new track is compared with lost people once it has this many matches
    relink_thresh: float = 0.2        # max appearance distance (cos >= 0.6) of a re-link
    relink_margin: float = 0.05       # the best candidate must beat every other one by this much
    relink_max_gap_s: float = 10.0    # a lost person is remembered this long (seconds)
    relink_base: float = 1.0          # place gate: allowed distance = (base + speed * seconds unseen) * box height
    relink_speed: float = 1.5
    relink_min_hits: int = 10         # only tracks seen at least this often are remembered
    relink_max_iou: float = 0.3       # crops overlapping another box more than this are not used as references
    relink_k: int = 10                # clean crops remembered per track
    # camera motion compensation (moving / shaking cameras)
    use_gmc: bool = True
    gmc_downscale: int = 4
    # display
    min_hits_display: int = 3         # show a track after this many matches


def providers_for(device='auto'):
    """ONNX Runtime execution providers: 'cpu', 'cuda', 'tensorrt' or 'auto' (CUDA if installed, else CPU)."""
    import onnxruntime as ort
    available = ort.get_available_providers()
    wanted = {'cpu': [], 'cuda': ['CUDAExecutionProvider'], 'auto': ['CUDAExecutionProvider'],
              'tensorrt': ['TensorrtExecutionProvider', 'CUDAExecutionProvider']}
    if device not in wanted:
        raise ValueError(f"device must be one of {sorted(wanted)}, got {device!r}")
    missing = [p for p in wanted[device] if p not in available]
    if device in ('cuda', 'tensorrt') and missing:
        raise RuntimeError(f'{missing} not available in this onnxruntime build ({available}); '
                           'install onnxruntime-gpu (see README) or use device="cpu"')
    return [p for p in wanted[device] if p in available] + ['CPUExecutionProvider']
