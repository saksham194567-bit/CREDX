import React from 'react'; import { createRoot } from 'react-dom/client'; import App from './App'; import PublicShop from './PublicShop'; import './style.css';
const shopMatch = window.location.pathname.match(/^\/shop\/([A-Za-z0-9_-]{20,64})\/?$/);
createRoot(document.getElementById('root')!).render(<React.StrictMode>{shopMatch ? <PublicShop token={shopMatch[1]}/> : <App/>}</React.StrictMode>);
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => undefined);
  });
}
