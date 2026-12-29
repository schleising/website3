(() => {
  const messages = document.getElementById('ai-messages');

  // Scroll .ai-messages - the only scroller on the chat page (composer is
  // pinned below it) - not the window. Always to the bottom: a message
  // taller than the viewport must show its newest (bottom) text, not its
  // top, otherwise streaming growth stays hidden below the fold. A single
  // scrollTop assignment at parse time races fonts/layout, so retry after
  // layout and on load.
  function scrollToLastMessage() {
    if (messages) {
      stickToBottom = true;
      messages.scrollTop = messages.scrollHeight;
    }
  }

  // While a reply streams in, follow its growth only while the user is
  // stuck to the bottom; scrolling up to re-read earlier text must not be
  // fought. The flag is updated from real scroll events, so content
  // growth alone (which moves the bottom away without a scroll event)
  // does not disengage following.
  const STICK_TOLERANCE_PX = 96;
  let stickToBottom = true;
  if (messages) {
    messages.addEventListener('scroll', () => {
      stickToBottom = messages.scrollHeight - messages.scrollTop - messages.clientHeight <= STICK_TOLERANCE_PX;
    }, { passive: true });
  }
  function scrollToBottomIfStuck() {
    if (messages && stickToBottom) {
      messages.scrollTop = messages.scrollHeight;
    }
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
  // Send via fetch, not a full-page POST: a navigation would spin the
  // browser's loading indicator and lose the optimistic bubble below.
  // The user bubble is appended immediately; the composer locks (spinner
  // on Send, disabled textarea) while the reply streams in, and Cancel
  // stops the server-side generation so the UI never locks out.
  const sendButton = form?.querySelector('#ai-send-btn');
  const sendLabel = form?.querySelector('#ai-send-label');
  const sendSpinner = form?.querySelector('#ai-send-spinner');
  const cancelButton = form?.querySelector('#ai-cancel-btn');
  const sendError = document.getElementById('ai-send-error');
  let sending = false;
  let abortController = null;
  let cancelling = false;

  function appendUserBubble(text) {
    const article = document.createElement('article');
    article.className = 'ai-message ai-message-user ai-message-optimistic';
    const role = document.createElement('p');
    role.className = 'ai-message-role';
    role.textContent = 'You';
    const body = document.createElement('p');
    body.className = 'ai-message-body';
    body.textContent = text;
    article.append(role, body);
    messages?.append(article);
    scrollToLastMessage();
    return article;
  }

  function appendPendingBubble() {
    const article = document.createElement('article');
    article.className = 'ai-message ai-message-assistant ai-message-pending';
    const role = document.createElement('p');
    role.className = 'ai-message-role';
    role.textContent = 'Assistant';
    const body = document.createElement('p');
    body.className = 'ai-message-body';
    body.textContent = 'Thinking…';
    article.append(role, body);
    messages?.append(article);
    scrollToLastMessage();
    return article;
  }

  function appendAssistantBubble(assistant) {
    const article = document.createElement('article');
    article.className = 'ai-message ai-message-assistant';
    const role = document.createElement('p');
    role.className = 'ai-message-role';
    role.textContent = 'Assistant';
    if (assistant?.model) {
      const model = document.createElement('span');
      model.className = 'ai-model';
      model.textContent = ` ${assistant.model}`;
      role.append(model);
    }
    const body = document.createElement('div');
    body.className = 'ai-message-body ai-markdown';
    // Server-rendered markdown (same pipeline as the template's |safe).
    body.innerHTML = assistant?.content_html || '';
    article.append(role, body);
    messages?.append(article);
    // Respect a mid-stream scroll-up: only follow if still stuck.
    scrollToBottomIfStuck();
  }

  function showSendError(message) {
    if (!sendError) {
      return;
    }
    sendError.textContent = message;
    sendError.hidden = false;
  }

  function setSendingState(active) {
    if (textarea) {
      textarea.disabled = active;
    }
    if (sendButton) {
      sendButton.disabled = active;
    }
    if (sendLabel) {
      sendLabel.textContent = active ? 'Thinking…' : 'Send';
    }
    if (sendSpinner) {
      sendSpinner.hidden = !active;
    }
    if (cancelButton) {
      cancelButton.hidden = !active;
      cancelButton.disabled = false;
    }
    cancelling = false;
  }

  function csrfFormData(content) {
    const data = new FormData();
    data.append('csrf_token', form.querySelector('input[name="csrf_token"]')?.value || '');
    if (content !== undefined) {
      data.append('content', content);
    }
    return data;
  }

  // A generation started on a previous page view survives navigation
  // (the server runs it detached), but this page's `sending` flag does
  // not. When the template flags an in-flight generation, restore the
  // locked composer (server already rendered the pending bubble) and
  // poll /status until it clears, then reload to show the reply.
  let polling = false;
  async function pollGenerationStatus() {
    if (polling || !form?.dataset.statusUrl) {
      return;
    }
    polling = true;
    try {
      const response = await fetch(form.dataset.statusUrl, {
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
        cache: 'no-store',
      });
      const data = await response.json().catch(() => null);
      if (data?.in_flight === false) {
        window.location.reload();
        return;
      }
    } catch {
      // Transient failure: keep polling; the pending bubble stays.
    } finally {
      polling = false;
    }
    window.setTimeout(pollGenerationStatus, 2000);
  }

  if (form && textarea && sendButton) {
    if (form.dataset.generationInFlight === 'true') {
      sending = true;
      setSendingState(true);
      pollGenerationStatus();
    }
    // bfcache restore preserves `sending` but kills the in-flight fetch;
    // resume polling instead of leaving a spinner with nothing behind it.
    window.addEventListener('pageshow', (event) => {
      if (event.persisted && sending && !abortController) {
        pollGenerationStatus();
      }
    });
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (sending) {
        return;
      }
      const content = textarea.value;
      if (content.trim() === '') {
        return;
      }
      sending = true;
      cancelling = false;
      if (sendError) {
        sendError.hidden = true;
      }
      // Optimistic: show the message now, not when the reply comes back.
      const userBubble = appendUserBubble(content);
      const pendingBubble = appendPendingBubble();
      textarea.value = '';
      setSendingState(true);
      abortController = new AbortController();
      // Stream the reply as SSE deltas: show raw text as it arrives in
      // the pending bubble, then swap in the server-rendered markdown
      // on the final `done` event.
      const streamBody = pendingBubble?.querySelector('.ai-message-body');
      let streamStarted = false;
      let scrollQueued = false;
      function handleDelta(text) {
        if (streamBody) {
          pendingBubble?.classList.remove('ai-message-pending');
          if (!streamStarted) {
            // First delta replaces the "Thinking…" placeholder.
            streamBody.textContent = '';
            streamStarted = true;
          }
          // Append each delta as its own span so the CSS fade-in
          // (.ai-stream-delta) animates only the new text, not the
          // whole bubble on every chunk.
          const delta = document.createElement('span');
          delta.className = 'ai-stream-delta';
          delta.textContent = text;
          streamBody.append(delta);
        }
        if (!scrollQueued) {
          scrollQueued = true;
          requestAnimationFrame(() => {
            scrollQueued = false;
            scrollToBottomIfStuck();
          });
        }
      }
      function handleTerminal(data) {
        pendingBubble?.remove();
        if (data?.ok) {
          appendAssistantBubble(data.assistant);
        } else if (data?.cancelled) {
          // Cancelled via the Cancel button (server already stopped).
        } else {
          // The server flags whether the user message was persisted
          // (upstream failures keep it; validation/rate-limit don't).
          if (data && data.user_persisted === false) {
            userBubble.remove();
          }
          if (data?.error) {
            showSendError(data.error);
          }
        }
      }
      try {
        const response = await fetch(form.dataset.sendUrl || form.action, {
          method: 'POST',
          headers: { Accept: 'text/event-stream' },
          body: csrfFormData(content),
          signal: abortController.signal,
          credentials: 'same-origin',
        });
        if (!response.ok || !response.body) {
          // Non-streaming error (e.g. 404): reload to re-render truth.
          window.location.reload();
          return;
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let terminated = false;
        for (;;) {
          const { done, value } = await reader.read();
          if (done) {
            break;
          }
          buffer += decoder.decode(value, { stream: true });
          let splitAt;
          while ((splitAt = buffer.indexOf('\n\n')) !== -1) {
            const rawEvent = buffer.slice(0, splitAt);
            buffer = buffer.slice(splitAt + 2);
            let eventName = '';
            let dataLine = '';
            for (const line of rawEvent.split('\n')) {
              if (line.startsWith('event:')) {
                eventName = line.slice(6).trim();
              } else if (line.startsWith('data:')) {
                dataLine = line.slice(5).trim();
              }
            }
            if (!dataLine) {
              continue;
            }
            let data = null;
            try {
              data = JSON.parse(dataLine);
            } catch {
              continue;
            }
            if (eventName === 'delta') {
              handleDelta(data?.text || '');
            } else if (eventName === 'done' || eventName === 'cancelled' || eventName === 'error') {
              handleTerminal(data);
              terminated = true;
            }
          }
          if (terminated) {
            break;
          }
        }
        if (!terminated) {
          // Stream ended without a terminal event: reload to re-render
          // the persisted state instead of guessing.
          window.location.reload();
          return;
        }
      } catch (error) {
        pendingBubble?.remove();
        if (error?.name === 'AbortError') {
          // Cancelled via the Cancel button (server already stopped).
          return;
        }
        // Network failure: the send may or may not have reached the
        // server; reload so the rendered state matches the store.
        window.location.reload();
        return;
      } finally {
        abortController = null;
        sending = false;
        setSendingState(false);
        // Refocus the composer for the next message on desktop, but
        // never on touch-first devices: programmatic focus pops the
        // soft keyboard before the user is ready. They can tap the
        // box when they want to type.
        if (!window.matchMedia('(pointer: coarse)').matches) {
          textarea.focus();
        }
      }
    });

    cancelButton?.addEventListener('click', async () => {
      if (!sending || cancelling) {
        return;
      }
      cancelling = true;
      cancelButton.disabled = true;
      try {
        // Stop the server-side generation first, then abort the fetch
        // so the UI unlocks immediately.
        await fetch(form.dataset.cancelUrl || '', {
          method: 'POST',
          headers: { Accept: 'application/json' },
          body: csrfFormData(),
          credentials: 'same-origin',
        });
      } catch {
        // Fall through to aborting the fetch anyway.
      }
      if (abortController) {
        abortController.abort();
      } else {
        // Restored generation: no fetch to abort; reload to re-render the
        // unlocked composer (the server-side cancel already stopped it).
        window.location.reload();
      }
    });
  }

})();
