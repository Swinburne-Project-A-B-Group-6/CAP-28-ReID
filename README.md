# CAP-28
## Real-Time Person Re-Identification and Tracking on Edge Devices

**Project Category:** Research, Industry  
**Location:** Hanoi

## Run Re-ID on synchronized recordings

The `AI/` pipeline takes synchronized clips from one session. It runs
the team's ElasticID pipeline, including its YOLO26m
detector, tracker, and INT8 encoder. The project uses the encoder's output
to match IDs across cameras. It writes tracking JSON with camera metadata
and bounding boxes at the analysis frame rate.

The ElasticID runtime is in `AI/elasticid_rt/`. Git tracks the two ONNX
models in `AI/models/` (`reid_student_int8.onnx` and
`det_mix_yolo26m_1024.onnx`).

On each machine, create the CPU environment from its installed Python
3.12, 3.13, or 3.14. Run these commands in PowerShell from the repository
root after cloning or pulling the project. Git ignores `AI/.venv`.

```powershell
python --version
python -m venv AI/.venv
$reidPython = 'AI/.venv/Scripts/python.exe'
& $reidPython -m pip install -r AI/requirements.txt
```

Run the pipeline once with all three recordings. The videos should start at
the same time and have the same duration. The pipeline reads 12 frames per
second by default.

```powershell
& $reidPython AI/run_reid.py `
  --camera 'CAM-01=D:/videos/cam1.mp4' `
  --camera 'CAM-02=D:/videos/cam2.mp4' `
  --camera 'CAM-03=D:/videos/cam3.mp4' `
  --tracking AI/output/my-session.json
```

The command saves the tracking data to `AI/output/my-session.json`.

Install the frontend dependencies with `npm.cmd --prefix frontend ci`, then
start the local dashboard with `npm.cmd --prefix frontend run dev`. Click
**Open video folder** and choose the
folder with synchronized camera videos. Use recordings your browser can play,
such as H.264 MP4 or WebM. The dashboard runs the AI pipeline,
plays the original recordings, and replaces `frontend/public/tracking.json` after a
successful run. It assigns camera IDs in filename order. On a failed run it
keeps the last successful tracking file. The local server is required for
processing, including when testing a build with `npm.cmd --prefix frontend run preview`.

### CPU demo on a laptop

To analyze six frames per second, start the dashboard from the repository root.

```powershell
$env:REID_FPS = '6'
npm.cmd --prefix frontend run dev
```

Use short, synchronized recordings for the demo. At 6 FPS, 6 seconds of
footage per camera takes 36 frames to process. The dashboard plays videos
at their original frame rate and draws boxes from the analysis samples.
Use `Remove-Item Env:REID_FPS` before restarting to restore 12 FPS for analysis.
For the Python command, the equivalent flag is `--fps 6`.

The cross-camera similarity threshold is 0.65. Use `--match-threshold` to
compare alternatives from the CLI. Similar clothing and long occlusions can
cause incorrect matches or split a person into multiple IDs.

---

## 1. Project Overview

Person re-identification (Re-ID) and multi-object tracking are key
technologies for intelligent surveillance, smart buildings, retail
analytics, and security systems.

The goal is not only to track individuals within a camera view, but also
to recognize the same person across different cameras despite changes
in viewpoint, illumination, pose, and occlusion.

Deploying such systems in real time on resource-constrained edge
devices remains challenging.

CAP-28 aims to develop a real-time person tracking and re-identification
system that runs primarily on edge devices, such as the
Qualcomm–Arduino platform or other embedded hardware.

---

## 2. Project Goals

### Industry Goal

Develop a complete working system for real-time person tracking and
cross-camera person re-identification.

### Research Goal

Investigate approaches to make the Re-ID and tracking pipeline lighter
or faster on Qualcomm edge hardware.

---

## 3. Proposed System

The system is expected to:

- Detect people in video streams.
- Maintain individual identities within each camera using multi-object tracking.
- Extract compact visual embeddings.
- Associate identities across different cameras.
- Operate primarily on edge devices.
- Support communication between multiple devices.
- Provide visualization and system monitoring.

---

## 4. AI Component

The AI component may investigate:

- Lightweight person detectors.
- Multi-object tracking approaches such as ByteTrack or DeepSORT-style methods.
- Metric-learning-based person Re-ID models.
- Efficient embedding architectures.

Potential research directions include:

- Knowledge distillation.
- Quantization.
- Pruning.
- Embedding compression.
- Joint optimization of tracking and Re-ID.

---

## 5. IoT Component

The IoT component will integrate:

- Cameras.
- Edge hardware.
- Communication between multiple devices.

The final communication architecture and hardware selection
will be determined by the project team.

---

## 6. Software Engineering Component

The Software Engineering component will develop:

- Real-time processing pipeline.
- Identity database.
- Communication services.
- Visualization dashboard.
- System monitoring.

Specific technologies and system architecture will be determined
during project development.

---

## 7. Target Evaluation

The system should be evaluated in terms of both recognition/tracking
performance and edge-computing efficiency.

### Recognition and Tracking Metrics

- Rank-1 accuracy.
- mAP.
- IDF1.
- HOTA.

### Edge Performance Metrics

- FPS.
- Latency.
- Memory usage.
- Model size.
- Power consumption.

---

## 8. Expected Outcome

The final outcome should be a working prototype demonstrating:

- Real-time person tracking.
- Cross-camera person re-identification.
- Deployment primarily on edge devices.
- Analysis of the trade-off between recognition accuracy
  and edge-computing efficiency.

---

## 9. Project Development

This repository is used for collaborative development,
research, implementation, documentation, and progress tracking.

Detailed system architecture, technology selection, hardware,
team responsibilities, implementation plans, experiments,
and other project decisions will be added as the team discusses
and finalizes them.

---

## 10. Project Status

**Status:** Initial Setup

- GitHub repository created.
- Project requirements documented.
- Detailed technical design: To be discussed.
- Hardware selection: To be discussed.
- AI model selection: To be discussed.
- System architecture: To be discussed.
- Team task allocation: To be discussed.

---

## 11. Team

Team members, roles, and responsibilities will be updated
after team discussion.

---

## 12. Documentation

Project documentation will be added progressively as the project develops.
