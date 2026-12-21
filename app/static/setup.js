// Show the key fields only for a real provider, and fill in that provider's default model.
const form = document.getElementById("setup");
const model = document.getElementById("model");
const key = document.getElementById("api_key");
function refresh(changed) {
  const r = form.querySelector("input[name=provider]:checked");
  const none = !r || r.value === "none";
  document.getElementById("keyfields").hidden = none;
  document.getElementById("nokey").hidden = !none;
  if (r && changed) { model.value = r.dataset.model; key.value = ""; key.placeholder = r.dataset.hint; }
}
form.querySelectorAll("input[name=provider]").forEach(el => el.addEventListener("change", () => refresh(true)));
refresh(false);
