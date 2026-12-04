"use strict";

const columns = [
  ["pos", "POS", "Position", 1.5], ["min", "MIN", "Minutes", 2.6],
  ["pts", "PTS", "Points", 1.55], ["reb", "REB", "Rebounds", 1.55],
  ["ast", "AST", "Assists", 1.55], ["pf", "PF", "Personal fouls", 1.3],
  ["stl", "STL", "Steals", 1.55], ["blk", "BLK", "Blocks", 1.55],
  ["tov", "TO", "Turnovers", 1.5], ["oreb", "OREB", "Offensive rebounds", 2.45],
  ["dreb", "DREB", "Defensive rebounds", 2.45], ["fg", "FG", "Field goals", 3.45],
  ["three", "3PT", "Three-pointers", 3.45], ["ft", "FT", "Free throws", 3.45],
  ["pm", "+/−", "Plus/minus", 1.95],
];
const statNames = {
  PTS: "Points", REB: "Rebounds", AST: "Assists", PF: "Personal fouls",
  STL: "Steals", BLK: "Blocks", TO: "Turnovers", OREB: "Offensive rebounds",
  DREB: "Defensive rebounds", FGM: "Field goals made", FGA: "Field goal attempts",
  "3PM": "Three-pointers made", "3PA": "Three-point attempts",
  FTM: "Free throws made", FTA: "Free throw attempts",
};
const defaults = {
  columns: columns.slice(0, 7).map(([key]) => key), players: "court",
  width: "3", refresh: "10", theme: "dark", filter: "all", pin: null,
};
const storageKey = "nba-live-tracker.preferences.v2";
const ET = "America/New_York";
const timeFormat = new Intl.DateTimeFormat([], {hour: "numeric", minute: "2-digit", timeZone: ET});
const timeSeconds = new Intl.DateTimeFormat([], {hour: "numeric", minute: "2-digit", second: "2-digit", timeZone: ET});
const dateFormat = new Intl.DateTimeFormat([], {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"});
const recentDate = new Intl.DateTimeFormat([], {month: "short", day: "numeric", timeZone: "UTC"});
const demo = new URLSearchParams(location.search).get("demo") === "1";

function preferences() {
  try {
    const stored = localStorage.getItem(storageKey);
    const saved = JSON.parse(stored || localStorage.getItem("nba-live-tracker.preferences.v1"));
    const migrate = !stored && Boolean(saved);
    const result = {...defaults};
    for (const [key, choices] of Object.entries({
      players: ["starters", "court", "all"], width: ["2", "3", "4"],
      refresh: ["10", "15", "30", "60"], theme: ["light", "dark"],
      filter: ["all", "live", "upcoming", "final"],
    })) {
      if (choices.includes(saved?.[key])) result[key] = saved[key];
    }
    if (Array.isArray(saved?.columns)) {
      result.columns = columns.map(([key]) => key).filter(key => saved.columns.includes(key));
    }
    if (migrate) {
      result.players = "court";
      if (!result.columns.includes("stl")) result.columns.push("stl");
    }
    if (typeof saved?.pin === "string") result.pin = saved.pin;
    return result;
  } catch {
    return {...defaults};
  }
}

const prefs = preferences();
const byId = id => document.getElementById(id);
const gamesNode = byId("games");
const searchNode = byId("search-results");
const search = byId("search");
const playerSelect = byId("players");
const datePicker = byId("slate-date");
const changePlayer = byId("change-player");
const changeTeam = byId("change-team");
const changeStat = byId("change-stat");
const courtOption = playerSelect.querySelector('[value="court"]');
const cards = new Map();
const searchCards = new Map();
const averageLookups = new Map();
const changeRows = new Map();
let changeState = {session: null, revision: -1, changes: []};
let changeStream;
const gameViews = new WeakMap();
const pendingLayouts = new Set();
let layoutFrame;
const gameResize = new ResizeObserver(entries => {
  for (const entry of entries) queueGameLayout(gameViews.get(entry.target));
});
let activeView = "games";
let selectedDate = "";
let datedGameFilter = "all";
let snapshot;
let localError;
let timer;
let requestController;

function save() {
  try {
    localStorage.setItem(storageKey, JSON.stringify(prefs));
  } catch {
    // The controls also work when browser storage is disabled.
  }
}

function make(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

function setText(node, value) {
  const text = String(value);
  if (node.textContent !== text) node.textContent = text;
}

function setAttr(node, key, value) {
  const text = String(value);
  if (node.getAttribute(key) !== text) node.setAttribute(key, text);
}

function setHidden(node, value) {
  if (node.hidden !== value) node.hidden = value;
}

function duration(value) {
  if (value == null) return "—";
  return Math.floor(value / 60) + ":" + String(value % 60).padStart(2, "0");
}

function formatStat(value, key, wholeMinutes) {
  if (value == null) return "—";
  if (key === "min") return wholeMinutes ? String(Math.floor(value / 60)) : duration(value);
  if (Array.isArray(value)) return value.join(key === "three" ? "/" : "–");
  if (key === "pm" && value > 0) return "+" + value;
  return String(value);
}

function difference(previous, next) {
  if (typeof previous === "number" && typeof next === "number") return next - previous;
  if (Array.isArray(previous) && Array.isArray(next)) return next[0] - previous[0] || next[1] - previous[1];
  return 0;
}

function pulse(node, change) {
  clearTimeout(node.highlightTimer);
  node.classList.remove("increase", "decrease");
  // Restart this cell's animation even when successive updates move in the same direction.
  void node.offsetWidth;
  node.classList.add(change > 0 ? "increase" : "decrease");
  node.highlightTimer = setTimeout(() => node.classList.remove("increase", "decrease"), 2450);
}

function recordScore(node, value) {
  const change = difference(node.previous, value);
  setText(node, value ?? "—");
  if (change) pulse(node, change);
  node.previous = value;
}

function normalizeSearch(value) {
  return value.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase().trim();
}

function formatClock(value) {
  if (value == null) return "";
  if (value < 60 && value % 1) return "0:" + value.toFixed(1).padStart(4, "0");
  return duration(Math.floor(value));
}

function makeScore(side) {
  const element = make("div", "team-score " + side);
  const logo = make("img", "team-logo");
  logo.alt = "";
  logo.hidden = true;
  logo.addEventListener("error", () => { logo.hidden = true; });
  const name = make("span", "score-team");
  const score = make("strong", "score");
  element.append(logo, name, score);
  return {element, logo, name, score};
}

function teamLogoUrl(team) {
  const espnLogo = typeof team.logo === "string" && /^https:\/\/a\.espncdn\.com\/i\/teamlogos\/nba\/[a-z0-9_/-]+\.png$/.test(team.logo);
  const nbaLogo = snapshot.mode !== "espn" && Number.isInteger(team.id) && team.id > 0;
  return espnLogo ? team.logo : nbaLogo ? "https://cdn.nba.com/logos/nba/" + team.id + "/global/L/logo.svg" : "";
}

function updateScore(view, team, showName) {
  const url = teamLogoUrl(team);
  if (url && view.logo.getAttribute("src") !== url) {
    view.logo.hidden = false;
    view.logo.src = url;
  } else if (!url) {
    view.logo.hidden = true;
    view.logo.removeAttribute("src");
  }
  setText(view.name, (showName && team.nickname) || team.code || team.name);
  setAttr(view.name, "title", team.name);
  recordScore(view.score, team.score);
}

function queueGameLayout(view) {
  if (!view) return;
  pendingLayouts.add(view);
  if (layoutFrame != null) return;
  layoutFrame = requestAnimationFrame(() => {
    layoutFrame = null;
    const decisions = [];
    for (const game of pendingLayouts) {
      const available = game.teams.clientWidth;
      if (!available) continue;
      const teamWidth = (available - 1) / 2;
      const single = game.teams.dataset.singleTeam === "true";
      const stack = !single && [game.away, game.home].some(team =>
        !team.scroll.hidden && parseFloat(getComputedStyle(team.table).minWidth) > teamWidth + 1);
      decisions.push([game.teams, stack]);
    }
    pendingLayouts.clear();
    for (const [teams, stack] of decisions) setAttr(teams, "data-stack-teams", stack);
  });
}
function createTeam(gameId, side) {
  const element = make("section", "team");
  const header = make("div", "team-bar");
  const title = make("h3");
  const bench = make("button", "bench");
  const bodyId = "players-" + gameId + "-" + side;
  const expandedModes = new Set();
  bench.type = "button";
  bench.setAttribute("aria-controls", bodyId);
  bench.addEventListener("click", () => {
    if (expandedModes.has(view.playerMode)) expandedModes.delete(view.playerMode);
    else expandedModes.add(view.playerMode);
    render();
  });
  header.append(title, bench);
  const scroll = make("div", "table-scroll");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  const table = make("table");
  const head = make("thead");
  const headers = make("tr");
  const nameHeader = make("th", "player-cell", "PLAYER");
  nameHeader.scope = "col";
  headers.append(nameHeader);
  const statHeaders = new Map();
  for (const [key, label, help] of columns) {
    const cell = make("th", "", label);
    cell.scope = "col";
    cell.title = key === "three" ? "Three-pointers made / attempted. Averages show makes per game." : help;
    cell.dataset.column = key;
    statHeaders.set(key, cell);
    headers.append(cell);
  }
  head.append(headers);
  const body = make("tbody");
  body.id = bodyId;
  table.append(head, body);
  scroll.append(table);
  const empty = make("p", "team-empty");
  element.append(header, scroll, empty);
  const view = {element, title, bench, scroll, table, body, empty, statHeaders,
    expandedModes, rows: new Map(), statsWidth: null};
  return view;
}

function createRow(body, id) {
  const element = make("tr");
  element.dataset.player = id;
  const cell = make("td", "player-cell");
  const display = make("span", "player-info");
  const indicator = make("i", "court-icon unknown");
  indicator.setAttribute("role", "img");
  const name = make("span", "player-name");
  const availability = make("span", "player-availability");
  const role = make("span", "role");
  const label = make("span", "player-label");
  label.append(name, document.createTextNode(" "), availability);
  display.append(indicator, label, role);
  cell.append(display);
  element.append(cell);
  const values = new Map();
  for (const [key] of columns) {
    const stat = make("td");
    stat.dataset.column = key;
    values.set(key, stat);
    element.append(stat);
  }
  body.append(element);
  return {element, indicator, name, availability, role, values};
}

function playerTooltip(name, jersey) {
  return jersey == null ? name : name + " · #" + jersey;
}

function updateRow(row, player, status, fault) {
  const onCourt = fault ? null : player.onCourt;
  const indicator = player.out ? "out" : onCourt === true ? "on" : onCourt === false ? "off" : "unknown";
  const state = {on: "Currently on court", off: "Confirmed off court", unknown: "On-court status unavailable", out: "Reported out"}[indicator];
  setHidden(row.availability, !player.out);
  setText(row.availability, player.out ? "OUT" : "");
  setAttr(row.availability, "title", player.out ? player.outReason || "Reported out" : "");
  if (!row.indicator.classList.contains(indicator)) row.indicator.className = "court-icon " + indicator;
  setAttr(row.indicator, "title", state);
  setAttr(row.indicator, "aria-label", state);
  setText(row.name, player.name);
  setAttr(row.name, "title", playerTooltip(player.name, player.jersey));

  const role = status === "final" && player.played === false ? "DNP" :
    player.starter === true ? "S" : player.starter === false ? "B" : "";
  const roles = {DNP: "Did not play", S: "Starter", B: "Bench"};
  setText(row.role, role);
  setAttr(row.role, "title", (roles[role] || "Role unavailable") + (player.reason && role === "DNP" ? " · " + player.reason : ""));
  setAttr(row.role, "aria-label", roles[role] || "Role unavailable");
  setAttr(row.element, "data-role", role);

  for (const [key, node] of row.values) {
    const value = key === "pos" ? player.position : player.stats[key];
    const change = difference(node.previous, value);
    setText(node, formatStat(value, key, player.wholeMinutes));
    if (change && !node.hidden && !row.element.hidden && !row.element.closest("[hidden]")) pulse(node, change);
    node.previous = value;
    setHidden(node, !prefs.columns.includes(key));
  }
}

function createDetailRow(anchor, className, heading) {
  const element = make("tr", className);
  const header = make("th", "player-cell");
  header.scope = "row";
  const label = make("span", "season-label", heading);
  const detail = make("small", "season-detail");
  header.append(label, detail);
  element.append(header);
  const values = new Map();
  for (const [key] of columns) {
    const stat = make("td");
    stat.dataset.column = key;
    values.set(key, stat);
    element.append(stat);
  }
  anchor.after(element);
  return {element, header, label, detail, values};
}

function formatAverage(value, key) {
  if (key === "pos") return "";
  if (value == null) return "—";
  if (Array.isArray(value)) {
    if (key === "three") return value[0].toFixed(1);
    return value.map(part => part.toFixed(1)).join("–");
  }
  return (key === "pm" && value > 0 ? "+" : "") + value.toFixed(1);
}

function updateAverageRow(playerRow, lookup) {
  if (!lookup) {
    if (playerRow.average) setHidden(playerRow.average.element, true);
    return;
  }
  const row = playerRow.average ??= createDetailRow(playerRow.element, "season-average", "Season avg");
  const average = lookup.result?.average;
  setHidden(row.element, false);
  const detail = average ? average.season + " · " + average.games + " GP" :
    !lookup.result ? "Loading…" : lookup.result.error ? "Unavailable" : "No season data";
  setText(row.detail, detail);
  setAttr(row.header, "title", average ?
    average.season + " regular-season averages per game · " + average.games + " games · " + average.source :
    lookup.result?.error || detail);
  for (const [key, node] of row.values) {
    setHidden(node, !prefs.columns.includes(key));
    setText(node, average ? formatAverage(average.stats[key], key) : "");
  }
}

function formatRecent(value, key) {
  if (key === "pos") return "";
  if (value == null) return "—";
  if (Array.isArray(value)) return value.join(key === "three" ? "/" : "–");
  return (key === "pm" && value > 0 ? "+" : "") + value;
}

function updateRecentRows(playerRow, lookup) {
  const rows = playerRow.recent ??= [];
  if (!lookup?.showHistory) {
    for (const row of rows) setHidden(row.element, true);
    return;
  }
  const recent = lookup.history;
  const games = recent?.games || [];
  const entries = games.map(game => ({
    title: recentDate.format(new Date(game.date + "T00:00:00Z")) + " " + game.opponent,
    stats: game.stats, kind: "recent-game",
  }));
  if (games.length) {
    entries.push({title: "Last " + games.length + " avg", stats: recent.average, kind: "recent-average"});
  } else {
    entries.push({title: "Recent games", detail: recent?.error || (recent ? "No completed games" : "Loading…"),
      kind: "recent-game"});
  }
  for (const [i, entry] of entries.entries()) {
    const anchor = i ? rows[i - 1].element : playerRow.average.element;
    const row = rows[i] ??= createDetailRow(anchor, entry.kind, entry.title);
    setAttr(row.element, "class", entry.kind);
    setText(row.label, entry.title);
    setText(row.detail, entry.detail || "");
    setHidden(row.detail, !entry.detail);
    setHidden(row.element, false);
    for (const [key, node] of row.values) {
      setHidden(node, !prefs.columns.includes(key));
      const format = entry.kind === "recent-average" ? formatAverage : formatRecent;
      setText(node, entry.stats ? format(entry.stats[key], key) : "");
    }
  }
  for (let i = entries.length; i < rows.length; i++) setHidden(rows[i].element, true);
}

function selectedPlayerMode(status) {
  return status === "final" && prefs.players === "court" ? "starters" : prefs.players;
}

function updateTeam(view, team, game, query) {
  const playerMode = selectedPlayerMode(game.status);
  view.playerMode = playerMode;
  const lineupAvailable = !localError && team.lineupAvailable;
  setText(view.title, team.nickname || team.code || team.name);
  const tableLabel = (team.name || team.code) + " player statistics";
  setAttr(view.table, "aria-label", tableLabel);
  setAttr(view.scroll, "aria-label", tableLabel + " scrolling area");
  const averagesVisible = Boolean(query) && team.players.some(player =>
    averageLookups.has(player.id) && playerMatches(player, query));
  const widths = columns.map(([key, , , width]) => {
    if (!averagesVisible || key === "pos") return [key, width];
    return [key, Math.max(width, ["fg", "three", "ft"].includes(key) ? 4.1 : 2.15)];
  });
  const totalWidth = widths.reduce((total, [key, width]) => prefs.columns.includes(key) ? total + width : total, 0);
  if (view.statsWidth !== totalWidth) {
    view.statsWidth = totalWidth;
    view.table.style.setProperty("--stats-width", totalWidth.toFixed(2) + "rem");
    for (const [key, width] of widths) {
      view.statHeaders.get(key).style.setProperty("--column-share", width / Math.max(totalWidth, 1));
    }
  }
  const isBench = player => playerMode === "court" ?
    lineupAvailable && player.onCourt === false :
    game.status === "final" ? player.starter !== true : player.starter === false;
  const benchCount = team.players.filter(isBench).length;
  const isExpanded = view.expandedModes.has(playerMode);
  setHidden(view.bench, playerMode === "all" || !benchCount || Boolean(query));
  setAttr(view.bench, "aria-expanded", isExpanded);
  setAttr(view.bench, "aria-label", (isExpanded ? "Collapse " : "Expand ") + team.name + " bench");
  setText(view.bench, isExpanded ? "− Bench " + benchCount : "+ Bench " + benchCount);
  for (const [key, header] of view.statHeaders) setHidden(header, !prefs.columns.includes(key));

  let matches = 0;
  const seen = new Set();
  for (const player of team.players) {
    seen.add(player.id);
    let row = view.rows.get(player.id);
    if (!row) {
      row = createRow(view.body, player.id);
      view.rows.set(player.id, row);
    }
    const visible = query ? playerMatches(player, query) :
      playerMode === "all" || (isExpanded && isBench(player)) ||
      (playerMode === "court" && lineupAvailable && player.onCourt === true) ||
      (playerMode === "starters" && player.starter === true);
    setHidden(row.element, !visible);
    if (visible) matches++;
    updateRow(row, player, game.status, localError);
    const lookup = visible && query ? averageLookups.get(player.id) : null;
    setAttr(row.element, "data-focus-live", Boolean(query) && visible);
    updateAverageRow(row, lookup);
    updateRecentRows(row, lookup);
  }
  for (const [id, row] of view.rows) {
    if (!seen.has(id)) {
      setHidden(row.element, true);
      updateAverageRow(row, null);
      updateRecentRows(row, null);
    }
  }
  setHidden(view.scroll, !matches);
  const gameInProgress = game.status === "live";
  const reason = !team.players.length ? "Waiting for player statistics" :
    query ? "No matching players" :
    playerMode === "court" ? (gameInProgress ? "On-court lineup unavailable" : "No active lineup") :
    "Starters unavailable";
  setHidden(view.empty, Boolean(matches));
  if (!matches) setText(view.empty, reason);
}

function gameClock(game) {
  if (game.status === "upcoming") {
    if (game.statusText && !/^\d|scheduled|pre.game/i.test(game.statusText)) return game.statusText;
    return game.startsAt ? timeFormat.format(new Date(game.startsAt)) + " ET" : "Time TBD";
  }
  if (game.status === "final") return game.period > 4 ? "OT" + (game.period > 5 ? game.period - 4 : "") : "";
  if (/half.?time/i.test(game.statusText)) return "Halftime";
  const period = game.period > 4 ? "OT" + (game.period > 5 ? game.period - 4 : "") : game.period ? "Q" + game.period : "";
  return [period, formatClock(game.clock)].filter(Boolean).join(" · ") || "Clock unavailable";
}

function createCard(game, parent = gamesNode, instance = game.id) {
  const searchResult = parent === searchNode;
  const element = make("article", "game");
  element.dataset.game = game.id;
  const header = make("header", "game-heading");
  const awayScore = makeScore("away");
  const homeScore = makeScore("home");
  const meta = make("div", "game-meta");
  const status = make("span", "game-status");
  const clock = make("span", "game-clock");
  const pin = make("button", "pin", "☆");
  pin.type = "button";
  pin.addEventListener("click", () => {
    const previous = prefs.pin;
    prefs.pin = previous === game.id ? null : game.id;
    if (previous) {
      const card = cards.get(previous);
      const next = [...cards.keys()].slice([...cards.keys()].indexOf(previous) + 1)
        .map(id => cards.get(id)).find(view => view.element.parentNode === gamesNode);
      if (card) gamesNode.insertBefore(card.element, next?.element ?? null);
    }
    if (prefs.pin) gamesNode.prepend(element);
    save();
    render();
    pin.focus({preventScroll: true});
  });
  meta.append(status, clock);
  header.append(awayScore.element, meta, homeScore.element, pin);
  const message = make("p", "game-message");
  const teams = make("div", "teams");
  const away = createTeam(instance, "away");
  const home = createTeam(instance, "home");
  teams.append(away.element, home.element);
  element.append(header, message, teams);
  if (searchResult) setHidden(pin, true);
  if (!searchResult && prefs.pin === game.id) parent.prepend(element);
  else parent.append(element);
  const view = {element, awayScore, homeScore, status, clock, pin, message, teams, away, home};
  gameViews.set(teams, view);
  gameResize.observe(teams);
  return view;
}

function updateCard(view, game, query) {
  setAttr(view.element, "data-status", game.status);
  setAttr(view.element, "aria-label", game.away.name + " at " + game.home.name);
  updateScore(view.awayScore, game.away, game.status === "upcoming");
  updateScore(view.homeScore, game.home, game.status === "upcoming");
  const clock = gameClock(game);
  setText(view.clock, clock);
  setHidden(view.clock, !clock);
  setAttr(view.clock, "title", game.boxUpdated ? clock + " · Box score updated " + timeSeconds.format(new Date(game.boxUpdated)) + " ET" : clock);
  setText(view.status, game.status === "final" ? "Final" : game.status === "upcoming" ? "Upcoming" : "Live");
  const pinned = prefs.pin === game.id;
  setText(view.pin, pinned ? "★" : "☆");
  setAttr(view.pin, "aria-pressed", pinned);
  setAttr(view.pin, "aria-label", (pinned ? "Unpin " : "Pin ") + game.away.code + " at " + game.home.code);
  setAttr(view.pin, "title", pinned ? "Unpin game" : "Pin game");

  const hasRoster = Boolean(game.away.players.length || game.home.players.length);
  const showTables = hasRoster || game.status !== "upcoming";
  setHidden(view.teams, !showTables);
  if (showTables) {
    const awayMatches = !query || game.away.players.some(player => playerMatches(player, query));
    const homeMatches = !query || game.home.players.some(player => playerMatches(player, query));
    const fullWidth = awayMatches !== homeMatches;
    setAttr(view.teams, "data-single-team", fullWidth);
    setHidden(view.away.element, !awayMatches);
    setHidden(view.home.element, !homeMatches);
    if (awayMatches) updateTeam(view.away, game.away, game, query);
    if (homeMatches) updateTeam(view.home, game.home, game, query);
    queueGameLayout(view);
  }
  const message = game.boxStale ? (hasRoster ? "Stale box score · " : "Box score unavailable · ") + (game.boxError || "Feed update overdue") : "";
  setHidden(view.message, !message);
  if (message) setText(view.message, message);
}

function playerMatches(player, query) {
  return normalizeSearch(player.name).includes(query) || normalizeSearch(player.shortName).includes(query);
}

function renderStatus() {
  const source = byId("source");
  const mode = snapshot?.mode || (demo ? "mock" : selectedDate ? "espn" : "nba");
  setAttr(source, "data-mode", mode);
  setText(source, selectedDate ? "ESPN schedule" : mode === "mock" ? "Fixture preview" : mode === "espn" ? "ESPN fallback" : "NBA CDN");
  const day = selectedDate || snapshot?.date;
  setText(byId("game-date"), day ? dateFormat.format(new Date(day + "T00:00:00Z")) + " · ET" : "");
  if (day && document.activeElement !== datePicker && datePicker.value !== day) datePicker.value = day;
  if (snapshot?.calendarDate) setAttr(datePicker, "max", snapshot.calendarDate);
  const error = localError || snapshot?.scoreboardError;
  const stale = snapshot?.scoreboardStale;
  const lastRefresh = snapshot?.lastSuccess;
  const boxIssues = (snapshot?.games || []).filter(game => game.boxStale).length;
  let label = mode === "mock" ? "Simulated feed" : "Feed connected";
  if (!lastRefresh) label = "Connecting to feed";
  if (boxIssues) label = boxIssues + (boxIssues === 1 ? " box score delayed" : " box scores delayed");
  if (stale) label = lastRefresh ? "Stale scoreboard" : "Scoreboard unavailable";
  if (error) label = localError ? "Dashboard connection lost" : label;
  if (selectedDate) label = error ? "Schedule unavailable" : boxIssues ?
    boxIssues + (boxIssues === 1 ? " box score unavailable" : " box scores unavailable") :
    snapshot ? "Schedule loaded" : "Loading slate";
  setText(byId("feed-label"), label);
  setAttr(byId("feed-state"), "data-tone", error || stale || boxIssues || mode === "mock" ? "warn" : lastRefresh ? "ok" : "idle");
  const lastRefreshLabel = lastRefresh
    ? (selectedDate ? "Loaded " : "Scoreboard updated ") + timeSeconds.format(new Date(lastRefresh)) + " ET"
    : selectedDate ? "" : "No successful refresh yet";
  setText(byId("last-refresh"), lastRefreshLabel);
  setHidden(byId("last-refresh"), !lastRefreshLabel);
  setHidden(byId("feed-divider"), !lastRefreshLabel);
  const notices = [
    mode === "mock" ? "Simulated games and statistics for layout testing." : snapshot?.sourceNote,
    error && (lastRefresh && !selectedDate ? error + " · Showing the last successful snapshot." : error),
  ].filter(Boolean);
  setHidden(byId("notice"), !notices.length);
  if (notices.length) setText(byId("notice"), notices.join(" "));
}

async function fetchAverage(lookup) {
  try {
    const response = await fetch("/api/averages/" + encodeURIComponent(lookup.id), {
      cache: "no-store", signal: AbortSignal.any([lookup.controller.signal, AbortSignal.timeout(6500)]),
    });
    if (!response.ok) throw new Error("Season averages request failed");
    lookup.result = await response.json();
  } catch {
    lookup.result = {error: "Season averages temporarily unavailable"};
  }
  if (averageLookups.get(lookup.id) === lookup) render();
}

async function fetchRecent(lookup) {
  try {
    const url = "/api/recent-games/" + encodeURIComponent(lookup.id) + "?exclude=" + encodeURIComponent(lookup.gameId);
    const response = await fetch(url, {
      cache: "no-store", signal: AbortSignal.any([lookup.controller.signal, AbortSignal.timeout(6500)]),
    });
    if (!response.ok) throw new Error("Recent games request failed");
    lookup.history = await response.json();
  } catch {
    lookup.history = {games: [], error: "Recent games temporarily unavailable"};
  }
  if (averageLookups.get(lookup.id) === lookup) render();
}

function searchMatches(slate, query, gameFilter) {
  const matches = new Map();
  if (query.length < 2) return matches;
  const preferred = {live: 3, final: 2, upcoming: 1};
  for (const game of slate) {
    if (gameFilter !== "all" && gameFilter !== game.status) continue;
    for (const side of ["away", "home"]) {
      for (const player of game[side].players) {
        const previous = matches.get(player.id);
        if (playerMatches(player, query) && (!previous || preferred[game.status] > preferred[previous.game.status])) {
          matches.set(player.id, {game, side, player});
        }
      }
    }
  }
  return matches;
}

function syncAverages(matches, query) {
  const matchedIds = new Map();
  if (!selectedDate && query.length >= 2 && matches.size <= 4) {
    for (const [id, entry] of matches) matchedIds.set(id, entry.game.id);
  }
  for (const [id, lookup] of averageLookups) {
    if (!matchedIds.has(id) || matchedIds.get(id) !== lookup.gameId || lookup.mode !== snapshot.mode) {
      clearTimeout(lookup.timer);
      clearTimeout(lookup.historyTimer);
      lookup.controller.abort();
      averageLookups.delete(id);
    }
  }
  for (const [id, gameId] of matchedIds) {
    let lookup = averageLookups.get(id);
    if (!lookup) {
      lookup = {id, gameId, mode: snapshot.mode, controller: new AbortController()};
      averageLookups.set(id, lookup);
      if (demo) lookup.result = {error: "Season averages are unavailable in fixture preview"};
      else lookup.timer = setTimeout(() => fetchAverage(lookup), 300);
    }
    lookup.showHistory = matchedIds.size === 1 && !demo;
    if (lookup.showHistory && lookup.historyTimer == null) {
      lookup.historyTimer = setTimeout(() => fetchRecent(lookup), 300);
    }
  }
}

function changePerson(player, values, base, pending, amount, direction, jersey) {
  const person = make("div", "change-person");
  person.dataset.direction = direction;
  const given = direction !== "taken";
  const marker = make("span", "change-marker", given ? "✓" : "×");
  marker.setAttribute("aria-hidden", "true");

  const identity = make("div", "change-identity");
  const role = direction === "late" ? "Credited to" : given ? "Given to" : "Taken from";
  const name = make("strong", "change-name", player.name);
  if (jersey != null) name.title = playerTooltip(player.name, jersey);
  identity.append(make("span", "change-role", role), name);

  const numbers = make("div", "change-numbers");
  const totals = make("span", "change-values");
  if (values) {
    totals.setAttribute("aria-label", values[0] + " before, " + values[1] + " after");
    totals.append(document.createTextNode(values[0] + " → "), make("b", "change-after", values[1]));
  } else {
    totals.classList.add("change-count-note");
    totals.textContent = (base == null ? "" : base + " before · ") +
      (pending ? "Awaiting updated total" : "Updated total unavailable");
  }
  const delta = make("strong", "change-delta", (given ? "+" : "−") + amount);
  numbers.append(totals, delta);
  person.append(marker, identity, numbers);
  return person;
}

function changePlay(play, observedAt, label) {
  const period = play.period <= 4 ? "Q" + play.period : "OT" + (play.period === 5 ? "" : play.period - 4);
  const context = [period + " " + play.clock];
  if (play.number) context.push("Play #" + play.number);
  if (label === "REB" && play.type) context.push(play.type);
  const seconds = Math.floor((Date.parse(observedAt) - Date.parse(play.recordedAt)) / 1000);
  if (seconds >= 0) {
    const minutes = Math.floor(seconds / 60);
    const delay = (minutes ? minutes + "m " : "") + seconds % 60 + "s";
    context.push("Detected " + delay + " after play");
  }
  return make("span", "change-play", context.join(" · "));
}

function createChange(change, logoUrl, jerseys) {
  const rebound = change.stats.find(stat => stat.label === "REB");
  return change.stats.filter(stat => {
    // One confirmed rebound is recorded under both the total and the rebound type.
    return !((stat.label === "DREB" || stat.label === "OREB") && rebound?.plays?.length &&
      stat.plays?.length === rebound.plays.length &&
      stat.plays.every((play, index) => play.id === rebound.plays[index].id));
  }).map(stat => {
    const row = make("li", "change-entry");
    row.dataset.changeId = String(change.id);
    const header = make("div", "change-header");
    const summary = make("div", "change-summary");
    const late = !change.from;
    const kind = late ? "Late credit" : stat.playRevised ? "Play revised" : "Possible transfer";
    summary.append(make("h3", "", statNames[stat.label] || stat.label),
      make("span", "change-kind", kind));

    const game = make("div", "change-meta");
    if (logoUrl) {
      const logo = make("img", "change-logo");
      logo.alt = change.team;
      logo.addEventListener("error", () => { logo.hidden = true; });
      logo.src = logoUrl;
      game.append(logo);
    }
    const time = make("time", "", timeSeconds.format(new Date(change.observedAt)) + " ET");
    time.dateTime = change.observedAt;
    game.append(make("strong", "", change.matchup), time);
    header.append(summary, game);
    row.append(header);

    const people = make("div", "change-people");
    if (late) people.dataset.single = "true";
    else people.append(changePerson(change.from, stat.fromValues, stat.fromBase, stat.boxPending, stat.amount, "taken", jerseys.from));
    people.append(changePerson(change.to, stat.toValues, stat.toBase, stat.boxPending, stat.amount,
      late ? "late" : "given", jerseys.to));
    row.append(people);
    if (stat.plays?.length) {
      const plays = make("div", "change-plays");
      plays.append(...stat.plays.map(play => changePlay(play, change.observedAt, stat.label)));
      row.append(plays);
    }
    return row;
  });
}

function acceptChanges(update) {
  if (!Array.isArray(update?.changes)) return;
  if (update.changeSession === changeState.session && update.changeRevision < changeState.revision) return;
  changeState = {session: update.changeSession, revision: update.changeRevision, changes: update.changes};
}

function matchCorrectionPlayer(player, query) {
  if (!player) return false;
  const name = normalizeSearch(player.name);
  return name.includes(query) || name.replace(/^(\S)\S* /, "$1. ").includes(query);
}

function renderChanges() {
  const changes = selectedDate ? snapshot?.changes || [] : changeState.changes;
  const count = byId("change-count");
  setText(count, changes.length);
  setHidden(count, !changes.length);
  if (activeView !== "changes") return;
  const list = byId("change-list");
  const logoUrls = new Map();
  const teamNames = new Map();
  const games = new Map();
  for (const game of snapshot?.games || []) {
    games.set(game.id, game);
    for (const team of [game.away, game.home]) {
      const url = teamLogoUrl(team);
      if (url) logoUrls.set(team.code, url);
      teamNames.set(team.code, team.name || team.code);
    }
  }
  const teams = [...new Set(changes.map(change => change.team).filter(Boolean))].sort();
  const teamOptions = teams.map(code => [code, teamNames.get(code) || code]);
  const teamSignature = JSON.stringify(teamOptions);
  if (changeTeam.dataset.options !== teamSignature && (!selectedDate || snapshot)) {
    const previous = changeTeam.value;
    changeTeam.replaceChildren(new Option("All teams", ""), ...teamOptions.map(([code, name]) => new Option(name, code)));
    changeTeam.value = teams.includes(previous) ? previous : "";
    changeTeam.dataset.options = teamSignature;
  }

  const playerQuery = normalizeSearch(changePlayer.value);
  const teamFilter = changeTeam.value;
  const statFilter = changeStat.value;
  const shown = [];
  for (const change of changes) {
    if (teamFilter && change.team !== teamFilter) continue;
    if (playerQuery && !matchCorrectionPlayer(change.from, playerQuery) && !matchCorrectionPlayer(change.to, playerQuery)) continue;
    const stats = statFilter ? change.stats.filter(stat => stat.label === statFilter) : change.stats;
    if (stats.length) shown.push(stats === change.stats ? change : {...change, stats});
  }

  const ids = new Set(shown.map(change => change.observedAt + "/" + change.id));
  for (const [id, entry] of changeRows) {
    if (ids.has(id)) continue;
    for (const row of entry.rows) row.remove();
    changeRows.delete(id);
  }
  let next = null;
  for (const change of [...shown].reverse()) {
    const id = change.observedAt + "/" + change.id;
    const logoUrl = logoUrls.get(change.team);
    const game = games.get(change.gameId);
    const team = [game?.away, game?.home].find(team => team?.code === change.team);
    const jerseys = {
      from: team?.players.find(player => player.id === change.from?.id)?.jersey,
      to: team?.players.find(player => player.id === change.to.id)?.jersey,
    };
    const signature = JSON.stringify([change, logoUrl, jerseys]);
    const current = changeRows.get(id);
    let rows = current?.rows;
    if (current?.signature !== signature) {
      for (const row of rows || []) row.remove();
      rows = createChange(change, logoUrl, jerseys);
      changeRows.set(id, {signature, rows});
    }
    if (rows[0].parentNode !== list || rows.at(-1).nextSibling !== next) {
      for (const row of rows) list.insertBefore(row, next);
    }
    next = rows[0];
  }
  const empty = byId("changes-empty");
  setHidden(empty, shown.length > 0);
  setHidden(list, !shown.length);
  setText(empty, selectedDate && !snapshot
    ? localError || "Loading saved slate…"
    : changes.length ? "No stat changes match these filters."
    : selectedDate ? "No stat changes were saved for this date." : "No stat changes detected yet.");
}

function syncChangeStream() {
  if (demo || selectedDate || activeView !== "changes" || document.hidden) {
    changeStream?.close();
    changeStream = undefined;
    return;
  }
  if (changeStream) return;
  changeStream = new EventSource("/api/stat-changes/stream");
  changeStream.addEventListener("message", event => {
    if (selectedDate || event.currentTarget !== changeStream) return;
    try {
      acceptChanges(JSON.parse(event.data));
      renderChanges();
    } catch {
      // Regular scoreboard refreshes still carry the changes list.
    }
  });
}
function syncView() {
  const url = new URL(location.href);
  const date = url.searchParams.get("date") || "";
  const validDate = /^\d{4}-\d{2}-\d{2}$/.test(date) && Number.isFinite(Date.parse(date + "T00:00:00Z"));
  const nextDate = !demo && validDate ? date : "";
  const dateChanged = selectedDate !== nextDate;
  if (dateChanged) {
    requestController?.abort();
    requestController = undefined;
    clearTimeout(timer);
    selectedDate = nextDate;
    datedGameFilter = "all";
    snapshot = undefined;
    localError = null;
    datePicker.value = selectedDate;
  }
  setHidden(byId("slate-controls"), demo);
  setHidden(byId("live-slate"), !selectedDate);
  activeView = url.searchParams.get("view") === "changes" ? "changes" : "games";
  const showGames = activeView === "games";
  setHidden(gamesNode, !showGames || Boolean(search.value.trim()));
  setHidden(searchNode, !showGames || !search.value.trim());
  setHidden(byId("game-toolbar"), !showGames);
  setHidden(byId("refresh-control"), Boolean(selectedDate));
  setHidden(byId("player-legend"), !showGames);
  setHidden(byId("stat-changes"), showGames);
  syncChangeStream();
  if (!showGames) setHidden(byId("empty"), true);
  for (const link of document.querySelectorAll("[data-view]")) {
    if (link.dataset.view === activeView) setAttr(link, "aria-current", "page");
    else link.removeAttribute("aria-current");
    const target = new URL(url);
    if (link.dataset.view === "games") target.searchParams.delete("view");
    else target.searchParams.set("view", "changes");
    setAttr(link, "href", target.pathname + target.search);
  }
  if (dateChanged) refresh();
}

function removeCard(view) {
  gameResize.unobserve(view.teams);
  pendingLayouts.delete(view);
  view.element.remove();
}

function renderPlayerMatches(matches, query) {
  const active = new Set();
  for (const [id, match] of matches) {
    const {game, side, player} = match;
    const key = game.id + "-" + side + "-" + id;
    active.add(key);
    const selected = {...game};
    for (const teamSide of ["away", "home"]) {
      selected[teamSide] = {...game[teamSide], players: teamSide === side ? [player] : []};
    }
    if (!searchCards.has(key)) {
      const view = createCard(selected, searchNode, "search-" + key);
      view.element.dataset.searchPlayer = id;
      searchCards.set(key, view);
    }
    updateCard(searchCards.get(key), selected, query);
  }
  for (const [key, view] of searchCards) {
    if (active.has(key)) continue;
    removeCard(view);
    searchCards.delete(key);
  }
}

function render() {
  renderStatus();
  if (!selectedDate) acceptChanges(snapshot);
  renderChanges();
  if (activeView === "changes") return;
  const slate = snapshot?.games || [];
  const query = normalizeSearch(search.value);
  const gameFilter = selectedDate ? datedGameFilter : prefs.filter;
  const playerMode = selectedPlayerMode(gameFilter);
  setHidden(courtOption, gameFilter === "final");
  if (playerSelect.value !== playerMode) playerSelect.value = playerMode;
  const found = searchMatches(slate, query, gameFilter);
  syncAverages(found, query);
  setHidden(gamesNode, Boolean(query));
  setHidden(searchNode, !query || !found.size);
  setHidden(byId("grid-control"), Boolean(query));
  renderPlayerMatches(found, query);
  const currentIds = new Set(slate.map(game => game.id));
  for (const [id, view] of cards) {
    if (!currentIds.has(id)) {
      removeCard(view);
      cards.delete(id);
    }
  }

  const totals = {all: slate.length, live: 0, upcoming: 0, final: 0};
  let visible = found.size;
  for (const game of slate) {
    totals[game.status]++;
    if (query) continue;
    if (!cards.has(game.id)) cards.set(game.id, createCard(game));
    const card = cards.get(game.id);
    const matches = gameFilter === "all" || gameFilter === game.status;
    setHidden(card.element, !matches);
    if (matches) visible++;
    updateCard(card, game, query);
  }
  for (const button of document.querySelectorAll("[data-filter]")) {
    setText(button.querySelector("span"), totals[button.dataset.filter]);
    setAttr(button, "aria-pressed", gameFilter === button.dataset.filter);
  }
  setHidden(byId("empty"), Boolean(visible));
  if (visible) return;
  const hasSnapshot = Boolean(snapshot?.lastSuccess);
  const failed = Boolean(localError || snapshot?.scoreboardError);
  const title = query.length === 1 ? "Search players" : slate.length ? "No matching players or games" :
    failed ? "Scoreboard unavailable" : hasSnapshot ? "No NBA games on this slate" : "Waiting for the scoreboard";
  const detail = query.length === 1 ? "Enter at least two characters." :
    slate.length ? (query ? "Try a different player name or game filter." : "Choose a different game filter.") :
    failed ? "The tracker will retry automatically." : hasSnapshot ? "The dashboard will check for schedule updates." :
    "Games will appear when the data feed responds.";
  setText(byId("empty-title"), selectedDate && !slate.length
    ? failed ? "Schedule unavailable" : snapshot ? "No NBA games on this date" : "Loading slate"
    : title);
  setText(byId("empty-detail"), selectedDate && !slate.length
    ? failed ? "You can still open the saved Stat Changes for this date." : "" : detail);
  setHidden(byId("demo-link"), demo || Boolean(selectedDate) || !failed);
}

function schedule() {
  clearTimeout(timer);
  if (!selectedDate) timer = setTimeout(refresh, Number(prefs.refresh) * 1000);
}

async function refresh() {
  if (requestController) return;
  const controller = new AbortController();
  requestController = controller;
  const historical = Boolean(selectedDate);
  try {
    const url = historical ? "/api/history?date=" + encodeURIComponent(selectedDate) :
      demo ? "/api/snapshot?demo=1" : "/api/snapshot";
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(historical ? 40000 : 8000)]);
    const response = await fetch(url, {cache: "no-store", signal});
    if (!response.ok) throw new Error("Snapshot request failed");
    const data = await response.json();
    if (!Array.isArray(data.games)) throw new Error("Invalid snapshot");
    if (controller.signal.aborted) return;
    snapshot = data;
    localError = null;
  } catch {
    if (!controller.signal.aborted) localError = historical ? "Could not load the selected date" : "Could not reach the local tracker";
  } finally {
    if (requestController === controller) {
      requestController = undefined;
      schedule();
      render();
    }
  }
}

function applyPrefs() {
  setAttr(document.documentElement, "data-theme", prefs.theme);
  setAttr(gamesNode, "data-columns", prefs.width);
  setText(byId("theme"), prefs.theme === "dark" ? "Light theme" : "Dark theme");
  if (snapshot) render();
}

function wireSelect(id, key) {
  const select = byId(id);
  select.value = prefs[key];
  select.addEventListener("change", () => {
    prefs[key] = select.value;
    save();
    if (key === "refresh") schedule();
    else applyPrefs();
  });
}

wireSelect("players", "players");
wireSelect("grid-width", "width");
wireSelect("refresh", "refresh");
for (const button of document.querySelectorAll("[data-filter]")) {
  button.addEventListener("click", () => {
    if (selectedDate) {
      datedGameFilter = button.dataset.filter;
    } else {
      prefs.filter = button.dataset.filter;
      save();
    }
    render();
  });
}
for (const [key, , help] of columns) {
  const label = make("label");
  const checkbox = make("input");
  checkbox.type = "checkbox";
  checkbox.checked = prefs.columns.includes(key);
  checkbox.addEventListener("change", () => {
    prefs.columns = checkbox.checked ? [...prefs.columns, key] : prefs.columns.filter(column => column !== key);
    save();
    render();
  });
  label.append(checkbox, document.createTextNode(help));
  byId("column-options").append(label);
}
const columnPicker = byId("column-picker");
document.addEventListener("click", event => {
  if (columnPicker.open && !columnPicker.contains(event.target)) columnPicker.open = false;
});
columnPicker.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    columnPicker.open = false;
    columnPicker.querySelector("summary").focus();
  }
});
for (const link of document.querySelectorAll("[data-view]")) {
  link.addEventListener("click", event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (link.dataset.view === activeView) return;
    history.pushState(null, "", link.href);
    syncView();
    render();
  });
}
function chooseSlate(day) {
  const url = new URL(location.href);
  if (day) url.searchParams.set("date", day);
  else url.searchParams.delete("date");
  if (url.href === location.href) return;
  history.pushState(null, "", url);
  syncView();
  render();
}

datePicker.addEventListener("change", () => {
  if (datePicker.validity.valid) chooseSlate(datePicker.value);
});
byId("live-slate").addEventListener("click", () => chooseSlate(""));
for (const [label, name] of Object.entries(statNames)) changeStat.append(new Option(name, label));
changePlayer.addEventListener("input", renderChanges);
changeTeam.addEventListener("change", renderChanges);
changeStat.addEventListener("change", renderChanges);

window.addEventListener("popstate", () => {
  syncView();
  render();
});
document.addEventListener("visibilitychange", syncChangeStream);
search.addEventListener("input", render);
byId("theme").addEventListener("click", () => {
  prefs.theme = prefs.theme === "dark" ? "light" : "dark";
  save();
  applyPrefs();
});
const fullscreen = byId("fullscreen");
fullscreen.addEventListener("click", async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch {
    setText(fullscreen, "Use F11");
  }
});
document.addEventListener("fullscreenchange", () => setText(fullscreen, document.fullscreenElement ? "Exit full screen" : "Full screen"));
syncView();
applyPrefs();
save();
refresh();
