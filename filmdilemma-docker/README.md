# Film Dilemma – fristående kopia med Plex

Kopia av Film Dilemmas gränssnitt (med ägarens tillstånd) som körs helt lokalt i en container.
Inget anrop går till filmdilemma.com. Filmdata kommer från **TMDB** och inloggning sker med **Plex**.

## Vad som finns

| Del | Hur det fungerar här |
|---|---|
| Gränssnittet | Originalets frontend, oförändrad förutom adresser (`web/`) |
| Filmer, personer, sök, filter | Eget API (`app/`) med data importerad från TMDB till SQLite. Sökningen frågar även TMDB direkt, och nya filmer (på bio, kommande, trendande, årets populäraste) hämtas varje dygn |
| TV-shows | Menyval som fungerar som **Movies** men bara visar TV-serier (filter, sortering, sök) |
| TV-serier | Importeras från TMDB efter filmerna (`MAX_SHOWS`, standard 4 000), nya serier hämtas varje dygn |
| Namn och ikon | Sidan heter **Filmkväll** och har en egen favicon/appikon (biobiljett i guld) |
| Listor | Skapas automatiskt: "Best movies about …" (TMDB-nyckelord), filmserier, bästa per genre och årtionde |
| Inloggning | Det första man möter är **Logga in via Plex** – hela sidan kräver inloggning. **Endast Plex.** Bara du och de du delat Plex-servern med kommer in. Du blir admin. |
| Finns i Plex | Filmsidan visar **▶ Spela på Plex** om filmen finns i ditt bibliotek |
| Sett-historik | Filmer som setts i Plex markeras som sedda (per användare) och kan filtreras bort |
| Vad ska jag se? (f.d. Dilemma solver) | Föreslår utifrån känsla, era och språk. Välj **Visa: Filmer / TV-serier / Båda** och **Sök bland: Bara Plex / Bara TMDB/IMDb / Båda**. TMDB/IMDb frågar TMDB direkt och blandar in högt betygsatta titlar ur IMDb:s datafiler (betyg ≥ 6,5). Finns förslaget i Plex visas **Watch on Plex**, annars **Request movie/show** |
| Länkar till TMDB, IMDb och TheTVDB | Varje film- och serieruta har länkar till TMDB och, när titeln finns där, IMDb (med IMDb-betyget) och TheTVDB (serier) |
| TheTVDB | Med `TVDB_API_KEY` (och `TVDB_PIN` för personliga nycklar från en prenumeration) hämtas även serieförslag från TheTVDB: slumpade efter humör (genre), ursprungsland/språk och poäng, översatta till TMDB. Valet heter då **Bara TMDB/IMDb/TVDB**. Testa under **Anslutningar** |
| IMDb-data | IMDb:s datafiler (datasets.imdbws.com, personligt bruk) hämtas automatiskt: allt första gången och varje vecka, betygen varje natt. Bara filmer och serier med minst `IMDB_MIN_VOTES` röster (standard 1 000) sparas, ca 50–100 MB. `IMDB=off` stänger av |
| Plex-koppling | Fungerar med både nya och äldre Plex-agenter (TMDB-, IMDb- och TVDB-id). Filmer och serier i Plex som saknas i databasen hämtas automatiskt från TMDB |
| Senaste | Menyval med **Senaste filmer** (de 30 senast tillagda filmerna från innevarande år i din Plex) och **Senaste serier** (de 30 senast tillagda avsnitten), hämtas direkt från Plex. Knappen **Synka senaste** lägger in nytillagda titlar direkt (Watch on Plex och sett-status utan att vänta på 12-timmarssynken). Dessutom **Svenska filmer**, **Svenska serier**, **Barnfilmer** och **Barnserier**: det senast tillagda i de Plex-bibliotek vars namn innehåller "svensk" respektive "barn" (film- eller seriebibliotek), oavsett år |
| Watch | Knappen **▶ Watch** i Plex-rutan (filmsida, Vad ska jag se?, Plex- och Senaste-vyerna) spelar filmen eller serien direkt på sidan, strömmat från din Plex via den här servern (Plex-token syns aldrig i webbläsaren). Fortsätter där du slutade (**Börja om** finns), för serier väljs påbörjat eller nästa osedda avsnitt, och tittad tid rapporteras till Plex i ditt namn. **Ljud**: välj ljudspår bland dem som finns i Plex (valet sparas i Plex). **Undertext**: välj bland undertexterna i Plex (valet sparas i Plex) eller **Ladda upp egen …** (.srt/.vtt, sparas för dig och titeln, med synkjustering ±0,5 s). **Watch on Plex** finns kvar bredvid |
| Plex-konton | Under **Användare → Importera från Plex** hämtas alla som har tillgång till Plex-servern (vänner och hemanvändare), även de som inte loggat in än. Varje Plex-konto kan göras till administratör (serverns ägare är alltid admin). **Behörigheter:** *Från Plex* (standard) = biblioteken som delats i Plex och önskningar enligt Seerr. *Egna på sidan* = välj bibliotek, om kontot får önska filmer/serier och veckogräns – gäller bara på sidan. Bibliotek som inte delats i Plex spelas då med serverns behörighet och tittarhistoriken för dem sparas på sidan |
| E-postkonton | Administratören skapar konton under **Användare** (i användarmenyn). De loggar in med **Logga in med e-post** och kan bläddra och titta direkt på sidan utan eget Plex-konto. Välj vilka bibliotek kontot ser, sätt nytt lösenord, stäng av eller ta bort. Ett e-postkonto kan också göras till administratör. Tittarhistoriken (fortsätt titta, sedda) sparas i Filmkväll och påverkar inte serverkontots historik i Plex. E-postkonton kan inte önska titlar (Seerr och Plex-watchlist kräver ett Plex-konto) |
| Anslutningar | Administratören kan under **Anslutningar** (i användarmenyn) testa att Filmkväll når Plex, Seerr och qBittorrent. Testet visar version, bibliotek/användare/torrents och vid fel en förklaring med förslag (fel port, fel nyckel/lösenord, nätverksinställning i Unraid). Alla anslutningar kan få egna namn med **Byt namn** (qBittorrent heter som standard *Peters qBittorrent* och *Alex qBittorrent*) |
| Inloggningsskydd | E-postkonton spärras efter 5 felaktiga lösenord (15 min, sedan längre). Konton som administratören skapar får ett tillfälligt lösenord och väljer ett eget vid första inloggningen (minst 12 tecken, inte vanliga/läckta lösenord eller det egna namnet). Varje inloggning är en session på servern: en inloggning gäller i högst 30 dagar och upphör efter 14 dagar utan användning. Under **Konto och säkerhet** ser alla sina inloggade enheter och kan logga ut dem; administratören ser inloggningsloggen, spärrade konton och kan logga ut användare överallt |
| Meny | **Önskemål ▾** (bubbla med antal pågående; de tre senaste med status/nedladdning, Mina, Klara, Önska, admin: Alla användares), **Plex** (vanlig länk; på Plex-sidan väljer man **Filmer** eller **Serier**, sedan bibliotek i den gruppen, och får undermenyn **Senaste · Bibliotek · Genre**: Fortsätt titta, Nyligen släppta, Nyligen tillagda och en säsongslista som "Tomtens snälla lista" i december, samt de 20 vanligaste genrerna som rutor) och **Randomizer ▾** (Random film, Random tv-serie, Random lista) |
| Aktiva och inloggade | Under **Användare** ser administratören vem som är aktiv just nu (använt sidan senaste 5 min), alla inloggade enheter (enhet, IP-adress, senast aktiv, vilken sida eller film de är på) och vad som spelas just nu med position. Varje enhet kan loggas ut. Uppdateras var 30:e sekund |
| Sökmotorer | `robots.txt` stänger ute alla sökmotorer, och alla sidor har `noindex, nofollow` (meta och `X-Robots-Tag`) |
| Önskningar för e-postkonton | Under **Användare → Önskningar** väljer administratören om ett e-postkonto får önska filmer och/eller serier och hur många per vecka (räknas över de senaste 7 dagarna). Filmer läggs till i Radarr och serier i Sonarr, med sökning direkt. Önskemål visar: Önskad → Radarr/Sonarr har lagt till → Söker → qBittorrent laddar ner (procent, tid kvar) → Uppe i Plex. Radarr och Sonarr har egna testknappar under **Anslutningar**, där du också väljer mapp (Root Folder) och kvalitetsprofil – listorna hämtas från Radarr/Sonarr och valet går före mallens `*_ROOT_FOLDER`/`*_QUALITY_PROFILE` |
| Plex-menyn | **Plex** i menyn listar dina bibliotek (filmer och serier). Klick på en titel öppnar en informationsruta med handling, skådespelare, säsonger, sett-status och betyg från TMDB och IMDb |
| Request via Plex-watchlist | Standard (`REQUEST_MODE=watchlist`): **Request movie/show** lägger titeln på den inloggades **egen Plex-watchlist**. Seerr:s *Plex Watchlist Sync* önskar den sedan i användarens namn. Kräver att användarna har behörigheten *Auto-Request* i Seerr |
| Gemensam Seerr-användare | Med `SEERR_REQUEST_USER=filmkvall` går alla Plex-kontons önskningar till Seerr genom användaren *filmkvall*: skapa Plex-användaren, dela servern med den, importera den i Seerr (Users → Import Plex Users) och ge den rätt att önska filmer och serier (gärna Auto-Approve). Under Önskemål syns vem på sidan som önskade; har flera önskat samma titel tas önskan bort i Seerr först när ingen har den kvar. Finns användaren inte i Seerr skickas ingen önskan |
| Torrents (torrentflöden) | Med `TORRENT_RSS_URL` (och `TORRENT_RSS2_URL`) slås flödena ihop till en lista under **Torrents** i profilmenyn. Synligt för administratörer och för användare med behörigheten *Torrent* (sätts under Användare). **⬇ Ladda ner** skickar torrenten till qBittorrent med kategorin `radarr` (film) eller `sonarr` (serie) och lägger sedan till titeln i Radarr (utan sökning) eller Sonarr (utan bevakning av äldre avsnitt), så att de tar hand om den färdiga nedladdningen och lägger in den i Plex. **IMDb ↗** öppnar titeln på IMDb. Flödesadresserna (med passkey) stannar på servern |
| Seerr | Med `REQUEST_MODE=seerr` skickas önskningar direkt till Seerr **i den inloggades namn** (matchas på Plex-id, e-post eller Plex-användarnamn). Finns personen inte i Seerr skickas ingen önskan. Status läses tillbaka: väntar på godkännande, godkänd, nekad, tillgänglig |
| Välkomstguide | Första gången man loggar in visas en kort guide över menyvalen: spotlight på menyn i datorn, bildspel med illustrationer i mobilen. Startas igen under profilmenyn → **Guide – så funkar sidan**. Den som redan loggat in före uppdateringen får den inte automatiskt. Under **Användare** kan admin per konto bocka i **Visa guiden vid inloggning** (visas nästa gång sidan öppnas) eller bocka ur (visas inte automatiskt; finns kvar i profilmenyn). Under **Anslutningar → Välkomstguide – texter** kan admin ändra rubrik och text i varje ruta (`**fet**`, `{namn}` = användarens namn), förhandsvisa och återställa till standardtexten |
| Mobilmenyn och Teman | I mobilen är menyraden längst ner **Home · Movies · Shows · Lists**; resten finns i profilmenyn (din bild uppe till höger, stängs med ✕; About är borttagen eftersom den beskriver originalsidan). Under profilmenyn → **Teman** väljer admin var *Vad ska jag se?, Önskemål, Plex och Randomizer* ligger i mobilen: **A** en rad snabbval under sidhuvudet (standard) eller **B** snabbknappar överst i profilmenyn. Gäller alla och påverkar inte Önskemål-temat under Anslutningar. Originalets adminmeny (superuser, diagnostik m.m.) är borttagen – den fungerar inte mot den här servern |
| Importera titel | Admin: profilmenyn → **Importera titel**. Sök på namn eller klistra in en TMDB-länk, ett TMDB-id eller ett IMDb-id (tt…). **Importera** hämtar filmen/serien från TMDB så att den syns för alla; finns den redan kan den **uppdateras** |
| Kontakt och Meddelanden | Profilmenyn → **Kontakt**: alla kan skicka ett meddelande (Fel på sidan, Idé, Fråga, Annat; högst 10 per dygn) och ser sina meddelanden och svar där. Admin läser och svarar under **Meddelanden** (filter, läst/oläst, ta bort). Nya meddelanden och svar visas med en siffra i profilmenyn och en prick på profilbilden. Originalets Contact-sida (som inte skickade någonstans) leder hit |
| Säkerhetsvarningar och blockering | Admin får **banners** (uppe till höger, på mobil under sidhuvudet) när ett konto loggar in **utifrån från ett helt nytt nät** (inte hemifrån/VPN enligt `ADMIN_NETWORKS`; samma IPv4 /16 eller IPv6 /48 som en tidigare inloggning de senaste 90 dagarna räknas inte som nytt), när ett e-postkonto **spärras** efter för många felaktiga lösenord eller inloggningskoder (5 från samma nät spärrar det nätet, 25 totalt spärrar kontot – utom på enheter som är betrodda för kontot) och när ett **blockerat** konto försöker logga in. I bannern kan admin blockera, avblockera, låsa upp eller trycka OK. Historiken finns under **Användare → Säkerhetsvarningar**. **Blockera/Avblockera** finns på alla konton under Användare (inte ditt eget eller Plex-serverns ägare): ett blockerat konto loggas ut överallt och kan varken logga in via Plex eller med e-post. Tidigare avstängda e-postkonton räknas som blockerade |
| Push-notiser vid varningar | Under **Användare → 🔔 Push-notiser vid varningar** slår admin på notiser per enhet; varje ny säkerhetsvarning skickas då direkt som push, även när sidan är stängd. **Skicka testnotis** provar. På **iPhone/iPad** (iOS 16.4+) fungerar det bara när Filmkväll lagts till på hemskärmen (Dela → Lägg till på hemskärmen) och öppnas därifrån. Byggt på Web Push med en egen VAPID-nyckel som skapas automatiskt i databasen. Som avsändare används `VAPID_SUBJECT` om den är satt, annars `PUBLIC_URL` om den börjar med https, annars sidans https-adress när du slår på push (Apple kräver en riktig adress). Går testnotisen inte fram visas push-tjänstens svar under knappen. Containern måste nå push-tjänsterna (t.ex. `web.push.apple.com`, `fcm.googleapis.com`, `updates.push.services.mozilla.com`) |
| Blockera IP och e-post | **Användare** har flikarna **Konton · Inloggningar · Varningar · Blockerat**. I inloggningsloggen och i varningsbannern finns **Blockera**: välj IP-adressen, hela nätet (IPv4 /16, IPv6 /48) eller e-postadressen, hur länge (1 dygn, 7 dagar, 30 dagar eller för alltid) och en anledning. En blockerad IP-adress eller ett nät stoppas från **hela sidan** (403). En blockerad e-postadress kan inte logga in – varken med e-post eller med ett Plex-konto som har adressen – och konton med den loggas ut. Under **Blockerat** listas allt med antal stoppade försök; där kan du också lägga till eller ta bort. Hemmanätet (`ADMIN_NETWORKS`), privata nät, `TRUSTED_PROXIES` och din egen adress går inte att blockera, och inte heller administratörers e-post. Bakom HAProxy måste `TRUSTED_PROXIES` vara satt, annars ser sidan bara proxyns adress |
| Blockera i pfSense | Med `PFSENSE_URL` och `PFSENSE_API_KEY` speglas blockerade IP-adresser och nät till aliaset `filmkvall_block` i pfSense (e-post stannar i Filmkväll). Fliken Blockerat visar synkstatus och har **Synka nu**; testa under Anslutningar → pfSense. Lägg själv en regel på WAN **ovanför** HAProxy-regeln: *Block · källa `filmkvall_block` · destination This Firewall · port 443* |
| Önskemål | Menyn **Önskemål**. Varje önskan i sex steg: Begärd → Godkänd → Hittad → Laddas ner → Klar → I Plex, med svensk tid (t.ex. "mån 19:10"), vem som godkände och hur lång tid det tog, förlopp och "klar ca 20:06 (om 14 min)" under nedladdning, och problem i klartext ("Ingen bra version hittades", "Nedladdningen misslyckades 03:40"). Klick på ett steg visar detaljer. I Plex: server, bibliotek, kvalitet, speltid, **▶ Spela i Plex** och **Öppna i Plex**. Knappar: **⟳ Sök igen** (ny sökning i bakgrunden) och **Ta bort**. Inga namn eller länkar till tjänsterna bakom, inga filsökvägar eller releasenamn – bara kvalitet som "2160p · DDP 5.1". Fyra teman (A stegrad, B tidslinje, C lista + detaljpanel, D kompakt tabell) – admin väljer under **Anslutningar → Önskemål – tema**, standard C. Användare ser sina egna, admin ser allas |
| Önskningar | **Önska film** på filmer som saknas → Overseerr/Jellyseerr eller Radarr, annars en lista på `/onskningar` |
| Betyg, bevakningslista, sedda | Sparas lokalt per användare |
| Mina listor | Profilmenyn → **Mina listor**. Egna listor med filmer och serier, antingen **Bara jag** eller **Alla på Filmkväll** (delade syns under *Delade med mig*). **+ Lägg till i lista** finns i Plex-rutan på film- och seriesidan. Listan öppnas som en vanlig lista med alla filter; under **Redigera** byter man namn, beskrivning och synlighet, ändrar ordningen (↑ ↓) och tar bort titlar. Bara den som gjort listan kan ändra den |
| Importera betyg | **Mina listor → Importera betyg**. CSV-export från **IMDb** (Your ratings eller Watchlist) eller **Letterboxd** (hela export-zip:en eller ratings/watched/watchlist.csv). Titlarna matchas på IMDb-id eller titel och år; det som saknas hämtas från TMDB. En förhandsvisning visar antal betyg, sedda, bevakningslista och vad som inte hittades, och om befintliga betyg ska behållas eller skrivas över. Letterboxd-betyg (0,5–5) blir 1–10. Filen sparas inte |
| Filmserier | Profilmenyn → **Filmserier** (sök, sortering, *Bara med filmer i Plex*). En sida per serie med alla delar i ordning – även delar som saknas på sidan hämtas från TMDB (en gång i veckan) – med märket **Plex**, ✓ för sedda och **Önska** på det som saknas. **+ Spara som lista** gör serien till en egen lista. Filmsidan visar *Del N av M i …* med länk till serien |
| Maratonplan | Från en filmserie eller en egen lista (**🏁 Maratonplan**). Välj filmer per kväll (1–3 eller max 3/4 timmar), hur ofta (varje dag, varannan dag, en gång i veckan) och första kvällen. Bockarna är "sett" på sidan, **▶ Spela nästa** startar nästa osedda film i Plex och **📅 Lägg i kalendern** laddar ner en kalenderfil (.ics). Inställningarna sparas i webbläsaren |
| Jämför | **⇄ Jämför** på filmsidan (eller `/jamfor`): två titlar sida vid sida – år, betyg på TMDB och IMDb, ditt betyg, längd, budget, intäkt, lönsamhet, regi, genrer, Plex och sett – plus vad de har gemensamt (skådespelare, regi, genrer, nyckelord) |
| Topplistor | Profilmenyn → **Topplistor**: störst lönsamhet, störst flopp, störst intäkt, längst, mest sedda här, högst betyg här och störst skillnad TMDB/IMDb, för *Alla* eller *Bara Plex*. Räknas på data som redan finns |
| Skicka till Plex (samlingar) | **📤 Skicka till Plex** på en egen lista (Mina listor → **📤 Till Plex** på kortet, eller Redigera), en filmserie, en maratonplan och i Filmval tillsammans. Blir en samling (Collection) i Plex med samma namn och ordning – en per bibliotek om listan har både filmer och serier. **↻ Uppdatera i Plex** efter ändringar, **Ta bort från Plex** tar bort samlingen (titlarna finns kvar). Tas listan bort här försvinner samlingen också. Samlingar från Filmval tillsammans tas bort efter tre dagar. Bara titlar som finns i Plex kommer med. Samlingar syns för alla med tillgång till biblioteket, så det kräver administratör eller behörigheten **Plex-samlingar** (Användare → Redigera). Titta tillsammans: öppna samlingen i Plex-appen, välj filmen → ⋯ → *Titta tillsammans* |
| Felanmäl nedladdning | Önskemål → **Nedladdningar**: varje nedladdning som inte är helt klar (grön) har **⚑ Rapportera fel**. Användaren kan skriva vad som är fel; admin får en push-notis och felanmälan under **Meddelanden** (med releasenamnet, som bara admin ser) och kan importera den för hand i Radarr/Sonarr. Markera **Åtgärdad** eller svara som vanligt – användaren ser det på nedladdningen. Felanmälan markeras som åtgärdad av sig själv när titeln dyker upp i Plex |
| Senast visade | Originalets panel *Senast visade* (klockan till höger på dator) synkas nu med servern och följer med mellan dator och mobil. Profilmenyn → **Senast visade** visar listan även på mobilen och kan rensa den |
| Sparade filter | **Sparade** och **Spara** i filterpanelen på Movies & TV fungerar nu: filtren sparas per användare på servern och följer med mellan enheter |
| Smaktest | Profilmenyn → **Smaktest**: 18 välkända filmer från olika genrer och årtionden (❤️ / 👍 / 👎 / 🤷 Inte sett). Svaren sparas för sig – de blir inte betyg eller ”sett” – och ger förslagen under **Upptäck → Utifrån smaktestet**. **Baserat på vad du sett** bygger bara på det du sett (betyg, sett, tittarhistorik). Båda flikarna visar förslag oavsett om de finns i Plex; filterikonen begränsar till *Bara Plex* eller *Bara TMDB/IMDb* |
| Smakposter | Profilmenyn → **Smakposter**: en bild med dina högst betygsatta filmer, en lista eller utvalda filmer (6–16 st) i formaten mobil 9:16, fyrkant eller bred. **⬇ Spara bild** laddar ner en PNG |
| Allt som inte rör TMDB eller Plex | Borttaget: Coffee, Discover, Famous Fans, spel, recensioner, kommentarer, shop, affiliate-länkar, cookie-ruta och sidfotens länkar (TMDB-erkännandet är kvar, det kräver TMDB) |

Bilder (affischer, porträtt) laddas direkt från `image.tmdb.org`.

## Du behöver

1. **TMDB-token** – skapa ett gratis konto på themoviedb.org → *Settings → API* → kopiera
   **API Read Access Token** (den långa som börjar med `eyJ`).
2. **Plex-token** för ditt admin-konto – se Plex guide
   [Finding an authentication token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/)
   (öppna valfri film i Plex Web → *⋯ → Get Info → View XML*, värdet efter `X-Plex-Token=` i adressen).
3. **Plex-serverns adress** sett från containern, t.ex. `http://192.168.2.10:32400`.
4. Valfritt: [Seerr](https://seerr.dev) (URL + API-nyckel) eller Radarr (URL + API-nyckel) för önskningar.
   Overseerr och Jellyseerr fungerar också (samma API).

## Installera på Unraid (med Force update)

Imagen byggs automatiskt av GitHub Actions vid varje ändring och publiceras som
`ghcr.io/bapelsinsaft75/filmdilemma:latest`. Unraid hämtar den därifrån, så uppdateringar görs med
**Force update** i Docker-fliken.

**1. Logga in mot GitHubs register (en gång, om paketet är privat)**

Skapa en token på GitHub: *Settings → Developer settings → Personal access tokens → Tokens (classic)*
med behörigheten `read:packages`. Kör sedan i Unraids terminal:

```bash
docker login ghcr.io -u bapelsinsaft75
```

Klistra in token som lösenord. Inloggningen sparas och används av Force update.

**2. Lägg in mallen**

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/my-filmdilemma.xml \
  https://raw.githubusercontent.com/bapelsinsaft75/Pfsense-dashboard-claude/claude/cool-ramanujan-mp5fff/filmdilemma-docker/unraid/my-filmdilemma.xml
```

Om repot är privat fungerar inte `wget`; kopiera då `unraid/my-filmdilemma.xml` från din klon:
`cp /mnt/user/appdata/filmdilemma-src/filmdilemma-docker/unraid/my-filmdilemma.xml /boot/config/plugins/dockerMan/templates-user/`

**3. Skapa containern**

Docker-fliken → **Add Container** → välj mallen **filmdilemma** → fyll i `TMDB_TOKEN`, `PLEX_URL` och
`PLEX_TOKEN` → **Apply**. Nätverk `br0` och IP `192.168.2.50` är redan ifyllda.

Har du en gammal container som heter `filmdilemma` (från `docker run`), ta bort den först:
`docker rm -f filmdilemma`. Databasen i `/mnt/user/appdata/filmdilemma` ligger kvar.

**4. Uppdatera i framtiden**

Docker-fliken → klicka på containern → **Force update**. (Med *Advanced view* på syns även
"update ready" när en ny image finns.)

Första starten importerar filmer från TMDB (`MAX_MOVIES`, standard 20 000 ≈ 15 min). Följ den via
containerns **Logs**. Öppna sedan **http://192.168.2.50** från en annan dator eller mobilen och tryck
**Sign in** → **Logga in med Plex**. Unraid-servern själv når inte adresser på `br0` om inte
*Settings → Docker → Host access to custom networks* är på.

### Alternativ: docker compose

```bash
cp .env.example .env && nano .env
docker compose pull && docker compose up -d
```

### Bygga själv i stället

```bash
docker build -t filmdilemma-local .
```

## Underhåll

| Vad | Hur |
|---|---|
| Uppdatera | **Force update** i Docker-fliken. En pågående import fortsätter där den slutade |
| Importera fler/nyare filmer | `docker exec filmdilemma python -m app.tmdb_import --max 49000` |
| Importera fler TV-serier | `docker exec -e MAX_SHOWS=10000 filmdilemma python -m app.tmdb_import --tv` |
| Uppdatera befintliga filmer | `docker exec filmdilemma python -m app.tmdb_import --refresh` |
| Synka Plex direkt | Knappen **Synka nu** på *Plex → Alla bibliotek* (admin synkar biblioteken, övriga sin sett-historik). Annars automatiskt var 12:e timme |
| Statistik i Tautulli-stil | *Användare → Statistik* har flikarna **Översikt** (vem som tittar just nu, toppfilmer, toppserier, toppanvändare, plattformar, senast tillagt och bibliotek), **Graph** (visningar och speltid per dag, veckodag, timme, månad, plattform, användare och strömtyp) och **Användare** (den tidigare listan per konto). Plattform och strömtyp (direktuppspelning, direktström, omkodning) samlas in från Plex medan någon tittar |
| Library lifecycle | *Admins → Library lifecycle* (bara admin) tar bort filmer och avsnitt som ingen tittar på längre, på samma sätt som Mediarium. Tre regler: filmer som setts för länge sedan, filmer som ingen har sett och serier som setts för länge sedan (allas tittande räknas; en serie tas bara bort i sin helhet, när alla nedladdade avsnitt är sedda – aldrig enskilda avsnitt), plus två egna: filmer med IMDb-betyg under X och filmer med TMDB-betyg under X (var sin kryssruta; filmer utan betyg rörs inte). Under **Rör aldrig de här biblioteken** kryssar du i Plex-bibliotek som aldrig ska röras. Klicka på en titel i provkörningen för affisch, länk till TMDB/IMDb och **Behåll**. **Provkörningen bortser från Behåll** visar även behållna titlar (skarpt läge rör dem aldrig). **Provkörning** visar vad reglerna träffar och ändrar inget. **Skarpt läge** går bara att slå på efter en provkörning med samma regler. Titlarna hamnar då på hyllan **Försvinner snart** på startsidan i 14 dagar (1–365), där alla kan trycka **Behåll**. Sedan tas filen bort via Radarr/Sonarr, och deras papperskorg används om den är på. Titeln slutar bevakas så att den inte laddas ner igen. Högst 50 per körning och en körning per dygn. Titlar med en tagg under *Behåll alltid titlar taggade* rörs aldrig, inte heller sådant som laddats ner igen efter att det sågs. Inget tas bort om tittarhistoriken inte har lästs från alla Plex-servrar de senaste två dygnen |
| Importera historik från Tautulli | *Användare → Statistik → Importera historik från Tautulli*: skriv Tautullis adress (t.ex. `http://192.168.1.10:8181`) och API-nyckeln (Tautulli → Settings → Web Interface). Allt Tautulli räknar som sett läggs in i statistiken och Ditt filmår. Det som Plex-historiken redan har (samma konto och titel inom tre dagar) hoppas över, och en ny import lägger bara till det som är nytt. Nyckeln sparas inte. Kör du importen igen fylls plattform och strömtyp i för äldre historik |
| Börja om från noll | Stoppa containern och ta bort `/mnt/user/appdata/filmdilemma` |

All data (filmer, användare, betyg, önskningar) ligger i `/mnt/user/appdata/filmdilemma/filmdilemma.db`.

### Force update från sidan (bara Plex-ägaren)

Under **Admins → Uppdatera** finns knappen **Force update**. Den syns bara för Plex-serverns
ägare. Efter klicket mejlas en 6-siffrig kod till ägarens e-post (via samma SMTP som veckobrevet), och
uppdateringen startar först när koden är rätt ifylld. Koden gäller i 10 minuter, högst 5 försök. Sidan fungerar även utanför hemnätet (den räknas inte till ADMIN_NETWORKS-spärren) – skyddet är Plex-inloggningen plus koden.

Filmkväll har ingen åtkomst till Docker. Uppdateringen görs av ett separat verktyg med HTTP-API, t.ex.
Watchtower (originalet är arkiverat – använd en underhållen fork, t.ex. `nickfedor/watchtower`):

1. Installera Watchtower på Unraid med Docker-socketen (`/var/run/docker.sock`) monterad och:
   - `WATCHTOWER_HTTP_API_ENDPOINTS=update` (det äldre `WATCHTOWER_HTTP_API_UPDATE=true` är på väg bort)
   - `WATCHTOWER_HTTP_API_TOKEN=` en lång slumpad token
   - begränsa till Filmkväll: ange containernamnet (`filmkvall`) som argument, eller använd etiketter
   - mappa port 8080 till en ledig port på Unraid (eller lägg båda på samma Docker-nätverk)
2. I Filmkvälls inställningar:
   - `UPDATE_URL` = t.ex. `http://<unraid-ip>:<port>/v1/update`
   - `UPDATE_TOKEN` = samma token som ovan
3. Kontrollera detaljerna mot Watchtower-forkens dokumentation – flaggornas namn kan skilja mellan forkar.

Exponera aldrig Watchtowers port mot internet.

## Exponera sidan mot internet

Sidan är byggd för att kunna ligga ute på internet:

- **All data kräver inloggning, kontrollerat på servern.** Utan giltig Plex-inloggning omdirigeras sidor till
  *Logga in via Plex* och API/bilder svarar 401. Bara inloggningssidan och sidans statiska filer är öppna.
- **Bara Plex-konton med tillgång till din server** kommer in. Åtkomsten kontrolleras igen var 6:e timme och vid
  varje bibliotekssynk – tar du bort delningen i Plex loggas personen ut.
- **Plex-inloggningen är knuten till webbläsaren** som startade den (går inte att kapa), och antalet
  inloggningsförsök per IP-adress är begränsat.
- Inloggningen sparas i en `HttpOnly`-cookie (och `Secure` över HTTPS), och svaren har säkerhetsrubriker
  (nosniff, frame-skydd, HSTS över HTTPS).

Gör så här:

1. **Använd HTTPS via en omvänd proxy** – exponera aldrig port 80 på containern direkt. Exempel:
   - *pfSense + HAProxy*: frontend på 443 med certifikat (ACME/Let's Encrypt), backend `192.168.2.50:80`,
     och sätt `X-Forwarded-Proto: https` (`http-request set-header X-Forwarded-Proto https`).
   - *Nginx Proxy Manager*: Proxy Host för din domän → `http://192.168.2.50:80`, slå på SSL och *Force SSL*.
   - *Cloudflare Tunnel*: tunnel till `http://192.168.2.50:80`.
2. **Sätt `PUBLIC_URL`** till den publika adressen, t.ex. `https://film.example.se` (används av Plex-inloggningen
   och delningslänkar).
3. Öppna sidan via den publika adressen och logga in – efter det fungerar den som vanligt.

## Inställningar (`.env`)

| Variabel | Standard | Beskrivning |
|---|---|---|
| `PUBLIC_URL` | `http://192.168.2.50` | Adressen du surfar till |
| `TMDB_TOKEN` | – | TMDB API Read Access Token (krävs) |
| `MAX_MOVIES` | `20000` | Antal filmer vid första importen |
| `MAX_SHOWS` | `4000` | Antal TV-serier som importeras (efter filmerna) |
| `WATCH_REGION` | `SE` | Land för streamingtjänster |
| `PLEX_URL` / `PLEX_TOKEN` | – | Din Plex-server och admin-token (krävs för inloggning) |
| `PLEX_URL_2` / `PLEX_TOKEN_2` | – | Valfri andra Plex-server. Konton med tillgång till någon av servrarna kan logga in. Biblioteken från båda visas som ett, utan att det syns att det är två servrar. Finns en titel på båda väljs servern slumpvis vid **Spela här**. Har man redan börjat titta väljs servern där man slutade, och svarar inte den ena servern används den andra |
| `PLEX_LIBRARY_SYNC_HOURS` | `12` | Hur ofta Plex-biblioteken synkas (knappen **Synka nu** på *Plex → Alla bibliotek* synkar direkt) |
| `PLEX_SYNC_MINUTES` | `30` | Hur ofta sett-historik och Seerr-status synkas |
| `PLAY_MAX_BITRATE` | `12000` | Högsta bithastighet (kbit/s) när du tittar direkt på sidan med **Watch** |
| `PLAY_MAX_RESOLUTION` | `1920x1080` | Högsta upplösning vid uppspelning på sidan |
| `OMDB_API_KEY` | – | Valfri. IMDb-betyg tas från Plex; den här gratisnyckeln (omdbapi.com) används när Plex saknar dem |
| `REQUEST_MODE` | `watchlist` | `watchlist` = lägg på användarens Plex-watchlist, `seerr` = skicka direkt till Seerr |
| `SEERR_REQUEST_USER` | – | T.ex. `filmkvall`: alla Plex-kontons önskningar skickas direkt till Seerr genom den Seerr-användaren (matchas på användarnamn, Plex-användarnamn eller e-post). Då behöver bara den användaren behörigheter i Seerr. Sidan minns själv vem som önskade vad. Gäller i stället för `REQUEST_MODE` |
| `SEERR_URL` / `SEERR_API_KEY` | – | Skicka önskningar till Seerr (även Overseerr/Jellyseerr). Gamla namnen `OVERSEERR_URL`/`OVERSEERR_API_KEY` fungerar också |
| `MDBLIST_API_KEY` | – | API-nyckel från mdblist.com (Preferences → API key) för att importera listor från mdblist under **Mina listor → Importera lista** (filmer och serier) och som Samlingar på startsidan. Utan nyckel används listans publika JSON först. Samlingar på startsidan kan också slumpa 1–6 listor från mdblist.com/curatedlists (nya listor varje dygn, sidan med listorna hämtas högst en gång i veckan), så det blir långt under mdblists gräns på 1000 anrop per dygn. Nyckeln skickas bara till api.mdblist.com och loggas aldrig |
| `RADARR_URL` / `RADARR_API_KEY` | – | Radarr för filmer som e-postkonton önskar. `RADARR_ROOT_FOLDER` och `RADARR_QUALITY_PROFILE` (namn eller id) är valfria – annars används den första mappen/profilen |
| `SONARR_URL` / `SONARR_API_KEY` | – | Sonarr för serier som e-postkonton önskar. `SONARR_ROOT_FOLDER` och `SONARR_QUALITY_PROFILE` är valfria |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_SECURITY` / `SMTP_USERNAME` / `SMTP_PASSWORD` / `SMTP_FROM` | – / `587` / `starttls` | Valfritt. E-post för inbjudningslänkar och veckobrevet. `SMTP_PASSWORD` kan vara en SMTP-token eller ett app-lösenord. Testa under **Anslutningar → E-post (SMTP)** |
| `PFSENSE_URL` / `PFSENSE_API_KEY` | – | pfSense med paketet **pfSense-pkg-RESTAPI** (v2). Blockerade IP-adresser och nät skrivs till aliaset `PFSENSE_ALIAS` (standard `filmkvall_block`, skapas automatiskt) direkt vid ändring och var 5:e minut. `PFSENSE_VERIFY_TLS=on` om pfSense har ett giltigt certifikat (standard off) |
| `ACTIVITY_POLL_SECONDS` | `60` | Hur ofta (sekunder, minst 15) Filmkväll frågar Plex vad som spelas just nu, för plattform, strömtyp och antal samtidiga strömmar i statistiken. `0` stänger av insamlingen |
| `STREAMFORGE_URL` | – | Adressen till StreamForge, t.ex. `https://streamforge.blomback.me`. Visas inbäddad under toppmenyn på adminsidan **Admins → StreamForge** (bara admin). Bäst på en egen underdomän till samma domän som Filmkväll, annars fungerar inte inloggningen i ramen. Vill StreamForge inte visas i en ram visas en knapp som öppnar den i ny flik |
| `NIGHTLY_HOUR` / `TZ` | `3` / `Europe/Stockholm` | Nattlig kontroll mot Plex: nya Plex-konton hämtas, konton som tagits bort i Plex märks **Finns inte längre i Plex** (tas inte bort) och åtkomsten kontrolleras för alla som loggat in |
| `QBITTORRENT_URL` / `QBITTORRENT_USERNAME` / `QBITTORRENT_PASSWORD` | – | Valfritt. Visar nedladdningen på Önskemål direkt från qBittorrent: procent, hastighet, tid kvar, antal källor och om den står still. Utan detta används Seerrs uppgifter (procent och tid kvar) |
| `QBITTORRENT2_URL` / `_USERNAME` / `_PASSWORD` | – | Valfritt. En andra qBittorrent; båda kontrolleras och Önskemål visar vilken som laddar ner. `QBITTORRENT_NAME` / `QBITTORRENT2_NAME` ger egna visningsnamn. Varje qBittorrent har en egen testknapp under **Anslutningar** |
| `TORRENT_RSS_URL` / `TORRENT_RSS2_URL` | – | Valfritt. RSS-flöden (med din passkey) som visas ihop under **Torrents**. Upp till `TORRENT_RSS8_URL`. Adresserna skickas aldrig till webbläsaren och loggas inte |
| `TORRENT_RSS_NAME` / `TORRENT_RSS2_NAME` | Flöde 1 / Flöde 2 | Namn på flödena som visas vid varje inlägg |
| `TORRENT_RSS_KIND` / `TORRENT_RSS2_KIND` … | – | Valfritt: `film` eller `tv` om flödet bara innehåller filmer eller bara serier (annars gissas det per inlägg). Flöden med samma namn (t.ex. två `SuperBits`) slås ihop i filtret på källa |
| `TORRENT_QBITTORRENT` | första | Vilken qBittorrent Ladda ner använder: `qbittorrent` (den första) eller `qbittorrent2` |
| `TORRENT_CATEGORY_MOVIES` / `TORRENT_CATEGORY_TV` | `radarr` / `sonarr` | Kategori i qBittorrent för filmer och serier. Ska vara samma som kategorin i Radarrs och Sonarrs download client. Kategorin skapas i qBittorrent om den saknas |
| `SECRET_KEY` | – (skapas själv) | Nyckeln som signerar inloggningar och krypterar sparade Plex-token. Utan variabeln skapas den i filen `secret.key` i datamappen (inte i databasen, så en kopia av databasen räcker inte för att förfalska inloggningar). Byts nyckeln loggas alla ut och Plex-konton får logga in igen |
| `TLS_INSECURE_HOSTS` | – | Certifikat kontrolleras för alla adresser utom det egna nätet (privata IP, namn utan punkt, `.local`/`.lan`). Har Plex, Seerr, Radarr eller qBittorrent ett eget domännamn med egensignerat certifikat: skriv värdnamnen här (kommaseparerat) |
| `TRUSTED_PROXIES` | – | Bara när sidan nås via en proxy, t.ex. HAProxy i pfSense: proxyns IP-adress (flera med komma). Då används besökarens riktiga IP för spärrar och logg, och https känns igen. Lämna tomt annars – då kan ingen ange en falsk IP-adress |
| `ADMIN_NETWORKS` | privata nät (192.168/16, 10/8, 172.16/12, fc00::/7) | Adminsidorna (Användare, Anslutningar) fungerar bara från dessa nät – från internet får även ett adminkonto "403". `any` stänger av spärren. Bakom HAProxy krävs `TRUSTED_PROXIES`. Kommaseparerad lista, t.ex. lägg till ett VPN-nät (Tailscale: `100.64.0.0/10` – ingår inte längre som standard eftersom mobiloperatörer också använder det nätet). Under Konto och säkerhet ser adminen vilken adress servern ser. |
| `CSP_MODE` | `enforce` | Content-Security-Policy: bara sidans egna skript får köras och den får bara prata med servern själv. `report` = bara varna i webbläsarens konsol, `off` = av (om något skulle sluta fungera) |
| `RADARR_URL` / `RADARR_API_KEY` | – | ... eller direkt till Radarr |
| `RADARR_ROOT_FOLDER` / `RADARR_QUALITY_PROFILE` | första i Radarr | Var och i vilken kvalitet Radarr laddar ner |

## Struktur

```
filmdilemma-docker/
├── Dockerfile            en container: Python (Starlette) serverar frontend + API på port 80
├── docker-compose.yml
├── .env.example
├── app/
│   ├── main.py           API och webbserver
│   ├── search.py         filtrering/sortering av filmer
│   ├── serializers.py    JSON-format som frontenden förväntar sig
│   ├── tmdb_import.py    import från TMDB
│   ├── plex.py           Plex-inloggning, synk, önskningar
│   ├── auth.py           tokens
│   ├── db.py             SQLite-schema
│   └── local/            Plex-inloggningssidan, önskningssidan och tillägget på filmsidorna
└── web/                  originalets byggda frontend
```

Analysskript (Google Analytics, Clarity, Cloudflare) är borttagna.
