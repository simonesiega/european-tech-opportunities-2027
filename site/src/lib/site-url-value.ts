const DEFAULT_SITE_URL = "http://localhost:3000";
const INVALID_SITE_URL_MESSAGE =
  "SITE_URL must be an HTTP(S) origin without credentials, a path, query, or fragment; the legacy domain is forbidden and the production domain requires HTTPS without a custom port";

export function parseSiteUrl(value: string | undefined): URL {
  const candidate = value ?? DEFAULT_SITE_URL;
  // URL parsing repairs paths, empty userinfo, and control characters. Reject
  // non-origin input before those spellings can lose their original meaning.
  if (!/^https?:\/\/[^/?#\\@\s\p{Cc}]+\/?$/iu.test(candidate)) {
    throw new Error(INVALID_SITE_URL_MESSAGE);
  }
  let url: URL;
  try {
    url = new URL(candidate);
  } catch {
    throw new Error(INVALID_SITE_URL_MESSAGE);
  }

  const hostname = url.hostname.replace(/\.+$/, "");
  if (
    !["http:", "https:"].includes(url.protocol) ||
    url.username ||
    url.password ||
    url.pathname !== "/" ||
    url.search ||
    url.hash ||
    hostname === "opportunities2027.simonesiega.com" ||
    (hostname === "techopportunities.eu" && url.origin !== "https://techopportunities.eu")
  ) {
    throw new Error(INVALID_SITE_URL_MESSAGE);
  }

  return url;
}
