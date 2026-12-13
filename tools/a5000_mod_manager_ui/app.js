"use strict";
// a5000 Mod Manager UI: thin client over POST /api/<method>. The session token comes from the
// <meta name="mm-token"> the server injects, or the ?t= query the WebView/URL carries.
const TOKEN = (document.querySelector('meta[name="mm-token"]') || {}).content
  || new URLSearchParams(location.search).get("t") || "";

async function api(method, body) {
  const res = await fetch("/api/" + method, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ModManager-Token": TOKEN },
    body: JSON.stringify(body || {}),
  });
  const json = await res.json();
  if (!json.ok) throw new Error(json.error || "request failed");
  return json.data;
}

let toastTimer;
function toast(msg, ok) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast " + (ok === false ? "bad" : "good");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 4000);
}

function pill(on, text) { return `<span class="pill ${on ? "on" : "off"}">${text}</span>`; }

function renderStatus(s) {
  document.getElementById("panels").classList.remove("hidden");
  document.getElementById("refresh").disabled = false;
  const conn = document.getElementById("conn");
  conn.className = "pill " + (s.connected ? "on" : "off");
  conn.textContent = s.connected ? (s.model || "connected") : "disconnected";
  document.getElementById("status").innerHTML = [
    pill(s.plugin_attached, "a5kusbx " + (s.plugin_attached ? "attached" : "absent")),
    pill(s.exec_available, "EXEC " + (s.exec_available ? "on" : "off")),
    pill(s.sd_mounted, "SD " + (s.sd_mounted ? "mounted" : "—")),
    pill(s.loader_injected, "loader " + (s.loader_injected ? "injected" : "not injected")),
    `<span class="pill ${s.im_pid ? "on" : "off"}">im.elf ${s.im_pid || "?"}</span>`,
  ].join(" ");
  document.getElementById("note").textContent = s.note || "";
  document.getElementById("menu").checked = !!s.menu;
  document.getElementById("apply").checked = !!s.apply;

  const tbody = document.querySelector("#mods tbody");
  tbody.innerHTML = "";
  (s.mods || []).forEach((m) => {
    const tr = document.createElement("tr");
    const name = m.valid ? (m.name || "") : `<span class="bad">invalid: ${m.error || ""}</span>`;
    tr.innerHTML = `<td>${m.filename}</td><td>${name}</td><td>${m.version || ""}</td>`
      + `<td>${m.size || ""}</td><td><button class="rm" data-f="${m.filename}">✕</button></td>`;
    tbody.appendChild(tr);
  });
  document.getElementById("log").textContent = s.log_tail || "";
}

async function refresh() {
  try { renderStatus(await api("status")); }
  catch (e) { toast(e.message, false); }
}

document.getElementById("connect").addEventListener("click", async () => {
  try {
    renderStatus(await api("connect", { socket: document.getElementById("socket").value.trim() }));
    toast("connected", true);
  } catch (e) { toast(e.message, false); }
});
document.getElementById("refresh").addEventListener("click", refresh);

document.querySelectorAll("button[data-api]").forEach((b) =>
  b.addEventListener("click", async () => {
    try { await api(b.dataset.api); toast(b.textContent + " ok", true); refresh(); }
    catch (e) { toast(e.message, false); }
  }));

document.getElementById("menu").addEventListener("change", (e) =>
  api("set_menu", { on: e.target.checked }).then(() => toast("MENU " + (e.target.checked ? "on" : "off"), true)).catch((x) => toast(x.message, false)));
document.getElementById("apply").addEventListener("change", (e) =>
  api("set_apply", { on: e.target.checked }).then(() => toast("APPLY " + (e.target.checked ? "on" : "off"), true)).catch((x) => toast(x.message, false)));

document.getElementById("import").addEventListener("click", () => {
  const f = document.getElementById("modfile").files[0];
  if (!f) { toast("choose a .mod file first", false); return; }
  const reader = new FileReader();
  reader.onload = async () => {
    const b64 = reader.result.split(",")[1];
    try { await api("import_mod", { filename: f.name, base64_data: b64 }); toast("imported " + f.name, true); refresh(); }
    catch (e) { toast(e.message, false); }
  };
  reader.readAsDataURL(f);
});

document.querySelector("#mods tbody").addEventListener("click", async (e) => {
  if (!e.target.classList.contains("rm")) return;
  try { await api("remove_mod", { filename: e.target.dataset.f }); toast("removed", true); refresh(); }
  catch (x) { toast(x.message, false); }
});
