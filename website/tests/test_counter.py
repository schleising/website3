from __future__ import annotations

import unittest
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.templating import Jinja2Templates
from starlette.testclient import TestClient

import website.counter.router as counter_router_module


def _set_anonymous_user(request: Request) -> None:
    # Mirror the production soft-auth dependency: with no token cookie,
    # request.state.user is None, and base.html reads it unconditionally.
    request.state.user = None


def _build_client() -> TestClient:
    # Render against the repo-local templates directory so the test runs
    # both locally and in the container, where /app/templates exists.
    counter_router_module.TEMPLATES = Jinja2Templates(
        str(Path(__file__).resolve().parents[1] / "templates")
    )
    app = FastAPI(dependencies=[Depends(_set_anonymous_user)])
    app.include_router(counter_router_module.counter_router)
    return TestClient(app)


class CounterPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = _build_client()

    def _assert_counter_page(self, path: str) -> None:
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        body = response.text
        self.assertRegex(body, r'id="counter-value"[^>]*>\s*0\s*<')
        self.assertIn('id="counter-increment"', body)
        self.assertIn('id="counter-increment">Add one<', body)
        self.assertIn('id="counter-reset"', body)
        self.assertIn('id="counter-status"', body)
        self.assertIn('aria-live="polite"', body)
        self.assertIn("/js/counter/counter.js?v1.2.0", body)
        self.assertIn("/css/counter/counter.css?v1.3.0", body)
        self.assertIn('id="counter-animation" class="site-select"', body)
        for animation in ("pop", "pulse", "confetti"):
            self.assertIn(f'<option value="{animation}"', body)
        self.assertIn("<title>Counter · Steve's Website</title>", body)
        self.assertIn("https://www.schleising.net/counter/", body)

    def test_get_counter_without_trailing_slash(self) -> None:
        self._assert_counter_page("/counter")

    def test_get_counter_with_trailing_slash(self) -> None:
        self._assert_counter_page("/counter/")

    def test_no_increment_api_route(self) -> None:
        response = self.client.post("/counter/api/increment")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
