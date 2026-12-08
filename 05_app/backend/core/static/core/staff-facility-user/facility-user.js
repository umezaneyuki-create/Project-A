(() => {
  const compactLayout = window.matchMedia("(max-width: 760px)").matches;

  const panels = [...document.querySelectorAll('.fu-column-picker, .fu-column-filter')];
  panels.forEach((panel) => {
    panel.addEventListener('toggle', () => {
      if (panel.open) panels.forEach((other) => { if (other !== panel) other.open = false; });
    });
  });
  document.addEventListener('click', (event) => {
    panels.forEach((panel) => { if (panel.open && !panel.contains(event.target)) panel.open = false; });
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    const panel = panels.find((item) => item.open);
    if (panel) { panel.open = false; panel.querySelector('summary')?.focus(); }
  });

  document.querySelectorAll("details[data-accordion]").forEach((section) => {
    if (!compactLayout) return;
    section.open = section.dataset.mobileOpen === "true";
  });

  document.querySelectorAll("[data-sort-toggle]").forEach((button) => {
    button.addEventListener("click", () => {
      const form = button.closest("form");
      const order = form?.querySelector('[name="kana_order"]');
      if (!form || !order) return;
      order.value = order.value === "desc" ? "asc" : "desc";
      form.requestSubmit();
    });
  });

  document.querySelectorAll(".fu-column-picker__panel input[type=checkbox]").forEach((input) => {
    input.addEventListener("change", () => {
      input.closest(".fu-column-picker__panel")?.classList.add("has-pending-changes");
    });
  });
})();
