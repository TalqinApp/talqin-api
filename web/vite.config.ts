import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// `npm run dev` (port 5173) talks to the Python server on 8000; ./run.sh serves the built page itself.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { '/api': { target: 'http://127.0.0.1:8000', ws: true } },
  },
})
