const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids);
  return n;
};

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const emptyGrid = () => DAYS.map(() => "0".repeat(48));
const PROFILE_KEYS = ["model", "cpt_tokens_m", "sft_max_rows", "seq_len", "batch_size", "grad_accum", "lora_r", "lr", "eval_limit"];

let pcs = [], meta = null, sel = 0;
// per PC: last status from the agent, last error, job whose log is shown, unsaved schedule edits
const live = [0, 1].map(() => ({ status: null, error: "", logId: null, draft: null, polling: false }));
const checked = [new Set(), new Set()];

const title = (stepId) => (meta.steps.find((s) => s.id === stepId) || { title: stepId }).title;
const clock = (epoch) => new Date(epoch * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });

function say(text, kind = "") {
  $("msg").textContent = text;
  $("msg").className = kind;
  $("fixBtn").hidden = !text.includes("needs a Cloudflare Tunnel");
}

async function ok(promise) {
  const r = await promise;
  if (!r.ok) throw new Error(r.error);
  return r.value;
}

function summary(i) {
  const l = live[i], s = l.status;
  if (!pcs[i].host) return ["", "Not set up yet"];
  if (l.error) return ["", "Offline: " + l.error.split("\n")[0]];
  if (!s) return ["", "Connecting…"];
  const active = s.queue.find((j) => ["running", "pausing", "stopping"].includes(j.state));
  if (active) return ["run", `${active.state === "running" ? "Running" : active.state === "pausing" ? "Pausing" : "Stopping"}: ${title(active.step)}`];
  const held = s.queue.find((j) => j.held && j.state === "paused");
  if (held) return ["block", `Paused by you: ${title(held.step)}`];
  const quiet = activePause(s);
  if (quiet) return ["block", (quiet.start <= s.now ? "Scheduled pause" : "Scheduled pause soon") + ` until ${tzClock(quiet.end, pcTz())}`];
  if (s.must_be_free) return ["block", s.blocked ? "Blocked hours" + (s.next_change ? ` until ${clock(s.next_change)}` : "") : "Blocked hours start soon"];
  return ["free", "Free" + (s.next_change ? ` until ${clock(s.next_change)}` : "")];
}

function renderPcs() {
  $("pcs").replaceChildren(...pcs.map((pc, i) => {
    const [cls, text] = summary(i);
    return el("div", { className: "pc" + (i === sel ? " sel" : ""), onclick: async () => {
      if (i === sel) return;
      try { await save(); } catch (e) { say(e.message, "err"); }  // keep what was typed for the PC being left
      select(i);
    } },
      el("b", {}, el("span", { className: "dot " + cls }), pc.name),
      el("div", { className: "st", textContent: text }));
  }));
}

function fillForm() {
  const pc = pcs[sel];
  for (const k of ["name", "host", "port", "user"]) $(k).value = pc[k];
  $("password").value = "";
  $("password").placeholder = pc.hasPassword ? "•••••• (saved, type to replace)" : "";
  $("remember").checked = pc.remember;
  for (const k of PROFILE_KEYS) $("p-" + k).value = pc.profile[k];
}

function select(i) {
  sel = i;
  say("");
  fillForm();
  renderAll();
  poll(i);
}

function renderPhases() {
  const queue = live[sel].status?.queue || [];
  $("phases").replaceChildren(...meta.phases.map((ph) => el("div", { className: "phase" },
    el("h3", { textContent: ph.title }),
    ...meta.steps.filter((s) => s.phase === ph.id).map((s) => {
      // The badge shows the entry that matters now: the active one, else the next unfinished one, else the latest.
      const mine = queue.filter((j) => j.step === s.id);
      const last = mine.find((j) => ["running", "pausing", "stopping"].includes(j.state))
        || mine.find((j) => ["queued", "paused"].includes(j.state)) || mine.at(-1);
      const box = el("input", { type: "checkbox", checked: checked[sel].has(s.id) });
      box.dataset.step = s.id;
      box.onchange = () => (box.checked ? checked[sel].add(s.id) : checked[sel].delete(s.id));
      const head = el("div", {}, s.title);
      if (last) head.append(el("span", { className: "badge " + last.state, textContent: last.state }));
      const run = el("button", { className: "small", textContent: "Run" });
      run.onclick = () => enqueue([s.id], null, run);
      return el("div", { className: "step" }, box,
        el("div", { className: "body" }, head, el("div", { className: "desc", textContent: s.desc })), run);
    }))));
}

function renderQueue() {
  const l = live[sel], s = l.status;
  $("gpus").textContent = (s?.gpus || []).map((g) => {
    const [name, used, total, util, temp] = g.split(",").map((x) => x.trim());
    return `${name}  ${(used / 1024).toFixed(1)}/${(total / 1024).toFixed(0)} GB  ${util}%  ${temp}°C`;
  }).join("\n");
  $("gpus").style.whiteSpace = "pre";
  renderServices();
  renderPauses();
  const queue = s?.queue || [];
  $("queue").replaceChildren(...(queue.length ? queue.map((j) => {
    let sub = j.message || "";
    const quiet = activePause(s);
    if (j.state === "paused" && !j.held && quiet) sub = `paused for your scheduled pause, carries on at ${tzClock(quiet.end, pcTz())}`;
    // "paused for blocked hours" is out of date once those hours are over and it only waits for another job.
    else if (j.state === "paused" && !j.held && !s.must_be_free && !(j.start_at > s.now)
      && queue.some((q) => ["running", "pausing", "stopping"].includes(q.state))) sub = "waiting for the running step to finish";
    if (j.state === "queued") sub = j.start_at && j.start_at > s.now ? "starts " + clock(j.start_at) : s.must_be_free ? "waiting for free hours" : "waiting its turn";
    const what = el("div", { className: "what", title: "Show this job's log" },
      title(j.step), el("span", { className: "badge " + j.state, textContent: j.state }),
      el("div", { className: "sub", textContent: sub }));
    what.onclick = () => { l.logId = j.id; poll(sel); };
    const row = el("div", { className: "job" + (j.id === s.log_id ? " viewing" : "") }, what);
    // Pause/Resume only for steps that save checkpoints (the training steps); older agents don't say.
    if (j.resumable && j.state === "running") {
      const b = el("button", { className: "small", textContent: "Pause",
        title: "Finish the current training step, save a checkpoint and wait. Nothing else starts until you resume." });
      b.onclick = () => act(b, () => ok(mvi.pause(sel, j.id)));
      row.append(b);
    }
    if (j.resumable && ["running", "queued", "paused"].includes(j.state)) {
      const b = el("button", { className: "small", textContent: "🕒", title: "Schedule a pause (for a meeting, say) and carry on afterwards" });
      b.onclick = () => openPauseForm();
      row.append(b);
    }
    if (j.held && ["paused", "pausing"].includes(j.state)) {
      const b = el("button", { className: "small", textContent: "Resume", title: "Carry on from the saved checkpoint" });
      b.onclick = () => act(b, () => ok(mvi.resume(sel, j.id)));
      row.append(b);
    }
    if (["queued", "paused", "running", "pausing"].includes(j.state)) {
      const b = el("button", { className: "small", textContent: ["queued", "paused"].includes(j.state) ? "Remove" : "Stop",
        title: j.resumable && ["running", "pausing"].includes(j.state)
          ? "Save a checkpoint, then stop. Add the step again later to carry on from it." : "" });
      b.onclick = () => act(b, () => ok(mvi.stop(sel, j.id)));
      row.append(b);
    }
    return row;
  }) : [el("div", { className: "muted", textContent: l.error || (s ? "Nothing queued." : "Not connected.") })]));

  const log = $("log");
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  const text = s?.log || "";
  if (log.textContent !== text) {
    log.textContent = text;
    if (atBottom) log.scrollTop = log.scrollHeight;
  }
}

// Programs like musicgen (pm2) or whisper (systemd) that hold GPU memory. Stop needs a second click.
let armed = null; // id of the service whose Stop was clicked once
const svcBusy = new Set();

function svcSay(text, kind = "") {
  $("svcMsg").textContent = text;
  $("svcMsg").className = kind;
}

function renderServices() {
  const l = live[sel], list = l.status?.services;
  if (!list) return $("svcList").replaceChildren(l.error || !l.status ? "Not connected." : "Update the agent to see them.");
  if (!list.length) return $("svcList").replaceChildren("None found. Programs show up here once they use a GPU.");
  $("svcList").replaceChildren(...list.map((v) => {
    if (v.error) return el("div", { className: "sub", textContent: v.label });
    const key = `${sel}:${v.id}`, busy = svcBusy.has(key);
    const state = v.running ? (v.gpu_mib ? `running, ${(v.gpu_mib / 1024).toFixed(1)} GB of GPU memory` : "running, not on a GPU now")
      : v.held ? "stopped, also after a restart, until you press Start" : "stopped";
    const btn = el("button", { className: "small", disabled: busy,
      textContent: busy ? "…" : v.running ? (armed === key ? "Click again to stop" : "Stop") : "Start" });
    btn.onclick = () => {
      if (v.running && armed !== key) {
        armed = key;
        renderServices();
        setTimeout(() => { if (armed === key) { armed = null; renderServices(); } }, 4000);
        return;
      }
      armed = null;
      serviceAction(sel, v, v.running ? "stop" : "start");
    };
    // null: the PC cannot change it; undefined: the agent on the PC is older than this switch.
    const auto = typeof v.autostart === "boolean" ? [el("button", { className: "small", disabled: busy,
      textContent: `Auto-start: ${v.autostart ? "on" : "off"}`,
      title: v.autostart ? "Starts when the PC restarts. Click to turn that off; what is running now does not change."
        : "Does not start when the PC restarts. Click to turn that on; what is running now does not change.",
      onclick: () => serviceAction(sel, v, "autostart", !v.autostart) })] : [];
    const old = v.autostart === undefined ? " · update the agent to choose auto-start" : "";
    const check = v.check ? [el("div", { className: `sub ${v.check.ok === false ? "err" : v.check.ok ? "ok" : ""}`, textContent: checkText(v.check) })] : [];
    return el("div", { className: "svc" },
      el("div", { className: "what" }, v.label, el("div", { className: "sub", textContent: `${state} · ${v.kind === "pm2" ? "pm2" : "systemd service"}${old}` }), ...check),
      ...auto, btn);
  }));
}

// The agent's watchdog (#12): a real transcript of a speech sample every 5 minutes, a restart after 2 failures.
function ago(epoch) {
  const m = Math.max(0, Math.round((Date.now() / 1000 - epoch) / 60));
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}
function checkText(c) {
  const restart = c.restarted_at ? ` · restarted ${ago(c.restarted_at)}${c.restart_error ? ` but: ${c.restart_error}` : ""}` : "";
  if (c.ok === true) return `✓ Transcript check passed in ${(c.ms / 1000).toFixed(1)} s, ${ago(c.at)}${restart}`;
  if (c.ok === false) return `✗ Transcript check failed${c.fails > 1 ? ` ${c.fails} times in a row` : ""} (${ago(c.at)}): ${c.error}${restart}`;
  return `Transcript check: ${c.error} (${ago(c.at)})${restart}`;
}

async function serviceAction(i, v, action, on) {
  const key = `${i}:${v.id}`;
  svcBusy.add(key);
  svcSay(action === "autostart" ? `Turning auto-start ${on ? "on" : "off"} for ${v.label}…` : `${action === "stop" ? "Stopping" : "Starting"} ${v.label}…`);
  renderServices();
  try {
    const r = await ok(mvi.services(i, action, v.id, on));
    if (live[i].status) live[i].status.services = r.services;
    const now = r.services.find((x) => x.id === v.id);
    if (action === "autostart") svcSay(!on ? `${v.label} will not start when the PC restarts.`
      : now?.held ? `Auto-start is on, but ${v.label} was stopped here: it stays stopped until you press Start.`
      : `${v.label} will start when the PC restarts.`, "ok");
    else svcSay(now && now.running === (action === "start") ? `${v.label} ${action === "stop" ? "stopped" : "started"}.` : `${v.label}: ${action} sent, waiting for it…`, "ok");
  } catch (e) {
    svcSay(e.message, "err");
  }
  svcBusy.delete(key);
  if (i === sel) renderServices();
  poll(i);
}

// ---- Scheduled pauses: one-off quiet times, e.g. 07:00–09:00 for a meeting ----
// Times are typed and shown in the PC's schedule time zone (not this computer's), so "07:00" means 07:00 there.
const pcTz = (i = sel) => live[i].status?.config.schedule.tz || "Asia/Ho_Chi_Minh";
const leadMin = (i = sel) => live[i].status?.config.schedule.lead_minutes ?? 10;

function wallParts(epochMs, tz) {
  const f = new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const o = Object.fromEntries(f.formatToParts(new Date(epochMs)).map((p) => [p.type, p.value]));
  return o;
}
function offsetMs(epochMs, tz) {
  const o = wallParts(epochMs, tz);
  return Date.UTC(+o.year, o.month - 1, +o.day, +o.hour, +o.minute, +o.second) - Math.floor(epochMs / 1000) * 1000;
}
// "2026-12-21T07:00" read as a wall-clock time in `tz` -> epoch seconds
function wallToEpoch(text, tz) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(text || "");
  if (!m) return null;
  const naive = Date.UTC(+m[1], m[2] - 1, +m[3], +m[4], +m[5]);
  let e = naive - offsetMs(naive, tz);
  e = naive - offsetMs(e, tz);  // right across a DST change too
  return Math.round(e / 1000);
}
function epochToWall(epoch, tz) {
  const o = wallParts(epoch * 1000, tz);
  return `${o.year}-${o.month}-${o.day}T${o.hour}:${o.minute}`;
}
function tzName(epoch, tz) {
  const off = Math.round(offsetMs(epoch * 1000, tz) / 60000), h = Math.trunc(Math.abs(off) / 60), m = Math.abs(off) % 60;
  return `UTC${off < 0 ? "−" : "+"}${h}${m ? ":" + String(m).padStart(2, "0") : ""}`;
}
const tzClock = (epoch, tz) => new Date(epoch * 1000).toLocaleTimeString("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit" });
const tzDay = (epoch, tz) => new Date(epoch * 1000).toLocaleDateString("en-GB", { timeZone: tz, weekday: "short", day: "numeric", month: "short" });

function activePause(s) {
  if (!s) return null;
  const lead = (s.config.schedule.lead_minutes ?? 10) * 60;
  return (s.config.upcoming || s.config.pauses || []).find((p) => p.start - lead <= s.now && s.now < p.end) || null;
}

function pauseSay(text, kind = "") {
  $("pauseMsg").textContent = text;
  $("pauseMsg").className = kind;
}

function renderPauses() {
  const s = live[sel].status, tz = pcTz();
  if (!s) return $("pauseList").replaceChildren("Not connected.");
  const list = s.config.pauses, weekly = s.config.weekly || [];
  if (!list) return $("pauseList").replaceChildren("Update the agent to schedule pauses.");
  if (!list.length && !weekly.length) return $("pauseList").replaceChildren("None. Training only stops for the blocked hours in Schedule.");
  $("pauseList").replaceChildren(...weekly.map((w) => weeklyRow(s, w, tz)), ...list.map((p) => {
    const sameDay = tzDay(p.start, tz) === tzDay(p.end, tz);
    const when = `${tzDay(p.start, tz)} ${tzClock(p.start, tz)} – ${sameDay ? "" : tzDay(p.end, tz) + " "}${tzClock(p.end, tz)} ${tzName(p.start, tz)}`;
    const on = p.start <= s.now;
    const sub = on ? `quiet now, carries on at ${tzClock(p.end, tz)}`
      : `starts saving at ${tzClock(p.start - leadMin() * 60, tz)}, carries on at ${tzClock(p.end, tz)}`;
    const b = el("button", { className: "small", textContent: on ? "End now" : "Remove" });
    b.onclick = () => act(b, async () => { await ok(mvi.pauses(sel, { action: "remove", id: p.id })); pauseSay(""); });
    return el("div", { className: "svc" }, el("div", { className: "what" }, when, el("div", { className: "sub", textContent: sub })), b);
  }));
}

const repeatDays = new Set();
const dayList = (days) => days.length === 7 ? "Every day" : days.join(",") === "0,1,2,3,4" ? "Weekdays" : days.map((d) => DAYS[d]).join(", ");

// A repeating pause, like an alarm in Apple's Clock: its own day buttons (click to add or remove a day) and an on/off switch.
function weeklyRow(s, w, tz) {
  const send = (b, extra) => act(b, async () => { await ok(mvi.pauses(sel, { action: "update_weekly", id: w.id, ...extra })); pauseSay(""); });
  const days = el("div", { className: "days" }, ...DAYS.map((name, d) => {
    const b = el("button", { className: "day" + (w.days.includes(d) ? " on" : ""), textContent: name.slice(0, 3) });
    b.onclick = () => {
      const next = w.days.includes(d) ? w.days.filter((x) => x !== d) : [...w.days, d].sort();
      if (!next.length) return pauseSay("Keep at least one day, or press Remove.", "err");
      send(b, { days: next });
    };
    return b;
  }));
  const occ = (s.config.upcoming || []).filter((p) => p.weekly === w.id);
  const lead = leadMin() * 60, cur = occ.find((p) => p.start - lead <= s.now), next = occ.find((p) => p.start - lead > s.now);
  const overnight = w.end <= w.start ? " (ends next day)" : "";
  const sub = !w.on ? "off" : cur ? `quiet now, carries on at ${tzClock(cur.end, tz)}`
    : next ? `next: ${tzDay(next.start, tz)} ${tzClock(next.start, tz)} (saves from ${tzClock(next.start - lead, tz)})` : "";
  const toggle = el("button", { className: "small", textContent: w.on ? "On" : "Off", title: w.on ? "Turn it off for now (keeps it)" : "Turn it on again" });
  toggle.onclick = () => send(toggle, { on: !w.on });
  const row = el("div", { className: "svc" + (w.on ? "" : " off") },
    el("div", { className: "what" }, `${dayList(w.days)} ${w.start} – ${w.end}${overnight} ${tzName(s.now, tz)}`,
      el("div", { className: "sub", textContent: sub }), days), toggle);
  const one = cur || next;
  if (w.on && one) {
    const b = el("button", { className: "small", textContent: cur ? "End now" : "Skip next",
      title: cur ? "End today's pause; the other days stay" : `Skip ${tzDay(one.start, tz)} only` });
    b.onclick = () => act(b, async () => { await ok(mvi.pauses(sel, { action: "remove", id: one.id })); pauseSay(""); });
    row.append(b);
  }
  const rm = el("button", { className: "small", textContent: "Remove" });
  rm.onclick = () => act(rm, async () => { await ok(mvi.pauses(sel, { action: "remove", id: w.id })); pauseSay(""); });
  row.append(rm);
  return row;
}

function renderDayPicker() {
  $("pDays").replaceChildren(...DAYS.map((name, d) => {
    const b = el("button", { className: "day" + (repeatDays.has(d) ? " on" : ""), textContent: name.slice(0, 3) });
    b.onclick = () => { repeatDays.has(d) ? repeatDays.delete(d) : repeatDays.add(d); renderDayPicker(); previewPause(); };
    return b;
  }));
}
$("pWeekdays").onclick = () => { repeatDays.clear(); [0, 1, 2, 3, 4].forEach((d) => repeatDays.add(d)); renderDayPicker(); previewPause(); };
$("pEveryDay").onclick = () => { repeatDays.clear(); [0, 1, 2, 3, 4, 5, 6].forEach((d) => repeatDays.add(d)); renderDayPicker(); previewPause(); };

function openPauseForm() {
  repeatDays.clear();
  renderDayPicker();
  const tz = pcTz(), now = Math.floor(Date.now() / 1000);
  const nextHour = Math.ceil((now + 60) / 3600) * 3600;
  $("pStartAt").value = epochToWall(nextHour, tz);
  $("pEndAt").value = epochToWall(nextHour + 2 * 3600, tz);
  $("pauseForm").hidden = false;
  pauseSay("");
  previewPause();
  $("pauses").scrollIntoView({ block: "nearest" });
}

// -> {start, end} in epoch seconds, or {error}
function readPause() {
  const tz = pcTz(), now = Math.floor(Date.now() / 1000);
  let start, end;
  if ($("pStartMode").value === "in") {
    const h = Number($("pStartIn").value);
    if (!(h >= 0)) return { error: "Enter how many hours from now." };
    start = Math.round((now + h * 3600) / 60) * 60;
  } else {
    start = wallToEpoch($("pStartAt").value, tz);
    if (start == null) return { error: "Pick the date and time the PC must be quiet from." };
  }
  if ($("pEndMode").value === "after") {
    const h = Number($("pEndIn").value);
    if (!(h > 0)) return { error: "Enter how many hours the pause lasts." };
    end = Math.max(start, now) + Math.round(h * 3600);
  } else {
    end = wallToEpoch($("pEndAt").value, tz);
    if (end == null) return { error: "Pick the date and time training may carry on." };
  }
  if (end <= Math.max(start, now)) return { error: "The resume time must be after the start, and in the future." };
  if (end - start > 14 * 86400) return { error: "A scheduled pause can be at most 14 days long." };
  return { start, end, now };
}

function previewPause() {
  const rep = repeatDays.size > 0;
  for (const id of ["pStartTime", "pEndTime"]) $(id).hidden = !rep;
  for (const id of ["pStartMode", "pEndMode"]) $(id).hidden = rep;
  if (rep) {
    for (const id of ["pStartAt", "pStartIn", "pStartUnit", "pEndAt", "pEndIn", "pEndUnit"]) $(id).hidden = true;
    const tz = pcTz(), now = Math.floor(Date.now() / 1000), z = tzName(now, tz);
    document.querySelectorAll("#pauseForm .ptz").forEach((n) => (n.textContent = z));
    const a = $("pStartTime").value, b = $("pEndTime").value, lead = leadMin();
    if (!a || !b || a === b) return $("pausePreview").replaceChildren(el("span", { className: "warn", textContent: "Pick two different times." }));
    const [h, m] = a.split(":").map(Number), save = new Date(Date.UTC(2000, 0, 1, h, m - lead)).toISOString().slice(11, 16);
    const days = [...repeatDays].sort();
    $("pausePreview").replaceChildren(...[
      `${dayList(days)}, ${a} → ${b}${b <= a ? " the next day" : ""} ${z}, every week.`,
      `Each time, training finishes its step and saves from ${save} (${lead} min early), so the GPUs are quiet by ${a}, and carries on from the checkpoint at ${b} by itself.`,
      `Change the days later with the day buttons in the list, or turn it off without deleting it.`,
    ].map((t) => el("div", { textContent: t })));
    return;
  }
  for (const [mode, at, n, unit, v] of [["pStartMode", "pStartAt", "pStartIn", "pStartUnit", "in"], ["pEndMode", "pEndAt", "pEndIn", "pEndUnit", "after"]]) {
    const rel = $(mode).value === v;
    $(at).hidden = rel; $(n).hidden = !rel; $(unit).hidden = !rel;
  }
  const r = readPause(), tz = pcTz(), lead = leadMin();
  for (const [n, rel] of [[0, $("pStartMode").value === "in"], [1, $("pEndMode").value === "after"]])
    Object.assign(document.querySelectorAll("#pauseForm .ptz")[n], { textContent: rel ? "" : tzName(Math.floor(Date.now() / 1000), tz),
      title: `Times are the PC's time (${tz}), not this computer's` });
  if (r.error) return $("pausePreview").replaceChildren(el("span", { className: "warn", textContent: r.error }));
  const z = tzName(r.start, tz), save = r.start - lead * 60, d = (e) => `${tzDay(e, tz)} ${tzClock(e, tz)}`;
  const lines = [];
  if (r.start <= r.now) lines.push(`Pauses now: training saves its progress within about 2 minutes.`);
  else if (save <= r.now) lines.push(`Starts in under ${lead} min, so training saves its progress now and is quiet by ${tzClock(r.start, tz)} (${z}).`);
  else lines.push(`At ${d(save)} (${lead} min early) training finishes its current step and saves, so the GPUs are quiet by ${tzClock(r.start, tz)}.`);
  lines.push(`Quiet: ${d(Math.max(r.start, r.now))} → ${d(r.end)} ${z}. Nothing else starts meanwhile.`);
  lines.push(`At ${tzClock(r.end, tz)} it carries on from the checkpoint by itself (training again within about 2 minutes).`);
  const running = (live[sel].status?.queue || []).find((j) => j.state === "running");
  if (running && !running.resumable) lines.push(`⚠ ${title(running.step)} cannot pause; if still running then, it is stopped.`);
  $("pausePreview").replaceChildren(...lines.map((t) => el("div", { className: t.startsWith("⚠") ? "warn" : "", textContent: t })));
}

$("pauseNewBtn").onclick = openPauseForm;
$("pauseCancelBtn").onclick = () => { $("pauseForm").hidden = true; };
for (const id of ["pStartMode", "pStartAt", "pStartIn", "pEndMode", "pEndAt", "pEndIn", "pStartTime", "pEndTime"]) $(id).oninput = previewPause;
$("pauseSaveBtn").onclick = () => {
  if (repeatDays.size) {
    const a = $("pStartTime").value, b = $("pEndTime").value, days = [...repeatDays].sort(), i = sel, z = tzName(Math.floor(Date.now() / 1000), pcTz());
    if (!a || !b || a === b) return pauseSay("Pick two different times.", "err");
    return act($("pauseSaveBtn"), async () => {
      await ok(mvi.pauses(i, { action: "add_weekly", start: a, end: b, days }));
      $("pauseForm").hidden = true;
      pauseSay(`Saved on ${pcs[i].name}: ${dayList(days)} ${a}–${b} ${z}.`, "ok");
    });
  }
  const r = readPause();
  if (r.error) return pauseSay(r.error, "err");
  const tz = pcTz(), i = sel;
  act($("pauseSaveBtn"), async () => {
    await ok(mvi.pauses(i, { action: "add", start: r.start, end: r.end }));
    $("pauseForm").hidden = true;
    pauseSay(`Saved on ${pcs[i].name}: quiet ${tzClock(r.start, tz)}–${tzClock(r.end, tz)} ${tzName(r.start, tz)}.`, "ok");
  });
};

function schedule() {
  const l = live[sel];
  const saved = l.status?.config.schedule || { tz: "Asia/Ho_Chi_Minh", lead_minutes: 10, blocked: emptyGrid() };
  return l.draft || saved;
}

function edit() {
  const l = live[sel];
  if (!l.draft) l.draft = structuredClone(schedule());
  return l.draft;
}

function paint(day, slot, value) {
  const d = edit(), row = d.blocked[day];
  d.blocked[day] = row.slice(0, slot) + value + row.slice(slot + 1);
  renderSchedule();
}

let brush = null;
document.addEventListener("mouseup", () => (brush = null));

function buildGrid() {
  const g = $("grid");
  g.append(el("div"));
  for (let h = 0; h < 24; h += 2) g.append(el("div", { className: "hour", textContent: String(h).padStart(2, "0") }));
  DAYS.forEach((name, day) => {
    g.append(el("div", { className: "day", textContent: name }));
    for (let slot = 0; slot < 48; slot++) {
      const c = el("div", { className: "cell", title: `${name} ${String(slot >> 1).padStart(2, "0")}:${slot % 2 ? "30" : "00"}` });
      c.dataset.day = day;
      c.dataset.slot = slot;
      c.onmousedown = () => { brush = schedule().blocked[day][slot] === "1" ? "0" : "1"; paint(day, slot, brush); };
      c.onmouseenter = () => { if (brush !== null) paint(day, slot, brush); };
      g.append(c);
    }
  });
}

function renderSchedule() {
  const sc = schedule();
  let free = 0;
  for (const c of $("grid").querySelectorAll(".cell")) {
    const b = sc.blocked[c.dataset.day][c.dataset.slot] === "1";
    c.classList.toggle("b", b);
    if (!b) free++;
  }
  $("schedulePc").textContent = pcs[sel].name;
  $("freeHours").textContent = `${free / 2} of 168 hours a week free for training`;
  if (document.activeElement !== $("tz")) $("tz").value = sc.tz;
  if (document.activeElement !== $("lead")) $("lead").value = sc.lead_minutes;
}

const slotName = (slot) => `${String(slot >> 1).padStart(2, "0")}:${slot % 2 ? "30" : "00"}`;

// Blocked grid for "training may run from `from` to `to`" (half-hour slots; from > to wraps past midnight).
function windowGrid(from, to, weekendsFree) {
  const allowed = (slot) => (from < to ? slot >= from && slot < to : slot >= from || slot < to);
  return DAYS.map((_, day) => Array.from({ length: 48 }, (_, slot) =>
    (weekendsFree && day >= 5) || allowed(slot) ? "0" : "1").join(""));
}

function setHours(grid) {
  edit().blocked = grid;
  renderSchedule();
  saveSchedule([sel]);
}

function renderResults() {
  const results = live[sel].status?.results || {};
  const scores = Object.entries(results).filter(([k]) => k.endsWith(".json")).map(([, v]) => JSON.parse(v));
  const order = ["base", "cpt", "sft", "dpo"];
  scores.sort((a, b) => a.model.localeCompare(b.model) || order.indexOf(a.stage) - order.indexOf(b.stage));
  $("scores").replaceChildren(scores.length
    ? el("table", {}, el("tr", {}, ...["Model", "Stage", "Belebele vi", "Global-MMLU vi", "Date"].map((t) => el("th", { textContent: t }))),
        ...scores.map((r) => el("tr", {}, ...[r.model, r.stage, r.belebele_vi + "%", r.global_mmlu_vi + "%", r.date].map((t) => el("td", { textContent: t })))))
    : el("p", { className: "muted", textContent: "No scores yet. They appear here after a Score step finishes." }));
  const files = Object.keys(results).filter((k) => k.endsWith(".txt"));
  const cur = $("sampleSel").value;
  $("sampleSel").replaceChildren(...files.map((f) => el("option", { textContent: f, selected: f === cur })));
  $("sample").textContent = results[$("sampleSel").value] || "No sample answers yet. Run “Sample answers” in Phase 4.";
}

function renderAll() {
  renderPcs();
  renderPhases();
  renderQueue();
  renderSchedule();
  renderResults();
}

async function poll(i) {
  const l = live[i];
  if (!pcs[i].host || l.polling) return;
  l.polling = true;
  const host = pcs[i].host;
  try {
    const s = await ok(mvi.status(i, l.logId));
    if (pcs[i].host === host) { l.status = s; l.error = ""; }
  } catch (e) {
    if (pcs[i].host === host) { l.status = null; l.error = e.message; }
  }
  l.polling = false;
  renderPcs();
  if (i === sel) { renderPhases(); renderQueue(); renderSchedule(); renderResults(); }
}

async function act(button, fn) {
  const i = sel;
  button.disabled = true;
  say("");
  try { await fn(); } catch (e) { say(e.message, "err"); }
  button.disabled = false;
  poll(i);
}

function enqueue(ids, startAt, button) {
  if (!ids.length) return say("Tick at least one step first.", "err");
  const i = sel;
  act(button, async () => {
    await ok(mvi.add(i, ids, startAt));
    live[i].logId = null;
    say(startAt ? `Scheduled ${ids.length} step(s) for ${clock(startAt)}.` : `Queued ${ids.length} step(s).`, "ok");
  });
}

const selectedSteps = () => meta.steps.filter((s) => checked[sel].has(s.id)).map((s) => s.id);

function form() {
  const profile = {};
  for (const k of PROFILE_KEYS) profile[k] = k === "model" ? $("p-" + k).value : Number($("p-" + k).value);
  return { name: $("name").value, host: $("host").value, port: $("port").value, user: $("user").value,
           password: $("password").value, remember: $("remember").checked, profile };
}

async function save() {
  const i = sel, f = form();
  const { hasPassword } = await ok(mvi.savePc(i, f));
  const { password, ...rest } = f;
  Object.assign(pcs[i], rest, { port: Number(f.port) || 22, host: f.host.trim(), user: f.user.trim(), hasPassword });
  fillForm();
  renderPcs();
}

$("connectBtn").onclick = () => act($("connectBtn"), async () => {
  await save();
  say("Connecting…");
  const i = sel;
  live[i].status = await ok(mvi.status(i, null));
  live[i].error = "";
  say("Connected.", "ok");
});

$("fixBtn").onclick = () => act($("fixBtn"), async () => {
  await save();
  const done = await ok(mvi.fixTunnel(sel));
  say(done + " Connecting…");
  const i = sel;
  live[i].status = await ok(mvi.status(i, null));
  live[i].error = "";
  say("Connected.", "ok");
});

$("installBtn").onclick = () => act($("installBtn"), async () => {
  await save();
  say("Installing the agent…");
  say((await ok(mvi.install(sel))).trim(), "ok");
});

$("profileBtn").onclick = () => act($("profileBtn"), async () => { await save(); say("Settings saved.", "ok"); });

$("runBtn").onclick = () => enqueue(selectedSteps(), null, $("runBtn"));
$("scheduleBtn").onclick = () => {
  const t = new Date($("when").value).getTime() / 1000;
  if (!t) return say("Pick a date and time first.", "err");
  if (t < Date.now() / 1000) return say("That time is in the past.", "err");
  enqueue(selectedSteps(), t, $("scheduleBtn"));
};
$("selectMainBtn").onclick = () => { checked[sel] = new Set(meta.steps.filter((s) => !s.optional).map((s) => s.id)); renderPhases(); };
$("selectNoneBtn").onclick = () => { checked[sel].clear(); renderPhases(); };
$("clearBtn").onclick = () => act($("clearBtn"), async () => { await ok(mvi.clear(sel)); live[sel].logId = null; });

document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("on", v.id === "view-" + b.dataset.view));
}));

for (const id of ["from", "to"]) {
  $(id).replaceChildren(...Array.from({ length: 48 }, (_, s) => el("option", { value: s, textContent: slotName(s) })));
}
$("from").value = 38;
$("to").value = 14;
$("nightBtn").onclick = () => {
  $("from").value = 38;
  $("to").value = 14;
  $("weekends").checked = false;
  setHours(windowGrid(38, 14, false));
};
$("anyBtn").onclick = () => setHours(emptyGrid());
$("applyHoursBtn").onclick = () => {
  const from = Number($("from").value), to = Number($("to").value);
  if (from === to) return ($("scheduleMsg").textContent = "Pick two different times (or press Any time).");
  setHours(windowGrid(from, to, $("weekends").checked));
};
$("tz").oninput = () => (edit().tz = $("tz").value.trim());
$("lead").oninput = () => (edit().lead_minutes = Number($("lead").value));
$("revertBtn").onclick = () => { live[sel].draft = null; $("scheduleMsg").textContent = ""; renderSchedule(); };

async function saveSchedule(targets) {
  const sc = structuredClone(schedule()), out = [];
  for (const i of targets) {
    try {
      await ok(mvi.saveSchedule(i, sc));
      live[i].draft = null;
      out.push(`${pcs[i].name}: saved`);
    } catch (e) {
      out.push(`${pcs[i].name}: ${e.message}`);
    }
    poll(i);
  }
  $("scheduleMsg").textContent = out.join("   ");
}
$("saveScheduleBtn").onclick = () => saveSchedule([sel]);
$("saveBothBtn").onclick = () => saveSchedule([0, 1]);
$("sampleSel").onchange = renderResults;

function cloudSay(text, kind = "") {
  $("cloudMsg").textContent = text;
  $("cloudMsg").style.color = kind === "err" ? "#ff9b9b" : kind === "ok" ? "#7be0a0" : "";
}

const when = (iso) => new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

async function cloudLoad(auto) {
  cloudSay("Loading from S3…");
  try {
    const r = await ok(mvi.cloudLoad());
    if (!r) return cloudSay(auto ? "" : "Nothing saved in S3 yet. Press Save settings on the Mac that has them.", auto ? "" : "err");
    pcs = r.pcs;
    live.forEach((l) => Object.assign(l, { status: null, error: "", logId: null, draft: null }));
    fillForm();
    renderAll();
    poll(0); poll(1);
    cloudSay(`Loaded settings saved ${when(r.savedAt)} on ${r.savedBy}.` + (r.warning ? "\n" + r.warning : ""), r.warning ? "err" : "ok");
  } catch (e) {
    cloudSay(e.message, "err");
  }
}

$("cloudSaveBtn").onclick = async () => {
  $("cloudSaveBtn").disabled = true;
  cloudSay("Saving to S3…");
  try {
    await save();
    const r = await ok(mvi.cloudSave());
    cloudSay(`Saved to S3 (${r.bucket}) at ${when(r.savedAt)}, ${r.passwords} password(s) encrypted.`, "ok");
  } catch (e) {
    cloudSay(e.message, "err");
  }
  $("cloudSaveBtn").disabled = false;
};
$("cloudLoadBtn").onclick = async () => {
  $("cloudLoadBtn").disabled = true;
  await cloudLoad(false);
  $("cloudLoadBtn").disabled = false;
};

(async () => {
  let firstRun;
  ({ pcs, steps: meta, firstRun } = await ok(mvi.getPcs()));
  buildGrid();
  select(0);
  poll(1);
  if (firstRun) {
    // lock the sidebar so a late load can't overwrite what someone is typing
    const fields = [...document.querySelectorAll("aside input, aside select, aside button")];
    fields.forEach((x) => (x.disabled = true));
    await cloudLoad(true);
    fields.forEach((x) => (x.disabled = false));
  }
  setInterval(() => { poll(0); poll(1); }, 6000);
})();
