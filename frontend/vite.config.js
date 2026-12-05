import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { reidServer } from './reidServer.js'

export default defineConfig({ plugins: [vue(), reidServer()] })
