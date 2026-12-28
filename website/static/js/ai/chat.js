(() => {
  const messages = document.getElementById('ai-messages');

  // Bring the newest message fully into view. .ai-messages is the only
  // scroller on the chat page (composer is pinned below it), so scroll
  // that container - not the window. A single scrollTop assignment at
  // parse time races fonts/layout, so retry after layout and on load.
  function scrollToLastMessage() {
    if (!messages) {
      return;
    }
    const last = messages.lastElementChild;
    if (!last || last.offsetHeight <= messages.clientHeight) {
      messages.scrollTop = messages.scrollHeight;
      return;
    }
    // Last message taller than the viewport: align its top with the
    // container's top instead of its (invisible) bottom edge.
    const relativeTop = last.getBoundingClientRect().top - messages.getBoundingClientRect().top + messages.scrollTop;
    messages.scrollTop = Math.max(0, relativeTop);
  }

  if (messages) {
    requestAnimationFrame(() => requestAnimationFrame(scrollToLastMessage));
    window.addEventListener('load', () => requestAnimationFrame(scrollToLastMessage));
  }

  const form = document.querySelector('.ai-send-form');
  let submitting = false;
  form?.addEventListener('submit', (event) => {
    // Guard against double submits (button clicks + Enter key). Only the
    // button may be disabled here: the form data set is built after the
    // submit event, and disabled controls are excluded - disabling the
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
