"use strict";
// Talks to the same localhost engine the macOS app uses, so both stay in step.

const api = {
  async get(path) {
    const r = await fetch(path);
    if (!r.ok) throw new Error(`${r.status}`);
    return r.json();
  },
  async send(path, method, body) {
    const r = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!r.ok) {
      let detail = `${r.status}`, code = null;
      try {
        const body = await r.json();
        detail = body.detail || detail;
        code = body.code || null;
      } catch (_) {}
      const err = new Error(detail);
      err.status = r.status;
      err.code = code;   // says which failure this is, when the engine knows
      throw err;
    }
    return r.json();
  },
  async sendFile(path, file) {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file,
    });
    if (!r.ok) {
      let detail = `${r.status}`, code = null;
      try {
        const body = await r.json();
        detail = body.detail || detail;
        code = body.code || null;
      } catch (_) {}
      const err = new Error(detail);
      err.status = r.status;
      err.code = code;
      throw err;
    }
    return r.json();
  },
};

const state = {
  sessions: [], speakers: [], selectedId: null, detail: null,
  recording: { phase: "idle" }, enrollment: { active: false, processing: false },
  tab: "draft", search: "", busyStarting: false, busyStopping: false,
  recStartedAt: null, llm: null,
  // Highest live-preview line already on screen, so polling only appends what's new.
  liveSeq: 0, busyImporting: false,
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function clock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return d.toLocaleString(undefined,
    { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
}
function toast(message) {
  const root = $("toast-root");
  root.innerHTML = `<div class="toast">${esc(message)}</div>`;
  setTimeout(() => { root.innerHTML = ""; }, 3200);
}

// ---------------------------------------------------------------- data

async function refresh() {
  try {
    const health = await api.get("/health");
    if (health.status !== "ok") { renderEngineProblem(health.detail); return; }
  } catch (_) { renderEngineProblem(null); return; }

  await refreshLive();
  try {
    state.sessions = await api.get("/sessions");
    state.speakers = await api.get("/speakers");
    state.llm = await api.get("/llm/status");
  } catch (_) { /* transient; the next tick retries */ }

  if (!state.sessions.some((s) => s.id === state.selectedId)) {
    state.selectedId = state.sessions.length ? state.sessions[0].id : null;
  }
  await loadDetail();
  render();
}

async function refreshLive() {
  try {
    const rec = await api.get("/recording/status");
    if (rec.warnings && rec.warnings.length) {
      toast(rec.warnings.join(" "));
      await api.send("/recording/clear-warnings", "POST");
    }
    if (rec.error) {
      toast(rec.error);
      state.recording = await api.send("/recording/acknowledge", "POST");
    } else {
      if (rec.last_finished_session) {
        state.selectedId = rec.last_finished_session;
        await api.send("/recording/acknowledge", "POST");
      }
      state.recording = rec;
    }
    // Anchor the timer locally so it ticks smoothly between polls.
    if (rec.phase === "recording") {
      const implied = Date.now() - rec.elapsed_seconds * 1000;
      if (!state.recStartedAt || Math.abs(state.recStartedAt - implied) > 1500) {
        state.recStartedAt = implied;
      }
    } else {
      state.recStartedAt = null;
      // Between recordings, so the next one starts its transcript from scratch.
      state.liveSeq = 0;
    }
    state.enrollment = await api.get("/enrollment/status");
  } catch (_) { /* engine busy or restarting */ }
}

async function loadDetail() {
  if (!state.selectedId) { state.detail = null; return; }
  try { state.detail = await api.get(`/sessions/${state.selectedId}`); }
  catch (_) { state.detail = null; }
}

// ---------------------------------------------------------------- render

function render() {
  renderRecordButton();
  renderImportButton();
  renderNav();
  renderContent();
}

/* Importing a recording made elsewhere — nearly always a phone voice memo.
 *
 * Not gated on the language model the way Record is: the audio already exists, so
 * there is no session to waste by starting one at a bad moment. The worst case is a
 * rule-based draft on a file you can simply import again later. */
function renderImportButton() {
  const slot = $("import-slot");
  const r = state.recording;
  const busy = state.busyStarting || state.busyStopping || state.busyImporting
    || r.phase === "recording" || r.phase === "processing";
  if (state.busyImporting) {
    slot.innerHTML = `<span class="status-chip"><span class="spin"></span>Uploading…</span>`;
    return;
  }
  slot.innerHTML = `<button class="btn" id="import-btn" ${busy ? "disabled" : ""}
      title="Write up a recording made somewhere else — a phone voice memo, or any audio file"
      >&#8593; Import</button>`;
  const b = $("import-btn");
  if (b) b.onclick = () => $("import-file").click();
}

async function importAudio(file) {
  if (!file) return;
  state.busyImporting = true; render();
  try {
    // Sent as the raw body rather than multipart: it keeps the engine free of an extra
    // dependency, and a two-hour memo streams to disk instead of being buffered.
    state.recording = await api.sendFile(
      `/sessions/import?filename=${encodeURIComponent(file.name)}`, file);
    toast(`Writing up ${file.name}…`);
  } catch (err) {
    toast(err.message || "Couldn't import that recording.");
  } finally {
    state.busyImporting = false;
    await refresh();
  }
}

function renderRecordButton() {
  const slot = $("record-slot");
  const r = state.recording;
  if (state.busyStarting) {
    slot.innerHTML = `<span class="status-chip"><span class="spin"></span>Starting…</span>`;
  } else if (state.busyStopping || r.phase === "processing") {
    slot.innerHTML = `<span class="status-chip"><span class="spin"></span>Processing…</span>`;
  } else if (r.phase === "recording") {
    const secs = state.recStartedAt ? (Date.now() - state.recStartedAt) / 1000 : 0;
    slot.innerHTML = `<button class="btn rec" id="stop-btn">&#9632;
      <span class="mono-time">${clock(secs)}</span> Stop</button>`;
    $("stop-btn").onclick = stopRecording;
  } else {
    // Blocked on the model as well as on enrolment: recording a session whose draft
    // would silently come from the rule-based writer wastes the meeting, and you only
    // find out once it's over.
    const llmBlocked = state.llm && state.llm.required_to_record && !state.llm.ready;
    const off = (state.enrollment.active || llmBlocked) ? "disabled" : "";
    const why = llmBlocked
      ? ` title="${esc(state.llm.state === "loading"
          ? "The language model is still loading…"
          : "Load a chat model in LM Studio before recording")}"`
      : "";
    slot.innerHTML = `<button class="btn accent" id="rec-btn" ${off}${why}>&#9679; Record</button>`;
    const b = $("rec-btn");
    if (b) b.onclick = () => newRecordingDialog();
  }
}

function renderNav() {
  const q = state.search.trim().toLowerCase();
  const shown = state.sessions.filter(
    (s) => !q || (s.title || "Untitled session").toLowerCase().includes(q));

  $("session-list").innerHTML = shown.length
    ? shown.map((s) => {
        const live = state.recording.session_id === s.id;
        const isRec = live && state.recording.phase === "recording";
        const isProc = live && (state.recording.phase === "processing" || state.busyStopping);
        let meta;
        if (isRec) meta = `<span class="dot rec"></span>Recording…`;
        else if (isProc) meta = "Processing…";
        else if (s.status === "no_speech") meta = `${when(s.started_at)} &middot; no speech`;
        else if (s.status === "error") meta = `${when(s.started_at)} &middot; didn't finish`;
        else meta = `${when(s.started_at)} &middot; ${s.segment_count} line${s.segment_count === 1 ? "" : "s"}`;
        return `<button class="nav-item ${s.id === state.selectedId ? "selected" : ""}"
                  data-session="${s.id}">
                  <div class="title">${esc(s.title || "Untitled session")}</div>
                  <div class="meta">${meta}</div></button>`;
      }).join("")
    : `<div class="empty-note">${q ? "No matches" : "No sessions yet"}</div>`;

  $("session-list").querySelectorAll("[data-session]").forEach((el) => {
    el.onclick = async () => {
      state.selectedId = Number(el.dataset.session);
      await loadDetail(); render();
    };
    el.oncontextmenu = (e) => {
      e.preventDefault();
      contextMenu(e, [{
        label: "Delete session…", danger: true,
        action: () => confirmDelete(Number(el.dataset.session)),
      }]);
    };
  });

  $("speaker-list").innerHTML = state.speakers.length
    ? state.speakers.map((s) => `<button class="nav-item" data-speaker="${esc(s.name)}">
         <div class="title">${s.active ? "" : "<span style='opacity:.55'>"}${esc(s.name)}${s.active ? "" : "</span>"}</div>
       </button>`).join("")
    : `<div class="empty-note">No voices enrolled</div>`;

  $("speaker-list").querySelectorAll("[data-speaker]").forEach((el) => {
    const name = el.dataset.speaker;
    const speaker = state.speakers.find((s) => s.name === name);
    const open = (e) => {
      e.preventDefault();
      const items = [
        { label: `Reinforce ${name}'s voice…`, action: () => enrollDialog(name) },
        { label: "Voice conditions…", action: () => variantsDialog(name) },
      ];
      if (speaker && speaker.active) {
        items.push({
          label: `Retire ${name}`, danger: true,
          action: () => retireSpeaker(name),
        });
      }
      contextMenu(e, items);
    };
    el.onclick = open;
    el.oncontextmenu = open;
  });
}

/* The recording view: a running transcript rather than a spinner.
 *
 * Everything here is provisional. It is produced by a smaller model from a few seconds
 * of audio at a time, and it is thrown away when Stop is pressed — the transcript that
 * gets saved is re-made from the whole recording afterwards. The wording below says so,
 * because a line that looks like a record invites being read as one.
 *
 * Rendered incrementally: renderContent() runs four times a second while recording, and
 * rewriting the list that often would restart the fade on every line, drop the scroll
 * position, and clear any text the user had selected. */
function renderLive(r) {
  const c = $("content");
  const t = r.live_transcript;

  if (!document.getElementById("live-panel")) {
    c.innerHTML = `<div class="live" id="live-panel">
        <div class="live-head">
          <span class="pulse"></span>
          <span class="clock" id="live-clock">0:00</span>
          <span style="font-size:15px;font-weight:600">${esc(r.title || "Recording")}</span>
          <span class="who" id="live-who"></span>
        </div>
        <div class="live-lines" id="live-lines"></div>
        <div class="live-foot" id="live-foot"></div>
      </div>`;
    state.liveSeq = 0;
  }

  const secs = state.recStartedAt ? (Date.now() - state.recStartedAt) / 1000 : 0;
  $("live-clock").textContent = clock(secs);

  const box = $("live-lines");
  const lines = (t && t.lines) || [];
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  let added = false;
  for (const line of lines) {
    if (line.seq <= state.liveSeq) continue;
    state.liveSeq = line.seq;
    const empty = box.querySelector(".live-empty");
    if (empty) empty.remove();
    // "Unknown" is shown as-is and styled back: the engine refuses to guess who spoke,
    // and papering over that here would misrepresent what it actually knows.
    const name = line.speaker
      ? `<span class="nm ${line.speaker === "Unknown" ? "unknown" : ""}">${esc(line.speaker)}:</span>`
      : "";
    box.insertAdjacentHTML("beforeend",
      `<div class="live-line">${name}<span class="tx">${esc(line.text)}</span></div>`);
    added = true;
  }
  // Only follow along if the reader hasn't scrolled up to look at something.
  if (added && atBottom) box.scrollTop = box.scrollHeight;

  const status = (t && t.status) || "warming";
  if (!box.children.length) {
    box.innerHTML = `<div class="live-empty">${
      status === "off"
        ? "Talk normally — everything is being captured. Press Stop when you're done and "
          + "the notebook draft gets written automatically."
        : status === "unavailable"
          ? "The live preview isn't running. Your recording is unaffected."
          : status === "warming"
            ? "Warming up the transcriber…"
            : "Listening. What's said will appear here as you talk."
    }</div>`;
  }

  const speakers = state.speakers.filter((s) => s.active).length;
  $("live-who").textContent = status === "off"
    ? ""
    : speakers
      ? `${speakers} voice${speakers === 1 ? "" : "s"} enrolled`
      : "No voices enrolled — lines won't be named";

  // The note is the warning channel and carries the detail; the empty state above only
  // ever gives the one-line version, so the two never say the same thing twice.
  const foot = $("live-foot");
  const note = (t && t.note) || "";
  foot.className = "live-foot" + (note ? " warn" : "");
  foot.textContent = note
    || (status === "off"
        ? "Live preview is off — turn it on with: vex-notebook config set live_preview true"
        : "Live preview — the saved transcript is re-made from the full recording when you stop.");
}

function renderEngineProblem(detail) {
  $("content").innerHTML = `<div class="placeholder">
     <div class="glyph">&#9888;</div>
     <h2>Engine unavailable</h2>
     <p>${esc(detail || "The transcription engine isn't responding.")}</p>
   </div>`;
}

function renderContent() {
  const c = $("content");
  const r = state.recording;

  if (r.phase === "recording" && r.session_id === state.selectedId) {
    renderLive(r);
    return;
  }
  if (r.phase === "processing" && r.session_id === state.selectedId) {
    c.innerHTML = `<div class="placeholder">
        <div class="spin" style="width:28px;height:28px;border-width:3px"></div>
        <h2>Writing up this session</h2>
        <p>${esc(r.detail || "Transcribing and drafting…")}</p>
      </div>`;
    return;
  }
  if (!state.detail) {
    c.innerHTML = state.sessions.length
      ? `<div class="placeholder"><div class="glyph">&#128220;</div>
           <h2>No session selected</h2><p>Choose a session on the left.</p></div>`
      : `<div class="placeholder"><div class="glyph">&#127908;</div>
           <h2>No sessions yet</h2><p>Press Record to capture your first build session.</p></div>`;
    return;
  }

  const d = state.detail, s = d.session;
  const bits = [when(s.started_at)];
  if (s.status === "error") bits.push("didn't finish");
  if (s.status === "no_speech") bits.push("no speech detected");
  if (d.segments.length) bits.push(`${d.segments.length} line${d.segments.length === 1 ? "" : "s"}`);
  if (d.duration_ms) bits.push(clock(d.duration_ms / 1000));

  const note = s.notes
    ? `<div class="banner" style="margin:0 32px 0">
         <div class="icon">&#9888;</div>
         <div><div class="head">Very little speech was captured</div>
         <div class="sub">${esc(s.notes)}</div>
         ${d.audio_path ? `<div class="sub" style="margin-top:6px">
            The recording was kept. Re-run it with:
            <code>vex-notebook record import "${esc(d.audio_path)}"</code></div>` : ""}
       </div></div>` : "";

  c.innerHTML = `
    <div class="content-head">
      <h1>${esc(s.title || "Untitled session")}</h1>
      <div class="subtitle">${bits.filter(Boolean).join(" &nbsp;·&nbsp; ")}</div>
    </div>
    <div class="pivot">
      <button data-tab="draft" class="${state.tab === "draft" ? "active" : ""}">Notebook draft</button>
      <button data-tab="transcript" class="${state.tab === "transcript" ? "active" : ""}">Transcript</button>
    </div>
    <div class="divider"></div>
    <div class="pane"><div class="pane-inner">${note}${
      state.tab === "draft" ? draftHtml(d) : transcriptHtml(d)
    }</div></div>`;

  c.querySelectorAll("[data-tab]").forEach((el) => {
    el.onclick = () => { state.tab = el.dataset.tab; renderContent(); };
  });
  const copy = $("copy-btn");
  if (copy) copy.onclick = () => copyDraft(d);
  const exp = $("export-btn");
  if (exp) exp.onclick = () => exportDraft(d);
  const copyT = $("copy-transcript");
  if (copyT) copyT.onclick = () => {
    navigator.clipboard.writeText(transcriptText(d)).then(() => toast("Transcript copied"));
  };

  const recheckBtn = $("recheck-btn");
  if (recheckBtn) recheckBtn.onclick = () => recheckSession(d.session.id);

  // Correcting a line is also how you teach a voice, so it lives on the line itself.
  c.querySelectorAll("[data-segment]").forEach((el) => {
    el.oncontextmenu = (e) => {
      e.preventDefault();
      const id = Number(el.dataset.segment);
      const seg = d.segments.find((s) => s.id === id);
      const items = state.speakers.filter((s) => s.active).map((s) => ({
        label: s.name,
        action: () => assignSpeaker(d.session.id, id, s.name),
      }));
      items.push({ label: "Someone else…", action: () => nameSpeakerDialog(d.session.id, seg) });
      if (seg && seg.speaker_label && seg.speaker_label !== "Unknown") {
        items.push({ label: "Clear attribution", danger: true,
                     action: () => assignSpeaker(d.session.id, id, null) });
      }
      contextMenu(e, items);
    };
  });
}

const SECTIONS = [
  ["attendees", "Attendees", "&#128101;"],
  ["problem_goal", "Problem / goal", "&#127919;"],
  ["design_decisions", "Design decisions", "&#128161;"],
  ["build_testing_steps", "Build &amp; testing steps", "&#128295;"],
  ["results_observations", "Results &amp; observations", "&#128200;"],
  ["next_steps_actions", "Next steps", "&#10145;"],
];

function draftHtml(d) {
  if (!d.notebook_entry) {
    return d.session.status === "no_speech"
      ? `<div class="placeholder" style="padding:60px 0">
           <div class="glyph">&#128263;</div><h2>No speech detected</h2>
           <p>No speech was found in the audio, so no draft was written rather than one
              being invented. If this was a recording, check the microphone; if it was
              an imported file, check it isn't silent.</p></div>`
      : `<div class="placeholder" style="padding:60px 0">
           <div class="glyph">&#128220;</div><h2>No draft yet</h2>
           <p>A draft is written once the session finishes processing.</p></div>`;
  }
  const e = d.notebook_entry;
  const llm = (e.source || "").startsWith("llm");
  const banner = `<div class="banner">
      <div class="icon">${llm ? "&#10024;" : "&#9888;"}</div>
      <div><div class="head">${llm ? "AI-structured draft" : "Rule-based draft — needs editing"}</div>
      <div class="sub">${llm
        ? "Written by the local language model. Worth a quick read against the transcript."
        : "No local language model was running, so this only groups raw sentences by keyword."}</div></div>
    </div>`;
  const body = SECTIONS.filter(([k]) => e[k]).map(([k, label, glyph]) =>
    `<div class="section"><h3><span>${glyph}</span>${label}</h3><p>${esc(e[k])}</p></div>`).join("");
  return banner + body + `<div class="actions">
      <button class="btn accent" id="copy-btn">Copy draft for notebook</button>
      <button class="btn" id="export-btn">Export…</button></div>`;
}

function transcriptHtml(d) {
  if (!d.segments.length) {
    return `<div class="placeholder" style="padding:60px 0">
       <div class="glyph">&#128266;</div><h2>No transcript</h2>
       <p>No speech was transcribed for this session.</p></div>`;
  }
  const unknown = d.segments.filter((s) => !s.speaker_label || s.speaker_label === "Unknown").length;
  const notice = unknown
    ? `<div class="banner"><div class="icon">&#128100;</div><div>
         <div class="head">${unknown} of ${d.segments.length} lines aren't attributed</div>
         <div class="sub">Right-click any line to say who spoke it — the voice is learned
           from that line and the rest of the session is re-checked automatically.</div>
       </div></div>` : "";
  const lines = d.segments.map((seg) => {
    const who = seg.speaker_label || (seg.speaker_id ? `Speaker ${seg.speaker_id}` : "Unknown");
    const badge = seg.manually_set
      ? `<span class="conf" title="You assigned this line">&#10003;</span>`
      : (seg.confidence != null
          ? `<span class="conf ${seg.confidence < 0.7 ? "low" : ""}">${Math.round(seg.confidence * 100)}%</span>`
          : "");
    return `<div class="line" data-segment="${seg.id}" title="Right-click to say who spoke this">
       <div class="tc">${clock(seg.start_ms / 1000)}</div>
       <div><div class="who">${esc(who)}${badge}</div>
       <div class="said">${esc(seg.text)}</div></div></div>`;
  }).join("");
  const recheck = unknown && d.audio_path
    ? `<button class="btn" id="recheck-btn">Re-check unnamed lines</button>` : "";
  return notice + lines +
    `<div class="actions"><button class="btn" id="copy-transcript">Copy full transcript</button>
     ${recheck}</div>`;
}

function draftText(d) {
  const e = d.notebook_entry;
  return SECTIONS.filter(([k]) => e[k])
    .map(([k, label]) => `${label.replace("&amp;", "&")}\n${e[k]}`).join("\n\n");
}
function transcriptText(d) {
  return d.segments.map((s) =>
    `[${clock(s.start_ms / 1000)}] ${s.speaker_label || "Unknown"}: ${s.text}`).join("\n");
}
function copyDraft(d) {
  navigator.clipboard.writeText(draftText(d)).then(() => toast("Draft copied to clipboard"));
}
function exportDraft(d) {
  const e = d.notebook_entry;
  const title = d.session.title || "Build session";
  const date = (d.session.started_at || "").slice(0, 10);
  let md = `# ${title}\n\n*${date}*\n`;
  for (const [k, label] of SECTIONS) {
    if (e[k]) md += `\n## ${label.replace("&amp;", "&")}\n\n${e[k]}\n`;
  }
  const url = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `${title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "session"}.md`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---------------------------------------------------------------- dialogs

function closeDialog() { $("dialog-root").innerHTML = ""; }

function dialog(html, onMount) {
  $("dialog-root").innerHTML = `<div class="scrim"><div class="dialog">${html}</div></div>`;
  const scrim = document.querySelector(".scrim");
  scrim.onclick = (e) => { if (e.target === scrim) closeDialog(); };
  if (onMount) onMount();
}

function newRecordingDialog() {
  dialog(`<div class="body">
      <h2>New recording</h2>
      <div class="desc">Give the session a name so it's easy to find later.</div>
      <label class="field"><span class="lbl">Session name</span>
        <input type="text" id="rec-title" placeholder="Drivetrain gear ratio test"></label>
      ${state.speakers.length ? "" :
        `<div class="hint">No voices are enrolled yet, so lines will show as “Unknown.”</div>`}
    </div>
    <div class="foot">
      <button class="btn" id="cancel">Cancel</button>
      <button class="btn accent" id="go">Start recording</button>
    </div>`, () => {
    const input = $("rec-title");
    input.focus();
    const go = async () => {
      const title = input.value.trim();
      closeDialog();
      state.busyStarting = true; renderRecordButton();
      try {
        state.recording = await api.send("/recording/start", "POST", { title: title || null });
        state.recStartedAt = Date.now();
      } catch (err) {
        // Only a session left mid-flight can be cleared. Offering that for anything
        // else — a microphone in use, an enrollment running — gives a button that can
        // be pressed forever without ever working, and hides what actually went wrong.
        if (err.code === "stuck_session") stuckSessionDialog(title, err.message);
        else toast(err.message || "Couldn't start recording.");
      } finally {
        state.busyStarting = false;
        await refresh();
      }
    };
    $("go").onclick = go;
    $("cancel").onclick = closeDialog;
    input.onkeydown = (e) => { if (e.key === "Enter") go(); };
  });
}

function stuckSessionDialog(title, detail) {
  dialog(`<div class="body">
      <h2>A session is still open</h2>
      <div class="desc">${esc(detail || `An earlier session is still marked as recording, so a
        new one can't start. This usually means a previous recording was interrupted.`)}</div>
    </div>
    <div class="foot">
      <button class="btn" id="cancel">Cancel</button>
      <button class="btn accent" id="go">Clear it and record</button>
    </div>`, () => {
    $("cancel").onclick = closeDialog;
    $("go").onclick = async () => {
      closeDialog();
      try {
        await api.send("/sessions/repair", "POST");
        state.recording = await api.send("/recording/start", "POST", { title: title || null });
        state.recStartedAt = Date.now();
      } catch (err) {
        // Clearing didn't unblock it, so the cause was never a stuck session. Say what
        // the engine actually reported rather than offering the same dead end again.
        toast(err.message || "Couldn't start recording.");
      }
      await refresh();
    };
  });
}

async function stopRecording() {
  if (state.busyStopping) return;
  state.busyStopping = true; renderRecordButton();
  try { state.recording = await api.send("/recording/stop", "POST"); }
  catch (err) { toast(`Couldn't stop recording. ${err.message}`); }
  finally { state.busyStopping = false; state.recStartedAt = null; await refresh(); }
}

const CONDITIONS = [
  ["default", "Normal", "How they usually sound in the shop."],
  ["sick", "Unwell", "Cold, sore throat, congested."],
  ["whisper", "Quiet / whispering", "Talking low across a noisy bay."],
  ["loud", "Raised voice", "Calling out over machinery or a match."],
  ["headset", "Different mic", "Headset or a second microphone."],
];

function enrollDialog(existing) {
  const reinforcing = Boolean(existing);
  dialog(`<div class="body">
      <h2>${reinforcing ? "Reinforce a voice" : "Enroll a voice"}</h2>
      <div class="desc">${reinforcing
        ? "Add how someone sounds today, without disturbing their usual profile."
        : "Teach the notebook who's who, so transcripts get named automatically."}</div>
      ${reinforcing
        ? `<label class="field"><span class="lbl">Person</span>
             <input type="text" id="who" value="${esc(existing)}" disabled></label>
           <label class="field"><span class="lbl">How do they sound right now?</span>
             <select id="cond">${CONDITIONS.map(([id, t]) =>
               `<option value="${id}"${id === "sick" ? " selected" : ""}>${t}</option>`).join("")}</select>
           </label><div class="hint" id="cond-hint"></div>`
        : `<label class="field"><span class="lbl">Name</span>
             <input type="text" id="who" placeholder="Abyan"></label>`}
      <div class="hint" style="margin-top:12px">Have them talk for about fifteen seconds,
        the way they normally would in the shop.</div>
    </div>
    <div class="foot">
      <button class="btn" id="cancel">Cancel</button>
      <button class="btn accent" id="go">Start</button>
    </div>`, () => {
    const cond = $("cond");
    const hint = $("cond-hint");
    const sync = () => {
      if (!cond || !hint) return;
      hint.textContent = (CONDITIONS.find((c) => c[0] === cond.value) || [])[2] || "";
    };
    if (cond) { cond.onchange = sync; sync(); }
    if (!reinforcing) $("who").focus();
    $("cancel").onclick = closeDialog;
    $("go").onclick = async () => {
      const name = reinforcing ? existing : $("who").value.trim();
      if (!name) return;
      const label = cond ? cond.value : "default";
      try {
        state.enrollment = await api.send("/enrollment/start", "POST", { name, label });
        enrollRecordingDialog(name);
      } catch (err) { toast(`Couldn't start. ${err.message}`); }
    };
  });
}

function enrollRecordingDialog(name) {
  const paint = () => {
    const e = state.enrollment;
    if (e.processing) {
      dialog(`<div class="body"><h2>Building the voice profile…</h2>
        <div class="rec-live"><span class="spin" style="width:26px;height:26px"></span></div></div>`);
      return;
    }
    if (!e.active) { closeDialog(); refresh(); return; }
    dialog(`<div class="body">
        <h2>Listening to ${esc(name)}</h2>
        <div class="rec-live"><div class="clock">${clock(e.elapsed_seconds)}</div></div>
        <div class="desc" style="text-align:center;margin-top:8px">Keep talking…</div>
      </div>
      <div class="foot">
        <button class="btn" id="cancel">Cancel</button>
        <button class="btn accent" id="done">Done</button>
      </div>`, () => {
      $("cancel").onclick = async () => {
        closeDialog();
        await api.send("/enrollment/cancel", "POST").catch(() => {});
        await refresh();
      };
      $("done").onclick = async () => {
        try { state.enrollment = await api.send("/enrollment/stop", "POST"); }
        catch (err) { toast(err.message); }
        paint();
      };
    });
  };
  paint();
  const tick = setInterval(async () => {
    const before = JSON.stringify(state.enrollment);
    try { state.enrollment = await api.get("/enrollment/status"); } catch (_) {}
    if (state.enrollment.error) {
      clearInterval(tick); closeDialog();
      toast(state.enrollment.error);
      await api.send("/enrollment/acknowledge", "POST").catch(() => {});
      await refresh(); return;
    }
    if (!state.enrollment.active && !state.enrollment.processing) {
      clearInterval(tick); closeDialog(); toast("Voice profile saved"); await refresh(); return;
    }
    if (JSON.stringify(state.enrollment) !== before) paint();
  }, 500);
}

async function variantsDialog(name) {
  let rows = [];
  try { rows = await api.get(`/speakers/${encodeURIComponent(name)}/variants`); }
  catch (_) { toast("Couldn't load voice conditions"); return; }
  const label = (id) => (CONDITIONS.find((c) => c[0] === id) || [id, id])[1];
  dialog(`<div class="body">
      <h2>${esc(name)}'s voice</h2>
      <div class="desc">Each condition is matched separately, so an unwell or whispered
        voice doesn't blur the normal one.</div>
      ${rows.map((v) => `<div style="display:flex;align-items:center;gap:10px;padding:7px 0">
          <div style="flex:1"><strong>${esc(label(v.label))}</strong>
            <div class="hint" style="margin:0">${v.sample_count} sample${v.sample_count === 1 ? "" : "s"}</div></div>
          ${v.label === "default" ? "" :
            `<button class="btn" data-forget="${esc(v.label)}">Remove</button>`}
        </div>`).join("")}
    </div>
    <div class="foot">
      <button class="btn" id="add">Add a condition…</button>
      <button class="btn accent" id="close">Close</button>
    </div>`, () => {
    $("close").onclick = closeDialog;
    $("add").onclick = () => enrollDialog(name);
    document.querySelectorAll("[data-forget]").forEach((b) => {
      b.onclick = async () => {
        await api.send(
          `/speakers/${encodeURIComponent(name)}/variants/${encodeURIComponent(b.dataset.forget)}`,
          "DELETE").catch((e) => toast(e.message));
        variantsDialog(name);
      };
    });
  });
}

function confirmDelete(id) {
  const s = state.sessions.find((x) => x.id === id);
  dialog(`<div class="body">
      <h2>Delete “${esc(s ? s.title || "Untitled session" : "")}”?</h2>
      <div class="desc">This removes the transcript and notebook draft for good.</div>
    </div>
    <div class="foot">
      <button class="btn" id="cancel">Cancel</button>
      <button class="btn danger" id="go">Delete session</button>
    </div>`, () => {
    $("cancel").onclick = closeDialog;
    $("go").onclick = async () => {
      closeDialog();
      try { await api.send(`/sessions/${id}`, "DELETE"); }
      catch (err) { toast(err.message); }
      if (state.selectedId === id) state.selectedId = null;
      await refresh();
    };
  });
}

async function retireSpeaker(name) {
  dialog(`<div class="body">
      <h2>Retire ${esc(name)}?</h2>
      <div class="desc">They won't be matched in new recordings. Their name stays on
        every transcript they're already in, and nothing is deleted.</div>
    </div>
    <div class="foot">
      <button class="btn" id="cancel">Cancel</button>
      <button class="btn danger" id="go">Retire</button>
    </div>`, () => {
    $("cancel").onclick = closeDialog;
    $("go").onclick = async () => {
      closeDialog();
      try {
        await api.send(`/speakers/${encodeURIComponent(name)}/deactivate`, "POST");
        toast(`${name} won't be matched in new recordings.`);
      } catch (err) { toast(err.message); }
      await refresh();
    };
  });
}

async function recheckSession(sessionId) {
  try {
    const result = await api.send(`/sessions/${sessionId}/reattribute`, "POST");
    toast(result.attributed
      ? `Named ${result.attributed} more line${result.attributed === 1 ? "" : "s"}.`
      : "Nothing further matched. Try correcting one line by hand to teach the voice.");
  } catch (err) { toast(err.message); }
  await refresh();
}

async function assignSpeaker(sessionId, segmentId, speaker) {
  try {
    const result = await api.send(
      `/sessions/${sessionId}/segments/${segmentId}`, "PATCH",
      { speaker, learn: true, spread: true });
    toast(result.detail);
  } catch (err) {
    toast(err.message);
  }
  await refresh();
}

function nameSpeakerDialog(sessionId, seg) {
  dialog(`<div class="body">
      <h2>Who said this?</h2>
      <div class="desc">&ldquo;${esc((seg && seg.text) || "")}&rdquo;</div>
      <label class="field"><span class="lbl">Name</span>
        <input type="text" id="who" placeholder="Abyan"></label>
      <div class="hint">Their voice profile is built from this line, and the rest of the
        session is re-checked against it.</div>
    </div>
    <div class="foot">
      <button class="btn" id="cancel">Cancel</button>
      <button class="btn accent" id="go">Assign</button>
    </div>`, () => {
    const input = $("who");
    input.focus();
    const go = () => {
      const name = input.value.trim();
      if (!name) return;
      closeDialog();
      assignSpeaker(sessionId, seg.id, name);
    };
    $("go").onclick = go;
    $("cancel").onclick = closeDialog;
    input.onkeydown = (e) => { if (e.key === "Enter") go(); };
  });
}

function contextMenu(event, items) {
  const root = document.createElement("div");
  root.className = "ctx";
  root.style.left = `${event.clientX}px`;
  root.style.top = `${event.clientY}px`;
  root.innerHTML = items.map((it, i) =>
    `<button data-i="${i}" class="${it.danger ? "danger" : ""}">${esc(it.label)}</button>`).join("");
  document.body.appendChild(root);

  // Keep the menu on screen while the press is inside it: dismissing on mousedown
  // removes the button before its click event can fire, so nothing would happen.
  const away = (e) => {
    if (e && root.contains(e.target)) return;
    root.remove();
    document.removeEventListener("mousedown", away);
  };
  setTimeout(() => document.addEventListener("mousedown", away), 0);

  root.querySelectorAll("[data-i]").forEach((b) => {
    b.onclick = () => { away(); items[Number(b.dataset.i)].action(); };
  });

  // Keep it inside the window when opened near an edge.
  const box = root.getBoundingClientRect();
  if (box.right > window.innerWidth - 8) {
    root.style.left = `${Math.max(8, window.innerWidth - box.width - 8)}px`;
  }
  if (box.bottom > window.innerHeight - 8) {
    root.style.top = `${Math.max(8, window.innerHeight - box.height - 8)}px`;
  }
}

// ---------------------------------------------------------------- boot

$("search").oninput = (e) => { state.search = e.target.value; renderNav(); };
$("enroll-btn").onclick = () => enrollDialog(null);

$("import-file").onchange = (e) => {
  const file = e.target.files[0];
  e.target.value = "";   // so picking the same file twice in a row still fires
  importAudio(file);
};

// Dropping a memo onto the window is how most people will reach for this. dragenter and
// dragleave fire for every child element the pointer crosses, so the veil is driven by
// a depth count rather than the events alone — otherwise it flickers off mid-drag.
let dragDepth = 0;
const veil = $("drop-veil");
const canImport = () => !state.busyImporting
  && state.recording.phase !== "recording" && state.recording.phase !== "processing";
window.addEventListener("dragenter", (e) => {
  if (!Array.from(e.dataTransfer?.types || []).includes("Files")) return;
  e.preventDefault();
  dragDepth++;
  if (canImport()) veil.classList.add("on");
});
window.addEventListener("dragover", (e) => {
  if (Array.from(e.dataTransfer?.types || []).includes("Files")) e.preventDefault();
});
window.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) veil.classList.remove("on");
});
window.addEventListener("drop", (e) => {
  if (!Array.from(e.dataTransfer?.types || []).includes("Files")) return;
  e.preventDefault();
  dragDepth = 0;
  veil.classList.remove("on");
  if (!canImport()) { toast("Finish the current session first."); return; }
  importAudio(e.dataTransfer.files[0]);
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "n") {
    e.preventDefault();
    if (state.recording.phase === "idle" && !state.enrollment.active) newRecordingDialog();
  }
  if (e.key === "Escape") closeDialog();
});

// The clock ticks locally; polling only reconciles with the engine.
setInterval(() => {
  if (state.recording.phase === "recording") { renderRecordButton(); renderContent(); }
}, 250);
setInterval(async () => {
  const busy = state.recording.phase !== "idle" || state.enrollment.active;
  await refreshLive();
  if (!busy) return;
  render();
}, 1000);
setInterval(refresh, 8000);

refresh();
