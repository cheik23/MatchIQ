(() => {
  "use strict";

  let installPrompt = null;
  const isInstalled = () =>
    window.matchMedia("(display-mode: standalone)").matches ||
    window.navigator.standalone === true;

  function makeButton() {
    if (document.getElementById("miqInstallApp") || isInstalled()) return;
    const button = document.createElement("button");
    button.id = "miqInstallApp";
    button.type = "button";
    button.textContent = "Installer MatchIQ";
    button.setAttribute("aria-label", "Installer MatchIQ comme application");
    Object.assign(button.style, {
      position: "fixed", right: "14px", bottom: "14px", zIndex: "9999",
      padding: "11px 15px", border: "1px solid #d9b9c4",
      borderRadius: "999px", background: "#703449", color: "#fff",
      boxShadow: "0 5px 18px rgba(50,20,32,.25)",
      font: "600 13px system-ui, sans-serif", cursor: "pointer"
    });
    button.addEventListener("click", async () => {
      if (installPrompt) {
        installPrompt.prompt();
        await installPrompt.userChoice.catch(() => null);
        installPrompt = null;
        button.remove();
        return;
      }
      const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
      if (isIOS) {
        alert("Pour installer MatchIQ sur iPhone : ouvre cette page dans Safari, touche Partager, puis « Sur l’écran d’accueil ».");
      } else {
        alert("Si « Installer MatchIQ » n’apparaît pas, vérifie que tu ouvres l’application sur localhost ou sur une adresse HTTPS. Le navigateur doit autoriser les applications installables.");
      }
    });
    document.body.appendChild(button);
  }

  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    installPrompt = event;
    makeButton();
  });
  window.addEventListener("appinstalled", () => {
    installPrompt = null;
    document.getElementById("miqInstallApp")?.remove();
  });

  function start() {
    if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost" || location.hostname === "127.0.0.1")) {
      navigator.serviceWorker.register("./matchiq-sw.js").catch((err) => {
        console.warn("[MatchIQ] Service worker non activé :", err);
      });
    }
    if (!isInstalled()) makeButton();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
