/* A link that fills in the new-assessment form:
 *   /#assess?topic=…&language=French&profile=clean_tech&asset_description=…
 *
 * The values stand after "#", which is sent neither to the server nor to
 * other sites: a topic may be unpublished. app.js takes them out of the
 * address when the page opens and keeps them here until the form can be
 * filled in, which for a signed-out visitor is after signing in or
 * registering in the same tab. They only fill in the form: nothing is
 * previewed or started by a link. */

export const FORM_LINK_KEY = "form-link";

const NAMES = ["topic", "language", "profile",
  "asset_description", "target_application", "decision_owner", "decision_type"];

/** The values of an #assess fragment, by name; null for any other fragment.
 * One without a topic is still such a link, with nothing in it. */
export function readFormLink(hash) {
  const [name, ...rest] = String(hash ?? "").split("?");
  if (name !== "#assess") return null;
  const given = new URLSearchParams(rest.join("?"));
  return Object.fromEntries(NAMES
    .map((key) => [key, (given.get(key) ?? "").trim()])
    .filter(([, value]) => value));
}

/** Keeps the values for this tab; with none, forgets what was kept. */
export function keepFormLink(values) {
  try {
    if (values?.topic) sessionStorage.setItem(FORM_LINK_KEY, JSON.stringify(values));
    else sessionStorage.removeItem(FORM_LINK_KEY);
  } catch { /* storage unavailable: they last as long as the page */ }
}

/** What an earlier page of this tab kept, or null. */
export function keptFormLink() {
  try {
    const values = JSON.parse(sessionStorage.getItem(FORM_LINK_KEY));
    return typeof values?.topic === "string" ? values : null;
  } catch {
    return null;
  }
}
