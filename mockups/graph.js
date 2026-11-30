(() => {
  const canvas = document.getElementById("market-graph");
  const status = document.getElementById("graph-status");
  const detail = document.getElementById("graph-details");
  const title = document.getElementById("graph-event-title");
  const form = document.getElementById("graph-event-form");
  const input = document.getElementById("graph-event");
  let eventSlug = new URLSearchParams(location.search).get("event") || "";
  let snapshot;
  let selected;
  let layout;
  let selectionMarkup;
  let loading = false;
  let refreshFailed = false;
  const quoteExpiry = 5000;

  function quoteLabel(quote) {
    if (!quote) return "Unavailable";
    const age = Date.now() - Date.parse(quote.received_at);
    return age >= 0 && age <= quoteExpiry ? cents(quote.ask) : "Stale";
  }

  function edgeKey(edge) {
    return `edge:${edge.source}:${edge.target}`;
  }

  function drawGraph() {
    const { nodes, edges } = snapshot;
    const labels = new Map(nodes.map(node => [node.id, node.label]));
    const nextLayout = JSON.stringify([snapshot.event, [...labels], edges]);
    if (layout === nextLayout) return;

    const focused = document.activeElement?.dataset.select;
    canvas.innerHTML = edges.length ? `
      <div class="graph-connections" aria-label="Implications">
        ${edges.map(edge => `<button type="button" class="graph-edge" data-select="${esc(edgeKey(edge))}" aria-pressed="false">
          <strong>${esc(labels.get(edge.source))} ${esc(edge.label)} → ${esc(labels.get(edge.target))}</strong>
          <span class="graph-prices">
            <span>YES · ${esc(labels.get(edge.target))} <b data-yes>Unavailable</b></span>
            <span>NO · ${esc(labels.get(edge.source))} <b data-no>Unavailable</b></span>
          </span>
        </button>`).join("")}
      </div>` : `
      <div class="graph-markets">
        ${nodes.map(node => `<button type="button" class="graph-node" data-select="${esc(node.id)}" aria-pressed="false">
          <strong>${esc(node.label)}</strong>
          <span class="graph-prices"><span>YES <b data-yes>Unavailable</b></span>
          <span>NO <b data-no>Unavailable</b></span></span>
        </button>`).join("")}
      </div>
      ${nodes.length > 1 ? '<p class="small muted">No verified connections.</p>' : ""}`;
    layout = nextLayout;
    if (!labels.has(selected) && !edges.some(edge => edgeKey(edge) === selected)) {
      selected = edges.length ? edgeKey(edges[0]) : nodes[0]?.id;
    }
    for (const button of canvas.querySelectorAll("[data-select]")) {
      if (button.dataset.select === focused) button.focus();
    }
  }

  function updatePrices() {
    if (!snapshot) return;
    const nodes = new Map(snapshot.nodes.map(node => [node.id, node]));
    const rows = snapshot.edges.length
      ? snapshot.edges.map(edge => [edgeKey(edge), nodes.get(edge.target).quotes.YES, nodes.get(edge.source).quotes.NO])
      : snapshot.nodes.map(node => [node.id, node.quotes.YES, node.quotes.NO]);
    for (const [key, yes, no] of rows) {
      const button = canvas.querySelector(`[data-select="${CSS.escape(key)}"]`);
      button.querySelector("[data-yes]").textContent = quoteLabel(yes);
      button.querySelector("[data-no]").textContent = quoteLabel(no);
    }
    const closed = snapshot.nodes.every(node => node.status === "closed");
    const hasPrice = rows.some(([, yes, no]) =>
      [yes, no].some(quote => quote && quoteLabel(quote) !== "Stale"));
    const message = refreshFailed ? "Couldn’t refresh the market graph."
      : !snapshot.nodes.length ? "This event has no markets."
      : closed ? "These markets are closed."
      : hasPrice ? "" : "Live quotes unavailable.";
    if (status.textContent !== message) status.textContent = message;
  }

  function ruleLink(node) {
    return `<a href="${esc(node.rules_url)}" target="_blank" rel="noopener">Official rules for ${esc(node.label)}</a>`;
  }

  function drawSelection() {
    const edge = snapshot.edges.find(item => edgeKey(item) === selected);
    const node = snapshot.nodes.find(item => item.id === selected);
    const source = edge && snapshot.nodes.find(item => item.id === edge.source);
    const target = edge && snapshot.nodes.find(item => item.id === edge.target);
    const markup = edge
      ? `<h2>${esc(source.label)} → ${esc(target.label)}</h2>
         <p>A YES on ${esc(source.label)} implies YES on ${esc(target.label)}. Both contracts use the same observation and settlement rules.</p>
         <p>${esc(source.settlement)}</p>
         <ul><li>${ruleLink(source)}</li><li>${ruleLink(target)}</li></ul>`
      : node ? `<h2>${esc(node.label)}</h2><p>${esc(node.settlement)}</p><p>${ruleLink(node)}</p>` : "";
    if (selectionMarkup !== markup) {
      detail.innerHTML = markup;
      selectionMarkup = markup;
    }
    detail.hidden = !markup;
    for (const button of canvas.querySelectorAll("[data-select]")) {
      button.setAttribute("aria-pressed", String(button.dataset.select === selected));
    }
  }

  canvas.addEventListener("click", event => {
    const button = event.target.closest("[data-select]");
    if (!button) return;
    selected = button.dataset.select;
    drawSelection();
  });

  input.value = eventSlug;
  form.addEventListener("submit", event => {
    event.preventDefault();
    const value = input.value.trim();
    const slug = value.match(/^https?:\/\/(?:www\.)?polymarket\.com\/event\/([a-z0-9-]+)(?:[/?#]|$)/i)?.[1] || value;
    if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug) || slug.length > 200) {
      input.setCustomValidity("Enter a Polymarket event URL or slug.");
      input.reportValidity();
      return;
    }
    const url = new URL(location.href);
    url.searchParams.set("event", slug);
    location.assign(url);
  });
  input.addEventListener("input", () => input.setCustomValidity(""));

  async function refresh() {
    if (loading) return;
    loading = true;
    try {
      snapshot = await getJSON(eventSlug ? `/api/graph?event=${encodeURIComponent(eventSlug)}` : "/api/graph");
      if (!eventSlug && !input.value) input.value = snapshot.event;
      title.textContent = snapshot.title;
      refreshFailed = false;
      drawGraph();
      drawSelection();
      updatePrices();
    } catch (error) {
      refreshFailed = true;
      status.textContent = error.message.endsWith("returned 404")
        ? "Polymarket event not found." : "Couldn’t refresh the market graph.";
    } finally {
      loading = false;
    }
  }

  refresh();
  setInterval(refresh, 5000);
  setInterval(updatePrices, 1000);
})();
