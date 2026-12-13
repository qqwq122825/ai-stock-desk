import {defineConfig} from 'vite'
import vue from '@vitejs/plugin-vue'

// One production target. The Python handler serves these fixed filenames.
export default defineConfig({
  plugins:[vue()],
  base:'/v2/',
  build:{
    outDir:'../web/v2',
    emptyOutDir:false,
    modulePreload:false,
    license:{fileName:'THIRD-PARTY.txt'},
    rolldownOptions:{output:{entryFileNames:'v2-app.js',assetFileNames:'v2-app.[ext]'}}
  }
})
