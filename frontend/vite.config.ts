import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8420',
        changeOrigin: true,
        configure: proxy => {
          proxy.on('proxyReq', (proxyRequest, request) => {
            const devOrigin = `http://${request.headers.host}`;
            if (request.headers.origin === devOrigin) {
              proxyRequest.setHeader('origin', 'http://127.0.0.1:8420');
              const referer = request.headers.referer;
              if (referer?.startsWith(`${devOrigin}/`)) {
                proxyRequest.setHeader(
                  'referer',
                  `http://127.0.0.1:8420${referer.slice(devOrigin.length)}`,
                );
              }
            }
          });
        },
      },
      '/ws': {
        target: 'ws://127.0.0.1:8420',
        ws: true,
        changeOrigin: true,
        configure: proxy => {
          proxy.on('proxyReqWs', (proxyRequest, request) => {
            if (request.headers.origin === `http://${request.headers.host}`) {
              proxyRequest.setHeader('origin', 'http://127.0.0.1:8420');
              const referer = request.headers.referer;
              if (referer?.startsWith(`http://${request.headers.host}/`)) {
                proxyRequest.setHeader(
                  'referer',
                  `http://127.0.0.1:8420${referer.slice(`http://${request.headers.host}`.length)}`,
                );
              }
            }
          });
        },
      },
    },
  },
});
