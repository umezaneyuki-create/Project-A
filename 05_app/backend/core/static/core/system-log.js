(() => {
  const scrollKey = 'project-a-system-log-scroll';
  const dialog = document.querySelector('[data-system-log-dialog]');
  const body = document.body;
  let savedScrollY = 0;
  let savedBodyStyles = null;

  const lockBackground = (scrollY) => {
    savedScrollY = scrollY;
    savedBodyStyles = {
      position: body.style.position,
      top: body.style.top,
      left: body.style.left,
      right: body.style.right,
      width: body.style.width,
      overflow: body.style.overflow,
    };
    body.classList.add('sl-dialog-open');
    body.style.position = 'fixed';
    body.style.top = `-${scrollY}px`;
    body.style.left = '0';
    body.style.right = '0';
    body.style.width = '100%';
    body.style.overflow = 'hidden';
  };

  const unlockBackground = () => {
    if (!savedBodyStyles) return;
    body.classList.remove('sl-dialog-open');
    Object.entries(savedBodyStyles).forEach(([property, value]) => {
      body.style[property] = value;
    });
    savedBodyStyles = null;
    window.scrollTo(0, savedScrollY);
  };

  document.querySelectorAll('[data-system-log-detail-link]').forEach((link) => {
    link.addEventListener('click', (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      try {
        sessionStorage.setItem(scrollKey, String(window.scrollY));
      } catch (_error) {
        // The detail remains usable when storage is unavailable.
      }
    });
  });

  document.querySelector('[data-system-log-reload]')?.addEventListener('click', () => {
    window.location.reload();
  });

  if (!dialog) return;

  const removeDetailParameter = () => {
    const current = new URL(window.location.href);
    if (!current.searchParams.has('detail')) return;
    current.searchParams.delete('detail');
    window.history.replaceState(window.history.state, '', `${current.pathname}${current.search}${current.hash}`);
  };

  dialog.addEventListener('close', () => {
    removeDetailParameter();
    try {
      const storedScrollY = Number(sessionStorage.getItem(scrollKey));
      if (Number.isFinite(storedScrollY) && storedScrollY >= 0) savedScrollY = storedScrollY;
      sessionStorage.removeItem(scrollKey);
    } catch (_error) {
      // Restore the position captured before opening when storage is unavailable.
    }
    unlockBackground();
  });

  const current = new URL(window.location.href);
  if (!current.searchParams.has('detail')) return;

  let initialScrollY = 0;
  try {
    const storedScrollY = Number(sessionStorage.getItem(scrollKey));
    if (Number.isFinite(storedScrollY) && storedScrollY >= 0) initialScrollY = storedScrollY;
  } catch (_error) {
    // Direct links open at the top of the result list.
  }

  lockBackground(initialScrollY);
  dialog.removeAttribute('open');
  try {
    dialog.showModal();
    dialog.querySelector('.sl-dialog-body')?.scrollTo(0, 0);
  } catch (_error) {
    dialog.setAttribute('open', '');
  }
})();
