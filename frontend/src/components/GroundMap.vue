<script setup>
import { computed } from 'vue'

const props = defineProps({
  session: { type: Object, required: true },
  frame: { type: Number, default: null },
  selectedIds: { type: Set, required: true }
})

const { bounds, views } = props.session.groundPlane
const [minX, minY, mapWidth, mapHeight] = bounds
const aspect = mapWidth / mapHeight
const mapStyle = {
  width: `${Math.min(100, 100 * aspect / 1.25)}%`,
  height: `${Math.min(100, 125 / aspect)}%`
}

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

function median(values) {
  values.sort((a, b) => a - b)
  const mid = Math.floor(values.length / 2)
  return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2
}

const people = computed(() => {
  if (props.frame === null) return []
  const observations = new Map()
  for (const camera of props.session.cameras) {
    const tracks = props.session.tracks[camera.id]
    const ids = props.selectedIds.size ? props.selectedIds : Object.keys(tracks)
    for (const id of ids) {
      const box = tracks[id]?.[props.frame]
      const point = box && projectFeet(camera, box)
      if (!point) continue
      if (!observations.has(id)) observations.set(id, [])
      observations.get(id).push(point)
    }
  }
  return [...observations].map(([id, points]) => ({
    id,
    x: median(points.map(([x]) => x)),
    y: median(points.map(([, y]) => y))
  }))
})
</script>

<template>
  <figure>
    <figcaption>2D Map</figcaption>
    <div class="ground-map">
      <div class="ground-map-grid" :style="mapStyle">
        <span
          v-for="{ id, x, y } in people"
          :key="id"
          class="ground-marker"
          :style="{ left: x + '%', top: y + '%' }"
        >ID {{ id }}</span>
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
.ground-map-grid {
  position: relative;
  background-color: #f8fafc;
  background-image:
    linear-gradient(to right, #e2e8f0 1px, transparent 1px),
    linear-gradient(to bottom, #e2e8f0 1px, transparent 1px);
  background-size: 1.5rem 1.5rem;
  border: 1px solid #cbd5e1;
}
.ground-marker {
  position: absolute;
  transform: translate(-50%, -50%);
  padding: 0.15rem 0.35rem;
  border: 1px solid #15803d;
  border-radius: 1rem;
  background: #bbf7d0;
  color: #14532d;
  white-space: nowrap;
  font-size: 0.75rem;
  font-weight: 600;
}
</style>
