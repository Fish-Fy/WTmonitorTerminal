"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const labels = JSON.parse($("mirror-copy").textContent);
  const label = (key, value) => value === undefined ? labels[key] : labels[key].replace("{0}", () => String(value));
  let image = $("map");
  const stage = $("stage");
  let source, snapshot = {}, newest = 0, loading = false, pending = null, connected = false, generation = 0;
  let lastMessage = 0, lastFrame = 0, lastScene = null, frameTimer, scale = 1, pan = {x: 0, y: 0};
  let rosterSignature = "", hideLeftOverride = null, highlightOverride = null;
  const expandedPlayers = new Set(), collapsedGroups = new Set();
  const pointers = new Map();
  let frameSize = {width: 0, height: 0}, lastFit;
  let view = "mirror", followZoom = 2.7, paused = false, player = null, dragStart = null;
  let zoomTimer, tapStart = null, lastTap = null, lite = false;
  // 镜像沿用旧版铺满，全图首次打开仍能看到整张底图。跟随使用自己的倍率。
  const fits = {mirror: "cover", whole: "contain"};
  let focusMap = false, controlsTimer, tapTimer, hintTimer;
  const topbar = document.querySelector(".topbar"), mapTools = $("map-tools");
  try {
    const saved = JSON.parse(localStorage.getItem("wt.phoneView"));
    lite = saved?.lite === true;
    focusMap = saved?.focusMap === true;
    for (const mode of Object.keys(fits)) {
      if (["cover", "contain"].includes(saved?.fits?.[mode])) fits[mode] = saved.fits[mode];
    }
    if (["mirror", "whole", "follow"].includes(saved?.view)) view = saved.view;
    if (saved?.zoom >= 1 && saved.zoom <= 6) followZoom = Number(saved.zoom);
  } catch (_) { /* 隐私模式允许仅保留当前页面设置。 */ }
  function saveView() {
    try { localStorage.setItem("wt.phoneView", JSON.stringify({view, zoom: followZoom, lite, fits, focusMap})); } catch (_) {}
  }
  const following = () => view === "follow" && !paused;
  function showView() {
    document.body.classList.toggle("cover-map", fits[view] === "cover");
    $("fit").hidden = view === "follow";
    for (const id of ["cover", "contain"]) $(id).setAttribute("aria-pressed", String(id === fits[view]));
    $("hd").setAttribute("aria-pressed", String(!lite));
    $("lite").setAttribute("aria-pressed", String(lite));
    for (const id of ["mirror", "whole", "follow"]) {
      $(id).setAttribute("aria-pressed", String(view === id && !paused));
    }
    $("follow").classList.toggle("paused", paused);
    $("resume-follow").hidden = !paused;
    $("follow").querySelector("span").textContent = label(paused ? "resume" : "follow");
  }
  function chooseView(mode) {
    const switchStream = (view === "mirror") !== (mode === "mirror");
    view = mode;
    paused = false;
    clearGesture();
    $("zoom-level").hidden = true;
    showView();
    saveView();
    if (switchStream) {
      clearImage();
      connect();
    }
    reset();
    updateFrameStatus();
  }
  for (const id of ["mirror", "whole", "follow"]) $(id).onclick = () => chooseView(id);
  $("resume-follow").onclick = () => { if (paused) chooseView("follow"); };
  // 拖图后快速松指，浏览器可能不合成 click。两个恢复入口都支持直接抬指。
  for (const button of [$("resume-follow"), $("follow")]) {
    button.onpointerup = event => {
      if (paused && event.pointerType === "touch" && event.isPrimary &&
          button.contains(document.elementFromPoint(event.clientX, event.clientY))) {
        chooseView("follow");
      }
    };
  }
  showView();
  function fittedImageSize() {
    const width = stage.clientWidth, height = stage.clientHeight;
    const sourceWidth = frameSize.width || snapshot.frame_width || width || 1;
    const sourceHeight = frameSize.height || snapshot.frame_height || height || 1;
    const fit = fits[view] === "cover" ? Math.max : Math.min;
    const ratio = fit(width / sourceWidth, height / sourceHeight);
    return {width: sourceWidth * ratio, height: sourceHeight * ratio};
  }
  function stagePoint(event) {
    const rect = stage.getBoundingClientRect();
    return document.body.classList.contains("landscape-fallback")
      ? {x: event.clientY - rect.top, y: rect.right - event.clientX}
      : {x: event.clientX - rect.left, y: event.clientY - rect.top};
  }
  function transform() {
    const fitted = fittedImageSize();
    if (!fitted.width || !fitted.height) return;
    // 旋转、切换全屏或收起名单时保持当前观察点的地图坐标。
    if (lastFit) {
      pan.x *= fitted.width / lastFit.width;
      pan.y *= fitted.height / lastFit.height;
    }
    lastFit = fitted;
    if (following() && player) {
      scale = followZoom;
      pan.x = (.5 - player[0]) * fitted.width * scale;
      pan.y = (.5 - player[1]) * fitted.height * scale;
    }
    const limit = (size, available) => {
      const excess = size * scale - available;
      return excess > 0 ? excess / 2 + (following() ? 24 : 0) : 0;
    };
    const maxX = limit(fitted.width, stage.clientWidth);
    const maxY = limit(fitted.height, stage.clientHeight);
    pan.x = Math.max(-maxX, Math.min(maxX, pan.x));
    pan.y = Math.max(-maxY, Math.min(maxY, pan.y));
    image.style.width = `${fitted.width}px`;
    image.style.height = `${fitted.height}px`;
    image.style.transform = `translate(-50%,-50%) translate(${pan.x}px,${pan.y}px) scale(${scale})`;
  }
  function reset() { scale = 1; pan = {x: 0, y: 0}; transform(); }
  function showZoom() {
    $("zoom-level").textContent = scale.toFixed(1) + "×";
    $("zoom-level").hidden = false;
    clearTimeout(zoomTimer);
    zoomTimer = setTimeout(() => { $("zoom-level").hidden = true; }, 1200);
  }
  function zoom(factor, point) {
    const old = scale;
    if (following()) {
      followZoom = Math.max(1, Math.min(6, followZoom * factor));
      scale = followZoom;
      transform();
      showZoom();
      return;
    }
    scale = Math.max(1, Math.min(6, scale * factor));
    const x = point ? point.x - stage.clientWidth / 2 : 0;
    const y = point ? point.y - stage.clientHeight / 2 : 0;
    pan = {x: x - (x - pan.x) * scale / old, y: y - (y - pan.y) * scale / old};
    transform();
    showZoom();
  }
  function geometry() {
    const values = [...pointers.values()];
    if (values.length < 2) return {point: values[0], distance: 0};
    return {point: {x: (values[0].x + values[1].x) / 2, y: (values[0].y + values[1].y) / 2},
            distance: Math.hypot(values[0].x - values[1].x, values[0].y - values[1].y)};
  }
  function clearGesture() {
    clearTimeout(tapTimer);
    pointers.clear();
    dragStart = tapStart = lastTap = null;
  }
  const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  stage.addEventListener("pointerdown", event => {
    if (event.target.closest("button") || event.button !== 0) return;
    clearTimeout(tapTimer);
    stage.setPointerCapture(event.pointerId);
    const point = stagePoint(event);
    pointers.set(event.pointerId, point);
    dragStart = pointers.size === 1 ? point : null;
    tapStart = dragStart && {point, time: event.timeStamp};
    if (!tapStart) lastTap = null;
  });
  stage.addEventListener("pointermove", event => {
    if (!pointers.has(event.pointerId)) return;
    const before = geometry();
    pointers.set(event.pointerId, stagePoint(event));
    const after = geometry();
    if (tapStart && distance(after.point, tapStart.point) >= 8) tapStart = lastTap = null;
    if (before.distance && after.distance) zoom(after.distance / before.distance, before.point);
    if (following()) {
      if (pointers.size !== 1 || !dragStart || distance(after.point, dragStart) < 8) return;
      paused = true;
      before.point = dragStart;
      showView();
      updateFrameStatus();
    }
    pan.x += after.point.x - before.point.x; pan.y += after.point.y - before.point.y;
    transform();
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
    stage.addEventListener(name, event => {
      if (!pointers.delete(event.pointerId)) return;
      dragStart = pointers.size === 1 ? geometry().point : null;
      if (name === "pointerup" && tapStart && event.timeStamp - tapStart.time < 280 &&
          distance(stagePoint(event), tapStart.point) < 8) {
        if (lastTap && event.timeStamp - lastTap.time < 340 && distance(lastTap.point, tapStart.point) < 30) {
          const current = following() ? followZoom : scale;
          zoom((current > 1.05 ? 1 : 2.7) / current, tapStart.point);
          lastTap = null;
        } else {
          lastTap = {point: tapStart.point, time: event.timeStamp};
          if (focusMap) tapTimer = setTimeout(() => {
            lastTap = null;
            setControls(topbar.hidden);
          }, 340);
        }
      } else lastTap = null;
      tapStart = null;
      if (following()) saveView();
    });
  }
  stage.addEventListener("wheel", event => {
    event.preventDefault();
    zoom(event.deltaY < 0 ? 1.15 : 1 / 1.15, stagePoint(event));
    if (following()) saveView();
  }, {passive:false});
  $("zoom-in").onclick = () => { zoom(1.3); saveView(); };
  $("zoom-out").onclick = () => { zoom(1 / 1.3); saveView(); };
  $("reset").onclick = () => {
    if (view === "follow") followZoom = 2.7;
    chooseView(view);
  };
  for (const id of ["cover", "contain"]) $(id).onclick = () => {
    if (view === "follow") return;
    fits[view] = id;
    mapTools.open = false;
    clearGesture();
    $("zoom-level").hidden = true;
    showView();
    reset();
    saveView();
  };
  for (const id of ["hd", "lite"]) $(id).onclick = () => {
    mapTools.open = false;
    if (lite === (id === "lite")) return;
    lite = id === "lite";
    showView();
    saveView();
    connect();
  };
  document.addEventListener("click", event => { if (!mapTools.contains(event.target)) mapTools.open = false; });
  function setControls(visible) {
    clearTimeout(controlsTimer);
    $("focus-hint").hidden = true;
    topbar.hidden = focusMap && !visible;
    if (focusMap && visible && !mapTools.open) {
      controlsTimer = setTimeout(() => {
        if (!topbar.querySelector(":focus-visible")) setControls(false);
      }, 4000);
    }
  }
  topbar.addEventListener("click", () => { if (!topbar.hidden) setControls(true); });
  mapTools.addEventListener("toggle", () => { if (!topbar.hidden) setControls(true); });
  document.addEventListener("keydown", event => {
    if (event.key === "Tab" && focusMap) setControls(true);
    if (event.key === "Escape") {
      if (mapTools.open) mapTools.open = false;
      else if (focusMap) toggleFocus();
    }
  });
  function applyFocus() {
    document.body.classList.toggle("focus-map", focusMap);
    $("focus").textContent = label(focusMap ? "leaveFocus" : "focus");
    mapTools.open = false;
    setControls(false);
    clearTimeout(hintTimer);
    if (focusMap) {
      $("focus-hint").hidden = false;
      hintTimer = setTimeout(() => { $("focus-hint").hidden = true; }, 2800);
    }
  }
  function toggleFocus() {
    focusMap = !focusMap;
    applyFocus();
    layout();
    saveView();
  }
  $("focus").onclick = toggleFocus;
  applyFocus();
  const fullscreenButton = $("fullscreen");
  const standalone = window.matchMedia("(display-mode: standalone)").matches || Boolean(navigator.standalone);
  let standaloneLandscape = standalone, fullscreenActive = false, fullscreenBusy = false, orientationEpoch = 0, toastTimer;
  const fullscreenElement = () => document.fullscreenElement || document.webkitFullscreenElement;
  function fullscreenNotice(text) {
    $("fullscreen-notice").textContent = text;
    $("fullscreen-notice").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $("fullscreen-notice").hidden = true; }, 8000);
  }
  function layout() {
    const portrait = window.innerHeight > window.innerWidth;
    const mobile = window.matchMedia("(pointer: coarse)").matches || window.innerWidth <= 820;
    const rotated = fullscreenActive && portrait && mobile;
    document.body.classList.toggle("landscape-fallback", rotated);
    document.body.classList.toggle("landscape", rotated || !portrait);
    const width = rotated ? window.innerHeight : window.innerWidth;
    const height = rotated ? window.innerWidth : window.innerHeight;
    document.body.classList.toggle("wide", !focusMap && width >= 520 && width >= height * 1.55);
    clearGesture();
    requestAnimationFrame(transform);
  }
  async function lockLandscape() {
    const epoch = ++orientationEpoch;
    try {
      if (screen.orientation?.lock) await screen.orientation.lock("landscape");
    } catch (_) { /* 不支持系统锁定时，由横屏页面布局接管。 */ }
    if (epoch === orientationEpoch) layout();
  }
  function syncFullscreen() {
    const native = Boolean(fullscreenElement());
    const active = native || standaloneLandscape;
    document.body.classList.toggle("fullscreen-app", active);
    fullscreenButton.textContent = label(native ? "exitFullscreen" : standalone ? (active ? "exitLandscape" : "landscape") : "fullscreen");
    fullscreenButton.setAttribute("aria-pressed", String(active));
    if (active !== fullscreenActive) {
      fullscreenActive = active;
      if (active) void lockLandscape();
      else {
        orientationEpoch += 1;
        try { screen.orientation?.unlock?.(); } catch (_) { /* 部分浏览器没有方向控制权限。 */ }
      }
    }
    layout();
  }
  fullscreenButton.onclick = async () => {
    if (fullscreenBusy) return;
    if (standalone && !fullscreenElement()) { standaloneLandscape = !standaloneLandscape; syncFullscreen(); return; }
    fullscreenBusy = true;
    try {
      if (fullscreenElement()) {
        const exit = document.exitFullscreen || document.webkitExitFullscreen;
        if (exit) await exit.call(document);
      } else {
        const root = document.documentElement;
        const request = root.requestFullscreen || root.webkitRequestFullscreen;
        if (!request) {
          fullscreenNotice(label("fullscreenUnavailable"));
          return;
        }
        await request.call(root, {navigationUI: "hide"});
      }
      syncFullscreen();
    } catch (_) {
      fullscreenNotice(label("fullscreenRejected"));
    } finally { fullscreenBusy = false; }
  };
  document.addEventListener("fullscreenchange", syncFullscreen);
  document.addEventListener("webkitfullscreenchange", syncFullscreen);
  window.addEventListener("resize", layout);
  screen.orientation?.addEventListener?.("change", layout);
  syncFullscreen();
  new ResizeObserver(transform).observe(stage);
  const rank = {alive: 0, killed: 1, unknown: 2, left: 3};
  const compareNames = (a, b) => {
    const first = a.name.toLocaleLowerCase(), second = b.name.toLocaleLowerCase();
    return first < second ? -1 : first > second ? 1 : 0;
  };
  function text(tag, className, value) {
    const element = document.createElement(tag); element.className = className; element.textContent = value;
    return element;
  }
  const rosterCells = new Map(), scrollAnimations = new WeakMap();
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const scrollObserver = new ResizeObserver(entries => {
    for (const {target} of entries) {
      updateScrollingText(target.classList.contains("scroll-text") ? target.parentElement : target);
    }
  });
  function updateScrollingText(cell) {
    const content = cell.firstElementChild;
    const distance = !reducedMotion.matches && cell.clientWidth > 0
      ? Math.max(0, content.offsetWidth - cell.clientWidth) : 0;
    const current = scrollAnimations.get(cell);
    if (current?.distance === distance) return;
    current?.animation.cancel();
    scrollAnimations.delete(cell);
    if (!distance) return;
    const travel = distance / 52 * 1000, duration = travel + 2000;
    const start = "translateX(0px)", end = `translateX(${-distance}px)`;
    const animation = content.animate([
      {transform: start, offset: 0},
      {transform: start, offset: 1000 / duration},
      {transform: end, offset: (1000 + travel) / duration},
      {transform: end, offset: 1},
    ], {duration, iterations: Infinity});
    scrollAnimations.set(cell, {distance, animation});
  }
  reducedMotion.addEventListener("change", () => {
    for (const {name, vehicle} of rosterCells.values()) {
      updateScrollingText(name);
      updateScrollingText(vehicle);
    }
  });
  function releaseTextCell(cell) {
    if (!cell) return;
    scrollObserver.unobserve(cell);
    scrollObserver.unobserve(cell.firstElementChild);
    scrollAnimations.get(cell)?.animation.cancel();
    scrollAnimations.delete(cell);
  }
  function scrollingCell(tag, className, value, previous) {
    if (previous?.textContent === value) return previous;
    releaseTextCell(previous);
    const cell = text(tag, className, "");
    cell.append(text("span", "scroll-text", value));
    cell.title = value;
    scrollObserver.observe(cell);
    scrollObserver.observe(cell.firstElementChild);
    return cell;
  }
  function playerItem(row, highlight) {
    const item = document.createElement("details");
    item.className = `player ${row.status_key || "unknown"}`;
    item.open = expandedPlayers.has(row.name);
    item.addEventListener("toggle", () => { if (item.open) expandedPlayers.add(row.name); else expandedPlayers.delete(row.name); });
    if (row.is_me) item.classList.add("self");
    if (highlight && !row.is_me && row.killed_me) item.classList.add("killed-me");
    const summary = document.createElement("summary");
    const previous = rosterCells.get(row.name);
    const name = scrollingCell("strong", "player-name", row.name, previous?.name);
    const vehicle = scrollingCell("span", "vehicle", row.vehicle || "?", previous?.vehicle);
    rosterCells.set(row.name, {name, vehicle});
    const status = row.status || label("unknownStatus"), seconds = Number(row.status_time) || 0;
    const timestamp = seconds ? ` ${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(Math.floor(seconds % 60)).padStart(2, "0")}` : "";
    summary.title = `${row.name} · ${status}${timestamp}${row.killed_me ? ` · ${label("killedMe", row.killed_me)}` : ""}`;
    const statusCell = text("span", "status", status);
    if (timestamp) statusCell.append(" ", text("span", "status-time", timestamp.trim()));
    summary.append(name, vehicle, text("span", "kills", row.kills || 0), statusCell);
    const history = document.createElement("div"); history.className = "player-history";
    history.append(text("div", "history-line", `${row.name} · ${status}${timestamp}`));
    for (const entry of row.vehicles || []) {
      const line = document.createElement("div"); line.className = "history-line";
      line.append(text("span", "", entry.vehicle), text("span", "", label("killCount", entry.kills || 0))); history.append(line);
    }
    item.append(summary, history); return item;
  }
  function renderRoster() {
    const root = $("roster"), needle = $("search").value.trim().toLocaleLowerCase();
    const options = snapshot.roster_options || {};
    const hideLeft = hideLeftOverride ?? Boolean(options.hide_left);
    const highlight = highlightOverride ?? Boolean(options.highlight_killers);
    $("hide-left").checked = hideLeft;
    $("highlight-killers").checked = highlight;
    const signature = JSON.stringify([snapshot.roster, options, hideLeft, highlight, needle]);
    if (signature === rosterSignature) return;
    rosterSignature = signature;
    const scrollTop = root.scrollTop;
    root.replaceChildren();
    let total = 0, shown = 0, hiddenLeft = 0;
    for (const side of ["enemy", "friend", "unknown"]) {
      const all = side === "friend" ? [...(snapshot.roster?.friend || []), ...(snapshot.roster?.me || [])] : snapshot.roster?.[side] || [];
      all.sort((a, b) => (rank[a.status_key] ?? 2) - (rank[b.status_key] ?? 2) || b.kills - a.kills || compareNames(a, b));
      total += all.length;
      hiddenLeft += all.filter(row => hideLeft && row.status_key === "left").length;
      const rows = all.filter(row => (!hideLeft || row.status_key !== "left") &&
        `${row.name} ${row.vehicle} ${row.search_text || ""}`.toLocaleLowerCase().includes(needle));
      if (!rows.length) continue;
      shown += rows.length;
      const group = document.createElement("details"); group.className = `group ${side}`;
      group.open = !collapsedGroups.has(side);
      group.addEventListener("toggle", () => { if (group.open) collapsedGroups.delete(side); else collapsedGroups.add(side); });
      group.append(text("summary", "", `${label(side)} (${rows.length})`));
      if (side === "unknown") {
        const statuses = ["alive", "killed", "left", "unknown"].filter(key => rows.some(row => row.status_key === key));
        for (const status of statuses) {
          const members = rows.filter(row => row.status_key === status).sort(compareNames);
          if (statuses.length > 1) group.append(text("div", "status-heading", `${members[0].status} (${members.length})`));
          for (const row of members) group.append(playerItem(row, highlight));
        }
      } else {
        for (const row of rows) group.append(playerItem(row, highlight));
      }
      root.append(group);
    }
    $("count").textContent = label("playerCount", needle || hiddenLeft ? `${shown}/${total}` : total);
    if (hiddenLeft) root.append(text("p", "hidden-count", label("hiddenCount", hiddenLeft)));
    if (!shown) root.append(text("p", "no-results", label(needle ? "noMatch" : total && hiddenLeft === total ? "everyoneLeft" : "waitingRoster")));
    for (const [key, {name, vehicle}] of rosterCells) {
      if (root.contains(name)) continue;
      releaseTextCell(name);
      releaseTextCell(vehicle);
      rosterCells.delete(key);
    }
    root.scrollTop = scrollTop;
  }
  $("search").addEventListener("input", renderRoster);
  $("hide-left").addEventListener("change", event => { hideLeftOverride = event.target.checked; renderRoster(); });
  $("highlight-killers").addEventListener("change", event => { highlightOverride = event.target.checked; renderRoster(); });
  let reconnectTimer, retries = 0, startedAt = 0, lastBattle = null, loadingImage, displayedUrl;
  function connection(ok) {
    connected = ok;
    $("connection").textContent = label(ok ? "connected" : "reconnecting");
    $("connection").className = `badge ${ok ? "connected" : "disconnected"}`;
    document.body.classList.toggle("disconnected-map", !ok);
    $("retry").hidden = ok;
    updateFrameStatus();
  }
  function updateFrameStatus() {
    const delayed = Date.now() - (lastFrame || startedAt) > 5000;
    const key = !connected ? "disconnected" : delayed ? "delayedHold" :
      snapshot.planning ? "planning" : following() && !player ? "waitingPlayer" :
      !lastFrame ? "waitingFrame" : snapshot.stale ? "cached" : "live";
    $("frame-status").textContent = label(key);
    const hint = $("map-hint");
    const text = connected && !delayed && snapshot.map_hint || "";
    if (hint.textContent !== text) hint.textContent = text;
    hint.hidden = !text;
  }
  function cancelFrame() {
    generation += 1;
    newest = 0;
    displayedUrl = null;
    pending = null;
    loading = false;
    clearTimeout(frameTimer);
    if (loadingImage) {
      loadingImage.onload = loadingImage.onerror = null;
      loadingImage.removeAttribute("src");
      loadingImage = null;
    }
  }
  function clearImage() {
    cancelFrame();
    image.hidden = true;
    $("empty").hidden = false;
    player = null;
    lastFrame = 0;
    frameSize = {width: 0, height: 0};
    lastFit = null;
  }
  function loadFrame(frame) {
    const revision = frame.frame_rev;
    if (!revision || revision <= newest || revision < (pending?.frame_rev || 0)) return;
    const overview = view !== "mirror" && frame.has_map;
    if (overview && !frame.overview_rev) return;
    if (!overview && frame.mirror_rev === 0) return;
    const url = overview ? `/overview.jpg?v=${frame.overview_rev}` : `/frame.jpg?v=${frame.mirror_rev ?? revision}`;
    pending = frame;
    if (loading) return;
    function displayFrame() {
      displayedUrl = url;
      lastFrame = Date.now();
      newest = revision;
      player = overview && !frame.stale && !frame.planning ? frame.player : null;
      transform();
      updateFrameStatus();
    }
    if (url === displayedUrl) {
      displayFrame();
      return;
    }
    loading = true;
    const currentGeneration = generation, next = new Image();
    loadingImage = next;
    const failed = () => {
      if (currentGeneration !== generation) return;
      clearTimeout(frameTimer);
      loading = false;
      loadingImage = null;
      next.onload = next.onerror = null;
      next.removeAttribute("src");
      $("frame-status").textContent = label("retrying");
      if (pending.frame_rev > revision) loadFrame(pending);
    };
    frameTimer = setTimeout(failed, 5000);
    next.onload = () => {
      if (currentGeneration !== generation) return;
      clearTimeout(frameTimer);
      next.onload = next.onerror = null;
      loadingImage = null;
      frameSize = {width: next.naturalWidth, height: next.naturalHeight};
      $("app").style.setProperty("--map-ratio", String(frameSize.width / frameSize.height));
      next.id = image.id;
      next.alt = image.alt;
      next.draggable = false;
      image.replaceWith(next);
      image = next;
      $("empty").hidden = true;
      displayFrame();
      loading = false;
      if (pending.frame_rev > revision) loadFrame(pending);
    };
    next.onerror = failed;
    next.src = url;
  }
  function apply(message) {
    lastMessage = Date.now();
    retries = 0;
    if (!connected) connection(true);
    if (message.kind === "snapshot" || message.kind === "frame") {
      const rosterChanged = message.roster !== undefined ||
        message.roster_options?.hide_left !== snapshot.roster_options?.hide_left ||
        message.roster_options?.highlight_killers !== snapshot.roster_options?.highlight_killers;
      message.roster ??= snapshot.roster;
      snapshot = message;
      document.body.classList.toggle("stale-map", Boolean(snapshot.stale));
      if (lastScene !== snapshot.scene || lastBattle !== snapshot.battle_rev) {
        if (lastBattle !== snapshot.battle_rev) expandedPlayers.clear();
        clearGesture();
        lastScene = snapshot.scene;
        lastBattle = snapshot.battle_rev;
        paused = false;
        showView();
        clearImage();
        reset();
      }
      const sceneLabel = snapshot.scene_label || snapshot.scene || label("map");
      $("scene").textContent = sceneLabel;
      $("scene").title = sceneLabel;
      $("mode").hidden = !snapshot.planning;
      updateFrameStatus();
      if (rosterChanged) renderRoster();
      loadFrame(snapshot);
    } else if (message.kind === "reset") {
      clearImage();
      snapshot.map_hint = "";
      updateFrameStatus();
      snapshot.roster = {};
      snapshot.banner = "";
      expandedPlayers.clear();
      renderRoster();
    } else if (message.kind === "threat") { snapshot.banner = message.banner; snapshot.banner_at = message.banner_at; }
    $("threat").textContent = snapshot.banner || "";
    $("threat").hidden = !snapshot.banner || Date.now() / 1000 - (snapshot.banner_at || 0) > 10;
  }
  function disconnect() {
    clearTimeout(reconnectTimer);
    if (source) {
      source.onmessage = source.onerror = null;
      source.close();
      source = null;
    }
    cancelFrame();
  }
  function retry() {
    disconnect();
    connection(false);
    if (!document.hidden) reconnectTimer = setTimeout(connect, Math.min(8000, 800 * 2 ** retries++));
  }
  function connect() {
    disconnect();
    if (document.hidden) return;
    startedAt = lastMessage = Date.now();
    const stream = view === "mirror" ? "/api/stream?compact=1" : "/api/stream?view=map&compact=1";
    source = new EventSource(stream + (lite ? "&quality=lite" : ""));
    source.onmessage = event => {
      try { apply(JSON.parse(event.data)); } catch (error) { console.warn("Invalid mirror message", error); }
    };
    source.onerror = retry;
  }
  $("retry").onclick = connect;
  window.addEventListener("online", connect);
  document.addEventListener("visibilitychange", () => {
    clearGesture();
    if (document.hidden) disconnect(); else connect();
  });
  setInterval(() => {
    if (document.hidden) return;
    if (source && Date.now() - lastMessage > 5000) retry();
    if (connected && pending && !loading) loadFrame(pending);
    if (connected) updateFrameStatus();
    if (snapshot.banner && Date.now() / 1000 - (snapshot.banner_at || 0) > 10) $("threat").hidden = true;
  }, 1000);
  connect();
})();
