import type { Plugin } from 'vite'
import { createHash } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'

// Include immutable public files in the release, outside the service worker's
// installation manifest. A Booking login need not carry a Studio session.
// The same byte hashes are checked again by the SDK before local execution.
const revision = '388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454'
const assets = {
  "tinyasr.wasm": {
    "path": "web/tinyasr.wasm",
    "size": 885977,
    "sha": "feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7"
  },
  "en-ru-uk.tzf.gz": {
    "path": "models/en-ru-uk.tzf.gz",
    "size": 33400935,
    "sha": "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53"
  },
  "silero_vad.onnx.gz": {
    "path": "models/silero_vad.onnx.gz",
    "size": 1936861,
    "sha": "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"
  },
  "tinypar.tpar.gz": {
    "path": "models/tinypar.tpar.gz",
    "size": 714848,
    "sha": "e8b35212b43fd673de7fd86ced813fe44a2b126132a52b1c394d227e04917f4c"
  }
} as const

async function download(path: string, size: number, sha: string) {
  const url = 'https://raw.githubusercontent.com/dkaraush/tinyasr/' + revision + '/' + path
  for (let attempt = 0; ; attempt++) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(90000) })
      if (!response.ok) throw new Error('TinyASR asset HTTP ' + response.status)
      const bytes = Buffer.from(await response.arrayBuffer())
      if (bytes.length !== size || createHash('sha256').update(bytes).digest('hex') !== sha) {
        throw new Error('Unexpected TinyASR file: ' + path)
      }
      return bytes
    } catch (error) {
      if (attempt >= 2) throw error
      await new Promise(done => setTimeout(done, 1000 * (attempt + 1)))
    }
  }
}

export const tinyasrAssets: Plugin = {
  name: 'servgo-tinyasr',
  apply: 'build',
  async closeBundle() {
    const output = resolve('dist/assets/tinyasr', revision)
    await mkdir(output, {recursive: true})
    const worker = await readFile(resolve('src/voice/tinyasr-worker.js'), 'utf8')
    await writeFile(resolve(output, 'worker.js'), worker.replace(/\r\n/g, '\n'))
    await Promise.all(Object.entries(assets).map(async ([name, asset]) => {
      const bytes = await download(asset.path, asset.size, asset.sha)
      await writeFile(resolve(output, name + '.bin'), bytes)
    }))
  },
}
