(function () {
  "use strict";
  var NEVER_MS = 20000;   // the page's own database timeout is 12 s; after 20 s with no draw at all, say so
  var errors = 0;
  function drawn() { return document.documentElement.getAttribute("data-drawn") === "1"; }
  function blank() {
    var v = document.getElementById("view");
    return !v || !(v.textContent || "").trim();
  }
  function show(why) {
    if (document.getElementById("bb-guard")) return;
    document.documentElement.setAttribute("data-guard", why);
    var box = document.createElement("div");
    box.id = "bb-guard";
    box.setAttribute("role", "alert");
    box.style.cssText = "max-width:34em;margin:48px auto;padding:20px 22px;border-radius:14px;font:16px/1.45 -apple-system," +
      "system-ui,sans-serif;background:#fff;color:#1d2433;box-shadow:0 1px 6px rgba(0,0,0,.18)";
    var h = document.createElement("p");
    h.style.cssText = "font-weight:600;margin:0 0 8px";
    h.textContent = "Bluebird couldn't draw this page.";
    var p = document.createElement("p");
    p.style.cssText = "margin:0 0 14px";
    p.textContent = "Close it and open it again. If it still looks like this, tell Claude in the Bluebird chat. " +
      "Your briefings and plans are safe; only this page failed.";
    var b = document.createElement("button");
    b.type = "button";
    b.textContent = "Try again";
    b.style.cssText = "font:inherit;padding:10px 18px;min-height:44px;border-radius:10px;border:1px solid #9aa4b5;background:#f3f5f9";
    b.addEventListener("click", function () { location.reload(); });
    box.appendChild(h); box.appendChild(p); box.appendChild(b);
    var v = document.getElementById("view");
    if (v) { while (v.firstChild) v.removeChild(v.firstChild); v.appendChild(box); }
    else if (document.body) document.body.appendChild(box);
  }
  function check() {
    if (drawn()) { if (blank()) show("blank"); return; }
    if (errors) show("error");
  }
  window.addEventListener("error", function () { errors++; setTimeout(check, 0); });   // script errors only (resource errors do not bubble)
  window.addEventListener("unhandledrejection", function () { errors++; setTimeout(check, 0); });
  window.addEventListener("load", function () { setTimeout(check, 1500); });
  setTimeout(function () { if (!drawn()) show("never"); else check(); }, NEVER_MS);
  setInterval(function () { if (drawn() && blank()) show("blank"); }, 30000);
})();
