/* Starts Swagger UI on /docs (web/docs.html).
 *
 * The bundle in static/vendor/swagger-ui is a classic script that leaves
 * SwaggerUIBundle on window. Swagger UI itself is in English only; the words
 * around it follow the reader's language like on every other page. */

import * as i18n from "./i18n.js";

const TEXT = {
  en: {
    back: "Back to the app",
    intro: ["Every route of this service with its fields, read from ", ". Nothing can be sent from this page."],
  },
  zh: {
    back: "返回应用",
    intro: ["本服务的全部接口及其字段，内容读自 ", "。在本页面无法发送任何请求。"],
  },
};

const root = document.documentElement;
const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

/** Swagger UI has its dark colours under a class, not under data-theme. */
function paintTheme() {
  root.classList.toggle("dark-mode", (root.dataset.theme || (systemDark.matches ? "dark" : "light")) === "dark");
}

function paint() {
  const text = TEXT[i18n.language() === "Simplified Chinese" ? "zh" : "en"];
  document.title = i18n.pageTitle("API");
  i18n.apply();
  document.querySelector('[data-docs="back"]').textContent = text.back;
  const intro = document.querySelector('[data-docs="intro"]');
  intro.firstChild.data = text.intro[0];
  intro.lastChild.data = text.intro[1];
}

const select = document.querySelector("#ui-lang");
select.value = i18n.language();
select.addEventListener("change", () => { i18n.setLanguage(select.value); paint(); });
paint();

new MutationObserver(paintTheme).observe(root, { attributeFilter: ["data-theme"] });
systemDark.addEventListener("change", paintTheme);
paintTheme();

window.SwaggerUIBundle({
  url: "/openapi.json",
  dom_id: "#swagger-ui",
  deepLinking: true,
  // Some of these requests spend money, so none can be sent from here.
  supportedSubmitMethods: [],
  // Swagger UI's default sends the address to a validator on another site.
  validatorUrl: null,
});
