import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const upstream = new URL(process.env.NEXUSAI_API_URL ?? 'http://127.0.0.1:8001');
if (!['localhost', '127.0.0.1'].includes(upstream.hostname) || !['http:', 'https:'].includes(upstream.protocol)) {
  throw new Error('NEXUSAI_API_URL must point to a loopback API.');
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    strictPort: true,
    proxy: {
      '/v1': {target: upstream.origin, changeOrigin: false},
    },
  },
});
