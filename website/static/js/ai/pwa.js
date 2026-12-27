if ('serviceWorker' in navigator && window.location.hostname === 'chat.schleising.net') {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/ai/sw.js', { scope: '/' }).catch((error) => {
      console.warn('AI PWA registration failed:', error);
    });
  });
}
