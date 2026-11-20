import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
// Web build: base '/admin/' because the deployed server serves the dashboard under /admin (the public app owns /).
// Android build (--mode android): base '/' because the app is loaded from its own root inside the phone.
export default defineConfig(({ mode }) => ({
  base: mode === 'android' ? '/' : '/admin/',
  plugins: [react(), tailwindcss()],
  server: { port: 5173 },
  preview: { port: 5173 },
}));
