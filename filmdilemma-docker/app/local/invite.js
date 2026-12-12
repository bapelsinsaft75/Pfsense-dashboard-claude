/* Inbjudan: mottagaren väljer namn och lösenord och loggas in direkt */
(function () {
  var token = decodeURIComponent(location.pathname.split("/").pop() || "");
  var form = document.getElementById("inv"), msg = document.getElementById("msg"), imsg = document.getElementById("inv-msg");
  var name = document.getElementById("inv-name"), email = document.getElementById("inv-email");
  var pw = document.getElementById("inv-pw"), pw2 = document.getElementById("inv-pw2"), go = document.getElementById("inv-go");
  var minLen = 12;
  fetch("/api/local/login-art").then(function (r) { return r.ok ? r.json() : []; }).then(function (items) {
    if (!items || !items.length) return;
    var d = document.createElement("div"); d.className = "bd on";
    d.style.backgroundImage = "url(https://image.tmdb.org/t/p/w1280" + items[0].backdrop + ")";
    document.getElementById("bds").appendChild(d);
  }).catch(function () {});
  fetch("/api/local/invite/" + encodeURIComponent(token)).then(function (r) {
    return r.json().then(function (d) { return { ok: r.ok, d: d }; });
  }).then(function (res) {
    if (!res.ok) { msg.className = "msg error"; msg.textContent = (res.d && res.d.detail) || "Inbjudan är inte giltig."; return; }
    var d = res.d;
    minLen = d.min_password || 12;
    name.value = d.name || "";
    email.value = d.email || "";
    if (d.email_locked) { email.readOnly = true; email.style.opacity = ".7"; }
    pw.setAttribute("minlength", minLen); pw.placeholder = "Minst " + minLen + " tecken";
    var exp = new Date(d.expires_at * 1000);
    document.getElementById("inv-exp").textContent = "Länken gäller till " + exp.toLocaleDateString("sv-SE", { day: "numeric", month: "long" }) + ".";
    msg.textContent = ""; form.hidden = false;
    (name.value ? pw : name).focus();
  }).catch(function () { msg.className = "msg error"; msg.textContent = "Kunde inte nå Filmkväll. Försök igen."; });

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    imsg.className = "msg";
    if (!name.value.trim() || !email.value.trim()) { imsg.className = "msg error"; imsg.textContent = "Fyll i namn och e-post."; return; }
    if (pw.value.length < minLen) { imsg.className = "msg error"; imsg.textContent = "Lösenordet måste vara minst " + minLen + " tecken."; return; }
    if (pw.value !== pw2.value) { imsg.className = "msg error"; imsg.textContent = "Lösenorden är inte lika."; return; }
    go.disabled = true; imsg.textContent = "Skapar kontot …";
    fetch("/api/local/invite/" + encodeURIComponent(token), { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.value, email: email.value, password: pw.value }) })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok) { go.disabled = false; imsg.className = "msg error"; imsg.textContent = (res.d && res.d.detail) || "Det gick inte."; return; }
        try {
          localStorage.setItem("access_token", res.d.access_token);
          localStorage.setItem("refresh_token", res.d.refresh_token);
          localStorage.setItem("user", JSON.stringify(res.d.user));
        } catch (err) {}
        imsg.textContent = "Klart! Du loggas in …";
        location.replace("/");
      })
      .catch(function () { go.disabled = false; imsg.className = "msg error"; imsg.textContent = "Kunde inte nå Filmkväll. Försök igen."; });
  });
})();
