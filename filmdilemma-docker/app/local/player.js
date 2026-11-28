/* Spelare på sidan: strömmar film/avsnitt från Plex via servern (HLS). Används som window.fdPlay(ratingKey). */
(function () {
  "use strict";
  var hlsLoading = null;

  function token() { try { return localStorage.getItem("access_token"); } catch (e) { return null; } }
  function authHeaders(json) {
    var h = {};
    if (token()) h["Authorization"] = "Bearer " + token();
    if (json) h["Content-Type"] = "application/json";
    return h;
  }
  function loadHls() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (!hlsLoading) {
      hlsLoading = new Promise(function (resolve, reject) {
        var s = document.createElement("script");
        s.src = "/local/hls.min.js";
        s.onload = function () { resolve(window.Hls); };
        s.onerror = reject;
        document.head.appendChild(s);
      });
    }
    return hlsLoading;
  }
  function fmt(ms) {
    var t = Math.floor(ms / 1000), h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), sec = t % 60;
    return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(sec).padStart(2, "0");
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  var current = null;   // { overlay, video, hls, session, offset, timer }

  function report(state, keepalive) {
    if (!current || !current.session) return;
    var ms = current.offset + Math.floor((current.video.currentTime || 0) * 1000);
    fetch("/api/local/play/session/" + current.session + "/timeline", {
      method: "POST", headers: authHeaders(true), keepalive: !!keepalive,
      body: JSON.stringify({ state: state, time: ms / 1000 })
    }).catch(function () {});
  }

  function close() {
    if (!current) return;
    report("stopped", true);
    clearInterval(current.timer);
    if (current.hls) current.hls.destroy();
    current.video.pause();
    current.video.removeAttribute("src");
    current.overlay.remove();
    document.removeEventListener("keydown", current.onKey);
    document.body.style.overflow = current.bodyOverflow;
    current = null;
  }

  async function play(ratingKey, opts) {
    opts = opts || {};
    if (current) close();
    var overlay = el("div", "fd-player");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-label", "Spelare");
    var box = el("div", "fd-player-box");
    var bar = el("div", "fd-player-bar");
    var title = el("div", "fd-player-title", opts.title || "Startar …");
    var info = el("div", "fd-player-info");
    var restart = el("button", "fd-player-btn", "Börja om"); restart.type = "button"; restart.hidden = true;
    var closeBtn = el("button", "fd-player-close", "✕"); closeBtn.type = "button"; closeBtn.setAttribute("aria-label", "Stäng spelaren");
    bar.appendChild(title); bar.appendChild(info); bar.appendChild(restart); bar.appendChild(closeBtn);
    var stage = el("div", "fd-player-stage");
    var video = el("video", "fd-player-video");
    video.controls = true; video.autoplay = true; video.playsInline = true; video.preload = "auto";
    var msg = el("div", "fd-player-msg", "Hämtar från Plex …");
    stage.appendChild(video); stage.appendChild(msg);
    box.appendChild(bar); box.appendChild(stage);
    overlay.appendChild(box);
    document.body.appendChild(overlay);
    var bodyOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    var onKey = function (e) { if (e.key === "Escape" && !document.fullscreenElement) close(); };
    document.addEventListener("keydown", onKey);
    closeBtn.addEventListener("click", close);
    overlay.addEventListener("click", function (e) { if (e.target === overlay) close(); });
    current = { overlay: overlay, video: video, hls: null, session: null, offset: 0, timer: null,
                onKey: onKey, bodyOverflow: bodyOverflow };
    var me = current;

    var r = await fetch("/api/local/play/" + encodeURIComponent(ratingKey), {
      method: "POST", headers: authHeaders(true), body: JSON.stringify({ from_start: !!opts.fromStart })
    });
    var d = await r.json().catch(function () { return null; });
    if (me !== current) return;
    if (!r.ok || !d) { msg.textContent = (d && d.detail) || "Kunde inte starta uppspelningen."; return; }
    current.session = d.session;
    current.offset = d.offset || 0;
    title.textContent = d.title || opts.title || "";
    if (d.offset > 0) {
      info.textContent = "Fortsätter från " + fmt(d.offset);
      restart.hidden = false;
      restart.addEventListener("click", function () { play(ratingKey, { title: opts.title, fromStart: true }); });
    }

    video.addEventListener("playing", function () { msg.hidden = true; });
    video.addEventListener("waiting", function () { msg.textContent = "Laddar …"; msg.hidden = false; });
    video.addEventListener("pause", function () { if (!video.ended) report("paused"); });
    video.addEventListener("ended", function () { report("stopped"); });
    current.timer = setInterval(function () { if (!video.paused) report("playing"); }, 10000);

    if (window.MediaSource || window.ManagedMediaSource) {
      var Hls = await loadHls().catch(function () { return null; });
      if (Hls && Hls.isSupported()) {
        var hls = new Hls({
          maxBufferLength: 60,
          xhrSetup: function (xhr) { if (token()) xhr.setRequestHeader("Authorization", "Bearer " + token()); }
        });
        current.hls = hls;
        hls.on(Hls.Events.ERROR, function (_, data) {
          if (!data.fatal) return;
          if (data.type === Hls.ErrorTypes.NETWORK_ERROR && data.response && data.response.code === 404) {
            msg.textContent = "Uppspelningen kunde inte hämtas från Plex."; msg.hidden = false; return;
          }
          if (data.type === Hls.ErrorTypes.MEDIA_ERROR) { hls.recoverMediaError(); return; }
          msg.textContent = "Uppspelningen avbröts (" + data.details + ")."; msg.hidden = false;
        });
        hls.loadSource(d.url);
        hls.attachMedia(video);
        hls.on(Hls.Events.MANIFEST_PARSED, function () { video.play().catch(function () {}); });
        return;
      }
    }
    if (video.canPlayType("application/vnd.apple.mpegurl")) {   // Safari/iOS spelar HLS själv
      video.src = d.url;
      video.play().catch(function () {});
      return;
    }
    msg.textContent = "Webbläsaren kan inte spela upp strömmen. Använd Watch on Plex.";
  }

  window.addEventListener("pagehide", function () { if (current) report("stopped", true); });
  window.fdPlay = play;
})();
