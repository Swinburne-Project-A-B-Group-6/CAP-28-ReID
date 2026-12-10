<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import GroundMap from './GroundMap.vue'
import { subjectColor } from '../subjectColor.js'
import { positionAtFrame } from '../trackingPosition.js'

const props = defineProps({
  session: { type: Object, required: true },
  activeIds: { type: Set, required: true },
  selectedIds: { type: Set, required: true },
  playing: { type: Boolean, default: true },
  pendingBoxes: { type: Object, default: null }
})
const emit = defineEmits(['frame', 'ready', 'ended', 'video-error'])

const { cameras, fps: analysisFps, tracks } = props.session
const widestRatio = Math.max(...cameras.map(({ width, height }) => width / height), props.session.groundPlane ? 1.25 : 0)
const videos = []
const frameCallbacks = []
const mediaFrames = ref(cameras.map(() => null))

const visibleBoxes = computed(() => cameras.map((camera, index) => {
  const frame = mediaFrames.value[index]
  if (frame === null) return []

  const { width, height } = camera
  const cameraTracks = tracks[camera.id]
  const ids = props.selectedIds.size ? props.selectedIds : Object.keys(cameraTracks)
  const boxes = []
  function addBox(id, key, box) {
    if (!Array.isArray(box) || box.length !== 4) return

    const [left, top, right, bottom] = box
    boxes.push({
      id,
      key,
      style: {
        '--subject-color': subjectColor(id),
        left: `${left / width * 100}%`,
        top: `${top / height * 100}%`,
        width: `${(right - left) / width * 100}%`,
        height: `${(bottom - top) / height * 100}%`
      }
    })
  }
  for (const id of ids) addBox(id, id, positionAtFrame(cameraTracks[id], frame, analysisFps))
  if (!props.selectedIds.size) {
    const pending = props.pendingBoxes?.[camera.id]?.[Math.floor(frame)] ?? {}
    for (const [trackId, box] of Object.entries(pending)) addBox(null, `pending-${trackId}`, box)
  }
  return boxes
}))

onMounted(() => {
  watch(() => props.playing, (playing) => {
    if (!playing) {
      videos.forEach((video) => video?.pause())
      return
    }
    if (videos[0]?.ended) videos.forEach((video) => { video.currentTime = 0 })
    videos.forEach((video) => {
      video.playbackRate = 1
      video.play().catch(() => {})
    })
  }, { immediate: true })

  videos.forEach((video, index) => {
    if (typeof video.requestVideoFrameCallback !== 'function') return

    function updateFrame(_now, { mediaTime }) {
      setTrackingFrame(mediaTime, index)
      frameCallbacks[index] = video.requestVideoFrameCallback(updateFrame)
    }

    frameCallbacks[index] = video.requestVideoFrameCallback(updateFrame)
  })
})

onBeforeUnmount(() => {
  videos.forEach((video, index) => {
    if (!video) return
    if (frameCallbacks[index] != null) video.cancelVideoFrameCallback(frameCallbacks[index])
    video.pause()
    video.removeAttribute('src')
    video.load()
  })
})

function setTrackingFrame(time, index) {
  const lastFrame = (cameras[index].frameCount ?? Infinity) - 1
  const frame = Math.min(time * analysisFps + 1e-6, lastFrame)
  mediaFrames.value[index] = frame
  if (index === 0) emit('frame', Math.floor(frame))
}

function handleTimeUpdate(event, index) {
  const video = event.currentTarget
  if (typeof video.requestVideoFrameCallback !== 'function') setTrackingFrame(video.currentTime, index)
  if (index === 0 && !video.paused && !video.seeking && !video.ended) synchronizePlayback(video.currentTime)
}

function synchronizePlayback(time) {
  for (const video of videos.slice(1)) {
    if (!video?.readyState || video.paused || video.seeking || video.ended) continue

    const drift = time - video.currentTime
    if (Math.abs(drift) > 0.6) {
      video.playbackRate = 1
      video.currentTime = time
    } else {
      video.playbackRate = Math.abs(drift) < 0.04 ? 1 : 1 + Math.max(-0.05, Math.min(0.05, drift * 0.4))
    }
  }
}

function checkVideoMetadata() {
  if (cameras.every((_, index) => Number.isFinite(videos[index]?.duration))) emit('ready')
}

function seekBy(seconds, availableUntil) {
  const now = videos[0].currentTime
  const duration = Math.min(...videos.map((video) => video.duration))
  const time = seconds < 0 ? Math.max(0, now + seconds) : Math.min(now + seconds, duration, availableUntil)
  if (seconds > 0 && time <= now) return
  videos.forEach((video) => {
    video.playbackRate = 1
    video.currentTime = time
  })
}

defineExpose({ seekBy })
</script>

<template>
  <section
    aria-label="Camera feeds"
    class="cameras"
    :class="{ 'cameras-with-map': session.groundPlane }"
    :style="{ '--widest-ratio': widestRatio }"
  >
      <figure
        v-for="(camera, index) in cameras"
        :key="camera.id"
        :style="{ '--feed-ratio': camera.width / camera.height }"
      >
        <figcaption>{{ camera.id }}</figcaption>
        <div class="feed">
          <video
            :ref="(video) => { videos[index] = video }"
            :src="camera.src"
            @loadedmetadata="checkVideoMetadata"
            @loadeddata="handleTimeUpdate($event, index)"
            @timeupdate="handleTimeUpdate($event, index)"
            @seeked="setTrackingFrame($event.currentTarget.currentTime, index)"
            @ended="index === 0 && emit('ended')"
            @error="emit('video-error', camera.id)"
            muted
            playsinline
          ></video>
          <div
            v-for="box in visibleBoxes[index]"
            :key="box.key"
            class="box"
            :style="box.style"
            aria-hidden="true"
          >
            <span v-if="box.id !== null">{{ box.id }}</span>
          </div>
        </div>
      </figure>
      <GroundMap
        v-if="session.groundPlane"
        :session="session"
        :frame="mediaFrames[0]"
        :ids="selectedIds.size ? selectedIds : activeIds"
      />
  </section>
</template>
