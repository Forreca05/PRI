const $ = selector => document.querySelector(selector);
const form = $("#search-form");
const input = $("#query");
const typeSelect = $("#type");
const systemSelect = $("#system");
const fromInput = $("#from");
const toInput = $("#to");
const compareBox = $("#compare");
const message = $("#message");
const resultsElement = $("#results");
const heading = $("#results-heading");
const typeCounts = $("#type-counts");
const pagination = $("#pagination");
const previous = $("#previous");
const next = $("#next");
const pageLabel = $("#page-label");
const examples = $("#examples");
const correction = $("#correction");
const pipelineNote = $("#pipeline-note");
const expansionElement = $("#expansion");
let exact = false;  // true after "search instead for …": the typed words are searched as they are

const TYPE_LABELS = { race: "Races", driver: "Drivers", team: "Teams", circuit: "Circuits" };
// Systems ranked by a neural model: they read natural language, and their pages come from a top 50
const NEURAL = ["semantic", "hybrid", "rerank"];
const REFERENCE = "boosted";  // every comparison includes it, as in the evaluation
let finalSystem = REFERENCE;  // the system chosen in the report, selected by default; from /api/systems
// name -> {label, mode, family}; filled from /api/systems (families of queries.json, one per pipeline)
const SYSTEMS = { boosted: { label: "Boosted", mode: "lexical", family: null } };
let FAMILIES = [];
let currentPage = 1;

function addText(parent, tag, text, className) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  parent.append(element);
  return element;
}

// Highlighted words arrive wrapped in two private-use characters; build <mark> nodes from them
// so that no text from the documents is ever inserted as HTML.
function addHighlighted(parent, text, [pre, post]) {
  const paragraph = document.createElement("p");
  paragraph.className = "snippet";
  text.split(pre).forEach((part, index) => {
    if (index === 0) return paragraph.append(part);
    const [marked, rest = ""] = part.split(post);
    addText(paragraph, "mark", marked);
    paragraph.append(rest);
  });
  parent.append(paragraph);
}

function familyOf(system) {
  return FAMILIES.find(family => family.key === (SYSTEMS[system] || {}).family);
}

function isNeural(system) {
  return NEURAL.includes((SYSTEMS[system] || {}).mode);
}

function metadataOf(doc) {
  const span = doc.first_season && doc.last_season
    ? (doc.first_season === doc.last_season ? String(doc.first_season) : `${doc.first_season}–${doc.last_season}`)
    : null;
  const items = {
    race: [(doc.date || "").slice(0, 10) || doc.season, doc.circuit, doc.country,
           doc.winner && `Winner: ${doc.winner.join(", ")}`,
           doc.winning_team && doc.winning_team.join(", ")],
    driver: [doc.nationality, span, doc.wins !== undefined && `${doc.wins} wins`,
             doc.championships ? `${doc.championships} titles` : null],
    team: [doc.nationality, span, doc.wins !== undefined && `${doc.wins} wins`,
           doc.championships ? `${doc.championships} titles` : null],
    circuit: [doc.locality, doc.country, span],
  }[doc.type] || [];
  return items.filter(Boolean).map(String);
}

// BM25 scores are around 10–30, cosine similarities below 1, RRF scores around 0.03
function formatScore(score) {
  const value = Number(score);
  return Math.abs(value) < 1 ? value.toFixed(3) : value.toFixed(2);
}

function renderResult(doc, { marks, rank, shared }) {
  const card = document.createElement("article");
  card.className = "result-card" + (shared ? " shared" : "");
  const top = document.createElement("div");
  top.className = "result-top";
  if (rank) addText(top, "span", String(rank).padStart(2, "0"), "rank");
  addText(top, "span", doc.type, "badge");
  if (shared) addText(top, "span", "IN ALL", "badge both");
  if (doc.score !== undefined) addText(top, "span", `SCORE ${formatScore(doc.score)}`, "score");
  card.append(top);

  const title = document.createElement("h2");
  const link = document.createElement("a");
  link.textContent = doc.title || doc.id;
  // Older Jolpica records store the link with http://; open every one over https.
  if (doc.wikipedia_url && /^https?:\/\/en\.wikipedia\.org\//.test(doc.wikipedia_url)) {
    link.href = doc.wikipedia_url.replace(/^http:/, "https:");
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  }
  title.append(link);
  card.append(title);

  const metadata = metadataOf(doc);
  if (metadata.length) {
    const row = document.createElement("div");
    row.className = "metadata";
    metadata.forEach(item => addText(row, "span", item));
    card.append(row);
  }
  if (doc.passage) {
    // Neural systems: the passage that gave the document its score (multi-vector documents)
    addText(card, "span", `BEST PASSAGE · ${doc.section.replace("_", " ")}`, "passage-label");
    addText(card, "p", doc.passage.length > 420 ? doc.passage.slice(0, 420) + "…" : doc.passage, "snippet");
  } else if (doc.snippet) addHighlighted(card, doc.snippet, marks);
  else if (doc.summary) addText(card, "p", doc.summary.slice(0, 320) + (doc.summary.length > 320 ? "…" : ""), "snippet");
  return card;
}

function currentState() {
  return {
    q: input.value.trim(),
    type: typeSelect.value,
    system: systemSelect.value,
    from: fromInput.value.trim(),
    to: toInput.value.trim(),
    compare: compareBox.checked,
    exact,
  };
}

function applyState(state) {
  input.value = state.q || "";
  typeSelect.value = TYPE_LABELS[state.type] ? state.type : "all";
  systemSelect.value = SYSTEMS[state.system] ? state.system : finalSystem;
  fromInput.value = state.from || "";
  toInput.value = state.to || "";
  compareBox.checked = Boolean(state.compare);
  exact = state.exact === "1";
  renderPipelineNote();
}

function updateUrl(state, page, push) {
  const params = new URLSearchParams();
  if (state.q) params.set("q", state.q);
  if (state.type !== "all") params.set("type", state.type);
  if (state.system !== finalSystem) params.set("system", state.system);
  if (state.from) params.set("from", state.from);
  if (state.to) params.set("to", state.to);
  if (state.compare) params.set("compare", "1");
  if (state.exact) params.set("exact", "1");
  if (page > 1) params.set("page", String(page));
  const url = params.toString() ? `?${params}` : location.pathname;
  history[push ? "pushState" : "replaceState"](null, "", url);
}

async function fetchResults(state, system, page) {
  const params = new URLSearchParams({ q: state.q, type: state.type, system, page: String(page) });
  if (state.from) params.set("from", state.from);
  if (state.to) params.set("to", state.to);
  if (state.exact) params.set("exact", "1");
  const response = await fetch(`/api/search?${params}`);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Search failed.");
  return data;
}

// The explanation of the selected system: its pipeline and what it does.
function renderPipelineNote() {
  pipelineNote.replaceChildren();
  const family = familyOf(systemSelect.value);
  pipelineNote.hidden = !family;
  if (!family) return;
  const top = document.createElement("div");
  top.className = "pipeline-top";
  addText(top, "span", family.pipeline, "pipeline-name");
  pipelineNote.append(top);
  addText(pipelineNote, "p", family.description);
  if (compareBox.checked) {
    addText(pipelineNote, "p", `Comparing: ${compareSystems(systemSelect.value).map(s => SYSTEMS[s].label).join(" · ")}`,
            "comparing");
  }
}

function renderTypeCounts(types, active, partial) {
  typeCounts.replaceChildren();
  const total = Object.values(types).reduce((sum, n) => sum + n, 0);
  [["all", "All", total], ...Object.keys(TYPE_LABELS).map(t => [t, TYPE_LABELS[t], types[t] || 0])]
    .forEach(([value, label, count]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "type-chip" + (value === active ? " active" : "");
      // With a type filter, a neural ranking says nothing about the other types: show no count for them
      const unknown = partial && value !== active;
      button.disabled = !unknown && count === 0 && value !== active;
      addText(button, "span", label);
      addText(button, "span", unknown ? "–" : count.toLocaleString(), "count");
      button.addEventListener("click", () => {
        typeSelect.value = value;
        search(1);
      });
      typeCounts.append(button);
    });
  typeCounts.hidden = false;
}

function renderCorrection(corrected, original) {
  correction.replaceChildren();
  correction.hidden = !corrected;
  if (!corrected) return;
  correction.append("Showing results for ");
  addText(correction, "strong", corrected);
  correction.append(". Search instead for ");
  const link = addText(correction, "button", original, "link");
  link.type = "button";
  link.addEventListener("click", () => {
    exact = true;
    search(1);
  });
  correction.append(".");
}

// Query reformulation and pseudo-relevance feedback: the words added to the query
function renderExpansion(data) {
  expansionElement.replaceChildren();
  expansionElement.hidden = !data.expansion;
  if (!data.expansion) return;
  const source = data.mode === "prf" ? "from the top documents of a first search" : "from the F1 thesaurus";
  addText(expansionElement, "span", `QUERY REWRITTEN ${source.toUpperCase()}`, "expansion-label");
  if (!data.expansion.length) addText(expansionElement, "span", "no term was added", "expansion-none");
  data.expansion.forEach(term => addText(expansionElement, "span", term, "expansion-term"));
}

function renderHeading(data, page, system) {
  heading.replaceChildren();
  if (!data.total) return;
  const start = (page - 1) * 10 + 1;
  const end = Math.min(page * 10, data.total);
  addText(heading, "strong", `${start}–${end}`);
  heading.append(" of ");
  addText(heading, "strong", data.total.toLocaleString());
  heading.append(" results");
  if (isNeural(system)) heading.append(` · the top ${data.ranked} of ${SYSTEMS[system].label}`);
  heading.append(needNote(data));
}

// A query of one of the information needs is searched as in the evaluation; say whether the filters match it
function needNote(data) {
  if (!data.need) return "";
  if (data.as_evaluated) return ` · ${data.need}, searched as in the evaluation`;
  const type = data.evaluated_type === "all" ? "all types" : TYPE_LABELS[data.evaluated_type].toLowerCase();
  return ` · ${data.need}: the evaluation of this setup searched ${type}, with no season filter`;
}

function renderSingle(data, page, system) {
  renderHeading(data, page, system);
  resultsElement.className = "results";
  resultsElement.style.removeProperty("--columns");
  data.results.forEach((doc, i) =>
    resultsElement.append(renderResult(doc, { marks: data.marks, rank: (page - 1) * 10 + i + 1 })));
  if (data.pages > 1) {
    pagination.hidden = false;
    previous.disabled = page <= 1;
    next.disabled = page >= data.pages;
    pageLabel.textContent = `Page ${page} of ${data.pages.toLocaleString()}`;
  }
}

// Compare mode: every variant of the family of the selected system, next to Boosted (the reference)
function compareSystems(system) {
  const family = familyOf(system);
  const names = family ? family.systems.map(s => s.name) : [system];
  return names.includes(REFERENCE) ? names : [REFERENCE, ...names];
}

function renderComparison(runs) {
  const ids = runs.map(({ data }) => new Set(data.results.map(doc => doc.id)));
  const shared = [...ids[0]].filter(id => ids.every(set => set.has(id)));
  heading.replaceChildren();
  heading.append("Top 10 of each setup · ");
  addText(heading, "strong", String(shared.length));
  heading.append(shared.length === 1 ? " document in every list" : " documents in every list");
  if (runs[0].data.need) heading.append(` · ${runs[0].data.need}, each setup with the query it was evaluated with`);
  resultsElement.className = "results compare";
  resultsElement.style.setProperty("--columns", String(runs.length));
  runs.forEach(({ system, data }) => {
    const column = document.createElement("div");
    column.className = "compare-column";
    const title = addText(column, "h3", SYSTEMS[system].label);
    addText(title, "span", `${data.total.toLocaleString()} found`, "found");
    if (data.expansion && data.expansion.length) addText(column, "p", `+ ${data.expansion.join(" ")}`, "column-expansion");
    if (!data.results.length) addText(column, "p", "No matching documents.", "message");
    data.results.forEach((doc, i) => column.append(renderResult(doc, {
      marks: data.marks, rank: i + 1, shared: shared.includes(doc.id),
    })));
    resultsElement.append(column);
  });
}

function waitingMessage(systems) {
  const modes = systems.map(s => (SYSTEMS[s] || {}).mode);
  if (modes.includes("rerank")) return "Re-ranking with the cross-encoder… (the first search loads the model)";
  if (modes.some(m => NEURAL.includes(m))) return "Encoding the query and finding the nearest passages… (the first search loads the model)";
  if (modes.includes("prf")) return "Running a first search and expanding the query…";
  return "Searching the archive…";
}

async function search(page = 1, { push = true } = {}) {
  const state = currentState();
  if (!state.q) {
    input.focus();
    return;
  }
  currentPage = page;
  updateUrl(state, page, push);
  renderPipelineNote();
  examples.hidden = true;
  correction.hidden = true;
  expansionElement.hidden = true;
  resultsElement.replaceChildren();
  heading.replaceChildren();
  pagination.hidden = true;
  message.className = "message";
  const systems = state.compare ? compareSystems(state.system) : [state.system];
  message.textContent = waitingMessage(systems);

  try {
    if (state.compare) {
      const runs = await Promise.all(systems.map(async system =>
        ({ system, data: await fetchResults(state, system, 1) })));
      if (currentState().q !== state.q) return;  // a newer search started meanwhile
      const main = runs.find(run => run.system === state.system).data;
      renderCorrection(main.corrected, state.q);
      renderTypeCounts(main.types, state.type, main.types_partial);
      message.textContent = runs.some(r => r.data.total) ? "" : "No matching documents. Try different keywords.";
      if (runs.some(r => r.data.total)) renderComparison(runs);
    } else {
      const data = await fetchResults(state, state.system, page);
      renderCorrection(data.corrected, state.q);
      renderExpansion(data);
      renderTypeCounts(data.types, state.type, data.types_partial);
      message.textContent = data.total ? "" : "No matching documents. Try different keywords or broaden the filters.";
      renderSingle(data, page, state.system);
    }
  } catch (error) {
    typeCounts.hidden = true;
    message.className = "message error";
    message.textContent = error.message;
  }
}

async function loadSystems() {
  try {
    const response = await fetch("/api/systems");
    const data = await response.json();
    FAMILIES = data.families;
    finalSystem = data.final;
    systemSelect.replaceChildren();
    FAMILIES.forEach(family => {
      const group = document.createElement("optgroup");
      group.label = family.pipeline;
      family.systems.forEach(system => {
        SYSTEMS[system.name] = { label: system.label, mode: system.mode, family: family.key };
        const option = addText(group, "option", system.label + (system.name === finalSystem ? " · final" : ""));
        option.value = system.name;
      });
      systemSelect.append(group);
    });
    systemSelect.value = finalSystem;
  } catch {
    // keep the single Boosted option of the page
  }
}

async function loadExamples() {
  try {
    const response = await fetch("/api/needs");
    const { needs } = await response.json();
    needs.forEach(need => {
      const button = document.createElement("button");
      button.type = "button";
      button.title = `Keywords: ${need.q}\nNatural language: ${need.q_nl}`;
      addText(button, "span", need.id, "need-id");
      button.append(" " + need.need);
      button.addEventListener("click", () => {
        // Neural systems were evaluated with the natural-language query, the others with the keywords
        input.value = isNeural(systemSelect.value) ? need.q_nl : need.q;
        typeSelect.value = need.type;
        exact = false;
        search(1);
      });
      examples.append(button);
    });
    examples.hidden = Boolean(new URLSearchParams(location.search).get("q"));
  } catch {
    examples.hidden = true;
  }
}

function loadFromUrl() {
  const params = new URLSearchParams(location.search);
  applyState(Object.fromEntries(params));
  if (params.get("q")) return search(Number(params.get("page")) || 1, { push: false });
  [resultsElement, heading, expansionElement].forEach(el => el.replaceChildren());
  typeCounts.hidden = pagination.hidden = correction.hidden = expansionElement.hidden = true;
  examples.hidden = examples.children.length <= 1;
  message.className = "message";
  message.textContent = "Search the archive to explore more than 2,000 F1 documents.";
}

form.addEventListener("submit", event => {
  event.preventDefault();
  exact = false;
  search(1);
});
input.addEventListener("input", () => { exact = false; });
systemSelect.addEventListener("change", () => {
  renderPipelineNote();
  if (input.value.trim()) search(1);
});
typeSelect.addEventListener("change", () => input.value.trim() && search(1));
[fromInput, toInput].forEach(el => el.addEventListener("change", () => input.value.trim() && search(1)));
compareBox.addEventListener("change", () => {
  renderPipelineNote();
  if (input.value.trim()) search(1);
});
previous.addEventListener("click", () => search(currentPage - 1));
next.addEventListener("click", () => search(currentPage + 1));
window.addEventListener("popstate", loadFromUrl);

(async () => {
  await loadSystems();
  loadExamples();
  loadFromUrl();
})();
