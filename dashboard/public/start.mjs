const root = new URL("../", import.meta.url);
const status = document.getElementById("status");

async function activateArchive() {
  if (!("serviceWorker" in navigator)) throw Error("Browser storage support is required to open the archive.");
  const version = document.documentElement.dataset.archiveVersion;
  const url = new URL("worker.mjs", root);
  url.searchParams.set("v", version);
  const control = await navigator.serviceWorker.register(url, {type: "module", scope: root.pathname, updateViaCache: "none"});
  if (navigator.serviceWorker.controller?.scriptURL !== url.href) {
    await new Promise((resolve, reject) => {
      const ready = () => {
        if (navigator.serviceWorker.controller?.scriptURL !== url.href) return;
        clearTimeout(timeout);
        navigator.serviceWorker.removeEventListener("controllerchange", ready);
        resolve();
      };
      const timeout = setTimeout(() => {
        navigator.serviceWorker.removeEventListener("controllerchange", ready);
        reject(Error("The archive worker did not start. Refresh to try again."));
      }, 20000);
      navigator.serviceWorker.addEventListener("controllerchange", ready);
      ready();
    });
  }
  if (control.scope !== root.href) throw Error("The archive worker has an unexpected scope.");
}

async function start() {
  await activateArchive();
  await new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = new URL("app.js", root);
    script.onload = resolve;
    script.onerror = () => reject(Error("The replay dashboard could not load."));
    document.head.append(script);
  });
  await import("../showcase.js");
}

start().catch(error => {
  status.textContent = "Archive unavailable";
  const alert = document.createElement("p");
  alert.setAttribute("role", "alert");
  alert.className = "public-start-error";
  alert.textContent = error.message;
  document.querySelector("header").after(alert);
});
