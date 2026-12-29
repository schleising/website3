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

  // Rename popup: native <dialog>, opened modally. Cancel uses
  // formmethod="dialog" so it closes without JS too; Esc/backdrop handled
  // natively/by the click check below.
  const renameDialog = document.getElementById('ai-rename-dialog');
  const renameInput = document.getElementById('ai-rename-title');
  if (renameDialog && typeof renameDialog.showModal === 'function') {
    document.getElementById('ai-rename-open')?.addEventListener('click', () => {
      if (!renameDialog.open) {
        renameDialog.showModal();
        renameInput?.focus();
        renameInput?.select();
      }
    });
    renameDialog.addEventListener('click', (event) => {
      if (event.target === renameDialog && renameDialog.open) {
        renameDialog.close();
      }
    });
    // Enter in the title field saves, not just implicit submission:
    // submit explicitly via the Save button so the first-submit-button
    // rule can never pick Cancel again. requestSubmit() keeps the
    // required/maxlength validation.
    const renameForm = renameInput?.closest('form');
    const saveButton = renameForm?.querySelector('.btn-primary');
    renameInput?.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' || event.isComposing) {
        return;
      }
      event.preventDefault();
      if (typeof renameForm?.requestSubmit === 'function') {
        renameForm.requestSubmit(saveButton);
      }
    });
  }

  const form = document.querySelector('.ai-send-form');
  const textarea = form?.querySelector('textarea[name="content"]');
  if (form && textarea) {
    // Enter sends; Shift+Enter inserts a newline. requestSubmit() keeps
    // native validation (required/maxlength) and the submit handler below.
    textarea.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' || event.shiftKey || event.isComposing) {
        return;
      }
      event.preventDefault();
      if (textarea.value.trim() === '') {
        return;
      }
      if (typeof form.requestSubmit === 'function') {
        form.requestSubmit();
      } else {
        form.submit();
      }
    });
  }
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
