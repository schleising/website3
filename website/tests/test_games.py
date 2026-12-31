from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.templating import Jinja2Templates
from starlette.testclient import TestClient

import website.games.router as games_router_module
from fastapi import Depends, FastAPI, Request


def _set_anonymous_user(request: Request) -> None:
    # Mirror the production soft-auth dependency: with no token cookie,
    # request.state.user is None, and base.html reads it unconditionally.
    request.state.user = None


def _set_logged_in_user(request: Request) -> None:
    # Any authenticated account gets access; no extra privilege flag.
    request.state.user = SimpleNamespace(ai_available=False, can_use_tools=False, username="Steve")


def _build_client(user_dependency: Any) -> TestClient:
    games_router_module.TEMPLATES = Jinja2Templates(str(Path(__file__).resolve().parents[1] / "templates"))
    app = FastAPI(dependencies=[Depends(user_dependency)])
    app.include_router(games_router_module.games_router)
    return TestClient(app, follow_redirects=False)


class AnonymousGamesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = _build_client(_set_anonymous_user)

    def test_index_serves_games_card(self) -> None:
        response = self.client.get("/games/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("<title>Games · Steve's Website</title>", response.text)
        self.assertIn("Super Sprint", response.text)
        self.assertIn('href="/games/sprint/"', response.text)

    def test_sprint_serves_race_mode_with_no_player_name(self) -> None:
        response = self.client.get("/games/sprint/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-game-mode="race"', response.text)
        # No logged-in username: the game falls back to "You".
        self.assertIn('data-player-name=""', response.text)

    def test_sprint_demo_mode(self) -> None:
        response = self.client.get("/games/sprint/?mode=demo")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-game-mode="demo"', response.text)


class LoggedInGamesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = _build_client(_set_logged_in_user)

    def test_index_lists_super_sprint_card(self) -> None:
        response = self.client.get("/games/")
        self.assertEqual(response.status_code, 200)
        body = response.text
        self.assertIn("<title>Games · Steve's Website</title>", body)
        self.assertIn("Super Sprint", body)
        self.assertIn('href="/games/sprint/"', body)
        self.assertNotIn('href="/games/sprint/?mode=', body)
        self.assertNotIn("games-card-actions", body)
        self.assertIn("/css/games/games.css?v1.0.3", body)
        self.assertIn("/images/games/super-sprint.png?v1.0.1", body)
        self.assertIn('width="640" height="360"', body)
        self.assertIn("games-card-image", body)
        self.assertTrue(
            (Path(__file__).resolve().parents[1] / "static" / "images" / "games" / "super-sprint.png").is_file()
        )

    def test_sprint_defaults_to_race_mode(self) -> None:
        response = self.client.get("/games/sprint/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-game-mode="race"', response.text)
        self.assertIn('data-player-name="Steve"', response.text)
        self.assertIn('id="sprint-canvas"', response.text)
        self.assertIn("/js/games/super-sprint.js?v1.0.26", response.text)
        self.assertIn("/js/games/super-sprint-audio.js?v1.0.3", response.text)
        self.assertIn("/css/games/super-sprint.css?v1.1.0", response.text)
        self.assertIn('id="sprint-track-picker"', response.text)
        self.assertIn('id="sprint-race-again"', response.text)
        self.assertIn('id="sprint-sound-toggle"', response.text)
        self.assertIn("Back to track selection", response.text)
        self.assertNotIn("sprint-track-select", response.text)
        # Standalone viewport-filling document: no site chrome.
        self.assertNotIn("site-header", response.text)
        self.assertNotIn('id="sidebar"', response.text)

    def test_sprint_demo_mode(self) -> None:
        response = self.client.get("/games/sprint/?mode=demo")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-game-mode="demo"', response.text)

    def test_sprint_invalid_mode_falls_back_to_race(self) -> None:
        response = self.client.get("/games/sprint/?mode=banana")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-game-mode="race"', response.text)


if __name__ == "__main__":
    unittest.main()
