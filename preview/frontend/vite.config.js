import {defineConfig} from 'vite'
import vue from '@vitejs/plugin-vue'

// 演示版和正式版分别构建。生产只需发布 web/v2，无需安装 Node。
export default defineConfig(({mode}) => {
  const desk = mode === 'desk'
  return {
    plugins: [vue()],
    base: desk ? '/v2/' : './',
    build: desk ? {
      outDir: '../../web/v2',
      emptyOutDir: false,
      modulePreload: false,
      license: {fileName: 'THIRD-PARTY.txt'},
      rolldownOptions: {output: {
        entryFileNames: 'v2-app.js',
        assetFileNames: 'v2-app.[ext]',
      }},
    } : {outDir: 'dist'},
  }
})
