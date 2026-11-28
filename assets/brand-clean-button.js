/* Кнопка «Повторно убрать название» в разделе «Без логотипа».
   Токен читается из localStorage (тот же ключ, что «GitHub ключ») и уходит
   только в api.github.com. В коде сайта токена нет. */
(function () {
  const TOKEN_KEY = "almaly_hub_gh_token";
  const STATE_KEY = "almaly_brand_clean_run";
  const DB_NAME = "almaly_media_hub_v1";
  const REPO = "Unus777/almaly-media-hub";
  const BRANCH = "gh-pages";
  const WORKFLOW = "strip-brand.yml";

  const state = loadState();

  function loadState() {
    try {
      return JSON.parse(sessionStorage.getItem(STATE_KEY) || "") || idleState();
    } catch {
      return idleState();
    }
  }

  function idleState() {
    return { phase: "idle", art: "", requestId: "", message: "", all: false };
  }

  function saveState() {
    if (state.phase === "idle" || state.phase === "done" || state.phase === "error") {
      sessionStorage.removeItem(STATE_KEY);
      return;
    }
    sessionStorage.setItem(STATE_KEY, JSON.stringify(state));
  }

  function token() {
    try {
      return (localStorage.getItem(TOKEN_KEY) || "").trim();
    } catch {
      return "";
    }
  }

  function setToken(value) {
    const next = value.trim();
    if (next) localStorage.setItem(TOKEN_KEY, next);
    else localStorage.removeItem(TOKEN_KEY);
  }

  function currentArt() {
    const match = location.hash.match(/^#\/model\/(.+)$/);
    return match ? decodeURIComponent(match[1]).trim().toUpperCase() : "";
  }

  function phaseLabel() {
    if (state.phase === "uploading") return "Отправляю кадры…";
    if (state.phase === "queued") return "В очереди";
    if (state.phase === "running") return "Идёт очистка…";
    if (state.phase === "done") return "Готово";
    if (state.phase === "error") return "Ошибка";
    return state.all ? "Пересканировать все" : "Повторно убрать название";
  }

  async function gh(path, options) {
    const key = token();
    if (!key) throw new Error("Сначала сохраните GitHub ключ. Он хранится только в этом браузере.");
    const response = await fetch(`https://api.github.com/repos/${REPO}${path}`, {
      method: options && options.method ? options.method : "GET",
      headers: {
        Authorization: `Bearer ${key}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Cache-Control": "no-cache",
        ...(options && options.body ? { "Content-Type": "application/json" } : {}),
      },
      body: options && options.body ? JSON.stringify(options.body) : undefined,
    });
    if (response.status === 204) return null;
    const text = await response.text();
    const data = text ? JSON.parse(text) : null;
    if (!response.ok) {
      if (response.status === 401) {
        throw new Error("Ключ недействителен. Вставьте новый в «GitHub ключ» или в форму под кнопкой.");
      }
      if (response.status === 403) {
        throw new Error(
          "Ключу не хватает прав. Нужны Contents: Read and write и Actions: Read and write на Unus777/almaly-media-hub."
        );
      }
      const message = data && data.message ? data.message : response.status;
      throw new Error(`GitHub: ${message}`);
    }
    return data;
  }

  function openDb() {
    return new Promise((resolve, reject) => {
      const request = indexedDB.open(DB_NAME);
      request.onerror = () => reject(request.error);
      request.onsuccess = () => resolve(request.result);
    });
  }

  function storeRequest(store, mode, key) {
    return new Promise((resolve, reject) => {
      const request = key === undefined ? store[mode]() : store[mode](key);
      request.onerror = () => reject(request.error);
      request.onsuccess = () => resolve(request.result);
    });
  }

  function namedPhotoId(photo, position) {
  const fromName = stemOf(photo.filename || photo.original_filename || "");
  if (/^[A-Za-z0-9_-]{1,40}$/.test(fromName)) return fromName;
  return String(position).padStart(2, "0");
}

function stemOf(value) {
    const name = String(value || "").split("?")[0].split("/").pop() || "";
    return name.replace(/_t\.jpg$/i, "").replace(/\.jpg$/i, "");
  }

  function repoFile(url) {
    try {
      const parts = new URL(url, location.href).pathname.split("/");
      const at = parts.lastIndexOf("clean");
      if (at >= 0) return parts.slice(at).join("/");
    } catch {
      /* относительный адрес без базы */
    }
    return "";
  }

  async function photosForArt(art) {
    const db = await openDb();
    const model = await storeRequest(db.transaction("models").objectStore("models"), "get", art);
    if (!model) throw new Error(`Модель ${art} не найдена в базе браузера.`);
    let photos = model.clean_photos || [];
    let takenFrom = "clean";
    if (!photos.length) {
      photos = model.branded_photos || [];
      takenFrom = "branded";
    }
    if (!photos.length) {
      throw new Error("В «Без логотипа» и «С логотипом» нет кадров. Сначала загрузите фото.");
    }
    return { model, photos, takenFrom };
  }

  async function blobBase64(blob) {
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(blob);
    });
    return dataUrl.split(",")[1] || "";
  }

  async function buildManifest(art, model, photos, takenFrom) {
    const db = await openDb();
    const manifestPhotos = [];
    const uploads = [];
    for (let index = 0; index < photos.length; index += 1) {
      const photo = photos[index];
      const position = index + 1;
      const tag = photo.tag || (position === 1 ? "cover" : "interior");
      const raw = photo.seedUrl || photo.url || "";
      if (photo.blobKey || String(raw).startsWith("blob:")) {
        const stored = await storeRequest(db.transaction("blobs").objectStore("blobs"), "get", photo.blobKey);
        if (!stored || !stored.workBlob) throw new Error(`Не удалось прочитать кадр ${position} из браузера.`);
        const photoId = namedPhotoId(photo, position);
        const file = `inbox/${art}/${photoId}.jpg`;
        uploads.push({ path: file, content: await blobBase64(stored.workBlob) });
        manifestPhotos.push({ position, photo_id: photoId, file, tag });
        continue;
      }
      const file = repoFile(raw);
      if (file) {
        manifestPhotos.push({ position, photo_id: stemOf(file) || String(position).padStart(2, "0"), file, tag });
        continue;
      }
      if (String(raw).startsWith("https://")) {
        const clean = String(raw).split("?")[0];
        manifestPhotos.push({ position, photo_id: stemOf(clean) || String(position).padStart(2, "0"), url: clean, tag });
      }
    }
    if (!manifestPhotos.length) throw new Error("Не нашёл адресов кадров, которые можно очистить.");
    return {
      manifest: {
        art,
        name: model.name || art,
        format: model.format || "",
        surface: model.surface || "",
        packing: model.packing || "",
        pallet: model.pallet || "",
        source: takenFrom,
        photos: manifestPhotos,
      },
      uploads,
    };
  }

  function movedBranch(error) {
    return /not a fast forward|fast-forward|update is not/i.test(String(error && error.message));
  }

  function readableError(error) {
    const text = error instanceof Error ? error.message : "Не удалось запустить очистку.";
    if (movedBranch(error)) {
      return "Ветка сайта обновилась во время отправки. Дождитесь окончания очистки в Actions и нажмите ещё раз.";
    }
    return text;
  }

  async function pushNewFrames(art, uploads) {
    const treeItems = [];
    for (const file of uploads) {
      const blob = await gh("/git/blobs", {
        method: "POST",
        body: { content: file.content, encoding: "base64" },
      });
      treeItems.push({ path: file.path, mode: "100644", type: "blob", sha: blob.sha });
    }
    for (let attempt = 1; attempt <= 5; attempt += 1) {
      const ref = await gh(`/git/ref/heads/${BRANCH}`);
      const parent = ref.object.sha;
      const commit = await gh(`/git/commits/${parent}`);
      const tree = await gh("/git/trees", {
        method: "POST",
        body: { base_tree: commit.tree.sha, tree: treeItems },
      });
      const next = await gh("/git/commits", {
        method: "POST",
        body: {
          message: `Кадры на повторную очистку ${art}`,
          tree: tree.sha,
          parents: [parent],
        },
      });
      try {
        await gh(`/git/refs/heads/${BRANCH}`, { method: "PATCH", body: { sha: next.sha } });
        return;
      } catch (error) {
        if (!movedBranch(error) || attempt === 5) break;
        state.message = `Ветка сайта обновилась, отправляю новые кадры ещё раз (${attempt}/5).`;
        saveState();
        paint();
        await sleep(700 * attempt);
      }
    }
    throw new Error(
      "Не удалось отправить новые кадры: ветка сайта всё время обновлялась. Дождитесь окончания очистки в Actions и нажмите ещё раз."
    );
  }

  async function dispatch(arts, requestId, manifest) {
    await gh(`/actions/workflows/${WORKFLOW}/dispatches`, {
      method: "POST",
      body: {
        ref: BRANCH,
        inputs: { arts, request_id: requestId, manifest: manifest || "" },
      },
    });
  }

  async function findRun(requestId) {
    const data = await gh(`/actions/workflows/${WORKFLOW}/runs?per_page=15`);
    return (data.workflow_runs || []).find((run) => {
      const title = `${run.name || ""} ${run.display_title || ""}`;
      return title.includes(requestId);
    });
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function readSeed(headSha) {
    const commit = await gh(`/git/commits/${headSha}`);
    const tree = await gh(`/git/trees/${commit.tree.sha}`);
    const entry = (tree.tree || []).find((item) => item.path === "seed-catalog.json");
    if (!entry) throw new Error("В коммите нет seed-catalog.json");
    const blob = await gh(`/git/blobs/${entry.sha}`);
    const binary = atob(blob.content.replace(/\n/g, ""));
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
    return JSON.parse(new TextDecoder().decode(bytes));
  }

  function publicUrl(url, sha) {
    const base = String(url || "");
    if (!base || base.startsWith("http")) return base;
    const stamp = sha ? sha.slice(0, 12) : String(Date.now());
    return `${base}${base.includes("?") ? "&" : "?"}v=${stamp}`;
  }

  function toCleanPhoto(art, photo, index, now) {
    const position = index + 1;
    return {
      id: String(photo.id || `clean-${art}-${String(position).padStart(2, "0")}`),
      art,
      variant: "clean",
      position,
      is_cover: position === 1,
      tag: photo.tag || (position === 1 ? "cover" : "interior"),
      filename: `${String(position).padStart(2, "0")}.jpg`,
      thumb_filename: `${String(position).padStart(2, "0")}_t.jpg`,
      original_filename: `${String(photo.sha256 || "").slice(0, 16)}.jpg`,
      source_origin: "brand-clean",
      width: 0,
      height: 0,
      size_bytes: Number(photo.size_bytes || 0),
      sha256: String(photo.sha256 || ""),
      edited: false,
      url: publicUrl(photo.url, photo.sha256),
      thumb_url: publicUrl(photo.thumb_url || photo.url, photo.sha256),
      original_url: publicUrl(photo.url, photo.sha256),
      seedUrl: String(photo.url || ""),
      seedThumbUrl: String(photo.thumb_url || photo.url || ""),
      created_at: now,
      updated_at: now,
    };
  }

  async function resultSha(run) {
    const commits = await gh(`/commits?sha=${BRANCH}&per_page=10`);
    const started = run.run_started_at || run.created_at || "";
    const hit = (commits || []).find((commit) => {
      const message = String((commit.commit && commit.commit.message) || "");
      const date = String((commit.commit && commit.commit.committer && commit.commit.committer.date) || "");
      return message.includes("[brand-clean]") && (!started || date >= started);
    });
    return (hit && hit.sha) || run.head_sha;
  }

  async function refreshModels(headSha, onlyArt) {
    const seed = await readSeed(headSha);
    const db = await openDb();
    const now = new Date().toISOString();
    for (const entry of seed.models || []) {
      if (onlyArt && entry.art !== onlyArt) continue;
      await new Promise((resolve, reject) => {
        const tx = db.transaction("models", "readwrite");
        const store = tx.objectStore("models");
        const request = store.get(entry.art);
        request.onerror = () => reject(request.error);
        request.onsuccess = () => {
          const model = request.result;
          if (model) {
            model.clean_photos = (entry.clean_photos || []).map((photo, index) =>
              toCleanPhoto(entry.art, photo, index, now)
            );
            model.updated_at = now;
            store.put(model);
          }
          tx.oncomplete = () => resolve();
          tx.onerror = () => reject(tx.error);
        };
      });
    }
  }

  function paint() {
    const busy = state.phase === "uploading" || state.phase === "queued" || state.phase === "running";
    document.querySelectorAll("[data-brand-clean-button]").forEach((button) => {
      const mine = button.dataset.scope === "all" ? state.all : button.dataset.art === state.art && !state.all;
      button.disabled = busy;
      button.style.opacity = busy ? "0.7" : "1";
      const idle = button.dataset.scope === "all" ? "Пересканировать все" : "Повторно убрать название";
      const active = state.phase === "uploading" || state.phase === "queued" || state.phase === "running" || state.phase === "done";
      button.textContent = mine && active ? phaseLabel() : idle;
    });
    document.querySelectorAll("[data-brand-clean-status]").forEach((node) => {
      const mine = node.dataset.scope === "all" ? state.all : node.dataset.art === state.art && !state.all;
      node.textContent = mine ? state.message || "" : "";
      node.style.color = mine && state.phase === "error" ? "#b91c1c" : "#57534e";
    });
  }

  async function watch() {
    const started = Date.now();
    while (state.phase === "queued" || state.phase === "running") {
      const run = await findRun(state.requestId);
      if (!run) {
        if (Date.now() - started > 120000) throw new Error("Запуск не появился в Actions. Проверьте права ключа.");
        state.phase = "queued";
        state.message = "Жду появления запуска в GitHub Actions.";
      } else if (run.status === "completed") {
        if (run.conclusion !== "success") {
          throw new Error(`Очистка завершилась со статусом «${run.conclusion}».`);
        }
        state.phase = "done";
        state.message = "Готово. Обновляю кадры «Без логотипа».";
        saveState();
        paint();
        await refreshModels(await resultSha(run), state.all ? "" : state.art);
        state.message = "Готово. Кадры обновлены.";
        saveState();
        paint();
        location.reload();
        return;
      } else {
        state.phase = run.status === "queued" || run.status === "waiting" || run.status === "pending" ? "queued" : "running";
        state.message = state.phase === "queued"
          ? "В очереди. Сейчас идёт другая очистка — эта начнётся после неё и не затрёт её кадры."
          : "Идёт очистка названия. Одна модель занимает несколько минут.";
      }
      saveState();
      paint();
      await sleep(8000);
    }
  }

  async function start(art, all) {
    if (state.phase === "uploading" || state.phase === "queued" || state.phase === "running") return;
    if (!all && !/^[A-Za-z0-9_-]{1,40}$/.test(art || "")) {
      state.phase = "error";
      state.message = "Артикул содержит недопустимые символы.";
      state.art = art || "";
      paint();
      return;
    }
    state.phase = "uploading";
    state.art = art || "";
    state.all = all;
    state.requestId = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    state.message = all ? "Запускаю очистку всего каталога." : "Собираю кадры этого артикула.";
    saveState();
    paint();
    try {
      let manifestJson = "";
      if (!all) {
        const { model, photos, takenFrom } = await photosForArt(art);
        if (takenFrom === "branded") {
          state.message = "В «Без логотипа» пусто. Беру кадры из «С логотипом».";
          paint();
        }
        const built = await buildManifest(art, model, photos, takenFrom);
        if (built.uploads.length) {
          state.message = "Отправляю новые кадры, которых ещё нет на сайте.";
          saveState();
          paint();
          const manifestFile = `inbox/${art}/manifest.json`;
          built.uploads.push({
            path: manifestFile,
            content: btoa(unescape(encodeURIComponent(JSON.stringify(built.manifest)))),
          });
          await pushNewFrames(art, built.uploads);
        } else {
          manifestJson = JSON.stringify(built.manifest);
          state.message = "Список кадров уходит вместе с запуском, отдельный коммит не нужен.";
          paint();
        }
      }
      state.phase = "queued";
      state.message = "Запуск в очереди. Если очистка уже идёт, эта подождёт её.";
      saveState();
      paint();
      await dispatch(all ? "" : art, state.requestId, manifestJson);
      await watch();
    } catch (error) {
      state.phase = "error";
      state.message = readableError(error);
      saveState();
      paint();
    }
  }

  function helpText() {
    return [
      "Один раз создайте ключ GitHub: Settings → Developer settings → Fine-grained personal access token.",
      "Репозиторий только Unus777/almaly-media-hub. Права: Contents — Read and write, Actions — Read and write.",
      "Вставьте ключ в «GitHub ключ» в шапке или в форму ниже. Он остаётся в localStorage этого браузера и в сайт не вшивается. Классический токен тоже подходит, если у него есть права repo и workflow.",
      "Кнопка ещё раз проходит кадры раздела «Без логотипа» и стирает Алмалы / Almaly. Если раздел пуст, берутся кадры «С логотипом».",
      "Статус: в очереди, идёт очистка, готово. Если уже идёт другая очистка, новая ждёт её и не затирает кадры. После готовности раздел обновляется сам.",
      "«Пересканировать все» в шапке проходит весь каталог и занимает заметно дольше.",
    ].join(" ");
  }

  function tokenForm() {
    const form = document.createElement("form");
    form.dataset.brandCleanForm = "1";
    form.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;align-items:center;";
    const input = document.createElement("input");
    input.type = "password";
    input.autocomplete = "off";
    input.placeholder = "github_pat_…";
    input.value = token();
    input.style.cssText =
      "width:180px;padding:6px 8px;border:1px solid #e7e5e4;border-radius:10px;font:12px/1.2 ui-monospace,monospace;";
    const save = document.createElement("button");
    save.type = "submit";
    save.textContent = "Сохранить ключ";
    save.style.cssText =
      "padding:6px 10px;border-radius:10px;border:1px solid #d6d3d1;background:#fff;font:600 12px/1.2 Inter,sans-serif;cursor:pointer;";
    form.append(input, save);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      setToken(input.value);
      state.message = input.value.trim() ? "Ключ сохранён в браузере." : "Ключ удалён из браузера.";
      state.phase = "idle";
      paint();
    });
    return form;
  }

  function makeButton(scope, art) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.brandCleanButton = "1";
    button.dataset.scope = scope;
    if (art) button.dataset.art = art;
    button.style.cssText =
      "padding:6px 12px;border-radius:12px;border:1px solid #a7f3d0;background:#ecfdf5;color:#065f46;font:600 12px/1.2 Inter,sans-serif;cursor:pointer;";
    button.addEventListener("click", () => {
      if (!token()) {
        state.phase = "error";
        state.message = "Нужен GitHub ключ с правом запуска Actions. Форма под кнопкой.";
        state.art = art || "";
        state.all = scope === "all";
        paint();
        return;
      }
      start(scope === "all" ? "" : art || currentArt(), scope === "all");
    });
    return button;
  }

  function mountModel() {
    const art = currentArt();
    if (!art) return;
    document.querySelectorAll("h2").forEach((heading) => {
      if (heading.textContent.trim() !== "Без логотипа") return;
      const section = heading.closest("section");
      if (!section || section.querySelector("[data-brand-clean-slot]")) return;
      const actions = Array.from(section.querySelectorAll("div")).find(
        (node) => node.className.includes("flex-wrap") && !node.className.includes("bg-gradient")
      );
      const button = makeButton("model", art);
      const slot = document.createElement("div");
      slot.dataset.brandCleanSlot = "1";
      slot.style.cssText = "padding:10px 16px 0;display:flex;flex-direction:column;gap:6px;align-items:flex-start;max-width:640px;";
      const status = document.createElement("p");
      status.dataset.brandCleanStatus = "1";
      status.dataset.art = art;
      status.style.cssText = "margin:0;font:12px/1.4 Inter,sans-serif;color:#57534e;";
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Как пользоваться";
      summary.style.cssText = "cursor:pointer;font:12px/1.4 Inter,sans-serif;color:#57534e;";
      const text = document.createElement("p");
      text.textContent = helpText();
      text.style.cssText = "margin:6px 0 0;font:12px/1.45 Inter,sans-serif;color:#44403c;";
      details.append(summary, text, tokenForm());
      slot.append(status, details);
      if (actions && actions.parentElement && actions.parentElement.contains(heading)) {
        actions.prepend(button);
        actions.parentElement.insertAdjacentElement("afterend", slot);
      } else {
        slot.prepend(button);
        heading.parentElement.append(slot);
      }
    });
    paint();
  }

  function mountGlobal() {
    const host = Array.from(document.querySelectorAll("button")).find((button) =>
      (button.textContent || "").includes("GitHub")
    );
    const bar = host && host.parentElement;
    if (!bar || bar.querySelector("[data-brand-clean-global]")) return;
    const button = makeButton("all", "");
    button.dataset.brandCleanGlobal = "1";
    const status = document.createElement("span");
    status.dataset.brandCleanStatus = "1";
    status.dataset.scope = "all";
    status.dataset.brandCleanGlobal = "1";
    status.style.cssText = "max-width:180px;font:11px/1.2 Inter,sans-serif;color:#57534e;";
    bar.insertBefore(button, host);
    bar.insertBefore(status, host);
    paint();
  }

  function mount() {
    mountModel();
    mountGlobal();
  }

  let applying = false;
  function apply() {
    if (applying) return;
    applying = true;
    observer.disconnect();
    try {
      mount();
    } finally {
      applying = false;
      observer.observe(document.documentElement, { childList: true, subtree: true });
    }
  }

  const observer = new MutationObserver(() => apply());
  window.addEventListener("hashchange", () => {
    document.querySelectorAll("[data-brand-clean-slot], [data-brand-clean-button][data-scope='model']").forEach((node) => node.remove());
    apply();
  });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", apply);
  else apply();
  if (state.phase === "queued" || state.phase === "running" || state.phase === "uploading") {
    state.phase = "queued";
    watch().catch((error) => {
      state.phase = "error";
      state.message = readableError(error);
      saveState();
      paint();
    });
  }
})();
