<script setup>
import { computed } from 'vue'
import { subjectColor } from '../subjectColor.js'
import { positionAtFrame, stabilizeGroundTrack, trackingGap } from '../trackingPosition.js'

const props = defineProps({
  session: { type: Object, required: true },
  frame: { type: Number, default: null },
  ids: { type: Set, required: true }
})

const { fps, cameras, tracks } = props.session
const { bounds, views } = props.session.groundPlane
const [minX, minY, mapWidth, mapHeight] = bounds
const shortSide = Math.min(mapWidth, mapHeight)
const mapScale = [mapWidth / shortSide, mapHeight / shortSide]
const aspect = mapWidth / mapHeight
const mapStyle = {
  width: `${Math.min(100, 100 * aspect / 1.25)}%`,
  height: `${Math.min(100, 125 / aspect)}%`
}
const trailLength = Math.round(fps)
const gap = trackingGap(fps)

function projectFeet(camera, box) {
  const [left, , right, bottom] = box
  if (bottom >= camera.height - 1 || left <= 0 || right >= camera.width - 1) return
  const view = views[camera.id]
  let x = (left + right) / 2 * view.image[0] / camera.width
  let y = bottom * view.image[1] / camera.height

  if (view.intrinsics) {
    const [fx, fy, cx, cy] = view.intrinsics
    const [k1, k2] = view.radial
    const a = (x - cx) / fx
    const b = (y - cy) / fy
    x = a
    y = b
    for (let i = 0; i < 8; i++) {
      const radiusSquared = x * x + y * y
      const scale = 1 + k1 * radiusSquared + k2 * radiusSquared ** 2
      x = a / scale
      y = b / scale
    }
  }

  const [a, b, c, d, e, f, g, h, i] = view.matrix
  const w = g * x + h * y + i
  if (Math.abs(w) < 1e-10) return
  const leftPct = ((a * x + b * y + c) / w - minX) * 100 / mapWidth
  const topPct = ((d * x + e * y + f) / w - minY) * 100 / mapHeight
  if (leftPct >= 0 && leftPct <= 100 && topPct >= 0 && topPct <= 100) return [leftPct, topPct]
}

function groundObservations(id, frame) {
  const points = []
  for (const camera of cameras) {
    const box = tracks[camera.id][id]?.[frame]
    const point = box && projectFeet(camera, box)
    if (point) points.push(point)
  }
  return points
}

const mapFrame = computed(() => props.frame === null ? null : Math.floor(props.frame))

const paths = computed(() => {
  const frame = mapFrame.value
  if (frame === null) return []

  const trailStart = Math.max(0, frame - trailLength)
  return [...props.ids].map((id) => {
    const observations = []
    // Include earlier samples so smoothing has context at the start of the visible trail.
    for (let index = Math.max(0, trailStart - trailLength); index <= frame + gap; index++) {
      const points = groundObservations(id, index)
      if (points.length) observations.push({ frame: index, points })
    }

    let samples = {}
    let trail = []
    let lastPoint
    for (const { frame: index, point, startsSegment } of stabilizeGroundTrack(observations, fps, mapScale)) {
      if (startsSegment) {
        if (index > frame) break
        samples = {}
        trail = []
        lastPoint = undefined
      }
      if (index < trailStart) continue
      samples[index] = point
      if (index > frame) continue

      trail.push(point.join(','))
      lastPoint = point
    }
    return { id, samples, line: trail.length > 1 ? trail.join(' ') : '', lastPoint }
  })
})

const people = computed(() => {
  if (props.frame === null) return []

  return paths.value.flatMap(({ id, samples, line, lastPoint }) => {
    const point = positionAtFrame(samples, props.frame, fps)
    if (!point) return []

    const [x, y] = point
    return [{ id, x, y, line, lastPoint, color: subjectColor(id) }]
  })
})
</script>

<template>
  <figure>
    <figcaption>2D Map</figcaption>
    <div class="ground-map">
      <div class="ground-map-surface" :style="mapStyle">
        <svg class="ground-trails" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <g v-for="{ id, x, y, line, lastPoint, color } in people" :key="id" :stroke="color">
            <polyline v-if="line" :points="line" vector-effect="non-scaling-stroke" />
            <line :x1="lastPoint[0]" :y1="lastPoint[1]" :x2="x" :y2="y" vector-effect="non-scaling-stroke" />
          </g>
        </svg>
        <span
          v-for="{ id, x, y, color } in people"
          :key="id"
          class="ground-marker"
          :style="{ left: x + '%', top: y + '%', '--subject-color': color }"
        >{{ id }}</span>
      </div>
    </div>
  </figure>
</template>

<style scoped>
.ground-map {
  display: grid;
  place-items: center;
  aspect-ratio: 5 / 4;
  padding: 1rem;
  border-radius: 0.25rem;
  background: #eff3f6;
}
.ground-map-surface {
  position: relative;
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 0.375rem;
}
.ground-trails {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  fill: none;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  opacity: 0.85;
  pointer-events: none;
}
.ground-marker {
  position: absolute;
  transform: translate(-0.25rem, -50%);
  display: flex;
  align-items: center;
  gap: 0.2rem;
  color: #0f172a;
  font-size: 0.65rem;
  font-weight: 700;
  text-shadow: 0 0 3px #fff, 0 0 2px #fff;
}
.ground-marker::before {
  content: '';
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 50%;
  background: var(--subject-color);
  box-shadow: 0 0 0 1px #0f172a66;
}
</style>
