import unittest

import httpx

from followup.app import app


class HealthTest(unittest.IsolatedAsyncioTestCase):
    async def test_health_returns_exact_json(self):
        # ASGITransport calls the app in process, so no network is used.
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/health")

        self.assertEqual(response.status_code, 200)
        media_type = response.headers["content-type"].split(";")[0].strip()
        self.assertEqual(media_type, "application/json")
        self.assertEqual(response.json(), {"status": "ok"})
