/* The reader's saved light or dark choice, applied before the first paint.
 *
 * theme.js is a module at the end of <body>, so it runs only after the page
 * (and on the main page after app.js and its imports) has been parsed. Before
 * this script, a slow page first painted the system's theme, the one the reader
 * had turned away from, for up to four seconds (#687). The content security policy
 * rules out an inline script, so this classic script is loaded in each page's
 * <head>, without defer, async or type="module".
 *
 * It only reads: until the reader presses the toggle nothing is stored, and the
 * page keeps following the system. Only "light" or "dark" sets data-theme, and
 * blocked site data (a throwing localStorage) leaves the page as it is. theme.js
 * keeps the button, its labels and the stored choice. */
try {
  const theme = localStorage.getItem("aca-theme");
  if (theme === "light" || theme === "dark") {
    document.documentElement.dataset.theme = theme;
  }
} catch {
  /* Blocked site data: the page follows the system theme. */
}
