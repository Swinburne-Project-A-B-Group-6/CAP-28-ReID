const colors = [
  '#34d399', // green
  '#fb923c', // orange
  '#60a5fa', // blue
  '#c084fc', // purple
  '#facc15', // yellow
  '#f472b6', // pink
  '#2dd4bf', // teal
  '#f87171'  // red
]

export function subjectColor(id) {
  if (id === null) return '#cbd5e1'

  const index = Number(id) - 1
  return colors[index] ?? `hsl(${(index * 137.508) % 360} 85% 68%)`
}
