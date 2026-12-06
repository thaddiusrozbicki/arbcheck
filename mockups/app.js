// ArbCheck website: fetches live data from the API and fills in the page.
// Every address is relative (/api/...), so the same files work on localhost and on the VPS.

const MAX_AGE = 5; // seconds. Matches the logger: older prices never produce a trade plan.

const STATUS = {
  trade_plan_ready: ["ready", "Trade plan ready"],
  below_minimum: ["below", "Below 1¢ minimum"],
  fees_wipe_it_out: ["wiped", "Fees wipe it out"],
  no_gap: ["nogap", "No gap"],
  stale: ["stale", "Stale price"],
  not_verified: ["review", "Rules not verified"],
  resyncing: ["stale", "Feed resyncing"],
  feed_disconnected: ["stale", "Feed disconnected"],
  no_data: ["stale", "Waiting for data"],
};

const VERDICT = { equivalent: "Same event", different: "Different", uncertain: "Uncertain" };

const RESULT = {
  tradable: ["ready", "Tradable"],
  below_minimum: ["below", "Below 1¢ minimum"],
  fees_wiped_it_out: ["wiped", "Fees wiped it out"],
};

// ---------- small helpers ----------

async function getJSON(url, signal) {
  const res = await fetch(url, { cache: "no-store", signal });
  if (!res.ok) throw new Error(`${url} returned ${res.status}`);
  return res.json();
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function cents(dollars, digits = 1) {
  if (dollars == null) return "None";
  const c = dollars * 100;
  // Tiny edges like 0.01¢ would round to 0.0¢, so show an extra digit for them
  return `${c.toFixed(c !== 0 && Math.abs(c) < 0.1 ? 2 : digits)}¢`;
}

function signedCents(dollars, label = "") {
  if (dollars == null) return '<td class="num muted">None</td>';
  const cls = dollars > 0 ? "pos" : dollars < 0 ? "neg" : "";
  const sign = dollars > 0 ? "+" : dollars < 0 ? "−" : "";
  const note = label ? `<span class="pair-meta">${esc(label)}</span>` : "";
  return `<td class="num ${cls}">${sign}${cents(Math.abs(dollars))}${note}</td>`;
}

function pairEdgeHTML(best) {
  const feedBlocked = Object.values(best?.feed_states ?? {}).some(state => state && state !== "live");
  if (!best || best.stale || feedBlocked) return signedCents(null);
  return best.net_edge == null
    ? signedCents(best.gross_edge, "Before fees")
    : signedCents(best.net_edge);
}

function capitalize(text) {
  return text ? text[0].toUpperCase() + text.slice(1) : "";
}

function money(dollars) {
  return dollars == null ? "None" : `$${Number(dollars).toFixed(2)}`;
}

function pctText(value) {
  if (value == null) return "None";
  if (Math.abs(value) >= 10000) return value > 0 ? "Over 10,000%" : "Under −10,000%";
  return `${value.toFixed(1)}%`;
}

function secondsText(seconds) {
  if (seconds == null) return "None";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return seconds % 60 === 0 ? `${seconds / 60} min` : `${(seconds / 60).toFixed(1)} min`;
  return `${(seconds / 3600).toFixed(1)} hr`;
}

function etTime(iso, withDate = true, withSeconds = true) {
  if (!iso) return "";
  const opts = { timeZone: "America/New_York", hour: "numeric", minute: "2-digit" };
  if (withSeconds) opts.second = "2-digit";
  if (withDate) Object.assign(opts, { month: "short", day: "numeric" });
  return new Date(iso).toLocaleString("en-US", opts);
}

function etDate(isoDate) {
  if (!isoDate) return "no date";
  const [y, m, d] = isoDate.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d, 12)).toLocaleDateString("en-US",
    { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
}

function statusHTML(status) {
  const [cls, label] = STATUS[status] || ["stale", status];
  return `<span class="status ${cls}">${label}</span>`;
}

function ageHTML(iso) {
  return iso ? `<span class="age" data-ts="${esc(iso)}"></span>` : '<span class="age">no data</span>';
}

// Ages count up every second between refreshes, so an old price visibly gets older.
function tickAges() {
  const now = Date.now();
  document.querySelectorAll("[data-ts]").forEach((el) => {
    const s = Math.max(0, Math.round((now - Date.parse(el.dataset.ts)) / 1000));
    el.textContent = s < 120 ? `${s}s old` : `${Math.round(s / 60)}m old`;
    el.classList.toggle("is-stale", s > MAX_AGE);
  });
  document.querySelectorAll("[data-since]").forEach((el) => {
    const s = Math.max(0, Math.round((now - Date.parse(el.dataset.since)) / 1000));
    el.textContent = s < 120 ? `${s} seconds ago` : `${Math.round(s / 60)} minutes ago`;
  });
}

// The $1.00 bar. The track covers 94¢ to 104¢, so 1¢ is 10% and $1.00 sits at 60%.
function meterHTML(best) {
  const pos = (c) => Math.max(0, Math.min(100, (c - 94) * 10));
  if (!best || best.cost == null) return '<div class="meter is-stale"><span class="dollar"></span></div>';
  const cost = best.cost * 100;
  const parts = [`<span class="cost" style="width:${pos(cost).toFixed(1)}%"></span>`];
  let total = cost;
  if (best.fee != null && !best.stale) {
    const fee = best.fee * 100;
    parts.push(`<span class="fee" style="left:${pos(cost).toFixed(1)}%;width:${(pos(cost + fee) - pos(cost)).toFixed(1)}%"></span>`);
    total = cost + fee;
  }
  if (!best.stale) {
    if (total < 100) parts.push(`<span class="gap" style="left:${pos(total).toFixed(1)}%;width:${(60 - pos(total)).toFixed(1)}%"></span>`);
    else if (total > 100) parts.push(`<span class="over" style="left:60%;width:${(pos(total) - 60).toFixed(1)}%"></span>`);
  }
  parts.push('<span class="dollar"></span>');
  const label = `YES plus NO costs ${cost.toFixed(1)} cents`;
  return `<div class="meter${best.stale ? " is-stale" : ""}" role="img" aria-label="${label}">${parts.join("")}</div>`;
}

// ---------- header: is the poller alive? ----------

async function updateFeed() {
  const el = document.getElementById("feed");
  if (!el) return;
  try {
    const h = await getJSON("/api/health");
    if (!h.last_book_at) {
      el.innerHTML = "<strong>Waiting for the poller</strong><br>No prices saved yet";
    } else if (h.seconds_since_last_book > 60) {
      el.innerHTML = `<strong class="neg">Poller looks stopped</strong><br>Last poll <span data-since="${esc(h.last_book_at)}"></span>`;
    } else {
      el.innerHTML = `<strong>Live data</strong><br>Last poll <span data-since="${esc(h.last_book_at)}"></span>`;
    }
  } catch (err) {
    el.innerHTML = '<strong class="neg">Can\'t reach the API</strong><br>Is uvicorn running?';
  }
  tickAges();
}

// ---------- Pairs page ----------

async function renderPairs() {
  const body = document.getElementById("pairs-body");
  let pairs;
  try {
    pairs = await getJSON("/api/pairs");
  } catch (err) {
    body.innerHTML = '<tr><td colspan="6" class="muted">Can\'t load pairs from the API.</td></tr>';
    return;
  }
  if (!pairs.length) {
    body.innerHTML = '<tr><td colspan="6" class="muted">No active pairs. Add some to pairs/pairs.json.</td></tr>';
    return;
  }
  body.innerHTML = pairs.map((p) => {
    const b = p.best;
    const kalshi = b && b.kalshi_price != null
      ? `<span class="price k">${b.kalshi_side} ${cents(b.kalshi_price, 0)}</span>${ageHTML(b.kalshi_fetched_at)}`
      : `<span class="muted">No data</span>${ageHTML(b && b.kalshi_fetched_at)}`;
    const poly = b && b.polymarket_price != null
      ? `<span class="price p">${b.polymarket_side} ${cents(b.polymarket_price, 0)}</span>${ageHTML(b.polymarket_fetched_at)}`
      : `<span class="muted">No data</span>${ageHTML(b && b.polymarket_fetched_at)}`;
    const edge = pairEdgeHTML(b);
    return `
      <tr>
        <td><span class="pair-name"><a href="pair.html?id=${encodeURIComponent(p.id)}">${esc(p.name)}</a></span>
            <span class="pair-meta">${esc(capitalize(p.category))}, resolves ${etDate(p.resolution_date)}</span></td>
        <td>${kalshi}</td>
        <td>${poly}</td>
        <td>${meterHTML(b)}</td>
        ${edge}
        <td>${statusHTML(p.status)}</td>
      </tr>`;
  }).join("");

  const ready = pairs.filter((p) => p.status === "trade_plan_ready").length;
  const stale = pairs.filter((p) => p.status === "stale").length;
  const waiting = pairs.filter((p) => p.status === "no_data").length;
  const parts = [`${pairs.length} active pairs`, `${ready} with a trade plan right now`];
  if (stale) parts.push(`${stale} with a stale price`);
  if (waiting) parts.push(`${waiting} waiting for data`);
  document.getElementById("summary").textContent = parts.join(", ") + ".";
  tickAges();
}

// ---------- Pair detail page ----------

const NO_PLAN_REASON = {
  stale: "One of the prices is more than 5 seconds old, so it can't be trusted.",
  no_gap: "YES plus NO costs at least $1.00, so there's nothing to capture.",
  fees_wipe_it_out: "There's a gap, but fees are bigger than it.",
  below_minimum: "There's a gap, but it's under the 1¢ minimum after fees.",
  not_verified: "An admin hasn't approved this pair's rules and fees yet.",
  resyncing: "A live feed is resyncing one of these books, so its prices can't be trusted yet. The plan comes back once both books are live and fresh.",
  feed_disconnected: "A live feed lost its connection for one of these books. The plan comes back once both books are live and fresh.",
  no_data: "Waiting for prices from both exchanges.",
  trade_plan_ready: "No size makes money after fees right now.",
};

function quoteText(leg) {
  const via = leg.source === "websocket" ? "live feed" : "REST poll";
  let text = `Quote from ${via}, current at <time datetime="${esc(leg.fetched_at)}">${esc(etTime(leg.fetched_at))} ET</time>`;
  if (leg.updated_at) text += `, last changed <time datetime="${esc(leg.updated_at)}">${esc(etTime(leg.updated_at))} ET</time>`;
  return `${text}.`;
}

function fillsText(leg) {
  const parts = leg.fills.map(([price, size]) => `${Number(size).toLocaleString()} at ${cents(price, 1)}`);
  return `${parts.join(" and ")}, for ${money(leg.cost)}. Price ${Math.round(leg.price_age_seconds)}s old.`;
}

function bookHTML(book, plan) {
  const isKalshi = book.exchange === "kalshi";
  const used = new Set();
  if (plan) {
    plan.legs.filter((l) => l.exchange === book.exchange).forEach((l) => l.fills.forEach(([p]) => used.add(p)));
  }
  const rows = book.asks.length
    ? book.asks.map(([price, size]) =>
        `<tr${used.has(price) ? ' class="used"' : ""}><td>${cents(price, 1)}</td><td class="num">${Number(size).toLocaleString()}</td></tr>`).join("")
    : '<tr><td colspan="2" class="muted">No asks</td></tr>';
  const note = isKalshi
    ? "Kalshi only publishes bids, so each ask is $1.00 minus the other side's bid."
    : `Read straight from the ${book.outcome} token's book.`;
  return `
    <div class="book">
      <h3 class="${isKalshi ? "k" : "p"}">${isKalshi ? "Kalshi" : "Polymarket"} ${book.outcome} asks</h3>
      <p>${note} Fetched <span data-ts="${esc(book.fetched_at)}"></span>.</p>
      <div class="table-wrap"><table>
        <thead><tr><th scope="col">${book.outcome} ask</th><th scope="col" class="num">Size</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
    </div>`;
}

function planHTML(d) {
  const plan = d.trade_plan;
  if (!plan) {
    return `<h2 id="plan-h">Best trade plan</h2>
      <p>${statusHTML(d.status)}</p>
      <p class="muted">No trade plan right now. ${NO_PLAN_REASON[d.status] || ""}</p>`;
  }
  const legs = plan.legs.map((l) => `
    <li><span class="leg-title ${l.exchange === "kalshi" ? "k" : "p"}">Buy ${plan.quantity.toLocaleString()} ${l.outcome} on ${l.exchange === "kalshi" ? "Kalshi" : "Polymarket"}</span>
        <span class="leg-detail">${fillsText(l)}</span>
        <span class="leg-detail">${quoteText(l)}</span></li>`).join("");
  const fees = plan.legs.map((l) => `<dt>${l.exchange === "kalshi" ? "Kalshi" : "Polymarket"} fee</dt><dd>${money(l.fees)}</dd>`).join("");
  return `<h2 id="plan-h">Best trade plan</h2>
    <p class="small muted">${esc(d.best.direction.replace("kalshi", "Kalshi").replace("polymarket", "Polymarket"))}</p>
    <ul class="legs">${legs}</ul>
    <dl class="figures">
      <dt>Contracts</dt><dd>${money(plan.contracts_cost)}</dd>
      ${fees}
      <dt class="total">Total cost</dt><dd class="total">${money(plan.total_cost)}</dd>
      <dt>Payout either way</dt><dd>${money(plan.payout)}</dd>
      <dt>Profit</dt><dd class="profit">${money(plan.profit)}</dd>
      <dt>Return</dt><dd>${plan.return_pct.toFixed(2)}%</dd>
      <dt>Annualized, simple</dt><dd>${pctText(plan.annualized_pct)}</dd>
      <dt>Annualized, compounded</dt><dd>${pctText(plan.compounded_pct)}</dd>
    </dl>`;
}

function ruleCheckHTML(d) {
  const a = d.approval || {};
  const badges = `<div class="badges">
      <span class="badge ${a.rules_approved ? "yes" : "no"}">${a.rules_approved ? "Rules approved by admin" : "Rules not approved by admin"}</span>
      <span class="badge ${a.fees_reviewed ? "yes" : "no"}">${a.fees_reviewed ? "Fees reviewed" : "Fees not reviewed"}</span>
    </div>`;
  const r = d.rule_review;
  if (!r) {
    return `<h2 id="rule-h">Rule check</h2>${badges}
      <p class="muted">The AI rule checker hasn't reviewed this pair yet. Run <code>python -m scripts.check_rules</code> to add a review.</p>`;
  }
  const confidence = typeof r.confidence === "number" ? `${Math.round(r.confidence * 100)}% confidence` : "";
  const warnings = [];
  if (r.status !== "completed") warnings.push("The automated review didn't finish, so treat this pair as unreviewed.");
  if (r.outdated) warnings.push("This pair changed after its last review, so the verdict may be out of date.");
  const diffs = r.differences.length
    ? `<ul class="diff-list">${r.differences.map((x) => `
        <li><span class="cat">${esc((x.category || "other").replace("_", " "))}</span>: ${esc(x.description)}
          ${x.scenario ? `<span class="quote">Scenario: ${esc(x.scenario)}</span>` : ""}
          ${x.kalshi_quote ? `<span class="quote">Kalshi: “${esc(x.kalshi_quote)}”</span>` : ""}
          ${x.polymarket_quote ? `<span class="quote">Polymarket: “${esc(x.polymarket_quote)}”</span>` : ""}
        </li>`).join("")}</ul>`
    : "";
  const unsure = r.uncertainties.length
    ? `<p class="small" style="margin:12px 0 4px"><b>Open questions</b></p><ul class="diff-list">${r.uncertainties.map((u) => `<li>${esc(u)}</li>`).join("")}</ul>`
    : "";
  return `<h2 id="rule-h">Rule check</h2>${badges}
    <p><span class="verdict ${esc(r.verdict)}">AI verdict: ${esc(VERDICT[r.verdict] || r.verdict)}</span> <span class="muted">${confidence}</span></p>
    ${warnings.map((w) => `<p class="notice">${w}</p>`).join("")}
    <p>${esc(r.summary || "")}</p>
    ${diffs}${unsure}
    <p class="small muted" style="margin:12px 0 0">Reviewed ${etTime(r.reviewed_at, true, false)} ET by ${esc(r.model || "the rule checker")}. The checker only advises. An admin approves pairs.</p>`;
}

function feedHTML(d) {
  if (!d.feed || !d.feed.length) {
    return `<h2 id="feed-h">Feed status</h2>
      <p class="muted">No live feed data for this pair yet. Prices come from regular polling.</p>`;
  }
  const rows = d.feed.map((f) => {
    const state = !f.current ? '<span class="muted">Not running</span>'
      : !f.last_heard ? '<span class="muted">Not started</span>'
      : `<span class="feed-state ${esc(f.state)}">${esc(capitalize(f.state))}</span>`;
    return `<tr><td>${f.exchange === "kalshi" ? "Kalshi" : "Polymarket"}</td><td>${esc(f.outcome)}</td>
      <td>${state}</td><td>${f.last_heard ? ageHTML(f.last_heard) : '<span class="muted">Never</span>'}</td></tr>`;
  }).join("");
  const notLive = d.feed.filter((f) => f.current && f.last_heard && f.state !== "live");
  const notStarted = d.feed.some((f) => f.current && !f.last_heard);
  const note = !d.feed_active
  ? "The live feed runner isn't running, so these states are out of date and don't affect trade plans."
  : notLive.length
    ? "Trade plans for this pair stay hidden until the affected feeds recover."
    : notStarted
      ? "Some live feeds haven't started. Trade plans can still use fresh polled prices."
      : "Every book is live. A book that starts resyncing hides the trade plan until it recovers.";
  return `<h2 id="feed-h">Feed status</h2>
    <div class="table-wrap"><table>
      <thead><tr><th scope="col">Exchange</th><th scope="col">Side</th><th scope="col">State</th><th scope="col">Last heard</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
    <p class="small muted" style="margin:10px 0 0">${note}</p>`;
}

async function renderTreasury(d) {
  const panel = document.getElementById("treasury-benchmark");
  const request = String(Number(panel.dataset.request || 0) + 1);
  panel.dataset.request = request;
  const days = d.trade_plan?.days_to_resolution ?? d.days_to_resolution;
  let benchmark;
  if (days) {
    try {
      ({ benchmark } = await getJSON(`/api/treasury-benchmark?holding_days=${days}`));
    } catch {
      benchmark = null;
    }
  }
  if (panel.dataset.request !== request) return;
  if (!benchmark) {
    panel.textContent = days ? "Treasury benchmark unavailable for this holding period."
      : "A resolution date is needed to estimate the holding period.";
    return;
  }
  const trade = d.trade_plan;
  panel.innerHTML = `<dl class="figures">
    <dt>Annual coupon-equivalent rate</dt><dd>${benchmark.rate_pct.toFixed(2)}%</dd>
    <dt>Bill maturity</dt><dd>${benchmark.maturity_weeks} weeks · ${etDate(benchmark.maturity_date)}</dd>
    <dt>Observation date</dt><dd>${etDate(benchmark.observation_date)}</dd>
    <dt>Estimated T-bill return over ${benchmark.holding_days} days</dt><dd>${benchmark.holding_return_pct.toFixed(3)}%</dd>
    ${trade ? `<dt>Trade return after fees over the same period</dt><dd>${trade.return_pct.toFixed(2)}%</dd>` : ""}
    </dl>
    <p class="small"><a href="${esc(benchmark.source_url)}">U.S. Treasury Daily Bill Rates</a></p>`;
}

async function renderPair() {
  const id = new URLSearchParams(location.search).get("id");
  const main = document.getElementById("pair-main");
  if (!id) {
    main.innerHTML = '<p class="muted">Pick a pair from the <a href="index.html">Pairs page</a>.</p>';
    return;
  }
  void refreshTimeline(id);
  let d;
  try {
    d = await getJSON(`/api/pairs/${encodeURIComponent(id)}`);
  } catch (err) {
    main.innerHTML = `<p class="muted">Couldn't load ${esc(id)}. <a href="index.html">Back to all pairs</a>.</p>`;
    return;
  }
  document.title = `${d.name} | ArbCheck`;
  document.getElementById("pair-title").textContent = d.name;
  document.getElementById("pair-meta").innerHTML = `
    <span>Resolves <b>${etDate(d.resolution_date)}</b>${d.days_to_resolution ? `, in ${d.days_to_resolution} days` : ""}</span>
    <span>Kalshi <b>${esc(d.kalshi_ticker || "")}</b></span>
    <span>${esc(capitalize(d.category))}</span>`;
  document.getElementById("plan").innerHTML = planHTML(d);
  document.getElementById("rule-check").innerHTML = ruleCheckHTML(d);
  document.getElementById("feed-panel").innerHTML = feedHTML(d);
  setTimelineApproval(d.approval?.rules_approved === true);
  void renderTreasury(d);
  document.getElementById("books").innerHTML = d.books.length
    ? d.books.map((b) => bookHTML(b, d.trade_plan)).join('<div style="height:20px"></div>') +
      (d.trade_plan ? '<p class="small muted">Highlighted levels are part of the trade plan.</p>' : "")
    : '<p class="muted">No order books yet for this pair.</p>';
  const links = [];
  if (d.kalshi_rules_url) links.push(`<a href="${esc(d.kalshi_rules_url)}" target="_blank" rel="noopener">Kalshi rules</a>`);
  if (d.poly_rules_url) links.push(`<a href="${esc(d.poly_rules_url)}" target="_blank" rel="noopener">Polymarket rules</a>`);
  document.getElementById("rules-links").innerHTML = links.join(" and ") || "No rule links saved.";
  document.getElementById("rules-notes").textContent = d.rule_notes || "No rule notes yet.";
  tickAges();
}

const TIMELINE_RANGES = { "24h": 86400000, "7d": 7 * 86400000, all: 0 };
const TIMELINE_DIRECTIONS = ["kalshi YES + polymarket NO", "kalshi NO + polymarket YES"];
const TIMELINE_END = {
  open: "Open now",
  gap_closed: "Gap closed",
  stale: "Stale",
  still_open: "Still open when the poller stopped",
};
const TIMELINE_RANGE_WORDS = { "24h": "the last 24 hours", "7d": "the last 7 days" };
const SVG_NS = "http://www.w3.org/2000/svg";
const CHART = { height: 260, top: 14, right: 18, bottom: 28, left: 56 };
let pairTimeline;

function timelineEnd(entry, now) {
  if (entry.end_reason === "open") return now;
  const closed = entry.end_reason === "stale" ? entry.last_seen_at : entry.closed_at;
  return Date.parse(closed || entry.last_seen_at || entry.opened_at);
}

function timelineDescription(entry, now) {
  const end = timelineEnd(entry, now);
  const seconds = Math.max(0, (end - Date.parse(entry.opened_at)) / 1000);
  const duration = seconds < 60 ? `${seconds.toFixed(1)}s`
    : seconds < 3600 ? `${(seconds / 60).toFixed(1)}m` : `${(seconds / 3600).toFixed(1)}h`;
  const direction = entry.direction.replace("kalshi", "Kalshi").replace("polymarket", "Polymarket");
  const endTime = `${etTime(new Date(end).toISOString())} ET`;
  const closed = entry.end_reason === "open" ? "Open now"
    : entry.closed_at && entry.end_reason !== "stale" ? `Closed ${endTime}` : `Last seen ${endTime}`;
  return `${direction}. Opened ${etTime(entry.opened_at)} ET. ${closed}. Duration ${duration}. ` +
    `Best net edge ${cents(entry.best_net_edge)}. Max size ${entry.max_size ?? "Unknown"}. ` +
    `End reason: ${TIMELINE_END[entry.end_reason]}.`;
}

function latestGap(entries, now) {
  return entries.reduce((best, e) => (!best || timelineEnd(e, now) > timelineEnd(best, now) ? e : best), null);
}

function startingRange(newest, now) {
  if (!Number.isFinite(newest)) return "24h";
  return ["24h", "7d"].find((range) => newest >= now - TIMELINE_RANGES[range]) ?? "all";
}

function timelineEmptyHTML(state) {
  const now = Date.now();
  const parts = [];
  const last = state.lastGap;
  parts.push(`No prices recorded in ${TIMELINE_RANGE_WORDS[state.range] ?? "this range"}. ` +
    "Prices are saved while the poller runs.");
  if (last) {
    const seconds = Math.max(0, (timelineEnd(last, now) - Date.parse(last.opened_at)) / 1000);
    parts.push(`The last logged gap opened ${etTime(last.opened_at, true, false)} ET and lasted ${secondsText(seconds)}.`);
  }
  if (state.approved === false) {
    parts.push("Gaps are only logged for pairs an admin has approved, and this one isn't approved yet.");
  }
  return `<p class="muted">${parts.join(" ")}</p>`;
}

function timelineGapNote(state, entries) {
  if (entries.length) {
    return `${entries.length} logged gap${entries.length === 1 ? "" : "s"} in this range, marked under the chart. ` +
      "Select one for details.";
  }
  const parts = [];
  if (state.lastGap) {
    const now = Date.now();
    const seconds = Math.max(0, (timelineEnd(state.lastGap, now) - Date.parse(state.lastGap.opened_at)) / 1000);
    parts.push(`No logged gaps in ${TIMELINE_RANGE_WORDS[state.range] ?? "this range"}. ` +
      `The last one opened ${etTime(state.lastGap.opened_at, true, false)} ET and lasted ${secondsText(seconds)}.`);
  } else {
    parts.push("No gaps logged for this pair yet.");
  }
  if (state.approved === false) {
    parts.push("Gaps are only logged for pairs an admin has approved, and this one isn't approved yet.");
  } else if (!state.lastGap && state.approved) {
    parts.push("Real arbitrage is rare, so this can take a while.");
  }
  return parts.join(" ");
}

function setTimelineApproval(approved) {
  if (!pairTimeline || pairTimeline.approved === approved) return;
  pairTimeline.approved = approved;
  if (pairTimeline.data) drawTimeline(pairTimeline, pairTimeline.data);
}

function svgEl(name, attrs = {}) {
  const el = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
  return el;
}

// Gridlines every 1, 2, 5 or 10 cents, whichever gives about five of them.
function costTicks(lo, hi) {
  const step = [0.01, 0.02, 0.05, 0.1].find((s) => (hi - lo) / s <= 6) ?? 0.2;
  const ticks = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) ticks.push(Math.round(v * 100) / 100);
  return ticks;
}

// Milliseconds Eastern time is ahead of UTC at this moment (negative), so ticks land on round ET hours and days.
function easternOffset(ms) {
  const d = new Date(ms);
  const asUTC = (zone) => Date.parse(d.toLocaleString("en-US", { timeZone: zone }));
  return asUTC("America/New_York") - asUTC("UTC");
}

// Round ET hours or midnights, spaced so at most `count` fit.
function timeTicks(start, end, count) {
  const hour = 3600000;
  const step = [1, 2, 3, 4, 6, 12, 24, 48, 72, 168, 336, 720].map((h) => h * hour)
    .find((s) => (end - start) / s <= count) ?? 720 * hour;
  const offset = easternOffset(start);
  const ticks = [];
  for (let t = Math.ceil((start + offset) / step) * step - offset; t <= end; t += step) {
    ticks.push(t + offset - easternOffset(t));  // stay on the round ET time across a clock change
  }
  return ticks;
}

function timeLabel(ms, span) {
  const opts = { timeZone: "America/New_York" };
  if (span <= 2 * 86400000) Object.assign(opts, { hour: "numeric" });
  else Object.assign(opts, { month: "short", day: "numeric" });
  return new Date(ms).toLocaleString("en-US", opts);
}

function legHTML(direction, c) {
  const [first, second] = direction.split(" + ").map((side) => side.split(" "));
  const name = (ex) => (ex === "kalshi" ? "Kalshi" : "Polymarket");
  return `${name(first[0])} ${first[1]} ${cents(c.kalshi, 1)} + ${name(second[0])} ${second[1]} ${cents(c.polymarket, 1)}`;
}

function drawTimeline(state, data) {
  state.data = data;
  const { prices, entries } = data;
  const focused = document.activeElement?.dataset.gap;
  state.bars = [];
  state.detail.textContent = "";
  const now = Date.now();
  const points = (prices?.points ?? []).map((p) => ({ t: Date.parse(p.t), costs: p.costs }));
  const valid = points.flatMap((p) => p.costs.filter(Boolean).map((c) => c.cost));
  state.note.textContent = timelineGapNote(state, entries);
  if (!valid.length && !entries.length) {
    state.chart.innerHTML = timelineEmptyHTML(state);
    state.note.textContent = "";
    return;
  }

  const width = Math.max(320, state.chart.clientWidth || 640);
  const { height, top, right, bottom, left } = CHART;
  const plotW = width - left - right;
  const plotH = height - top - bottom;
  const span = TIMELINE_RANGES[state.range];
  const firstGap = entries.length ? Math.min(...entries.map((e) => Date.parse(e.opened_at))) : Infinity;
  const start = span ? now - span : Math.min(prices?.start ? Date.parse(prices.start) : now - 3600000, firstGap);
  const end = now;
  const lo = Math.min(...valid, 0.99) - 0.005;
  const hi = Math.max(...valid, 1.01) + 0.005;
  const x = (t) => left + plotW * Math.max(0, Math.min(1, (t - start) / (end - start)));
  const y = (v) => top + plotH * (1 - (v - lo) / (hi - lo));

  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, class: "price-chart", role: "img",
    "aria-label": "What YES plus NO cost in each direction over time, against the $1.00 payout. " +
      "Where a line dips below $1.00, buying both sides costs less than the payout before fees." });
  const clipId = `below-dollar-${Math.random().toString(36).slice(2)}`;
  const clip = svgEl("clipPath", { id: clipId });
  clip.append(svgEl("rect", { x: left, y: y(1), width: plotW, height: Math.max(0, top + plotH - y(1)) }));
  const defs = svgEl("defs");
  defs.append(clip);
  svg.append(defs);

  for (const v of costTicks(lo, hi)) {
    if (Math.abs(v - 1) < 1e-9) continue;
    svg.append(svgEl("line", { x1: left, x2: left + plotW, y1: y(v), y2: y(v), class: "grid" }));
    const label = svgEl("text", { x: left - 8, y: y(v) + 4, class: "axis-label", "text-anchor": "end" });
    label.textContent = `$${v.toFixed(2)}`;
    svg.append(label);
  }
  for (const t of timeTicks(start, end, width < 560 ? 3 : 6)) {
    if (x(t) < left + 20 || x(t) > left + plotW - 20) continue;
    svg.append(svgEl("line", { x1: x(t), x2: x(t), y1: top + plotH, y2: top + plotH + 4, class: "grid" }));
    const label = svgEl("text", { x: x(t), y: height - 8, class: "axis-label", "text-anchor": "middle" });
    label.textContent = timeLabel(t, end - start);
    svg.append(label);
  }

   const bands = {};
  for (const e of entries) {
    const x0 = x(Date.parse(e.opened_at));
    (bands[RESULT[e.result]?.[0] ?? ""] ??= []).push([x0, Math.max(x0 + 3, x(timelineEnd(e, now)))]);
  }
  for (const [cls, spans] of Object.entries(bands)) {
    spans.sort((a, b) => a[0] - b[0]);
    const merged = [];
    for (const [a, b] of spans) {
      const last = merged[merged.length - 1];
      if (last && a <= last[1] + 1) last[1] = Math.max(last[1], b);
      else merged.push([a, b]);
    }
    for (const [a, b] of merged) {
      svg.append(svgEl("rect", { x: a, y: top, width: b - a, height: plotH, class: `gap-band ${cls}` }));
    }
  }

    TIMELINE_DIRECTIONS.forEach((direction, i) => {
    const index = (prices?.directions ?? TIMELINE_DIRECTIONS).indexOf(direction);
    const runs = [];
    let run = [];
    for (const p of points) {
      const c = p.costs[index];
      if (c) run.push([x(p.t), y(c.cost)]);
      else if (run.length) { runs.push(run); run = []; }
    }
    if (run.length) runs.push(run);
    for (const r of runs) {
      const line = r.map(([px, py], j) => `${j ? "L" : "M"}${px.toFixed(1)},${py.toFixed(1)}`).join("");
      const first = r[0][0], last = r[r.length - 1][0];
      svg.append(svgEl("path", { d: `${line}L${last.toFixed(1)},${y(1).toFixed(1)}L${first.toFixed(1)},${y(1).toFixed(1)}Z`,
        class: "below-dollar", "clip-path": `url(#${clipId})` }));
      svg.append(svgEl("path", { d: r.length > 1 ? line : `${line}h1`, class: `price-line dir-${i}` }));
    }
  });

  // The $1.00 payout line goes on top so the dips read against it
  svg.append(svgEl("line", { x1: left, x2: left + plotW, y1: y(1), y2: y(1), class: "dollar-line" }));
  const dollar = svgEl("text", { x: left - 8, y: y(1) + 4, class: "axis-label dollar-label", "text-anchor": "end" });
  dollar.textContent = "$1.00";
  svg.append(dollar);

  // Hover: a crosshair and the lowest costs in that slice
  const cross = svgEl("line", { y1: top, y2: top + plotH, class: "crosshair", visibility: "hidden" });
  const dots = TIMELINE_DIRECTIONS.map((_, i) => svgEl("circle", { r: 4, class: `hover-dot dir-${i}`, visibility: "hidden" }));
  svg.append(cross, ...dots);
  const hit = svgEl("rect", { x: left, y: top, width: plotW, height: plotH, class: "hit" });
  svg.append(hit);

  const wrap = document.createElement("div");
  wrap.className = "price-chart-wrap";
  const tip = document.createElement("div");
  tip.className = "chart-tip";
  tip.hidden = true;
  wrap.append(svg, tip);

  const hide = () => {
    tip.hidden = true;
    cross.setAttribute("visibility", "hidden");
    dots.forEach((d) => d.setAttribute("visibility", "hidden"));
  };
  hit.addEventListener("pointermove", (event) => {
    if (!points.length) return;
    const box = svg.getBoundingClientRect();
    const px = ((event.clientX - box.left) / box.width) * width;
    const t = start + ((px - left) / plotW) * (end - start);
    const p = points.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a));
    const cx = x(p.t);
    cross.setAttribute("x1", cx);
    cross.setAttribute("x2", cx);
    cross.setAttribute("visibility", "visible");
    const rows = TIMELINE_DIRECTIONS.map((direction, i) => {
      const c = p.costs[(prices?.directions ?? TIMELINE_DIRECTIONS).indexOf(direction)];
      if (c) {
        dots[i].setAttribute("cx", cx);
        dots[i].setAttribute("cy", y(c.cost));
        dots[i].setAttribute("visibility", "visible");
      } else {
        dots[i].setAttribute("visibility", "hidden");
      }
      const gap = c && c.cost < 1 ? ` <span class="tip-gap">${cents(1 - c.cost)} under $1.00</span>` : "";
      return `<div class="tip-row"><span class="swatch dir-${i}"></span><b>${c ? money(c.cost) : "No price"}</b>${gap}` +
        `${c ? `<br><span class="muted">${legHTML(direction, c)}</span>` : ""}</div>`;
    });
    const slice = prices?.bucket_seconds ? `Lowest in this ${secondsText(prices.bucket_seconds)} slice` : "";
    tip.innerHTML = `<div class="tip-time">${etTime(new Date(p.t).toISOString(), true, false)} ET</div>${rows.join("")}` +
      (slice ? `<div class="small muted">${slice}</div>` : "");
    tip.hidden = false;
    const tipX = (cx / width) * box.width;
    tip.style.left = `${Math.min(Math.max(8, tipX + 14), box.width - tip.offsetWidth - 8)}px`;
    tip.style.top = `${top}px`;
  });
  hit.addEventListener("pointerleave", hide);

  // Logged gaps as buttons under the plot, so each one can be hovered, clicked, or tabbed to
  const track = document.createElement("div");
  track.className = "timeline-track";
  track.style.marginInline = `${(left / width) * 100}% ${(right / width) * 100}%`;
  for (const e of entries) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `timeline-bar ${RESULT[e.result]?.[0] ?? ""}`;
    button.dataset.gap = `${e.direction}|${e.opened_at}`;
    button.setAttribute("aria-label", timelineDescription(e, now));
    const x0 = (x(Date.parse(e.opened_at)) - left) / plotW;
    const x1 = (x(timelineEnd(e, now)) - left) / plotW;
    button.style.setProperty("--start", `${(x0 * 100).toFixed(2)}%`);
    button.style.setProperty("--length", `${(Math.max(0, x1 - x0) * 100).toFixed(2)}%`);
    track.append(button);
    state.bars.push({ button, entry: e });
  }
  state.chart.replaceChildren(wrap, track);
  state.bars.find(({ button }) => button.dataset.gap === focused)?.button.focus({ preventScroll: true });
}

// Runs every second: keeps the details of the selected gap current while it's still open.
function tickTimeline() {
  if (!pairTimeline?.bars.length) return;
  const { bars, detail, hovered } = pairTimeline;
  const active = bars.find(({ button }) => button === (hovered?.isConnected ? hovered : document.activeElement));
  detail.textContent = active ? timelineDescription(active.entry, Date.now()) : "";
}

async function refreshTimeline(id) {
  if (!pairTimeline) {
    const panel = document.getElementById("timeline");
    if (!panel) return;
    const chart = document.getElementById("timeline-chart");
    pairTimeline = { chart, detail: document.getElementById("timeline-detail"),
      note: document.getElementById("timeline-note"), range: "24h", bars: [], request: 0 };
    panel.querySelectorAll("[data-range]").forEach((button, _, buttons) => {
      button.addEventListener("click", () => {
        if (pairTimeline.range === button.dataset.range) return;
        pairTimeline.userPickedRange = true;
        pairTimeline.range = button.dataset.range;
        buttons.forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
        pairTimeline.bars = [];
        pairTimeline.signature = null;
        pairTimeline.data = null;
        pairTimeline.detail.textContent = "";
        chart.innerHTML = '<p class="muted">Loading.</p>';
        void refreshTimeline(id);
      });
    });
    chart.addEventListener("pointerover", (event) => {
      pairTimeline.hovered = event.target.closest(".timeline-bar");
      tickTimeline();
    });
    chart.addEventListener("pointerleave", () => {
      pairTimeline.hovered = null;
      tickTimeline();
    });
    chart.addEventListener("focusin", tickTimeline);
    chart.addEventListener("click", (event) => event.target.closest(".timeline-bar")?.focus());
    chart.addEventListener("focusout", () => queueMicrotask(tickTimeline));
    const linked = new URLSearchParams(location.search).get("range");
    if (linked in TIMELINE_RANGES) {
      pairTimeline.range = linked;
      pairTimeline.userPickedRange = true;
      panel.querySelectorAll("[data-range]").forEach((button) =>
        button.setAttribute("aria-pressed", String(button.dataset.range === linked)));
    }
    let lastWidth = chart.clientWidth;
    window.addEventListener("resize", () => {
      if (chart.clientWidth !== lastWidth && pairTimeline.data) {
        lastWidth = chart.clientWidth;
        drawTimeline(pairTimeline, pairTimeline.data);
      }
    });
  }
  const state = pairTimeline;
  const base = `/api/pairs/${encodeURIComponent(id)}`;
  if (!state.rangeChosen) {
    state.rangeChosen = true;
    try {
      const [gaps, prices] = await Promise.all([
        getJSON(`${base}/opportunities`, AbortSignal.timeout(10000)),
        getJSON(`${base}/prices`, AbortSignal.timeout(10000)),
      ]);
      const now = Date.now();
      state.lastGap = latestGap(gaps, now);
      const newest = Math.max(state.lastGap ? timelineEnd(state.lastGap, now) : -Infinity,
        prices.last_at ? Date.parse(prices.last_at) : -Infinity);
      if (!state.userPickedRange) {
        state.range = startingRange(newest, now);
        document.querySelectorAll("#timeline [data-range]").forEach((button) =>
          button.setAttribute("aria-pressed", String(button.dataset.range === state.range)));
      }
    } catch {
      // Fall back to the default range; the normal fetch below reports any error.
    }
  }
  if (state.pendingRange === state.range) return;
  state.pendingRange = state.range;
  const request = ++state.request;
  const span = TIMELINE_RANGES[state.range];
  const since = span ? `?since=${encodeURIComponent(new Date(Date.now() - span).toISOString())}` : "";
  try {
    const [entries, prices] = await Promise.all([
      getJSON(`${base}/opportunities${since}`, AbortSignal.timeout(10000)),
      getJSON(`${base}/prices${since}`, AbortSignal.timeout(10000)),
    ]);
    if (request !== state.request) return;
    const newest = latestGap(entries, Date.now());
    if (newest && (!state.lastGap || timelineEnd(newest, Date.now()) >= timelineEnd(state.lastGap, Date.now()))) {
      state.lastGap = newest;
    }
      const signature = JSON.stringify([state.range, entries, prices.last_at, state.approved]);
    if (state.signature === signature) return;
    drawTimeline(state, { entries, prices });
    state.signature = signature;
  } catch {
    if (request === state.request && !state.data) {
      state.signature = null;
      state.chart.innerHTML = '<p class="muted">Couldn’t load the price history.</p>';
    }
  } finally {
    if (request === state.request) state.pendingRange = null;
  }
}

// ---------- Opportunities page ----------

function closedHTML(e) {
  if (e.end_reason === "open") return '<span class="open-now">Open now</span>';
  if (e.end_reason === "still_open") return '<span class="muted">Still open when the poller stopped</span>';
  if (e.end_reason === "stale") return '<span class="muted">Unknown, a feed went quiet</span>';
  return etTime(e.closed_at, false);
}

function directionHTML(direction) {
  const [first, second] = direction.split(" + ").map((side) => {
    const [ex, outcome] = side.split(" ");
    return `<span class="${ex === "kalshi" ? "k" : "p"}">${ex === "kalshi" ? "Kalshi" : "Polymarket"} ${outcome}</span>`;
  });
  return `${first}<br>${second}`;
}

async function renderClosest() {
  const body = document.getElementById("closest-body");
  const lead = document.getElementById("closest-lead");
  let c;
  try {
    c = await getJSON("/api/closest?limit=10");
  } catch (err) {
    body.innerHTML = '<tr><td colspan="7" class="muted">Can\'t load live prices from the API.</td></tr>';
    lead.textContent = "";
    return;
  }
  const rows = c.closest;
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="7" class="muted">No pair has fresh prices from both exchanges right now.</td></tr>';
    lead.textContent = "Nothing to compare yet. Is the poller running?";
  } else {
    body.innerHTML = rows.map((r) => {
      const reviewed = r.net_edge != null;
      return `
      <tr>
        <td class="pair-name"><a href="pair.html?id=${encodeURIComponent(r.id)}">${esc(r.name)}</a></td>
        <td class="nowrap">${directionHTML(r.direction)}</td>
        <td class="num">${money(r.cost)}</td>
        <td class="num${reviewed ? "" : " muted"}">${reviewed ? cents(r.fee) : "Not reviewed"}</td>
        ${reviewed ? signedCents(r.net_edge) : signedCents(r.gross_edge, "Before fees")}
        <td class="num">${!reviewed ? '<span class="muted">Unknown</span>'
          : r.short_by === 0 ? '<span class="pos">Clears it</span>' : cents(r.short_by)}</td>
        <td>${statusHTML(r.status)}</td>
      </tr>`;
    }).join("");
    const top = rows.find((r) => r.net_edge != null);
    if (c.clearing_minimum) {
      lead.textContent = `${c.clearing_minimum} of ${c.with_fees} pairs with reviewed fees clear the 1¢ minimum right now.`;
    } else if (top) {
      lead.textContent = `Nothing clears the 1¢ minimum after fees right now. The closest is ${top.name}, ` +
        `${cents(top.short_by)} short. That's normal: these markets are usually priced within fees of each other.`;
    } else {
      const best = rows[0];
      lead.textContent = `No pair has reviewed fees yet, so these are ranked by the gap before fees. ` +
        `${best.name} is closest, with YES plus NO at ${money(best.cost)}. Approve pairs on the Admin page to see edges after fees.`;
    }
  }
  const s = c.skipped;
  const left = [];
  if (s.stale) left.push(`${s.stale} with a stale price or feed`);
  if (s.no_data) left.push(`${s.no_data} waiting for data`);
  document.getElementById("closest-note").textContent =
    `Best direction per pair, at the best prices for one contract. Pairs without reviewed fees are listed last. ` +
    (left.length ? `Left out: ${left.join(", ")}.` : "");
}

async function renderOpportunities() {
  renderClosest();
  const body = document.getElementById("opps-body");
  let entries;
  try {
    entries = await getJSON("/api/opportunities?limit=100");
  } catch (err) {
    body.innerHTML = '<tr><td colspan="8" class="muted">Can\'t load the log from the API.</td></tr>';
    return;
  }
  if (!entries.length) {
    body.innerHTML = '<tr><td colspan="8" class="muted">No gaps logged yet. Real arbitrage is rare, so this can take a while.</td></tr>';
  } else {
    body.innerHTML = entries.map((e) => {
      const [cls, label] = RESULT[e.result] || ["stale", e.result];
      return `
        <tr${e.end_reason === "open" ? ' class="is-open"' : ""}>
          <td class="pair-name"><a href="pair.html?id=${encodeURIComponent(e.pair_id)}">${esc(e.name)}</a></td>
          <td class="nowrap">${directionHTML(e.direction)}</td>
          <td class="nowrap">${etTime(e.opened_at)}</td>
          <td class="nowrap">${closedHTML(e)}</td>
          <td class="num">${Number(e.max_size).toLocaleString()}</td>
          <td class="num">${cents(Number(e.best_gross_edge))}</td>
          ${signedCents(Number(e.best_net_edge))}
          <td><span class="status ${cls}">${label}</span></td>
        </tr>`;
    }).join("");
  }
  document.getElementById("opps-note").textContent =
    `Showing the ${entries.length} most recent. Times are Eastern. Updates every 10 seconds.`;
}

// ---------- Results page ----------

async function renderResults() {
  let r;
  try {
    r = await getJSON("/api/results");
  } catch (err) {
    document.getElementById("lead").textContent = "Can't load results from the API.";
    return;
  }
  const since = r.first_seen ? ` since ${etTime(r.first_seen, true, false)} ET` : "";
  document.getElementById("lead").textContent = r.gaps_before_fees
    ? `The scanner has logged ${r.gaps_before_fees} price gaps between Kalshi and Polymarket${since}. ` +
      `${r.survived_fees} were still positive after fees, and ${r.tradable} cleared the 1¢ minimum.`
    : "No gaps logged yet. Leave the poller running and check back.";
  const total = Math.max(1, r.gaps_before_fees);
  document.getElementById("bar-all").style.width = r.gaps_before_fees ? "100%" : "0%";
  document.getElementById("bar-survived").style.width = `${(100 * r.survived_fees / total).toFixed(1)}%`;
  document.getElementById("count-all").textContent = r.gaps_before_fees;
  document.getElementById("count-survived").textContent = r.survived_fees;
  document.getElementById("bar-depth").style.width = `${(100 * r.survived_at_depth / total).toFixed(1)}%`;
  document.getElementById("count-depth").textContent = r.survived_at_depth;
  document.getElementById("depth-label").textContent = `Survived fees with at least ${r.min_executable_contracts} contracts`;
  document.getElementById("depth-note").textContent = r.gaps_before_fees
    ? `${r.survived_fees_pct}% of gaps survived fees, and ${r.survived_at_depth_pct}% did with enough contracts to actually place an order. ` +
      `${r.tradable_at_depth} of those also cleared the 1¢ minimum.`
    : "";
  document.getElementById("stat-simple").textContent = pctText(r.median_annualized_pct);
  document.getElementById("stat-compounded").textContent = pctText(r.median_compounded_pct);
  const life = r.lifespans;
  document.getElementById("life-median").textContent = life.gaps
    ? (life.median_seconds == null ? "Over half still open" : secondsText(life.median_seconds))
    : "None";
  document.getElementById("life-closed").textContent = life.seen_closing;
  document.getElementById("life-lost").textContent = life.lost_track;
  document.getElementById("life-checkpoints").innerHTML = life.gaps
    ? life.still_open_after.map((c) => `
        <div class="funnel-row">
          <span>Still open after ${secondsText(c.seconds)}</span>
          <div class="funnel-bar"><span style="width:${c.pct}%"></span></div>
          <span class="funnel-count">${c.pct}%</span>
        </div>`).join("")
    : '<p class="muted">No gaps logged yet.</p>';
  document.getElementById("survivors-h").textContent = `How big the ${r.survived_fees} survivors were`;
  document.getElementById("stat-edge").textContent = r.median_net_edge == null ? "None" : cents(r.median_net_edge, 2);
  document.getElementById("stat-size").textContent = r.median_size == null ? "None" : `${Math.round(r.median_size).toLocaleString()} pairs`;
  document.getElementById("stat-profit").textContent = money(r.median_profit);
  document.getElementById("stat-largest").textContent = money(r.largest_profit);
  document.getElementById("fee-note").textContent =
    `Fees come from ${r.fee_model}. ${r.open_now} gap${r.open_now === 1 ? " is" : "s are"} open right now.`;
}

// ---------- start ----------

const PAGES = {
  pairs: [renderPairs, 5000],
  pair: [renderPair, 5000],
  opportunities: [renderOpportunities, 10000],
  results: [renderResults, 15000],
};

document.addEventListener("DOMContentLoaded", () => {
  updateFeed();
  setInterval(updateFeed, 5000);
  setInterval(tickAges, 1000);
  if (document.body.dataset.page === "pair") setInterval(tickTimeline, 1000);
  const page = PAGES[document.body.dataset.page];
  if (page) {
    const [render, every] = page;
    render();
    setInterval(render, every);
  }
});
