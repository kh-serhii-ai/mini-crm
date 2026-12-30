// Тема: вибір людини, а поки його немає, налаштування телефона.
// Файл підключено в <head>, щоб сторінка не блимала світлим перед темною темою.
(() => {
  const system = matchMedia("(prefers-color-scheme: dark)");
  const saved = () => { try { return localStorage.getItem("theme"); } catch { return null; } };
  const apply = () => {
    show(saved() || (system.matches ? "dark" : "light"));
  };
  const show = theme => {
    document.documentElement.dataset.theme = theme;
    document.querySelector("meta[name=theme-color]").content = theme === "dark" ? "#0c0c0e" : "#f3f5f4";
    document.querySelectorAll(".theme").forEach(b => {
      b.ariaLabel = b.title = theme === "dark" ? "Увімкнути світлу тему" : "Увімкнути темну тему";
    });
  };
  apply();
  addEventListener("DOMContentLoaded", apply);
  addEventListener("storage", apply);
  system.addEventListener("change", apply);
  document.addEventListener("click", e => {
    if (!e.target.closest(".theme")) return;
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    try { localStorage.setItem("theme", next); } catch {}
    show(next);
  });
})();
