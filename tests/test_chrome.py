"""Browser tests against a running tracker. Set NBA_TRACKER_TEST_URL to enable."""

import copy
import json
import os
import unittest

from sample_feed import sample_snapshot

URL = os.environ.get("NBA_TRACKER_TEST_URL")


@unittest.skipUnless(URL, "Set NBA_TRACKER_TEST_URL to test installed Chrome")
class ChromeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(channel="chrome")
        cls.addClassCleanup(cls.browser.close)
        print(f"Chrome {cls.browser.version}")

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1920, "height": 1080})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(error))
        self.addCleanup(lambda: self.assertEqual(self.errors, []))
        self.data = sample_snapshot(0)
        self.http_status = 200
        self.requests = 0
        self.page.clock.install()
        self.page.route("**/api/snapshot?demo=1", self.serve)
        self.page.goto(URL.rstrip("/") + "/?demo=1", wait_until="domcontentloaded")
        self.page.locator(".game").first.wait_for()

    def serve(self, route):
        self.requests += 1
        route.fulfill(status=self.http_status, content_type="application/json", body=json.dumps(self.data))

    def next_frame(self):
        with self.page.expect_response("**/api/snapshot?demo=1"):
            self.page.clock.run_for(10000)
        self.page.locator("#feed-label").wait_for()

    def rows(self, card=0, team=0):
        return self.page.locator(".game").nth(card).locator(".team").nth(team).locator("tbody tr:visible")

    def test_default_five_follow_substitutions_and_include_steals(self):
        self.assertEqual(self.page.locator("#players").input_value(), "court")
        self.assertEqual(self.rows().count(), 5)
        self.assertEqual(self.rows().locator(".court-icon.on").count(), 5)
        self.assertTrue(self.rows().first.locator("[data-column=stl]").is_visible())
        self.assertTrue(self.rows().first.locator("[data-column=stl]").inner_text().isdigit())
        outgoing = self.page.locator('.game').first.locator('.team').first.get_by_title("Miles Ramos")
        incoming = self.page.locator('.game').first.locator('.team').first.get_by_title("Emmett Ellis")
        self.assertEqual(outgoing.filter(visible=True).count(), 1)
        self.assertEqual(incoming.filter(visible=True).count(), 0)
        self.data = sample_snapshot(1)
        self.next_frame()
        incoming.filter(visible=True).wait_for()
        self.assertEqual(outgoing.filter(visible=True).count(), 0)
        self.assertEqual(self.rows().count(), 5)
        self.page.locator(".game").first.locator(".bench").first.click()
        outgoing.filter(visible=True).wait_for()
        self.assertEqual(self.rows().count(), 8)
        self.assertEqual(self.rows(team=1).count(), 5)

    def test_jersey_number_in_player_tooltip_and_search(self):
        player = self.data["games"][0]["away"]["players"][0]
        row = self.rows().first
        visible_name = row.locator(".player-name:visible")
        visible_name.hover()
        self.assertEqual(visible_name.get_attribute("title"), player["name"] + " · #0")
        self.page.locator("#search").fill(player["name"])
        search_name = self.page.locator(
            f'#search-results [data-search-player="{player["id"]}"] .player-name:visible')
        self.assertEqual(search_name.get_attribute("title"), player["name"] + " · #0")
        self.page.locator("#search").clear()
        player["jersey"] = None
        self.next_frame()
        self.assertEqual(visible_name.get_attribute("title"), player["name"])

    def test_starters_and_on_court_are_different_filters(self):
        self.page.locator("#players").select_option("starters")
        self.assertEqual(self.rows().count(), 5)
        self.assertEqual(self.rows().locator(".court-icon.off").count(), 1)
        self.page.locator("#players").select_option("court")
        self.assertEqual(self.rows().count(), 5)
        self.assertEqual(self.rows().locator(".court-icon.on").count(), 5)
        self.assertEqual(self.rows().and_(self.page.locator('[data-role="B"]')).count(), 1)
        self.page.locator("#players").select_option("all")
        self.assertEqual(self.rows().count(), 8)
        self.assertEqual(self.rows(card=6).and_(self.page.locator('[data-role="DNP"]')).count(), 1)

    def test_bench_expansion_and_search_are_independent(self):
        self.page.locator("#players").select_option("starters")
        buttons = self.page.locator(".game").first.locator(".bench")
        buttons.first.click()
        self.assertEqual(self.rows().count(), 8)
        self.assertEqual(self.rows(team=1).count(), 5)
        self.assertEqual(self.rows(card=1).count(), 5)
        buttons.nth(1).click()
        buttons.first.click()
        self.assertEqual(self.rows(team=1).count(), 8)
        self.assertEqual(self.rows().count(), 5)
        self.page.locator("#search").fill("Nico Reyes")
        result = self.page.locator("#search-results .game").first
        self.assertEqual(result.locator("tbody tr[data-player]:visible").count(), 1)
        self.assertEqual(result.locator(".player-name:visible").inner_text(), "Nico Reyes")
        self.page.locator("#search").clear()
        self.assertEqual(self.rows(team=1).count(), 8)

    def test_refresh_keeps_nodes_order_expansion_and_scroll(self):
        self.page.locator("#column-picker summary").click()
        self.page.get_by_label("Plus/minus", exact=True).check()
        self.page.locator("#column-picker summary").click()
        first = self.page.locator(".game").first
        first.locator(".bench").first.click()
        first.locator("tbody tr:visible").first.evaluate("(node) => { window.originalRow = node; }")
        result = self.page.locator(".game").evaluate_all("(nodes) => nodes.map(node => node.dataset.game)")
        self.page.set_viewport_size({"width": 1920, "height": 450})
        self.page.evaluate("scrollTo(0, 225)")
        old_scroll = self.page.evaluate("scrollY")
        self.data = copy.deepcopy(self.data)
        team = self.data["games"][0]["away"]
        team["players"][0]["stats"]["pts"] = 32
        team["players"][0]["stats"]["pm"] = -13
        team["players"].reverse()
        self.data["games"].reverse()
        self.next_frame()
        first.locator("td[data-column=pts].increase", has_text="32").wait_for()
        first.locator("tbody tr:visible").first.evaluate("(node) => { if (node !== window.originalRow) throw Error('Row replaced'); }")
        first.locator("tbody tr:visible").first.locator("td[data-column=pm].decrease", has_text="-13").wait_for()
        self.assertEqual(self.page.locator(".game").evaluate_all("(nodes) => nodes.map(node => node.dataset.game)"), result)
        self.assertEqual(self.rows().count(), 8)
        self.assertEqual(self.page.evaluate("scrollY"), old_scroll)
        self.assertEqual(self.requests, 2)

    def test_connection_failure_retains_stats_and_clears_court_indicators(self):
        self.page.locator("#players").select_option("starters")
        before = self.rows().first.locator("[data-column=pts]").inner_text()
        self.http_status = 503
        self.next_frame()
        self.page.get_by_text("Dashboard connection lost", exact=True).wait_for()
        self.assertEqual(self.rows().first.locator("[data-column=pts]").inner_text(), before)
        self.assertEqual(self.rows().locator(".court-icon.unknown").count(), 5)
        self.http_status = 200
        self.next_frame()
        self.page.get_by_text("Simulated feed", exact=True).wait_for()
        self.assertEqual(self.rows().locator(".court-icon.on").count(), 4)

    def test_viewports_columns_preferences_filters_and_pin(self):
        for width, height in ((2560, 1440), (1920, 1080)):
            self.page.set_viewport_size({"width": width, "height": height})
            for across in ("2", "3", "4"):
                self.page.locator("#grid-width").select_option(across)
                grid = self.page.locator("#games").evaluate("(grid) => getComputedStyle(grid).gridTemplateColumns")
                self.assertEqual(len(grid.split()), int(across))
                team_grid = self.page.locator(".teams").first.evaluate("(team) => getComputedStyle(team).gridTemplateColumns")
                self.assertEqual(len(team_grid.split()), 2)
                self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)
        self.page.locator('[data-filter="final"]').click()
        self.assertEqual(self.page.locator(".game:visible").count(), 1)
        self.page.locator('[data-filter="all"]').click()
        last = self.page.locator(".game").last.get_attribute("data-game")
        self.page.locator(".game").last.locator(".pin").click()
        self.assertEqual(self.page.locator(".game").first.get_attribute("data-game"), last)
        self.page.locator(".game").first.locator(".pin").click()
        self.assertEqual(self.page.locator(".game").last.get_attribute("data-game"), last)
        self.page.locator("#theme").click()
        self.page.locator("#column-picker summary").click()
        self.assertTrue(self.page.get_by_label("Steals", exact=True).is_checked())
        self.page.get_by_label("Position", exact=True).uncheck()
        self.page.locator("#refresh").select_option("30")
        self.page.reload(wait_until="domcontentloaded")
        self.page.locator(".game").first.wait_for()
        self.assertEqual(self.page.locator("html").get_attribute("data-theme"), "light")
        self.assertEqual(self.page.locator("#refresh").input_value(), "30")
        self.assertTrue(self.page.locator("th[data-column=stl]").first.is_visible())
        self.assertFalse(self.page.locator("th[data-column=pos]").first.is_visible())

    def test_saved_preferences_upgrade_to_active_five_and_steals(self):
        self.page.evaluate("""() => {
          localStorage.removeItem("nba-live-tracker.preferences.v2");
          localStorage.setItem("nba-live-tracker.preferences.v1", JSON.stringify({
            players: "starters", columns: ["pts"], theme: "light", width: "2"
          }));
        }""")
        self.page.reload(wait_until="domcontentloaded")
        self.page.locator(".game").first.wait_for()
        self.assertEqual(self.page.locator("#players").input_value(), "court")
        self.assertTrue(self.rows().first.locator("[data-column=stl]").is_visible())
        self.assertFalse(self.rows().first.locator("[data-column=ast]").is_visible())
        self.assertEqual(self.page.locator("html").get_attribute("data-theme"), "light")
        self.assertEqual(self.page.locator("#grid-width").input_value(), "2")

    def test_search_puts_season_averages_under_the_matching_player(self):
        player = self.data["games"][0]["away"]["players"][0]
        player.update(name="Kris Murray", shortName="K. Murray")
        player["stats"]["three"] = [2, 4]
        self.data["mode"] = "espn"
        self.page.route("**/api/snapshot", self.serve)
        stats = {"season": "2026-27", "games": 19, "source": "ESPN",
                 "stats": {"pts": 10.4, "reb": 5.0, "stl": 1.2, "three": [2.1, 6.2]}}
        requests = []

        def respond(route):
            requests.append(route.request.url)
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"average": stats}))

        self.page.route("**/api/averages/" + player["id"], respond)
        history = {"games": [
            {"id": "101", "date": "2026-12-01", "opponent": "@ CHI", "stats": {"pts": 7, "three": [1, 5]}},
            {"id": "102", "date": "2026-11-30", "opponent": "vs TOR", "stats": {"pts": 9, "three": [2, 9]}},
            {"id": "103", "date": "2026-11-28", "opponent": "@ NY", "stats": {"pts": 14, "three": [2, 5]}},
        ], "average": {"pts": 10.0, "three": [5 / 3, 19 / 3]}, "error": None}
        self.page.route("**/api/recent-games/" + player["id"] + "?exclude=*", lambda route:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps(history)))
        self.page.goto(URL.rstrip("/") + "/", wait_until="domcontentloaded")
        self.page.locator(".game").first.wait_for()
        self.assertEqual(self.page.locator(".season-average:visible").count(), 0)
        self.page.locator("#column-picker summary").click()
        self.page.get_by_label("Three-pointers", exact=True).check()
        self.page.locator("#column-picker summary").click()
        self.page.locator("#search").fill("K. Murray")
        self.page.clock.run_for(300)
        row = self.page.locator(f'tr[data-player="{player["id"]}"] + .season-average')
        row.get_by_text("2026-27 · 19 GP", exact=True).wait_for()
        self.assertEqual(row.locator('[data-column="pts"]').inner_text(), "10.4")
        self.assertEqual(row.locator('[data-column="stl"]').inner_text(), "1.2")
        self.assertEqual(row.locator('[data-column="pts"]').evaluate("(cell) => getComputedStyle(cell).color"),
                         row.locator('[data-column="reb"]').evaluate("(cell) => getComputedStyle(cell).color"))
        self.assertEqual(len(requests), 1)
        self.page.get_by_text("Last 3 avg", exact=True).wait_for()
        self.assertEqual(self.page.locator(".recent-game:visible").count(), 3)
        self.assertEqual(self.page.locator(".recent-average [data-column=pts]").inner_text(), "10.0")
        self.assertEqual(row.locator('[data-column="three"]').inner_text(), "2.1")
        self.assertEqual(self.page.locator(".recent-average [data-column=three]").inner_text(), "1.7")
        self.assertEqual(self.page.locator(".recent-game [data-column=three]").first.inner_text(), "1/5")
        self.assertEqual(self.page.locator('#search-results tr[data-player] [data-column="three"]').inner_text(), "2/4")
        sizes = row.evaluate("""average => [
          parseFloat(getComputedStyle(average.previousElementSibling.querySelector('[data-column="pts"]')).fontSize),
          parseFloat(getComputedStyle(average.querySelector('[data-column="pts"]')).fontSize)
        ]""")
        self.assertGreaterEqual(sizes[0] - sizes[1], 2)
        self.assertEqual(row.locator("xpath=ancestor::article").locator(".team:visible").count(), 1)
        self.page.locator("#search").clear()
        self.assertFalse(row.is_visible())

    def test_stat_changes_updates_in_its_own_tab(self):
        self.page.locator(".game").first.evaluate("(node) => { window.firstGame = node; }")
        self.page.locator("[data-view=changes]").click()
        self.assertIn("view=changes", self.page.url)
        self.assertFalse(self.page.locator("#games").is_visible())
        self.assertTrue(self.page.locator("#changes-empty").is_visible())
        self.data = sample_snapshot(1)
        self.next_frame()
        row = self.page.locator(".change-entry").first
        row.get_by_text("Possible transfer").wait_for()
        change, = self.data["changes"]
        game = next(game for game in self.data["games"] if game["id"] == change["gameId"])
        team = next(team for team in (game["away"], game["home"]) if team["code"] == change["team"])
        logo = row.locator(".change-logo")
        self.assertEqual(logo.get_attribute("src"), team["logo"])
        self.assertEqual(logo.get_attribute("alt"), team["code"])
        recipient = next(player for player in team["players"] if player["id"] == change["to"]["id"])
        self.assertEqual(row.locator('[data-direction="given"] .change-name').get_attribute("title"),
                         recipient["name"] + " · #" + recipient["jersey"])
        self.assertEqual(self.page.locator("#games .change-logo").count(), 0)
        self.assertTrue(row.get_by_text("Assists", exact=True).is_visible())
        taken = row.locator('.change-person[data-direction="taken"]')
        given = row.locator('.change-person[data-direction="given"]')
        self.assertTrue(taken.get_by_text("Taken from").is_visible())
        self.assertTrue(given.get_by_text("Given to").is_visible())
        self.assertEqual(taken.locator(".change-marker").inner_text(), "×")
        self.assertEqual(given.locator(".change-marker").inner_text(), "✓")
        self.assertEqual(taken.locator(".change-delta").inner_text(), "−1")
        self.assertEqual(given.locator(".change-delta").inner_text(), "+1")
        self.assertFalse(self.page.locator("#changes-empty").is_visible())
        self.page.locator("[data-view=games]").click()
        self.assertTrue(self.page.locator("#games").is_visible())
        self.assertTrue(self.page.locator(".game").first.evaluate("(node) => node === window.firstGame"))

    def test_date_switcher_and_correction_filters(self):
        live = sample_snapshot(0)
        current = live["date"]
        historical = copy.deepcopy(live)
        historical.update(date="2026-01-14", calendarDate=current)
        historical["games"] = [game for game in live["games"] if game["status"] == "final"]
        final, = historical["games"]
        away, home = final["away"], final["home"]
        recipient = {"id": away["players"][0]["id"], "name": "Test Player"}
        shared = {
            "gameId": final["id"], "matchup": away["code"] + " @ " + home["code"],
            "from": None, "to": recipient, "observedAt": "2026-01-15T01:00:00+00:00",
        }
        reb = {"label": "REB", "amount": 1, "playRevised": True, "toValues": [6, 7]}
        ast = {"label": "AST", "amount": 1, "playRevised": True, "toValues": [4, 5]}
        historical["changes"] = [
            {**shared, "id": 3, "team": away["code"], "stats": [reb, ast]},
            {**shared, "id": 2, "team": home["code"], "stats": [reb]},
            {**shared, "id": 1, "team": away["code"], "to": {"id": "2", "name": "Another Player"}, "stats": [reb]},
        ]
        requested = []

        def serve_history(route):
            requested.append(route.request.url)
            route.fulfill(json=historical)

        self.page.route("**/api/snapshot", lambda route: route.fulfill(json=live))
        self.page.route("**/api/history?date=*", serve_history)
        self.page.route("**/api/stat-changes/stream", lambda route: route.fulfill(status=204))
        self.page.goto(URL.rstrip("/") + "/", wait_until="domcontentloaded")
        self.page.locator("#games .game").first.wait_for()
        self.page.locator('[data-filter="live"]').click()
        self.page.locator("#slate-date").fill("2026-01-14")
        final_card = self.page.locator('#games .game[data-status="final"]:visible')
        final_card.wait_for()
        self.assertEqual(final_card.count(), 1)
        self.assertTrue(self.page.locator('[data-filter="final"]').is_visible())
        self.assertEqual(self.page.locator('[data-filter="all"]').get_attribute("aria-pressed"), "true")
        self.assertGreater(final_card.locator(".bench:visible").count(), 0)

        self.page.locator('[data-view="changes"]').click()
        cards = self.page.locator(".change-entry")
        self.assertIn("date=2026-01-14", self.page.url)
        self.assertEqual(cards.count(), 4)
        self.page.locator("#change-player").fill("T. Player")
        self.page.locator("#change-team").select_option(away["code"])
        self.page.locator("#change-stat").select_option("REB")
        self.assertEqual(cards.count(), 1)
        self.assertEqual(cards.first.locator("h3").inner_text(), "Rebounds")
        self.page.locator("#change-stat").select_option("STL")
        self.assertTrue(self.page.get_by_text("No stat changes match these filters.").is_visible())
        self.page.locator("#change-player").clear()
        self.page.locator("#change-team").select_option("")
        self.page.locator("#change-stat").select_option("")
        self.assertEqual(cards.evaluate_all("rows => rows.map(row => row.dataset.changeId)"), ["3", "3", "2", "1"])
        self.assertEqual(len(requested), 1)

        self.page.locator("#live-slate").click()
        self.page.locator('[data-view="games"]').click()
        self.page.locator('#games .game[data-status="live"]:visible').first.wait_for()
        self.assertNotIn("date=", self.page.url)
        self.assertEqual(self.page.locator("#slate-date").input_value(), current)

    def test_late_credit_shows_the_recipient_and_elapsed_time(self):
        self.page.set_viewport_size({"width": 944, "height": 1080})
        self.page.locator("[data-view=changes]").click()
        self.data = sample_snapshot(1)
        entry, = self.data["changes"]
        entry.update(observedAt="2026-12-03T02:00:00+00:00", **{"from": None})
        stat, = entry["stats"]
        stat.update(playRevised=True, fromValues=None, toValues=[1, 2], plays=[
            {"id": "91", "number": "91", "period": 3, "clock": "7:45",
             "recordedAt": "2026-12-03T01:58:35Z"},
        ])
        self.next_frame()
        row = self.page.locator(".change-entry").first
        row.get_by_text("Late credit", exact=True).wait_for()
        self.assertEqual(row.locator(".change-name").all_inner_texts(), [entry["to"]["name"]])
        self.assertEqual(row.locator(".change-role").all_inner_texts(), ["Credited to"])
        self.assertEqual(row.locator(".change-values").all_inner_texts(), ["1 → 2"])
        self.assertEqual(row.locator(".change-delta").all_inner_texts(), ["+1"])
        self.assertIn("Q3 7:45 · Play #91 · Detected 1m 25s after play", row.locator(".change-play").inner_text())
        self.assertTrue(row.evaluate("(row) => row.scrollWidth <= row.clientWidth"))

    def test_rebound_correction_shows_play_and_both_totals_at_half_screen(self):
        self.page.set_viewport_size({"width": 944, "height": 1080})
        self.page.locator("[data-view=changes]").click()
        self.data = sample_snapshot(1)
        entry, = self.data["changes"]
        entry.update(observedAt="2026-12-03T02:00:00+00:00", matchup="BKN @ OKC")
        entry["from"]["name"], entry["to"]["name"] = "Julius Randle", "Danny Wolf"
        rebound = {
            "label": "REB", "amount": 1, "playRevised": True, "boxPending": True,
            "fromValues": None, "toValues": None, "fromBase": 7, "toBase": 2,
            "plays": [{"id": "play-264", "number": "264", "period": 2, "clock": "4:31",
                       "type": "Defensive Rebound", "recordedAt": "2026-12-03T01:58:35Z"}],
        }
        entry["stats"] = [rebound, {**rebound, "label": "DREB"}]
        self.next_frame()
        row = self.page.locator(".change-entry").first
        row.get_by_role("heading", name="Rebounds").wait_for()
        self.assertEqual(self.page.locator(".change-entry").count(), 1)
        self.assertIn("Q2 4:31 · Play #264", row.locator(".change-play").inner_text())
        self.assertIn("Detected 1m 25s after play", row.locator(".change-play").inner_text())
        self.assertEqual(row.locator(".change-values").all_inner_texts(),
                         ["7 before · Awaiting updated total", "2 before · Awaiting updated total"])
        self.assertEqual(row.locator(".change-delta").all_inner_texts(), ["−1", "+1"])
        self.assertTrue(row.evaluate("(row) => row.scrollWidth <= row.clientWidth"))

        rebound.update(boxPending=False, fromValues=[7, 6], toValues=[2, 3])
        self.data["changeRevision"] += 1
        self.next_frame()
        row.get_by_text("7 → 6").wait_for()
        self.assertEqual(row.locator(".change-values").all_inner_texts(), ["7 → 6", "2 → 3"])

    def test_out_marker_is_red_and_sits_between_name_and_role(self):
        self.page.locator("#players").select_option("all")
        injured = next(p for p in self.data["games"][0]["away"]["players"] if p["out"])
        row = self.page.locator(f'tr[data-player="{injured["id"]}"]')
        self.assertTrue(row.get_by_text("OUT", exact=True).is_visible())
        self.assertEqual(row.locator(".player-label:has(.player-availability) + .role").count(), 1)
        indicator = row.locator(".court-icon.out")
        self.assertTrue(indicator.is_visible())
        colors = row.evaluate("""row => [
          getComputedStyle(row.querySelector(".player-availability")).color,
          getComputedStyle(row.querySelector(".court-icon")).backgroundColor
        ]""")
        self.assertEqual(colors[0], colors[1])
        self.assertFalse(self.rows().first.locator(".player-availability").is_visible())

    def test_half_screen_wraps_full_names_with_stats_and_injury_labels(self):
        self.page.locator("#players").select_option("all")
        self.page.locator("#grid-width").select_option("3")
        team = self.data["games"][0]["away"]
        active = team["players"][0]
        injured = next(player for player in team["players"] if player["out"])
        active.update(name="Nickeil Alexander-Walker", shortName="N. Alexander-Walker")
        injured.update(name="Donte DiVincenzo", shortName="D. DiVincenzo")
        self.next_frame()
        table = self.page.locator(".game").first.locator("table").first
        for width in (944, 1264):
            self.page.set_viewport_size({"width": width, "height": 1040})
            for player in (active, injured):
                name = table.locator(f'tr[data-player="{player["id"]}"] .player-name')
                self.assertEqual(name.inner_text(), player["name"])
                measured = name.evaluate("""node => {
                    const bounds = document.createRange();
                    bounds.selectNodeContents(node);
                    const cell = node.closest("td").getBoundingClientRect();
                    const parts = [...bounds.getClientRects()];
                    return {
                        fits: parts.every(rect => rect.left >= cell.left && rect.right <= cell.right + 1),
                        wraps: parts.length > 1,
                        scroll: node.closest(".table-scroll").scrollWidth - node.closest(".table-scroll").clientWidth
                    };
                }""")
                self.assertTrue(measured["fits"])
                self.assertEqual(measured["scroll"], 0)
                if width == 944:
                    self.assertTrue(measured["wraps"])
            self.assertTrue(table.get_by_text("OUT", exact=True).first.is_visible())
            cards = self.page.locator("#games > .game").evaluate_all("""games =>
                games.slice(0, 3).map(game => {
                    const {top, bottom} = game.getBoundingClientRect();
                    return [top, bottom];
                })
            """)
            self.assertEqual(len({tuple(bounds) for bounds in cards}), 1)

    def test_half_screen_keeps_player_rows_and_column_headers(self):
        self.page.locator("#grid-width").select_option("4")
        for width, height, expected in (
            (2560, 1440, 4), (1920, 1080, 4), (1440, 900, 4),
            (1280, 1440, 4), (1264, 1400, 4), (1080, 800, 4),
            (1024, 1040, 4), (960, 1080, 4), (944, 1040, 4), (390, 730, 1),
        ):
            self.page.set_viewport_size({"width": width, "height": height})
            dimensions = self.page.locator("#games").evaluate("""grid => ({
              lanes: getComputedStyle(grid).gridTemplateColumns.split(" ").length,
              overflow: document.documentElement.scrollWidth - innerWidth
            })""")
            self.assertEqual(dimensions, {"lanes": expected, "overflow": 0})
        self.page.set_viewport_size({"width": 2560, "height": 1440})
        self.page.locator("#grid-width").select_option("2")
        large = self.page.locator(".game table").first.evaluate("""table => ({
          layout: getComputedStyle(table).tableLayout,
          chartOverflow: table.parentElement.scrollWidth - table.parentElement.clientWidth
        })""")
        self.assertEqual(large, {"layout": "fixed", "chartOverflow": 0})

        for width in (944, 1264):
            self.page.set_viewport_size({"width": width, "height": 1040})
            for count in (2, 3, 4):
                self.page.locator("#grid-width").select_option(str(count))
                self.assertEqual(self.page.locator("#games").evaluate(
                    "(grid) => getComputedStyle(grid).gridTemplateColumns.split(' ').length"), count)
        self.page.set_viewport_size({"width": 1264, "height": 1400})
        self.page.locator("#grid-width").select_option("3")
        self.page.locator("#column-picker summary").click()
        self.page.get_by_label("Blocks", exact=True).check()
        self.page.locator("#column-picker summary").click()
        first = self.page.locator(".game").first
        first.locator('th[data-column="blk"]').first.wait_for()
        first.locator('.teams[data-stack-teams="true"]').wait_for()
        scan = first.evaluate("""game => ({
          headers: [...game.querySelectorAll("thead th[data-column]:not([hidden])")].map(header => header.textContent),
          rows: [...game.querySelectorAll("tbody tr[data-player]:not([hidden])")].every(row => getComputedStyle(row).display === "table-row"),
          pointsWidth: game.querySelector('th[data-column="pts"]').clientWidth,
          overflow: [...game.querySelectorAll(".table-scroll")].map(area => area.scrollWidth - area.clientWidth)
        })""")
        self.assertIn("BLK", scan["headers"])
        self.assertTrue(scan["rows"])
        self.assertGreater(scan["pointsWidth"], 27)
        self.assertEqual(scan["overflow"], [0, 0])

        self.page.set_viewport_size({"width": 944, "height": 1040})
        self.page.locator("#column-picker summary").click()
        for checkbox in self.page.locator("#column-options input").all():
            checkbox.check()
        scroll = first.locator(".table-scroll").first
        first.locator('.teams[data-stack-teams="true"]').wait_for()
        measured = scroll.evaluate("""area => ({
          overflow: area.scrollWidth - area.clientWidth,
          columns: area.querySelectorAll("thead th[data-column]:not([hidden])").length
        })""")
        self.assertEqual(measured["columns"], 15)
        self.assertGreater(measured["overflow"], 0)
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 944)
        for theme in ("dark", "light"):
            if theme == "light":
                self.page.locator("#theme").click()
            colors = scroll.evaluate("""scroll => [...scroll.querySelectorAll("thead th[data-column]")].map(header => {
              const cell = scroll.querySelector('tbody tr:not([hidden]) td[data-column="' + header.dataset.column + '"]');
              return [header.dataset.column, getComputedStyle(header).color, getComputedStyle(cell).color];
            })""")
            self.assertEqual(len(colors), 15)
            self.assertEqual(len({entry[1] for entry in colors}), 1)
            self.assertEqual(len({entry[2] for entry in colors if entry[0] != "pos"}), 1)

    def test_final_filter_starts_compact_and_can_show_the_full_roster(self):
        player_mode = self.page.locator("#players")
        self.assertEqual(player_mode.input_value(), "court")
        self.page.locator('[data-filter="final"]').click()
        self.assertTrue(player_mode.is_visible())
        self.assertEqual(player_mode.input_value(), "starters")
        self.assertTrue(player_mode.locator('option[value="court"]').get_attribute("hidden") is not None)

        final = self.page.locator('.game[data-status="final"]:visible').first
        away, home = final.locator(".team").all()
        visible_players = 'tbody tr[data-player]:visible'
        for team in (away, home):
            players = team.locator(visible_players)
            self.assertEqual(players.count(), 5)
            self.assertEqual(team.locator('tbody tr[data-role="S"]:visible').count(), 5)
            self.assertTrue(players.first.locator('[data-column="pts"]').inner_text().isdigit())

        # Players added to a final injury report can have no starter flag.
        game = next(game for game in self.data["games"] if game["status"] == "final")
        game["away"]["players"][-1]["starter"] = None
        self.next_frame()
        bench = away.locator(".bench")
        bench.click()
        self.assertEqual(bench.get_attribute("aria-expanded"), "true")
        self.assertEqual(away.locator(visible_players).count(), 8)
        self.assertGreater(away.locator('tbody tr[data-role="B"]:visible').count(), 0)
        self.assertGreater(away.locator('tbody tr[data-role="DNP"]:visible').count(), 0)
        self.assertEqual(home.locator(visible_players).count(), 5)
        bench.click()
        self.assertEqual(away.locator(visible_players).count(), 5)

        self.page.locator('[data-filter="live"]').click()
        self.assertEqual(player_mode.input_value(), "court")
        self.assertEqual(self.rows().count(), 5)

        self.page.locator('[data-filter="final"]').click()
        player_mode.select_option("all")
        for team in (away, home):
            self.assertEqual(team.locator(visible_players).count(), 8)
            self.assertFalse(team.locator(".bench").is_visible())
        player_mode.select_option("starters")
        for team in (away, home):
            self.assertEqual(team.locator(visible_players).count(), 5)
            self.assertTrue(team.locator(".bench").is_visible())

    def test_matching_teammates_and_other_players_each_get_one_stacked_entry(self):
        self.page.set_viewport_size({"width": 1264, "height": 1400})
        self.page.locator("#grid-width").select_option("4")
        first = self.data["games"][0]["away"]["players"]
        second = self.data["games"][1]["away"]["players"]
        first[0].update(name="Cam Spencer", shortName="C. Spencer")
        first[1].update(name="Cameron Boozer", shortName="C. Boozer")
        second[0].update(name="Cam Carr", shortName="C. Carr")
        self.next_frame()
        self.page.locator("#search").fill("cam")
        results = self.page.locator("#search-results .game")
        self.assertEqual(results.count(), 3)
        contents = results.evaluate_all("""cards => cards.map(card => ({
          left: card.getBoundingClientRect().left,
          top: card.getBoundingClientRect().top,
          names: [...card.querySelectorAll('tr[data-player]:not([hidden]) .player-name')].map(p => p.textContent),
          overflow: Math.max(...[...card.querySelectorAll('.table-scroll')].map(p => p.scrollWidth - p.clientWidth))
        }))""")
        self.assertEqual([detail["names"] for detail in contents],
                         [["Cam Spencer"], ["Cameron Boozer"], ["Cam Carr"]])
        self.assertEqual(len({detail["left"] for detail in contents}), 1)
        self.assertEqual(len({detail["top"] for detail in contents}), 3)
        self.assertEqual([detail["overflow"] for detail in contents], [0, 0, 0])
        self.assertFalse(self.page.locator("#games").is_visible())
        self.page.locator("#search").clear()
        self.assertTrue(self.page.locator("#games").is_visible())

    def test_full_screen_control(self):
        self.page.locator("#fullscreen").click()
        self.page.get_by_text("Exit full screen", exact=True).wait_for()
        self.assertTrue(self.page.evaluate("Boolean(document.fullscreenElement)"))
        self.page.locator("#fullscreen").click()
        self.page.get_by_text("Full screen", exact=True).wait_for()
        self.assertFalse(self.page.evaluate("Boolean(document.fullscreenElement)"))


if __name__ == "__main__":
    unittest.main()
