"use strict";
// Catalog text is untrusted: it only ever reaches the page as text nodes.

const view = document.getElementById("view");
const notice = document.getElementById("notice");
let token = sessionStorage.getItem("openshelf-token");
let timer = null;
let generation = 0;

function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (value !== false && value != null) node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const link = (href, text) => el("a", { href }, text);
const external = (url) =>
  /^https?:\/\//i.test(url) ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, url) : url;
const count = (n) => Number(n || 0).toLocaleString("en");

function table(headings, rows, empty) {
  if (!rows.length) return el("p", { class: "muted" }, empty || "Nothing here yet.");
  return el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, headings.map((h) => el("th", {}, h)))),
    el("tbody", {}, rows.map((cells) => el("tr", {}, cells.map((c) => el("td", {}, c)))))));
}

function say(message) {
  notice.textContent = message || "";
  notice.hidden = !message;
}

async function api(path, body) {
  const options = { headers: { Authorization: "Bearer " + token } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) { signOut("That token was not accepted."); throw new Error("signed out"); }
  if (!response.ok) throw new Error(data.error || "request failed: " + response.status);
  return data;
}

function action(label, run) {
  return el("button", { type: "button", onclick: async (event) => {
    event.target.disabled = true;
    say("");
    try { await run(); } catch (error) { say(error.message); }
    event.target.disabled = false;
  } }, label);
}

function form(fields, label, submit) {
  const inputs = {};
  const node = el("form", { onsubmit: async (event) => {
    event.preventDefault();
    const values = {};
    for (const [name, input] of Object.entries(inputs)) {
      const value = input.type === "checkbox" ? input.checked : input.value.trim();
      if (value !== "" && value !== false) values[name] = input.type === "number" ? Number(value) : value;
    }
    say("");
    try { await submit(values); } catch (error) { say(error.message); }
  } });
  for (const field of fields) {
    inputs[field.name] = el("input", { name: field.name, type: field.type || "text",
      value: field.value, placeholder: field.placeholder });
    node.append(el("label", {}, field.label, inputs[field.name]));
  }
  node.append(el("button", { type: "submit" }, label));
  return node;
}

function progressCell(job) {
  if (job.total) return el("span", {}, el("progress", { max: job.total, value: Math.min(job.done, job.total) }),
    " " + Math.min(100, (100 * job.done) / job.total).toFixed(1) + "%");
  return job.current_record ? count(job.current_record) + " records" : "";
}

function jobControls(job, refresh) {
  const act = (name) => action(name, async () => { await api(`/jobs/${job.id}/${name}`, {}); await refresh(); });
  if (["QUEUED", "RUNNING", "VERIFYING"].includes(job.status)) return [act("pause"), act("cancel")];
  if (["PENDING", "PAUSED", "FAILED", "WAITING_FOR_RESOURCE"].includes(job.status)) return [act("resume"), act("cancel")];
  return "";
}

const jobTable = (jobs, refresh) => table(
  ["Job", "Type", "Catalog", "Status", "Stage", "Progress", "Records", ""],
  jobs.map((j) => [link("#jobs/" + j.id, "#" + j.id), j.type, j.source_id || "", j.status, j.stage || "",
    progressCell(j), count(j.current_record), jobControls(j, refresh)]),
  "No jobs.");

const card = (label, value) => el("div", { class: "card" }, label, el("b", {}, value));

const pages = {
  async dashboard(draw, refresh) {
    const s = await api("/status");
    draw(el("h1", {}, "Dashboard"),
      el("div", { class: "cards" }, card("Documents", count(s.documents)), card("Source records", count(s.source_records)),
        card("Possible duplicates", count(s.pending_duplicates)), card("Database", `${s.database_gb} GB`),
        card("Archives", `${s.archives_gb} GB`), card("Free disk", `${s.free_disk_gb} GB`)),
      s.below_reserve ? el("p", {}, "Warning: free disk is below the reserve.") : null,
      el("h2", {}, "Unfinished jobs"), jobTable(s.active_jobs, refresh));
    return true;
  },

  async search(draw, refresh, id, params) {
    const names = [["q", "Words"], ["title", "Title"], ["author", "Author"], ["isbn", "ISBN"], ["doi", "DOI"],
      ["year", "Year"], ["language", "Language"], ["source", "Catalog"]];
    const fields = names.map(([name, label]) => ({ name, label, value: params.get(name) || "" }));
    const search = form(fields, "Search", async (values) => {
      const next = "#search?" + new URLSearchParams(values);
      if (next === location.hash) await refresh(); else location.hash = next;
    });
    if (![...params.keys()].length) { draw(el("h1", {}, "Search"), search); return false; }
    draw(el("h1", {}, "Search"), search, el("p", { class: "muted" }, "Searching the local catalog…"));
    const offset = Number(params.get("offset") || 0);
    const query = new URLSearchParams(params);
    query.set("limit", "20");
    let found;
    try { found = await api("/search?" + query); }
    catch (error) { draw(el("h1", {}, "Search"), search); throw error; }
    const page = (start, label) => {
      const next = new URLSearchParams(params);
      next.set("offset", start);
      return link("#search?" + next, label);
    };
    draw(el("h1", {}, "Search"), search, el("p", {}, `${count(found.total)} results`),
      found.results.map((r) => el("div", { class: "result" },
        link("#documents/" + r.id, r.title),
        el("div", { class: "muted" }, [r.authors_text, r.year, r.language, r.doc_type, r.sources.join(", ")]
          .filter(Boolean).join(" · ")),
        r.links.map((l) => el("div", {}, el("span", { class: "tag" }, l.access), " ", external(l.url))))),
      el("p", {}, offset > 0 ? page(Math.max(0, offset - 20), "← Previous") : null, " ",
        offset + 20 < found.total ? page(offset + 20, "Next →") : null));
    return false;
  },

  async documents(draw, refresh, id) {
    const d = await api("/documents/" + id);
    const rows = [["Authors", d.authors_text], ["Year", d.year], ["Language", d.language], ["Type", d.doc_type],
      ["Publisher", d.publisher], ["Journal", d.journal], ["Edition", d.edition], ["Identifiers", d.identifiers.join(", ")]];
    draw(el("h1", {}, d.title), table(["Field", "Value"], rows.filter((r) => r[1])),
      d.abstract ? el("p", {}, d.abstract) : null,
      el("h2", {}, "Where to find it"),
      d.records.some((r) => r.peer) ? el("p", {}, "Some records came from " +
        [...new Set(d.records.map((r) => r.peer).filter(Boolean))].join(", ") + ". ",
        action("Report as spam", async () => {
          await api(`/documents/${d.id}/report`, {});
          location.hash = "#friends";
        })) : null,
      d.links.length ? d.links.map((l) => el("p", {}, el("span", { class: "tag" }, l.access), " ", external(l.url)))
        : el("p", { class: "muted" }, "No known legitimate source."),
      el("h2", {}, "Catalog records"),
      d.records.map((r) => el("details", {}, el("summary", {}, `${r.source}: ${r.external_id}` + (r.peer ? ` (from ${r.peer})` : "")),
        el("pre", {}, JSON.stringify(r.original, null, 2)))),
      el("h2", {}, "Other editions"),
      table(["Title", "Year", "Language", "Edition"],
        d.related_editions.map((e) => [link("#documents/" + e.id, e.title), e.year || "", e.language || "", e.edition || ""]),
        "None known."));
    return false;
  },

  async catalogs(draw, refresh, id) {
    if (!id) {
      const { catalogs } = await api("/catalogs");
      draw(el("h1", {}, "Catalogs"), table(["Catalog", "Records", "Datasets", "Latest status", "Last import"],
        catalogs.map((c) => [link("#catalogs/" + c.id, c.display_name), count(c.records), c.datasets,
          c.status || "", c.last_sync || ""])));
      return false;
    }
    const c = await api("/catalogs/" + encodeURIComponent(id));
    const started = () => { location.hash = "#jobs"; };
    const labels = { since: "Since (YYYY-MM-DD or last)", until: "Until", set: "OAI set", filter: "Filter or query",
      max_files: "Max files" };
    const fetchFields = c.fetch_options && c.fetch_options.map((name) =>
      ({ name, label: labels[name], type: name === "max_files" ? "number" : "text" }));
    if (fetchFields) fetchFields.push({ name: "import", label: "Import after", type: "checkbox" });
    draw(el("h1", {}, c.display_name), el("p", {}, c.description), el("p", { class: "muted" }, c.usage_notes || ""),
      el("p", {}, external(c.url || "")),
      el("h2", {}, "Fetch metadata"),
      fetchFields ? form(fetchFields, "Fetch", async (values) => { await api(`/catalogs/${c.id}/fetch`, values); started(); })
        : el("p", { class: "muted" }, "No fetching from here: place your file in the archive folder and register it."),
      el("h2", {}, "Register a file from the archive folder"),
      form([{ name: "file", label: "File name", placeholder: "export.jsonl.gz" }, { name: "version", label: "Version" }],
        "Register", async (values) => { await api("/catalogs", { source: c.id, ...values }); await refresh(); }),
      el("h2", {}, "Datasets"),
      table(["ID", "Name", "Version", "Status", "Size (bytes)", "Records", ""],
        c.dataset_list.map((d) => [d.id, d.name, d.version, d.status, d.size_bytes == null ? "" : count(d.size_bytes),
          d.record_count == null ? "" : count(d.record_count),
          d.path ? action("import", async () => { await api(`/catalogs/${c.id}/import`, { dataset: d.id }); started(); }) : ""])));
    return false;
  },

  async jobs(draw, refresh, id) {
    if (!id) {
      const { jobs } = await api("/jobs?limit=100");
      draw(el("h1", {}, "Jobs"), jobTable(jobs, refresh));
      return true;
    }
    const [job, errors] = await Promise.all([api("/jobs/" + id), api(`/jobs/${id}/errors`)]);
    const keys = ["type", "source_id", "status", "stage", "message", "current_record", "imported", "updated",
      "skipped", "errors", "speed", "eta_seconds", "elapsed_seconds", "started_at", "updated_at", "finished_at"];
    draw(el("h1", {}, "Job #" + job.id), el("p", {}, progressCell(job), " ", jobControls(job, refresh)),
      table(["Field", "Value"], keys.filter((k) => job[k] !== null && job[k] !== "")
        .map((k) => [k.replaceAll("_", " "), typeof job[k] === "number" ? count(Math.round(job[k])) : job[k]])),
      el("h2", {}, "Record errors"),
      table(["Record", "Category", "Description"],
        errors.errors.map((e) => [e.record_number, e.category, e.description]), "No errors."));
    return !["COMPLETED", "CANCELLED"].includes(job.status);
  },

  async duplicates(draw, refresh) {
    const { candidates } = await api("/duplicates");
    const decide = (c, name) => action(name, async () => { await api(`/duplicates/${c.id}/${name}`, {}); await refresh(); });
    draw(el("h1", {}, "Possible duplicates"), table(["First", "Second", "Why", ""],
      candidates.map((c) => [link("#documents/" + c.document_a, c.title_a), link("#documents/" + c.document_b, c.title_b),
        c.reason, [decide(c, "merge"), decide(c, "reject")]]), "Nothing to review."));
    return false;
  },

  async friends(draw, refresh) {
    const [{ peers, public_key }, { held }, { jobs }] = await Promise.all(
      [api("/peers"), api("/quarantine"), api("/jobs?limit=100")]);
    const post = (label, path) => action(label, async () => { await api(path, {}); await refresh(); });
    draw(el("h1", {}, "Friends"),
      el("p", {}, "Your public key, to give to friends: ", el("code", {}, public_key)),
      el("p", {}, post("Publish my new records", "/publish")),
      table(["Friend", "Standing", "Score", "Records", "Held", "Last sync", ""],
        peers.map((p) => [p.name, p.level, p.score, count(p.records), count(p.held), p.last_sync || "never",
          [post("sync", `/peers/${p.id}/sync`), p.level === "blocked"
            ? post("unblock", `/peers/${p.id}/unblock`) : post("block", `/peers/${p.id}/block`)]]),
        "No friends yet. Add one with: openshelf peer add"),
      el("h2", {}, "Held for review"),
      table(["From", "Title", "Why", ""], held.map((h) => [h.peer, h.record.title, h.reason,
        [post("accept", `/quarantine/${h.id}/accept`), post("reject", `/quarantine/${h.id}/reject`)]]),
        "Nothing held."),
      el("h2", {}, "Sharing jobs"),
      jobTable(jobs.filter((j) => ["publish", "sync"].includes(j.type)).slice(0, 10), refresh));
    return true; // a job just requested may not have started yet
  },

  async system(draw, refresh) {
    const [s, { jobs }] = await Promise.all([api("/status"), api("/jobs?limit=100")]);
    const start = (name) => action(name === "backup" ? "Back up now" : "Check integrity",
      async () => { await api("/database/" + name, {}); await refresh(); });
    draw(el("h1", {}, "System"),
      table(["Measure", "Used", "Limit"], [
        ["Database", `${s.database_gb} GB`, `${s.max_database_gb} GB`],
        ["Archives", `${s.archives_gb} GB`, `${s.max_archives_gb} GB`],
        ["Free disk", `${s.free_disk_gb} GB`, `keep ${s.reserve_gb} GB`]]),
      el("h2", {}, "Database maintenance"), el("p", {}, start("backup"), " ", start("check")),
      jobTable(jobs.filter((j) => ["backup", "check"].includes(j.type)).slice(0, 10), refresh),
      table(["Job", "Result"], jobs.filter((j) => ["backup", "check"].includes(j.type) && j.message).slice(0, 10)
        .map((j) => ["#" + j.id, j.message]), "No results yet."));
    return true;
  },
};

async function render() {
  clearTimeout(timer);
  const current = ++generation;
  if (!token) return signIn();
  document.getElementById("nav").hidden = false;
  const [path, query] = location.hash.slice(1).split("?");
  const [name, id] = (path || "dashboard").split("/");
  for (const a of document.querySelectorAll("nav a")) {
    if (a.hash === "#" + name) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  // A slow reply must not overwrite a page the user has since left.
  // Polling redraws only on a change, so keyboard focus and selections stay put.
  const draw = (...nodes) => {
    if (current !== generation) return;
    const next = nodes.flat().filter(Boolean);
    const same = next.length === view.childNodes.length && next.every((n, i) => n.isEqualNode(view.childNodes[i]));
    if (!same) view.replaceChildren(...next);
  };
  const page = Object.hasOwn(pages, name) ? pages[name] : pages.dashboard;
  try {
    const poll = await page(draw, render, id, new URLSearchParams(query));
    if (poll && current === generation) timer = setTimeout(render, 3000);
  } catch (error) {
    if (current === generation) say(error.message);
  }
}

function signIn() {
  document.getElementById("nav").hidden = true;
  const input = el("input", { type: "password", autocomplete: "current-password", size: 48 });
  view.replaceChildren(el("h1", {}, "Sign in"),
    el("p", {}, "Paste the access token printed by ", el("code", {}, "openshelf api token"), "."),
    el("form", { onsubmit: (event) => {
      event.preventDefault();
      token = input.value.trim();
      sessionStorage.setItem("openshelf-token", token);
      say("");
      render();
    } }, el("label", {}, "Token", input), el("button", { type: "submit" }, "Sign in")));
}

function signOut(message) {
  token = null;
  sessionStorage.removeItem("openshelf-token");
  clearTimeout(timer);
  generation++;
  say(message);
  signIn();
}

document.getElementById("logout").addEventListener("click", () => signOut(""));
window.addEventListener("hashchange", () => { say(""); render(); });
render();
