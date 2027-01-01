import unittest
from importlib.util import find_spec

from aiohttp import web


class Origin(unittest.IsolatedAsyncioTestCase):
    async def test_no_follow_redirects(self):
        self.assertIsNotNone(find_spec("meshbridge.client"), "Missing same-origin Matrix transport")
        from meshbridge.client import MatrixClient

        seen = []

        async def redirect(req):
            seen.append(req.path)
            if req.path.endswith("/other"):
                return web.Response()
            raise web.HTTPTemporaryRedirect("/other")

        app = web.Application()
        app.router.add_get("/{path:.*}", redirect)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        client = MatrixClient("http://127.0.0.1:" + str(runner.addresses[0][1]))
        try:
            reply = await client.send("GET", "/_matrix/client/v3/account/whoami")
            self.assertEqual(reply.status, 307)
            reply.release()
            self.assertEqual(len(seen), 1)
        finally:
            await client.close()
            await runner.cleanup()
