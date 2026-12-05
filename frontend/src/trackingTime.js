const dateFormat = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium' })
const timeFormat = new Intl.DateTimeFormat('en-US', {
  hour: 'numeric',
  minute: '2-digit',
  second: '2-digit',
  hour12: true
})

export function formatSessionDate(timestamp) {
  return dateFormat.format(timestamp)
}

export function formatFrameTime(frame, { startedAt, fps }) {
  const timestamp = startedAt + frame * 1000 / fps
  const time = timeFormat.format(timestamp)
  const date = formatSessionDate(timestamp)
  return date === formatSessionDate(startedAt) ? time : `${date}, ${time}`
}
