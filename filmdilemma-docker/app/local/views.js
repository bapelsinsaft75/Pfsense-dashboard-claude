/* Egna vyer inne i appen (sidhuvud och meny ligger kvar):
 *   /plex, /plex/<bibliotek>   – Plex-bibliotek med informationsruta och "Synka nu"
 *   /requests                  – önskningar steg för steg
 *   /senaste/filmer|serier     – senast tillagt i Plex
 *   /anvandare                 – e-postkonton (bara administratören)
 *   /anslutningar              – testa Plex, Seerr och qBittorrent (bara administratören)
 * Appen visar en tom behållare (#fd-local-root) på dessa adresser; här fylls den.
 */
(function () {
  "use strict";
  var START_HASH = location.hash, START_PATH = location.pathname;

  /* ---------- hjälpfunktioner ---------- */
  function token() { try { return localStorage.getItem("access_token"); } catch (e) { return null; } }

  async function refresh() {
    var rt = null;
    try { rt = localStorage.getItem("refresh_token"); } catch (e) {}
    if (!rt) return false;
    var r = await fetch("/api/v1/auth/refresh", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: rt }) });
    if (!r.ok) return false;
    var d = await r.json();
    localStorage.setItem("access_token", d.access_token);
    localStorage.setItem("refresh_token", d.refresh_token);
    return true;
  }

  async function api(path, opts, retried) {
    opts = opts || {};
    var h = { "Authorization": "Bearer " + (token() || "") };
    if (opts.body) h["Content-Type"] = "application/json";
    var r, tries = 0;
    // 502/503/504 kommer från proxyn (HAProxy) när servern inte svarar en stund, t.ex. precis efter en omstart: försök igen
    while (true) {
      try { r = await fetch(path, Object.assign({}, opts, { headers: h })); }
      catch (e) { r = null; }
      // GET görs om vid 502/503/504; POST/PUT bara vid 503 (då har anropet inte nått servern)
      var retry = (opts.method || "GET") === "GET" ? [502, 503, 504] : [503];
      if (r && retry.indexOf(r.status) < 0) break;
      if (!r && (opts.method || "GET") !== "GET") throw new Error("Kunde inte nå servern. Kontrollera anslutningen och försök igen.");
      if (++tries > 3) {
        throw new Error("Servern svarar inte just nu" + (r ? " (" + r.status + ")" : "") + " – den startar kanske om. Ladda om sidan om en liten stund.");
      }
      await new Promise(function (ok) { setTimeout(ok, 1500 * tries); });
    }
    if (r.status === 401 && !retried && await refresh()) return api(path, opts, true);
    if (r.status === 401) { location.replace("/plex-login?next=" + encodeURIComponent(location.pathname + location.search + location.hash)); throw new Error("401"); }
    var d = await r.json().catch(function () { return null; });
    if (r.status === 403 && d && d.code === "password_change_required") { location.replace("/plex-login?change=1"); throw new Error("401"); }
    if (!r.ok) throw new Error((d && d.detail) || "Fel " + r.status);
    return d;
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function fmtTime(ts) {
    if (!ts) return "aldrig";
    return new Date(ts * 1000).toLocaleString("sv-SE", { dateStyle: "short", timeStyle: "short" });
  }
  function fmtDay(ts) {
    if (!ts) return "";
    return new Date(ts * 1000).toLocaleDateString("sv-SE", { day: "numeric", month: "short" });
  }
  function fmtDate(s) {
    if (!s) return "";
    var d = new Date(/Z|[+-]\d\d:?\d\d$/.test(s) ? s : String(s).replace(" ", "T") + "Z");
    return isNaN(d) ? s : d.toLocaleDateString("sv-SE", { year: "numeric", month: "short", day: "numeric" });
  }

  /* Navigera inom appen utan att ladda om (menyn ligger kvar) */
  function go(href) {
    history.pushState({}, "", href);
    window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
  }

  /* ---------- informationsruta (Plex-titel) ---------- */
  function chip(label, value, url, cls) {
    var n = el(url ? "a" : "span", "d-chip " + (cls || ""));
    if (url) { n.href = url; n.target = "_blank"; n.rel = "noopener"; }
    n.appendChild(el("b", null, label));
    n.appendChild(el("span", null, value));
    return n;
  }

  function ensureDialog(root) {
    var dlg = root.querySelector("dialog.detail");
    if (dlg) return dlg;
    dlg = el("dialog", "detail");
    dlg.setAttribute("aria-labelledby", "d-title");
    dlg.appendChild(el("div", "d-hero"));
    var close = el("button", "d-close", "✕");
    close.type = "button"; close.setAttribute("aria-label", "Stäng");
    close.addEventListener("click", function () { dlg.close(); });
    dlg.appendChild(close);
    dlg.appendChild(el("div", "d-body"));
    dlg.addEventListener("click", function (e) { if (e.target === dlg) dlg.close(); });
    root.appendChild(dlg);
    return dlg;
  }

  async function openDetail(root, ratingKey, title) {
    var dlg = ensureDialog(root);
    var body = dlg.querySelector(".d-body");
    var hero = dlg.querySelector(".d-hero");
    hero.style.backgroundImage = "";
    body.innerHTML = "";
    body.appendChild(el("p", "msg", "Laddar " + (title || "") + " …"));
    if (!dlg.open) dlg.showModal();
    var d;
    try { d = await api("/api/local/plex/items/" + encodeURIComponent(ratingKey)); }
    catch (e) { body.innerHTML = ""; body.appendChild(el("p", "msg error", e.message)); return; }
    body.innerHTML = "";
    if (d.backdrop_url) hero.style.backgroundImage = "url('" + d.backdrop_url.replace(/'/g, "%27") + "')";

    var top = el("div", "d-top");
    var poster = el("div", "d-poster");
    if (d.poster_url) { var img = el("img"); img.src = d.poster_url; img.alt = ""; poster.appendChild(img); }
    top.appendChild(poster);
    var head = el("div", "d-head");
    var h = el("h2", null, d.title); h.id = "d-title"; head.appendChild(h);
    if (d.original_title && d.original_title !== d.title) head.appendChild(el("p", "d-orig", d.original_title));
    var meta = [d.year, d.duration, d.content_rating,
      d.type === "show" && d.seasons.length ? d.seasons.length + (d.seasons.length === 1 ? " säsong" : " säsonger") : null,
      d.type === "show" && d.episodes ? d.episodes + " avsnitt" : null].filter(Boolean).join(" · ");
    head.appendChild(el("p", "d-meta", meta));

    var chips = el("div", "d-chips");
    var r = d.ratings || {};
    if (r.tmdb && r.tmdb.rating) chips.appendChild(chip("TMDB", "★ " + r.tmdb.rating, r.tmdb.url, "tmdb"));
    if (r.imdb && r.imdb.rating) chips.appendChild(chip("IMDb", "★ " + r.imdb.rating, r.imdb.url, "imdb"));
    else if (r.imdb && r.imdb.url) chips.appendChild(chip("IMDb", "Visa", r.imdb.url, "imdb"));
    if (r.rotten_tomatoes && r.rotten_tomatoes.critic != null) chips.appendChild(chip("RT", r.rotten_tomatoes.critic + "%", null, "rt"));
    if (d.watched) chips.appendChild(el("span", "d-chip seen", "✓ Sedd"));
    else if (d.in_progress && d.progress_pct) chips.appendChild(el("span", "d-chip prog", "Påbörjad " + d.progress_pct + "%"));
    else if (d.viewed_episodes) chips.appendChild(el("span", "d-chip prog", d.viewed_episodes + "/" + d.episodes + " avsnitt sedda"));
    head.appendChild(chips);

    var actions = el("div", "d-actions");
    if (window.fdPlay) {
      var watch = el("button", "btn primary d-btn", "▶ Watch");
      watch.type = "button";
      watch.addEventListener("click", function () { dlg.close(); window.fdPlay(ratingKey, { title: d.title }); });
      actions.appendChild(watch);
    }
    if (d.plex_url) {
      var play = el("a", "btn d-btn", "Watch on Plex");
      play.href = d.plex_url; play.target = "_blank"; play.rel = "noopener"; actions.appendChild(play);
    }
    if (window.fdReport) {
      var rp = el("button", "btn d-btn d-report", "⚑ Problem?"); rp.type = "button"; rp.title = "Rapportera ett problem med titeln";
      rp.addEventListener("click", function () {
        dlg.close();
        window.fdReport({ movie_id: d.film_url ? Number(d.film_url.split("/").pop()) : null, rating_key: ratingKey,
                          is_show: d.type === "show", title: d.title + (d.year ? " (" + d.year + ")" : "") });
      });
    }
    if (d.film_url) {
      var fl = el("a", "btn d-btn", d.type === "show" ? "Öppna seriesida" : "Öppna filmsida");
      fl.href = d.film_url;
      fl.addEventListener("click", function (e) { e.preventDefault(); dlg.close(); go(d.film_url); });
      actions.appendChild(fl);
    }
    if (rp) actions.appendChild(rp);
    head.appendChild(actions);
    top.appendChild(head);
    body.appendChild(top);

    if (d.tagline) body.appendChild(el("p", "d-tagline", d.tagline));
    if (d.summary) body.appendChild(el("p", "d-summary", d.summary));
    var facts = el("dl", "d-facts");
    [["Genre", (d.genres || []).join(", ")], ["Regi", (d.directors || []).join(", ")], ["Manus", (d.writers || []).join(", ")],
     ["Studio", d.studio], ["Premiär", d.released], ["Fil", d.video]].forEach(function (f) {
      if (!f[1]) return;
      facts.appendChild(el("dt", null, f[0])); facts.appendChild(el("dd", null, f[1]));
    });
    if (facts.children.length) body.appendChild(facts);

    if (d.seasons && d.seasons.length) {
      body.appendChild(el("h3", null, "Säsonger"));
      var ul = el("ul", "d-seasons");
      d.seasons.forEach(function (sn) {
        var li = el("li");
        li.appendChild(el("span", "d-sname", sn.title));
        var bar = el("span", "d-bar"); var fill = el("span");
        fill.style.width = (sn.episodes ? Math.round(100 * sn.viewed / sn.episodes) : 0) + "%";
        bar.appendChild(fill); li.appendChild(bar);
        li.appendChild(el("span", "small", sn.viewed + "/" + (sn.episodes || "?")));
        ul.appendChild(li);
      });
      body.appendChild(ul);
    }
    if (d.cast && d.cast.length) {
      body.appendChild(el("h3", null, "Skådespelare"));
      var cast = el("ul", "d-cast");
      d.cast.forEach(function (c) {
        var li = el("li");
        var ph = el("span", "d-face");
        if (c.photo) { var im = el("img"); im.src = c.photo; im.alt = ""; im.loading = "lazy"; ph.appendChild(im); }
        else ph.textContent = (c.name || "?").charAt(0);
        li.appendChild(ph);
        li.appendChild(el("span", "d-cname", c.name));
        if (c.role) li.appendChild(el("span", "small", c.role));
        cast.appendChild(li);
      });
      body.appendChild(cast);
    }
  }

  /* ---------- kort (affisch + titel) ---------- */
  function card(it, onClick, extra) {
    var li = el("li", "pcard");
    var a = el("a");
    a.href = "#" + it.rating_key;
    a.addEventListener("click", function (e) { e.preventDefault(); onClick(it); });
    var pw = el("div", "pposter");
    if (it.poster_url) {
      var img = el("img"); img.src = it.poster_url; img.alt = ""; img.loading = "lazy"; img.decoding = "async";
      pw.appendChild(img);
    } else {
      pw.appendChild(el("span", "pfallback", it.title));
    }
    if (it.watched) pw.appendChild(el("span", "pseen", "✓ Sedd"));
    else if (it.viewed_episodes) pw.appendChild(el("span", "pseen pprog", it.viewed_episodes + "/" + (it.episodes || "?") + " avsnitt"));
    if (it.rating) pw.appendChild(el("span", "prating", "★ " + it.rating));
    if (extra && extra.badge) pw.appendChild(el("span", "pnew", extra.badge));
    a.appendChild(pw);
    a.appendChild(el("span", "ptitle", it.title));
    (extra && extra.lines || []).forEach(function (ln) { if (ln) a.appendChild(el("span", ln[0], ln[1])); });
    li.appendChild(a);
    return li;
  }

  /* ---------- Plex-bibliotek ----------
     /plex                      alla bibliotek
     /plex/{key}                Senaste: Fortsätt titta, Nyligen släppta, Nyligen tillagda, säsongslista
     /plex/{key}/bibliotek      hela biblioteket (sök och sortering)
     /plex/{key}/genre          de 20 vanligaste genrerna
     /plex/{key}/genre/{namn}   biblioteket filtrerat på en genre */
  var GENRE_SV = { "Action": "Action", "Adventure": "Äventyr", "Animation": "Animerat", "Comedy": "Komedi", "Crime": "Kriminal",
    "Documentary": "Dokumentär", "Drama": "Drama", "Family": "Familj", "Fantasy": "Fantasy", "History": "Historia",
    "Horror": "Skräck", "Music": "Musik", "Mystery": "Mysterium", "Romance": "Romantik", "Science Fiction": "Science fiction",
    "TV Movie": "TV-film", "Thriller": "Thriller", "War": "Krig", "Western": "Western", "Action & Adventure": "Action & äventyr",
    "Kids": "Barn", "News": "Nyheter", "Reality": "Reality", "Sci-Fi & Fantasy": "Sci-fi & fantasy", "Soap": "Såpa",
    "Talk": "Talkshow", "War & Politics": "Krig & politik" };
  var GENRE_ICON = { "Action": "💥", "Adventure": "🧭", "Animation": "🎨", "Comedy": "😄", "Crime": "🕵️", "Documentary": "🎥",
    "Drama": "🎭", "Family": "👨‍👩‍👧", "Fantasy": "🐉", "History": "🏛️", "Horror": "👻", "Music": "🎵", "Mystery": "🔍",
    "Romance": "❤️", "Science Fiction": "🚀", "TV Movie": "📺", "Thriller": "🔪", "War": "🎖️", "Western": "🤠",
    "Action & Adventure": "💥", "Kids": "🧸", "News": "📰", "Reality": "📹", "Sci-Fi & Fantasy": "🚀", "Soap": "🧼",
    "Talk": "🎙️", "War & Politics": "🎖️" };
  var GENRE_COL = ["#2f7c86", "#9c2f3f", "#3d8a3a", "#c27d12", "#4a4f6e", "#7a3e8c", "#2f6fb0", "#5b3fa8", "#8a6a3a",
    "#6b1d1d", "#b0407a", "#2d4d5e", "#b33b5c", "#1f5f8a", "#3f6b5c", "#a0562a", "#5a5a2a", "#2a7a50"];
  function genreSv(g) { return GENRE_SV[g] || g; }
  function genreCol(g) { var h = 0; for (var i = 0; i < g.length; i++) h = (h * 31 + g.charCodeAt(i)) >>> 0; return GENRE_COL[h % GENRE_COL.length]; }

  async function plexView(root, key, sub, genre) {
    root.classList.remove("fd-narrow");
    sub = key ? (sub === "bibliotek" || sub === "genre" ? sub : "senaste") : null;
    var head = el("div", "req-head");
    var h1 = el("h1", null, "Plex");
    head.appendChild(h1);
    var syncbox = el("div", "syncbox"); syncbox.hidden = true;
    var syncinfo = el("span", "small"); syncinfo.setAttribute("role", "status"); syncinfo.setAttribute("aria-live", "polite");
    var syncbtn = el("button", "btn small-btn", "Synka nu"); syncbtn.type = "button";
    syncbox.appendChild(syncinfo); syncbox.appendChild(syncbtn);
    head.appendChild(syncbox);
    var chips = el("nav", "plib-chips"); chips.setAttribute("aria-label", "Plex-bibliotek");
    var seg = el("nav", "plib-seg"); seg.setAttribute("aria-label", "Visa"); seg.hidden = !key;
    var lead = el("p", "lead");
    var content = el("div", "plib-content");
    var msg = el("p", "msg"); msg.setAttribute("role", "status");
    [head, chips, seg, lead, content, msg].forEach(function (n) { root.appendChild(n); });

    function kindWord(t, n) { return t === "show" ? (n === 1 ? "serie" : "serier") : (n === 1 ? "film" : "filmer"); }
    function base() { return "/plex/" + encodeURIComponent(key); }

    // Två nivåer: Filmer / Serier överst, sedan bara den valda sortens bibliotek
    var group = el("div", "plib-group");
    chips.parentNode.insertBefore(group, chips);
    function renderChips(sections) {
      group.innerHTML = ""; chips.innerHTML = "";
      var cur = sections.filter(function (s) { return s.key === key; })[0];
      var curType = cur ? cur.type : null;
      var tail = sub && sub !== "senaste" ? "/" + sub : "";
      var big = el("nav", "plib-big"); big.setAttribute("aria-label", "Filmer eller serier");
      [["movie", "Filmer"], ["show", "Serier"]].forEach(function (t) {
        var of = sections.filter(function (s) { return s.type === t[0]; });
        if (!of.length) return;
        var a = el("a", t[0] === curType ? "on" : null);
        a.href = "/plex/" + encodeURIComponent((t[0] === curType ? cur : of[0]).key) + (t[0] === curType ? "" : tail);
        a.appendChild(document.createTextNode(t[1]));
        a.appendChild(el("em", null, of.length + (of.length === 1 ? " bibliotek" : " bibliotek")));
        if (t[0] === curType) a.setAttribute("aria-current", "true");
        big.appendChild(a);
      });
      group.appendChild(big);
      if (key) { var all = el("a", "plib-all", "Alla bibliotek"); all.href = "/plex"; group.appendChild(all); }
      chips.hidden = !curType;
      sections.filter(function (s) { return s.type === curType; }).forEach(function (s) {
        var a = el("a", "plib-chip" + (s.key === key ? " on" : ""));
        a.href = "/plex/" + encodeURIComponent(s.key) + tail;
        a.appendChild(document.createTextNode(s.title));
        a.appendChild(el("em", null, String(s.count || 0)));
        if (s.key === key) a.setAttribute("aria-current", "page");
        chips.appendChild(a);
      });
    }
    function renderSeg() {
      seg.innerHTML = "";
      [["senaste", "Senaste", ""], ["bibliotek", "Bibliotek", "/bibliotek"], ["genre", "Genre", "/genre"]].forEach(function (t) {
        var a = el("a", t[0] === sub ? "on" : null, t[1]); a.href = base() + t[2];
        if (t[0] === sub && !genre) a.setAttribute("aria-current", "page");
        seg.appendChild(a);
      });
    }
    function renderLibs(sections) {
      content.innerHTML = "";
      lead.textContent = sections.length ? "Välj ett bibliotek."
        : "Inga bibliotek hittades. Biblioteken synkas en stund efter inloggningen – ladda om sidan om en minut.";
      [["movie", "Filmer"], ["show", "Serier"]].forEach(function (t) {
        var of = sections.filter(function (s) { return s.type === t[0]; });
        if (!of.length) return;
        content.appendChild(el("h2", "plib-h", t[1]));
        var libs = el("div", "libcards");
        of.forEach(function (s) {
          var a = el("a", "libcard");
          a.href = "/plex/" + encodeURIComponent(s.key);
          a.appendChild(el("span", "libname", s.title));
          a.appendChild(el("span", "small", (s.count || 0) + " " + kindWord(s.type, s.count)));
          libs.appendChild(a);
        });
        content.appendChild(libs);
      });
      if (sections.length) forYouRow(content);
    }

    var timer = null;
    async function showSync(afterDone) {
      if (!root.isConnected) return;
      var st = await api("/api/local/plex/sync-status");
      syncbox.hidden = false;
      if (st.running) {
        syncinfo.textContent = "Synkar biblioteken …";
        syncbtn.disabled = true;
        clearTimeout(timer);
        timer = setTimeout(function () { showSync(true); }, 3000);
        return;
      }
      syncbtn.disabled = false;
      syncinfo.textContent = (st.error ? "Senaste synken misslyckades. " : "") + "Senast synkad " + fmtTime(st.last_sync) +
        " · synkas var " + st.interval_hours + ":e timme";
      syncbtn.title = st.can_sync_library ? "Hämta biblioteken från Plex nu" : "Uppdatera din sett-historik från Plex";
      if (afterDone) {
        var secs = await api("/api/local/plex/sections");
        renderChips(secs); if (!key) renderLibs(secs);
      }
    }
    syncbtn.addEventListener("click", async function () {
      syncbtn.disabled = true;
      syncinfo.textContent = "Startar synk …";
      try { await api("/api/local/plex/sync", { method: "POST" }); }
      catch (e) { syncbtn.disabled = false; syncinfo.textContent = "Kunde inte starta synken."; return; }
      setTimeout(function () { showSync(true); }, 1000);
    });

    var sections = await api("/api/local/plex/sections");
    renderChips(sections);
    if (!key) {
      document.title = "Plex | Filmkväll";
      renderLibs(sections);
      showSync(false).catch(function () {});
      return;
    }
    var sec = sections.filter(function (s) { return s.key === key; })[0];
    h1.textContent = sec ? sec.title : "Plex";
    renderSeg();
    var c = chips.querySelector(".on"); if (c && c.scrollIntoView) c.scrollIntoView({ block: "nearest", inline: "center" });

    if (sub === "senaste") return plexHome();
    if (sub === "genre" && !genre) return plexGenres();
    return plexGrid();

    /* Senaste: rader som i Plex */
    async function plexHome() {
      document.title = h1.textContent + " | Plex | Filmkväll";
      lead.textContent = "";
      msg.textContent = "Hämtar från Plex …";
      var d = await api("/api/local/plex/sections/" + encodeURIComponent(key) + "/home");
      msg.textContent = d.rows.length ? "" : "Inget att visa än.";
      d.rows.forEach(function (r) {
        var box = el("section", "prow");
        var h = el("div", "prow-head");
        var h3 = el("h2", null, r.title); if (r.sub) h3.appendChild(el("small", null, r.sub));
        h.appendChild(h3);
        var prev = el("button", "prow-arrow", "‹"); prev.type = "button"; prev.setAttribute("aria-label", "Bläddra bakåt i " + r.title);
        var next = el("button", "prow-arrow", "›"); next.type = "button"; next.setAttribute("aria-label", "Bläddra framåt i " + r.title);
        h.appendChild(prev); h.appendChild(next);
        box.appendChild(h);
        var ul = el("ul", "prow-list");
        r.items.forEach(function (it) {
          var lines = [];
          if (it.progress && it.left_min != null) lines.push(["small prow-left", it.left_min + " min kvar"]);
          if (it.sub && it.sub !== String(it.year || "")) lines.push(["small", it.sub]);
          else if (it.year && !(it.progress && it.type !== "episode")) lines.push(["small", String(it.year)]);
          var li = card(it, function (x) { openDetail(root, x.open_key || x.rating_key, x.title); }, { lines: lines });
          if (it.progress) {
            var bar = el("span", "pbar"); var fill = el("i"); fill.style.width = Math.max(3, Math.min(100, it.progress)) + "%";
            bar.appendChild(fill); li.querySelector(".pposter").appendChild(bar);
          }
          ul.appendChild(li);
        });
        box.appendChild(ul);
        function step(dir) { ul.scrollBy({ left: dir * Math.max(200, ul.clientWidth * 0.85), behavior: "smooth" }); }
        prev.addEventListener("click", function () { step(-1); });
        next.addEventListener("click", function () { step(1); });
        content.appendChild(box);
      });
    }

    /* Genre: de 20 vanligaste som rutor */
    async function plexGenres() {
      document.title = "Genre · " + h1.textContent + " | Plex | Filmkväll";
      msg.textContent = "Laddar …";
      var d = await api("/api/local/plex/sections/" + encodeURIComponent(key) + "/genres");
      msg.textContent = d.genres.length ? "" : "Inga genrer hittades. Titlarna behöver vara kopplade till TMDB.";
      lead.textContent = d.genres.length ? "De " + d.genres.length + " vanligaste genrerna i " + d.title + "." : "";
      var grid = el("div", "pgenres");
      d.genres.forEach(function (g) {
        var a = el("a", "pgenre"); a.href = base() + "/genre/" + encodeURIComponent(g.name);
        var col = genreCol(g.name);
        a.style.backgroundColor = col;
        if (g.image) a.style.backgroundImage = "linear-gradient(135deg," + col + "e6," + col + "99),url('" + g.image.replace(/'/g, "%27") + "')";
        a.appendChild(el("span", "pgenre-ic", GENRE_ICON[g.name] || "🎬"));
        a.appendChild(el("span", "pgenre-name", genreSv(g.name)));
        a.appendChild(el("span", "pgenre-n", g.count + " " + kindWord(d.type, g.count)));
        grid.appendChild(a);
      });
      content.appendChild(grid);
    }

    /* Bibliotek (och en genre): hela listan med sök och sortering */
    async function plexGrid() {
      var toolbar = el("div", "toolbar");
      if (genre) {
        var back = el("a", "btn small-btn", "← Alla genrer"); back.href = base() + "/genre";
        toolbar.appendChild(back);
      }
      var q = el("input", "input"); q.type = "search"; q.placeholder = genre ? "Sök i " + genreSv(genre).toLowerCase() : "Sök i biblioteket";
      q.setAttribute("aria-label", q.placeholder);
      var sort = el("select", "input"); sort.setAttribute("aria-label", "Sortering");
      [["title", "Titel A–Ö"], ["added", "Senast tillagda"], ["year", "Nyast först"], ["rating", "Högst betyg"],
       ["unwatched", "Osedda först"]].forEach(function (o) { var op = el("option", null, o[1]); op.value = o[0]; sort.appendChild(op); });
      toolbar.appendChild(q); toolbar.appendChild(sort);
      var grid = el("ul", "pgrid");
      content.appendChild(toolbar); content.appendChild(grid);
      msg.textContent = "Laddar …";
      var data = await api("/api/local/plex/sections/" + encodeURIComponent(key) + "/items");
      var all = genre ? data.items.filter(function (i) { return (i.genres || []).indexOf(genre) !== -1; }) : data.items;
      document.title = (genre ? genreSv(genre) + " · " : "") + data.title + " | Plex | Filmkväll";
      if (genre) h1.textContent = data.title + " · " + genreSv(genre);
      try { var saved = sessionStorage.getItem("fd-plex-sort"); if (saved) sort.value = saved; } catch (e) {}
      function renderGrid() {
        var term = q.value.trim().toLowerCase();
        var items = all.filter(function (i) { return !term || i.title.toLowerCase().indexOf(term) !== -1; });
        var sv = sort.value;
        items.sort(function (a, b) {
          if (sv === "added") return (b.added_at || 0) - (a.added_at || 0);
          if (sv === "year") return (b.year || 0) - (a.year || 0);
          if (sv === "rating") return (b.rating || 0) - (a.rating || 0);
          if (sv === "unwatched") return (a.watched - b.watched) || a.title.localeCompare(b.title, "sv");
          return a.title.localeCompare(b.title, "sv");
        });
        grid.innerHTML = "";
        var frag = document.createDocumentFragment();
        items.forEach(function (it) {
          var meta = [it.year, it.type === "show" && it.seasons ? it.seasons + (it.seasons === 1 ? " säsong" : " säsonger") : null]
            .filter(Boolean).join(" · ");
          frag.appendChild(card(it, function (x) { openDetail(root, x.rating_key, x.title); }, { lines: [["small", meta]] }));
        });
        grid.appendChild(frag);
        msg.textContent = items.length ? "" : "Inga träffar.";
        lead.textContent = all.length + " " + kindWord(data.type, all.length) + (term ? " · " + items.length + " träffar" : "");
      }
      q.addEventListener("input", renderGrid);
      sort.addEventListener("change", function () { try { sessionStorage.setItem("fd-plex-sort", sort.value); } catch (e) {} renderGrid(); });
      renderGrid();
      var rk = location.hash.slice(1);
      var hit = rk && all.filter(function (i) { return i.rating_key === rk; })[0];
      if (hit) openDetail(root, hit.rating_key, hit.title);
    }
  }

  /* ---------- Senaste (från Plex) ---------- */
  async function latestView(root, kindParam) {
    root.classList.remove("fd-narrow");
    var GROUPS = { "svenska-filmer": ["Svenska filmer", false], "svenska-serier": ["Svenska serier", true],
                   "barnfilmer": ["Barnfilmer", false], "barnserier": ["Barnserier", true] };
    var group = GROUPS[kindParam] ? kindParam : null;
    var episodes = group ? GROUPS[group][1] : /^serier|^avsnitt|^shows/.test(kindParam || "");
    var title = group ? GROUPS[group][0] : (episodes ? "Senaste serier" : "Senaste filmer");
    var tabs = el("nav", "libtabs"); tabs.setAttribute("aria-label", "Senaste");
    [["/senaste/filmer", "Senaste filmer", !group && !episodes], ["/senaste/serier", "Senaste serier", !group && episodes],
     ["/senaste/svenska-filmer", "Svenska filmer", group === "svenska-filmer"], ["/senaste/svenska-serier", "Svenska serier", group === "svenska-serier"],
     ["/senaste/barnfilmer", "Barnfilmer", group === "barnfilmer"],
     ["/senaste/barnserier", "Barnserier", group === "barnserier"]].forEach(function (t) {
      var a = el("a", "tab" + (t[2] ? " active" : ""), t[1]); a.href = t[0];
      if (t[2]) a.setAttribute("aria-current", "page");
      tabs.appendChild(a);
    });
    var head = el("div", "req-head");
    var h1 = el("h1", null, title);
    head.appendChild(h1);
    var syncbox = el("div", "syncbox");
    var syncinfo = el("span", "small"); syncinfo.setAttribute("role", "status"); syncinfo.setAttribute("aria-live", "polite");
    var syncbtn = el("button", "btn small-btn", "Synka senaste"); syncbtn.type = "button";
    syncbtn.title = "Hämta det senast tillagda från Plex nu";
    syncbox.appendChild(syncinfo); syncbox.appendChild(syncbtn);
    head.appendChild(syncbox);
    var lead = el("p", "lead", "Hämtar från Plex …");
    var grid = el("ul", "pgrid");
    var msg = el("p", "msg"); msg.setAttribute("role", "status");
    [tabs, head, lead, grid, msg].forEach(function (n) { root.appendChild(n); });
    document.title = title + " | Filmkväll";

    syncbtn.addEventListener("click", async function () {
      syncbtn.disabled = true;
      syncinfo.textContent = "Synkar med Plex …";
      try {
        var res = await api("/api/local/plex/sync-recent", { method: "POST" });
        syncinfo.textContent = res.added ? res.added + " nya titlar inlagda" : "Allt är redan synkat";
        await load(true);
      } catch (e) {
        syncinfo.textContent = "Synken misslyckades.";
      }
      syncbtn.disabled = false;
    });

    async function load(fresh) {
    var d = await api("/api/local/plex/latest?" + (group ? "group=" + group : "kind=" + (episodes ? "episodes" : "movies")) + (fresh ? "&refresh=1" : ""));
    grid.innerHTML = ""; msg.textContent = "";
    if (group) {
      lead.textContent = d.has_library
        ? "De " + d.items.length + " senast tillagda " + (episodes ? "avsnitten" : "filmerna") + " i " + title.toLowerCase() + "."
        : "";
      if (!d.has_library) msg.textContent = "Hittade inget Plex-bibliotek för " + title.toLowerCase() + " som du har tillgång till.";
      else if (!d.items.length) msg.textContent = "Inget tillagt än.";
    } else {
      lead.textContent = episodes
        ? "De " + d.items.length + " senast tillagda avsnitten i din Plex."
        : "De " + d.items.length + " senast tillagda filmerna från " + d.year + " i din Plex.";
      if (!d.items.length) msg.textContent = episodes ? "Inga avsnitt hittades." : "Inga filmer från " + d.year + " hittades i Plex.";
    }
    var frag = document.createDocumentFragment();
    d.items.forEach(function (it) {
      var lines = episodes
        ? [["ep-code", it.episode_code], ["ep-title", it.episode_title], ["small", "Tillagd " + fmtDay(it.added_at)]]
        : [["small", [it.year, "tillagd " + fmtDay(it.added_at)].filter(Boolean).join(" · ")]];
      frag.appendChild(card(it, function (x) {
        openDetail(root, episodes ? (x.show_rating_key || x.rating_key) : x.rating_key, x.title);
      }, { lines: lines }));
    });
    grid.appendChild(frag);
    }
    await load(false);
  }

  /* ---------- Requests ---------- */
  var ICON = { done: "✓", current: "●", todo: "○", failed: "✕" };

  /* ---------- Requests: fyra teman (A stegrad, B tidslinje, C lista + panel, D kompakt tabell) ----------
     Bara admin väljer tema (Anslutningar). Inga namn på tjänsterna bakom – bara vad som händer. */
  var RQ_TZ = "Europe/Stockholm";
  var RQ_DAYS = ["sön", "mån", "tis", "ons", "tors", "fre", "lör"];
  var RQ_MON = ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"];
  function rqParts(ts) {
    var p = {};
    new Intl.DateTimeFormat("sv-SE", { timeZone: RQ_TZ, year: "numeric", month: "numeric", day: "numeric", weekday: "short",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(new Date(ts * 1000)).forEach(function (x) { p[x.type] = x.value; });
    var d = new Date(Date.UTC(+p.year, +p.month - 1, +p.day));
    return { y: +p.year, m: +p.month, d: +p.day, wd: RQ_DAYS[d.getUTCDay()], hm: p.hour + ":" + p.minute,
             key: p.year + "-" + p.month + "-" + p.day };
  }
  function rqDayDiff(ts) {
    var a = rqParts(ts), b = rqParts(Date.now() / 1000);
    return Math.round((Date.UTC(b.y, b.m - 1, b.d) - Date.UTC(a.y, a.m - 1, a.d)) / 86400000);
  }
  function rqShort(ts) {          // "mån 19:02" (senaste veckan), annars "1 dec 19:02"
    if (!ts) return "";
    var p = rqParts(ts), dd = rqDayDiff(ts);
    return (dd >= 0 && dd < 6 ? p.wd : p.d + " " + RQ_MON[p.m - 1]) + " " + p.hm;
  }
  function rqLong(ts) {           // "mån 1 dec 19:02"
    if (!ts) return "";
    var p = rqParts(ts);
    return p.wd + " " + p.d + " " + RQ_MON[p.m - 1] + " " + p.hm;
  }
  function rqDay(ts) {            // "idag", "igår", "mån", "1 dec"
    if (!ts) return "";
    var dd = rqDayDiff(ts), p = rqParts(ts);
    return dd <= 0 ? "idag " + p.hm : dd === 1 ? "igår" : dd < 6 ? p.wd : p.d + " " + RQ_MON[p.m - 1];
  }
  function rqIn(sec) {
    var m = Math.max(1, Math.round(sec / 60));
    if (m < 60) return m + " min";
    var h = Math.floor(m / 60); m = m % 60;
    return h + " h" + (m ? " " + m + " min" : "");
  }
  function rqEta(dl) {           // "klar ca 20:06 (om 14 min)"
    if (!dl || !dl.eta_at) return null;
    var left = dl.eta_at - Date.now() / 1000;
    if (left < 30) return "klar alldeles strax";
    return "klar ca " + rqParts(dl.eta_at).hm + (rqDayDiff(dl.eta_at) < 0 ? " (" + rqShort(dl.eta_at) + ")" : "") + " (om " + rqIn(left) + ")";
  }
  var RQ_STATUS_TONE = { done: "green", problem: "red", pending: "amber", active: "blue" };
  function rqNow(it, short) {     // text + färg för "Nu"
    var dl = it.download, t = it.now;
    if (it.status === "done") return { text: "I Plex" + (it.steps[5].at ? " · " + rqDay(it.steps[5].at) : ""), tone: "green" };
    if (it.status === "problem") {
      var f = it.steps.filter(function (s) { return s.state === "failed"; })[0];
      if (f && f.key === "found") return { text: short ? "Söker · ingen träff" : "Ingen bra version hittades", tone: "amber" };
      return { text: t + (f && f.at && f.key === "download" ? " " + rqParts(f.at).hm : ""), tone: "red" };
    }
    if (dl && !dl.stalled && dl.pct != null) {
      var left = dl.eta_at ? dl.eta_at - Date.now() / 1000 : null;
      return { text: short ? "↓ " + dl.pct + " %" + (left > 0 ? " · " + rqIn(left) : "")
                           : "Laddas ner · " + (left > 0 ? "ca " + rqIn(left) + " kvar" : dl.pct + " %"), tone: "blue" };
    }
    if (dl && dl.stalled) return { text: dl.state_text || "Står still", tone: "amber" };
    return { text: t, tone: RQ_STATUS_TONE[it.status] || "blue" };
  }
  function rqChip(it, short) {
    var n = rqNow(it, short);
    return el("span", "rq-chip rq-" + n.tone, n.text);
  }
  function rqFocusStep(it) {      // steget som är intressant just nu
    return it.steps.filter(function (s) { return s.state === "failed"; })[0] ||
      it.steps.filter(function (s) { return s.state === "current"; })[0] ||
      it.steps.slice().reverse().filter(function (s) { return s.state === "done"; })[0] || it.steps[0];
  }
  function rqSearchTxt(s) {       // "senast sökt sön 17:36" under steget Söker
    return s.key === "found" && s.state === "current" && s.last_search ? "senast sökt " + rqShort(s.last_search) : "";
  }
  function rqStepTime(s) {
    if (rqSearchTxt(s)) return rqSearchTxt(s);
    if (!s.at) return s.state === "current" && s.sub ? s.sub : "";
    return rqShort(s.at);
  }
  function rqRows(rows) {
    var dl = el("dl", "rq-dl");
    rows.forEach(function (r) {
      if (r[1] == null || r[1] === "") return;
      dl.appendChild(el("dt", null, r[0]));
      var dd = el("dd"); if (typeof r[1] === "string") dd.textContent = r[1]; else dd.appendChild(r[1]); dl.appendChild(dd);
    });
    return dl;
  }
  function rqBar(pct, cls) {
    var bar = el("div", "rq-pbar" + (cls ? " " + cls : "")), f = el("span");
    bar.setAttribute("role", "progressbar"); bar.setAttribute("aria-valuenow", pct || 0);
    bar.setAttribute("aria-valuemin", "0"); bar.setAttribute("aria-valuemax", "100");
    f.style.width = Math.max(0, Math.min(100, pct || 0)) + "%"; bar.appendChild(f); return bar;
  }

  async function requestsView(root) {
    root.classList.add("fd-narrow", "rq-root");
    document.title = "Önskemål | Filmkväll";
    var head = el("div", "req-head");
    head.appendChild(el("h1", null, "Önskemål"));
    var lead = el("p", "lead", "Dina önskningar steg för steg: begärd, godkänd, hittad, laddas ner, klar och i Plex.");
    var scopeNav = el("nav", "libtabs"); scopeNav.hidden = true; scopeNav.setAttribute("aria-label", "Visa");
    var filterNav = el("nav", "libtabs rq-filter"); filterNav.setAttribute("aria-label", "Filtrera");
    var note = el("p", "msg"); note.setAttribute("role", "status");
    var box = el("div", "rq-box");
    var empty = el("p", "msg"); empty.hidden = true;
    [head, lead, scopeNav, filterNav, note, box, empty].forEach(function (n) { root.appendChild(n); });

    var qs = new URLSearchParams(location.search);
    var scope = qs.get("scope");
    if (scope === "wanted") { root.innerHTML = ""; return wantedView(root); }
    if (scope === "torrents") { root.innerHTML = ""; return torrentStatusView(root); }
    var visa = qs.get("visa");                         // pagar | klara | problem
    if (visa === "pagaende") visa = "pagar";
    var DATA = null, selected = qs.get("id"), openStep = {};
    var FILTERS = [["", "Alla", function () { return true; }],
      ["pagar", "Pågår", function (i) { return i.status === "active" || i.status === "pending"; }],
      ["klara", "Klara", function (i) { return i.status === "done"; }],
      ["problem", "Problem", function (i) { return i.status === "problem"; }]];

    async function search(it, btn) {
      if (btn) { btn.disabled = true; btn.textContent = "Söker …"; }
      try {
        var r = await api("/api/local/requests/item/" + encodeURIComponent(it.id) + "/search", { method: "POST" });
        note.className = "msg"; note.textContent = it.title + ": " + (r.detail || "söker igen");
        await load(true);
      } catch (e) {
        if (btn) { btn.disabled = false; btn.textContent = "⟳ Sök igen"; }
        note.className = "msg error"; note.textContent = e.message;
      }
    }
    async function remove(it, btn) {
      var other = DATA.scope === "all" && !it.mine && it.requested_by ? " (begärd av " + it.requested_by + ")" : "";
      var msg = "Ta bort önskan om " + it.title + other + "?\n\n" +
        (it.status === "done" ? "Titeln finns redan i Plex och ligger kvar där – bara önskan tas bort."
                              : "Pågår sökning eller nedladdning stoppas den.") +
        (DATA.flow === "arr" && !DATA.is_admin ? "\n\nÖnskan räknas ändå mot din veckogräns." : "");
      if (!confirm(msg)) return;
      if (btn) { btn.disabled = true; btn.textContent = "Tar bort …"; }
      try {
        var r = await api("/api/local/requests/item/" + encodeURIComponent(it.id), { method: "DELETE" });
        note.className = "msg"; note.textContent = it.title + ": " + (r.detail || "borttagen");
        if (selected === it.id) selected = null;
      } catch (e) {
        if (btn) { btn.disabled = false; btn.textContent = "Ta bort"; }
        alert(e.message); return;
      }
      load(true);
    }
    function actions(it, opts) {
      opts = opts || {};
      var row = el("div", "rq-actions");
      if (it.can_search && !opts.noSearch) {
        var s = el("button", "btn small-btn rq-btn-search", "⟳ Sök igen"); s.type = "button";
        s.addEventListener("click", function (e) { e.stopPropagation(); search(it, s); }); row.appendChild(s);
      }
      if (it.deletable && !opts.noDelete) {
        var d = el("button", "btn small-btn rq-btn-del", "Ta bort"); d.type = "button";
        d.addEventListener("click", function (e) { e.stopPropagation(); remove(it, d); }); row.appendChild(d);
      }
      if (DATA && DATA.is_admin && !opts.noDelete && it.media_type !== "tv" && it.movie_id && it.steps
          && it.steps[4].state === "done" && it.steps[5].state !== "done") {
        row.appendChild(syncNowBtn(it.movie_id, function () { load(true).catch(function () {}); }));
      }
      var findBtn = null;
      if (DATA && DATA.is_admin && !opts.noDelete && it.steps && it.steps[5].state !== "done") {
        findBtn = el("button", "btn small-btn rq-btn-find", "🔎 Hitta i Plex"); findBtn.type = "button";
        findBtn.title = "Koppla önskan till en titel som redan finns i Plex";
        row.appendChild(findBtn);
      }
      var out = DATA && DATA.is_admin && !opts.noDelete && it.shared_with ? shareBox(it, row) : row;
      if (!findBtn) return out;
      // Admin: öppnar sök- och kopplingsrutan direkt under knapparna
      var wrap = el("div", "rq-find");
      var holder = el("div", "rq-find-box"); holder.hidden = true;
      wrap.appendChild(out); wrap.appendChild(holder);
      function show() { linkOpen = it.id; holder.innerHTML = ""; holder.appendChild(plexAdmin(it)); holder.hidden = false; }
      findBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        if (holder.hidden) show(); else { linkOpen = null; holder.hidden = true; holder.innerHTML = ""; }
      });
      if (linkOpen === it.id && findOpen === it.id) show();
      findBtn.addEventListener("click", function () { findOpen = holder.hidden ? null : it.id; });
      return wrap;
    }
    var findOpen = null;                                // önskan vars Hitta i Plex-ruta är öppen
    /* ⚑ Rapportera fel: på varje önskan tills den finns i Plex. Hamnar hos admin under Meddelanden. */
    var repOpen = null;
    function reqReport(it, compact) {
      var box = el("div", "tg-report rq-report");
      var r = DATA && DATA.reports && DATA.reports[it.id];
      if (r) {
        var lab = r.status === "open" ? "⚑ Felanmäld – admin tittar på det" : r.status === "fixed" ? "✓ Admin har åtgärdat felanmälan" : "Admin: går inte att åtgärda";
        box.appendChild(el("p", "small tg-rep-state " + r.status, lab));
        if (r.reply) box.appendChild(el("p", "small tg-rep-reply", "Svar: " + r.reply));
        if (r.status === "open") return box;
      }
      if (it.status === "done" || !(it.mine || it.shared || (DATA && DATA.is_admin))) return r ? box : null;
      if (repOpen !== it.id) {
        if (compact) return r ? box : null;
        var b = el("button", "btn small-btn tg-rep-btn", r ? "⚑ Felanmäl igen" : "⚑ Rapportera fel"); b.type = "button";
        b.title = "Säg till admin att något har gått fel med nedladdningen";
        b.addEventListener("click", function (e) { e.stopPropagation(); repOpen = it.id; render(); });
        box.appendChild(b);
        return box;
      }
      var f = el("form", "tg-rep-form");
      f.appendChild(el("p", "small", "Admin får en notis och tittar på " + (it.media_type === "tv" ? "serien" : "filmen") + ". Skriv gärna vad som är fel, till exempel att den står still, är fel film eller har dålig kvalitet."));
      var ta = el("textarea"); ta.rows = 2; ta.maxLength = 1000; ta.placeholder = "Vad är fel? (valfritt)"; ta.setAttribute("aria-label", "Vad är fel");
      f.appendChild(ta);
      var acts = el("div", "ml-acts");
      var send = el("button", "btn small-btn primary", "Skicka till admin"); send.type = "submit";
      var cancel = el("button", "btn small-btn", "Avbryt"); cancel.type = "button";
      cancel.addEventListener("click", function () { repOpen = null; render(); });
      acts.appendChild(send); acts.appendChild(cancel); f.appendChild(acts);
      var m = el("p", "small"); m.setAttribute("role", "status"); f.appendChild(m);
      f.addEventListener("submit", async function (e) {
        e.preventDefault(); send.disabled = true; m.className = "small"; m.textContent = "Skickar …";
        try {
          var res = await api("/api/local/requests/item/" + encodeURIComponent(it.id) + "/report", { method: "POST", body: JSON.stringify({ body: ta.value }) });
          DATA.reports = DATA.reports || {}; DATA.reports[it.id] = res.report; repOpen = null; render();
        } catch (err) { send.disabled = false; m.className = "small error"; m.textContent = err.message; }
      });
      box.appendChild(f);
      setTimeout(function () { ta.focus(); }, 0);
      return box;
    }
    function addReport(parent, it, compact) { var b = reqReport(it, compact); if (b) parent.appendChild(b); }
    // Admin: visa önskan för andra användare (hamnar under deras Mina önskemål). Inget skickas i deras namn.
    var shareUsers = null, shareOpen = null;
    function shareBox(it, row) {
      var wrap = el("div", "rq-share");
      var b = el("button", "btn small-btn", "👥 Visa för …"); b.type = "button"; row.appendChild(b);
      wrap.appendChild(row);
      var who = el("p", "small rq-share-who"); wrap.appendChild(who);
      function paintWho() {
        who.textContent = it.shared_with.length ? "Visas även för: " + it.shared_with.map(function (x) { return x.name; }).join(", ") : "";
        who.hidden = !it.shared_with.length;
      }
      paintWho();
      var panel = el("div", "rq-share-panel"); panel.hidden = true; wrap.appendChild(panel);
      async function open() {
        shareOpen = it.id; panel.hidden = false; panel.textContent = "Hämtar användare …";
        try { shareUsers = shareUsers || await api("/api/local/requests/share-users"); }
        catch (er) { panel.textContent = er.message; return; }
        panel.textContent = "";
        panel.appendChild(el("p", "small", "Önskan visas under deras Mina önskemål. De kan följa den men inte ta bort den."));
        var q = el("input", "rq-share-q"); q.type = "search"; q.placeholder = "Sök namn eller e-post"; panel.appendChild(q);
        var list = el("div", "rq-share-list"); panel.appendChild(list);
        var chosen = {}; it.shared_with.forEach(function (x) { chosen[x.id] = true; });
        shareUsers.forEach(function (x) {
          var lab = el("label", "rq-share-item");
          var cb = el("input"); cb.type = "checkbox"; cb.checked = !!chosen[x.id];
          cb.addEventListener("change", function () { chosen[x.id] = cb.checked; });
          lab.appendChild(cb);
          var tx = el("span", null, x.name); if (x.email) tx.appendChild(el("small", null, x.email));
          lab.appendChild(tx);
          lab.dataset.s = (x.name + " " + (x.email || "")).toLowerCase();
          list.appendChild(lab);
        });
        q.addEventListener("input", function () {
          var v = q.value.trim().toLowerCase();
          Array.prototype.forEach.call(list.children, function (l) { l.hidden = v && l.dataset.s.indexOf(v) < 0; });
        });
        var bar = el("div", "rq-actions");
        var save = el("button", "btn small-btn rq-btn-search", "Spara"); save.type = "button";
        var cancel = el("button", "btn small-btn", "Avbryt"); cancel.type = "button";
        var msg = el("p", "small"); msg.hidden = true;
        bar.appendChild(save); bar.appendChild(cancel); panel.appendChild(bar); panel.appendChild(msg);
        cancel.addEventListener("click", function (e) { e.stopPropagation(); shareOpen = null; panel.hidden = true; });
        save.addEventListener("click", async function (e) {
          e.stopPropagation(); save.disabled = true;
          var ids = shareUsers.filter(function (x) { return chosen[x.id]; }).map(function (x) { return x.id; });
          try {
            var r = await api("/api/local/requests/item/" + encodeURIComponent(it.id) + "/share",
              { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ user_ids: ids }) });
            it.shared_with = r.shared_with; paintWho(); shareOpen = null; panel.hidden = true;
          } catch (er) { msg.hidden = false; msg.className = "small error"; msg.textContent = er.message; save.disabled = false; }
        });
        q.focus();
      }
      b.addEventListener("click", function (e) { e.stopPropagation(); if (panel.hidden) open(); else { shareOpen = null; panel.hidden = true; } });
      panel.addEventListener("click", function (e) { e.stopPropagation(); });
      if (shareOpen === it.id) open();
      return wrap;
    }
    // Admin: tvinga genomsökning av Plex-biblioteket, eller koppla önskan till en titel som redan finns i Plex
    var linkOpen = null;                                // id för önskan vars kopplingsruta är öppen
    function plexAdmin(it) {
      var done = it.steps[5].state === "done";
      var box = el("div", "rq-padmin");
      if (!done) box.appendChild(el("p", "small", "Finns titeln redan i Plex men syns inte här? Sök igenom biblioteket nu, " +
        "eller koppla önskan till rätt titel i Plex om sökningen inte hittar den."));
      var row = el("div", "rq-actions");
      var out = el("p", "small rq-padmin-msg"); out.hidden = true;
      if (!done) {
        var sc = el("button", "btn small-btn", "⟳ Sök igenom Plex nu"); sc.type = "button";
        sc.addEventListener("click", async function (e) {
          e.stopPropagation(); sc.disabled = true; sc.textContent = "Söker igenom Plex …";
          out.hidden = false; out.className = "small rq-padmin-msg"; out.textContent = "Plex söker igenom biblioteket. Det tar upp till en halv minut.";
          try {
            var r = await api("/api/local/requests/item/" + encodeURIComponent(it.id) + "/plex-scan", { method: "POST" });
            out.textContent = r.detail;
            if (r.found) { note.className = "msg"; note.textContent = it.title + ": finns nu i Plex."; linkOpen = null; load(true); return; }
          } catch (er) { out.className = "small rq-padmin-msg error"; out.textContent = er.message; }
          sc.disabled = false; sc.textContent = "⟳ Sök igenom Plex nu";
        });
        row.appendChild(sc);
      }
      var lk = el("button", "btn small-btn", done ? "Fel titel? Koppla om" : "🔗 Koppla till titel i Plex"); lk.type = "button";
      row.appendChild(lk);
      box.appendChild(row); box.appendChild(out);
      var panel = el("div", "rq-link"); panel.hidden = true; box.appendChild(panel);
      function openPanel() {
        linkOpen = it.id; panel.hidden = false; panel.innerHTML = "";
        var form = el("form", "rq-link-form");
        var inp = el("input"); inp.type = "search"; inp.value = it.title; inp.setAttribute("aria-label", "Sök titel i Plex eller klistra in länk från Plex");
        inp.placeholder = "Titel, eller klistra in länken från Plex";
        var go = el("button", "btn small-btn", "Sök"); go.type = "submit";
        var cl = el("button", "btn small-btn", "Stäng"); cl.type = "button";
        cl.addEventListener("click", function (e) { e.stopPropagation(); linkOpen = null; panel.hidden = true; });
        form.appendChild(inp); form.appendChild(go); form.appendChild(cl);
        var list = el("ul", "rq-link-list");
        panel.appendChild(form);
        panel.appendChild(el("p", "small rq-link-tip", "Tips: öppna filmen i Plex, kopiera adressen i webbläsaren och klistra in den här."));
        panel.appendChild(list);
        inp.addEventListener("paste", function () { setTimeout(function () { if (/library(\/|%2F)metadata/i.test(inp.value)) find(); }, 0); });
        var first = true;
        async function find() {
          list.innerHTML = ""; list.appendChild(el("li", "small", "Söker i Plex …"));
          try {
            // Första sökningen låter servern prova både svensk titel och originaltitel
            var qs = first ? "" : "?q=" + encodeURIComponent(inp.value);
            first = false;
            var r = await api("/api/local/requests/item/" + encodeURIComponent(it.id) + "/plex-candidates" + qs);
            list.innerHTML = "";
            if (!r.results.length) list.appendChild(el("li", "small", "Inget i Plex matchar \u201d" + r.query + "\u201d. Prova ett kortare ord."));
            r.results.forEach(function (c) {
              var li = el("li");
              var img = el("img"); img.alt = ""; img.loading = "lazy"; img.src = c.thumb || "/favicon.svg?v=4"; li.appendChild(img);
              var t = el("div", "rq-link-t");
              t.appendChild(el("strong", null, c.title + (c.year ? " (" + c.year + ")" : "")));
              t.appendChild(el("span", "small", [c.library, c.seasons ? c.seasons + (c.seasons === 1 ? " säsong" : " säsonger") : null,
                c.episodes ? c.episodes + " avsnitt" : null].filter(Boolean).join(" · ")));
              li.appendChild(t);
              if (c.current) li.appendChild(el("span", "small rq-link-cur", "Kopplad"));
              else {
                var b = el("button", "btn small-btn primary", "Koppla"); b.type = "button";
                b.addEventListener("click", async function (e) {
                  e.stopPropagation();
                  if (!confirm("Koppla önskan om " + it.title + " till " + c.title + (c.year ? " (" + c.year + ")" : "") + " i " + c.library + "?")) return;
                  b.disabled = true; b.textContent = "Kopplar …";
                  try {
                    var res = await api("/api/local/requests/item/" + encodeURIComponent(it.id) + "/plex-link",
                      { method: "POST", body: JSON.stringify({ rating_key: c.rating_key }) });
                    note.className = "msg"; note.textContent = it.title + ": " + res.detail;
                    linkOpen = null; load(true);
                  } catch (er) { b.disabled = false; b.textContent = "Koppla"; alert(er.message); }
                });
                li.appendChild(b);
              }
              list.appendChild(li);
            });
          } catch (er) { list.innerHTML = ""; list.appendChild(el("li", "small error", er.message)); }
        }
        form.addEventListener("submit", function (e) { e.preventDefault(); e.stopPropagation(); find(); });
        form.addEventListener("click", function (e) { e.stopPropagation(); });
        find();
      }
      lk.addEventListener("click", function (e) { e.stopPropagation(); if (panel.hidden) openPanel(); else { linkOpen = null; panel.hidden = true; } });
      if (linkOpen === it.id) openPanel();
      return box;
    }
    // I Plex: server, bibliotek, kvalitet, speltid och knapparna Spela här (alla) / Spela i Plex (bara Plex-konton)
    function plexBlock(it) {
      var wrap = el("div", "rq-plexinfo");
      var p = it.plex || {};
      var q = el("span", null, it.quality || "…");
      wrap.appendChild(rqRows([["Server", p.server || "Plex"], ["Bibliotek", p.library || "–"], ["Kvalitet", q],
                               ["I Plex sedan", it.steps[5].at ? rqLong(it.steps[5].at) : null]]));
      var btns = el("div", "rq-actions");
      if (p.rating_key && window.fdPlay) {
        var play = el("button", "btn small-btn primary", "▶ Spela här"); play.type = "button";
        play.addEventListener("click", function (e) { e.stopPropagation(); window.fdPlay(p.rating_key, { title: it.title }); });
        btns.appendChild(play);
      }
      if (p.open_url) {
        var a = el("a", "btn small-btn", "▶ Spela i Plex"); a.href = p.open_url; a.target = "_blank"; a.rel = "noopener";
        a.addEventListener("click", function (e) { e.stopPropagation(); });
        btns.appendChild(a);
      }
      wrap.appendChild(btns);
      if (p.rating_key) {
        api("/api/local/plex/items/" + encodeURIComponent(p.rating_key)).then(function (d) {
          var bits = [d.video, d.duration].filter(Boolean);
          q.textContent = bits.join(" · ") || it.quality || "–";
          if (d.plex_url && !p.open_url) {
            var a2 = el("a", "btn small-btn", "▶ Spela i Plex"); a2.href = d.plex_url; a2.target = "_blank"; a2.rel = "noopener"; btns.appendChild(a2);
          }
        }).catch(function () { q.textContent = it.quality || "–"; });
      }
      return wrap;
    }
    // Detaljer för ett steg (klick på steget)
    function stepDetail(it, s, withActions) {
      var d = el("div", "rq-detail-box rq-" + (s.state === "failed" ? "red" : s.state === "current" ? "blue" : "green"));
      d.appendChild(el("h4", null, s.label));
      var dl = it.download;
      if (s.key === "download" && dl && s.state === "current") {
        d.appendChild(rqBar(dl.pct));
        var eta = rqEta(dl);
        d.appendChild(rqRows([["Förlopp", dl.pct != null ? dl.pct + " %" : null],
          ["Klar ca", dl.stalled ? (dl.state_text || "står still just nu") : eta ? eta.replace(/^klar ca /, "") + (dl.speed ? " · " + dl.speed : "") : "räknas ut …"],
          ["Storlek", dl.size_total ? (dl.size_done || "0") + " av " + dl.size_total : null],
          ["Kvalitet", dl.quality || it.quality], ["Startade", s.at ? rqShort(s.at) : null]]));
      } else if (s.key === "plex" && s.state === "done") {
        d.appendChild(plexBlock(it));
      } else if (s.state === "failed") {
        d.appendChild(rqRows([["När", s.at ? rqLong(s.at) : null]]));
        d.appendChild(el("p", "small", s.sub ? s.sub[0].toUpperCase() + s.sub.slice(1) + "." :
          it.can_search ? "Tryck Sök igen för att försöka igen." :
          s.key === "approved" && s.label === "Nekad" ? "Önskan godkändes inte." : "Ta bort önskan och önska igen från film- eller seriesidan."));
      } else if (s.state === "current" && s.key !== "download") {
        d.appendChild(el("p", "small", {
          approved: s.label === "Tas emot"
            ? (/inte plockats/.test(s.sub || "")
              ? "Önskan har inte plockats upp än. Den brukar tas emot inom några minuter." +
                (DATA && DATA.is_admin ? " Kontrollera att kontot får önska automatiskt från sin bevakningslista i Plex." : " Kontakta administratören om det dröjer.")
              : "Önskan är mottagen och skickas vidare automatiskt inom några minuter. Sedan startar sökningen.")
            : "En administratör behöver godkänna önskan innan sökningen startar.",
          found: "Letar efter en bra version. Det kan ta en stund om titeln är ny eller ovanlig.",
          done: "Filen läggs in i biblioteket.",
          plex: s.sub && /letar/.test(s.sub) ? "Klar och sparad. Sidan letar efter den i Plex var 5:e minut i upp till en timme."
                                             : "Klar och sparad – syns i Plex efter nästa genomsökning av biblioteket."
        }[s.key] || s.sub || ""));
        if (s.key === "found" && s.last_search)
          d.appendChild(rqRows([["Senaste sökning", rqLong(s.last_search) + (s.last_search_note ? " (" + s.last_search_note + ")" : "")]]));
        if (s.at) d.appendChild(rqRows([["Sedan", rqLong(s.at)]]));
      } else if (s.state === "todo") {
        d.appendChild(el("p", "small", "Inte än."));
      } else {
        d.appendChild(rqRows([["Tid", s.at ? rqLong(s.at) : null],
          [s.key === "approved" ? "Godkänd av" : "Av", s.key === "requested" || s.key === "approved" ? s.by : null],
          [s.key === "approved" ? "Väntetid" : s.key === "download" ? "Storlek och tid" : s.key === "plex" ? "Bibliotek" : "Kvalitet",
           s.key === "found" || s.key === "done" ? (s.sub || it.quality) : s.sub]]));
      }
      if (withActions && (s.key !== "plex" || s.state !== "done")) d.appendChild(actions(it, { noDelete: true }));
      if (s.key === "plex" && DATA && DATA.is_admin) d.appendChild(plexAdmin(it));
      return d;
    }
    function header(it, withChip) {
      var h = el("div", "rq-head2");
      var img = el("img", "rq-poster2"); img.src = it.poster_url || "/favicon.svg?v=4"; img.alt = ""; img.loading = "lazy";
      h.appendChild(img);
      var t = el("div", "rq-ht");
      var title = el(it.url ? "a" : "span", "rq-title2"); if (it.url) title.href = it.url;
      title.appendChild(document.createTextNode(it.title)); if (it.year) title.appendChild(el("span", "rq-year", " (" + it.year + ")"));
      t.appendChild(title);
      t.appendChild(el("div", "rq-meta", [it.shared && it.shared_by ? "Önskad åt dig av " + it.shared_by : it.requested_by ? "Begärd av " + it.requested_by : "Begärd",
        it.quality ? it.quality.split(" · ")[0] : null, it.media_type === "tv" ? "Serie" : null].filter(Boolean).join(" · ")));
      h.appendChild(t);
      if (withChip !== false) h.appendChild(rqChip(it));
      return h;
    }

    /* A · Stegrad */
    function themeA(items) {
      var ul = el("ul", "rq-list rq-a");
      items.forEach(function (it) {
        var li = el("li", "rq-card");
        li.appendChild(header(it));
        var row = el("ol", "rq-stepper");
        var focus = openStep[it.id] || rqFocusStep(it).key;
        var panel = el("div", "rq-panel-slot");
        it.steps.forEach(function (s, i) {
          var st = el("li", "rq-st " + s.state + (s.key === focus ? " sel" : ""));
          var b = el("button", "rq-st-btn"); b.type = "button";
          b.setAttribute("aria-expanded", s.key === focus ? "true" : "false");
          b.appendChild(el("span", "rq-st-dot", s.state === "done" ? "✓" : s.state === "failed" ? "!" : s.state === "current" && s.key === "download" ? "↓" : String(i + 1)));
          b.appendChild(el("span", "rq-st-label", s.label));
          b.appendChild(el("span", "rq-st-time", s.key === "download" && s.state === "current" && it.download && it.download.pct != null
            ? it.download.pct + " %" + (s.at ? " · " + rqParts(s.at).hm : "") : rqStepTime(s)));
          b.addEventListener("click", function () { openStep[it.id] = s.key; render(); });
          st.appendChild(b); row.appendChild(st);
        });
        li.appendChild(row);
        var fs = it.steps.filter(function (x) { return x.key === focus; })[0];
        panel.appendChild(stepDetail(it, fs, true));
        li.appendChild(panel);
        if (it.deletable) li.appendChild(actions(it, { noSearch: true }));
        addReport(li, it);
        ul.appendChild(li);
      });
      return ul;
    }

    /* B · Tidslinje */
    function themeB(items) {
      var ul = el("ul", "rq-list rq-b");
      items.forEach(function (it) {
        var li = el("li", "rq-card");
        li.appendChild(header(it));
        var tl = el("ol", "rq-tl");
        var evs = it.events.slice();
        var cur = it.steps.filter(function (s) { return s.state === "current" || (s.state === "failed" && !s.at); })[0];
        if (cur && !evs.some(function (e) { return e.step === cur.key && (e.state === "current" || e.state === "failed"); }))
          evs.push({ at: null, text: cur.label + (cur.key === "found" && cur.state === "current" ? " …" : ""), step: cur.key, state: cur.state, sub: cur.sub });
        var openKey = openStep[it.id];
        if (openKey == null) openKey = evs.length - 1;
        evs.forEach(function (e, idx) {
          var row = el("li", "rq-tl-row " + (e.state || "done") + (idx === openKey ? " open" : ""));
          var b = el("button", "rq-tl-btn"); b.type = "button"; b.setAttribute("aria-expanded", idx === openKey ? "true" : "false");
          b.appendChild(el("span", "rq-tl-dot"));
          var tx = el("span", "rq-tl-text", e.text); b.appendChild(tx);
          if (e.sub && e.state !== "done") b.appendChild(el("span", "rq-tl-sub", e.sub));
          b.appendChild(el("span", "rq-tl-time", e.at ? rqLong(e.at) + (e.sub && e.state === "done" ? " · " + e.sub : "") : ""));
          b.addEventListener("click", function () { openStep[it.id] = idx === openKey ? -1 : idx; render(); });
          row.appendChild(b);
          if (idx === openKey) {
            var s = it.steps.filter(function (x) { return x.key === e.step; })[0];
            if (s) row.appendChild(stepDetail(it, s));
          }
          tl.appendChild(row);
        });
        li.appendChild(tl);
        li.appendChild(actions(it));
        addReport(li, it);
        ul.appendChild(li);
      });
      return ul;
    }

    /* C · Lista + detaljpanel */
    function themeC(items) {
      var wrap = el("div", "rq-c" + (selected ? " has-sel" : ""));
      var list = el("ul", "rq-c-list");
      if (!selected || !items.some(function (i) { return i.id === selected; })) {
        if (matchMedia("(min-width: 760px)").matches && items.length) selected = items[0].id; else selected = null;
      }
      items.forEach(function (it) {
        var li = el("li", "rq-c-card" + (it.id === selected ? " sel" : ""));
        var b = el("button", "rq-c-btn"); b.type = "button";
        var img = el("img", "rq-poster3"); img.src = it.poster_url || "/favicon.svg?v=4"; img.alt = ""; img.loading = "lazy";
        b.appendChild(img);
        var t = el("span", "rq-c-txt");
        t.appendChild(el("span", "rq-c-title", it.title));
        if (DATA.scope === "all" && it.requested_by) t.appendChild(el("span", "rq-c-who", it.requested_by));
        t.appendChild(rqChip(it, true));
        b.appendChild(t);
        b.addEventListener("click", function () { selected = it.id; wrap.classList.add("has-sel"); render(); });
        li.appendChild(b); list.appendChild(li);
      });
      wrap.appendChild(list);
      var it = items.filter(function (i) { return i.id === selected; })[0];
      var panel = el("section", "rq-c-panel");
      if (it) {
        var back = el("button", "btn small-btn rq-c-back", "← Alla önskemål"); back.type = "button";
        back.addEventListener("click", function () { selected = null; wrap.classList.remove("has-sel"); render(); });
        panel.appendChild(back);
        var h = el("h2", "rq-c-h"); h.appendChild(document.createTextNode(it.title));
        if (it.year) h.appendChild(el("span", "rq-year", " (" + it.year + ")"));
        panel.appendChild(h);
        panel.appendChild(el("div", "rq-meta", (it.shared && it.shared_by ? "Önskad åt dig av " + it.shared_by : it.requested_by ? "Begärd av " + it.requested_by : "") + (it.media_type === "tv" ? " · Serie" : "")));
        var tbl = el("div", "rq-c-steps");
        it.steps.forEach(function (s) {
          var r = el("button", "rq-c-step " + s.state + (openStep[it.id] === s.key ? " open" : "")); r.type = "button";
          var BASE = { requested: "Begärd", approved: "Godkänd", found: "Hittad", download: "Laddas ner", done: "Klar", plex: "I Plex" };
          r.appendChild(el("span", "rq-c-sl", BASE[s.key] || s.label));
          var val = "";
          if (s.key === "download" && s.state === "current" && it.download) {
            var eta = rqEta(it.download);
            val = (it.download.pct != null ? it.download.pct + " %" : "") + (eta ? " · " + eta : "");
          } else if (s.at) {
            val = rqShort(s.at) + (s.by && s.key !== "requested" ? " · " + s.by : s.by ? " · " + s.by : "") +
              (s.key === "found" && s.sub ? " · " + s.sub.split(" · ")[0] : s.key === "approved" && s.sub ? " · " + s.sub : "");
          } else val = s.state === "todo" ? "–" : (rqSearchTxt(s) || s.sub || "");
          if (s.label !== BASE[s.key] && s.state !== "todo" && !(s.key === "download" && s.state === "current"))
            val = s.label + (val && val !== "–" ? " · " + val : "");
          r.appendChild(el("span", "rq-c-sv", val));
          r.addEventListener("click", function () { openStep[it.id] = openStep[it.id] === s.key ? null : s.key; render(); });
          tbl.appendChild(r);
          if (openStep[it.id] === s.key) tbl.appendChild(stepDetail(it, s));
        });
        panel.appendChild(tbl);
        if (it.download && it.download.pct != null && it.status === "active") panel.appendChild(rqBar(it.download.pct));
        if (it.status === "done" && openStep[it.id] !== "plex") panel.appendChild(plexBlock(it));
        panel.appendChild(actions(it));
        addReport(panel, it);
      } else {
        panel.appendChild(el("p", "small", "Välj ett önskemål för att se alla steg."));
      }
      wrap.appendChild(panel);
      return wrap;
    }

    /* D · Kompakt tabell */
    var tipEl = null;
    function hideTip() { if (tipEl) { tipEl.remove(); tipEl = null; } }
    function showTip(anchor, it) {
      hideTip();
      tipEl = el("div", "rq-tip"); tipEl.setAttribute("role", "tooltip");
      it.steps.forEach(function (s) {
        var r = el("div", "rq-tip-row " + s.state);
        r.appendChild(el("b", null, s.label));
        var v = s.key === "download" && s.state === "current" && it.download
          ? (s.at ? "sedan " + rqParts(s.at).hm : "") + (it.download.pct != null ? " · " + it.download.pct + " %" : "")
          : s.at ? rqShort(s.at) + (s.key === "approved" && s.by && s.by !== "automatiskt" ? " (" + s.by + ")" : "") : (s.state === "todo" ? "" : rqSearchTxt(s) || s.sub || "");
        r.appendChild(document.createTextNode(" " + v));
        tipEl.appendChild(r);
      });
      document.body.appendChild(tipEl);
      var rc = anchor.getBoundingClientRect(), tw = tipEl.offsetWidth;
      tipEl.style.left = Math.max(8, Math.min(window.innerWidth - tw - 8, rc.left + window.scrollX)) + "px";
      tipEl.style.top = (rc.bottom + window.scrollY + 6) + "px";
    }
    function themeD(items) {
      var wrap = el("div", "rq-d sec-scroll");
      var t = el("table", "rq-table");
      var hr = el("tr");
      ["Film", "Steg", "Nu", ""].forEach(function (x) { hr.appendChild(el("th", null, x)); });
      var th = el("thead"); th.appendChild(hr); t.appendChild(th);
      var tb = el("tbody");
      items.forEach(function (it) {
        var tr = el("tr");
        var c1 = el("td", "rq-d-film");
        var a = el(it.url ? "a" : "span", "rq-d-title", it.title); if (it.url) a.href = it.url;
        c1.appendChild(a);
        c1.appendChild(el("span", "rq-d-sub", [it.requested_by, it.quality ? it.quality.split(" · ")[0] : null].filter(Boolean).join(" · ")));
        tr.appendChild(c1);
        var c2 = el("td");
        var bars = el("button", "rq-bars"); bars.type = "button"; bars.setAttribute("aria-label", "Visa tider för " + it.title);
        it.steps.forEach(function (s) { bars.appendChild(el("i", "rq-mini " + s.state)); });
        bars.addEventListener("mouseenter", function () { showTip(bars, it); });
        bars.addEventListener("mouseleave", hideTip);
        bars.addEventListener("focus", function () { showTip(bars, it); });
        bars.addEventListener("blur", hideTip);
        bars.addEventListener("click", function (e) { e.stopPropagation(); if (tipEl) hideTip(); else showTip(bars, it); });
        c2.appendChild(bars); tr.appendChild(c2);
        var c3 = el("td"); c3.appendChild(rqChip(it)); tr.appendChild(c3);
        var c4 = el("td", "rq-d-act");
        if (it.can_search) {
          var s = el("button", "btn small-btn rq-btn-search", "⟳ Sök igen"); s.type = "button";
          s.addEventListener("click", function () { search(it, s); }); c4.appendChild(s);
        } else if (it.status === "done" && it.plex && it.plex.rating_key && window.fdPlay) {
          var p = el("button", "btn small-btn rq-btn-play", "▶"); p.type = "button"; p.title = "Spela här"; p.setAttribute("aria-label", "Spela " + it.title + " här");
          p.addEventListener("click", function () { window.fdPlay(it.plex.rating_key, { title: it.title }); }); c4.appendChild(p);
        }
        var extra = null;
        if (DATA.is_admin && it.steps[5].state !== "done") {
          var pb = el("button", "btn small-btn rq-btn-plex", "Plex …"); pb.type = "button";
          pb.title = "Sök igenom Plex eller koppla till en titel i Plex";
          extra = el("tr", "rq-d-extra"); var xc = el("td"); xc.colSpan = 4; extra.appendChild(xc);
          extra.hidden = linkOpen !== it.id;
          if (!extra.hidden) xc.appendChild(plexAdmin(it));
          pb.addEventListener("click", function () {
            extra.hidden = !extra.hidden; xc.innerHTML = "";
            if (!extra.hidden) xc.appendChild(plexAdmin(it)); else if (linkOpen === it.id) linkOpen = null;
          });
          c4.appendChild(pb);
        }
        var rbox = reqReport(it, true), rrow = null;
        if (it.status !== "done" && !(DATA.reports && DATA.reports[it.id] && DATA.reports[it.id].status === "open") && repOpen !== it.id
            && (it.mine || it.shared || DATA.is_admin)) {
          var rb = el("button", "btn small-btn rq-btn-rep", "⚑"); rb.type = "button";
          rb.title = "Rapportera fel"; rb.setAttribute("aria-label", "Rapportera fel på " + it.title);
          rb.addEventListener("click", function () { repOpen = it.id; render(); }); c4.appendChild(rb);
        }
        if (rbox) { rrow = el("tr", "rq-d-extra"); var rc = el("td"); rc.colSpan = 4; rc.appendChild(rbox); rrow.appendChild(rc); }
        if (it.deletable) {
          var d = el("button", "btn small-btn rq-btn-x", "✕"); d.type = "button"; d.title = "Ta bort"; d.setAttribute("aria-label", "Ta bort " + it.title);
          d.addEventListener("click", function () { remove(it, d); }); c4.appendChild(d);
        }
        tr.appendChild(c4);
        tb.appendChild(tr);
        if (extra) tb.appendChild(extra);
        if (rrow) tb.appendChild(rrow);
      });
      t.appendChild(tb); wrap.appendChild(t);
      return wrap;
    }

    function render() {
      hideTip();
      var data = DATA;
      filterNav.innerHTML = "";
      FILTERS.forEach(function (o) {
        var n = data.items.filter(o[2]).length;
        var t = el("a", "tab" + ((visa || "") === o[0] ? " active" : ""), o[1] + " " + n);
        var q = new URLSearchParams(location.search); if (o[0]) q.set("visa", o[0]); else q.delete("visa");
        t.href = "/requests" + (q.toString() ? "?" + q.toString() : "");
        if ((visa || "") === o[0]) t.setAttribute("aria-current", "page");
        t.addEventListener("click", function (e) { e.preventDefault(); visa = o[0] || null; history.replaceState({}, "", t.href); render(); });
        filterNav.appendChild(t);
      });
      var f = FILTERS.filter(function (o) { return o[0] === (visa || ""); })[0] || FILTERS[0];
      var items = data.items.filter(f[2]);
      box.innerHTML = "";
      box.className = "rq-box rq-theme-" + data.theme;
      empty.hidden = items.length > 0;
      if (!data.items.length) empty.innerHTML = "Du har inga önskningar än. Öppna en film eller serie som inte finns i Plex och tryck på <b>Önska film</b> eller <b>Önska serie</b>.";
      else empty.textContent = { klara: "Inga klara än.", problem: "Inga problem – allt rullar på.", pagar: "Inget pågår just nu." }[visa] || "Inget att visa.";
      if (!items.length) return;
      box.appendChild(({ A: themeA, B: themeB, D: themeD }[data.theme] || themeC)(items));
    }

    async function load(keepNote) {
      var kept = keepNote ? note.textContent : "";
      if (!keepNote) { note.className = "msg"; note.textContent = DATA ? "" : "Hämtar status …"; }
      var data = await api("/api/local/requests/view?scope=" + encodeURIComponent(scope || "all"));
      DATA = data;
      if (data.downloads_tab != null) rqDownloadsTab = !!data.downloads_tab;
      scopeNav.hidden = false;
      scopeNav.innerHTML = "";
      rqScopes(data.is_admin).forEach(function (o) {
        var t = el("a", "tab" + (o[0] === data.scope ? " active" : ""), o[1]);
        t.href = "/requests?scope=" + o[0] + (visa && o[0] !== "wanted" && o[0] !== "torrents" ? "&visa=" + visa : "");
        if (o[0] === data.scope) t.setAttribute("aria-current", "page");
        scopeNav.appendChild(t);
      });
      if (data.is_admin) {
        lead.textContent = data.scope === "all" ? "Alla användares önskningar steg för steg." : "Dina önskningar steg för steg.";
        var th = el("a", "rq-theme-link", "Tema " + data.theme + " · ändra"); th.href = "/teman#requests-tema";
        lead.appendChild(document.createTextNode(" ")); lead.appendChild(th);
      }
      render();
      note.textContent = kept || data.note || "";
    }
    document.addEventListener("click", function (e) { if (tipEl && !e.target.closest(".rq-bars")) hideTip(); });
    await load();
    // Medan något pågår: uppdatera var 20:e sekund så länge sidan är öppen
    var timer = setInterval(function () {
      if (!document.body.contains(root)) { clearInterval(timer); hideTip(); return; }
      if (document.hidden || !DATA || !DATA.items.some(function (i) { return i.status === "active" || i.status === "pending"; })) return;
      if (document.activeElement && root.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;
      if (linkOpen) return;
      load(true).catch(function () {});
    }, 20000);
  }


  /* Admin: Synka nu – Plex söker igenom filmbiblioteken och sidan hämtar in det nya (film som väntar på Plex). */
  function syncNowBtn(movieId, done) {
    var wrap = el("div", "rq-sync");
    var b = el("button", "btn small-btn rq-btn-sync", "⟳ Synka nu"); b.type = "button";
    b.title = "Be Plex söka igenom filmbiblioteket och uppdatera statusen";
    var msg = el("span", "small rq-sync-msg"); msg.setAttribute("role", "status");
    b.addEventListener("click", async function (e) {
      e.stopPropagation();
      b.disabled = true; b.textContent = "Synkar …";
      msg.className = "small rq-sync-msg"; msg.textContent = "Plex söker igenom filmbiblioteket – det tar några sekunder.";
      try {
        var r = await api("/api/local/plex/sync-movie", { method: "POST", headers: { "Content-Type": "application/json" },
                                                         body: JSON.stringify({ movie_id: movieId || null }) });
        msg.textContent = r.detail;
        b.textContent = "⟳ Synka nu"; b.disabled = false;
        if (r.found && done) setTimeout(done, 1200);
      } catch (er) {
        msg.className = "small rq-sync-msg error"; msg.textContent = er.message;
        b.textContent = "⟳ Synka nu"; b.disabled = false;
      }
    });
    wrap.appendChild(b); wrap.appendChild(msg);
    return wrap;
  }

  /* Flikarna på Önskemål. Nedladdningar (från Torrents) syns för admin och konton med behörigheten torrent. */
  function canTorrent() {
    try { var u = JSON.parse(localStorage.getItem("user") || "null") || {}; return !!(u.is_admin || u.can_torrent); }
    catch (e) { return false; }
  }
  var rqDownloadsTab = null;   // sätts av /api/local/requests: behörighet torrent eller nedladdningar som admin visat
  function rqScopes(isAdmin) {
    var t = isAdmin ? [["all", "Alla användare"], ["mine", "Mina"], ["wanted", "Mest önskat"]]
                    : [["mine", "Mina"], ["wanted", "Mest önskat"]];
    if (isAdmin || canTorrent() || rqDownloadsTab) t.push(["torrents", "Nedladdningar"]);
    return t;
  }

  /* Önskemål → Nedladdningar: det som skickats från Torrents, steg för steg till Plex. */
  async function torrentStatusView(root) {
    root.classList.add("fd-narrow", "rq-root");
    document.title = "Nedladdningar | Filmkväll";
    var head = el("div", "req-head");
    head.appendChild(el("h1", null, "Önskemål"));
    var lead = el("p", "lead", "Det du har laddat ner från Torrents: skickad, laddas ner, packas upp och i Plex.");
    var nav = el("nav", "libtabs"); nav.setAttribute("aria-label", "Visa");
    var note = el("p", "msg"); note.setAttribute("role", "status");
    var list = el("ul", "rq-list rq-a tg-list");
    var empty = el("p", "msg", "Inget har laddats ner de senaste 30 dagarna.");
    empty.hidden = true;
    [head, lead, nav, note, list, empty].forEach(function (n) { root.appendChild(n); });
    var DATA = null, navDone = false;

    function speed(b) {
      if (!b) return null;
      var mb = b / 1e6;
      return mb >= 1 ? mb.toFixed(1).replace(".", ",") + " MB/s" : Math.round(b / 1000) + " kB/s";
    }
    function card(it) {
      var li = el("li", "rq-card tg-card " + it.status);
      var top = el("div", "tg-top");
      var pos = el(it.url ? "a" : "span", "tr-pic");
      if (it.url) pos.href = it.url;
      if (it.poster_url) { var img = el("img"); img.src = it.poster_url; img.alt = ""; img.loading = "lazy"; pos.appendChild(img); }
      else pos.appendChild(el("span", "tr-ph", it.kind === "tv" ? "📺" : "🎬"));
      top.appendChild(pos);
      var info = el("div", "tg-info");
      var h = el("div", "tr-title");
      var t = el(it.url ? "a" : "span", "tr-name", it.name); if (it.url) t.href = it.url; h.appendChild(t);
      if (it.season != null) h.appendChild(el("span", "tr-ep", "S" + String(it.season).padStart(2, "0") + (it.episode != null ? "E" + String(it.episode).padStart(2, "0") : "")));
      else if (it.year) h.appendChild(el("span", "tr-year", "(" + it.year + ")"));
      info.appendChild(h);
      if (it.raw) info.appendChild(el("div", "tr-raw", it.raw));
      var meta = [it.kind === "tv" ? "Serie" : "Film"];
      if (it.quality) meta.push(it.quality);
      meta.push("skickad " + ago(it.at));
      if (it.by) meta.push(it.by === "du" ? "av dig" : "av " + it.by);
      info.appendChild(el("div", "tr-meta", meta.join(" · ")));
      var txt = it.text;
      var d = it.download;
      if (d && d.pct != null && it.steps[1].state === "current") {
        var bits = [d.pct + " %"];
        if (speed(d.speed)) bits.push(speed(d.speed));
        if (d.eta) bits.push("ca " + rqIn(d.eta) + " kvar");
        if (d.seeds != null) bits.push(d.seeds + " " + (d.seeds === 1 ? "källa" : "källor"));
        txt = (txt ? txt + " · " : "") + bits.join(" · ");
      }
      info.appendChild(el("div", "tg-text " + it.status, txt));
      top.appendChild(info);
      li.appendChild(top);
      var row = el("ol", "rq-stepper tg-steps");
      it.steps.forEach(function (s, i) {
        var st = el("li", "rq-st " + s.state);
        var b = el("div", "rq-st-btn");
        b.appendChild(el("span", "rq-st-dot", s.state === "done" ? "✓" : s.state === "failed" ? "!" : s.state === "current" && s.key === "download" ? "↓" : String(i + 1)));
        b.appendChild(el("span", "rq-st-label", s.label));
        b.appendChild(el("span", "rq-st-time", s.key === "download" && s.state === "current" && d && d.pct != null ? d.pct + " %" : ""));
        st.appendChild(b); row.appendChild(st);
      });
      li.appendChild(row);
      if (d && d.pct != null && it.steps[1].state === "current") li.appendChild(rqBar(d.pct));
      if (it.detail) li.appendChild(el("p", "small error tg-detail", it.detail));
      (it.messages || []).forEach(function (m) { li.appendChild(el("p", "small tg-detail", m)); });
      if (d && d.client) li.appendChild(el("p", "small tg-detail", d.client));
      if (DATA.is_admin && it.kind === "movie" && it.steps[2].state === "done" && it.steps[3].state === "current")
        li.appendChild(syncNowBtn(it.movie_id, function () { load(true); }));
      if (it.plex) li.appendChild(plexRows(it));
      li.appendChild(reportBox(it));
      var acts = el("div", "rq-actions tg-acts");
      if (DATA.is_admin && it.lid && window.fdPlexLink) {
        var lk = el("button", "btn small-btn", it.status === "done" ? "Fel titel? Koppla om" : "🔗 Koppla till titel i Plex"); lk.type = "button";
        lk.addEventListener("click", function () { window.fdPlexLink(it.lid, { title: it.name, onDone: function () { load(true); } }); });
        acts.appendChild(lk);
      }
      if (it.deletable) {
        var del = el("button", "btn small-btn rq-btn-del", "Ta bort"); del.type = "button";
        del.addEventListener("click", async function () {
          if (!confirm("Ta bort " + it.name + " ur listan?\n\nDet som redan laddats ner ligger kvar i Plex – bara raden här tas bort.")) return;
          del.disabled = true; del.textContent = "Tar bort …";
          try { await api("/api/local/torrents/downloads/" + encodeURIComponent(it.id), { method: "DELETE" }); load(true); }
          catch (er) { del.disabled = false; del.textContent = "Ta bort"; alert(er.message); }
        });
        acts.appendChild(del);
      }
      if (DATA.is_admin) li.appendChild(shareBox(it, acts));
      else if (acts.children.length) li.appendChild(acts);
      if (!it.mine && !DATA.is_admin) li.appendChild(el("p", "small tg-detail", "Admin visar den här för dig."));
      return li;
    }
    // I Plex: server, bibliotek, kvalitet och Spela här / Spela i Plex (samma som under Mina)
    function plexRows(it) {
      var p = it.plex, box = el("div", "rq-detail-box rq-green tg-plex");
      box.appendChild(el("h4", null, "I Plex"));
      var q = el("span", null, it.quality || "…");
      box.appendChild(rqRows([["Server", p.server || "Plex"], ["Bibliotek", p.library || "–"], ["Kvalitet", q],
                              ["I Plex sedan", p.at ? rqLong(p.at) : null]]));
      var btns = el("div", "rq-actions");
      if (p.rating_key && window.fdPlay) {
        var play = el("button", "btn small-btn primary", "▶ Spela här"); play.type = "button";
        play.addEventListener("click", function () { window.fdPlay(p.rating_key, { title: it.name }); });
        btns.appendChild(play);
      }
      if (p.open_url) {
        var a = el("a", "btn small-btn", "▶ Spela i Plex"); a.href = p.open_url; a.target = "_blank"; a.rel = "noopener";
        btns.appendChild(a);
      }
      box.appendChild(btns);
      if (p.rating_key) api("/api/local/plex/items/" + encodeURIComponent(p.rating_key)).then(function (d) {
        q.textContent = [d.video, d.duration].filter(Boolean).join(" · ") || it.quality || "–";
      }).catch(function () { q.textContent = it.quality || "–"; });
      return box;
    }
    // Admin: visa nedladdningen för andra (de ser den under Önskemål → Nedladdningar)
    var shareUsers = null;
    function shareBox(it, row) {
      var wrap = el("div", "rq-share");
      var b = el("button", "btn small-btn", "👥 Visa för …"); b.type = "button"; row.appendChild(b);
      wrap.appendChild(row);
      var who = el("p", "small rq-share-who"); wrap.appendChild(who);
      function paintWho() {
        who.textContent = it.shared_with.length ? "Visas även för: " + it.shared_with.map(function (x) { return x.name; }).join(", ") : "";
        who.hidden = !it.shared_with.length;
      }
      paintWho();
      var panel = el("div", "rq-share-panel"); panel.hidden = true; wrap.appendChild(panel);
      async function open() {
        formOpen = "share"; panel.hidden = false; panel.textContent = "Hämtar användare …";
        try { shareUsers = shareUsers || await api("/api/local/requests/share-users"); }
        catch (er) { panel.textContent = er.message; return; }
        panel.textContent = "";
        panel.appendChild(el("p", "small", "Nedladdningen visas under deras Önskemål → Nedladdningar. De kan följa den men inte ta bort den."));
        var q = el("input", "rq-share-q"); q.type = "search"; q.placeholder = "Sök namn eller e-post"; panel.appendChild(q);
        var list = el("div", "rq-share-list"); panel.appendChild(list);
        var chosen = {}; it.shared_with.forEach(function (x) { chosen[x.id] = true; });
        shareUsers.forEach(function (x) {
          var lab = el("label", "rq-share-item");
          var cb = el("input"); cb.type = "checkbox"; cb.checked = !!chosen[x.id];
          cb.addEventListener("change", function () { chosen[x.id] = cb.checked; });
          lab.appendChild(cb);
          var tx = el("span", null, x.name); if (x.email) tx.appendChild(el("small", null, x.email));
          lab.appendChild(tx);
          lab.dataset.s = (x.name + " " + (x.email || "")).toLowerCase();
          list.appendChild(lab);
        });
        q.addEventListener("input", function () {
          var v = q.value.trim().toLowerCase();
          Array.prototype.forEach.call(list.children, function (l) { l.hidden = v && l.dataset.s.indexOf(v) < 0; });
        });
        var bar = el("div", "rq-actions");
        var save = el("button", "btn small-btn primary", "Spara"); save.type = "button";
        var cancel = el("button", "btn small-btn", "Avbryt"); cancel.type = "button";
        var msg = el("p", "small"); msg.hidden = true;
        bar.appendChild(save); bar.appendChild(cancel); panel.appendChild(bar); panel.appendChild(msg);
        cancel.addEventListener("click", function () { formOpen = null; panel.hidden = true; });
        save.addEventListener("click", async function () {
          save.disabled = true;
          var ids = shareUsers.filter(function (x) { return chosen[x.id]; }).map(function (x) { return x.id; });
          try {
            var r = await api("/api/local/torrents/downloads/" + encodeURIComponent(it.id) + "/share", { method: "POST", body: JSON.stringify({ user_ids: ids }) });
            it.shared_with = r.shared_with; paintWho(); formOpen = null; panel.hidden = true;
          } catch (er) { msg.hidden = false; msg.className = "small error"; msg.textContent = er.message; save.disabled = false; }
        });
        q.focus();
      }
      b.addEventListener("click", function () { if (panel.hidden) open(); else { formOpen = null; panel.hidden = true; } });
      return wrap;
    }
    /* Felanmälan: tills nedladdningen är helt klar (grön) kan den rapporteras till admin, t.ex. när
       Radarr/Sonarr inte kan importera den av sig själv och någon måste lägga till den för hand. */
    var formOpen = null;
    function reportBox(it) {
      var box = el("div", "tg-report");
      var r = it.report;
      if (r && (r.status === "open" || it.status !== "done")) {
        var lab = r.status === "open" ? "⚑ Felanmäld – admin tittar på det" : r.status === "fixed" ? "✓ Admin har åtgärdat felanmälan" : "Admin: går inte att åtgärda";
        box.appendChild(el("p", "small tg-rep-state " + r.status, lab));
        if (r.reply) box.appendChild(el("p", "small tg-rep-reply", "Svar: " + r.reply));
        if (r.status === "open" || !it.can_report) return box;
      }
      if (!it.can_report) return box;
      if (formOpen !== it.id) {
        var b = el("button", "btn small-btn tg-rep-btn", r ? "⚑ Felanmäl igen" : "⚑ Rapportera fel"); b.type = "button";
        b.title = "Säg till admin att nedladdningen har fastnat, så kan den läggas till för hand";
        b.addEventListener("click", function () { formOpen = it.id; render(); });
        box.appendChild(b);
        return box;
      }
      var f = el("form", "tg-rep-form");
      f.appendChild(el("p", "small", "Admin får en notis och kan lägga till " + (it.kind === "tv" ? "serien" : "filmen") + " för hand (till exempel importera den manuellt i " + (it.kind === "tv" ? "Sonarr" : "Radarr") + ")."));
      var ta = el("textarea"); ta.rows = 2; ta.maxLength = 1000; ta.placeholder = "Vad är fel? (valfritt)"; ta.setAttribute("aria-label", "Vad är fel");
      f.appendChild(ta);
      var acts = el("div", "ml-acts");
      var send = el("button", "btn small-btn primary", "Skicka till admin"); send.type = "submit";
      var cancel = el("button", "btn small-btn", "Avbryt"); cancel.type = "button";
      cancel.addEventListener("click", function () { formOpen = null; render(); });
      acts.appendChild(send); acts.appendChild(cancel); f.appendChild(acts);
      var m = el("p", "small"); m.setAttribute("role", "status"); f.appendChild(m);
      f.addEventListener("submit", async function (e) {
        e.preventDefault(); send.disabled = true; m.className = "small"; m.textContent = "Skickar …";
        try {
          var res = await api("/api/local/torrents/downloads/" + it.id + "/report", { method: "POST", body: JSON.stringify({ body: ta.value }) });
          it.report = res.report; formOpen = null; render();
        } catch (err) { send.disabled = false; m.className = "small error"; m.textContent = err.message; }
      });
      box.appendChild(f);
      setTimeout(function () { ta.focus(); }, 0);
      return box;
    }
    function render() {
      list.innerHTML = "";
      DATA.items.forEach(function (it) { list.appendChild(card(it)); });
      empty.hidden = DATA.items.length > 0;
    }
    async function load(quiet) {
      if (!quiet) { note.className = "msg"; note.textContent = DATA ? "" : "Hämtar status …"; }
      try { DATA = await api("/api/local/torrents/downloads"); note.textContent = ""; rqDownloadsTab = true; }
      catch (e) { note.className = "msg error"; note.textContent = e.message; return; }
      if (!navDone) {
        navDone = true;
        rqScopes(DATA.is_admin).forEach(function (o) {
          var a = el("a", "tab" + (o[0] === "torrents" ? " active" : ""), o[1]);
          a.href = "/requests?scope=" + o[0];
          if (o[0] === "torrents") a.setAttribute("aria-current", "page");
          nav.appendChild(a);
        });
        if (DATA.is_admin) lead.textContent = "Allt som laddats ner från Torrents de senaste 30 dagarna, steg för steg till Plex.";
      }
      render();
    }
    await load();
    var timer = setInterval(function () {
      if (!document.body.contains(root)) { clearInterval(timer); return; }
      if (document.hidden || formOpen || !DATA || !DATA.items.some(function (i) { return i.status === "active"; })) return;
      load(true);
    }, 10000);
  }


  /* Mest önskat: öppna önskningar sorterade på röster. Röster kostar inte av veckogränsen. */
  async function wantedView(root) {
    root.classList.add("fd-narrow", "rq-root");
    document.title = "Mest önskat | Filmkväll";
    var head = el("div", "req-head");
    head.appendChild(el("h1", null, "Önskemål"));
    var lead = el("p", "lead", "Titlar som någon har önskat men som inte finns i Plex än. Rösta på det du också vill se – det kostar inget av dina önskningar.");
    var nav = el("nav", "libtabs"); nav.setAttribute("aria-label", "Visa");
    var note = el("p", "msg"); note.setAttribute("role", "status");
    var list = el("ol", "wt-list");
    var empty = el("p", "msg", "Inga öppna önskningar just nu. När någon önskar en titel som inte finns i Plex dyker den upp här.");
    empty.hidden = true;
    [head, lead, nav, note, list, empty].forEach(function (n) { root.appendChild(n); });

    function since(ts) {
      if (!ts) return "";
      var d = Math.floor((Date.now() / 1000 - ts) / 86400);
      return d < 1 ? "önskad i dag" : d === 1 ? "önskad i går" : "önskad för " + d + " dagar sedan";
    }
    var STATUS = { pending: "Väntar på godkännande", watchlist: "Väntar", approved: "Godkänd – söker", sent: "Godkänd – söker", failed: "Kunde inte skickas" };

    function row(it, i) {
      var li = el("li", "wt-item");
      li.appendChild(el("span", "wt-rank", String(i + 1)));
      var a = el("a", "wt-poster"); a.href = "/movies/" + it.movie_id;
      if (it.poster_url) { var img = el("img"); img.src = it.poster_url; img.alt = ""; img.loading = "lazy"; a.appendChild(img); }
      li.appendChild(a);
      var info = el("div", "wt-info");
      var t = el("a", "wt-title", it.title + (it.year ? " (" + it.year + ")" : "")); t.href = "/movies/" + it.movie_id;
      info.appendChild(t);
      info.appendChild(el("span", "wt-meta", (it.media_type === "tv" ? "Serie" : "Film") + " · " + (STATUS[it.status] || "Önskad") + " · " + since(it.since)));
      if (it.supporters) {
        info.appendChild(el("span", "wt-who", it.supporters.map(function (s) { return s.username + (s.kind === "request" ? " (önskade)" : ""); }).join(", ")));
      }
      li.appendChild(info);
      var btn = el("button", "wt-vote" + (it.voted || it.requested ? " on" : ""));
      btn.type = "button";
      btn.appendChild(el("span", "wt-arrow", "▲"));
      btn.appendChild(el("span", "wt-count", String(it.votes)));
      if (it.requested) {
        btn.disabled = true; btn.title = "Du önskade den här – din röst räknas redan";
      } else {
        btn.title = it.voted ? "Ta tillbaka din röst" : "Jag vill också se";
        btn.setAttribute("aria-pressed", it.voted ? "true" : "false");
        btn.addEventListener("click", async function () {
          btn.disabled = true;
          try {
            var r = await api("/api/local/wanted/" + it.movie_id + "/vote", { method: it.voted ? "DELETE" : "POST" });
            it.votes = r.votes; it.voted = r.voted; note.textContent = "";
            render();
          } catch (e) { note.className = "msg err"; note.textContent = e.message; btn.disabled = false; }
        });
      }
      btn.setAttribute("aria-label", it.votes + " röster. " + btn.title);
      li.appendChild(btn);
      return li;
    }
    var DATA = null;
    function render() {
      var items = DATA.items.slice().sort(function (a, b) { return b.votes - a.votes || (a.since || 0) - (b.since || 0); });
      list.innerHTML = "";
      items.forEach(function (it, i) { list.appendChild(row(it, i)); });
      empty.hidden = items.length > 0;
    }
    note.textContent = "Hämtar …";
    try { DATA = await api("/api/local/wanted"); note.textContent = ""; }
    catch (e) { note.className = "msg err"; note.textContent = e.message; return; }
    rqScopes(DATA.is_admin).forEach(function (o) {
      var t = el("a", "tab" + (o[0] === "wanted" ? " active" : ""), o[1]);
      t.href = "/requests?scope=" + o[0];
      if (o[0] === "wanted") t.setAttribute("aria-current", "page");
      nav.appendChild(t);
    });
    if (DATA.is_admin) lead.textContent = "Alla öppna önskningar sorterade på antal röster. Du ser vilka som önskat och röstat.";
    render();
  }


  function fmtTs(ts) {
    if (!ts) return "";
    return new Date(ts * 1000).toLocaleString("sv-SE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }
  function ago(ts) {
    if (!ts) return "";
    var s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 120) return "nyss";
    if (s < 3600) return Math.round(s / 60) + " min sedan";
    if (s < 86400) return Math.round(s / 3600) + " h sedan";
    return Math.round(s / 86400) + " dagar sedan";
  }
  var METHOD = { email: "E-post", plex: "Plex" };

  // Blockera-rutan: välj IP, nät eller e-post, hur länge och anledning. Löses med true om något blockerades.
  function blockSheet(o) {
    return new Promise(function (resolve) {
      var choices = [];
      if (o.ip) {
        choices.push({ v: o.ip, t: "IP-adressen", d: "Stoppar allt från adressen: inloggning och hela sidan" });
        var m4 = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(o.ip);
        if (m4) choices.push({ v: m4[1] + "." + m4[2] + ".0.0/16", t: "Hela nätet", d: "Om någon byter adress inom samma nät" });
        else if (o.ip.indexOf(":") > 0) { var p = o.ip.split(":"); if (p.length >= 3) choices.push({ v: p.slice(0, 3).join(":") + "::/48", t: "Hela nätet", d: "Om någon byter adress inom samma nät" }); }
      }
      if (o.email) choices.push({ v: o.email, t: "E-postadressen", d: "Kan inte logga in eller få konto med adressen" });
      if (!choices.length) { resolve(false); return; }
      var dim = el("div", "fd-bsheet-dim");
      var sh = el("div", "fd-bsheet fd-local-root"); sh.setAttribute("role", "dialog"); sh.setAttribute("aria-modal", "true"); sh.setAttribute("aria-label", "Blockera");
      sh.appendChild(el("h3", null, "Blockera"));
      var pick = 0, name = "fdb" + Date.now();
      choices.forEach(function (c, i) {
        var l = el("label", "fd-bopt"); var r = el("input"); r.type = "radio"; r.name = name; r.checked = i === 0;
        r.addEventListener("change", function () { pick = i; });
        var tx = el("span"); var b = el("strong", null, c.t + " "); tx.appendChild(b); tx.appendChild(document.createTextNode(c.v));
        tx.appendChild(el("small", null, c.d)); l.appendChild(r); l.appendChild(tx); sh.appendChild(l);
      });
      sh.appendChild(el("div", "small", "Hur länge"));
      var seg = el("div", "adm-seg fd-bdays"), days = 0;
      [[1, "1 dygn"], [7, "7 dagar"], [30, "30 dagar"], [0, "För alltid"]].forEach(function (d) {
        var b = el("button", d[0] === 0 ? "is-on" : null, d[1]); b.type = "button";
        b.addEventListener("click", function () { days = d[0]; Array.prototype.forEach.call(seg.children, function (x) { x.classList.toggle("is-on", x === b); }); });
        seg.appendChild(b);
      });
      sh.appendChild(seg);
      sh.appendChild(el("div", "small", "Anledning (visas bara för admin)"));
      var why = el("input", "fd-bwhy"); why.value = o.reason || ""; why.maxLength = 200; sh.appendChild(why);
      var msg = el("p", "msg"); msg.setAttribute("role", "status"); sh.appendChild(msg);
      var foot = el("div", "fd-bfoot");
      var cancel = el("button", "btn small-btn", "Avbryt"); cancel.type = "button";
      var go = el("button", "btn small-btn primary", "Blockera"); go.type = "button";
      foot.appendChild(cancel); foot.appendChild(go); sh.appendChild(foot);
      function close(v) { dim.remove(); sh.remove(); document.removeEventListener("keydown", esc); resolve(v); }
      function esc(e) { if (e.key === "Escape") close(false); }
      document.addEventListener("keydown", esc);
      dim.addEventListener("click", function () { close(false); });
      cancel.addEventListener("click", function () { close(false); });
      go.addEventListener("click", async function () {
        go.disabled = true; msg.className = "msg"; msg.textContent = "";
        try {
          await api("/api/local/admin/blocks", { method: "POST", body: JSON.stringify({ value: choices[pick].v, days: days, reason: why.value }) });
          close(true);
        } catch (err) { msg.className = "msg error"; msg.textContent = err.message; go.disabled = false; }
      });
      document.body.appendChild(dim); document.body.appendChild(sh);
      go.focus();
    });
  }
  window.fdBlockSheet = blockSheet;

  // Inloggningslogg som lista: prick (grön/röd), namn + typ + resultat + tid överst, IP och enhet under
  var REASONS = [[/inte tillgång till den här Plex-servern/i, "Har inte tillgång till Plex-servern"], [/^fel lösenord$/i, "Fel lösenord"],
    [/^spärrad$/i, "Spärrat konto"], [/^blockerat$/i, "Blockerat konto"], [/^blockerad e-postadress$/i, "Blockerad e-postadress"]];
  function shortReason(r) {
    r = String(r || "").trim().replace(/\.$/, "");
    for (var i = 0; i < REASONS.length; i++) if (REASONS[i][0].test(r)) return REASONS[i][1];
    r = r.charAt(0).toUpperCase() + r.slice(1);
    return r.length > 70 ? r.slice(0, 67) + "…" : r;
  }
  function eventsSummary(events, failedOnly) {
    var since = Date.now() / 1000 - 86400, okN = 0, bad = 0, ips = {};
    events.forEach(function (e) { if (e.at < since) return; if (e.ok) okN++; else { bad++; if (e.ip) ips[e.ip] = 1; } });
    var box = el("div", "ev-sum"), n = Object.keys(ips).length;
    box.appendChild(document.createTextNode("Senaste dygnet: " + (failedOnly ? "" : okN + (okN === 1 ? " lyckad · " : " lyckade · "))));
    box.appendChild(el("span", bad ? "ev-bad" : null, bad + (bad === 1 ? " misslyckad" : " misslyckade")));
    if (bad && n) box.appendChild(document.createTextNode(" från " + n + (n === 1 ? " adress" : " adresser")));
    return box;
  }
  function eventsList(events, showWho, onBlocked, failedOnly) {
    var wrap = el("div", "ev-wrap");
    if (onBlocked) wrap.appendChild(eventsSummary(events, failedOnly));
    var ul = el("ul", "ev-list");
    events.forEach(function (e) {
      var li = el("li", "ev-row" + (e.ok ? "" : " is-bad"));
      var dot = el("span", "ev-dot"); dot.setAttribute("aria-label", e.ok ? "Lyckad" : "Misslyckad"); li.appendChild(dot);
      var mid = el("div", "ev-mid");
      var l1 = el("div", "ev-l1"), who = el("div", "ev-who");
      if (showWho) who.appendChild(el("strong", "ev-name", e.name || e.ident || (e.method === "plex" ? "Okänt Plex-konto" : "Okänt konto")));
      who.appendChild(el("span", "adm-tag " + (e.method === "email" ? "is-mail" : "is-plex"), METHOD[e.method] || e.method || ""));
      who.appendChild(el("span", "ev-res" + (e.ok ? "" : " ev-bad"), e.ok ? "Lyckad" + (e.reason ? " (" + e.reason + ")" : "") : shortReason(e.reason) || "Misslyckad"));
      l1.appendChild(who); l1.appendChild(el("span", "ev-time", fmtTs(e.at)));
      mid.appendChild(l1);
      var l2 = el("div", "ev-l2");
      if (e.ip) {
        l2.appendChild(el("span", "ev-ip", e.ip));
        if (onBlocked && e.ip_protected) l2.appendChild(el("span", "adm-tag is-home", "Hemma"));
        if (onBlocked && e.ip_blocked) l2.appendChild(el("span", "adm-tag is-off", "Blockerad"));
      }
      if (e.device) l2.appendChild(el("span", "ev-dev", (e.ip ? " · " : "") + e.device));
      mid.appendChild(l2); li.appendChild(mid);
      if (onBlocked) {
        var email = /@/.test(e.ident || "") ? e.ident : null;
        var canIp = e.ip && !e.ip_protected && !e.ip_blocked, canMail = email && !e.email_blocked;
        var kb = el("button", "ev-more", "⋯"); kb.type = "button";
        kb.setAttribute("aria-label", "Blockera " + (e.ip || email || ""));
        kb.title = canIp || canMail ? "Blockera …" : (e.ip_protected && !canMail ? "Hemmanätet går inte att blockera" : "Redan blockerad");
        if (!canIp && !canMail) kb.disabled = true;
        kb.addEventListener("click", function () { blockSheet({ ip: canIp ? e.ip : null, email: canMail ? email : null, reason: e.ok ? "" : "Misslyckade inloggningar" }).then(function (r) { if (r) onBlocked(); }); });
        li.appendChild(kb);
      }
      ul.appendChild(li);
    });
    wrap.appendChild(ul);
    return wrap;
  }

  function eventsTable(events, showWho, onBlocked) {
    var t = el("table", "sec-table" + (onBlocked ? " is-cards" : ""));
    var head = el("tr");
    ["Tid", showWho ? "Konto" : null, "Sätt", "Resultat", "IP-adress", "Enhet", onBlocked ? "" : null].forEach(function (h) { if (h !== null) head.appendChild(el("th", null, h)); });
    var thead = el("thead"); thead.appendChild(head); t.appendChild(thead);
    var tb = el("tbody");
    events.forEach(function (e) {
      var tr = el("tr", e.ok ? "" : "is-bad");
      tr.appendChild(el("td", null, fmtTs(e.at)));
      if (showWho) tr.appendChild(el("td", null, e.name || e.ident || "–"));
      tr.appendChild(el("td", null, METHOD[e.method] || e.method || ""));
      tr.appendChild(el("td", null, e.ok ? ("Lyckad" + (e.reason ? " (" + e.reason + ")" : "")) : ("Misslyckad" + (e.reason ? ": " + e.reason : ""))));
      var ipTd = el("td", "sec-ip", e.ip || "");
      if (onBlocked && e.ip_protected && e.ip) ipTd.appendChild(el("span", "adm-tag is-home", "Hemma"));
      if (onBlocked && e.ip_blocked) ipTd.appendChild(el("span", "adm-tag is-off", "Blockerad"));
      tr.appendChild(ipTd);
      tr.appendChild(el("td", null, e.device || ""));
      if (onBlocked) {
        var act = el("td", "sec-act");
        var email = /@/.test(e.ident || "") ? e.ident : null;
        var canIp = e.ip && !e.ip_protected && !e.ip_blocked, canMail = email && !e.email_blocked;
        var bb = el("button", "btn small-btn" + (e.ok ? "" : " adm-del"), "Blockera ▾"); bb.type = "button";
        if (!canIp && !canMail) { bb.disabled = true; bb.title = e.ip_protected ? "Hemmanätet går inte att blockera" : "Redan blockerad"; }
        bb.addEventListener("click", function () { blockSheet({ ip: canIp ? e.ip : null, email: canMail ? email : null, reason: e.ok ? "" : "Misslyckade inloggningar" }).then(function (r) { if (r) onBlocked(); }); });
        act.appendChild(bb); tr.appendChild(act);
      }
      tb.appendChild(tr);
    });
    t.appendChild(tb);
    var wrap = el("div", "sec-scroll"); wrap.appendChild(t);
    return wrap;
  }

  /* ---------- Konto och säkerhet (alla) ---------- */
  function mfaCard(m) {
    var card = el("div", "adm-card mfa-card");
    card.appendChild(el("h2", null, "Tvåstegsverifiering"));
    card.appendChild(el("p", "small", "När den är på får du en 6-siffrig kod till " + (m.email || "din e-post") +
      " varje gång du loggar in med lösenord. Du kan välja att en enhet ska kommas ihåg i 30 dagar."));
    var row = el("label", "nw-opt");
    var cb = el("input"); cb.type = "checkbox";
    var txt = el("span", "nw-opt-txt"); var b = el("b"); var sm = el("small");
    txt.appendChild(b); txt.appendChild(sm);
    row.appendChild(cb); row.appendChild(txt); card.appendChild(row);
    var msg = el("p", "msg"); msg.setAttribute("role", "status"); card.appendChild(msg);
    function paint() {
      cb.checked = !!m.on;
      cb.disabled = m.mode !== "optional" || (!m.mail && !m.on);
      b.textContent = "Kod via e-post vid inloggning" + (m.on ? " – på" : " – av");
      sm.textContent = m.mode === "required" ? (m.mail ? "Administratören har gjort koden obligatorisk för alla e-postkonton."
                                                        : "Obligatorisk, men e-post är inte inställt på servern än – koden skickas när det är klart.")
        : m.mode === "off" ? "Administratören har stängt av inloggningskoder."
        : !m.mail ? "E-post är inte inställt på servern än." : "Rekommenderas – skyddar kontot även om någon får tag på lösenordet.";
    }
    paint();
    cb.addEventListener("change", async function () {
      cb.disabled = true; msg.className = "msg"; msg.textContent = "Sparar …";
      try {
        var r = await api("/api/local/account/mfa", { method: "PUT", body: JSON.stringify({ on: cb.checked }) });
        m = r.mfa; paint();
        msg.textContent = m.on ? "På. Nästa gång du loggar in får du en kod med e-post." : "Av. Du loggar in med bara lösenord.";
      } catch (e) { msg.className = "msg error"; msg.textContent = e.message; paint(); }
    });
    return card;
  }

  async function accountView(root) {
    root.classList.add("fd-narrow");
    document.title = "Konto och säkerhet | Filmkväll";
    root.appendChild(el("h1", null, "Konto och säkerhet"));
    var data = await api("/api/local/account");
    root.appendChild(el("p", "lead", (data.user.auth_provider === "local" ? "E-postkonto: " : "Plex-konto: ") +
      data.user.username + (data.user.email ? " · " + data.user.email : "")));

    // Tvåstegsverifiering (bara e-postkonton – Plex-konton ställer in det hos Plex)
    if (data.mfa) root.appendChild(mfaCard(data.mfa));
    else if (data.user.auth_provider !== "local") {
      var pc = el("div", "adm-card");
      pc.appendChild(el("h2", null, "Tvåstegsverifiering"));
      pc.appendChild(el("p", "small", "Du loggar in med Plex. Tvåstegsverifiering slår du på i ditt Plex-konto (plex.tv → Konto → Säkerhet) – den gäller då även här."));
      root.appendChild(pc);
    }

    if (data.can_change_password) {
      var form = el("form", "adm-card");
      form.appendChild(el("h2", null, "Byt lösenord"));
      var grid = el("div", "adm-grid");
      var field = function (label, auto) {
        var l = el("label", "adm-field"); l.appendChild(el("span", null, label));
        var i = el("input"); i.type = "password"; i.autocomplete = auto; i.required = true;
        l.appendChild(i); grid.appendChild(l); return i;
      };
      var cur = field("Nuvarande lösenord", "current-password");
      var nw = field("Nytt lösenord (minst " + data.min_password + " tecken)", "new-password");
      var nw2 = field("Upprepa nytt lösenord", "new-password");
      form.appendChild(grid);
      form.appendChild(el("p", "small", "Undvik vanliga lösenord och ditt namn. Andra enheter loggas ut när du byter."));
      var save = el("button", "btn primary adm-submit", "Byt lösenord"); save.type = "submit";
      form.appendChild(save);
      var fmsg = el("p", "msg"); fmsg.setAttribute("role", "status"); form.appendChild(fmsg);
      form.addEventListener("submit", async function (e) {
        e.preventDefault();
        fmsg.className = "msg";
        if (nw.value !== nw2.value) { fmsg.className = "msg error"; fmsg.textContent = "Lösenorden är inte likadana."; return; }
        save.disabled = true;
        try {
          await api("/api/local/account/password", { method: "POST", body: JSON.stringify({ current: cur.value, new: nw.value }) });
          fmsg.textContent = "Lösenordet är bytt. Andra enheter har loggats ut.";
          cur.value = nw.value = nw2.value = "";
          loadSessions();
        } catch (err) { fmsg.className = "msg error"; fmsg.textContent = err.message; }
        save.disabled = false;
      });
      root.appendChild(form);
    } else {
      root.appendChild(el("p", "small", "Lösenord och tvåstegsverifiering för Plex-konton hanteras hos Plex (plex.tv)."));
    }

    if (data.admin_access) {
      var aa = data.admin_access, ac = el("div", "adm-card");
      ac.appendChild(el("h2", null, "Åtkomst till adminsidorna"));
      ac.appendChild(el("p", null, "Servern ser din adress som " + aa.ip + " – adminsidorna är " +
        (aa.allowed ? "tillåtna härifrån." : "spärrade härifrån.")));
      ac.appendChild(el("p", "small", "Tillåtna nät (ADMIN_NETWORKS): " + aa.networks.join(", ")));
      if (!aa.allowed) ac.appendChild(el("p", "small", "Lägg till nätet ovan i ADMIN_NETWORKS i containerns inställningar. " +
        (aa.behind_proxy ? "" : "Om sidan nås via HAProxy måste TRUSTED_PROXIES vara satt till pfSense-adressen.")));
      root.appendChild(ac);
    }

    var sh = el("div", "req-head"); sh.appendChild(el("h2", "adm-h2", "Inloggade enheter"));
    var others = el("button", "btn small-btn", "Logga ut alla andra"); others.type = "button";
    sh.appendChild(others); root.appendChild(sh);
    root.appendChild(el("p", "small", "En inloggning gäller i högst 30 dagar och upphör efter 14 dagar utan användning."));
    var slist = el("ul", "adm-list"); root.appendChild(slist);
    function renderSessions(list) {
      slist.innerHTML = "";
      list.forEach(function (x) {
        var li = el("li", "adm-user");
        var who = el("div", "adm-who");
        var top = el("div", "adm-name"); top.appendChild(el("strong", null, x.device));
        if (x.current) top.appendChild(el("span", "adm-tag is-admin", "Den här enheten"));
        who.appendChild(top);
        who.appendChild(el("div", "small", (x.ip || "okänd IP") + " · inloggad " + fmtTs(x.created_at) + " · senast aktiv " + ago(x.last_used)));
        li.appendChild(who);
        if (!x.current) {
          var out = el("button", "btn small-btn", "Logga ut"); out.type = "button";
          out.addEventListener("click", async function () {
            var d = await api("/api/local/account/sessions/" + encodeURIComponent(x.id), { method: "DELETE" });
            renderSessions(d.sessions);
          });
          var acts = el("div", "adm-acts"); acts.appendChild(out); li.appendChild(acts);
        }
        slist.appendChild(li);
      });
      others.disabled = list.filter(function (x) { return !x.current; }).length === 0;
    }
    async function loadSessions() { renderSessions((await api("/api/local/account")).sessions); }
    others.addEventListener("click", async function () {
      var d = await api("/api/local/account/sessions/others", { method: "DELETE" });
      renderSessions(d.sessions);
    });
    renderSessions(data.sessions);

    root.appendChild(userPushCard());

    root.appendChild(el("h2", "adm-h2", "Senaste inloggningar"));
    if (data.events.length) root.appendChild(eventsList(data.events, false));
    else root.appendChild(el("p", "small", "Inga inloggningar registrerade än."));
  }

  /* Notiser för alla: när önskningar finns i Plex och svar från admin */
  function pushB64(s) { s = s.replace(/-/g, "+").replace(/_/g, "/"); s += "===".slice((s.length + 3) % 4); var r = atob(s), a = new Uint8Array(r.length); for (var i = 0; i < r.length; i++) a[i] = r.charCodeAt(i); return a; }
  function userPushCard() {
    var card = el("section", "adm-card push-card");
    card.appendChild(el("h2", null, "🔔 Notiser"));
    card.appendChild(el("p", "small", "Få en notis på telefonen eller datorn när något du önskat finns i Plex, när admin svarar dig och när ett problem du rapporterat är åtgärdat – även när sidan är stängd."));
    var txt = el("p", "small"), btns = el("div", "adm-acts"), msg = el("p", "msg"), devs = el("div", "push-devs");
    msg.setAttribute("role", "status");
    var optL = el("label", "push-opt"), opt = el("input"); opt.type = "checkbox";
    optL.appendChild(opt); optL.appendChild(el("span", null, "Notis när en önskad film eller serie finns i Plex"));
    card.appendChild(txt); card.appendChild(btns); card.appendChild(optL); card.appendChild(msg); card.appendChild(devs);
    var isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    var standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
    function body(m, b) { return { method: m, body: b ? JSON.stringify(b) : undefined }; }
    opt.addEventListener("change", async function () {
      try { await api("/api/local/push", body("PUT", { notify_ready: opt.checked })); msg.className = "msg"; msg.textContent = "Sparat."; }
      catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
    });
    async function setup() {
      btns.innerHTML = ""; devs.innerHTML = "";
      var info;
      try { info = await api("/api/local/push"); } catch (e) { txt.textContent = e.message; return; }
      opt.checked = !!info.notify_ready;
      optL.hidden = !info.devices.length;
      var supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
      var sub = null, reg = null;
      if (supported) {
        try { reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" }); await navigator.serviceWorker.ready; sub = await reg.pushManager.getSubscription(); } catch (e) { supported = false; }
      }
      var onHere = !!(sub && info.devices.some(function (d) { return d.endpoint === sub.endpoint; }));
      if (!supported) {
        txt.textContent = isIOS && !standalone
          ? "På iPhone och iPad fungerar notiser bara när Filmkväll ligger på hemskärmen: tryck Dela (rutan med pilen) → Lägg till på hemskärmen, öppna Filmkväll från ikonen och slå på notiserna här."
          : "Den här webbläsaren kan inte ta emot notiser.";
      } else if (Notification.permission === "denied") {
        txt.textContent = "Notiser är blockerade för Filmkväll i webbläsarens eller telefonens inställningar. Tillåt dem där och ladda om sidan.";
      } else {
        txt.textContent = onHere ? "Notiser är på för den här enheten." : "Notiser är av på den här enheten.";
        var tg = el("button", "btn small-btn" + (onHere ? "" : " primary push-on"), onHere ? "Stäng av på den här enheten" : "Slå på notiser"); tg.type = "button";
        tg.addEventListener("click", async function () {
          tg.disabled = true; msg.className = "msg"; msg.textContent = "";
          try {
            if (onHere) {
              await api("/api/local/push/subscribe", body("DELETE", { endpoint: sub.endpoint }));
              await sub.unsubscribe();
            } else {
              if (await Notification.requestPermission() !== "granted") throw new Error("Notiser tilläts inte.");
              if (sub) await sub.unsubscribe();
              sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: pushB64(info.public_key) });
              var sj = sub.toJSON(); sj.origin = location.origin;
              await api("/api/local/push/subscribe", body("POST", sj));
              msg.textContent = "Klart! Tryck Skicka testnotis för att prova.";
            }
          } catch (e) { msg.className = "msg error"; msg.textContent = e.message || String(e); }
          setup();
        });
        btns.appendChild(tg);
      }
      if (info.devices.length) {
        var tb = el("button", "btn small-btn", "Skicka testnotis"); tb.type = "button";
        tb.addEventListener("click", async function () {
          tb.disabled = true;
          try { var d = await api("/api/local/push/test", body("POST", { origin: location.origin }));
                msg.className = d.sent ? "msg" : "msg error"; msg.textContent = d.sent ? "Testnotis skickad." : "Ingen enhet tog emot notisen."; }
          catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
          tb.disabled = false;
        });
        btns.appendChild(tb);
        devs.appendChild(el("span", "small", "Enheter med notiser:"));
        info.devices.forEach(function (d) {
          var row = el("div", "push-dev");
          row.appendChild(el("span", null, d.device + (sub && d.endpoint === sub.endpoint ? " (den här)" : "") + " · sedan " + fmtTs(d.created_at)));
          var rm = el("button", "btn small-btn", "Ta bort"); rm.type = "button";
          rm.addEventListener("click", async function () { await api("/api/local/push/subscribe", body("DELETE", { endpoint: d.endpoint })); setup(); });
          row.appendChild(rm); devs.appendChild(row);
        });
      }
    }
    setup();
    return card;
  }

  /* ---------- Användare (bara administratören) ---------- */
  /* Fällbart kort: rubriken öppnar/stänger, valet sparas i webbläsaren. Stängt från början. */
  function collapsible(card, title, key, sub) {
    var h = el("h2", "adm-fold-h");
    var b = el("button", "adm-fold"); b.type = "button";
    b.appendChild(el("span", "adm-fold-t", title));
    if (sub) b.appendChild(el("span", "adm-fold-sub", sub));
    b.appendChild(el("span", "adm-fold-ic", "›"));
    h.appendChild(b);
    card.appendChild(h);
    card.classList.add("adm-foldable");
    var open = false;
    try { open = localStorage.getItem("fd-fold-" + key) === "1"; } catch (e) {}
    function paint() { card.classList.toggle("is-collapsed", !open); b.setAttribute("aria-expanded", open ? "true" : "false"); }
    b.addEventListener("click", function () {
      open = !open; paint();
      try { localStorage.setItem("fd-fold-" + key, open ? "1" : "0"); } catch (e) {}
      if (open) { var f = card.querySelector("input:not([type=hidden]):not([type=checkbox]):not([type=radio])"); if (f) f.focus({ preventScroll: true }); }
    });
    paint();
    return { setSub: function (t) { var x = b.querySelector(".adm-fold-sub"); if (!x) { x = el("span", "adm-fold-sub"); b.insertBefore(x, b.lastChild); } x.textContent = t || ""; } };
  }

  /* Admin: inloggningskod via e-post för e-postkonton (Plex sköter sin egen) */
  /* Uppdatera Filmkväll (bara Plex-ägaren): kod till e-posten måste anges innan uppdateringen startar */
  function updateCard() {
    var card = el("section", "adm-card upd-card"); card.id = "uppdatera"; card.hidden = true;
    card.appendChild(el("h2", null, "Uppdatera Filmkväll"));
    var info = el("p", "small"); card.appendChild(info);
    var row = el("div", "upd-row");
    var go = el("button", "btn primary", "Force update"); go.type = "button"; row.appendChild(go);
    card.appendChild(row);
    var codeBox = el("form", "upd-code"); codeBox.hidden = true; codeBox.noValidate = true;
    var lead = el("p", "small"); codeBox.appendChild(lead);
    var inp = el("input"); inp.type = "text"; inp.inputMode = "numeric"; inp.autocomplete = "one-time-code"; inp.maxLength = 7;
    inp.placeholder = "123456"; inp.setAttribute("aria-label", "Kod från e-posten"); codeBox.appendChild(inp);
    var ok = el("button", "btn primary", "Bekräfta och uppdatera"); ok.type = "submit"; codeBox.appendChild(ok);
    var cancel = el("button", "btn ghost", "Avbryt"); cancel.type = "button"; codeBox.appendChild(cancel);
    card.appendChild(codeBox);
    var msg = el("p", "msg"); msg.setAttribute("role", "status"); card.appendChild(msg);
    var challenge = null, st = null;
    function say(t, bad) { msg.className = "msg" + (bad ? " error" : ""); msg.textContent = t || ""; }
    function paint(d) {
      st = d;
      if (!d.allowed) { card.remove(); return; }
      card.hidden = false;
      var txt = "Hämtar senaste versionen och startar om Filmkväll – som Force update i Unraid. Du får en kod till " +
                (d.email || "din e-post") + " som måste anges först. Version nu: " + d.build + ".";
      if (d.last) txt += " Senast startad: " + d.last + ".";
      info.textContent = txt;
      go.disabled = !d.configured || !d.mail || d.running;
      if (!d.configured) say("Inte inställt ännu: lägg till UPDATE_URL och UPDATE_TOKEN i containerns inställningar (se README).", true);
      else if (!d.mail) say("E-post (SMTP) är inte inställt, så koden kan inte skickas.", true);
      else if (d.running) say("En uppdatering pågår …");
      else if (d.error) say(d.error, true);
    }
    go.addEventListener("click", async function () {
      go.disabled = true; say("Skickar kod …");
      try {
        var d = await api("/api/local/admin/update/start", { method: "POST", body: "{}" });
        challenge = d.challenge;
        lead.textContent = "Skriv koden som skickades till " + d.sent_to + ". Den gäller i " + d.code_ttl + " minuter.";
        codeBox.hidden = false; row.hidden = true; say(""); inp.value = ""; inp.focus();
      } catch (e) { go.disabled = false; say(e.message, true); }
    });
    cancel.addEventListener("click", function () { codeBox.hidden = true; row.hidden = false; go.disabled = false; challenge = null; say(""); });
    inp.addEventListener("input", function () { var v = inp.value.replace(/\D/g, "").slice(0, 6); if (v !== inp.value) inp.value = v; });
    codeBox.addEventListener("submit", async function (e) {
      e.preventDefault();
      if (inp.value.length !== 6) { say("Skriv de 6 siffrorna.", true); return; }
      ok.disabled = true; say("Kontrollerar …");
      try {
        var d = await api("/api/local/admin/update/confirm", { method: "POST", body: JSON.stringify({ challenge: challenge, code: inp.value }) });
        codeBox.hidden = true;
        say("Uppdateringen är startad. Filmkväll startar om när den nya versionen är hämtad – sidan laddas om av sig själv.");
        waitForRestart(d.started);
      } catch (err) { ok.disabled = false; say(err.message, true); }
    });
    function waitForRestart(started) {
      var t0 = Date.now(), seenDown = false, busy = false;
      var iv = setInterval(async function () {
        if (busy) return; busy = true;
        try {
          var d = await api("/api/local/admin/update");
          if (d.started !== started) { clearInterval(iv); say("Klart! Laddar om …"); setTimeout(function () { location.reload(); }, 800); return; }
          if (!d.running && !seenDown) {
            clearInterval(iv);
            say(d.error || "Ingen ny version hittades – Filmkväll är redan uppdaterad.", !!d.error);
            row.hidden = false; go.disabled = false; ok.disabled = false;
          }
        } catch (e) { seenDown = true; say("Filmkväll startar om …"); }
        busy = false;
        if (Date.now() - t0 > 10 * 60 * 1000) { clearInterval(iv); say("Det tar ovanligt lång tid. Ladda om sidan om en stund.", true); }
      }, 3000);
    }
    api("/api/local/admin/update").then(paint).catch(function () { card.remove(); });
    return card;
  }

  /* Admins › Uppdatera: Force update via Watchtower, bekräftas med kod från e-posten. Fungerar även utanför hemnätet. */
  function updateView(root) {
    root.classList.add("fd-narrow");
    document.title = "Uppdatera | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Uppdatera")); root.appendChild(head);
    var card = updateCard(); card.hidden = false;
    var h = card.querySelector("h2"); if (h) h.remove();
    root.appendChild(card);
    api("/api/local/admin/update").then(function (d) {
      if (!d.allowed) { root.appendChild(el("p", "msg error", "Bara Plex-serverns ägare kan uppdatera Filmkväll.")); }
    }).catch(function (e) { root.appendChild(el("p", "msg error", e.message)); });
  }

  function mfaAdminCard() {
    var card = el("div", "adm-card mfa-admin");
    var fold = collapsible(card, "Tvåstegsverifiering", "mfa");
    card.appendChild(el("p", "small", "Gäller e-postkonton: efter lösenordet skickas en 6-siffrig kod till kontots e-post. Plex-konton använder Plex egen tvåstegsverifiering."));
    var opts = el("div", "inv-how");
    var radios = {};
    [["off", "Av", "Bara lösenord."], ["optional", "Valfritt", "Var och en slår på det under Konto och säkerhet."],
     ["required", "Krävs för alla e-postkonton", "Alla e-postkonton måste ange koden (en enhet kan kommas ihåg i 30 dagar)."]].forEach(function (o) {
      var l = el("label", "inv-opt"); var r = el("input"); r.type = "radio"; r.name = "mfa-mode"; r.value = o[0];
      l.appendChild(r); var t = el("span"); t.appendChild(el("b", null, o[1])); t.appendChild(el("small", null, o[2])); l.appendChild(t);
      opts.appendChild(l); radios[o[0]] = r;
      r.addEventListener("change", function () { save(o[0]); });
    });
    card.appendChild(opts);
    var warn = el("p", "msg error"); warn.hidden = true; card.appendChild(warn);
    var msg = el("p", "msg"); msg.setAttribute("role", "status"); card.appendChild(msg);
    function paint(d) {
      if (radios[d.mode]) radios[d.mode].checked = true;
      var lab = { off: "av", optional: "valfritt · " + d.on + " av " + d.local + " på", required: "krävs" }[d.mode];
      fold.setSub(lab);
      warn.hidden = d.mail || d.mode === "off";
      warn.textContent = "E-post (SMTP) är inte inställt under Anslutningar – tills det är klart loggar alla in med bara lösenord.";
    }
    async function save(mode) {
      msg.className = "msg"; msg.textContent = "Sparar …";
      try { var d = await api("/api/local/admin/mfa", { method: "PUT", body: JSON.stringify({ mode: mode }) }); paint(d); msg.textContent = "Sparat."; }
      catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
    }
    api("/api/local/admin/mfa").then(paint).catch(function () { card.remove(); });
    return card;
  }

  function inviteCard(data, sectionPicker, requestPicker, opt) {
    opt = opt || {};
    function json(method, body) { return { method: method, body: body ? JSON.stringify(body) : undefined }; }
    var card = el("form", "adm-card inv-card");
    var fold = collapsible(card, "Bjud in", "invite");
    card._fold = fold;
    card.appendChild(el("p", "small", "Skapa ett konto som loggar in med e-post: skicka en länk där personen själv väljer lösenord, eller skapa kontot direkt med ett tillfälligt lösenord."));
    var grid = el("div", "adm-grid");
    function fld(label, type, ph) {
      var l = el("label", "adm-field"); l.appendChild(el("span", null, label));
      var i = el("input"); i.type = type; if (ph) i.placeholder = ph; i.autocomplete = "off";
      l.appendChild(i); grid.appendChild(l); return i;
    }
    var iName = fld("Namn (valfritt)", "text", "Förifylls åt personen");
    var iEmail = fld("E-post (valfritt)", "email", "Låser kontot till adressen");
    var dl = el("label", "adm-field"); dl.appendChild(el("span", null, "Länken gäller"));
    var iDays = el("select");
    [["1", "1 dygn"], ["7", "7 dagar"], ["30", "30 dagar"]].forEach(function (o) { var op = el("option", null, o[1]); op.value = o[0]; iDays.appendChild(op); });
    iDays.value = "7"; dl.appendChild(iDays); grid.appendChild(dl);
    var pl = el("label", "adm-field inv-pw"); pl.appendChild(el("span", null, "Tillfälligt lösenord (minst " + (data.min_password || 12) + " tecken)"));
    var iPw = el("input"); iPw.type = "text"; iPw.autocomplete = "new-password"; iPw.minLength = data.min_password || 12;
    pl.appendChild(iPw);
    var gen = el("button", "btn small-btn adm-gen", "Skapa lösenord"); gen.type = "button";
    gen.addEventListener("click", function () { if (opt.genPassword) iPw.value = opt.genPassword(); });
    pl.appendChild(gen); grid.appendChild(pl);
    card.appendChild(grid);
    var picker = sectionPicker(data.sections, null); card.appendChild(picker.node);
    var reqPick = requestPicker(null); card.appendChild(reqPick.node);
    var how = el("fieldset", "inv-how");
    how.appendChild(el("legend", null, "Hur ska kontot skapas?"));
    function radio(val, txt, sub) {
      var l = el("label", "inv-opt"); var r = el("input"); r.type = "radio"; r.name = "inv-how"; r.value = val;
      l.appendChild(r); var t = el("span"); t.appendChild(el("b", null, txt)); if (sub) t.appendChild(el("small", null, sub)); l.appendChild(t);
      how.appendChild(l); return r;
    }
    var rCopy = radio("copy", "Länk – jag skickar den själv", "Du får länken att kopiera – skicka den i sms, chatt eller mejl. Personen väljer själv lösenord.");
    var rMail = radio("mail", "Länk – skicka med e-post från Filmkväll", null);
    var rPw = radio("pw", "Direkt med ett tillfälligt lösenord", "Kontot skapas nu. Personen byter till ett eget lösenord vid första inloggningen.");
    rCopy.checked = true;
    card.appendChild(how);
    var adminL = el("label", "adm-check adm-admin"); var iAdmin = el("input"); iAdmin.type = "checkbox";
    adminL.appendChild(iAdmin); adminL.appendChild(el("span", null, "Administratör: kan skapa, ändra och ta bort konton och ser alla bibliotek"));
    var foot = el("div", "adm-foot"); var go = el("button", "btn primary adm-submit", "Skapa inbjudan"); go.type = "submit";
    foot.appendChild(adminL);
    function paintHow() {
      var pw = rPw.checked;
      pl.hidden = !pw; dl.hidden = pw; adminL.hidden = !pw;
      iPw.required = pw; iName.required = pw; iEmail.required = pw;
      iName.parentElement.firstChild.textContent = pw ? "Namn" : "Namn (valfritt)";
      iEmail.parentElement.firstChild.textContent = pw ? "E-post" : "E-post (valfritt)";
      go.textContent = pw ? "Skapa konto" : rMail.checked ? "Skicka inbjudan" : "Skapa inbjudan";
      if (pw && !iPw.value && opt.genPassword) iPw.value = opt.genPassword();
    }
    [rCopy, rMail, rPw].forEach(function (r) { r.addEventListener("change", paintHow); });
    var imsg = el("p", "msg"); imsg.setAttribute("role", "status");
    foot.appendChild(imsg); foot.appendChild(go); card.appendChild(foot);
    var out = el("div", "inv-out"); out.hidden = true; card.appendChild(out);
    var listH = el("h3", "inv-h3", "Inbjudningar"); var ul = el("ul", "inv-list");
    card.appendChild(listH); card.appendChild(ul);
    var mailOn = false;
    function paintMail() {
      rMail.disabled = !mailOn;
      var sm = rMail.parentElement.querySelector("small") || rMail.parentElement.querySelector("span").appendChild(el("small"));
      sm.textContent = mailOn ? "Ett mejl med länken skickas till e-postadressen ovan." : "Kräver att e-post (SMTP) är inställt under Anslutningar.";
      if (!mailOn && rMail.checked) rCopy.checked = true;
      paintHow();
    }
    var ST = { active: ["Aktiv", "is-mail"], used: ["Använd", "is-plex"], expired: ["Utgången", "is-off"], revoked: ["Återkallad", "is-off"] };
    function renderList(items) {
      ul.innerHTML = ""; listH.hidden = !items.length;
      var act = items.filter(function (i) { return i.status === "active"; }).length;
      fold.setSub(act ? act + (act === 1 ? " aktiv inbjudan" : " aktiva inbjudningar") : "");
      items.forEach(function (i) {
        var li = el("li", "inv-item");
        var t = el("div", "inv-txt");
        t.appendChild(el("b", null, i.used_name || i.name || i.email || "Inbjudan utan namn"));
        var meta = [];
        if (i.email && (i.used_name || i.name)) meta.push(i.email);
        meta.push(i.status === "used" ? "använd " + fmtTs(i.used_at) : i.status === "active" ? "gäller till " + fmtDay(i.expires_at) : "skapad " + fmtDay(i.created_at));
        if (i.sent_at) meta.push("mejlad");
        t.appendChild(el("small", null, meta.join(" · ")));
        li.appendChild(t);
        var st = ST[i.status] || ["?", ""]; li.appendChild(el("span", "adm-tag " + st[1], st[0]));
        if (i.status === "active") {
          var rv = el("button", "btn small-btn", "Återkalla"); rv.type = "button";
          rv.addEventListener("click", async function () {
            if (!confirm("Återkalla inbjudan? Länken slutar fungera.")) return;
            try { var d = await api("/api/local/admin/invites/" + i.id, json("DELETE")); renderList(d.invites); } catch (err) { alert(err.message); }
          });
          li.appendChild(rv);
        }
        ul.appendChild(li);
      });
    }
    api("/api/local/admin/invites").then(function (d) { mailOn = !!d.mail; paintMail(); renderList(d.invites); }).catch(function () { paintMail(); });
    card.addEventListener("submit", async function (e) {
      e.preventDefault();
      if (rPw.checked) {
        if (iAdmin.checked && !confirm((iName.value.trim() || "Personen") + " blir administratör och kan skapa, ändra och ta bort konton. Fortsätta?")) return;
        go.disabled = true; imsg.className = "msg"; imsg.textContent = "Skapar …";
        try {
          var body = { name: iName.value, email: iEmail.value, password: iPw.value, sections: picker.value(),
                       is_admin: iAdmin.checked, requests: reqPick.value() };
          var dd = await api("/api/local/admin/users", json("POST", body));
          imsg.textContent = "";
          out.innerHTML = ""; out.hidden = false;
          out.appendChild(el("p", "inv-ok", "✓ Kontot är skapat. Ge personen de här uppgifterna – vid första inloggningen väljer personen ett eget lösenord:"));
          var pre = el("div", "adm-cred");
          pre.appendChild(el("div", null, "Adress: " + location.origin + "/plex-login"));
          pre.appendChild(el("div", null, "E-post: " + body.email.trim().toLowerCase()));
          pre.appendChild(el("div", null, "Lösenord: " + body.password));
          out.appendChild(pre);
          iName.value = iEmail.value = ""; iPw.value = opt.genPassword ? opt.genPassword() : ""; iAdmin.checked = false;
          if (opt.onCreated) opt.onCreated(dd.users, body.email.trim().toLowerCase());
        } catch (err) { imsg.className = "msg error"; imsg.textContent = err.message; }
        go.disabled = false;
        return;
      }
      var send = rMail.checked;
      if (send && !iEmail.value.trim()) { imsg.className = "msg error"; imsg.textContent = "Fyll i e-postadressen som inbjudan ska skickas till."; iEmail.focus(); return; }
      go.disabled = true; imsg.className = "msg"; imsg.textContent = send ? "Skickar …" : "Skapar …";
      try {
        var d = await api("/api/local/admin/invites", json("POST", { name: iName.value, email: iEmail.value, days: +iDays.value,
          sections: picker.value(), requests: reqPick.value(), send: send }));
        imsg.textContent = "";
        out.innerHTML = ""; out.hidden = false;
        out.appendChild(el("p", d.mail_error ? "msg error" : "inv-ok", d.sent ? "✓ Inbjudan är skickad till " + iEmail.value.trim() + ". Länken finns här också:" : (d.mail_error || "Länken är klar – kopiera och skicka den:")));
        var row = el("div", "inv-link"); var inp = el("input"); inp.readOnly = true; inp.value = d.link;
        var cp = el("button", "btn primary", "Kopiera"); cp.type = "button";
        cp.addEventListener("click", function () {
          inp.select();
          (navigator.clipboard ? navigator.clipboard.writeText(d.link) : Promise.reject()).then(function () { cp.textContent = "Kopierad ✓"; })
            .catch(function () { try { document.execCommand("copy"); cp.textContent = "Kopierad ✓"; } catch (x) {} });
        });
        row.appendChild(inp); row.appendChild(cp);
        if (navigator.share) {
          var sh = el("button", "btn", "Dela"); sh.type = "button";
          sh.addEventListener("click", function () { navigator.share({ title: "Inbjudan till Filmkväll", url: d.link }).catch(function () {}); });
          row.appendChild(sh);
        }
        out.appendChild(row);
        out.appendChild(el("p", "small", "Länken visas bara nu. Tappar du bort den: återkalla och skapa en ny."));
        iName.value = ""; iEmail.value = "";
        renderList(d.invites);
      } catch (err) { imsg.className = "msg error"; imsg.textContent = err.message; }
      go.disabled = false;
    });
    return card;
  }

  async function adminView(root) {
    root.classList.add("fd-narrow");
    document.title = "Användare | Filmkväll";
    root.appendChild(el("h1", null, "Användare"));
    root.appendChild(el("p", "lead", "Hämta in Plex-kontona eller skapa konton som loggar in med e-post. Plex-konton följer behörigheterna i Plex om du inte ger dem egna här."));
    // Flikar: Konton · Inloggningar · Varningar · Blockerat (#hash styr vilken som visas)
    var TABS = [["konton", "Konton"], ["inloggningar", "Inloggningar"], ["varningar", "Varningar"], ["blockerat", "Blockerat"], ["statistik", "Statistik"]];
    var tabBar = el("div", "adm-tabs"); tabBar.setAttribute("role", "tablist");
    var panes = {}, tabBtns = {};
    TABS.forEach(function (t) {
      var b = el("button", "adm-tab", t[1]); b.type = "button"; b.setAttribute("role", "tab");
      b.addEventListener("click", function () { showTab(t[0], true); });
      tabBar.appendChild(b); tabBtns[t[0]] = b;
      var pane = el("section", "adm-pane"); pane.setAttribute("role", "tabpanel"); panes[t[0]] = pane;
    });
    root.appendChild(tabBar);
    TABS.forEach(function (t) { root.appendChild(panes[t[0]]); });
    var pK = panes.konton, pI = panes.inloggningar, pV = panes.varningar, pB = panes.blockerat;
    var loadStats = adminStatsPane(panes.statistik);
    function showTab(key, user) {
      if (!panes[key]) key = "konton";
      TABS.forEach(function (t) {
        var on = t[0] === key; panes[t[0]].hidden = !on;
        tabBtns[t[0]].classList.toggle("is-on", on); tabBtns[t[0]].setAttribute("aria-selected", on ? "true" : "false");
      });
      if (user) { try { history.replaceState(history.state, "", location.pathname + "#" + key); } catch (e) {} }
      if (key === "blockerat" && window.fdLoadBlocks) window.fdLoadBlocks();
      if (key === "statistik") loadStats();
      try { tabBtns[key].scrollIntoView({ block: "nearest", inline: "nearest" }); } catch (e) {}
    }
    function tabFromHash() { showTab((location.hash || "").replace("#", "") || "konton"); }
    tabFromHash();
    var onHash = function () { if (!root.isConnected) { window.removeEventListener("hashchange", onHash); return; } tabFromHash(); };
    window.addEventListener("hashchange", onHash);

    var msg = el("p", "msg"); msg.setAttribute("role", "status");

    function json(method, body) { return { method: method, body: body ? JSON.stringify(body) : undefined }; }
    function genPassword() {
      var abc = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789", out = "", a = new Uint32Array(16);
      crypto.getRandomValues(a);
      for (var i = 0; i < a.length; i++) out += abc[a[i] % abc.length];
      return out;
    }
    function sectionPicker(sections, chosen) {
      // chosen: null = alla bibliotek
      var box = el("fieldset", "adm-secs");
      box.appendChild(el("legend", null, "Bibliotek"));
      var allL = el("label", "adm-check"); var all = el("input"); all.type = "checkbox"; all.checked = chosen == null;
      allL.appendChild(all); allL.appendChild(el("span", null, "Alla bibliotek (även nya)"));
      box.appendChild(allL);
      var list = el("div", "adm-seclist");
      var boxes = sections.map(function (sec) {
        var l = el("label", "adm-check"); var c = el("input"); c.type = "checkbox"; c.value = sec.key;
        c.checked = chosen == null || chosen.indexOf(String(sec.key)) >= 0;
        l.appendChild(c); l.appendChild(el("span", null, sec.title + (sec.type === "show" ? " (serier)" : " (filmer)")));
        list.appendChild(l); return c;
      });
      function sync() { boxes.forEach(function (c) { c.disabled = all.checked; if (all.checked) c.checked = true; }); }
      all.addEventListener("change", sync); sync();
      box.appendChild(list);
      return { node: box, value: function () { return all.checked ? null : boxes.filter(function (c) { return c.checked; }).map(function (c) { return c.value; }); } };
    }

    function requestPicker(rq, plexAcc) {
      // rq: {movies, tv, per_week}; plexAcc: Plex-konto (önskar via Seerr/watchlist i stället för Radarr/Sonarr)
      rq = rq || { movies: false, tv: false, per_week: 3 };
      var box = el("fieldset", "adm-secs adm-req");
      box.appendChild(el("legend", null, "Önskningar"));
      var row = el("div", "adm-seclist");
      function chk(label, on, note) {
        var l = el("label", "adm-check"); var c = el("input"); c.type = "checkbox"; c.checked = !!on;
        l.appendChild(c); l.appendChild(el("span", null, label));
        if (note) l.appendChild(el("span", "adm-warn", note));
        row.appendChild(l); return c;
      }
      var mv = plexAcc ? chk("Filmer", rq.movies) : chk("Filmer (via Radarr)", rq.movies, data.radarr ? null : "Radarr är inte inställt");
      var tv = plexAcc ? chk("Serier", rq.tv) : chk("Serier (via Sonarr)", rq.tv, data.sonarr ? null : "Sonarr är inte inställt");
      box.appendChild(row);
      return { node: box, value: function () { return { movies: mv.checked, tv: tv.checked }; } };
    }
    // Gräns för önskningar per 7 dagar: standardgränsen eller en egen för kontot
    function limitPicker(u) {
      var own = u && u.requests ? u.requests.own_limit : null;
      var box = el("fieldset", "adm-secs adm-limit");
      box.appendChild(el("legend", null, "Gräns för önskningar"));
      var row = el("div", "adm-seclist");
      var name = "lim-" + (u ? u.id : "new");
      function radio(label) {
        var l = el("label", "adm-check"), r = el("input"); r.type = "radio"; r.name = name;
        l.appendChild(r); l.appendChild(el("span", null, label)); row.appendChild(l); return [l, r];
      }
      var std = radio("Standard (" + limText(data.req_default_limit) + ")")[1];
      var ownL = radio("Egen gräns:"), ownR = ownL[1];
      var n = el("input"); n.type = "number"; n.min = "0"; n.max = "100"; n.className = "adm-limit-n";
      n.value = own != null ? own : data.req_default_limit;
      ownL[0].appendChild(n); ownL[0].appendChild(el("span", "small", "per 7 dagar (0 = obegränsat)"));
      std.checked = own == null; ownR.checked = own != null;
      function sync() { n.disabled = !ownR.checked; }
      std.addEventListener("change", sync); ownR.addEventListener("change", sync);
      n.addEventListener("focus", function () { if (!ownR.checked) { ownR.checked = true; sync(); } });
      sync();
      box.appendChild(row);
      box.appendChild(el("p", "small adm-note", "Gäller inte administratörer. Borttagna önskningar räknas också, så att man inte kan ta bort och önska igen."));
      return { node: box, value: function () { return ownR.checked ? Math.max(0, Math.min(100, parseInt(n.value, 10) || 0)) : null; } };
    }
    function limText(n) { return n ? n + " per 7 dagar" : "obegränsat"; }
    function torrentPicker(u) {
      var box = el("fieldset", "adm-secs adm-torrent");
      box.appendChild(el("legend", null, "Torrent och Plex-samlingar"));
      var l = el("label", "adm-check"); var c = el("input"); c.type = "checkbox"; c.checked = !!u.torrent;
      l.appendChild(c); l.appendChild(el("span", null, "Ser Torrents i profilmenyn och kan ladda ner därifrån (administratörer ser det alltid)"));
      box.appendChild(l);
      var l2 = el("label", "adm-check"); var c2 = el("input"); c2.type = "checkbox"; c2.checked = !!u.plex_coll;
      l2.appendChild(c2); l2.appendChild(el("span", null, "Plex-samlingar: kan skicka egna listor, maratonplaner och filmval till Plex som samlingar (syns för alla med tillgång till biblioteket)"));
      box.appendChild(l2);
      return { node: box, value: function () { return c.checked; }, coll: function () { return c2.checked; } };
    }
    function requestText(u) {
      if (u.is_admin) return "Får önska allt";
      var r = u.requests || {};
      var lim = (r.per_week ? (r.used || 0) + " av " + r.per_week + " senaste 7 dagarna" : "obegränsat") +
                (r.own_limit != null ? " (egen gräns)" : "");
      if (u.type !== "local" && !u.site_perms) return "Önskar enligt Plex/Seerr · " + lim;
      var what = [r.movies ? "filmer" : null, r.tv ? "serier" : null].filter(Boolean);
      if (!what.length) return "Får inte önska";
      return "Får önska " + what.join(" och ") + " · " + lim;
    }

    var data = await api("/api/local/admin/users");
    function secNames(keys) {
      return data.sections.filter(function (x) { return keys.indexOf(String(x.key)) >= 0; })
        .map(function (x) { return x.title; }).join(", ") || "Inga bibliotek";
    }

    // Standardgräns för önskningar
    var lim = el("div", "adm-card adm-deflimit");
    var limFold = collapsible(lim, "Gräns för önskningar", "reqlimit", "Standard: " + limText(data.req_default_limit));
    lim.appendChild(el("p", "small", "Hur många önskningar en användare får göra på 7 dagar. Gäller alla Plex- och e-postkonton som inte har en egen gräns (sätts under Redigera på kontot). Administratörer har ingen gräns. 0 = obegränsat."));
    var limRow = el("div", "adm-limrow");
    var limL = el("label", "adm-check adm-num"), limN = el("input");
    limN.type = "number"; limN.min = "0"; limN.max = "100"; limN.value = data.req_default_limit;
    limL.appendChild(el("span", null, "Standard:")); limL.appendChild(limN); limL.appendChild(el("span", null, "per 7 dagar"));
    var limMsg = el("span", "msg"); limMsg.setAttribute("role", "status");
    var limBtn = el("button", "btn primary", "Spara"); limBtn.type = "button";
    limRow.appendChild(limL); limRow.appendChild(limMsg); limRow.appendChild(limBtn); lim.appendChild(limRow);
    limBtn.addEventListener("click", async function () {
      limBtn.disabled = true; limMsg.className = "msg"; limMsg.textContent = "Sparar …";
      try {
        var d = await api("/api/local/admin/settings/request-limit", json("PUT", { limit: parseInt(limN.value, 10) || 0 }));
        data.req_default_limit = d.limit; limN.value = d.limit; limFold.setSub("Standard: " + limText(d.limit));
        limMsg.textContent = "Sparat – standard är nu " + limText(d.limit) + ".";
        renderList(d.users);
      } catch (er) { limMsg.className = "msg error"; limMsg.textContent = er.message; }
      limBtn.disabled = false;
    });
    root.appendChild(lim);

    // Importera Plex-konton
    var imp = el("div", "adm-card adm-import");
    collapsible(imp, "Plex-konton", "plexacct");
    imp.appendChild(el("p", "small", "Hämtar alla som har tillgång till din Plex-server (vänner och hemanvändare). " +
      "De loggar in med sitt Plex-konto som vanligt. Nya Plex-konton hämtas automatiskt när du öppnar den här sidan och varje natt. Behörigheterna från Plex gäller tills du ger ett konto egna behörigheter här."));
    var impInfo = el("p", "small adm-impinfo");
    impInfo.textContent = "Nattlig kontroll mot Plex kl. " + String(data.nightly_hour).padStart(2, "0") + ":00" +
      (data.plex_nightly_at ? " · senast " + fmtTs(data.plex_nightly_at) : "") +
      (data.plex_import_at ? " · senaste hämtning " + fmtTs(data.plex_import_at) : "") +
      ". Konton som tagits bort i Plex märks ”Finns inte längre i Plex” men tas inte bort.";
    imp.appendChild(impInfo);
    var impRow = el("div", "adm-foot");
    var impMsg = el("span", "msg"); impMsg.setAttribute("role", "status");
    var impBtn = el("button", "btn primary", "Importera från Plex"); impBtn.type = "button";
    var chkBtn = el("button", "btn", "Kör kontroll nu"); chkBtn.type = "button";
    impRow.appendChild(impMsg); impRow.appendChild(chkBtn); impRow.appendChild(impBtn); imp.appendChild(impRow);
    var chkOut = el("div", "adm-chk"); chkOut.hidden = true; imp.appendChild(chkOut);
    chkBtn.addEventListener("click", async function () {
      chkBtn.disabled = impBtn.disabled = true; impMsg.className = "msg"; impMsg.textContent = "Kontrollerar mot Plex …"; chkOut.hidden = true;
      try {
        var d = await api("/api/local/admin/users/plex-check", json("POST", {}));
        var r = d.result || {};
        impMsg.textContent = "";
        chkOut.innerHTML = ""; chkOut.hidden = false;
        chkOut.appendChild(el("strong", null, "Kontroll mot Plex " + fmtTs(d.plex_nightly_at)));
        var ul = el("ul");
        function line(txt, bad) { ul.appendChild(el("li", bad ? "ev-bad" : null, txt)); }
        if (r.error) line("Kunde inte hämta kontona från plex.tv: " + r.error, true);
        else {
          line(r.total + " konton har tillgång till din Plex-server" + (r.added ? " · " + r.added + " nya hämtades in" : " · inga nya"));
          if (r.pending) line(r.pending + (r.pending === 1 ? " inbjudan har" : " inbjudningar har") + " inte accepterats än");
        }
        line(r.missing && r.missing.length ? "Finns inte längre i Plex: " + r.missing.join(", ") + (r.missing_new && r.missing_new.length ? " (nytt: " + r.missing_new.join(", ") + ")" : "") : "Alla Plex-konton på sidan finns kvar i Plex", !!(r.missing && r.missing.length));
        line(r.no_access && r.no_access.length ? "Ingen åtkomst i Plex: " + r.no_access.join(", ") + (r.no_access_new && r.no_access_new.length ? " (nytt: " + r.no_access_new.join(", ") + ")" : "") : "Alla som loggat in har fortfarande åtkomst", !!(r.no_access && r.no_access.length));
        chkOut.appendChild(ul);
        renderList(d.users);
      } catch (err) { impMsg.className = "msg error"; impMsg.textContent = err.message; }
      chkBtn.disabled = impBtn.disabled = false;
    });
    pK.appendChild(imp);
    impBtn.addEventListener("click", async function () {
      impBtn.disabled = true; impMsg.className = "msg"; impMsg.textContent = "Hämtar från plex.tv …";
      try {
        var d = await api("/api/local/admin/users/import-plex", json("POST"));
        impMsg.textContent = d.added ? d.added + (d.added === 1 ? " nytt konto" : " nya konton") + " importerades (" + d.total + " totalt i Plex)."
          : "Inga nya konton – alla " + d.total + " finns redan.";
        if (d.pending) impMsg.textContent += " " + d.pending + (d.pending === 1 ? " inbjudan" : " inbjudningar") + " i Plex har inte accepterats än – de kommer in när de accepterats.";
        renderList(d.users);
      } catch (err) { impMsg.className = "msg error"; impMsg.textContent = err.message; }
      impBtn.disabled = false;
    });

    // Inbjudningslänkar: mottagaren väljer själv namn och lösenord
    pK.appendChild(mfaAdminCard());
    pK.appendChild(inviteCard(data, sectionPicker, requestPicker, {
      genPassword: genPassword,
      onCreated: function (users, email) {
        var nu = users.filter(function (x) { return x.email === email; })[0];
        if (nu) selUid = String(nu.id);
        renderList(users); showSel();
      }
    }));

    pK.appendChild(msg);

    var listHead = el("h2", "adm-h2", "Konton");
    var pickWrap = el("div", "adm-pick");
    pickWrap.appendChild(el("span", "small", "Välj ett konto för att se och ändra behörigheter"));
    var pickBtn = el("button", "adm-pick-btn"); pickBtn.type = "button";
    pickBtn.setAttribute("aria-haspopup", "listbox"); pickBtn.setAttribute("aria-expanded", "false");
    var pickMenu = el("div", "adm-pick-menu"); pickMenu.hidden = true;
    var pickQ = el("input", "adm-pick-q"); pickQ.type = "search"; pickQ.placeholder = "Sök namn eller e-post…"; pickQ.autocomplete = "off";
    var pickOpts = el("div", "adm-pick-opts"); pickOpts.setAttribute("role", "listbox");
    pickMenu.appendChild(pickQ); pickMenu.appendChild(pickOpts);
    pickWrap.appendChild(pickBtn); pickWrap.appendChild(pickMenu);
    var list = el("ul", "adm-list");
    pK.appendChild(listHead); pK.appendChild(pickWrap); pK.appendChild(list);
    var selUid = "", pickUsers = [];
    try { selUid = sessionStorage.getItem("fd_adm_uid") || ""; } catch (e) {}
    function showSel() {
      try { sessionStorage.setItem("fd_adm_uid", selUid); } catch (e) {}
      Array.prototype.forEach.call(list.children, function (li) { li.hidden = li.getAttribute("data-uid") !== selUid; });
      paintPickBtn();
    }
    function userTags(u) {
      var t = [[u.type === "local" ? "E-post" : "Plex", u.type === "local" ? "is-mail" : "is-plex"]];
      if (u.is_admin) t.push(["Admin", "is-admin"]);
      if (u.blocked) t.push(["Blockerad", "is-off"]);
      else if (u.locked_until) t.push(["Spärrad", "is-off"]);
      else if (u.disabled) t.push([u.type === "local" ? "Avstängd" : "Ingen åtkomst", "is-off"]);
      if (u.plex_missing) t.push(["Finns inte i Plex", "is-off"]);
      if (u.id === data.me) t.push(["Du", "is-admin"]);
      return t;
    }
    function warn(u) { return !!(u.blocked || u.locked_until); }
    function paintPickBtn() {
      pickBtn.innerHTML = "";
      var u = pickUsers.filter(function (x) { return String(x.id) === selUid; })[0];
      var lab = el("span", "adm-pick-cur");
      if (u) {
        lab.appendChild(el("strong", null, (warn(u) ? "⚠ " : "") + u.name));
        if (u.email) lab.appendChild(el("span", "adm-pick-mail", " · " + u.email));
      } else lab.appendChild(el("span", "adm-pick-ph", "— Välj användare (" + pickUsers.length + ") —"));
      pickBtn.appendChild(lab);
      pickBtn.appendChild(el("span", "adm-pick-car", pickMenu.hidden ? "⌄" : "⌃"));
    }
    function renderOpts() {
      var q = pickQ.value.trim().toLowerCase();
      pickOpts.innerHTML = "";
      var hits = pickUsers.filter(function (u) { return !q || String(u.name).toLowerCase().indexOf(q) >= 0 || String(u.email || "").toLowerCase().indexOf(q) >= 0; });
      if (!hits.length) { pickOpts.appendChild(el("div", "adm-pick-none small", "Inga konton matchar.")); return; }
      hits.forEach(function (u) {
        var o = el("button", "adm-pick-opt" + (String(u.id) === selUid ? " is-on" : "")); o.type = "button";
        o.setAttribute("role", "option"); o.setAttribute("aria-selected", String(u.id) === selUid ? "true" : "false");
        var l1 = el("div", "adm-pick-l1");
        l1.appendChild(el("strong", null, (warn(u) ? "⚠ " : "") + u.name));
        userTags(u).forEach(function (t) { l1.appendChild(el("span", "adm-tag " + t[1], t[0])); });
        o.appendChild(l1);
        o.appendChild(el("div", "adm-pick-mail", u.email || "Ingen e-postadress"));
        o.addEventListener("click", function () { selUid = String(u.id); closePick(); showSel(); });
        pickOpts.appendChild(o);
      });
    }
    function openPick() { pickMenu.hidden = false; pickBtn.setAttribute("aria-expanded", "true"); pickBtn.classList.add("is-open"); pickQ.value = ""; renderOpts(); paintPickBtn();
      if (window.matchMedia("(hover: hover)").matches) pickQ.focus();
      setTimeout(function () { try { pickMenu.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) {} }, 30); }
    function closePick() { pickMenu.hidden = true; pickBtn.setAttribute("aria-expanded", "false"); pickBtn.classList.remove("is-open"); paintPickBtn(); }
    pickBtn.addEventListener("click", function () { if (pickMenu.hidden) openPick(); else closePick(); });
    pickQ.addEventListener("input", renderOpts);
    pickQ.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { closePick(); pickBtn.focus(); }
      if (e.key === "Enter") { e.preventDefault(); var f = pickOpts.querySelector(".adm-pick-opt"); if (f) f.click(); }
    });
    document.addEventListener("click", function (e) {
      if (pickMenu.hidden || !pickWrap.isConnected) return;
      var path = e.composedPath ? e.composedPath() : [e.target];
      if (path.indexOf(pickWrap) < 0) closePick();
    });
    function fillPicker(users) {
      if (selUid && !users.some(function (u) { return String(u.id) === selUid; })) selUid = "";
      pickUsers = users.slice().sort(function (a, b) { return (a.plex_missing ? 1 : 0) - (b.plex_missing ? 1 : 0) || String(a.name).localeCompare(String(b.name), "sv"); });
      if (!pickMenu.hidden) renderOpts();
      paintPickBtn();
    }


    function renderList(users) {
      list.innerHTML = "";
      fillPicker(users);
      users.forEach(function (u) {
        var li = el("li", "adm-user" + (u.disabled ? " is-off" : ""));
        li.setAttribute("data-uid", String(u.id)); li.hidden = String(u.id) !== selUid;
        var who = el("div", "adm-who");
        var top = el("div", "adm-name");
        top.appendChild(el("strong", null, u.name));
        top.appendChild(el("span", "adm-tag " + (u.type === "local" ? "is-mail" : "is-plex"), u.type === "local" ? "E-post" : "Plex"));
        if (u.is_admin) top.appendChild(el("span", "adm-tag is-admin", u.plex_owner ? "Admin · Plex-ägare" : "Admin"));
        if (u.type !== "local" && u.site_perms && !u.is_admin) top.appendChild(el("span", "adm-tag", "Egna behörigheter"));
        if (u.type !== "local" && !u.signed_in_ever) top.appendChild(el("span", "adm-tag", "Har inte loggat in"));
        if (u.blocked) top.appendChild(el("span", "adm-tag is-off", "Blockerad" + (u.blocked_at ? " sedan " + fmtTs(u.blocked_at) : "")));
        if (u.disabled && !u.blocked) top.appendChild(el("span", "adm-tag is-off", u.type === "local" ? "Avstängd" : "Ingen åtkomst i Plex"));
        if (u.plex_missing) top.appendChild(el("span", "adm-tag is-off", "Finns inte längre i Plex"));
        if (u.locked_until) top.appendChild(el("span", "adm-tag is-off", "Spärrad till " + fmtTs(u.locked_until)));
        if (u.must_change_password) top.appendChild(el("span", "adm-tag", "Ska välja eget lösenord"));
        if (u.news_email || u.news_push) top.appendChild(el("span", "adm-tag", "Veckobrev" + (u.news_email && u.news_push ? " · e-post + notis" : u.news_email ? " · e-post" : " · notis")));
        who.appendChild(top);
        var secTxt = u.is_admin ? "Alla bibliotek"
          : u.type !== "local" && !u.site_perms ? "Bibliotek enligt Plex: " + (u.plex_sections && u.plex_sections.length ? secNames(u.plex_sections) : "synkas vid inloggning")
          : (u.sections == null ? "Alla bibliotek" : secNames(u.sections));
        who.appendChild(el("div", "small", (u.email || "") + " · " + secTxt + " · Senast inloggad " + (u.last_login ? fmtDate(u.last_login) : "aldrig")
          + " · " + (u.sessions || 0) + (u.sessions === 1 ? " inloggad enhet" : " inloggade enheter")));
        who.appendChild(el("div", "small adm-reqtxt", requestText(u) + (u.torrent && !u.is_admin ? " · Torrent" : "") + (u.plex_coll && !u.is_admin ? " · Plex-samlingar" : "")));
        li.appendChild(who);
        var common = el("div", "adm-acts");
        // Blockera/avblockera (alla konton utom ditt eget och Plex-serverns ägare)
        if (u.id !== data.me && !u.plex_owner) {
          var bl = el("button", "btn small-btn" + (u.blocked ? "" : " adm-del"), u.blocked ? "Avblockera" : "Blockera"); bl.type = "button";
          bl.addEventListener("click", async function () {
            if (!u.blocked && !confirm("Blockera " + u.name + "? Kontot loggas ut överallt och kan inte logga in förrän du avblockerar det.")) return;
            try {
              var d = await api("/api/local/admin/users/" + u.id + "/block", json("POST", { blocked: !u.blocked }));
              renderList(d.users);
              msg.className = "msg"; msg.textContent = u.name + (u.blocked ? " är avblockerad och kan logga in igen." : " är blockerad och utloggad överallt.");
              if (window.fdAlerts) window.fdAlerts();
            } catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
          });
          common.appendChild(bl);
        }
        if (u.locked_until) {
          var unl = el("button", "btn small-btn", "Lås upp"); unl.type = "button";
          unl.addEventListener("click", async function () { renderList((await api("/api/local/admin/users/" + u.id + "/unlock", json("POST"))).users); });
          common.appendChild(unl);
        }
        if (u.sessions) {
          var lo = el("button", "btn small-btn", u.id === data.me ? "Logga ut mina andra enheter" : "Logga ut överallt"); lo.type = "button";
          lo.addEventListener("click", async function () {
            if (u.id !== data.me && !confirm("Logga ut " + u.name + " från alla enheter?")) return;
            renderList((await api("/api/local/admin/users/" + u.id + "/logout", json("POST"))).users);
          });
          common.appendChild(lo);
        }
        // Välkomstguiden: visas vid nästa inloggning eller inte alls (finns alltid kvar i profilmenyn)
        var tl = el("label", "adm-tour"); tl.title = "Guiden finns alltid kvar i profilmenyn under Guide";
        var tc = el("input"); tc.type = "checkbox"; tc.checked = !!u.tour_pending;
        tl.appendChild(tc); tl.appendChild(document.createTextNode(" Visa guiden vid inloggning"));
        tc.addEventListener("change", async function () {
          tc.disabled = true;
          try {
            renderList((await api("/api/local/admin/users/" + u.id + "/tour", json("POST", { show: tc.checked }))).users);
            msg.className = "msg"; msg.textContent = u.name + (tc.checked ? " ser guiden nästa gång sidan öppnas." : " ser inte guiden automatiskt (finns kvar i profilmenyn).");
          } catch (err) { tc.checked = !tc.checked; tc.disabled = false; msg.className = "msg error"; msg.textContent = err.message; }
        });
        common.appendChild(tl);
        // Veckobrevet Nytt i Plex med e-post (personen kan själv ändra det under Nytt i Plex)
        var nl = el("label", "adm-tour");
        nl.title = u.email ? "Veckobrevet Nytt i Plex skickas varje fredag till " + u.email : "Kontot har ingen e-postadress";
        var nc = el("input"); nc.type = "checkbox"; nc.checked = !!u.news_email; nc.disabled = !u.email;
        nl.appendChild(nc); nl.appendChild(document.createTextNode(" Veckobrev med e-post" + (u.email ? "" : " (ingen e-post)")));
        nc.addEventListener("change", async function () {
          nc.disabled = true;
          try {
            renderList((await api("/api/local/admin/users/" + u.id + "/news", json("POST", { email: nc.checked }))).users);
            msg.className = "msg"; msg.textContent = u.name + (nc.checked ? " får veckobrevet Nytt i Plex med e-post." : " får inte längre veckobrevet med e-post.");
          } catch (err) { nc.checked = !nc.checked; nc.disabled = false; msg.className = "msg error"; msg.textContent = err.message; }
        });
        common.appendChild(nl);
        if (common.childElementCount) li.appendChild(common);
        if (u.type === "local") {
          var acts = el("div", "adm-acts");
          var pw = el("button", "btn small-btn", "Nytt lösenord"); pw.type = "button";
          pw.addEventListener("click", async function () {
            var np = prompt("Nytt tillfälligt lösenord för " + u.name + " (minst " + data.min_password + " tecken). Personen väljer ett eget vid nästa inloggning:", genPassword());
            if (!np) return;
            try { await api("/api/local/admin/users/" + u.id, json("PATCH", { password: np }));
              msg.className = "msg"; msg.textContent = "Nytt lösenord för " + u.name + ": " + np + " (personen loggas ut överallt)."; }
            catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
          });
          var mine = u.id === data.me;
          // Redigera: namn, e-post, bibliotek, önskningar och admin på ett ställe
          var editBtn = el("button", "btn small-btn primary", "Redigera"); editBtn.type = "button";
          editBtn.addEventListener("click", function () {
            var open = li.querySelector(".adm-edit");
            if (open) { open.remove(); editBtn.textContent = "Redigera"; return; }
            editBtn.textContent = "Stäng";
            var box = el("div", "adm-edit");
            var grid = el("div", "adm-grid");
            function inp(label, type, value) {
              var l = el("label", "adm-field"); l.appendChild(el("span", null, label));
              var i = el("input"); i.type = type; i.value = value || ""; l.appendChild(i); grid.appendChild(l); return i;
            }
            var eName = inp("Namn", "text", u.name), eMail = inp("E-post", "email", u.email);
            box.appendChild(grid);
            var adminChk = null;
            if (!mine) {
              var al = el("label", "adm-check adm-admin"); adminChk = el("input"); adminChk.type = "checkbox"; adminChk.checked = !!u.is_admin;
              al.appendChild(adminChk); al.appendChild(el("span", null, "Administratör: kan skapa, ändra och ta bort konton och ser alla bibliotek"));
              box.appendChild(al);
            }
            var secPk = sectionPicker(data.sections, u.sections);
            var reqPk = requestPicker(u.requests);
            box.appendChild(secPk.node); box.appendChild(reqPk.node);
            var lmPk = limitPicker(u); box.appendChild(lmPk.node);
            var trPk = torrentPicker(u); box.appendChild(trPk.node);
            var adminNote = el("p", "small adm-note", "Administratörer ser alla bibliotek och kan önska utan gräns. Valen nedan sparas och gäller om kontot inte längre är administratör.");
            box.insertBefore(adminNote, secPk.node);
            function adminState() {
              adminNote.hidden = !(adminChk ? adminChk.checked : u.is_admin);
            }
            if (adminChk) adminChk.addEventListener("change", adminState);
            adminState();
            var foot = el("div", "adm-foot");
            var emsg = el("span", "msg"); emsg.setAttribute("role", "status");
            var cancel = el("button", "btn small-btn", "Avbryt"); cancel.type = "button";
            var save = el("button", "btn small-btn primary", "Spara"); save.type = "button";
            var btnRow = el("div", "adm-acts"); btnRow.appendChild(cancel); btnRow.appendChild(save);
            foot.appendChild(emsg); foot.appendChild(btnRow);
            box.appendChild(foot);
            cancel.addEventListener("click", function () { box.remove(); editBtn.textContent = "Redigera"; });
            save.addEventListener("click", async function () {
              var body = { name: eName.value, email: eMail.value };
              if (adminChk) {
                if (adminChk.checked && !u.is_admin && !confirm(u.name + " blir administratör och kan skapa, ändra och ta bort konton. Fortsätta?")) return;
                body.is_admin = adminChk.checked;
              }
              body.sections = secPk.value(); body.requests = reqPk.value(); body.torrent = trPk.value(); body.plex_coll = trPk.coll(); body.req_limit = lmPk.value();
              save.disabled = true; emsg.className = "msg"; emsg.textContent = "Sparar …";
              try {
                var d = await api("/api/local/admin/users/" + u.id, json("PATCH", body));
                renderList(d.users);
                msg.className = "msg"; msg.textContent = "Ändringarna för " + body.name + " är sparade.";
              } catch (err) { emsg.className = "msg error"; emsg.textContent = err.message; save.disabled = false; }
            });
            li.appendChild(box);
            eName.focus();
          });
          var del = el("button", "btn small-btn adm-del", "Ta bort"); del.type = "button";
          del.addEventListener("click", async function () {
            if (!confirm("Ta bort kontot " + u.name + " (" + u.email + ")? Tittarhistoriken försvinner också.")) return;
            var d = await api("/api/local/admin/users/" + u.id, json("DELETE"));
            renderList(d.users);
          });
          var btns = mine ? [editBtn, pw] : [editBtn, pw, del];
          if (mine) acts.appendChild(el("span", "small", "Ditt konto"));
          btns.forEach(function (b) { acts.appendChild(b); });
          li.appendChild(acts);
        } else {
          li.appendChild(plexActions(u, li));
        }
        list.appendChild(li);
      });
    }
    // Plex-konton: admin på sidan och egna behörigheter (annars gäller Plex)
    function plexActions(u, li) {
      var acts = el("div", "adm-acts");
      var mine = u.id === data.me;
      var editBtn = el("button", "btn small-btn primary", "Redigera"); editBtn.type = "button";
      editBtn.addEventListener("click", function () {
        var open = li.querySelector(".adm-edit");
        if (open) { open.remove(); editBtn.textContent = "Redigera"; return; }
        editBtn.textContent = "Stäng";
        var box = el("div", "adm-edit");
        var al = el("label", "adm-check adm-admin"), adminChk = el("input"); adminChk.type = "checkbox"; adminChk.checked = !!u.is_admin;
        adminChk.disabled = !!u.plex_owner || mine;
        al.appendChild(adminChk);
        al.appendChild(el("span", null, "Administratör: kan skapa, ändra och ta bort konton och ser alla bibliotek" +
          (u.plex_owner ? " (Plex-serverns ägare är alltid admin)" : mine ? " (ditt eget konto)" : "")));
        box.appendChild(al);

        var src = el("fieldset", "adm-secs");
        src.appendChild(el("legend", null, "Behörigheter"));
        var srcRow = el("div", "adm-seclist");
        function radio(label, val) {
          var l = el("label", "adm-check"), r = el("input"); r.type = "radio"; r.name = "perm-" + u.id; r.value = val;
          r.checked = (val === "site") === !!u.site_perms;
          l.appendChild(r); l.appendChild(el("span", null, label)); srcRow.appendChild(l); return r;
        }
        var rPlex = radio("Från Plex (bibliotek som delats i Plex, önskningar enligt Seerr)", "plex");
        var rSite = radio("Egna på sidan (gäller bara här)", "site");
        src.appendChild(srcRow); box.appendChild(src);
        var plexInfo = el("p", "small adm-note", "Plex delar: " + (u.plex_sections && u.plex_sections.length ? secNames(u.plex_sections)
          : "inte känt än – synkas när personen loggar in") + ".");
        box.appendChild(plexInfo);
        var siteBox = el("div");
        var secPk = sectionPicker(data.sections, u.site_perms ? u.sections : (u.plex_sections && u.plex_sections.length ? u.plex_sections : null));
        var reqPk = requestPicker(u.site_perms ? u.requests : { movies: true, tv: true }, true);
        siteBox.appendChild(secPk.node); siteBox.appendChild(reqPk.node);
        siteBox.appendChild(el("p", "small adm-note", "Bibliotek som inte delats i Plex spelas med serverns behörighet, och tittarhistoriken för dem sparas här på sidan i stället för i personens Plex."));
        box.appendChild(siteBox);
        var lmPk = limitPicker(u); box.appendChild(lmPk.node);
        var trPk = torrentPicker(u); box.appendChild(trPk.node);
        var adminNote = el("p", "small adm-note", "Administratörer ser alla bibliotek och kan önska utan gräns.");
        box.appendChild(adminNote);
        function state() {
          adminNote.hidden = !adminChk.checked;
          siteBox.hidden = !rSite.checked;
          plexInfo.hidden = rSite.checked;
        }
        [adminChk, rPlex, rSite].forEach(function (x) { x.addEventListener("change", state); }); state();
        var foot = el("div", "adm-foot");
        var emsg = el("span", "msg"); emsg.setAttribute("role", "status");
        var cancel = el("button", "btn small-btn", "Avbryt"); cancel.type = "button";
        var save = el("button", "btn small-btn primary", "Spara"); save.type = "button";
        var btnRow = el("div", "adm-acts"); btnRow.appendChild(cancel); btnRow.appendChild(save);
        foot.appendChild(emsg); foot.appendChild(btnRow); box.appendChild(foot);
        cancel.addEventListener("click", function () { box.remove(); editBtn.textContent = "Redigera"; });
        save.addEventListener("click", async function () {
          var body = { site_perms: rSite.checked, torrent: trPk.value(), plex_coll: trPk.coll(), req_limit: lmPk.value() };
          if (!adminChk.disabled) {
            if (adminChk.checked && !u.is_admin && !confirm(u.name + " blir administratör och kan skapa, ändra och ta bort konton. Fortsätta?")) return;
            body.is_admin = adminChk.checked;
          }
          if (rSite.checked) { body.sections = secPk.value(); body.requests = reqPk.value(); }
          save.disabled = true; emsg.className = "msg"; emsg.textContent = "Sparar …";
          try {
            var d = await api("/api/local/admin/users/" + u.id, json("PATCH", body));
            renderList(d.users);
            msg.className = "msg"; msg.textContent = "Ändringarna för " + u.name + " är sparade.";
          } catch (err) { emsg.className = "msg error"; emsg.textContent = err.message; save.disabled = false; }
        });
        li.appendChild(box);
      });
      if (mine) acts.appendChild(el("span", "small", "Ditt konto"));
      acts.appendChild(editBtn);
      if (!mine && !u.plex_owner) {
        var del = el("button", "btn small-btn adm-del", "Ta bort"); del.type = "button";
        del.addEventListener("click", async function () {
          if (!confirm("Ta bort " + u.name + " från sidan? Behörigheter och historik här försvinner. Har personen kvar tillgång i Plex kan personen logga in igen.")) return;
          try { renderList((await api("/api/local/admin/users/" + u.id, json("DELETE"))).users); }
          catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
        });
        acts.appendChild(del);
      }
      return acts;
    }

    renderList(data.users);
    window.fdLocalRefreshUsers = async function () {
      if (!document.body.contains(list)) { window.fdLocalRefreshUsers = null; return; }
      try { renderList((await api("/api/local/admin/users")).users); loadAlerts(); } catch (e) {}
    };

    // Säkerhetsvarningar (samma som visas som banners) – historik
    var vh = el("div", "req-head"); vh.appendChild(el("h2", "adm-h2", "Säkerhetsvarningar")); pV.appendChild(vh);
    pV.appendChild(el("p", "small", "Inloggning utifrån från ett helt nytt nät (inte hemifrån eller via VPN), konton som spärrats efter för många felaktiga lösenord och blockerade konton som försökt logga in. Nya varningar visas som banners för alla administratörer tills någon trycker OK. Sparas i 90 dagar."));
    // Push-notiser vid varningar (per enhet)
    var pCard = el("div", "adm-card push-card");
    pCard.appendChild(el("h3", null, "🔔 Push-notiser vid varningar"));
    var pTxt = el("p", "small"); pCard.appendChild(pTxt);
    var pBtns = el("div", "adm-acts"); pCard.appendChild(pBtns);
    var pMsg = el("p", "msg"); pMsg.setAttribute("role", "status"); pCard.appendChild(pMsg);
    var pDev = el("div", "push-devs"); pCard.appendChild(pDev);
    pV.appendChild(pCard);
    function b64ToBytes(s) { s = s.replace(/-/g, "+").replace(/_/g, "/"); s += "===".slice((s.length + 3) % 4); var r = atob(s), a = new Uint8Array(r.length); for (var i = 0; i < r.length; i++) a[i] = r.charCodeAt(i); return a; }
    var isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    var standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
    async function pushSetup() {
      pBtns.innerHTML = ""; pDev.innerHTML = "";
      var info;
      try { info = await api("/api/local/admin/push"); } catch (e) { pTxt.textContent = e.message; return; }
      var supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
      var sub = null, reg = null;
      if (supported) {
        try { reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" }); await navigator.serviceWorker.ready; sub = await reg.pushManager.getSubscription(); } catch (e) { supported = false; }
      }
      var onHere = !!(sub && info.devices.some(function (d) { return d.endpoint === sub.endpoint; }));
      if (!supported) {
        pTxt.textContent = isIOS && !standalone
          ? "På iPhone och iPad fungerar push bara när Filmkväll ligger på hemskärmen: tryck Dela (rutan med pilen) → Lägg till på hemskärmen, öppna Filmkväll från ikonen och slå på notiserna här."
          : "Den här webbläsaren kan inte ta emot push-notiser.";
      } else if (Notification.permission === "denied") {
        pTxt.textContent = "Notiser är blockerade för Filmkväll i webbläsarens eller telefonens inställningar. Tillåt dem där och ladda om sidan.";
      } else {
        pTxt.textContent = onHere ? "Den här enheten får en notis direkt när en ny säkerhetsvarning kommer – även när sidan är stängd."
          : "Få en notis på den här enheten direkt när någon loggar in från ett nytt nät, ett konto spärras eller ett blockerat konto försöker logga in.";
        var tg = el("button", "btn small-btn" + (onHere ? "" : " primary"), onHere ? "Stäng av på den här enheten" : "Slå på på den här enheten"); tg.type = "button";
        tg.addEventListener("click", async function () {
          tg.disabled = true; pMsg.className = "msg"; pMsg.textContent = "";
          try {
            if (onHere) {
              await api("/api/local/admin/push/subscribe", json("DELETE", { endpoint: sub.endpoint }));
              await sub.unsubscribe();
            } else {
              if (await Notification.requestPermission() !== "granted") throw new Error("Notiser tilläts inte.");
              if (sub) await sub.unsubscribe();
              sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(info.public_key) });
              var sj = sub.toJSON(); sj.origin = location.origin;
              await api("/api/local/admin/push/subscribe", json("POST", sj));
              pMsg.textContent = "Klart! Tryck Skicka testnotis för att prova.";
            }
          } catch (e) { pMsg.className = "msg error"; pMsg.textContent = e.message || String(e); }
          pushSetup();
        });
        pBtns.appendChild(tg);
      }
      if (info.devices.length) {
        var tb = el("button", "btn small-btn", "Skicka testnotis"); tb.type = "button";
        tb.addEventListener("click", async function () {
          tb.disabled = true;
          try { var d = await api("/api/local/admin/push/test", json("POST", { origin: location.origin }));
                var t = d.sent ? "Testnotis skickad till " + d.sent + (d.sent === 1 ? " enhet." : " enheter.") : "Ingen enhet tog emot notisen.";
                (d.errors || []).forEach(function (x) { t += "\n" + x.host + ": " + (x.status ? "HTTP " + x.status : "nådde inte fram") + (x.reason ? " – " + x.reason : ""); });
                pMsg.className = d.sent ? "msg" : "msg error"; pMsg.style.whiteSpace = "pre-line"; pMsg.textContent = t; pushSetup(); }
          catch (e) { pMsg.className = "msg error"; pMsg.textContent = e.message; }
          tb.disabled = false;
        });
        pBtns.appendChild(tb);
        pDev.appendChild(el("span", "small", "Dina enheter med notiser:"));
        info.devices.forEach(function (d) {
          var row = el("div", "push-dev");
          row.appendChild(el("span", null, d.device + (sub && d.endpoint === sub.endpoint ? " (den här)" : "") + " · sedan " + fmtTs(d.created_at)));
          var rm = el("button", "btn small-btn", "Ta bort"); rm.type = "button";
          rm.addEventListener("click", async function () { await api("/api/local/admin/push/subscribe", json("DELETE", { endpoint: d.endpoint })); pushSetup(); });
          row.appendChild(rm); pDev.appendChild(row);
        });
      }
    }
    pushSetup();

    var alBox = el("div", "adm-alerts"); pV.appendChild(alBox);
    var AL = { new_ip: ["🌍", "Inloggning utifrån från nytt nät"], locked: ["🔒", "Konto spärrat"], blocked_attempt: ["⛔", "Blockerat konto försökte logga in"], mfa_mail: ["✉️", "Inloggningskod kunde inte skickas"] };
    async function loadAlerts() {
      try {
        var d = await api("/api/local/admin/alerts?all=1");
        alBox.innerHTML = "";
        if (!d.alerts.length) { alBox.appendChild(el("p", "small", "Inga varningar.")); return; }
        var tbl = el("div", "adm-al-list");
        d.alerts.forEach(function (a) {
          var r = el("div", "adm-al" + (a.dismissed_at ? " is-done" : ""));
          var k = AL[a.kind] || ["⚠️", a.kind];
          r.appendChild(el("span", "adm-al-ic", k[0]));
          var t = el("div", "adm-al-tx");
          t.appendChild(el("strong", null, k[1] + " – " + (a.username || a.ident || "okänt konto")));
          t.appendChild(el("span", "small", fmtTs(a.at) + (a.ip ? " · " + a.ip : "") + (a.device ? " · " + a.device : "") + (a.detail ? " · " + a.detail : "")
            + (a.dismissed_at ? " · stängd" : " · visas som banner")));
          r.appendChild(t); tbl.appendChild(r);
        });
        alBox.appendChild(tbl);
        if (location.hash === "#varningar") vh.scrollIntoView({ block: "start" });
      } catch (e) { alBox.textContent = e.message; }
    }
    loadAlerts();

    // Aktiva och inloggade användare
    var oh = el("div", "req-head"); oh.appendChild(el("h2", "adm-h2", "Aktiva och inloggade"));
    var oSum = el("span", "on-sum"); oh.appendChild(oSum); pI.appendChild(oh);
    pI.appendChild(el("p", "small", "Aktiv = har använt sidan de senaste 5 minuterna. Inloggad = har en giltig inloggning (upphör efter 14 dagar utan användning). Uppdateras var 30:e sekund."));
    var playBox = el("div", "on-playing"); pI.appendChild(playBox);
    var onBox = el("div"); pI.appendChild(onBox);
    var PAGES = [[/^\/(ka\/)?dilemma|^\/tv-forslag/, "Vad ska jag se?"], [/^\/movies?\//, "Filmsida"], [/^\/tv\//, "Seriesida"],
      [/^\/plex/, "Plex"], [/^\/senaste/, "Senaste"], [/^\/requests/, "Önskemål"], [/^\/(konto|account)/, "Konto"], [/^\/ditt-filmar/, "Ditt filmår"], [/^\/(for-dig|discover)/, "Upptäck"], [/^\/kalender/, "Kalender"], [/^\/swipe/, "Filmval tillsammans"], [/^\/nytt-i-plex/, "Nytt i Plex"], [/^\/nytt\/?$/, "Torrents"], [/^\/slumpa\/?$/, "Slumpa"],
      [/^\/(anvandare|admin)/, "Användare"], [/^\/anslutningar/, "Anslutningar"], [/^\/teman/, "Teman"], [/^\/importera-betyg/, "Importera betyg"], [/^\/mina-listor/, "Mina listor"], [/^\/filmserier/, "Filmserier"], [/^\/maraton/, "Maraton"], [/^\/jamfor/, "Jämför"], [/^\/topplistor/, "Topplistor"], [/^\/filmgata/, "Dagens filmgåta"], [/^\/smaktest/, "Smaktest"], [/^\/smakposter/, "Smakposter"], [/^\/senast-visade/, "Senast visade"], [/^\/lists\//, "Lista"], [/^\/importera/, "Importera"], [/^\/plex-matchning/, "Plex-matchning"], [/^\/kontakt/, "Kontakt"], [/^\/meddelanden/, "Meddelanden"], [/^\/streamforge/, "StreamForge"], [/^\/library-lifecycle/, "Library lifecycle"], [/^\/uppdatera/, "Uppdatera"], [/^\/search/, "Sök"], [/^\/$/, "Startsidan"]];
    function pageName(p) { if (!p) return ""; for (var i = 0; i < PAGES.length; i++) if (PAGES[i][0].test(p)) return PAGES[i][1]; return p; }
    function clock(ms) { var s = Math.floor(ms / 1000), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s % 60).padStart(2, "0"); }
    var showAll = false;
    function renderOnline(d) {
      oSum.innerHTML = "";
      [["on-dot on-live", d.active_users + (d.active_users === 1 ? " aktiv nu" : " aktiva nu")],
       [null, d.logged_in_users + (d.logged_in_users === 1 ? " inloggad användare" : " inloggade användare")],
       [null, d.sessions.length + (d.sessions.length === 1 ? " enhet" : " enheter")]].forEach(function (x, i) {
        if (i) oSum.appendChild(el("span", "on-sep", "·"));
        var sp = el("span", null, x[1]); if (x[0]) sp.prepend(el("i", x[0])); oSum.appendChild(sp);
      });
      playBox.innerHTML = "";
      d.playing.forEach(function (p) {
        var c = el("div", "on-play");
        c.appendChild(el("span", "on-play-ico", p.state === "paused" ? "❚❚" : "▶"));
        var t = el("div", "on-play-txt");
        t.appendChild(el("strong", null, (p.name || "Okänd") + " tittar på " + (p.title || "något") + (p.year ? " (" + p.year + ")" : "")));
        t.appendChild(el("span", "small", (p.state === "paused" ? "Pausad" : "Spelar") + " · " + clock(p.pos) +
          (p.duration ? " av " + clock(p.duration) : "")));
        if (p.duration) { var bar = el("div", "on-bar"); var f = el("i"); f.style.width = Math.min(100, p.pos / p.duration * 100) + "%"; bar.appendChild(f); t.appendChild(bar); }
        c.appendChild(t); playBox.appendChild(c);
      });
      onBox.innerHTML = "";
      if (!d.sessions.length) { onBox.appendChild(el("p", "small", "Ingen är inloggad.")); return; }
      var tbl = el("table", "sec-table"), hr = el("tr");
      ["", "Användare", "Enhet", "IP-adress", "Senast aktiv", "Sida", "Inloggad", ""].forEach(function (h) { hr.appendChild(el("th", null, h)); });
      var th = el("thead"); th.appendChild(hr); tbl.appendChild(th);
      var tb = el("tbody");
      var dayAgo = Date.now() / 1000 - 86400;
      var shown = showAll ? d.sessions : d.sessions.filter(function (x) { return x.active || x.last_seen >= dayAgo || x.sid === d.current_sid; });
      shown.forEach(function (x) {
        var tr = el("tr", x.active ? "is-live" : "");
        var dot = el("td"); dot.appendChild(el("i", "on-dot" + (x.active ? " on-live" : ""))); dot.title = x.active ? "Aktiv nu" : "Inloggad, inte aktiv"; tr.appendChild(dot);
        var who = el("td"); who.appendChild(el("span", "on-name", (x.name || "–") + (x.sid === d.current_sid ? " (du)" : "")));
        who.appendChild(el("span", "on-tag", (x.auth === "local" ? "E-post" : "Plex") + (x.is_admin ? " · admin" : "")));
        tr.appendChild(who);
        tr.appendChild(el("td", null, x.device || ""));
        tr.appendChild(el("td", null, x.ip || ""));
        tr.appendChild(el("td", null, x.active ? "Aktiv nu" : ago(x.last_seen)));
        var pg = el("td", null, x.page_title || pageName(x.page)); if (x.page_title) pg.title = x.page; tr.appendChild(pg);
        tr.appendChild(el("td", null, ago(x.created_at)));
        var act = el("td");
        if (x.sid !== d.current_sid) {
          var b = el("button", "btn btn-sm", "Logga ut");
          b.addEventListener("click", async function () {
            if (!confirm("Logga ut " + (x.name || "användaren") + " på " + (x.device || "den här enheten") + "?")) return;
            b.disabled = true;
            try { renderOnline(await api("/api/local/admin/sessions/" + encodeURIComponent(x.sid), { method: "DELETE" })); }
            catch (e) { b.disabled = false; alert(e.message); }
          });
          act.appendChild(b);
        }
        tr.appendChild(act);
        tb.appendChild(tr);
      });
      tbl.appendChild(tb);
      var wrap = el("div", "sec-scroll"); wrap.appendChild(tbl); onBox.appendChild(wrap);
      var hidden = d.sessions.length - shown.length;
      if (hidden > 0 || showAll) {
        var more = el("button", "btn btn-sm on-more", showAll ? "Visa bara senaste dygnet" : "Visa alla " + d.sessions.length + " enheter (" + hidden + " inte använda senaste dygnet)");
        more.addEventListener("click", function () { showAll = !showAll; renderOnline(d); });
        onBox.appendChild(more);
      }
    }
    async function loadOnline() { try { renderOnline(await api("/api/local/admin/online")); } catch (e) { /* tyst */ } }
    await loadOnline();
    var onTimer = setInterval(function () { if (!root.isConnected) { clearInterval(onTimer); return; } loadOnline(); }, 30000);

    // Inloggningslogg
    var lh = el("div", "req-head"); lh.appendChild(el("h2", "adm-h2", "Inloggningar"));
    var onlyBad = el("label", "adm-check"); var ob = el("input"); ob.type = "checkbox";
    onlyBad.appendChild(ob); onlyBad.appendChild(el("span", null, "Bara misslyckade"));
    lh.appendChild(onlyBad); pI.appendChild(lh);
    pI.appendChild(el("p", "small", "Senaste 150 inloggningsförsöken (sparas i 90 dagar). Efter 5 felaktiga lösenord spärras ett e-postkonto i 15 minuter, sedan längre för varje ny spärr."));
    var logBox = el("div"); pI.appendChild(logBox);
    async function loadLog() {
      var evs = await api("/api/local/admin/logins" + (ob.checked ? "?failed=1" : ""));
      logBox.innerHTML = "";
      logBox.appendChild(evs.length ? eventsList(evs, true, function () { loadLog(); if (window.fdLoadBlocks) window.fdLoadBlocks(); }, ob.checked) : el("p", "small", "Inga inloggningar registrerade än."));
    }
    ob.addEventListener("change", loadLog);
    await loadLog();

    // Blockerat: IP-adresser, nät och e-postadresser
    pB.appendChild(el("h2", "adm-h2", "Blockerat"));
    pB.appendChild(el("p", "small", "Blockerade IP-adresser och nät stoppas från hela sidan. Blockerade e-postadresser kan inte logga in – varken med e-post eller med ett Plex-konto som har adressen. Hemmanätet och din egen adress kan inte blockeras."));
    var bSeg = el("div", "adm-seg"), bKind = "ip";
    var segIp = el("button", "is-on", "IP-adresser"); segIp.type = "button";
    var segEm = el("button", null, "E-post"); segEm.type = "button";
    bSeg.appendChild(segIp); bSeg.appendChild(segEm); pB.appendChild(bSeg);
    var bForm = el("form", "adm-bform");
    var bVal = el("input"); bVal.required = true; bVal.autocomplete = "off"; bVal.setAttribute("autocapitalize", "off");
    var bDays = el("select");
    [[0, "För alltid"], [1, "1 dygn"], [7, "7 dagar"], [30, "30 dagar"]].forEach(function (d) { var o = el("option", null, d[1]); o.value = d[0]; bDays.appendChild(o); });
    var bWhy = el("input"); bWhy.placeholder = "Anledning (valfri)"; bWhy.maxLength = 200;
    var bAdd = el("button", "btn small-btn primary", "＋ Lägg till"); bAdd.type = "submit";
    bForm.appendChild(bVal); bForm.appendChild(bDays); bForm.appendChild(bWhy); bForm.appendChild(bAdd);
    pB.appendChild(bForm);
    var bMsg = el("p", "msg"); bMsg.setAttribute("role", "status"); pB.appendChild(bMsg);
    var pfBox = el("div", "adm-pf"); pB.appendChild(pfBox);
    var bList = el("div", "adm-blist"); pB.appendChild(bList);
    var bData = null;
    function paintPf(pf) {
      pfBox.innerHTML = "";
      if (!pf || !pf.configured) { pfBox.hidden = true; return; }
      pfBox.hidden = false;
      var t = el("span", null);
      if (pf.ok) { pfBox.className = "adm-pf is-ok"; t.textContent = "🛡️ Synkas till pfSense (alias " + pf.alias + ") · " + (pf.count || 0) + " adresser/nät · senast " + fmtTs(pf.at); }
      else if (pf.error) { pfBox.className = "adm-pf is-bad"; t.textContent = "⚠ pfSense: " + pf.error; }
      else { pfBox.className = "adm-pf"; t.textContent = "🛡️ pfSense: väntar på första synken …"; }
      pfBox.appendChild(t);
      var sb = el("button", "btn small-btn", "Synka nu"); sb.type = "button";
      sb.addEventListener("click", async function () {
        sb.disabled = true;
        try { var d = await api("/api/local/admin/blocks/sync", json("POST", {})); if (bData) bData.pfsense = d.pfsense; paintPf(d.pfsense); }
        catch (e) { bMsg.className = "msg error"; bMsg.textContent = e.message; sb.disabled = false; }
      });
      pfBox.appendChild(sb);
    }
    function paintSeg() {
      segIp.classList.toggle("is-on", bKind === "ip"); segEm.classList.toggle("is-on", bKind === "email");
      bVal.type = bKind === "email" ? "email" : "text";
      bVal.placeholder = bKind === "email" ? "namn@exempel.se" : "1.2.3.4 eller 1.2.0.0/16";
      if (!bData) return;
      var n = function (k) { return bData.blocks.filter(function (b) { return k === "email" ? b.kind === "email" : b.kind !== "email"; }).length; };
      segIp.textContent = "IP-adresser (" + n("ip") + ")"; segEm.textContent = "E-post (" + n("email") + ")";
      tabBtns.blockerat.textContent = "Blockerat" + (bData.blocks.length ? " (" + bData.blocks.length + ")" : "");
    }
    function pfLater() { if (bData && bData.pfsense && bData.pfsense.configured) setTimeout(function () { if (window.fdLoadBlocks) window.fdLoadBlocks(); }, 3000); }
    function renderBlocks(d) {
      bData = d; paintSeg(); bList.innerHTML = ""; paintPf(d.pfsense);
      var rows = d.blocks.filter(function (b) { return bKind === "email" ? b.kind === "email" : b.kind !== "email"; });
      if (!rows.length) { bList.appendChild(el("p", "small", bKind === "email" ? "Inga blockerade e-postadresser." : "Inga blockerade IP-adresser eller nät.")); return; }
      rows.forEach(function (b) {
        var r = el("div", "adm-brow" + (b.active ? "" : " is-old"));
        var top = el("div", "adm-brow-top");
        var nm = el("div"); nm.appendChild(el("strong", null, b.value));
        if (b.kind === "net") nm.appendChild(el("span", "adm-tag", "nät"));
        if (!b.active) nm.appendChild(el("span", "adm-tag", "utgången"));
        top.appendChild(nm);
        var rm = el("button", "btn small-btn", b.active ? "Ta bort" : "Rensa"); rm.type = "button";
        rm.addEventListener("click", async function () {
          if (b.active && !confirm("Ta bort blockeringen av " + b.value + "?")) return;
          try { renderBlocks(await api("/api/local/admin/blocks/" + b.id, json("DELETE"))); pfLater(); } catch (e) { bMsg.className = "msg error"; bMsg.textContent = e.message; }
        });
        top.appendChild(rm); r.appendChild(top);
        r.appendChild(el("div", "small", (b.reason ? b.reason + " · " : "") + (b.expires_at ? (b.active ? "till " : "gick ut ") + fmtTs(b.expires_at) : "för alltid")));
        var st = el("div", "small"); st.appendChild(document.createTextNode("Av " + (b.by || "?") + " " + fmtTs(b.created_at) + " · "));
        st.appendChild(el("span", b.hits ? "adm-bhits" : null, b.hits + (b.hits === 1 ? " stoppat försök" : " stoppade försök")));
        if (b.last_hit) st.appendChild(document.createTextNode(", senast " + fmtTs(b.last_hit)));
        r.appendChild(st);
        bList.appendChild(r);
      });
    }
    window.fdLoadBlocks = async function () {
      if (!pB.isConnected) { window.fdLoadBlocks = null; return; }
      try { renderBlocks(await api("/api/local/admin/blocks")); } catch (e) { bMsg.className = "msg error"; bMsg.textContent = e.message; }
    };
    segIp.addEventListener("click", function () { bKind = "ip"; paintSeg(); if (bData) renderBlocks(bData); });
    segEm.addEventListener("click", function () { bKind = "email"; paintSeg(); if (bData) renderBlocks(bData); });
    bForm.addEventListener("submit", async function (e) {
      e.preventDefault(); bAdd.disabled = true; bMsg.className = "msg"; bMsg.textContent = "";
      try {
        renderBlocks(await api("/api/local/admin/blocks", json("POST", { value: bVal.value, days: +bDays.value, reason: bWhy.value })));
        bMsg.textContent = bVal.value.trim() + " är blockerad."; bVal.value = bWhy.value = ""; pfLater();
      } catch (err) { bMsg.className = "msg error"; bMsg.textContent = err.message; }
      bAdd.disabled = false;
    });
    paintSeg(); window.fdLoadBlocks();
    window.fdBlocksChanged = function () { if (window.fdLoadBlocks) { window.fdLoadBlocks(); setTimeout(function () { if (window.fdLoadBlocks) window.fdLoadBlocks(); }, 3000); } if (typeof loadLog === "function") loadLog(); loadAlerts(); };

  }


  /* ---------- Anslutningar (bara administratören) ---------- */
  // Mapp (Root Folder) och kvalitetsprofil för önskningar från e-postkonton – hämtas från Radarr/Sonarr
  async function arrSettings(card, svc) {
    var box = el("details", "cx-arr");
    box.appendChild(el("summary", null, "Mapp och kvalitetsprofil för önskningar"));
    var note = el("p", "small", "Hämtar mappar och profiler från " + svc.name + " …");
    box.appendChild(note);
    card.insertBefore(box, card.querySelector(".cx-foot"));
    var o;
    try { o = await api("/api/local/admin/arr/" + svc.service); }
    catch (e) { note.className = "msg error"; note.textContent = e.message; return; }
    note.remove();
    function tb(bytes) { return bytes ? (bytes / 1e12).toFixed(1).replace(".", ",") + " TB ledigt" : ""; }
    var grid = el("div", "adm-grid");
    function select(label, items, value) {
      var l = el("label", "adm-field"); l.appendChild(el("span", null, label));
      var sel = el("select", "cx-select");
      items.forEach(function (it) { var op = el("option", null, it[1]); op.value = it[0]; if (String(it[0]) === String(value)) op.selected = true; sel.appendChild(op); });
      l.appendChild(sel); grid.appendChild(l); return sel;
    }
    var rootSel = select("Mapp (Root Folder)", o.root_folders.map(function (f) {
      return [f.path, f.path + (f.free ? " – " + tb(f.free) : "") + (f.accessible === false ? " (ej åtkomlig)" : "")];
    }), o.current.root);
    var profSel = select("Kvalitetsprofil", o.profiles.map(function (p) { return [p.id, p.name]; }), o.current.profile);
    box.appendChild(grid);
    var foot = el("div", "adm-foot");
    var info = el("span", "small", (svc.service === "radarr" ? "Filmer" : "Serier") + " som e-postkonton önskar läggs till här.");
    var save = el("button", "btn small-btn primary", "Spara"); save.type = "button";
    foot.appendChild(info); foot.appendChild(save);
    box.appendChild(foot);
    var msg = el("p", "msg"); msg.setAttribute("role", "status"); box.appendChild(msg);
    save.addEventListener("click", async function () {
      save.disabled = true; msg.className = "msg"; msg.textContent = "";
      try {
        var r = await api("/api/local/admin/arr/" + svc.service, { method: "PUT", body: JSON.stringify({ root: rootSel.value, profile: profSel.value }) });
        msg.textContent = "Sparat: " + r.current.root + " · " + (o.profiles.filter(function (p) { return p.id === r.current.profile; })[0] || {}).name;
      } catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
      save.disabled = false;
    });
  }

  // Kontakt: skicka ett meddelande till admin och se svaren
  function msgCard(m, admin, onChange) {
    var c = el("article", "msg-card" + (admin && !m.read ? " msg-unread" : "") + (!admin && m.reply_new ? " msg-unread" : ""));
    var h = el("div", "msg-head");
    h.appendChild(el("span", "msg-cat msg-cat-" + m.category, m.category_label));
    if (admin) h.appendChild(el("strong", null, m.username || "?"));
    h.appendChild(el("span", "msg-time", fmtTime(m.created_at)));
    if (admin && !m.read) h.appendChild(el("span", "msg-new", "Ny"));
    if (!admin && m.reply_new) h.appendChild(el("span", "msg-new", "Nytt svar"));
    if (m.category === "problem") {
      h.appendChild(el("span", "msg-status msg-status-" + m.status, m.status_label));
    }
    c.appendChild(h);
    if (m.category === "problem" && m.title) {
      var tl = el(m.url ? "a" : "strong", "msg-title", m.title); if (m.url) tl.href = m.url;
      c.appendChild(tl);
    }
    c.appendChild(el("p", "msg-body", m.body));
    if (m.reply) {
      var r = el("div", "msg-reply");
      r.appendChild(el("span", "msg-reply-h", (admin ? "Ditt svar" : "Svar från admin") + " · " + fmtTime(m.replied_at)));
      r.appendChild(el("p", null, m.reply));
      c.appendChild(r);
    } else if (!admin && m.category === "problem" && m.status !== "open") {
    } else if (!admin) c.appendChild(el("p", "small msg-wait", m.category === "problem" ? "Admin har fått rapporten." : "Inget svar ännu."));
    if (admin) {
      var act = el("div", "msg-act");
      var rb = el("button", "btn small-btn", m.reply ? "Ändra svar" : "Svara"); rb.type = "button";
      var lb = el("button", "btn small-btn", m.read ? "Markera som oläst" : "Markera som läst"); lb.type = "button";
      var db_ = el("button", "btn small-btn msg-del", "Ta bort"); db_.type = "button";
      if (m.category === "problem") {
        [["fixed", "✓ Åtgärdad"], ["wontfix", "Går inte att åtgärda"], ["open", "Öppna igen"]].forEach(function (x) {
          if (x[0] === m.status || (x[0] === "open" && m.status === "open")) return;
          var sb2 = el("button", "btn small-btn" + (x[0] === "fixed" ? " msg-fix" : ""), x[1]); sb2.type = "button";
          sb2.addEventListener("click", function () { upd({ status: x[0] }); });
          act.appendChild(sb2);
        });
      }
      act.appendChild(rb); act.appendChild(lb); act.appendChild(db_); c.appendChild(act);
      var em = el("p", "msg"); c.appendChild(em);
      async function upd(body, method) {
        try { var d = await api("/api/local/admin/messages/" + m.id, { method: method || "POST", body: body ? JSON.stringify(body) : undefined });
              onChange(d.messages); }
        catch (e) { em.className = "msg error"; em.textContent = e.message; }
      }
      lb.addEventListener("click", function () { upd({ read: !m.read }); });
      db_.addEventListener("click", function () { if (confirm("Ta bort meddelandet från " + (m.username || "?") + "?")) upd(null, "DELETE"); });
      rb.addEventListener("click", function () {
        if (c.querySelector(".msg-replyform")) return;
        var f = el("form", "msg-replyform");
        var ta = el("textarea"); ta.rows = 3; ta.maxLength = 2000; ta.value = m.reply || ""; ta.placeholder = "Skriv ditt svar – " + (m.username || "användaren") + " ser det under Kontakt.";
        var sb = el("button", "btn", "Skicka svar"); sb.type = "submit";
        var cb = el("button", "btn small-btn", "Avbryt"); cb.type = "button";
        var row = el("div", "msg-act"); row.appendChild(sb); row.appendChild(cb);
        f.appendChild(ta); f.appendChild(row); act.insertAdjacentElement("afterend", f); ta.focus();
        cb.addEventListener("click", function () { f.remove(); });
        f.addEventListener("submit", function (e) { e.preventDefault(); upd({ reply: ta.value }); });
      });
      if (!m.read) c.addEventListener("click", function once(e) {
        if (e.target.closest("button,textarea")) return;
        c.removeEventListener("click", once); upd({ read: true });
      });
    }
    return c;
  }

  async function contactView(root) {
    root.classList.add("fd-narrow");
    document.title = "Kontakt | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Kontakt")); root.appendChild(head);
    root.appendChild(el("p", "lead", "Hittat ett fel, har en idé eller en fråga? Skriv här så hamnar det hos den som sköter Filmkväll. Svaret dyker upp längre ner på den här sidan."));
    var d = await api("/api/local/messages?seen=1");
    var form = el("form", "adm-card msg-form");
    var cats = el("div", "msg-cats");
    Object.keys(d.categories).forEach(function (k, i) {
      var l = el("label", "msg-catopt"), r = el("input"); r.type = "radio"; r.name = "msg-cat"; r.value = k; if (i === 0) r.checked = true;
      l.appendChild(r); l.appendChild(el("span", null, d.categories[k])); cats.appendChild(l);
    });
    var ta = el("textarea"); ta.rows = 5; ta.maxLength = 2000; ta.required = true; ta.placeholder = "Skriv ditt meddelande …"; ta.setAttribute("aria-label", "Meddelande");
    var cnt = el("span", "small msg-count", "0 / 2000");
    ta.addEventListener("input", function () { cnt.textContent = ta.value.length + " / 2000"; });
    var send = el("button", "btn msg-send", "Skicka"); send.type = "submit";
    var fm = el("p", "msg"); fm.setAttribute("role", "status");
    var foot = el("div", "msg-foot"); foot.appendChild(cnt); foot.appendChild(send);
    form.appendChild(cats); form.appendChild(ta); form.appendChild(foot); form.appendChild(fm);
    root.appendChild(form);
    var lh = el("h2", "adm-h2", "Dina meddelanden och rapporter"); root.appendChild(lh);
    var list = el("div", "msg-list"); root.appendChild(list);
    function draw(msgs) {
      list.innerHTML = "";
      if (!msgs.length) list.appendChild(el("p", "small", "Du har inte skickat något än."));
      msgs.forEach(function (m) { list.appendChild(msgCard(m, false)); });
    }
    draw(d.messages);
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      var cat = (form.querySelector("input[name=msg-cat]:checked") || {}).value;
      send.disabled = true; fm.className = "msg"; fm.textContent = "Skickar …";
      try {
        var r = await api("/api/local/messages", { method: "POST", body: JSON.stringify({ category: cat, body: ta.value }) });
        ta.value = ""; cnt.textContent = "0 / 2000"; fm.textContent = "Tack! Meddelandet är skickat.";
        draw(r.messages);
      } catch (err) { fm.className = "msg error"; fm.textContent = err.message; }
      send.disabled = false;
    });
    if (window.fdMsgBadges) window.fdMsgBadges();
  }

  async function inboxView(root) {
    root.classList.add("fd-narrow");
    document.title = "Meddelanden | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Meddelanden")); root.appendChild(head);
    root.appendChild(el("p", "lead", "Det användarna skickat via Kontakt och problem de rapporterat på titlar. Olästa ligger överst. Ditt svar och när du markerar ett problem som åtgärdat syns för användaren under Kontakt – och som notis om de har slagit på det."));
    var filt = el("div", "msg-filter"), list = el("div", "msg-list"), mode = "all";
    [["all", "Alla"], ["unread", "Olästa"], ["problem", "Problem"], ["bug", "Fel"], ["idea", "Idéer"], ["question", "Frågor"]].forEach(function (f) {
      var b = el("button", "chip" + (f[0] === "all" ? " on" : ""), f[1]); b.type = "button"; b.setAttribute("data-f", f[0]);
      b.addEventListener("click", function () { mode = f[0]; filt.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); }); draw(cur); });
      filt.appendChild(b);
    });
    root.appendChild(filt); root.appendChild(list);
    var cur = [];
    function draw(msgs) {
      cur = msgs; list.innerHTML = "";
      var shown = msgs.filter(function (m) { return mode === "all" || (mode === "unread" ? !m.read : m.category === mode); });
      if (!shown.length) list.appendChild(el("p", "small", "Inga meddelanden här."));
      shown.forEach(function (m) { list.appendChild(msgCard(m, true, function (ms) { draw(ms); if (window.fdMsgBadges) window.fdMsgBadges(); })); });
    }
    var d = await api("/api/local/admin/messages");
    draw(d.messages);
  }

  // Importera (admin): hämta en film eller serie från TMDB som saknas
  /* Plex-matchning: popup med filminfo från Plex eller TMDB (klick på omslaget) */
  function pmInfo(url, fallback, pick) {
    var old = document.getElementById("pm-info"); if (old) old.remove();
    var bg = el("div", "pm-info-bg fd-local-root"); bg.id = "pm-info";
    var box = el("div", "pm-info"); box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-label", "Filminfo"); bg.appendChild(box);
    var x = el("button", "pm-info-x", "✕"); x.type = "button"; x.setAttribute("aria-label", "Stäng");
    function close() { bg.remove(); document.removeEventListener("keydown", onKey); }
    function onKey(e) { if (e.key === "Escape") close(); }
    x.addEventListener("click", close);
    bg.addEventListener("click", function (e) { if (e.target === bg) close(); });
    document.addEventListener("keydown", onKey);
    box.appendChild(x);
    var body = el("div", "pm-info-body"); box.appendChild(body);
    body.appendChild(el("p", "small", "Hämtar …"));
    document.body.appendChild(bg); x.focus();
    api(url).then(function (d) {
      body.innerHTML = "";
      var top = el("div", "pm-info-top");
      var pst = el("div", "pm-info-poster");
      var src = d.poster || d.thumb || fallback;
      if (src) { var im = el("img"); im.src = src; im.alt = ""; pst.appendChild(im); }
      top.appendChild(pst);
      var tx = el("div", "pm-info-head");
      tx.appendChild(el("span", "pm-label", d.source));
      tx.appendChild(el("h2", null, d.title + (d.year ? " (" + d.year + ")" : "")));
      if (d.original_title && d.original_title !== d.title) tx.appendChild(el("span", "small", "Originaltitel: " + d.original_title));
      if (d.tagline) tx.appendChild(el("em", "small", d.tagline));
      var meta = [d.runtime ? d.runtime + " min" : null, d.seasons ? d.seasons + (d.seasons === 1 ? " säsong" : " säsonger") : null,
        d.episodes ? d.episodes + " avsnitt" : null, (d.genres || []).join(", ") || null, (d.countries || []).join(", ") || null,
        d.rating ? "★ " + String(d.rating).replace(".", ",") + (d.votes ? " (" + d.votes + " röster)" : "") : null].filter(Boolean);
      if (meta.length) tx.appendChild(el("span", "pm-info-meta", meta.join(" · ")));
      top.appendChild(tx); body.appendChild(top);
      function line(label, val) {
        if (!val || (Array.isArray(val) && !val.length)) return;
        var p = el("p", "pm-info-line"); p.appendChild(el("strong", null, label + ": "));
        p.appendChild(document.createTextNode(Array.isArray(val) ? val.join(", ") : val)); body.appendChild(p);
      }
      if (d.summary) body.appendChild(el("p", "pm-info-sum", d.summary));
      line("Regi", d.directors); line("Skådespelare", d.cast); line("Bolag", d.studio);
      line("Premiär", d.release_date);
      if (d.file) line("Fil", d.file + (d.resolution ? " · " + (/^\d+$/.test(d.resolution) ? d.resolution + "p" : d.resolution) : ""));
      if (d.ids) line("Id i Plex", Object.keys(d.ids).map(function (k) { return k.toUpperCase() + " " + d.ids[k]; }).join(" · ") || "inga – Plex har inte matchat titeln");
      var links = el("div", "pm-info-links");
      if (d.tmdb_url) { var a = el("a", null, "TMDB ↗"); a.href = d.tmdb_url; a.target = "_blank"; a.rel = "noopener noreferrer"; links.appendChild(a); }
      var imdb = d.imdb_id || (d.ids && d.ids.imdb);
      if (imdb) { var b = el("a", null, "IMDb ↗"); b.href = "https://www.imdb.com/title/" + imdb + "/"; b.target = "_blank"; b.rel = "noopener noreferrer"; links.appendChild(b); }
      if (pick) {
        var pb = el("button", "btn small-btn primary", "Välj den här"); pb.type = "button";
        pb.addEventListener("click", function () { close(); pick(); });
        links.appendChild(pb);
      }
      if (links.childNodes.length) body.appendChild(links);
    }).catch(function (er) { body.innerHTML = ""; body.appendChild(el("p", "small error", er.message)); });
  }

  /* Admin: Plex-matchning – senast tillagda titlar i Plex och vad sidan kopplat dem till; matcha om */
  async function plexMatchView(root) {
    root.classList.add("fd-narrow", "pm-compact");
    document.title = "Plex-matchning | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Plex-matchning")); root.appendChild(head);
    root.appendChild(el("p", "lead", "Senast tillagda titlar i Plex och vilken titel på sidan de är kopplade till. " +
      "Är kopplingen fel, eller saknas den, kan du matcha om. Det du väljer ligger kvar efter kommande synkar."));
    var type = "movie", filter = "all", offset = 0;
    try { var sv = JSON.parse(sessionStorage.getItem("fd-pm") || "{}"); type = sv.type === "show" ? "show" : "movie"; filter = sv.filter === "unmatched" ? "unmatched" : "all"; } catch (e) {}
    var bar = el("div", "pm-bar"); root.appendChild(bar);
    var tabs = el("nav", "libtabs pm-tabs"); tabs.setAttribute("aria-label", "Typ"); bar.appendChild(tabs);
    var chips = el("div", "pm-chips"); bar.appendChild(chips);
    var refBox = el("div", "pm-ref"); bar.appendChild(refBox);
    var refBtn = el("button", "btn small-btn", "⟳ Uppdatera"); refBtn.type = "button"; refBox.appendChild(refBtn);
    var refMsg = el("span", "small pm-refmsg"); refMsg.setAttribute("role", "status"); refBox.appendChild(refMsg);
    refBtn.addEventListener("click", async function () {
      refBtn.disabled = true; refMsg.textContent = "Uppdaterar …";
      var ok = await load(true);
      refMsg.textContent = ok ? "Uppdaterad " + new Date().toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" }) : "Gick inte att uppdatera";
      refBtn.disabled = false;
    });
    var info = el("p", "small pm-stat"); root.appendChild(info);
    var list = el("ul", "pm-list"); root.appendChild(list);
    var more = el("button", "btn pm-more", "Visa fler"); more.type = "button"; more.hidden = true; root.appendChild(more);
    function save() { try { sessionStorage.setItem("fd-pm", JSON.stringify({ type: type, filter: filter })); } catch (e) {} }
    function paintBar(d) {
      tabs.innerHTML = ""; chips.innerHTML = "";
      [["movie", "Filmer"], ["show", "Serier"]].forEach(function (t) {
        var b = el("button", "tab" + (type === t[0] ? " active" : ""), t[1]); b.type = "button";
        b.setAttribute("aria-pressed", type === t[0] ? "true" : "false");
        b.addEventListener("click", function () { if (type !== t[0]) { type = t[0]; save(); load(true); } });
        tabs.appendChild(b);
      });
      [["all", "Senast tillagda"], ["unmatched", "Inte matchade" + (d && d.unmatched ? " · " + d.unmatched : "")]].forEach(function (f) {
        var b = el("button", "pm-chip" + (filter === f[0] ? " is-on" : ""), f[1]); b.type = "button";
        b.setAttribute("aria-pressed", filter === f[0] ? "true" : "false");
        b.addEventListener("click", function () { if (filter !== f[0]) { filter = f[0]; save(); load(true); } });
        chips.appendChild(b);
      });
    }
    async function load(reset) {
      if (reset) { offset = 0; list.innerHTML = ""; }
      more.disabled = true; info.textContent = reset ? "Hämtar …" : info.textContent;
      try {
        var d = await api("/api/local/admin/plex-matches?type=" + type + "&filter=" + filter + "&offset=" + offset);
        paintBar(d);
        info.textContent = d.total + (type === "show" ? " serier" : " filmer") + " i Plex · " +
          (d.unmatched ? d.unmatched + " inte matchade" : "alla matchade") + " · senaste synk " + fmtTime(d.last_sync);
        if (!d.items.length && !offset) list.appendChild(el("li", "pm-empty", filter === "unmatched" ? "Allt är matchat." : "Inget i Plex än."));
        d.items.forEach(function (it) { list.appendChild(row(it)); });
        offset += d.items.length; more.hidden = !d.more;
        info.className = "small pm-stat";
        more.disabled = false;
        return true;
      } catch (er) { info.className = "small pm-stat error"; info.textContent = er.message; }
      more.disabled = false;
      return false;
    }
    more.addEventListener("click", function () { load(false); });
    function poster(src, cls, info) {
      var w = el(info ? "button" : "div", cls + (info ? " pm-click" : ""));
      if (info) { w.type = "button"; w.title = "Visa filminfo"; w.setAttribute("aria-label", "Visa filminfo");
        w.addEventListener("click", function (e) { e.stopPropagation(); info(); }); }
      if (src) { var im = el("img"); im.src = src; im.alt = ""; im.loading = "lazy"; w.appendChild(im); }
      return w;
    }
    function tmdbRef(id) { return id >= 1000000000 ? ["tv", id - 1000000000] : ["movie", id]; }
    function row(it) {
      var li = el("li", "pm-row");
      li.setAttribute("data-k", (it.title || "") + "|" + (it.year || ""));
      var main = el("div", "pm-main"); li.appendChild(main);
      var plexSide = el("div", "pm-side");
      plexSide.appendChild(poster(it.thumb, "pm-poster", function () {
        pmInfo("/api/local/admin/plex-matches/plex/" + encodeURIComponent(it.rating_key), it.thumb); }));
      var pt = el("div", "pm-text");
      pt.appendChild(el("span", "pm-label", "I Plex"));
      pt.appendChild(el("strong", null, it.title + (it.year ? " (" + it.year + ")" : "")));
      pt.appendChild(el("span", "small", [it.library, it.added_at ? "tillagd " + fmtDay(it.added_at) : null].filter(Boolean).join(" · ")));
      plexSide.appendChild(pt); main.appendChild(plexSide);
      main.appendChild(el("span", "pm-arrow", "→"));
      var siteSide = el("div", "pm-side");
      var m = it.match;
      if (m) {
        siteSide.appendChild(poster(m.poster, "pm-poster", function () {
          var ref = tmdbRef(m.id); pmInfo("/api/local/admin/plex-matches/tmdb/" + ref[0] + "/" + ref[1], m.poster); }));
        var st = el("div", "pm-text");
        st.appendChild(el("span", "pm-label", "På sidan" + (m.manual ? " · kopplad för hand" : "")));
        var a = el("a", "pm-title", m.title + (m.year ? " (" + m.year + ")" : "")); a.href = "/movies/" + m.id;
        a.addEventListener("click", function (e) { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go(a.getAttribute("href")); });
        st.appendChild(a);
        if (m.warn) st.appendChild(el("span", "pm-warn", "⚠ " + m.warn));
        siteSide.appendChild(st);
      } else {
        siteSide.appendChild(el("div", "pm-poster pm-none", "?"));
        var nt = el("div", "pm-text");
        nt.appendChild(el("span", "pm-label", "På sidan"));
        nt.appendChild(el("strong", "pm-bad", "Inte matchad"));
        nt.appendChild(el("span", "small", "Syns i Plex-biblioteket men inte på filmsidan"));
        siteSide.appendChild(nt);
      }
      main.appendChild(siteSide);
      var btn = el("button", "btn small-btn" + (m && !m.warn ? "" : " primary"), m ? "Matcha om" : "Matcha"); btn.type = "button";
      main.appendChild(btn);
      var panel = el("div", "pm-panel"); panel.hidden = true; li.appendChild(panel);
      btn.addEventListener("click", function () {
        if (!panel.hidden) { panel.hidden = true; return; }
        panel.hidden = false; panel.innerHTML = "";
        var form = el("form", "pm-form");
        var q = el("input"); q.type = "search"; q.value = it.title + (it.year ? " " + it.year : "");
        q.placeholder = "Titel, TMDB-länk eller IMDb-id"; q.setAttribute("aria-label", "Sök titel hos TMDB");
        var b = el("button", "btn small-btn", "Sök"); b.type = "submit";
        form.appendChild(q); form.appendChild(b); panel.appendChild(form);
        panel.appendChild(el("p", "small pm-tip", "Söker hos TMDB. Tips: klistra in länken till rätt film från themoviedb.org eller IMDb för en exakt träff."));
        var res = el("ul", "pm-res"); panel.appendChild(res);
        async function find() {
          var v = q.value.trim(); if (!v) return;
          // Årtal sist i sökningen används inte av TMDB:s namnsökning – det filtrerar bara bort för mycket
          var plain = v.replace(/\s+(19|20)\d\d$/, "");
          res.innerHTML = ""; res.appendChild(el("li", "small", "Söker …"));
          try {
            var d = await api("/api/local/admin/import/search?q=" + encodeURIComponent(plain));
            res.innerHTML = "";
            var want = type === "show" ? "tv" : "movie";
            // Alla träffar visas (en film i Plex kan vara en miniserie hos TMDB och tvärtom):
            // rätt sort först, sedan samma år som i Plex (±1 år)
            var hits = d.results.filter(function (r) { return r.media === "movie" || r.media === "tv"; });
            function score(r) {
              return (r.media === want ? 2 : 0) + (it.year && r.year && Math.abs(+r.year - it.year) <= 1 ? 1 : 0);
            }
            hits.sort(function (a, b) { return score(b) - score(a); });
            if (!hits.length) res.appendChild(el("li", "small", "Inga träffar. Prova ett kortare ord eller klistra in en länk."));
            hits.forEach(function (r) {
              var x = el("li", "pm-hit");
              var doPick = null;
              x.appendChild(poster(r.poster, "pm-poster pm-sm", function () {
                pmInfo("/api/local/admin/plex-matches/tmdb/" + r.media + "/" + r.tmdb_id, r.poster, doPick); }));
              var t = el("div", "pm-text");
              t.appendChild(el("strong", null, r.title + (r.year ? " (" + r.year + ")" : "")));
              if (it.year && r.year && Math.abs(+r.year - it.year) <= 1) t.appendChild(el("span", "small pm-yes", "Samma år som i Plex"));
              if (r.media !== want) t.appendChild(el("span", "small pm-cross", r.media === "tv"
                ? "Serie hos TMDB – kopplas ändå till " + (type === "show" ? "serien" : "filmen") + " i Plex"
                : "Film hos TMDB – kopplas ändå till serien i Plex"));
              t.appendChild(el("span", "small", ["TMDB " + r.tmdb_id, r.original_title && r.original_title !== r.title ? r.original_title : null,
                r.votes ? r.votes + " röster" : null, r.local_id ? "finns på sidan" : "hämtas in"].filter(Boolean).join(" · ")));
              x.appendChild(t);
              var cur = m && m.id === (r.local_id || -1);
              if (cur) x.appendChild(el("span", "small pm-cur", "Nuvarande"));
              else {
                var pick = el("button", "btn small-btn primary", "Välj"); pick.type = "button";
                doPick = function () { pick.click(); };
                pick.addEventListener("click", async function () {
                  pick.disabled = true; pick.textContent = "Kopplar …";
                  try {
                    var out = await api("/api/local/admin/plex-matches/link", { method: "POST",
                      body: JSON.stringify({ rating_key: it.rating_key, tmdb_id: r.tmdb_id, media: r.media }) });
                    it.match = { id: out.local_id, title: r.title, year: r.year, poster: r.poster, manual: true, warn: null };
                    var nr = row(it); li.replaceWith(nr);
                    if (out.also) {
                      nr.appendChild(el("p", "small pm-also", "Kopplade även " + out.also + (out.also === 1 ? " dubblett" : " dubbletter") +
                        " med samma titel och år."));
                    }
                    if (filter === "unmatched") {
                      // Matchade titlar försvinner ur "Inte matchade" efter en kort stund
                      var k = nr.getAttribute("data-k");
                      var gone = [nr].concat(out.also ? Array.prototype.filter.call(list.querySelectorAll(".pm-row"), function (o) {
                        return o !== nr && o.getAttribute("data-k") === k && o.querySelector(".pm-bad"); }) : []);
                      nr.classList.add("pm-done");
                      setTimeout(function () {
                        gone.forEach(function (o) { o.classList.add("pm-out"); });
                        setTimeout(function () {
                          gone.forEach(function (o) { o.remove(); });
                          offset = Math.max(0, offset - gone.length);
                          var chip = chips.querySelector(".pm-chip.is-on");
                          var n = /· (\d+)/.exec(chip ? chip.textContent : "");
                          if (chip && n) chip.textContent = "Inte matchade" + (+n[1] - gone.length > 0 ? " · " + (+n[1] - gone.length) : "");
                          if (!list.querySelector(".pm-row")) list.appendChild(el("li", "pm-empty", "Allt är matchat."));
                        }, 400);
                      }, 2200);
                    }
                  } catch (er) { pick.disabled = false; pick.textContent = "Välj"; alert(er.message); }
                });
                x.appendChild(pick);
              }
              res.appendChild(x);
            });
          } catch (er) { res.innerHTML = ""; res.appendChild(el("li", "small error", er.message)); }
        }
        form.addEventListener("submit", function (e) { e.preventDefault(); find(); });
        find(); q.focus();
      });
      return li;
    }
    paintBar(null);
    await load(true);
  }

  async function importView(root) {
    root.classList.add("fd-narrow");
    document.title = "Importera | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Importera film eller serie")); root.appendChild(head);
    root.appendChild(el("p", "lead", "Saknas en titel? Sök på namn eller klistra in en länk eller ett id från TMDB eller IMDb (t.ex. tt0111161). Titeln hämtas från TMDB och syns sedan på sidan för alla. Finns den redan kan du uppdatera den."));
    var form = el("form", "imp-form");
    var q = el("input"); q.type = "search"; q.placeholder = "Namn, TMDB-länk, TMDB-id eller IMDb-id"; q.setAttribute("aria-label", "Sök titel");
    var go = el("button", "btn", "Sök"); go.type = "submit";
    form.appendChild(q); form.appendChild(go); root.appendChild(form);
    var msg = el("p", "msg"); msg.setAttribute("role", "status"); root.appendChild(msg);
    var list = el("div", "imp-list"); root.appendChild(list);
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      var v = q.value.trim(); if (!v) return;
      msg.className = "msg"; msg.textContent = "Söker hos TMDB …"; list.innerHTML = ""; go.disabled = true;
      try {
        var d = await api("/api/local/admin/import/search?q=" + encodeURIComponent(v));
        msg.textContent = d.results.length ? d.results.length + " träffar" : "Inga träffar.";
        d.results.forEach(function (r) { list.appendChild(row(r)); });
      } catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
      go.disabled = false;
    });
    function row(r) {
      var it = el("div", "imp-item");
      var img = el("div", "imp-poster");
      if (r.poster) { var im = el("img"); im.src = r.poster; im.alt = ""; im.loading = "lazy"; img.appendChild(im); }
      it.appendChild(img);
      var tx = el("div", "imp-text");
      var h = el("strong", null, r.title + (r.year ? " (" + r.year + ")" : "")); tx.appendChild(h);
      tx.appendChild(el("span", "imp-meta", (r.media === "tv" ? "Serie" : "Film") + " · TMDB " + r.tmdb_id +
        (r.original_title && r.original_title !== r.title ? " · " + r.original_title : "") + (r.votes ? " · " + r.votes + " röster" : "")));
      if (r.overview) tx.appendChild(el("span", "small", r.overview));
      it.appendChild(tx);
      var act = el("div", "imp-act");
      var b = el("button", "btn small-btn" + (r.local_id ? "" : " imp-new"), r.local_id ? "Uppdatera" : "Importera"); b.type = "button";
      var st = el("span", "small");
      function openLink(id) {
        var a = el("a", "imp-open", "Öppna"); a.href = "/movies/" + id; act.appendChild(a);
      }
      if (r.local_id) { st.textContent = "Finns redan"; openLink(r.local_id); }
      act.insertBefore(st, act.firstChild); act.appendChild(b);
      b.addEventListener("click", async function () {
        b.disabled = true; st.textContent = "Hämtar …";
        try {
          var d = await api("/api/local/admin/import", { method: "POST", body: JSON.stringify({ tmdb_id: r.tmdb_id, media: r.media }) });
          st.textContent = r.local_id ? "Uppdaterad ✓" : "Importerad ✓";
          if (!r.local_id) { r.local_id = d.local_id; openLink(d.local_id); b.textContent = "Uppdatera"; b.classList.remove("imp-new"); }
        } catch (err) { st.textContent = err.message; }
        b.disabled = false;
      });
      it.appendChild(act);
      return it;
    }
    q.focus();
  }

  // Teman (admin): mobilmenyns utseende. Påverkar inte Önskemål-temat under Anslutningar.
  async function themesView(root) {
    root.classList.add("fd-narrow");
    document.title = "Teman | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Teman")); root.appendChild(head);
    root.appendChild(el("p", "lead", "Bestäm hur mobilmenyn och sidan Önskemål ser ut för alla användare."));
    var card = el("section", "adm-card rq-theme-card");
    var mobFold = collapsible(card, "Mobilmenyn", "mobtheme");
    card.appendChild(el("p", "small", "Gäller bara i mobilen. Menyraden längst ner är alltid Hem · Movies & TV · Upptäck · Listor, och profilmenyn (din bild uppe till höger) har resten. Temat avgör var Vad ska jag se?, Önskemål, Plex och Randomizer ligger."));
    var OPTS = [["A", "Snabbval under sidhuvudet", "En rad knappar direkt under sidhuvudet: Vad ska jag se? · Önskemål · Plex · Randomizer. Alltid ett tryck bort. (Standard)"],
                ["B", "Snabbval i profilmenyn", "Sidan hålls ren. Önskemål, Plex och Random film/serie/lista ligger som stora knappar överst i profilmenyn."]];
    var grid = el("div", "rq-theme-grid"), msg = el("p", "msg"); msg.setAttribute("role", "status");
    var radios = OPTS.map(function (t) {
      var l = el("label", "rq-theme-opt"), r = el("input"); r.type = "radio"; r.name = "mob-theme"; r.value = t[0];
      l.appendChild(r);
      var tx = el("span"); tx.appendChild(el("strong", null, t[0] + " · " + t[1])); tx.appendChild(el("span", "small", t[2]));
      l.appendChild(tx); grid.appendChild(l);
      r.addEventListener("change", async function () {
        msg.className = "msg"; msg.textContent = "Sparar …";
        try {
          var d = await api("/api/local/admin/settings/mobile-theme", { method: "PUT", body: JSON.stringify({ theme: r.value }) });
          if (window.fdSetMobileTheme) window.fdSetMobileTheme(d.theme);
          msg.textContent = "Tema " + d.theme + " gäller nu i mobilen för alla (de ser det nästa gång sidan laddas)."; mobFold.setSub("tema " + d.theme);
        } catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
      });
      return r;
    });
    card.appendChild(grid); card.appendChild(msg);
    root.appendChild(card);
    // Requests-sidans tema (gäller alla användare, bara admin kan byta)
    var themeCard = el("section", "adm-card rq-theme-card"); themeCard.id = "requests-tema";
    var rqFold = collapsible(themeCard, "Önskemål – tema", "rqtheme");
    themeCard.appendChild(el("p", "small", "Hur sidan Önskemål ser ut för alla användare. Bara administratörer kan byta."));
    var THEMES = [["A", "Stegrad", "Sex steg i en rad med tiden under varje. Klick på ett steg visar detaljerna."],
                  ["B", "Tidslinje", "Alla händelser uppifrån och ner, även omförsök. Lätt att läsa på mobil."],
                  ["C", "Lista + detaljpanel", "Korta kort med status och filter. Klick öppnar en panel med alla steg. (Standard)"],
                  ["D", "Kompakt tabell", "En rad per önskemål med sex små staplar. Tiderna visas när man håller över eller trycker."]];
    var tGrid = el("div", "rq-theme-grid"), tMsg = el("p", "msg"); tMsg.setAttribute("role", "status");
    var tRadios = THEMES.map(function (t) {
      var l = el("label", "rq-theme-opt"), r = el("input"); r.type = "radio"; r.name = "rq-theme"; r.value = t[0];
      l.appendChild(r);
      var tx = el("span"); tx.appendChild(el("strong", null, t[0] + " · " + t[1])); tx.appendChild(el("span", "small", t[2]));
      l.appendChild(tx); tGrid.appendChild(l);
      r.addEventListener("change", async function () {
        tMsg.className = "msg"; tMsg.textContent = "Sparar …";
        try { var d = await api("/api/local/admin/settings/requests-theme", { method: "PUT", body: JSON.stringify({ theme: r.value }) });
          tMsg.textContent = "Tema " + d.theme + " gäller nu på Önskemål för alla."; rqFold.setSub("tema " + d.theme); }
        catch (e) { tMsg.className = "msg error"; tMsg.textContent = e.message; }
      });
      return r;
    });
    themeCard.appendChild(tGrid); themeCard.appendChild(tMsg);
    root.appendChild(themeCard);
    api("/api/local/admin/settings/requests-theme").then(function (d) {
      tRadios.forEach(function (r) { r.checked = r.value === d.theme; });
      rqFold.setSub("tema " + d.theme);
      if (location.hash === "#requests-tema") {
        if (themeCard.classList.contains("is-collapsed")) themeCard.querySelector(".adm-fold").click();
        themeCard.scrollIntoView({ block: "start" });
      }
    }).catch(function () {});
    var d = await api("/api/local/admin/settings/mobile-theme");
    radios.forEach(function (r) { r.checked = r.value === d.theme; });
    mobFold.setSub("tema " + d.theme);
  }

  async function connectionsView(root) {
    root.classList.add("fd-narrow");
    document.title = "Anslutningar | Filmkväll";
    var head = el("div", "req-head");
    head.appendChild(el("h1", null, "Anslutningar"));
    var all = el("button", "btn small-btn", "Testa alla"); all.type = "button";
    head.appendChild(all);
    root.appendChild(head);
    root.appendChild(el("p", "lead", "Testa att Filmkväll når Plex, Seerr, Radarr, Sonarr, qBittorrent, TheTVDB och IMDb med inställningarna i containern."));

    // Välkomstguidens texter (admin kan ändra rubrik och text i varje ruta)
    var gCard = el("details", "adm-card gt-card"); gCard.id = "guide-texter";
    var gSum = el("summary"); gSum.appendChild(el("h2", null, "Välkomstguide – texter"));
    gSum.appendChild(el("span", "small gt-sum-note", "Ändra rubrik och text i guidens rutor"));
    gCard.appendChild(gSum);
    gCard.appendChild(el("p", "small", "Skriv **så här** för fetstil och {namn} för användarens namn. Lämna ett fält tomt för att använda standardtexten."));
    var gList = el("div", "gt-list"), gMsg = el("p", "msg"); gMsg.setAttribute("role", "status");
    var gRows = [];
    function gCollect() {
      var out = {};
      gRows.forEach(function (r) {
        var t = r.t.value.trim(), x = r.x.value.trim(), o = {};
        if (t && t !== r.d.title) o.title = t;
        if (x && x !== r.d.text) o.text = x;
        if (o.title || o.text) out[r.d.id] = o;
      });
      return out;
    }
    function gMark(r) { r.box.classList.toggle("gt-changed", r.t.value.trim() !== r.d.title || r.x.value.trim() !== r.d.text); }
    function gBuild(over) {
      gList.innerHTML = ""; gRows = [];
      var defs = window.fdTourDefaults ? window.fdTourDefaults() : [];
      defs.forEach(function (d, i) {
        var o = over[d.id] || {}, box = el("div", "gt-step");
        var hd = el("div", "gt-step-head");
        hd.appendChild(el("span", "gt-num", String(i + 1)));
        hd.appendChild(el("strong", null, d.label));
        if (d.note) hd.appendChild(el("span", "small", "(" + d.note + ")"));
        var reset = el("button", "btn small-btn gt-reset", "Återställ"); reset.type = "button";
        hd.appendChild(reset); box.appendChild(hd);
        var lt = el("label", "gt-f"); lt.appendChild(el("span", null, "Rubrik"));
        var t = el("input"); t.type = "text"; t.maxLength = 80; t.value = o.title || d.title; lt.appendChild(t);
        var lx = el("label", "gt-f"); lx.appendChild(el("span", null, "Text"));
        var x = el("textarea"); x.rows = 3; x.maxLength = 700; x.value = o.text || d.text; lx.appendChild(x);
        box.appendChild(lt); box.appendChild(lx); gList.appendChild(box);
        var r = { d: d, t: t, x: x, box: box }; gRows.push(r);
        [t, x].forEach(function (f) { f.addEventListener("input", function () { gMark(r); }); });
        reset.addEventListener("click", function () { t.value = d.title; x.value = d.text; gMark(r); });
        gMark(r);
      });
    }
    var gBtns = el("div", "gt-btns");
    var gSave = el("button", "btn", "Spara texter"); gSave.type = "button";
    var gPrev = el("button", "btn small-btn", "Förhandsvisa guiden"); gPrev.type = "button";
    var gAll = el("button", "btn small-btn", "Återställ alla"); gAll.type = "button";
    gBtns.appendChild(gSave); gBtns.appendChild(gPrev); gBtns.appendChild(gAll);
    gCard.appendChild(gList); gCard.appendChild(gBtns); gCard.appendChild(gMsg);
    gSave.addEventListener("click", async function () {
      gMsg.className = "msg"; gMsg.textContent = "Sparar …";
      try { await api("/api/local/admin/settings/tour-texts", { method: "PUT", body: JSON.stringify({ texts: gCollect() }) });
        gMsg.textContent = "Sparat. Guiden visar de nya texterna för alla."; }
      catch (e) { gMsg.className = "msg error"; gMsg.textContent = e.message; }
    });
    gPrev.addEventListener("click", function () { if (window.fdTour) window.fdTour(gCollect()); });
    gAll.addEventListener("click", function () {
      gRows.forEach(function (r) { r.t.value = r.d.title; r.x.value = r.d.text; gMark(r); });
      gMsg.className = "msg"; gMsg.textContent = "Standardtexterna är ifyllda – tryck Spara texter för att använda dem.";
    });
    root.appendChild(gCard);
    api("/api/local/admin/settings/tour-texts").then(function (d) {
      gBuild(d.texts || {});
      if (location.hash === "#guide-texter") { gCard.open = true; gCard.scrollIntoView({ block: "start" }); }
    }).catch(function () { gBuild({}); });

    var services = await api("/api/local/admin/connections");
    var runners = [];
    // Grupper två och två: Plex + Seerr, Radarr + Sonarr, qBittorrent
    var GROUPS = [["Plex och Seerr", "Bibliotek, inloggning och önskningar från Plex-konton", function (k) { return k === "plex" || k === "seerr"; }],
                  ["Radarr och Sonarr", "Önskningar från e-postkonton – filmer via Radarr, serier via Sonarr", function (k) { return k === "radarr" || k === "sonarr"; }],
                  ["qBittorrent", "Nedladdningsstatus på Önskemål (valfritt)", function (k) { return k.indexOf("qbittorrent") === 0; }],
                  ["TheTVDB och IMDb", "Fler förslag i Vad ska jag se? – serier från TheTVDB, betyg och topplistor från IMDb (valfritt)", function (k) { return k === "tvdb" || k === "imdb"; }]];
    var grids = GROUPS.map(function (g) {
      var sec = el("section", "cx-group");
      sec.appendChild(el("h2", "cx-gtitle", g[0]));
      sec.appendChild(el("p", "small cx-gsub", g[1]));
      var grid = el("div", "cx-list"); sec.appendChild(grid); root.appendChild(sec);
      return grid;
    });
    function gridFor(k) { for (var i = 0; i < GROUPS.length; i++) if (GROUPS[i][2](k)) return grids[i]; return grids[grids.length - 1]; }

    services.forEach(function (svc) {
      var list = gridFor(svc.service);
      var card = el("section", "cx-card");
      var top = el("div", "cx-top");
      var name = el("div", "cx-name");
      var h3 = el("h3", null, svc.name);
      name.appendChild(h3);
      top.appendChild(name);
      if (svc.renamable) {
        // Byt visningsnamn direkt på kortet
        var ren = el("button", "cx-rename", "Byt namn"); ren.type = "button";
        ren.title = "Byt namn på " + svc.name;
        name.appendChild(ren);
        ren.addEventListener("click", function () {
          if (card.querySelector(".cx-renform")) return;
          var f = el("form", "cx-renform");
          var inp = el("input"); inp.type = "text"; inp.maxLength = 40; inp.value = h3.textContent;
          inp.setAttribute("aria-label", "Nytt namn för " + svc.name); inp.placeholder = svc.default_name;
          var ok = el("button", "btn small-btn primary", "Spara"); ok.type = "submit";
          var no = el("button", "btn small-btn", "Avbryt"); no.type = "button";
          f.appendChild(inp); f.appendChild(ok); f.appendChild(no);
          f.appendChild(el("span", "small cx-renhint", "Lämna tomt för att återgå till \u201d" + svc.default_name + "\u201d."));
          ren.hidden = true; top.insertAdjacentElement("afterend", f);
          inp.focus(); inp.select();
          function close() { f.remove(); ren.hidden = false; }
          no.addEventListener("click", close);
          f.addEventListener("submit", async function (e) {
            e.preventDefault(); ok.disabled = true;
            try {
              var r = await api("/api/local/admin/connections/" + svc.service + "/name", { method: "PUT", body: JSON.stringify({ name: inp.value }) });
              h3.textContent = r.name; svc.name = r.name; ren.title = "Byt namn på " + r.name; close();
            } catch (err) { ok.disabled = false; inp.setCustomValidity(err.message); inp.reportValidity(); }
          });
        });
      }
      var badge = el("span", "cx-badge", svc.configured ? "Inte testad" : "Inte inställd");
      top.appendChild(badge);
      card.appendChild(top);
      card.appendChild(el("div", "small cx-url", svc.url || "Inte inställt"));
      var btn = el("button", "btn small-btn primary cx-btn", "Testa anslutning"); btn.type = "button";
      btn.disabled = !svc.configured;
      var cfoot = el("div", "cx-foot"); cfoot.appendChild(btn);
      var out = el("div", "cx-out"); out.setAttribute("role", "status"); out.setAttribute("aria-live", "polite");
      if (!svc.configured && svc.off_note) {
        out.appendChild(el("p", "small", svc.off_note));
      } else if (!svc.configured) {
        var miss = (svc.missing && svc.missing.length) ? svc.missing : svc.settings;
        out.appendChild(el("p", "small", "Containern saknar " + miss.join(" och ") + ". Fyll i " +
          (miss.length > 1 ? "dem" : "den") + " i Unraid (fältets Key ska vara exakt det namnet) och tryck Apply."));
      }
      card.appendChild(out);
      card.appendChild(cfoot);
      list.appendChild(card);

      async function run() {
        if (!svc.configured) return;
        btn.disabled = true; btn.textContent = "Testar …";
        badge.className = "cx-badge is-run"; badge.textContent = "Testar …";
        out.innerHTML = "";
        var r;
        try { r = await api("/api/local/admin/connections/" + svc.service + "/test", { method: "POST", body: "{}" }); }
        catch (e) { r = { ok: false, message: e.message, details: [] }; }
        badge.className = "cx-badge " + (r.ok ? "is-ok" : "is-bad");
        badge.textContent = r.ok ? "✓ Fungerar" : "✕ Fel";
        out.appendChild(el("p", "cx-msg " + (r.ok ? "is-ok" : "is-bad"), r.message + (r.ms != null ? " (" + r.ms + " ms)" : "")));
        if (r.details && r.details.length) {
          var ul = el("ul", "cx-details");
          r.details.forEach(function (d) { ul.appendChild(el("li", null, d)); });
          out.appendChild(ul);
        }
        if (r.hint) out.appendChild(el("p", "cx-hint", r.hint));
        out.appendChild(el("p", "small cx-when", "Testad " + new Date().toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit", second: "2-digit" })));
        btn.disabled = false; btn.textContent = "Testa igen";
      }
      btn.addEventListener("click", run);
      runners.push(run);
      if ((svc.service === "radarr" || svc.service === "sonarr") && svc.configured) arrSettings(card, svc);
    });
    all.addEventListener("click", async function () {
      all.disabled = true;
      await Promise.all(runners.map(function (f) { return f(); }));
      all.disabled = false;
    });
  }

  /* ---------- Ditt filmår (statistik per användare) och årskavalkaden ---------- */
  function stHours(h) { return h >= 10 ? Math.round(h) + " h" : String(h).replace(".", ",") + " h"; }
  function stNum(n) { return Number(n || 0).toLocaleString("sv-SE"); }
  function stPoster(item, cls) {
    var a = el(item.url ? "a" : "div", cls || "st-poster");
    if (item.url) a.href = item.url;
    if (item.poster) { var img = el("img"); img.src = item.poster; img.alt = ""; img.loading = "lazy"; a.appendChild(img); }
    else a.appendChild(el("span", "st-pfb", item.title || ""));
    a.title = item.title + (item.year ? " (" + item.year + ")" : "");
    return a;
  }
  function stCard(title) {
    var c = el("section", "st-card");
    if (title) c.appendChild(el("h3", null, title));
    return c;
  }
  function stBars(series) {
    var box = el("div", "st-bars-wrap");
    var bars = el("div", "st-bars"), labs = el("div", "st-blabels");
    var max = Math.max.apply(null, series.map(function (s) { return s.hours; }).concat([0.1]));
    series.forEach(function (s) {
      var col = el("div", "st-bar");
      var b = el("i"); b.style.height = Math.max(s.hours ? 3 : 0, Math.round(100 * s.hours / max)) + "%";
      col.title = s.label + ": " + stHours(s.hours);
      col.appendChild(b); bars.appendChild(col);
      labs.appendChild(el("span", null, s.label));
    });
    box.appendChild(bars); box.appendChild(labs);
    return box;
  }
  function stHeat(heat) {
    // Kvällar och nätter är det intressanta: visa 12–03 i block om tre timmar
    var cols = [[12, 15], [15, 18], [18, 20], [20, 22], [22, 24], [0, 3]];
    var names = ["mån", "tis", "ons", "tor", "fre", "lör", "sön"];
    var vals = heat.map(function (row) {
      return cols.map(function (c) { var s = 0; for (var h = c[0]; h < c[1]; h++) s += row[h]; return s; });
    });
    var max = Math.max.apply(null, [].concat.apply([1], vals));
    var g = el("div", "st-heat");
    g.appendChild(el("span"));
    ["12", "15", "18", "20", "22", "00"].forEach(function (t) { g.appendChild(el("span", "st-hl", t)); });
    vals.forEach(function (row, d) {
      g.appendChild(el("span", "st-hl", names[d]));
      row.forEach(function (v, i) {
        var c = el("i"); c.style.opacity = v ? (0.15 + 0.85 * v / max).toFixed(2) : "0.05";
        c.title = names[d] + " " + cols[i][0] + "–" + (cols[i][1] % 24) + ": " + v + " st";
        g.appendChild(c);
      });
    });
    return g;
  }

  async function statsView(root) {
    root.classList.add("fd-narrow");
    document.title = "Ditt filmår | Filmkväll";
    var params = new URLSearchParams(location.search);
    var yearParam = params.get("ar") || "";
    root.appendChild(el("h1", null, "Ditt filmår"));
    root.appendChild(el("p", "lead", "Det du har sett på Filmkväll och i Plex. Bara du ser din statistik."));
    var d = await api("/api/local/stats" + (yearParam ? "?year=" + encodeURIComponent(yearParam === "alla" ? "all" : yearParam) : ""));
    var nowY = new Date().getFullYear();
    var years = d.years.slice();
    if (years.indexOf(nowY) < 0) years.unshift(nowY);
    var chips = el("div", "st-chips");
    years.slice(0, 4).forEach(function (y) {
      var a = el("a", "tab" + (d.year === y ? " active" : ""), String(y)); a.href = "/ditt-filmar?ar=" + y; chips.appendChild(a);
    });
    var all = el("a", "tab" + (d.year == null ? " active" : ""), "Hela tiden"); all.href = "/ditt-filmar?ar=alla"; chips.appendChild(all);
    chips.addEventListener("click", function (e) {
      var a = e.target.closest("a"); if (!a) return; e.preventDefault(); go(a.getAttribute("href"));
    });
    root.appendChild(chips);

    var wy = d.wrapped_year;
    if (wy) {
      var wb = el("button", "st-wrapped-btn");
      wb.type = "button";
      wb.appendChild(el("b", null, "Ditt " + wy + " på Filmkväll"));
      wb.appendChild(el("span", null, "Årets kavalkad i sex kort ›"));
      wb.addEventListener("click", function () { openWrapped(wy); });
      root.appendChild(wb);
    }

    var t = d.totals;
    if (!t.movie_plays && !t.episodes) {
      root.appendChild(el("p", "st-empty", d.year ? "Ingen tittarhistorik för " + d.year + " än. Det du ser i Plex och här på sidan dyker upp efter nästa synk." :
        "Ingen tittarhistorik än. Det du ser i Plex och här på sidan dyker upp efter nästa synk."));
      if (params.get("kavalkad") && wy) openWrapped(wy);
      return;
    }
    var k = el("div", "st-kpis");
    [[stNum(t.movies), t.movies === 1 ? "film" : "filmer"], [stNum(t.episodes), "avsnitt"], [stHours(t.hours), "tittat"],
     [stNum(t.shows), t.shows === 1 ? "serie" : "serier"]].forEach(function (x) {
      var c = el("div", "st-kpi"); c.appendChild(el("b", null, x[0])); c.appendChild(el("span", null, x[1])); k.appendChild(c);
    });
    root.appendChild(k);

    var c1 = stCard(d.year ? "Timmar per månad" : "Timmar per år");
    c1.appendChild(stBars(d.series));
    root.appendChild(c1);

    var two = el("div", "st-two");
    if (d.genres.length) {
      var cg = stCard("Genrer");
      var gmax = d.genres[0].share || 1;
      d.genres.forEach(function (g) {
        var r = el("div", "st-hb"); r.appendChild(el("span", null, g.name));
        var bar = el("i"); bar.style.width = Math.round(100 * g.share / gmax) + "%";
        var track = el("span", "st-track"); track.appendChild(bar); r.appendChild(track);
        r.appendChild(el("span", "st-pct", g.share + " %")); cg.appendChild(r);
      });
      two.appendChild(cg);
    }
    var ch = stCard("När du tittar");
    ch.appendChild(stHeat(d.heat));
    if (d.fav_day) {
      var fp = el("p", "st-fun"); fp.appendChild(document.createTextNode("Favoritkväll: "));
      fp.appendChild(el("b", null, d.fav_day + (d.fav_hour != null ? " kl " + String(d.fav_hour).padStart(2, "0") : ""))); ch.appendChild(fp);
    }
    two.appendChild(ch);
    root.appendChild(two);

    function posterRow(title, items, badge) {
      if (!items.length) return;
      var c = stCard(title);
      var row = el("div", "st-posters");
      items.forEach(function (it) {
        var p = stPoster(it); var b = badge(it); if (b) p.appendChild(el("em", null, b)); row.appendChild(p);
      });
      c.appendChild(row); root.appendChild(c);
    }
    posterRow("Mest sedda serier", d.top_shows, function (s) { return s.episodes + " avs."; });
    posterRow("Filmer", d.top_movies, function (m) { return m.plays > 1 ? m.plays + " ggr" : ""; });

    var fun = stCard("Kul att veta");
    function line(parts) {
      var p = el("p", "st-fun");
      parts.forEach(function (x, i) { p.appendChild(i % 2 ? el("b", null, x) : document.createTextNode(x)); });
      fun.appendChild(p);
    }
    if (d.marathon) line(["Längsta maraton: ", d.marathon.episodes + " avsnitt", " av " + d.marathon.show + ", " + fmtDate(d.marathon.date)]);
    if (d.oldest) line(["Äldsta filmen du sett: ", d.oldest.title + " (" + d.oldest.year + ")"]);
    line(["Dagar med något på skärmen: ", stNum(t.days)]);
    if (d.rank && d.rank.beat_pct === 100) line(["Du har tittat ", "mest av alla", " på Filmkväll."]);
    else if (d.rank && d.rank.beat_pct >= 10) line(["Du har tittat mer än ", d.rank.beat_pct + " %", " av de andra på Filmkväll."]);
    if (d.ratings.count) {
      line(["Betyg du satt" + (d.year ? " i år" : "") + ": ", stNum(d.ratings.count), " (snitt " + String(d.ratings.avg).replace(".", ",") + ")"]);
      if (d.ratings.best.length) line(["Högst: ", d.ratings.best.slice(0, 3).map(function (b) { return b.title; }).join(", ")]);
    }
    root.appendChild(fun);
    root.appendChild(el("p", "small", "Tiden räknas från filmernas och avsnittens längd. Statistiken uppdateras med Plex ungefär var tionde minut."));
    if (params.get("kavalkad") && wy) openWrapped(wy);
  }

  /* Årskavalkaden: sex kort i helskärm (tryck/pil för nästa) */
  async function openWrapped(year) {
    var d;
    try { d = await api("/api/local/stats?year=" + year); } catch (e) { return; }
    var t = d.totals;
    var cards = [];
    var GR = ["#2a1d4a", "#4a2a14", "#123a3a", "#3a1430", "#14304a", "#3a3414"];
    function card(kicker, big, lines, poster) { cards.push({ kicker: kicker, big: big, lines: lines || [], poster: poster }); }
    if (!t.movie_plays && !t.episodes) {
      card("Ditt " + year, "Inget än", ["Ingen tittarhistorik för " + year + ". Titta på något så fylls det här i."]);
    } else {
      var dygn = Math.round(t.hours / 24 * 10) / 10;
      card("Under " + year + " tittade du", stHours(t.hours).replace(" h", " timmar"),
        [(dygn >= 1 ? "Det är " + String(dygn).replace(".", ",") + " dygn i soffan. " : "") + t.movies + (t.movies === 1 ? " film" : " filmer") + " och " + t.episodes + " avsnitt.",
         d.rank && d.rank.beat_pct >= 10 ? (d.rank.beat_pct === 100 ? "Mest av alla på Filmkväll." : "Mer än " + d.rank.beat_pct + " % av de andra på Filmkväll.") : ""]);
      if (d.top_movies.length) {
        var m = d.top_movies[0];
        card("Årets film", m.title, [m.plays > 1 ? "Du såg den " + m.plays + " gånger." : "En av " + t.movies + " filmer du såg i år."], m);
      }
      if (d.top_shows.length) {
        var s = d.top_shows[0];
        card("Din serie för året", s.title, [s.episodes + " avsnitt, " + stHours(s.hours).replace(" h", " timmar") + ".",
          d.marathon && d.marathon.show === s.title ? "Längsta maratonet: " + d.marathon.episodes + " avsnitt på en kväll." : ""], s);
      }
      if (d.genres.length) card("Din genre", d.genres[0].name, [d.genres[0].share + " % av det du såg.",
        d.genres.length > 2 ? "Sedan " + d.genres[1].name.toLowerCase() + " och " + d.genres[2].name.toLowerCase() + "." : ""]);
      if (d.fav_day) card("Favoritkvällen", d.fav_day.charAt(0).toUpperCase() + d.fav_day.slice(1),
        [d.fav_hour != null ? "Oftast runt kl " + String(d.fav_hour).padStart(2, "0") + "." : "", t.days + " dagar med något på skärmen."]);
      if (d.ratings.count) {
        var b = d.ratings.best[0];
        card("Dina betyg", String(d.ratings.count) + " st", ["Snittbetyg " + String(d.ratings.avg).replace(".", ",") + ".",
          b ? "Högst: " + b.title + "." : ""], b);
      }
    }
    var dlg = el("dialog", "st-wrap");
    var close = el("button", "st-wclose", "×"); close.type = "button"; close.setAttribute("aria-label", "Stäng");
    var dots = el("div", "st-dots");
    var body = el("div", "st-wbody");
    var tap = el("div", "st-wtap");
    cards.forEach(function () { dots.appendChild(el("i")); });
    dlg.appendChild(dots); dlg.appendChild(close); dlg.appendChild(body); dlg.appendChild(tap);
    var i = 0;
    function show() {
      var c = cards[i];
      dlg.style.background = "linear-gradient(170deg," + GR[i % GR.length] + ",#0d0d10 72%)";
      Array.prototype.forEach.call(dots.children, function (x, j) { x.classList.toggle("on", j <= i); });
      body.innerHTML = "";
      body.appendChild(el("p", "st-wk", c.kicker));
      body.appendChild(el("div", "st-wbig" + (c.big.length > 14 ? " long" : ""), c.big));
      c.lines.forEach(function (l) { if (l) body.appendChild(el("p", "st-wl", l)); });
      if (c.poster && c.poster.poster) { var img = el("img", "st-wposter"); img.src = c.poster.poster; img.alt = ""; body.appendChild(img); }
      tap.textContent = i < cards.length - 1 ? "Tryck för nästa ›" : "";
      if (i === cards.length - 1) {
        var a = el("a", "st-wall", "Se hela statistiken ›"); a.href = "/ditt-filmar?ar=" + year;
        a.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); dlg.close(); go(a.getAttribute("href")); });
        tap.appendChild(a);
      }
    }
    function step(n) { var j = i + n; if (j < 0 || j >= cards.length) return; i = j; show(); }
    dlg.addEventListener("click", function (e) {
      if (e.target === close || e.target.closest("a")) return;
      var r = dlg.getBoundingClientRect();
      step(e.clientX < r.left + r.width / 3 ? -1 : 1);
    });
    close.addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("keydown", function (e) {
      if (e.key === "ArrowRight" || e.key === " ") { e.preventDefault(); step(1); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); step(-1); }
    });
    dlg.addEventListener("close", function () { dlg.remove(); });
    document.body.appendChild(dlg);
    show();
    dlg.showModal();
  }
  window.fdOpenWrapped = openWrapped;

  /* ---------- Statistik likt Tautulli: grafer (SVG) ---------- */
  var TL_NS = "http://www.w3.org/2000/svg";
  var TL_KIND = [["movie", "Filmer", "var(--accent, #ffc61a)"], ["episode", "Serieavsnitt", "#4aa3ff"]];
  var TL_DEC = [["direct", "Direktuppspelning", "#3ccf7a"], ["copy", "Direktström", "#4aa3ff"], ["transcode", "Omkodning", "#ff8a4a"]];
  function tlSvg(tag, attrs) {
    var n = document.createElementNS(TL_NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === "style") n.style.cssText = attrs[k]; else n.setAttribute(k, attrs[k]); });
    return n;
  }
  function tlFmt(v, metric) {
    if (metric === "minutes") { var h = v / 60; return h >= 10 ? Math.round(h) + " h" : (Math.round(h * 10) / 10).toString().replace(".", ",") + " h"; }
    return stNum(v);
  }
  function tlNice(max) {
    if (max <= 0) return 1;
    var p = Math.pow(10, Math.floor(Math.log10(max))), n = max / p;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
  }
  function tlLegend(series) {
    var l = el("div", "tl-legend");
    series.forEach(function (s) { var i = el("span"); var sw = el("i"); sw.style.background = s.color; i.appendChild(sw); i.appendChild(document.createTextNode(s.name)); l.appendChild(i); });
    return l;
  }
  // Tooltip som följer markören i diagrammet
  function tlTip(box) {
    var tip = el("div", "tl-tip"); tip.hidden = true; box.appendChild(tip);
    return {
      show: function (x, y, title, lines) {
        tip.innerHTML = ""; tip.appendChild(el("b", null, title));
        lines.forEach(function (ln) { var r = el("div"); var sw = el("i"); sw.style.background = ln[2] || "transparent"; r.appendChild(sw); r.appendChild(document.createTextNode(ln[0] + ": " + ln[1])); tip.appendChild(r); });
        tip.hidden = false;
        var bw = box.clientWidth, tw = tip.offsetWidth;
        tip.style.left = Math.max(0, Math.min(bw - tw, x + 14)) + "px"; tip.style.top = Math.max(0, y - 10) + "px";
      },
      hide: function () { tip.hidden = true; }
    };
  }
  /* Staplade staplar (lodräta) eller ytdiagram. labels: [..], series: [{name,color,values}] */
  function tlChart(labels, series, o) {
    o = o || {};
    var box = el("div", "tl-chart");
    var H = o.height || 220, padL = 44, padB = 26, padT = 10, padR = 8;
    function draw() {
      var old = box.querySelector("svg"); if (old) old.remove();
      var W = Math.max(260, box.clientWidth || 600);
      var n = labels.length, tot = labels.map(function (_, i) { return series.reduce(function (a, s) { return a + (s.values[i] || 0); }, 0); });
      var top = tlNice(Math.max.apply(null, tot.concat([0])));
      var iw = W - padL - padR, ih = H - padT - padB;
      var svg = tlSvg("svg", { width: W, height: H, viewBox: "0 0 " + W + " " + H, role: "img" });
      for (var g = 0; g <= 4; g++) {
        var yv = top * g / 4, y = padT + ih - ih * g / 4;
        svg.appendChild(tlSvg("line", { x1: padL, x2: W - padR, y1: y, y2: y, class: "tl-grid" }));
        var t = tlSvg("text", { x: padL - 6, y: y + 3, "text-anchor": "end", class: "tl-ax" }); t.textContent = tlFmt(yv, o.metric); svg.appendChild(t);
      }
      var step = iw / Math.max(1, n), every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / (o.labelW || 56)))));
      for (var i = 0; i < n; i += every) {
        var tx = tlSvg("text", { x: padL + step * i + (o.area ? 0 : step / 2), y: H - 8, "text-anchor": o.area && i === 0 ? "start" : "middle", class: "tl-ax" });
        tx.textContent = o.fmtLabel ? o.fmtLabel(labels[i]) : labels[i]; svg.appendChild(tx);
      }
      function yOf(v) { return padT + ih - ih * v / top; }
      if (o.area) {
        var base = labels.map(function () { return 0; });
        var xs = labels.map(function (_, i) { return n === 1 ? padL + iw / 2 : padL + iw * i / (n - 1); });
        series.forEach(function (s) {
          var upper = base.map(function (b, i) { return b + (s.values[i] || 0); });
          var d = "M" + xs[0] + " " + yOf(base[0]);
          upper.forEach(function (v, i) { d += " L" + xs[i] + " " + yOf(v); });
          for (var j = n - 1; j >= 0; j--) d += " L" + xs[j] + " " + yOf(base[j]);
          svg.appendChild(tlSvg("path", { d: d + " Z", style: "fill:" + s.color + ";fill-opacity:.7" }));
          var ln = "M" + xs[0] + " " + yOf(upper[0]); upper.forEach(function (v, i) { ln += " L" + xs[i] + " " + yOf(v); });
          svg.appendChild(tlSvg("path", { d: ln, style: "fill:none;stroke:" + s.color + ";stroke-width:1.5" }));
          base = upper;
        });
        var hover = tlSvg("line", { y1: padT, y2: padT + ih, class: "tl-hover", visibility: "hidden" }); svg.appendChild(hover);
        svg.addEventListener("mousemove", function (ev) {
          var r = svg.getBoundingClientRect(), x = ev.clientX - r.left;
          var i = n === 1 ? 0 : Math.round((x - padL) / (iw / (n - 1))); i = Math.max(0, Math.min(n - 1, i));
          hover.setAttribute("x1", xs[i]); hover.setAttribute("x2", xs[i]); hover.setAttribute("visibility", "visible");
          tip.show(xs[i], ev.clientY - r.top, o.fmtLabel ? o.fmtLabel(labels[i], true) : labels[i],
            series.map(function (s) { return [s.name, tlFmt(s.values[i] || 0, o.metric), s.color]; }).concat([["Totalt", tlFmt(tot[i], o.metric)]]));
        });
        svg.addEventListener("mouseleave", function () { hover.setAttribute("visibility", "hidden"); tip.hide(); });
      } else {
        var bw = Math.max(2, Math.min(56, step * 0.7));
        labels.forEach(function (lab, i) {
          var x = padL + step * i + (step - bw) / 2, acc = 0;
          var grp = tlSvg("g", { class: "tl-bar" });
          series.forEach(function (s) {
            var v = s.values[i] || 0; if (!v) return;
            var y1 = yOf(acc + v), y0 = yOf(acc); acc += v;
            grp.appendChild(tlSvg("rect", { x: x, y: y1, width: bw, height: Math.max(0.5, y0 - y1), style: "fill:" + s.color }));
          });
          grp.appendChild(tlSvg("rect", { x: padL + step * i, y: padT, width: step, height: ih, style: "fill:transparent" }));
          grp.addEventListener("mousemove", function (ev) {
            var r = svg.getBoundingClientRect();
            tip.show(ev.clientX - r.left, ev.clientY - r.top, o.fmtLabel ? o.fmtLabel(lab, true) : lab,
              series.map(function (s) { return [s.name, tlFmt(s.values[i] || 0, o.metric), s.color]; }).concat(series.length > 1 ? [["Totalt", tlFmt(tot[i], o.metric)]] : []));
          });
          grp.addEventListener("mouseleave", function () { tip.hide(); });
          svg.appendChild(grp);
        });
      }
      box.insertBefore(svg, box.firstChild);
    }
    var tip = tlTip(box);
    box.appendChild(tlLegend(series));
    requestAnimationFrame(draw);
    var lastW = 0;
    if (window.ResizeObserver) new ResizeObserver(function () { if (Math.abs(box.clientWidth - lastW) > 20) { lastW = box.clientWidth; draw(); } }).observe(box);
    return box;
  }
  /* Liggande staplade staplar (topp 10). rows: [{name, values:[..]}] */
  function tlHBars(rows, series, o) {
    o = o || {};
    var box = el("div", "tl-hbars");
    var max = Math.max.apply(null, rows.map(function (r) { return r.values.reduce(function (a, b) { return a + b; }, 0); }).concat([1]));
    var tip = tlTip(box);
    rows.forEach(function (r) {
      var row = el("div", "tl-hrow");
      row.appendChild(el("span", "tl-hname", r.name));
      var track = el("span", "tl-htrack");
      var sum = 0;
      r.values.forEach(function (v, i) { if (!v) return; sum += v; var seg = el("i"); seg.style.width = (100 * v / max) + "%"; seg.style.background = series[i].color; track.appendChild(seg); });
      row.appendChild(track);
      row.appendChild(el("span", "tl-hval", tlFmt(sum, o.metric)));
      row.addEventListener("mousemove", function (ev) {
        var b = box.getBoundingClientRect();
        tip.show(ev.clientX - b.left, ev.clientY - b.top, r.name, series.map(function (s, i) { return [s.name, tlFmt(r.values[i] || 0, o.metric), s.color]; }));
      });
      row.addEventListener("mouseleave", function () { tip.hide(); });
      box.appendChild(row);
    });
    if (!rows.length) box.appendChild(el("p", "small", o.empty || "Inget under perioden."));
    box.appendChild(tlLegend(series));
    return box;
  }
  function tlBox(title, sub) {
    var c = el("section", "st-card tl-card");
    var h = el("div", "tl-head"); h.appendChild(el("h3", null, title)); if (sub) h.appendChild(el("p", "small", sub));
    c.appendChild(h);
    return c;
  }
  function tlDay(iso, long) {
    var p = String(iso).split("-"); var d = new Date(+p[0], +p[1] - 1, +p[2]);
    return d.toLocaleDateString("sv-SE", long ? { weekday: "short", day: "numeric", month: "short", year: "numeric" } : { day: "numeric", month: "short" });
  }

  /* Fliken Graph */
  function statsGraphPane(box, ctx) {
    var metric = "plays", group = "period", user = "", data = null;
    var tools = el("div", "tl-tools");
    function seg(opts, get, set) {
      var s = el("div", "tl-seg"), btns = {};
      opts.forEach(function (o) {
        var b = el("button", null, o[1]); b.type = "button";
        b.addEventListener("click", function () { set(o[0]); paintSeg(); render(); });
        btns[o[0]] = b; s.appendChild(b);
      });
      function paintSeg() { Object.keys(btns).forEach(function (k) { btns[k].classList.toggle("on", k === get()); }); }
      paintSeg();
      return s;
    }
    tools.appendChild(seg([["plays", "Visningar"], ["minutes", "Speltid"]], function () { return metric; }, function (v) { metric = v; }));
    tools.appendChild(seg([["period", "Per period"], ["stream", "Strömtyp"], ["month", "Per månad"]], function () { return group; }, function (v) { group = v; }));
    var sel = el("select", "tl-user"); sel.setAttribute("aria-label", "Användare");
    sel.appendChild(new Option("Alla användare", ""));
    sel.addEventListener("change", function () { user = sel.value; ctx.reload(); });
    tools.appendChild(el("span", "st-grow")); tools.appendChild(sel);
    var out = el("div", "tl-out");
    box.appendChild(tools); box.appendChild(out);
    function vals(obj, key) { return obj[key][metric]; }
    function kindSeries(obj) { return TL_KIND.map(function (k) { return { name: k[1], color: k[2], values: vals(obj, k[0]) }; }); }
    function decSeries(obj) { return TL_DEC.map(function (k) { return { name: k[1], color: k[2], values: vals(obj, k[0]) }; }); }
    function topRows(list, keys) { return list.map(function (r) { return { name: r.name, values: keys.map(function (k) { return r[k[0]][metric]; }) }; }); }
    function note(txt) { return el("p", "small tl-note", txt); }
    function render() {
      out.innerHTML = "";
      var d = data; if (!d) return;
      var who = user ? " · " + (sel.options[sel.selectedIndex] || {}).text : "";
      var unit = metric === "plays" ? "Visningar" : "Speltid";
      if (group === "period") {
        var c1 = tlBox(unit + " per dag", tlDay(d.from) + " – " + tlDay(d.to) + who);
        c1.appendChild(tlChart(d.days, kindSeries(d.daily), { area: d.days.length > 1, metric: metric, fmtLabel: tlDay, labelW: 64 }));
        out.appendChild(c1);
        var two = el("div", "tl-two");
        var c2 = tlBox(unit + " per veckodag"); c2.appendChild(tlChart(["mån", "tis", "ons", "tor", "fre", "lör", "sön"], kindSeries(d.weekday), { metric: metric, height: 200 }));
        var hrs = []; for (var h = 0; h < 24; h++) hrs.push(("0" + h).slice(-2));
        var c3 = tlBox(unit + " per timme", "När uppspelningen startade"); c3.appendChild(tlChart(hrs, kindSeries(d.hour), { metric: metric, height: 200, labelW: 30, fmtLabel: function (l, long) { return long ? l + ":00–" + l + ":59" : l; } }));
        two.appendChild(c2); two.appendChild(c3); out.appendChild(two);
        var two2 = el("div", "tl-two");
        var c4 = tlBox("Topp 10 plattformar");
        c4.appendChild(tlHBars(topRows(d.top_platforms, TL_KIND), kindSeries({ movie: { plays: [], minutes: [] }, episode: { plays: [], minutes: [] } }), { metric: metric, empty: "Ingen plattform sparad under perioden." }));
        if (d.with_platform < d.plays) c4.appendChild(note("Plattform finns för " + stNum(d.with_platform) + " av " + stNum(d.plays) + " visningar. Den samlas in från och med nu, och äldre historik får den från Tautulli-importen."));
        var c5 = tlBox("Topp 10 användare");
        c5.appendChild(tlHBars(topRows(d.top_users, TL_KIND), kindSeries({ movie: { plays: [], minutes: [] }, episode: { plays: [], minutes: [] } }), { metric: metric }));
        two2.appendChild(c4); two2.appendChild(c5); out.appendChild(two2);
      } else if (group === "stream") {
        var s1 = tlBox(unit + " per strömtyp och dag", "Direktuppspelning, direktström och omkodning" + who);
        s1.appendChild(tlChart(d.days, decSeries(d.stream_daily), { area: d.days.length > 1, metric: metric, fmtLabel: tlDay, labelW: 64 }));
        if (d.with_decision < d.plays) s1.appendChild(note("Strömtyp finns för " + stNum(d.with_decision) + " av " + stNum(d.plays) + " visningar. Den samlas in från och med nu, och äldre historik får den från Tautulli-importen."));
        out.appendChild(s1);
        var tw = el("div", "tl-two");
        var e = { direct: { plays: [], minutes: [] }, copy: { plays: [], minutes: [] }, transcode: { plays: [], minutes: [] } };
        var s2 = tlBox("Strömtyp per plattform"); s2.appendChild(tlHBars(topRows(d.stream_platforms, TL_DEC), decSeries(e), { metric: metric, empty: "Ingen strömtyp sparad under perioden." }));
        var s3 = tlBox("Strömtyp per användare"); s3.appendChild(tlHBars(topRows(d.stream_users, TL_DEC), decSeries(e), { metric: metric, empty: "Ingen strömtyp sparad under perioden." }));
        tw.appendChild(s2); tw.appendChild(s3); out.appendChild(tw);
      } else {
        var m1 = tlBox(unit + " per månad", "Tolv månader fram till " + tlDay(d.to) + who);
        m1.appendChild(tlChart(d.months, kindSeries(d.monthly), { metric: metric, height: 240 }));
        out.appendChild(m1);
      }
    }
    return {
      load: async function () {
        out.innerHTML = ""; out.appendChild(el("p", "small", "Laddar …"));
        try { data = await api("/api/local/admin/stats/graphs?period=" + ctx.q() + (user ? "&user=" + user : "")); }
        catch (e) { out.innerHTML = ""; out.appendChild(el("p", "msg error", e.message)); return; }
        ctx.afterRange(data);
        if (sel.options.length === 1) data.users.forEach(function (u) { sel.appendChild(new Option(u.name, String(u.id))); });
        render();
      }
    };
  }

  /* Fliken Översikt: Tittar just nu, topplistor, nyligen tillagt, bibliotek */
  function statsOverviewPane(box, ctx) {
    var live = el("section", "ov-live");
    var cards = el("div");
    box.appendChild(live); box.appendChild(cards);
    var timer = null;
    function hm(ms) { var s = Math.round(ms / 1000), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return (h ? h + ":" + ("0" + m).slice(-2) : m) + ":" + ("0" + x).slice(-2); }
    function mbit(k) { return k ? (k >= 1000 ? (Math.round(k / 100) / 10).toString().replace(".", ",") + " Mbit/s" : k + " kbit/s") : ""; }
    var DEC = { direct: "Direktuppspelning", copy: "Direktström", transcode: "Omkodning" };
    async function loadLive() {
      clearTimeout(timer);
      if (!box.isConnected || box.closest("[hidden]")) { timer = null; return; }
      var d; try { d = await api("/api/local/admin/stats/activity"); } catch (e) { d = null; }
      live.innerHTML = "";
      var h = el("h3", "ov-h");
      if (!d) { h.textContent = "Tittar just nu"; live.appendChild(h); live.appendChild(el("p", "small", "Kunde inte läsa Plex just nu.")); }
      else {
        h.textContent = "Tittar just nu" + (d.sessions.length ? " · " + d.sessions.length + (d.sessions.length === 1 ? " ström" : " strömmar") +
          (d.transcodes ? " (" + d.transcodes + " omkodas)" : "") + (d.bandwidth ? " · " + mbit(d.bandwidth) : "") : "");
        live.appendChild(h);
        if (!d.sessions.length) live.appendChild(el("p", "small", "Ingen tittar just nu."));
        var grid = el("div", "ov-streams");
        d.sessions.forEach(function (s) {
          var c = el("div", "ov-stream");
          var p = el("div", "ov-sposter"); if (s.thumb) { var img = el("img"); img.src = s.thumb; img.alt = ""; p.appendChild(img); } c.appendChild(p);
          var inf = el("div", "ov-sinfo");
          inf.appendChild(el("b", null, s.kind === "episode" ? (s.show_title || "") + (s.code ? " – " + s.code : "") : s.title + (s.year ? " (" + s.year + ")" : "")));
          inf.appendChild(el("span", "small", (s.kind === "episode" ? s.title + " · " : "") + s.user_name + (s.state === "paused" ? " · ⏸ pausad" : s.state === "buffering" ? " · buffrar" : "")));
          var kv = el("div", "ov-kv");
          [["Spelare", [s.player, s.platform !== s.player ? s.platform : null].filter(Boolean).join(" · ")],
           ["Kvalitet", s.src_res ? s.src_res + (s.stream_res && s.stream_res !== s.src_res ? " → " + s.stream_res : "") + (s.video_codec ? " · " + s.video_codec : "") : ""],
           ["Ljud", s.audio || ""], ["Plats", s.location === "lan" ? "Hemma (LAN)" : s.location === "wan" ? "Utanför (WAN)" : ""]].forEach(function (x) {
            if (!x[1]) return; kv.appendChild(el("span", null, x[0])); kv.appendChild(el("span", null, x[1]));
          });
          kv.appendChild(el("span", null, "Ström"));
          var st = el("span"); st.appendChild(el("i", "ov-pill " + s.decision, DEC[s.decision] || s.decision)); if (s.bandwidth) st.appendChild(document.createTextNode(" " + mbit(s.bandwidth))); kv.appendChild(st);
          inf.appendChild(kv);
          if (s.duration) {
            var bar = el("div", "ov-bar"); var fill = el("i"); fill.style.width = Math.min(100, 100 * s.view_offset / s.duration) + "%"; bar.appendChild(fill); inf.appendChild(bar);
            var left = s.duration - s.view_offset, endAt = new Date(Date.now() + left);
            inf.appendChild(el("span", "small", hm(s.view_offset) + " / " + hm(s.duration) + " · slutar " + endAt.toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" })));
          }
          c.appendChild(inf); grid.appendChild(c);
        });
        live.appendChild(grid);
        if (!d.polling) live.appendChild(el("p", "small", "Insamlingen är avstängd (ACTIVITY_POLL_SECONDS=0), så plattform och strömtyp sparas inte."));
      }
      timer = setTimeout(loadLive, 10000);
    }
    function statCard(label, list, val, opts) {
      opts = opts || {};
      var c = el("section", "ov-stat");
      var top = el("div", "ov-top");
      var first = list[0];
      if (opts.avatar) { var av = el("span", "ov-av"); if (first && first.thumb) { var ai = el("img"); ai.src = first.thumb; ai.alt = ""; av.appendChild(ai); } else av.textContent = first ? (first.name || "?").slice(0, 2).toUpperCase() : ""; top.appendChild(av); }
      else if (!opts.noPoster) top.appendChild(first ? stPoster(first, "st-poster ov-tp") : el("div", "st-poster ov-tp"));
      var t = el("div", "ov-tt"); t.appendChild(el("small", null, label));
      if (first) {
        var nm = el(first.url ? "a" : "b", "ov-name", opts.name ? opts.name(first) : first.title); if (first.url) nm.href = first.url; t.appendChild(nm);
        t.appendChild(el("span", "small", val(first)));
      } else t.appendChild(el("span", "small", opts.empty || "Inget under perioden."));
      top.appendChild(t); c.appendChild(top);
      if (list.length > 1) {
        var ol = el("ol", "ov-list"); ol.start = 2;
        list.slice(1, opts.max || 5).forEach(function (x) {
          var li = el("li");
          var a = el(x.url ? "a" : "span", null, opts.name ? opts.name(x) : x.title); if (x.url) a.href = x.url; li.appendChild(a);
          li.appendChild(el("span", "ov-v", val(x))); ol.appendChild(li);
        });
        c.appendChild(ol);
      }
      return c;
    }
    function plays(n) { return stNum(n) + (n === 1 ? " visning" : " visningar"); }
    return {
      load: async function () {
        loadLive();
        cards.innerHTML = ""; cards.appendChild(el("p", "small", "Laddar …"));
        var d;
        try { d = await api("/api/local/admin/stats/home?period=" + ctx.q()); }
        catch (e) { cards.innerHTML = ""; cards.appendChild(el("p", "msg error", e.message)); return; }
        ctx.afterRange(d);
        cards.innerHTML = "";
        cards.appendChild(el("h3", "ov-h", "Tittarstatistik · " + tlDay(d.from) + " – " + tlDay(d.to) + " · " + plays(d.plays) + " · " + stHours(d.hours)));
        var g = el("div", "ov-grid");
        g.appendChild(statCard("Mest sedda filmer", d.top_movies, function (x) { return plays(x.plays); }));
        g.appendChild(statCard("Populäraste filmer", d.popular_movies, function (x) { return x.people + " tittare"; }));
        g.appendChild(statCard("Mest sedda serier", d.top_shows, function (x) { return stNum(x.plays) + " avsnitt"; }));
        g.appendChild(statCard("Populäraste serier", d.popular_shows, function (x) { return x.people + " tittare"; }));
        g.appendChild(statCard("Mest aktiva användare", d.top_users, function (x) { return stHours(x.hours) + " · " + plays(x.plays); }, { avatar: true, name: function (x) { return x.name; } }));
        g.appendChild(statCard("Mest använda plattformar", d.top_platforms, function (x) { return plays(x.plays); },
          { noPoster: true, name: function (x) { return x.name; }, empty: "Samlas in från och med nu – eller importera från Tautulli." }));
        g.appendChild(statCard("Senast sett", d.recent, function (x) { return x.user + " · " + ago(x.at); },
          { name: function (x) { return x.kind === "episode" && x.episode ? x.title + " – " + x.episode : x.title; } }));
        var pk = d.peak;
        g.appendChild(statCard("Flest samtidiga strömmar", pk ? [{ title: pk.streams + (pk.streams === 1 ? " ström" : " strömmar") }] : [],
          function () { return fmtTime(pk.at) + (pk.transcodes ? " · " + pk.transcodes + " omkodades" : ""); },
          { noPoster: true, empty: "Samlas in från och med nu – eller importera från Tautulli." }));
        cards.appendChild(g);
        var two = el("div", "ov-two");
        var ra = el("section"); ra.appendChild(el("h3", "ov-h", "Nyligen tillagt i Plex"));
        var row = el("div", "st-posters");
        d.recently_added.forEach(function (it) { var p = stPoster(it, "st-poster"); p.appendChild(el("em", null, fmtDay(it.added))); row.appendChild(p); });
        if (!d.recently_added.length) row.appendChild(el("p", "small", "Inget än."));
        ra.appendChild(row); two.appendChild(ra);
        var lb = el("section"); lb.appendChild(el("h3", "ov-h", "Bibliotek"));
        var lc = el("div", "st-card ov-libs");
        d.libraries.forEach(function (l) {
          var r = el("div", "ov-lib");
          r.appendChild(el("b", null, (l.type === "show" ? "📺 " : "🎬 ") + l.title));
          r.appendChild(el("span", "small", stNum(l.items) + (l.type === "show" ? " serier" : " filmer") + " · " + plays(l.plays) + (l.last ? " · senast " + ago(l.last) : "")));
          lc.appendChild(r);
        });
        if (!d.libraries.length) lc.appendChild(el("p", "small", "Inga bibliotek synkade än."));
        lb.appendChild(lc); two.appendChild(lb);
        cards.appendChild(two);
      },
      stop: function () { clearTimeout(timer); timer = null; }
    };
  }

  /* Importera tittarhistorik från Tautulli (adminfliken Statistik) */
  function tautulliCard(onDone) {
    var c = stCard("Importera historik från Tautulli");
    c.classList.add("tt-card");
    c.appendChild(el("p", "small", "Läser in Tautullis tittarhistorik i statistiken, så att Ditt filmår och statistiken går längre bakåt. " +
      "Det som Plex-historiken redan har räknas inte två gånger, och en ny import lägger bara till det som är nytt. API-nyckeln sparas inte."));
    var f = el("form", "tt-form");
    var url = el("input"); url.type = "url"; url.placeholder = "http://192.168.1.10:8181"; url.setAttribute("aria-label", "Tautullis adress");
    var key = el("input"); key.type = "password"; key.autocomplete = "off"; key.placeholder = "API-nyckel"; key.setAttribute("aria-label", "Tautullis API-nyckel");
    var go = el("button", "btn primary", "Importera"); go.type = "submit";
    f.appendChild(url); f.appendChild(key); f.appendChild(go);
    c.appendChild(f);
    c.appendChild(el("p", "small tt-hint", "API-nyckeln finns i Tautulli under Settings → Web Interface → API key."));
    var st = el("p", "small tt-status"); c.appendChild(st);
    var timer = null;
    function when(ts) { return ts ? new Date(ts * 1000).toLocaleString("sv-SE", { dateStyle: "short", timeStyle: "short" }) : ""; }
    function paint(d) {
      if (d.url && !url.value) url.value = d.url;
      go.disabled = !!d.running;
      st.classList.toggle("error", !!d.error && !d.running);
      if (d.running) st.textContent = "Importerar … " + stNum(d.read) + (d.total ? " av " + stNum(d.total) : "") + " lästa, " + stNum(d.imported) + " tillagda.";
      else if (d.error) st.textContent = d.error;
      else if (d.finished) st.textContent = "Senaste import " + when(d.finished) + ": " + stNum(d.imported) + " tittningar tillagda, " +
        stNum(d.skipped) + " fanns redan eller räknas inte som sedda." +
        (d.unknown_users ? " " + d.unknown_users + " Plex-konton har inte loggat in på Filmkväll än – deras historik syns när de gör det." : "");
      else st.textContent = "";
    }
    async function poll() {
      clearTimeout(timer);
      if (!c.isConnected && timer !== null) return;
      var d; try { d = await api("/api/local/admin/tautulli"); } catch (e) { return; }
      paint(d);
      if (d.running) timer = setTimeout(poll, 1500);
      else if (timer !== null) { timer = null; onDone && onDone(); }
    }
    f.addEventListener("submit", async function (e) {
      e.preventDefault();
      go.disabled = true; st.classList.remove("error"); st.textContent = "Startar …";
      try {
        var d = await api("/api/local/admin/tautulli", { method: "POST", body: JSON.stringify({ url: url.value.trim(), key: key.value.trim() }) });
        key.value = ""; paint(d); timer = setTimeout(poll, 1000);
      } catch (ex) { go.disabled = false; st.classList.add("error"); st.textContent = ex.message; }
    });
    poll();
    return c;
  }

  /* Adminfliken Statistik */
  function adminStatsPane(pane) {
    var loaded = false, period = "30";
    var head = el("div", "st-chips");
    var body = el("div");
    var syncBtn = el("button", "btn small-btn", "Hämta historik nu"); syncBtn.type = "button";
    var PER = [["7", "7 dagar"], ["30", "30 dagar"], ["90", "90 dagar"], ["year", "I år"], ["all", "Allt"]];
    var chipEls = {};
    PER.forEach(function (p) {
      var b = el("button", "tab", p[1]); b.type = "button";
      b.addEventListener("click", function () { period = p[0]; refresh(); });
      chipEls[p[0]] = b; head.appendChild(b);
    });
    // Egen period: start- och slutdatum, aldrig före första dagen med historik
    var rangeBtn = el("button", "tab", "📅 Välj datum"); rangeBtn.type = "button";
    rangeBtn.setAttribute("aria-expanded", "false");
    chipEls.custom = rangeBtn; head.appendChild(rangeBtn);
    head.appendChild(el("span", "st-grow"));
    head.appendChild(syncBtn);
    var range = el("form", "st-range"); range.hidden = true; range.noValidate = true;
    var firstNote = el("p", "st-range-first");
    var fromIn = el("input"); fromIn.type = "date"; fromIn.required = true;
    var toIn = el("input"); toIn.type = "date"; toIn.required = true;
    function lab(text, input) { var l = el("label", "st-range-f"); l.appendChild(el("span", null, text)); l.appendChild(input); return l; }
    var fromStart = el("button", "btn small-btn", "Från första dagen"); fromStart.type = "button";
    var applyBtn = el("button", "btn primary small-btn", "Visa"); applyBtn.type = "submit";
    var rangeErr = el("p", "small st-range-err");
    var row = el("div", "st-range-row");
    row.appendChild(lab("Startdatum", fromIn)); row.appendChild(lab("Slutdatum", toIn)); row.appendChild(fromStart); row.appendChild(applyBtn);
    range.appendChild(firstNote); range.appendChild(row); range.appendChild(rangeErr);
    var limits = { first: null, today: null }, custom = { from: null, to: null };
    function svDate(iso) {
      var p = String(iso || "").split("-");
      return p.length === 3 ? new Date(+p[0], +p[1] - 1, +p[2]).toLocaleDateString("sv-SE", { day: "numeric", month: "long", year: "numeric" }) : "";
    }
    function setLimits(d) {
      limits.first = d.first_day || d.today; limits.today = d.today;
      fromIn.min = toIn.min = limits.first; fromIn.max = toIn.max = limits.today;
      firstNote.textContent = d.first_day ? "Första möjliga datum: " + svDate(d.first_day) + " (den första tittningen i historiken)"
                                         : "Ingen historik än – hämta eller importera historik först.";
      if (!fromIn.value) fromIn.value = d.from && d.from >= limits.first ? d.from : limits.first;
      if (!toIn.value) toIn.value = d.to || limits.today;
    }
    rangeBtn.addEventListener("click", function () {
      range.hidden = !range.hidden; rangeBtn.setAttribute("aria-expanded", range.hidden ? "false" : "true");
      if (!range.hidden) fromIn.focus();
    });
    fromStart.addEventListener("click", function () { if (limits.first) fromIn.value = limits.first; });
    fromIn.addEventListener("change", function () { if (fromIn.value) toIn.min = fromIn.value; });
    range.addEventListener("submit", function (e) {
      e.preventDefault(); rangeErr.textContent = "";
      var a = fromIn.value, b = toIn.value;
      if (!a || !b) { rangeErr.textContent = "Välj både start- och slutdatum."; return; }
      var moved = false;
      if (limits.first && a < limits.first) { a = limits.first; fromIn.value = a; moved = true; }
      if (limits.today && b > limits.today) { b = limits.today; toIn.value = b; }
      if (b < a) { rangeErr.textContent = "Slutdatumet kan inte vara före startdatumet."; return; }
      if (moved) rangeErr.textContent = "Det finns ingen statistik före " + svDate(limits.first) + ", så startdatumet ändrades till det.";
      custom.from = a; custom.to = b; period = "custom"; refresh();
    });
    // Underflikar: Översikt (likt Tautullis startsida) · Graph · Användare
    var SUBS = [["oversikt", "Översikt"], ["graph", "Graph"], ["anvandare", "Användare"]];
    var subBar = el("div", "st-subtabs"), subBtns = {}, subBox = {}, sub = "oversikt";
    try { sub = localStorage.getItem("fd-stats-sub") || sub; } catch (e) { /* inget sparat */ }
    if (!SUBS.some(function (x) { return x[0] === sub; })) sub = "oversikt";
    SUBS.forEach(function (x) {
      var b2 = el("button", "tab", x[1]); b2.type = "button";
      b2.addEventListener("click", function () { sub = x[0]; try { localStorage.setItem("fd-stats-sub", sub); } catch (e) { /* ok */ } refresh(); });
      subBtns[x[0]] = b2; subBar.appendChild(b2);
      subBox[x[0]] = el("div", "st-sub");
    });
    var usersBox = subBox.anvandare;
    usersBox.appendChild(body);
    usersBox.appendChild(tautulliCard(function () { refresh(); }));
    function q() { return period === "custom" ? "custom&from=" + custom.from + "&to=" + custom.to : period; }
    function afterRange(d) {
      setLimits(d);
      rangeBtn.textContent = period === "custom" ? "📅 " + svDate(d.from) + " – " + svDate(d.to) : "📅 Välj datum";
    }
    var ctx = { q: q, afterRange: afterRange, reload: function () { refresh(); } };
    var ovPane = statsOverviewPane(subBox.oversikt, ctx);
    var grPane = statsGraphPane(subBox.graph, ctx);
    function refresh() {
      Object.keys(chipEls).forEach(function (k) { chipEls[k].classList.toggle("active", k === period); });
      SUBS.forEach(function (x) { subBtns[x[0]].classList.toggle("active", x[0] === sub); subBox[x[0]].hidden = x[0] !== sub; });
      if (sub !== "oversikt") ovPane.stop();
      if (sub === "oversikt") ovPane.load();
      else if (sub === "graph") grPane.load();
      else load();
    }
    pane.appendChild(subBar); pane.appendChild(head); pane.appendChild(range);
    SUBS.forEach(function (x) { pane.appendChild(subBox[x[0]]); });
    syncBtn.addEventListener("click", async function () {
      syncBtn.disabled = true; syncBtn.textContent = "Hämtar …";
      try { var r = await api("/api/local/admin/stats/sync", { method: "POST" }); syncBtn.textContent = r.added ? r.added + " nya" : "Inget nytt"; refresh(); }
      catch (e) { syncBtn.textContent = "Gick inte"; }
      setTimeout(function () { syncBtn.disabled = false; syncBtn.textContent = "Hämta historik nu"; }, 4000);
    });
    function spark(vals) {
      var max = Math.max.apply(null, vals.concat([1]));
      var s = el("span", "st-spark");
      vals.forEach(function (v) { var i = el("i"); i.style.height = (v ? Math.max(12, Math.round(100 * v / max)) : 4) + "%"; if (!v) i.className = "z"; s.appendChild(i); });
      return s;
    }
    async function load() {
      Object.keys(chipEls).forEach(function (k) { chipEls[k].classList.toggle("active", k === period); });
      body.innerHTML = ""; body.appendChild(el("p", "small", "Laddar …"));
      var d;
      try { d = await api("/api/local/admin/stats?period=" + q()); }
      catch (e) { body.innerHTML = ""; body.appendChild(el("p", "msg error", e.message)); return; }
      body.innerHTML = "";
      afterRange(d);
      var k = el("div", "st-kpis");
      [[d.kpi.active + " av " + d.kpi.users, "aktiva användare"], [stHours(d.kpi.hours), "tittat totalt"],
       [d.kpi.site_pct == null ? "–" : d.kpi.site_pct + " %", "spelat på sidan"], [stNum(d.kpi.new_titles), "nya titlar"]].forEach(function (x) {
        var c = el("div", "st-kpi"); c.appendChild(el("b", null, x[0])); c.appendChild(el("span", null, x[1])); k.appendChild(c);
      });
      body.appendChild(k);
      var cu = stCard("Per användare");
      if (!d.users.length) cu.appendChild(el("p", "small", d.history_since ? "Ingen har tittat under perioden." : "Ingen historik hämtad än. Tryck på Hämta historik nu."));
      else {
        var wrap = el("div", "st-tablewrap");
        var tb = el("table", "st-table");
        var hr = el("tr");
        ["Användare", "Tid", "Filmer", "Avsnitt", "På sidan", "Senast", "Aktivitet"].forEach(function (h) { hr.appendChild(el("th", null, h)); });
        tb.appendChild(hr);
        d.users.forEach(function (u) {
          var tr = el("tr");
          [u.name, stHours(u.hours), stNum(u.movies), stNum(u.episodes), u.site_pct + " %", ago(u.last)].forEach(function (v) { tr.appendChild(el("td", null, v)); });
          var td = el("td"); td.appendChild(spark(u.activity)); tr.appendChild(td);
          tb.appendChild(tr);
        });
        wrap.appendChild(tb); cu.appendChild(wrap);
      }
      body.appendChild(cu);
      var two = el("div", "st-two");
      var cp = stCard("Populärast");
      if (!d.popular.length) cp.appendChild(el("p", "small", "Inget sett under perioden."));
      var ol = el("ol", "st-pop");
      d.popular.forEach(function (p) {
        var li = el("li");
        var a = el(p.url ? "a" : "span", null, p.title); if (p.url) a.href = p.url;
        li.appendChild(a);
        li.appendChild(el("span", "small", " · " + p.people + (p.people === 1 ? " tittare" : " tittare") + (p.kind === "episode" ? " · serie" : "")));
        ol.appendChild(li);
      });
      cp.appendChild(ol); two.appendChild(cp);
      var cn = stCard("Ingen har sett");
      if (!d.unwatched.ready) cn.appendChild(el("p", "small", "Visas när historiken har hämtats."));
      else {
        cn.appendChild(el("p", "st-fun", stNum(d.unwatched.count) + " av " + stNum(d.unwatched.of) + " titlar har legat i Plex mer än 90 dagar utan att någon spelat dem."));
        if (d.unwatched.items.length) {
          var more = el("button", "btn small-btn", "Visa listan"); more.type = "button";
          var list = el("div", "st-posters st-wrapgrid"); list.hidden = true;
          d.unwatched.items.forEach(function (it) { var p = stPoster(it, "st-poster sm"); p.appendChild(el("em", null, fmtDay(it.added))); list.appendChild(p); });
          more.addEventListener("click", function () { list.hidden = !list.hidden; more.textContent = list.hidden ? "Visa listan" : "Dölj listan"; });
          cn.appendChild(more); cn.appendChild(list);
          if (d.unwatched.count > d.unwatched.items.length) list.appendChild(el("p", "small", "Visar de " + d.unwatched.items.length + " som legat längst."));
        }
      }
      two.appendChild(cn);
      body.appendChild(two);
      if (d.history_since) body.appendChild(el("p", "small", "Historik finns från " + fmtDay(d.history_since) + " " + new Date(d.history_since * 1000).getFullYear() + ". Spelat på sidan räknas från och med den här versionen."));
    }
    return function () { if (!loaded) { loaded = true; } refresh(); };
  }

  /* ---------- För dig: rekommendationer utifrån personen ---------- */
  function recCard(it, onHide) {
    var li = el("li", "pcard rec-card");
    var a = el("a"); a.href = it.url;
    a.addEventListener("click", function (e) { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go(it.url); });
    var pw = el("div", "pposter");
    if (it.poster_url) { var img = el("img"); img.src = it.poster_url.replace("/w500/", "/w342/"); img.alt = ""; img.loading = "lazy"; img.decoding = "async"; pw.appendChild(img); }
    else pw.appendChild(el("span", "pfallback", it.title));
    if (it.rating) pw.appendChild(el("span", "prating", "★ " + it.rating));
    a.appendChild(pw);
    a.appendChild(el("span", "ptitle", it.title));
    if (it.year) a.appendChild(el("span", "small", String(it.year)));
    if (it.reason) a.appendChild(el("span", "rec-why", it.reason));
    li.appendChild(a);
    if (it.rating_key && window.fdPlay) {
      var pl = el("button", "rec-play", "▶"); pl.type = "button"; pl.title = "Spela " + it.title; pl.setAttribute("aria-label", "Spela " + it.title);
      pl.addEventListener("click", function () { window.fdPlay(it.rating_key, { title: it.title }); });
      li.appendChild(pl);
    }
    if (onHide) {
      var x = el("button", "rec-hide", "✕"); x.type = "button"; x.title = "Inte intresserad"; x.setAttribute("aria-label", "Inte intresserad av " + it.title);
      x.addEventListener("click", function () { onHide(it, li); });
      li.appendChild(x);
    }
    return li;
  }

  // Förslag: basis "seen" = bara det du sett, "taste" = bara smaktestet. Källa: Plex, TMDB/IMDb eller båda.
  var REC_SRC = [["both", "Alla"], ["plex", "Bara Plex"], ["tmdb", "Bara TMDB/IMDb"]];
  function recSrc() { try { var v = localStorage.getItem("fd-rec-src"); return REC_SRC.some(function (o) { return o[0] === v; }) ? v : "both"; } catch (e) { return "both"; } }
  async function forYouView(root, embedded, basis) {
    basis = basis === "taste" ? "taste" : "seen";
    if (!embedded) {
      root.classList.remove("fd-narrow");
      document.title = "För dig | Filmkväll";
      root.appendChild(el("h1", null, "För dig"));
    }
    var lead = el("p", "lead", basis === "taste"
      ? "Förslag utifrån dina svar i smaktestet – inget annat. Filmer du redan sett föreslås inte."
      : "Förslag utifrån det du har sett – betyg, det du markerat som sett och det du tittat på i Plex – och vad de som tittar som du har gillat.");
    root.appendChild(lead);
    var bar = el("div", "rec-src"); bar.setAttribute("role", "group"); bar.setAttribute("aria-label", "Filtrera förslagen");
    // Filter: bara en ikon – klick öppnar en liten meny (Alla / Bara Plex / Bara TMDB/IMDb)
    var fic = el("button", "rec-src-ic"); fic.type = "button"; fic.title = "Filtrera förslagen";
    fic.setAttribute("aria-haspopup", "true"); fic.setAttribute("aria-expanded", "false");
    fic.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 3H2l8 9.46V19l4 2v-8.54L22 3z"/></svg><i class="rec-src-dot" hidden></i>';
    var fmenu = el("div", "rec-src-menu"); fmenu.setAttribute("role", "menu"); fmenu.hidden = true;
    function fclose() { fmenu.hidden = true; fic.setAttribute("aria-expanded", "false"); }
    fic.addEventListener("click", function (e) { e.stopPropagation(); fmenu.hidden = !fmenu.hidden; fic.setAttribute("aria-expanded", String(!fmenu.hidden)); });
    document.addEventListener("click", function (e) { if (!bar.contains(e.target)) fclose(); });
    fmenu.addEventListener("keydown", function (e) { if (e.key === "Escape") { fclose(); fic.focus(); } });
    bar.appendChild(fic); bar.appendChild(fmenu);
    root.appendChild(bar);
    var body = el("div"); root.appendChild(body);
    var loading = el("p", "small", "Letar fram förslag …"); body.appendChild(loading);
    var d = await api("/api/local/for-dig" + (basis === "taste" ? "?basis=taste" : ""));
    loading.remove();
    var undo = el("div", "rec-undo"); undo.hidden = true; root.insertBefore(undo, body);
    async function hide(it, li) {
      li.hidden = true;
      try { await api("/api/local/for-dig/hide", { method: "POST", body: JSON.stringify({ movie_id: it.id, hidden: true }) }); }
      catch (e) { li.hidden = false; return; }
      undo.innerHTML = ""; undo.hidden = false;
      undo.appendChild(el("span", null, "Du får inte fler förslag på " + it.title + "."));
      var u = el("button", "btn small-btn", "Ångra"); u.type = "button";
      u.addEventListener("click", async function () {
        await api("/api/local/for-dig/hide", { method: "POST", body: JSON.stringify({ movie_id: it.id, hidden: false }) });
        li.hidden = false; undo.hidden = true;
      });
      undo.appendChild(u);
    }
    var S = d.sections, any;
    function section(title, sub, items, hideable, badge) {
      if (!items || !items.length) return;
      any = true;
      var sec = el("section", "rec-sec");
      sec.appendChild(el("h2", "rec-h", title));
      if (sub) sec.appendChild(el("p", "small", sub));
      var ul = el("ul", "pgrid rec-grid");
      items.forEach(function (it) {
        var li = recCard(it, hideable ? hide : null);
        if (badge && it.rating_key) li.querySelector(".pposter").appendChild(el("span", "rec-inplex", "I Plex"));
        ul.appendChild(li);
      });
      sec.appendChild(ul); body.appendChild(sec);
    }
    if (d.cold && basis === "taste") {
      bar.hidden = true;
      lead.textContent = "Du har inte gjort smaktestet än (eller bara svarat 🤷 Inte sett). Svara på några filmer så dyker förslagen upp här.";
      var go1 = el("a", "btn primary", "Gör smaktestet"); go1.href = "/smaktest";
      go1.addEventListener("click", function (e) { e.preventDefault(); go("/smaktest"); });
      body.appendChild(go1);
      return;
    }
    function paint() {
      var src = recSrc(); body.innerHTML = ""; any = false;
      fmenu.querySelectorAll("button").forEach(function (b) { b.setAttribute("aria-checked", b.dataset.k === src ? "true" : "false"); });
      fic.querySelector(".rec-src-dot").hidden = src === "both";
      fic.setAttribute("aria-label", "Filtrera förslagen – " + REC_SRC.filter(function (o) { return o[0] === src; })[0][1]);
      if (d.cold) {
        lead.textContent = "Vi vet inte så mycket om vad du sett än. Titta på något eller betygsätt filmer du sett – så blir förslagen här personliga.";
        section("Populärt på Filmkväll", "Det andra har tittat på mest den senaste tiden.", S.popular, false);
      }
      if (src === "plex") {
        section("Filmer i Plex för dig", "Finns att se direkt.", S.plex_movies, true);
        section("Serier i Plex för dig", "Finns att se direkt.", S.plex_tv, true);
      } else if (src === "tmdb") {
        section("Från TMDB/IMDb", "Finns inte i Plex än – öppna titeln och tryck på Önska.", S.outside, true);
      } else {
        section("Förslag för dig", "Oavsett om de finns i Plex eller inte – ”I Plex” går att se direkt, resten kan du önska.", S.all, true, true);
      }
      if (!any) body.appendChild(el("p", "st-empty", src === "plex" ? "Inga förslag i Plex just nu – prova filtret Alla."
        : "Inga förslag just nu."));
    }
    REC_SRC.forEach(function (o) {
      var b = el("button", "rec-src-b", o[1]); b.type = "button"; b.dataset.k = o[0]; b.setAttribute("role", "menuitemradio");
      b.addEventListener("click", function () { try { localStorage.setItem("fd-rec-src", o[0]); } catch (e) {} fclose(); paint(); });
      fmenu.appendChild(b);
    });
    paint();
  }

  /* ---------- Gemensamt filmval: swipa tillsammans ---------- */
  var SW_RSVP = { yes: "Kommer", maybe: "Kanske", no: "Kan inte" };
  function swHm(ts) { return new Date(ts * 1000).toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" }); }
  function swPlayBtn(rk, title, cls) {
    if (!rk || !window.fdPlay) return null;
    var b = el("button", cls || "btn primary", "▶ Watch"); b.type = "button";
    b.addEventListener("click", function () { window.fdPlay(rk, { title: title }); });
    return b;
  }
  async function swipeView(root, code) {
    root.classList.add("fd-narrow");
    document.title = "Filmval tillsammans | Filmkväll";
    if (!code) return swipeStart(root);
    var d;
    try { d = await api("/api/local/swipe/" + encodeURIComponent(code)); }
    catch (e) {
      root.appendChild(el("h1", null, "Filmval tillsammans"));
      root.appendChild(el("p", "msg error", e.message));
      var b = el("a", "btn primary", "Starta ett nytt"); b.href = "/swipe";
      b.addEventListener("click", function (ev) { ev.preventDefault(); go("/swipe"); });
      root.appendChild(b); return;
    }
    if (!d.joined) d = await api("/api/local/swipe/" + encodeURIComponent(code) + "/join", { method: "POST" });
    var link = location.origin + "/swipe/" + d.code;
    var head = el("div", "sw-head");
    var h = el("div");
    h.appendChild(el("h1", "sw-h1", d.night ? "🍿 " + (d.night.title || "Filmkväll") : "Filmval tillsammans"));
    if (d.night) document.title = (d.night.title || "Filmkväll") + " | Filmkväll";
    h.appendChild(el("p", "small", d.night ? d.night.when.charAt(0).toUpperCase() + d.night.when.slice(1) + " · " + d.media_label + (d.source === "plex" ? " i Plex" : "") + " · " + d.total + " kort" : d.media_label + (d.source === "plex" ? " i Plex" : " – alla") + " · " + d.total + " kort · gäller till " + fmtTs(d.expires_at)));
    head.appendChild(h);
    var share = el("div", "sw-share");
    share.appendChild(el("span", "sw-code", d.code));
    var cp = el("button", "btn small-btn", navigator.share ? "Bjud in" : "Kopiera länk"); cp.type = "button";
    cp.addEventListener("click", function () {
      if (navigator.share) { navigator.share({ title: "Filmval tillsammans", text: "Swipa med mig på Filmkväll – kod " + d.code, url: link }).catch(function () {}); return; }
      (navigator.clipboard ? navigator.clipboard.writeText(link) : Promise.reject()).then(function () { cp.textContent = "Kopierad ✓"; }).catch(function () { prompt("Kopiera länken:", link); });
    });
    share.appendChild(cp); head.appendChild(share);
    root.appendChild(head);
    var nightBox = el("section", "sw-night"); root.appendChild(nightBox);
    var who = el("div", "sw-members"); root.appendChild(who);
    var stage = el("div", "sw-stage"); root.appendChild(stage);
    var ctrls = el("div", "sw-ctrls");
    var no = el("button", "sw-btn sw-no", "✕"); no.type = "button"; no.setAttribute("aria-label", "Nej");
    var yes = el("button", "sw-btn sw-yes", "♥"); yes.type = "button"; yes.setAttribute("aria-label", "Ja");
    ctrls.appendChild(no); ctrls.appendChild(yes); root.appendChild(ctrls);
    var hint = el("p", "small sw-hint", "Swipa höger om du vill se den, vänster om inte. Eller tryck ♥ / ✕ (piltangenterna funkar också)."); root.appendChild(hint);
    var mWrap = el("section", "sw-matches"); root.appendChild(mWrap);
    var collBox = plexCollBox("swipe", d.code, { idle: "Skicka matchningarna (vinnaren först) till Plex som en samling.",
      hint: "Titta tillsammans: öppna samlingen i Plex-appen, välj filmen och tryck ⋯ → Titta tillsammans (Watch Together) och bjud in de andra. Samlingen tas bort automatiskt efter tre dagar." });
    collBox.classList.add("sw-coll"); root.appendChild(collBox);
    var cards = d.deck, byId = {};
    cards.forEach(function (c) { byId[c.id] = c; });
    var mine = d.mine || {};
    var seenMatches = {};
    (d.matches || []).forEach(function (m) { seenMatches[m] = true; });
    var state = d;

    function paintMembers() {
      who.innerHTML = "";
      state.members.forEach(function (m) {
        var c = el("span", "sw-mem" + (m.me ? " is-me" : ""));
        c.appendChild(el("b", null, m.me ? "Du" : m.name));
        c.appendChild(el("span", null, m.done >= state.total ? "klar ✓" : m.done + "/" + state.total));
        who.appendChild(c);
      });
      if (state.members.length < 2) who.appendChild(el("span", "sw-alone", "Bjud in någon – matchningar syns när ni är minst två."));
    }
    function paintNight() {
      var n = state.night; nightBox.innerHTML = "";
      if (!n) { nightBox.hidden = true; return; }
      nightBox.hidden = false;
      var closed = !n.voting_open;
      if (n.status === "cancelled") { nightBox.appendChild(el("p", "msg error", "Kvällen är inställd.")); }
      else if (closed) {
        var w = n.winner && byId[n.winner];
        var box = el("div", "sw-winner");
        if (w && w.poster) { var im = el("img"); im.src = "https://image.tmdb.org/t/p/w342" + w.poster; im.alt = ""; box.appendChild(im); }
        var t = el("div");
        t.appendChild(el("span", "sw-q", "Kvällens film"));
        t.appendChild(el("h2", null, w ? w.title : "Ingen vinnare"));
        t.appendChild(el("p", "small", w ? (w.year ? w.year + " · " : "") + (n.winner_rating_key ? "Finns i Plex" : "Finns inte i Plex") : "Ingen titel fick något ja. Starta en ny omgång eller välj tillsammans."));
        var pb = w && swPlayBtn(n.winner_rating_key, w.title, "btn primary sw-play");
        if (pb) { t.appendChild(pb); if (/[?&]play=1/.test(location.search)) pb.classList.add("is-pulse"); }
        box.appendChild(t); nightBox.appendChild(box);
      } else {
        nightBox.appendChild(el("p", "sw-closes", "Röstningen stänger " + (new Date(n.closes_at * 1000).toDateString() === new Date().toDateString() ? "kl " + swHm(n.closes_at) : fmtTs(n.closes_at)) + " – sedan utses vinnaren."));
      }
      if (n.status !== "cancelled") {
        var rs = el("div", "sw-rsvp");
        rs.appendChild(el("span", "sw-q", "Kommer du?"));
        ["yes", "maybe", "no"].forEach(function (k) {
          var b = el("button", "btn small-btn" + (n.my_rsvp === k ? " is-on" : ""), SW_RSVP[k]); b.type = "button";
          b.addEventListener("click", async function () {
            try { var r = await api("/api/local/swipe/" + d.code + "/rsvp", { method: "POST", body: JSON.stringify({ rsvp: k }) }); state.night = r.night; paintNight(); }
            catch (e) { alert(e.message); }
          });
          rs.appendChild(b);
        });
        nightBox.appendChild(rs);
      }
      if (n.invites && n.invites.length > 1) {
        var il = el("div", "sw-invites");
        n.invites.forEach(function (i) {
          il.appendChild(el("span", "sw-inv sw-inv-" + (i.rsvp || "none"), (i.me ? "Du" : i.name) + " · " + (i.rsvp ? SW_RSVP[i.rsvp] : "inte svarat")));
        });
        nightBox.appendChild(il);
      }
      if (state.is_owner && n.status === "open") {
        var ob = el("div", "sw-owner");
        if (!closed) {
          var dc = el("button", "btn small-btn", "Stäng röstningen nu"); dc.type = "button";
          dc.addEventListener("click", async function () {
            if (!confirm("Stänga röstningen och utse vinnaren nu?")) return;
            try { var r = await api("/api/local/swipe/" + d.code + "/decide", { method: "POST" }); Object.assign(state, r); paintNight(); render(); }
            catch (e) { alert(e.message); }
          });
          ob.appendChild(dc);
        }
        var cc = el("button", "btn small-btn danger", "Ställ in kvällen"); cc.type = "button";
        cc.addEventListener("click", async function () {
          if (!confirm("Ställa in kvällen? De inbjudna får en notis.")) return;
          try { await api("/api/local/swipe/" + d.code + "/cancel", { method: "POST" }); go("/swipe"); }
          catch (e) { alert(e.message); }
        });
        ob.appendChild(cc);
        nightBox.appendChild(ob);
      }
    }
    function votingClosed() { return state.night && (!state.night.voting_open || state.night.status === "cancelled"); }
    function next() { if (votingClosed()) return null; for (var i = 0; i < cards.length; i++) if (mine[cards[i].id] === undefined) return cards[i]; return null; }
    function cardEl(c) {
      var k = el("div", "sw-card");
      var p = el("div", "sw-poster");
      if (c.poster) { var img = el("img"); img.src = "https://image.tmdb.org/t/p/w500" + c.poster; img.alt = ""; img.draggable = false; p.appendChild(img); }
      if (c.in_plex) p.appendChild(el("span", "sw-plex", "I Plex"));
      p.appendChild(el("span", "sw-stamp sw-stamp-yes", "JA"));
      p.appendChild(el("span", "sw-stamp sw-stamp-no", "NEJ"));
      k.appendChild(p);
      var info = el("div", "sw-info");
      info.appendChild(el("h2", null, c.title));
      var meta = [];
      if (c.year) meta.push(c.year);
      if (c.rating) meta.push("★ " + c.rating);
      if (c.runtime && !c.tv) meta.push(Math.floor(c.runtime / 60) + " h " + (c.runtime % 60) + " min");
      if (c.tv) meta.push("Serie");
      if (c.genres && c.genres.length) meta.push(c.genres.join(", "));
      info.appendChild(el("p", "sw-meta", meta.join(" · ")));
      if (c.overview) info.appendChild(el("p", "sw-ov", c.overview));
      k.appendChild(info);
      return k;
    }
    var cur = null, curEl = null, busy = false;
    function render() {
      stage.innerHTML = "";
      cur = next();
      var left = cards.filter(function (c) { return mine[c.id] === undefined; }).length;
      if (!cur && votingClosed()) { ctrls.hidden = true; hint.hidden = true; return; }
      if (!cur) {
        ctrls.hidden = true; hint.hidden = true;
        var done = el("div", "sw-done");
        done.appendChild(el("div", "sw-done-i", "🍿"));
        done.appendChild(el("h2", null, "Du har swipat klart!"));
        var waiting = state.members.filter(function (m) { return !m.me && m.done < state.total; }).length;
        if (state.night) done.appendChild(el("p", null, "Vinnaren utses när röstningen stänger" + " – du får en notis."));
        else done.appendChild(el("p", null, state.matches.length ? "Här under ser ni vad alla vill se." : waiting ? "Väntar på att de andra ska bli klara …" : "Ingen titel fick ja från alla. Prova en ny omgång!"));
        if (!state.night) {
          var again = el("button", "btn", "Ny omgång"); again.type = "button";
          again.addEventListener("click", function () { go("/swipe"); });
          done.appendChild(again);
        }
        stage.appendChild(done); return;
      }
      ctrls.hidden = false; hint.hidden = false;
      var after = cards.filter(function (c) { return mine[c.id] === undefined && c !== cur; })[0];
      if (after) { var under = cardEl(after); under.classList.add("is-under"); stage.appendChild(under); }
      curEl = cardEl(cur);
      stage.appendChild(curEl);
      stage.appendChild(el("span", "sw-left", left + " kvar"));
      drag(curEl);
    }
    function decide(isYes) {
      if (!cur || busy) return;
      busy = true;
      var c = cur, k = curEl;
      k.classList.add(isYes ? "fly-yes" : "fly-no");
      mine[c.id] = isYes ? 1 : 0;
      setTimeout(function () { busy = false; render(); }, 260);
      api("/api/local/swipe/" + d.code + "/vote", { method: "POST", body: JSON.stringify({ movie_id: c.id, yes: isYes }) })
        .then(function (r) { Object.assign(state, r); paintMembers(); paintMatches(true); })
        .catch(function () {});
    }
    function drag(k) {
      var sx = 0, sy = 0, dx = 0, on = false;
      k.addEventListener("pointerdown", function (e) { on = true; sx = e.clientX; sy = e.clientY; dx = 0; k.setPointerCapture(e.pointerId); k.classList.add("dragging"); });
      k.addEventListener("pointermove", function (e) {
        if (!on) return;
        dx = e.clientX - sx; var dy = (e.clientY - sy) * 0.3;
        k.style.transform = "translate(" + dx + "px," + dy + "px) rotate(" + (dx / 18) + "deg)";
        k.classList.toggle("lean-yes", dx > 40); k.classList.toggle("lean-no", dx < -40);
      });
      function end() {
        if (!on) return; on = false; k.classList.remove("dragging");
        if (Math.abs(dx) > 100) { k.style.transform = ""; decide(dx > 0); }
        else { k.style.transform = ""; k.classList.remove("lean-yes", "lean-no"); }
      }
      k.addEventListener("pointerup", end); k.addEventListener("pointercancel", end);
    }
    no.addEventListener("click", function () { decide(false); });
    yes.addEventListener("click", function () { decide(true); });
    function onKey(e) {
      if (!root.isConnected) { document.removeEventListener("keydown", onKey); return; }
      if (e.target && /INPUT|TEXTAREA/.test(e.target.tagName)) return;
      if (e.key === "ArrowRight") decide(true); else if (e.key === "ArrowLeft") decide(false);
    }
    document.addEventListener("keydown", onKey);

    function matchItem(id, sub) {
      var c = byId[id]; if (!c) return null;
      var li = el("li", "sw-m");
      if (c.poster) { var img = el("img"); img.src = "https://image.tmdb.org/t/p/w154" + c.poster; img.alt = ""; li.appendChild(img); }
      var t = el("div");
      var a = el("a", null, c.title); a.href = "/movies/" + c.id;
      a.addEventListener("click", function (e) { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go("/movies/" + c.id); });
      t.appendChild(a);
      t.appendChild(el("span", "small", [c.year, c.in_plex ? "I Plex" : "Inte i Plex", sub].filter(Boolean).join(" · ")));
      li.appendChild(t);
      return li;
    }
    function paintMatches(fresh) {
      mWrap.innerHTML = "";
      collBox.classList.toggle("sw-coll-off", !((state.matches && state.matches.length) || (state.almost && state.almost.length) || (state.night && state.night.winner)));
      if (state.members.length >= 2 || state.matches.length) {
        mWrap.appendChild(el("h2", "rec-h", state.matches.length ? "🎉 Alla vill se" : "Matchningar"));
        if (!state.matches.length) mWrap.appendChild(el("p", "small", "Inga än – när alla har sagt ja till samma titel dyker den upp här."));
        var ul = el("ul", "sw-mlist");
        state.matches.forEach(function (id) { var li = matchItem(id); if (li) ul.appendChild(li); });
        mWrap.appendChild(ul);
        if (state.almost && state.almost.length) {
          mWrap.appendChild(el("h3", "sw-h3", "Nästan – alla utom en"));
          var ul2 = el("ul", "sw-mlist");
          state.almost.forEach(function (id) { var li = matchItem(id); if (li) ul2.appendChild(li); });
          mWrap.appendChild(ul2);
        }
      }
      if (fresh) {
        state.matches.forEach(function (id) {
          if (seenMatches[id]) return; seenMatches[id] = true;
          var c = byId[id]; if (!c) return;
          var pop = el("div", "sw-pop"); pop.setAttribute("role", "alert");
          pop.appendChild(el("b", null, "Match! 🎉"));
          pop.appendChild(el("span", null, "Alla vill se " + c.title));
          document.body.appendChild(pop);
          setTimeout(function () { pop.classList.add("out"); setTimeout(function () { pop.remove(); }, 400); }, 3500);
        });
      }
    }
    paintNight(); paintMembers(); paintMatches(false); render();
    var timer = setInterval(async function () {
      if (!root.isConnected) { clearInterval(timer); return; }
      if (document.hidden) return;
      try {
        var s = await api("/api/local/swipe/" + d.code);
        var wasOpen = state.night && state.night.voting_open;
        Object.assign(state, { members: s.members, matches: s.matches, almost: s.almost, night: s.night });
        paintMembers(); paintMatches(true);
        if (state.night && (wasOpen !== state.night.voting_open || !state.night.voting_open)) paintNight();
        if (!cur || votingClosed()) render();
      } catch (e) {}
    }, 5000);
  }

  async function swipeStart(root) {
    root.appendChild(el("h1", null, "Filmval tillsammans"));
    root.appendChild(el("p", "lead", "Swipa på samma filmer var och en i sin telefon. När alla har sagt ja till samma titel får ni en match – då är kvällens film vald."));
    var d = await api("/api/local/swipe");
    var card = el("form", "adm-card sw-new");
    card.appendChild(el("h2", null, "Starta en omgång"));
    function chips(name, opts, val) {
      var row = el("div", "sw-chips");
      opts.forEach(function (o) {
        var l = el("label", "sw-chip"); var r = el("input"); r.type = "radio"; r.name = name; r.value = o[0];
        if (o[0] === val) r.checked = true;
        l.appendChild(r); l.appendChild(el("span", null, o[1])); row.appendChild(l);
      });
      return row;
    }
    card.appendChild(el("p", "sw-q", "Vad?"));
    card.appendChild(chips("sw-media", [["movie", "Filmer"], ["tv", "Serier"], ["both", "Båda"]], "movie"));
    card.appendChild(el("p", "sw-q", "Varifrån?"));
    card.appendChild(chips("sw-src", d.has_plex ? [["plex", "Det som finns i Plex"], ["all", "Alla bra titlar"]] : [["all", "Alla bra titlar"]], d.has_plex ? "plex" : "all"));
    var skipL = el("label", "adm-check"); var skip = el("input"); skip.type = "checkbox"; skip.checked = true;
    skipL.appendChild(skip); skipL.appendChild(el("span", null, "Hoppa över det jag redan sett"));
    card.appendChild(skipL);
    /* Boka in en filmkväll: datum, tid, inbjudna och när röstningen stänger */
    var bookL = el("label", "adm-check"); var book = el("input"); book.type = "checkbox";
    bookL.appendChild(book); bookL.appendChild(el("span", null, "Boka in en kväll (med datum, inbjudan och vinnare)"));
    card.appendChild(bookL);
    var nb = el("div", "sw-night-form"); nb.hidden = true;
    var tIn = el("input"); tIn.maxLength = 60; tIn.placeholder = "Filmkväll"; tIn.value = "Filmkväll";
    var dIn = el("input"); dIn.type = "datetime-local";
    (function () {
      var t = new Date(); t.setHours(20, 0, 0, 0); if (t - Date.now() < 3600000) t.setDate(t.getDate() + 1);
      var pad = function (n) { return String(n).padStart(2, "0"); };
      dIn.value = t.getFullYear() + "-" + pad(t.getMonth() + 1) + "-" + pad(t.getDate()) + "T20:00";
    })();
    var cSel = el("select");
    [["3600", "1 timme före start"], ["10800", "3 timmar före start"], ["86400", "Dagen före"], ["0", "När kvällen börjar"]].forEach(function (o) {
      var op = el("option", null, o[1]); op.value = o[0]; cSel.appendChild(op);
    });
    function lbl(txt, inp) { var l = el("label", "sw-field"); l.appendChild(el("span", "sw-q", txt)); l.appendChild(inp); return l; }
    nb.appendChild(lbl("Namn", tIn)); nb.appendChild(lbl("När?", dIn)); nb.appendChild(lbl("Röstningen stänger", cSel));
    var picks = {};
    if (d.people && d.people.length) {
      nb.appendChild(el("p", "sw-q", "Bjud in (de får en push-notis)"));
      var pl = el("div", "sw-chips sw-people");
      d.people.forEach(function (pp) {
        var l = el("label", "sw-chip"); var c = el("input"); c.type = "checkbox"; c.value = pp.id;
        c.addEventListener("change", function () { picks[pp.id] = c.checked; });
        l.appendChild(c); l.appendChild(el("span", null, pp.name)); pl.appendChild(l);
      });
      nb.appendChild(pl);
    }
    nb.appendChild(el("p", "small", "Du kan också dela länken som vanligt. Vinnaren visas i Kalendern och kan startas därifrån."));
    card.appendChild(nb);
    var msg = el("p", "msg"); var go1 = el("button", "btn primary", "Skapa och bjud in"); go1.type = "submit";
    book.addEventListener("change", function () { nb.hidden = !book.checked; go1.textContent = book.checked ? "Boka kvällen" : "Skapa och bjud in"; });
    var f = el("div", "adm-foot"); f.appendChild(msg); f.appendChild(go1); card.appendChild(f);
    card.addEventListener("submit", async function (e) {
      e.preventDefault(); msg.className = "msg";
      var payload = { media: card.querySelector("input[name=sw-media]:checked").value,
                      source: card.querySelector("input[name=sw-src]:checked").value, skip_seen: skip.checked };
      if (book.checked) {
        var st = Math.floor(new Date(dIn.value).getTime() / 1000);
        if (!st) { msg.className = "msg error"; msg.textContent = "Välj datum och tid."; return; }
        payload.night = { title: tIn.value.trim(), starts_at: st, closes_at: st - (+cSel.value),
                          invite: Object.keys(picks).filter(function (k) { return picks[k]; }).map(Number) };
      }
      go1.disabled = true; msg.textContent = "Blandar korten …";
      try {
        var r = await api("/api/local/swipe", { method: "POST", body: JSON.stringify(payload) });
        go("/swipe/" + r.code);
      } catch (err) { msg.className = "msg error"; msg.textContent = err.message; go1.disabled = false; }
    });
    root.appendChild(card);
    var jc = el("form", "adm-card sw-join");
    jc.appendChild(el("h2", null, "Gå med"));
    jc.appendChild(el("p", "small", "Har någon redan startat? Skriv koden du fått."));
    var row = el("div", "inv-link"); var inp = el("input"); inp.placeholder = "Kod, t.ex. K7QXM"; inp.maxLength = 5; inp.autocapitalize = "characters"; inp.autocomplete = "off";
    var jb = el("button", "btn primary", "Gå med"); jb.type = "submit";
    row.appendChild(inp); row.appendChild(jb); jc.appendChild(row);
    var jm = el("p", "msg"); jc.appendChild(jm);
    jc.addEventListener("submit", async function (e) {
      e.preventDefault(); var c = inp.value.trim().toUpperCase(); if (!c) return;
      try { await api("/api/local/swipe/" + encodeURIComponent(c) + "/join", { method: "POST" }); go("/swipe/" + c); }
      catch (err) { jm.className = "msg error"; jm.textContent = err.message; }
    });
    root.appendChild(jc);
    if (d.sessions.length) {
      root.appendChild(el("h2", "adm-h2", "Dina omgångar och kvällar"));
      var ul = el("ul", "inv-list");
      d.sessions.forEach(function (s) {
        var li = el("li", "inv-item" + (s.starts_at ? " sw-is-night" : ""));
        var t = el("div", "inv-txt");
        if (s.starts_at) {
          t.appendChild(el("b", null, "🍿 " + (s.title || "Filmkväll") + " · " + s.when));
          t.appendChild(el("small", null, s.members + (s.members === 1 ? " har swipat" : " har swipat") + " · " +
            (s.status === "decided" ? "vinnaren är klar" : "röstning pågår") + (s.rsvp ? " · du: " + SW_RSVP[s.rsvp] : " · inte svarat")));
        } else {
          t.appendChild(el("b", null, s.code + " · " + s.media_label));
          t.appendChild(el("small", null, s.members + (s.members === 1 ? " person" : " personer") + " · startad " + fmtTs(s.created_at)));
        }
        li.appendChild(t);
        var o = el("a", "btn small-btn", "Öppna"); o.href = "/swipe/" + s.code;
        o.addEventListener("click", function (e) { e.preventDefault(); go("/swipe/" + s.code); });
        li.appendChild(o); ul.appendChild(li);
      });
      root.appendChild(ul);
    }
  }

  /* ---------- Kalender: nya avsnitt, releaser och kommande titlar ---------- */
  var CAL_WHY = { watchlist: "Bevakad", request: "Önskad", watching: "Du tittar", auto: "Önskas automatiskt" };
  function calDayLabel(iso, today) {
    var d = new Date(iso + "T12:00:00"), t = new Date(today + "T12:00:00");
    var diff = Math.round((d - t) / 86400000);
    if (diff === 0) return "Idag";
    if (diff === 1) return "Imorgon";
    if (diff === -1) return "Igår";
    var s = d.toLocaleDateString("sv-SE", { weekday: "long", day: "numeric", month: "long" });
    if (d.getFullYear() !== t.getFullYear()) s += " " + d.getFullYear();
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  function calShort(iso) {
    return new Date(iso + "T12:00:00").toLocaleDateString("sv-SE", { day: "numeric", month: "short" });
  }
  function calPoster(path, cls) {
    var w = el("span", cls || "cal-poster");
    if (path) { var i = el("img"); i.src = "https://image.tmdb.org/t/p/w154" + path; i.alt = ""; i.loading = "lazy"; w.appendChild(i); }
    return w;
  }
  /* ---------- Nytt i Plex (veckobrevet) ---------- */
  /* ---------- Mina listor (egna listor) ---------- */
  function mlChips(opts, cur, onPick) {
    var w = el("div", "ml-chips");
    opts.forEach(function (o) {
      var b = el("button", "ml-chip" + (o[0] === cur ? " on" : ""), o[1]); b.type = "button";
      b.addEventListener("click", function () {
        w.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); });
        onPick(o[0]);
      });
      w.appendChild(b);
    });
    return w;
  }

  function mlCard(l) {
    var a = el("a", "ml-card"); a.href = "/lists/" + l.id;
    var pv = el("div", "ml-prev");
    for (var i = 0; i < 3; i++) {
      var src = l.previews[i];
      if (src) { var im = el("img"); im.src = src; im.alt = ""; im.loading = "lazy"; pv.appendChild(im); }
      else pv.appendChild(el("span", "ml-ph"));
    }
    a.appendChild(pv);
    var t = el("div", "ml-t");
    var h = el("strong", null, l.name); t.appendChild(h);
    if (l.owner) t.appendChild(el("span", "ml-owner", "av " + l.owner));
    var bits = [l.count + (l.count === 1 ? " titel" : " titlar")];
    if (l.count) bits.push(l.plex_count + " i Plex");
    if (l.mine) bits.push(l.shared ? "👥 Delad med alla" : "🔒 Bara jag");
    t.appendChild(el("span", "small", bits.join(" · ")));
    if (l.description) t.appendChild(el("span", "ml-desc", l.description));
    a.appendChild(t);
    if (l.mine) {
      var ed = el("a", "btn ml-edit", "Redigera"); ed.href = "/mina-listor/" + l.id;
      ed.addEventListener("click", function (e) { e.stopPropagation(); });
      a.appendChild(ed);
      var mu = meUser();
      if ((mu.is_admin || mu.can_plex_coll) && l.plex_count) {
        var px = el("button", "btn ml-edit ml-plex", "📤 Till Plex"); px.type = "button"; px.title = "Skicka listan till Plex som en samling (eller uppdatera den)";
        px.addEventListener("click", async function (e) {
          e.preventDefault(); e.stopPropagation(); px.disabled = true; px.textContent = "Skickar …";
          try { await api("/api/local/plex-collection/lista/" + l.id, { method: "POST", body: "{}" }); px.textContent = "✓ I Plex"; }
          catch (err) { px.textContent = "📤 Till Plex"; alert(err.message); }
          px.disabled = false;
        });
        a.appendChild(px);
      }
    }
    return a;
  }

  /* Importera en lista från IMDb, Letterboxd eller mdblist (länk, eller IMDb:s CSV-export om IMDb stoppar hämtningen) */
  function listImportCard() {
    var card = el("div", "adm-card ml-form li-card");
    card.appendChild(el("h2", "adm-h2", "Importera lista från IMDb, Letterboxd eller mdblist"));
    var f = el("form", "li-row"); f.noValidate = true;
    var url = el("input"); url.type = "url"; url.placeholder = "Länk från letterboxd.com, imdb.com eller mdblist.com";
    url.setAttribute("aria-label", "Länk till listan");
    var go_ = el("button", "btn primary", "Hämta"); go_.type = "submit";
    f.appendChild(url); f.appendChild(go_); card.appendChild(f);
    var alt = el("p", "small li-alt");
    alt.appendChild(document.createTextNode("IMDb stoppar oftast hämtningen. Öppna då listan på imdb.com, spara sidan (Ctrl+S, ”Webbsida, endast HTML”) eller exportera listan som CSV, och "));
    var pick = el("a", null, "ladda upp filen"); pick.href = "#";
    var file = el("input"); file.type = "file"; file.accept = ".csv,.html,.htm,text/csv,text/html"; file.hidden = true;
    alt.appendChild(pick); alt.appendChild(document.createTextNode(".")); alt.appendChild(file); card.appendChild(alt);
    var st = el("div", "li-st"); card.appendChild(st);
    pick.addEventListener("click", function (e) { e.preventDefault(); file.click(); });
    function msg(t, bad) { st.innerHTML = ""; st.appendChild(el("p", "msg" + (bad ? " error" : ""), t)); }
    f.addEventListener("submit", async function (e) {
      e.preventDefault();
      if (!url.value.trim()) { msg("Klistra in en länk till listan.", true); return; }
      go_.disabled = true; msg("Hämtar listan …");
      try { var d = await api("/api/local/import-list", { method: "POST", body: JSON.stringify({ url: url.value.trim() }) }); poll(d.job); }
      catch (err) { msg(err.message, true); go_.disabled = false; }
    });
    file.addEventListener("change", async function () {
      var fl = file.files[0]; if (!fl) return;
      if (fl.size > 15 * 1024 * 1024) { msg("Filen är för stor (högst 15 MB).", true); return; }
      msg("Läser " + fl.name + " …");
      var r, d;
      try {
        r = await fetch("/api/local/import-list?name=" + encodeURIComponent(fl.name), { method: "POST", body: fl, headers: { "Content-Type": "application/octet-stream", "Authorization": "Bearer " + (token() || "") } });
        d = await r.json().catch(function () { return null; });
      } catch (e) { r = null; }
      file.value = "";
      if (!r || !r.ok) { msg((d && d.detail) || "Det gick inte att ladda upp filen.", true); return; }
      poll(d.job);
    });
    async function poll(job) {
      var bar = el("div", "ml-bar"), fill = el("i"); bar.appendChild(fill);
      var txt = el("p", "msg", "Hämtar listan …");
      st.innerHTML = ""; st.appendChild(txt); st.appendChild(bar);
      while (true) {
        var s;
        try { s = await api("/api/local/import-list/" + job); } catch (e) { msg(e.message, true); go_.disabled = false; return; }
        if (s.status === "error") { msg(s.error || "Importen misslyckades.", true); go_.disabled = false; return; }
        if (s.status === "fetching") { txt.textContent = "Hämtar listan … " + s.fetched + " titlar"; fill.style.width = "5%"; }
        else { fill.style.width = (s.total ? Math.round(100 * s.done / s.total) : 0) + "%"; txt.textContent = "Letar upp titlarna … " + s.done + " av " + s.total; }
        if (s.status === "ready") { preview(job, s); return; }
        await new Promise(function (ok) { setTimeout(ok, 1200); });
      }
    }
    function preview(job, s) {
      st.innerHTML = ""; go_.disabled = false;
      var nm = el("input"); nm.maxLength = 80; nm.value = s.name || ""; nm.setAttribute("aria-label", "Listans namn");
      st.appendChild(el("span", "small", "Namn på listan")); st.appendChild(nm);
      var shared = false;
      st.appendChild(el("span", "small", "Vem ser listan?"));
      st.appendChild(mlChips([[false, "🔒 Bara jag"], [true, "👥 Alla på Filmkväll"]], false, function (v) { shared = v; }));
      st.appendChild(el("p", "msg", s.found + " av " + s.total + " titlar hittades."));
      if (s.not_found && s.not_found.length) {
        var det = el("details", "ml-nf");
        det.appendChild(el("summary", null, (s.total - s.found) + " titlar hittades inte"));
        var ul = el("ul");
        s.not_found.forEach(function (x) { ul.appendChild(el("li", null, x.title + (x.year ? " (" + x.year + ")" : ""))); });
        det.appendChild(ul); st.appendChild(det);
      }
      var mk = el("button", "btn primary ml-go", "Skapa lista med " + s.found + " titlar"); mk.type = "button"; mk.disabled = !s.found;
      var m2 = el("p", "msg"); m2.setAttribute("role", "status");
      mk.addEventListener("click", async function () {
        mk.disabled = true; m2.className = "msg"; m2.textContent = "Skapar listan …";
        try { var r = await api("/api/local/import-list/" + job + "/apply", { method: "POST", body: JSON.stringify({ name: nm.value, shared: shared }) }); go("/mina-listor/" + r.id); }
        catch (err) { m2.className = "msg error"; m2.textContent = err.message; mk.disabled = false; }
      });
      st.appendChild(mk); st.appendChild(m2);
    }
    return card;
  }

  async function myListsView(root) {
    root.classList.add("fd-narrow");
    document.title = "Mina listor | Filmkväll";
    var head = el("div", "req-head ml-head"); head.appendChild(el("h1", null, "Mina listor"));
    var acts = el("div", "ml-acts");
    var imp = el("a", "btn", "⬆ Importera betyg"); imp.href = "/importera-betyg";
    var nb = el("button", "btn primary ml-new", "+ Ny lista"); nb.type = "button";
    var lib = el("button", "btn ml-imp", "⬇ Importera lista"); lib.type = "button";
    acts.appendChild(imp); acts.appendChild(lib); acts.appendChild(nb); head.appendChild(acts); root.appendChild(head);
    root.appendChild(el("p", "lead", "Samla filmer och serier i egna listor. En lista är antingen bara din eller delad med alla på Filmkväll. Lägg till titlar med ”+ Lägg till i lista” på film- och seriesidorna."));
    var form = el("form", "adm-card ml-form"); form.hidden = true;
    var name = el("input"); name.maxLength = 80; name.placeholder = "Namn, t.ex. Julfilmer med barnen"; name.setAttribute("aria-label", "Listans namn");
    var shared = false;
    var vis = mlChips([[false, "🔒 Bara jag"], [true, "👥 Alla på Filmkväll"]], false, function (v) { shared = v; });
    var save = el("button", "btn primary", "Skapa lista"); save.type = "submit";
    var fm = el("p", "msg"); fm.setAttribute("role", "status");
    form.appendChild(name); form.appendChild(el("span", "small", "Vem ser listan?")); form.appendChild(vis); form.appendChild(save); form.appendChild(fm);
    root.appendChild(form);
    nb.addEventListener("click", function () { form.hidden = !form.hidden; if (!form.hidden) name.focus(); });
    var impCard = listImportCard(); impCard.hidden = true; root.appendChild(impCard);
    lib.addEventListener("click", function () { impCard.hidden = !impCard.hidden; form.hidden = true; if (!impCard.hidden) { var i = impCard.querySelector("input[type=url]"); if (i) i.focus(); } });
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      save.disabled = true; fm.className = "msg"; fm.textContent = "";
      try {
        var r = await api("/api/local/my-lists", { method: "POST", body: JSON.stringify({ name: name.value, shared: shared }) });
        go("/mina-listor/" + r.id);
      } catch (err) { fm.className = "msg error"; fm.textContent = err.message; save.disabled = false; }
    });
    var d = await api("/api/local/my-lists");
    var tab = "mine";
    var tabs = mlChips([["mine", "Mina (" + d.mine.length + ")"], ["shared", "Delade med mig (" + d.shared.length + ")"]], tab,
      function (v) { tab = v; draw(); });
    tabs.classList.add("ml-tabs");
    root.appendChild(tabs);
    var list = el("div", "ml-list"); root.appendChild(list);
    function draw() {
      list.innerHTML = "";
      var arr = d[tab];
      if (!arr.length) {
        list.appendChild(el("p", "small", tab === "mine" ? "Du har inga listor än. Tryck på ”+ Ny lista”, eller ”+ Lägg till i lista” på en filmsida." :
          "Ingen har delat någon lista än."));
      }
      arr.forEach(function (l) { list.appendChild(mlCard(l)); });
    }
    draw();
  }

  /* "Skicka till Plex": skapar/uppdaterar en samling (Collection) i Plex med samma titlar och ordning.
     Syns bara för administratörer och konton med behörigheten Plex-samlingar. */
  function plexCollBox(source, id, opts) {
    opts = opts || {};
    var box = el("div", "pc-box"); box.hidden = true;
    var row = el("div", "pc-row");
    var send = el("button", "btn", "📤 Skicka till Plex"); send.type = "button";
    var del = el("button", "btn link-btn pc-del", "Ta bort från Plex"); del.type = "button"; del.hidden = true;
    var msg = el("p", "small pc-msg"); msg.setAttribute("role", "status");
    row.appendChild(send); row.appendChild(del); box.appendChild(row); box.appendChild(msg);
    if (opts.hint) box.appendChild(el("p", "small pc-hint", opts.hint));
    var url = "/api/local/plex-collection/" + source + "/" + encodeURIComponent(id);
    function show(d) {
      box.hidden = !d.allowed;
      del.hidden = !d.sent;
      send.textContent = d.sent ? "↻ Uppdatera i Plex" : "📤 Skicka till Plex";
      msg.innerHTML = "";
      if (d.sent) {
        var when = d.synced_at ? new Date(d.synced_at * 1000).toLocaleString("sv-SE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
        msg.appendChild(document.createTextNode("Finns i Plex som samlingen ”" + d.title + "” (" + d.items + (d.items === 1 ? " titel" : " titlar") +
          (d.missing ? ", " + d.missing + " finns inte i Plex" : "") + (when ? ", uppdaterad " + when : "") + "). "));
        (d.links || []).forEach(function (l, i) {
          var a = el("a", null, d.links.length > 1 ? (l.typ === "show" ? "Serierna" : "Filmerna") + " i Plex ›" : "Öppna i Plex ›"); a.href = l.url; a.target = "_blank"; a.rel = "noopener";
          msg.appendChild(a); msg.appendChild(document.createTextNode(" "));
        });
      } else if (opts.idle) msg.textContent = opts.idle;
    }
    api(url).then(show).catch(function () {});
    send.addEventListener("click", async function () {
      send.disabled = true; del.disabled = true; msg.textContent = "Skickar till Plex …";
      try { show(await api(url, { method: "POST", body: "{}" })); }
      catch (err) { msg.textContent = err.message; }
      send.disabled = false; del.disabled = false;
    });
    del.addEventListener("click", async function () {
      if (!confirm("Ta bort samlingen i Plex? Filmerna finns kvar, bara samlingen försvinner.")) return;
      del.disabled = true;
      try { show(await api(url, { method: "DELETE" })); } catch (err) { msg.textContent = err.message; }
      del.disabled = false;
    });
    return box;
  }

  async function myListEditView(root, id) {
    root.classList.add("fd-narrow");
    document.title = "Redigera lista | Filmkväll";
    var d = await api("/api/local/my-lists/" + id);
    if (!d.mine) { go("/lists/" + id); return; }
    var back = el("a", "ml-back", "← Mina listor"); back.href = "/mina-listor"; root.appendChild(back);
    var head = el("div", "req-head"); var h1 = el("h1", null, d.name); head.appendChild(h1);
    var hb = el("div", "ml-acts");
    var mar = el("a", "btn", "🏁 Maratonplan"); mar.href = "/maraton/lista/" + d.id; hb.appendChild(mar);
    var open = el("a", "btn", "Öppna listan"); open.href = "/lists/" + d.id; hb.appendChild(open); head.appendChild(hb);
    root.appendChild(head);
    root.appendChild(plexCollBox("lista", d.id, { idle: "Gör listan till en samling i Plex, i samma ordning. Tryck Uppdatera i Plex när du ändrat listan." }));
    var card = el("form", "adm-card ml-form");
    var name = el("input"); name.maxLength = 80; name.value = d.name; name.setAttribute("aria-label", "Namn");
    var desc = el("textarea"); desc.rows = 2; desc.maxLength = 500; desc.value = d.description || ""; desc.placeholder = "Beskrivning (valfritt)"; desc.setAttribute("aria-label", "Beskrivning");
    var shared = d.shared;
    var vis = mlChips([[false, "🔒 Bara jag"], [true, "👥 Alla på Filmkväll"]], d.shared, function (v) { shared = v; });
    var save = el("button", "btn primary", "Spara"); save.type = "submit";
    var fm = el("p", "msg"); fm.setAttribute("role", "status");
    card.appendChild(el("span", "small", "Namn")); card.appendChild(name);
    card.appendChild(el("span", "small", "Beskrivning")); card.appendChild(desc);
    card.appendChild(el("span", "small", "Vem ser listan?")); card.appendChild(vis);
    card.appendChild(save); card.appendChild(fm);
    root.appendChild(card);
    card.addEventListener("submit", async function (e) {
      e.preventDefault(); save.disabled = true; fm.className = "msg"; fm.textContent = "Sparar …";
      try {
        d = await api("/api/local/my-lists/" + id, { method: "PATCH", body: JSON.stringify({ name: name.value, description: desc.value, shared: shared }) });
        h1.textContent = d.name; fm.textContent = "Sparat.";
      } catch (err) { fm.className = "msg error"; fm.textContent = err.message; }
      save.disabled = false;
    });
    var ih = el("h2", "adm-h2", ""); root.appendChild(ih);
    var list = el("ol", "ml-items"); root.appendChild(list);
    function draw() {
      ih.textContent = d.items.length + (d.items.length === 1 ? " titel" : " titlar") + (d.items.length ? " · " + d.plex_count + " i Plex" : "");
      list.innerHTML = "";
      if (!d.items.length) list.appendChild(el("p", "small", "Listan är tom. Gå till en film- eller seriesida och tryck på ”+ Lägg till i lista”."));
      d.items.forEach(function (it, i) {
        var li = el("li", "ml-item");
        var im = el(it.poster ? "img" : "span", it.poster ? null : "ml-ph"); if (it.poster) { im.src = it.poster; im.alt = ""; im.loading = "lazy"; }
        li.appendChild(im);
        var a = el("a", "ml-it", it.title + (it.year ? " (" + it.year + ")" : "")); a.href = (it.tv ? "/tv/" : "/movies/") + (it.tv ? it.id - 1000000000 : it.id);
        var t = el("div", "ml-t"); t.appendChild(a);
        t.appendChild(el("span", "small", [it.tv ? "Serie" : "Film", it.on_plex ? "Finns i Plex" : null].filter(Boolean).join(" · ")));
        li.appendChild(t);
        function mv(delta) {
          var ids = d.items.map(function (x) { return x.id; });
          var j = i + delta; if (j < 0 || j >= ids.length) return;
          ids.splice(j, 0, ids.splice(i, 1)[0]);
          var moved = d.items.splice(i, 1)[0]; d.items.splice(j, 0, moved); draw();
          api("/api/local/my-lists/" + id, { method: "PATCH", body: JSON.stringify({ order: ids }) }).catch(function (err) { alert(err.message); });
        }
        var up = el("button", "ml-ib", "↑"); up.type = "button"; up.title = "Flytta upp"; up.disabled = i === 0; up.addEventListener("click", function () { mv(-1); });
        var dn = el("button", "ml-ib", "↓"); dn.type = "button"; dn.title = "Flytta ner"; dn.disabled = i === d.items.length - 1; dn.addEventListener("click", function () { mv(1); });
        var rm = el("button", "ml-ib ml-rm", "✕"); rm.type = "button"; rm.title = "Ta bort ur listan";
        rm.addEventListener("click", async function () {
          rm.disabled = true;
          try { await api("/api/local/my-lists/" + id + "/movies/" + it.id, { method: "DELETE" }); d.items.splice(d.items.indexOf(it), 1); d.plex_count -= it.on_plex ? 1 : 0; draw(); }
          catch (err) { rm.disabled = false; alert(err.message); }
        });
        [up, dn, rm].forEach(function (b) { li.appendChild(b); });
        list.appendChild(li);
      });
    }
    draw();
    var del = el("button", "btn ml-del", "Ta bort listan"); del.type = "button";
    del.addEventListener("click", async function () {
      if (!confirm("Ta bort listan ”" + d.name + "”? Titlarna finns kvar på sidan.")) return;
      try { await api("/api/local/my-lists/" + id, { method: "DELETE" }); go("/mina-listor"); } catch (err) { alert(err.message); }
    });
    root.appendChild(del);
  }

  /* ---------- Importera betyg (IMDb, Letterboxd) ---------- */
  async function ratingImportView(root) {
    root.classList.add("fd-narrow");
    document.title = "Importera betyg | Filmkväll";
    var back = el("a", "ml-back", "← Mina listor"); back.href = "/mina-listor"; root.appendChild(back);
    root.appendChild(el("h1", null, "Importera betyg och listor"));
    root.appendChild(el("p", "lead", "Ta med dina betyg, sedda filmer och bevakningslista från IMDb eller Letterboxd. Då blir förslagen under ”För dig” bättre direkt. Filen läses bara för importen och sparas inte."));
    var source = "imdb";
    var help = el("p", "small ml-help");
    var HELP = {
      imdb: "IMDb: gå till Your ratings (eller din Watchlist), tryck på ⋯ och välj Export. Du får en CSV-fil via e-post eller under Exports.",
      letterboxd: "Letterboxd: Settings → Data → Export your data. Släpp hela zip-filen här (eller ratings.csv, watched.csv eller watchlist.csv)."
    };
    var card = el("div", "adm-card ml-imp");
    card.appendChild(mlChips([["imdb", "IMDb"], ["letterboxd", "Letterboxd"]], source, function (v) { source = v; help.textContent = HELP[v]; }));
    help.textContent = HELP[source];
    var drop = el("label", "ml-drop");
    var file = el("input"); file.type = "file"; file.accept = ".csv,.zip,text/csv,application/zip";
    drop.appendChild(el("span", "ml-drop-i", "📄"));
    drop.appendChild(el("strong", null, "Släpp filen här"));
    drop.appendChild(el("span", "small", "eller klicka för att välja (CSV eller zip, högst 15 MB)"));
    drop.appendChild(file);
    card.appendChild(drop); card.appendChild(help);
    var st = el("div", "ml-status"); st.setAttribute("role", "status"); card.appendChild(st);
    root.appendChild(card);
    ["dragenter", "dragover"].forEach(function (ev) { drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add("on"); }); });
    ["dragleave", "drop"].forEach(function (ev) { drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove("on"); }); });
    drop.addEventListener("drop", function (e) { if (e.dataTransfer.files[0]) upload(e.dataTransfer.files[0]); });
    file.addEventListener("change", function () { if (file.files[0]) upload(file.files[0]); });

    async function upload(f) {
      st.innerHTML = "";
      if (f.size > 15 * 1024 * 1024) { st.appendChild(el("p", "msg error", "Filen är för stor (högst 15 MB).")); return; }
      st.appendChild(el("p", "msg", "Läser " + f.name + " …"));
      var r, d;
      try {
        r = await fetch("/api/local/import-ratings?source=" + source + "&name=" + encodeURIComponent(f.name),
          { method: "POST", body: f, headers: { "Authorization": "Bearer " + (token() || "") } });
        d = await r.json().catch(function () { return null; });
      } catch (e) { r = null; }
      if (!r || !r.ok) { st.innerHTML = ""; st.appendChild(el("p", "msg error", (d && d.detail) || "Det gick inte att ladda upp filen.")); return; }
      poll(d.job);
    }

    async function poll(job) {
      var bar = el("div", "ml-bar"), fill = el("i"); bar.appendChild(fill);
      var txt = el("p", "msg", "Letar upp titlarna …");
      st.innerHTML = ""; st.appendChild(txt); st.appendChild(bar);
      while (true) {
        var s;
        try { s = await api("/api/local/import-ratings/" + job); } catch (e) { txt.className = "msg error"; txt.textContent = e.message; return; }
        if (s.status === "error") { txt.className = "msg error"; txt.textContent = s.error || "Importen misslyckades."; return; }
        fill.style.width = (s.total ? Math.round(100 * s.done / s.total) : 0) + "%";
        txt.textContent = "Letar upp titlarna … " + s.done + " av " + s.total;
        if (s.status === "ready") { preview(job, s); return; }
        await new Promise(function (ok) { setTimeout(ok, 1200); });
      }
    }

    function preview(job, s) {
      var c = s.counts;
      st.innerHTML = "";
      st.appendChild(el("h2", "adm-h2", "Förhandsvisning"));
      var opts = { ratings: c.ratings > 0, watched: (c.watched + c.ratings) > 0, watchlist: c.watchlist > 0, overwrite: false };
      var tb = el("table", "ml-tbl");
      function row(key, label, n, note) {
        var tr = el("tr");
        var td0 = el("td"); var cb = el("input"); cb.type = "checkbox"; cb.checked = !!opts[key] && n > 0; cb.disabled = !n;
        cb.addEventListener("change", function () { opts[key] = cb.checked; total(); });
        var lab = el("label"); lab.appendChild(cb); lab.appendChild(document.createTextNode(" " + label)); td0.appendChild(lab);
        tr.appendChild(td0); tr.appendChild(el("td", "ml-n", String(n))); tr.appendChild(el("td", "small", note || ""));
        tb.appendChild(tr);
      }
      row("ratings", "Betyg", c.ratings, c.ratings ? "räknas också som sedda" : "");
      row("watched", "Sedda utan betyg", c.watched, c.watched_new + " nya");
      row("watchlist", "Bevakningslista", c.watchlist, c.watchlist_new + " nya");
      st.appendChild(tb);
      if (c.ratings_conflict) {
        var cf = el("div", "ml-conf");
        cf.appendChild(el("span", "small", c.ratings_conflict + " titlar har redan ett annat betyg här:"));
        cf.appendChild(mlChips([[false, "Behåll mina"], [true, "Skriv över"]], false, function (v) { opts.overwrite = v; }));
        st.appendChild(cf);
      }
      if (c.not_found) {
        var det = el("details", "ml-nf");
        det.appendChild(el("summary", null, c.not_found + " av " + c.total + " titlar hittades inte"));
        var ul = el("ul");
        s.not_found.forEach(function (x) { ul.appendChild(el("li", null, x.title + (x.year ? " (" + x.year + ")" : ""))); });
        det.appendChild(ul); st.appendChild(det);
      }
      var go_ = el("button", "btn primary ml-go"); go_.type = "button";
      var msg = el("p", "msg"); msg.setAttribute("role", "status");
      function total() {
        var n = (opts.ratings ? c.ratings : 0) + (opts.watched ? c.watched : 0) + (opts.watchlist ? c.watchlist : 0);
        go_.textContent = "Importera " + n + (n === 1 ? " titel" : " titlar"); go_.disabled = !n;
      }
      total();
      go_.addEventListener("click", async function () {
        go_.disabled = true; msg.className = "msg"; msg.textContent = "Sparar …";
        try {
          var r = await api("/api/local/import-ratings/" + job + "/apply", { method: "POST", body: JSON.stringify(opts) });
          st.innerHTML = "";
          var done = el("div", "ml-done");
          done.appendChild(el("strong", null, "Klart!"));
          done.appendChild(el("span", null, [r.ratings + " betyg", r.watched + " sedda", r.watchlist + " på bevakningslistan"].join(" · ") + " sparades."));
          var fd = el("a", "btn", "Se förslag under För dig"); fd.href = "/discover";
          done.appendChild(fd);
          st.appendChild(done);
        } catch (err) { msg.className = "msg error"; msg.textContent = err.message; go_.disabled = false; }
      });
      st.appendChild(go_); st.appendChild(msg);
    }
  }

  /* ---------- Omgång 2: filmserier, maraton, jämför, topplistor ---------- */
  function fmtRuntime(min) {
    if (!min) return "";
    var h = Math.floor(min / 60), m = min % 60;
    return h ? h + " h" + (m ? " " + m + " min" : "") : m + " min";
  }
  function fmtMoney(v) {
    if (!v) return "–";
    if (v >= 1e9) return "$" + (v / 1e9).toFixed(1).replace(".", ",") + " mdr";
    if (v >= 1e6) return "$" + Math.round(v / 1e6) + " M";
    if (v >= 1e3) return "$" + Math.round(v / 1e3) + " k";
    return "$" + v;
  }
  function posterEl(src, cls) {
    if (src) { var im = el("img", cls); im.src = src; im.alt = ""; im.loading = "lazy"; return im; }
    return el("span", (cls || "") + " fs-noposter");
  }

  async function franchisesView(root) {
    document.title = "Filmserier | Filmkväll";
    root.appendChild(el("h1", null, "Filmserier"));
    root.appendChild(el("p", "lead", "Filmer som hör ihop, i den ordning de kom. Se vilka delar som finns i Plex, vilka du har sett och gör en maratonplan."));
    var bar = el("div", "fs-bar");
    var q = el("input"); q.type = "search"; q.placeholder = "Sök filmserie …"; q.setAttribute("aria-label", "Sök filmserie");
    var sort = el("select"); sort.setAttribute("aria-label", "Sortering");
    [["popularity", "Populärast"], ["plex", "Flest i Plex"], ["count", "Flest filmer"], ["year", "Nyast"], ["name", "Namn"]].forEach(function (o) {
      var op = el("option", null, o[1]); op.value = o[0]; sort.appendChild(op);
    });
    var pl = el("label", "fs-plexonly"); var pc = el("input"); pc.type = "checkbox"; pl.appendChild(pc); pl.appendChild(document.createTextNode(" Bara med filmer i Plex"));
    bar.appendChild(q); bar.appendChild(sort); bar.appendChild(pl); root.appendChild(bar);
    var grid = el("div", "fs-grid"); root.appendChild(grid);
    var more = el("button", "btn fs-more", "Visa fler"); more.type = "button"; more.hidden = true; root.appendChild(more);
    var offset = 0, seq = 0;
    async function load(reset) {
      var my = ++seq;
      if (reset) { offset = 0; grid.innerHTML = ""; }
      var d = await api("/api/local/franchises?q=" + encodeURIComponent(q.value.trim()) + "&sort=" + sort.value + "&plex=" + (pc.checked ? 1 : 0) + "&offset=" + offset);
      if (my !== seq) return;
      if (!d.items.length && !offset) grid.appendChild(el("p", "small", "Hittade ingen filmserie."));
      d.items.forEach(function (f) {
        var a = el("a", "fs-card"); a.href = "/filmserier/" + f.id;
        var pv = el("div", "fs-pv"); f.posters.forEach(function (p) { pv.appendChild(posterEl(p)); });
        a.appendChild(pv);
        a.appendChild(el("strong", null, f.name));
        var yrs = f.years[0] ? (f.years[0] === f.years[1] ? f.years[0] : f.years[0] + "–" + f.years[1]) : "";
        a.appendChild(el("span", "small", [f.count + " filmer", yrs, f.plex_count ? f.plex_count + " i Plex" : null].filter(Boolean).join(" · ")));
        grid.appendChild(a);
      });
      offset += d.items.length; more.hidden = !d.more;
    }
    var t; q.addEventListener("input", function () { clearTimeout(t); t = setTimeout(function () { load(true); }, 300); });
    sort.addEventListener("change", function () { load(true); }); pc.addEventListener("change", function () { load(true); });
    more.addEventListener("click", function () { load(false); });
    await load(true);
  }

  function fsItem(it, i, onChange) {
    var card = el("div", "fs-item" + (it.on_plex || !it.released ? "" : " fs-missing"));
    var a = el("a", "fs-post"); a.href = "/movies/" + it.id;
    a.appendChild(posterEl(it.poster));
    if (it.on_plex) a.appendChild(el("span", "fs-plex", "Plex"));
    if (it.watched) a.appendChild(el("span", "fs-seen", "✓"));
    card.appendChild(a);
    card.appendChild(el("strong", "fs-name", (i + 1) + ". " + it.title));
    var meta = [it.year, it.runtime ? fmtRuntime(it.runtime) : null, it.watched ? "sedd" : null].filter(Boolean).join(" · ");
    card.appendChild(el("span", "small", meta));
    if (!it.on_plex) {
      if (!it.released) card.appendChild(el("span", "small fs-soon", it.release_date ? "Kommer " + it.release_date : "Kommer senare"));
      else if (it.requested) card.appendChild(el("span", "small fs-req", "★ Önskad"));
      else {
        var b = el("button", "btn fs-wish", "Önska"); b.type = "button";
        b.addEventListener("click", async function () {
          b.disabled = true; b.textContent = "Skickar …";
          try { await api("/api/local/requests", { method: "POST", body: JSON.stringify({ movie_id: it.id }) }); it.requested = "pending"; onChange(); }
          catch (err) { b.disabled = false; b.textContent = "Önska"; alert(err.message); }
        });
        card.appendChild(b);
      }
    }
    return card;
  }

  async function franchiseView(root, cid) {
    var back = el("a", "ml-back", "← Filmserier"); back.href = "/filmserier"; root.appendChild(back);
    var wait = el("p", "small", "Hämtar filmserien …"); root.appendChild(wait);
    var d = await api("/api/local/franchises/" + cid);
    wait.remove();
    document.title = d.name + " – filmserie | Filmkväll";
    var head = el("div", "req-head fs-head"); head.appendChild(el("h1", null, d.name + " – filmserien"));
    var acts = el("div", "ml-acts");
    var mar = el("a", "btn", "🏁 Maratonplan"); mar.href = "/maraton/serie/" + cid;
    var sv = el("button", "btn", "+ Spara som lista"); sv.type = "button";
    sv.addEventListener("click", async function () {
      sv.disabled = true;
      try { var r = await api("/api/local/franchises/" + cid + "/save-list", { method: "POST", body: "{}" }); go("/mina-listor/" + r.id); }
      catch (err) { sv.disabled = false; alert(err.message); }
    });
    acts.appendChild(mar); acts.appendChild(sv); head.appendChild(acts); root.appendChild(head);
    root.appendChild(plexCollBox("serie", cid, { idle: "Skapar samlingen ”🏁 " + d.name + "” i Plex med delarna i ordning (bara de som finns i Plex)." }));
    var sum = el("p", "fs-sum"); root.appendChild(sum);
    var grid = el("div", "fs-items"); root.appendChild(grid);
    function draw() {
      var yrs = d.years[0] ? (d.years[0] === d.years[1] ? d.years[0] : d.years[0] + "–" + d.years[1]) : "";
      sum.innerHTML = "";
      sum.appendChild(el("span", "small", [d.count + " filmer", yrs, fmtRuntime(d.runtime)].filter(Boolean).join(" · ")));
      sum.appendChild(el("span", "fs-g", d.plex_count + " av " + d.count + " i Plex"));
      sum.appendChild(el("span", "fs-y", "Du har sett " + d.watched_count));
      grid.innerHTML = "";
      d.items.forEach(function (it, i) { grid.appendChild(fsItem(it, i, draw)); });
    }
    draw();
  }

  /* Maratonplan: fördelar filmerna på kvällar. Inställningarna sparas i webbläsaren per plan. */
  async function marathonView(root, kind, id) {
    root.classList.add("fd-narrow");
    var d = await api("/api/local/marathon/" + kind + "/" + id);
    document.title = "Maraton: " + d.title + " | Filmkväll";
    var back = el("a", "ml-back", "← " + d.title); back.href = d.back; root.appendChild(back);
    root.appendChild(el("h1", null, "Maraton: " + d.title));
    var key = "fd-mar-" + kind + "-" + id, cfg = {};
    try { cfg = JSON.parse(localStorage.getItem(key) || "{}"); } catch (e) {}
    var today = new Date(); var iso = function (dt) { return dt.getFullYear() + "-" + String(dt.getMonth() + 1).padStart(2, "0") + "-" + String(dt.getDate()).padStart(2, "0"); };
    cfg = Object.assign({ per: "2", every: "7", start: iso(today) }, cfg);
    function saveCfg() { try { localStorage.setItem(key, JSON.stringify(cfg)); } catch (e) {} }
    var card = el("div", "adm-card mr-card");
    card.appendChild(el("span", "small", "Per kväll"));
    card.appendChild(mlChips([["1", "1 film"], ["2", "2 filmer"], ["3", "3 filmer"], ["180", "Max 3 h"], ["240", "Max 4 h"]], cfg.per, function (v) { cfg.per = v; saveCfg(); draw(); }));
    card.appendChild(el("span", "small", "Hur ofta"));
    card.appendChild(mlChips([["1", "Varje dag"], ["2", "Varannan dag"], ["7", "En gång i veckan"]], cfg.every, function (v) { cfg.every = v; saveCfg(); draw(); }));
    var sl = el("label", "mr-start"); sl.appendChild(el("span", "small", "Första kvällen "));
    var sd = el("input"); sd.type = "date"; sd.value = cfg.start; sl.appendChild(sd); card.appendChild(sl);
    sd.addEventListener("change", function () { if (sd.value) { cfg.start = sd.value; saveCfg(); draw(); } });
    var prog = el("div", "mr-prog"); card.appendChild(prog);
    var acts = el("div", "ml-acts mr-acts"); card.appendChild(acts);
    root.appendChild(card);
    card.appendChild(plexCollBox(kind, id, { idle: "Lägg maratonet som en samling i Plex, i den här ordningen, så hittar ni det på tv:n." }));
    var plan = el("div", "mr-plan"); root.appendChild(plan);
    var nights = [];
    function split(items) {
      var out = [], cur = [], mins = 0, per = parseInt(cfg.per, 10);
      items.forEach(function (it) {
        var rt = it.runtime || 120;
        var full = per <= 3 ? cur.length >= per : (cur.length && mins + rt > per);
        if (full) { out.push(cur); cur = []; mins = 0; }
        cur.push(it); mins += rt;
      });
      if (cur.length) out.push(cur);
      return out;
    }
    function draw() {
      var rel = d.items.filter(function (x) { return x.released; });
      var later = d.items.filter(function (x) { return !x.released; });
      nights = split(rel);
      var seen = rel.filter(function (x) { return x.watched; }).length;
      var left = rel.filter(function (x) { return !x.watched; });
      var leftMin = left.reduce(function (s, x) { return s + (x.runtime || 0); }, 0);
      var leftNights = nights.filter(function (n) { return n.some(function (x) { return !x.watched; }); }).length;
      prog.innerHTML = "";
      var row = el("div", "mr-row"); row.appendChild(el("strong", null, seen + " av " + rel.length + " sedda"));
      row.appendChild(el("span", "small", left.length ? "kvar: " + fmtRuntime(leftMin) + " · " + leftNights + (leftNights === 1 ? " kväll" : " kvällar") : "Klart! 🎉"));
      prog.appendChild(row);
      var bar = el("div", "ml-bar"), f = el("i"); f.style.width = (rel.length ? Math.round(100 * seen / rel.length) : 0) + "%"; bar.appendChild(f); prog.appendChild(bar);
      acts.innerHTML = "";
      var next = left.filter(function (x) { return x.on_plex && x.rating_key; })[0];
      if (next && window.fdPlay) {
        var pb = el("button", "btn primary", "▶ Spela nästa: " + next.title); pb.type = "button";
        pb.addEventListener("click", function () { window.fdPlay(next.rating_key); }); acts.appendChild(pb);
      }
      if (leftNights) {
        var ics = el("button", "btn", "📅 Lägg i kalendern"); ics.type = "button"; ics.title = "Laddar ner en kalenderfil (.ics) som du öppnar i telefonens eller datorns kalender";
        ics.addEventListener("click", downloadIcs); acts.appendChild(ics);
      }
      plan.innerHTML = "";
      var start = new Date(cfg.start + "T20:00:00");
      nights.forEach(function (n, i) {
        var dt = new Date(start.getTime()); dt.setDate(dt.getDate() + i * parseInt(cfg.every, 10));
        n.date = dt;
        var done = n.every(function (x) { return x.watched; });
        var box = el("div", "mr-night" + (done ? " done" : ""));
        box.appendChild(el("div", "mr-nh", "Kväll " + (i + 1) + " – " + dt.toLocaleDateString("sv-SE", { weekday: "short", day: "numeric", month: "short" }).replace(/^./, function (c) { return c.toUpperCase(); }) +
          " · " + fmtRuntime(n.reduce(function (s, x) { return s + (x.runtime || 0); }, 0))));
        n.forEach(function (it) { box.appendChild(mrRow(it)); });
        plan.appendChild(box);
      });
      if (later.length) {
        var lb = el("div", "mr-night later"); lb.appendChild(el("div", "mr-nh", "Kommer senare"));
        later.forEach(function (it) { lb.appendChild(mrRow(it)); }); plan.appendChild(lb);
      }
      if (!d.items.length) plan.appendChild(el("p", "small", "Det finns inget att planera här än."));
    }
    function mrRow(it) {
      var r = el("label", "mr-it" + (it.watched ? " seen" : ""));
      var cb = el("input"); cb.type = "checkbox"; cb.checked = it.watched; cb.disabled = !it.released;
      cb.addEventListener("change", async function () {
        cb.disabled = true;
        try { await api("/api/v1/me/watched/" + it.id, { method: cb.checked ? "POST" : "DELETE" }); it.watched = cb.checked; draw(); }
        catch (err) { cb.checked = !cb.checked; cb.disabled = false; alert(err.message); }
      });
      r.appendChild(cb);
      var t = el("span", "mr-t", it.title + (it.year ? " (" + it.year + ")" : "")); r.appendChild(t);
      if (it.runtime) r.appendChild(el("span", "small", fmtRuntime(it.runtime)));
      if (it.on_plex) r.appendChild(el("span", "fs-plex mr-badge", "Plex"));
      else if (it.released) {
        var w = el("a", "mr-miss", it.requested ? "★ Önskad" : "Saknas i Plex · Önska"); w.href = "/movies/" + it.id; r.appendChild(w);
      } else r.appendChild(el("span", "small", it.release_date || ""));
      return r;
    }
    function downloadIcs() {
      var pad = function (n) { return String(n).padStart(2, "0"); };
      var stamp = function (dt) { return dt.getUTCFullYear() + pad(dt.getUTCMonth() + 1) + pad(dt.getUTCDate()) + "T" + pad(dt.getUTCHours()) + pad(dt.getUTCMinutes()) + "00Z"; };
      var esc = function (s) { return String(s).replace(/[\\,;]/g, function (c) { return "\\" + c; }); };
      var lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Filmkvall//Maraton//SV", "CALSCALE:GREGORIAN"];
      nights.forEach(function (n, i) {
        if (n.every(function (x) { return x.watched; })) return;
        var mins = n.reduce(function (s, x) { return s + (x.runtime || 120); }, 0);
        var end = new Date(n.date.getTime() + mins * 60000);
        lines.push("BEGIN:VEVENT", "UID:fd-mar-" + kind + "-" + id + "-" + i + "@filmkvall", "DTSTAMP:" + stamp(new Date()),
          "DTSTART:" + stamp(n.date), "DTEND:" + stamp(end),
          "SUMMARY:" + esc("Maraton: " + d.title + " (kväll " + (i + 1) + ")"),
          "DESCRIPTION:" + esc(n.map(function (x) { return x.title + (x.year ? " (" + x.year + ")" : ""); }).join(" + ")),
          "END:VEVENT");
      });
      lines.push("END:VCALENDAR");
      var blob = new Blob([lines.join("\r\n")], { type: "text/calendar" });
      var a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "maraton-" + d.title.replace(/[^\wåäöÅÄÖ-]+/g, "-") + ".ics";
      document.body.appendChild(a); a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }
    draw();
  }

  /* Välj en titel med sökrutan (används av Jämför) */
  function titlePicker(onPick, placeholder, moviesOnly) {
    var w = el("div", "cp-pick");
    var inp = el("input"); inp.type = "search"; inp.placeholder = placeholder || "Sök film eller serie …"; inp.setAttribute("aria-label", inp.placeholder);
    var ul = el("ul", "cp-hits"); w.appendChild(inp); w.appendChild(ul);
    var t, seq = 0;
    inp.addEventListener("input", function () {
      clearTimeout(t);
      t = setTimeout(async function () {
        var q = inp.value.trim(), my = ++seq; ul.innerHTML = "";
        if (q.length < 2) return;
        var res = await api("/api/v1/movies/unified-autocomplete/?q=" + encodeURIComponent(q) + "&limit=8").catch(function () { return []; });
        if (my !== seq) return;
        (res || []).filter(function (x) { return x.type === "movie" && !(moviesOnly && (x.media_type === "tv" || x.id > 1000000000)); }).slice(0, 8).forEach(function (x) {
          var li = el("li"); var b = el("button", null); b.type = "button";
          b.appendChild(posterEl(x.poster_url || x.poster || null));
          b.appendChild(el("span", null, (x.title || x.name) + (x.year ? " (" + x.year + ")" : "")));
          b.addEventListener("click", function () { onPick(x.id); });
          li.appendChild(b); ul.appendChild(li);
        });
      }, 250);
    });
    setTimeout(function () { inp.focus(); }, 0);
    return w;
  }

  async function compareView(root) {
    root.classList.add("fd-narrow");
    document.title = "Jämför | Filmkväll";
    var qs = new URLSearchParams(location.search), a = qs.get("a"), b = qs.get("b");
    root.appendChild(el("h1", null, "Jämför"));
    function pick(which) {
      return function (id) {
        var p = new URLSearchParams(location.search); p.set(which, id);
        go("/jamfor?" + p.toString());
      };
    }
    if (!a) {
      root.appendChild(el("p", "lead", "Välj två filmer eller serier och se dem sida vid sida."));
      root.appendChild(titlePicker(pick("a"), "Första titeln …"));
      return;
    }
    var d = await api("/api/local/compare?a=" + a + (b ? "&b=" + b : ""));
    var top = el("div", "cp-top");
    function side(x, which) {
      var s = el("div", "cp-side");
      if (!x) { s.appendChild(el("span", "small", "Jämför med …")); s.appendChild(titlePicker(pick(which), "Sök den andra titeln …")); return s; }
      var l = el("a", "cp-post"); l.href = x.href; l.appendChild(posterEl(x.poster)); if (x.on_plex) l.appendChild(el("span", "fs-plex", "Plex"));
      s.appendChild(l); s.appendChild(el("strong", null, x.title));
      var ch = el("button", "cp-change", "Byt"); ch.type = "button";
      ch.addEventListener("click", function () { var p = new URLSearchParams(location.search); p.delete(which); if (which === "a" && p.get("b")) { p.set("a", p.get("b")); p.delete("b"); } go("/jamfor" + (p.toString() ? "?" + p : "")); });
      s.appendChild(ch);
      return s;
    }
    top.appendChild(side(d.a, "a")); top.appendChild(el("b", "cp-vs", "VS")); top.appendChild(side(d.b, "b"));
    root.appendChild(top);
    if (!d.b) return;
    var A = d.a, B = d.b;
    var tb = el("table", "cp-tbl");
    function row(label, va, vb, better) {
      var tr = el("tr"); var ta = el("td", "cp-a"), tbb = el("td", "cp-b");
      ta.textContent = va == null || va === "" ? "–" : va; tbb.textContent = vb == null || vb === "" ? "–" : vb;
      if (better === 1) ta.classList.add("win"); if (better === -1) tbb.classList.add("win");
      tr.appendChild(ta); tr.appendChild(el("th", null, label)); tr.appendChild(tbb); tb.appendChild(tr);
    }
    function cmp(x, y) { return x == null || y == null || x === y ? 0 : (x > y ? 1 : -1); }
    var nf = function (v) { return v == null ? null : String(v).replace(".", ","); };
    row("År", A.year, B.year);
    row("TMDB", A.tmdb && nf(A.tmdb.rating), B.tmdb && nf(B.tmdb.rating), cmp(A.tmdb && A.tmdb.rating, B.tmdb && B.tmdb.rating));
    row("IMDb", A.imdb && nf(A.imdb.rating), B.imdb && nf(B.imdb.rating), cmp(A.imdb && A.imdb.rating, B.imdb && B.imdb.rating));
    if (A.my_rating != null || B.my_rating != null) row("Ditt betyg", nf(A.my_rating), nf(B.my_rating), cmp(A.my_rating, B.my_rating));
    row("Längd", fmtRuntime(A.runtime), fmtRuntime(B.runtime));
    if (A.budget || B.budget || A.revenue || B.revenue) {
      row("Budget", fmtMoney(A.budget), fmtMoney(B.budget));
      row("Intäkt", fmtMoney(A.revenue), fmtMoney(B.revenue), cmp(A.revenue, B.revenue));
      var roi = function (x) { return x.budget && x.revenue ? x.revenue / x.budget : null; };
      row("Lönsamhet", roi(A) ? nf(roi(A).toFixed(1)) + "×" : null, roi(B) ? nf(roi(B).toFixed(1)) + "×" : null, cmp(roi(A), roi(B)));
    }
    row("Regi", A.directors.join(", "), B.directors.join(", "));
    row("Genrer", A.genres.slice(0, 3).join(", "), B.genres.slice(0, 3).join(", "));
    row("I Plex", A.on_plex ? "Ja" : "Nej", B.on_plex ? "Ja" : "Nej");
    row("Sedd av dig", A.watched ? "Ja" : "Nej", B.watched ? "Ja" : "Nej");
    root.appendChild(tb);
    var c = d.common, parts = [];
    if (c.cast.length) parts.push(["Skådespelare", c.cast]);
    if (c.directors.length) parts.push(["Regi", c.directors]);
    if (c.genres.length) parts.push(["Genrer", c.genres]);
    if (c.keywords.length) parts.push(["Nyckelord", c.keywords]);
    var cm = el("div", "adm-card cp-common"); cm.appendChild(el("strong", null, "Gemensamt"));
    if (!parts.length) cm.appendChild(el("span", "small", "Inget gemensamt alls – helt olika filmer."));
    parts.forEach(function (p) { var r = el("div", "cp-cr"); r.appendChild(el("span", "small", p[0])); r.appendChild(el("span", null, p[1].join(" · "))); cm.appendChild(r); });
    root.appendChild(cm);
  }

  async function toplistsView(root) {
    document.title = "Topplistor | Filmkväll";
    var qs = new URLSearchParams(location.search);
    var kind = qs.get("lista") || "lonsam", plexOnly = qs.get("plex") === "1";
    root.appendChild(el("h1", null, "Topplistor"));
    var tabs = el("div", "ml-chips tl-tabs"); root.appendChild(tabs);
    var scope = mlChips([["0", "Alla"], ["1", "Bara Plex"]], plexOnly ? "1" : "0", function (v) { plexOnly = v === "1"; load(); });
    root.appendChild(scope);
    var info = el("p", "small tl-info"); root.appendChild(info);
    var list = el("ol", "tl-list"); root.appendChild(list);
    async function load() {
      try { history.replaceState(history.state, "", "/topplistor?lista=" + kind + (plexOnly ? "&plex=1" : "")); } catch (e) {}
      list.innerHTML = ""; info.textContent = "Hämtar …";
      var d = await api("/api/local/toplists?kind=" + kind + "&plex=" + (plexOnly ? 1 : 0));
      tabs.innerHTML = "";
      d.lists.forEach(function (l) {
        var b = el("button", "ml-chip" + (l.key === kind ? " on" : ""), l.label); b.type = "button";
        b.addEventListener("click", function () { kind = l.key; load(); });
        tabs.appendChild(b);
        if (l.key === kind) info.textContent = l.info;
      });
      if (!d.rows.length) list.appendChild(el("p", "small", kind === "sedda" || kind === "betyg" ? "Ingen på Filmkväll har " + (kind === "sedda" ? "markerat något som sett" : "satt betyg") + " än." : "Inget att visa här."));
      d.rows.forEach(function (r, i) {
        var li = el("li", "tl-row");
        li.appendChild(el("span", "tl-n", String(i + 1)));
        var a = el("a", "tl-t"); a.href = r.href; a.appendChild(posterEl(r.poster));
        var tt = el("span"); tt.appendChild(el("strong", null, r.title)); tt.appendChild(el("span", "small", [r.year, r.tv ? "Serie" : null].filter(Boolean).join(" · "))); a.appendChild(tt);
        li.appendChild(a);
        var v;
        if (kind === "lonsam" || kind === "flopp") v = fmtMoney(r.budget) + " → " + fmtMoney(r.revenue) + "  ·  " + (r.value >= 10 ? Math.round(r.value).toLocaleString("sv-SE") : r.value.toFixed(2).replace(".", ",")) + "×";
        else if (kind === "kassa") v = fmtMoney(r.revenue);
        else if (kind === "langst") v = fmtRuntime(r.runtime);
        else if (kind === "sedda") v = r.value + (r.value === 1 ? " person" : " personer");
        else if (kind === "betyg") v = r.value.toFixed(1).replace(".", ",") + " (" + r.n + (r.n === 1 ? " betyg)" : " betyg)");
        else if (kind === "skillnad") v = "TMDB " + String(r.tmdb).replace(".", ",") + " · IMDb " + String(r.imdb).replace(".", ",");
        li.appendChild(el("span", "tl-v", v));
        list.appendChild(li);
      });
      info.textContent = info.textContent || "";
    }
    await load();
  }


  /* ---------- Omgång 3: filmgåta, senast visade, smaktest, smakposter ---------- */
  function meUser() { try { return JSON.parse(localStorage.getItem("user") || "null") || {}; } catch (e) { return {}; } }

  var RD_COLS = [["year", "År"], ["genre", "Genre"], ["director", "Regi"], ["rating", "Betyg"], ["runtime", "Längd"]];
  function rdCell(k, c) {
    var v = c.v;
    if (k === "genre") v = (v || []).join(", ") || "–";
    else if (k === "director") v = (v || [])[0] || "–";
    else if (k === "rating") v = v != null ? String(v).replace(".", ",") : "–";
    else if (k === "runtime") v = v ? fmtRuntime(v) : "–";
    var d = el("div", "rd-c rd-" + c.s);
    d.appendChild(el("span", null, String(v)));
    if (c.dir) d.appendChild(el("b", "rd-arrow", c.dir === "up" ? "↑" : "↓"));
    d.title = c.s === "ok" ? "Rätt" : c.s === "near" ? (k === "genre" ? "Delvis rätt" : "Nära") : "Fel";
    return d;
  }

  async function riddleView(root) {
    root.classList.add("fd-narrow");
    document.title = "Dagens filmgåta | Filmkväll";
    var st = await api("/api/local/riddle");
    var head = el("div", "req-head"); var h1 = el("h1", null, "Dagens filmgåta #" + st.number); head.appendChild(h1);
    var cnt = el("span", "rd-count"); head.appendChild(cnt); root.appendChild(head);
    root.appendChild(el("p", "lead", "Samma film för alla i dag. Gissa en film – varje gissning jämförs med svaret. Sex försök."));
    var area = el("div", "rd-area"); root.appendChild(area);
    var legend = el("p", "small rd-legend");
    legend.innerHTML = "<span class='rd-dot rd-ok'></span> rätt <span class='rd-dot rd-near'></span> nära / delvis <span class='rd-dot rd-no'></span> fel · ↑↓ svaret är högre/lägre";
    root.appendChild(legend);
    var board = el("section", "rd-board"); root.appendChild(board);
    function paint() {
      area.innerHTML = "";
      cnt.textContent = st.done ? (st.solved ? "Löst på " + st.guesses.length + " av " + st.max : "Inte löst") : "Gissning " + (st.guesses.length + 1) + " av " + st.max;
      if (!st.done) {
        var msg = el("p", "msg"); msg.setAttribute("role", "status");
        var pk = titlePicker(async function (id) {
          msg.textContent = "";
          try { st = await api("/api/local/riddle/guess", { method: "POST", body: JSON.stringify({ movie_id: id }) }); paint(); loadBoard(); }
          catch (e) { msg.className = "msg error"; msg.textContent = e.message; pk.querySelector("input").value = ""; pk.querySelector(".cp-hits").innerHTML = ""; }
        }, "Skriv en filmtitel …", true);
        area.appendChild(pk); area.appendChild(msg);
      }
      if (st.hints && st.hints.length) {
        var hb = el("div", "rd-hints"); st.hints.forEach(function (h) { hb.appendChild(el("span", null, "💡 " + h)); }); area.appendChild(hb);
      }
      if (st.guesses.length) {
        var tbl = el("div", "rd-table");
        var hr = el("div", "rd-row rd-hrow"); hr.appendChild(el("div", "rd-t", "Film"));
        RD_COLS.forEach(function (c) { hr.appendChild(el("div", "rd-c rd-h", c[1])); }); tbl.appendChild(hr);
        st.guesses.slice().reverse().forEach(function (g) {
          var r = el("div", "rd-row" + (g.correct ? " rd-win" : ""));
          var t = el("div", "rd-t"); t.appendChild(posterEl(g.poster, "rd-p")); t.appendChild(el("span", null, g.title)); r.appendChild(t);
          RD_COLS.forEach(function (c) { r.appendChild(rdCell(c[0], g[c[0]])); });
          tbl.appendChild(r);
        });
        area.appendChild(tbl);
      }
      if (!st.done && st.guesses.length >= 3) {
        var gu = el("button", "btn link-btn rd-giveup", "Ge upp och visa svaret"); gu.type = "button";
        gu.addEventListener("click", async function () {
          if (!confirm("Visa svaret? Då räknas dagens gåta som inte löst.")) return;
          st = await api("/api/local/riddle/give-up", { method: "POST", body: "{}" }); paint(); loadBoard();
        });
        area.appendChild(gu);
      }
      if (st.done && st.answer) {
        var a = st.answer, box = el("div", "rd-answer");
        box.appendChild(posterEl(a.poster, "rd-ap"));
        var t2 = el("div");
        t2.appendChild(el("p", "rd-res", st.solved ? "🎉 Rätt! " + (st.guesses.length === 1 ? "På första försöket!" : "På " + st.guesses.length + " försök.") : "Svaret var:"));
        var link = el("a", "rd-at", a.title + (a.year ? " (" + a.year + ")" : "")); link.href = "/movies/" + a.id; t2.appendChild(link);
        t2.appendChild(el("p", "small", [a.genres.join(", "), a.directors.length ? "Regi: " + a.directors.join(", ") : ""].filter(Boolean).join(" · ")));
        if (a.tagline) t2.appendChild(el("p", "rd-tag", "”" + a.tagline + "”"));
        if (st.streak) t2.appendChild(el("p", "small", "🔥 " + st.streak + (st.streak === 1 ? " dag" : " dagar") + " i rad"));
        var acts = el("div", "ml-acts");
        if (a.rating_key && window.fdPlay) { var pb = el("button", "btn primary", "▶ Spela i Plex"); pb.type = "button"; pb.addEventListener("click", function () { window.fdPlay(a.rating_key); }); acts.appendChild(pb); }
        var sh = el("button", "btn", "Dela resultatet"); sh.type = "button";
        sh.addEventListener("click", async function () {
          var text = st.share + "\n" + location.origin + "/filmgata";
          try { if (navigator.share) { await navigator.share({ text: text }); return; } } catch (e) { return; }
          try { await navigator.clipboard.writeText(text); sh.textContent = "✓ Kopierat"; } catch (e) { prompt("Kopiera:", text); }
        });
        acts.appendChild(sh); t2.appendChild(acts);
        t2.appendChild(el("p", "small", "Ny gåta i morgon."));
        box.appendChild(t2); area.insertBefore(box, area.firstChild);
      }
    }
    async function loadBoard() {
      var d = await api("/api/local/riddle/leaderboard").catch(function () { return null; });
      board.innerHTML = ""; if (!d) return;
      var mon = new Date(d.month + "-01T12:00:00").toLocaleDateString("sv-SE", { month: "long" });
      board.appendChild(el("h2", "rec-h", "Topplista – " + mon));
      if (!d.rows.length) { board.appendChild(el("p", "small", "Ingen har spelat färdigt den här månaden än.")); return; }
      var t = el("table", "rd-lb"); var th = el("tr");
      ["#", "Namn", "Lösta", "Snitt", "Svit"].forEach(function (x) { th.appendChild(el("th", null, x)); }); t.appendChild(th);
      d.rows.forEach(function (r) {
        var tr = el("tr", r.me ? "me" : null);
        [r.rank, r.name, r.solved + " / " + r.played, r.avg != null ? String(r.avg).replace(".", ",") : "–", r.streak ? "🔥 " + r.streak : "0"].forEach(function (x) { tr.appendChild(el("td", null, String(x))); });
        t.appendChild(tr);
      });
      board.appendChild(t);
    }
    paint(); loadBoard();
  }

  async function recentView(root) {
    root.classList.add("fd-narrow");
    document.title = "Senast visade | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Senast visade"));
    var clr = el("button", "btn", "Rensa"); clr.type = "button"; head.appendChild(clr); root.appendChild(head);
    root.appendChild(el("p", "small", "Filmer och serier du öppnat, på alla dina enheter."));
    var ul = el("ul", "rv-list"); root.appendChild(ul);
    function when(ts) {
      var d = new Date(ts), now = new Date(), y = new Date(now.getTime() - 86400000);
      var hm = d.toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" });
      if (d.toDateString() === now.toDateString()) return "i dag " + hm;
      if (d.toDateString() === y.toDateString()) return "i går " + hm;
      return d.toLocaleDateString("sv-SE", { weekday: "short", day: "numeric", month: "short" });
    }
    function paint(items) {
      ul.innerHTML = "";
      if (!items.length) { ul.appendChild(el("li", "small", "Inget än – öppna en film så hamnar den här.")); clr.hidden = true; return; }
      items.forEach(function (x) {
        var li = el("li"); var a = el("a", "rv-item");
        var tv = x.id > 1000000000; a.href = tv ? "/tv/" + (x.id - 1000000000) : "/movies/" + x.id;
        a.appendChild(posterEl(x.poster_url ? x.poster_url.replace(/\/w\d+\//, "/w92/") : null, "rv-p"));
        var t = el("div"); t.appendChild(el("strong", null, (x.name || "Titel") + (x.year ? " (" + x.year + ")" : "")));
        t.appendChild(el("span", "small", when(x.ts) + (tv ? " · Serie" : ""))); a.appendChild(t);
        li.appendChild(a); ul.appendChild(li);
      });
    }
    var d = await api("/api/local/recent");
    var local = []; try { local = JSON.parse(localStorage.getItem("recentlyViewedMovies") || "[]"); } catch (e) {}
    if (local.length) d = await api("/api/local/recent", { method: "POST", body: JSON.stringify({ items: local }) });
    paint(d.items);
    clr.addEventListener("click", async function () {
      if (!confirm("Rensa senast visade på alla enheter?")) return;
      var r = await api("/api/local/recent", { method: "DELETE" });
      try { localStorage.setItem("recentlyViewedMovies", "[]"); } catch (e) {}
      paint(r.items);
    });
  }

  async function tasteTestView(root) {
    root.classList.add("fd-narrow");
    document.title = "Smaktest | Filmkväll";
    root.appendChild(el("h1", null, "Smaktest"));
    root.appendChild(el("p", "lead", "Säg vad du tycker om några välkända filmer. Förslagen hamnar under Upptäck → Utifrån smaktestet, skilt från det du sett."));
    var d = await api("/api/local/taste-test");
    var cards = d.cards, i = 0, counts = { love: 0, like: 0, dislike: 0, skip: 0 };
    var prog = el("div", "tt-prog"); var bar = el("div", "ml-bar"), fill = el("i"); bar.appendChild(fill);
    var lbl = el("span", "small"); prog.appendChild(lbl); prog.appendChild(bar); root.appendChild(prog);
    var stage = el("div", "tt-stage"); root.appendChild(stage);
    function done() {
      stage.innerHTML = "";
      var b = el("div", "tt-done");
      b.appendChild(el("h2", null, "Tack! 🎬"));
      var n = counts.love + counts.like + counts.dislike;
      b.appendChild(el("p", null, n ? "Du svarade på " + n + (n === 1 ? " film" : " filmer") + ". Förslagen räknas om nu." : "Du hoppade över alla – prova igen när du vill."));
      var acts = el("div", "ml-acts");
      var fy = el("a", "btn primary", "Se förslag utifrån smaktestet"); fy.href = "/discover?fd=smaktest"; acts.appendChild(fy);
      var again = el("button", "btn", "Fler filmer"); again.type = "button"; again.addEventListener("click", function () { root.innerHTML = ""; tasteTestView(root); }); acts.appendChild(again);
      b.appendChild(acts); stage.appendChild(b);
    }
    function show() {
      lbl.textContent = Math.min(i + 1, cards.length) + " av " + cards.length;
      fill.style.width = Math.round(100 * i / Math.max(1, cards.length)) + "%";
      if (i >= cards.length) { done(); return; }
      var c = cards[i]; stage.innerHTML = "";
      var card = el("div", "tt-card");
      card.appendChild(posterEl(c.poster, "tt-p"));
      var t = el("div", "tt-info");
      t.appendChild(el("h2", null, c.title));
      t.appendChild(el("p", "small", [c.year, c.genres.join(", ")].filter(Boolean).join(" · ")));
      if (c.overview) t.appendChild(el("p", "tt-ov", c.overview));
      var btns = el("div", "tt-btns");
      [["love", "❤️ Älskade den", "primary"], ["like", "👍 Bra", ""], ["dislike", "👎 Inte för mig", ""], ["skip", "🤷 Inte sett", ""]].forEach(function (o) {
        var b = el("button", "btn " + o[2], o[1]); b.type = "button";
        b.addEventListener("click", async function () {
          btns.querySelectorAll("button").forEach(function (x) { x.disabled = true; });
          try { await api("/api/local/taste-test", { method: "POST", body: JSON.stringify({ movie_id: c.id, answer: o[0] }) }); }
          catch (e) { alert(e.message); }
          counts[o[0]]++; i++; show();
        });
        btns.appendChild(b);
      });
      t.appendChild(btns);
      t.appendChild(el("p", "small tt-note", "Svaren används bara till fliken Utifrån smaktestet – de blir inte betyg eller ”sett”."));
      card.appendChild(t); stage.appendChild(card);
    }
    if (!cards.length) { stage.appendChild(el("p", null, "Du har redan betygsatt eller sett alla filmer vi brukar fråga om. Snyggt!")); return; }
    show();
  }

  async function tastePosterView(root) {
    root.classList.add("fd-narrow");
    document.title = "Smakposter | Filmkväll";
    root.appendChild(el("h1", null, "Smakposter"));
    root.appendChild(el("p", "lead", "En bild med dina favoritfilmer att spara och dela."));
    var cfg = { source: "top", count: "9", format: "story", list: "", ids: [] };
    try { Object.assign(cfg, JSON.parse(localStorage.getItem("fd-smakposter") || "{}")); } catch (e) {}
    function save() { try { localStorage.setItem("fd-smakposter", JSON.stringify(cfg)); } catch (e) {} }
    var wrap = el("div", "sp-wrap"); root.appendChild(wrap);
    var prev = el("div", "sp-prev"); var cv = el("canvas", "sp-canvas"); prev.appendChild(cv); wrap.appendChild(prev);
    var card = el("div", "adm-card sp-card"); wrap.appendChild(card);
    card.appendChild(el("span", "small", "Filmer"));
    var srcRow = mlChips([["top", "Mina högsta betyg"], ["list", "En lista"], ["pick", "Välj själv"]], cfg.source, function (v) { cfg.source = v; save(); paintSrc(); draw(); });
    card.appendChild(srcRow);
    var srcBox = el("div", "sp-src"); card.appendChild(srcBox);
    card.appendChild(el("span", "small", "Antal"));
    card.appendChild(mlChips([["6", "6"], ["9", "9"], ["12", "12"], ["16", "16"]], cfg.count, function (v) { cfg.count = v; save(); draw(); }));
    card.appendChild(el("span", "small", "Format"));
    card.appendChild(mlChips([["story", "Mobil 9:16"], ["square", "Fyrkant"], ["wide", "Bred"]], cfg.format, function (v) { cfg.format = v; save(); draw(); }));
    var dl = el("button", "btn primary", "⬇ Spara bild"); dl.type = "button"; card.appendChild(dl);
    var msg = el("p", "small"); card.appendChild(msg);
    var lists = null;
    async function paintSrc() {
      srcBox.innerHTML = "";
      if (cfg.source === "list") {
        if (!lists) { var o = await api("/api/local/my-lists").catch(function () { return { mine: [], shared: [] }; }); lists = (o.mine || []).concat(o.shared || []); }
        var sel = el("select"); sel.setAttribute("aria-label", "Lista");
        if (!lists.length) sel.appendChild(el("option", null, "Du har inga listor än"));
        lists.forEach(function (l) { var op = el("option", null, l.name); op.value = l.id; if (String(l.id) === String(cfg.list)) op.selected = true; sel.appendChild(op); });
        if (!cfg.list && lists[0]) cfg.list = String(lists[0].id);
        sel.addEventListener("change", function () { cfg.list = sel.value; save(); draw(); });
        srcBox.appendChild(sel);
      } else if (cfg.source === "pick") {
        var chosen = el("div", "sp-chosen");
        function paintChosen() {
          chosen.innerHTML = "";
          cfg.ids.forEach(function (id, k) {
            var b = el("button", "ml-chip on", "✕ " + (cfg.names && cfg.names[id] || id)); b.type = "button";
            b.addEventListener("click", function () { cfg.ids.splice(k, 1); save(); paintChosen(); draw(); });
            chosen.appendChild(b);
          });
        }
        srcBox.appendChild(titlePicker(function (id) {
          if (cfg.ids.indexOf(id) < 0 && cfg.ids.length < 16) cfg.ids.push(id);
          var inp = srcBox.querySelector("input"); var hit = srcBox.querySelector(".cp-hits button span");
          cfg.names = cfg.names || {}; if (hit) cfg.names[id] = hit.textContent;
          inp.value = ""; srcBox.querySelector(".cp-hits").innerHTML = "";
          save(); paintChosen(); draw();
        }, "Lägg till en film …", true));
        srcBox.appendChild(chosen); paintChosen();
      }
    }
    var SIZES = { story: [1080, 1920], square: [1080, 1080], wide: [1920, 1080] };
    function loadImg(path) {
      return new Promise(function (res) {
        if (!path) return res(null);
        fetch("/api/local/tmdb-img/w342/" + path.replace(/^\//, ""), { headers: { Authorization: "Bearer " + token() } })
          .then(function (r) { return r.ok ? r.blob() : null; })
          .then(function (b) { if (!b) return res(null); var im = new Image(); im.onload = function () { res(im); }; im.onerror = function () { res(null); }; im.src = URL.createObjectURL(b); })
          .catch(function () { res(null); });
      });
    }
    var drawSeq = 0;
    async function draw() {
      var my = ++drawSeq; msg.textContent = "Ritar …"; dl.disabled = true;
      var q = "/api/local/taste-poster?source=" + cfg.source + "&count=" + cfg.count + (cfg.source === "list" ? "&list=" + cfg.list : "") + (cfg.source === "pick" ? "&ids=" + cfg.ids.join(",") : "");
      var d;
      try { d = await api(q); } catch (e) { msg.textContent = e.message; return; }
      if (my !== drawSeq) return;
      var imgs = await Promise.all(d.items.map(function (x) { return loadImg(x.poster_path); }));
      if (my !== drawSeq) return;
      var sz = SIZES[cfg.format], W = sz[0], H = sz[1];
      cv.width = W; cv.height = H; var c = cv.getContext("2d");
      var g = c.createLinearGradient(0, 0, W * 0.3, H); g.addColorStop(0, "#1d1b24"); g.addColorStop(1, "#09090b");
      c.fillStyle = g; c.fillRect(0, 0, W, H);
      var pad = Math.round(W * 0.06), top = Math.round(H * (cfg.format === "story" ? 0.12 : 0.17)), bottom = Math.round(H * 0.1);
      c.fillStyle = "#f5c518"; c.font = "700 " + Math.round(W * (cfg.format === "wide" ? 0.03 : 0.05)) + "px 'Fraunces', Georgia, serif";
      c.textBaseline = "alphabetic";
      c.fillText("🎟 " + (meUser().username || "Min") + "s filmsmak " + new Date().getFullYear(), pad, top - Math.round(H * 0.03));
      var n = imgs.length;
      if (!n) { c.fillStyle = "#aaa"; c.font = "400 40px sans-serif"; c.fillText(cfg.source === "top" ? "Betygsätt några filmer först" : "Inga filmer att visa", pad, H / 2); }
      else {
        var aw = W - 2 * pad, ah = H - top - bottom, best = null;
        for (var cols = 1; cols <= n; cols++) {
          var rows = Math.ceil(n / cols), gap = Math.round(W * 0.012);
          var cw = (aw - gap * (cols - 1)) / cols, ch = cw * 1.5;
          if (ch * rows + gap * (rows - 1) > ah) { ch = (ah - gap * (rows - 1)) / rows; cw = ch / 1.5; }
          if (!best || cw > best.cw) best = { cols: cols, rows: rows, cw: cw, ch: ch, gap: gap };
        }
        var gw = best.cols * best.cw + (best.cols - 1) * best.gap, gh = best.rows * best.ch + (best.rows - 1) * best.gap;
        var x0 = (W - gw) / 2, y0 = top + (ah - gh) / 2;
        imgs.forEach(function (im, k) {
          var x = x0 + (k % best.cols) * (best.cw + best.gap), y = y0 + Math.floor(k / best.cols) * (best.ch + best.gap);
          c.save(); c.beginPath(); if (c.roundRect) c.roundRect(x, y, best.cw, best.ch, 12); else c.rect(x, y, best.cw, best.ch); c.clip();
          if (im) c.drawImage(im, x, y, best.cw, best.ch); else { c.fillStyle = "#2a2833"; c.fillRect(x, y, best.cw, best.ch); c.fillStyle = "#ddd"; c.font = "500 28px sans-serif"; c.fillText(d.items[k].title.slice(0, 18), x + 12, y + 40); }
          c.restore();
        });
      }
      c.fillStyle = "rgba(244,239,230,.7)"; c.font = "500 " + Math.round(W * (cfg.format === "wide" ? 0.016 : 0.028)) + "px sans-serif";
      c.fillText(d.tags.join(" · "), pad, H - bottom / 2);
      c.textAlign = "right"; c.fillStyle = "rgba(244,239,230,.45)"; c.fillText("Filmkväll", W - pad, H - bottom / 2); c.textAlign = "left";
      msg.textContent = ""; dl.disabled = !n;
    }
    dl.addEventListener("click", function () {
      cv.toBlob(function (b) {
        var a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = "filmsmak-" + new Date().getFullYear() + ".png";
        document.body.appendChild(a); a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      }, "image/png");
    });
    await paintSrc(); draw();
  }

  async function newsView(root) {
    root.classList.remove("fd-narrow");
    document.title = "Nytt i Plex | Filmkväll";
    root.appendChild(el("h1", null, "Nytt i Plex"));
    root.appendChild(el("p", "lead", "Det som kommit in i Plex den senaste veckan. Vill du kan du få det som veckobrev varje fredag eftermiddag."));
    var setBox = el("section", "nw-settings"); root.appendChild(setBox);
    var body = el("div", "nw-body"); root.appendChild(body);
    body.appendChild(el("p", "small", "Hämtar det senaste …"));
    var meU = {}; try { meU = JSON.parse(localStorage.getItem("user") || "{}") || {}; } catch (e) {}
    if (meU.is_admin) { var adminBox = el("section", "nw-admin"); root.appendChild(adminBox); newsTemplateEditor(adminBox).catch(function (e) { adminBox.remove(); }); }
    var d = await api("/api/local/nytt");
    var s = d.settings;
    body.innerHTML = "";

    function toggle(key, label, help, disabledWhy) {
      var row = el("label", "nw-opt");
      var cb = el("input"); cb.type = "checkbox"; cb.checked = !!s[key];
      if (disabledWhy) { cb.disabled = true; cb.checked = false; }
      var txt = el("span", "nw-opt-txt");
      txt.appendChild(el("b", null, label));
      txt.appendChild(el("small", null, disabledWhy || help));
      row.appendChild(cb); row.appendChild(txt);
      cb.addEventListener("change", async function () {
        cb.disabled = true;
        var b = {}; b[key] = cb.checked;
        try { var r = await api("/api/local/nytt/settings", { method: "PUT", body: JSON.stringify(b) }); s = r.settings; paintSend(); }
        catch (e) { cb.checked = !cb.checked; alert(e.message); }
        cb.disabled = false;
      });
      return row;
    }
    setBox.appendChild(el("h2", null, "Veckobrev"));
    setBox.appendChild(toggle("email", "E-post",
      "Skickas till " + (s.address || "din e-postadress") + ".",
      !s.address ? "Ditt konto har ingen e-postadress." : (!s.mail_configured ? "E-post är inte inställt på servern än." : "")));
    setBox.appendChild(toggle("push", "Notis",
      s.has_push ? "En kort notis till dina enheter." : "Slå på notiser i webbläsaren först (under Konto och säkerhet) för att få dem.",
      ""));
    var sendRow = el("div", "nw-send");
    var sendBtn = el("button", "btn ghost", "Skicka till mig nu"); sendBtn.type = "button";
    var sendMsg = el("span", "small");
    sendRow.appendChild(sendBtn); sendRow.appendChild(sendMsg);
    setBox.appendChild(sendRow);
    function paintSend() { sendRow.hidden = !(s.email || s.push); }
    paintSend();
    sendBtn.addEventListener("click", async function () {
      sendBtn.disabled = true; sendMsg.textContent = "Skickar …";
      try {
        var r = await api("/api/local/nytt/send", { method: "POST", body: JSON.stringify({ email: s.email, push: s.push }) });
        var parts = [];
        if (r.email === true) parts.push("e-post skickad");
        if (r.push) parts.push("notis till " + r.push + (r.push === 1 ? " enhet" : " enheter"));
        sendMsg.textContent = parts.length ? "Klart: " + parts.join(", ") + "." : "Inget skickades – kontrollera inställningarna.";
      } catch (e) { sendMsg.textContent = e.message; }
      sendBtn.disabled = false;
    });

    if (!d.movies.length && !d.shows.length && !d.episodes.length) {
      body.appendChild(el("p", "st-empty", "Inget nytt i Plex den senaste veckan."));
      return;
    }
    body.appendChild(el("p", "nw-sum", "Senaste veckan: " + d.summary + "."));
    function grid(title, items, sub) {
      if (!items.length) return;
      body.appendChild(el("h2", "nw-h", title + " (" + items.length + ")"));
      var g = el("div", "nw-grid");
      items.forEach(function (it) {
        var a = el(it.id ? "a" : "div", "nw-card");
        if (it.id) a.href = "/movies/" + it.id;
        var p = el("div", "nw-poster");
        if (it.poster) { var img = el("img"); img.src = it.poster; img.alt = ""; img.loading = "lazy"; p.appendChild(img); }
        else p.appendChild(el("span", null, (it.title || it.show || "?").slice(0, 1)));
        a.appendChild(p);
        a.appendChild(el("b", "nw-t", it.title || it.show));
        var st = sub(it); if (st) a.appendChild(el("small", "nw-s", st));
        g.appendChild(a);
      });
      body.appendChild(g);
    }
    function ago(ts) {
      var days = Math.floor((Date.now() / 1000 - ts) / 86400);
      return days <= 0 ? "i dag" : days === 1 ? "i går" : days + " dagar sedan";
    }
    grid("Filmer", d.movies, function (it) { return [it.year, ago(it.added_at)].filter(Boolean).join(" · "); });
    grid("Nya serier", d.shows, function (it) { return [it.year, ago(it.added_at)].filter(Boolean).join(" · "); });
    grid("Nya avsnitt", d.episodes, function (g) { return (g.label || "") + (g.count > 1 ? " · " + g.count + " avsnitt" : ""); });
  }

  /* Admin: redigera mallen för veckobrevet, med förhandsvisning och testutskick */
  async function newsTemplateEditor(box) {
    var d = await api("/api/local/admin/nytt/template");
    box.appendChild(el("h2", null, "Mall för veckobrevet"));
    box.appendChild(el("p", "small", "Texten runt listan i e-posten. Listan med filmer, serier och avsnitt fylls i automatiskt för varje person. " +
      (d.subscribers === 1 ? "1 person" : d.subscribers + " personer") + " har valt veckobrevet."));
    var vars = el("p", "nw-vars");
    vars.appendChild(el("span", "small", "Variabler: "));
    Object.keys(d.variables).forEach(function (k) {
      var c = el("button", "nw-var", k); c.type = "button"; c.title = d.variables[k] + " – klicka för att lägga in";
      c.addEventListener("click", function () { insert(k); });
      vars.appendChild(c);
    });
    box.appendChild(vars);
    var fields = [["subject", "Ämnesrad", false], ["greeting", "Hälsning", false], ["intro", "Inledning (före listan)", true],
                  ["outro", "Avslutning (efter listan)", true], ["button", "Knapptext", false]];
    var inputs = {}, lastFocus = null;
    var form = el("div", "nw-form");
    fields.forEach(function (f) {
      var lab = el("label", "nw-field");
      lab.appendChild(el("span", null, f[1]));
      var inp = el(f[2] ? "textarea" : "input");
      if (!f[2]) inp.type = "text"; else inp.rows = 3;
      inp.maxLength = d.limits[f[0]];
      inp.value = d.template[f[0]] || "";
      inp.placeholder = d["default"][f[0]] || (f[0] === "outro" ? "Tomt = ingen avslutning" : "");
      inp.addEventListener("focus", function () { lastFocus = inp; });
      inp.addEventListener("input", function () { dirty(true); schedule(); });
      lab.appendChild(inp); form.appendChild(lab); inputs[f[0]] = inp;
    });
    box.appendChild(form);
    function insert(k) {
      var inp = lastFocus || inputs.intro;
      var a = inp.selectionStart != null ? inp.selectionStart : inp.value.length, b = inp.selectionEnd != null ? inp.selectionEnd : a;
      inp.value = inp.value.slice(0, a) + k + inp.value.slice(b);
      inp.focus(); inp.selectionStart = inp.selectionEnd = a + k.length;
      dirty(true); schedule();
    }
    function cur() { var t = {}; Object.keys(inputs).forEach(function (k) { t[k] = inputs[k].value; }); return t; }
    var row = el("div", "nw-actions");
    var save = el("button", "btn primary", "Spara mallen"); save.type = "button";
    var test = el("button", "btn ghost", "Skicka test till mig"); test.type = "button";
    var reset = el("button", "btn ghost", "Återställ standard"); reset.type = "button";
    var msg = el("span", "small nw-msg");
    row.appendChild(save); row.appendChild(test); row.appendChild(reset); row.appendChild(msg);
    box.appendChild(row);
    var pvHead = el("p", "nw-pv-subject");
    var frame = el("iframe", "nw-preview"); frame.setAttribute("sandbox", ""); frame.title = "Förhandsvisning av veckobrevet";
    box.appendChild(el("h3", "nw-pv-h", "Förhandsvisning"));
    box.appendChild(pvHead); box.appendChild(frame);
    function dirty(on) { save.disabled = !on; if (on) msg.textContent = "Ej sparad"; }
    dirty(false);
    var timer = null, seq = 0;
    function schedule() { clearTimeout(timer); timer = setTimeout(preview, 450); }
    async function preview(send) {
      var my = ++seq;
      try {
        var r = await api("/api/local/admin/nytt/preview", { method: "POST", body: JSON.stringify({ template: cur(), send: !!send }) });
        if (my !== seq && !send) return;
        pvHead.textContent = "";
        pvHead.appendChild(el("b", null, "Ämne: ")); pvHead.appendChild(document.createTextNode(r.subject));
        if (r.sample) pvHead.appendChild(el("span", "small", " · exempeltitlar (inget nytt i Plex den här veckan)"));
        frame.srcdoc = r.html;
        return r;
      } catch (e) { if (send) throw e; msg.textContent = e.message; }
    }
    save.addEventListener("click", async function () {
      save.disabled = true; msg.textContent = "Sparar …";
      try {
        var r = await api("/api/local/admin/nytt/template", { method: "PUT", body: JSON.stringify(cur()) });
        Object.keys(inputs).forEach(function (k) { inputs[k].value = r.template[k] || ""; });
        msg.textContent = "Sparad ✓"; preview();
      } catch (e) { msg.textContent = e.message; save.disabled = false; }
    });
    test.addEventListener("click", async function () {
      test.disabled = true; msg.textContent = "Skickar …";
      try { var r = await preview(true); msg.textContent = "Skickat till " + r.sent + "."; }
      catch (e) { msg.textContent = e.message; }
      test.disabled = false;
    });
    reset.addEventListener("click", async function () {
      if (!confirm("Återställa mallen till standardtexten?")) return;
      try {
        var r = await api("/api/local/admin/nytt/template", { method: "DELETE" });
        Object.keys(inputs).forEach(function (k) { inputs[k].value = r.template[k] || ""; });
        dirty(false); msg.textContent = "Återställd ✓"; preview();
      } catch (e) { msg.textContent = e.message; }
    });
    preview();
  }

  async function calendarView(root) {
    root.classList.remove("fd-narrow");
    document.title = "Kalender | Filmkväll";
    root.appendChild(el("h1", null, "Kalender"));
    root.appendChild(el("p", "lead", "Nya avsnitt i serierna du följer, när filmerna på din bevakningslista släpps – och vad som är på väg."));
    var tabs = el("div", "adm-tabs cal-tabs"); tabs.setAttribute("role", "tablist");
    var panes = {}, btns = {};
    [["mina", "Mina"], ["filmer", "Kommande filmer"], ["serier", "Kommande serier"]].forEach(function (t) {
      var b = el("button", "adm-tab", t[1]); b.type = "button"; b.setAttribute("role", "tab");
      b.addEventListener("click", function () { show(t[0], true); });
      tabs.appendChild(b); btns[t[0]] = b;
      panes[t[0]] = el("section", "cal-pane");
    });
    root.appendChild(tabs);
    Object.keys(panes).forEach(function (k) { root.appendChild(panes[k]); });
    function show(k, user) {
      if (!panes[k]) k = "mina";
      Object.keys(panes).forEach(function (x) { panes[x].hidden = x !== k; btns[x].classList.toggle("is-on", x === k); btns[x].setAttribute("aria-selected", x === k ? "true" : "false"); });
      if (user) { try { history.replaceState(history.state, "", location.pathname + "#" + k); } catch (e) {} }
    }
    show((location.hash || "").replace("#", ""));
    var loading = el("p", "small", "Hämtar datum …"); panes.mina.appendChild(loading);
    var d = await api("/api/local/kalender");
    loading.remove();

    function autoBtn(it) {
      if (!d.can_auto || it.in_plex || (it.requested && it.requested !== "failed")) return null;
      var b = el("button", "cal-auto"); b.type = "button";
      function paint() {
        b.classList.toggle("on", !!it.auto);
        b.textContent = it.auto ? "✓ Önskas automatiskt" : "🔔 Önska när den släpps";
        b.title = it.auto ? "Filmen önskas åt dig samma dag som den släpps digitalt. Tryck för att stänga av." : "Önska filmen automatiskt samma dag som den släpps digitalt";
      }
      paint();
      b.addEventListener("click", async function () {
        b.disabled = true;
        try { await api("/api/local/kalender/auto", { method: "PUT", body: JSON.stringify({ movie_id: it.id, on: !it.auto }) }); it.auto = !it.auto; paint(); }
        catch (e) { alert(e.message); }
        b.disabled = false;
        // samma film kan stå på flera rader
        root.querySelectorAll('.cal-auto[data-id="' + it.id + '"]').forEach(function (o) { if (o !== b) { o.classList.toggle("on", it.auto); o.textContent = b.textContent; } });
      });
      b.setAttribute("data-id", it.id);
      return b;
    }
    function titleLink(it) {
      var a = el("a", "cal-title", it.title || "Okänd titel"); a.href = "/movies/" + it.id;
      a.addEventListener("click", function (e) { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go("/movies/" + it.id); });
      return a;
    }

    function watchBtn(it) {
      var wb = el("button", "cal-watch"); wb.type = "button";
      function paint() { wb.classList.toggle("on", !!it.watchlist); wb.textContent = it.watchlist ? "✓ Bevakad" : "+ Bevaka"; }
      paint();
      wb.addEventListener("click", async function () {
        wb.disabled = true;
        try { await api("/api/local/kalender/watchlist", { method: "PUT", body: JSON.stringify({ movie_id: it.id, on: !it.watchlist }) }); it.watchlist = !it.watchlist; paint(); }
        catch (e) { alert(e.message); }
        wb.disabled = false;
      });
      return wb;
    }
    function nightRow(ev) {
      var li = el("li", "cal-ev cal-night");
      li.appendChild(calPoster(ev.poster));
      var txt = el("div", "cal-txt");
      var a = el("a", "cal-title", "🍿 " + ev.title + " · " + ev.time); a.href = "/swipe/" + ev.code;
      a.addEventListener("click", function (e) { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); go("/swipe/" + ev.code); });
      txt.appendChild(a);
      txt.appendChild(el("span", "cal-lab", ev.status === "decided" ? (ev.winner_title ? "Det blir " + ev.winner_title : "Ingen vinnare") : "Röstning pågår – stänger " + fmtTs(ev.closes_at)));
      var tags = el("span", "cal-tags");
      tags.appendChild(el("span", "cal-tag", ev.rsvp ? SW_RSVP[ev.rsvp] : "Inte svarat"));
      if (ev.is_owner) tags.appendChild(el("span", "cal-tag", "Du bokade"));
      txt.appendChild(tags);
      li.appendChild(txt);
      var pb = ev.status === "decided" && swPlayBtn(ev.rating_key, ev.winner_title, "cal-auto on");
      if (pb) li.appendChild(pb);
      else if (ev.voting_open) {
        var sb = el("a", "cal-auto", "Swipa"); sb.href = "/swipe/" + ev.code;
        sb.addEventListener("click", function (e) { e.preventDefault(); go("/swipe/" + ev.code); });
        li.appendChild(sb);
      }
      return li;
    }
    function eventRow(ev) {
      if (ev.kind === "night") return nightRow(ev);
      var li = el("li", "cal-ev cal-" + ev.kind);
      li.appendChild(calPoster(ev.poster));
      var txt = el("div", "cal-txt");
      txt.appendChild(titleLink(ev));
      var lab = ev.kind === "episode" ? ev.label : ev.kind === "digital" ? "Släpps digitalt" + (ev.region && ev.region !== "SE" ? " (" + ev.region + ")" : "") : "Biopremiär" + (ev.region && ev.region !== "SE" ? " (" + ev.region + ")" : "");
      txt.appendChild(el("span", "cal-lab", lab));
      var tags = el("span", "cal-tags");
      if (ev.premiere) tags.appendChild(el("span", "cal-tag is-new", ev.label && /^S1E/.test(ev.label) ? "Ny serie" : "Säsongspremiär"));
      if (ev.in_plex) tags.appendChild(el("span", "cal-tag is-plex", "I Plex"));
      if (CAL_WHY[ev.why]) tags.appendChild(el("span", "cal-tag", CAL_WHY[ev.why]));
      if (ev.auto_done) tags.appendChild(el("span", "cal-tag is-plex", ev.auto_done));
      txt.appendChild(tags);
      li.appendChild(txt);
      if (ev.kind === "digital" || ev.kind === "theatrical") { var ab = autoBtn(ev); if (ab) li.appendChild(ab); }
      return li;
    }
    function upcomingRow(kind) {
      return function (it) {
        var li = el("li", "cal-ev");
        li.appendChild(calPoster(it.poster));
        var txt = el("div", "cal-txt");
        var t = titleLink(it);
        if (!it.linkable) t.addEventListener("click", function (e) { e.stopImmediatePropagation(); e.preventDefault(); alert("Titeln hämtas in – försök igen om en minut."); }, true);
        txt.appendChild(t);
        txt.appendChild(el("span", "cal-lab", kind === "tv" ? "Seriepremiär" : "Biopremiär"));
        if (it.in_plex) { var tg = el("span", "cal-tags"); tg.appendChild(el("span", "cal-tag is-plex", "I Plex")); txt.appendChild(tg); }
        li.appendChild(txt);
        li.appendChild(watchBtn(it));
        return li;
      };
    }

    /* Månadskalender: högst en prick för film och en för serier per dag, oavsett antal släpp */
    var MONTHS = ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december"];
    function ym(s) { return s.slice(0, 7); }
    function monthCal(pane, items, typeOf, rowFn, emptyText) {
      var byDay = {};
      items.forEach(function (it) { (byDay[it.date] = byDay[it.date] || []).push(it); });
      var days = Object.keys(byDay).sort();
      var minM = ym(days.length ? (days[0] < d.today ? days[0] : d.today) : d.today);
      var maxM = ym(days.length ? (days[days.length - 1] > d.today ? days[days.length - 1] : d.today) : d.today);
      var sel = byDay[d.today] ? d.today : (days.filter(function (x) { return x >= d.today; })[0] || days[days.length - 1] || d.today);
      var month = ym(sel);
      var wrap = el("div", "calm");
      var head = el("div", "calm-head");
      var prev = el("button", "calm-nav", "‹"); prev.type = "button"; prev.setAttribute("aria-label", "Föregående månad");
      var next = el("button", "calm-nav", "›"); next.type = "button"; next.setAttribute("aria-label", "Nästa månad");
      var title = el("h2", "calm-title");
      head.appendChild(prev); head.appendChild(title); head.appendChild(next);
      wrap.appendChild(head);
      var gridEl = el("div", "calm-grid"); wrap.appendChild(gridEl);
      var legend = el("div", "calm-legend");
      var types = {}; items.forEach(function (it) { types[typeOf(it)] = 1; });
      if (types.film) { var l1 = el("span"); l1.appendChild(el("i", "calm-dot is-film")); l1.appendChild(document.createTextNode("Film")); legend.appendChild(l1); }
      if (types.tv) { var l2 = el("span"); l2.appendChild(el("i", "calm-dot is-tv")); l2.appendChild(document.createTextNode("Serie")); legend.appendChild(l2); }
      if (types.night) { var l3 = el("span"); l3.appendChild(el("i", "calm-dot is-night")); l3.appendChild(document.createTextNode("Filmkväll")); legend.appendChild(l3); }
      legend.appendChild(el("span", "calm-hint", "Tryck på en dag för att se vad som släpps"));
      wrap.appendChild(legend);
      pane.appendChild(wrap);
      var dayBox = el("section", "calm-day"); pane.appendChild(dayBox);
      function iso(y, m, dd) { return y + "-" + String(m + 1).padStart(2, "0") + "-" + String(dd).padStart(2, "0"); }
      function paint() {
        var y = +month.slice(0, 4), m = +month.slice(5, 7) - 1;
        title.textContent = MONTHS[m].charAt(0).toUpperCase() + MONTHS[m].slice(1) + " " + y;
        prev.disabled = month <= minM; next.disabled = month >= maxM;
        gridEl.innerHTML = "";
        ["Mån", "Tis", "Ons", "Tor", "Fre", "Lör", "Sön"].forEach(function (w, i) { gridEl.appendChild(el("div", "calm-wd" + (i === 6 ? " is-sun" : ""), w)); });
        var first = new Date(y, m, 1), lead = (first.getDay() + 6) % 7, n = new Date(y, m + 1, 0).getDate();
        for (var i = 0; i < lead; i++) gridEl.appendChild(el("div", "calm-cell is-blank"));
        for (var dd = 1; dd <= n; dd++) {
          var k = iso(y, m, dd), its = byDay[k] || [];
          var c = el("button", "calm-cell" + (its.length ? " has" : "") + (k === d.today ? " is-today" : "") + (k === sel ? " is-sel" : "") + (k < d.today ? " is-past" : "") + ((lead + dd - 1) % 7 === 6 ? " is-sun" : ""));
          c.type = "button";
          c.appendChild(el("b", null, String(dd)));
          var dots = el("span", "calm-dots");
          var hasF = its.some(function (x) { return typeOf(x) === "film"; }), hasT = its.some(function (x) { return typeOf(x) === "tv"; });
          if (hasF) dots.appendChild(el("i", "calm-dot is-film"));
          if (hasT) dots.appendChild(el("i", "calm-dot is-tv"));
          if (its.some(function (x) { return typeOf(x) === "night"; })) dots.appendChild(el("i", "calm-dot is-night"));
          c.appendChild(dots);
          c.setAttribute("aria-label", dd + " " + MONTHS[m] + (its.length ? ": " + its.length + (its.length === 1 ? " släpp" : " släpp") : ""));
          (function (key) { c.addEventListener("click", function () { sel = key; paint(); showDay(); }); })(k);
          gridEl.appendChild(c);
        }
      }
      function showDay() {
        dayBox.innerHTML = "";
        var dt = new Date(sel + "T12:00:00");
        var h = el("div", "calm-dayhead");
        h.appendChild(el("h2", null, dt.getDate() + " " + MONTHS[dt.getMonth()]));
        h.appendChild(el("span", "small", dt.toLocaleDateString("sv-SE", { weekday: "long" }) + (sel === d.today ? " · i dag" : "")));
        dayBox.appendChild(h);
        var its = byDay[sel] || [];
        if (!its.length) { dayBox.appendChild(el("p", "st-empty", items.length ? "Inget släpps den här dagen." : emptyText)); return; }
        var ul = el("ul", "cal-list");
        its.forEach(function (it) { ul.appendChild(rowFn(it)); });
        dayBox.appendChild(ul);
      }
      prev.addEventListener("click", function () { var y = +month.slice(0, 4), m = +month.slice(5, 7) - 1; var dt = new Date(y, m - 1, 1); month = dt.getFullYear() + "-" + String(dt.getMonth() + 1).padStart(2, "0"); paint(); });
      next.addEventListener("click", function () { var y = +month.slice(0, 4), m = +month.slice(5, 7) - 1; var dt = new Date(y, m + 1, 1); month = dt.getFullYear() + "-" + String(dt.getMonth() + 1).padStart(2, "0"); paint(); });
      paint(); showDay();
    }

    // Mina (inklusive inbokade filmkvällar)
    var P = panes.mina;
    var mineEvents = (d.nights || []).concat(d.events).sort(function (a, b) { return a.date < b.date ? -1 : a.date > b.date ? 1 : (a.kind === "night" ? -1 : b.kind === "night" ? 1 : 0); });
    monthCal(P, mineEvents, function (ev) { return ev.kind === "night" ? "night" : ev.kind === "episode" ? "tv" : "film"; }, eventRow,
      "Inget i kalendern än. Lägg serier och filmer på din bevakningslista – eller titta på en serie – så dyker nya avsnitt och releaser upp här.");
    if (d.waiting.length) {
      var ws = el("section", "cal-wait");
      ws.appendChild(el("h2", "rec-h", "Väntar på digital release"));
      ws.appendChild(el("p", "small", "Filmer på din bevakningslista som inte går att få digitalt än." + (d.can_auto ? " Slå på automatisk önskan så önskas filmen åt dig samma dag som den släpps." : "")));
      var wl = el("ul", "cal-list");
      d.waiting.forEach(function (w) {
        var li = el("li", "cal-ev");
        li.appendChild(calPoster(w.poster));
        var txt = el("div", "cal-txt");
        txt.appendChild(titleLink(w));
        var bits = [];
        if (w.theatrical) bits.push((w.theatrical > d.today ? "Bio " : "På bio sedan ") + calShort(w.theatrical));
        bits.push(w.digital ? "Digitalt " + calShort(w.digital) : "Digitalt datum inte satt än");
        txt.appendChild(el("span", "cal-lab", bits.join(" · ")));
        li.appendChild(txt);
        var ab = autoBtn(w); if (ab) li.appendChild(ab);
        wl.appendChild(li);
      });
      ws.appendChild(wl); P.appendChild(ws);
    }

    // Kommande filmer / serier
    panes.filmer.appendChild(el("p", "small cal-note", "Biopremiärer i Sverige. Bevaka en film så ser du under Mina när den släpps digitalt."));
    monthCal(panes.filmer, d.upcoming.movies, function () { return "film"; }, upcomingRow("movie"), "Inga kommande filmer hittades just nu.");
    panes.serier.appendChild(el("p", "small cal-note", "Nya serier som har premiär de närmaste månaderna. Bevaka en serie så hamnar avsnitten under Mina."));
    monthCal(panes.serier, d.upcoming.tv, function () { return "tv"; }, upcomingRow("tv"), "Inga kommande serier hittades just nu.");
  }

  /* Rad med förslag överst på Plex-sidan */
  async function forYouRow(container) {
    var d;
    try { d = await api("/api/local/for-dig?compact=1"); } catch (e) { return; }
    var items = (d.sections.plex_movies || []).concat(d.sections.plex_tv || []);
    items.sort(function (a, b) { return (b.reason ? 1 : 0) - (a.reason ? 1 : 0); });
    if (d.cold) items = d.sections.popular || [];
    if (!items.length) return;
    var sec = el("section", "rec-row");
    var h = el("div", "rec-rowhead");
    h.appendChild(el("h2", "rec-h", d.cold ? "Populärt på Filmkväll" : "För dig"));
    var more = el("a", "rec-more", "Visa alla ›"); more.href = "/discover";
    more.addEventListener("click", function (e) { e.preventDefault(); go("/discover"); });
    h.appendChild(more); sec.appendChild(h);
    var ul = el("ul", "rec-strip");
    items.slice(0, 14).forEach(function (it) { ul.appendChild(recCard(it, null)); });
    sec.appendChild(ul);
    var prev = container.querySelector(".rec-row"); if (prev) prev.remove();
    container.insertBefore(sec, container.firstChild);
  }


  /* ---------- Slumpa: film, serie eller lista (som Randomizer) ---------- */
  function slumpaView(root) {
    root.classList.add("fd-narrow");
    document.title = "Slumpa | Filmkväll";
    root.appendChild(el("h1", null, "Slumpa"));
    root.appendChild(el("p", "lead", "Låt slumpen välja åt dig."));
    var grid = el("div", "sl-grid");
    [["movie", "🎬", "Slumpa film", "En slumpad film"], ["tv", "📺", "Slumpa serie", "En slumpad tv-serie"],
     ["list", "📋", "Slumpa lista", "En slumpad filmlista"]].forEach(function (k) {
      var b = el("button", "sl-card"); b.type = "button";
      b.appendChild(el("span", "sl-ic", k[1]));
      var t = el("span", "sl-txt"); t.appendChild(el("strong", null, k[2])); t.appendChild(el("span", "small", k[3])); b.appendChild(t);
      b.addEventListener("click", function () {
        if (!window.fdRandomGo) return;
        grid.querySelectorAll(".sl-card").forEach(function (x) { x.disabled = true; });
        b.classList.add("busy");
        Promise.resolve(window.fdRandomGo(k[0])).finally(function () {
          grid.querySelectorAll(".sl-card").forEach(function (x) { x.disabled = false; }); b.classList.remove("busy");
        });
      });
      grid.appendChild(b);
    });
    root.appendChild(grid);
  }

  /* ---------- Nytt (torrentflödet, behörigheten torrent) ---------- */
  async function torrentView(root) {
    document.title = "Torrents | Filmkväll";
    root.appendChild(el("h1", null, "Torrents"));
    root.appendChild(el("p", "lead", "Det senaste från flödena. Ladda ner skickar till qBittorrent – sedan lägger Radarr (filmer) eller Sonarr (serier) in det i Plex när det är klart."));
    var bar = el("div", "tr-bar");
    var q = el("input", "tr-q"); q.type = "search"; q.placeholder = "Sök i flödet"; q.setAttribute("aria-label", "Sök i flödet");
    bar.appendChild(q);
    var kinds = el("div", "tr-kinds"); var kind = "all";
    [["all", "Alla"], ["movie", "Filmer"], ["tv", "Serier"]].forEach(function (k) {
      var b = el("button", "btn small-btn tr-kind" + (k[0] === kind ? " on" : ""), k[1]); b.type = "button";
      b.addEventListener("click", function () { kind = k[0]; kinds.querySelectorAll(".tr-kind").forEach(function (x) { x.classList.toggle("on", x === b); }); render(); });
      kinds.appendChild(b);
    });
    bar.appendChild(kinds);
    // Filter (tratt): årtal då filmen eller serien släpptes. Sparas i webbläsaren.
    var yf = { from: "", to: "" };
    try { var sv = JSON.parse(localStorage.getItem("tr-years") || "{}"); yf.from = sv.from || ""; yf.to = sv.to || ""; } catch (e) {}
    var fbtn = el("button", "tr-fbtn"); fbtn.type = "button"; fbtn.title = "Filter"; fbtn.setAttribute("aria-label", "Filter");
    fbtn.setAttribute("aria-expanded", "false");
    fbtn.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="M4 5h16l-6.2 7.4V18l-3.6 1.8v-7.4z"/></svg>';
    bar.appendChild(fbtn);
    var upd = el("button", "btn small-btn", "Uppdatera"); upd.type = "button"; bar.appendChild(upd);
    root.appendChild(bar);
    var fpanel = el("div", "tr-fpanel"); fpanel.hidden = true;
    var fFrom = el("select", "tr-fsel"), fTo = el("select", "tr-fsel");
    fFrom.setAttribute("aria-label", "Från år"); fTo.setAttribute("aria-label", "Till år");
    var fl1 = el("label", "tr-flab"); fl1.appendChild(el("span", null, "Från år")); fl1.appendChild(fFrom);
    var fl2 = el("label", "tr-flab"); fl2.appendChild(el("span", null, "Till år")); fl2.appendChild(fTo);
    var fclear = el("button", "btn small-btn", "Rensa"); fclear.type = "button";
    var fhead = el("div", "tr-fhead", "Årtal (när filmen eller serien släpptes)");
    var frow = el("div", "tr-frow"); [fl1, fl2, fclear].forEach(function (n) { frow.appendChild(n); });
    fpanel.appendChild(fhead); fpanel.appendChild(frow);
    // Källa: vilket flöde inlägget kommer från (t.ex. SuperBits eller TorrentDay). Sparas i webbläsaren.
    var src = "";
    try { src = localStorage.getItem("tr-src") || ""; } catch (e) {}
    var shead = el("div", "tr-fhead tr-fhead2", "Källa");
    var srow = el("div", "tr-frow tr-srcs");
    fpanel.appendChild(shead); fpanel.appendChild(srow);
    root.appendChild(fpanel);
    function sources() {
      var seen = {}, out = [];
      (DATA && DATA.items || []).forEach(function (it) { srcOf(it).forEach(function (x) { if (x && !seen[x]) { seen[x] = 1; out.push(x); } }); });
      return out.sort(function (a, b) { return a.localeCompare(b, "sv"); });
    }
    function fillSources() {
      var list3 = sources();
      if (src && list3.indexOf(src) < 0) list3.push(src);
      srow.innerHTML = "";
      [["", "Alla"]].concat(list3.map(function (x) { return [x, x]; })).forEach(function (o) {
        var b = el("button", "btn small-btn tr-kind" + (o[0] === src ? " on" : ""), o[1]); b.type = "button";
        b.addEventListener("click", function () {
          src = o[0];
          try { localStorage.setItem("tr-src", src); } catch (e) {}
          srow.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); });
          paintF(); render();
        });
        srow.appendChild(b);
      });
      shead.hidden = srow.hidden = list3.length < 2 && !src;
    }
    function srcOf(it) { return it.sources && it.sources.length ? it.sources : (it.source ? [it.source] : []); }
    function paintF() { fbtn.classList.toggle("on", !!(yf.from || yf.to || src)); }
    function fillYears() {
      var now = new Date().getFullYear(), ys = {};
      (DATA && DATA.items || []).forEach(function (it) { if (it.year) ys[it.year] = 1; });
      var lo = Math.min.apply(null, [now - 30].concat(Object.keys(ys).map(Number)));
      for (var y = now; y >= lo; y--) ys[y] = 1;
      var list2 = Object.keys(ys).map(Number).sort(function (a, b) { return b - a; });
      [[fFrom, yf.from], [fTo, yf.to]].forEach(function (p) {
        p[0].innerHTML = "";
        p[0].appendChild(el("option", null, "Alla")).value = "";
        list2.forEach(function (y) { var o = el("option", null, String(y)); o.value = String(y); p[0].appendChild(o); });
        p[0].value = p[1] ? String(p[1]) : "";
      });
    }
    function yearsChanged() {
      yf.from = fFrom.value; yf.to = fTo.value;
      if (yf.from && yf.to && +yf.from > +yf.to) { var t = yf.from; yf.from = yf.to; yf.to = t; fFrom.value = yf.from; fTo.value = yf.to; }
      try { localStorage.setItem("tr-years", JSON.stringify(yf)); } catch (e) {}
      paintF();
      render();
    }
    fFrom.addEventListener("change", yearsChanged); fTo.addEventListener("change", yearsChanged);
    fclear.addEventListener("click", function () {
      fFrom.value = ""; fTo.value = ""; src = "";
      try { localStorage.setItem("tr-src", ""); } catch (e) {}
      fillSources(); yearsChanged();
    });
    fbtn.addEventListener("click", function () {
      fpanel.hidden = !fpanel.hidden; fbtn.setAttribute("aria-expanded", fpanel.hidden ? "false" : "true");
      if (!fpanel.hidden) { fillYears(); fillSources(); }
    });
    paintF();
    var note = el("div", "tr-note"); root.appendChild(note);
    var list = el("ul", "tr-list"); root.appendChild(list);
    var DATA = null, lookTries = 0;

    function size(n) {
      if (!n) return null;
      var u = ["B", "kB", "MB", "GB", "TB"], i = 0;
      while (n >= 1000 && i < u.length - 1) { n /= 1000; i++; }
      return (n >= 10 || i < 2 ? Math.round(n) : n.toFixed(1).replace(".", ",")) + " " + u[i];
    }
    function ago(ts) {
      if (!ts) return null;
      var s = Math.max(0, Date.now() / 1000 - ts);
      if (s < 3600) return "för " + Math.max(1, Math.round(s / 60)) + " min sedan";
      if (s < 86400) return "för " + Math.round(s / 3600) + " tim sedan";
      if (s < 86400 * 14) return "för " + Math.round(s / 86400) + (Math.round(s / 86400) === 1 ? " dag" : " dagar") + " sedan";
      return fmtTime(ts);
    }
    function epText(it) {
      if (it.kind !== "tv") return null;
      if (it.season != null && it.episode != null) return "S" + String(it.season).padStart(2, "0") + "E" + String(it.episode).padStart(2, "0");
      if (it.season != null) return "Säsong " + it.season;
      return null;
    }
    function grabBox(it, box) {
      box.innerHTML = "";
      var g = it.grab;
      if (g && (g.status === "sent" || g.status === "done")) {
        box.appendChild(el("span", "tr-done", "✓ Skickad" + (g.by ? (g.by === "du" ? " av dig" : " av " + g.by) : "")));
        if (g.detail) box.appendChild(el("span", "small tr-detail", g.detail));
        var sl = el("a", "small tr-status-link", "Följ status under Önskemål →"); sl.href = "/requests?scope=torrents";
        box.appendChild(sl);
        return true;
      }
      if (g && g.status === "failed" && g.detail) box.appendChild(el("span", "small error tr-detail", g.detail));
      return false;
    }
    function row(it) {
      var li = el("li", "tr-item");
      var pic = el("div", "tr-pic");
      if (it.poster_url) { var img = el("img"); img.alt = ""; img.loading = "lazy"; img.src = it.poster_url; pic.appendChild(img); }
      else pic.appendChild(el("span", "tr-ph", it.kind === "tv" ? "📺" : "🎬"));
      li.appendChild(pic);
      var body = el("div", "tr-body");
      var h = el("div", "tr-title");
      if (it.url) { var a = el("a", null, it.name); a.href = it.url; h.appendChild(a); } else h.appendChild(el("strong", null, it.name));
      if (it.year) h.appendChild(el("span", "tr-year", " (" + it.year + ")"));
      var ep = epText(it); if (ep) h.appendChild(el("span", "tr-ep", ep));
      if (it.in_plex) h.appendChild(el("span", "tr-plex", "Finns i Plex"));
      body.appendChild(h);
      body.appendChild(el("div", "tr-raw", it.raw));
      body.appendChild(el("div", "tr-meta", [it.kind === "tv" ? "Serie" : "Film", it.quality, size(it.size),
        it.seeders != null ? "▲ " + it.seeders : null, ago(src && it.source_at && it.source_at[src] ? it.source_at[src] : it.at),
        (src && srcOf(it).indexOf(src) >= 0 ? [src] : srcOf(it)).join(" + ")].filter(Boolean).join(" · ")));
      var st = el("div", "tr-state"); body.appendChild(st);
      li.appendChild(body);
      var acts = el("div", "tr-acts");
      var dl = el("button", "btn small-btn primary tr-dl", "⬇ Ladda ner"); dl.type = "button";
      var im = el("a", "btn small-btn tr-imdb", "IMDb ↗"); im.href = it.imdb_url; im.target = "_blank"; im.rel = "noopener noreferrer";
      im.title = it.imdb_exact ? "Visa på IMDb" : "Sök på IMDb";
      acts.appendChild(dl); acts.appendChild(im);
      li.appendChild(acts);
      function paint() { var done = grabBox(it, st); dl.hidden = done; dl.textContent = it.grab && it.grab.status === "failed" ? "⬇ Försök igen" : "⬇ Ladda ner"; }
      paint();
      dl.addEventListener("click", async function () {
        if (it.in_plex && !confirm(it.name + " finns redan i Plex. Ladda ner ändå?")) return;
        dl.disabled = true; dl.textContent = "Skickar …";
        st.innerHTML = ""; st.appendChild(el("span", "small", "Skickar till qBittorrent och " + (it.kind === "tv" ? "Sonarr" : "Radarr") + " …"));
        try {
          var r = await api("/api/local/torrents/" + it.id + "/download", { method: "POST", body: "{}" });
          it.grab = { status: "sent", by: "du", detail: r.detail };
        } catch (er) {
          if (er.message === "401") return;
          it.grab = { status: "failed", detail: er.message };
        }
        dl.disabled = false; paint();
      });
      return li;
    }
    function render() {
      list.innerHTML = "";
      if (!DATA) return;
      var words = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      var shown = DATA.items.filter(function (it) {
        if (kind !== "all" && it.kind !== kind) return false;
        if (src && srcOf(it).indexOf(src) < 0) return false;
        if ((yf.from || yf.to) && (!it.year || (yf.from && it.year < +yf.from) || (yf.to && it.year > +yf.to))) return false;
        var hay = (it.name + " " + it.raw).toLowerCase();
        return words.every(function (w) { return hay.indexOf(w) >= 0; });
      });
      if (!shown.length) list.appendChild(el("li", "tr-empty", DATA.items.length ? "Inget i flödet matchar." + (src ? " Bara " + src + " visas (ändra under Filter)." : "") + (yf.from || yf.to ? " Inlägg utan känt årtal visas inte när årtalsfiltret är på." : "") : "Flödet är tomt just nu."));
      if (src) shown.sort(function (a, b) { return ((b.source_at || {})[src] || b.at || 0) - ((a.source_at || {})[src] || a.at || 0); });
      shown.slice(0, 300).forEach(function (it) { list.appendChild(row(it)); });
    }
    async function load(force) {
      upd.disabled = true; note.innerHTML = "";
      if (!DATA) list.appendChild(el("li", "tr-empty", "Hämtar flödet …"));
      try {
        DATA = await api("/api/local/torrents" + (force ? "?refresh=1" : ""));
      } catch (er) {
        upd.disabled = false;
        if (er.message === "401") return;
        list.innerHTML = ""; note.appendChild(el("p", "msg error", er.message)); return;
      }
      upd.disabled = false;
      if (!DATA.configured) {
        list.innerHTML = "";
        note.appendChild(el("p", "msg", "Inga flöden är inställda än. Administratören lägger till TORRENT_RSS_URL och TORRENT_RSS2_URL i containerns inställningar."));
        return;
      }
      if (!DATA.qbittorrent) note.appendChild(el("p", "msg error", "qBittorrent är inte inställt – Ladda ner fungerar inte förrän det är gjort."));
      (DATA.errors || []).forEach(function (t) { note.appendChild(el("p", "msg error", t)); });
      render();
      if (DATA.looking_up && lookTries < 6 && document.body.contains(root)) {
        lookTries++;
        setTimeout(function () { if (document.body.contains(root)) load(false); }, 8000);
      }
    }
    q.addEventListener("input", render);
    upd.addEventListener("click", function () { load(true); });
    await load(false);
  }

  /* ---------- Detaljvy för film och serie (ersätter originalets filmsida) ---------- */
  var DV_GENRE = { "Action": "Action", "Adventure": "Äventyr", "Animation": "Animerat", "Comedy": "Komedi", "Crime": "Kriminal",
    "Documentary": "Dokumentär", "Drama": "Drama", "Family": "Familj", "Fantasy": "Fantasy", "History": "Historia", "Horror": "Skräck",
    "Music": "Musik", "Mystery": "Mysterium", "Romance": "Romantik", "Science Fiction": "Science fiction", "Thriller": "Thriller",
    "War": "Krig", "Western": "Western", "TV Movie": "TV-film", "Action & Adventure": "Action & äventyr", "Kids": "Barn",
    "News": "Nyheter", "Reality": "Reality", "Sci-Fi & Fantasy": "Sci-fi & fantasy", "Soap": "Såpa", "Talk": "Talkshow",
    "War & Politics": "Krig & politik" };
  function dvMoney(n) { return n ? (n >= 1e9 ? (n / 1e9).toLocaleString("sv-SE", { maximumFractionDigits: 1 }) + " md USD" : Math.round(n / 1e6) + " mn USD") : null; }
  function dvRuntime(min) { if (!min) return null; var h = Math.floor(min / 60), m = min % 60; return h ? h + " h" + (m ? " " + m + " min" : "") : m + " min"; }
  function dvCard(title, icon, sub) {
    var c = el("section", "dv-card");
    var h = el("h3"); h.appendChild(el("i", null, icon)); h.appendChild(document.createTextNode(title)); c.appendChild(h);
    if (sub) c.appendChild(el("div", "dv-sub", sub));
    return c;
  }
  function dvPerson(name, role) {
    return "/" + (role || "actors") + "/" + encodeURIComponent(name) + "/movies";
  }

  async function detailView(root, mid) {
    root.classList.add("fd-dv");
    var loading = el("p", "msg", "Hämtar …"); root.appendChild(loading);
    var d = await api("/api/v1/movies/" + mid);
    root.innerHTML = "";
    var isTv = d.media_type === "tv";
    document.title = d.title + (d.year ? " (" + d.year + ")" : "") + " · Filmkväll";

    /* --- banner --- */
    var hero = el("div", "dv-hero");
    var bg = el("div", "dv-bg"); if (d.backdrop_url) bg.style.backgroundImage = "url(" + JSON.stringify(d.backdrop_url) + ")"; hero.appendChild(bg);
    var hin = el("div", "dv-hin");
    var pw = el("div", "dv-poster");
    if (d.poster_url) { var img = el("img"); img.src = d.poster_url; img.alt = ""; pw.appendChild(img); }
    var seenB = el("button", "dv-pbtn dv-seen" + (d.watched ? " on" : ""), "👁"); seenB.type = "button";
    var wlB = el("button", "dv-pbtn dv-wl" + (d.in_watchlist ? " on" : ""), "🔖"); wlB.type = "button";
    var seenC = null, wlC = null;   // samma knappar som chips bredvid Dela (visas i mobilvyn)
    function pTitles() {
      seenB.title = d.watched ? "Sedd – tryck för att ta bort" : "Markera som sedd"; wlB.title = d.in_watchlist ? "På din bevakningslista – tryck för att ta bort" : "Lägg på bevakningslistan";
      seenB.setAttribute("aria-label", seenB.title); wlB.setAttribute("aria-label", wlB.title);
      seenB.classList.toggle("on", !!d.watched); wlB.classList.toggle("on", !!d.in_watchlist);
      if (seenC) { seenC.textContent = d.watched ? "👁 Sedd ✓" : "👁 Sedd"; seenC.title = seenB.title; seenC.classList.toggle("on", !!d.watched); }
      if (wlC) { wlC.textContent = d.in_watchlist ? "🔖 Sparad ✓" : "🔖 Spara"; wlC.title = wlB.title; wlC.classList.toggle("on", !!d.in_watchlist); }
    }
    pTitles();
    async function toggleSeen(btn) {
      btn.disabled = true;
      try { await api("/api/v1/me/watched/" + mid, { method: d.watched ? "DELETE" : "POST" }); d.watched = !d.watched; pTitles(); }
      catch (e) { alert(e.message); }
      btn.disabled = false;
    }
    async function toggleWl(btn) {
      btn.disabled = true;
      try {
        if (d.in_watchlist) await api("/api/v1/user-lists/me/watchlist/movies/" + mid, { method: "DELETE" });
        else await api("/api/v1/user-lists/me/watchlist/movies", { method: "POST", body: JSON.stringify({ movie_id: mid }) });
        d.in_watchlist = !d.in_watchlist; pTitles();
      } catch (e) { alert(e.message); }
      btn.disabled = false;
    }
    seenB.addEventListener("click", function () { toggleSeen(seenB); });
    wlB.addEventListener("click", function () { toggleWl(wlB); });
    pw.appendChild(seenB); pw.appendChild(wlB);
    hin.appendChild(pw);

    var info = el("div", "dv-info");
    var h1 = el("h1", null, d.title + " ");
    if (d.year) h1.appendChild(el("span", null, "(" + d.year + ")"));
    info.appendChild(h1);
    if (d.original_title && d.original_title !== d.title) info.appendChild(el("div", "dv-orig", d.original_title));
    if (d.tagline) info.appendChild(el("div", "dv-tag", d.tagline));
    var meta = el("div", "dv-meta");
    var plexPill = el("span", "dv-pill dv-pill-wait", "…"); meta.appendChild(plexPill);
    meta.appendChild(el("span", null, isTv ? "Serie" : "Film"));
    var cert = el("span", "dv-pill dv-cert"); cert.hidden = true; meta.appendChild(cert);
    if (!isTv && d.runtime) meta.appendChild(el("span", null, "◷ " + dvRuntime(d.runtime)));
    if (d.rating) { var r1 = el("span"); r1.appendChild(el("b", "dv-star", "★ " + String(d.rating).replace(".", ","))); r1.appendChild(document.createTextNode(" TMDB")); meta.appendChild(r1); }
    var imdbM = el("span"); imdbM.hidden = true; meta.appendChild(imdbM);
    if (d.genres && d.genres.length) meta.appendChild(el("span", null, d.genres.map(function (g) { return DV_GENRE[g] || g; }).join(", ")));
    info.appendChild(meta);
    // Plex-knapparna, önska, rapportera, listor m.m. ritas av fd-local.js i den här platsen
    var slot = el("div", "fd-dv-slot"); slot.appendChild(el("span", "dv-sub", "Kollar Plex …"));
    info.appendChild(slot);
    hin.appendChild(info); hero.appendChild(hin);
    root.appendChild(hero);

    /* --- två kolumner --- */
    var grid = el("div", "dv-grid"), left = el("div", "dv-col"), right = el("div", "dv-col");
    grid.appendChild(left); grid.appendChild(right); root.appendChild(grid);

    // Beskrivning + Mitt betyg
    var about = el("section", "dv-card");
    if (d.plot) about.appendChild(el("p", "dv-ov", d.plot));
    var rate = el("div", "dv-rate");
    rate.appendChild(el("b", null, "Mitt betyg"));
    var stars = el("div", "dv-stars"); stars.setAttribute("role", "radiogroup"); stars.setAttribute("aria-label", "Mitt betyg");
    var rv = el("span", "dv-rv");
    function paintStars(v) {
      Array.prototype.forEach.call(stars.children, function (b, i) { b.classList.toggle("on", i < v); b.setAttribute("aria-checked", String(i + 1 === v)); });
      rv.textContent = d.my_rating ? d.my_rating + "/10" : "";
    }
    for (var i = 1; i <= 10; i++) (function (n) {
      var b = el("button", null, "★"); b.type = "button"; b.setAttribute("role", "radio"); b.setAttribute("aria-label", n + " av 10");
      b.addEventListener("mouseenter", function () { paintStars(n); });
      b.addEventListener("click", async function () {
        try {
          if (d.my_rating === n) { await api("/api/v1/me/ratings/" + mid, { method: "DELETE" }); d.my_rating = null; }
          else { await api("/api/v1/me/ratings", { method: "PUT", body: JSON.stringify({ movie_id: mid, rating: n }) }); d.my_rating = n; d.watched = true; seenB.classList.add("on"); pTitles(); }
        } catch (e) { alert(e.message); }
        paintStars(d.my_rating || 0);
      });
      stars.appendChild(b);
    })(i);
    stars.addEventListener("mouseleave", function () { paintStars(d.my_rating || 0); });
    rate.appendChild(stars); rate.appendChild(rv); paintStars(d.my_rating || 0);
    about.appendChild(rate);
    left.appendChild(about);

    // Säsonger (serier, från Plex) – fylls när Plex-uppgifterna kommit
    var seasonsCard = dvCard("Säsonger", "▤"); seasonsCard.hidden = true; left.appendChild(seasonsCard);

    // Rollista
    var cast = (d.cast || []).slice(0, 14);
    if (cast.length) {
      var cc = dvCard("Rollista", "☺");
      var row = el("div", "dv-cast");
      cast.forEach(function (c) {
        var a = el("a", "dv-person"); a.href = dvPerson(c.name, "actors");
        var ph = el("span", "dv-face"); if (c.photo_url) { var im = el("img"); im.src = c.photo_url; im.alt = ""; im.loading = "lazy"; ph.appendChild(im); } else ph.textContent = (c.name || "?").charAt(0);
        a.appendChild(ph); a.appendChild(el("span", "dv-pn", c.name));
        if (c.character) a.appendChild(el("small", null, c.character));
        row.appendChild(a);
      });
      cc.appendChild(row); left.appendChild(cc);
    }

    // Liknande
    var simCard = dvCard("Du kanske också gillar", "◎"); simCard.id = "dv-similar"; simCard.hidden = true; left.appendChild(simCard);
    api("/api/v1/movies/" + mid + "/similar?limit=18").then(function (s) {
      var list = (s && s.movies) || [];
      if (!list.length) return;
      var r = el("div", "dv-posters");
      list.forEach(function (m) {
        var a = el("a", "dv-sim"); a.href = "/movies/" + m.id; a.title = m.title + (m.year ? " (" + m.year + ")" : "");
        if (m.poster_url) { var im = el("img"); im.src = m.poster_url; im.alt = ""; im.loading = "lazy"; a.appendChild(im); }
        else a.appendChild(el("span", "dv-noimg", m.title));
        if (m.on_plex) a.appendChild(el("span", "dv-onplex", "Plex"));
        a.appendChild(el("span", "dv-simt", m.title));
        r.appendChild(a);
      });
      simCard.appendChild(r); simCard.hidden = false;
    }).catch(function () {});

    // Höger: I Plex (fylls senare), Detaljer, Teman
    var plexCard = dvCard("I Plex", "▶"); plexCard.hidden = true; right.appendChild(plexCard);
    var det = dvCard("Detaljer", "ℹ");
    var kv = el("div", "dv-kv");
    function kvRow(label, value, role) {
      if (!value || (Array.isArray(value) && !value.length)) return;
      kv.appendChild(el("span", null, label));
      var v = el("span");
      if (Array.isArray(value) && role) value.forEach(function (n, i) { if (i) v.appendChild(document.createTextNode(", ")); var a = el("a", null, n); a.href = dvPerson(n, role); v.appendChild(a); });
      else v.textContent = Array.isArray(value) ? value.join(", ") : value;
      kv.appendChild(v);
    }
    kvRow(isTv ? "Skapad av" : "Regi", d.directors, "directors");
    kvRow("Manus", (d.writers || []).slice(0, 4), "writers");
    kvRow("Musik", d.composers, "composers");
    kvRow("Foto", d.cinematographer);
    kvRow(isTv ? "Premiär" : "Premiär", d.release_date ? fmtDate(d.release_date) : null);
    kvRow("Språk", d.original_language);
    kvRow("Land", d.countries);
    kvRow("Budget", dvMoney(d.budget));
    kvRow("Intäkter", dvMoney(d.box_office));
    if (d.award_badges && d.award_badges.length) kvRow("Priser", d.award_badges.map(function (b) { return b.event_name + ": " + b.label; }).join(" · "));
    det.appendChild(kv); right.appendChild(det);
    if (d.franchise_films && d.franchise_films.length > 1) {
      var fc = dvCard("Del av " + (d.franchise_name || "en filmserie"), "◫", "Del " + d.franchise_position + " av " + d.franchise_films.length);
      var fl = el("div", "dv-flist");
      d.franchise_films.forEach(function (f) {
        var a = el("a", f.id === d.id ? "on" : null, f.title + (f.year ? " (" + f.year + ")" : "")); a.href = "/movies/" + f.id;
        if (f.on_plex) a.appendChild(el("span", "dv-dot"));
        fl.appendChild(a);
      });
      fc.appendChild(fl); right.appendChild(fc);
    }
    if (d.keywords && d.keywords.length) {
      var tc = dvCard("Teman", "#");
      var tags = el("div", "dv-tags");
      d.keywords.slice(0, 18).forEach(function (k) {
        var a = el("a", null, k); a.href = "/movies?keywords=" + encodeURIComponent(k); a.title = "Fler titlar med " + k; tags.appendChild(a);
      });
      tc.appendChild(tags); right.appendChild(tc);
    }

    /* --- knappar som inte kommer från Plex-rutan: trailer, liknande, dela --- */
    window.fdDvDecorate = function (box, st) {
      if (!box.closest(".fd-dv") || box.closest(".fd-dv") !== root) return;
      var first = box.querySelector(".fd-plex-btn, .fd-addlist-open, .fd-report-link");
      if (d.trailer_youtube_key && d.trailer_youtube_key !== "no_trailer") {
        var tb = el("button", "fd-plex-btn dv-trailer", "▷ Trailer"); tb.type = "button";
        tb.addEventListener("click", function () { dvTrailer(d.trailer_youtube_key, d.title); });
        box.insertBefore(tb, box.querySelector(".fd-plex-badge, .fd-plex-note, .fd-ext-link, .fd-cmp-link, .fd-plink-open") || null);
      }
      var sim = el("a", "fd-plex-link dv-simlink", "◎ Liknande"); sim.href = "#dv-similar";
      sim.addEventListener("click", function (e) { e.preventDefault(); var t = document.getElementById("dv-similar"); if (t && !t.hidden) t.scrollIntoView({ behavior: "smooth", block: "start" }); });
      box.appendChild(sim);
      var sh = el("button", "fd-plex-link dv-share", "⧉ Dela"); sh.type = "button";
      sh.addEventListener("click", async function () {
        var url = location.origin + "/movies/" + mid;
        try { if (navigator.share) await navigator.share({ title: d.title, url: url }); else { await navigator.clipboard.writeText(url); sh.textContent = "✓ Länk kopierad"; setTimeout(function () { sh.textContent = "⧉ Dela"; }, 2500); } } catch (e) {}
      });
      box.appendChild(sh);
      seenC = el("button", "fd-plex-link dv-mchip dv-mseen", ""); seenC.type = "button";
      wlC = el("button", "fd-plex-link dv-mchip dv-mwl", ""); wlC.type = "button";
      seenC.addEventListener("click", function () { toggleSeen(seenC); });
      wlC.addEventListener("click", function () { toggleWl(wlC); });
      box.appendChild(seenC); box.appendChild(wlC); pTitles();
      void first;
      plexStatus(st);
    };

    var plexLoaded = null;
    function plexStatus(st) {
      plexPill.className = "dv-pill " + (st.on_plex ? "dv-ok" : "dv-no");
      plexPill.textContent = st.on_plex ? "FINNS I PLEX" : "INTE I PLEX";
      var imdb = (st.links || []).filter(function (l) { return l.site === "imdb" && l.rating; })[0];
      if (imdb) { imdbM.innerHTML = ""; imdbM.appendChild(el("b", "dv-star", "★ " + Number(imdb.rating).toFixed(1).replace(".", ","))); imdbM.appendChild(document.createTextNode(" IMDb")); imdbM.hidden = false; }
      if (!st.on_plex || !st.plex_rating_key || plexLoaded === st.plex_rating_key) return;
      plexLoaded = st.plex_rating_key;
      api("/api/local/plex/items/" + encodeURIComponent(st.plex_rating_key)).then(function (p) {
        if (!root.isConnected) return;
        if (p.content_rating) { cert.textContent = p.content_rating; cert.hidden = false; }
        plexCard.querySelectorAll(".dv-prow").forEach(function (n) { n.remove(); });
        function prow(cls, label, val) { var r = el("div", "dv-prow"); r.appendChild(el("span", "dv-dot " + cls)); r.appendChild(el("span", null, label)); if (val) r.appendChild(el("small", null, val)); plexCard.appendChild(r); }
        if (p.video) prow("", isTv ? "Kvalitet" : "Fil", p.video);
        if (isTv && p.episodes) prow("", "Avsnitt", (p.viewed_episodes || 0) + " av " + p.episodes + " sedda");
        if (p.in_progress && p.progress_pct) prow("dv-y", "Påbörjad", p.progress_pct + " %");
        if (p.last_viewed) prow("dv-b", p.watched ? "Sedd av dig" : "Senast tittat", fmtDay(p.last_viewed) + " " + new Date(p.last_viewed * 1000).getFullYear());
        else if (!isTv) prow("dv-g", "Inte sedd än");
        plexCard.hidden = !plexCard.querySelector(".dv-prow");
        if (isTv && p.seasons && p.seasons.length) {
          seasonsCard.querySelectorAll(".dv-season, .dv-sub").forEach(function (n) { n.remove(); });
          seasonsCard.appendChild(el("div", "dv-sub", p.seasons.length + (p.seasons.length === 1 ? " säsong" : " säsonger") + " i Plex"));
          p.seasons.forEach(function (sn) {
            var r = el("div", "dv-season");
            var all = sn.episodes && sn.viewed >= sn.episodes;
            r.appendChild(el("span", "dv-dot " + (all ? "" : sn.viewed ? "dv-y" : "dv-g")));
            var t = el("div"); t.appendChild(el("b", null, String(sn.title || "Säsong").replace(/^Season\b/, "Säsong").replace(/^Specials$/, "Extramaterial")));
            t.appendChild(el("small", null, (sn.episodes || 0) + " avsnitt · " + (sn.viewed || 0) + " sedda"));
            r.appendChild(t);
            r.appendChild(el("span", "dv-sr", all ? "Sedd" : sn.viewed ? "Påbörjad" : "Inte sedd"));
            seasonsCard.appendChild(r);
          });
          seasonsCard.hidden = false;
        }
      }).catch(function () {});
    }
    if (window.fdRefreshBox) window.fdRefreshBox(false);
  }

  function dvTrailer(key, title) {
    var dlg = el("dialog", "dv-tr"); dlg.setAttribute("aria-label", "Trailer: " + title);
    var x = el("button", "dv-trx", "✕"); x.type = "button"; x.setAttribute("aria-label", "Stäng");
    var f = el("iframe"); f.src = "https://www.youtube-nocookie.com/embed/" + encodeURIComponent(key) + "?autoplay=1&rel=0";
    f.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen"; f.allowFullscreen = true; f.title = "Trailer";
    dlg.appendChild(x); dlg.appendChild(f); document.body.appendChild(dlg);
    function close() { dlg.close(); dlg.remove(); }
    x.addEventListener("click", close);
    dlg.addEventListener("click", function (e) { if (e.target === dlg) close(); });
    dlg.addEventListener("close", function () { if (dlg.isConnected) dlg.remove(); });
    dlg.showModal();
  }

  /* ---------- StreamForge (admin): toppmenyn kvar, tjänsten fyller resten ---------- */
  var EMBEDS = {
    streamforge: { name: "StreamForge", api: "/api/local/streamforge", env: "STREAMFORGE_URL", example: "https://streamforge.blomback.me", proxyHint: "" }
  };
  function streamforgeView(root) { return embedView(root, EMBEDS.streamforge); }

  /* ---------- Library lifecycle (admin): regler, provkörning, skarpt läge, behållna och borttagna titlar ---------- */
  var LC_RULES = [["movies_watched", "Filmer som setts för länge sedan", "Senast sedd för minst så här många dagar sedan."],
    ["movies_unwatched", "Filmer som ingen har sett", "Aldrig sedd, så här många dagar efter att den kom (nedladdad eller i Plex, det senare). Bara filmer som finns i Plex räknas."],
    ["episodes_watched", "Serier som setts för länge sedan", "Hela serien tas bort först när alla nedladdade avsnitt är sedda och det senast sedda avsnittet sågs för minst så här många dagar sedan. Enskilda avsnitt tas aldrig bort."]];
  var LC_RATE = [["imdb_below", "Filmer med IMDb-betyg under", "Alla filmer vars IMDb-betyg är lägre än så här, sedda eller inte. Filmer utan betyg rörs inte."],
    ["tmdb_below", "Filmer med TMDB-betyg under", "Alla filmer vars TMDB-betyg är lägre än så här, sedda eller inte. Filmer utan betyg rörs inte."]];
  function lifecycleView(root) {
    root.classList.add("fd-narrow");
    document.title = "Library lifecycle | Filmkväll";
    var head = el("div", "req-head"); head.appendChild(el("h1", null, "Library lifecycle")); root.appendChild(head);
    root.appendChild(el("p", "lc-lead", "Tar bort filmer och avsnitt som ingen tittar på längre. Det varnar först: titlarna läggs på hyllan Försvinner snart på startsidan, där alla kan trycka Behåll. Inget tas bort utan en provkörning."));
    var box = el("div", "lc"); root.appendChild(box);
    var msg = el("p", "msg"); msg.setAttribute("role", "status");
    var state = null, dryKey = null, dryItems = null;
    function json(body) { return { method: "POST", body: JSON.stringify(body) }; }
    function formRules() {
      var r = { grace_days: +inGrace.value || 14, keep_tags: inTags.value.split(",").map(function (t) { return t.trim(); }).filter(Boolean) };
      LC_RULES.forEach(function (x) { r[x[0]] = { on: rows[x[0]].on.checked, days: +rows[x[0]].days.value || 1 }; });
      r.dry_ignore_keeps = inIgnore.checked;
      r.exclude_sections = [].slice.call(secBox.querySelectorAll("input:checked")).map(function (i) { return i.value; });
      LC_RATE.forEach(function (x) { r[x[0]] = { on: rows[x[0]].on.checked, rating: Math.round((parseFloat(String(rows[x[0]].days.value).replace(",", ".")) || 5.5) * 10) / 10 }; });
      return r;
    }
    function rkey(r) { return JSON.stringify([LC_RULES.map(function (x) { return [r[x[0]].on, r[x[0]].days]; }), LC_RATE.map(function (x) { return [r[x[0]].on, r[x[0]].rating]; }), r.grace_days, (r.exclude_sections || []).slice().sort(), r.keep_tags.map(function (t) { return t.toLowerCase(); }).sort()]); }

    // På/av
    var cOn = el("div", "adm-card lc-card");
    var onL = el("label", "lc-switch"); var inOn = el("input"); inOn.type = "checkbox";
    onL.appendChild(inOn); onL.appendChild(el("b", null, "Slå på Library lifecycle"));
    cOn.appendChild(onL);
    var health = el("div", "lc-health"); cOn.appendChild(health);
    box.appendChild(cOn);

    // Regler
    var cR = el("div", "adm-card lc-card"); cR.appendChild(el("h2", null, "Regler"));
    var lock = el("p", "lc-lock", "🔒 Reglerna är låsta medan skarpt läge är på."); lock.hidden = true; cR.appendChild(lock);
    var rows = {};
    LC_RULES.forEach(function (x) {
      var row = el("div", "lc-rule");
      var l = el("label", "lc-rule-on"); var cb = el("input"); cb.type = "checkbox"; l.appendChild(cb);
      var t = el("span"); t.appendChild(el("b", null, x[1])); t.appendChild(el("small", null, x[2])); l.appendChild(t);
      var dl = el("label", "lc-days"); var d = el("input"); d.type = "number"; d.min = 1; d.max = 3650; d.inputMode = "numeric";
      dl.appendChild(d); dl.appendChild(el("span", null, "dagar"));
      row.appendChild(l); row.appendChild(dl); cR.appendChild(row);
      rows[x[0]] = { on: cb, days: d };
    });
    LC_RATE.forEach(function (x) {
      var row = el("div", "lc-rule");
      var l = el("label", "lc-rule-on"); var cb = el("input"); cb.type = "checkbox"; l.appendChild(cb);
      var t = el("span"); t.appendChild(el("b", null, x[1])); t.appendChild(el("small", null, x[2])); l.appendChild(t);
      var dl = el("label", "lc-days"); var d = el("input"); d.type = "number"; d.min = 0.1; d.max = 10; d.step = 0.1; d.inputMode = "decimal";
      dl.appendChild(d); dl.appendChild(el("span", null, "av 10"));
      row.appendChild(l); row.appendChild(dl); cR.appendChild(row);
      rows[x[0]] = { on: cb, days: d };
    });
    var g = el("div", "lc-rule");
    var gl = el("span", "lc-rule-on"); var gt = el("span"); gt.appendChild(el("b", null, "Dagar på hyllan först")); gt.appendChild(el("small", null, "Så länge ligger en titel på Försvinner snart innan den tas bort (1–365)."));
    gl.appendChild(gt);
    var gdl = el("label", "lc-days"); var inGrace = el("input"); inGrace.type = "number"; inGrace.min = 1; inGrace.max = 365;
    gdl.appendChild(inGrace); gdl.appendChild(el("span", null, "dagar")); g.appendChild(gl); g.appendChild(gdl); cR.appendChild(g);
    var tl = el("label", "adm-field lc-tags"); tl.appendChild(el("span", null, "Behåll alltid titlar taggade (taggar i Radarr/Sonarr, med komma emellan)"));
    var inTags = el("input"); inTags.type = "text"; inTags.placeholder = "t.ex. behåll, barn"; inTags.setAttribute("list", "lc-taglist");
    var dlist = el("datalist"); dlist.id = "lc-taglist";
    tl.appendChild(inTags); tl.appendChild(dlist); cR.appendChild(tl);
    var tagHint = el("p", "small lc-taghint"); cR.appendChild(tagHint);
    var secWrap = el("details", "lc-secs");
    var secSum = el("summary"); var secTitle = el("b", null, "Rör aldrig de här biblioteken"); var secCount = el("span", "lc-seccount");
    var secIco = el("span", "lc-chev"); secIco.setAttribute("aria-hidden", "true");
    secIco.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6-6 6"/></svg>';
    secSum.appendChild(secIco); secSum.appendChild(secTitle); secSum.appendChild(secCount); secWrap.appendChild(secSum);
    secWrap.appendChild(el("small", null, "Filmer och serier som finns i ett ikryssat Plex-bibliotek tas aldrig bort, inte heller om de även finns i ett annat."));
    var secBox = el("div", "lc-secbox"); secWrap.appendChild(secBox); cR.appendChild(secWrap);
    try { secWrap.open = localStorage.getItem("fd-lc-secs") === "open"; } catch (e) {}
    secWrap.addEventListener("toggle", function () { try { localStorage.setItem("fd-lc-secs", secWrap.open ? "open" : "closed"); } catch (e) {} });
    function secCountPaint() { var n = secBox.querySelectorAll("input:checked").length; secCount.textContent = n ? n + " valda" : "inga valda"; }
    var acts = el("div", "lc-acts");
    var bDry = el("button", "btn", "Provkörning"); bDry.type = "button";
    var actL = el("label", "lc-switch lc-act"); var inAct = el("input"); inAct.type = "checkbox";
    actL.appendChild(inAct); actL.appendChild(el("b", null, "Skarpt läge"));
    var igL = el("label", "lc-switch lc-ign"); var inIgnore = el("input"); inIgnore.type = "checkbox";
    igL.appendChild(inIgnore); igL.appendChild(el("span", null, "Provkörningen bortser från Behåll"));
    igL.title = "Visar även titlar som någon har valt att behålla (markerade Behålls). Gäller bara provkörningen – skarpt läge rör aldrig behållna titlar.";
    acts.appendChild(bDry); acts.appendChild(igL); acts.appendChild(actL); cR.appendChild(acts);
    var actHint = el("p", "small lc-acthint"); cR.appendChild(actHint);
    cR.appendChild(msg);
    var dryBox = el("div", "lc-dry"); cR.appendChild(dryBox);
    box.appendChild(cR);

    // Status, behållna, borttagna
    var cS = el("div", "adm-card lc-card"); cS.appendChild(el("h2", null, "Status")); var sBody = el("div", "lc-status"); cS.appendChild(sBody); box.appendChild(cS);
    var cK = el("div", "adm-card lc-card"); cK.appendChild(el("h2", null, "Behållna titlar")); var kBody = el("div"); cK.appendChild(kBody); box.appendChild(cK);
    var cX = el("div", "adm-card lc-card"); cX.appendChild(el("h2", null, "Borttaget")); var xBody = el("div"); cX.appendChild(xBody); box.appendChild(cX);

    function paintHint() {
      if (!state) return;
      var dirty = dryKey !== rkey(formRules());
      var any = LC_RULES.concat(LC_RATE).some(function (x) { return rows[x[0]].on.checked; });
      inAct.disabled = !state.enabled || (!state.act && (dirty || !any));
      if (state.act) actHint.textContent = "Skarpt läge är på: reglerna körs en gång per dygn. Stäng av det för att ändra reglerna – då töms hyllan och dagarna börjar om.";
      else if (!state.enabled) actHint.textContent = "Slå på Library lifecycle överst först.";
      else if (!any) actHint.textContent = "Slå på minst en regel.";
      else if (dirty) actHint.textContent = dryKey ? "Du har ändrat reglerna – gör en ny provkörning innan skarpt läge kan slås på." : "Gör en provkörning först. Den ändrar ingenting.";
      else actHint.textContent = "Provkörningen gäller reglerna som de är nu. Skarpt läge kan slås på.";
    }
    function paint(d) {
      state = d;
      inOn.checked = d.enabled; inAct.checked = d.act;
      LC_RULES.forEach(function (x) { rows[x[0]].on.checked = d.rules[x[0]].on; rows[x[0]].days.value = d.rules[x[0]].days; });
      LC_RATE.forEach(function (x) { rows[x[0]].on.checked = d.rules[x[0]].on; rows[x[0]].days.value = d.rules[x[0]].rating; });
      inGrace.value = d.rules.grace_days; inTags.value = d.rules.keep_tags.join(", ");
      dryKey = d.dry_ok ? rkey(d.rules) : (dryKey && dryKey === rkey(d.rules) ? dryKey : null);
      var locked = d.act;
      lock.hidden = !locked;
      cR.querySelectorAll("input").forEach(function (i) { if (i !== inAct && i !== inIgnore) i.disabled = locked; });
      bDry.disabled = locked;
      cR.classList.toggle("lc-off", !d.enabled);
      secBox.innerHTML = "";
      if (!(d.sections || []).length) secBox.appendChild(el("small", null, "Inga Plex-bibliotek hittades ännu."));
      (d.sections || []).forEach(function (sx) {
        var l = el("label", "lc-sec"); var cb = el("input"); cb.type = "checkbox"; cb.value = sx.key; cb.disabled = d.act;
        cb.checked = (d.rules.exclude_sections || []).indexOf(sx.key) >= 0;
        cb.addEventListener("change", function () { secCountPaint(); paintHint(); });
        l.appendChild(cb); l.appendChild(el("span", null, (sx.type === "show" ? "📺 " : "🎬 ") + sx.title + (sx.count != null ? " (" + sx.count + ")" : "")));
        secBox.appendChild(l);
      });
      secCountPaint();
      inIgnore.checked = !!d.rules.dry_ignore_keeps;
      if (d.tags) { dlist.innerHTML = ""; d.tags.forEach(function (t) { var o = el("option"); o.value = t; dlist.appendChild(o); }); }
      tagHint.textContent = d.tags && d.tags.length ? "Taggar som finns: " + d.tags.join(", ") : "";
      health.innerHTML = "";
      function hl(okk, text) { var p = el("p", okk ? "lc-ok" : "lc-bad", (okk ? "✓ " : "⚠ ") + text); health.appendChild(p); }
      hl(d.radarr, d.radarr ? "Radarr är anslutet (filmer)." : "Radarr är inte anslutet – filmreglerna gör ingenting.");
      hl(d.sonarr, d.sonarr ? "Sonarr är anslutet (avsnitt)." : "Sonarr är inte anslutet – avsnittsregeln gör ingenting.");
      hl(d.watch_fresh, d.watch_fresh ? "Tittarhistoriken lästes från alla Plex-servrar " + fmtTime(d.hist_ok_at) + "."
        : "Tittarhistoriken har inte lästs från alla Plex-servrar de senaste två dygnen. Inget tas bort förrän den har det.");
      var st = d.status || {};
      sBody.innerHTML = "";
      [["På hyllan nu", d.act ? d.on_shelf + " titlar" : "–"], ["Senaste körning", st.last_run ? fmtTime(st.last_run) : "aldrig"],
       ["Togs bort senast", st.last_run ? (st.last_removed || 0) + " titlar" : "–"], ["Högst per körning", d.limit + " titlar"]].forEach(function (x) {
        var r = el("div", "lc-kv"); r.appendChild(el("span", null, x[0])); r.appendChild(el("b", null, x[1])); sBody.appendChild(r);
      });
      if (st.error) sBody.appendChild(el("p", "msg error", st.error));
      if (st.failed && st.failed.length) sBody.appendChild(el("p", "msg error", "Kunde inte tas bort: " + st.failed.join(", ")));
      kBody.innerHTML = "";
      if (!d.keeps.length) kBody.appendChild(el("p", "small", "Inga ännu. När någon trycker Behåll på hyllan hamnar titeln här (ett avsnitt behåller hela serien)."));
      d.keeps.forEach(function (k) {
        var r = el("div", "lc-row");
        var t = el("div", "lc-row-t"); t.appendChild(el("b", null, k.title || "?"));
        t.appendChild(el("small", null, (k.kind === "series" ? "Hela serien" : "Film") + (k.kept_by ? " · " + k.kept_by : "") + (k.kept_at ? " · " + fmtTime(k.kept_at) : "")));
        var b = el("button", "btn small-btn", "Sluta behålla"); b.type = "button";
        b.addEventListener("click", async function () {
          b.disabled = true;
          try { paint(await api("/api/local/admin/lifecycle/unkeep", json({ kind: k.kind, id: k.id }))); }
          catch (e) { b.disabled = false; window.alert(e.message); }
        });
        r.appendChild(t); r.appendChild(b); kBody.appendChild(r);
      });
      xBody.innerHTML = "";
      if (!d.removed.length) xBody.appendChild(el("p", "small", "Inget har tagits bort ännu."));
      d.removed.forEach(function (x) {
        var r = el("div", "lc-row"); var t = el("div", "lc-row-t");
        t.appendChild(el("b", null, x.title)); t.appendChild(el("small", null, fmtTime(x.at) + " · " + x.reason));
        r.appendChild(t); xBody.appendChild(r);
      });
      paintHint();
    }
    async function post(body, done) {
      msg.className = "msg"; msg.textContent = "Sparar …";
      try { var d = await api("/api/local/admin/lifecycle", json(body)); paint(d); msg.textContent = d.notice || done || "Sparat."; if (d.notice) msg.className = "msg error"; }
      catch (e) { msg.className = "msg error"; msg.textContent = e.message; load(); }
    }
    inOn.addEventListener("change", function () {
      if (!inOn.checked && state && state.act && !window.confirm("Stänga av Library lifecycle? Skarpt läge stängs också av och hyllan töms, så dagarna börjar om nästa gång.")) { inOn.checked = true; return; }
      post({ enabled: inOn.checked }, inOn.checked ? "Library lifecycle är på. Ställ in reglerna och gör en provkörning." : "Library lifecycle är av.");
    });
    inAct.addEventListener("change", function () {
      if (inAct.checked) {
        var n = dryItems ? dryItems.length : null;
        if (!window.confirm("Slå på skarpt läge?\n\n" + (n != null ? n + " titlar läggs på hyllan Försvinner snart nu. " : "") +
            "Efter " + (+inGrace.value || 14) + " dagar tas filerna bort via Radarr/Sonarr om ingen har tryckt Behåll eller sett dem igen. Reglerna låses medan det är på.")) { inAct.checked = false; return; }
        post({ act: true }, "Skarpt läge är på. Titlarna ligger nu på hyllan Försvinner snart.");
      } else {
        if (!window.confirm("Stänga av skarpt läge? Hyllan töms och dagarna börjar om nästa gång.")) { inAct.checked = true; return; }
        post({ act: false }, "Skarpt läge är av. Hyllan är tömd.");
      }
    });
    [inGrace, inTags].concat(LC_RULES.concat(LC_RATE).reduce(function (a, x) { return a.concat([rows[x[0]].on, rows[x[0]].days]); }, [])).forEach(function (i) {
      i.addEventListener("input", paintHint); i.addEventListener("change", paintHint);
    });
    bDry.addEventListener("click", async function () {
      bDry.disabled = true; msg.className = "msg"; msg.textContent = "Provkör … (läser Radarr, Sonarr och Plex)";
      dryBox.innerHTML = "";
      try {
        var r = formRules();
        var d = await api("/api/local/admin/lifecycle/dry-run", json({ rules: r }));
        dryItems = d.items; dryKey = rkey(d.rules);
        msg.textContent = "Provkörningen är klar och reglerna är sparade. Inget ändrades.";
        if (!d.watch_fresh) { msg.className = "msg error"; msg.textContent += " Obs: tittarhistoriken är inte färsk – skarpt läge tar inte bort något förrän den är det."; }
        dryBox.appendChild(el("h3", null, d.items.length ? d.items.length + " titlar skulle läggas på hyllan" : "Inga titlar matchar reglerna just nu"));
        if (d.items.length) dryBox.appendChild(el("p", "small", "De ligger på hyllan i " + d.grace_days + " dagar innan de tas bort, högst " + d.limit + " per körning – de som väntat längst först."));
        var list = el("div", "lc-drylist");
        d.items.forEach(function (x) {
          var row = el("button", "lc-row lc-click"); row.type = "button";
          var t = el("div", "lc-row-t");
          t.appendChild(el("b", null, (x.kind === "movie" ? "🎬 " : "📺 ") + x.title)); t.appendChild(el("small", null, x.reason));
          row.appendChild(t);
          var badge = el("span", "lc-badge", "Behålls"); badge.hidden = !x.kept; row.appendChild(badge);
          row.addEventListener("click", function () { lcPopup(x, function (kept) { x.kept = kept; badge.hidden = !kept; }); });
          list.appendChild(row);
        });
        dryBox.appendChild(list);
        state.rules = d.rules; paintHint();
      } catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
      bDry.disabled = state && state.act;
    });
    function lcPopup(x, onKept) {
      var dlg = el("dialog", "lc-pop fd-local-root"); dlg.setAttribute("aria-label", x.title);
      var xb = el("button", "lc-pop-x", "✕"); xb.type = "button"; xb.setAttribute("aria-label", "Stäng");
      var body = el("div", "lc-pop-b");
      var pw = el("div", "lc-pop-poster");
      if (x.poster) { var img = el("img"); img.src = x.poster; img.alt = ""; pw.appendChild(img); }
      else pw.appendChild(el("span", null, x.kind === "movie" ? "🎬" : "📺"));
      var info = el("div", "lc-pop-i");
      info.appendChild(el("h3", null, x.title));
      info.appendChild(el("p", "lc-pop-why", x.reason || ""));
      info.appendChild(el("p", "small", x.kind === "movie" ? "Film" : "Hela serien"));
      var links = el("div", "lc-pop-links");
      [["TMDB", x.tmdb_url], ["IMDb", x.imdb_url]].forEach(function (l) {
        if (!l[1]) return;
        var a = el("a", "btn small-btn", l[0] + " ↗"); a.href = l[1]; a.target = "_blank"; a.rel = "noopener noreferrer"; links.appendChild(a);
      });
      if (x.url) { var a2 = el("a", "btn small-btn", "Visa på Filmkväll"); a2.href = x.url; a2.addEventListener("click", function () { close(); }); links.appendChild(a2); }
      info.appendChild(links);
      var kb = el("button", "btn lc-pop-keep"); kb.type = "button";
      var pm = el("p", "msg"); pm.setAttribute("role", "status");
      var kkind = x.kind === "movie" ? "movie" : "series";
      function paintKeep() { kb.textContent = x.kept ? "Sluta behålla" : (x.kind === "movie" ? "Behåll filmen" : "Behåll serien"); kb.classList.toggle("on", !x.kept); }
      paintKeep();
      kb.addEventListener("click", async function () {
        kb.disabled = true; pm.className = "msg"; pm.textContent = "Sparar …";
        try {
          var d = await api(x.kept ? "/api/local/admin/lifecycle/unkeep" : "/api/local/admin/lifecycle/keep",
            json({ kind: kkind, id: x.id, title: x.title }));
          x.kept = !x.kept; onKept(x.kept); paint(d); paintKeep();
          pm.textContent = x.kept ? "Behålls – den rörs inte av Library lifecycle." : "Behålls inte längre.";
        } catch (e) { pm.className = "msg error"; pm.textContent = e.message; }
        kb.disabled = false;
      });
      info.appendChild(kb); info.appendChild(pm);
      body.appendChild(pw); body.appendChild(info);
      dlg.appendChild(xb); dlg.appendChild(body); document.body.appendChild(dlg);
      function close() { if (dlg.open) dlg.close(); dlg.remove(); }
      xb.addEventListener("click", close);
      dlg.addEventListener("click", function (e) { if (e.target === dlg) close(); });
      dlg.addEventListener("close", function () { if (dlg.isConnected) dlg.remove(); });
      dlg.showModal();
    }
    async function load() {
      try { paint(await api("/api/local/admin/lifecycle")); }
      catch (e) { box.innerHTML = ""; box.appendChild(el("p", "msg error", e.message)); }
    }
    load();
  }
  async function embedView(root, cfg) {
    var N = cfg.name;
    document.title = N + " · Filmkväll";
    root.classList.add("fd-sf-root");
    document.documentElement.classList.add("fd-sf-page");
    var bar = el("div", "fd-sf-bar");
    var dot = el("span", "fd-sf-dot"); dot.setAttribute("aria-hidden", "true");
    var name = el("span", "fd-sf-name", N);
    var state = el("span", "fd-sf-state");
    var sp = el("span", "fd-sf-sp");
    var reload = el("button", "fd-sf-btn", "⟳ Ladda om"); reload.type = "button";
    var open = el("a", "fd-sf-btn", "↗ Öppna i ny flik"); open.target = "_blank"; open.rel = "noopener";
    open.setAttribute("aria-label", "Öppna " + N + " i ny flik");
    bar.appendChild(dot); bar.appendChild(name); bar.appendChild(state); bar.appendChild(sp); bar.appendChild(reload); bar.appendChild(open);
    var area = el("div", "fd-sf-area");
    root.appendChild(bar); root.appendChild(area);

    function place() {
      if (!root.isConnected || !root.classList.contains("fd-sf-root")) { stop(); return; }
      var h = document.querySelector("header.logo-container");
      var top = h ? Math.max(0, h.getBoundingClientRect().bottom) : 64;
      var nav = Array.prototype.filter.call(document.querySelectorAll("nav.fixed.bottom-0"), function (n) { return n.offsetHeight > 0; })[0];
      var bottom = nav ? Math.max(0, window.innerHeight - nav.getBoundingClientRect().top) : 0;
      root.style.top = top + "px"; root.style.bottom = bottom + "px";
    }
    function stop() {
      window.removeEventListener("resize", place);
      clearInterval(timer);
      if (!document.querySelector(".fd-sf-root")) document.documentElement.classList.remove("fd-sf-page");
    }
    window.addEventListener("resize", place);
    var timer = setInterval(function () { if (!document.hidden) place(); }, 1000);
    place();

    function paint(cls, text) { dot.className = "fd-sf-dot " + cls; state.textContent = text || ""; }
    function fallback(title, text, url) {
      area.innerHTML = "";
      var box = el("div", "fd-sf-empty");
      var card = el("div", "fd-sf-card");
      card.appendChild(el("h2", null, title));
      card.appendChild(el("p", null, text));
      var acts = el("div", "fd-sf-acts");
      if (url) {
        var a = el("a", "btn primary", "↗ Öppna " + N); a.href = url; a.target = "_blank"; a.rel = "noopener";
        acts.appendChild(a);
      }
      var again = el("button", "btn", "⟳ Försök igen"); again.type = "button";
      again.addEventListener("click", function () { load(); });
      acts.appendChild(again); card.appendChild(acts);
      box.appendChild(card); area.appendChild(box);
    }
    var info = null;
    async function load() {
      paint("wait", "kollar …");
      try { info = await api(cfg.api); }
      catch (e) { paint("down", ""); fallback(N, e.message, null); return; }
      if (!info.configured) {
        paint("off", "inte inställd"); open.hidden = true; reload.hidden = true;
        fallback(N + " är inte inställd",
          "Lägg in adressen till " + N + " som " + cfg.env + " på filmkvall-containern i Unraid (till exempel " + cfg.example + ") och starta om containern.", null);
        return;
      }
      open.hidden = false; reload.hidden = false; open.href = info.url;
      if (info.embeddable === false) {
        paint(info.up ? "up" : "down", info.up ? "svarar" : "");
        fallback(N, N + " vill inte visas inuti en annan sida. Öppna den i en egen flik i stället." +
          (info.why ? " (" + N + " skickar: " + info.why + ")" : "") + cfg.proxyHint, info.url);
        return;
      }
      paint(info.up === false ? "down" : info.up ? "up" : "wait", info.up === false ? "svarar inte" : info.up ? "svarar" : "");
      if (info.up === false) {
        fallback(N, N + " svarar inte just nu. Kontrollera att containern är igång i Unraid.", info.url);
        return;
      }
      area.innerHTML = "";
      var fr = el("iframe", "fd-sf-frame");
      fr.src = info.url + "/"; fr.title = N;
      fr.setAttribute("referrerpolicy", "no-referrer");
      fr.setAttribute("allow", "fullscreen; clipboard-write");
      area.appendChild(fr);
    }
    reload.addEventListener("click", function () {
      var fr = area.querySelector("iframe");
      if (fr && info && info.url) { fr.src = "about:blank"; setTimeout(function () { fr.src = info.url + "/"; }, 50); }
      else load();
    });
    await load();
  }

  /* ---------- router ---------- */
  var rendered = null;

  var VIEW_PATH = /^\/(plex(\/[^/]+(\/(bibliotek|senaste|genre)(\/[^/]+)?)?)?|requests|senaste\/[^/]+|anvandare|anslutningar|teman|importera|plex-matchning|kontakt|meddelanden|konto|ditt-filmar|for-dig|kalender|nytt-i-plex|nytt|slumpa|mina-listor(\/\d+)?|importera-betyg|filmserier(\/\d+)?|maraton\/(serie|lista)\/\d+|jamfor|topplistor|smaktest|smakposter|senast-visade|streamforge|library-lifecycle|uppdatera|movies\/\d+(-[^/]*)?|swipe(\/[A-Za-z0-9]{4,8})?)\/?$/;

  /* Fliktiteln: appens egna sidor har engelska titlar ("Movie Discovery, Ratings & Lists | Filmkväll").
     Där står det bara Filmkväll; våra egna vyer sätter svenska titlar själva och lämnas i fred. */
  function fixTitle() {
    if (VIEW_PATH.test(location.pathname)) return;
    if (document.title !== "Filmkväll") document.title = "Filmkväll";
  }
  (function watchTitle() {
    fixTitle();
    var t = document.querySelector("head > title");
    if (!t) { t = document.createElement("title"); document.head.appendChild(t); }
    new MutationObserver(fixTitle).observe(t, { childList: true, characterData: true, subtree: true });
    new MutationObserver(function () {
      var n = document.querySelector("head > title");
      if (n && n !== t) { t = n; fixTitle(); new MutationObserver(fixTitle).observe(t, { childList: true, characterData: true, subtree: true }); }
    }).observe(document.head, { childList: true });
    window.addEventListener("popstate", function () { setTimeout(fixTitle, 0); });
  })();

  /* Appen visar sin "sidan finns inte"-sida (med sidhuvud) på våra adresser.
     Vi gömmer dess innehåll och lägger vyn i samma <main>. */
  function ensureRoot() {
    var root = document.getElementById("fd-local-root");
    if (!VIEW_PATH.test(location.pathname)) {
      if (root) root.remove();
      return null;
    }
    var mains = Array.prototype.filter.call(document.querySelectorAll("main"), function (m) { return !m.closest("dialog"); });
    var main = mains[0];
    if (!main) return null;
    if (root && root.parentElement === main) return root;
    if (root) root.remove();
    Array.prototype.forEach.call(main.children, function (c) { c.style.display = "none"; });
    root = el("div", "fd-local-root");
    root.id = "fd-local-root";
    main.appendChild(root);
    return root;
  }

  // Upptäck-sidan (/discover) visar "Baserat på vad du sett" som första flik
  window.fdForYou = function (root, basis) { return forYouView(root, true, basis); };

  function route() {
    // "För dig" har blivit första fliken på Upptäck
    if (/^\/for-dig\/?$/.test(location.pathname)) {
      history.replaceState({}, "", "/discover");
      window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
      return;
    }
    // Originalets Contact-sida skickar ingenstans – använd vårt eget kontaktformulär
    if (/^\/contact\/?$/.test(location.pathname)) history.replaceState(history.state, "", "/kontakt");
    // Originalets egna listor (/my-lists) och import (/import) använder vår egen version
    if (/^\/my-lists\/?$/.test(location.pathname)) history.replaceState(history.state, "", "/mina-listor");
    if (/^\/import\/?$/.test(location.pathname)) history.replaceState(history.state, "", "/importera-betyg");
    if (/^\/franchises\/?$/.test(location.pathname)) history.replaceState(history.state, "", "/filmserier");
    // Seriesidor med TMDB:s eget id (/tv/1396) → vår detaljvy (/movies/<id + TV-förskjutning>)
    var tvm = /^\/tv\/(\d+)(?:-[^/]*)?\/?$/.exec(location.pathname);
    if (tvm) history.replaceState(history.state, "", "/movies/" + (Number(tvm[1]) + 1000000000));
    if (/^\/(vs|rankings)\/?$/.test(location.pathname)) history.replaceState(history.state, "", location.pathname.indexOf("vs") > 0 ? "/jamfor" : "/topplistor");
    var root = ensureRoot();
    if (!root) { rendered = null; return; }
    // Håll appens "sidan finns inte"-innehåll dolt även om den ritar om
    Array.prototype.forEach.call(root.parentElement.children, function (c) {
      if (c !== root && c.style.display !== "none") c.style.display = "none";
    });
    var key = location.pathname + location.search;
    if (root.getAttribute("data-rendered") === key) return;
    root.setAttribute("data-rendered", key);
    // Next.js tar bort #ankare när sidan laddas från början – lägg tillbaka det som fanns när sidan öppnades
    if (START_HASH && !location.hash && START_PATH === location.pathname) {
      try { history.replaceState(history.state, "", location.pathname + location.search + START_HASH); } catch (e) {}
    }
    START_HASH = "";
    root.innerHTML = "";
    // Ny vy: släpp klasser och inline-lägen från förra vyn (t.ex. StreamForge-sidans fasta ruta)
    root.className = "fd-local-root";
    root.removeAttribute("style");
    document.documentElement.classList.remove("fd-sf-page");
    if (!token()) { location.replace("/plex-login?next=" + encodeURIComponent(location.pathname + location.search + (location.hash || START_HASH))); return; }
    var p = location.pathname.replace(/\/+$/, "");
    var m;
    var job;
    if (p === "/plex") job = plexView(root, null);
    else if ((m = /^\/plex\/([^/]+)(?:\/(bibliotek|genre|senaste))?(?:\/([^/]+))?$/.exec(p)))
      job = plexView(root, decodeURIComponent(m[1]), m[2], m[2] === "genre" && m[3] ? decodeURIComponent(m[3]) : null);
    else if (p === "/requests") job = requestsView(root);
    else if (p === "/anvandare") job = adminView(root);
    else if (p === "/anslutningar") job = connectionsView(root);
    else if (p === "/uppdatera") job = updateView(root);
    else if (p === "/teman") job = themesView(root);
    else if (p === "/importera") job = importView(root);
    else if (p === "/plex-matchning") job = plexMatchView(root);
    else if (p === "/kontakt") job = contactView(root);
    else if (p === "/meddelanden") job = inboxView(root);
    else if (p === "/streamforge") job = streamforgeView(root);
    else if (p === "/library-lifecycle") job = lifecycleView(root);
    else if ((m = /^\/movies\/(\d+)(?:-[^/]*)?$/.exec(p))) job = detailView(root, Number(m[1]));
    else if (p === "/konto") job = accountView(root);
    else if (p === "/ditt-filmar") job = statsView(root);
        else if (p === "/kalender") job = calendarView(root);
    else if (p === "/nytt-i-plex") job = newsView(root);
    else if (p === "/nytt") job = torrentView(root);
    else if (p === "/slumpa") job = slumpaView(root);
    else if (p === "/mina-listor") job = myListsView(root);
    else if ((m = /^\/mina-listor\/(\d+)$/.exec(p))) job = myListEditView(root, m[1]);
    else if (p === "/importera-betyg") job = ratingImportView(root);
    else if (p === "/filmserier") job = franchisesView(root);
    else if ((m = /^\/filmserier\/(\d+)$/.exec(p))) job = franchiseView(root, m[1]);
    else if ((m = /^\/maraton\/(serie|lista)\/(\d+)$/.exec(p))) job = marathonView(root, m[1], m[2]);
    else if (p === "/jamfor") job = compareView(root);
    else if (p === "/topplistor") job = toplistsView(root);
    else if (p === "/smaktest") job = tasteTestView(root);
    else if (p === "/smakposter") job = tastePosterView(root);
    else if (p === "/senast-visade") job = recentView(root);
    else if (p === "/swipe") job = swipeView(root, null);
    else if ((m = /^\/swipe\/([A-Za-z0-9]{4,8})$/.exec(p))) job = swipeView(root, m[1].toUpperCase());
    else if ((m = /^\/senaste\/([^/]+)$/.exec(p))) job = latestView(root, m[1]);
    else return;
    Promise.resolve(job).catch(function (e) {
      if (e && e.message === "401") return;
      root.appendChild(el("p", "msg error", (e && e.message) || "Något gick fel."));
    });
  }

  // Länkar inne i vyerna: navigera i appen så att menyn ligger kvar
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest(".fd-local-root a[href^='/']");
    if (!a || a.target || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    go(a.getAttribute("href"));
  });

  window.addEventListener("popstate", function () { setTimeout(route, 0); });
  new MutationObserver(function () { route(); }).observe(document.documentElement, { childList: true, subtree: true });
  setInterval(route, 500);
  window.fdLocalGo = go;
})();
