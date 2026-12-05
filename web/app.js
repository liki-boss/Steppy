// Steppy page: one WebSocket carries mic audio up and speech + live state down.
const $ = (id) => document.getElementById(id);
const els = {
  status: $("status"), count: $("count"), countLabel: $("countLabel"), total: $("total"), trail: $("trail"),
  chips: $("chips"), talk: $("talk"), mic: $("mic"), form: $("form"), text: $("text"),
  picksTitle: $("picksTitle"), picksSub: $("picksSub"), cards: $("cards"), ways: $("ways"), foot: $("foot"),
};
const fmt = (n) => "₹" + Number(n).toLocaleString("en-IN");
const bhk = (n) => (n === 0 ? "1RK" : `${n}BHK`);
let ws, mode = "connecting", micOn = false, meta = {};
let role = new URLSearchParams(location.search).get("role") === "owner" ? "owner" : "tenant";
let lastYou = null, lastSteppy = null, picks = [];
// One id per tab: a dropped connection or a reload carries on the same conversation.
const sid = sessionStorage.getItem("steppy_sid") || (crypto.randomUUID?.() || String(Math.random()).slice(2));
sessionStorage.setItem("steppy_sid", sid);
const TOOL_STATUS = {
  update_brief: "Searching listings…", search_homes: "Searching listings…", relax_brief: "Looking for ways out…",
  listing_fact: "Checking the listing…", ask_about_home: "Checking the listing…", compare_homes: "Comparing…",
  area_market: "Checking the area…", negotiate: "Checking the market…", owner_questions: "Preparing questions…",
  draft_listing: "Updating your draft…", publish_listing: "Publishing…", open_listing: "Opening the listing…",
};

// ---------- speech out: 24 kHz PCM16 from Gemini ----------
let playCtx, playGain, playAt = 0, playing = [], duckTimer = null;
function player() {
  if (!playCtx) {
    playCtx = new AudioContext({ sampleRate: 24000, latencyHint: "interactive" });
    playGain = playCtx.createGain();
    playGain.connect(playCtx.destination);
  }
  return playCtx;
}
function playPcm(buf) {
  player();
  const pcm = new Int16Array(buf);
  const audio = playCtx.createBuffer(1, pcm.length, 24000);
  const ch = audio.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
  const src = playCtx.createBufferSource();
  src.buffer = audio;
  src.connect(playGain);
  playAt = Math.max(playAt, playCtx.currentTime + 0.02);
  src.start(playAt);
  playAt += audio.duration;
  playing.push(src);
  src.onended = () => (playing = playing.filter((s) => s !== src));
}
function unlockAudio() {
  // Browsers only let audio start after a user gesture: create/resume the player on click/send.
  player();
  if (playCtx.state === "suspended") playCtx.resume();
}
function stopSpeech() {
  playing.forEach((s) => { try { s.stop(); } catch {} });
  playing = [];
  if (playCtx) { playAt = playCtx.currentTime; playGain.gain.setValueAtTime(1, playCtx.currentTime); }
}
// Barge-in feels instant: the moment the tenant speaks over Steppy, its voice drops right away,
// before Gemini confirms the interruption (then it stops). A false alarm (a cough) restores it.
function duck(level) {
  if (!playCtx || !playing.length || level < 0.045) return;
  playGain.gain.setTargetAtTime(0.15, playCtx.currentTime, 0.02);
  clearTimeout(duckTimer);
  duckTimer = setTimeout(() => playGain.gain.setTargetAtTime(1, playCtx.currentTime, 0.08), 900);
}

// ---------- mic in: 16 kHz PCM16 to the server ----------
let micCtx, micStream, micNode;
async function startMic() {
  micStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
  micCtx = new AudioContext();
  await micCtx.audioWorklet.addModule("/static/capture-worklet.js");
  micNode = new AudioWorkletNode(micCtx, "capture");
  micNode.port.onmessage = (e) => {
    duck(e.data.level);
    if (ws?.readyState === 1) ws.send(e.data.pcm);
  };
  micCtx.createMediaStreamSource(micStream).connect(micNode);
  micOn = true;
  els.mic.setAttribute("aria-pressed", "true");
  els.mic.querySelector(".mic-label").textContent = "Listening";
  setStatus("Listening", true);
}
function stopMic() {
  micStream?.getTracks().forEach((t) => t.stop());
  micCtx?.close();
  micOn = false;
  els.mic.setAttribute("aria-pressed", "false");
  els.mic.querySelector(".mic-label").textContent = "Talk";
  setStatus(mode === "live" ? "Ready" : "Typing only");
  ws?.readyState === 1 && ws.send(JSON.stringify({ type: "mic_off" }));
}
els.mic.addEventListener("click", async () => {
  unlockAudio();
  if (micOn) return stopMic();
  try {
    await startMic();
    send({ type: "hello" });   // Steppy picks up like a broker answering the phone (once per conversation; the server decides)
  } catch (e) { addLine("steppy", "I can't hear you: the microphone is blocked. You can type instead."); }
});

// ---------- socket ----------
let retryMs = 300;
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?role=${role}&sid=${encodeURIComponent(sid)}`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => { retryMs = 300; };
  ws.onmessage = (e) => (typeof e.data === "string" ? onEvent(JSON.parse(e.data)) : playPcm(e.data));
  ws.onclose = () => {
    // The mic stays on: the server keeps the conversation, so talking carries on after reconnecting.
    setStatus("Reconnecting…");
    setTimeout(connect, retryMs);
    retryMs = Math.min(retryMs * 2, 30000); // back off; never hammer the server or Gemini
  };
}
function send(obj) { ws?.readyState === 1 && ws.send(JSON.stringify(obj)); }

function onEvent(m) {
  switch (m.type) {
    case "mode":
      mode = m.mode;
      els.mic.disabled = mode !== "live";
      setStatus(mode === "live" ? (micOn ? "Listening" : "Ready") : "Typing only", micOn && mode === "live");
      if (m.resumed && els.talk.children.length) note("Reconnected. Carrying on where you left off.");
      if (mode === "offline") els.foot.textContent = m.note || "Voice is off. Typed messages use the same search.";
      if (mode === "offline" && micOn) stopMic();
      break;
    case "state": renderState(m); break;
    case "picks": renderPicks(m); break;
    case "heard":
      if (!lastYou) lastYou = addLine("you", "");
      // "full" is the whole turn so far with personal numbers removed by the server
      lastYou.textContent = m.full ?? (lastYou.textContent + " " + m.text).replace(/\s+/g, " ").trim();
      lastSteppy = null;
      break;
    case "steppy":
      if (!lastSteppy) lastSteppy = addLine("steppy", "");
      lastSteppy.textContent = m.final ? m.text : (lastSteppy.textContent + m.text).replace(/\s+/g, " ");
      lastYou = null;
      break;
    case "interrupted": stopSpeech(); lastSteppy = null; break;
    case "turn_done":
      lastSteppy = null; lastYou = null;
      if (mode === "live") setStatus(micOn ? "Listening" : "Ready", micOn);
      break;
    case "tool": setStatus(TOOL_STATUS[m.name] || "Working…", true); break;
    case "latency":
      $("lat").textContent = `replied in ${(m.ms / 1000).toFixed(1)} s` + (m.tools.length ? ` · ${m.tools.length} lookup${m.tools.length > 1 ? "s" : ""}, ${m.tool_ms} ms` : "");
      setStatus("Speaking", true);
      break;
    case "questions": renderQuestions(m); break;
    case "negotiation": renderNegotiation(m); break;
    case "open": flashCard(m.rank); break;
    case "error": addLine("steppy", "Something went wrong: " + m.message); break;
    case "verdict": renderVerdict(m); break;
    case "saved":
      localStorage.setItem("steppy_alert", m.id);
      $("saveBtn").textContent = "Search saved ✓";
      break;
    case "draft": renderDraft(m); break;
    case "published": renderPublished(m); break;
  }
}

// ---------- rendering ----------
function setStatus(text, live = false) {
  els.status.textContent = text;
  els.status.classList.toggle("live", live);
}
function addLine(who, text) {
  const d = document.createElement("div");
  d.className = `line ${who}`;
  d.innerHTML = `<div class="who">${who === "you" ? "You" : "Steppy"}</div><div class="q"></div>`;
  d.querySelector(".q").textContent = text;
  els.talk.appendChild(d);
  els.talk.scrollTop = els.talk.scrollHeight;
  return d.querySelector(".q");
}
function renderState(s) {
  if (role === "owner") return;
  els.count.textContent = s.count.toLocaleString("en-IN");
  els.count.classList.toggle("zero", s.count === 0);
  els.countLabel.textContent = s.chips.length ? (s.count === 1 ? "home fits so far" : "homes fit so far") : "Bengaluru rentals";
  els.total.textContent = s.chips.length ? `out of ${s.total.toLocaleString("en-IN")} Bengaluru rentals` : "Tell Steppy what you need";
  els.trail.innerHTML = s.trail.length > 1
    ? s.trail.map((n, i) => (i === 0 || i === s.trail.length - 1 ? `<b>${n.toLocaleString("en-IN")}</b>` : n.toLocaleString("en-IN"))).join(" → ")
    : "";
  els.chips.innerHTML = "";
  for (const c of s.chips) {
    const b = document.createElement("button");
    b.className = `chip ${c.kind === "nice" ? "nice" : ""} ${c.provisional ? "provisional" : ""}`;
    b.innerHTML = `<span></span><span class="x" aria-hidden="true">×</span>`;
    b.firstChild.textContent = c.label;
    b.setAttribute("aria-label", `Remove ${c.label}`);
    b.addEventListener("click", () => send({ type: "remove", field: c.field }));
    els.chips.appendChild(b);
  }
}
function renderPicks(p) {
  picks = p.homes;
  els.cards.innerHTML = "";
  els.ways.innerHTML = "";
  if (!p.homes.length && !p.ways_out.length) return;
  els.picksTitle.textContent = p.homes.length === 0 ? "Nothing fits yet." : p.homes.length === 1 ? "One fits." : p.homes.length === 2 ? "Two fit." : "Three fit.";
  els.picksSub.textContent = p.homes.length ? "Ranked by commute, budget and what you asked for." : "These changes bring homes back:";
  p.homes.forEach((h, i) => els.cards.appendChild(card(h, i)));
  for (const w of p.ways_out || []) {
    const b = document.createElement("button");
    b.className = "way";
    b.type = "button";
    b.innerHTML = `<div class="a"></div><div class="k">${w.count}</div>`;
    b.querySelector(".a").textContent = w.label.charAt(0).toUpperCase() + w.label.slice(1);
    b.addEventListener("click", () => send({ type: "apply", change: w.change, label: w.label }));
    els.ways.appendChild(b);
  }
  const sample = p.homes.some((h) => h.source === "sample") || /sample/i.test(meta.snapshot || "");
  els.foot.textContent = sample
    ? "Sample data for development: these homes are generated, not real listings."
    : "Listings come from MagicBricks, 99acres, Housing.com and public Facebook groups via third-party data providers, plus owners listing on Steppy. Steppy keeps facts and a link, never names or numbers; contact the owner on the original post.";
}
function card(h, i) {
  const d = document.createElement("article");
  d.className = "card" + (i === 0 ? " first" : "");
  d.dataset.rank = i + 1;
  const why = [
    ...h.reasons.map((r) => `<span class="good">${esc(r)}</span>`),
    ...h.tradeoffs.map((t) => `<span class="meh">${esc(t)}</span>`),
  ].join(" · ");
  const days = h.posted_at ? Math.round((Date.now() - new Date(h.posted_at)) / 864e5) : null;
  const src = h.source === "sample" ? "Sample listing" : `${portal(h.source)}${days !== null ? ` · ${days === 0 ? "today" : days === 1 ? "1 day ago" : days + " days ago"}` : ""}`;
  d.innerHTML = `
    <div class="t"><span class="name">${bhk(h.bhk)} · ${esc(h.place && h.place !== h.locality ? `${h.place}, ${h.locality}` : h.locality)}</span><span class="rent">${fmt(h.rent)}</span></div>
    <div class="why">${why || "&nbsp;"}</div>
    <div class="acts">
      <button type="button" data-act="questions">What to ask the owner</button>
      <button type="button" data-act="negotiate">Room on the rent?</button>
    </div>
    <div class="src"><span>${esc(src)}${h.furnishing ? " · " + furn(h.furnishing) : ""}</span>
      ${h.contact_on_steppy
        ? `<button class="contact" data-id="${esc(h.id)}">Contact owner</button>`
        : `<a class="open ${h.source_url ? "" : "disabled"}" ${h.source_url ? `href="${encodeURI(h.source_url)}" target="_blank" rel="noopener"` : ""}>Open listing</a>`}</div>`;
  d.querySelectorAll(".acts button").forEach((b) => b.addEventListener("click", () => {
    unlockAudio();
    send({ type: "card_action", action: b.dataset.act, rank: i + 1 });
  }));
  const cb = d.querySelector("button.contact");
  if (cb) cb.addEventListener("click", async () => {
    const r = await fetch(`/api/contact/${encodeURIComponent(cb.dataset.id)}`);
    cb.textContent = r.ok ? (await r.json()).contact : "Not available";
  });
  return d;
}
function flashCard(rank) {
  const c = els.cards.querySelector(`[data-rank="${rank}"]`);
  if (!c) return;
  c.classList.add("flash");
  setTimeout(() => c.classList.remove("flash"), 2400);
  const a = c.querySelector("a.open:not(.disabled)");
  if (a) window.open(a.href, "_blank", "noopener");
}
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const portal = (s) => ({ housing: "Housing.com", magicbricks: "MagicBricks", "99acres": "99acres", facebook: "Facebook group post", steppy: "Listed on Steppy by the owner" }[s] || s);
const furn = (f) => ({ furnished: "Furnished", semi: "Semi-furnished", unfurnished: "Unfurnished" }[f] || f);

// ---------- broker panels: owner questions and negotiation ----------
function note(text) {
  const d = document.createElement("div");
  d.className = "line note";
  d.textContent = text;
  els.talk.appendChild(d);
  els.talk.scrollTop = els.talk.scrollHeight;
}
function renderQuestions(q) {
  const box = $("broker");
  // A question noted mid-conversation updates the list, but doesn't replace a negotiation on screen.
  if (q.quiet && box.querySelector(".neg")) return;
  box.innerHTML = `<div class="panel qs" data-id="${esc(q.listing_id)}">
    <div class="kicker">Ask the owner · ${esc(q.home)}</div>
    <ol>${q.questions.map((x, i) => `<li${i < q.asked_by_tenant ? ' class="mine"' : ""}>${esc(x)}</li>`).join("")}</ol>
    <p class="how">${esc(q.how_to_reach)}</p>
    <div class="row"><button type="button" class="primary" id="copyQs">Copy message</button>
      ${q.asked_by_tenant ? `<span class="hint">${q.asked_by_tenant} from your questions the listing doesn't answer</span>` : ""}</div>
  </div>`;
  $("copyQs").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(q.message); $("copyQs").textContent = "Copied ✓"; }
    catch { $("copyQs").textContent = "Couldn't copy"; }
  });
}
function renderNegotiation(n) {
  const room = { good: "Good room to negotiate", some: "Some room to negotiate", little: "Little room on the rent" }[n.room_to_negotiate] || "";
  $("broker").innerHTML = `<div class="panel neg">
    <div class="kicker">Negotiating · ${esc(n.home)}</div>
    <h2>${esc(room)}</h2>
    ${n.suggested_opening_offer ? `<div class="offer"><div><span>Open at</span><b>${fmt(n.suggested_opening_offer)}</b></div><div><span>Settle near</span><b>${fmt(n.reasonable_to_settle_near)}</b></div><div><span>Asking</span><b>${fmt(n.asking)}</b></div></div>` : ""}
    <ul class="ev">${n.evidence.map((e) => `<li>${esc(e.fact)} <span class="srcs">${esc(e.source)}</span></li>`).join("")}</ul>
    <div class="kicker">Other levers</div>
    <ul>${n.levers.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    <div class="say">“${esc(n.say_to_owner)}”</div>
    <p class="how">${esc(n.careful)}${n.thin_data ? " " + esc(n.thin_data) : ""}</p>
  </div>`;
}

// ---------- typed input ----------
els.form.addEventListener("submit", (e) => {
  e.preventDefault();
  unlockAudio();
  const t = els.text.value.trim();
  if (!t) return;
  addLine("you", t);
  lastYou = null; lastSteppy = null;
  send({ type: role === "owner" ? "owner_text" : "text", text: t });
  els.text.value = "";
});

// ---------- deal checker ----------
$("checkBtn").addEventListener("click", () => { $("checkForm").hidden = false; $("checkText").focus(); unlockAudio(); });
$("checkCancel").addEventListener("click", () => { $("checkForm").hidden = true; });
$("checkForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const t = $("checkText").value.trim();
  if (!t) return;
  unlockAudio();
  $("verdict").innerHTML = `<div class="verdict"><h2>Checking…</h2></div>`;
  send({ type: "check", text: t });
  $("checkForm").hidden = true;
  $("checkText").value = "";
});
function renderVerdict(v) {
  const f = v.facts || {};
  const head = f.is_rental_offer === false ? "Not a home on offer"
    : [f.bhk !== undefined ? bhk(f.bhk) : null, v.area || f.locality, f.rent ? fmt(f.rent) : null].filter(Boolean).join(" · ") || "Listing checked";
  const li = (cls, arr) => (arr || []).map((x) => `<li class="${cls}">${esc(x)}</li>`).join("");
  const fit = (v.brief || []).map((b) => `<span class="${b.ok === true ? "yes" : b.ok === false ? "no" : ""}">${esc(b.label)}</span>`).join("");
  $("verdict").innerHTML = `<div class="verdict">
    <h2>${esc(head)}</h2>
    <div class="quote">“${esc((v.text || "").slice(0, 160))}${(v.text || "").length > 160 ? "…" : ""}”</div>
    <ul>${li("flag", v.flags)}${li("watch", v.watch)}${li("good", v.good)}</ul>
    ${fit ? `<div class="fit">${fit}</div>` : ""}
    <div class="src">Read by ${v.read_by === "gemini" ? "Gemini" : "Steppy's word reader"} · compared with ${meta.listings ? meta.listings.toLocaleString("en-IN") : "our"} listings${meta.rent_index ? " and the Bengaluru Rent Index by bengaluru.rent (CC BY 4.0)" : ""}</div>
  </div>`;
}

// ---------- saved searches ----------
$("saveBtn").addEventListener("click", () => send({ type: "save_brief", id: localStorage.getItem("steppy_alert") || undefined }));
async function checkAlerts() {
  const id = localStorage.getItem("steppy_alert");
  if (!id || role !== "tenant") return;
  const r = await fetch(`/api/alerts/${encodeURIComponent(id)}`);
  if (!r.ok) return;
  const a = await r.json();
  if (!a.new_count) return;
  const b = $("alertBanner");
  b.hidden = false;
  b.innerHTML = `<div><b>${a.new_count} new ${a.new_count === 1 ? "home fits" : "homes fit"} your saved search</b><span>Since ${new Date(a.saved_at).toLocaleDateString("en-IN")}</span></div><button type="button">Show them</button>`;
  b.querySelector("button").addEventListener("click", () => {
    renderPicks({ homes: a.homes.slice(0, 3), ways_out: [] });
    els.picksTitle.textContent = "New since your last visit.";
    fetch(`/api/alerts/${encodeURIComponent(id)}/seen`, { method: "POST" });
    b.hidden = true;
  });
}

// ---------- owners ----------
function setRole(r) {
  if (r === role) return;
  const u = new URL(location.href);
  if (r === "owner") u.searchParams.set("role", "owner"); else u.searchParams.delete("role");
  location.href = u.toString(); // fresh conversation in the other role
}
$("roleTenant").addEventListener("click", () => setRole("tenant"));
$("roleOwner").addEventListener("click", () => setRole("owner"));
function applyRole() {
  $("roleTenant").setAttribute("aria-selected", role === "tenant");
  $("roleOwner").setAttribute("aria-selected", role === "owner");
  if (role === "owner") {
    $("tenantTools").hidden = true;
    els.picksTitle.textContent = "List your home by talking.";
    els.picksSub.textContent = "Tell Steppy the area, bedrooms, rent and anything a tenant should know. It drafts the listing and shows how your rent compares.";
    els.text.placeholder = "…or type: 2BHK in HSR, 38k, semi-furnished, pets fine";
    document.querySelector(".count").hidden = true;
    els.trail.hidden = true;
  }
}
function renderDraft(r) {
  const d = r.draft || {}, a = r.advice || {};
  const rows = [
    ["Home", d.title], ["Rent", d.rent ? fmt(d.rent) + " / month" : null], ["Deposit", d.deposit ? fmt(d.deposit) : null],
    ["Furnishing", d.furnishing ? furn(d.furnishing) : null], ["Pets", d.pets === true ? "Allowed" : d.pets === false ? "Not allowed" : null],
    ["Prefer", d.tenant_pref ? (d.tenant_pref === "family" ? "Family" : "Bachelors") : null],
  ].filter(([, v]) => v);
  const adv = [];
  if (a.asking_median) adv.push(`Similar listings ask about <b>${fmt(a.asking_median)}</b> (${a.comparable_listings} listings).`);
  if (a.position) adv.push(esc(a.position) + ".");
  if (a.renters_report_paying) adv.push(`Renters there report paying about <b>${fmt(a.renters_report_paying)}</b> (bengaluru.rent).`);
  $("draft").innerHTML = `<div class="draftcard">
    <h2>${esc(d.title || "Your listing")}</h2>
    <dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${r.missing && r.missing.length ? `<div class="missing">Still needed: ${esc(r.missing.join(", "))}</div>` : ""}
    ${adv.length ? `<div class="advice">${adv.join(" ")}</div>` : ""}
    ${r.ready ? `<form class="pub"><input id="contact" placeholder="Phone or email tenants can use" aria-label="Contact for tenants"><button class="primary" type="submit">Publish</button></form>` : ""}
  </div>`;
  const pf = $("draft").querySelector("form.pub");
  if (pf) pf.addEventListener("submit", (e) => { e.preventDefault(); send({ type: "publish", contact: $("contact").value }); });
}
function renderPublished(m) {
  $("draft").innerHTML = `<div class="draftcard done"><h2>Live on Steppy ✓</h2><div class="advice">${esc(m.title || "Your listing")} now shows up for tenants whose brief fits. Your contact is shown only when a tenant taps “Contact owner”.</div></div>`;
}

applyRole();
fetch("/api/meta").then((r) => r.json()).then((m) => { meta = m; checkAlerts(); }).catch(() => {});
connect();
