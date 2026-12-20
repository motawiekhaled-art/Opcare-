/* The language button (was inline; moved to a file so the Content-Security-Policy needs no 'unsafe-inline' scripts). */
(() => {
  const b = document.getElementById("lang-btn"), ar = window.OpcareI18n.rtl;
  b.textContent = ar ? "EN" : "ع"; b.title = ar ? "English" : "العربية"; b.lang = ar ? "en" : "ar"; b.setAttribute("translate", "no");
  b.addEventListener("click", () => window.OpcareI18n.set(ar ? "en" : "ar"));
})();
