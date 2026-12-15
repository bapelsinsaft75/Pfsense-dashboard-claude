/* Lokala tillägg till Film Dilemma-kopian:
 * - Inloggning/registrering går via Plex (/plex-login)
 * - Filmsidor visar "Spela på Plex" eller "Önska film"
 * - Länk till önskningar i menyn
 */
(function () {
  "use strict";
  // Talar om för servern vilken sida (och vilket urval, t.ex. ?media=tv) ett API-anrop kommer från.
  // Referer räcker inte: en del mobila webbläsare skickar den inte eller skalar bort sökvägen.
  (function () {
    var X = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
    if (!X || X.__fdPage) return;
    X.__fdPage = true;
    var open = X.open, send = X.send;
    X.open = function (m, url) {
      try { var u = new URL(String(url), location.href); this.__fdApi = u.origin === location.origin && /^\/api\//.test(u.pathname);
            this.__fdQuiz = this.__fdApi && /\/games\/quote-quiz\/question$/.test(u.pathname); } catch (e) { this.__fdApi = false; }
      if (this.__fdQuiz) this.addEventListener("load", function () {
        // Quizet: vilken sorts fråga det är (citat, tagline eller handling) – rubriken byts i patchQuiz
        try { var d = JSON.parse(this.responseText); window.__fdQuizLabel = d.label || "Citat"; } catch (e) {}
      });
      return open.apply(this, arguments);
    };
    X.send = function () {
      if (this.__fdApi) try { this.setRequestHeader("X-FD-Page", (location.pathname + location.search).slice(0, 500)); } catch (e) {}
      return send.apply(this, arguments);
    };
  })();
  var cfg = null;
  var lastPath = null;
  var statusCache = {};

  function token() {
    try { return localStorage.getItem("access_token"); } catch (e) { return null; }
  }

  async function api(path, opts) {
    opts = opts || {};
    var headers = Object.assign({ "Accept": "application/json" }, opts.headers || {});
    var t = token();
    if (t) headers["Authorization"] = "Bearer " + t;
    if (opts.body && typeof opts.body !== "string") {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    var r = await fetch(path, Object.assign({}, opts, { headers: headers }));
    if (r.status === 401 && t && !opts._retried) {
      if (await refresh()) return api(path, Object.assign({}, opts, { _retried: true }));
    }
    var data = null;
    try { data = await r.json(); } catch (e) {}
    return { ok: r.ok, status: r.status, data: data };
  }

  async function refresh() {
    var rt = null;
    try { rt = localStorage.getItem("refresh_token"); } catch (e) {}
    if (!rt) return false;
    var r = await fetch("/api/v1/auth/refresh", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: rt })
    });
    if (!r.ok) return false;
    var d = await r.json();
    try {
      localStorage.setItem("access_token", d.access_token);
      localStorage.setItem("refresh_token", d.refresh_token);
    } catch (e) {}
    return true;
  }

  function loginUrl() {
    var next = location.pathname + location.search + location.hash;
    if (/^\/(ka\/)?(login|register)/.test(location.pathname)) next = "/";
    return "/plex-login?next=" + encodeURIComponent(next);
  }

  function el(tag, attrs, children) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "class") n.className = attrs[k];
      else if (k === "text") n.textContent = attrs[k];
      else if (k.indexOf("on") === 0) n.addEventListener(k.slice(2), attrs[k]);
      else n.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { if (c) n.appendChild(c); });
    return n;
  }

  /* ---------- Inloggning via Plex ---------- */
  function handleAuthRoutes() {
    var p = location.pathname;
    if (/^\/(ka\/)?(login|register|reset-password|verify-email)\/?$/.test(p)) {
      var next = "/";
      try {
        var q = new URLSearchParams(location.search);
        next = q.get("redirect") || q.get("next") || q.get("from") || "/";
      } catch (e) {}
      location.replace("/plex-login?next=" + encodeURIComponent(next));
      return true;
    }
    if (cfg && cfg.require_login && !token()) {
      location.replace(loginUrl());
      return true;
    }
    return false;
  }

  /* Inloggningsrutan (Sign in / Create account) byts mot en Plex-knapp */
  function patchAuthDialog() {
    var dlg = document.querySelector('[data-testid="auth-dialog"]');
    if (!dlg || dlg.querySelector("#fd-plex-auth")) return;
    dlg.classList.add("fd-plex-auth-dlg");
    var panel = dlg.querySelector('[role="tabpanel"]');
    var tabs = dlg.querySelector('[role="tablist"]');
    var anchor = tabs || panel;
    if (!anchor || !anchor.parentElement) return;
    var block = el("div", { id: "fd-plex-auth", class: "fd-plex-auth" }, [
      el("p", { class: "fd-plex-note", text: "Logga in med ditt Plex-konto. Du kommer in om du har tillgång till Plex-servern." }),
      el("a", { class: "fd-plex-btn fd-plex-primary fd-plex-wide", href: loginUrl(), text: "Logga in via Plex" })
    ]);
    anchor.parentElement.insertBefore(block, anchor);
  }

  var cleanupQueued = false;
  function scheduleCleanup() {
    if (cleanupQueued) return;
    cleanupQueued = true;
    requestAnimationFrame(function () { cleanupQueued = false; cleanup(); });
  }
  /* ---------- Svenska texter i filterpanelen och verktygsraden på Movies & TV ---------- */
  var SV = {
    "Discover": "Upptäck", "Movie Quote Quiz": "Filmcitat-quiz", "Take a break": "Ta en paus",
    "Ten rounds. Guess the film from famous lines. Good when you want a break from picking.": "Tio rundor. Gissa filmen utifrån repliker, taglines och handlingen. Bra när du vill ta en paus från att välja.",
    "Play quote quiz": "Spela quiz", "Which film?": "Vilken film?", "Correct.": "Rätt!",
    "Your picks \u2014 open in new tab": "Dina val – öppna i ny flik", "You might enjoy": "Liknande", "Multi": "Flera", "Graph": "Graf",
    "Pick films you already love and see what to watch next.": "Förslag utifrån det du har sett – eller välj filmer du älskar och se vad du kan titta på härnäst.",
    "Search movies...": "Sök filmer …", "Search movies to add...": "Sök filmer att lägga till …",
    "Search a movie to start the graph...": "Sök en film att starta grafen med …", "Copy link": "Kopiera länk",
    "Hide watched": "Dölj sedda", "Watched": "Sedd", "Watchlist": "Bevakning",
    "Saved filters": "Sparade filter", "Save current filters": "Spara nuvarande filter", "Save current": "Spara nuvarande",
    "No saved filters yet. Set up filters, then use Save current.": "Inga sparade filter än. Välj filter och tryck Spara.",
    "Delete saved filter?": "Ta bort det sparade filtret?", "Overwrite saved filter?": "Skriv över det sparade filtret?",
    "Overwrite": "Skriv över", "Could not delete. Try again.": "Kunde inte ta bort. Försök igen.",
    "Could not overwrite. Try again.": "Kunde inte skriva över. Försök igen.", "Could not save. Try again.": "Kunde inte spara. Försök igen.",
    "Name is required.": "Ange ett namn.", "You already have a saved filter with that name.": "Du har redan ett filter som heter så.",
    "Saved filters are not available right now.": "Sparade filter går inte att nå just nu.",
    "Saved filters are not available yet": "Sparade filter finns inte än",
    "You might also enjoy": "Du kanske också gillar", "Based on multiple films": "Utifrån flera filmer",
    "Movie graph": "Filmgraf", "Movie Graph": "Filmgraf", "Your pick": "Ditt val", "Your picks": "Dina val",
    "Choose 1 movie and get up to 8 like it.": "Välj en film och få upp till 8 liknande.",
    "Choose 2 or 3 movies and get one list that fits all of them.": "Välj 2 eller 3 filmer och få en lista som passar alla.",
    "Add a movie you love": "Lägg till en film du älskar", "Search above": "Sök ovan", "Results": "Resultat",
    "Add your movie above to see recommendations.": "Lägg till en film ovan för att se förslag.",
    "Add 2 movies above to get recommendations.": "Lägg till 2 filmer ovan för att få förslag.",
    "Find recommendations": "Hitta förslag", "Add 2 movies to continue.": "Lägg till 2 filmer för att fortsätta.",
    "Start movie": "Startfilm", "Pick a movie to drop into the similarity graph.": "Välj en film att börja grafen med.",
    "Explore the Movie Graph": "Utforska filmgrafen", "Drop or search": "Släpp eller sök",
    "Click any poster to grow its similar films. Drag to pan, scroll to zoom.": "Klicka på en affisch för att visa liknande filmer. Dra för att flytta, scrolla för att zooma.",
    "Share start": "Dela start", "Movie page": "Filmsida", "Mark watched": "Markera som sedd",
    "Filters": "Filter", "Tune genres": "Finjustera genrer", "Cinephile Classic": "Cineastklassiker",
    "Saved": "Sparade", "Save": "Spara", "Rating": "Betyg", "Year": "År", "My Rating": "Mitt betyg",
    "My rating": "Mitt betyg", "Any": "Alla", "Recommended by": "Rekommenderad av", "Famous fans": "Kända fans",
    "Browse by": "Bläddra efter", "BROWSE BY": "BLÄDDRA EFTER", "Genres": "Genrer", "Moods": "Stämning",
    "Themes": "Teman", "Style": "Stil", "Lists": "Listor", "Directors": "Regissörer", "Actors": "Skådisar",
    "Languages": "Språk", "Streaming": "Streaming", "Books": "Böcker", "More filters": "Fler filter",
    "Open on hover": "Öppna vid hovring", "Hover on": "Hovring på", "View results": "Visa resultat",
    "Reset": "Återställ", "Reset All Filters": "Återställ alla filter", "Active": "Aktiva", "ACTIVE": "AKTIVA",
    "List": "Lista", "Selected list": "Vald lista", "Hide": "Dölj", "Hide:": "Dölj:", "none": "inga", "None": "Inga",
    "Hide advanced": "Dölj avancerat", "Advanced": "Avancerat", "Show advanced": "Visa avancerat",
    "Popularity": "Popularitet", "Title": "Titel", "Duration": "Längd", "Relevance": "Relevans",
    "Date added": "Tillagd", "Release year": "Utgivningsår", "Ascending": "Stigande", "Descending": "Fallande",
    "Sort by": "Sortera efter", "Documentaries": "Dokumentärer", "Short films": "Kortfilmer", "Animation": "Animerat",
    "Movies I've watched": "Filmer jag har sett", "Movies on my watchlist": "Filmer på min bevakningslista",
    "Awards & Festivals": "Priser och festivaler", "Based on a book": "Baserad på en bok", "Keywords": "Nyckelord",
    "Writers": "Manusförfattare", "Composers": "Kompositörer", "Cinematographer": "Filmfotograf", "DP": "Foto",
    "Reviewed by": "Recenserad av", "Character driven": "Karaktärsdriven", "Plot driven": "Handlingsdriven",
    "How talky?": "Hur pratig?", "Swearing": "Svordomar", "Loading...": "Laddar …", "Clear": "Rensa",
    "Clear all": "Rensa alla", "Clear filters": "Rensa filter", "Clear all filters": "Rensa alla filter",
    "Apply": "Använd", "Done": "Klar", "Cancel": "Avbryt", "Show results": "Visa resultat", "Search": "Sök",
    "Search titles, people, tags": "Sök titlar, personer, taggar", "Search movies": "Sök filmer",
    "Active filters": "Aktiva filter", "Close filters": "Stäng filter", "Open filters": "Öppna filter",
    "Expand filters": "Visa filter", "Filter panel": "Filterpanel", "Reset filters": "Återställ filter",
    "Hide from results": "Dölj från resultaten", "Unpin filters": "Lossa filterpanelen", "Pin filters": "Fäst filterpanelen",
    "Poster size": "Affischstorlek", "Large posters": "Stora affischer", "Small posters": "Små affischer",
    "Earliest release year": "Tidigaste år", "Latest release year": "Senaste år",
    "Minimum site rating": "Lägsta betyg", "Maximum site rating": "Högsta betyg",
    "Minimum of my rating": "Lägsta av mitt betyg", "Maximum of my rating": "Högsta av mitt betyg",
    "Recommended by at least this many people": "Rekommenderad av minst så här många",
    "Keep More filters open": "Håll Fler filter öppna", "Open this panel automatically on hover": "Öppna panelen automatiskt vid hovring",
    "Hide animated movies (Animation or Anime)": "Dölj animerade filmer (animation eller anime)",
    "Hide movies you have marked watched or rated": "Dölj filmer du har sett eller betygsatt",
    "Filter windows open on hover. Switch to click only": "Filterfönster öppnas vid hovring. Byt till bara klick",
    "Filter windows above open on hover. Click to switch to click only.": "Filterfönstren ovan öppnas vid hovring. Klicka för att byta till bara klick.",
    "Sorted descending. Switch to ascending": "Fallande ordning. Byt till stigande",
    "Sorted ascending. Switch to descending": "Stigande ordning. Byt till fallande",
    "Choose theme": "Välj tema", "Browse & Filter Movies by Genre, Year & Rating": "Bläddra och filtrera filmer och serier",
    "Hide: none": "Dölj: inga", "Number of films": "Antal filmer", "Name": "Namn",
    "Next question": "Nästa fråga", "Final score": "Slutresultat", "Run again": "Spela igen", "Best": "Bästa",
    "New personal best": "Nytt personbästa!", "Share your result": "Dela ditt resultat", "Finished": "Klart",
    "Scoring your pick...": "Rättar ditt svar …", "Drawing next reel...": "Hämtar nästa fråga …",
    "Tallying your run...": "Räknar ihop poängen …", "Sign in to save your best score.": "Logga in för att spara ditt bästa resultat.",
    "Loading best score": "Hämtar bästa resultat", "Could not load the next question.": "Kunde inte hämta nästa fråga.",
    "Could not validate answer.": "Kunde inte rätta svaret.", "Show the plot": "Visa handlingen",
    "Show character name": "Visa rollfigur", "Quote": "Citat", "Answer to continue": "Svara för att fortsätta",
    "Seen films": "Sedda filmer", "All films": "Alla filmer", "Which films": "Vilka filmer", "HARD": "SVÅR", "EASY": "LÄTT",
    "Not enough films you have seen for this game yet": "Du har inte sett tillräckligt många filmer för det här spelet än",
    "Play with all films instead? Spoiler warning: rounds may involve films you have not seen.": "Spela med alla filmer i stället? Varning: rundorna kan handla om filmer du inte har sett.",
    "Play with all films instead? Spoiler warning: rounds may show clues from films you have not seen.": "Spela med alla filmer i stället? Varning: ledtrådarna kan komma från filmer du inte har sett.",
    "Play with all films": "Spela med alla filmer", "Leaderboard": "Topplista", "This week": "Den här veckan", "All time": "Totalt",
    "No scores yet. Win a round to be first.": "Inga poäng än. Vinn en runda och bli först.", "Sub-genres": "Undergenrer", "Themes": "Teman",
    "Which movie has these genres?": "Vilken film har de här genrerna?", "Pick the movie": "Välj filmen", "Next movie": "Nästa film",
    "The movie was": "Filmen var", "Reveal": "Visa svaret", "Wrong guesses": "Fel gissningar", "Try again": "Försök igen",
    "Type a movie title...": "Skriv en filmtitel …", "First try!": "Första försöket!", "Bonus: less famous film": "Bonus: mindre känd film",
    "Easy mode: half points": "Lätt nivå: halva poängen", "Finish this round to switch mode": "Avsluta rundan för att byta nivå",
    "Game mode": "Spelnivå", "Playing as a guest.": "Du spelar som gäst.", "Sign in to get on the leaderboard": "Logga in för att komma med på topplistan",
    "OUT OF GUESSES +0": "SLUT PÅ GISSNINGAR +0", "REVEALED +0": "AVSLÖJAD +0", "TIME'S UP +0": "TIDEN ÄR UTE +0",
    "CHECKING": "KONTROLLERAR", "LOADING": "LADDAR",
    "A miss reveals another still and the decade, then a third still and the director.": "En miss visar en bild till och decenniet, sedan en tredje bild och regissören.",
    "A miss reveals the decade and the genres, then the director.": "En miss visar decenniet och genrerna, sedan regissören.",
    "A miss reveals the decade, then the director.": "En miss visar decenniet, sedan regissören.",
    "A wrong pick reveals the director.": "Ett fel val visar regissören.",
    "A wrong pick reveals the genres and the director.": "Ett fel val visar genrerna och regissören.",
    "A wrong pick reveals the third still and the director.": "Ett fel val visar den tredje bilden och regissören.",
    "This round has expired. Load the next movie to keep playing.": "Rundan har gått ut. Hämta nästa film för att spela vidare.",
    "Cookies keep you signed in, and analytics show which pages work.": "Kakor håller dig inloggad, och statistiken visar vilka sidor som fungerar.",
    "Privacy Policy": "Integritetspolicy", "Watch on Amazon": "Se på Amazon", "Ask": "Fråga",
    "Find your next movie on Filmkväll": "Hitta din nästa film på Filmkväll", "Find your next movie": "Hitta din nästa film",
    "Describe your dilemma": "Hjälp mig hitta", "Describe it": "Hjälp mig hitta", "Watch the tour": "Se rundturen", "Advanced": "Avancerat",
    "Hide advanced": "Dölj avancerat", "View all": "Visa alla", "TSPDT Top 1000": "TSPDT topp 1000", "View list": "Visa listan",
    "Documentaries": "Dokumentärer", "Movie lists": "Filmlistor", "View all lists": "Visa alla listor",
    "From the critics' polls": "Från kritikeromröstningarna", "Shuffle": "Blanda", "Rated highest": "Högst betyg",
    "Great older films": "Äldre favoriter", "Sight and Sound Top 250": "Sight and Sound topp 250",
    "Most listed films": "Mest listade filmer", "Back to top": "Till toppen", "Product": "Produkt", "About": "Om",
    "How it works": "Så fungerar det", "Get the app": "Hämta appen", "Video tour": "Videorundtur", "Video Guides": "Videoguider",
    "Explore": "Utforska", "Franchises": "Filmserier", "For Film Critics": "För filmkritiker", "Contact": "Kontakt",
    "Legal": "Juridik", "Terms": "Villkor", "Disclaimer": "Ansvarsfriskrivning", "Sounds: Off": "Ljud: av", "Sounds: On": "Ljud: på",
    "Some content on this site is sourced from Wikipedia and is available under the": "En del innehåll på sidan kommer från Wikipedia och är tillgängligt under",
    "; additional terms may apply. Wikipedia® is a registered trademark of the Wikimedia Foundation, Inc.": "; ytterligare villkor kan gälla. Wikipedia® är ett registrerat varumärke som tillhör Wikimedia Foundation, Inc.",
    "Dialogue data via": "Dialogdata via",
    "This website uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB.": "Den här sajten använder TMDB och TMDB:s API men är inte godkänd, certifierad eller på annat sätt stödd av TMDB.",
    "Recently viewed": "Senast visade", "Random movie settings": "Inställningar för slumpad film", "Buy me a coffee": "Bjud på en kaffe",
    "Search movie or tv-show": "Sök film eller serie", "Open The Fixer chat": "Öppna The Fixer", "New chat": "Ny chatt",
    "Your chats": "Dina chattar", "Expand The Fixer chat": "Förstora The Fixer", "Minimize The Fixer": "Stäng The Fixer",
    "Copy message": "Kopiera meddelandet", "Report this answer": "Rapportera svaret", "Privacy details": "Integritetsdetaljer",
    "Open menu": "Öppna menyn", "Filters": "Filter", "Play Trailer": "Spela trailer", "Previous lists": "Föregående listor",
    "Save this list": "Spara listan", "Next lists": "Nästa listor", "Previous collections": "Föregående samlingar",
    "Next collections": "Nästa samlingar", "Previous awards and festivals": "Föregående priser och festivaler",
    "Next awards and festivals": "Nästa priser och festivaler", "Previous": "Föregående", "Mark this movie as watched": "Markera som sedd",
    "Rate this film": "Betygsätt filmen", "Rate": "Betygsätt", "Add to Watchlist": "Lägg till i bevakningslistan",
    "Remove from Watchlist": "Ta bort från bevakningslistan", "Magnifier View": "Förstoringsvy", "You might also enjoy": "Du kanske också gillar",
    "Click to un-mark as watched": "Klicka för att avmarkera som sedd", "Browse all": "Bläddra bland alla",
    "IMDb Top 250 movies": "IMDb Topp 250 filmer", "IMDb Top 250 TV shows": "IMDb Topp 250 serier",
    "TMDb Top rated TV": "TMDb högst rankade serier", "TMDb Top rated movies": "TMDb högst rankade filmer",
    "Collections": "Samlingar", "Awards and festivals": "Priser och festivaler", "Award winners": "Prisvinnare",
    "Festival winners": "Festivalvinnare", "Book Adaptations": "Bokfilmatiseringar", "Films from books": "Filmer från böcker",
    "BFI critics' poll": "BFI:s kritikeromröstning", "The critics' 1,000 greatest": "Kritikernas 1 000 bästa",
    "Academy Awards (Oscars)": "Oscarsgalan", "British Academy Film Awards (BAFTA)": "BAFTA", "Venice": "Venedig",
    "Answer": "Svara", "Next": "Nästa", "Run": "Poäng", "Round": "Runda", "This film": "Den här filmen",
    "Reveal bundle not ready": "Svaret är inte klart än", "Something went quiet.": "Något gick fel.", "Retry": "Försök igen"
  };
  var SV_ATTRS = ["placeholder", "aria-label", "title"];
  var SV_GENRE = { comedy: "komedi", drama: "drama", horror: "skräck", action: "action", thriller: "thriller", romance: "romantik",
    romantic: "romantik", animation: "animerade ", animated: "animerade ", "sci-fi": "sci-fi-", "science fiction": "sci-fi-",
    crime: "kriminal", war: "krigs", western: "western", documentary: "dokumentär", family: "familje", fantasy: "fantasy",
    mystery: "mysterie", adventure: "äventyrs", music: "musik", musical: "musikal", history: "historiska ", heist: "kupp",
    christmas: "jul", sports: "sport", sport: "sport", superhero: "superhjälte", zombie: "zombie", spy: "spion", disaster: "katastrof" };
  function svGenre(g) { var k = String(g).toLowerCase(); return SV_GENRE[k] != null ? SV_GENRE[k] : k + "-"; }
  function svWord(t) {
    if (SV[t]) return SV[t];
    var m = /^Hide: (.+)$/.exec(t); if (m) return "Dölj: " + (SV[m[1]] || m[1]);
    m = /^(\d[\d,.\s]*) results?$/i.exec(t); if (m) return m[1] + " träffar";
    m = /^Not quite\. That quote is from (.+)\.$/.exec(t); if (m) return "Fel. Rätt svar är " + m[1] + ".";
    m = /^Round (\d+)$/.exec(t); if (m) return "Runda " + m[1];
    m = /^Next round \((\d+\/\d+)\)$/.exec(t); if (m) return "Nästa runda (" + m[1] + ")";
    m = /^(\d+) ?pts?$/.exec(t); if (m) return m[1] + " p";
    m = /^(\d+) movies?( ·)?$/.exec(t); if (m) return m[1] + " filmer" + (m[2] || "");
    m = /^Best movies about (.+)$/.exec(t); if (m) return "Bästa filmerna om " + m[1];
    m = /^Best (.+?) movies of the (\d{4})s$/.exec(t); if (m) return "Bästa " + svGenre(m[1]) + "filmerna från " + m[2] + "-talet";
    m = /^Best (.+?) movies$/.exec(t); if (m) return "Bästa " + svGenre(m[1]) + "filmerna";
    m = /^Tonight's theme: (.+?) movies$/.exec(t); if (m) return "Kvällens tema: " + svGenre(m[1]) + "filmer";
    m = /^New in (\d{4})$/.exec(t); if (m) return "Nytt " + m[1];
    m = /^Top (\d+) ·$/.exec(t); if (m) return "Topp " + m[1] + " ·";
    m = /^The (\d{4})s$/.exec(t); if (m) return m[1] + "-talet";
    m = /^Site rating: (.+)$/.exec(t); if (m) return "Betyg: " + m[1];
    m = /^Show (\d+) more$/.exec(t); if (m) return "Visa " + m[1] + " till";
    if (/Up to \d+ searches a day\./.test(t)) return t.replace(/\.?\. Up to (\d+) searches a day\./g, ". Upp till $1 sökningar per dag.");
    m = /^STREAK (\d+)$/.exec(t); if (m) return "SVIT " + m[1];
    m = /^CORRECT! \+(\d+)$/.exec(t); if (m) return "RÄTT! +" + m[1];
    m = /^Guessed on try (\d+)$/.exec(t); if (m) return "Gissade rätt på försök " + m[1];
    m = /^(\d+) seconds? to spare$/.exec(t); if (m) return m[1] + " sekunder över";
    m = /^(\d+) seconds left$/.exec(t); if (m) return m[1] + " sekunder kvar";
    m = /^(\d+) picks? left$/.exec(t); if (m) return m[1] + " val kvar";
    m = /^Only (\d+) of the (\d+) needed work here\. (.*)$/.exec(t); if (m) return "Bara " + m[1] + " av de " + m[2] + " som behövs fungerar här. Betygsätt filmer eller markera dem som sedda för att låsa upp rundor från din egen lista.";
    return null;
  }
  function svRoots() {
    var roots = Array.prototype.slice.call(document.querySelectorAll(".movies-filter-sidebar, [role=listbox], [role=menu], [role=dialog], [data-radix-popper-content-wrapper]"));
    if (/^\/(movies|discover)(\/quote-quiz)?\/?$/.test(location.pathname) || /^\/play\//.test(location.pathname)) { var mn = document.querySelector("main"); if (mn) roots.push(mn); }
    if (location.pathname === "/") document.querySelectorAll('#root main, #root footer, [aria-label="Cookie notice"], [aria-label="The Fixer chat"]').forEach(function (n) { roots.push(n); });
    return roots;
  }
  function svSkip(n) { return n.closest && n.closest('a[href^="/movies/"], #fd-top10, #fd-media-chips, .fd-local-root, [contenteditable]'); }
  function translateSv() {
    svRoots().forEach(function (r) {
      var w = document.createTreeWalker(r, NodeFilter.SHOW_TEXT), n;
      while ((n = w.nextNode())) {
        var raw = n.nodeValue; if (!raw || raw.length > 160) continue;
        var t = raw.trim(); if (!t || !/[A-Za-z]/.test(t)) continue;
        var sv = svWord(t); if (!sv || sv === t || svSkip(n.parentElement)) continue;   // sv === t: skriv inte samma text (gav ändlös observer-loop)
        n.nodeValue = raw.replace(t, sv);
      }
      r.querySelectorAll("[placeholder],[aria-label],[title]").forEach(function (e) {
        if ((svSkip(e) && e.tagName !== "BUTTON") || e.tagName === "SECTION") return;   // sektionernas aria-label används som krokar (t.ex. Collections)
        SV_ATTRS.forEach(function (a) { var v = e.getAttribute(a); var sv = v && svWord(v.trim()); if (sv && sv !== v) e.setAttribute(a, sv); });
      });
    });
  }
  /* Originalets "Movie Wrapped"-kort: svenska och länk till vår egen sida Ditt filmår */
  if (/^\/wrapped\/?$/.test(location.pathname)) location.replace("/ditt-filmar");
  function patchWrapped() {
    if (/^\/wrapped\/?$/.test(location.pathname)) { inAppGo("/ditt-filmar"); return; }
    document.querySelectorAll('main a[href="/wrapped"]').forEach(function (a) {
      if (a.dataset.fdWrapped) return;
      a.dataset.fdWrapped = "1";
      a.setAttribute("href", "/ditt-filmar");
      a.textContent = "Visa mitt filmår";
      a.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); inAppGo("/ditt-filmar"); }, true);
      var box = a.parentElement;
      var h = box && box.querySelector("h3");
      if (h) h.textContent = "Ditt filmår " + new Date().getFullYear();
      var sub = h && h.nextElementSibling;
      if (sub && sub.tagName === "P") {
        var m = /^(\d+) movies? rated/.exec(sub.textContent || "");
        sub.textContent = m ? m[1] + (m[1] === "1" ? " film betygsatt" : " filmer betygsatta") + " hittills i år. Se din sammanfattning."
                            : "Betygsätt filmer under året och se din sammanfattning växa fram.";
      }
    });
  }

  var svQueued = false;
  new MutationObserver(function () {
    if (svQueued) return; svQueued = true;
    requestAnimationFrame(function () { svQueued = false; translateSv(); patchWrapped(); });
  }).observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["placeholder", "aria-label", "title"] });

  var patchQueued = false;
  function runPatches() {
    patchQueued = false; backDirty = true;
    patchAuthDialog(); scheduleCleanup(); hideServicePicker(); patchUserMenu(); patchMobileChrome(); hideExtraLinks(); patchLogo(); addDilemmaScope();
    addTvNav(); tvTexts(); addNavLink(); hideRandomButtons(); markLatestSeen(); patchCollections(); hidePicks(); hideWatchBox();
    markPlexPosters(); hideCardWatchlist(); patchLeaving();
  }
  new MutationObserver(function () {
    // Högst en gång per bildruta – tidigare kördes ~17 funktioner för varje enskild DOM-ändring
    if (patchQueued) return; patchQueued = true;
    requestAnimationFrame(runPatches);
  })
    .observe(document.documentElement, { childList: true, subtree: true });

  /* ---------- Dilemma solver: välj om den letar i Plex eller även i TMDB ---------- */
  function getScope() {
    var m = /(?:^|; )fd_dilemma_scope=(plex|tmdb|all)/.exec(document.cookie);
    return m ? m[1] : null;
  }
  function setScope(v) {
    document.cookie = "fd_dilemma_scope=" + v + "; path=/; max-age=31536000; SameSite=Lax";
  }

  var SCOPES = [["plex", "Bara Plex"], ["tmdb", "Bara TMDB/IMDb"], ["all", "Båda"]];

  function buildScope(id) {
    var current = getScope() || (cfg && cfg.plex_library_count ? "plex" : "all");
    var group = el("div", { id: id, class: "fd-scope", role: "radiogroup", "aria-label": "Var ska den leta?" });
    group.appendChild(el("span", { class: "fd-scope-label", text: "Sök bland" }));
    SCOPES.forEach(function (o) {
      var label = o[0] === "tmdb" && cfg && cfg.tvdb ? "Bara TMDB/IMDb/TVDB" : o[1];
      var b = el("button", { type: "button", role: "radio", class: "fd-scope-opt", "aria-checked": String(o[0] === current), text: label });
      if (o[0] === "plex" && cfg && !cfg.plex_library_count) { b.disabled = true; b.title = "Plex-biblioteket är inte synkat än"; }
      b.addEventListener("click", function () {
        setScope(o[0]);
        document.querySelectorAll(".fd-scope:not(.fd-media)").forEach(function (g) {
          g.querySelectorAll(".fd-scope-opt").forEach(function (x, i) { x.setAttribute("aria-checked", String(SCOPES[i][0] === o[0])); });
        });
      });
      group.appendChild(b);
    });
    if (!getScope()) setScope(current);
    return group;
  }

  var MEDIA = [["movie", "Filmer"], ["tv", "TV-serier"], ["both", "Båda"]];
  function getMedia() {
    var m = /(?:^|; )fd_dilemma_media=(movie|tv|both)/.exec(document.cookie);
    return m ? m[1] : null;
  }
  function setMedia(v) {
    document.cookie = "fd_dilemma_media=" + v + "; path=/; max-age=31536000; SameSite=Lax";
  }
  function buildMedia() {
    var current = getMedia() || "movie";
    var group = el("div", { class: "fd-scope fd-media", role: "radiogroup", "aria-label": "Vad vill du se?" });
    group.appendChild(el("span", { class: "fd-scope-label", text: "Visa" }));
    MEDIA.forEach(function (o) {
      var b = el("button", { type: "button", role: "radio", class: "fd-scope-opt", "aria-checked": String(o[0] === current), text: o[1] });
      b.addEventListener("click", function () {
        setMedia(o[0]);
        document.querySelectorAll(".fd-media").forEach(function (g) {
          g.querySelectorAll(".fd-scope-opt").forEach(function (x, i) { x.setAttribute("aria-checked", String(MEDIA[i][0] === o[0])); });
        });
      });
      group.appendChild(b);
    });
    if (!getMedia()) setMedia(current);
    return group;
  }
  function buildChoices(id) {
    var wrap = el("div", { id: id, class: "fd-choices" });
    wrap.appendChild(buildMedia());
    wrap.appendChild(buildScope(id + "-scope"));
    return wrap;
  }

  function addDilemmaScope() {
    if (!cfg) return;
    // 1) Rutan som poppar upp från menyn ("What are you in the mood for?")
    document.querySelectorAll('[role="dialog"]').forEach(function (dlg) {
      if (dlg.querySelector(".fd-choices") || !visible(dlg)) return;
      var q = Array.prototype.filter.call(dlg.querySelectorAll("h1, h2, h3"), function (h) {
        return /in the mood for|vad är du sugen på/i.test(h.textContent || "");
      })[0];
      if (q) q.insertAdjacentElement("beforebegin", buildChoices("fd-dilemma-scope-dlg"));
    });
    // 2) Sidan /dilemma
    if (!/^\/(ka\/)?(dilemma|tv-forslag)(\/|$)/.test(location.pathname)) {
      var old = document.getElementById("fd-dilemma-scope");
      if (old) old.remove();
      return;
    }
    if (document.getElementById("fd-dilemma-scope")) return;
    var heads = Array.prototype.slice.call(document.querySelectorAll("main h1, main h2"));
    var head = heads.filter(function (h) { return visible(h) && /vad ska jag se|filmförslag|tv-förslag|dilemma/i.test(h.textContent || ""); })[0];
    if (head) head.insertAdjacentElement("afterend", buildChoices("fd-dilemma-scope"));
  }

  /* Ny filmikon i loggan (ersätter originalets "D") */
  // Loggan: biobiljett i guld (samma som favicon.svg)
  var logoN = 0;
  function logoSvg() {
    var id = "fk-gold-" + (++logoN);
    return '<defs><linearGradient id="' + id + '" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#FFD84D"/>' +
      '<stop offset="1" stop-color="#F0A800"/></linearGradient></defs>' +
      '<path d="M8 12h48a4 4 0 0 1 4 4v9a7 7 0 0 0 0 14v9a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4v-9a7 7 0 0 0 0-14v-9a4 4 0 0 1 4-4z" fill="url(#' + id + ')"/>' +
      '<path d="M44 15v34" stroke="#141000" stroke-width="2" stroke-dasharray="3 3" opacity=".5"/>' +
      '<path d="M19 22.5 33 32 19 41.5z" fill="#141000"/>';
  }
  function patchLogo() {
    document.querySelectorAll("svg.fd-logo, svg.fd-mq-logo").forEach(function (svg) {
      if (svg.getAttribute("data-fd-logo") === "1") return;
      svg.setAttribute("viewBox", "0 0 64 64");
      svg.innerHTML = logoSvg();
      svg.setAttribute("data-fd-logo", "1");
    });
  }

  /* ---------- Plex-ruta på filmsidor ---------- */
  function movieIdFromPath() {
    var m = /^\/(?:ka\/)?movies\/(\d+)/.exec(location.pathname);
    return m ? Number(m[1]) : null;
  }

  function visible(n) {
    return n && n.getClientRects().length > 0 && getComputedStyle(n).visibility !== "hidden";
  }

  function findAnchor() {
    // Sidan har både mobil- och datorlayout; välj den som syns just nu
    var metas = document.querySelectorAll(".fd-meta-item");
    for (var i = 0; i < metas.length; i++) {
      if (visible(metas[i]) && metas[i].parentElement) return metas[i].parentElement;
    }
    var h1s = document.querySelectorAll("h1");
    for (var j = 0; j < h1s.length; j++) {
      if (visible(h1s[j])) return h1s[j].parentElement;
    }
    return null;
  }

  /* Bygger Plex-rutan: "Watch on Plex" om titeln finns i Plex, annars "Request movie/show" */
  /* Klickbara märken till titelns sida på TMDB, IMDb (med betyg) och TheTVDB */
  function linkBadges(st, children) {
    children.fdLinks = true;
    var links = st.links && st.links.length ? st.links : null;
    if (!links) {
      if (!st.on_plex) children.push(el("span", { class: "fd-plex-badge fd-plex-src-tmdb", text: "Endast TMDB" }));
      return;
    }
    links.forEach(function (l) {
      var t = (st.on_plex ? "" : (l.site === "tmdb" ? "Endast " : "")) + l.label + " ↗";
      children.push(el("a", { class: "fd-plex-badge fd-ext-link fd-ext-" + l.site, href: l.url, target: "_blank",
        rel: "noopener noreferrer", text: t,
        title: l.votes ? "Öppna på IMDb (" + l.votes.toLocaleString("sv-SE") + " röster)" : "Öppna på " + l.label }));
    });
  }

  function buildPlexBox(mid, st, id, extraClass) {
    var isTv = st.media_type === "tv";
    var children = [];
    if (st.on_plex) {
      if (window.fdPlay && st.plex_rating_key) {
        var w = el("button", { class: "fd-plex-btn fd-plex-primary", type: "button" },
          [el("span", { class: "fd-plex-icon", text: "▶" }), el("span", { text: "Spela" })]);
        w.addEventListener("click", function () { window.fdPlay(st.plex_rating_key); });
        children.push(w);
      }
      if (st.plex_url) {   // e-postkonton har inget Plex-konto: bara Watch
        children.push(el("a", {
          class: "fd-plex-btn" + (window.fdPlay && st.plex_rating_key ? "" : " fd-plex-primary"),
          href: st.plex_url, target: "_blank", rel: "noopener"
        }, [el("span", { text: "Öppna i Plex" })]));
      }
      children.push(el("span", { class: "fd-plex-badge fd-plex-src-plex", text: "Finns i Plex" }));
      if (st.watched) children.push(el("span", { class: "fd-plex-badge fd-plex-seen", text: "✓ Sedd" }));
      if (st.logged_in !== false) {
        var rep = el("button", { type: "button", class: "fd-plex-link fd-report-link", text: "⚑ Rapportera problem" });
        rep.addEventListener("click", function () {
          window.fdReport({ movie_id: mid, rating_key: st.plex_rating_key, is_show: isTv,
                            title: (document.querySelector("main h1") || {}).textContent || "" });
        });
        children.push(rep);
      }
    } else if (!st.logged_in) {
      linkBadges(st, children);
      children.push(el("a", { class: "fd-plex-btn", href: loginUrl(), text: "Logga in via Plex för att önska" }));
    } else if (st.can_request === false) {
      linkBadges(st, children);
      children.push(el("span", { class: "fd-plex-note", text: "Finns inte i biblioteket." }));
    } else if (st.request_status && st.request_status !== "failed") {
      var label = {
        pending: st.request_backend === "seerr" ? "Önskad – väntar på godkännande" : "Önskad – väntar på att läggas till",
        sent: "Önskad – på väg",
        declined: "Nekad",
        watchlist: "På din Plex-watchlist",
        available: "Tillagd i Plex"
      }[st.request_status] || "Önskad";
      linkBadges(st, children);
      children.push(el("span", { class: "fd-plex-badge fd-plex-wish", text: "★ " + label }));
      var wt = st.wanted;
      if (wt && !wt.requested) {
        // Någon annan har redan önskat titeln: rösta i stället för att önska (kostar inget av veckogränsen)
        var vb = el("button", { class: "fd-plex-btn" + (wt.voted ? "" : " fd-plex-primary"), type: "button" },
          [el("span", { class: "fd-plex-icon", text: wt.voted ? "✓" : "+1" }),
           el("span", { text: wt.voted ? "Du vill också se · " + wt.votes : "Jag vill också se · " + wt.votes })]);
        vb.title = wt.voted ? "Ta tillbaka din röst" : "Rösta upp önskan. Det kostar inget av dina önskningar.";
        vb.addEventListener("click", async function () {
          vb.disabled = true;
          var r = await api("/api/local/wanted/" + mid + "/vote", { method: wt.voted ? "DELETE" : "POST" });
          delete statusCache[mid];
          if (!r.ok) { vb.disabled = false; alert((r.data && r.data.detail) || "Det gick inte att rösta."); }
          refreshBox(true);
        });
        children.push(vb);
      } else if (wt && wt.votes > 1) {
        children.push(el("span", { class: "fd-plex-note", text: (wt.votes - 1) + " till vill också se den" }));
      }
      children.push(el("a", { class: "fd-plex-link", href: wt && !wt.requested ? "/requests?scope=wanted" : "/requests",
                              text: wt && !wt.requested ? "Mest önskat" : "Mina önskemål" }));
    } else if (st.request_quota && st.request_quota.limit && st.request_quota.left === 0) {
      linkBadges(st, children);
      var nf = st.request_quota.next_free ? new Date(st.request_quota.next_free * 1000) : null;
      children.push(el("span", { class: "fd-plex-note", text: "Du har använt dina " + st.request_quota.limit +
        " önskningar den här veckan." + (nf ? " Nästa blir ledig " + nf.toLocaleString("sv-SE", { weekday: "long", hour: "2-digit", minute: "2-digit" }) + "." : "") }));
    } else {
      var reqLabel = isTv ? "Önska serie" : "Önska film";
      var btn = el("button", { class: "fd-plex-btn fd-plex-primary", type: "button" },
        [el("span", { class: "fd-plex-icon", text: "+" }), el("span", { text: reqLabel })]);
      btn.addEventListener("click", async function () {
        btn.disabled = true;
        btn.lastChild.textContent = "Skickar …";
        var r = await api("/api/local/requests", { method: "POST", body: { movie_id: mid } });
        delete statusCache[mid];
        if (!r.ok) {
          btn.disabled = false;
          btn.lastChild.textContent = reqLabel;
          alert((r.data && r.data.detail) || "Det gick inte att skicka önskan.");
        }
        refreshBox(true);
      });
      children.push(btn);
      linkBadges(st, children);
      if (st.request_quota && st.request_quota.limit) {
        children.push(el("span", { class: "fd-plex-note", text: st.request_quota.left + " av " + st.request_quota.limit +
          " önskningar kvar den här veckan" + (st.request_via ? " · går till " + st.request_via : "") }));
      } else if (st.request_via) {
        children.push(el("span", { class: "fd-plex-note", text: "Går till " + st.request_via }));
      }
      if (st.request_status === "failed") {
        children.push(el("span", { class: "fd-plex-note fd-plex-err", text: "Förra försöket misslyckades." }));
      }
    }
    if (!children.fdLinks) linkBadges(st, children);
    if (st.logged_in && !extraClass && st.collection) {
      children.push(el("a", { class: "fd-plex-link fd-coll-link", href: "/filmserier/" + st.collection.id,
        text: "Del " + st.collection.pos + " av " + st.collection.count + " i " + st.collection.name + " ›" }));
    }
    if (st.logged_in && !extraClass) {
      children.push(el("a", { class: "fd-plex-link fd-cmp-link", href: "/jamfor?a=" + mid, text: "⇄ Jämför" }));
    }
    if (st.logged_in && !extraClass) {
      var al = el("button", { type: "button", class: "fd-plex-link fd-addlist-open", text: "+ Lägg till i lista" });
      al.addEventListener("click", function () { openAddToList(mid); });
      children.push(al);
    }
    if (st.is_admin && st.logged_in) {
      // Admin: koppla titeln för hand när Plex har matchat filmen fel eller inte alls
      var lk = el("button", { type: "button", class: "fd-plex-link fd-plink-open",
        text: st.on_plex ? "Fel titel i Plex? Koppla om" : "🔗 Finns i Plex? Koppla" });
      lk.addEventListener("click", function () { openPlexLink(mid, st); });
      children.push(lk);
    }
    return el("div", { id: id, class: "fd-plex-box " + (extraClass || ""), "data-mid": String(mid),
                       "data-state": JSON.stringify(st) }, children);
  }

  /* Lägg titeln i en egen lista (Mina listor) */
  function openAddToList(mid) {
    var old = document.getElementById("fd-plink"); if (old) old.remove();
    var title = ((document.querySelector("main h1") || {}).textContent || "").trim();
    var bg = el("div", { id: "fd-plink", class: "fd-plink-bg" });
    var box = el("div", { class: "fd-plink fd-addlist", role: "dialog", "aria-modal": "true", "aria-label": "Lägg till i lista" });
    bg.appendChild(box);
    function close() { bg.remove(); document.removeEventListener("keydown", onKey); }
    function onKey(e) { if (e.key === "Escape") close(); }
    document.addEventListener("keydown", onKey);
    bg.addEventListener("click", function (e) { if (e.target === bg) close(); });
    var head = el("div", { class: "fd-plink-h" }, [el("strong", { text: "Lägg till i lista" })]);
    var x = el("button", { type: "button", class: "fd-plink-x", "aria-label": "Stäng", text: "✕" });
    x.addEventListener("click", close); head.appendChild(x); box.appendChild(head);
    if (title) box.appendChild(el("p", { class: "fd-plink-tip", text: title }));
    var list = el("ul", { class: "fd-addlist-list" }); box.appendChild(list);
    var form = el("form", { class: "fd-plink-form" });
    var inp = el("input", { type: "text", maxlength: "80", placeholder: "Ny lista …", "aria-label": "Namn på ny lista" });
    var mk = el("button", { type: "submit", class: "fd-plex-btn", text: "Skapa" });
    form.appendChild(inp); form.appendChild(mk); box.appendChild(form);
    var msg = el("p", { class: "fd-plink-msg", role: "status" }); box.appendChild(msg);
    box.appendChild(el("a", { class: "fd-plex-link fd-addlist-all", href: "/mina-listor", text: "Mina listor →" }));
    document.body.appendChild(bg);
    var save = el("button", { type: "button", class: "fd-plex-btn fd-plex-primary fd-addlist-save", text: "Spara" });
    box.insertBefore(save, form);
    var lists = [];
    function draw() {
      list.innerHTML = "";
      if (!lists.length) list.appendChild(el("li", { class: "fd-addlist-empty", text: "Du har inga listor än. Skriv ett namn nedan." }));
      lists.forEach(function (l) {
        var cb = el("input", { type: "checkbox" }); cb.checked = l.want;
        cb.addEventListener("change", function () { l.want = cb.checked; });
        list.appendChild(el("li", {}, [el("label", {}, [cb, el("span", { text: l.name }), el("small", { text: (l.shared ? "👥 " : "🔒 ") + l.count })])]));
      });
      save.hidden = !lists.length;
    }
    async function load(keep) {
      msg.textContent = "Hämtar dina listor …";
      var r = await api("/api/local/my-lists/for-movie/" + mid);
      if (!r.ok) { msg.textContent = (r.data && r.data.detail) || "Det gick inte att hämta listorna."; return; }
      var prev = {}; lists.forEach(function (l) { prev[l.id] = l.want; });
      lists = r.data.lists.map(function (l) { l.want = keep && l.id in prev ? prev[l.id] : l.has; return l; });
      msg.textContent = ""; draw();
    }
    // Spara: lägg till i de ikryssade listorna, ta bort ur de urkryssade, och stäng rutan
    save.addEventListener("click", async function () {
      var todo = lists.filter(function (l) { return l.want !== l.has; });
      save.disabled = true; save.textContent = "Sparar …";
      for (var i = 0; i < todo.length; i++) {
        var l = todo[i];
        var r = l.want ? await api("/api/local/my-lists/" + l.id + "/movies", { method: "POST", body: { movie_id: mid } })
                       : await api("/api/local/my-lists/" + l.id + "/movies/" + mid, { method: "DELETE" });
        if (!r.ok) { save.disabled = false; save.textContent = "Spara"; msg.textContent = (r.data && r.data.detail) || "Det gick inte att spara i " + l.name + "."; return; }
        l.has = l.want;
      }
      var inl = lists.filter(function (l) { return l.has; });
      close();
      flash(inl.length ? "✓ Sparad i " + (inl.length === 1 ? inl[0].name : inl.length + " listor") : (todo.length ? "✓ Borttagen ur listan" : ""));
    });
    function flash(text) {
      var btn = document.querySelector(".fd-addlist-open");
      if (!btn || !text) return;
      btn.textContent = text; btn.classList.add("fd-addlist-ok");
      setTimeout(function () { btn.textContent = "+ Lägg till i lista"; btn.classList.remove("fd-addlist-ok"); }, 3500);
    }
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      var name = inp.value.trim(); if (!name) { inp.focus(); return; }
      mk.disabled = true;
      var r = await api("/api/local/my-lists", { method: "POST", body: { name: name, movie_id: mid } });
      mk.disabled = false;
      if (!r.ok) { msg.textContent = (r.data && r.data.detail) || "Det gick inte att skapa listan."; return; }
      close(); flash("✓ Sparad i " + name);
    });
    load();
  }

  /* Admin: sök i Plex-biblioteken och koppla titeln på sidan till rätt Plex-titel */
  window.fdPlexLink = function (mid, opts) { openPlexLink(mid, null, opts); };   // Önskemål → Nedladdningar
  function openPlexLink(mid, st, opts) {
    opts = opts || {};
    var old = document.getElementById("fd-plink"); if (old) old.remove();
    var title = opts.title || ((document.querySelector("main h1") || {}).textContent || "").trim();
    var bg = el("div", { id: "fd-plink", class: "fd-plink-bg" });
    var box = el("div", { class: "fd-plink", role: "dialog", "aria-modal": "true", "aria-label": "Koppla till titel i Plex" });
    bg.appendChild(box);
    function close() { bg.remove(); document.removeEventListener("keydown", onKey); }
    function onKey(e) { if (e.key === "Escape") close(); }
    document.addEventListener("keydown", onKey);
    bg.addEventListener("click", function (e) { if (e.target === bg) close(); });
    var head = el("div", { class: "fd-plink-h" }, [el("strong", { text: "Koppla till titel i Plex" })]);
    var x = el("button", { type: "button", class: "fd-plink-x", "aria-label": "Stäng", text: "✕" });
    x.addEventListener("click", close); head.appendChild(x); box.appendChild(head);
    box.appendChild(el("p", { class: "fd-plink-tip", text: "Välj titeln i Plex som är " + (title || "den här titeln") +
      ". Kopplingen gäller även efter kommande synkar. Tips: du kan klistra in adressen till filmen från Plex." }));
    var form = el("form", { class: "fd-plink-form" });
    var inp = el("input", { type: "search", placeholder: "Titel, eller länk från Plex", "aria-label": "Sök i Plex" });
    var go = el("button", { type: "submit", class: "fd-plex-btn", text: "Sök" });
    form.appendChild(inp); form.appendChild(go); box.appendChild(form);
    var list = el("ul", { class: "fd-plink-list" }); box.appendChild(list);
    var msg = el("p", { class: "fd-plink-msg", role: "status" }); box.appendChild(msg);
    document.body.appendChild(bg);
    async function find(q) {
      list.innerHTML = ""; msg.textContent = "Söker i Plex …";
      var r = await api("/api/local/movies/" + mid + "/plex-candidates" + (q ? "?q=" + encodeURIComponent(q) : ""));
      if (!r.ok) { msg.textContent = (r.data && r.data.detail) || "Det gick inte att söka i Plex."; return; }
      if (!q && !inp.value) inp.value = r.data.query;
      msg.textContent = r.data.results.length ? "" : "Inget i Plex matchar \u201d" + r.data.query + "\u201d. Prova ett kortare ord eller klistra in länken.";
      r.data.results.forEach(function (c) {
        var li = el("li");
        li.appendChild(el("img", { alt: "", loading: "lazy", src: c.thumb || "/favicon.svg?v=4" }));
        var info = [c.library, c.seasons ? c.seasons + (c.seasons === 1 ? " säsong" : " säsonger") : null,
          c.linked_other ? "nu kopplad till " + c.linked_other : (c.current ? null : "inte kopplad")].filter(Boolean).join(" · ");
        li.appendChild(el("div", { class: "fd-plink-t" }, [el("strong", { text: c.title + (c.year ? " (" + c.year + ")" : "") }),
          el("span", { text: info })]));
        if (c.current) li.appendChild(el("span", { class: "fd-plink-cur", text: "Kopplad" }));
        else {
          var b = el("button", { type: "button", class: "fd-plex-btn fd-plex-primary", text: "Koppla" });
          b.addEventListener("click", async function () {
            b.disabled = true; b.textContent = "Kopplar …";
            var res = await api("/api/local/movies/" + mid + "/plex-link", { method: "POST", body: { rating_key: c.rating_key } });
            if (!res.ok) { b.disabled = false; b.textContent = "Koppla"; msg.textContent = (res.data && res.data.detail) || "Det gick inte att koppla."; return; }
            delete statusCache[mid];
            close(); refreshBox(true);
            if (opts.onDone) opts.onDone();
          });
          li.appendChild(b);
        }
        list.appendChild(li);
      });
    }
    form.addEventListener("submit", function (e) { e.preventDefault(); find(inp.value.trim()); });
    inp.addEventListener("paste", function () { setTimeout(function () { if (/library(\/|%2F)metadata/i.test(inp.value)) find(inp.value.trim()); }, 0); });
    find("");
    setTimeout(function () { inp.focus(); }, 0);
  }

  function upToDate(node, mid, st) {
    return node && node.isConnected && visible(node) && node.getAttribute("data-mid") === String(mid) &&
      node.getAttribute("data-state") === JSON.stringify(st);
  }

  function renderBox(mid, st) {
    var old = document.getElementById("fd-plex-box");
    if (upToDate(old, mid, st)) return;
    if (old) old.remove();
    if (!st || !st.plex_configured) return;
    // Egen detaljvy (views.js): rutan hamnar i vyns knappfält
    var slot = document.querySelector(".fd-dv-slot");
    if (slot) {
      var box = buildPlexBox(mid, st, "fd-plex-box");
      slot.innerHTML = ""; slot.appendChild(box);
      if (window.fdDvDecorate) window.fdDvDecorate(box, st);
      return;
    }
    var anchor = findAnchor();
    if (!anchor) return;
    anchor.insertAdjacentElement("afterend", buildPlexBox(mid, st, "fd-plex-box"));
  }

  /* Dilemma solver: byt streamingknappen (Apple TV/Amazon m.fl.) mot Plex-knappen */
  function dilemmaPick() {
    var titles = document.querySelectorAll('[data-testid="pick-title"] a[href^="/movies/"]');
    for (var i = 0; i < titles.length; i++) {
      if (visible(titles[i])) {
        var m = /\/movies\/(\d+)/.exec(titles[i].getAttribute("href"));
        if (m) return Number(m[1]);
      }
    }
    return null;
  }

  function renderDilemma(mid, st) {
    var block = null;
    var blocks = document.querySelectorAll('[data-testid="pick-buttons-block"]');
    for (var i = 0; i < blocks.length; i++) if (visible(blocks[i]) || blocks[i].querySelector('[data-testid^="watch-"]')) { block = blocks[i]; break; }
    // Göm originalets streaming-/affiliateknappar i kortet
    if (block) {
      block.querySelectorAll('[data-testid^="watch-"], a[target="_blank"]').forEach(function (n) {
        if (!n.closest(".fd-plex-box")) n.style.display = "none";
      });
    }
    if (!st || !st.plex_configured) return;
    var old = document.getElementById("fd-dilemma-plex");
    if (upToDate(old, mid, st)) return;
    if (old) old.remove();
    var box = buildPlexBox(mid, st, "fd-dilemma-plex", "fd-plex-compact");
    if (block) {
      block.style.display = "";
      block.insertBefore(box, block.firstChild);
    } else {
      var reasons = document.querySelector('[data-testid="dilemma-reasons"]');
      var title = document.querySelector('[data-testid="pick-title"]');
      var anchor = reasons || (title && title.parentElement && title.parentElement.parentElement);
      if (anchor) anchor.insertAdjacentElement("afterend", box);
    }
  }

  /* Dilemma solver: dölj tjänstväljaren ("Any service") */
  function hideServicePicker() {
    if (!/^\/(ka\/)?(dilemma|tv-forslag)(\/|$)/.test(location.pathname)) return;
    document.querySelectorAll('main button[aria-haspopup="true"]').forEach(function (b) {
      if (b.closest(".fd-plex-box, #fd-dilemma-scope")) return;
      if (/service/i.test(b.textContent || "") || b.querySelector("img")) {
        var wrap = b.parentElement && b.parentElement.childElementCount === 1 ? b.parentElement : b;
        hide(wrap);
      }
    });
  }

  window.fdRefreshBox = function (force) { return refreshBox(force); };
  async function refreshBox(force) {
    var onDilemma = /^\/(ka\/)?(dilemma|tv-forslag)(\/|$)/.test(location.pathname);
    var mid = onDilemma ? dilemmaPick() : movieIdFromPath();
    if (!mid) {
      var old = document.getElementById("fd-plex-box");
      if (old) old.remove();
      return;
    }
    if (force || !statusCache[mid]) {
      var r = await api("/api/local/movies/" + mid + "/status");
      if (!r.ok) return;
      statusCache[mid] = r.data;
    }
    if (onDilemma) {
      if (dilemmaPick() === mid) renderDilemma(mid, statusCache[mid]);
    } else if (movieIdFromPath() === mid) {
      renderBox(mid, statusCache[mid]);
    }
  }

  /* ---------- Menylänkar: Plex (med bibliotek) och Önskningar ---------- */
  var plexSections = null;
  var sectionsLoading = false;

  function loadSections() {
    if (plexSections || sectionsLoading) return;
    sectionsLoading = true;
    api("/api/local/plex/sections").then(function (r) {
      sectionsLoading = false;
      if (r.ok && Array.isArray(r.data)) { plexSections = r.data; fillPlexMenu(); }
    }).catch(function () { sectionsLoading = false; });
  }

  var LATEST = [["/senaste/filmer", "Senaste filmer"], ["/senaste/serier", "Senaste serier"],
                ["/senaste/svenska-filmer", "Svenska filmer"], ["/senaste/svenska-serier", "Svenska serier"],
                ["/senaste/barnfilmer", "Barnfilmer"], ["/senaste/barnserier", "Barnserier"]];
  var plexNew = null;

  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* privat läge */ } }

  function loadPlexNew() {
    var since = parseInt(lsGet("fd_latest_seen") || "0", 10) || 0;
    api("/api/local/plex/new?since=" + since).then(function (r) {
      if (r.ok) { plexNew = r.data.count; fillPlexMenu(); }
    }).catch(function () {});
  }
  // Öppnar man Senaste räknas allt som setts: "nya" nollställs
  function markLatestSeen() {
    if (/^\/senaste(\/|$)/.test(location.pathname)) {
      var now = Math.floor(Date.now() / 1000);
      if (now - (parseInt(lsGet("fd_latest_seen") || "0", 10) || 0) > 60) { lsSet("fd_latest_seen", String(now)); plexNew = 0; fillPlexMenu(); }
    }
  }

  function fillPlexMenu() {
    var menu = document.getElementById("fd-plex-menu");
    if (!menu) return;
    menu.innerHTML = "";
    var lib = el("div", { class: "fd-mega-col" }, [
      el("a", { href: "/discover", role: "menuitem", class: "fd-mega-fordig" }, [el("span", { text: "✨ Upptäck" }), el("span", { class: "fd-plex-count", text: "förslag" })]),
      el("div", { class: "fd-mega-h", text: "Bibliotek" })]);
    if (!plexSections) {
      lib.appendChild(el("span", { class: "fd-plex-empty", text: "Laddar …" }));
    } else {
      plexSections.forEach(function (s) {
        lib.appendChild(el("a", { href: "/plex/" + encodeURIComponent(s.key), role: "menuitem" },
          [el("span", { text: s.title }), el("span", { class: "fd-plex-count", text: String(s.count || 0) })]));
      });
      if (!plexSections.length) lib.appendChild(el("span", { class: "fd-plex-empty", text: "Inga bibliotek än" }));
      lib.appendChild(el("a", { href: "/plex", role: "menuitem", class: "fd-plex-all fd-mega-all", text: "Alla bibliotek" }));
    }
    var lh = el("div", { class: "fd-mega-h", text: "Senaste" });
    if (plexNew) lh.appendChild(el("span", { class: "fd-new-badge", text: plexNew + (plexNew === 1 ? " ny" : " nya") }));
    var lat = el("div", { class: "fd-mega-col" }, [lh]);
    LATEST.forEach(function (t) { lat.appendChild(el("a", { href: t[0], role: "menuitem", text: t[1] })); });
    menu.appendChild(el("div", { class: "fd-mega" }, [lib, lat]));
  }

  /* ---------- Requests i menyn: pågående (med nedladdningsstatus) och antal ---------- */
  var reqSummary = null, reqLoadedAt = 0;
  function loadRequests(force) {
    if (!force && Date.now() - reqLoadedAt < 30000) return;
    reqLoadedAt = Date.now();
    api("/api/local/requests/summary").then(function (r) {
      if (r.ok) { reqSummary = r.data; fillReqMenu(); }
    }).catch(function () {});
  }
  function fillReqMenu() {
    var badge = document.getElementById("fd-req-badge");
    var menu = document.getElementById("fd-req-menu");
    var d = reqSummary;
    if (badge) { badge.textContent = d && d.pending_count ? String(d.pending_count) : ""; badge.hidden = !(d && d.pending_count); }
    lastReqCount = d && d.pending_count ? d.pending_count : 0; paintWishBadge();
    if (!menu) return;
    menu.innerHTML = "";
    if (!d) { menu.appendChild(el("span", { class: "fd-plex-empty", text: "Laddar …" })); return; }
    if (d.pending.length) {
      menu.appendChild(el("div", { class: "fd-mega-h", text: "Pågående" }));
      d.pending.forEach(function (p) {
        var pct = p.progress != null ? Math.round(p.progress) : null;
        var st = p.failed ? "fail" : pct != null ? "dl" : (/godk|väntar/i.test(p.summary || "") ? "wait" : "busy");
        var pill = p.failed ? "Problem" : pct != null ? pct + " %" : (st === "wait" ? "Väntar" : "Pågår");
        menu.appendChild(el("a", { href: p.url || "/requests", role: "menuitem", class: "fd-req-row" }, [
          el("span", { class: "fd-req-txt" }, [el("span", { class: "fd-req-title", text: p.title + (p.year ? " (" + p.year + ")" : "") }),
                                               el("span", { class: "fd-req-sub", text: p.summary || "" })]),
          el("span", { class: "fd-req-pill fd-req-" + st, text: pill })]));
      });
      if (d.pending_count > d.pending.length) {
        menu.appendChild(el("a", { href: "/requests?visa=pagaende&scope=mine", role: "menuitem", class: "fd-req-more",
                                   text: "+ " + (d.pending_count - d.pending.length) + " till pågående" }));
      }
      menu.appendChild(el("div", { class: "fd-mega-sep" }));
    }
    menu.appendChild(el("a", { href: "/requests?scope=mine", role: "menuitem" },
      [el("span", { text: "Mina önskemål" }), el("span", { class: "fd-plex-count", text: String(d.mine) })]));
    menu.appendChild(el("a", { href: "/requests?scope=mine&visa=klara", role: "menuitem" },
      [el("span", { text: "Klara – finns i Plex" }), el("span", { class: "fd-plex-count", text: String(d.done) })]));
    var wish = el("a", { href: "#", role: "menuitem", text: "Önska film eller serie …" });
    wish.addEventListener("click", function (e) {
      e.preventDefault(); e.stopPropagation();
      var h = wish.closest(".fd-plex-nav"); if (h) h.classList.remove("open");
      openSearch();
    }, true);
    menu.appendChild(wish);
    if (d.is_admin && d.all != null) {
      menu.appendChild(el("div", { class: "fd-mega-sep" }));
      menu.appendChild(el("a", { href: "/requests?scope=all", role: "menuitem" },
        [el("span", { text: "Alla användares önskemål" }), el("span", { class: "fd-plex-count", text: String(d.all) })]));
    }
  }
  // Sökrutan i sidhuvudet (förstoringsglaset)
  function openSearch() {
    var b = null;
    document.querySelectorAll("header button, header a").forEach(function (x) {
      if (!b && visible(x) && /search|sök/i.test((x.getAttribute("aria-label") || "") + " " + (x.getAttribute("title") || ""))) b = x;
    });
    if (b) b.click(); else inAppGo("/movies");
  }

  /* ---------- Randomizer: slumpad film, tv-serie eller lista ---------- */
  function recent(kind, id) {
    var k = "fd_rnd_" + kind, list = [];
    try { list = JSON.parse(lsGet(k) || "[]"); } catch (e) { list = []; }
    if (id != null) { list.unshift(id); list = list.slice(0, 40); lsSet(k, JSON.stringify(list)); }
    return list;
  }
  var rndBusy = false;
  async function randomGo(kind) {
    if (rndBusy) return;
    rndBusy = true;
    document.documentElement.classList.add("fd-rnd-busy");
    try {
      if (kind === "list") {
        var r = await api("/api/v1/lists/random/?limit=1&exclude_ids=" + recent("list").join(","));
        var l = r.ok && Array.isArray(r.data) && r.data[0];
        if (!l) { inAppGo("/lists"); return; }
        recent("list", l.id);
        var ps = lsGet("movies_page_size") || "24";
        location.href = "/movies?list_id=" + l.id + "&year_min=1930&year_max=2030&min_rating=1&max_rating=10&sort_by=popularity&sort_order=desc&page=1&page_size=" + ps;
        return;
      }
      var res = await api("/api/v1/movies/random/?limit=1&media=" + kind + "&exclude_ids=" + recent(kind).join(","));
      var m = res.ok && Array.isArray(res.data) && res.data[0];
      if (!m) { location.href = kind === "tv" ? "/movies?media=tv" : "/movies?media=movie"; return; }
      recent(kind, m.id);
      location.href = "/movies/" + m.id;
    } finally {
      rndBusy = false;
      document.documentElement.classList.remove("fd-rnd-busy");
    }
  }
  window.fdRandomGo = function (kind) { return randomGo(kind); };   // Slumpa-sidan (/slumpa)
  // Originalets knappar Random movie och Random list ersätts av Randomizer
  setInterval(function () { if (token() && !document.hidden) loadRequests(true); }, 60000);
  function hideRandomButtons() {
    document.querySelectorAll("header button, header a, header ~ * button").forEach(function (b) {
      if (b.closest(".fd-plex-nav")) return;
      var t = ((b.textContent || "") + "|" + (b.getAttribute("aria-label") || "")).trim();
      if (/^(Random movie|Random list|Random settings)\b|Random movie settings/i.test(t)) {
        var item = b.closest("[data-fit-item]") || b;
        if (item.style.display !== "none") item.style.display = "none";
      }
    });
  }

  function inAppGo(href) {
    if (window.fdLocalGo) window.fdLocalGo(href); else location.href = href;
  }

  function makeNavItem(lists, id, href, text) {
    var a = lists.cloneNode(false);
    a.id = id;
    a.setAttribute("href", href);
    a.textContent = text;
    a.removeAttribute("aria-current");
    a.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); inAppGo(href); }, true);
    return a;
  }

  // Länkar i våra rullgardiner (Plex, Senaste): navigera i appen
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest(".fd-plex-menu a[href^='/']");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    var holder = a.closest(".fd-plex-nav");
    if (holder) holder.classList.remove("open");
    inAppGo(a.getAttribute("href"));
  }, true);

  /* Dator: hemikon (samma som mobilens "Hem") till vänster om "Vad ska jag se?" i toppmenyn */
  var HOME_SVG = '<svg viewBox="0 -960 960 960" fill="currentColor" width="20" height="20" aria-hidden="true" focusable="false"><path d="M160-180v-390q0-14.25 6.38-27 6.37-12.75 17.62-21l260-195q15.68-12 35.84-12Q500-825 516-813l260 195q11.25 8.25 17.63 21 6.37 12.75 6.37 27v390q0 24.75-17.62 42.37Q764.75-120 740-120H590q-12.75 0-21.37-8.63Q560-137.25 560-150v-220q0-12.75-8.62-21.38Q542.75-400 530-400H430q-12.75 0-21.37 8.62Q400-382.75 400-370v220q0 12.75-8.62 21.37Q382.75-120 370-120H220q-24.75 0-42.37-17.63Q160-155.25 160-180Z"/></svg>';
  function addHomeIcon() {
    if (document.getElementById("fd-nav-home")) return;
    var first = Array.prototype.filter.call(document.querySelectorAll("header nav a"), function (a) {
      return /^\s*(vad ska jag se\?|dilemma solver)\s*$/i.test(a.textContent || "");
    })[0];
    if (!first || !first.parentElement) return;
    var inLi = first.parentElement.tagName === "LI";
    var a = makeNavItem(first, "fd-nav-home", "/", "");
    a.innerHTML = HOME_SVG; a.classList.add("fd-nav-home");
    a.setAttribute("aria-label", "Startsidan"); a.title = "Startsidan";
    var node = a;
    if (inLi) { node = first.parentElement.cloneNode(false); node.appendChild(a); }
    var ref = inLi ? first.parentElement : first;
    ref.parentElement.insertBefore(node, ref);
  }
  function addNavLink() {
    addHomeIcon();
    if (!token() || document.getElementById("fd-nav-wishes")) return;
    var links = Array.prototype.slice.call(document.querySelectorAll("header a, nav a"));
    var lists = links.filter(function (a) { return a.getAttribute("href") === "/lists"; })[0];
    if (!lists || !lists.parentElement) return;
    var inLi = lists.parentElement.tagName === "LI";
    var container = inLi ? lists.parentElement : lists;

    function wrap(node) {
      if (!inLi) return node;
      var li = container.cloneNode(false);
      li.appendChild(node);
      return li;
    }

    function dropdown(id, href, text, menuEl, onOpen, extra) {
      var link = makeNavItem(lists, id, href, text);
      if (extra) link.appendChild(extra);
      link.setAttribute("aria-haspopup", "true");
      link.setAttribute("aria-expanded", "false");
      link.appendChild(el("span", { class: "fd-plex-caret", "aria-hidden": "true", text: "▾" }));
      var h = el("span", { class: "fd-plex-nav" }, [link, menuEl]);
      var open = function () { h.classList.add("open"); link.setAttribute("aria-expanded", "true"); if (onOpen) onOpen(); };
      var close = function () { h.classList.remove("open"); link.setAttribute("aria-expanded", "false"); };
      h.addEventListener("mouseenter", open);
      h.addEventListener("mouseleave", close);
      link.addEventListener("focus", open);
      h.addEventListener("focusout", function (e) { if (!h.contains(e.relatedTarget)) close(); });
      h.addEventListener("keydown", function (e) { if (e.key === "Escape") { close(); link.focus(); } });
      return h;
    }
    var parent = container.parentElement;
    var after = container;
    function place(h) {
      var w = wrap(h);
      parent.insertBefore(w, after.nextSibling);
      after = w;
      return h;
    }

    // Requests (alla som kan önska, och admin)
    var u = me();
    if (u.is_admin || u.can_request_movies || u.can_request_tv || (u.auth_provider !== "local" && !u.site_perms)) {
      var badge = el("span", { id: "fd-req-badge", class: "fd-req-badge", hidden: "" });
      place(dropdown("fd-nav-requests", "/requests", "Önskemål",
        el("div", { id: "fd-req-menu", class: "fd-plex-menu fd-req-menu", role: "menu" }),
        function () { loadRequests(); }, badge));
      fillReqMenu();
      loadRequests(true);
    }

    // Plex: en vanlig länk (biblioteken och deras undermeny finns på Plex-sidan)
    var holder = place(el("span", { class: "fd-plex-nav fd-plex-plain" }, [makeNavItem(lists, "fd-nav-plex", "/plex", "Plex")]));
    holder.id = "fd-nav-wishes";   // markerar att menyn redan är tillagd

    // Randomizer
    var rmenu = el("div", { class: "fd-plex-menu", role: "menu" });
    [["movie", "Random film"], ["tv", "Random tv-serie"], ["list", "Random lista"]].forEach(function (t) {
      var a = el("a", { href: "#", role: "menuitem", "data-rnd": t[0], text: t[1] });
      a.addEventListener("click", function (e) {
        e.preventDefault(); e.stopPropagation();
        var h = a.closest(".fd-plex-nav"); if (h) h.classList.remove("open");
        randomGo(t[0]);
      }, true);
      rmenu.appendChild(a);
    });
    place(dropdown("fd-nav-random", "#", "Randomizer", rmenu));
    hideRandomButtons();

    // "Famous Fans" bygger på Film Dilemmas egen data och är tom här – dölj den för att få plats
    links.forEach(function (a) {
      if (/^\s*famous fans\s*$/i.test(a.textContent || "")) {
        var item = a.parentElement && a.parentElement.tagName === "LI" ? a.parentElement : a;
        item.style.display = "none";
      }
    });
  }

  /* ---------- Användarmenyn: "Requests" under Profile, bort med det som inte rör TMDB/Plex ---------- */
  var REQ_ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" ' +
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/></svg>';

  // Vem är inloggad (från inloggningen; uppdateras en gång per sidvisning)
  var canUpdate = false, adminHere = null;   // från /api/local/config (React-appen skriver över "user" i localStorage)
  function me() { try { return JSON.parse(localStorage.getItem("user") || "null") || {}; } catch (e) { return {}; } }
  // Ett enda /api/local/config-anrop per sidvisning, delas av refreshMe, cfg nedan och tour.js
  window.fdConfig = api("/api/local/config").catch(function () { return { ok: false, data: null }; });
  (async function refreshMe() {
    try {
      var r = await window.fdConfig;
      if (r.ok && r.data && r.data.user) {
        var usr = r.data.user; usr.admin_here = !!r.data.admin_here; usr.can_update = !!r.data.can_update; canUpdate = usr.can_update; adminHere = usr.admin_here;
        localStorage.setItem("user", JSON.stringify(usr));
        if (r.data.mobile_theme && r.data.mobile_theme !== mobileTheme()) window.fdSetMobileTheme(r.data.mobile_theme);
        if (r.data.news_prompted === false) setTimeout(function () { newsBanner(usr); }, 6000);
      }
    } catch (e) {}
  })();

  /* Veckobrevet "Nytt i Plex": fråga en gång. Bortklickad visas den aldrig igen (sparas på kontot),
     men valet finns kvar under Nytt i Plex i profilmenyn. */
  function newsBanner(usr) {
    if (document.getElementById("fd-news-banner")) return;
    var cur = me();
    if (cur.tour_seen === false || cur.must_change_password) { setTimeout(function () { newsBanner(usr); }, 15000); return; }
    if (document.querySelector("#fd-tour, dialog[open]") || /^\/(plex-login|login|inbjudan)/.test(location.pathname) || location.pathname === "/nytt-i-plex") {
      setTimeout(function () { newsBanner(usr); }, 15000); return;
    }
    var box = document.createElement("div");
    box.id = "fd-news-banner"; box.className = "fd-news-banner"; box.setAttribute("role", "dialog"); box.setAttribute("aria-label", "Veckobrev");
    var t = document.createElement("b"); t.textContent = "📬 Nytt i Plex – varje fredag";
    var p = document.createElement("p");
    p.textContent = "Vill du få en sammanfattning av veckans nya filmer, serier och avsnitt? Du kan ändra dig när som helst under Nytt i Plex i profilmenyn.";
    var btns = document.createElement("div"); btns.className = "nb-btns";
    function done(body, then) {
      box.remove();
      api("/api/local/nytt/settings", { method: "PUT", body: Object.assign({ prompted: true }, body || {}) }).then(function () {
        if (then) inAppGo(then);
      });
    }
    function btn(label, cls, fn) { var b = document.createElement("button"); b.type = "button"; b.textContent = label; if (cls) b.className = cls; b.addEventListener("click", fn); btns.appendChild(b); return b; }
    if (usr && usr.email) btn("Ja, med e-post", "nb-yes", function () { done({ email: true }, "/nytt-i-plex"); });
    btn("Ja, som notis", usr && usr.email ? "" : "nb-yes", function () { done({ push: true }, "/nytt-i-plex"); });
    btn("Nej tack", "", function () { done(); });
    var x = document.createElement("button"); x.type = "button"; x.className = "nb-x"; x.setAttribute("aria-label", "Stäng"); x.textContent = "×";
    x.addEventListener("click", function () { done(); });
    box.appendChild(t); box.appendChild(p); box.appendChild(btns); box.appendChild(x);
    document.body.appendChild(box);
  }

  var LOCK_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="10.5" width="16" height="10" rx="2"/><path d="M8 10.5V7a4 4 0 0 1 8 0v3.5"/></svg>';
  var UPDATE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/><path d="M12 8v5l3 2"/></svg>';
  var CONN_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 7H6a5 5 0 0 0 0 10h3"/><path d="M15 7h3a5 5 0 0 1 0 10h-3"/><path d="M8 12h8"/></svg>';
  var GUIDE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14"/><path d="M12 17.5h.01"/></svg>';
  var LC_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 22h14"/><path d="M5 2h14"/><path d="M17 22v-4.17a2 2 0 0 0-.59-1.42L12 12l-4.41 4.41A2 2 0 0 0 7 17.83V22"/><path d="M7 2v4.17a2 2 0 0 0 .59 1.42L12 12l4.41-4.41A2 2 0 0 0 17 6.17V2"/></svg>';
  var SF_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/><path d="m7 12 3-3 2 2 4-4"/></svg>';
  var ADMIN_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 4.5 6v5.5c0 4.6 3.2 8.3 7.5 9.5 4.3-1.2 7.5-4.9 7.5-9.5V6z"/><path d="m9 12 2 2 4-4"/></svg>';
  var USERS_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7"/><path d="M18 14.5a6.5 6.5 0 0 1 3.5 5.5"/></svg>';

  // Byt etikett men behåll ikonen: texten ligger direkt i länken (dator) eller i en <span> (mobil)
  function setLabel(item, label) {
    var done = false;
    item.querySelectorAll("span, div").forEach(function (n) {
      if (!done && !n.children.length && (n.textContent || "").trim()) { n.textContent = label; done = true; }
    });
    if (!done) {
      Array.prototype.forEach.call(item.childNodes, function (n) { if (!done && n.nodeType === 3 && n.textContent.trim()) { n.textContent = label; done = true; } });
    }
    if (!done) item.appendChild(document.createTextNode(label));
  }

  /* ---------- Mobil: menyraden längst ner (Home · Movies · Shows · Lists) och mobiltema ----------
     Tema A: snabbval (Vad ska jag se? · Önskemål · Plex · Randomizer) i en rad under sidhuvudet.
     Tema B: samma snabbval överst i profilmenyn. Admin väljer under Teman. */
  var CAL_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>';
  var MYLIST_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 6h13M8 12h13M8 18h8M3 6h.01M3 12h.01M3 18h.01M19 16v6M16 19h6"/></svg>';
  var FRANCH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="6" width="6" height="12" rx="1"/><rect x="9" y="6" width="6" height="12" rx="1"/><rect x="16" y="6" width="6" height="12" rx="1"/></svg>';
  var TOP_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/></svg>';
  var RIDDLE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6V14M12 17.5v.01"/></svg>';
  var TASTE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.6a5.5 5.5 0 0 0 0-7.8z"/></svg>';
  var IMAGE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-5-5L5 21"/></svg>';
  var CLOCK_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>';
  var SWIPE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6" y="3" width="12" height="16" rx="2" transform="rotate(-8 12 11)"/><path d="M9 21h8"/></svg>';
  var NEWS_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 4h13a3 3 0 0 1 3 3v13H7a3 3 0 0 1-3-3z"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>';
  var SPARK_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z"/></svg>';
  var STATS_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20V10"/><path d="M10 20V4"/><path d="M16 20v-7"/><path d="M22 20H2"/></svg>';
  var PLAY_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="m10 9 5 3-5 3z"/></svg>';
  var TV_ICON = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M4 6h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2Zm4.3-4.7L12 4.6l3.7-3.3 1.3 1.5L14.6 5H9.4L7 2.8l1.3-1.5ZM8 21h8v1.5H8z"/></svg>';
  var QMARK_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9.5"/><path d="M9.3 9.2a2.8 2.8 0 0 1 5.4 1c0 1.9-2.7 2.5-2.7 4.1"/><circle cx="12" cy="17.6" r=".6" fill="currentColor"/></svg>';
  // Plex i menyraden: en öppen filmklappa
  var CLAP_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 11h16v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"/><path d="M4 11 3.2 7.3a1.5 1.5 0 0 1 1.1-1.8l13-3a1.5 1.5 0 0 1 1.8 1.1L19.9 7z"/><path d="m8.2 4.6 2.6 4.1M13.4 3.4 16 7.5"/></svg>';
  var PLUS_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';
  var MAIL_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></svg>';
  // Kontakt: antal nya svar (alla) och olästa meddelanden (admin)
  var msgCounts = { replies: 0, inbox: 0 };
  function paintMsgBadges() {
    [["fd-menu-kontakt", msgCounts.replies], ["fd-menu-inbox", msgCounts.inbox]].forEach(function (d) {
      var it = document.getElementById(d[0]); if (!it) return;
      var b = it.querySelector(".fd-msg-badge");
      if (!d[1]) { if (b) b.remove(); return; }
      if (!b) { b = el("span", { class: "fd-msg-badge" }); it.appendChild(b); }
      if (b.textContent !== String(d[1])) b.textContent = String(d[1]);
    });
    var av = document.querySelector("header button.rounded-card");
    if (av) av.classList.toggle("fd-has-msg", !!(msgCounts.replies || msgCounts.inbox));
    paintAdminGroup();
  }
  window.fdMsgBadges = async function () {
    if (!token()) return;
    try { var r = await api("/api/local/messages/unread"); if (r && r.ok && r.data) { msgCounts = { replies: r.data.replies || 0, inbox: r.data.inbox || 0 }; paintMsgBadges(); } } catch (e) {}
  };
  setTimeout(window.fdMsgBadges, 1500);
  setInterval(function () { if (!document.hidden) window.fdMsgBadges(); }, 120000);
  /* ---------- Rapportera problem med en titel (filmsidan, Plex-rutan och spelaren) ---------- */
  var PROBLEMS = null;
  window.fdReport = async function (o) {
    o = o || {};
    if (!PROBLEMS) {
      var r0 = await api("/api/local/reports");
      PROBLEMS = (r0 && r0.ok && r0.data && r0.data.problems) || { other: "Annat" };
    }
    var dlg = el("dialog", { class: "fd-report", "aria-label": "Rapportera problem" });
    var form = el("form", { method: "dialog" });
    form.appendChild(el("h2", { text: "Rapportera problem" }));
    if (o.title) form.appendChild(el("p", { class: "fd-report-title", text: o.title }));
    form.appendChild(el("p", { class: "fd-report-lead", text: "Vad är fel? Admin får rapporten och du ser svaret under Kontakt." }));
    var opts = el("div", { class: "fd-report-opts" });
    Object.keys(PROBLEMS).forEach(function (k, i) {
      var inp = el("input", { type: "radio", name: "fd-problem", value: k });
      if (o.problem ? o.problem === k : i === 0) inp.checked = true;
      opts.appendChild(el("label", { class: "fd-report-opt" }, [inp, el("span", { text: PROBLEMS[k] })]));
    });
    form.appendChild(opts);
    var ep = null;
    if (o.is_show) {
      ep = el("input", { type: "text", class: "fd-report-ep", maxlength: "120", placeholder: "Vilket avsnitt? T.ex. S02E05 (valfritt)" });
      form.appendChild(ep);
    }
    var ta = el("textarea", { rows: "3", maxlength: "1000", placeholder: "Beskriv gärna lite mer (valfritt) – t.ex. var i filmen det händer." });
    form.appendChild(ta);
    var msg = el("p", { class: "fd-report-msg", role: "status" });
    var send = el("button", { type: "submit", class: "fd-report-send", text: "Skicka rapport" });
    var cancel = el("button", { type: "button", class: "fd-report-cancel", text: "Avbryt" });
    form.appendChild(msg);
    form.appendChild(el("div", { class: "fd-report-acts" }, [cancel, send]));
    dlg.appendChild(form);
    cancel.addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("close", function () { dlg.remove(); });
    dlg.addEventListener("click", function (e) { if (e.target === dlg) dlg.close(); });
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      var pick = form.querySelector("input[name=fd-problem]:checked");
      send.disabled = true; msg.className = "fd-report-msg"; msg.textContent = "Skickar …";
      var r = await api("/api/local/reports", { method: "POST", body: {
        movie_id: o.movie_id || null, rating_key: o.rating_key || null, show_rating_key: o.show_rating_key || null,
        title: o.title || null, problem: pick ? pick.value : "other", episode: ep ? ep.value : "", body: ta.value } }).catch(function () { return null; });
      if (r && r.ok) {
        form.innerHTML = "";
        form.appendChild(el("h2", { text: "Tack!" }));
        form.appendChild(el("p", { class: "fd-report-lead", text: "Rapporten är skickad till admin. Du ser svaret och när det är åtgärdat under Kontakt – och får en notis om du har slagit på notiser under Konto och säkerhet." }));
        var ok = el("button", { type: "button", class: "fd-report-send", text: "Stäng" });
        ok.addEventListener("click", function () { dlg.close(); });
        form.appendChild(el("div", { class: "fd-report-acts" }, [ok]));
        ok.focus();
        return;
      }
      send.disabled = false; msg.className = "fd-report-msg is-err";
      msg.textContent = (r && r.data && r.data.detail) || "Kunde inte skicka. Försök igen.";
    });
    document.body.appendChild(dlg);
    dlg.showModal();
  };

  /* ---------- Watch on Plex: Plex webb har en egen inloggning ----------
     Länken öppnar app.plex.tv, som har sin egen inloggning (sparad hos Plex, inte här). Filmkväll kan inte logga
     in där åt någon utan att lämna ut Plex-nyckeln i adressen. Förklara det (tills personen väljer "Visa inte igen"), och erbjud spelaren
     här på sidan i stället. */
  var PLEX_HINT = "fd-plex-web-hint";
  document.addEventListener("click", function (e) {
    var a = e.target && e.target.closest && e.target.closest('a[href^="https://app.plex.tv/desktop"]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    var seen = null;
    try { seen = localStorage.getItem(PLEX_HINT); } catch (x) {}
    if (seen) return;
    e.preventDefault();
    var url = a.href;
    var dlg = el("dialog", { class: "fd-report", "aria-label": "Logga in på Plex" });
    var go = el("button", { type: "button", class: "fd-report-send", text: "OK, öppna Plex" });
    var cancel = el("button", { type: "button", class: "fd-report-cancel", text: "Avbryt" });
    var skip = el("input", { type: "checkbox" });
    dlg.appendChild(el("h2", { text: "Logga in på Plex" }));
    dlg.appendChild(el("p", { class: "fd-report-lead", text: "Plex öppnas i en ny flik. Plex har en egen inloggning, " +
      "skild från Filmkväll, så du kan behöva logga in på Plex en gång till. Logga in med samma Plex-konto – " +
      "sedan kommer Plex ihåg dig i den här webbläsaren." }));
    dlg.appendChild(el("p", { class: "fd-report-lead", text: "Vill du slippa det? Använd Watch – då spelas filmen direkt här." }));
    dlg.appendChild(el("label", { class: "fd-plex-hint-skip" }, [skip, el("span", { text: "Visa inte det här igen" })]));
    dlg.appendChild(el("div", { class: "fd-report-acts" }, [cancel, go]));
    go.addEventListener("click", function () {
      if (skip.checked) { try { localStorage.setItem(PLEX_HINT, "1"); } catch (x) {} }
      dlg.close();
      window.open(url, "_blank", "noopener");
    });
    cancel.addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("close", function () { dlg.remove(); });
    document.body.appendChild(dlg);
    dlg.showModal();
    go.focus();
  }, true);

  /* ---------- Library lifecycle: hyllan "Försvinner snart" på startsidan, med Behåll ---------- */
  var LEAVE = { data: null, at: 0, busy: false };
  async function loadLeaving() {
    LEAVE.busy = true;
    var r = await api("/api/local/lifecycle/shelf").catch(function () { return null; });
    LEAVE.busy = false; LEAVE.at = Date.now();
    LEAVE.data = r && r.ok && r.data ? r.data.items || [] : [];
    return LEAVE.data;
  }
  function patchLeaving() {
    var old = document.getElementById("fd-leaving");
    if (location.pathname !== "/" || !token()) { if (old) old.remove(); return; }
    if (!LEAVE.data || Date.now() - LEAVE.at > 10 * 60000) { if (!LEAVE.busy) loadLeaving().then(function () { var o = document.getElementById("fd-leaving"); if (o) o.remove(); patchLeaving(); }); if (!LEAVE.data) return; }
    var items = LEAVE.data;
    if (!items.length) { if (old) old.remove(); return; }
    var anchor = document.querySelector('section[aria-label="Collections"]');
    if (!anchor) return;
    if (old && old.nextElementSibling === anchor) return;
    if (old) old.remove();
    var sec = el("section", { id: "fd-leaving", class: "fd-leaving", "aria-label": "Försvinner snart" });
    var h = el("div", { class: "fd-leaving-head" }, [el("h2", { text: "Försvinner snart" }),
      el("p", { text: "Ingen har tittat på de här på länge. Tryck Behåll om du vill ha kvar något." })]);
    var row = el("div", { class: "fd-leaving-row no-scrollbar" });
    items.forEach(function (it) {
      var poster = it.poster ? el("img", { src: it.poster, alt: "", loading: "lazy" }) : el("div", { class: "fd-leaving-noimg", text: it.kind === "movie" ? "🎬" : "📺" });
      var pw = el("div", { class: "fd-leaving-poster" }, [poster, el("span", { class: "fd-leaving-days" + (it.days_left <= 3 ? " soon" : ""), text: it.days_left === 0 ? "i dag" : it.days_left === 1 ? "1 dag kvar" : it.days_left + " dagar kvar" })]);
      if (it.url) { pw.style.cursor = "pointer"; pw.addEventListener("click", function () { inAppGo(it.url); }); }
      var keep = el("button", { type: "button", class: "fd-leaving-keep", text: "Behåll" });
      keep.title = it.kind === "movie" ? "Behåll filmen" : "Behåll hela serien";
      keep.addEventListener("click", async function () {
        keep.disabled = true; keep.textContent = "…";
        var r = await api("/api/local/lifecycle/keep", { method: "POST", body: { kind: it.kind, id: it.id } }).catch(function () { return null; });
        if (r && r.ok && r.data) { LEAVE.data = r.data.items || []; LEAVE.at = Date.now(); card.classList.add("kept"); keep.textContent = "Behålls ✓"; setTimeout(function () { var o = document.getElementById("fd-leaving"); if (o) o.remove(); patchLeaving(); }, 1200); }
        else { keep.disabled = false; keep.textContent = "Behåll"; window.alert((r && r.data && r.data.detail) || "Det gick inte."); }
      });
      var card = el("div", { class: "fd-leaving-card" }, [pw, el("b", { class: "fd-leaving-t", text: it.title }), el("small", { class: "fd-leaving-why", text: it.reason || "" }), keep]);
      row.appendChild(card);
    });
    sec.appendChild(h); sec.appendChild(row);
    anchor.parentNode.insertBefore(sec, anchor);
  }

  /* ---------- Collections på startsidan: våra topplistor i stället för originalets (admin kan ändra) ---------- */
  var COLL = { data: null, busy: false };
  var COLL_CARD = "fd-coll fd-card-lift snap-start shrink-0 flex w-[var(--way-card-w,13rem)] min-h-[6.5rem] flex-col justify-between gap-3 rounded-card border border-hairline bg-surface p-4 text-left hover:-translate-y-1 hover:border-hairline-2 transition-[transform,border-color] duration-150";
  async function loadColl() {
    COLL.busy = true;
    var r = await api("/api/local/collections").catch(function () { return null; });
    COLL.busy = false;
    if (r && r.ok && r.data) COLL.data = r.data;
    return COLL.data;
  }
  /* Startsidans "Filmkväll's Picks" (originalets redaktionella urval) används inte här – raden och kortet döljs */
  var PICKS_RE = /^Filmkväll[’']s Picks?$|^Filmkväll[’']s Pick$/i;
  function hidePicks() {
    if (location.pathname !== "/") return;
    document.querySelectorAll("main h2.fd-list-title").forEach(function (h) {
      if (!PICKS_RE.test((h.textContent || "").trim())) return;
      var box = h.closest("main > div, main > section") || h.parentElement.parentElement.parentElement;
      if (box && !box.hasAttribute("data-fd-hidden")) { box.style.display = "none"; box.setAttribute("data-fd-hidden", "picks"); }
    });
    document.querySelectorAll('section[aria-label="Collections"] .no-scrollbar > a:not(.fd-coll)').forEach(function (a) {
      var t = a.querySelector("span.min-w-0");
      if (t && PICKS_RE.test((t.textContent || "").trim()) && a.style.display !== "none") a.style.display = "none";
    });
  }

  /* Ny version på servern: banner i sidfoten med knappen Uppdatera */
  var myVer = (function () {
    var cs = document.currentScript || document.querySelector('script[src*="/local/fd-local.js"]');
    var me2 = cs && cs.src || "";
    var lv = (/[?&]v=([0-9a-f]+)/.exec(me2) || [])[1] || null;
    var av = null;
    document.querySelectorAll("script[src],link[href]").forEach(function (n) {
      var m = /\/v\/([0-9a-f]{6,40})\/static\//.exec(n.getAttribute("src") || n.getAttribute("href") || "");
      if (m && !av) av = m[1];
    });
    return { local: lv, assets: av };
  })();
  var verShown = false, verChecking = false, verAt = 0;
  async function checkVersion() {
    if (verShown || verChecking || document.hidden || Date.now() - verAt < 60000) return;
    if (!myVer.local && !myVer.assets) return;
    verChecking = true; verAt = Date.now();
    try {
      var r = await fetch("/api/local/version", { cache: "no-store", headers: { "Accept": "application/json" } });
      if (r.ok) {
        var d = await r.json();
        var newer = (myVer.local && d.local && d.local !== myVer.local) || (myVer.assets && d.assets && d.assets !== myVer.assets);
        if (newer) showVersionBanner(d.local + "/" + d.assets);
      }
    } catch (e) {}
    verChecking = false;
  }
  function showVersionBanner(key) {
    try { if (sessionStorage.getItem("fd-ver-later") === key) return; } catch (e) {}
    if (document.getElementById("fd-newver")) return;
    verShown = true;
    var bar = el("div", { id: "fd-newver", class: "fd-newver", role: "status" }, [
      el("span", { class: "fd-newver-txt", text: "En ny version av Filmkväll finns." }),
      el("button", { type: "button", class: "fd-newver-go", text: "Uppdatera", onclick: function () { location.reload(); } }),
      el("button", { type: "button", class: "fd-newver-x", "aria-label": "Senare", title: "Senare", text: "✕",
        onclick: function () { try { sessionStorage.setItem("fd-ver-later", key); } catch (e) {} bar.remove(); } })
    ]);
    document.body.appendChild(bar);
  }
  setTimeout(checkVersion, 20000);
  setInterval(checkVersion, 5 * 60000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) checkVersion(); });
  window.addEventListener("focus", checkVersion);

  /* Plex-märke nere till vänster på affischerna i översikterna (Movies & TV, Upptäck, listor m.m.) */
  var plexHave = null, plexHaveAt = 0, plexHaveLoading = false;
  function loadPlexHave() {
    if (plexHaveLoading || !token() || Date.now() - plexHaveAt < 600000) return;
    plexHaveLoading = true;
    api("/api/local/plex/have").then(function (r) {
      plexHaveLoading = false; plexHaveAt = Date.now();
      if (r.ok && r.data && Array.isArray(r.data.ids)) {
        plexHave = new Set(r.data.ids);
        document.querySelectorAll(".fd-poster-plex").forEach(function (n) { n.remove(); });
        document.querySelectorAll("[data-fd-plexmark]").forEach(function (n) { n.removeAttribute("data-fd-plexmark"); });
        markPlexPosters();
      }
    }).catch(function () { plexHaveLoading = false; plexHaveAt = Date.now() - 540000; });
  }
  function markPlexPosters() {
    loadPlexHave();
    if (!plexHave) return;
    document.querySelectorAll('a[href^="/movies/"] img').forEach(function (img) {
      var a = img.closest('a[href^="/movies/"]');
      if (!a || a.closest(".fd-local-root, .fd-plex-box, header, nav")) return;
      var box = img.parentElement;
      var m = /^\/movies\/(\d+)/.exec(a.getAttribute("href") || "");
      var key = m ? m[1] : "";
      if (!box || box.getAttribute("data-fd-plexmark") === key) return;
      box.setAttribute("data-fd-plexmark", key);
      var old = box.querySelector(":scope > .fd-poster-plex"); if (old) old.remove();
      if (!m || !plexHave.has(Number(m[1]))) return;
      if (box.getBoundingClientRect().width < 60) return;   // små miniatyrer (sök, menyer)
      if (getComputedStyle(box).position === "static") box.style.position = "relative";
      box.appendChild(el("span", { class: "fd-poster-plex", text: "Plex", title: "Finns i Plex" }));
    });
  }

  /* Titelsidornas "Watch/Shop"-ruta (JustWatch, Amazon) behövs inte – allt finns i Plex */
  /* Bevakningsknappen nere till höger på affischerna i översikterna tas bort (finns i detaljvyn) */
  var CARD_WL = ["Add to Watchlist", "Remove from Watchlist", "Lägg till i bevakningslistan", "Ta bort från bevakningslistan"];
  function hideCardWatchlist() {
    document.querySelectorAll("main button[title], main button[aria-label]").forEach(function (b) {
      if (b.hasAttribute("data-fd-hidden") || b.closest(".fd-local-root")) return;
      var t = b.getAttribute("title") || b.getAttribute("aria-label") || "";
      if (CARD_WL.indexOf(t) < 0 || !b.closest(".group, a")) return;
      b.style.display = "none"; b.setAttribute("data-fd-hidden", "wl");
    });
  }

  function hideWatchBox() {
    document.querySelectorAll('main a[href="https://www.justwatch.com"]').forEach(function (a) {
      if (a.closest(".fd-local-root")) return;
      var grid = a.closest("div.grid");
      var box = grid && grid.parentElement;
      if (box && box.children.length <= 3 && !box.hasAttribute("data-fd-hidden")) {
        box.style.display = "none"; box.setAttribute("data-fd-hidden", "watch");
      }
    });
  }

  function patchCollections() {
    if (location.pathname !== "/" || !token()) return;
    var sec = document.querySelector('section[aria-label="Collections"]');
    var scroller = sec && sec.querySelector(".no-scrollbar");
    if (!scroller) return;
    sec.classList.add("fd-coll-sec");
    if (!COLL.data) { if (!COLL.busy) loadColl().then(function (d) { if (d) patchCollections(); }); return; }
    var d = COLL.data;
    var shown = d.items.filter(function (i) { return i.enabled; });
    var sig = JSON.stringify([d.enabled, d.is_admin, shown.map(function (i) { return [i.key, i.title, i.note, i.href]; })]);
    if (scroller.getAttribute("data-fd-sig") === sig && scroller.querySelector(".fd-coll")) return;
    scroller.setAttribute("data-fd-sig", sig);
    scroller.querySelectorAll(".fd-coll").forEach(function (n) { n.remove(); });
    sec.classList.toggle("fd-coll-hidden", !d.enabled && !d.is_admin);
    sec.classList.toggle("fd-coll-off", !d.enabled && d.is_admin);
    var h2 = sec.querySelector("h2");
    if (h2 && d.is_admin && !h2.querySelector(".fd-coll-manage")) {
      var mb = el("button", { type: "button", class: "fd-coll-manage", text: "Hantera" });
      mb.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); collDialog(); });
      h2.appendChild(mb);
    }
    if (h2) {
      var off = h2.querySelector(".fd-coll-offnote");
      if (!d.enabled && d.is_admin && !off) h2.appendChild(el("span", { class: "fd-coll-offnote", text: "Avstängd – bara admin ser raden" }));
      if (d.enabled && off) off.remove();
    }
    shown.forEach(function (i) {
      var a = el("a", { class: COLL_CARD + (i.href ? "" : " fd-coll-wait"), href: i.href || "#" }, [
        el("span", { class: "flex items-start gap-2 font-semibold text-text text-[15px] leading-5" }, [el("span", { class: "min-w-0", text: i.title })]),
        el("span", { class: "text-meta text-text-3", text: i.href ? (i.note || "") + (i.count ? " · " + i.count + " titlar" : "") : "Byggs …" })]);
      a.addEventListener("click", function (e) {
        if (e.metaKey || e.ctrlKey || e.shiftKey) return;
        e.preventDefault(); e.stopPropagation();
        if (i.href) location.href = i.href;   // Movies-sidan läser filtren vid start
      }, true);
      scroller.appendChild(a);
    });
    if (!shown.length && d.is_admin) scroller.appendChild(el("span", { class: "fd-coll fd-coll-empty", text: "Inga aktiva collections – klicka på Hantera." }));
  }
  window.addEventListener("popstate", function () { if (location.pathname === "/") loadColl().then(patchCollections); });

  function collDialog() {
    var dlg = el("dialog", { class: "fd-report fd-colld", "aria-label": "Hantera collections" });
    var body = el("div");
    dlg.appendChild(body);
    var msg = el("p", { class: "fd-report-msg", role: "status" });
    function fmt(ts) { return ts ? new Date(ts * 1000).toLocaleString("sv-SE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : ""; }
    async function call(path, method, b) {
      msg.className = "fd-report-msg"; msg.textContent = "";
      var r = await api(path, { method: method, body: b }).catch(function () { return null; });
      if (r && r.ok && r.data && r.data.items) { COLL.data = Object.assign({}, COLL.data || {}, { enabled: r.data.enabled != null ? r.data.enabled : (COLL.data || {}).enabled, items: r.data.items, random: r.data.random || (COLL.data || {}).random, is_admin: true }); render(); patchCollections(); }
      else { msg.className = "fd-report-msg is-err"; msg.textContent = (r && r.data && r.data.detail) || "Det gick inte. Försök igen."; }
      return r;
    }
    function render() {
      var d = COLL.data;
      body.innerHTML = "";
      body.appendChild(el("h2", { text: "Collections" }));
      body.appendChild(el("p", { class: "fd-report-lead", text: "Korten på startsidan. Listorna hämtas från IMDb och TMDB och uppdateras varje dygn." }));
      var secT = el("input", { type: "checkbox" }); secT.checked = !!d.enabled;
      secT.addEventListener("change", function () { call("/api/local/admin/collections", "PUT", { enabled: secT.checked }); });
      body.appendChild(el("label", { class: "fd-colld-sec" }, [secT, el("span", { text: "Visa Collections på startsidan" })]));
      var rs = d.random || { enabled: false, count: 3 };
      var rT = el("input", { type: "checkbox" }); rT.checked = !!rs.enabled;
      var rN = el("select", { "aria-label": "Antal slumpade listor" });
      [1, 2, 3, 4, 5, 6].forEach(function (n) { var o = el("option", { value: String(n), text: String(n) }); if (n === (rs.count || 3)) o.selected = true; rN.appendChild(o); });
      function setR() { call("/api/local/admin/collections", "PUT", { random: { enabled: rT.checked, count: +rN.value } }).then(poll); }
      rT.addEventListener("change", setR); rN.addEventListener("change", setR);
      var rB = el("button", { type: "button", class: "fd-colld-b", text: "Slumpa nya nu" });
      rB.disabled = !rs.enabled;
      rB.onclick = function () { call("/api/local/admin/collections", "PUT", { reshuffle: 1 }).then(poll); };
      body.appendChild(el("div", { class: "fd-colld-rand" }, [
        el("label", { class: "fd-colld-sec" }, [rT, el("span", { text: "Slumpa listor från mdblist.com/curatedlists" })]), rN, rB,
        el("small", { text: "Nya listor väljs en gång per dygn." + (rs.at ? " Senast " + fmt(rs.at) + "." : "") })]));
      var ul = el("ul", { class: "fd-colld-list" });
      d.items.forEach(function (i, idx) {
        var on = el("input", { type: "checkbox", "aria-label": "Aktiv" }); on.checked = i.enabled;
        on.addEventListener("change", function () { call("/api/local/admin/collections/" + i.key, "PUT", { enabled: on.checked }); });
        var st = i.building ? "Hämtar listan …" : i.error ? "Fel: " + i.error : i.random && i.count ? i.count + " titlar · slumpad, byts ut varje dygn" : i.builtin ? (i.count ? i.count + " titlar · uppdateras automatiskt" : "Hämtas i bakgrunden …") : i.count ? i.count + " titlar · uppdaterad " + fmt(i.built_at) : "Inte hämtad än";
        function mv(dir) {
          var keys = d.items.map(function (x) { return x.key; });
          var j = idx + dir; if (j < 0 || j >= keys.length) return;
          keys.splice(j, 0, keys.splice(idx, 1)[0]);
          call("/api/local/admin/collections", "PUT", { order: keys });
        }
        var up = el("button", { type: "button", class: "fd-colld-b", "aria-label": "Flytta upp", text: "↑" }); up.disabled = idx === 0; up.onclick = function () { mv(-1); };
        var dn = el("button", { type: "button", class: "fd-colld-b", "aria-label": "Flytta ned", text: "↓" }); dn.disabled = idx === d.items.length - 1; dn.onclick = function () { mv(1); };
        var re = el("button", { type: "button", class: "fd-colld-b", title: "Hämta listan igen", "aria-label": "Uppdatera", text: "↻" });
        re.onclick = function () { call("/api/local/admin/collections/" + i.key, "PUT", { rebuild: 1 }).then(poll); };
        var rm = el("button", { type: "button", class: "fd-colld-b fd-colld-rm", "aria-label": "Ta bort", text: "Ta bort" });
        rm.onclick = function () { if (confirm("Ta bort ”" + i.title + "”?")) call("/api/local/admin/collections/" + i.key, "DELETE"); };
        var src = i.builtin ? el("span", { class: "fd-colld-src", text: i.note || "" }) : el("a", { href: i.url, target: "_blank", rel: "noopener", class: "fd-colld-src", text: i.url.replace(/^https?:\/\/(www\.)?/, "") });
        ul.appendChild(el("li", { class: "fd-colld-item" + (i.enabled ? "" : " is-off") }, [
          el("label", { class: "fd-colld-on" }, [on]),
          el("div", { class: "fd-colld-txt" }, [el("b", { text: i.title }), src, el("small", { class: i.error ? "is-err" : "", text: st })]),
          el("div", { class: "fd-colld-acts" }, i.builtin ? [up, dn, rm] : [up, dn, re, rm])]));
      });
      body.appendChild(ul);
      var f = el("form", { class: "fd-colld-add" });
      var nm = el("input", { type: "text", maxlength: "80", placeholder: "Namn, t.ex. TMDb Popular TV", required: "" });
      var url = el("input", { type: "url", placeholder: "Länk till IMDb-, TMDB- eller mdblist-listan", required: "" });
      f.appendChild(el("h3", { text: "Lägg till" }));
      f.appendChild(nm); f.appendChild(url);
      f.appendChild(el("p", { class: "fd-colld-help", text: "Fungerar med IMDb Top 250 (filmer/TV), TMDB:s topplistor (t.ex. themoviedb.org/tv/top-rated), TMDB-listor (themoviedb.org/list/…), TMDB-samlingar (themoviedb.org/collection/…) och mdblist-listor (mdblist.com/lists/…/…, bäst med MDBLIST_API_KEY). Listorna uppdateras en gång per dygn." }));
      var add = el("button", { type: "submit", class: "fd-report-send", text: "Lägg till" });
      var close = el("button", { type: "button", class: "fd-report-cancel", text: "Stäng" });
      close.onclick = function () { dlg.close(); };
      f.appendChild(msg);
      f.appendChild(el("div", { class: "fd-report-acts" }, [close, add]));
      f.addEventListener("submit", function (e) {
        e.preventDefault(); add.disabled = true;
        call("/api/local/admin/collections", "POST", { title: nm.value, url: url.value }).then(function (r) { add.disabled = false; if (r && r.ok) poll(); });
      });
      body.appendChild(f);
    }
    var polling = false;
    function poll() {
      if (polling) return; polling = true;
      var n = 0;
      (function tick() {
        setTimeout(async function () {
          if (!dlg.open) { polling = false; return; }
          await loadColl(); render(); patchCollections();
          if (++n < 40 && COLL.data.items.some(function (i) { return i.building || !i.count && !i.error; })) tick(); else polling = false;
        }, 3000);
      })();
    }
    dlg.addEventListener("close", function () { dlg.remove(); });
    dlg.addEventListener("click", function (e) { if (e.target === dlg) dlg.close(); });
    render();
    document.body.appendChild(dlg);
    dlg.showModal();
    loadColl().then(function () { render(); if (COLL.data.items.some(function (i) { return i.building; })) poll(); });
  }

  /* ---------- Årskavalkaden: banner på startsidan och Plex i december/januari ---------- */
  function wrappedYear() { var d = new Date(); return d.getMonth() === 11 ? d.getFullYear() : d.getMonth() === 0 ? d.getFullYear() - 1 : null; }
  function wrappedBanner() {
    var y = wrappedYear(), old = document.getElementById("fd-wrapped");
    var here = /^\/(plex(\/.*)?)?$/.test(location.pathname);
    if (!y || !token() || !here) { if (old) old.remove(); return; }
    if (old) return;
    var k = "fd-wrapped-" + y, st = null;
    try { st = localStorage.getItem(k) || sessionStorage.getItem(k); } catch (e) {}
    if (st === "closed" || st === "none" || st === "checking") return;
    function paint() {
      if (document.getElementById("fd-wrapped") || !/^\/(plex(\/.*)?)?$/.test(location.pathname)) return;
      var b = el("div", { id: "fd-wrapped", class: "fd-wrapped", role: "region", "aria-label": "Ditt år på Filmkväll" }, [
        el("button", { type: "button", class: "fd-wrapped-go" }, [el("b", { text: "Ditt " + y + " på Filmkväll" }), el("span", { text: "Se årets kavalkad ›" })]),
        el("button", { type: "button", class: "fd-wrapped-x", "aria-label": "Stäng", text: "×" })]);
      b.querySelector(".fd-wrapped-go").addEventListener("click", function () { b.remove(); inAppGo("/ditt-filmar?ar=" + y + "&kavalkad=1"); });
      b.querySelector(".fd-wrapped-x").addEventListener("click", function () { b.remove(); try { localStorage.setItem(k, "closed"); } catch (e) {} });
      document.body.appendChild(b);
    }
    if (st === "yes") { paint(); return; }
    try { sessionStorage.setItem(k, "checking"); } catch (e) {}
    api("/api/local/stats?year=" + y).then(function (r) {
      var has = r && r.ok && r.data && (r.data.totals.movie_plays || r.data.totals.episodes);
      try { sessionStorage.setItem(k, has ? "yes" : "none"); } catch (e) {}
      if (has) paint();
    }).catch(function () { try { sessionStorage.removeItem(k); } catch (e) {} });
  }
  setTimeout(wrappedBanner, 2500);
  window.addEventListener("popstate", function () { setTimeout(wrappedBanner, 300); });
  /* ---------- Varningar till admin (banners): ny IP, spärrat konto, blockerad som försöker logga in ---------- */
  var alertState = { list: [], here: false, me: null, busy: false };
  function alertText(a) {
    var who = a.username || a.ident || "Okänt konto";
    var from = (a.ip ? " från " + a.ip : "") + (a.device ? " (" + a.device + ")" : "");
    if (a.kind === "new_ip") return ["🌍", "Inloggning från nytt nät", "<b>" + escH(who) + "</b> loggade in utifrån" + escH(from) + (a.detail ? " " + escH(a.detail) : "") + "."];
    if (a.kind === "locked") return ["🔒", "Konto spärrat", "<b>" + escH(who) + "</b> " + escH(a.detail || "spärrades efter för många felaktiga lösenord") + escH(from ? " – senaste försöket" + from : "") + "."];
    if (a.kind === "blocked_attempt") return ["⛔", "Blockerat konto", "<b>" + escH(who) + "</b> är blockerad men försökte logga in" + escH(from) + (a.detail ? " " + escH(a.detail) : "") + "."];
    if (a.kind === "mfa_mail") return ["✉️", "E-post saknas", "<b>" + escH(who) + "</b> " + escH(a.detail || "kunde inte logga in: e-post är inte inställd") + "."];
    return ["⚠️", "Varning", escH(who + from)];
  }
  function escH(t) { return String(t == null ? "" : t).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function alertTime(ts) {
    var d = new Date(ts * 1000), now = new Date();
    var t = d.toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" });
    return d.toDateString() === now.toDateString() ? "i dag " + t : d.toLocaleDateString("sv-SE", { day: "numeric", month: "short" }) + " " + t;
  }
  async function alertAction(path, body) {
    alertState.busy = true;
    try {
      var r = await api(path, { method: "POST", body: body || {} });
      if (r.ok && r.data && r.data.alerts) alertState.list = r.data.alerts;
      else if (!r.ok) window.alert((r.data && r.data.detail) || "Det gick inte.");
    } catch (e) {}
    alertState.busy = false;
    renderAlerts();
    if (window.fdLocalRefreshUsers) window.fdLocalRefreshUsers();
  }
  function placeAlerts(box) {
    var h = document.querySelector("header.logo-container") || document.querySelector("header");
    box.style.top = Math.round(h ? h.getBoundingClientRect().bottom + 8 : 72) + "px";
  }
  function renderAlerts() {
    var box = document.getElementById("fd-alerts");
    var list = alertState.list;
    if (!list.length) { if (box) box.remove(); return; }
    if (!box) { box = el("div", { id: "fd-alerts", class: "fd-alerts", role: "region", "aria-label": "Varningar för administratörer" }); document.body.appendChild(box); }
    box.innerHTML = "";
    list.slice(0, 3).forEach(function (a) {
      var t = alertText(a);
      var row = el("div", { class: "fd-alert fd-alert-" + a.kind, role: "alert" });
      row.appendChild(el("span", { class: "fd-alert-ic", "aria-hidden": "true", text: t[0] }));
      var tx = el("div", { class: "fd-alert-tx" });
      tx.appendChild(el("strong", { text: t[1] + " · " + alertTime(a.at) }));
      var p = el("span"); p.innerHTML = t[2]; tx.appendChild(p);
      row.appendChild(tx);
      var acts = el("div", { class: "fd-alert-acts" });
      var mine = a.user_id && a.user_id === alertState.me;
      if (alertState.here && a.user_id) {
        if (a.user_locked_until) acts.appendChild(el("button", { type: "button", class: "fd-alert-b", text: "Lås upp",
          onclick: function () { alertAction("/api/local/admin/users/" + a.user_id + "/unlock"); } }));
        if (a.user_blocked) acts.appendChild(el("button", { type: "button", class: "fd-alert-b", text: "Avblockera",
          onclick: function () { alertAction("/api/local/admin/users/" + a.user_id + "/block", { blocked: false }); } }));
        else if (!mine) acts.appendChild(el("button", { type: "button", class: "fd-alert-b fd-alert-danger", text: "Blockera",
          onclick: function () { if (confirm("Blockera " + (a.username || a.ident) + "? Kontot loggas ut överallt och kan inte logga in förrän du avblockerar det.")) alertAction("/api/local/admin/users/" + a.user_id + "/block", { blocked: true, reason: alertText(a)[1] }); } }));
      }
      var bIp = a.ip && !a.ip_protected && !a.ip_blocked ? a.ip : null, bMail = a.email && !a.email_blocked && !mine ? a.email : null;
      if ((bIp || bMail) && window.fdBlockSheet) acts.appendChild(el("button", { type: "button", class: "fd-alert-b fd-alert-danger",
        text: bIp && bMail ? "Blockera IP/e-post" : bIp ? "Blockera IP" : "Blockera e-post",
        onclick: function () { window.fdBlockSheet({ ip: bIp, email: bMail, reason: alertText(a)[1] }).then(function (r) { if (r) { window.fdAlerts(); if (window.fdBlocksChanged) window.fdBlocksChanged(); } }); } }));
      acts.appendChild(el("button", { type: "button", class: "fd-alert-b fd-alert-ok", text: "OK", title: "Stäng varningen",
        onclick: function () { alertAction("/api/local/admin/alerts/dismiss", { id: a.id }); } }));
      row.appendChild(acts);
      box.appendChild(row);
    });
    var foot = el("div", { class: "fd-alerts-foot" });
    if (list.length > 3) foot.appendChild(el("span", { text: "+" + (list.length - 3) + " till" }));
    foot.appendChild(el("a", { href: "/anvandare#varningar", text: "Alla varningar", onclick: function (e) { e.preventDefault(); inAppGo("/anvandare#varningar"); } }));
    if (list.length > 1) foot.appendChild(el("button", { type: "button", text: "Stäng alla",
      onclick: function () { alertAction("/api/local/admin/alerts/dismiss", { all: true }); } }));
    if (!alertState.here) foot.appendChild(el("span", { class: "fd-alerts-note", text: "Blockera och lås upp går bara hemifrån" }));
    box.appendChild(foot);
    placeAlerts(box);
  }
  window.fdAlerts = async function () {
    if (!token() || alertState.busy || !me().is_admin) return;
    try {
      var r = await api("/api/local/admin/alerts");
      if (r.ok && r.data) { alertState.list = r.data.alerts || []; alertState.here = !!r.data.admin_here; alertState.me = r.data.me; renderAlerts(); }
    } catch (e) {}
  };
  setTimeout(window.fdAlerts, 2000);
  setInterval(function () { if (!document.hidden) window.fdAlerts(); }, 60000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) window.fdAlerts(); });
  window.addEventListener("resize", function () { var b = document.getElementById("fd-alerts"); if (b) placeAlerts(b); });
  window.addEventListener("scroll", function () { var b = document.getElementById("fd-alerts"); if (b) placeAlerts(b); }, { passive: true });

  var LINK_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>';
  var IMPORT_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 15V3"/><path d="m7 8 5-5 5 5"/><path d="M5 15v4a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4"/></svg>';
  var THEME_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a9 9 0 1 0 0 18c1.1 0 1.6-.8 1.6-1.6 0-.5-.2-.8-.4-1.1-.3-.3-.4-.7-.4-1.1 0-.9.7-1.6 1.6-1.6H16a5 5 0 0 0 5-5c0-4.1-4-7.6-9-7.6Z"/><circle cx="7.5" cy="11" r="1"/><circle cx="10" cy="7" r="1"/><circle cx="14.5" cy="7" r="1"/></svg>';

  function mobileTheme() { var t = lsGet("fd_mobile_theme"); return t === "B" ? "B" : "A"; }
  function applyMobileTheme(t) {
    if (t) lsSet("fd_mobile_theme", t);
    document.documentElement.setAttribute("data-fd-mtheme", mobileTheme());
  }
  window.fdSetMobileTheme = function (t) { applyMobileTheme(t); var r = document.getElementById("fd-mchips"); if (r) r.remove(); patchMobileChrome(); };
  applyMobileTheme();

  function canRequest() {
    var u = me();
    return u.is_admin || u.can_request_movies || u.can_request_tv || (u.auth_provider !== "local" && !u.site_perms);
  }
  function quickItems() {
    var q = [];
    q.push(["/dilemma", "Vad ska jag se?"]);
    if (canRequest()) q.push(["/requests", "Önskemål"]);
    q.push(["/plex", "Plex"]);
    return q;
  }

  // Randomizer som litet val (film / tv-serie / lista)
  function randomPopup(anchor) {
    var old = document.getElementById("fd-mrnd");
    if (old) { old.remove(); return; }
    var box = el("div", { id: "fd-mrnd", class: "fd-mrnd", role: "menu" });
    [["movie", "🎬 Random film"], ["tv", "📺 Random tv-serie"], ["list", "📋 Random lista"]].forEach(function (t) {
      box.appendChild(el("button", { type: "button", role: "menuitem", text: t[1], onclick: function (e) {
        e.stopPropagation(); box.remove(); closeUserMenu(); randomGo(t[0]); } }));
    });
    var r = anchor.getBoundingClientRect();
    box.style.top = Math.round(r.bottom + 6) + "px";
    box.style.left = Math.max(8, Math.min(innerWidth - 200, Math.round(r.left))) + "px";
    document.body.appendChild(box);
    setTimeout(function () {
      document.addEventListener("click", function off(e) { if (!box.contains(e.target)) { box.remove(); document.removeEventListener("click", off, true); } }, true);
    }, 0);
  }

  var lastReqCount = 0;
  function paintWishBadge() {
    var b = document.getElementById("fd-mwish-badge");
    if (!b) return;
    b.textContent = lastReqCount ? String(lastReqCount) : ""; b.hidden = !lastReqCount;
  }

  function chipActive(href) {
    var p = location.pathname;
    if (href === "/dilemma") return /^\/(ka\/)?(dilemma|tv-forslag)/.test(p);
    if (href === "/plex") return /^\/(plex|senaste)(\/|$)/.test(p);
    return p.indexOf(href) === 0;
  }

  function patchMobileChrome() {
    var nav = document.querySelector('nav[aria-label="Primary"]');
    if (nav) {
      // Bort med "Menu" (den stora rutmenyn) – allt finns i profilmenyn och snabbvalen
      nav.querySelectorAll("button").forEach(function (b) { if (/^\s*menu\s*$/i.test(b.textContent || "")) hide(b); });
      var movies = nav.querySelector('a[href="/movies"]');
      var shows = document.getElementById("fd-tab-foryou");
      if (movies && !shows) {
        shows = movies.cloneNode(true);
        shows.id = "fd-tab-foryou";
        shows.setAttribute("href", "/discover");
        var svg = shows.querySelector("svg");
        if (svg) { var tmp = document.createElement("span"); tmp.innerHTML = SPARK_ICON; var ic = tmp.firstChild;
                   ic.setAttribute("class", svg.getAttribute("class") || ""); svg.replaceWith(ic); }
        var spans = shows.querySelectorAll("span"); if (spans.length) spans[spans.length - 1].textContent = "Upptäck";
        shows.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); inAppGo("/discover"); }, true);
        movies.insertAdjacentElement("afterend", shows);
      }
      var home = nav.querySelector('a[href="/"]'), hs = home && home.querySelectorAll("span");
      if (hs && hs.length && hs[hs.length - 1].textContent === "Home") hs[hs.length - 1].textContent = "Hem";
      var mvs = movies && movies.querySelectorAll("span");
      if (mvs && mvs.length && mvs[mvs.length - 1].textContent !== "Utbud") mvs[mvs.length - 1].textContent = "Utbud";
      // Plex och Slumpa sist i raden (klonas från Upptäck så att stilen följer med)
      // Plex mitt i raden (efter Upptäck), Slumpa sist
      var lastTab = nav.querySelector('a[href="/lists"]') || shows;
      [["fd-tab-plex", "/plex", "Plex", CLAP_ICON, "Plex"], ["fd-tab-slumpa", "/slumpa", "Slumpa", QMARK_ICON, "Slumpa"]].forEach(function (d) {
        var t = document.getElementById(d[0]);
        if (!t && shows && lastTab) {
          t = shows.cloneNode(true);
          t.id = d[0]; t.setAttribute("href", d[1]); 
          t.classList.remove("fd-nav-tab--on", "text-accent"); t.classList.add("text-text-2"); t.removeAttribute("aria-current");
          var pill = t.querySelector(".fd-nav-pill");
          if (pill) { pill.innerHTML = d[3]; pill.firstChild.setAttribute("class", "h-[22px] w-[22px]"); }
          var sp = t.querySelectorAll("span"); if (sp.length) sp[sp.length - 1].textContent = d[2];
          t.addEventListener("click", function (e) { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); e.stopPropagation(); inAppGo(d[1]); }, true);
          var after = d[0] === "fd-tab-plex" ? shows : lastTab;
          after.insertAdjacentElement("afterend", t);
        }
      });
      var mlists = nav.querySelector('a[href="/lists"]');
      var mls = mlists && mlists.querySelectorAll("span");
      if (mls && mls.length && mls[mls.length - 1].textContent === "Lists") mls[mls.length - 1].textContent = "Listor";
      // Markering: våra val (Upptäck, Plex, Slumpa) – när ett av dem är aktivt släcks appens egna
      var p = location.pathname;
      var ours = [["fd-tab-foryou", /^\/(for-dig|discover)/], ["fd-tab-plex", /^\/(plex|senaste)(\/|$)/], ["fd-tab-slumpa", /^\/slumpa\/?$/]];
      var anyOurs = ours.some(function (d) { return d[1].test(p); });
      function mark(a, on) {
        if (!a || a.classList.contains("fd-nav-tab--on") === on) return;
        a.classList.toggle("fd-nav-tab--on", on); a.classList.toggle("text-accent", on); a.classList.toggle("text-text-2", !on);
        if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
      }
      ours.forEach(function (d) { mark(document.getElementById(d[0]), d[1].test(p)); });
      if (anyOurs) nav.querySelectorAll("a.fd-nav-tab:not([id])").forEach(function (a) { mark(a, false); });
    }
    // Raden med snabbval under sidhuvudet används inte längre (Plex och Slumpa ligger i menyraden)
    var oldRow = document.getElementById("fd-mchips");
    if (oldRow) oldRow.remove();
    // Mobil: "+ Önska" i sidhuvudet, mellan loggan och sökikonen -> Önskemål
    var hrow = document.querySelector("header .flex.items-center.h-16");
    var wish = document.getElementById("fd-mwish");
    if (hrow && token() && canRequest()) {
      if (!wish) {
        wish = el("a", { id: "fd-mwish", class: "fd-mwish", href: "/requests", "aria-label": "Önska – dina önskemål", onclick: function (e) {
          if (e.metaKey || e.ctrlKey) return; e.preventDefault(); e.stopPropagation(); inAppGo("/requests"); } });
        var ic = el("span", { class: "fd-mwish-ic" }); ic.innerHTML = PLUS_ICON;
        ic.appendChild(el("span", { id: "fd-mwish-badge", class: "fd-mwish-badge", hidden: "" }));
        wish.appendChild(ic);
        wish.appendChild(el("span", { class: "fd-mwish-txt", text: "Önska" }));
        if (hrow.firstElementChild) hrow.firstElementChild.insertAdjacentElement("afterend", wish); else hrow.appendChild(wish);
        document.documentElement.classList.add("fd-has-mwish");
        paintWishBadge();
      }
      wish.classList.toggle("on", /^\/requests(\/|$)/.test(location.pathname));
    } else if (wish) { wish.remove(); document.documentElement.classList.remove("fd-has-mwish"); }
  }

  function closeUserMenu() {
    var box = document.querySelector(".fd-umenu");
    var btn = box && box.parentElement && Array.prototype.filter.call(box.parentElement.children, function (c) { return c.tagName === "BUTTON"; })[0];
    if (!btn) btn = document.querySelector('header button[aria-expanded="true"]');
    if (btn && box && box.offsetParent) { btn.click(); return; }
    ["mousedown", "pointerdown", "click"].forEach(function (t) { document.body.dispatchEvent(new MouseEvent(t, { bubbles: true })); });
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  }

  var adminOpen = false;
  try { adminOpen = sessionStorage.getItem("fd-admin-open") === "1"; } catch (e) {}
  var ADMIN_SUBS = ["fd-menu-users", "fd-menu-conn", "fd-menu-themes", "fd-menu-import", "fd-menu-pmatch", "fd-menu-inbox", "fd-menu-sf", "fd-menu-lc", "fd-menu-update"];
  function paintAdminGroup() {
    var a = document.getElementById("fd-menu-admin");
    if (!a) return;
    var ex = adminOpen ? "true" : "false";
    if (a.getAttribute("aria-expanded") !== ex) a.setAttribute("aria-expanded", ex);
    if (a.classList.contains("fd-open") !== adminOpen) a.classList.toggle("fd-open", adminOpen);
    if (!a.querySelector(".fd-menu-caret")) a.appendChild(el("span", { class: "fd-menu-caret", "aria-hidden": "true", text: "▾" }));
    ADMIN_SUBS.forEach(function (id) { var it = document.getElementById(id); if (it && it.hidden !== !adminOpen) it.hidden = !adminOpen; });
    // Olästa meddelanden syns på Admins när gruppen är hopfälld
    var b = a.querySelector(".fd-msg-badge");
    var n = !adminOpen && msgCounts.inbox ? msgCounts.inbox : 0;
    if (!n) { if (b) b.remove(); }
    else { if (!b) { b = el("span", { class: "fd-msg-badge" }); a.appendChild(b); } if (b.textContent !== String(n)) b.textContent = String(n); }
  }

  function addMenuItem(profile, after, id, href, label, iconSvg) {
    var item = document.getElementById(id);
    if (item) return item;
    item = profile.cloneNode(true);
    item.id = id;
    item.setAttribute("href", href);
    var svg = item.querySelector("svg");
    if (svg) {
      var tmp = document.createElement("span");
      tmp.innerHTML = iconSvg;
      var icon = tmp.firstChild;
      icon.setAttribute("class", svg.getAttribute("class") || "");
      svg.replaceWith(icon);
    }
    setLabel(item, label);
    item.addEventListener("click", function (e) {
      e.preventDefault(); e.stopPropagation();
      if (href === "#admin") { adminOpen = !adminOpen; try { sessionStorage.setItem("fd-admin-open", adminOpen ? "1" : ""); } catch (er) {} paintAdminGroup(); return; }
      document.body.click();   // stäng användarmenyn
      if (href === "#guide") { if (window.fdTour) window.fdTour(); return; }
      inAppGo(href);
    }, true);
    after.insertAdjacentElement("afterend", item);
    return item;
  }

  // Originalets adminmeny och annat som inte används här (vissa val kraschar sidan) – tas bort helt
  var USER_MENU_HIDE = /^(about|contact|my library|mitt bibliotek|franchises?|filmserier|play & community|admin|tips:\s*(on|off)|sounds:\s*(on|off)|video tour|enable superuser stuff|disable superuser stuff|import movie|db diagnostics|users|widget stats|app downloads|feedback inbox|server cheatsheet|.+'s notes)$/i;
  function patchUserMenu() {
    var profile = null;
    document.querySelectorAll('a[href="/profile"]').forEach(function (a) {
      if (!profile && visible(a) && (a.textContent || "").trim() === "Profile" && !a.closest("main") && !a.closest(".grid") && !a.closest("nav[aria-label=Primary]")) profile = a;
    });
    if (!profile) return;
    var menu = profile.parentElement && profile.parentElement.parentElement;
    var u = me(), last = profile;
    // "För dig" finns redan i toppmenyn (dator) och flikraden (mobil) – inte en gång till här
    var oldFy = document.getElementById("fd-menu-foryou"); if (oldFy) oldFy.remove();
    last = addMenuItem(profile, last, "fd-menu-mylists", "/mina-listor", "Mina listor", MYLIST_ICON);
    last = addMenuItem(profile, last, "fd-menu-franchises", "/filmserier", "Filmserier", FRANCH_ICON);
    last = addMenuItem(profile, last, "fd-menu-toplists", "/topplistor", "Topplistor", TOP_ICON);
    last = addMenuItem(profile, last, "fd-menu-recent", "/senast-visade", "Senast visade", CLOCK_ICON);
    last = addMenuItem(profile, last, "fd-menu-tastetest", "/smaktest", "Smaktest", TASTE_ICON);
    last = addMenuItem(profile, last, "fd-menu-poster", "/smakposter", "Smakposter", IMAGE_ICON);
    last = addMenuItem(profile, last, "fd-menu-swipe", "/swipe", "Filmval tillsammans", SWIPE_ICON);
    last = addMenuItem(profile, last, "fd-menu-cal", "/kalender", "Kalender", CAL_ICON);
    // Nytt (torrentflödet): bara administratörer och konton med behörigheten torrent
    var trItem = document.getElementById("fd-menu-torrent");
    if (u.is_admin || u.can_torrent) last = addMenuItem(profile, last, "fd-menu-torrent", "/nytt", "Torrents", REQ_ICON);
    else if (trItem) trItem.remove();
    last = addMenuItem(profile, last, "fd-menu-news", "/nytt-i-plex", "Nytt i Plex", NEWS_ICON);
    last = addMenuItem(profile, last, "fd-menu-stats", "/ditt-filmar", "Ditt filmår", STATS_ICON);
    last = addMenuItem(profile, last, "fd-menu-account", "/konto", "Konto och säkerhet", LOCK_ICON);
    last = addMenuItem(profile, last, "fd-menu-guide", "#guide", "Guide – så funkar sidan", GUIDE_ICON);
    last = addMenuItem(profile, last, "fd-menu-kontakt", "/kontakt", "Kontakt", MAIL_ICON);
    // Adminsidorna går bara att använda hemifrån (ADMIN_NETWORKS) – visa dem bara där
    // Allt som bara admins ser samlas under "Admins" (fälls ut i menyn)
    var here = adminHere !== null ? adminHere : u.admin_here !== false;
    if (u.is_admin && !here) {   // utanför hemnätet: ta bort adminsidorna som inte går att använda där
      ADMIN_SUBS.forEach(function (id) { var it = document.getElementById(id); if (it && id !== "fd-menu-update") it.remove(); });
    }
    if (u.is_admin && here) {
      var adm = addMenuItem(profile, last, "fd-menu-admin", "#admin", "Admins", ADMIN_ICON);
      last = adm;
      [["fd-menu-users", "/anvandare", "Användare", USERS_ICON], ["fd-menu-conn", "/anslutningar", "Anslutningar", CONN_ICON],
       ["fd-menu-themes", "/teman", "Teman", THEME_ICON], ["fd-menu-import", "/importera", "Importera titel", IMPORT_ICON],
       ["fd-menu-pmatch", "/plex-matchning", "Plex-matchning", LINK_ICON],
       ["fd-menu-inbox", "/meddelanden", "Meddelanden", MAIL_ICON],
       ["fd-menu-sf", "/streamforge", "StreamForge", SF_ICON],
       ["fd-menu-lc", "/library-lifecycle", "Library lifecycle", LC_ICON]].concat(canUpdate ? [["fd-menu-update", "/uppdatera", "Uppdatera", UPDATE_ICON]] : []).forEach(function (d) {
        last = addMenuItem(profile, last, d[0], d[1], d[2], d[3]);
        last.classList.add("fd-menu-sub");
      });
      paintAdminGroup();
    } else if (canUpdate) {
      // Utanför hemnätet: bara Uppdatera (skyddas av e-postkod)
      var adm2 = addMenuItem(profile, last, "fd-menu-admin", "#admin", "Admins", ADMIN_ICON);
      last = addMenuItem(profile, adm2, "fd-menu-update", "/uppdatera", "Uppdatera", UPDATE_ICON);
      last.classList.add("fd-menu-sub");
      paintAdminGroup();
    }
    [["fd-menu-app", "/app", "Get the app"]].forEach(function (d) {
      if (document.getElementById(d[0])) { last = document.getElementById(d[0]); return; }
      last = addMenuItem(profile, last, d[0], d[1], d[2], PLAY_ICON);
      last.classList.add("fd-mob-only");
    });
    // Själva menyrutan: närmaste förälder som är absolut/fast placerad
    var boxEl = profile;
    while (boxEl && boxEl !== document.body && !/^(absolute|fixed)$/.test(getComputedStyle(boxEl).position)) boxEl = boxEl.parentElement;
    if (!boxEl || boxEl === document.body) boxEl = null;
    if (boxEl && !boxEl.querySelector(".fd-menu-close")) {
      // Stängknapp (mobil)
      var x = el("button", { type: "button", class: "fd-menu-close fd-mob-only", "aria-label": "Stäng menyn", text: "✕",
        onclick: function (e) { e.preventDefault(); e.stopPropagation(); closeUserMenu(); } });
      boxEl.classList.add("fd-umenu");
      boxEl.insertBefore(x, boxEl.firstChild);
    }
    // Tema B: snabbval överst i profilmenyn (mobil)
    var quick = boxEl && boxEl.querySelector(".fd-mquick");
    if (boxEl && mobileTheme() === "B" && !quick) {
      quick = el("div", { class: "fd-mquick fd-mob-only" });
      quickItems().filter(function (q) { return q[0] !== "/dilemma"; }).forEach(function (q) {
        quick.appendChild(el("a", { href: q[0], text: (q[0] === "/plex" ? "▶ " : "🙋 ") + q[1], onclick: function (e) {
          e.preventDefault(); e.stopPropagation(); closeUserMenu(); inAppGo(q[0]); } }));
      });
      var rr = el("div", { class: "fd-mquick-rnd" });
      rr.appendChild(el("span", { text: "🎲 Random" }));
      [["movie", "film"], ["tv", "serie"], ["list", "lista"]].forEach(function (t) {
        rr.appendChild(el("button", { type: "button", text: t[1], onclick: function (e) {
          e.preventDefault(); e.stopPropagation(); closeUserMenu(); randomGo(t[0]); } }));
      });
      quick.appendChild(rr);
      // Under rutan med namnet (✕ ligger uppe till höger bredvid namnet)
      var first = Array.prototype.filter.call(boxEl.children, function (c) { return !c.classList.contains("fd-menu-close"); })[0];
      if (first) first.insertAdjacentElement("afterend", quick); else boxEl.appendChild(quick);
    } else if (quick && mobileTheme() !== "B") quick.remove();
    paintMsgBadges();
    (menu || document).querySelectorAll("button, a").forEach(function (b) {
      if (b.id && b.id.indexOf("fd-") === 0) return;
      var t = (b.textContent || "").trim().replace(/\s+/g, " ");
      if (USER_MENU_HIDE.test(t)) hide(b.parentElement && b.parentElement.childElementCount === 1 ? b.parentElement : b);
    });
  }

  /* Länkar till Discover/Famous Fans/Coffee var de än dyker upp (t.ex. i "More"-menyn) */
  function hideExtraLinks() {
    document.querySelectorAll('a[href="/discover"]:not([id^=fd-]), a[href="/famous-fans"], a[href="/recommended-by"], a[href="/about"], a[href="/contact"]').forEach(function (a) {
      if (!a.closest("main")) hide(a.parentElement && a.parentElement.tagName === "LI" ? a.parentElement : a);
    });
    document.querySelectorAll("header ~ * a, header ~ * button, [role=menu] a, [role=menu] button").forEach(function (b) {
      if (b.closest("main")) return;
      var t = (b.textContent || "").trim();
      if (/^(famous fans|coffee|buy me a coffee)$/i.test(t)) hide(b);
    });
  }

  /* ---------- TV: menyvalen "TV-förslag" och "TV-shows" ---------- */
  function spaNavigate(href) {
    history.pushState({}, "", href);
    window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
  }

  function addTvNav() {
    var navLinks = Array.prototype.slice.call(document.querySelectorAll("header nav a"));
    // Movies och TV-shows är ett och samma menyval (Movies visar båda); i stället får "För dig" plats
    var mv = navLinks.filter(function (a) { return a.getAttribute("href") === "/movies" && !a.id; })[0];
    if (mv) {
      var ml = mv.querySelector("span") || mv;
      if (ml.textContent !== "Movies & TV") ml.textContent = "Movies & TV";
    }
    var lsl = navLinks.filter(function (a) { return a.getAttribute("href") === "/lists" && !a.id; })[0];
    if (lsl) {
      var ll = lsl.querySelector("span") || lsl;
      if (ll.textContent !== "Listor") ll.textContent = "Listor";
    }
    [["/movies", "/discover", "Upptäck", "fd-nav-foryou"]].forEach(function (d) {
      if (document.getElementById(d[3])) return;
      var src = navLinks.filter(function (a) { return a.getAttribute("href") === d[0]; })[0];
      // Klona ett menyval som inte är markerat (Lists), annars följer "aktiv"-stilen med
      var tpl = navLinks.filter(function (a) { return /^\/(lists|dilemma|movies)$/.test(a.getAttribute("href") || "") && !a.getAttribute("aria-current"); })[0] || src;
      if (!src || !tpl) return;
      var item = src.parentElement && src.parentElement.getAttribute("data-fit-item") !== null ? src.parentElement : src;
      var titem = tpl.parentElement && tpl.parentElement.getAttribute("data-fit-item") !== null ? tpl.parentElement : tpl;
      var clone = titem.cloneNode(true);
      var a = clone.tagName === "A" ? clone : clone.querySelector("a");
      a.id = d[3];
      a.setAttribute("href", d[1]);
      a.removeAttribute("aria-current");
      var label = a.querySelector("span") || a;
      label.textContent = d[2];
      a.addEventListener("click", function (e) {
        if (e.metaKey || e.ctrlKey || e.shiftKey) return;
        e.preventDefault();
        e.stopPropagation();
        inAppGo(d[1]);
      }, true);
      item.insertAdjacentElement("afterend", clone);
    });
    // Markera aktivt menyval
    var p = location.pathname;
    if (mv) mv.classList.toggle("fd-nav-active", /^\/(movies|tv-shows)\/?$/.test(p));
    [["fd-nav-tvforslag", "/tv-forslag"], ["fd-nav-foryou", "/discover"]].forEach(function (d) {
      var a = document.getElementById(d[0]);
      if (a) a.classList.toggle("fd-nav-active", p.indexOf(d[1]) === 0);
    });
    [["fd-nav-plex", /^\/(plex|senaste)(\/|$)/], ["fd-nav-requests", /^\/requests(\/|$)/]].forEach(function (d) {
      var a = document.getElementById(d[0]);
      if (a) a.classList.toggle("fd-nav-active", d[1].test(p));
    });
    if (/^\/tv-(shows|forslag)/.test(p)) {
      navLinks.forEach(function (a) {
        var h = a.getAttribute("href");
        if (h === "/movies" || h === "/dilemma") a.classList.add("fd-nav-inactive");
      });
    } else {
      navLinks.forEach(function (a) { a.classList.remove("fd-nav-inactive"); });
    }
  }

  /* Byte mellan film- och TV-sidor: ladda om sidan så att appens minne (sökresultat) töms.
     Sidorna är desamma, så appen skulle annars visa filmer på TV-shows och tvärtom. */
  var TV_PATH = /^\/(ka\/)?tv-(shows|forslag)(\/|$)/;
  var startedAsTv = TV_PATH.test(location.pathname);
  // TV-shows finns inte längre som eget menyval – gamla länkar går till Movies & TV (bara serier)
  if (/^\/(ka\/)?tv-shows\/?$/.test(location.pathname)) location.replace("/movies?media=tv");
  function guardMediaSwitch() {
    var nowTv = TV_PATH.test(location.pathname);
    var appPage = /^\/(ka\/)?(movies|dilemma|tv-shows|tv-forslag)\/?$/.test(location.pathname);
    if (nowTv !== startedAsTv && (nowTv || appPage)) location.reload();
  }
  window.addEventListener("popstate", function () { setTimeout(guardMediaSwitch, 0); });

  /* Movies & TV: välj Alla / Filmer / Serier (sidan visar båda som standard) */
  function mediaParam() { var m = new URLSearchParams(location.search).get("media"); return m === "movie" || m === "tv" ? m : ""; }
  function mediaChips() {
    var old = document.getElementById("fd-media-chips");
    if (!/^\/movies\/?$/.test(location.pathname) || new URLSearchParams(location.search).get("list_id")) { if (old) old.remove(); return; }
    var search = document.querySelector('main input[placeholder^="Search titles"], main input[placeholder^="Sök titlar"]');
    var box = search && (search.closest("form") || search.parentElement);
    if (!box || !box.parentElement) return;
    // Mobil: sökfältet delar rad (flex) med filterknappen – lägg Alla/Filmer/Serier på egen rad ovanför,
    // så att sökfältet får hela bredden
    var host = box, hp = box.parentElement;
    if (hp && hp.tagName !== "MAIN" && hp.children.length > 1) {
      var hcs = getComputedStyle(hp);
      if (hcs.display.indexOf("flex") >= 0 && !/column/.test(hcs.flexDirection)) host = hp;
    }
    if (old && old.nextElementSibling === host) {
      old.querySelectorAll("button").forEach(function (b) { b.classList.toggle("on", b.getAttribute("data-m") === mediaParam()); });
      return;
    }
    if (old) old.remove();
    var row = el("div", { id: "fd-media-chips", class: "fd-media-chips", role: "group", "aria-label": "Visa" });
    [["", "Alla"], ["movie", "Filmer"], ["tv", "Serier"]].forEach(function (c) {
      var b = el("button", { type: "button", "data-m": c[0], text: c[1], class: mediaParam() === c[0] ? "on" : "" });
      b.addEventListener("click", function () {
        if (mediaParam() === c[0]) return;
        var q = new URLSearchParams(location.search);
        if (c[0]) q.set("media", c[0]); else q.delete("media");
        q.set("page", "1");
        location.href = "/movies?" + q.toString();   // ladda om så att appens sökminne töms
      });
      row.appendChild(b);
    });
    host.parentElement.insertBefore(row, host);
  }

  // Göm Topp 10 medan man söker, så att träffarna hamnar högre upp
  document.addEventListener("input", function (e) {
    var t = e.target;
    if (!t || t.tagName !== "INPUT" || !t.closest("main")) return;
    var ph = t.getAttribute("placeholder") || "";
    if (!/^(Search titles|Sök titlar)/.test(ph)) return;
    document.body.classList.toggle("fd-searching", !!t.value.trim());
  }, true);
  window.addEventListener("popstate", function () { document.body.classList.remove("fd-searching"); });

  /* Movies & TV: "Topp 10" överst – filmer eller serier (växla), standard efter valt urval */
  var top10Cache = {};
  function top10() {
    var old = document.getElementById("fd-top10");
    var chips = document.getElementById("fd-media-chips");
    var q = new URLSearchParams(location.search);
    var plain = /^\/movies\/?$/.test(location.pathname) && !q.get("list_id") && !q.get("q") && !q.get("query");
    if (!plain || !chips) { if (old) old.remove(); return; }
    // På mobilen ligger urvalsknapparna i en rad (flex) ihop med sök/filter – lägg Topp 10 ovanför hela raden
    var anchor = chips;
    while (anchor.parentElement && anchor.parentElement.tagName !== "MAIN") {
      var cs = getComputedStyle(anchor.parentElement);
      if (!/flex|grid/.test(cs.display) || /column/.test(cs.flexDirection) && cs.display.indexOf("flex") >= 0) break;
      anchor = anchor.parentElement;
    }
    if (old && old.nextElementSibling === anchor) return;
    if (old) old.remove();
    var kind = mediaParam();
    if (!kind) { try { kind = localStorage.getItem("fd-top10") === "tv" ? "tv" : "movie"; } catch (e) { kind = "movie"; } }
    var wrap = el("section", { id: "fd-top10", class: "fd-top10", "aria-label": "Topp 10" });
    var head = el("div", { class: "fd-top10-h" });
    var h = el("h2", { text: "Topp 10" });
    var sw = el("div", { class: "fd-top10-sw", role: "group", "aria-label": "Topp 10 – visa" });
    var rowEl = el("ol", { class: "fd-top10-row" });
    head.appendChild(h); head.appendChild(sw); wrap.appendChild(head); wrap.appendChild(rowEl);
    function paint(items) {
      rowEl.textContent = "";
      if (!items || !items.length) { rowEl.appendChild(el("li", { class: "fd-top10-empty", text: "Inget att visa just nu." })); return; }
      items.slice(0, 10).forEach(function (m, i) {
        var a = el("a", { href: "/movies/" + m.id, class: "fd-top10-card", title: m.title + (m.year ? " (" + m.year + ")" : "") });
        a.addEventListener("click", function (e) { e.preventDefault(); spaNavigate("/movies/" + m.id); });
        var pic = el("div", { class: "fd-top10-pic" });
        if (m.poster_url) pic.appendChild(el("img", { src: m.poster_url, alt: "", loading: "lazy" }));
        a.appendChild(el("span", { class: "fd-top10-n", text: String(i + 1) }));
        a.appendChild(pic);
        var li = el("li"); li.appendChild(a); rowEl.appendChild(li);
      });
    }
    async function load(k) {
      sw.querySelectorAll("button").forEach(function (b) { b.classList.toggle("on", b.getAttribute("data-k") === k); b.setAttribute("aria-pressed", b.getAttribute("data-k") === k ? "true" : "false"); });
      h.textContent = k === "tv" ? "Topp 10 serier" : "Topp 10 filmer";
      if (top10Cache[k]) { paint(top10Cache[k]); return; }
      var r = await api("/api/v1/movies/advanced-search/?media=" + k + "&sort_by=popularity&sort_order=desc&rating_mode=rated&page=1&page_size=10&light=true");
      var items = r.ok && r.data ? (r.data.results || r.data.items || []) : [];
      if (r.ok) top10Cache[k] = items;
      paint(items);
    }
    [["movie", "Filmer"], ["tv", "Serier"]].forEach(function (c) {
      var b = el("button", { type: "button", "data-k": c[0], text: c[1] });
      b.addEventListener("click", function () { try { localStorage.setItem("fd-top10", c[0]); } catch (e) {} load(c[0]); });
      sw.appendChild(b);
    });
    anchor.parentElement.insertBefore(wrap, anchor);
    load(kind);
  }

  /* Texter på TV-sidorna (sidorna är samma som Movies/Vad ska jag se?) */
  function tvTexts() {
    var p = location.pathname;
    mediaChips();
    top10();
    if (/^\/movies\/?$/.test(p) && mediaParam() !== "movie") {
      var w2 = document.createTreeWalker(document.querySelector("main") || document.body, NodeFilter.SHOW_TEXT), n2;
      var word = mediaParam() === "tv" ? "serier" : "titlar";
      while ((n2 = w2.nextNode())) {
        var t2 = n2.nodeValue;
        if (t2 && /^\s*[\d,.\s]+ movies?\s*$/i.test(t2)) n2.nodeValue = t2.replace(/movies?/i, word);
      }
    }
    var shows = /^\/tv-shows/.test(p), sugg = /^\/tv-forslag/.test(p);
    if (!shows && !sugg) return;
    if (shows && /movies/i.test(document.title)) document.title = "TV-shows | Filmkväll";
    if (sugg && !/^TV-förslag/.test(document.title)) document.title = "TV-förslag | Filmkväll";
    var walker = document.createTreeWalker(document.querySelector("main") || document.body, NodeFilter.SHOW_TEXT);
    var n;
    while ((n = walker.nextNode())) {
      var t = n.nodeValue;
      if (!t || !t.trim()) continue;
      var r = t;
      if (shows) {
        r = r.replace(/^([\d,.\s]+) movies?$/i, "$1 serier")
             .replace(/^No movies found$/i, "Inga serier hittades")
             .replace(/^Movies$/, "TV-shows");
      }
      if (r !== t) n.nodeValue = r;
    }
  }

  /* ---------- Bort med allt som inte har med TMDB eller Plex att göra ---------- */
  var HIDE_HEADINGS = /^(awards and festivals|from the critics'? polls|film dilemma'?s picks|one of a kind|reader reviews|comments|recommended by|famous fans|reviews from critics|critics)$/i;
  var AFFILIATE_TEXT = /amazon associate|may earn from|affiliate disclosure/i;

  function hide(n) { if (n && n.style.display !== "none") n.style.display = "none"; }

  function sectionOf(h) {
    // Närmaste omslutande sektion, men aldrig hela <main>
    var n = h.closest("section");
    if (n && n.tagName !== "MAIN" && !n.contains(document.querySelector("main h1"))) return n;
    n = h.parentElement;
    return n && n.tagName !== "MAIN" ? n : h;
  }

  /* ---------- Upptäck (/discover): egna flikar först – "Baserat på vad du sett" och "Utifrån smaktestet" ---------- */
  // discSel: null = inte bestämt än för det här besöket, "seen"/"taste" = vår flik, "" = en av originalets flikar
  var discSel = null;
  var DISC_TABS = [["seen", "✨", "Baserat på vad du sett", "För dig"], ["taste", "🧪", "Utifrån smaktestet", "Smaktest"]];
  function patchDiscover() {
    var sec = document.getElementById("discover-more-section");
    if (location.pathname !== "/discover" || !sec) { discSel = null; return; }
    var tl = sec.querySelector("[role=tablist]");
    if (!tl) return;
    var q = new URLSearchParams(location.search);
    if (discSel === null) discSel = q.get("fd") === "smaktest" ? "taste" : (q.get("tab") || q.get("ids") || q.get("id")) ? "" : "seen";
    var reactTabs = Array.prototype.filter.call(tl.querySelectorAll("button[role=tab]"), function (b) { return !b.classList.contains("fd-disc-tab"); });
    if (!reactTabs.length) return;
    var inactive = reactTabs.filter(function (b) { return b.getAttribute("aria-selected") !== "true"; })[0];
    var active = reactTabs.filter(function (b) { return b.getAttribute("aria-selected") === "true"; })[0];
    if (active && !active.dataset.fdCls) active.dataset.fdCls = active.className;
    if (!document.getElementById("fd-disc-seen")) {
      DISC_TABS.slice().reverse().forEach(function (t) {
        var wrap = reactTabs[0].parentElement.cloneNode(false);
        var b = document.createElement("button");
        b.type = "button"; b.id = "fd-disc-" + t[0]; b.setAttribute("role", "tab"); b.dataset.fdk = t[0];
        b.innerHTML = '<span aria-hidden="true">' + t[1] + '</span><span class="fd-ds-long">' + t[2] + '</span><span class="fd-ds-short">' + t[3] + '</span>';
        b.addEventListener("click", function () { discSel = t[0]; patchDiscover(); });
        wrap.appendChild(b);
        tl.insertBefore(wrap, tl.firstChild);
      });
      tl.addEventListener("click", function (e) {
        var b = e.target.closest && e.target.closest("button[role=tab]");
        if (b && !b.dataset.fdk) { discSel = ""; setTimeout(patchDiscover, 0); }
      }, true);
    }
    var actCls = (active && active.dataset.fdCls) || (active && active.className) || "";
    var inCls = (inactive && inactive.className) || "";
    DISC_TABS.forEach(function (t) {
      var b = document.getElementById("fd-disc-" + t[0]); if (!b) return;
      var on = discSel === t[0], cls = "fd-disc-tab " + (on ? actCls : inCls);
      if (b.className !== cls) b.className = cls;
      if (b.getAttribute("aria-selected") !== String(on)) b.setAttribute("aria-selected", String(on));
    });
    reactTabs.forEach(function (b) {
      if (b.getAttribute("aria-selected") === "true") {
        if (discSel) { if (b.className !== inCls && inCls) b.className = inCls; }
        else if (b.dataset.fdCls && b.className !== b.dataset.fdCls) b.className = b.dataset.fdCls;
      }
    });
    sec.classList.toggle("fd-seen-on", !!discSel);
    DISC_TABS.forEach(function (t) {
      var id = "fd-disc-" + t[0] + "-box", box = document.getElementById(id);
      if (discSel === t[0] && !box) {
        box = document.createElement("section");
        box.id = id; box.className = "card p-4 sm:p-6 fd-local-root fd-disc-box";
        sec.querySelector("section").insertAdjacentElement("afterend", box);
        if (window.fdForYou) window.fdForYou(box, t[0]).catch(function () {
          box.appendChild(Object.assign(document.createElement("p"), { className: "msg error", textContent: "Kunde inte hämta förslag." }));
        });
      }
      if (box && box.hidden !== (discSel !== t[0])) box.hidden = discSel !== t[0];
    });
  }

  /* Quizet: rubriken ovanför texten visar frågetypen (Citat / Tagline / Handling) */
  function patchQuiz() {
    if (!/^\/discover\/quote-quiz/.test(location.pathname)) return;
    var bq = document.querySelector("main blockquote");
    var lab = bq && bq.previousElementSibling;
    var want = window.__fdQuizLabel || "Citat";
    if (lab && lab.tagName === "P" && lab.textContent !== want) lab.textContent = want;
  }

  function patchFixer() {
    // The Fixer: inga Amazon-länkar, svenska texter
    document.querySelectorAll(".fixer-theme").forEach(function (fx) {
      fx.querySelectorAll("a").forEach(function (a) {
        if (/amazon\./i.test(a.href || "") || /^Watch on Amazon$/i.test((a.textContent || "").trim())) a.style.display = "none";
      });
      fx.querySelectorAll("p, span").forEach(function (el) {
        if (el.childElementCount) return;
        var t = (el.textContent || "").trim();
        if (/^As an Amazon Associate/i.test(t)) el.style.display = "none";
        else if (/^Only real films from the .* catalog\.$/i.test(t)) el.textContent = "Bara riktiga filmer ur Filmkvälls katalog.";
        else if (t === "Tell it your dilemma.") el.textContent = "Berätta vad du är sugen på.";
      });
      fx.querySelectorAll("input, textarea").forEach(function (i) {
        if (/^a heist movie/i.test(i.placeholder || "")) i.placeholder = "t.ex. en mysig svensk komedi från 90-talet";
      });
      fx.querySelectorAll("button").forEach(function (b) {
        if (b.childNodes.length && (b.textContent || "").trim() === "Ask") {
          b.childNodes.forEach(function (n) { if (n.nodeType === 3 && n.nodeValue.trim() === "Ask") n.nodeValue = "Fråga"; });
        }
      });
    });
  }
  function cleanup() {
    patchDiscover();
    patchQuiz();
    patchFixer();
    // Discover: quiz-rutorna kräver data vi inte har (citat, kändisars favoriter)
    if (location.pathname === "/discover") {
      document.querySelectorAll("main h2, main h3, main p, main span").forEach(function (h) {
        if (/^(whose favorites\?)$/i.test((h.textContent || "").trim())) {
          var box = h.closest("aside, section, [class*=dashed]") || h.parentElement;
          if (box && !box.querySelector("input")) hide(box);
        }
      });
    }
    // Meny: Coffee och appens egen Discover (vårt "Upptäck" ersätter den)
    document.querySelectorAll("header button, header a").forEach(function (b) {
      var t = (b.textContent || b.getAttribute("aria-label") || "").trim();
      if (/^coffee$|buy me a coffee/i.test(t) || (b.getAttribute("href") === "/discover" && !/^fd-/.test(b.id || ""))) {
        hide(b.parentElement && b.parentElement.tagName === "LI" ? b.parentElement : b);
      }
    });
    // Sidfot: behåll bara TMDB-erkännandet
    var footer = document.querySelector("footer");
    if (footer && !footer.dataset.fdClean) {
      var tmdb = footer.querySelector('a[href*="themoviedb.org"]');
      if (tmdb) {
        var keep = tmdb.closest("p") || tmdb;
        var n = keep;
        while (n && n !== footer) {
          Array.prototype.forEach.call(n.parentElement.children, function (sib) { if (sib !== n) hide(sib); });
          n = n.parentElement;
        }
        footer.dataset.fdClean = "1";
      }
    }
    // Sektioner som bygger på Film Dilemmas egen data
    document.querySelectorAll("main h2, main h3").forEach(function (h) {
      if (HIDE_HEADINGS.test((h.textContent || "").trim())) hide(sectionOf(h));
    });
    // Flik "Shop / Merch" på filmsidan
    document.querySelectorAll('[role="tab"]').forEach(function (t) {
      if (/^\s*shop/i.test(t.textContent || "")) hide(t);
    });
    // Startsidan: originalets rundtur bort; "Describe your dilemma" blir "Hjälp mig hitta" som öppnar The Fixer
    // Fixer-fliken i kanten finns (stängd: "Open…", öppen: "Minimize…") = The Fixer är påslagen
    var fixerTab = document.querySelector('button.fixed[aria-label="Open The Fixer chat"], button.fixed[aria-label="Öppna The Fixer"], ' +
                                          'button.fixed[aria-label="Minimize The Fixer"], button.fixed[aria-label="Stäng The Fixer"]');
    // Mobilen har ingen sådan knapp i originalet: lägg en egen i vänstra kolumnen
    var phoneRow = document.querySelector("main [data-fd-home-phone-row]");
    if (phoneRow && fixerTab && phoneRow.firstElementChild && !phoneRow.querySelector(".fd-help-find")) {
      var hb = document.createElement("button"); hb.type = "button"; hb.textContent = "Hjälp mig hitta";
      phoneRow.firstElementChild.appendChild(hb);
    }
    document.querySelectorAll("main button, main a").forEach(function (b) {
      var t = (b.textContent || "").trim();
      if (/^(watch the tour|take the tour|se rundturen|videorundtur)$/i.test(t)) {
        hide(b);
        var sep = b.previousElementSibling;      // mobilens "·" mellan knapparna
        if (sep && sep.getAttribute("aria-hidden") === "true" && /^\W*$/.test(sep.textContent || "")) hide(sep);
      } else if (/^(describe your dilemma|describe it|beskriv ditt filmdilemma|hjälp mig hitta)$/i.test(t)) {
        if (!fixerTab) { b.style.display = "none"; return; }
        if (b.style.display) b.style.display = "";      // texten översätts av translateSv (SV-listan)
        if (!b.classList.contains("fd-help-find")) {
          b.classList.add("fd-help-find");
          b.addEventListener("click", function (e) {
            // Samma som att klicka på Fixer-fliken i kanten (är rutan redan öppen händer inget)
            e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
            var tab = document.querySelector('button[aria-label="Open The Fixer chat"], button[aria-label="Öppna The Fixer"]');
            if (tab) tab.click();
          }, true);
        }
        // Dator: knappen ska ligga tätt intill "Vad ska jag se?" (som står kvar i mitten)
        var cta = document.querySelector("main .fd-home-solve-primary");
        if (cta && !b.closest("[data-fd-home-phone-row]")) {
          var gap = cta.getBoundingClientRect().left - (b.getBoundingClientRect().right - (b._fdShift || 0)) - 12;
          var sh = gap > 0 ? Math.round(gap) : 0;
          if (sh !== (b._fdShift || 0)) { b._fdShift = sh; b.style.transform = sh ? "translateX(" + sh + "px)" : ""; }
        }
      }
    });
    // Originalets eget betyg ("Film Dilemma: 6/10")
    document.querySelectorAll("main span").forEach(function (sp) {
      if (/^\s*Film Dilemma:\s*\d/.test(sp.textContent || "") && sp.textContent.length < 40) hide(sp);
    });
    // Affiliate-texter
    document.querySelectorAll("main p, main span, [role=dialog] p").forEach(function (p) {
      if (p.children.length < 3 && AFFILIATE_TEXT.test(p.textContent || "")) hide(p);
    });
    document.querySelectorAll("main span, main p").forEach(function (sp) {
      if (sp.childElementCount === 0 && /^Affiliate link ·\s*/.test(sp.textContent || "")) {
        sp.textContent = sp.textContent.replace(/^Affiliate link ·\s*/, "");
      }
    });
  }

  /* ---------- Tillbaka-knapp i sidhuvudet ----------
     Webbläsarens bakåtknapp finns inte alltid (hemskärms-app, vissa mobiler). Knappen visas på alla sidor utom
     startsidan och går ett steg tillbaka i Filmkväll – aldrig ut från sidan: är man på den första sidan i fliken
     (t.ex. öppnad från en länk i ett mejl) går den till startsidan i stället. */
  var BACK_FIRST = "fd-back-first", BACK_INAPP = "fd-back-inapp";
  function ssGet(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } }
  function ssSet(k, v) { try { sessionStorage.setItem(k, v); } catch (e) {} }
  function hereKey() { return location.pathname + location.search; }
  function markInApp() { ssSet(BACK_INAPP, "1"); }
  (function initBack() {
    var fromHere = false;
    try { fromHere = !!document.referrer && new URL(document.referrer).origin === location.origin; } catch (e) {}
    if (fromHere) markInApp();
    else if (!ssGet(BACK_FIRST)) ssSet(BACK_FIRST, hereKey());
  })();
  function canGoBack() {
    return ssGet(BACK_INAPP) === "1" && history.length > 1 && ssGet(BACK_FIRST) !== hereKey();
  }
  function addBackButton() {
    var btn = document.getElementById("fd-back");
    var show = token() && location.pathname !== "/" && !/^\/(plex-login|inbjudan)/.test(location.pathname);
    if (!show) { if (btn) btn.remove(); return; }
    if (!btn) {
      btn = el("button", { id: "fd-back", type: "button", class: "fd-back", "aria-label": "Tillbaka" });
      btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" ' +
        'stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M15 5l-7 7 7 7"/></svg><span>Tillbaka</span>';
      btn.addEventListener("click", function () {
        if (canGoBack()) history.back();
        else if (window.fdLocalGo) window.fdLocalGo("/"); else location.href = "/";
      });
      document.body.appendChild(btn);
      backDirty = true;
    }
    // Räkna bara om platsen när något har ändrats (DOM, storlek, scroll, sidbyte) – inte var 0,8:e sekund
    if (backDirty || btn.dataset.fdPath !== location.pathname) {
      backDirty = false; btn.dataset.fdPath = location.pathname;
      placeBack(btn);
    }
  }
  var backDirty = true;
  window.addEventListener("scroll", function () { backDirty = true; }, { passive: true });
  // Nere till vänster: ovanför mobilens menyrad och ovanför årskavalkadens ruta när de finns
  // Knappen flyttar sig förbi det som ligger fast i nederkanten (bottenmeny, listrad, Ditt filmår m.m.)
  // och förbi en fast sidopanel till vänster (t.ex. filterpanelen på filmsidan).
  function placeBack(btn) {
    var W = window.innerWidth, H = window.innerHeight;
    var left = W <= 768 ? 12 : 16, bottom = W <= 768 ? 12 : 24;
    var bw = btn.offsetWidth || 120, bh = btn.offsetHeight || 40;
    function fixedAt(x, y) {
      var out = [];
      (document.elementsFromPoint ? document.elementsFromPoint(x, y) : []).forEach(function (e) {
        if (e === btn || btn.contains(e) || e === document.body || e === document.documentElement) return;
        var pos = getComputedStyle(e).position;
        if (pos === "fixed" || pos === "sticky") out.push(e);
      });
      return out;
    }
    for (var round = 0; round < 6; round++) {
      var moved = false, top = H - bottom - bh;
      var hits = [];
      [left + 6, left + bw / 2, left + bw - 6].forEach(function (x) {
        [top + 4, top + bh / 2, H - bottom - 4].forEach(function (y) {
          if (x >= 0 && x < W && y >= 0 && y < H) hits = hits.concat(fixedAt(x, y));
        });
      });
      var rects = hits.map(function (e) { return e.getBoundingClientRect(); })
        .filter(function (r) { return !(r.width >= W * 0.9 && r.height >= H * 0.8); });   // helskärmsruta: låt bli
      // Först sidopanel till vänster (då hamnar knappen bredvid den), sedan saker i nederkanten
      var side = rects.filter(function (r) { return r.height >= H * 0.6 && r.left <= 2 && r.width < W * 0.5; })[0];
      if (side) { left = Math.max(left, side.right + 16); moved = true; }
      else {
        var low = rects.filter(function (r) { return r.top > H * 0.4; });
        if (low.length) {
          bottom = Math.max(bottom, H - Math.min.apply(null, low.map(function (r) { return r.top; })) + 10);
          moved = true;
        }
      }
      if (!moved) break;
    }
    var b = Math.round(bottom) + "px", l = Math.round(left) + "px";
    if (btn.style.bottom !== b) btn.style.bottom = b;
    if (btn.style.left !== l) btn.style.left = l;
  }
  window.addEventListener("resize", function () { var b = document.getElementById("fd-back"); if (b) placeBack(b); });

  function tick() {
    if (document.hidden) return;     // fliken syns inte: spara batteri/CPU
    if (location.pathname !== lastPath) {
      lastPath = location.pathname;
      if (typeof guardMediaSwitch === "function") guardMediaSwitch();
      if (handleAuthRoutes()) return;
    }
    refreshBox(false);
    addNavLink();
    addBackButton();
    addDilemmaScope();
    hideServicePicker();
    cleanup();
  }

  ["pushState", "replaceState"].forEach(function (fn) {
    var orig = history[fn];
    history[fn] = function () {
      var r = orig.apply(this, arguments);
      if (fn === "pushState") markInApp();
      setTimeout(tick, 0);
      return r;
    };
  });
  window.addEventListener("popstate", function () { setTimeout(tick, 0); });
  window.addEventListener("storage", function (e) {
    if (e.key === "access_token") { statusCache = {}; }
  });

  handleAuthRoutes();
  window.fdConfig.then(function (r) { if (r.data) { cfg = r.data; handleAuthRoutes(); } });
  setInterval(tick, 800);

  /* ---------- Senast visade: originalets lista (recentlyViewedMovies) synkas med servern ---------- */
  (function () {
    var KEY = "recentlyViewedMovies", lastSent = null, busy = false;
    function readLocal() { try { return JSON.parse(localStorage.getItem(KEY) || "[]") || []; } catch (e) { return []; } }
    async function sync(first) {
      if (busy || !localStorage.getItem("access_token")) return;
      var raw = localStorage.getItem(KEY) || "[]";
      if (!first && raw === lastSent) return;
      busy = true;
      try {
        var r = await api("/api/local/recent", { method: "POST", body: { items: readLocal() } });
        if (r.ok && r.data && Array.isArray(r.data.items)) {
          var now = localStorage.getItem(KEY) || "[]";
          if (now === raw) {          // ingen ny titel under tiden: skriv tillbaka den sammanslagna listan
            var merged = JSON.stringify(r.data.items);
            try { localStorage.setItem(KEY, merged); } catch (e) {}
            lastSent = merged;
          }
        }
      } catch (e) {}
      busy = false;
    }
    setTimeout(function () { sync(true); }, 2500);
    setInterval(function () { if (!document.hidden) sync(false); }, 20000);
    document.addEventListener("visibilitychange", function () { if (document.hidden) sync(false); else sync(true); });
  })();
})();
