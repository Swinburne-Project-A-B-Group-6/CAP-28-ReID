export function trackingGap(fps) {
  return Math.max(1, Math.round(fps * 0.3))
}

export function positionAtFrame(samples, frame, fps) {
  if (!samples) return

  const gap = trackingGap(fps)
  let before = Math.floor(frame)
  while (before >= 0 && frame - before <= gap && !samples[before]) before--
  if (before < 0 || frame - before > gap) return

  const start = samples[before]
  if (before === frame) return start

  for (let after = Math.floor(frame) + 1; after <= before + gap; after++) {
    const end = samples[after]
    if (!end) continue

    const progress = (frame - before) / (after - before)
    return start.map((value, index) => value + (end[index] - value) * progress)
  }

  if (frame - before <= 1) return start
}

function groundDistance([x1, y1], [x2, y2], [scaleX, scaleY]) {
  return Math.hypot((x1 - x2) * scaleX, (y1 - y2) * scaleY)
}

function fuseGroundPoints(points, previous, scale) {
  if (points.length < 2) return points[0]

  const agreementDistance = 8 // Percent of the shorter side of the map.
  const pairs = points.flatMap((first, index) => points.slice(index + 1).map((second) => ({
    points: [first, second],
    distance: groundDistance(first, second, scale)
  })))
  pairs.sort((a, b) => a.distance - b.distance)

  const closest = pairs[0]
  if (closest.distance > agreementDistance) {
    if (!previous) return points[0]
    return points.reduce((nearest, point) =>
      groundDistance(point, previous, scale) < groundDistance(nearest, previous, scale) ? point : nearest
    )
  }

  const group = pairs.at(-1).distance <= agreementDistance ? points : closest.points
  const [totalX, totalY] = group.reduce(([x, y], point) => [x + point[0], y + point[1]], [0, 0])
  return [totalX / group.length, totalY / group.length]
}

export function stabilizeGroundTrack(observations, fps, scale) {
  const gap = trackingGap(fps)
  const jumpDistance = 6 // Percent of the shorter side of the map.
  const positions = []
  let last
  let previousFrame = -Infinity
  let candidate

  for (const { frame, points } of observations) {
    const continues = frame - previousFrame <= gap
    const raw = fuseGroundPoints(points, continues ? last.position : undefined, scale)
    previousFrame = frame
    const jumped = continues && groundDistance(raw, last.raw, scale) > jumpDistance

    if (jumped) {
      const agrees = candidate && frame - candidate.frame <= gap &&
        groundDistance(raw, candidate.point, scale) <= jumpDistance
      candidate = { frame, point: raw, count: agrees ? candidate.count + 1 : 1 }
      if (candidate.count < 3) {
        // Briefly hold the last reliable point while the new position is checked.
        if (frame - last.frame <= 2) positions.push({ frame, point: last.position, startsSegment: false })
        continue
      }
    }

    const startsSegment = !continues || jumped || frame - last.frame > gap
    let point = raw
    if (!startsSegment) {
      const weight = 1 - Math.exp(-(frame - last.frame) / (fps * 0.12))
      point = raw.map((value, index) => last.position[index] + (value - last.position[index]) * weight)
    }
    last = { frame, raw, position: point }
    candidate = undefined
    positions.push({ frame, point, startsSegment })
  }

  return positions
}
