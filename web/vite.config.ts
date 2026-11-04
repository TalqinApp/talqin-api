import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// `npm run dev` (port 5173) talks to the Python server on 8000; ./run.sh serves the built page itself.
export default defineConfig({
  plugins: [react()],
  // Native class fields: the device's worker loads sherpa-onnx's runtime into its own global scope, which must not
  // overwrite helper functions of ours (a lower target adds them for class fields).
  build: { target: 'es2022' },
  server: {
    proxy: { '/api': { target: 'http://127.0.0.1:8000', ws: true } },
  },
})
