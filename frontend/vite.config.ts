import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, type Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'

const proxyAgent = new http.Agent({
  keepAlive: true,
  maxSockets: 64,
  keepAliveMsecs: 30_000,
})

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const pdfjsDistDir = path.resolve(__dirname, 'node_modules/pdfjs-dist')

/**
 * 本地离线提供 PDF.js 所需的 CMap（CJK CID 字体映射）与标准 14 字体数据：
 * - 开发态（vite dev）：通过中间件直接映射 /pdfjs/cmaps/* 与 /pdfjs/standard_fonts/*；
 * - 构建态（vite build）：自动拷贝到 dist/pdfjs/，保证完全离线运行且无需把上百个二进制文件提交进 Git。
 */
function pdfjsAssetsPlugin(): Plugin {
  const mounts: Array<{ urlPrefix: string; dir: string }> = [
    { urlPrefix: '/pdfjs/cmaps/', dir: path.join(pdfjsDistDir, 'cmaps') },
    {
      urlPrefix: '/pdfjs/standard_fonts/',
      dir: path.join(pdfjsDistDir, 'standard_fonts'),
    },
  ]
  let resolvedOutDir = path.resolve(__dirname, 'dist')

  return {
    name: 'pdfjs-offline-assets',
    configResolved(config) {
      resolvedOutDir = path.resolve(config.root, config.build.outDir)
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const rawUrl = req.url?.split('?')[0] || ''
        const matched = mounts.find((item) => rawUrl.startsWith(item.urlPrefix))
        if (!matched) {
          next()
          return
        }
        const relPath = decodeURIComponent(rawUrl.slice(matched.urlPrefix.length))
        const targetPath = path.resolve(matched.dir, relPath)
        const safePrefix = matched.dir.endsWith(path.sep)
          ? matched.dir
          : `${matched.dir}${path.sep}`
        if (!targetPath.startsWith(safePrefix) || !fs.existsSync(targetPath)) {
          next()
          return
        }
        const stat = fs.statSync(targetPath)
        if (!stat.isFile()) {
          next()
          return
        }
        const ext = path.extname(targetPath).toLowerCase()
        const contentType =
          ext === '.ttf'
            ? 'font/ttf'
            : ext === '.otf'
              ? 'font/otf'
              : 'application/octet-stream'
        res.setHeader('Content-Type', contentType)
        res.setHeader('Content-Length', String(stat.size))
        res.setHeader('Cache-Control', 'public, max-age=86400')
        fs.createReadStream(targetPath).pipe(res)
      })
    },
    closeBundle() {
      for (const item of mounts) {
        if (!fs.existsSync(item.dir)) continue
        const subDir = item.urlPrefix.replace(/^\/+|\/+$/g, '')
        const destDir = path.join(resolvedOutDir, subDir)
        fs.mkdirSync(path.dirname(destDir), { recursive: true })
        fs.cpSync(item.dir, destDir, { recursive: true })
      }
    },
  }
}

// 后端端口通过环境变量传入，默认 3002（与 Docker 端口一致）
// 本地开发可通过 BACKEND_PORT=8000 覆盖
const backendPort = process.env.BACKEND_PORT || '3002'
const backendTarget = `http://127.0.0.1:${backendPort}`

// 国标（GB_fenlei）后端独立运行，默认 8000 端口
// 通过 GB_BACKEND_PORT 覆盖；前端 /gb-api 前缀会被剥离后转发
const gbBackendPort = process.env.GB_BACKEND_PORT || '8000'
const gbBackendTarget = `http://127.0.0.1:${gbBackendPort}`

// 混合标注后端独立运行，默认 3200 端口
// 通过 MIX_BACKEND_PORT 覆盖；前端 /mix-api 前缀会被剥离后转发
const mixBackendPort = process.env.MIX_BACKEND_PORT || '3200'
const mixBackendTarget = `http://127.0.0.1:${mixBackendPort}`

// 模型标注后端独立运行，默认 8267 端口
// 通过 MODEL_BACKEND_PORT 覆盖；前端 /model-api 前缀会被剥离后转发
const modelBackendPort = process.env.MODEL_BACKEND_PORT || '8267'
const modelBackendTarget = `http://127.0.0.1:${modelBackendPort}`

// 前端端口默认从 5175 开始；5175 被占用时 Vite 会自动顺延 5176、5177 …
// start.bat 探测到空闲端口后会通过 FRONTEND_PORT 传入
const frontendPort = Number(process.env.FRONTEND_PORT || 5175)

export default defineConfig({
  plugins: [vue(), pdfjsAssetsPlugin()],
  server: {
    host: '0.0.0.0',
    allowedHosts: true,
    port: frontendPort,
    // 不开启 strictPort：端口被抢占时继续自动递增，而不是直接报错退出
    strictPort: false,
    proxy: {
      '/api': {
        target: backendTarget,
        changeOrigin: true,
        agent: proxyAgent,
      },
      '/minimind': {
        target: backendTarget,
        changeOrigin: true,
        agent: proxyAgent,
      },
      '/gb-api': {
        target: gbBackendTarget,
        changeOrigin: true,
        agent: proxyAgent,
        rewrite: (path: string) => path.replace(/^\/gb-api/, ''),
      },
      '/mix-api': {
        target: mixBackendTarget,
        changeOrigin: true,
        agent: proxyAgent,
        rewrite: (path: string) => path.replace(/^\/mix-api/, ''),
      },
      '/model-api': {
        target: modelBackendTarget,
        changeOrigin: true,
        agent: proxyAgent,
        rewrite: (path: string) => path.replace(/^\/model-api/, ''),
      },
    },
  },
})
