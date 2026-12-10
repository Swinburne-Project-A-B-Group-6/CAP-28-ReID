import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { createReadStream, existsSync } from 'node:fs'
import { mkdtemp, open, readFile, rm, stat } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { basename, extname, join } from 'node:path'
import { createInterface } from 'node:readline'
import { pipeline } from 'node:stream/promises'
import { fileURLToPath } from 'node:url'
import { groundPlaneFor } from './groundPlane.js'

const project = fileURLToPath(new URL('../', import.meta.url))
const ai = join(project, 'AI')
const api = '/api/reid'
const streamType = 'application/x-ndjson'
const videoTypes = {
  mp4: 'video/mp4',
  m4v: 'video/mp4',
  webm: 'video/webm',
  mov: 'video/quicktime',
  mkv: 'video/x-matroska',
  avi: 'video/x-msvideo',
  wmv: 'video/x-ms-wmv',
  mpg: 'video/mpeg',
  mpeg: 'video/mpeg',
  mts: 'video/mp2t',
  m2ts: 'video/mp2t'
}

function reply(response, status, data) {
  if (response.destroyed) return
  response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' })
  response.end(JSON.stringify(data))
}

function uploadMetadata(request) {
  if (request.headers['content-type'] !== 'application/octet-stream') return null
  try {
    const videos = JSON.parse(request.headers['x-reid-videos'])
    if (!Array.isArray(videos) || videos.length < 2 || !videos.every((video) =>
      Number.isSafeInteger(video?.size) && video.size > 0 &&
      typeof video.extension === 'string' && /^[a-z0-9]{1,5}$/.test(video.extension)
    )) return null
    if (videos.reduce((total, video) => total + video.size, 0) !== Number(request.headers['content-length'])) {
      return null
    }
    return videos
  } catch {
    return null
  }
}

async function receiveVideos(request, folder, videos) {
  const paths = videos.map(({ extension }, index) => join(folder, `input-${index}.${extension}`))
  let index = 0
  let remaining = videos[0].size
  let file
  let hash = createHash('sha256')
  const inputs = []
  try {
    for await (const chunk of request) {
      let offset = 0
      while (offset < chunk.length) {
        if (index === videos.length) throw new Error('The video upload exceeded its declared size.')
        file ??= await open(paths[index], 'wx')
        const length = Math.min(chunk.length - offset, remaining)
        const bytes = chunk.subarray(offset, offset + length)
        await file.writeFile(bytes)
        hash.update(bytes)
        offset += length
        remaining -= length
        if (remaining === 0) {
          await file.close()
          file = undefined
          inputs.push({ path: paths[index], hash: hash.digest('hex') })
          hash = createHash('sha256')
          remaining = videos[++index]?.size
        }
      }
    }
    if (index !== videos.length) throw new Error('The video upload ended early.')
    return inputs
  } finally {
    await file?.close()
  }
}

function streamTracking(python, args, response, cameras, signal, groundPlane) {
  return new Promise((resolve, reject) => {
    const child = spawn(python, [...args, '--cancel-on-stdin-close'], {
      cwd: project, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe']
    })
    const stop = () => child.stdin.end()
    child.stdin.on('error', () => {})
    signal.addEventListener('abort', stop, { once: true })
    let stderr = ''
    let protocolError
    let redirects = {}
    child.stderr.setEncoding('utf8').on('data', (chunk) => { stderr = (stderr + chunk).slice(-8192) })
    createInterface({ input: child.stdout, crlfDelay: Infinity }).on('line', (line) => {
      if (!line.startsWith('{') || response.destroyed || signal.aborted) return
      try {
        const message = JSON.parse(line)
        if (message.type === 'reconciled') {
          redirects = message.redirects
          return
        }
        if (message.type === 'start') {
          message.cameras = message.cameras.map((camera, index) => ({ ...camera, src: cameras[index].src }))
          message.groundPlane = groundPlane
          response.writeHead(200, { 'Content-Type': streamType, 'Cache-Control': 'no-store' })
        }
        response.write(JSON.stringify(message) + '\n')
      } catch (error) {
        protocolError = error
        stop()
      }
    })
    child.once('error', reject)
    child.once('close', (code) => {
      signal.removeEventListener('abort', stop)
      if (protocolError) reject(protocolError)
      else if (signal.aborted) reject(signal.reason)
      else if (code === 0) resolve(redirects)
      else reject(new Error(stderr.trim().split(/\r?\n/).at(-1) || 'Live tracking ended early.'))
    })
    if (signal.aborted) stop()
  })
}

async function processVideos(folder, cameras, response, signal, groundPlane) {
  const venv = join(ai, '.venv', ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']))
  const python = process.env.REID_PYTHON || (existsSync(venv) ? venv : 'python')
  const tracking = join(folder, 'tracking.json')
  const inputs = cameras.flatMap(({ id, file }) => ['--camera', `${id}=${join(folder, file)}`])
  const fps = process.env.REID_FPS ? ['--fps', process.env.REID_FPS] : []
  const device = process.env.REID_DEVICE ? ['--device', process.env.REID_DEVICE] : []
  const calibration = groundPlane ? ['--ground-plane', JSON.stringify(groundPlane)] : []
  const args = [join(ai, 'run_reid.py'), ...fps, ...device, ...calibration, ...inputs, '--tracking', tracking]
  let redirects
  try {
    redirects = await streamTracking(python, args, response, cameras, signal, groundPlane)
  } catch (error) {
    if (error.code === 'ENOENT') throw new Error('Python was not found. Set up the AI environment in README.md.')
    const reason = error.stderr?.trim().split(/\r?\n/).at(-1)
    throw new Error(reason || error.message || 'The Re-ID process failed.')
  }

  const data = JSON.parse(await readFile(tracking, { encoding: 'utf8', signal }))
  await rm(tracking, { force: true })
  return {
    redirects,
    session: {
      ...data,
      cameras: data.cameras.map((camera, index) => ({ ...camera, src: cameras[index].src }))
    }
  }
}

async function sendVideo(request, response, file) {
  const { size } = await stat(file)
  const type = videoTypes[extname(file).slice(1)] ?? 'application/octet-stream'
  const headers = { 'Accept-Ranges': 'bytes', 'Content-Type': type }
  let start = 0
  let end = size - 1
  if (request.headers.range) {
    const [, first, last] = /^bytes=(\d*)-(\d*)$/.exec(request.headers.range) ?? []
    if (first === '' && last) start = Math.max(0, size - Number(last))
    else if (first) {
      start = Number(first)
      if (last) end = Math.min(end, Number(last))
    } else {
      start = size
    }
    if (start > end) {
      response.writeHead(416, { 'Content-Range': `bytes */${size}` }).end()
      return
    }
    headers['Content-Range'] = `bytes ${start}-${end}/${size}`
  }
  headers['Content-Length'] = end - start + 1
  response.writeHead(request.headers.range ? 206 : 200, headers)
  await pipeline(createReadStream(file, { start, end }), response)
}

export function reidServer() {
  let current
  const cleanup = (folder) => rm(folder, { recursive: true, force: true, maxRetries: 3 }).catch(console.warn)

  async function handle(request, response, next) {
    const path = request.url.split('?')[0]
    if (!path.startsWith(`${api}/`) && path !== api) return next()

    if (request.method === 'GET') {
      const job = current
      const camera = job?.controller.signal.aborted ? undefined : job?.cameras?.find(({ src }) => src === path)
      if (camera) {
        try {
          await sendVideo(request, response, join(job.folder, camera.file))
        } catch {
          if (!response.headersSent) reply(response, 404, { error: 'Video unavailable.' })
        }
        return
      }
    }
    if (request.method !== 'POST' || path !== api) {
      return reply(response, 404, { error: 'Re-ID endpoint not found.' })
    }

    const origin = request.headers.origin
    const protocol = request.socket.encrypted ? 'https' : 'http'
    if (origin && origin !== `${protocol}://${request.headers.host}`) {
      return reply(response, 403, { error: 'Open the dashboard from the local Re-ID server.' })
    }
    const videos = uploadMetadata(request)
    if (!videos) return reply(response, 400, { error: 'Choose a folder with at least two video files.' })
    if (videos.length > 3) {
      return reply(response, 400, { error: 'Real-time tracking supports up to three cameras.' })
    }

    const previous = current
    const controller = new AbortController()
    const { signal } = controller
    let finish
    const job = { controller, done: new Promise((resolve) => { finish = resolve }) }
    current = job
    previous?.controller.abort(new Error('This session was replaced by a new folder.'))
    if (previous?.completed) void cleanup(previous.folder)

    const disconnect = () => {
      if (!response.writableFinished) controller.abort(new Error('The dashboard connection closed.'))
    }
    const cancelUpload = () => {
      if (!request.complete) request.destroy()
    }
    response.once('close', disconnect)
    signal.addEventListener('abort', cancelUpload, { once: true })
    try {
      const folder = job.folder = await mkdtemp(join(tmpdir(), 'cap28-session-'))
      signal.throwIfAborted()
      const inputs = await receiveVideos(request, folder, videos)
      const cameras = inputs.map(({ path: input }, index) => ({
        id: `CAM-${String(index + 1).padStart(2, '0')}`,
        file: basename(input),
        src: `${api}/videos/${basename(folder)}/${basename(input)}`
      }))
      await previous?.done
      signal.throwIfAborted()
      job.cameras = cameras
      const { session, redirects } = await processVideos(folder, cameras, response, signal, groundPlaneFor(inputs, cameras))
      signal.throwIfAborted()
      job.completed = true
      response.end(JSON.stringify({ type: 'complete', session, redirects }) + '\n')
    } catch (error) {
      const message = signal.aborted ? signal.reason.message : error.message
      if (!response.headersSent) reply(response, signal.aborted ? 409 : 422, { error: message })
      else if (!response.destroyed) response.end(JSON.stringify({ type: 'error', error: message }) + '\n')
    } finally {
      response.off('close', disconnect)
      signal.removeEventListener('abort', cancelUpload)
      if (!job.completed && job.folder) await cleanup(job.folder)
      await previous?.done
      if (!job.completed && current === job) current = undefined
      finish()
    }
  }

  function register(server) {
    server.middlewares.use(handle)
    server.httpServer?.once('close', () => {
      if (current?.completed) void cleanup(current.folder)
      else current?.controller.abort(new Error('The dashboard server closed.'))
    })
  }
  return { name: 'cap28-reid', configureServer: register, configurePreviewServer: register }
}
