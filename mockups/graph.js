(() => {
  const canvas = document.getElementById("market-graph");
  const status = document.getElementById("graph-status");
  const detail = document.getElementById("graph-details");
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

  function nodeButton(node) {
    return `<button type="button" class="graph-node" data-select="${esc(node.id)}" aria-pressed="false">
      <strong>${esc(node.label)}</strong>
      <span class="graph-prices"><span>YES <b data-yes>Unavailable</b></span>
      <span>NO <b data-no>Unavailable</b></span></span>
    </button>`;
  }

  function drawGraph() {
    const [first, second] = snapshot.nodes;
    const [edge] = snapshot.edges;
    const nextLayout = JSON.stringify([first.id, second.id, edge]);
    if (layout !== nextLayout) {
      const focused = document.activeElement?.dataset.select;
      if (selected === "implication" && !edge) selected = first.id;
      canvas.innerHTML = `${nodeButton(first)}
        <div class="graph-connection">${edge
          ? `<button type="button" class="graph-edge" data-select="implication" aria-pressed="false"
              aria-label="${esc(first.label)} implies ${esc(second.label)}">${esc(edge.label)}</button>`
          : '<span class="small muted">No verified connection</span>'}</div>
        ${nodeButton(second)}`;
      layout = nextLayout;
      for (const button of canvas.querySelectorAll("[data-select]")) {
        if (button.dataset.select === focused) button.focus();
      }
    }
  }

  function updatePrices() {
    if (!snapshot) return;
    for (const node of snapshot.nodes) {
      const button = canvas.querySelector(`[data-select="${CSS.escape(node.id)}"]`);
      button.querySelector("[data-yes]").textContent = quoteLabel(node.quotes.YES);
      button.querySelector("[data-no]").textContent = quoteLabel(node.quotes.NO);
    }
    const closed = snapshot.nodes.every(node => node.status === "closed");
    const hasPrice = snapshot.nodes.some(node =>
      Object.values(node.quotes).some(quote => quote && quoteLabel(quote) !== "Stale"));
    const message = refreshFailed ? "Couldn’t refresh the market graph."
      : closed ? "These markets are closed."
      : hasPrice ? "" : "Live quotes unavailable.";
    if (status.textContent !== message) status.textContent = message;
  }

  function ruleLink(node) {
    return `<a href="${esc(node.rules_url)}" target="_blank" rel="noopener">Official rules for ${esc(node.label)}</a>`;
  }

  function drawSelection() {
    const [edge] = snapshot.edges;
    const node = snapshot.nodes.find(item => item.id === selected);
    const source = edge && snapshot.nodes.find(item => item.id === edge.source);
    const target = edge && snapshot.nodes.find(item => item.id === edge.target);
    const edgeSelected = selected === "implication" && source && target;
    const markup = edgeSelected
      ? `<h2>${esc(source.label)} → ${esc(target.label)}</h2>
         <p>A YES on ${esc(source.label)} implies YES on ${esc(target.label)}. Both contracts use the same observation and settlement rules.</p>
         <p>${esc(snapshot.settlement)}</p>
         <ul><li>${ruleLink(source)}</li><li>${ruleLink(target)}</li></ul>`
      : node ? `<h2>${esc(node.label)}</h2><p>${esc(snapshot.settlement)}</p><p>${ruleLink(node)}</p>` : "";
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

  async function refresh() {
    if (loading) return;
    loading = true;
    try {
      snapshot = await getJSON("/api/graph");
      refreshFailed = false;
      selected ??= snapshot.edges.length ? "implication" : snapshot.nodes[0].id;
      drawGraph();
      drawSelection();
      updatePrices();
    } catch {
      refreshFailed = true;
      status.textContent = "Couldn’t refresh the market graph.";
    } finally {
      loading = false;
    }
  }

  refresh();
  setInterval(refresh, 5000);
  setInterval(updatePrices, 1000);
})();
