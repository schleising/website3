if ('serviceWorker' in navigator && window.location.hostname === 'chat.schleising.net') {
  window.addEventListener('load', () => {
    const basePathRaw = String(document.documentElement.dataset.aiBasePath || '').trim();
    const normalizedBasePath = basePathRaw === '/' ? '' : basePathRaw.replace(/\/+$/, '');
    navigator.serviceWorker.register(`${normalizedBasePath}/sw.js`, { scope: '/' }).catch((error) => {
      console.warn('AI PWA registration failed:', error);
    });
  });
}
