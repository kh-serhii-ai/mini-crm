// Підтвердження небезпечних дій і захист від подвійного натискання
document.addEventListener("submit", e => {
  const ask = e.target.dataset.confirm;
  if (ask && !confirm(ask)) return e.preventDefault();
  e.target.querySelectorAll("button").forEach(b => setTimeout(() => b.disabled = true));
});
// Повернулись кнопкою «Назад»: показуємо свіжі суми, а не збережену копію сторінки
addEventListener("pageshow", e => { if (e.persisted) location.reload(); });
// Повідомлення «Оплату внесено» не має з'являтися знову після оновлення сторінки
const url = new URL(location);
if (url.searchParams.has("ok")) {
  url.searchParams.delete("ok");
  history.replaceState(null, "", url);
}
