import calibration from './ground-calibration.json' with { type: 'json' }

export function groundPlaneFor(inputs, cameras) {
  const views = inputs.map(({ hash }) => calibration.files[hash])
  const first = views[0]
  if (!first || views.some((view) => view?.scene !== first.scene)) return
  if (new Set(views.map(({ camera }) => camera)).size !== cameras.length) return

  const scene = calibration.scenes[first.scene]
  return {
    bounds: scene.bounds,
    views: Object.fromEntries(cameras.map(({ id }, index) => [id, scene.cameras[views[index].camera]]))
  }
}
