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
const boxStatKeys = Object.fromEntries(columns.map(([key, label]) => [label, key]));
const shotStatKeys = {FGM: ["fg", 0], FGA: ["fg", 1], "3PM": ["three", 0], "3PA": ["three", 1],
  FTM: ["ft", 0], FTA: ["ft", 1]};
const gameStatuses = {live: "Live", upcoming: "Upcoming", final: "Final"};
const teamAliases = {GS: "GSW", NO: "NOP", NY: "NYK", SA: "SAS", UTAH: "UTA", WSH: "WAS"};
const optionalTabs = ["rotations", "bets", "changes", "scorekeepers", "timing", "locked-in"];
const defaults = {
  tabs: optionalTabs, matchupIds: null, matchupOrder: [], matchupDates: {}, autoGrid: true,
  columns: columns.slice(0, 7).map(([key]) => key), players: "court",
  width: "3", refresh: "10", theme: "dark", filter: "all", pin: null,
};
const storageKey = "nba-live-tracker.preferences.v2";
const ET = "America/New_York";
const timeFormat = new Intl.DateTimeFormat([], {hour: "numeric", minute: "2-digit", timeZone: ET});
const timeSeconds = new Intl.DateTimeFormat([], {hour: "numeric", minute: "2-digit", second: "2-digit", timeZone: ET});
const correctionTime = new Intl.DateTimeFormat([], {
  month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit", timeZone: ET,
});
const dateFormat = new Intl.DateTimeFormat([], {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"});
const recentDate = new Intl.DateTimeFormat([], {month: "short", day: "numeric", timeZone: "UTC"});
const rankingDate = new Intl.DateTimeFormat([], {weekday: "long", month: "long", day: "numeric", timeZone: "UTC"});
const timingDate = new Intl.DateTimeFormat([], {month: "long", day: "numeric", year: "numeric", timeZone: "UTC"});
const rankingNumber = new Intl.NumberFormat([], {maximumFractionDigits: 1});
const demo = new URLSearchParams(location.search).get("demo") === "1";

function preferences(shared) {
  try {
    const stored = localStorage.getItem(storageKey);
    const saved = shared || JSON.parse(stored || localStorage.getItem("nba-live-tracker.preferences.v1"));
    const migrate = !shared && !stored && Boolean(saved);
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
    if (Array.isArray(saved?.tabs)) result.tabs = optionalTabs.filter(x => saved.tabs.includes(x));
    if (typeof saved?.autoGrid === "boolean") result.autoGrid = saved.autoGrid;
    else if (["2","3","4"].includes(saved?.width)) result.autoGrid = false;
    const ids = xs => Array.isArray(xs) ? [...new Set(xs.filter(x => typeof x === "string").slice(0, 512))] : null;
    result.matchupIds = ids(saved?.matchupIds);
    result.matchupOrder = ids(saved?.matchupOrder) || [];
    result.matchupDates = Object.fromEntries(Object.entries(saved?.matchupDates || {})
      .filter(([day, value]) => /^\d{4}-\d{2}-\d{2}$/.test(day) && value && typeof value === "object")
      .slice(-31).map(([day, value]) => [day, {
        matchupIds: ids(value.matchupIds), matchupOrder: ids(value.matchupOrder) || [],
      }]));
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
const changeType = byId("change-type");
const moreChanges = byId("more-changes");
const correctionGames = byId("correction-games");
const rankingsMode = byId("rankings-mode");
const archiveDate = byId("archive-date");
const courtOption = playerSelect.querySelector('[value="court"]');
const cards = new Map();
const searchCards = new Map();
const averageLookups = new Map();
const changeRows = new Map();
let changeState = {session: null, revision: -1, changes: []};
let changeStream;
let streamIncludesPlays = false;
let liveNormalPlays = [];
const changePageSize = 100;
let changeLimit = changePageSize;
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
const scorekeeperRequests = new Map();
let renderedRankings;
let renderedTimings;
let archiveRequest;
let userDataWrites = Promise.resolve();

function sendUserData(update) {
  const body = JSON.stringify(update);
  const pending = userDataWrites.then(async () => {
    const response = await fetch("/api/user-data", {method: "PUT", headers: {"Content-Type": "application/json"},
      body, signal: AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error("Could not save tracker data");
  });
  userDataWrites = pending.catch(() => {});
  return pending;
}

function save() {
  if (!demo) {
    sendUserData({preferences: prefs}).catch(() => betTracker.message("Could not save your dashboard settings."));
    return;
  }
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
  const score = make("strong", "score " + side + "-points");
  let crew;
  if (side === "home") {
    const identity = make("a", "home-score-identity");
    const team = make("span", "home-score-team");
    const grade = make("span", "crew-grade");
    const summary = make("span", "game-crew-summary");
    grade.hidden = true;
    summary.hidden = true;
    team.append(grade, name);
    identity.append(make("span", "home-score-label", "Home"), team, summary);
    element.append(logo, identity);
    crew = {identity, grade, summary};
  } else {
    element.append(logo, name);
  }
  element.append(score);
  return {element, logo, name, score, crew};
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
function createTeamShell() {
  const element = make("section", "team");
  const header = make("div", "team-bar");
  const title = make("h3");
  const bench = make("button", "bench");
  bench.type = "button";
  header.append(title, bench);
  const scroll = make("div", "table-scroll");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  const table = make("table");
  const headings = table.createTHead().insertRow();
  const body = table.createTBody();
  scroll.append(table);
  const empty = make("p", "team-empty");
  element.append(header, scroll, empty);
  return {element, title, bench, scroll, table, headings, body, empty};
}

function createTeam(gameId, side) {
  const view = createTeamShell();
  const {bench, headings, body} = view;
  body.id = "players-" + gameId + "-" + side;
  bench.setAttribute("aria-controls", body.id);
  view.expandedModes = new Set();
  bench.addEventListener("click", () => {
    const {expandedModes, playerMode} = view;
    if (expandedModes.has(playerMode)) expandedModes.delete(playerMode);
    else expandedModes.add(playerMode);
    render();
  });
  const nameHeader = make("th", "player-cell", "PLAYER");
  nameHeader.scope = "col";
  headings.append(nameHeader);
  const statHeaders = new Map();
  for (const [key, label, help] of columns) {
    const cell = make("th", "", label);
    cell.scope = "col";
    cell.title = key === "three" ? "Three-pointers made / attempted. Averages show makes per game." : help;
    cell.dataset.column = key;
    statHeaders.set(key, cell);
    headings.append(cell);
  }
  view.statHeaders = statHeaders;
  view.rows = new Map();
  view.statsWidth = null;
  return view;
}

function createPlayerIdentity(element) {
  const cell = make("td", "player-cell");
  const display = make("span", "player-info");
  const indicator = make("i", "court-icon unknown");
  indicator.setAttribute("role", "img");
  const name = make("span", "player-name");
  const availability = make("span", "player-availability");
  const role = make("span", "role");
  const label = make("span", "player-label");
  const jersey = make("span", "player-jersey");
  label.append(jersey, name, availability);
  display.append(indicator, label, role);
  cell.append(display);
  element.append(cell);
  return {element, indicator, name, availability, role, jersey};
}

function createRow(body, id) {
  const element = make("tr");
  element.dataset.player = id;
  const row = createPlayerIdentity(element);
  const values = new Map();
  for (const [key] of columns) {
    const stat = make("td");
    stat.dataset.column = key;
    values.set(key, stat);
    element.append(stat);
  }
  body.append(element);
  return {...row, values};
}

function playerTooltip(name, jersey) {
  return jersey == null ? name : name + " · #" + jersey;
}

function updatePlayerIdentity(row, player, status, fault) {
  const onCourt = fault ? null : player.onCourt;
  const indicator = player.out ? "out" : onCourt === true ? "on" : onCourt === false ? "off" : "unknown";
  const state = {on: "Currently on court", off: "Confirmed off court", unknown: "On-court status unavailable", out: "Reported out"}[indicator];
  setHidden(row.availability, !player.out);
  setText(row.availability, player.out ? "OUT" : "");
  setAttr(row.availability, "title", player.out ? player.outReason || "Reported out" : "");
  if (!row.indicator.classList.contains(indicator)) row.indicator.className = "court-icon " + indicator;
  setAttr(row.indicator, "title", state);
  setAttr(row.indicator, "aria-label", state);
  const jersey = player.jersey == null ? "" : String(player.jersey).trim();
  setText(row.jersey, jersey);
  setAttr(row.jersey, "aria-label", jersey ? "Jersey number " + jersey : "");
  setText(row.name, player.name);
  setAttr(row.name, "title", playerTooltip(player.name, player.jersey));

  const role = status === "final" && player.played === false ? "DNP" :
    player.starter === true ? "S" : player.starter === false ? "B" : "";
  const roles = {DNP: "Did not play", S: "Starter", B: "Bench"};
  setText(row.role, role);
  setAttr(row.role, "title", (roles[role] || "Role unavailable") + (player.reason && role === "DNP" ? " · " + player.reason : ""));
  setAttr(row.role, "aria-label", roles[role] || "Role unavailable");
  setAttr(row.element, "data-role", role);
}

function updateRow(row, player, status, fault) {
  updatePlayerIdentity(row, player, status, fault);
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

function updateTeam(view, team, game, query, playerMode = selectedPlayerMode(game.status), locked = false) {
  view.playerMode = playerMode;
  const activePlayers = locked && playerMode === "court" ?
    team.players.filter(player => player.onCourt === true && !player.out) : [];
  const completeLiveLineup = activePlayers.length === 5 &&
    new Set(activePlayers.map(player => player.id)).size === 5;
  const lineupAvailable = !localError && team.lineupAvailable &&
    (!locked || playerMode !== "court" || (!game.boxStale && !snapshot?.scoreboardStale && completeLiveLineup));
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
  const isExpanded = !locked && view.expandedModes.has(playerMode);
  setHidden(view.bench, locked || playerMode === "all" || !benchCount || Boolean(query));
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
      (playerMode === "court" && lineupAvailable && player.onCourt === true && (!locked || !player.out)) ||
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

function togglePinnedGame(id) {
  const previous = prefs.pin;
  prefs.pin = previous === id ? null : id;
  const old = cards.get(previous);
  if (old) {
    const order = [...cards.keys()];
    const next = order.slice(order.indexOf(previous) + 1).map(key => cards.get(key))
      .find(card => card.element.parentNode === gamesNode);
    gamesNode.insertBefore(old.element, next?.element ?? null);
  }
  const pinned = cards.get(prefs.pin);
  if (pinned) gamesNode.prepend(pinned.element);
  save();
  render();
}

function createGameShell(game, instance) {
  const element = make("article", "game");
  element.dataset.game = game.id;
  const header = make("header", "game-heading");
  const smallBets = betTracker.createGameControl(instance);
  const awayScore = makeScore("away");
  const homeScore = makeScore("home");
  const meta = make("div", "game-meta");
  const statusLine = make("div", "game-status-line");
  const status = make("span", "game-status");
  const clock = make("span", "game-clock");
  const pin = make("button", "pin", "☆");
  pin.type = "button";
  pin.addEventListener("click", () => {
    togglePinnedGame(game.id);
    pin.focus({preventScroll: true});
  });
  statusLine.append(status, smallBets.button);
  meta.append(statusLine, clock);
  header.append(awayScore.element, meta, homeScore.element, pin);
  const message = make("p", "game-message");
  const teams = make("div", "teams");
  element.append(header, smallBets.panel, message, teams);
  return {element, awayScore, homeScore, status, clock, smallBets, pin, message, teams};
}

function createCard(game, parent = gamesNode, instance = game.id) {
  const searchResult = parent === searchNode;
  const view = createGameShell(game, instance);
  const {element, teams, pin} = view;
  view.away = createTeam(instance, "away");
  view.home = createTeam(instance, "home");
  teams.append(view.away.element, view.home.element);
  if (searchResult) setHidden(pin, true);
  if (!searchResult && prefs.pin === game.id) parent.prepend(element);
  else parent.append(element);
  gameViews.set(teams, view);
  gameResize.observe(teams);
  return view;
}

function updateGameCrew(view, game) {
  const data = scorekeeperData();
  const crew = data?.crews.find(team => team.code === (teamAliases[game.home.code] || game.home.code));
  const {identity, grade, summary} = view.homeScore.crew;
  setHidden(grade, !crew?.grade);
  if (crew?.grade) {
    setText(grade, crew.grade);
    setAttr(grade, "data-grade", crew.grade);
  }
  const last = slateTiming(data, game.away.code + " @ " + game.home.code)?.latest;
  const average = crew?.timing.averageSeconds;
  const fixes = crew?.fixes == null ? "" : rankingNumber.format(crew.fixes);
  const delay = average == null ? "" : correctionDuration(average);
  const lastTime = last ? timeFormat.format(new Date(last.observedAt)) + " ET" : "";
  const details = [
    crew?.grade && "Home scorekeeper grade " + crew.grade,
    fixes && fixes + " fixes per game",
    delay && "Average time to fix " + delay,
    lastTime && "Last home fix " + lastTime,
  ].filter(Boolean);
  const compact = [
    fixes && fixes + " fixes/g",
    delay && delay + " avg",
    lastTime && lastTime + " last",
  ].filter(Boolean).join(" · ");
  setText(summary, compact);
  setHidden(summary, !compact);
  if (!details.length) {
    identity.removeAttribute("href");
    identity.removeAttribute("title");
    identity.removeAttribute("aria-label");
    return;
  }
  setAttr(identity, "title", details.join(" · "));
  setAttr(identity, "aria-label", [game.home.name, ...details, "View correction timing"].join(". "));
  const url = new URL(location.href);
  url.searchParams.set("view", "timing");
  setAttr(identity, "href", url.pathname + url.search);
}

function updateGameHeader(view, game, hasRoster) {
  setAttr(view.element, "data-status", game.status);
  setAttr(view.element, "aria-label", game.away.name + " at " + game.home.name);
  updateScore(view.awayScore, game.away, game.status === "upcoming");
  updateScore(view.homeScore, game.home, false);
  updateGameCrew(view, game);
  const clock = gameClock(game);
  setText(view.clock, clock);
  setHidden(view.clock, !clock);
  betTracker.updateGameControl(view.smallBets, game);
  setAttr(view.clock, "title", game.boxUpdated ? clock + " · Box score updated " + timeSeconds.format(new Date(game.boxUpdated)) + " ET" : clock);
  setText(view.status, gameStatuses[game.status]);
  const pinned = prefs.pin === game.id;
  setText(view.pin, pinned ? "★" : "☆");
  setAttr(view.pin, "aria-pressed", pinned);
  setAttr(view.pin, "aria-label", (pinned ? "Unpin " : "Pin ") + game.away.code + " at " + game.home.code);
  setAttr(view.pin, "title", pinned ? "Unpin game" : "Pin game");

  const message = game.boxStale ? (hasRoster ? "Stale box score · " : "Box score unavailable · ") + (game.boxError || "Feed update overdue") : "";
  setHidden(view.message, !message);
  if (message) setText(view.message, message);
}

function updateCard(view, game, query, playerMode, locked = false) {
  const hasRoster = Boolean(game.away.players.length || game.home.players.length);
  updateGameHeader(view, game, hasRoster);
  const showTables = hasRoster || game.status !== "upcoming";
  setHidden(view.teams, !showTables);
  if (showTables) {
    const awayMatches = !query || game.away.players.some(player => playerMatches(player, query));
    const homeMatches = !query || game.home.players.some(player => playerMatches(player, query));
    const fullWidth = awayMatches !== homeMatches;
    setAttr(view.teams, "data-single-team", fullWidth);
    setHidden(view.away.element, !awayMatches);
    setHidden(view.home.element, !homeMatches);
    if (awayMatches) updateTeam(view.away, game.away, game, query, playerMode, locked);
    if (homeMatches) updateTeam(view.home, game.home, game, query, playerMode, locked);
    queueGameLayout(view);
  }
}

function playerMatches(player, query) {
  return normalizeSearch(player.name).includes(query) || normalizeSearch(player.shortName).includes(query);
}

function renderStatus() {
  const source = byId("source");
  const mode = snapshot?.mode || (demo ? "mock" : selectedDate ? "espn" : "nba");
  setAttr(source, "data-mode", mode);
  setText(source, selectedDate ? "ESPN schedule" : mode === "mock" ? "Fixture preview" : mode === "espn" ? "ESPN fallback" : "NBA CDN");
  const day = selectedDate || (activeView === "bets" && snapshot?.liveDate) || snapshot?.date;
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
    const date = lookup.day ? "?" + new URLSearchParams({date: lookup.day, source: lookup.mode}) : "";
    const response = await fetch("/api/averages/" + encodeURIComponent(lookup.id) + date, {
      cache: "no-store", signal: AbortSignal.any([lookup.controller.signal, AbortSignal.timeout(6500)]),
    });
    if (!response.ok) throw new Error("Season averages request failed");
    lookup.result = await response.json();
  } catch {
    lookup.result = {error: "Season averages temporarily unavailable"};
  }
  if (averageLookups.get(lookup.id) === lookup) render();
}

function recentGamesUrl(lookup, scope) {
  const params = new URLSearchParams({exclude: lookup.gameId});
  if (scope) params.set("scope", scope);
  if (lookup.day) {
    params.set("before", lookup.day);
    params.set("source", lookup.mode);
  }
  return "/api/recent-games/" + encodeURIComponent(lookup.id) + "?" + params;
}

async function fetchRecent(lookup) {
  try {
    const response = await fetch(recentGamesUrl(lookup), {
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
  if (query.length >= 2 && matches.size <= 4) {
    for (const [id, entry] of matches) {
      if (!selectedDate || entry.game.status === "final") matchedIds.set(id, entry.game.id);
    }
  }
  for (const [id, lookup] of averageLookups) {
    if (!matchedIds.has(id) || matchedIds.get(id) !== lookup.gameId || lookup.mode !== snapshot.mode || lookup.day !== selectedDate) {
      clearTimeout(lookup.timer);
      clearTimeout(lookup.historyTimer);
      lookup.controller.abort();
      averageLookups.delete(id);
    }
  }
  for (const [id, gameId] of matchedIds) {
    let lookup = averageLookups.get(id);
    if (!lookup) {
      lookup = {id, gameId, mode: snapshot.mode, day: selectedDate, controller: new AbortController()};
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

function boxStatValue(stats, key) {
  const shot = shotStatKeys[key];
  return shot ? stats[shot[0]]?.[shot[1]] : stats[boxStatKeys[key] || key];
}

function changePerson(player, values, base, pending, amount, direction, jersey, boxTotal) {
  const person = make("div", "change-person");
  person.dataset.direction = direction;
  const given = direction !== "taken";
  const marker = make("span", "change-marker", given ? "✓" : "×");
  marker.setAttribute("aria-hidden", "true");

  const identity = make("div", "change-identity");
  const role = direction === "late" || direction === "normal" ? "Credited to" : given ? "Given to" : "Taken from";
  const name = make("strong", "change-name", player.name);
  if (jersey != null) name.title = playerTooltip(player.name, jersey);
  identity.append(make("span", "change-role", role), name);

  const numbers = make("div", "change-numbers");
  const totals = make("span", "change-values");
  if (values) {
    totals.setAttribute("aria-label", values[0] + " before, " + values[1] + " after");
    totals.append(document.createTextNode(values[0] + " → "), make("b", "change-after", values[1]));
  } else if (boxTotal != null) {
    totals.title = "Box score total";
    totals.append(make("b", "change-after", boxTotal), document.createTextNode(" total"));
  } else {
    totals.classList.add("change-count-note");
    totals.textContent = (base == null ? "" : base + " before · ") +
      (pending ? "Awaiting updated total" : "Updated total unavailable");
  }
  const delta = make("strong", "change-delta", (given ? "+" : "−") + amount);
  if (direction !== "normal" || values || boxTotal != null) numbers.append(totals);
  numbers.append(delta);
  person.append(marker, identity, numbers);
  return person;
}

function changePlay(play, observedAt, label) {
  const period = play.period <= 4 ? "Q" + play.period : "OT" + (play.period === 5 ? "" : play.period - 4);
  const context = [period + " " + play.clock];
  if (play.number) context.push("Play #" + play.number);
  if (label === "REB" && play.type) context.push(play.type);
  const seconds = Math.floor((Date.parse(observedAt) - Date.parse(play.recordedAt)) / 1000);
  let delay = "";
  if (seconds >= 0) {
    const minutes = Math.floor(seconds / 60);
    delay = (minutes ? minutes + "m " : "") + seconds % 60 + "s";
    context.push("Detected " + delay + " after play");
  }
  if (!play.description) return make("span", "change-play", context.join(" · "));

  const playDetail = make("details", "change-play");
  const summary = make("summary", "change-play-summary");
  summary.title = context.concat(play.description).join(" · ");
  summary.append(make("span", "change-play-clock", delay ? `${context[0]} · +${delay}` : context[0]),
    make("span", "change-play-description", play.description));
  playDetail.append(summary, make("p", "change-play-detail", context.concat(play.description).join(" · ")));
  return playDetail;
}

function createChange(change, logoUrl, jerseys, boxTotals) {
  const rebound = change.stats.find(stat => stat.label === "REB");
  const subtypes = change.stats.filter(stat => stat.label === "DREB" || stat.label === "OREB");
  const boxSubtype = change.source === "box" && subtypes.length === 1 &&
    subtypes[0].amount === rebound?.amount ? subtypes[0] : null;
  return change.stats.filter(stat => {
    // One confirmed rebound is recorded under both the total and the rebound type.
    return stat !== boxSubtype && !((stat.label === "DREB" || stat.label === "OREB") && rebound?.plays?.length &&
      stat.plays?.length === rebound.plays.length &&
      stat.plays.every((play, index) => play.id === rebound.plays[index].id));
  }).map(stat => {
    const row = make("li", "change-entry");
    row.dataset.changeId = String(change.id);
    const header = make("div", "change-header");
    const summary = make("div", "change-summary");
    const normal = change.kind === "normal";
    const solo = !change.from;
    const kind = normal ? change.source === "box" ? "Box score gain" : "Normal play" :
      solo ? "Late credit" : stat.playRevised ? "Play revised" : "Possible transfer";
    summary.append(make("h3", "", statNames[stat.label] || stat.label), make("span", "change-kind", kind));
    if (stat === rebound && boxSubtype) summary.append(make("span", "change-kind", statNames[boxSubtype.label]));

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
    if (solo) people.dataset.single = "true";
    else people.append(changePerson(change.from, stat.fromValues, stat.fromBase, stat.boxPending, stat.amount, "taken", jerseys.from));
    people.append(changePerson(change.to, stat.toValues, stat.toBase, stat.boxPending, stat.amount,
      normal ? "normal" : solo ? "late" : "given", jerseys.to, stat.toTotal ?? boxTotals[stat.label]));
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

function latestCorrection(previous, candidate) {
  if (previous?.timestamp > candidate.timestamp) return previous;
  if (previous?.timestamp === candidate.timestamp && candidate.possible) return previous;
  return candidate;
}

function correctionDuration(seconds) {
  if (seconds == null) return "—";
  const rounded = Math.round(seconds);
  const hours = Math.floor(rounded / 3600);
  const minutes = Math.floor(rounded % 3600 / 60);
  if (hours) return `${hours}h ${minutes}m`;
  return (minutes ? `${minutes}m ` : "") + `${rounded % 60}s`;
}

function slateTiming(data, matchup) {
  const day = selectedDate || snapshot?.date;
  if (day && data?.timing.slateDate !== day) return null;
  return data?.timing.games[matchupKey(matchup)];
}

function timingAverage(timing) {
  const cell = make("span", "timing-value", correctionDuration(timing?.averageSeconds));
  cell.append(make("span", "correction-detail", timedPlayCount(timing) || "No timed plays"));
  return cell;
}

function timedPlayCount(timing) {
  const count = timing?.timedPlays;
  return count ? `${count} timed ${count === 1 ? "play" : "plays"}` : "";
}

function timingLogo(code) {
  const canonical = teamAliases[code] || code;
  const image = make("img", "timing-logo");
  image.alt = "";
  if (/^[A-Z]{3}$/.test(canonical)) {
    image.src = "/static/team-logos/" + canonical + ".png";
    image.addEventListener("error", () => { image.hidden = true; });
  } else image.hidden = true;
  return image;
}

function correctionPanel(correction, timing, live) {
  const panel = make("div", "timing-metrics");
  const average = make("div", "timing-average");
  average.append(make("span", "timing-metric-label", "Average wait"), timingAverage(timing));
  const latest = make("div", "timing-latest");
  latest.append(make("span", "timing-metric-label", "Last home correction"));
  panel.append(average, latest);
  if (!correction) {
    latest.append(make("span", "correction-detail", "None seen"));
    return panel;
  }
  const time = make("time", "timing-last-time", correctionTime.format(correction.timestamp) + " ET");
  time.dateTime = correction.observedAt;
  if (live && !selectedDate && !demo) time.append(make("span", "correction-age"));
  latest.append(time);
  if (correction.possible) latest.append(make("span", "correction-detail timing-possible", "Possible correction"));
  return panel;
}

function updateCorrectionAges() {
  if (activeView !== "timing" || document.hidden) return;
  const now = Date.now();
  for (const age of correctionGames.querySelectorAll(".correction-age")) {
    const minutes = Math.max(0, Math.floor((now - Date.parse(age.parentElement.dateTime)) / 60000));
    const hours = Math.floor(minutes / 60);
    const elapsed = hours >= 24 ? Math.floor(hours / 24) + "d " + hours % 24 + "h" :
      hours ? hours + "h " + minutes % 60 + "m" : minutes ? minutes + "m" : "<1m";
    setText(age, elapsed + " ago");
    setAttr(age, "data-long-gap", hours >= 1);
  }
}

function matchupKey(matchup) {
  return matchup?.split(" @ ").map(code => teamAliases[code] || code).join(" @ ");
}

function timingTeam(code, name, role) {
  const group = make("span", "timing-team");
  const identity = make("span", "timing-team-name");
  if (role) identity.append(make("span", "timing-team-role", role));
  identity.append(make("strong", "", name));
  group.append(timingLogo(code), identity);
  return group;
}

function renderCorrectionSummary(games, changes) {
  const data = scorekeeperData();
  const names = new Map(data?.crews.map(crew => [crew.code, crew.name]));
  const summaries = new Map();
  const matchups = new Map();
  for (const game of games) {
    const id = game.id;
    const matchup = game.away.code + " @ " + game.home.code;
    const home = game.home.name || game.home.code;
    const summary = {id, matchup, home, homeCode: game.home.code, game, timing: slateTiming(data, matchup)};
    summaries.set(id, summary);
    const key = matchupKey(matchup);
    matchups.set(key, matchups.has(key) ? null : summary);
  }
  for (const change of changes) {
    const timestamp = Date.parse(change.observedAt);
    if (!Number.isFinite(timestamp) || !change.stats.length) continue;
    const key = matchupKey(change.matchup);
    let summary = summaries.get(change.gameId) || matchups.get(key);
    const homeCode = summary?.homeCode || change.matchup?.split(" @ ")[1];
    if (!homeCode || (teamAliases[change.team] || change.team) !== (teamAliases[homeCode] || homeCode)) continue;
    if (!summary) {
      // Saved changes can outlive the scoreboard or use a different provider's game ID.
      summary = {id: change.gameId, matchup: change.matchup, home: homeCode, homeCode, timing: slateTiming(data, change.matchup)};
      summaries.set(change.gameId, summary);
      if (!matchups.has(key)) matchups.set(key, summary);
    }
    const cutoff = summary.timing?.finalObservedAt;
    if (cutoff && timestamp > Date.parse(cutoff)) continue;
    const correction = {
      timestamp, observedAt: change.observedAt,
      possible: Boolean(change.from) && !change.stats.some(stat => stat.playRevised),
    };
    summary.latest = latestCorrection(summary.latest, correction);
  }

  const cards = [...summaries.values()].map(summary => {
    const card = make("article", "timing-game");
    const game = summary.game;
    const timing = summary.timing;
    const status = timing?.finalObservedAt ? "final" : game?.status;
    card.dataset.game = summary.id;
    if (status) card.dataset.status = status;
    const [awayCode, homeCode] = matchupKey(summary.matchup)?.split(" @ ") || [];
    const matchup = make("h4", "timing-matchup");
    matchup.append(timingTeam(awayCode, game?.away.name || names.get(awayCode) || awayCode || "Unknown team", "Away"),
      timingTeam(homeCode, game?.home.name || names.get(homeCode) || summary.home || "Unknown team", "Home"));
    const header = make("header", "timing-game-header");
    header.append(matchup);
    if (status) header.append(make("span", "timing-game-status", gameStatuses[status]));
    if (status === "live" && (game.boxStale || !game.boxUpdated)) {
      header.append(make("span", "correction-detail correction-box-delay",
        game.boxStale ? "Game data delayed" : "Waiting for game data"));
    }
    const saved = timing?.latest;
    const latest = saved ? latestCorrection(summary.latest, {...saved, timestamp: Date.parse(saved.observedAt)}) : summary.latest;
    card.append(header, correctionPanel(latest, timing, status === "live"));
    return card;
  });
  const day = selectedDate || snapshot?.date || data?.timing.slateDate;
  setText(byId("timing-slate"), day ? rankingDate.format(new Date(day + "T00:00:00Z")) : "");
  correctionGames.replaceChildren(...cards);
  const empty = byId("timing-games-empty");
  setHidden(empty, Boolean(cards.length));
  if (!cards.length) setText(empty, localError || (snapshot ? "No games or corrections available for this slate." : "Loading the slate…"));
  updateCorrectionAges();
}

function renderChanges() {
  const corrections = selectedDate ? snapshot?.changes || [] : changeState.changes;
  const count = byId("change-count");
  setText(count, corrections.length);
  setHidden(count, !corrections.length);
  if (activeView !== "changes") return;
  const type = changeType.value;
  const normalPlays = selectedDate || demo ? snapshot?.normalPlays || [] : liveNormalPlays;
  renderArchive(corrections.length, normalPlays.length);
  const relevant = type === "normal" ? normalPlays : type === "all" ? [...corrections, ...normalPlays] : corrections;
  const changes = [...relevant].sort((a, b) => Date.parse(b.observedAt) - Date.parse(a.observedAt) || b.id - a.id);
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
  const recordedTeams = [...corrections, ...normalPlays].map(change => change.team);
  const teams = [...new Set([...teamNames.keys(), ...recordedTeams].filter(Boolean))].sort();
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
  const limit = type === "corrections" ? Infinity : changeLimit;
  const shown = [];
  for (const change of changes) {
    if (teamFilter && change.team !== teamFilter) continue;
    if (playerQuery && !matchCorrectionPlayer(change.from, playerQuery) && !matchCorrectionPlayer(change.to, playerQuery)) continue;
    const stats = statFilter ? change.stats.filter(stat => stat.label === statFilter) : change.stats;
    if (stats.length) shown.push(stats === change.stats ? change : {...change, stats});
    if (shown.length > limit) break;
  }
  setHidden(moreChanges, shown.length <= limit);
  if (shown.length > limit) shown.pop();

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
    const recipient = team?.players.find(player => player.id === change.to.id);
    const jerseys = {
      from: team?.players.find(player => player.id === change.from?.id)?.jersey,
      to: recipient?.jersey,
    };
    const boxTotals = {};
    if (change.kind === "normal" && recipient && recipient.played !== false && !game.boxStale &&
        Date.parse(game.boxUpdated) >= Date.parse(change.observedAt)) {
      for (const stat of change.stats) {
        if (stat.toValues || stat.toTotal != null) continue;
        const total = boxStatValue(recipient.stats, stat.label);
        if (Number.isFinite(total)) boxTotals[stat.label] = total;
      }
    }
    const signature = JSON.stringify([change, logoUrl, jerseys, boxTotals]);
    const current = changeRows.get(id);
    let rows = current?.rows;
    if (current?.signature !== signature) {
      for (const row of rows || []) row.remove();
      rows = createChange(change, logoUrl, jerseys, boxTotals);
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
    : type === "normal" ? "No regular stats recorded for this slate yet."
    : selectedDate ? "No stat changes were saved for this date." : "No stat changes detected yet.");
}

function syncChangeStream() {
  if (demo || selectedDate || activeView === "scorekeepers" || document.hidden) {
    changeStream?.close();
    changeStream = undefined;
    return;
  }
  const includePlays = activeView === "locked-in" || (activeView === "changes" && changeType.value !== "corrections");
  if (changeStream && streamIncludesPlays === includePlays) return;
  changeStream?.close();
  streamIncludesPlays = includePlays;
  changeStream = new EventSource("/api/stat-changes/stream" + (includePlays ? "?plays=1" : ""));
  changeStream.addEventListener("message", event => {
    if (selectedDate || event.currentTarget !== changeStream) return;
    try {
      acceptChanges(JSON.parse(event.data));
      renderChanges();
      if (activeView === "timing") renderTiming();
      if (["games", "rotations", "bets"].includes(activeView)) updateBets();
      if (activeView === "rotations") rotations.render();
      if (activeView === "games") {
        for (const game of snapshot?.games || []) {
          const card = cards.get(game.id);
          if (card) betTracker.updateGameControl(card.smallBets, game);
        }
      }
    } catch {
      // Regular scoreboard refreshes still carry the changes list.
    }
  });
  changeStream.addEventListener("normal-plays", event => {
    if (selectedDate || event.currentTarget !== changeStream) return;
    try {
      const {reset, plays} = JSON.parse(event.data);
      if (!Array.isArray(plays)) return;
      liveNormalPlays = reset ? plays : [...plays, ...liveNormalPlays];
      renderChanges();
      if (activeView === "locked-in") renderLocked();
    } catch {
      // A reconnect sends the slate's normal play records again.
    }
  });
}

function rankingTable(crews) {
  const table = make("table", "ranking-table");
  const heading = make("tr");
  for (const label of ["Rank", "Home crew", "Score/gm", "Grade", "Last 5"]) {
    const cell = make("th", "", label);
    cell.scope = "col";
    heading.append(cell);
  }
  table.createTHead().append(heading);
  const body = table.createTBody();
  for (const crew of crews) {
    const row = body.insertRow();
    row.dataset.crew = crew.code;
    row.append(make("td", "ranking-position", crew.rank ?? "—"));
    const name = make("th", "ranking-crew");
    name.scope = "row";
    name.style.setProperty("--crew-color", crew.color);
    const detail = crew.games ? `${crew.games} home ${crew.games === 1 ? "game" : "games"} · ${rankingNumber.format(crew.fixes)} fixes/gm` :
      "No recorded games";
    name.append(make("strong", "", crew.name), make("span", "ranking-detail", `${crew.code} · ${detail}`));
    row.append(name, make("td", "ranking-score", crew.score == null ? "—" : rankingNumber.format(crew.score)));
    const grade = make("td", "ranking-grade", crew.grade ?? "—");
    if (crew.grade) grade.dataset.grade = crew.grade;
    const last = make("td");
    const dots = make("ul", "ranking-recent");
    dots.setAttribute("aria-label", "Recent home game grades, oldest first");
    for (const game of crew.recent) {
      const label = game.date ? `${recentDate.format(new Date(game.date + "T00:00:00Z"))} vs ${game.away} · ${game.fixes} fixes · grade ${game.grade}` :
        `December 12 baseline · grade ${game.grade}`;
      const dot = make("li", "ranking-dot");
      dot.dataset.grade = game.grade;
      dot.title = label;
      dot.append(make("span", "visually-hidden", label));
      dots.append(dot);
    }
    if (dots.childElementCount) last.append(dots);
    else last.textContent = "—";
    row.append(grade, last);
  }
  return table;
}

function scorekeeperQuery(local) {
  const params = new URLSearchParams();
  if (selectedDate) params.set("date", selectedDate);
  if (demo) params.set("demo", "1");
  if (local) params.set("local", "1");
  return params.toString();
}

function scorekeeperData(local = false) {
  return scorekeeperRequests.get(scorekeeperQuery(local))?.data;
}

async function refreshScorekeepers() {
  if (activeView === "changes") return;
  const query = scorekeeperQuery(activeView === "scorekeepers" && rankingsMode.value === "local");
  const request = scorekeeperRequests.get(query) || {};
  if (request.pending || (request.data && Date.now() - request.started < 30000)) return;
  request.pending = true;
  request.started = Date.now();
  scorekeeperRequests.set(query, request);
  try {
    const response = await fetch("/api/scorekeepers" + (query ? "?" + query : ""), {
      cache: "no-store", signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error("Scorekeeper request failed");
    request.data = await response.json();
    request.failed = false;
  } catch {
    request.failed = true;
  } finally {
    request.pending = false;
    render();
  }
}

function renderRankings() {
  const local = rankingsMode.value === "local";
  const request = scorekeeperRequests.get(scorekeeperQuery(local));
  const data = request?.data;
  if (!data) {
    renderedRankings = undefined;
    setText(byId("rankings-date"), "");
    setText(byId("rankings-status"), request?.failed ? "Could not load rankings." : "Loading rankings…");
    byId("rankings-tables").replaceChildren();
    return;
  }
  if (renderedRankings === data) return;
  renderedRankings = data;
  const asOf = new Date(data.date + "T00:00:00Z");
  const summary = [`${data.crews.length} home crews`, "Highest score per game ranks first", `${data.games} home games`];
  if (data.baselineDate) summary.push(`${data.recordedGames} tracked after Dec 12`);
  if (!data.games) summary.push("No saved games for this period");
  setText(byId("rankings-date"), rankingDate.format(asOf));
  setText(byId("rankings-status"), summary.join(" · "));
  byId("rankings-tables").replaceChildren(rankingTable(data.crews.slice(0, 15)), rankingTable(data.crews.slice(15)));
}

function crewTimingTable(crews) {
  const table = make("table", "ranking-table timing-table");
  const heading = make("tr");
  for (const label of ["Home team", "Average wait", "Last correction"]) {
    const cell = make("th", "", label);
    cell.scope = "col";
    heading.append(cell);
  }
  table.createTHead().append(heading);
  const body = table.createTBody();
  for (const crew of crews) {
    const row = body.insertRow();
    row.dataset.crew = crew.code;
    const name = make("th", "timing-crew");
    name.scope = "row";
    name.append(timingTeam(crew.code, crew.name));
    row.append(name);
    row.insertCell().append(timingAverage(crew.timing));
    const cell = row.insertCell();
    const latest = crew.timing.latest;
    if (latest) {
      const time = make("time", "timing-value", correctionTime.format(new Date(latest.observedAt)) + " ET");
      time.dateTime = latest.observedAt;
      cell.append(time);
      if (latest.possible) cell.append(make("span", "correction-detail timing-possible", "Possible correction"));
    } else {
      cell.textContent = "—";
    }
  }
  return table;
}

function renderTiming() {
  const changes = selectedDate ? snapshot?.changes || [] : changeState.changes;
  renderCorrectionSummary(snapshot?.games || [], changes);
  const request = scorekeeperRequests.get(scorekeeperQuery(false));
  const data = request?.data;
  if (!data) {
    renderedTimings = undefined;
    setText(byId("timing-average"), "—");
    setText(byId("timing-status"), request?.failed ? "Could not load season timing." : "Loading recorded corrections…");
    byId("timing-tables").replaceChildren();
    return;
  }
  if (renderedTimings === data) return;
  renderedTimings = data;
  const league = data.timing.league;
  setText(byId("timing-average"), correctionDuration(league.averageSeconds));
  const asOf = timingDate.format(new Date(data.date + "T00:00:00Z"));
  const sample = timedPlayCount(league);
  setText(byId("timing-status"), `${sample ? "Based on " + sample : "No timed plays yet"} · Season through ${asOf}`);
  const crews = [...data.crews].sort((a, b) => a.name.localeCompare(b.name));
  byId("timing-tables").replaceChildren(crewTimingTable(crews.slice(0, 15)), crewTimingTable(crews.slice(15)));
}

function renderArchive(corrections, normal) {
  setHidden(byId("stat-archive"), demo);
  if (demo) return;
  const day = selectedDate || snapshot?.date;
  const download = byId("archive-download");
  setHidden(download, !day);
  if (day) setAttr(download, "href", "/api/stat-archive?date=" + encodeURIComponent(day));
  const totals = [`${corrections} correction ${corrections === 1 ? "entry" : "entries"}`];
  if (selectedDate || streamIncludesPlays) totals.push(`${normal} regular stat ${normal === 1 ? "entry" : "entries"}`);
  setText(byId("archive-count"), day ? totals.join(" · ") : "");
  const dates = archiveRequest?.dates || [];
  const signature = dates.join(",");
  if (archiveDate.dataset.options !== signature) {
    archiveDate.replaceChildren(new Option("Choose a saved date", ""), ...dates.map(date => new Option(date, date)));
    archiveDate.dataset.options = signature;
  }
  if (archiveDate.value !== (dates.includes(day) ? day : "")) archiveDate.value = dates.includes(day) ? day : "";
}

async function refreshArchive() {
  if (activeView !== "changes" || demo || archiveRequest?.pending ||
      (archiveRequest?.dates && Date.now() - archiveRequest.started < 30000)) return;
  archiveRequest = {pending: true, started: Date.now(), dates: archiveRequest?.dates};
  try {
    const response = await fetch("/api/stat-archive", {cache: "no-store", signal: AbortSignal.timeout(8000)});
    if (response.ok) archiveRequest.dates = (await response.json()).dates;
  } catch {
    // The current slate and archive download are still available.
  } finally {
    archiveRequest.pending = false;
    renderChanges();
  }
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
    lockedSelected = "";
    datedGameFilter = "all";
    changeLimit = changePageSize;
    snapshot = undefined;
    localError = null;
    datePicker.value = selectedDate;
  }
  setHidden(byId("slate-controls"), demo);
  setHidden(byId("live-slate"), !selectedDate);
  const view = url.searchParams.get("view");
  activeView = optionalTabs.includes(view) && prefs.tabs.includes(view) ? view : "games";
  setHidden(byId("locked-in"), activeView !== "locked-in");
  const showGames = activeView === "games";
  if (!showGames) byId("bet-dialog").close();
  const showRankings = activeView === "scorekeepers";
  const showTiming = activeView === "timing";
  setHidden(gamesNode, !showGames || Boolean(search.value.trim()));
  setHidden(searchNode, !showGames || !search.value.trim());
  setHidden(byId("game-toolbar"), !showGames);
  setHidden(byId("refresh-control"), !showGames || Boolean(selectedDate));
  setHidden(byId("player-legend"), !showGames);
  setHidden(byId("stat-changes"), activeView !== "changes");
  setHidden(byId("bets"), activeView !== "bets");
  setHidden(byId("rotations"), activeView !== "rotations");
  setHidden(byId("scorekeepers"), !showRankings);
  setHidden(byId("correction-timing"), !showTiming);
  setHidden(byId("workspace-bar"), showRankings || showTiming);
  setHidden(byId("game-date"), showRankings);
  syncChangeStream();
  if (!showGames) setHidden(byId("empty"), true);
  for (const link of document.querySelectorAll("[data-view]")) {
    setHidden(link, link.dataset.view !== "games" && !prefs.tabs.includes(link.dataset.view));
    if (link.dataset.view === activeView) setAttr(link, "aria-current", "page");
    else link.removeAttribute("aria-current");
    const target = new URL(url);
    if (link.dataset.view === "games") target.searchParams.delete("view");
    else target.searchParams.set("view", link.dataset.view);
    setAttr(link, "href", target.pathname + target.search);
  }
  if (dateChanged) refresh();
  else {
    refreshScorekeepers();
    refreshArchive();
  }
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
    const view = searchCards.get(key);
    updateCard(view, selected, query);
    const lookup = averageLookups.get(id);
    if (lookup?.showHistory) {
      if (view.playerRotations?.lookup !== lookup) {
        view.playerRotations?.element.remove();
        view.playerRotations = new PlayerRotationHistory(player, game[side]);
        view.element.append(view.playerRotations.element);
      }
      setHidden(view.playerRotations.element, false);
      view.playerRotations.update(lookup, game, game[side], player, localError, rotations.archived(game, game[side]));
    } else if (view.playerRotations) {
      setHidden(view.playerRotations.element, true);
    }
  }
  for (const [key, view] of searchCards) {
    if (active.has(key)) continue;
    removeCard(view);
    searchCards.delete(key);
  }
}

function updateBets() {
  const corrections = (selectedDate ? snapshot?.changes : changeState.changes) || [];
  betTracker.update(snapshot, corrections, scorekeeperData(), activeView === "bets", selectedDate);
}

function updateGameFilters(group, games, filter) {
  const totals = {all: games.length, live: 0, upcoming: 0, final: 0};
  for (const game of games) totals[game.status]++;
  for (const button of group.querySelectorAll("button")) {
    const status = button.dataset.filter || button.value;
    setText(button.querySelector("span"), totals[status]);
    setAttr(button, "aria-pressed", filter === status);
  }
}

let draggedMatchup = null;
let matchupSignature = null;
function gameId(game) { return String(game.id); }
function matchupPrefs(edit = false) {
  if (!selectedDate) return prefs;
  if (prefs.matchupDates[selectedDate]) return prefs.matchupDates[selectedDate];
  const entry = {matchupIds: null, matchupOrder: []};
  if (edit) {
    prefs.matchupDates[selectedDate] = entry;
    const previous = Object.keys(prefs.matchupDates);
    if (previous.length > 31) delete prefs.matchupDates[previous[0]];
  }
  return entry;
}
function orderMatchups(slate) {
  const rank = new Map(matchupPrefs().matchupOrder.map((id, i) => [id, i]));
  return [...slate].sort((a,b) => (rank.get(gameId(a)) ?? Infinity) - (rank.get(gameId(b)) ?? Infinity));
}
function moveMatchup(source, target, visible, slate) {
  if (source === target || !visible.includes(source) || !visible.includes(target)) return;
  const reordered = visible.slice();
  reordered.splice(reordered.indexOf(source), 1);
  reordered.splice(visible.indexOf(target), 0, source);
  const eligible = new Set(visible);
  // Reorder only the visible slice, leaving filtered IDs in their prior positions.
  const state = matchupPrefs(true);
  const all = [...new Set([...state.matchupOrder, ...orderMatchups(slate).map(gameId)])];
  let i = 0;
  state.matchupOrder = all.map(id => eligible.has(id) ? reordered[i++] : id);
  save(); render();
}
function renderMatchups(slate, filter) {
  const host = byId("matchup-options");
  const items = orderMatchups(slate).filter(g => filter === "all" || g.status === filter);
  const visible = items.map(gameId);
  const all = slate.map(gameId);
  const selected = new Set(matchupPrefs().matchupIds ?? all);
  const sig = JSON.stringify([selectedDate, filter, visible, [...selected], items.map(g=>g.status)]);
  if (sig === matchupSignature) return;
  matchupSignature = sig;
  const refocus = document.activeElement?.dataset.matchupKey;
  host.replaceChildren();
  for (const [caption, next, key] of [["Select All", null, "all"], ["Clear All", [], "none"]]) {
    const button = make("button", "", caption);
    button.type = "button"; button.dataset.matchupKey = key;
    button.onclick = () => { matchupPrefs(true).matchupIds = next; save(); render(); };
    host.append(button);
  }
  for (const [i, game] of items.entries()) {
    const id = gameId(game), row = make("div", "matchup-option");
    const label = make("label"), box = make("input");
    const name = (game.away?.code || game.away?.name || "Away") + " @ " + (game.home?.code || game.home?.name || "Home");
    box.type = "checkbox"; box.dataset.matchupKey = "choose-" + id; box.checked = selected.has(id);
    box.onchange = () => {
      const state = matchupPrefs(true);
      const next = new Set(state.matchupIds ?? all);
      box.checked ? next.add(id) : next.delete(id);
      state.matchupIds = [...next]; save(); render();
    };
    label.append(box, document.createTextNode(name));
    row.append(label);
    for (const [step, glyph, word] of [[-1,"↑","up"],[1,"↓","down"]]) {
      const button = make("button", "", glyph);
      button.type = "button"; button.dataset.matchupKey = word + "-" + id;
      button.setAttribute("aria-label", "Move " + name + " " + word);
      button.disabled = !visible[i + step];
      button.onclick = () => moveMatchup(id, visible[i+step], visible, slate);
      row.append(button);
    }
    row.draggable = true;
    row.ondragstart = event => {draggedMatchup = id; event.dataTransfer.setData("text/plain", id);};
    row.ondragend = () => {draggedMatchup = null;};
    row.ondragover = event => {if (draggedMatchup !== null) event.preventDefault();};
    row.ondrop = event => {
      event.preventDefault(); const source = draggedMatchup; draggedMatchup = null;
      if (source !== null) moveMatchup(source,id,visible,slate);
    };
    host.append(row);
  }
  if (!items.length) host.append(make("span", "", "No matchups in this filter."));
  if (refocus) [...host.querySelectorAll("button,input")].find(x=>x.dataset.matchupKey===refocus && !x.disabled)?.focus();
}
const lockedPicker = byId("locked-game");
let lockedSelected = "", lockedOptions = "", lockedPlaySignature = "", lockedCard = null;
lockedPicker.addEventListener("change", () => { lockedSelected = lockedPicker.value; renderLocked(); });
function renderLocked() {
  if (activeView !== "locked-in") return;
  const slate = snapshot?.games || [];
  const options = slate.map(g => [gameId(g), (g.away.code || g.away.name) + " @ " + (g.home.code || g.home.name)]);
  const signature = JSON.stringify(options);
  if (signature !== lockedOptions) {
    lockedOptions = signature;
    lockedPicker.replaceChildren(new Option("Choose a matchup", ""),
      ...options.map(([value, label]) => new Option(label, value)));
  }
  const picked = slate.find(g => gameId(g) === lockedSelected);
  if (snapshot && !picked) lockedSelected = "";
  lockedPicker.value = lockedSelected;
  lockedPicker.disabled = !slate.length;
  setText(byId("locked-slate"), selectedDate ? "Historical slate · " + selectedDate : demo ? "Sample slate" : "Live slate");
  const empty = byId("locked-empty");
  setHidden(empty, Boolean(picked));
  if (!picked) setText(empty, localError || (slate.length ? "Choose a matchup to see its scoreboard and rosters." :
    snapshot ? (snapshot.scoreboardError || "No games available for this date.") : "Loading the slate…"));
  setHidden(byId("locked-play-panel"), !picked);
  if (lockedCard && (!picked || lockedCard.id !== gameId(picked))) {
    removeCard(lockedCard.view); lockedCard = null;
  }
  if (!picked) return;
  if (!lockedCard) lockedCard = {id: gameId(picked),
    view: createCard(picked, byId("locked-scoreboard"), "locked-" + gameId(picked))};
  updateCard(lockedCard.view, picked, "", picked.status === "live" ? "court" : "starters", true);
  const available = picked.away.players.length || picked.home.players.length;
  if (!available && picked.status !== "upcoming" && !picked.boxStale) {
    setText(lockedCard.view.message, "Roster and player statistics are unavailable.");
    setHidden(lockedCard.view.message, false);
  }
  if (!available && picked.status === "upcoming") {
    setText(lockedCard.view.message, "Rosters and player stats will appear when the feed provides them.");
    setHidden(lockedCard.view.message, false);
  }
  if (!gameClock(picked)) {
    setText(lockedCard.view.clock, picked.status === "final" ? "Game ended" : "Game clock not available");
    setHidden(lockedCard.view.clock, false);
  }
  const observed = (selectedDate || demo ? snapshot?.normalPlays || [] : liveNormalPlays)
    .filter(event => String(event.gameId) === gameId(picked));
  const archived = new Map();
  for (const event of observed) for (const entry of event.stats || []) for (const play of entry.plays || []) {
    if (play?.id && play.description && !archived.has(String(play.id))) archived.set(String(play.id), play);
  }
  const recorded = [...archived.values()].sort((a,b)=> (Number(b.period)||0)-(Number(a.period)||0) ||
    (Number(b.number)||0)-(Number(a.number)||0) ||
    (Date.parse(b.recordedAt)||0)-(Date.parse(a.recordedAt)||0));
  const official = Array.isArray(picked.recentPlays) && picked.recentPlays.length > 0;
  const plays = (official ? picked.recentPlays : recorded).slice(0, 12);
  const label = plays.length ? (official ? "Play-by-play from the game feed." :
    "Saved play records; this may be an incomplete timeline.") :
    picked.status === "upcoming" ? "Plays will appear after tip-off if the feed supplies them." :
    "No recent plays are available for this game.";
  setText(byId("locked-plays-label"), label);
  const playSig = JSON.stringify(plays);
  if (playSig !== lockedPlaySignature) {
    lockedPlaySignature = playSig;
    byId("locked-play-list").replaceChildren(...plays.map(play => {
      const item = make("li");
      const clock = [play.period > 4 ? "OT" + (play.period - 4) : play.period ? "Q" + play.period : "", play.clock]
        .filter(Boolean).join(" · ");
      item.append(make("span", "locked-play-clock", clock || "Time unavailable"),
        make("span", "", play.description));
      return item;
    }));
  }
}
function render() {
  renderStatus();
  if (!selectedDate) acceptChanges(snapshot);
  updateBets();
  rotations.update(snapshot, localError, activeView === "rotations", selectedDate);
  renderChanges();
  if (activeView === "scorekeepers") renderRankings();
  if (activeView === "timing") renderTiming();
  if (activeView === "locked-in") renderLocked();
  if (activeView !== "games") return;
  const slate = snapshot?.games || [];
  const query = normalizeSearch(search.value);
  const gameFilter = selectedDate ? datedGameFilter : prefs.filter;
  const playerMode = selectedPlayerMode(gameFilter);
  setHidden(courtOption, gameFilter === "final");
  if (playerSelect.value !== playerMode) playerSelect.value = playerMode;
  renderMatchups(slate, gameFilter);
  const selectedIds = matchupPrefs().matchupIds;
  const chosen = selectedIds === null ? null : new Set(selectedIds);
  const selected = g => chosen === null || chosen.has(gameId(g));
  const found = searchMatches(slate.filter(selected), query, gameFilter);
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

  let visible = found.size;
  const ordered = orderMatchups(slate);
  if (prefs.pin != null) ordered.sort((a,b) => Number(gameId(b) === prefs.pin) - Number(gameId(a) === prefs.pin));
  let position = gamesNode.firstElementChild;
  for (const game of ordered) {
    if (query) continue;
    if (!cards.has(game.id)) cards.set(game.id, createCard(game));
    const card = cards.get(game.id);
    if (card.element !== position) gamesNode.insertBefore(card.element, position);
    position = card.element.nextElementSibling;
    const matches = selected(game) && (gameFilter === "all" || gameFilter === game.status);
    setHidden(card.element, !matches);
    if (matches) visible++;
    updateCard(card, game, query);
  }
  gamesNode.dataset.auto = String(prefs.autoGrid);
  gamesNode.style.setProperty("--auto-count", Math.max(1, Math.min(4, visible)));
  updateGameFilters(byId("game-filters"), slate, gameFilter);
  setHidden(byId("empty"), Boolean(visible));
  if (visible) return;
  const hasSnapshot = Boolean(snapshot?.lastSuccess);
  const failed = Boolean(localError || snapshot?.scoreboardError);
  const title = query.length === 1 ? "Search players" : slate.length ? "No matching players or games" :
    failed ? "Scoreboard unavailable" : hasSnapshot ? "No NBA games on this slate" : "Waiting for the scoreboard";
  const detail = query.length === 1 ? "Enter at least two characters." :
    slate.length ? (query ? "Try a different player name, matchup selection or game filter." : "Select matchups or choose a different game filter.") :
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
  refreshScorekeepers();
  refreshArchive();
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
  setAttr(byId("rotation-teams"), "data-columns", prefs.width);
  byId("grid-width").value = prefs.autoGrid ? "auto" : prefs.width;
  byId("rotation-grid-width").value = prefs.width;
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
byId("grid-width").value = prefs.autoGrid ? "auto" : prefs.width;
byId("grid-width").addEventListener("change", event => {
  prefs.autoGrid = event.target.value === "auto";
  if (!prefs.autoGrid) prefs.width = event.target.value;
  save(); applyPrefs();
});
const tabOptions = byId("tab-options");
for (const view of optionalTabs) {
  const nav = document.querySelector('[data-view="' + view + '"]');
  const toggle = make("input"); toggle.type = "checkbox"; toggle.dataset.tab = view;
  toggle.checked = prefs.tabs.includes(view);
  const label = make("label"); label.append(toggle, document.createTextNode(nav.childNodes[0].textContent.trim()));
  tabOptions.append(label);
  toggle.onchange = () => {
    prefs.tabs = optionalTabs.filter(tab => tab === view ? toggle.checked : prefs.tabs.includes(tab));
    save(); syncView(); render();
  };
}
wireSelect("rotation-grid-width", "width");
wireSelect("refresh", "refresh");
for (const button of byId("game-filters").querySelectorAll("[data-filter]")) {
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
  checkbox.dataset.prefColumn = key;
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
archiveDate.addEventListener("change", () => {
  if (archiveDate.value) chooseSlate(archiveDate.value);
});
rankingsMode.addEventListener("change", () => {
  refreshScorekeepers();
  renderRankings();
});
for (const [label, name] of Object.entries(statNames)) changeStat.append(new Option(name, label));
function applyChangeFilters() {
  changeLimit = changePageSize;
  renderChanges();
}
changePlayer.addEventListener("input", applyChangeFilters);
changeTeam.addEventListener("change", applyChangeFilters);
changeStat.addEventListener("change", applyChangeFilters);
changeType.addEventListener("change", () => {
  syncChangeStream();
  applyChangeFilters();
});
moreChanges.addEventListener("click", () => {
  changeLimit += changePageSize;
  renderChanges();
});

window.addEventListener("popstate", () => {
  syncView();
  render();
});
document.addEventListener("visibilitychange", () => {
  syncChangeStream();
  updateCorrectionAges();
});
setInterval(updateCorrectionAges, 5000);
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
const betTracker = new BetTracker(demo, render);
const rotations = new RotationTracker();

async function start() {
  if (demo) save();
  else {
    const legacy = {legacy_bets: [...betTracker.bets.values()]};
    try {
      if (localStorage.getItem(storageKey) || localStorage.getItem("nba-live-tracker.preferences.v1")) {
        legacy.legacy_preferences = prefs;
      }
    } catch {
      // The shared store works without browser storage.
    }
    try {
      if (legacy.legacy_bets.length || legacy.legacy_preferences) await sendUserData(legacy);
      const response = await fetch("/api/user-data", {signal: AbortSignal.timeout(8000)});
      if (!response.ok) throw new Error("Could not open tracker data");
      const saved = await response.json();
      betTracker.bets = new Map(saved.bets.filter(bet => betStatKeys.has(bet.stat)).map(bet => [bet.id, bet]));
      if (saved.preferences) {
        Object.assign(prefs, preferences(saved.preferences));
        playerSelect.value = prefs.players;
        byId("grid-width").value = prefs.autoGrid ? "auto" : prefs.width;
        for (const toggle of tabOptions.querySelectorAll("input")) toggle.checked = prefs.tabs.includes(toggle.dataset.tab);
        byId("refresh").value = prefs.refresh;
        for (const checkbox of document.querySelectorAll("[data-pref-column]")) {
          checkbox.checked = prefs.columns.includes(checkbox.dataset.prefColumn);
        }
      }
    } catch {
      betTracker.message("Could not open saved tracker data. Refresh to try again.");
    }
  }
  syncView();
  applyPrefs();
  refresh();
}

start();
