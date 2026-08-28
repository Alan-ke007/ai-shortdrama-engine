const app = {
  state: null,
  selectedShotId: null,
  dirty: false,
};

const $ = (selector, root = document) => root.querySelector(selector);
const $all = (selector, root = document) => [...root.querySelectorAll(selector)];

function setSaveState(message, kind = "") {
  const element = $("#save-state");
  element.textContent = message;
  element.dataset.kind = kind;
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "操作没有完成");
  return data;
}

function markDirty() {
  app.dirty = true;
  setSaveState("有未保存修改", "dirty");
}

function selectedShot() {
  return app.state.shots.find((shot) => shot.id === app.selectedShotId) || null;
}

function profilesOptions(selected) {
  return app.state.model_profiles.map((profile) => `<option value="${escapeHtml(profile)}" ${profile === selected ? "selected" : ""}>${escapeHtml(profile)}</option>`).join("");
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[char]));
}

function renderProject() {
  const project = app.state.project;
  $("#project-name").textContent = project.name;
  $("#project-meta").textContent = `${project.aspect_ratio || "9:16"} / ${project.style || "未设置风格"}`;
  $("#input-project-name").value = project.name || "";
  $("#input-aspect").value = project.aspect_ratio || "9:16";
  $("#input-language").value = project.language || "zh";
  $("#input-style").value = project.style || "";
  $("#input-profile").innerHTML = profilesOptions(project.model_profile);
  $("#input-title").value = app.state.script.title || "";
  $("#input-premise").value = app.state.script.premise || "";
  $("#input-outline").value = app.state.script.outline || "";
}

function renderCharacters() {
  const list = $("#characters-list");
  list.innerHTML = "";
  const template = $("#character-template");
  app.state.characters.forEach((character) => {
    const node = template.content.cloneNode(true);
    $(".character-name", node).textContent = character.name || character.id;
    $(".character-role", node).textContent = character.role || "角色";
    const nameInput = $(".character-name-input", node);
    const roleInput = $(".character-role-input", node);
    const appearanceInput = $(".character-appearance-input", node);
    nameInput.value = character.name || "";
    roleInput.value = character.role || "";
    appearanceInput.value = character.appearance || "";
    nameInput.addEventListener("input", () => { character.name = nameInput.value; markDirty(); });
    roleInput.addEventListener("input", () => { character.role = roleInput.value; markDirty(); });
    appearanceInput.addEventListener("input", () => { character.appearance = appearanceInput.value; markDirty(); });
    const lock = $(".character-lock", node);
    lock.checked = Boolean(character.locked_reference);
    lock.addEventListener("change", () => { character.locked_reference = lock.checked; markDirty(); });
    list.append(node);
  });
}

function renderShots() {
  const list = $("#shot-list");
  list.innerHTML = "";
  app.state.shots.forEach((shot) => {
    const button = document.createElement("button");
    button.className = `shot ${shot.id === app.selectedShotId ? "selected" : ""}`;
    button.innerHTML = `
      <span class="shot-id">${escapeHtml(shot.episode || "EP")}.${escapeHtml(shot.id)}</span>
      <span class="shot-main"><strong>${escapeHtml(shot.scene || "未命名场景")}</strong><span>${escapeHtml(shot.action || "待补充画面动作")}</span></span>
      <span class="shot-side">${escapeHtml(String(shot.duration_sec || 5))} 秒<br><span class="badge ${escapeHtml(shot.status || "draft")}">${statusText(shot.status)}</span></span>`;
    button.addEventListener("click", () => { app.selectedShotId = shot.id; renderShots(); renderEditor(); });
    list.append(button);
  });
}

function statusText(status) {
  return { draft: "草稿", ready: "待生成", needs_review: "待审阅", approved: "已通过" }[status] || "草稿";
}

function renderEditor() {
  const shot = selectedShot();
  $("#empty-selection").hidden = Boolean(shot);
  $("#shot-editor").hidden = !shot;
  if (!shot) return;
  $("#selected-shot-eyebrow").textContent = `${shot.episode || "EP"} / ${shot.id}`;
  $("#selected-shot-title").textContent = shot.scene || "未命名场景";
  $("#input-shot-status").value = shot.status || "draft";
  $("#input-review-state").value = shot.review_state || "unreviewed";
  $("#input-scene").value = shot.scene || "";
  $("#input-action").value = shot.action || "";
  $("#input-dialogue").value = shot.dialogue || "";
  $("#input-emotion").value = shot.emotion || "";
  $("#input-duration").value = shot.duration_sec || 5;
  $("#input-shot-type").value = shot.shot_type || "medium_shot";
  $("#input-output-type").value = shot.output_type || "video";
  $("#input-shot-profile").innerHTML = profilesOptions(shot.model_profile || app.state.project.model_profile);
  $("#input-reference-lock").checked = Boolean(shot.reference_locked);
  const characterPicker = $("#shot-character-picker");
  characterPicker.innerHTML = app.state.characters.map((character) => `<label><input type="checkbox" value="${escapeHtml(character.id)}" ${shot.characters.includes(character.id) ? "checked" : ""}>${escapeHtml(character.name || character.id)}</label>`).join("");
  $all("#shot-character-picker input").forEach((input) => input.addEventListener("change", () => {
    shot.characters = $all("#shot-character-picker input:checked").map((item) => item.value);
    markDirty();
  }));
  $("#queue-video").disabled = shot.output_type !== "video";
  renderAssets(shot);
}

function assetUrl(version) {
  return version.path ? `/${version.path.replace(/^\/+/, "")}` : "";
}

function renderAssets(shot) {
  const versions = app.state.asset_versions.filter((version) => version.shot_id === shot.id);
  const container = $("#asset-versions");
  if (!versions.length) {
    container.innerHTML = '<div class="asset-empty">还没有可审核的结果版本</div>';
    return;
  }
  container.innerHTML = versions.map((version) => {
    const selected = shot.selected_asset_version === version.id;
    const preview = version.kind === "video"
      ? `<video muted preload="metadata" src="${escapeHtml(assetUrl(version))}"></video>`
      : `<img src="${escapeHtml(assetUrl(version))}" alt="${escapeHtml(version.id)}">`;
    const action = version.kind === "image"
      ? `<button class="button select-asset" data-version-id="${escapeHtml(version.id)}" ${selected ? "disabled" : ""}>${selected ? "当前参考" : "用作参考"}</button>`
      : "";
    return `<article class="asset-version ${selected ? "selected" : ""}"><div class="asset-preview">${preview}</div><div class="asset-info"><strong>${escapeHtml(version.stage === "video" ? "视频版本" : "关键帧版本")}</strong><small>${escapeHtml(version.model_profile || "默认模型")}</small><small>${escapeHtml(version.created_at || "")}</small>${action}</div></article>`;
  }).join("");
  $all(".select-asset", container).forEach((button) => button.addEventListener("click", () => selectAsset(button.dataset.versionId)));
}

function renderReview() {
  $("#queue-count").textContent = app.state.queue_count || 0;
  const notes = $("#notes-list");
  notes.innerHTML = app.state.review_notes.slice(0, 6).map((note) => `<article class="note">${escapeHtml(note.text)}<small>${escapeHtml(note.shot_id || "项目反馈")} / ${escapeHtml(note.created_at || "刚刚")}</small></article>`).join("") || "";
  const jobs = $("#jobs-list");
  jobs.innerHTML = app.state.render_jobs.slice(0, 5).map((job) => `<article class="job">${escapeHtml(job.shot_id)} ${escapeHtml(job.stage)}<small>${escapeHtml(job.status)} / ${escapeHtml(job.model_profile || "默认模型")}</small></article>`).join("") || "";
}

function render() { renderProject(); renderCharacters(); renderShots(); renderEditor(); renderReview(); }

function bindInput(selector, apply) {
  $(selector).addEventListener("input", (event) => { apply(event.target.value); markDirty(); });
  $(selector).addEventListener("change", (event) => { apply(event.target.value); markDirty(); });
}

function bindControls() {
  bindInput("#input-project-name", (value) => { app.state.project.name = value; });
  bindInput("#input-aspect", (value) => { app.state.project.aspect_ratio = value; });
  bindInput("#input-language", (value) => { app.state.project.language = value; });
  bindInput("#input-style", (value) => { app.state.project.style = value; });
  bindInput("#input-profile", (value) => { app.state.project.model_profile = value; });
  bindInput("#input-title", (value) => { app.state.script.title = value; });
  bindInput("#input-premise", (value) => { app.state.script.premise = value; });
  bindInput("#input-outline", (value) => { app.state.script.outline = value; });
  bindInput("#input-shot-status", (value) => { if (selectedShot()) selectedShot().status = value; });
  bindInput("#input-review-state", (value) => { if (selectedShot()) selectedShot().review_state = value; });
  bindInput("#input-scene", (value) => { if (selectedShot()) selectedShot().scene = value; });
  bindInput("#input-action", (value) => { if (selectedShot()) selectedShot().action = value; });
  bindInput("#input-dialogue", (value) => { if (selectedShot()) selectedShot().dialogue = value; });
  bindInput("#input-emotion", (value) => { if (selectedShot()) selectedShot().emotion = value; });
  bindInput("#input-duration", (value) => { if (selectedShot()) selectedShot().duration_sec = Number(value) || 5; });
  bindInput("#input-shot-type", (value) => { if (selectedShot()) selectedShot().shot_type = value; });
  bindInput("#input-output-type", (value) => { if (selectedShot()) { selectedShot().output_type = value; renderEditor(); } });
  bindInput("#input-shot-profile", (value) => { if (selectedShot()) selectedShot().model_profile = value; });
  $("#input-reference-lock").addEventListener("change", (event) => { if (selectedShot()) selectedShot().reference_locked = event.target.checked; markDirty(); });
  $("#save-button").addEventListener("click", () => save());
  $("#add-shot").addEventListener("click", addShot);
  $("#add-character").addEventListener("click", addCharacter);
  $("#delete-shot").addEventListener("click", deleteShot);
  $("#add-note").addEventListener("click", addNote);
  $("#queue-keyframe").addEventListener("click", () => queue("keyframe"));
  $("#queue-video").addEventListener("click", () => queue("video"));
  $("#refresh-results").addEventListener("click", refreshResults);
}

async function save(silent = false) {
  try {
    setSaveState("保存中");
    const saved = await request("/api/workspace", { method: "PUT", body: JSON.stringify(app.state) });
    app.state = { ...saved, model_profiles: app.state.model_profiles, queue_count: app.state.queue_count };
    app.dirty = false;
    setSaveState("已保存", "saved");
    if (!silent) render();
    return true;
  } catch (error) {
    setSaveState(error.message, "error");
    return false;
  }
}

function addShot() {
  const number = app.state.shots.length + 1;
  const id = `s${String(number).padStart(2, "0")}`;
  app.state.shots.push({ id, episode: "ep01", scene: "新场景", characters: [], duration_sec: 5, action: "", emotion: "", shot_type: "medium_shot", output_type: "video", model_profile: app.state.project.model_profile, reference_assets: [], status: "draft", review_state: "unreviewed", reference_locked: false });
  app.selectedShotId = id;
  markDirty(); renderShots(); renderEditor();
}

function addCharacter() {
  const id = `character_${app.state.characters.length + 1}`;
  app.state.characters.push({ id, name: "新角色", role: "supporting", appearance: "待补充形象描述", constraints: [], locked_reference: false });
  markDirty(); renderCharacters();
}

function deleteShot() {
  const shot = selectedShot();
  if (!shot || !confirm(`删除 ${shot.id}？`)) return;
  app.state.shots = app.state.shots.filter((item) => item.id !== shot.id);
  app.selectedShotId = app.state.shots[0]?.id || null;
  markDirty(); renderShots(); renderEditor();
}

function addNote() {
  const text = $("#new-note").value.trim();
  if (!text) return;
  const shot = selectedShot();
  app.state.review_notes.unshift({ id: `note-${Date.now()}`, shot_id: shot?.id || null, text, created_at: new Date().toLocaleString("zh-CN") });
  if (shot) { shot.review_state = "changes_requested"; shot.status = "needs_review"; }
  $("#new-note").value = "";
  markDirty(); renderReview(); renderEditor(); renderShots();
}

async function queue(stage) {
  const shot = selectedShot();
  if (!shot) return;
  if (!(await save(true))) return;
  try {
    const job = await request(`/api/shots/${encodeURIComponent(shot.id)}/queue`, { method: "POST", body: JSON.stringify({ stage }) });
    app.state.render_jobs.unshift(job);
    app.state.queue_count = (app.state.queue_count || 0) + 1;
    renderReview(); renderShots();
    setSaveState("已加入本地队列", "saved");
  } catch (error) { setSaveState(error.message, "error"); }
}

async function selectAsset(versionId) {
  const shot = selectedShot();
  if (!shot || !(await save(true))) return;
  try {
    const result = await request(`/api/shots/${encodeURIComponent(shot.id)}/assets/select`, { method: "POST", body: JSON.stringify({ version_id: versionId }) });
    shot.selected_asset_version = result.selected_asset_version;
    shot.reference_assets = result.reference_assets;
    shot.reference_locked = true;
    renderEditor();
    setSaveState("已选为视频参考", "saved");
  } catch (error) { setSaveState(error.message, "error"); }
}

async function refreshResults() {
  if (app.dirty) { setSaveState("请先保存修改", "dirty"); return; }
  try {
    const latest = await request("/api/workspace");
    app.state = latest;
    render();
    setSaveState("结果已刷新", "saved");
  } catch (error) { setSaveState(error.message, "error"); }
}

async function start() {
  try {
    app.state = await request("/api/workspace");
    app.selectedShotId = app.state.shots[0]?.id || null;
    bindControls(); render(); setSaveState(`版本 ${app.state.revision} 已载入`, "saved");
  } catch (error) { setSaveState(error.message, "error"); }
}

start();
