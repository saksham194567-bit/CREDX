import React from 'react';
import { createRoot } from 'react-dom/client';
import AdminPortal from './AdminPortal';
import './style.css';

createRoot(document.getElementById('root')!).render(<React.StrictMode><AdminPortal /></React.StrictMode>);
