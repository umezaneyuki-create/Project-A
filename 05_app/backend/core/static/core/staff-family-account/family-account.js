(() => {
  const filters = [...document.querySelectorAll('.fa-filter')];
  const place = (filter) => {
    const panel = filter.querySelector('.fa-filter-panel');
    const rect = filter.getBoundingClientRect();
    const width = panel.offsetWidth;
    panel.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))}px`;
    panel.style.top = `${Math.min(rect.bottom + 4, Math.max(8, window.innerHeight - panel.offsetHeight - 8))}px`;
  };
  filters.forEach(filter => filter.addEventListener('toggle', () => {
    if (!filter.open) return;
    filters.forEach(other => { if (other !== filter) other.open = false; });
    place(filter);
  }));
  document.addEventListener('click', event => filters.forEach(filter => { if (filter.open && !filter.contains(event.target)) filter.open = false; }));
  document.addEventListener('keydown', event => { if (event.key === 'Escape') filters.forEach(filter => { if (filter.open) { filter.open = false; filter.querySelector('summary').focus(); } }); });
  window.addEventListener('resize', () => filters.forEach(filter => { if (filter.open) place(filter); }));
  document.addEventListener('scroll', () => filters.forEach(filter => { if (filter.open) place(filter); }), true);
})();
