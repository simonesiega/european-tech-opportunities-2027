import {describe, expect, test} from "bun:test";
import {parseSiteUrl} from "@/lib/site-url-value";

describe("site URL validation", () => {
  test("accepts canonical HTTP and HTTPS origins", () => {
    expect(parseSiteUrl(undefined).toString()).toBe("http://localhost:3000/");
    expect(parseSiteUrl("https://techopportunities.eu").toString()).toBe(
      "https://techopportunities.eu/"
    );
    expect(parseSiteUrl("HTTP://localhost:3100/").toString()).toBe("http://localhost:3100/");
    expect(parseSiteUrl("http://[::1]:3000").toString()).toBe("http://[::1]:3000/");
  });

  test("rejects values that are unsafe or are not origins", () => {
    const invalidValues = [
      "not-a-url",
      "ftp://example.com",
      "https://user@example.com",
      "https://@example.com",
      " https://example.com ",
      "https://exa\nmple.com",
      "https:example.com",
      "https://example.com/directory",
      "https://example.com/directory/..",
      "https://example.com\\directory\\..",
      "https://example.com/?",
      "https://example.com/#",
      "https://example.com/?source=test",
      "https://example.com/#directory",
      "https://opportunities2027.simonesiega.com",
      "https://opportunities2027.simonesiega.com.",
      "http://techopportunities.eu",
      "https://techopportunities.eu:8443",
    ];

    for (const value of invalidValues) {
      expect(() => parseSiteUrl(value)).toThrow("SITE_URL must be an HTTP(S) origin");
    }
  });
});
