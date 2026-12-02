"""`LLMClient`s over HTTP: any OpenAI-compatible service, and Anthropic's Messages API (DEC-1141).

Two classes, one job each, so a person can connect the service they already pay for: OpenAI itself,
OpenRouter, Hugging Face's router, Ollama, vLLM, LiteLLM, Together, Groq or Azure's compatible
gateway speak the OpenAI chat protocol (`OpenAICompatibleClient`); Claude speaks its own
(`AnthropicClient`). Amazon Bedrock stays `engine.llm.BedrockLLMClient`.

Four rules are enforced here rather than hoped for in the caller.

1. **The key travels in one header and nowhere else.** `Authorization: Bearer <key>` (or `x-api-key`)
   is built per request, never stored on an exception, never logged. A client with no key sends no
   header at all (a local server that needs none).
2. **A provider's words never reach a person or a log.** A provider's error body routinely quotes the
   prompt that upset it, and a prompt is built from a customer's rows. Every failure becomes an
   :class:`LLMHttpError` whose message is one of the sentences in :data:`PROBLEMS` - chosen by the
   status class, not by anything the server said. The body is read only to be keyword-spotted against
   closed lists of our own: which request parameter the server refused (`temperature`, `max_tokens`),
   and, for a refused key or a throttle, whether it says the key expired, was turned off, may not use
   this model or has no credit left (:data:`_REFUSALS`). Only the fact is kept, never the words.
3. **No redirect is ever followed.** A redirect could carry the bearer token to another host; a 3xx is
   a failure that says the address is wrong.
4. **Retries are bounded and honest.** `max_retries` more attempts for a timeout, a refused connection,
   429 and 5xx, with a short back-off (a `Retry-After` is honoured up to ten seconds); 4xx other than
   429 is never retried, because asking again does not change the answer. A 429 that says the credit
   is gone is that same case (`out_of_credit`, not `rate_limited`): waiting does not add credit. A POST
   that was sent and then waited for in vain (a read timeout) is not sent again: a completion is not
   streamed, so the service is likely still generating the answer, and billing it, and a second request
   would start a second generation that the same wait would time out on. A router or gateway that gave up
   waiting for the model (408, 504, 524) tells the same story from the far side and is treated the same.
   Only a timeout before the request got through (connecting) is asked again, and an embeddings request,
   which is cheap and repeatable, is asked again after either: a model that was still loading is ready by
   the second try.

The address itself is checked before a client is built (`engine.ai_service.check_base_url`): this
module talks to whatever address it is given.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Sequence
from typing import Any, Final, Literal

import httpx

from engine.llm import LLMCompletion, LLMError, estimate_tokens
from engine.utils.logging import get_logger, log_failure

__all__ = [
    "ANTHROPIC_VERSION",
    "MAX_MODELS",
    "PROBLEMS",
    "AnthropicClient",
    "LLMHttpError",
    "OpenAICompatibleClient",
    "Problem",
]

_LOGGER = get_logger(__name__)

ANTHROPIC_VERSION: Final[str] = "2023-06-01"
MAX_MODELS: Final[int] = 200
"""The most model ids a listing returns; a router such as OpenRouter lists hundreds."""
_MAX_RESPONSE_BYTES: Final[int] = 16 * 1024 * 1024
_MAX_RETRY_AFTER_S: Final[float] = 10.0
_EMBED_BATCH: Final[int] = 64

Problem = Literal[
    "key_rejected",
    "key_expired",
    "key_disabled",
    "no_model_access",
    "out_of_credit",
    "out_of_room",
    "rate_limited",
    "server_error",
    "unreachable",
    "timeout",
    "tls",
    "not_found",
    "bad_request",
    "too_long",
    "bad_response",
    "redirect",
    "no_embeddings",
]

PROBLEMS: Final[dict[str, tuple[str, str]]] = {
    "key_rejected": (
        "The AI service rejected the key.",
        "Check that the key is active and belongs to this service, then enter it again.",
    ),
    "key_expired": (
        "The AI service says the key has expired.",
        "Create a new key with the service, then enter it again.",
    ),
    "key_disabled": (
        "The AI service says the key was revoked or turned off.",
        "Turn the key back on with the service, or create a new one and enter it again.",
    ),
    "no_model_access": (
        "The AI service accepted the key but does not let it use this model.",
        "Choose a model the key may use, or ask the service to give the key access to this one.",
    ),
    "out_of_credit": (
        "The AI service says the account has no credit or quota left.",
        "Add credit or raise the quota with the service, then try again. Some services also refuse a request "
        "that asks for more than the balance covers: a lower generative.llm.data_agent_max_output_tokens helps then.",
    ),
    "out_of_room": (
        "The model used its whole answer allowance before writing anything.",
        "Models that reason first need more room: raise generative.llm.max_output_tokens "
        "(generative.llm.data_agent_max_output_tokens for Guided setup, the Data Quality Manager and the campaign planner), "
        "or choose a model without extended reasoning.",
    ),
    "rate_limited": (
        "The AI service says there were too many requests.",
        "Wait a minute and try again, or check the limits of your plan with the service.",
    ),
    "server_error": (
        "The AI service had a problem on its side.",
        "Try again in a few minutes; check the service's status page if it keeps happening.",
    ),
    "unreachable": (
        "Marketing AI could not reach the AI service.",
        "Check the web address and that the service is running and reachable from this computer.",
    ),
    "timeout": (
        "The AI service did not answer in time.",
        "Try again; if it keeps happening, check the service's status, use a smaller model, or give a slow one "
        "more time with generative.llm.timeout_s.",
    ),
    "tls": (
        "Marketing AI could not make a secure connection to the AI service.",
        "Check the web address; a private service needs a certificate this computer trusts.",
    ),
    "not_found": (
        "The AI service did not find the model or the address.",
        "Check the model name (use 'Load models from this service') and the web address.",
    ),
    "bad_request": (
        "The AI service refused the request.",
        "Check the model name; some models are not made for chat or need other settings, and a model whose "
        "answer limit or context is shorter than the answer allowance refuses it: lower "
        "generative.llm.data_agent_max_output_tokens.",
    ),
    "too_long": (
        "The request was too long for this model.",
        "Choose a model with a longer context, or use a smaller file.",
    ),
    "bad_response": (
        "The AI service answered in a form Marketing AI cannot read.",
        "Check the web address: it should be the service's OpenAI-compatible address, usually ending in /v1.",
    ),
    "redirect": (
        "The web address sends visitors somewhere else.",
        "Use the service's final web address; Marketing AI does not follow redirects.",
    ),
    "no_embeddings": (
        "This AI service has no embeddings.",
        "Leave the embedding model empty; the document assistant will match by keywords.",
    ),
}
"""Problem kind to (what happened, what to do). The only text an HTTP failure ever carries."""

_CODES: Final[dict[str, str]] = {
    "too_long": "LLM_TOO_LONG",
    "bad_request": "LLM_INVALID_REQUEST",
    "not_found": "LLM_INVALID_REQUEST",
    "no_embeddings": "LLM_INVALID_REQUEST",
    "out_of_room": "LLM_REFUSED",  # an empty answer, as callers already treat one; the kind says why
}
"""Everything else is LLM_UNAVAILABLE ("try again or fix the connection")."""

_REJECTABLE: Final[tuple[str, ...]] = (
    "temperature",
    "max_completion_tokens",
    "max_tokens",
    "response_format",
    "reasoning_effort",
)

_BODY_WINDOW: Final[int] = 4096
"""How much of a response body is ever looked at for a keyword: the start, where an error says why."""

_REFUSALS: Final[tuple[tuple[Problem, frozenset[int], tuple[str, ...]], ...]] = (
    ("out_of_credit", frozenset({401, 403, 429}), ("insufficient_quota", "credit")),
    ("out_of_credit", frozenset({401, 403}), ("billing", "quota exceeded")),
    ("out_of_credit", frozenset({400}), ("credit balance is too low",)),
    ("key_expired", frozenset({401, 403}), ("expired",)),
    ("key_expired", frozenset({400}), ("api key expired",)),
    ("key_rejected", frozenset({400}), ("pass a valid api key", "api key not valid", "api_key_invalid")),
    (
        "key_disabled",
        frozenset({401, 403}),
        (
            "revoked",
            "deactivated",
            "suspended",
            "key disabled",
            "key is disabled",
            "key was disabled",
            "key has been disabled",
            "account is disabled",
            "account has been disabled",
        ),
    ),
    (
        "no_model_access",
        frozenset({403}),
        (
            "does not have permission",
            "permission to use",
            "not allowed to",
            "does not have access",
            "access to model",
        ),
    ),
)
"""Why a 400, 401, 403 or 429 was refused: (kind, the statuses it applies to, the words that give it away).

The same technique as :data:`_REJECTABLE` - a lowercase substring test on the start of the body against a
closed list - and the same promise: the words choose one of OUR sentences and are then forgotten. The
first row whose words appear wins, so the order is the precedence, and it goes from the cause a person
can fix by paying to the one they fix by asking.

1. *credit* first. A provider that has run out of credit often words it as "disabled", "suspended" or
   "permission denied"; adding credit is the real fix, and the money words are the most specific. They
   are split by status because the same words mean different things:

   - On a 429 only `insufficient_quota` and `credit` count. "Billing" and "quota exceeded" turn up in
     ordinary per-minute throttles too (OpenAI's points at its billing page, Gemini's says quota exceeded
     and gives a retry delay); waiting fixes those, so they stay `rate_limited` and are asked again
     rather than sending a person to add credit they do not need.
   - On a 401 or 403 "billing" and "quota exceeded" count as well: a refused key has no waiting to do.
   - On a 400 only "credit balance is too low" counts. It is how Anthropic reports an empty account, a
     request error to them and not an authentication one, and a 400 body can quote the prompt, so
     nothing broader than that whole phrase is safe.
2. *expired* next. An expired key is often called "invalid" or "disabled" too, and a new key is its fix. Google's
   Gemini answers a bad key with a 400 (`INVALID_ARGUMENT`), not a 401, so a 400 is also checked for its whole
   phrases: "api key expired" is `key_expired`, and "pass a valid api key" (its OpenAI-compatible address) or
   "api key not valid" (its own) is `key_rejected`. Phrases only, for the reason above.
3. *revoked, deactivated, suspended, and the key or account named as disabled* next: the key existed and was
   switched off. "Disabled" alone does not count: Google's 403 for an API that was never turned on in the project
   ("... has not been used in project 1 before or it is disabled") and Azure's "Public access is disabled" say
   nothing about the key, and a new key would fail the same way, so those stay `key_rejected`.
4. *the access phrases* last, and only for a 403. They are phrases, not the bare word "permission":
   Anthropic's body for every 403 names `permission_error` (even "Request not allowed", which is a
   country or organisation refusal), and a web server in front of a wrong address says "You don't have
   permission to access this resource". Neither says anything about the model, so neither may claim the
   key was accepted; a 403 with no phrase stays `key_rejected`.

A 402 is `out_of_credit` whatever it says (see :func:`_classify`). A bare 401 or 403 stays
`key_rejected`, and a 429 with none of these words stays `rate_limited` and is retried.
"""


class LLMHttpError(LLMError):
    """An HTTP call to an AI service failed. `message` is fixed text; `fix` says what to do.

    `kind` says why (see :data:`PROBLEMS`); `status` is the HTTP status when there was one;
    `rejected` names the request parameters a 400 said it would not take (names only), which is how a
    client adapts once to a model with different rules. `sent` is True for a `timeout` of a POST that came after
    the request reached the service (a read timeout, or a gateway's 408, 504 or 524): the service may still be
    working on it, so it is not asked again. `input_tokens` and `output_tokens` are set for `out_of_room` alone:
    the one failure that was billed, in whole, for what the answer reported.
    """

    def __init__(
        self,
        kind: Problem,
        *,
        status: int | None = None,
        model_id: str | None = None,
        rejected: tuple[str, ...] = (),
        input_tokens: int = 0,
        output_tokens: int = 0,
        sent: bool = False,
    ) -> None:
        message, fix = PROBLEMS[kind]
        super().__init__(
            _CODES.get(kind, "LLM_UNAVAILABLE"),
            message,
            model_id=model_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        self.kind: Problem = kind
        self.fix = fix
        self.status = status
        self.rejected = rejected
        self.sent = sent
        self.retry_after: float | None = None

    @property
    def billed(self) -> bool:
        """True when the provider billed the call that failed: only `out_of_room`, which spent its allowance writing
        nothing. Every other failure returned nothing that was reported, so it is no call (`engine.generative.budget`).
        """
        return self.kind == "out_of_room"


class _HttpClient:
    """What both protocols share: a bounded, redirect-free, retrying JSON round trip."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        model_id: str = "",
        embedding_model_id: str = "",
        timeout_s: int = 60,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        backoff_s: float = 0.5,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._api_key = api_key
        self._model_id = model_id
        self._embedding_model_id = embedding_model_id
        self._timeout_s = timeout_s
        self._max_retries = max(0, max_retries)
        self._transport = transport
        self._backoff_s = backoff_s

    @property
    def model_id(self) -> str:
        """The model id this client reports when a call names none."""
        return self._model_id

    def __repr__(self) -> str:  # a stray repr() must never show a key
        return f"{type(self).__name__}(base_url={self._base_url!r}, model_id={self._model_id!r})"

    # -- to be filled in by a protocol ---------------------------------------
    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _url(self, path: str) -> str:
        return f"{self._base_url}/{path.lstrip('/')}"

    # -- the round trip ------------------------------------------------------
    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        model_id: str | None = None,
        params: dict[str, str] | None = None,
        repeatable: bool = False,
    ) -> Any:
        """One round trip, asked again for a transient failure. `repeatable`: the request starts no work that
        a second one would double (embeddings), so it is asked again after a timeout that got through too."""
        attempts = self._max_retries + 1
        for attempt in range(attempts):
            try:
                return self._send(method, path, body, model_id=model_id, params=params)
            except LLMHttpError as exc:
                # Asking again changes nothing for a refused key, a missing model permission or an empty
                # account, so those kinds (and every 4xx but an ordinary 429) fail at once; nor does it for
                # a request that got through and was not answered in time (`LLMHttpError.sent`).
                retryable = exc.kind in {"rate_limited", "server_error", "timeout", "unreachable"} and (
                    repeatable or not exc.sent
                )
                if not retryable or attempt + 1 >= attempts:
                    raise
                time.sleep(self._delay(attempt, exc))
        raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises

    def _delay(self, attempt: int, exc: LLMHttpError) -> float:
        if exc.retry_after is not None:
            return min(max(exc.retry_after, 0.0), _MAX_RETRY_AFTER_S)
        return min(self._backoff_s * (2.0**attempt), _MAX_RETRY_AFTER_S)

    def _send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        *,
        model_id: str | None,
        params: dict[str, str] | None,
    ) -> Any:
        timeout = httpx.Timeout(self._timeout_s, connect=min(self._timeout_s, 10))
        try:
            with (
                httpx.Client(timeout=timeout, follow_redirects=False, transport=self._transport) as http,
                http.stream(
                    method, self._url(path), headers=self._headers(), json=body, params=params
                ) as response,
            ):
                status = response.status_code
                raw = self._read(response)
                retry_after = _retry_after(response.headers.get("retry-after"))
        except httpx.TimeoutException as exc:
            log_failure(_LOGGER, "llm_http.request", exc, level=logging.DEBUG)
            # A POST that got through and was not answered in time may still be running (and billed) over there.
            reached = method == "POST" and not isinstance(exc, httpx.ConnectTimeout | httpx.PoolTimeout)
            raise LLMHttpError("timeout", model_id=model_id, sent=reached) from None
        except httpx.HTTPError as exc:
            # Never `exc_info`, never the message: a URL or a TLS detail is not worth a key's risk.
            log_failure(_LOGGER, "llm_http.request", exc, level=logging.DEBUG)
            kind: Problem = "tls" if _is_tls(exc) else "unreachable"
            raise LLMHttpError(kind, model_id=model_id) from None
        except (ValueError, OSError) as exc:  # an address httpx cannot use, a socket error outside it
            log_failure(_LOGGER, "llm_http.request", exc, level=logging.DEBUG)
            raise LLMHttpError("unreachable", model_id=model_id) from None
        if 200 <= status < 300:
            try:
                payload = json.loads(raw) if raw else {}
            except (ValueError, RecursionError):
                raise LLMHttpError("bad_response", status=status, model_id=model_id) from None
            embedded = _embedded_error(payload, raw, model_id)
            if embedded is None:
                return payload
            error = embedded
        else:
            error = _classify(status, raw, model_id)
        if error.kind == "timeout" and method == "POST":
            # A gateway that gave up waiting for the model (408, 504, 524) says what our own read timeout does:
            # the request got through and the model may still be writing the answer.
            error.sent = True
        error.retry_after = retry_after
        raise error

    @staticmethod
    def _read(response: httpx.Response) -> bytes:
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > _MAX_RESPONSE_BYTES:
                raise LLMHttpError("bad_response", status=response.status_code)
            chunks.append(chunk)
        return b"".join(chunks)

    def count_tokens(
        self,
        text: str,
        *,
        model_id: str | None = None,  # noqa: ARG002 - the protocol's signature
    ) -> int:
        """The shared approximation: neither protocol offers a free token count."""
        return estimate_tokens(text)


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


def _is_tls(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return "certificate" in text or "ssl" in text or "tls" in text


def _embedded_error(payload: Any, raw: bytes, model_id: str | None) -> LLMHttpError | None:
    """The failure a 2xx answer reports in its body, or `None` for an answer that is not one.

    Some OpenAI-compatible services - OpenRouter is the common one - answer `200 OK` with
    `{"error": {"code": 502, "message": ...}}` when the model behind them failed (DEC-1269). Read as
    a success, that is "no choices" and the misleading "answered in a form Marketing AI cannot
    read". It is classified exactly as the same status would be in the HTTP status line - a 401 is a
    refused key (and why, when the error says so), a 429 is retried unless the credit is gone, a 400 is
    a refused request unless it says the balance is too low (:data:`_REFUSALS`) - so one table decides
    every case, and `raw` goes to it so the words count too.
    An error without a numeric HTTP-style `code` is the service saying it failed without saying how,
    which is a problem on its side. `"error": null`, which some services send beside a real answer,
    is not an error. As everywhere here, nothing the service wrote is quoted.
    """
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if error is None or error is False or error == {} or error == "":
        return None
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, int) and not isinstance(code, bool) and 400 <= code <= 599:
        return _classify(code, raw, model_id)
    return LLMHttpError("server_error", model_id=model_id)


def _classify(status: int, raw: bytes, model_id: str | None) -> LLMHttpError:
    """The failure a non-2xx status means. The body is only keyword-spotted, never quoted or kept.

    The status class decides, and for the few statuses where the reason matters the start of the body
    refines it: a refused key (401, 403) or a throttle (429) is checked against :data:`_REFUSALS`, a 402
    is `out_of_credit` whatever it says, and a 400 is `out_of_credit` when it says the balance is too low
    and a refused key when it says so in Gemini's whole phrases, else it names the request parameters it
    would not take.
    """
    lowered = _error_words(raw)
    kind: Problem
    if status == 402:
        kind = "out_of_credit"
    elif status in (401, 403):
        kind = _spot_refusal(status, lowered) or "key_rejected"
    elif status == 429:
        kind = _spot_refusal(status, lowered) or "rate_limited"
    elif status == 400:
        kind = _spot_refusal(status, lowered) or "bad_request"
    elif status in (408, 504, 524):  # the service, or the gateway before it, did not answer in time
        kind = "timeout"
    elif status == 404:
        kind = "not_found"
    elif status == 413:
        kind = "too_long"
    elif 300 <= status < 400:
        kind = "redirect"
    elif status >= 500:
        kind = "server_error"
    else:
        kind = "bad_request"
    rejected: tuple[str, ...] = ()
    if kind == "bad_request":
        rejected = tuple(name for name in _REJECTABLE if name in lowered)
    return LLMHttpError(kind, status=status, model_id=model_id, rejected=rejected)


def _error_words(raw: bytes) -> str:
    """The start of an error body in lowercase, up to the `metadata` an error may carry.

    A 403 can quote the prompt too: OpenRouter's moderation refusal puts up to 100 characters of the flagged input
    in `metadata.flagged_input`, and a marketing file is full of "credit" and "expired". Those words belong to the
    customer's data, not to the key, so the reading stops where the metadata starts. The error's own `code` and
    `message` come before it in every body seen, and Google's `ErrorInfo` puts its `reason` before its metadata.
    """
    text = raw[:_BODY_WINDOW].decode("utf-8", errors="ignore").lower()
    return text.split('"metadata"', 1)[0]


def _spot_refusal(status: int, lowered: str) -> Problem | None:
    """The first :data:`_REFUSALS` kind that applies to `status` and whose words `lowered` contains."""
    for kind, statuses, words in _REFUSALS:
        if status in statuses and any(word in lowered for word in words):
            return kind
    return None


def _model_ids(payload: Any) -> list[str]:
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise LLMHttpError("bad_response")
    ids: list[str] = []
    for row in rows:
        value = row.get("id") if isinstance(row, dict) else row
        if isinstance(value, str) and value and value not in ids:
            ids.append(value)
    return sorted(ids)[:MAX_MODELS]


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _first_tool_call(calls: Any) -> str:
    """The first of a message's `tool_calls` as a JSON object (`{"name": ..., "arguments": ...}`) for the action
    reader, or "" when there is none. Names and arguments only; nothing else the provider wrote is kept."""
    first = calls[0] if isinstance(calls, list) and calls else None
    function = first.get("function") if isinstance(first, dict) else None
    if not isinstance(function, dict) or not isinstance(function.get("name"), str):
        return ""
    arguments = function.get("arguments")
    return json.dumps(
        {"name": function["name"], "arguments": arguments if isinstance(arguments, dict | str) else {}}
    )


def _empty_answer(out_of_room: bool, model_id: str, input_tokens: int, output_tokens: int) -> LLMError:
    """The failure of an answer with no text in it, in one of two kinds that look alike and are not.

    A model that reasons before it replies can spend its whole allowance on the reasoning and be
    stopped by the token ceiling with nothing written (`out_of_room`: the provider's own stop reason
    says so, `length` or `max_tokens`). The fix is more room, which is not what an empty answer by
    any other road needs. Both are `LLM_REFUSED`, so a caller that already treats an empty answer as
    no answer needs no change; only the sentence a person reads differs. Nothing the provider wrote
    is read for this: the stop reason is a closed word, not its prose.

    The out-of-room answer was billed for the allowance it spent, and the provider's own `usage` says
    how much, so those two numbers - and nothing else of the response - go on the error for the meter
    to count (see `engine.generative.budget`).
    """
    if out_of_room:
        return LLMHttpError(
            "out_of_room", model_id=model_id, input_tokens=input_tokens, output_tokens=output_tokens
        )
    return LLMError("LLM_REFUSED", "The model returned nothing to read.", model_id=model_id)


# ---------------------------------------------------------------------------
# OpenAI chat protocol
# ---------------------------------------------------------------------------
class OpenAICompatibleClient(_HttpClient):
    """`POST {base}/chat/completions` and `{base}/embeddings`, `GET {base}/models`.

    `base_url` includes the version path when the service has one (`https://api.openai.com/v1`).
    The token ceiling is sent as `max_completion_tokens` to OpenAI itself and as `max_tokens` to every
    other server; a model that refuses one of them, a non-default `temperature`, or `response_format` (sent only
    when a caller asks for `json_object`) is asked once more without it (the answer is remembered for the
    client's later calls).
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        host = httpx.URL(self._base_url).host if self._base_url else ""
        self._token_param = "max_completion_tokens" if host == "api.openai.com" else "max_tokens"
        self._send_temperature = True
        self._send_response_format = True
        self._send_reasoning_effort = True

    @property
    def turned_off(self) -> tuple[str, ...]:
        """The request settings this model refused and are no longer sent, by name."""
        return tuple(
            name
            for name, sent in (
                ("temperature", self._send_temperature),
                ("response_format", self._send_response_format),
                ("reasoning_effort", self._send_reasoning_effort),
            )
            if not sent
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        model_id: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.0,
        json_object: bool = False,
        reasoning_effort: str | None = None,
    ) -> LLMCompletion:
        if max_tokens < 1:
            raise LLMError("LLM_INVALID_REQUEST", "max_tokens must be at least 1.", model_id=model_id)
        chosen = model_id or self._model_id
        if not chosen:
            raise LLMError("LLM_INVALID_REQUEST", "No model is set for the AI service.")
        messages: list[dict[str, str]] = []
        if system.strip():
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        def body() -> dict[str, Any]:
            document: dict[str, Any] = {"model": chosen, "messages": messages, self._token_param: max_tokens}
            if self._send_temperature:
                document["temperature"] = temperature
            if json_object and self._send_response_format:
                document["response_format"] = {"type": "json_object"}
            if reasoning_effort and self._send_reasoning_effort:
                document["reasoning_effort"] = reasoning_effort
            return document

        try:
            data = self._request("POST", "chat/completions", body(), model_id=chosen)
        except LLMHttpError as exc:
            if not self._adapt(exc):
                raise
            data = self._request("POST", "chat/completions", body(), model_id=chosen)
        return self._completion(data, chosen)

    def _adapt(self, exc: LLMHttpError) -> bool:
        """Learn, once, what this model does not take. True when the request changed."""
        if exc.kind != "bad_request" or not exc.rejected:
            return False
        changed = False
        if "temperature" in exc.rejected and self._send_temperature:
            self._send_temperature = False
            changed = True
        if "reasoning_effort" in exc.rejected and self._send_reasoning_effort:
            self._send_reasoning_effort = False
            changed = True
        if "response_format" in exc.rejected and self._send_response_format:
            self._send_response_format = False
            changed = True
        for refused, other in (
            ("max_tokens", "max_completion_tokens"),
            ("max_completion_tokens", "max_tokens"),
        ):
            if refused in exc.rejected and self._token_param == refused:
                self._token_param = other
                changed = True
                break
        return changed

    @staticmethod
    def _completion(data: Any, chosen: str) -> LLMCompletion:
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise LLMHttpError("bad_response", model_id=chosen) from None
        if isinstance(content, list):  # some servers answer in typed parts
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        text = content if isinstance(content, str) else ""
        if not text.strip():  # a model that answers by calling a tool: its first call is the action it takes
            text = _first_tool_call(choice["message"].get("tool_calls")) or text
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        input_tokens, output_tokens = _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))
        if not text.strip():
            raise _empty_answer(choice.get("finish_reason") == "length", chosen, input_tokens, output_tokens)
        return LLMCompletion(
            text=text,
            model_id=chosen,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_estimate_usd=None,
            stop_reason=str(choice.get("finish_reason") or ""),
        )

    def embed(self, texts: Sequence[str], *, model_id: str | None = None) -> tuple[tuple[float, ...], ...]:
        chosen = model_id or self._embedding_model_id
        if not chosen:
            raise LLMHttpError("no_embeddings")
        vectors: list[tuple[float, ...]] = []
        for start in range(0, len(texts), _EMBED_BATCH):
            batch = list(texts[start : start + _EMBED_BATCH])
            data = self._request(
                "POST", "embeddings", {"model": chosen, "input": batch}, model_id=chosen, repeatable=True
            )
            try:
                rows = sorted(data["data"], key=lambda row: row.get("index", 0))
                got = [tuple(float(x) for x in row["embedding"]) for row in rows]
            except (KeyError, TypeError, ValueError, AttributeError):
                raise LLMHttpError("bad_response", model_id=chosen) from None
            if len(got) != len(batch) or not all(got):
                raise LLMHttpError("bad_response", model_id=chosen)
            vectors.extend(got)
        return tuple(vectors)

    def list_models(self) -> list[str]:
        """The model ids `GET {base}/models` lists (at most `MAX_MODELS`, sorted)."""
        return _model_ids(self._request("GET", "models"))


# ---------------------------------------------------------------------------
# Anthropic Messages API
# ---------------------------------------------------------------------------
class AnthropicClient(_HttpClient):
    """`POST {base}/v1/messages` and `GET {base}/v1/models`, with `x-api-key` and a pinned version.

    `base_url` is the host (`https://api.anthropic.com`); a trailing `/v1` is accepted and not doubled.
    There are no embeddings: `embed` says so, and `engine.ai_service` never asks it to.
    """

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "anthropic-version": ANTHROPIC_VERSION}
        if self._api_key:
            headers["x-api-key"] = self._api_key
        return headers

    def _url(self, path: str) -> str:
        base = self._base_url[:-3] if self._base_url.endswith("/v1") else self._base_url
        return f"{base}/v1/{path.lstrip('/')}"

    def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        model_id: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.0,
        json_object: bool = False,  # noqa: ARG002 - the Messages API has no such switch; a no-op for now
        reasoning_effort: str | None = None,  # noqa: ARG002 - not sent to this API
    ) -> LLMCompletion:
        if max_tokens < 1:
            raise LLMError("LLM_INVALID_REQUEST", "max_tokens must be at least 1.", model_id=model_id)
        chosen = model_id or self._model_id
        if not chosen:
            raise LLMError("LLM_INVALID_REQUEST", "No model is set for the AI service.")
        body: dict[str, Any] = {
            "model": chosen,
            "max_tokens": max_tokens,
            "temperature": min(max(temperature, 0.0), 1.0),
            "messages": [{"role": "user", "content": prompt}],
        }
        if system.strip():
            body["system"] = system
        try:
            data = self._request("POST", "messages", body, model_id=chosen)
        except LLMHttpError as exc:
            if exc.kind != "bad_request" or "temperature" not in exc.rejected:
                raise
            body.pop("temperature")
            data = self._request("POST", "messages", body, model_id=chosen)
        try:
            blocks = data["content"]
            if not isinstance(blocks, list):
                raise TypeError("content is not a list")
            text = "".join(
                str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"
            )
        except (KeyError, TypeError, AttributeError):
            raise LLMHttpError("bad_response", model_id=chosen) from None
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        input_tokens, output_tokens = _int(usage.get("input_tokens")), _int(usage.get("output_tokens"))
        if not text.strip():
            raise _empty_answer(data.get("stop_reason") == "max_tokens", chosen, input_tokens, output_tokens)
        return LLMCompletion(
            text=text,
            model_id=chosen,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_estimate_usd=None,
            stop_reason=str(data.get("stop_reason") or ""),
        )

    def embed(
        self,
        texts: Sequence[str],  # noqa: ARG002 - the protocol's signature
        *,
        model_id: str | None = None,  # noqa: ARG002
    ) -> tuple[tuple[float, ...], ...]:
        raise LLMHttpError("no_embeddings")

    def list_models(self) -> list[str]:
        """The model ids `GET {base}/v1/models` lists (at most `MAX_MODELS`, sorted)."""
        return _model_ids(self._request("GET", "models", params={"limit": str(MAX_MODELS)}))
