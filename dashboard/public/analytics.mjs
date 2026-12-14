const measurementId = document.querySelector('meta[name="ga-measurement-id"]').content;

function optedOut() {
  if (navigator.globalPrivacyControl || navigator.doNotTrack === "1") return true;
  try {
    return localStorage.getItem("libero-studio.analytics-consent.v1") === "denied";
  } catch {
    // Skip measurement when the saved choice cannot be checked.
    return true;
  }
}

if (!optedOut()) {
  window.dataLayer ||= [];
  function gtag() { window.dataLayer.push(arguments); }

  gtag("consent", "default", {
    ad_storage: "denied",
    ad_user_data: "denied",
    ad_personalization: "denied",
  });
  // The tag can send its initial page view as soon as it processes "js".
  gtag("set", {
    page_location: new URL(location.pathname, location.origin).href,
    page_referrer: document.referrer ? new URL(document.referrer).origin : "",
    page_title: "LIBERO Studio",
    allow_google_signals: false,
    allow_ad_personalization_signals: false,
    cookie_expires: 0,
    cookie_path: new URL("../", import.meta.url).pathname,
    cookie_prefix: "libero_studio",
  });
  gtag("js", new Date());
  gtag("config", measurementId);

  const script = document.createElement("script");
  script.async = true;
  script.referrerPolicy = "no-referrer";
  script.src = `https://www.googletagmanager.com/gtag/js?id=${measurementId}`;
  document.head.append(script);
}
