(() => {
  const messages = document.getElementById('ai-messages');
  if (messages) {
    messages.scrollTop = messages.scrollHeight;
  }
  const form = document.querySelector('.ai-send-form');
  let submitting = false;
  form?.addEventListener('submit', (event) => {
    // Guard against double submits (button clicks + Enter key). Only the
    // button may be disabled here: the form data set is built after the
    // submit event, and disabled controls are excluded — disabling the
    // textarea would silently drop `content` from the POST.
    if (submitting) {
      event.preventDefault();
      return;
    }
    submitting = true;
    const button = form.querySelector('button[type="submit"]');
    if (button) {
      button.disabled = true;
      button.textContent = 'Sending…';
    }
  });
})();
