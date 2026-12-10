# CAP-28 Multi-Camera Re-ID

CAP-28 is a prototype for tracking people across multiple cameras and giving the same person a shared ID. The dashboard uses synchronized recordings to simulate camera feeds and displays results as the videos play.

## System requirements

- **Software** — 64-bit Windows, Python 3.12–3.14, Node.js 22.12 or newer, and a browser that supports H.264 MP4.
- **CPU-only setup** — The quick start runs both models on the CPU when CUDA is unavailable. Start with two short clips on a laptop. If detection falls behind, run `$env:REID_FPS = '6'` in PowerShell before starting the dashboard to reduce how many frames the AI analyzes.
- **Tested GPU setup** — Intel Core i5-13400F and NVIDIA GeForce GTX 1060 (6 GB). The demo used three recordings, a 640 × 640 detector input, and a target of 9 analyzed frames per second per camera.

Minimum CPU and RAM requirements for real-time tracking have yet to be measured. Performance depends on the hardware and the number of camera feeds.

## Quick start on Windows

### 1. Install and start the dashboard

Once Python and Node.js are installed, clone this repository or download and extract its ZIP, then open PowerShell in the repository folder.

```powershell
python -m venv AI/.venv
& ./AI/.venv/Scripts/python.exe -m pip install -r AI/requirements.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run dev -- --open
```

Leave the terminal running while you use the dashboard. If the browser does not open automatically, open the local address printed in the terminal (normally `http://localhost:5173`).

### 2. Download a video set

1. Open [CAP-28 demo videos](https://shorturl.at/wJd8q) and download **one** numbered folder (`1`, `2`, `3`, or `4`).
2. If the download is a ZIP, extract it. Keep the clips from the same set together.
3. On the dashboard, click **Open video folder** and select that extracted numbered folder. Playback starts automatically when tracking is ready.

You can also use your own folder with two or three synchronized videos of the same duration. Use a browser-friendly format such as H.264 MP4. The dashboard assigns camera numbers in filename order.

### 3. Use the dashboard

- Use **−5s**, **Pause/Play**, and **+5s** to review the same moment across all cameras. While tracking runs, forward seeking keeps the playback buffer (about 1.9 seconds at 9 FPS). Once tracking finishes, you can seek to the end.
- Select one or more IDs under **Active Subjects** to see their tracking boxes across the camera feeds. Use **Clear selection** to show everyone.
- Check **Detection & Re-ID Events** to see when a person was first detected, matched in another camera, or went out of view.
- The **2D Map** appears for supported demo sets with camera calibration. The recordings and calibration originate from [EPFL CVLab](https://www.epfl.ch/labs/cvlab/data/data-pom-index-php/).
- Use **Open video folder** again to start a new session.

## Technologies

| Part | Technology |
| --- | --- |
| Web interface | Vue 3, Vite and CSS. The browser plays the videos and draws tracking boxes and IDs over them. |
| Local server | Node.js calls Python and streams results to the dashboard as newline-delimited JSON (NDJSON). |
| Video processing | Python and FFmpeg sample frames from each video. The pipeline targets 9 analysis frames per second per camera and processes up to three cameras in parallel. |
| Detection and Re-ID | YOLO26m (640 × 640) detects people. The ElasticID INT8 model extracts appearance features to match the same person across cameras. |
| Model execution | ONNX Runtime runs the detector on CUDA when available and the Re-ID model on the CPU. The detector can also run on the CPU. |

The dashboard uses `AI/models/det_mix_yolo26m_640.onnx` and `AI/models/reid_student_int8.onnx`.

## Optional NVIDIA acceleration

CUDA lets the YOLO26m detector use an NVIDIA GPU. The Re-ID model runs on the CPU. If you have a compatible NVIDIA GPU and driver, run this command from the repository folder after the quick start, then restart the dashboard.

```powershell
& ./AI/.venv/Scripts/python.exe -m pip install --target AI/.runtime/gpu1060 'onnxruntime-gpu[cuda]==1.26.0' 'nvidia-cudnn-cu12==9.10.2.21'
```
