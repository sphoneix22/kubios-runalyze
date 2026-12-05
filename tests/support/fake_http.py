"""In-memory HTTP transport used by unit and end-to-end tests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from kubios_runalyze.runalyze import Response


@dataclass(frozen=True)
class RecordedRequest:
    """One POST captured by :class:`FakeTransport`."""

    url: str
    body: bytes
    headers: Mapping[str, str]
    timeout: float

    @property
    def json(self) -> object:
        return json.loads(self.body.decode("utf-8"))


def json_response(
    status: int = 200,
    payload: object | None = None,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
) -> Response:
    """Build a response with a JSON body unless ``body`` is given."""

    if body is None:
        body = json.dumps({} if payload is None else payload).encode("utf-8")
    return Response(status=status, body=body, headers=dict(headers or {}))


class FakeTransport:
    """Scripted transport that records requests.

    ``responses`` may contain :class:`Response` objects or exceptions; each
    call consumes the next item.  When the script is exhausted the ``default``
    response is returned (a bare 200 by default).
    """

    def __init__(
        self,
        responses: Iterable[Response | BaseException] = (),
        *,
        default: Response | None = None,
    ) -> None:
        self._responses = list(responses)
        self._default = default if default is not None else json_response(200)
        self.requests: list[RecordedRequest] = []

    @property
    def responses(self) -> Sequence[Response | BaseException]:
        return tuple(self._responses)

    def post(
        self,
        url: str,
        *,
        body: bytes,
        headers: Mapping[str, str],
        timeout: float,
    ) -> Response:
        self.requests.append(
            RecordedRequest(
                url=url,
                body=body,
                headers=dict(headers),
                timeout=timeout,
            )
        )
        if self._responses:
            item = self._responses.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return self._default
