"use strict";

const betStats = [
  ["Points", ["pts"], "p pts point points"],
  ["Rebounds", ["reb"], "r reb rebs rebound rebounds"],
  ["Assists", ["ast"], "a ast asts assist assists"],
  ["Steals", ["stl"], "s stl stls steal steals"],
  ["Blocks", ["blk"], "b blk blks block blocks"],
  ["Turnovers", ["tov"], "to tov turnover turnovers"],
  ["Personal fouls", ["pf"], "pf foul fouls personalfouls"],
  ["Offensive rebounds", ["oreb"], "oreb or offensiverebounds"],
  ["Defensive rebounds", ["dreb"], "dreb dr defensiverebounds"],
  ["Threes made", ["3PM"], "3 3s 3pt 3pm threes threepointers threepointersmade"],
  ["Three-point attempts", ["3PA"], "3pa"],
  ["Field goals made", ["FGM"], "fgm"],
  ["Field goal attempts", ["FGA"], "fga"],
  ["Free throws made", ["FTM"], "ftm"],
  ["Free throw attempts", ["FTA"], "fta"],
  ["Points + rebounds", ["pts", "reb"], "pr pointsrebounds"],
  ["Points + assists", ["pts", "ast"], "pa pointsassists"],
  ["Rebounds + assists", ["reb", "ast"], "ra ar reboundsassists"],
  ["Points + rebounds + assists", ["pts", "reb", "ast"], "pra pointsreboundsassists"],
  ["Steals + blocks", ["stl", "blk"], "sb stocks stealsblocks"],
];
const betStatAliases = new Map(betStats.flatMap(([label, , aliases]) =>
  aliases.split(" ").map(alias => [alias, label])));
const betStatKeys = new Map(betStats.map(([label, keys]) => [label, keys]));
const commonBetStats = new Set(["Assists", "Rebounds", "Blocks", "Steals"]);
const betLabels = new Map([["breast", "Breast"], ["sharpe", "Sharpe"]]);
const betLabelSuffix = /\s+(breast|sharpe)\s*$/i;
const betPickers = [
  {field: "playLabel", updateKey: "bet_labels", label: "Play label",
    options: [["", "Add label"], ...Array.from(betLabels.values(), label => [label, label])]},
  {field: "kalshiAvailability", updateKey: "bet_kalshi", label: "Kalshi availability",
    options: [["can-play", "Can Play"], ["cant-play", "Can't Play"]]},
];
const smallBetLimit = 0.6;

function isSmallBet(bet) {
  return Number.isFinite(bet.units) && bet.units > 0 && bet.units <= smallBetLimit;
}

function betWordDistance(text, word, limit) {
  if (Math.abs(text.length - word.length) > limit) return Infinity;
  const distance = [Array.from({length: word.length + 1}, (_, column) => column)];
  for (let row = 1; row <= text.length; row++) {
    const current = [row];
    const previous = distance[row - 1];
    for (let column = 1; column <= word.length; column++) {
      const change = text[row - 1] === word[column - 1] ? 0 : 1;
      let edits = Math.min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + change);
      if (row > 1 && column > 1 && text[row - 2] === word[column - 1] && text[row - 1] === word[column - 2]) {
        edits = Math.min(edits, distance[row - 2][column - 2] + 1);
      }
      current.push(edits);
    }
    distance.push(current);
  }
  return distance[text.length][word.length];
}

function betDirection(text) {
  let incomplete = null;
  for (const match of text.matchAll(/\s+([a-z]+)(?=\s|\d|\.(?:\d|$)|$)/gi)) {
    const word = match[1].toLowerCase();
    const options = ["over", "under"].filter(direction => word === direction || word === direction[0] ||
      (word.length >= 3 && betWordDistance(word, direction, 1) <= 1));
    if (options.length !== 1) continue;
    const end = match.index + match[0].length;
    const tail = text.slice(end).trim();
    const terms = betTerms(tail);
    const direction = {start: match.index, over: options[0] === "over", terms};
    if (terms) return direction;
    const prefix = tail.toLowerCase().replace(/[\s+-]+/g, "");
    if (!incomplete && (!tail || /^[\d.]/.test(tail) || betStat(tail) ||
        [...betStatAliases.keys()].some(alias => alias.startsWith(prefix)))) incomplete = direction;
  }
  return incomplete;
}

function betStat(text) {
  const source = text.trim().toLowerCase();
  const word = source.replace(/[\s+-]+/g, "");
  const exact = betStatAliases.get(word);
  if (exact || !/^[a-z]{4,}$/.test(word)) return exact;
  const options = new Set();
  const fullWord = /^[a-z]{5,}$/.test(source);
  let closest = Infinity;
  for (const [alias, stat] of betStatAliases) {
    if (!/^[a-z]{4,}$/.test(alias)) continue;
    const limit = fullWord && alias.length >= 5 && commonBetStats.has(stat) ? 2 : 1;
    const distance = betWordDistance(word, alias, limit);
    if (distance > limit || distance > closest) continue;
    if (distance < closest) options.clear();
    closest = distance;
    options.add(stat);
  }
  return options.size === 1 ? options.values().next().value : undefined;
}

function betTerms(tail) {
  const tag = tail.match(betLabelSuffix);
  const terms = tag ? tail.slice(0, tag.index) : tail;
  const stake = terms.match(/\s+(\d+(?:\.\d+)?|o?\.\d+)\s*u$/i);
  const prop = stake ? terms.slice(0, stake.index) : terms;
  const lineFirst = prop.match(/^(\d+(?:\.\d+)?|\.\d+)(\s+.+|[a-z].*)$/i);
  const statFirst = prop.match(/^(.+?)\s+(\d+(?:\.\d+)?|\.\d+)$/);
  const trailingStat = lineFirst && betStat(lineFirst[2]);
  const stat = trailingStat || (statFirst && betStat(statFirst[1]));
  const line = Number(trailingStat ? lineFirst[1] : statFirst?.[2]);
  const units = stake ? Number(stake[1].replace(/^o/i, "0")) : null;
  if (!stat || !Number.isFinite(line) || (units !== null && (!Number.isFinite(units) || units <= 0))) return null;
  return {line, stat, units, ...(tag ? {playLabel: betLabels.get(tag[1].toLowerCase())} : {})};
}

function parseBet(text) {
  const entry = text.trim();
  const direction = betDirection(entry);
  return direction?.terms ? {name: entry.slice(0, direction.start), over: direction.over, ...direction.terms} : null;
}

function betPlayerName(name) {
  return normalizeSearch(name || "").replace(/[.'’]/g, "").replace(/[-\s]+/g, " ");
}

function betPropText(bet) {
  return `${bet.over ? "Over" : "Under"} ${bet.line} ${bet.stat.toLowerCase()}`;
}

function betSearchTerms(text) {
  return normalizeSearch(text).replace(/['’]/g, "").match(/[\p{L}\p{N}]+(?:\.[\p{L}\p{N}]+)*/gu) || [];
}

function matchesBetSearch(bet, terms) {
  const text = [bet.player?.name, bet.name, betPropText(bet), bet.playLabel, bet.matchup,
    ...(betStatKeys.get(bet.stat) || []), bet.units == null ? "" : `${bet.units}u`].join(" ");
  const searchable = betSearchTerms(text).join(" ");
  return terms.every(term => searchable.includes(term));
}

function betEntryParts(text) {
  const direction = betDirection(text);
  return direction ? [text.slice(0, direction.start), text.slice(direction.start)] : [text, ""];
}

function betMatchup(game) {
  return matchupKey(game.away.code + " @ " + game.home.code);
}

function betMatchupKey(day, matchup) {
  return day + "/" + matchupKey(matchup);
}

function betGame(bet, games) {
  if (!bet.gameId) return null;
  const sameMatchup = games.filter(game => betMatchup(game) === bet.matchup);
  return games.find(game => game.id === bet.gameId && betMatchup(game) === bet.matchup) ||
    (sameMatchup.length === 1 ? sameMatchup[0] : null);
}

function betCandidates(bet, games, {live = false, prefix = false} = {}) {
  const query = betPlayerName(bet.name);
  if (query.length < 2) return [];
  const game = betGame(bet, games);
  const exact = [];
  const partial = [];
  const suggestions = [];
  for (const matchup of game ? [game] : bet.gameId ? [] : games) {
    for (const team of [matchup.away, matchup.home]) {
      for (const player of team.players) {
        if (live && player.out) continue;
        const name = betPlayerName(player.name);
        const short = betPlayerName(player.shortName);
        const candidate = {game: matchup, team, player};
        if (name === query || short === query) exact.push(candidate);
        else if ((live && name.startsWith(query + " ")) || name.endsWith(" " + query) ||
            name.replace(/ (jr|sr|ii|iii|iv)$/, "").endsWith(" " + query)) partial.push(candidate);
        else if (prefix && (name.startsWith(query) || short.startsWith(query) || name.includes(" " + query))) {
          suggestions.push(candidate);
        }
      }
    }
  }
  return exact.length ? exact : partial.length ? partial : suggestions;
}

function betCandidateKey({game, team, player}) {
  return [game.id, team.code, player.id].join(":");
}

function betBoxTotal(player, keys) {
  if (!player || player.played === false) return null;
  const values = keys.map(key => boxStatValue(player.stats, key));
  return values.every(Number.isFinite) ? values.reduce((sum, value) => sum + value, 0) : null;
}

function betCutoff(bet) {
  return Math.ceil(bet.line);
}

function kalshiCanPlay(bet) {
  const cutoff = betCutoff(bet);
  return cutoff > 0 && (cutoff % 2 === 0 || bet.stat === "Blocks" || bet.stat === "Steals");
}

function automaticBetHit(bet) {
  const box = bet.box;
  if (!bet.player || !Number.isFinite(box?.total)) return false;
  if (!bet.over) return box.status === "final" && box.total < bet.line;
  return box.total >= betCutoff(bet) && ["live", "delayed", "final-pending", "final"].includes(box.status);
}

function betProgress(bet) {
  const box = bet.box;
  if (!bet.player) return {status: "PENDING", detail: "Waiting for player match"};
  if (box?.status === "dnp") return {status: "DNP"};
  const notice = box?.status === "delayed" ? "Box score delayed" :
    box?.status === "final-pending" ? "Waiting for final box score" : "";
  if (automaticBetHit(bet)) return {status: "HIT", detail: notice};
  if (notice) return {status: "PENDING", detail: notice};
  if (box?.total == null) return {status: "PENDING", detail: box?.status === "upcoming" ? "Scheduled" : "Waiting for stats"};
  if (box.status === "final") return {status: box.total === bet.line ? "PUSH" : "MISS"};
  const remaining = betCutoff(bet) - box.total;
  return {status: "PENDING", detail: bet.over && remaining > 0 ? remaining + " more to hit" : ""};
}

function betProgressView(bet, detail) {
  const progress = make("div", "bet-progress");
  const total = bet.box?.total;
  if (total != null) {
    const stat = bet.stat.toLowerCase();
    const unit = stat.includes(" + ") ? "combined" : total === 1 ? stat.replace(/s(?= made$|$)/, "") : stat;
    progress.append(make("strong", "", `${total} ${unit}`));
  }
  if (detail) {
    const note = make("span", "bet-meta", detail);
    note.title = detail;
    progress.append(note);
  }
  return progress;
}

function betStatusView(status) {
  const result = make("strong", "bet-status");
  result.dataset.status = status.toLowerCase();
  const symbol = status === "HIT" ? "✓" : status === "MISS" ? "×" : "";
  if (symbol) {
    const icon = make("span", "bet-status-icon", symbol);
    icon.setAttribute("aria-hidden", "true");
    result.append(icon);
  }
  if (status === "DNP") result.title = "Did not play";
  result.append(make("span", "", status));
  return result;
}

function betCorrections(bet, changes, game, games) {
  const home = bet.matchup.split(" @ ")[1];
  const keys = betStatKeys.get(bet.stat).map(key => key === "tov" ? "TO" : key.toUpperCase());
  const relevant = [];
  let homeCount = 0;
  let lastHome = "";
  for (const change of changes) {
    if (change.kind === "normal" || matchupKey(change.matchup) !== bet.matchup) continue;
    if (change.gameId !== game.id && betGame({gameId: change.gameId, matchup: bet.matchup}, games)?.id !== game.id) continue;
    const team = teamAliases[change.team] || change.team;
    if (team === home) {
      homeCount++;
      if (change.observedAt > lastHome) lastHome = change.observedAt;
    }
    if (!bet.player || team !== bet.player.team) continue;
    for (const stat of change.stats) {
      if (!keys.includes(stat.label)) continue;
      const isPlayer = player => player && (String(player.id) === bet.player.id ||
        betPlayerName(player.name) === betPlayerName(bet.player.name));
      const role = isPlayer(change.to) ? "to" : isPlayer(change.from) ? "from" : "";
      if (!role) continue;
      relevant.push({
        at: change.observedAt, label: stat.label, delta: role === "to" ? stat.amount : -stat.amount,
        totals: stat[role + "Values"] || null, pending: Boolean(stat.boxPending), confirmed: Boolean(stat.playRevised),
        kind: !change.from ? "Late credit" : stat.playRevised ? "Play revision" : "Possible transfer",
      });
    }
  }
  return {relevant: relevant.sort((a, b) => b.at.localeCompare(a.at)), homeCount, lastHome};
}

function betCorrectionEvents(bet, events) {
  const placedAt = Date.parse(bet.placedAt);
  return events.filter(event => Date.parse(event.at) >= placedAt);
}

function betCorrectionStatus(bet) {
  const events = betCorrectionEvents(bet, bet.correction?.relevant || []);
  if (bet.correctedAt || events.some(event => event.confirmed)) return ["confirmed", "Corrected"];
  if (events.length) return ["possible", "Possible correction"];
  if (!bet.player || !bet.gameId) return ["unknown", "Correction unknown"];
  return ["none", "No correction seen"];
}

class BetTracker {
  constructor(demo, refreshViews) {
    this.prefix = "nba-live-tracker.bets.v1." + (demo ? "preview." : "saved.");
    this.refreshViews = refreshViews;
    this.dialog = byId("bet-dialog");
    this.form = byId("bet-entry");
    this.input = byId("bet-input");
    this.editDialog = byId("bet-edit-dialog");
    this.editForm = byId("bet-edit-form");
    this.editError = byId("bet-edit-error");
    this.editForm.elements.stat.append(...betStats.map(([stat]) => new Option(stat, stat)));
    this.editForm.addEventListener("submit", event => this.saveEdit(event));
    byId("cancel-bet-edit").addEventListener("click", () => this.editDialog.close());
    this.editDialog.addEventListener("cancel", event => {
      if (this.editing?.saving) event.preventDefault();
    });
    this.editDialog.addEventListener("close", () => {
      const focusKey = "edit/" + this.editing.bet.id;
      this.editing = null;
      this.list.querySelector('[data-bet-focus="' + CSS.escape(focusKey) + '"]')?.focus({preventScroll: true});
    });
    this.feedback = byId("bet-feedback");
    this.entryError = byId("bet-entry-error");
    this.rosterStatus = byId("bet-roster-status");
    this.suggestions = byId("bet-suggestions");
    this.list = byId("bet-list");
    this.scope = byId("bet-scope");
    this.gameFilter = byId("bet-game");
    this.search = byId("bet-search");
    this.correctionFilter = byId("bet-correction-filter");
    this.betOrder = byId("bet-order");
    this.correctionFilter.addEventListener("change", () => this.render());
    this.betOrder.addEventListener("change", () => this.render());
    const filterBets = () => {
      this.render();
      if (this.day && !this.demo && !this.historical) this.recoverCorrections(this.day);
    };
    this.scope.addEventListener("change", filterBets);
    this.gameFilter.addEventListener("change", filterBets);
    this.search.addEventListener("input", () => this.render());
    this.history = new Map();
    this.correctionHistory = new Map();
    this.correctionAttempts = new Map();
    this.bets = new Map();
    this.observations = new Map();
    this.savingLabels = new Set();
    this.expandedCorrections = new Set();
    this.demo = demo;
    try {
      for (const key of Object.keys(localStorage)) {
        if (key.startsWith(this.prefix)) {
          const bet = JSON.parse(localStorage.getItem(key));
          if (bet?.id && betStatKeys.has(bet.stat)) this.bets.set(bet.id, bet);
        }
      }
    } catch {
      this.message("Could not open saved bets in this browser.");
    }
    byId("open-bet-entry").addEventListener("click", () => {
      this.message("");
      this.form.reset();
      this.playerChoice = null;
      this.dialog.showModal();
      this.message("");
      this.renderSuggestions();
    });
    byId("cancel-bet-entry").addEventListener("click", () => this.dialog.close());
    this.input.addEventListener("input", () => {
      this.message("");
      this.renderSuggestions();
    });
    this.input.addEventListener("keydown", event => {
      if (event.key !== "ArrowDown" || !this.suggestions.firstElementChild) return;
      event.preventDefault();
      this.suggestions.querySelector("button").focus();
    });
    this.suggestions.addEventListener("keydown", event => {
      if (!["ArrowDown", "ArrowUp"].includes(event.key) || event.target.tagName !== "BUTTON") return;
      event.preventDefault();
      const item = event.target.parentElement;
      const next = event.key === "ArrowDown" ? item.nextElementSibling : item.previousElementSibling;
      if (next) next.firstElementChild.focus();
      else if (event.key === "ArrowUp") this.input.focus();
    });
    this.form.addEventListener("submit", async event => {
      event.preventDefault();
      const parsed = parseBet(this.input.value);
      if (!parsed) {
        const [name, tail] = betEntryParts(this.input.value);
        const choices = this.liveCandidates(name, true);
        if (!tail && choices.length === 1 && !this.playerChoice) {
          this.fillPlayer(choices[0]);
          return;
        }
        this.message("Try Player over 5.5 assists 1.5u.");
        return;
      }
      if (!this.slate?.date) {
        this.message("Wait for the slate to load, then submit the bet again.");
        return;
      }
      const candidates = this.liveCandidates(parsed.name);
      const matched = this.playerChoice ? candidates.find(candidate => betCandidateKey(candidate) === this.playerChoice.key) :
        (candidates.length === 1 ? candidates[0] : null);
      if (!matched) {
        this.message(candidates.length ? "Choose a player and matchup from the list." :
          "Choose a player on the roster of a live game.");
        return;
      }
      const bet = {id: crypto.randomUUID(), day: this.slate.date, placedAt: new Date().toISOString(), ...parsed};
      this.selectPlayer(bet, matched);
      this.applyBet(bet, this.slate, this.changes, this.rankings);
      if (this.submitting) return;
      this.submitting = true;
      try {
        if (!this.demo) {
          const update = {bets: [bet]};
          if (bet.playLabel) update.bet_labels = {[bet.id]: bet.playLabel};
          await sendUserData(update);
        }
        if (!this.save(bet)) return;
      } catch {
        this.message("Could not save your bet. Try again when the tracker is connected.");
        return;
      } finally {
        this.submitting = false;
      }
      this.dialog.close();
      this.refreshViews();
      this.message("Tracking " + bet.player.name + ".");
    });
    addEventListener("storage", event => {
      if (!this.demo || !event.key?.startsWith(this.prefix)) return;
      const id = event.key.slice(this.prefix.length);
      if (event.newValue === null) this.bets.delete(id);
      else this.bets.set(id, JSON.parse(event.newValue));
      this.refreshViews();
    });
  }

  message(message) {
    const node = this.dialog.open ? this.entryError : this.feedback;
    setText(node, message);
    setHidden(node, !message);
  }

  liveGames() {
    const slate = this.slate;
    if (!slate || (slate.liveDate && slate.liveDate !== slate.date)) return [];
    return slate.games.filter(game => game.status === "live");
  }

  liveCandidates(name, prefix = false) {
    return betCandidates({name}, this.liveGames(), {live: true, prefix});
  }

  smallBets(game) {
    const slate = this.slate;
    return [...this.bets.values()].filter(bet => bet.day === slate.date && isSmallBet(bet) &&
      betGame(bet, slate.games)?.id === game.id)
      .sort((a, b) => Date.parse(a.placedAt) - Date.parse(b.placedAt) || a.id.localeCompare(b.id));
  }

  createGameControl(instance) {
    const button = make("button", "game-small-bet");
    const mark = make("span", "game-small-bet-mark");
    mark.setAttribute("aria-hidden", "true");
    button.append(mark, make("span", "game-small-bet-text", `≤${smallBetLimit}u`));
    const panel = make("div", "game-small-bet-panel");
    panel.id = "small-bets-" + instance;
    panel.hidden = true;
    button.type = "button";
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("aria-controls", panel.id);
    button.addEventListener("click", () => {
      setHidden(panel, !panel.hidden);
      setAttr(button, "aria-expanded", !panel.hidden);
    });
    return {button, mark, panel};
  }

  updateGameControl(control, game) {
    const {button, mark, panel} = control;
    const bets = this.smallBets(game);
    const corrected = bets.find(bet => bet.correctedAt);
    const tracked = corrected || bets[0];
    const show = game.status !== "upcoming" && Boolean(tracked);
    setHidden(button, !show);
    if (!show) {
      setHidden(panel, true);
      setAttr(button, "aria-expanded", false);
      return;
    }
    const prop = `${tracked.player?.name || tracked.name} ${tracked.stat.toLowerCase()}`;
    const status = corrected ? "Correction confirmed" : game.status === "final" ?
      "No confirmed correction" : "Waiting for a correction";
    const heading = `${status} · ${prop}`;
    setText(mark, corrected ? "✓" : "•");
    setAttr(button, "data-tone", corrected ? "corrected" : "pending");
    setAttr(button, "title", heading);
    setAttr(button, "aria-label", `Bets of ${smallBetLimit}u or less · ${heading}`);
    const results = bets.map(betProgress);
    const signature = JSON.stringify([heading, bets.map((bet, index) =>
      [bet.id, bet.player?.name || bet.name, bet.units, bet.over, bet.line, bet.stat,
        bet.box?.total, Boolean(bet.correctedAt), results[index]])]);
    if (signature === control.signature) return;
    control.signature = signature;
    const list = make("ul", "game-small-bet-list");
    const rows = bets.map((bet, index) => {
      const playerName = bet.player?.name || bet.name;
      const item = make("li");
      const {status, detail} = results[index];
      item.append(make("span", "", `${playerName} ${bet.over ? "over" : "under"} ${bet.line} ${bet.stat.toLowerCase()} · ${bet.units}u`),
        betProgressView(bet, detail), betStatusView(status));
      if (bet.correctedAt) item.append(make("strong", "game-small-bet-corrected", "Stat corrected"));
      return item;
    });
    list.append(...rows);
    panel.replaceChildren(make("p", "bet-meta", heading), list);
  }

  fillPlayer(candidate) {
    const [, tail] = betEntryParts(this.input.value);
    this.playerChoice = {key: betCandidateKey(candidate), name: betPlayerName(candidate.player.name)};
    this.input.value = candidate.player.name + (tail || " ");
    this.input.focus();
    this.input.setSelectionRange(this.input.value.length, this.input.value.length);
    this.message("");
    this.renderSuggestions();
  }

  renderSuggestions() {
    const parsed = parseBet(this.input.value);
    const name = parsed?.name ?? betEntryParts(this.input.value)[0];
    const games = this.liveGames();
    const query = betPlayerName(name);
    const candidates = betCandidates({name}, games, {live: true, prefix: true});
    if (this.playerChoice?.name !== query) this.playerChoice = null;
    const selected = candidates.find(candidate => betCandidateKey(candidate) === this.playerChoice?.key);
    const preview = parsed && (selected || betCandidates(parsed, games, {live: true}).length === 1) ? [
      `${parsed.over ? "Over" : "Under"} ${parsed.line} ${parsed.stat.toLowerCase()}`,
      parsed.units == null ? "" : `${parsed.units}u`, parsed.playLabel,
    ].filter(Boolean).join(" · ") : "";
    const status = preview || (selected ? selected.team.code + " · " + betMatchup(selected.game) :
      !this.slate?.date ? "Loading the slate…" :
      !games.length ? "No live games on this slate." :
      !games.some(game => game.away.players.length || game.home.players.length) ? "Waiting for live rosters." :
      query.length < 2 ? "Type a player’s name to search live rosters." :
      !candidates.length ? "No matching player on a live roster." : "");
    setText(this.rosterStatus, status);
    setHidden(this.rosterStatus, !status);
    const options = selected ? [] : candidates;
    const signature = JSON.stringify(options.map(({game, team, player}) =>
      [game.id, betMatchup(game), team.code, player.id, player.name]));
    if (signature === this.suggestionSignature) return;
    this.suggestionSignature = signature;
    this.suggestions.replaceChildren(...options.map(candidate => {
      const item = make("li");
      const button = make("button", "bet-suggestion");
      button.type = "button";
      button.append(make("strong", "", candidate.player.name),
        make("span", "", candidate.team.code + " · " + betMatchup(candidate.game)));
      button.addEventListener("click", () => this.fillPlayer(candidate));
      item.append(button);
      return item;
    }));
    setHidden(this.suggestions, !options.length);
  }

  save(bet) {
    try {
      if (this.demo) localStorage.setItem(this.prefix + bet.id, JSON.stringify(bet));
      this.bets.set(bet.id, bet);
      return true;
    } catch {
      this.message("This browser could not save your bets.");
      return false;
    }
  }

  async flushObservations() {
    if (this.flushing || !this.observations.size) return;
    this.flushing = true;
    const bets = [...this.observations.values()];
    this.observations.clear();
    try {
      await sendUserData({bets});
    } catch {
      for (const bet of bets) {
        if (this.bets.has(bet.id) && !this.observations.has(bet.id)) this.observations.set(bet.id, bet);
      }
    } finally {
      this.flushing = false;
    }
  }

  selectGame(bet, game) {
    bet.gameId = game.id;
    bet.matchup = betMatchup(game);
  }

  selectPlayer(bet, {game, team, player}) {
    this.selectGame(bet, game);
    bet.player = {id: String(player.id), name: player.name, team: teamAliases[team.code] || team.code};
  }

  applyBet(bet, slate, changes, rankings) {
    if (!bet.player) {
      const candidates = betCandidates(bet, slate.games);
      if (candidates.length === 1) this.selectPlayer(bet, candidates[0]);
    }
    const game = betGame(bet, slate.games);
    if (!game) return;
    const crew = rankings?.crews.find(entry => entry.code === bet.matchup.split(" @ ")[1]);
    if (crew?.grade) {
      bet.grade = crew.grade;
      bet.fixes = crew.fixes;
    }
    this.applyCorrection(bet, changes, game, slate.games);
    if (!bet.player) return;
    const team = [game.away, game.home].find(side => (teamAliases[side.code] || side.code) === bet.player.team);
    const player = team?.players.find(entry => String(entry.id) === bet.player.id) ||
      team?.players.find(entry => betPlayerName(entry.name) === betPlayerName(bet.player.name));
    const total = betBoxTotal(player, betStatKeys.get(bet.stat));
    const box = bet.box;
    const status = game.status === "final" ? (!game.boxFinal ? "final-pending" :
      player?.played === false ? "dnp" : total == null ? "final-pending" : "final") :
      game.boxStale || game.boxError ? "delayed" : game.status;
    if (["final", "dnp"].includes(box?.status) && !["final", "dnp"].includes(status)) return;
    if (box?.at && game.boxUpdated && game.boxUpdated < box.at) return;
    bet.box = {status, total: status === "dnp" ? null : total ?? box?.total ?? null,
      at: game.boxUpdated || box?.at || null};
  }

  applyCorrection(bet, changes, game, games) {
    const correction = betCorrections(bet, changes, game, games);
    const previous = bet.correction;
    if (previous) {
      const events = new Map();
      for (const event of [...previous.relevant, ...correction.relevant]) {
        const key = JSON.stringify([event.at, event.label, event.delta]);
        const saved = events.get(key);
        if (!saved?.confirmed || event.confirmed) events.set(key, event);
      }
      correction.relevant = [...events.values()].sort((a, b) => b.at.localeCompare(a.at));
      correction.homeCount = Math.max(correction.homeCount, previous.homeCount);
      if (previous.lastHome > correction.lastHome) correction.lastHome = previous.lastHome;
    }
    if (JSON.stringify(previous) !== JSON.stringify(correction)) bet.correction = correction;
    if (!bet.correctedAt) {
      const confirmed = betCorrectionEvents(bet, correction.relevant).find(event => event.confirmed);
      if (confirmed) bet.correctedAt = confirmed.at;
    }
  }

  applySlate(slate, changes, rankings) {
    for (const saved of this.bets.values()) {
      if (saved.day !== slate.date) continue;
      const bet = {...saved};
      this.applyBet(bet, slate, changes, rankings);
      if (JSON.stringify(bet) !== JSON.stringify(saved) && this.save(bet) && !this.demo) {
        this.observations.set(bet.id, bet);
      }
    }
    this.flushObservations();
  }

  update(slate, changes, rankings, visible, selectedDate) {
    this.slate = slate;
    this.changes = changes;
    this.rankings = rankings;
    if (this.selectedDate !== selectedDate) {
      this.scope.value = "night";
      this.gameFilter.value = "";
    }
    this.selectedDate = selectedDate;
    this.day = selectedDate || slate?.liveDate || slate?.date;
    this.historical = Boolean(selectedDate);
    setText(this.scope.options[0], this.historical ? "Selected night" : "Today");
    if (this.visible !== undefined && this.visible !== visible) this.message("");
    this.visible = visible;
    if (slate?.date) this.applySlate(slate, changes, rankings);
    if (this.dialog.open) this.renderSuggestions();
    if (visible) {
      this.render();
      if (this.day && !this.demo && !this.historical) {
        this.recoverHistory(this.day);
        this.recoverCorrections(this.day);
      }
    }
  }

  async recoverHistory(day) {
    const stale = [...this.bets.values()].find(bet => bet.day < day &&
      !["final", "dnp"].includes(bet.box?.status) && Date.now() - (this.history.get(bet.day) ?? -Infinity) > 300000);
    if (!stale || this.recovering) return;
    this.recovering = true;
    this.history.set(stale.day, Date.now());
    try {
      const date = encodeURIComponent(stale.day);
      const [response, ranking] = await Promise.all([
        fetch("/api/history?date=" + date, {signal: AbortSignal.timeout(40000)}),
        fetch("/api/scorekeepers?date=" + date, {signal: AbortSignal.timeout(8000)}).catch(() => null),
      ]);
      if (!response.ok) return;
      const slate = await response.json();
      this.applySlate(slate, slate.changes, ranking?.ok ? await ranking.json() : null);
      if (this.visible) this.render();
    } catch {
      // Keep the last saved state and retry on a later refresh.
    } finally {
      this.recovering = false;
    }
  }

  async recoverCorrections(day) {
    // Final box scores and late play revisions arrive on different schedules.
    // Read only the local correction archive for dates visible in Bets.
    const scope = this.scope.value;
    if (scope === "night" || this.recoveringCorrections) return;
    const first = new Date(day + "T00:00:00Z");
    first.setUTCDate(first.getUTCDate() - 2);
    const floor = first.toISOString().slice(0, 10);
    const earlier = [...this.bets.values()].filter(bet => bet.day < day && bet.player && bet.gameId &&
      ["final", "dnp"].includes(bet.box?.status) &&
      (scope === "all" || bet.day >= floor) &&
      (!this.gameFilter.value || this.gameFilter.value === betMatchupKey(bet.day, bet.matchup)));
    const dates = [...new Set(earlier.map(bet => bet.day))].sort().reverse();
    const missing = dates.find(date => !this.correctionHistory.has(date) &&
      Date.now() - (this.correctionAttempts.get(date) ?? -Infinity) > 300000);
    if (missing) {
      this.recoveringCorrections = true;
      this.correctionAttempts.set(missing, Date.now());
      try {
        const response = await fetch("/api/stat-archive?corrections_only=1&date=" + encodeURIComponent(missing),
          {signal: AbortSignal.timeout(12000)});
        if (response.ok) {
          const data = await response.json();
          if (data.date === missing && Array.isArray(data.changes)) this.correctionHistory.set(missing, data.changes);
        }
      } catch {
        // A later refresh can retry; do not mark a failed read as no correction.
      } finally {
        this.recoveringCorrections = false;
      }
    }
    for (const {id} of earlier) {
      const saved = this.bets.get(id);
      if (!saved || !saved.player || !saved.gameId) continue;
      const changes = this.correctionHistory.get(saved.day);
      if (!changes?.length) continue;
      const [away, home] = saved.matchup.split(" @ ");
      if (!away || !home) continue;
      const game = {id: saved.gameId, away: {code: away}, home: {code: home}};
      const bet = {...saved};
      this.applyCorrection(bet, changes, game, [game]);
      if (JSON.stringify(bet) !== JSON.stringify(saved) && this.save(bet)) this.observations.set(id, bet);
    }
    this.flushObservations();
    if (this.visible) this.render();
  }

  async openEditor(bet) {
    const fields = this.editForm.elements;
    const playerName = bet.player?.name || bet.name;
    const originalPlayer = new Option([playerName, bet.matchup].filter(Boolean).join(" · "), "");
    fields.player.replaceChildren(originalPlayer);
    fields.stat.value = bet.stat;
    fields.direction.value = bet.over ? "over" : "under";
    fields.line.value = bet.line;
    fields.units.value = bet.units ?? "";
    setHidden(this.editError, true);
    const editing = {bet, candidates: new Map(), slate: this.slate?.date === bet.day ? this.slate : null};
    this.editing = editing;
    this.editDialog.showModal();

    if (!editing.slate && !this.demo) {
      try {
        const response = await fetch("/api/history?date=" + encodeURIComponent(bet.day),
          {signal: AbortSignal.timeout(12000)});
        if (response.ok) editing.slate = await response.json();
      } catch {
        // The existing bet can still be edited with its original player.
      }
    }
    if (this.editing !== editing || !this.editDialog.open) return;
    const games = editing.slate?.games || [];
    const originalGame = betGame(bet, games);
    for (const game of games) {
      const group = document.createElement("optgroup");
      group.label = betMatchup(game);
      for (const team of [game.away, game.home]) {
        for (const player of team.players) {
          if (game === originalGame && team.code === bet.player?.team &&
              (String(player.id) === bet.player.id || betPlayerName(player.name) === betPlayerName(playerName))) continue;
          const candidate = {game, team, player};
          const key = betCandidateKey(candidate);
          editing.candidates.set(key, candidate);
          group.append(new Option(player.name + " · " + team.code, key));
        }
      }
      if (group.children.length) fields.player.append(group);
    }
  }

  async saveEdit(event) {
    event.preventDefault();
    const editing = this.editing;
    if (editing.saving) return;
    const showError = message => {
      setText(this.editError, message);
      setHidden(this.editError, !message);
    };
    const fields = this.editForm.elements;
    const units = fields.units.value === "" ? null : fields.units.valueAsNumber;
    if (units !== null && units <= 0) {
      showError("Enter units greater than zero or leave Units empty.");
      return;
    }
    const saved = this.bets.get(editing.bet.id);
    if (!saved || saved.editRevision !== editing.bet.editRevision) {
      showError("This bet changed while you were editing. Reopen it and try again.");
      return;
    }
    showError("");
    const signature = JSON.stringify([fields.player.value, fields.stat.value, fields.direction.value, fields.line.valueAsNumber, units]);
    if (editing.signature !== signature) {
      editing.signature = signature;
      editing.revision = crypto.randomUUID();
    }
    const bet = {...saved, stat: fields.stat.value, over: fields.direction.value === "over",
      line: fields.line.valueAsNumber, units, editRevision: editing.revision};
    const candidate = editing.candidates.get(fields.player.value);
    if (candidate) {
      bet.name = candidate.player.name;
      this.selectPlayer(bet, candidate);
      delete bet.grade;
      delete bet.fixes;
    }
    if (candidate || bet.stat !== saved.stat) {
      delete bet.box;
      delete bet.correction;
      delete bet.correctedAt;
    }
    const currentSlate = this.slate?.date === bet.day;
    const slate = currentSlate ? this.slate : editing.slate;
    if (slate) this.applyBet(bet, slate, currentSlate ? this.changes : slate.changes || [], currentSlate ? this.rankings : null);
    const submit = this.editForm.querySelector('[type="submit"]');
    const cancel = byId("cancel-bet-edit");
    editing.saving = submit.disabled = cancel.disabled = true;
    try {
      if (!this.demo) await sendUserData({bet_edits: [{bet, revision: editing.revision, previous_revision: saved.editRevision ?? null}]});
      const current = this.bets.get(bet.id);
      for (const {field} of betPickers) {
        if (current?.[field]) bet[field] = current[field];
        else delete bet[field];
      }
      if (!this.save(bet)) {
        showError("This browser could not save your changes.");
        return;
      }
      this.observations.delete(bet.id);
      this.history.delete(bet.day);
    } catch {
      showError("Could not save changes. Reload Bets and try again.");
      return;
    } finally {
      editing.saving = submit.disabled = cancel.disabled = false;
    }
    this.editDialog.close();
    this.refreshViews();
    this.message("Bet updated.");
  }

  labelPicker(bet, playerName, {field, updateKey, label, options}) {
    const select = make("select", "bet-label");
    const focusKey = field + "/" + bet.id;
    select.dataset.betFocus = focusKey;
    select.setAttribute("aria-label", label + " for " + playerName);
    const isAvailability = field === "kalshiAvailability";
    const selected = options.some(([value]) => value === bet[field]) ? bet[field] : "";
    if (isAvailability) {
      const automatic = kalshiCanPlay(bet) ? "can-play" : "cant-play";
      const autoText = options.find(([value]) => value === automatic)[1];
      select.append(new Option(selected ? "Use automatic" : autoText, ""));
      select.append(...options.map(([value, text]) =>
        new Option(!selected && value === automatic ? "Set manually: " + text : text, value)));
      select.dataset.canPlay = String((selected || automatic) === "can-play");
      select.title = selected ? "Saved availability override" : "Automatic availability estimate based on the cutoff";
    } else {
      select.title = label;
      select.append(...options.map(([value, text]) => new Option(text, value)));
    }
    select.value = selected;
    select.disabled = this.savingLabels.has(focusKey);
    select.addEventListener("change", async () => {
      if (this.savingLabels.has(focusKey)) return;
      const value = select.value || null;
      this.savingLabels.add(focusKey);
      select.disabled = true;
      try {
        if (!this.demo) await sendUserData({[updateKey]: {[bet.id]: value}});
        const saved = this.bets.get(bet.id);
        if (saved) {
          const updated = {...saved};
          if (value) updated[field] = value;
          else delete updated[field];
          this.save(updated);
        }
      } catch {
        this.message(`Could not save ${label}. Try again when the tracker is connected.`);
      } finally {
        this.savingLabels.delete(focusKey);
        const current = this.list.querySelector('[data-bet-focus="' + CSS.escape(focusKey) + '"]');
        if (current) {
          current.disabled = false;
          current.value = this.bets.get(bet.id)?.[field] || "";
        }
        this.render();
      }
    });
    return select;
  }

  correctionPanel(bet) {
    const correction = bet.correction;
    const seen = correction?.relevant || [];
    if (!seen.length && !correction?.homeCount) return null;
    const panel = make("div", "bet-corrections-panel");
    panel.id = "bet-corrections-" + bet.id;
    const home = correction.homeCount || 0;
    panel.append(make("p", "bet-meta", home + (home === 1 ? " home-team correction" : " home-team corrections") +
      (correction.lastHome ? " · Last seen " + timeFormat.format(new Date(correction.lastHome)) + " ET" : "")));
    if (seen.length) {
      panel.append(make("strong", "", "Corrections to this player's bet stat"));
      const list = make("ul", "bet-correction-list");
      for (const event of seen) {
        const change = (event.delta > 0 ? "+" : "−") + Math.abs(event.delta) + " " + event.label;
        const totals = event.totals ? " (" + event.totals.join(" → ") + ")" : event.pending ? " (box pending)" : "";
        list.append(make("li", "", change + totals + " · " + event.kind + " · " +
          timeSeconds.format(new Date(event.at)) + " ET"));
      }
      panel.append(list);
    }
    return panel;
  }

  row(bet, games) {
    const row = make("li", "bet-row");
    const identity = make("div", "bet-identity");
    const teamMark = make("div", "bet-team-mark");
    if (bet.player) {
      const logo = timingLogo(bet.player.team);
      logo.className = "bet-logo";
      logo.alt = bet.player.team;
      teamMark.append(logo);
    }
    if (bet.grade) {
      const grade = make("span", "crew-grade", bet.grade);
      grade.dataset.grade = bet.grade;
      const home = bet.matchup?.split(" @ ")[1];
      grade.title = (home ? home + " home" : "Home") + " scorekeeper grade " + bet.grade +
        (bet.fixes == null ? "" : " · " + rankingNumber.format(bet.fixes) + " fixes/game");
      teamMark.append(grade);
    }
    const player = make("div", "bet-player");
    const playerName = bet.player?.name || bet.name;
    const name = make("strong", "bet-name", playerName);
    name.title = playerName;
    const date = new Date(bet.day + "T00:00:00Z");
    const matchupDate = bet.matchup && this.scope.value !== "night" ? " · " + recentDate.format(date) : "";
    const matchup = make("span", "bet-meta bet-matchup", bet.matchup ? bet.matchup + matchupDate : timingDate.format(date));
    matchup.title = [bet.matchup, timingDate.format(date)].filter(Boolean).join(" · ");
    player.append(name, matchup);
    identity.append(teamMark, player);

    const prop = make("div", "bet-prop");
    const line = make("strong", "bet-line", betPropText(bet));
    line.title = line.textContent;
    const placed = make("time", "", correctionTime.format(new Date(bet.placedAt)) + " ET");
    placed.dateTime = bet.placedAt;
    placed.title = "Time logged";
    const meta = make("div", "bet-meta bet-placement");
    if (bet.units != null) meta.append(document.createTextNode(bet.units + "u · "));
    meta.append(placed);
    meta.title = meta.textContent;
    const labels = make("div", "bet-labels");
    const [playLabel, kalshiLabel] = betPickers.map(picker => this.labelPicker(bet, playerName, picker));
    labels.append(playLabel, kalshiLabel);
    prop.append(line, meta, labels);

    const {status, detail} = betProgress(bet);
    const progress = betProgressView(bet, detail);

    const actions = make("div", "bet-actions");
    const edit = make("button", "bet-edit", "Edit");
    edit.type = "button";
    edit.setAttribute("aria-haspopup", "dialog");
    edit.dataset.betFocus = "edit/" + bet.id;
    edit.addEventListener("click", () => this.openEditor(bet));
    const remove = make("button", "bet-remove", "Remove");
    remove.type = "button";
    remove.dataset.betFocus = "remove/" + bet.id;
    remove.addEventListener("click", async () => {
      if (!confirm("Remove this tracked bet for " + playerName + "?")) return;
      try {
        if (this.demo) localStorage.removeItem(this.prefix + bet.id);
        else await sendUserData({deleted_bets: [bet.id]});
        this.observations.delete(bet.id);
        this.expandedCorrections.delete(bet.id);
        this.bets.delete(bet.id);
        this.refreshViews();
      } catch {
        this.message("This browser could not remove the bet.");
      }
    });
    const [tone, correctionLabel] = betCorrectionStatus(bet);
    const correctionStatus = make("span", "bet-correction-status", correctionLabel);
    correctionStatus.dataset.correctionStatus = tone;
    correctionStatus.title = "Stat correction status after this bet was logged; separate from the result";
    progress.append(correctionStatus);
    actions.append(betStatusView(status), edit, remove);
    row.append(identity, prop, progress, actions);
    const corrections = this.correctionPanel(bet);
    if (corrections) {
      const toggle = make("button", "bet-corrections-toggle", "Corrections");
      toggle.type = "button";
      toggle.dataset.betFocus = "corrections/" + bet.id;
      toggle.setAttribute("aria-controls", corrections.id);
      const update = () => {
        const expanded = this.expandedCorrections.has(bet.id);
        setAttr(toggle, "aria-expanded", expanded);
        setHidden(corrections, !expanded);
      };
      toggle.addEventListener("click", () => {
        if (this.expandedCorrections.has(bet.id)) this.expandedCorrections.delete(bet.id);
        else this.expandedCorrections.add(bet.id);
        update();
      });
      update();
      actions.append(toggle);
      row.append(corrections);
    }
    if (!bet.player && games.length) this.addPicker(row, bet, games);
    return row;
  }

  addPicker(row, saved, games) {
    const candidates = betCandidates(saved, games);
    const choosePlayer = candidates.length > 1;
    const choices = choosePlayer ? candidates : games;
    const select = make("select");
    select.append(new Option(choosePlayer ? "Choose player and matchup" : "Assign matchup", ""),
      ...choices.map((choice, index) => new Option(choosePlayer ?
        choice.player.name + " · " + betMatchup(choice.game) : betMatchup(choice), String(index))));
    if (!choosePlayer && saved.gameId) {
      const index = games.indexOf(betGame(saved, games));
      if (index >= 0) select.value = String(index);
    }
    const label = make("label", "control bet-picker", choosePlayer ? "Player match" : "Matchup");
    select.addEventListener("change", async () => {
      const choice = choices[Number(select.value)];
      if (!select.value || !choice) return;
      const bet = {...this.bets.get(saved.id)};
      if (choosePlayer) this.selectPlayer(bet, choice);
      else this.selectGame(bet, choice);
      this.applyBet(bet, this.slate, this.changes, this.rankings);
      try {
        if (!this.demo) await sendUserData({bets: [bet]});
        this.save(bet);
        this.render();
      } catch {
        this.message("Could not save the matchup. Try again when the tracker is connected.");
      }
    });
    select.firstElementChild.disabled = true;
    label.append(select);
    row.append(label);
  }

  filterByGame(bets, scope) {
    const live = new Set();
    const options = new Map([["", "All games"]]);
    if (!this.historical) options.set("live", "Live games");
    const addMatchup = (day, matchup, isLive) => {
      const key = betMatchupKey(day, matchup);
      if (options.has(key)) return;
      const date = scope === "night" ? "" : " · " + timingDate.format(new Date(day + "T00:00:00Z"));
      options.set(key, matchupKey(matchup) + (isLive ? " · Live" : "") + date);
      if (isLive) live.add(key);
    };
    for (const game of this.historical ? [] : this.liveGames()) {
      addMatchup(this.slate.date, betMatchup(game), true);
    }
    for (const bet of bets) {
      if (bet.matchup) addMatchup(bet.day, bet.matchup, false);
    }

    const optionsSignature = JSON.stringify([...options]);
    if (this.gameFilter.dataset.options !== optionsSignature) {
      const selected = this.gameFilter.value;
      this.gameFilter.replaceChildren(...Array.from(options, ([key, label]) => new Option(label, key)));
      this.gameFilter.value = options.has(selected) ? selected : "";
      this.gameFilter.dataset.options = optionsSignature;
    }
    const selected = this.gameFilter.value;
    if (!selected) return bets;
    return bets.filter(bet => {
      const key = betMatchupKey(bet.day, bet.matchup);
      return selected === "live" ? live.has(key) : key === selected;
    });
  }

  render() {
    const scope = this.scope.value;
    let firstDay = this.day;
    if (scope === "recent" && this.day) {
      const cutoff = new Date(this.day + "T00:00:00Z");
      cutoff.setUTCDate(cutoff.getUTCDate() - 2);
      firstDay = cutoff.toISOString().slice(0, 10);
    }
    const nightBets = [...this.bets.values()].filter(bet => scope === "all" ||
      (bet.day >= firstDay && bet.day <= this.day))
      .sort((a, b) => b.day.localeCompare(a.day) || b.placedAt.localeCompare(a.placedAt));
    const gameBets = this.filterByGame(nightBets, scope);
    const terms = betSearchTerms(this.search.value);
    const filter = this.correctionFilter.value;
    const rank = {confirmed: 0, possible: 1, none: 2, unknown: 3};
    const bets = gameBets.filter(bet => (!terms.length || matchesBetSearch(bet, terms)) &&
      (!filter || betCorrectionStatus(bet)[0] === filter));
    if (this.betOrder.value === "correction") bets.sort((a,b) =>
      rank[betCorrectionStatus(a)[0]] - rank[betCorrectionStatus(b)[0]]);
    const gameFilter = this.gameFilter.value;
    const games = this.slate?.games || [];
    const pending = bets.filter(bet => !bet.player && bet.day === this.slate?.date);
    const signature = JSON.stringify([bets, this.day, this.historical, scope, gameFilter, Boolean(terms.length), pending.length ? [
      games.map(game => [game.id, betMatchup(game)]),
      pending.map(bet => betCandidates(bet, games).map(({game, player}) => [game.id, player.id, player.name])),
    ] : []]);
    if (signature === this.signature) return;
    this.signature = signature;
    const focus = document.activeElement?.dataset.betFocus;
    const rows = bets.map(bet => {
      const row = this.row(bet, bet.day === this.slate?.date ? games : []);
      row.dataset.bet = bet.id;
      return row;
    });
    this.list.replaceChildren(...rows);
    if (focus) this.list.querySelector('[data-bet-focus="' + CSS.escape(focus) + '"]')?.focus({preventScroll: true});
    const empty = byId("bets-empty");
    setText(empty, terms.length ? "No bets match your search with the current filters." : filter ? "No bets match this correction status." :
      gameFilter === "live" ? "No tracked bets in live games." :
      gameFilter ? "No tracked bets for this game." : scope === "recent" ? "No tracked bets in these three nights." :
      scope === "all" || !this.historical ? "Use Track bet in Games to add a player prop." :
      "No tracked bets for this night.");
    setHidden(empty, Boolean(bets.length));
  }
}
