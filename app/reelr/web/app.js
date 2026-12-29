const $ = (s, root = document) => root.querySelector(s);
const main = $("main"), list = $("#list"), detail = $("#detail"), nav = $("#nav");
let state = null, shown = "", usageData = null;

// ---------------------------------------------------------------- building blocks: all text is set as text, never as HTML

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false && c !== ""));
  return node;
}
const link = (url, text) => /^https?:\/\//.test(url || "") ? el("a", { href: url, target: "_blank", rel: "noreferrer noopener" }, text || url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "")) : (text || url || "");
const clock = (t) => { t = Math.max(0, Math.floor(t || 0)); const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), s = String(t % 60).padStart(2, "0"); return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`; };
const moment = (kind, t) => { if (kind === "post") return `Slide ${Math.floor(t)}`; return clock(t); };
const day = (iso) => iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "";
const when = (iso) => new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const DECISION = { use: "Worth trying", watch: "Keep an eye on", skip: "Skip", "": "Not researched" };
const LABEL = { seen: "seen", heard: "heard", claim: "creator’s claim", inference: "AI’s inference", verified: "verified", search: "search result" };
const tag = (kind, text) => el("span", { class: `tag ${kind}` }, text);

function inline(text) {
  const out = [];
  let rest = text;
  const pattern = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s)<>]+)|(?<![\w*])\*([^*\n]+)\*(?![\w*])/;
  for (let m; (m = pattern.exec(rest)); rest = rest.slice(m.index + m[0].length)) {
    out.push(rest.slice(0, m.index));
    if (m[1]) out.push(el("strong", {}, ...inline(m[1])));
    else if (m[2]) out.push(el("code", {}, m[2]));
    else if (m[3]) out.push(link(m[4], m[3]));
    else if (m[5]) out.push(link(m[5]));
    else out.push(el("em", {}, m[6]));
  }
  return [...out, rest].filter((x) => x !== "");
}

function markdown(text) {
  const out = [], lines = (text || "").split("\n");
  let stack = [], paragraph = [];
  const flush = () => { if (paragraph.length) out.push(el("p", {}, ...inline(paragraph.join(" ")))); paragraph = []; };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      flush(); stack = [];
      const code = [];
      while (++i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i]);
      out.push(el("pre", {}, el("code", {}, code.join("\n"))));
      continue;
    }
    const heading = /^#{1,6}\s+(.*)/.exec(line), item = /^(\s*)([-*•]|\d+[.)])\s+(.*)/.exec(line);
    if (heading) { flush(); stack = []; out.push(el("h3", {}, ...inline(heading[1]))); }
    else if (item) {
      flush();
      const depth = item[1].length, kind = /\d/.test(item[2]) ? "ol" : "ul";
      while (stack.length && stack.at(-1).depth > depth) stack.pop();
      if (!stack.length || stack.at(-1).depth < depth || stack.at(-1).kind !== kind) {
        const box = el(kind, kind === "ol" ? { start: parseInt(item[2]) } : {});
        if (stack.length && stack.at(-1).depth === depth) stack.pop();
        const parent = stack.at(-1)?.box.lastElementChild;
        parent ? parent.append(box) : out.push(box);
        stack.push({ depth, kind, box });
      }
      stack.at(-1).box.append(el("li", {}, ...inline(item[3])));
    }
    else if (!line.trim()) { flush(); if (!/^\s*([-*•]|\d+[.)])\s/.test(lines[i + 1] || "")) stack = []; }
    else if (stack.length && /^\s+/.test(line)) stack.at(-1).box.lastElementChild.append(" ", ...inline(line.trim()));
    else { stack = []; paragraph.push(line.trim()); }
  }
  flush();
  return out;
}

async function api(path, body) {
  const answer = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json", "X-Reelr": "1" }, body: JSON.stringify(body) } : {});
  const data = await answer.json();
  if (!answer.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

// ---------------------------------------------------------------- navigation

const route = () => { const [path, query] = location.hash.slice(1).split("?"); return { parts: path.split("/").filter(Boolean).map(decodeURIComponent), query: new URLSearchParams(query) }; };
const base = () => { const { parts, query } = route(); return parts[0] === "search" ? `#/search?${query}` : `#/${(parts[0] === "folder" ? parts.slice(0, 2) : parts.slice(0, 1)).map(encodeURIComponent).join("/")}`; };

function drawNav() {
  const here = base(), entry = (href, name, count) => el("a", { href, "aria-current": here === href ? "page" : null }, name, el("span", {}, count ? String(count) : ""));
  nav.replaceChildren(
    entry("#/all", "All", state.all),
    ...state.categories.map((c) => entry(`#/folder/${encodeURIComponent(c.name)}`, c.name, c.count)),
    entry("#/skipped", "Skipped", state.skipped), el("hr"),
    entry("#/discoveries", "Discoveries", state.discoveries),
    entry("#/backlog", "Backlog", state.waiting + state.failed), entry("#/usage", "Usage"), entry("#/phone", "Phone"));
}

function itemRow(item, prefix) {
  const picture = item.picture && el("img", { src: `/frames/${item.id}/${encodeURIComponent(item.picture)}`, alt: "", loading: "lazy", class: item.kind === "youtube" ? "wide" : "" });
  return el("a", { class: "row", href: `${prefix}/${item.id}`, "data-id": item.id }, el("b", {}, item.title || item.url || "Shared video"), picture,
    el("p", {}, item.skipped ? item.reason : item.excerpt), el("small", {}, [item.author, day(item.finished)].filter(Boolean).join(" · ")));
}

const SHOWS = {
  async all() { return ["All", (await api("/api/items")).map((i) => itemRow(i, "#/all")), "Nothing here yet. Share a reel or a YouTube video from your phone, or add a link on the left."]; },
  async folder(name) { return [name, (await api(`/api/items?category=${encodeURIComponent(name)}`)).map((i) => itemRow(i, `#/folder/${encodeURIComponent(name)}`)), "This folder is empty."]; },
  async skipped() { return ["Skipped", (await api("/api/items?view=skipped")).map((i) => itemRow(i, "#/skipped")), "Videos that were not worth keeping go here with the reason, so they are not researched twice."]; },
  async backlog() {
    const rows = (await api("/api/items?view=queue")).map((i) => el("a", { class: "row", href: `#/backlog/${i.id}`, "data-id": i.id }, el("b", {}, i.title || i.url?.replace("https://www.", "") || "Shared video"),
      el("p", {}, state.current?.id === i.id ? state.current.step : i.error || "Waiting"), el("small", {}, i.status === "failed" ? "Failed" : i.retry_at && new Date(i.retry_at) > new Date() ? `Tries again ${when(i.retry_at)}` : `Added ${when(i.added)}`)));
    return ["Backlog", [state.paused && el("p", { class: "note wait", style: "margin:0 18px 12px" }, state.paused), ...rows].filter(Boolean), "Everything is done."];
  },
  async discoveries() {
    const rows = await api("/api/discoveries");
    return ["Discoveries", rows.map((d) => el("a", { class: "row", href: `#/discoveries/${d.id}`, "data-id": d.id }, el("b", {}, d.name), tag(d.decision, DECISION[d.decision]), el("p", {}, d.description),
      el("small", {}, [d.category, d.videos > 1 && `${d.videos} videos`].filter(Boolean).join(" · ")))), "Projects, tools and ideas found in your videos appear here."];
  },
  async search(_, query) {
    const text = query.get("q") || "", rows = await api(`/api/search?q=${encodeURIComponent(text)}`), q = encodeURIComponent(text);
    const marked = (s) => s.split(/(‹[^›]*›)/).map((p) => p.startsWith("‹") ? el("mark", {}, p.slice(1, -1)) : p);
    return [`“${text}”`, rows.map((r) => el("a", { class: "row", href: `#/search/${r.kind}/${r.ref}?q=${q}`, "data-id": `${r.kind}${r.ref}` }, el("b", {}, r.title), el("p", {}, ...marked(r.snippet)), el("small", {}, r.item_kind === "post" && "Post" || r.kind === "item" && "Video" || "Discovery"))), "Nothing found."];
  },
  async usage() {
    const found = await api("/api/usage"), kind = { youtube: "YouTube", file: "Video file", post: "Post" };
    usageData = found;
    return ["Usage", found.items.map((i) => el("a", { class: "row", href: `#/${i.status === "done" ? (i.skipped ? "skipped" : "all") : "backlog"}/${i.id}` }, el("b", {}, i.title || i.url?.replace("https://www.", "") || "Shared video"),
      el("p", {}, `${kilo(i.usage.in - (i.usage.cached || 0))} read, ${kilo(i.usage.out)} written${i.usage.cached ? `, ${kilo(i.usage.cached)} re-read` : ""}`),
      el("small", {}, [kind[i.kind] || "Reel", i.status === "done" ? day(i.at) : i.status === "failed" ? "failed" : "not finished", `${i.usage.calls} ${i.usage.calls === 1 ? "answer" : "answers"}`].join(" · ")))), "Nothing has been researched yet."];
  },
  async phone() { return ["Phone", [], ""]; },
};

async function draw(refresh = false) {
  const { parts, query } = route();
  const view = SHOWS[parts[0]] ? parts[0] : "all";
  if (!state) state = await api("/api/state");
  drawNav();
  const [title, rows, empty] = await SHOWS[view](parts[1], query);
  const chosen = view === "folder" ? parts[2] : view === "search" ? parts[1] && parts[1] + parts[2] : parts[1];
  const top = list.scrollTop;
  list.replaceChildren(el("h1", {}, title), ...rows, !rows.length && empty ? el("p", { class: "none" }, empty) : "");
  if (refresh) list.scrollTop = top; else if (shown.split("|")[0] !== base()) list.scrollTop = 0;
  $(`[data-id="${CSS.escape(chosen || "")}"]`, list)?.setAttribute("aria-current", "true");
  const key = `${base()}|${chosen || ""}`;
  main.classList.toggle("reading", Boolean(chosen) || view === "phone" || view === "usage");
  if (refresh && key === shown && view !== "backlog" && view !== "usage") return;
  const keep = refresh ? detail.scrollTop : 0;
  if (view === "phone") await drawPhone();
  else if (view === "usage") drawUsage(usageData);
  else if (!chosen) detail.replaceChildren(el("p", { class: "none" }, rows.length ? "Choose something from the list." : ""));
  else if (view === "discoveries" || parts[1] === "discovery") drawDiscovery(await api(`/api/discoveries/${view === "search" ? parts[2] : chosen}`));
  else drawItem(await api(`/api/items/${view === "folder" || view === "search" ? parts[2] : chosen}`));
  detail.scrollTop = keep;
  shown = key;
}
const safeDraw = (refresh) => draw(refresh).catch((error) => detail.replaceChildren(el("p", { class: "note bad" }, error.message === "Failed to fetch" ? "The program is not running. Start it with start.cmd." : error.message)));

// ---------------------------------------------------------------- one item

const act = (path, body, after) => async (event) => {
  event.target.disabled = true;
  try { const result = await api(path, body || {}); await tick(); after ? after(result) : safeDraw(false); }
  catch (error) { alertNote(error.message); }
  finally { event.target.disabled = false; }
};
const alertNote = (text) => detail.prepend(el("p", { class: "note bad", role: "alert" }, text));

function points(rows, itemKind) {
  const timed = rows.some((p) => p.t !== undefined);
  return el("ul", { class: timed ? "points" : "points untimed" }, rows.map((p) => el("li", {}, timed && el("time", {}, moment(itemKind, p.t)), el("i", { class: p.label }, LABEL[p.label] || p.label), el("span", {}, ...inline(p.text), p.source && " ", p.source && link(p.source, "source")))));
}

function findings(d, own) {
  const facts = d.repo_facts || {};
  const rows = [["Site", d.official_url && link(d.official_url)],
    ["Repository", d.repo_url && el("span", {}, link(d.repo_url), facts.name ? ` ${facts.stars.toLocaleString()} stars, last updated ${facts.updated}, licence ${facts.licence}${facts.archived ? ", archived" : ""}` : "")],
    ["Price", d.pricing]].filter(([, v]) => v);
  return [
    d.warning ? el("p", { class: "note bad" }, el("strong", {}, "Warning. "), d.warning) : null,
    el("p", {}, tag(d.decision, DECISION[d.decision]), " ", d.decision_reason),
    el("p", {}, d.description),
    rows.length && el("dl", {}, rows.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, ...(typeof v === "string" ? inline(v) : [v]))])),
    d.deeper ? el("dl", {}, [["Danger", d.deeper.danger], ["Tested by others", d.deeper.proof], ["Simpler way", d.deeper.simpler]].filter(([, v]) => v)
      .flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, ...inline(v))]),
      ...(d.deeper.sources.length ? [el("dt", {}, "Read for this"), el("dd", {}, ...d.deeper.sources.flatMap((u, i) => [i ? ", " : "", link(u)]))] : [])) : null,
    d.findings?.length ? points(d.findings.slice(0, 2)) : null,
    d.researched && d.identification !== "verified" ? el("p", { class: "meta", style: "margin-top:14px" }, tag(d.identification, { possible: "Possible match", unknown: "Not identified" }[d.identification]), " ", d.identification_reason) : null,
  ].filter(Boolean);
}

function drawItem(item) {
  const done = item.status === "done";
  const original = item.url ? link(item.url, item.kind === "youtube" ? "Open on YouTube" : "Open on Instagram") : "Shared video file";
  const head = [el("h1", {}, item.title || item.url || "Shared video"), el("p", { class: "meta" }, [item.author, item.duration && clock(item.duration), done ? day(item.finished) : `added ${when(item.added)}`].filter(Boolean).join(" · "), " · ", original)];
  if (!done) {
    const working = state.current?.id === item.id;
    detail.replaceChildren(...head, el("p", { class: `note ${item.status === "failed" ? "bad" : item.error && !working ? "wait" : ""}` }, working ? state.current.step : item.error || "Waiting for its turn."),
      working ? "" : el("div", { class: "actions" }, el("button", { onclick: act(`/api/items/${item.id}/retry`) }, "Try now"), el("button", { onclick: act(`/api/items/${item.id}/remove`, {}, () => { location.hash = "#/backlog"; }) }, "Remove")));
    return;
  }
  const folders = [...new Set([item.category, ...state.categories.map((c) => c.name), "AI projects", "Business ideas", "Trading", "Skipped"])];
  const current = item.skipped ? "Skipped" : item.category;
  const move = el("select", { "aria-label": "Folder", onchange: async (e) => {
    let to = e.target.value;
    if (to === "\n") { const box = el("input", { placeholder: "New folder, then Enter", "aria-label": "New folder" }); box.addEventListener("keydown", (k) => { if (k.key === "Enter" && box.value.trim()) send(box.value.trim()); }); e.target.replaceWith(box); box.focus(); return; }
    send(to);
  } }, ...folders.map((f) => { const o = el("option", { value: f }, f); o.selected = f === current; return o; }), el("option", { value: "\n" }, "New folder…"));
  const send = async (to) => { try { const moved = await api(`/api/items/${item.id}/move`, { category: to }); await tick(); shown = ""; location.hash = moved.skipped ? `#/skipped/${item.id}` : `#/folder/${encodeURIComponent(moved.category)}/${item.id}`; } catch (error) { alertNote(error.message); } };
  const use = item.usage || {}, noun = item.kind === "post" && "post" || "video";
  detail.replaceChildren(...head,
    el("div", { class: "actions" }, move, el("button", { onclick: act(`/api/items/${item.id}/open`, {}, () => {}) }, "Open folder"),
      item.url ? el("button", { title: `Reads the ${noun} again and replaces this result. This uses Claude.`, onclick: act(`/api/items/${item.id}/again`, {}, () => { location.hash = `#/backlog/${item.id}`; }) }, "Analyse again") : ""),
    item.skipped ? el("p", { class: "note" }, el("strong", {}, "Skipped. "), item.reason) : "",
    item.repeat ? el("p", { class: "note" }, `You already had everything in this ${noun}, so it was not researched again.`) : "",
    item.notes?.length ? el("p", { class: "note wait" }, item.notes.join(" ")) : "",
    ...markdown(item.summary),
    item.frames?.length ? el("div", { class: "frames" }, item.frames.map((f) => el("button", { title: f.why, onclick: () => view(item.id, item.kind, f) }, el("img", { src: `/frames/${item.id}/${encodeURIComponent(f.file)}`, alt: f.why, loading: "lazy" }), moment(item.kind, f.t)))) : "",
    ...(item.discoveries.length ? [el("h2", {}, "Discoveries"), ...item.discoveries.map((d) => el("section", { class: "find" }, el("h3", {}, el("a", { href: `#/discoveries/${d.id}` }, d.name)), ...findings(d, true)))] : []),
    ...(item.points?.length ? [el("h2", {}, "Key statements"), points(item.points, item.kind)] : []),
    item.caption ? el("details", {}, el("summary", {}, "From the caption"), el("p", { style: "white-space:pre-wrap" }, item.caption)) : "",
    el("p", { class: "tags" }, [item.tags.map((t) => `#${t.replace(/\s+/g, "-")}`).join(" "), use.calls && `Claude read ${kilo(use.in - (use.cached || 0))} and wrote ${kilo(use.out)} tokens`, item.shared > 1 && `shared ${item.shared} times`].filter(Boolean).join(" · ")));
}

function drawDiscovery(d) {
  detail.replaceChildren(el("h1", {}, d.name), el("p", { class: "meta" }, [d.kind, d.category, `found ${day(d.added)}`].filter(Boolean).join(" · ")), ...findings(d, false),
    el("h2", {}, d.items.length === 1 ? "Video" : "Videos"), el("ul", {}, d.items.map((i) => el("li", {}, el("a", { href: `#/${i.skipped ? "skipped" : "all"}/${i.id}` }, i.title), i.new_info ? `: ${i.new_info}` : ""))),
    ...(d.related.length ? [el("h2", {}, "Related"), el("ul", {}, d.related.map((r) => el("li", {}, el("a", { href: `#/discoveries/${r.id}` }, r.name), `: ${r.description}`)))] : []),
    ...(d.sources.length ? [el("h2", {}, "Sources"), el("ul", {}, d.sources.map((s) => el("li", {}, link(s.url), { ok: "", missing: " (does not exist)", unconfirmed: " (could not be checked automatically)", unreachable: " (did not answer)" }[s.status] || "")))] : []));
}

const kilo = (n) => n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1000 ? `${Math.round(n / 1000)}k` : String(Math.round(n || 0));
const STEP = { moments: "Choosing moments", understand: "Understanding", look: "Looking at pictures", compare: "Comparing with your library", research: "Research" };

function table(head, rows) {
  return el("div", { class: "scroll" }, el("table", {}, el("thead", {}, el("tr", {}, head.map((h) => el("th", { scope: "col" }, h)))), el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el(i ? "td" : "th", i ? {} : { scope: "row" }, String(c))))))));
}

function drawUsage({ limits, items }) {
  const NAMES = { "Current session": "5-hour limit", "Current week (all models)": "Weekly limit" };
  const midnight = new Date(); midnight.setHours(0, 0, 0, 0);
  const since = (days) => items.filter((i) => new Date(i.at) >= midnight - days * 864e5);
  const sum = (rows) => rows.reduce((t, i) => ({ n: t.n + 1, fresh: t.fresh + i.usage.in - (i.usage.cached || 0), cached: t.cached + (i.usage.cached || 0), out: t.out + i.usage.out }), { n: 0, fresh: 0, cached: 0, out: 0 });
  const line = (name, rows, per) => { const t = sum(rows), d = per ? t.n || 1 : 1; return [name, t.n, kilo(t.fresh / d), kilo(t.cached / d), kilo(t.out / d)]; };
  const done = items.filter((i) => i.status === "done"), reels = done.filter((i) => i.kind !== "youtube" && i.kind !== "post"), posts = done.filter((i) => i.kind === "post"), tubes = done.filter((i) => i.kind === "youtube");
  const steps = {};
  for (const i of since(29)) for (const [name, s] of Object.entries(i.usage.steps || {})) { const t = steps[name] ||= { n: 0, fresh: 0, cached: 0, out: 0 }; t.n++; t.fresh += s.in - (s.cached || 0); t.cached += s.cached || 0; t.out += s.out; }
  const known = done.filter((i) => i.usage.limits?.five_hour), rise = known.length ? known.reduce((t, i) => t + i.usage.limits.five_hour.to - i.usage.limits.five_hour.from, 0) / known.length * 100 : null;
  detail.replaceChildren(el("h1", {}, "Usage"),
    ...(limits.length ? limits.map((l) => el("div", { class: "limit" }, el("b", {}, NAMES[l.name] || l.name.replace(/^Current /, "")), el("meter", { min: 0, max: 100, low: 60, high: 85, optimum: 0, value: l.used, "aria-label": `${l.used}% used` }), el("span", {}, `${l.used}% used`), l.resets ? el("small", {}, `resets ${l.resets}`) : "")) : [el("p", { class: "note wait" }, "Claude Code did not say how full your limits are right now.")]),
    el("p", { class: "meta" }, "These limits cover everything you do with Claude, not only this program."),
    rise === null ? "" : el("p", {}, `Estimate: while a video was being processed, the 5-hour limit rose by ${rise < 0.95 ? "less than 1" : `about ${Math.round(rise)}`} percentage point${rise >= 1.5 ? "s" : ""} on average (${known.length} ${known.length === 1 ? "video" : "videos"}). Anything else you did with Claude at that moment is included, so the program itself used at most this.`),
    el("h2", {}, "This program, in tokens"), table(["", "Videos", "Read", "Re-read", "Written"], [line("Today", since(0)), line("Last 7 days", since(6)), line("Last 30 days", since(29)), line("All", items)]),
    el("p", { class: "meta" }, "Written tokens weigh the most and re-read ones the least. For videos from before this page existed, re-read tokens are counted under Read."),
    el("h2", {}, "Average per finished video"), table(["", "Videos", "Read", "Re-read", "Written"], [reels.length && line("Reel", reels, true), posts.length && line("Post", posts, true), tubes.length && line("YouTube", tubes, true)].filter(Boolean)),
    el("h2", {}, "Where it goes, last 30 days"), table(["", "Videos", "Read", "Re-read", "Written"], Object.entries(steps).sort((a, b) => b[1].out - a[1].out).map(([name, s]) => [STEP[name] || name, s.n, kilo(s.fresh), kilo(s.cached), kilo(s.out)])));
}

async function drawPhone() {
  const pair = await api("/api/pairing");
  if (!pair.ready) return detail.replaceChildren(el("h1", {}, "Connect your phone"), el("p", { class: "note wait" }, "The phone connection is not set up yet. Run setup.cmd in the program folder and follow what it says."));
  const code = el("div", { id: "qr" });
  code.append(new DOMParser().parseFromString(pair.qr, "image/svg+xml").documentElement);
  detail.replaceChildren(el("h1", {}, "Connect your phone"), el("p", {}, "Turn on Tailscale on your phone, then scan this with the camera. The page that opens installs the app and connects it."), code,
    el("p", {}, "Afterwards, tap Share in Instagram or YouTube and choose Reel Researcher. When this PC is off, the phone keeps your links and sends them later."),
    el("p", { class: "meta" }, `Address: ${pair.address}. Keep the code private, because it lets a device in your Tailscale network add links.`));
}

function view(id, kind, frame) {
  const box = $("#viewer");
  $("img", box).src = `/frames/${id}/${encodeURIComponent(frame.file)}`;
  $("p", box).textContent = `${moment(kind, frame.t)} · ${frame.why}`;
  box.showModal();
}
$("#viewer").addEventListener("click", (e) => e.currentTarget.close());

// ---------------------------------------------------------------- forms and updates

$("#search").addEventListener("submit", (e) => { e.preventDefault(); const q = new FormData(e.target).get("q").trim(); location.hash = q ? `#/search?q=${encodeURIComponent(q)}` : "#/all"; });
$("#add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const box = $("#link"), note = $("#added");
  if (!box.value.trim()) return;
  try {
    const { items } = await api("/api/add", { text: box.value });
    const fresh = items.filter((i) => i.new).length;
    note.textContent = fresh === items.length ? (fresh > 1 ? `Added ${fresh} links.` : "Added to the backlog.") : fresh ? `Added ${fresh}. You already had ${items.length - fresh}.` : "You already have this one.";
    box.value = "";
    await tick();
  } catch (error) { note.textContent = error.message; }
});

let last = "";
async function tick() {
  try {
    const next = await api("/api/state"), key = JSON.stringify({ ...next, current: next.current && [next.current.id, next.current.step] });
    state = next;
    if (key !== last) { last = key; if (!document.activeElement?.closest("#detail .actions")) await safeDraw(true); else drawNav(); }
  } catch { /* the program may be restarting */ }
}
addEventListener("hashchange", () => safeDraw(false));
setInterval(() => { if (!document.hidden) tick(); }, 3000);
await safeDraw(false);
