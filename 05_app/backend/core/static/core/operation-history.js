(() => {
  const dialog = document.querySelector('[data-history-detail-dialog]');
  if (!dialog) return;

  const scrollKey = 'project-a-operation-history-scroll';
  const url = new URL(window.location.href);
  const hasDetail = url.searchParams.has('detail');

  document.querySelectorAll('[data-history-detail-link]').forEach((link) => {
    link.addEventListener('click', (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      try {
        sessionStorage.setItem(scrollKey, String(window.scrollY));
      } catch (_error) {
        // The page remains usable when storage is unavailable.
      }
    });
  });

  const closeUrl = () => {
    const current = new URL(window.location.href);
    if (!current.searchParams.has('detail')) return;
    current.searchParams.delete('detail');
    window.history.replaceState(window.history.state, '', `${current.pathname}${current.search}${current.hash}`);
  };

  dialog.addEventListener('close', () => {
    closeUrl();
    let savedScroll = null;
    try {
      savedScroll = Number(sessionStorage.getItem(scrollKey));
      sessionStorage.removeItem(scrollKey);
    } catch (_error) {
      savedScroll = null;
    }
    if (Number.isFinite(savedScroll) && savedScroll >= 0) {
      window.requestAnimationFrame(() => window.scrollTo(0, savedScroll));
    }
  });

  if (hasDetail) {
    dialog.removeAttribute('open');
    try {
      dialog.showModal();
    } catch (_error) {
      dialog.setAttribute('open', '');
    }
    let savedScroll = null;
    try {
      savedScroll = Number(sessionStorage.getItem(scrollKey));
    } catch (_error) {
      savedScroll = null;
    }
    if (Number.isFinite(savedScroll) && savedScroll >= 0) {
      window.requestAnimationFrame(() => window.scrollTo(0, savedScroll));
    }
  }
})();
