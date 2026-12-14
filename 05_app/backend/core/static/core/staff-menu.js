const menu = document.getElementById("staff-menu");
const trigger = document.getElementById("staff-menu-open");

trigger.addEventListener("click", () => {
  menu.showModal();
  trigger.setAttribute("aria-expanded", "true");
});
document.getElementById("staff-menu-close").addEventListener("click", () => menu.close());
menu.addEventListener("click", event => {
  if (event.target === menu && event.clientX < menu.getBoundingClientRect().left) menu.close();
});
menu.addEventListener("close", () => {
  trigger.setAttribute("aria-expanded", "false");
  trigger.focus({preventScroll: true});
});
