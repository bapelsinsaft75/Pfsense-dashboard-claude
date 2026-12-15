/* Spelare på sidan: strömmar film/avsnitt från Plex via servern (HLS). Används som window.fdPlay(ratingKey). */
(function () {
  "use strict";
  var hlsLoading = null;
  // Samma version (?v=) som player.js själv laddades med, så att hls.min.js också kan cachas länge
  var ver = (function () { try { var m = /[?&]v=([\w-]+)/.exec(document.currentScript.src); return m ? "?v=" + m[1] : ""; } catch (e) { return ""; } })();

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
        s.src = "/local/hls.min.js" + ver;
        s.onload = function () { resolve(window.Hls); };
        s.onerror = function (e) { hlsLoading = null; reject(e); };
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

  var P = null;   // spelaren som är öppen

  function position() { return P ? P.offset + Math.floor((P.video.currentTime || 0) * 1000) : 0; }

  function report(state, keepalive, sid, ms) {
    sid = sid || (P && P.session);
    if (!sid) return Promise.resolve();
    return fetch("/api/local/play/session/" + sid + "/timeline", {
      method: "POST", headers: authHeaders(true), keepalive: !!keepalive,
      body: JSON.stringify({ state: state, time: (ms != null ? ms : position()) / 1000 })
    }).catch(function () {});
  }

  // Väntar högst ms millisekunder på ett promise (en hängande Plex ska inte stoppa spelaren)
  function within(promise, ms) {
    return Promise.race([promise || Promise.resolve(), new Promise(function (res) { setTimeout(res, ms); })]);
  }

  function detach() {
    if (!P) return;
    if (P.hls) { P.hls.destroy(); P.hls = null; }
    P.video.pause();
    P.video.removeAttribute("src");
    P.video.load();
  }

  function close() {
    if (!P) return;
    report("stopped", true);
    clearInterval(P.timer);
    clearTimeout(P.watchdog);
    detach();
    P.overlay.remove();
    document.removeEventListener("keydown", P.onKey);
    document.body.style.overflow = P.bodyOverflow;
    P = null;
  }

  function showMsg(text) { P.msg.textContent = text; P.msg.hidden = false; }

  // ---- Undertexter: Plex (bränns in av Plex) eller egna (visas i webbläsaren) ----
  function prefKey() { return "fd-sub-" + P.ratingKey; }
  function savePref(v) { try { localStorage.setItem(prefKey(), v); } catch (e) {} }
  function loadPref() { try { return localStorage.getItem(prefKey()); } catch (e) { return null; } }

  function fillSubtitles(plexSubs, custom, keep) {
    var sel = P.subSel;
    sel.textContent = "";
    var add = function (parent, value, label) { var o = el("option", null, label); o.value = value; parent.appendChild(o); return o; };
    add(sel, "p:0", "Av");
    P.plexSub = "p:0";
    if (plexSubs && plexSubs.length) {
      var g = el("optgroup"); g.label = "Från Plex";
      plexSubs.forEach(function (s) {
        add(g, "p:" + s.id, s.label + (s.forced && !/forced|tvingad/i.test(s.label) ? " (tvingad)" : ""));
        if (s.selected) P.plexSub = "p:" + s.id;
      });
      sel.appendChild(g);
    }
    var g2 = el("optgroup"); g2.label = "Egna";
    (custom || []).forEach(function (c) { add(g2, "c:" + c.id, c.name); });
    add(g2, "upload", "Ladda upp egen …");
    sel.appendChild(g2);
    P.customList = custom || [];
    var want = keep || (P.custom ? "c:" + P.custom.id : P.plexSub);
    if (!sel.querySelector('option[value="' + want + '"]')) want = P.plexSub;
    sel.value = want;
    P.subValue = want;
    updateSubControls();
  }

  function fillAudio(list) {
    var sel = P.audioSel;
    sel.textContent = "";
    (list || []).forEach(function (a) {
      var o = el("option", null, a.label); o.value = String(a.id);
      if (a.selected) o.selected = true;
      sel.appendChild(o);
    });
    P.audioWrap.hidden = !(list && list.length > 1);
  }

  function updateSubControls() {
    var isCustom = !!P.custom;
    P.syncWrap.hidden = !isCustom;
    P.delBtn.hidden = !isCustom;
    P.syncVal.textContent = (P.sync > 0 ? "+" : "") + (P.sync / 1000).toFixed(1) + " s";
  }

  function parseVtt(text) {
    var cues = [], re = /(\d+):(\d\d):(\d\d)\.(\d{3}) --> (\d+):(\d\d):(\d\d)\.(\d{3})\n([\s\S]*?)(?:\n\n|\n*$)/g, m;
    var ms = function (h, mi, s, f) { return ((+h * 60 + +mi) * 60 + +s) * 1000 + +f; };
    while ((m = re.exec(text))) cues.push({ s: ms(m[1], m[2], m[3], m[4]), e: ms(m[5], m[6], m[7], m[8]), t: m[9] });
    return cues;
  }

  // Lägger in egna undertexter som spår på videon, justerat för startpunkt och synk
  function renderCustom() {
    var v = P.video;
    if (!P.track) {
      P.track = v.addTextTrack("subtitles", "Egen", "sv");
    }
    var tr = P.track;
    tr.mode = "hidden";
    while (tr.cues && tr.cues.length) tr.removeCue(tr.cues[0]);
    if (!P.custom) { tr.mode = "disabled"; return; }
    var shift = P.offset - P.sync, Cue = window.VTTCue || window.TextTrackCue;
    P.custom.cues.forEach(function (c) {
      var s = (c.s - shift) / 1000, e = (c.e - shift) / 1000;
      if (e > 0) tr.addCue(new Cue(Math.max(0, s), e, c.t));
    });
    tr.mode = "showing";
  }

  async function useCustom(id) {
    var r = await fetch("/api/local/subs/" + P.ratingKey + "/" + id, { headers: authHeaders() });
    if (!r.ok) { showMsg("Kunde inte hämta undertexten."); return false; }
    var c = P.customList.filter(function (x) { return x.id === id; })[0] || { name: "Egen" };
    P.custom = { id: id, name: c.name, cues: parseVtt(await r.text()) };
    P.sync = 0;
    renderCustom();
    updateSubControls();
    return true;
  }

  function dropCustom() { P.custom = null; renderCustom(); updateSubControls(); }

  async function onSubChange() {
    var v = P.subSel.value, prev = P.subValue;
    if (v === "upload") { P.subSel.value = prev; P.file.click(); return; }
    P.subValue = v;
    savePref(v);
    if (v.indexOf("c:") === 0) {
      var id = +v.slice(2);
      if (P.plexSub !== "p:0") {              // stäng av Plex-undertexten först (startar om strömmen)
        await load(P.ratingKey, { subtitle: 0, at: position(), switching: true, keep: v });
      }
      await useCustom(id);
      return;
    }
    dropCustom();
    if (v !== P.plexSub) load(P.ratingKey, { subtitle: +v.slice(2), at: position(), switching: true });
  }

  async function onUpload() {
    var f = P.file.files && P.file.files[0];
    P.file.value = "";
    if (!f) return;
    if (f.size > 2 * 1024 * 1024) { showMsg("Filen är för stor (högst 2 MB)."); return; }
    showMsg("Laddar upp " + f.name + " …");
    var name = f.name.replace(/\.(srt|vtt|txt)$/i, "");
    var r = await fetch("/api/local/subs/" + P.ratingKey + "?name=" + encodeURIComponent(name), {
      method: "POST", headers: Object.assign(authHeaders(), { "Content-Type": "application/octet-stream" }), body: f
    });
    var d = await r.json().catch(function () { return null; });
    if (!r.ok || !d) { showMsg((d && d.detail) || "Uppladdningen misslyckades."); return; }
    P.msg.hidden = true;
    P.customList = d.subtitles;
    var g = P.subSel.querySelector('option[value="upload"]');
    var o = el("option", null, d.name); o.value = "c:" + d.id;
    g.parentNode.insertBefore(o, g);
    P.subSel.value = "c:" + d.id;
    onSubChange();
  }

  async function onDelete() {
    if (!P.custom || !confirm("Ta bort undertexten \"" + P.custom.name + "\"?")) return;
    var id = P.custom.id;
    await fetch("/api/local/subs/" + P.ratingKey + "/" + id, { method: "DELETE", headers: authHeaders() });
    P.customList = P.customList.filter(function (c) { return c.id !== id; });
    var o = P.subSel.querySelector('option[value="c:' + id + '"]');
    if (o) o.remove();
    dropCustom();
    P.subSel.value = "p:0"; P.subValue = "p:0"; savePref("p:0");
  }

  // Startar (eller startar om) strömmen i den öppna spelaren
  async function load(ratingKey, opts) {
    var me = P, gen = ++P.gen;
    var oldSid = P.session;
    clearTimeout(P.watchdog);
    hideChoice();
    detach();
    showMsg(opts.note || (opts.switching ? "Byter undertext …" : "Hämtar från Plex …"));
    if (oldSid) {
      P.session = null;
      // Avsluta den gamla omkodningen hos Plex innan nästa startas – startar båda samtidigt kan Plex
      // fastna på den nya (spelaren "hänger" vid Börja om)
      await within(report("stopped", false, oldSid, opts.oldPos != null ? opts.oldPos : position()), 5000);
      if (me !== P || gen !== P.gen) return;
    }
    var body = { from_start: !!opts.fromStart };
    if (opts.subtitle != null) body.subtitle = opts.subtitle;
    if (opts.at != null) body.at = opts.at;
    if (opts.audio != null) body.audio = opts.audio;
    var r, d;
    try {
      r = await fetch("/api/local/play/" + encodeURIComponent(ratingKey), {
        method: "POST", headers: authHeaders(true), body: JSON.stringify(body)
      });
      d = await r.json().catch(function () { return null; });
    } catch (e) { r = { ok: false }; }
    if (me !== P || gen !== P.gen) return;
    if (!r.ok || !d) { showMsg((d && d.detail) || "Kunde inte starta uppspelningen."); return; }
    P.session = d.session;
    P.offset = d.offset || 0;
    P.ratingKey = d.rating_key || ratingKey;
    P.showKey = d.show_rating_key || null;
    P.title.textContent = d.title || opts.title || "";
    var first = !P.loadedOnce;
    P.loadedOnce = true;
    fillSubtitles(d.subtitles, d.custom_subtitles, opts.keep);
    fillAudio(d.audio);
    if (P.custom) renderCustom();
    if (first) {                                   // förra valet för titeln: egen undertext
      var pref = loadPref();
      if (pref && pref.indexOf("c:") === 0 && P.subSel.querySelector('option[value="' + pref + '"]')) {
        P.subSel.value = pref; P.subValue = pref;
        useCustom(+pref.slice(2));
      }
    }
    if (!opts.switching) {
      P.info.textContent = d.offset > 0 ? "Fortsätter från " + fmt(d.offset) : "";
      P.restart.hidden = !(d.offset > 0);
    }
    if (opts.ask && d.offset > 0) {
      // Påbörjad tidigare: fråga innan något strömmas (omkodningen hos Plex startar först när strömmen hämtas)
      P.msg.hidden = true;
      askResume(d, opts);
      return;
    }
    attach(d, me, gen, opts);
  }

  function hideChoice() { if (P && P.choice) { P.choice.remove(); P.choice = null; } }

  function askResume(d, opts) {
    var box = el("div", "fd-player-choice");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "Var vill du börja?");
    box.appendChild(el("p", "fd-player-choice-q", "Du har sett " + fmt(d.offset) +
      (d.duration ? " av " + fmt(d.duration) : "") + "."));
    var resume = el("button", "fd-player-btn fd-player-choice-main", "▶ Fortsätt från " + fmt(d.offset)); resume.type = "button";
    var fresh = el("button", "fd-player-btn", "⟲ Spela från början"); fresh.type = "button";
    box.appendChild(resume); box.appendChild(fresh);
    P.stage.appendChild(box);
    P.choice = box;
    P.info.textContent = ""; P.restart.hidden = true;     // samma val finns i rutan
    var me = P, gen = P.gen;
    resume.addEventListener("click", function () {
      if (me !== P || gen !== P.gen) return;
      hideChoice();
      P.info.textContent = "Fortsätter från " + fmt(d.offset); P.restart.hidden = false;
      attach(d, me, gen, opts);
    });
    fresh.addEventListener("click", function () {
      if (me !== P || gen !== P.gen) return;
      hideChoice();
      // Strömmen för "fortsätt" startades aldrig hos Plex: släpp den utan att rapportera något
      P.session = null;
      load(P.ratingKey, { title: opts.title, fromStart: true, keep: P.subValue });
    });
    setTimeout(function () { try { resume.focus(); } catch (e) {} }, 0);
  }

  // Vakt: kommer strömmen inte igång inom 30 sekunder startas den om en gång från samma ställe
  function guard(me, gen, opts) {
    clearTimeout(me.watchdog);
    me.started = false;
    me.userPaused = false;     // pausen när den förra strömmen kopplades bort räknas inte
    me.watchdog = setTimeout(function () {
      // readyState >= 2: strömmen har kommit fram (t.ex. bara pausad eller autostart blockerad) – inget fel
      if (me !== P || gen !== P.gen || me.started || me.userPaused || me.video.readyState >= 2) return;
      if (opts.retried) { showMsg("Plex svarar inte. Stäng spelaren och försök igen om en stund."); return; }
      load(me.ratingKey, Object.assign({}, opts, { ask: false, fromStart: false, at: me.offset, retried: true,
                                                     keep: me.subValue, switching: true, note: "Startar om strömmen …" }));
    }, 30000);
  }

  async function attach(d, me, gen, opts) {
    guard(me, gen, opts);
    var video = P.video;
    if (window.MediaSource || window.ManagedMediaSource) {
      var Hls = await loadHls().catch(function () { return null; });
      if (me !== P || gen !== P.gen) return;
      if (Hls && Hls.isSupported()) {
        var hls = new Hls({
          maxBufferLength: 60,
          xhrSetup: function (xhr) { if (token()) xhr.setRequestHeader("Authorization", "Bearer " + token()); }
        });
        P.hls = hls;
        hls.on(Hls.Events.ERROR, function (_, data) {
          if (!data.fatal || hls !== (P && P.hls)) return;
          if (data.type === Hls.ErrorTypes.MEDIA_ERROR) { hls.recoverMediaError(); return; }
          showMsg(data.response && data.response.code === 404 ? "Uppspelningen kunde inte hämtas från Plex."
            : "Uppspelningen avbröts (" + data.details + ").");
        });
        hls.loadSource(d.url);
        hls.attachMedia(video);
        hls.on(Hls.Events.MANIFEST_PARSED, function () {
          if (P && P.custom) renderCustom();   // hls.js tömmer videons textspår när en ny ström laddas
          video.play().catch(function () {});
        });
        return;
      }
    }
    if (video.canPlayType("application/vnd.apple.mpegurl")) {   // Safari/iOS spelar HLS själv
      video.src = d.url;
      video.addEventListener("loadedmetadata", function () { if (P && P.custom) renderCustom(); }, { once: true });
      video.play().catch(function () {});
      return;
    }
    showMsg("Webbläsaren kan inte spela upp strömmen. Använd Watch on Plex.");
  }

  function play(ratingKey, opts) {
    opts = opts || {};
    if (P) close();
    var overlay = el("div", "fd-player");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-label", "Spelare");
    var box = el("div", "fd-player-box");
    var bar = el("div", "fd-player-bar");
    var title = el("div", "fd-player-title", opts.title || "Startar …");
    var info = el("div", "fd-player-info");
    var audioWrap = el("label", "fd-player-subs"); audioWrap.hidden = true;
    audioWrap.appendChild(el("span", "fd-player-subs-label", "Ljud"));
    var audioSel = el("select", "fd-player-select"); audioSel.setAttribute("aria-label", "Ljudspår");
    audioWrap.appendChild(audioSel);
    var subWrap = el("label", "fd-player-subs");
    subWrap.appendChild(el("span", "fd-player-subs-label", "Undertext"));
    var subSel = el("select", "fd-player-select"); subSel.setAttribute("aria-label", "Undertext");
    subWrap.appendChild(subSel);
    var syncWrap = el("span", "fd-player-sync"); syncWrap.hidden = true;
    var syncMinus = el("button", "fd-player-btn fd-player-small", "−"); syncMinus.type = "button";
    syncMinus.title = "Visa undertexten tidigare (−0,5 s)"; syncMinus.setAttribute("aria-label", syncMinus.title);
    var syncVal = el("span", "fd-player-syncval", "0.0 s");
    var syncPlus = el("button", "fd-player-btn fd-player-small", "+"); syncPlus.type = "button";
    syncPlus.title = "Visa undertexten senare (+0,5 s)"; syncPlus.setAttribute("aria-label", syncPlus.title);
    syncWrap.appendChild(el("span", "fd-player-subs-label", "Synk")); syncWrap.appendChild(syncMinus);
    syncWrap.appendChild(syncVal); syncWrap.appendChild(syncPlus);
    var delBtn = el("button", "fd-player-btn fd-player-small", "Ta bort"); delBtn.type = "button"; delBtn.hidden = true;
    delBtn.title = "Ta bort den egna undertexten";
    var file = el("input"); file.type = "file"; file.accept = ".srt,.vtt,text/vtt,application/x-subrip"; file.hidden = true;
    var restart = el("button", "fd-player-btn", "Börja om"); restart.type = "button"; restart.hidden = true;
    var reportBtn = el("button", "fd-player-btn fd-player-report", "⚑ Problem?"); reportBtn.type = "button";
    reportBtn.title = "Rapportera ett problem med det här till admin"; reportBtn.hidden = !window.fdReport;
    var closeBtn = el("button", "fd-player-close", "✕"); closeBtn.type = "button"; closeBtn.setAttribute("aria-label", "Stäng spelaren");
    bar.appendChild(title); bar.appendChild(info); bar.appendChild(audioWrap); bar.appendChild(subWrap); bar.appendChild(syncWrap); bar.appendChild(delBtn); bar.appendChild(file); bar.appendChild(restart); bar.appendChild(reportBtn); bar.appendChild(closeBtn);
    var stage = el("div", "fd-player-stage");
    var video = el("video", "fd-player-video");
    video.controls = true; video.autoplay = true; video.playsInline = true; video.preload = "auto";
    var msg = el("div", "fd-player-msg");
    stage.appendChild(video); stage.appendChild(msg);
    box.appendChild(bar); box.appendChild(stage);
    overlay.appendChild(box);
    document.body.appendChild(overlay);

    P = { overlay: overlay, video: video, stage: stage, choice: null, watchdog: null, started: false, userPaused: false,
          hls: null, session: null, offset: 0, gen: 0, ratingKey: ratingKey,
          title: title, info: info, msg: msg, restart: restart, subSel: subSel, subWrap: subWrap,
          audioSel: audioSel, audioWrap: audioWrap, syncWrap: syncWrap, syncVal: syncVal, delBtn: delBtn, file: file, sync: 0, custom: null, customList: [],
          track: null, plexSub: "p:0", subValue: "p:0", loadedOnce: false,
          bodyOverflow: document.body.style.overflow, timer: null, onKey: null };
    document.body.style.overflow = "hidden";
    P.onKey = function (e) { if (e.key === "Escape" && !document.fullscreenElement) close(); };
    document.addEventListener("keydown", P.onKey);
    closeBtn.addEventListener("click", close);
    reportBtn.addEventListener("click", function () {
      try { if (document.fullscreenElement) document.exitFullscreen(); } catch (e) {}
      try { video.pause(); } catch (e) {}
      window.fdReport({ rating_key: P.ratingKey, show_rating_key: P.showKey, title: P.title.textContent });
    });
    overlay.addEventListener("click", function (e) { if (e.target === overlay) close(); });
    restart.addEventListener("click", function () {
      restart.hidden = true; P.info.textContent = "";
      load(P.ratingKey, { fromStart: true, switching: false, keep: P.subValue, oldPos: position(), note: "Börjar om …" });
    });
    subSel.addEventListener("change", onSubChange);
    audioSel.addEventListener("change", function () {
      load(P.ratingKey, { audio: audioSel.value, at: position(), switching: true, keep: P.subValue, note: "Byter ljudspår …" });
    });
    file.addEventListener("change", onUpload);
    delBtn.addEventListener("click", onDelete);
    syncMinus.addEventListener("click", function () { P.sync -= 500; renderCustom(); updateSubControls(); });
    syncPlus.addEventListener("click", function () { P.sync += 500; renderCustom(); updateSubControls(); });
    video.addEventListener("playing", function () { msg.hidden = true; if (P) { P.started = true; P.userPaused = false; clearTimeout(P.watchdog); } });
    video.addEventListener("timeupdate", function () { if (P && !P.started && video.currentTime > 0) { P.started = true; clearTimeout(P.watchdog); } });
    video.addEventListener("waiting", function () { if (P && P.session) showMsg("Laddar …"); });
    video.addEventListener("pause", function () { if (P) P.userPaused = true; if (!video.ended && P && P.session) report("paused"); });
    video.addEventListener("ended", function () { report("stopped"); });
    P.timer = setInterval(function () { if (P && !video.paused && P.session) report("playing"); }, 10000);

    // Påbörjad film/avsnitt: fråga om fortsätt eller från början (om inte anroparen redan bestämt)
    load(ratingKey, { title: opts.title, fromStart: !!opts.fromStart, ask: opts.fromStart == null });
  }

  window.addEventListener("pagehide", function () { if (P) report("stopped", true); });
  window.fdPlay = play;
})();
