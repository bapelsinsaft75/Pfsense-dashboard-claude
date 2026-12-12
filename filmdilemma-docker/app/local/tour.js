/* Välkomstguiden: visas första gången man loggar in och kan startas igen från profilmenyn.
   Dator: spotlight på menyvalet med en pratbubbla. Mobil (eller när menyvalet inte syns): bildspel med illustrationer. */
(function () {
  "use strict";

  function token() { try { return localStorage.getItem("access_token"); } catch (e) { return null; } }
  function me() { try { return JSON.parse(localStorage.getItem("user") || "null") || {}; } catch (e) { return {}; } }
  function setMe(patch) {
    try { var u = me(); Object.keys(patch).forEach(function (k) { u[k] = patch[k]; }); localStorage.setItem("user", JSON.stringify(u)); } catch (e) {}
  }
  function el(tag, cls, html) { var n = document.createElement(tag); if (cls) n.className = cls; if (html != null) n.innerHTML = html; return n; }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function visible(n) {
    if (!n) return false;
    var r = n.getBoundingClientRect(), cs = getComputedStyle(n);
    return r.width > 4 && r.height > 4 && cs.visibility !== "hidden" && cs.display !== "none" && r.bottom > 0 && r.top < innerHeight;
  }
  function find(sel) {
    if (typeof sel === "function") return sel();
    var all = document.querySelectorAll(sel);
    for (var i = 0; i < all.length; i++) if (visible(all[i])) return all[i];
    return null;
  }
  function profileButton() {
    var u = me(), name = (u.username || "").trim();
    var btns = document.querySelectorAll("header button");
    for (var i = 0; i < btns.length; i++) {
      if (name && visible(btns[i]) && (btns[i].textContent || "").indexOf(name) !== -1) return btns[i];
    }
    return null;
  }

  /* ---------- Illustrationer (bildspelet) ---------- */
  function post(t, a, b) { return '<div class="fdt-post" style="background:linear-gradient(160deg,' + a + "," + b + ')"><span>' + t + "</span></div>"; }
  var ILL = {
    welcome: function (u) {
      return '<div class="fdt-ill-welcome"><div class="fdt-logo"><i></i>Filmkväll</div><div class="fdt-big">🍿</div>' +
        '<div class="fdt-hi">Hej ' + esc(u.username || "") + "!</div></div>";
    },
    dilemma: function () { return post("Valfallet", "#0b3b56", "#1f7a99") + '<span class="fdt-vs">VS</span>' + post("Mörkret", "#3a2b20", "#6e5a44"); },
    movies: function () {
      return '<div class="fdt-col"><div class="fdt-chips"><span>Genre ▾</span><span>År ▾</span><span>Betyg ▾</span></div><div class="fdt-row">' +
        post("", "#5c1e1e", "#c9a24a") + post("", "#123a55", "#3d7fa8") + post("", "#2a5d2f", "#8bbf3a") + post("", "#4b2c63", "#b07ad1") + "</div></div>";
    },
    tv: function () {
      return '<div class="fdt-tv"><div class="fdt-tv-screen">' + post("", "#1d3f7a", "#e8d17a") + post("", "#7a1d2b", "#e6e1d3") +
        '</div><div class="fdt-tv-foot"></div></div><div class="fdt-ep"><b>S01E04</b><span>Nästa avsnitt</span></div>';
    },
    lists: function () {
      return '<div class="fdt-lists"><div><b>📋 Klassiker du måste se</b><span>100 filmer</span></div><div><b>👻 Bästa skräck</b><span>50 filmer</span></div>' +
        '<div><b>🏆 Oscarsvinnare</b><span>96 filmer</span></div></div>';
    },
    requests: function () {
      return '<div class="fdt-col"><div class="fdt-steps"><span>✓</span><em></em><span>✓</span><em></em><span>✓</span><em></em><span>✓</span><em></em><span>✓</span><em></em><span class="c">6</span></div>' +
        '<div class="fdt-steps-t">Begärd → Godkänd → Hittad → Laddas ner → Klar → <b>I Plex</b></div><div class="fdt-btn">Önska film</div></div>';
    },
    plex: function () {
      return '<div class="fdt-col"><div class="fdt-seg"><span class="on">Filmer</span><span>Serier</span></div><div class="fdt-row">' +
        post("", "#5c1e1e", "#c9a24a").replace('fdt-post"', 'fdt-post fdt-prog"') + post("", "#2a5d2f", "#8bbf3a") + post("", "#123a55", "#3d7fa8") +
        '</div><div class="fdt-btn">▶ Spela här</div></div>';
    },
    random: function () {
      return '<div class="fdt-dice">🎲</div><div class="fdt-lists fdt-small"><div><b>Random film</b></div><div><b>Random tv-serie</b></div><div><b>Random lista</b></div></div>';
    },
    search: function () { return '<div class="fdt-search">🔍 <span>Sök titlar, skådespelare, regissörer …</span></div>'; },
    profile: function () {
      return '<div class="fdt-menu"><div class="fdt-av">' + esc((me().username || "?").slice(0, 2).toUpperCase()) + '</div><div class="fdt-menu-l">' +
        "<span>Profil och historik</span><span>Ditt filmår</span><span>Konto och säkerhet</span><span>Guide</span><span>Logga ut</span></div></div>";
    },
    admin: function () {
      return '<div class="fdt-menu"><div class="fdt-av">⚙️</div><div class="fdt-menu-l"><span>👥 Användare</span><span>🔌 Anslutningar</span><span>🎨 Önskemål – tema</span></div></div>';
    },
    foryou: function () {
      return '<div class="fdt-col"><div class="fdt-row">' + post("", "#4b2c63", "#b07ad1") + post("", "#123a55", "#3d7fa8") + post("", "#5c1e1e", "#c9a24a") +
        '</div><div class="fdt-why">✨ För att du såg <b>Heat</b></div></div>';
    },
    filmar: function () {
      return '<div class="fdt-col"><div class="fdt-bars"><i style="height:40%"></i><i style="height:65%"></i><i style="height:35%"></i><i style="height:80%"></i><i style="height:55%"></i><i style="height:95%"></i></div>' +
        '<div class="fdt-steps-t"><b>214 h</b> · 38 filmer · 160 avsnitt</div></div>';
    },
    notify: function () {
      return '<div class="fdt-notif"><span class="fdt-notif-i">🎬</span><div><b>Dune: Part Two finns nu i Plex</b><span>Filmen du önskade går att se nu.</span></div></div>';
    },
    report: function () {
      return '<div class="fdt-lists fdt-small"><div><b>⚑ Rapportera problem</b></div><div><span>○ Spelar inte</span></div><div><b>● Undertexter fel</b></div><div><span>○ Fel på ljudet</span></div></div>';
    },
    done: function () { return '<div class="fdt-big">🎉</div>'; }
  };

  /* ---------- Stegen (anpassas efter kontot) ----------
     Texterna kan ändras av admin (Anslutningar → Välkomstguide). **fet** blir fetstil och {namn} blir användarens namn. */
  var DEFAULTS = [
    { id: "welcome", label: "Välkommen", title: "Välkommen till Filmkväll!",
      text: "Här hittar ni kvällens film eller serie, ser vad som finns i Plex och spelar direkt i webbläsaren. Den här korta guiden visar vad menyvalen gör – det tar under en minut." },
    { id: "dilemma", label: "Vad ska jag se?", title: "Vad ska jag se?",
      text: "Kan ni inte bestämma er? Välj mellan två filmer åt gången – efter några val föreslår sidan kvällens film utifrån vad ni gillar." },
    { id: "movies", label: "Movies & TV", title: "Movies & TV",
      text: "Filmer och serier på ett ställe – med betyg, trailers och var de finns att se. Välj **Alla**, **Filmer** eller **Serier** och filtrera på genre, år och betyg." },
    { id: "foryou", label: "Upptäck", title: "Upptäck",
      text: "Förslag utifrån det du sett, betygsatt och bevakat – tryck **✕** på ett förslag du inte vill ha. Här kan du också välja en eller flera filmer du gillar och få liknande, eller utforska **filmgrafen**." },
    { id: "lists", label: "Listor", title: "Listor",
      text: "Färdiga listor att beta av – klassiker, skräck, Oscarsvinnare och mycket mer. På startsidan finns också **Collections** med IMDb:s och TMDB:s topplistor." },
    { id: "requests", label: "Önskemål", note: "visas bara för konton som får önska", title: "Önskemål",
      text: "Saknas något i Plex? Tryck **Önska film** eller **Önska serie** på titeln. Här följer du den steg för steg tills den går att spela." },
    { id: "plex", label: "Plex", title: "Plex – era bibliotek",
      text: "Välj **Filmer** eller **Serier** och sedan bibliotek. Under **Senaste** ser du vad som är nytt och kan fortsätta där du slutade. Tryck **▶ Spela här** för att titta direkt." },
    { id: "random", label: "Randomizer", title: "Randomizer",
      text: "Låt slumpen bestämma – en slumpad film, serie eller lista." },
    { id: "search", label: "Sök", title: "Sök",
      text: "Sök efter titlar, skådespelare och regissörer var du än är på sidan." },
    { id: "profile", label: "Din profil", title: "Din profil",
      text: "Här hittar du din historik, **Konto och säkerhet** och **Guide** – om du vill se den här rundturen igen." },
    { id: "filmar", label: "Ditt filmår", title: "Ditt filmår",
      text: "I profilmenyn finns **Ditt filmår**: hur mycket du tittat, dina mest sedda filmer och serier, favoritgenrer och när du brukar titta. I december och januari kommer också årets kavalkad. Bara du ser din statistik." },
    { id: "notify", label: "Notiser", title: "Få en notis",
      text: "Slå på **Notiser** under **Konto och säkerhet** så får du besked på telefonen eller datorn när något du önskat finns i Plex och när admin svarar dig. På iPhone: lägg först Filmkväll på hemskärmen." },
    { id: "report", label: "Rapportera problem", title: "Något som inte fungerar?",
      text: "Hackar bilden, saknas undertexter eller är det fel avsnitt? Tryck **⚑ Rapportera problem** på titeln eller **⚑ Problem?** i spelaren. Du ser svaret och när det är fixat under **Kontakt**." },
    { id: "admin", label: "För administratörer", note: "visas bara för admin", title: "För administratörer",
      text: "Som admin finns också **Användare** (konton, behörigheter och import från Plex) och **Anslutningar** (Plex, önskemål och nedladdning) i profilmenyn – när du är hemma. Vid **Collections** på startsidan trycker du **Hantera** för att lägga till, slå av och ta bort topplistor." },
    { id: "done", label: "Klart", title: "Nu är du redo!",
      text: "Mycket nöje med filmkvällen. Guiden finns kvar i profilmenyn under **Guide** om du vill se den igen." }
  ];
  var LOOK = {
    welcome: { icon: "🍿", bg: "#3a2f10" }, dilemma: { icon: "🎬", bg: "#3a2f10", target: 'header a[href="/dilemma"]' },
    movies: { icon: "🎞️", bg: "#10263a", target: 'header a[href="/movies"]' },
    lists: { icon: "📋", bg: "#2a1f40", target: 'header a[href="/lists"]' }, requests: { icon: "🙋", bg: "#10263a", target: "#fd-nav-requests" },
    plex: { icon: "▶️", bg: "#3a2f10", target: "#fd-nav-plex" }, random: { icon: "🎲", bg: "#3a1420", target: "#fd-nav-random" },
    search: { icon: "🔍", bg: "#1f2a30", target: 'header button[aria-label="Search movie or tv-show"]' },
    profile: { icon: "👤", bg: "#2a2a10", target: profileButton }, admin: { icon: "⚙️", bg: "#2a1f40", target: profileButton },
    foryou: { icon: "✨", bg: "#2a1f40", target: "#fd-nav-foryou" }, filmar: { icon: "📊", bg: "#3a2f10", target: profileButton },
    notify: { icon: "🔔", bg: "#10263a", target: profileButton }, report: { icon: "⚑", bg: "#3a1420" },
    done: { icon: "🎉", bg: "#123a22" }
  };
  function fmt(t) {
    return esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/\{namn\}/gi, esc(me().username || "")).replace(/\n/g, "<br>");
  }
  window.fdTourDefaults = function () { return DEFAULTS.map(function (d) { return Object.assign({}, d); }); };

  function steps(over) {
    over = over || {};
    var u = me();
    var canReq = u.is_admin || u.can_request_movies || u.can_request_tv || (u.auth_provider !== "local" && !u.site_perms);
    return DEFAULTS.filter(function (d) {
      return (d.id !== "requests" || canReq) && (d.id !== "admin" || u.is_admin);
    }).map(function (d) {
      var o = over[d.id] || {}, l = LOOK[d.id] || {};
      return { id: d.id, icon: l.icon, bg: l.bg, target: l.target,
               title: fmt(o.title || d.title), text: fmt(o.text || d.text) };
    });
  }

  /* ---------- Visning ---------- */
  var root = null, idx = 0, list = [], lastFocus = null;

  function desktop() { return innerWidth >= 900 && (!window.matchMedia || matchMedia("(hover: hover)").matches || innerWidth >= 1100); }

  function close(markSeen) {
    if (!root) return;
    removeEventListener("resize", place); removeEventListener("scroll", place, true);
    document.removeEventListener("keydown", onKey, true);
    root.remove(); root = null;
    document.documentElement.classList.remove("fdt-open");
    if (markSeen !== false) {
      setMe({ tour_seen: true });
      fetch("/api/local/account/tour", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + token() },
        body: JSON.stringify({ seen: true }) }).catch(function () {});
    }
    if (lastFocus && lastFocus.focus) try { lastFocus.focus(); } catch (e) {}
  }

  function onKey(e) {
    if (!root) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === "ArrowRight") { e.preventDefault(); go(1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); go(-1); }
    else if (e.key === "Tab") {           // håll fokus i guiden
      var f = root.querySelectorAll("button"); if (!f.length) return;
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  }

  function go(d) {
    var n = idx + d;
    if (n < 0) return;
    if (n >= list.length) { close(); return; }
    idx = n; render();
  }

  function footer(s) {
    var f = el("div", "fdt-foot");
    var dots = el("div", "fdt-dots"); dots.setAttribute("aria-hidden", "true");
    list.forEach(function (_, i) { dots.appendChild(el("i", i === idx ? "on" : null)); });
    f.appendChild(dots);
    var last = idx === list.length - 1;
    if (!last) { var sk = el("button", "fdt-skip", "Hoppa över"); sk.type = "button"; sk.addEventListener("click", function () { close(); }); f.appendChild(sk); }
    if (idx > 0) { var bk = el("button", "fdt-b", "Tillbaka"); bk.type = "button"; bk.addEventListener("click", function () { go(-1); }); f.appendChild(bk); }
    var nx = el("button", "fdt-b fdt-y", last ? "Kom igång!" : idx === 0 ? "Visa mig →" : "Nästa →"); nx.type = "button";
    nx.addEventListener("click", function () { go(1); });
    f.appendChild(nx);
    return f;
  }

  var cur = null;   // {mode, target, box}
  function render() {
    var s = list[idx];
    root.innerHTML = "";
    var target = s.target && desktop() ? find(s.target) : null;
    var box;
    if (target) {
      root.appendChild(el("div", "fdt-catch"));          // fångar klick på sidan under
      root.appendChild(el("div", "fdt-spot"));
      box = el("div", "fdt-bubble");
      box.appendChild(el("div", "fdt-arrow"));
      box.appendChild(el("div", "fdt-step", (idx + 1) + " av " + list.length));
      box.appendChild(el("h3", null, '<span aria-hidden="true">' + s.icon + "</span> " + s.title));
    } else {
      root.appendChild(el("div", "fdt-dim"));
      box = el("div", "fdt-modal");
      var ill = el("div", "fdt-ill", (ILL[s.id] || ILL.done)(me()));
      ill.style.background = "radial-gradient(circle at 50% 40%," + (s.bg || "#3a2f10") + ",#17171c 72%)";
      ill.setAttribute("aria-hidden", "true");
      box.appendChild(ill);
      var body = el("div", "fdt-body");
      body.appendChild(el("div", "fdt-step", (idx + 1) + " av " + list.length));
      body.appendChild(el("h3", null, s.title));
      box.appendChild(body);
    }
    var txt = el("p", "fdt-text", s.text);
    var ft = footer(s);
    (box.querySelector(".fdt-body") || box).appendChild(txt);
    (box.querySelector(".fdt-body") || box).appendChild(ft);
    box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true");
    box.id = "fdt-box"; var h = box.querySelector("h3"); if (h) { h.id = "fdt-title"; box.setAttribute("aria-labelledby", "fdt-title"); }
    root.appendChild(box);
    cur = { target: target, box: box };
    place();
    var nb = box.querySelector(".fdt-y"); if (nb) nb.focus();
  }

  function place() {
    if (!root || !cur) return;
    if (!cur.target) return;
    if (!visible(cur.target)) { render(); return; }
    var r = cur.target.getBoundingClientRect(), pad = 6;
    var spot = root.querySelector(".fdt-spot");
    spot.style.left = (r.left - pad) + "px"; spot.style.top = (r.top - pad) + "px";
    spot.style.width = (r.width + pad * 2) + "px"; spot.style.height = (r.height + pad * 2) + "px";
    var b = cur.box, bw = b.offsetWidth, bh = b.offsetHeight;
    var left = Math.max(12, Math.min(innerWidth - bw - 12, r.left + r.width / 2 - 44));
    var top = r.bottom + 16, below = true;
    if (top + bh > innerHeight - 12) { top = Math.max(12, r.top - bh - 16); below = false; }
    b.style.left = left + "px"; b.style.top = top + "px";
    var a = b.querySelector(".fdt-arrow");
    a.className = "fdt-arrow " + (below ? "up" : "down");
    a.style.left = Math.max(14, Math.min(bw - 28, r.left + r.width / 2 - left - 7)) + "px";
  }

  async function start(over) {
    if (root) return;
    if (!over) {
      try {
        var r = await fetch("/api/local/tour-texts", { headers: { Authorization: "Bearer " + token() } });
        var j = await r.json(); over = ((j.data || j) || {}).texts || {};
      } catch (e) { over = {}; }
    }
    if (root) return;
    list = steps(over); idx = 0;
    lastFocus = document.activeElement;
    root = el("div", "fdt-root"); root.id = "fd-tour";
    document.body.appendChild(root);
    document.documentElement.classList.add("fdt-open");
    addEventListener("resize", place); addEventListener("scroll", place, true);
    document.addEventListener("keydown", onKey, true);
    render();
  }
  // fdTour() startar guiden; fdTour(texter) förhandsvisar osparade texter (admin)
  window.fdTour = function (over) { setTimeout(function () { start(over && typeof over === "object" ? over : null); }, 250); };

  /* ---------- Automatiskt första gången (eller när admin slagit på den igen) ---------- */
  (async function auto() {
    if (/^\/plex-login/.test(location.pathname) || !token()) return;
    var u;
    try {
      var j = window.fdConfig ? (await window.fdConfig).data
                              : await (await fetch("/api/local/config", { headers: { Authorization: "Bearer " + token() } })).json();
      u = (j.data || j).user;
    } catch (e) { return; }
    if (!u || u.tour_seen !== false || u.must_change_password) return;
    setMe({ tour_seen: false });
    // Vänta tills menyn är på plats (dator) så att spotlighten hittar menyvalen
    for (var i = 0; i < 30 && desktop() && !document.getElementById("fd-nav-plex"); i++) await new Promise(function (ok) { setTimeout(ok, 300); });
    setTimeout(function () { start(null); }, 600);
  })();
})();
