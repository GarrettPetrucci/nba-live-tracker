import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app import create_app
from scorekeepers import scorekeeper_rankings
from scorekeeper_baseline import BASELINE

class PublicReleaseTests(unittest.IsolatedAsyncioTestCase):
    def test_no_private_seed_and_missing_teams_have_unknown_grades(self):
        self.assertEqual(BASELINE, {})
        day = date(2026, 12, 12)
        result = scorekeeper_rankings(None, day, day)
        self.assertEqual(result["games"], 0)
        self.assertIsNone(result["baselineDate"])
        self.assertEqual(len(result["crews"]), 30)
        self.assertTrue(all(c["grade"] is None and c["rank"] is None for c in result["crews"]))

    async def test_offline_dashboard_and_preview_in_disposable_profile(self):
        with TemporaryDirectory() as folder:
            app = create_app("nba", offline=True, profile_directory=Path(folder))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    index = await client.get("/")
                    preview = await client.get("/api/snapshot?demo=1")
                    scores = await client.get("/api/scorekeepers?demo=true")
            self.assertIn("Locked In", index.text)
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.json()["mode"], "mock")
            self.assertEqual(len(preview.json()["games"]), 9)
            self.assertEqual(scores.status_code, 200)
            self.assertIsNone(scores.json()["baselineDate"])
            self.assertEqual(scores.json()["games"], 0)
