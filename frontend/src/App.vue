<script setup>
import { computed, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue'
import CameraFeeds from './components/CameraFeeds.vue'
import TrackingEvents from './components/TrackingEvents.vue'
import { formatSessionDate } from './trackingTime.js'

const videoExtension = /\.(avi|mp4|mov|mkv|webm|m4v|mpg|mpeg|wmv|mts|m2ts)$/i

const session = shallowRef(null)
const sessionVersion = ref(0)
const frame = ref(0)
const selectedIds = ref(new Set())
const subjectSlots = shallowRef([])
const loading = ref(false)
const error = ref('')
const playbackReady = ref(false)
const videosReady = ref(false)
const paused = ref(false)
const cameraFeeds = ref(null)
const pendingBoxes = shallowRef(null)
let activeRequest

onBeforeUnmount(() => activeRequest?.abort())

const trackingGraceFrames = computed(() => Math.round((session.value?.fps ?? 0) / 2))

const activeSubjects = computed((previous) => {
  const subjects = new Set()
  if (!session.value) return subjects

  const { cameras, tracks } = session.value
  const lastFrame = frame.value
  const firstFrame = Math.max(0, lastFrame - trackingGraceFrames.value)
  for (const { id } of cameras) {
    for (const [globalId, boxes] of Object.entries(tracks[id])) {
      if (subjects.has(globalId)) continue
      for (let index = lastFrame; index >= firstFrame; index--) {
        if (!boxes[index]) continue
        subjects.add(globalId)
        break
      }
    }
  }

  if (previous?.size === subjects.size &&
      [...subjects].every((id) => previous.has(id))) return previous
  return subjects
})

watch([session, activeSubjects], ([, subjects]) => {
  for (const id of selectedIds.value) {
    if (!subjects.has(id)) selectedIds.value.delete(id)
  }

  const remaining = new Set([...subjects].sort((a, b) => Number(a) - Number(b)))
  const previous = subjectSlots.value
  const slots = previous.map((id) => remaining.delete(id) ? id : null)
  for (const id of remaining) {
    const vacant = slots.indexOf(null)
    if (vacant === -1) slots.push(id)
    else slots[vacant] = id
  }
  while (slots.at(-1) === null) slots.pop()
  while (slots[0] === null && slots[1] === null) slots.shift()
  if (slots.length !== previous.length || slots.some((id, index) => id !== previous[index])) {
    subjectSlots.value = slots
  }
})

function toggleSubject(id) {
  if (!selectedIds.value.delete(id)) selectedIds.value.add(id)
}

function showVideoError(cameraId) {
  if (session.value) {
    error.value = `Cannot play ${cameraId} in this browser. Use H.264 MP4 or WebM.`
  }
}

function showSession(result) {
  subjectSlots.value = []
  session.value = result
  sessionVersion.value++
  frame.value = 0
  playbackReady.value = false
  videosReady.value = false
  paused.value = false
  selectedIds.value.clear()
}

function seekPlayback(seconds) {
  if (!session.value) return
  const { availableUntil, bufferFrames, fps } = session.value
  const seekLimit = loading.value ? Math.max(0, availableUntil - bufferFrames / fps) : Infinity
  cameraFeeds.value?.seekBy(seconds, seekLimit)
}

function remapSelection(redirects) {
  if (selectedIds.value.size) {
    selectedIds.value = new Set([...selectedIds.value].flatMap((id) => (redirects[id] ?? [id]).map(String)))
  }
}

async function readLiveSession(response, signal) {
  let buffer = ''
  const latestFrames = {}
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    signal.throwIfAborted()
    const lines = (buffer + chunk).split('\n')
    buffer = lines.pop()
    for (const line of lines) {
      if (!line) continue
      const message = JSON.parse(line)
      if (message.type === 'start') {
        const makeCameraMap = () => Object.fromEntries(message.cameras.map(({ id }) => [id, {}]))
        pendingBoxes.value = reactive(makeCameraMap())
        showSession(reactive({
          startedAt: Date.now(),
          availableUntil: 0,
          fps: message.fps,
          bufferFrames: message.bufferFrames ?? Math.ceil(message.fps * 0.6),
          cameras: message.cameras,
          tracks: makeCameraMap(),
          groundPlane: message.groundPlane
        }))
      } else if (message.type === 'frame') {
        const { cameraId, frame, boxes } = message
        const tracks = session.value.tracks[cameraId]
        const unnamed = pendingBoxes.value[cameraId]
        if (message.replace) {
          for (const samples of Object.values(tracks)) delete samples[frame]
          delete unnamed[frame]
        }
        const unassigned = {}
        for (const [index, { id, trackId, box }] of boxes.entries()) {
          if (id === null) unassigned[trackId ?? -index - 1] = box
          else (tracks[id] ??= {})[frame] = box
        }
        if (Object.keys(unassigned).length) unnamed[frame] = unassigned
        const { cameras, fps, bufferFrames } = session.value
        latestFrames[cameraId] = Math.max(latestFrames[cameraId] ?? -1, frame)
        const availableFrame = Math.min(...cameras.map(({ id }) => latestFrames[id] ?? -1))
        session.value.availableUntil = Math.max(0, availableFrame / fps)
        if (availableFrame >= bufferFrames) playbackReady.value = true
      } else if (message.type === 'assign') {
        const { cameraId, trackId, id, fromFrame, frame } = message
        const unnamed = pendingBoxes.value[cameraId]
        const tracks = session.value.tracks[cameraId]
        const assigned = tracks[id] ??= {}
        for (let index = fromFrame; index < frame; index++) {
          const pending = unnamed[index]
          if (!pending?.[trackId]) continue

          assigned[index] = pending[trackId]
          delete pending[trackId]
          if (!Object.keys(pending).length) delete unnamed[index]
        }
      } else if (message.type === 'merge') {
        for (const tracks of Object.values(session.value.tracks)) {
          for (const [previous, [current]] of Object.entries(message.redirects)) {
            if (!tracks[previous]) continue
            Object.assign(tracks[current] ??= {}, tracks[previous])
            delete tracks[previous]
          }
        }
        remapSelection(message.redirects)
      } else if (message.type === 'complete') {
        for (const [index, camera] of message.session.cameras.entries()) {
          session.value.cameras[index].frameCount = camera.frameCount
          session.value.tracks[camera.id] = message.session.tracks[camera.id]
        }
        remapSelection(message.redirects)
        return
      } else if (message.type === 'error') {
        throw new Error(message.error)
      }
    }
  }
  throw new Error('Live tracking ended before all cameras finished.')
}

async function openSession(event) {
  const files = [...event.target.files]
  event.target.value = ''
  if (!files.length) return

  activeRequest?.abort()
  activeRequest = undefined
  showSession(null)
  pendingBoxes.value = null
  loading.value = false
  error.value = ''
  const videos = files.filter(({ name }) => videoExtension.test(name))
    .sort((a, b) => a.webkitRelativePath.localeCompare(b.webkitRelativePath, undefined, { numeric: true }))
  if (videos.length < 2) {
    error.value = 'Choose a folder with at least two synchronized videos.'
    return
  }
  if (videos.length > 3) {
    error.value = 'Real-time tracking supports up to three cameras.'
    return
  }

  const request = new AbortController()
  activeRequest = request
  loading.value = true
  try {
    const metadata = videos.map(({ name, size }) => ({ size, extension: name.split('.').at(-1).toLowerCase() }))
    const response = await fetch('/api/reid', {
      method: 'POST',
      signal: request.signal,
      headers: {
        Accept: 'application/x-ndjson',
        'Content-Type': 'application/octet-stream',
        'X-ReID-Videos': JSON.stringify(metadata)
      },
      body: new Blob(videos)
    })
    request.signal.throwIfAborted()
    const type = response.headers.get('content-type')
    if (response.ok && type?.includes('application/x-ndjson')) {
      await readLiveSession(response, request.signal)
    } else if (!response.ok && type?.includes('application/json')) {
      throw new Error((await response.json()).error)
    } else {
      throw new Error('Run the local dashboard server to process videos.')
    }
  } catch (cause) {
    if (request === activeRequest) {
      showSession(null)
      error.value = cause.message
    }
  } finally {
    if (request === activeRequest) {
      activeRequest = undefined
      playbackReady.value = Boolean(session.value)
      pendingBoxes.value = null
      loading.value = false
    }
  }
}
</script>

<template>
  <main>
    <header>
      <div>
        <h1>CAP-28 Multi-Camera Re-ID</h1>
        <p v-if="session" class="session-date">{{ formatSessionDate(session.startedAt) }}</p>
      </div>
      <div class="header-actions">
        <div v-if="session" class="playback-controls">
          <button type="button" :disabled="!videosReady || !playbackReady" @click="seekPlayback(-5)">−5s</button>
          <button type="button" :disabled="!videosReady || !playbackReady" @click="paused = !paused">
            {{ paused ? 'Play' : 'Pause' }}
          </button>
          <button type="button" :disabled="!videosReady || !playbackReady" @click="seekPlayback(5)">+5s</button>
        </div>
        <label class="file-picker">
          Open video folder
          <input type="file" webkitdirectory @change="openSession" />
        </label>
      </div>
    </header>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="loading && !playbackReady" role="status">Starting real-time tracking…</p>
    <p v-else-if="!session && !error">Choose a folder containing synchronized camera videos.</p>

    <template v-if="session">
      <CameraFeeds
        ref="cameraFeeds"
        :key="sessionVersion"
        :session="session"
        :active-ids="activeSubjects"
        :selected-ids="selectedIds"
        :playing="playbackReady && !paused"
        :pending-boxes="pendingBoxes"
        @frame="frame = $event"
        @ready="videosReady = true"
        @ended="paused = true"
        @video-error="showVideoError"
      />
      <section aria-labelledby="active-subjects">
        <header>
          <h2 id="active-subjects">Active Subjects</h2>
          <button type="button" :disabled="!selectedIds.size" @click="selectedIds.clear()">Clear selection</button>
        </header>
        <div class="subjects">
          <p v-if="!activeSubjects.size" class="subjects-empty">No active subjects</p>
          <div v-for="(id, index) in subjectSlots" :key="index" class="subject-slot">
            <button
              v-if="id !== null"
              :key="id"
              type="button"
              :aria-pressed="selectedIds.has(id)"
              @click="toggleSubject(id)"
            >
              <strong>{{ id }}</strong>
            </button>
          </div>
        </div>
      </section>
      <TrackingEvents :session="session" :frame="frame" :grace-frames="trackingGraceFrames" />
    </template>
  </main>
</template>
