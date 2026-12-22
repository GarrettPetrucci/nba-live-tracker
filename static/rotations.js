"use strict";

const rotationTeamCodes = "ATL BKN BOS CHA CHI CLE DAL DEN DET GSW HOU IND LAC LAL MEM MIA MIL MIN NOP NYK OKC ORL PHI PHX POR SAC SAS TOR UTA WAS".split(" ");
const recentRotationLimit = 3;
const regulationRotation = {periods: 4, length: 2880};

function rotationChartUrl(code) {
  return "https://fantasyteamadvice.com/nba/rotations?team=" + (teamAliases[code] || code);
}

function rotationTime(period, clock) {
  const quarter = period > 4 ? "OT" + (period > 5 ? period - 4 : "") : period ? "Q" + period : "";
  return [quarter, typeof clock === "number" ? formatClock(clock) : clock].filter(Boolean).join(" ");
}

function confirmedFive(game, team, feedError) {
  if (game.status !== "live" || feedError || !team.lineupAvailable || game.boxStale) return null;
  const five = new Set(team.players.filter(player => player.onCourt === true && !player.out).map(player => player.id));
  return five.size === 5 ? five : null;
}

function rotationActivity(game, team, observed) {
  const fouls = new Map();
  for (const event of game.personalFouls ?? observed?.fouls ?? []) {
    if (event.teamId !== team.id) continue;
    const at = rotationElapsed(event.period, event.clock);
    if (at == null) continue;
    if (!fouls.has(event.playerId)) fouls.set(event.playerId, []);
    fouls.get(event.playerId).push(at);
  }
  const current = (game.substitutions || []).filter(row => row.teamId === team.id);
  const plays = new Map((observed?.reported || []).map(play => [play.id, play]));
  for (const play of current) plays.set(play.id || [play.period, play.clock, play.in, play.out].join("/"), play);
  if (!plays.size) return {rows: observed?.events || [], reported: false, fouls};
  return {
    reported: true, fouls,
    rows: [...plays.values()].sort((a, b) => (a.sequence || 0) - (b.sequence || 0)).map(play => ({
      time: rotationTime(play.period, play.clock),
      period: play.period, clock: play.clock,
      in: [play.in],
      out: [play.out],
      names: {[play.in]: play.inName, [play.out]: play.outName},
    })),
  };
}

function rotationElapsed(period, clock) {
  if (!Number.isInteger(period) || period < 1) return null;
  let remaining = clock;
  if (typeof clock === "string" && /^(?:\d{1,2}:)?\d{1,2}(?:\.\d+)?$/.test(clock)) {
    remaining = clock.split(":").reduce((seconds, part) => seconds * 60 + Number(part), 0);
  }
  const length = period <= 4 ? 720 : 300;
  if (!Number.isFinite(remaining) || remaining < 0 || remaining > length) return null;
  return Math.min(period - 1, 4) * 720 + Math.max(period - 5, 0) * 300 + length - remaining;
}

function rotationWindow(game) {
  const boxPeriod = game.boxPeriod || game.period || 4;
  const end = rotationElapsed(game.status === "final" ? Math.max(boxPeriod, game.period || 4, 4) : boxPeriod,
    game.status === "final" ? 0 : game.boxClock ?? game.clock);
  const periods = Math.max(boxPeriod, game.period || 4, 4);
  return {end, periods, length: rotationElapsed(periods, 0)};
}

function rotationMarker(game) {
  if (game.status !== "live") return null;
  if (gameClock(game) === "Halftime") return {elapsed: 1440, period: null, label: "Halftime"};
  const period = game.period || game.boxPeriod;
  const clock = game.clock ?? game.boxClock;
  const elapsed = rotationElapsed(period, clock);
  return elapsed == null ? null : {elapsed, period, label: rotationTime(period, clock)};
}

function playerStints(player, game, activity) {
  if (!activity.reported || player.played === false || typeof player.starter !== "boolean") return null;
  const window = rotationWindow(game);
  if (!window.end) return null;
  const stints = [];
  let entered = player.starter ? 0 : null;
  let previous = 0;
  for (const play of activity.rows) {
    const incoming = play.in.includes(player.id);
    if (!incoming && !play.out.includes(player.id)) continue;
    const at = rotationElapsed(play.period, play.clock);
    if (at == null || at < previous) return null;
    if (at > window.end) break;
    if (incoming === (entered != null)) return null;
    if (incoming) entered = at;
    else {
      if (at > entered) stints.push([entered, at]);
      entered = null;
    }
    previous = at;
  }
  if (game.status === "live" && !game.boxStale && typeof player.onCourt === "boolean" &&
      player.onCourt !== (entered != null)) return null;
  if (entered != null && window.end > entered) stints.push([entered, window.end]);
  if (Number.isFinite(player.stats.min)) {
    const total = stints.reduce((seconds, [start, end]) => seconds + end - start, 0);
    const tolerance = player.wholeMinutes ? 60 : game.status === "live" ? 15 : 5;
    if (Math.abs(total - player.stats.min) > tolerance) return null;
  }
  const fouls = (activity.fouls.get(player.id) || []).filter(at => at <= window.end);
  return {...window, stints, fouls: fouls.length === player.stats.pf ? fouls : null,
    active: game.status === "live" && !game.boxStale && player.onCourt === true && entered != null && window.end > entered};
}

function stintPosition(node, seconds, length) {
  node.style.left = Math.min(100, seconds / length * 100) + "%";
  return node;
}

function stintNeedle(marker, length) {
  const needle = stintPosition(make("span", "stint-needle"), marker.elapsed, length);
  needle.title = "Live clock · " + marker.label;
  return needle;
}

function stintAxis(timeline, labels = [], marker = null) {
  const axis = make("div", "stint-axis");
  axis.style.gridTemplateColumns = "12fr ".repeat(4) + "5fr ".repeat(timeline.periods - 4);
  for (let period = 1; period <= timeline.periods; period++) {
    const label = period <= 4 ? "Q" + period : "OT" + (period - 4);
    const node = make("span", "stint-period", labels[period - 1] ? `${label} · ${labels[period - 1]}` : label);
    if (marker?.period === period) {
      node.setAttribute("aria-current", "time");
      node.title = "Live clock · " + marker.label;
    }
    axis.append(node);
  }
  const halftime = stintPosition(make("strong", "stint-halftime-label", "Halftime"), 1440, timeline.length);
  if (marker?.label === "Halftime") halftime.setAttribute("aria-current", "time");
  axis.append(halftime);
  return axis;
}

function stintGuides(track, timeline, marker) {
  for (let period = 1; period <= timeline.periods; period++) {
    const end = rotationElapsed(period, 0);
    const minutes = period <= 4 ? 12 : 5;
    const guide = stintPosition(make("span", "stint-quarter"), end - minutes * 60, timeline.length);
    guide.style.width = minutes * 60 / timeline.length * 100 + "%";
    guide.style.setProperty("--quarter-minutes", minutes);
    if (marker?.period === period) guide.dataset.current = "true";
    track.append(guide);
  }
  track.append(stintPosition(make("span", "stint-halftime-line"), 1440, timeline.length));
}

function stintColors(stint, start, end, fouls, description) {
  if (!fouls) {
    stint.dataset.foulRisk = "unknown";
    return;
  }
  const changes = [...new Set([...fouls, 720, 1440, 2160])].filter(at => at > start && at < end).sort((a, b) => a - b);
  const boundaries = [start, ...changes, end];
  for (let i = 0; i < boundaries.length - 1; i++) {
    const from = boundaries[i];
    const count = fouls.filter(at => at <= from).length;
    const caution = Math.min(4, Math.floor(from / 720) + 2);
    const segment = stintPosition(make("span", "stint-color"), from - start, end - start);
    segment.style.width = (boundaries[i + 1] - from) / (end - start) * 100 + "%";
    segment.dataset.foulRisk = count > caution ? "trouble" : count === caution ? "caution" : "low";
    segment.title = `${description} · ${count} personal ${count === 1 ? "foul" : "fouls"}`;
    stint.append(segment);
  }
}

function stintChart(timeline, {showAxis = false, marker = null, detailsOpen = false, compact = false} = {}) {
  const chart = make("div", "stint-chart");
  const track = make("div", "stint-track");
  const durations = make("ul", "stint-times");
  const descriptions = [];
  stintGuides(track, timeline, marker);
  timeline.stints.forEach(([start, end], index) => {
    const active = timeline.active && index === timeline.stints.length - 1;
    const length = formatClock(end - start);
    const range = `${formatClock(start)} to ${formatClock(end)} elapsed`;
    const description = `${length}${active ? " so far" : ""} · ${range}`;
    const stint = make("span", "stint-bar");
    stint.style.left = start / timeline.length * 100 + "%";
    stint.style.width = (end - start) / timeline.length * 100 + "%";
    stint.title = description;
    stintColors(stint, start, end, timeline.fouls, description);
    stint.append(make("span", "stint-duration", length));
    track.append(stint);
    durations.append(make("li", "", description));
    descriptions.push(range);
  });
  if (marker != null) track.append(stintNeedle(marker, timeline.length));
  track.setAttribute("role", "img");
  const stints = descriptions.length ? "On court from " + descriptions.join(", ") : "No verified stints available";
  track.setAttribute("aria-label", marker ? `${stints}. Live clock ${marker.label}.` : stints);
  if (showAxis) chart.append(stintAxis(timeline, [], marker));
  chart.append(track);
  if (durations.childElementCount) {
    const details = make("details", "stint-details");
    details.open = detailsOpen;
    const summary = make("summary", "", compact ? "" : "Stint times");
    if (compact) {
      const icon = make("span", "", "⋯");
      icon.setAttribute("aria-hidden", "true");
      summary.append(icon, make("span", "visually-hidden", "Stint times"));
      summary.title = "Stint times";
    }
    details.append(summary, durations);
    chart.append(details);
  }
  return chart;
}

function stintLegend() {
  const legend = make("div", "stint-legend");
  legend.title = "Caution starts at 2 fouls in Q1, 3 in Q2, and 4 from Q3 onward. One more foul shows trouble.";
  legend.append(make("strong", "", "Foul trouble"));
  for (const [risk, label] of [["low", "Low"], ["caution", "Caution"], ["trouble", "Trouble"], ["unknown", "Foul timing unavailable"]]) {
    const item = make("span", "stint-legend-item", label);
    item.dataset.foulRisk = risk;
    legend.append(item);
  }
  return legend;
}

function rotationPlayerKey(player) {
  return normalizeSearch(player.name).replace(/[^a-z0-9]/g, "");
}

function rotationTeammateKey(player, mode) {
  return mode === "espn" && player.id != null ? String(player.id) : rotationPlayerKey(player);
}

function rotationInfo(label, message) {
  const help = make("div", "rotation-split-help");
  const button = make("button", "rotation-split-info", "i");
  button.type = "button";
  button.setAttribute("aria-label", label);
  const tooltip = make("span", "rotation-split-tooltip", message);
  tooltip.id = "rotation-help-" + crypto.randomUUID();
  tooltip.setAttribute("role", "tooltip");
  button.setAttribute("aria-describedby", tooltip.id);
  let hovered = false;
  let focused = false;
  let pinned = false;
  let dismissed = false;
  const update = () => {
    const open = !dismissed && (hovered || focused || pinned);
    setHidden(tooltip, !open);
    setAttr(button, "aria-expanded", open);
  };
  help.addEventListener("pointerenter", event => {
    if (event.pointerType !== "mouse") return;
    hovered = true;
    dismissed = false;
    update();
  });
  help.addEventListener("pointerleave", () => { hovered = false; update(); });
  button.addEventListener("focus", () => {
    focused = button.matches(":focus-visible");
    dismissed = false;
    update();
  });
  button.addEventListener("blur", () => { focused = pinned = false; update(); });
  button.addEventListener("click", () => {
    pinned = !pinned;
    dismissed = !pinned;
    update();
  });
  button.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    pinned = false;
    dismissed = true;
    update();
  });
  update();
  help.append(button, tooltip);
  return help;
}

function rotationOverlap(stints, start, end) {
  return stints.reduce((total, [from, to]) => total + Math.max(0, Math.min(end, to) - Math.max(start, from)), 0);
}

function teamAverageStints(player, samples) {
  const timelines = samples.map(record => record.stints.get(rotationPlayerKey(player))).filter(Boolean);
  if (!timelines.length) return null;
  const total = timelines.reduce((sum, timeline) => sum + rotationOverlap(timeline.stints, 0, timeline.length), 0);
  const mean = formatClock(Math.round(total / timelines.length));
  const track = make("div", "rotation-history-track");
  const stops = [];
  for (let index = 0; index < 48; index++) {
    const start = index * 60;
    const covered = timelines.reduce((sum, timeline) => sum + rotationOverlap(timeline.stints, start, start + 60), 0);
    const share = covered / (timelines.length * 60);
    const intensity = share ? Math.round(25 + share * 75) : 0;
    stops.push(`color-mix(in srgb, var(--stint-low) ${intensity}%, transparent) ${index / 48 * 100}% ${(index + 1) / 48 * 100}%`);
  }
  track.style.backgroundImage = `linear-gradient(to right, ${stops.join(",")})`;
  stintGuides(track, regulationRotation);
  const summary = `${mean} average minutes across ${timelines.length} verified ${timelines.length === 1 ? "game" : "games"}`;
  track.setAttribute("role", "img");
  track.setAttribute("aria-label", summary);
  track.title = summary;
  return {mean, track};
}

function averageRotation(title, games, results, live, {subset = false, loading = false} = {}) {
  const card = make("section", "rotation-average");
  card.append(make("h4", "", title));
  const samples = games.map(game => results.get(game.id).timeline);
  const gameCount = `${samples.length} ${subset ? "matching " : ""}${samples.length === 1 ? "game" : "games"}`;
  if (!samples.length) {
    card.append(make("p", "rotation-average-summary", gameCount),
      make("p", "rotation-meta", loading ? "Checking for verified rotations…" : "No verified rotations available."));
    return card;
  }
  const seconds = samples.reduce((sum, timeline) => sum + rotationOverlap(timeline.stints, 0, timeline.length), 0);
  const mean = formatClock(Math.round(seconds / samples.length));
  card.append(make("p", "rotation-average-summary", `${mean} average minutes · ${gameCount}`));
  const track = make("div", "stint-average-track");
  const quarterAverages = [];
  for (let quarter = 0; quarter < 4; quarter++) {
    const start = quarter * 720;
    const seconds = samples.reduce((sum, timeline) => sum + rotationOverlap(timeline.stints, start, start + 720), 0);
    const average = formatClock(Math.round(seconds / samples.length));
    quarterAverages.push(average);
    for (let minute = start; minute < start + 720; minute += 60) {
      const covered = samples.reduce((sum, timeline) => sum + rotationOverlap(timeline.stints, minute, minute + 60), 0);
      const share = covered / (samples.length * 60);
      const cell = make("span", "stint-average-minute");
      cell.style.setProperty("--stint-share", Math.round(share * 100) + "%");
      cell.title = `${formatClock(minute)}–${formatClock(minute + 60)} elapsed · ${Math.round(share * 100)}% on court`;
      track.append(cell);
    }
  }
  const window = regulationRotation;
  const marker = live?.marker?.elapsed < window.length ? live.marker : null;
  stintGuides(track, window, marker);
  track.setAttribute("role", "img");
  track.setAttribute("aria-label", `${title}, average time on court by quarter: ${quarterAverages.map((avg, i) => `Q${i + 1} ${avg}`).join(", ")}`);
  card.append(stintAxis(window, quarterAverages, marker), track);
  if (marker) {
    track.append(stintNeedle(marker, window.length));
    const count = samples.filter(timeline => timeline.stints.some(([start, end]) => start <= marker.elapsed && marker.elapsed < end)).length;
    const now = live.onCourt == null ? "" : live.onCourt ? " · On court now" : " · Off court now";
    card.append(make("p", "rotation-meta", `${count} of ${samples.length} on court at this clock${now}`));
  }
  return card;
}

function injuryRotationSample(verified, keys, results, teamCode) {
  const teamGames = verified.filter(game => results.get(game.id)?.team === teamCode);
  if (!keys.length) return {games: teamGames, exact: teamGames.length, mode: "Baseline (all lineups)"};
  const ranked = teamGames.map((game, order) => {
    const absent = new Set(results.get(game.id).absences.map(([id]) => id));
    return {game, order, hits: keys.filter(key => absent.has(key)).length};
  });
  const exact = ranked.filter(row => row.hits === keys.length).map(row => row.game);
  if (exact.length >= 3) return {games: exact, exact: exact.length, mode: "Exact match"};
  const partial = ranked.filter(row => row.hits > 0 && row.hits < keys.length)
    .sort((a, b) => b.hits - a.hits || a.order - b.order).slice(0, 3 - exact.length);
  if (partial.length) return {games: [...exact, ...partial.map(row => row.game)], exact: exact.length, mode: "Partial match"};
  if (exact.length) return {games: exact, exact: exact.length, mode: "Exact match (small sample)"};
  return {games: teamGames, exact: 0, mode: "Baseline fallback"};
}

function rotationSplitStats(card, games) {
  if (!games.length) return;
  const table = make("table", "rotation-split-stats");
  table.append(make("caption", "", "Player stats from the same games"));
  const headings = make("tr");
  const values = make("tr");
  for (const [key, label] of [["min","MIN"],["pts","PTS"],["reb","REB"],["ast","AST"],["stl","STL"],["blk","BLK"]]) {
    const stats = games.map(game => game.stats?.[key]).filter(Number.isFinite);
    headings.append(make("th", "", label));
    const cell = make("td", "", stats.length ? (stats.reduce((a,b) => a+b,0)/stats.length).toFixed(1) : "-");
    cell.title = stats.length + " of " + games.length + " games reported this stat";
    values.append(cell);
  }
  const head = make("thead");
  const body = make("tbody");
  head.append(headings); body.append(values); table.append(head,body); card.append(table);
}

class PlayerRotationHistory {
  constructor(player, team) {
    this.player = player;
    this.results = new Map();
    this.inFlight = new Set();
    this.element = make("section", "player-rotations");
    this.live = make("section", "player-current-rotation");
    this.scope = make("select");
    this.scope.setAttribute("aria-label", "Rotation history range");
    this.scope.append(new Option("Average rotations", "average"),
      new Option("Last 3 games", "recent"), new Option("All season games", "season"));
    this.scope.addEventListener("change", () => {
      this.render();
      this.queueGames();
    });
    this.without = make("select");
    this.without.setAttribute("aria-label", "Without teammate");
    this.without.addEventListener("change", () => {
      this.selectedWithout = this.without.value;
      this.render();
      this.queueGames();
    });
    const toolbar = make("div", "player-rotation-toolbar");
    const charts = make("a", "rotation-charts-link", "Team charts on FTA");
    charts.href = rotationChartUrl(team.code);
    charts.target = "_blank";
    charts.rel = "noopener noreferrer";
    const filter = make("div", "rotation-split-control");
    filter.append(this.without, rotationInfo("How rotation splits work",
      "Only verified completed games on this team count. We prioritize all selected teammates out. If fewer than three match, we fill from games with the closest verified absences. With no matches we show a labeled baseline. The player-stat table uses the same games."));
    toolbar.append(make("h3", "", "Past rotations"), this.scope, filter, charts);
    this.status = make("p", "rotation-meta player-rotation-status");
    this.list = make("div", "player-rotation-list");
    this.element.append(this.live, toolbar, this.status, stintLegend(), this.list);
  }

  update(lookup, game, team, player, error, observed) {
    this.lookup = lookup;
    this.player = player;
    this.team = team;
    this.gameStatus = game.status;
    this.updateGameRotation(game, error, observed);
    this.updateOptions();
    if (!this.season && !this.loadingSeason) this.loadSeason();
    this.render();
    this.queueGames();
  }

  updateOptions() {
    const {mode} = this.lookup;
    const roster = new Map(this.team.players.filter(player => player.id !== this.player.id)
      .map(player => [rotationTeammateKey(player, mode), player.name]));
    const current = this.team.players.filter(player => player.id !== this.player.id && player.out);
    for (const result of this.results.values()) {
      if (result.team !== (teamAliases[this.team.code] || this.team.code)) continue;
      for (const [key, name] of result.absences) if (!roster.has(key)) roster.set(key, name);
    }
    const finished = this.gameStatus === "final";
    const signature = JSON.stringify([[...roster], current.map(player => player.id), finished]);
    if (signature === this.optionsSignature) return;
    this.optionsSignature = signature;
    const fallback = finished ? "all" : "current";
    const selected = this.selectedWithout || fallback;
    const label = finished ? "Game outs" : "Current outs";
    const currentLabel = `${label} · ${current.length === 1 ? current[0].name : current.length || "none"}`;
    this.without.replaceChildren(new Option(currentLabel, "current"), new Option("All lineups", "all"),
      ...[...roster].sort((a, b) => a[1].localeCompare(b[1])).map(([key, name]) => new Option(`Without ${name}`, key)));
    this.without.value = selected === "current" || selected === "all" || roster.has(selected) ? selected : fallback;
  }

  absentKeys() {
    if (this.without.value === "all") return [];
    if (this.without.value !== "current") return [this.without.value];
    return this.team.players.filter(player => player.id !== this.player.id && player.out)
      .map(player => rotationTeammateKey(player, this.lookup.mode));
  }

  updateGameRotation(game, error, observed) {
    const finished = game.status === "final";
    setHidden(this.live, game.status === "upcoming");
    if (game.status === "upcoming") {
      this.liveContext = null;
      return;
    }
    const window = rotationWindow(game);
    const marker = rotationMarker(game);
    const five = confirmedFive(game, this.team, error);
    const onCourt = this.player.out ? false : five ? five.has(this.player.id) : null;
    const state = finished ? this.player.played === false ? "Did not play" : "Final" :
      this.player.out ? "Reported out" : onCourt == null ? "Lineup unconfirmed" : onCourt ? "On court" : "Off court";
    this.liveContext = finished ? null : {marker, onCourt};
    const timeline = playerStints(this.player, game, rotationActivity(game, this.team, observed));
    const signature = JSON.stringify([state, marker, timeline, window]);
    if (signature === this.liveSignature) return;
    this.liveSignature = signature;
    const heading = make("div", "rotation-live-heading");
    const badge = make("strong", "rotation-live-state", state);
    badge.dataset.rotationState = state;
    heading.append(make("h3", "", finished ? "Game rotation" : "Current rotation"), badge);
    if (marker) heading.append(make("span", "rotation-meta", marker.label));
    const detailsOpen = this.live.querySelector(".stint-details")?.open;
    this.live.replaceChildren(heading);
    if (timeline || !finished) {
      this.live.append(stintChart(timeline || {...window, stints: []}, {showAxis: true, marker, detailsOpen}));
    }
    if (!timeline && this.player.played !== false) {
      this.live.append(make("p", "rotation-meta", "Verified stints unavailable for this game."));
    }
  }

  async loadSeason() {
    this.loadingSeason = true;
    const {controller} = this.lookup;
    try {
      const response = await fetch(recentGamesUrl(this.lookup, "season"),
        {signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)])});
      if (!response.ok) throw new Error("Season rotation lookup failed");
      this.season = await response.json();
    } catch {
      this.season = {games: [], error: "Season games temporarily unavailable."};
    } finally {
      this.loadingSeason = false;
      this.render();
      this.queueGames();
    }
  }

  seasonGames() {
    const games = this.season && !this.season.error ? this.season.games : this.lookup?.history?.games;
    const unique = new Map((games || []).map(game => [game.id, game]));
    return [...unique.values()].sort((a, b) => (b.startedAt || b.date).localeCompare(a.startedAt || a.date));
  }

  verifiedGames(all) {
    const seen = new Set();
    return all.filter(game => {
      const result = this.results.get(game.id);
      if (!result?.verified || seen.has(result.gameId)) return false;
      seen.add(result.gameId);
      return true;
    });
  }

  matchingGames(verified, keys) {
    if (!keys.length) return verified;
    const teamCode = teamAliases[this.team.code] || this.team.code;
    // Absences are checked together in each game's box score before averaging its stints.
    return verified.filter(game => {
      const result = this.results.get(game.id);
      return result.team === teamCode && keys.every(key => result.absences.some(([id]) => id === key));
    });
  }

  gamesToCheck(all, keys, matching) {
    if (this.scope.value === "recent") {
      const third = matching[recentRotationLimit - 1];
      return third ? all.slice(0, all.indexOf(third) + 1) : all;
    }
    return this.scope.value === "average" || keys.length ? all : [];
  }

  queueGames() {
    if (this.lookup.controller.signal.aborted) return;
    const all = this.seasonGames();
    const keys = this.absentKeys();
    const needed = this.gamesToCheck(all, keys, this.matchingGames(this.verifiedGames(all), keys));
    for (const entry of needed) {
      if (this.inFlight.size >= 3) break;
      this.loadGame(entry);
    }
  }

  async loadGame(entry) {
    if (this.results.has(entry.id) || this.inFlight.has(entry.id)) return;
    this.inFlight.add(entry.id);
    const {mode, controller} = this.lookup;
    const [side, opponent] = entry.opponent.split(" ");
    const params = new URLSearchParams({date: entry.date, source: mode, away: String(side === "@")});
    if (mode === "nba") {
      params.set("team", teamAliases[entry.team] || entry.team || "");
      params.set("opponent", teamAliases[opponent] || opponent);
    }
    try {
      const response = await fetch(`/api/rotation-game/${encodeURIComponent(entry.id)}?${params}`,
        {signal: AbortSignal.any([controller.signal, AbortSignal.timeout(18000)])});
      if (!response.ok) throw new Error("Rotation lookup failed");
      const game = await response.json();
      if (mode === "espn" && String(game.id) !== String(entry.id)) throw new Error("Mismatched game box score");
      const team = side === "@" ? game.away : game.home;
      const player = team.players.find(player => String(player.id) === String(this.player.id)) ||
        team.players.find(player => rotationPlayerKey(player) === rotationPlayerKey(this.player));
      const timeline = player && playerStints(player, game, rotationActivity(game, team, null));
      const absences = team.players.filter(teammate => teammate.played !== true && (teammate.played === false || teammate.out) &&
        (!teammate.injuryOnly || teammate.outForGame) && !(teammate.stats?.min > 0))
        .map(teammate => [rotationTeammateKey(teammate, mode), teammate.name]);
      const verified = game.status === "final" && player?.played !== false && Boolean(timeline?.stints.length);
      this.results.set(entry.id, {gameId: game.id, timeline, absences,
        team: teamAliases[team.code] || team.code, verified});
    } catch {
      if (!controller.signal.aborted) this.results.set(entry.id, {failed: true});
    } finally {
      this.inFlight.delete(entry.id);
      if (!controller.signal.aborted) {
        this.updateOptions();
        this.render();
        this.queueGames();
      }
    }
  }

  render() {
    const scope = this.scope.value;
    const all = this.seasonGames();
    const keys = this.absentKeys();
    const signature = JSON.stringify([scope, keys, all.map(game => game.id), this.season?.error,
      Boolean(this.season), this.results.size, scope === "average" && this.liveContext]);
    if (signature === this.signature) return;
    this.signature = signature;
    const verified = this.verifiedGames(all);
    const matching = this.matchingGames(verified, keys);
    const check = this.gamesToCheck(all, keys, matching);
    const finished = check.filter(game => this.results.has(game.id));
    const failures = finished.filter(game => this.results.get(game.id).failed).length;
    const scanning = finished.length < check.length;
    const loading = !this.season || scanning;
    const seasonReady = this.season && !this.season.error;
    const absenceLabel = keys.length === 2 ? "both teammates" : keys.length === 1 ? "the selected teammate" : "all selected teammates";
    const noMatches = `No verified games with ${absenceLabel} out`;
    const progress = [];
    if (!this.season) progress.push("Loading season games…");
    if (this.season?.error) progress.push(this.season.error);
    if (scanning) {
      progress.push(`Checking ${finished.length} of ${check.length} box scores…`);
    }
    if (failures) progress.push(`${failures} ${failures === 1 ? "box score" : "box scores"} could not be loaded.`);
    setText(this.status, progress.join(" · "));
    setHidden(this.status, !progress.length);
    if (scope === "average") {
      const teamCode = teamAliases[this.team.code] || this.team.code;
      const picked = injuryRotationSample(verified, keys, this.results, teamCode);
      const sample = loading && keys.length ? matching : picked.games;
      const recent = sample.slice(0, recentRotationLimit);
      const season = seasonReady ? sample : [];
      const exactOnly = picked.mode.startsWith("Exact");
      const recentTitle = exactOnly && recent.length > 0 && recent.length < recentRotationLimit ?
        `Last ${recent.length} matching ${recent.length === 1 ? "game" : "games"}` : "Last 3 average";
      this.list.classList.add("player-rotation-averages");
      this.list.replaceChildren();
      const label = loading ? "Provisional while checking box scores" : picked.mode;
      const overview = make("p", "rotation-baseline", keys.length ?
        `${label} | ${picked.exact} exact qualifying; ${recent.length} used for Last 3, ${season.length} for Season` :
        `${label} | ${picked.games.length} qualifying; ${recent.length} used for Last 3, ${season.length} for Season`);
      overview.dataset.sample = loading ? "loading" : picked.mode;
      this.list.append(overview);
      const recentCard = averageRotation(recentTitle, recent, this.results, this.liveContext, {subset: exactOnly, loading});
      const seasonCard = averageRotation("Season average", season, this.results, this.liveContext, {subset: exactOnly, loading});
      rotationSplitStats(recentCard, recent);
      rotationSplitStats(seasonCard, season);
      this.list.append(recentCard, seasonCard);
      if (recent.length || season.length) {
        this.list.append(make("p", "rotation-meta rotation-average-legend", "More color means more time on court at that point in the game."));
      }
      return;
    }
    this.list.classList.remove("player-rotation-averages");
    const games = scope === "recent" ? matching.slice(0, recentRotationLimit) : keys.length ? matching : all;
    if (!games.length) {
      setText(this.list, loading ? "Loading games…" : keys.length && seasonReady ? noMatches + "." : "No games available.");
      return;
    }
    const previous = new Map([...this.list.querySelectorAll(".player-rotation-game")].map(row => [row.dataset.game, row]));
    this.list.replaceChildren(...games.map(entry => {
      const row = make("details", "player-rotation-game");
      row.dataset.game = entry.id;
      const old = previous.get(entry.id);
      row.open = old?.open ?? scope === "recent";
      const summary = make("summary");
      summary.append(make("strong", "", `${recentDate.format(new Date(entry.date + "T00:00:00Z"))} ${entry.opponent}`),
        make("span", "rotation-meta", entry.stats.min == null ? "" : entry.stats.min + " min"));
      const data = this.results.get(entry.id);
      const content = make("div", "rotation-game-stint");
      if (data?.timeline) content.append(stintChart(data.timeline, {showAxis: true,
        detailsOpen: old?.querySelector(".stint-details")?.open}));
      else setText(content, data ? "On-court stints unavailable for this game." : "Loading play-by-play…");
      row.append(summary, content);
      row.addEventListener("toggle", () => { if (row.open) this.loadGame(entry); });
      return row;
    }));
  }
}

class RotationTracker {
  constructor() {
    this.container = byId("rotation-teams");
    this.legend = stintLegend();
    setHidden(this.legend, true);
    this.container.before(this.legend);
    this.filters = byId("rotation-filters");
    this.range = byId("rotation-history");
    this.timelines = byId("rotation-timeline");
    this.timeline = "history";
    this.range.addEventListener("change", () => this.showTimeline("history"));
    for (const button of this.timelines.querySelectorAll("button")) {
      button.addEventListener("click", () => this.showTimeline(button.value));
    }
    byId("rotation-history-control").append(rotationInfo("How rotation history works",
      "Last 3 games uses up to three recent completed games with verified rotation data. Season uses all verified games from the current season."));
    this.liveFilter = "live";
    this.datedFilter = "all";
    for (const button of this.filters.querySelectorAll("button")) {
      button.addEventListener("click", () => {
        if (this.selectedDate) this.datedFilter = button.value;
        else this.liveFilter = button.value;
        this.render();
      });
    }
    this.teamPicker = byId("rotation-chart-team");
    this.chartLink = byId("rotation-chart-link");
    this.history = new Map();
    this.schedules = new Map();
    this.rotationBoxes = new Map();
    this.loadingBoxes = 0;
    this.expanded = new Set();
    this.teamPicker.append(...rotationTeamCodes.map(code => new Option(code, code)));
    this.teamPicker.addEventListener("change", () => {
      this.pickedTeam = this.teamPicker.value;
      this.updateChartLink();
    });
  }

  showTimeline(timeline) {
    this.timeline = timeline;
    for (const button of this.timelines.querySelectorAll("button")) {
      setAttr(button, "aria-pressed", button.value === timeline);
    }
    setHidden(this.legend, timeline !== "game");
    this.render();
  }

  updateChartLink(game) {
    const code = game?.away.code;
    const selected = this.pickedTeam || (teamAliases[code] || code);
    this.teamPicker.value = rotationTeamCodes.includes(selected) ? selected : "CHA";
    setAttr(this.chartLink, "href", rotationChartUrl(this.teamPicker.value));
  }

  key(game, team) {
    return [this.slate.date, game.id, team.code].join("/");
  }

  archived(game, team) {
    const matchup = matchupKey(game.away.code + " @ " + game.home.code);
    const saved = this.slate.rotations?.[matchup + "/" + (teamAliases[team.code] || team.code)];
    if (!saved) return this.history.get(this.key(game, team));
    return {...saved, five: saved.five && saved.gameId === game.id ? new Set(saved.five) : null,
      time: rotationTime(saved.period, saved.clock),
      events: (saved.events || []).map(event => ({...event, time: rotationTime(event.period, event.clock)}))};
  }

  observe(game, team) {
    const key = this.key(game, team);
    const last = this.history.get(key);
    const five = confirmedFive(game, team, this.error);
    if (!five || !game.boxUpdated) {
      if (last) last.gap = true;
      return;
    }
    if (last && game.boxUpdated <= last.updated) return;
    const period = game.boxPeriod ?? game.period;
    const time = rotationTime(period, game.boxClock ?? game.clock);
    const events = last?.events || [];
    if (last) {
      const incoming = [...five].filter(id => !last.five.has(id));
      const outgoing = [...last.five].filter(id => !five.has(id));
      if (incoming.length || outgoing.length) {
        const gap = last.gap || Date.parse(game.boxUpdated) - Date.parse(last.updated) > 45000;
        events.push({time, in: incoming, out: outgoing, gap});
      }
    }
    this.history.set(key, {five, events, updated: game.boxUpdated, time, gap: false});
  }

  update(slate, error, show, selectedDate) {
    if (this.selectedDate !== selectedDate) this.datedFilter = "all";
    this.selectedDate = selectedDate;
    this.slate = slate;
    this.error = error;
    this.show = show;
    for (const game of slate?.games || []) {
      if (game.status !== "live") continue;
      this.observe(game, game.away);
      this.observe(game, game.home);
    }
    if (show) this.render();
  }

  refreshHistory() {
    if (!this.show || this.historyFrame) return;
    this.historyFrame = requestAnimationFrame(() => {
      this.historyFrame = null;
      if (this.show) this.render();
    });
  }

  async loadSchedule(key, code, day, demo) {
    const previous = this.schedules.get(key);
    this.schedules.set(key, {...previous, loading: true});
    const params = new URLSearchParams({date: day, demo: String(demo)});
    try {
      const response = await fetch(`/api/rotation-schedule/${code}?${params}`, {signal: AbortSignal.timeout(30000)});
      if (!response.ok) throw new Error("Team schedule unavailable");
      const data = await response.json();
      const games = data.error && !data.games.length ? previous?.games || [] :
        data.games.sort((a, b) => b.startedAt.localeCompare(a.startedAt));
      this.schedules.set(key, {games, error: data.error, until: Date.now() + (data.error ? 60000 : 300000)});
    } catch {
      this.schedules.set(key, {games: previous?.games || [], error: "Team schedule temporarily unavailable.", until: Date.now() + 60000});
    }
    this.refreshHistory();
  }

  async loadRotationBox(entry) {
    this.loadingBoxes++;
    this.rotationBoxes.set(entry.id, {loading: true});
    const params = new URLSearchParams({date: entry.date, source: "espn"});
    try {
      const response = await fetch(`/api/rotation-game/${entry.id}?${params}`, {signal: AbortSignal.timeout(25000)});
      if (!response.ok) throw new Error("Historical box score unavailable");
      const game = await response.json();
      if (String(game.id) !== entry.id || game.status !== "final") throw new Error("Mismatched historical game");
      const teams = new Map();
      for (const team of [game.away, game.home]) {
        const activity = rotationActivity(game, team, null);
        const stints = new Map();
        for (const player of team.players) {
          if (!(player.stats?.min > 0)) continue;
          const timeline = playerStints(player, game, activity);
          if (timeline?.stints.length) stints.set(rotationPlayerKey(player), timeline);
        }
        if (stints.size) teams.set(teamAliases[team.code] || team.code, {id: entry.id, team, stints});
      }
      this.rotationBoxes.set(entry.id, {teams});
    } catch {
      this.rotationBoxes.set(entry.id, {retryAt: Date.now() + 60000});
    } finally {
      this.loadingBoxes--;
      this.refreshHistory();
    }
  }

  pastRotations(game, team) {
    const code = teamAliases[team.code] || team.code;
    const day = this.slate.date;
    const limit = this.range.value === "recent" ? recentRotationLimit : Infinity;
    const key = day + "/" + code;
    let schedule = this.schedules.get(key);
    if ((!schedule || (!schedule.loading && schedule.until <= Date.now())) && day && rotationTeamCodes.includes(code)) {
      this.loadSchedule(key, code, day, this.slate.mode === "mock");
      schedule = this.schedules.get(key);
    }
    const result = {samples: [], schedule, pending: 0, failures: 0, examined: 0};
    const tip = Date.parse(game.startsAt);
    const away = teamAliases[game.away.code] || game.away.code;
    const home = teamAliases[game.home.code] || game.home.code;
    for (const entry of schedule?.games || []) {
      if (entry.id === String(game.id) || (entry.date === day && entry.away === away && entry.home === home) ||
          (Number.isFinite(tip) ? !(Date.parse(entry.startedAt) < tip) : entry.date >= day)) continue;
      result.examined++;
      const box = this.rotationBoxes.get(entry.id);
      const data = box?.teams?.get(code);
      if (!box || box.loading || (box.retryAt && box.retryAt <= Date.now())) {
        result.pending++;
        if (!box?.loading) result.next ||= entry;
      } else if (box.retryAt) {
        result.failures++;
      } else if (data) {
        result.samples.push(data);
        if (result.samples.length === limit) break;
      }
    }
    return result;
  }

  render() {
    const games = this.slate?.games || [];
    const filter = this.selectedDate ? this.datedFilter : this.liveFilter;
    updateGameFilters(this.filters, games, filter);
    const visible = filter === "all" ? [...games] : games.filter(game => game.status === filter);
    const pinned = visible.findIndex(game => game.id === prefs.pin);
    if (pinned > 0) visible.unshift(...visible.splice(pinned, 1));
    this.updateChartLink(visible[0] || games[0]);
    const empty = byId("rotation-empty");
    setHidden(empty, visible.length > 0);
    if (!visible.length) {
      const noGames = {live: "No live games right now.", upcoming: "No upcoming games on this slate.", final: "No final games on this slate."};
      setText(empty, this.error || (games.length ? noGames[filter] : this.slate ? "No games on this slate." : "Loading the slate…"));
    }
    const past = this.timeline === "history" ? new Map(visible.flatMap(game => [game.away, game.home].map(team =>
      [this.key(game, team), this.pastRotations(game, team)]))) : new Map();
    const queue = [...past.values()].filter(result => result.next).sort((a, b) => a.examined - b.examined);
    for (const {next} of queue) {
      if (this.loadingBoxes >= 4) break;
      if (!this.rotationBoxes.get(next.id)?.loading) this.loadRotationBox(next);
    }
    const pastSignature = [...past.values()].map(result => [result.samples.map(sample => sample.id),
      result.schedule?.loading, result.schedule?.error, result.pending > 0, result.failures]);
    const signature = JSON.stringify([this.slate?.date, visible, this.error, prefs.pin, [...this.expanded], scorekeeperData(),
      this.timeline, this.range.value, pastSignature, visible.map(game => [
      this.archived(game, game.away), this.archived(game, game.home), betTracker.smallBets(game),
    ])]);
    if (signature === this.signature) return;
    this.signature = signature;
    const open = new Set([...this.container.querySelectorAll(".rotation-log[open]")].map(node => node.parentElement.dataset.rotationKey));
    const openStints = new Set([...this.container.querySelectorAll(".stint-details[open]")]
      .map(node => node.closest("tr").dataset.rotationPlayer));
    const openBets = new Set([...this.container.querySelectorAll('.game-small-bet[aria-expanded="true"]')]
      .map(node => node.closest(".game").dataset.game));
    const focus = this.container.contains(document.activeElement) ? document.activeElement.dataset.rotationFocus : null;
    this.container.replaceChildren(...visible.map(game => {
      const card = createGameShell(game, "rotation-" + game.id);
      card.element.classList.add("rotation-game");
      card.element.dataset.rotationGame = game.id;
      card.pin.dataset.rotationFocus = "pin/" + game.id;
      card.smallBets.button.dataset.rotationFocus = "bet/" + game.id;
      const hasRoster = Boolean(game.away.players.length || game.home.players.length);
      updateGameHeader(card, game, hasRoster);
      if (openBets.has(game.id) && !card.smallBets.button.hidden) {
        setHidden(card.smallBets.panel, false);
        setAttr(card.smallBets.button, "aria-expanded", true);
      }
      card.teams.append(...[game.away, game.home].map(team =>
        this.renderTeam(game, team, open.has(this.key(game, team)), openStints, past.get(this.key(game, team)))));
      return card.element;
    }));
    if (focus) this.container.querySelector('[data-rotation-focus="' + CSS.escape(focus) + '"]')?.focus({preventScroll: true});
  }

  renderTeam(game, team, open, openStints, past) {
    const view = createTeamShell();
    const {element: panel, title, bench: toggle, scroll, table, headings, body, empty} = view;
    panel.classList.add("rotation-team");
    panel.dataset.rotationTeam = team.code;
    const key = this.key(game, team);
    panel.dataset.rotationKey = key;
    const current = confirmedFive(game, team, this.error);
    const observed = this.archived(game, team);
    title.textContent = team.nickname || team.code || team.name;
    const last = game.status === "live" ? observed?.five : null;
    const five = current || last;
    const priorRoster = !team.players.length && past?.samples.length > 0;
    const roster = priorRoster ? past.samples[0].team.players : team.players;
    const first = roster.filter(player => five ? five.has(player.id) : player.starter === true && !player.out);
    const bench = roster.filter(player => !first.includes(player));
    const expanded = this.expanded.has(key);
    const players = expanded ? [...first, ...bench] : first;
    setHidden(toggle, !bench.length);
    toggle.dataset.rotationFocus = "bench/" + key;
    body.id = "rotation-players-" + game.id + "-" + team.code;
    toggle.setAttribute("aria-controls", body.id);
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.setAttribute("aria-label", (expanded ? "Collapse " : "Expand ") + team.name + " bench");
    toggle.textContent = (expanded ? "− Bench " : "+ Bench ") + bench.length;
    toggle.addEventListener("click", () => {
      if (this.expanded.has(key)) this.expanded.delete(key);
      else this.expanded.add(key);
      this.render();
    });
    const missing = game.status === "live" && !current;
    const coverage = missing && observed?.time ? "Lineup unavailable · Last confirmed " + observed.time : "Lineup unavailable";
    setHidden(empty, !missing && (Boolean(players.length) || game.status === "upcoming"));
    empty.textContent = !team.players.length ? "Waiting for the roster." : missing ? coverage : "Starters unavailable.";
    setHidden(scroll, !players.length);
    if (past) {
      const sampleCount = past.samples.length;
      const status = make("p", "rotation-history-status");
      status.append(make("strong", "", this.range.value === "season" ? "Season" : "Last 3 games"),
        make("span", "", ` · ${sampleCount} verified ${sampleCount === 1 ? "game" : "games"}`));
      const notes = [];
      if (past.schedule?.loading || past.pending) notes.push("Checking history…");
      if (past.schedule?.error) notes.push(past.schedule.error);
      if (past.failures) notes.push(`${past.failures} unavailable`);
      if (priorRoster) notes.push("Last verified roster");
      if (notes.length) status.append(make("span", "", " · " + notes.join(" · ")));
      scroll.before(status);
    }
    const activity = past ? null : rotationActivity(game, team, observed);
    if (players.length) {
      const label = (team.name || team.code) + " player rotations";
      setAttr(scroll, "aria-label", label + " scrolling area");
      setAttr(table, "aria-label", label);
      table.classList.add("rotation-table");
      if (past) table.classList.add("rotation-table-history");
      const window = past ? regulationRotation : rotationWindow(game);
      const marker = past ? null : rotationMarker(game);
      for (const heading of ["PLAYER", past ? "AVG MIN" : "MIN", "Court time"]) {
        const cell = make("th", heading === "PLAYER" ? "player-cell" : "", past && heading === "Court time" ? "" : heading);
        cell.scope = "col";
        if (heading === "Court time") {
          if (past) cell.setAttribute("aria-label", "Average court time by quarter");
          if (past || game.status !== "upcoming") cell.append(stintAxis(window, [], marker));
        }
        headings.append(cell);
      }
      for (const player of players) {
        const row = body.insertRow();
        row.dataset.rotationPlayer = key + "/" + player.id;
        const identity = createPlayerIdentity(row);
        updatePlayerIdentity(identity, priorRoster ? {...player, out: false} : player, game.status, !current || priorRoster);
        if (!current && last && !player.out) {
          const state = last.has(player.id) ? "Last seen on" : "Last seen off";
          setAttr(identity.indicator, "aria-label", state);
          setAttr(identity.indicator, "title", state);
        }
        const minutes = row.insertCell();
        const changes = row.insertCell();
        if (past) {
          const average = teamAverageStints(player, past.samples);
          minutes.textContent = average?.mean ?? "—";
          if (average) changes.append(average.track);
        } else {
          minutes.textContent = formatStat(player.stats.min, "min", player.wholeMinutes);
          const stints = playerStints(player, game, activity);
          if (stints || (marker != null && player.played !== false && !player.out)) {
            const chart = stintChart(stints || {...window, stints: []}, {marker, compact: true,
              detailsOpen: openStints.has(row.dataset.rotationPlayer)});
            const details = chart.querySelector("summary");
            if (details) details.dataset.rotationFocus = "stints/" + row.dataset.rotationPlayer;
            changes.append(chart);
          }
        }
        if (!changes.childElementCount) changes.textContent = "—";
      }
    }
    if (activity?.rows.length) {
      const log = this.renderLog(team, activity.rows, activity.reported, open);
      log.querySelector("summary").dataset.rotationFocus = "log/" + key;
      panel.append(log);
    }
    return panel;
  }

  renderLog(team, rows, reported, open) {
    const log = make("details", "rotation-log");
    log.open = open;
    log.append(make("summary", "", reported ? "Play-by-play substitutions" : "Observed lineup changes"));
    const list = make("ol");
    const names = new Map(team.players.map(player => [player.id, player.name]));
    for (const event of [...rows].reverse()) {
      const change = make("li");
      const time = event.time ? (reported ? "" : "By ") + event.time : "Clock unavailable";
      change.append(make("strong", "", time));
      for (const [side, label] of [["in", "In"], ["out", "Out"]]) {
        if (event[side].length) change.append(make("span", "",
          label + " · " + event[side].map(id => names.get(id) || event.names?.[id] || "Player " + id).join(", ")));
      }
      if (event.gap) change.append(make("small", "rotation-meta", "Lineup changed during a feed gap"));
      list.append(change);
    }
    log.append(list);
    return log;
  }
}
