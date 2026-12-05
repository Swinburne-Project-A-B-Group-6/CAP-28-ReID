<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import GroundMap from './GroundMap.vue'

const props = defineProps({
  session: { type: Object, required: true },
  selectedIds: { type: Set, required: true },
  playing: { type: Boolean, default: true },
  pendingBoxes: { type: Object, default: null }
})
const emit = defineEmits(['frame', 'video-error'])

const { cameras, fps: analysisFps, tracks } = props.session
const widestRatio = Math.max(...cameras.map(({ width, height }) => width / height), props.session.groundPlane ? 1.25 : 0)
const videos = []
const frameCallbacks = []
const frameIndexes = ref(cameras.map(() => null))

const visibleBoxes = computed(() => cameras.map((camera, index) => {
  const frame = frameIndexes.value[index]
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
        left: `${left / width * 100}%`,
        top: `${top / height * 100}%`,
        width: `${(right - left) / width * 100}%`,
        height: `${(bottom - top) / height * 100}%`
      }
    })
  }
  for (const id of ids) addBox(id, id, cameraTracks[id]?.[frame])
  if (!props.selectedIds.size) {
    props.pendingBoxes?.[camera.id]?.[frame]?.forEach((box, index) => addBox(null, `pending-${index}`, box))
  }
  return boxes
}))

onMounted(() => {
  watch(() => props.playing, (playing) => {
    if (playing) videos.forEach((video) => video?.play().catch(() => {}))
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
  const frame = Math.floor(time * analysisFps + 1e-6)
  frameIndexes.value[index] = frame
  if (index === 0) emit('frame', frame)
}

function handleTimeUpdate(event, index) {
  const video = event.currentTarget
  if (typeof video.requestVideoFrameCallback !== 'function') setTrackingFrame(video.currentTime, index)
  if (index === 0 && !video.ended) synchronizePlayback(video.currentTime)
}

function synchronizePlayback(time) {
  for (const video of videos.slice(1)) {
    if (video?.readyState && Math.abs(video.currentTime - time) > 0.15) {
      video.currentTime = time
    }
  }
}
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
            @loadeddata="handleTimeUpdate($event, index)"
            @timeupdate="handleTimeUpdate($event, index)"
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
            <span v-if="box.id !== null">ID {{ box.id }}</span>
          </div>
        </div>
      </figure>
      <GroundMap
        v-if="session.groundPlane"
        :session="session"
        :frame="frameIndexes[0]"
        :selected-ids="selectedIds"
      />
  </section>
</template>
