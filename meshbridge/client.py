"""Matrix transport for the bot and the scoped virtual senders."""

import nio
from nio.client.async_client import client_session


class MatrixClient(nio.AsyncClient):
    @client_session
    async def send(self, method, path, data=None, headers=None, trace_context=None, timeout=None):
        # Never forward a signed-in request or encrypted body through a redirect.
        if not path.startswith("/_matrix/"):
            raise ValueError("unexpected Matrix endpoint")
        return await self.client_session.request(
            method,
            self.homeserver + path,
            data=data,
            ssl=self.ssl,
            headers=headers,
            trace_request_ctx=trace_context,
            timeout=self.config.request_timeout if timeout is None else timeout,
            allow_redirects=False,
        )
