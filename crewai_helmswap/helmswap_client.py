"""HelmSwap public v1 HTTP client.

Verified against the 26 Nov 2026 audit fix-tree:
GET /api/v1/quote and POST /api/v1/build-tx, plus the public
POST /mcp tools get_trending_tokens and get_helm_score (read-only, zero-auth).

Returns quotes and unsigned transactions. This client never holds keys,
never signs, and never broadcasts.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping, MutableMapping

DEFAULT_BASE_URL = "https://helmswap.com"
KEY_DOCS = "https://helmswap.com/developers"
WSOL = "So11111111111111111111111111111111111111112"
LIVE_EVM_CHAIN_IDS = (8453, 56, 1, 4663, 57073, 999, 99901, 5042)
QUOTE_ONLY_CHAIN_IDS = (42161, 137)

CHAIN_ALIASES: dict[str, int | str] = {
    "solana": "solana",
    "sol": "solana",
    "base": 8453,
    "8453": 8453,
    "bnb": 56,
    "bsc": 56,
    "bnbchain": 56,
    "56": 56,
    "eth": 1,
    "ethereum": 1,
    "mainnet": 1,
    "1": 1,
    "robinhood": 4663,
    "4663": 4663,
    "ink": 57073,
    "57073": 57073,
    "hyperevm": 999,
    "999": 999,
    "elysium": 99901,
    "99901": 99901,
    "arc": 5042,
    "5042": 5042,
    "arbitrum": 42161,
    "42161": 42161,
    "polygon": 137,
    "137": 137,
}


class HelmswapApiError(Exception):
    def __init__(self, message: str, status: int, code: str | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.body = body


def parse_chain(raw: str | int | None) -> int | str | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, int):
        return raw
    trimmed = str(raw).strip()
    if trimmed.isdigit():
        return int(trimmed)
    return CHAIN_ALIASES.get(trimmed.lower().replace(" ", ""))


def is_live_build_chain(chain: int | str) -> bool:
    return chain == "solana" or chain in LIVE_EVM_CHAIN_IDS


def to_base_units(amount: str | int | float, decimals: int) -> str:
    trimmed = str(amount).strip()
    if not trimmed or trimmed.startswith("-"):
        raise ValueError("amount must be greater than zero")
    if "." in trimmed:
        whole, frac = trimmed.split(".", 1)
    else:
        whole, frac = trimmed, ""
    if not whole.isdigit() or (frac and not frac.isdigit()):
        raise ValueError("amount must be a positive number")
    frac_padded = (frac + ("0" * decimals))[:decimals]
    raw = (whole + frac_padded).lstrip("0") or "0"
    if raw == "0":
        raise ValueError("amount must be greater than zero")
    return raw


def from_base_units(raw: str, decimals: int) -> float:
    if not str(raw).isdigit():
        raise ValueError("base units must be a non-negative integer string")
    padded = str(raw).zfill(decimals + 1)
    whole, frac = padded[:-decimals], padded[-decimals:]
    return float(f"{whole}.{frac}")


def native_or_mint(token: str, chain: int | str) -> str:
    token = token.strip()
    if chain == "solana" and token.upper() == "SOL":
        return WSOL
    return token


@dataclass
class SwapParams:
    chain: int | str
    token_in: str
    token_out: str
    amount_in: str
    slippage_bps: int | None = None
    referrer: str | None = None


def quote_query(params: SwapParams) -> dict[str, str]:
    q: dict[str, str]
    if params.chain == "solana":
        q = {
            "chain": "solana",
            "inputMint": native_or_mint(params.token_in, "solana"),
            "outputMint": native_or_mint(params.token_out, "solana"),
            "amount": params.amount_in,
        }
    else:
        q = {
            "chainId": str(params.chain),
            "tokenIn": params.token_in,
            "tokenOut": params.token_out,
            "amountIn": params.amount_in,
        }
    if params.slippage_bps is not None:
        q["slippageBps"] = str(params.slippage_bps)
    if params.referrer:
        q["referrer"] = params.referrer
    return q


def build_body(params: SwapParams, quote: Mapping[str, Any], recipient: str) -> dict[str, Any]:
    ticket = quote.get("quoteTicket")
    if not isinstance(ticket, Mapping):
        raise HelmswapApiError(
            "quote.quoteTicket is missing; call quote() first and pass the result unchanged.",
            400,
            "NO_TICKET",
        )
    if params.chain == "solana":
        q = quote_query(params)
        body: dict[str, Any] = {
            "chain": "solana",
            "inputMint": q["inputMint"],
            "outputMint": q["outputMint"],
            "amount": q["amount"],
            "recipient": recipient,
            "quoteTicket": ticket,
        }
    else:
        body = {
            "chainId": params.chain,
            "tokenIn": params.token_in,
            "tokenOut": params.token_out,
            "amountIn": params.amount_in,
            "recipient": recipient,
            "quoteTicket": ticket,
        }
    if params.slippage_bps is not None:
        body["slippageBps"] = params.slippage_bps
    if params.referrer:
        body["referrer"] = params.referrer
    return body


def net_out_amount(quote: Mapping[str, Any]) -> str:
    inner = quote.get("quote") if isinstance(quote.get("quote"), Mapping) else {}
    ticket = quote.get("quoteTicket") if isinstance(quote.get("quoteTicket"), Mapping) else {}
    raw = inner.get("netOutAmount") or quote.get("netOutAmount") or ticket.get("quotedOutNet")
    if raw is None:
        raise HelmswapApiError("HelmSwap quote had no netOutAmount.", 502, "NO_NET_OUT", quote)
    return str(raw)


def min_out_amount(quote: Mapping[str, Any]) -> str:
    inner = quote.get("quote") if isinstance(quote.get("quote"), Mapping) else {}
    return str(inner.get("minOutNet") or inner.get("minNetOutAmount") or net_out_amount(quote))


def evm_tx(built: Mapping[str, Any]) -> dict[str, Any]:
    tx = built.get("tx")
    if not isinstance(tx, Mapping) or not tx.get("to") or not tx.get("data"):
        raise HelmswapApiError("HelmSwap build-tx response had no EVM tx.", 502, "NO_TX", built)
    return dict(tx)


def solana_tx_base64(built: Mapping[str, Any]) -> str:
    tx = built.get("tx")
    if isinstance(tx, Mapping) and isinstance(tx.get("transactionBase64"), str):
        return tx["transactionBase64"]
    raise HelmswapApiError("HelmSwap build-tx response had no Solana transaction.", 502, "NO_TX", built)


class HelmswapApi:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        opener: Callable[..., Any] | None = None,
    ):
        self.base_url = (base_url or os.environ.get("HELMSWAP_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("HELMSWAP_API_KEY")
        self._opener = opener or urllib.request.urlopen

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)

    def quote(self, params: SwapParams) -> dict[str, Any]:
        query = urllib.parse.urlencode(quote_query(params))
        return self._request("GET", f"/api/v1/quote?{query}")

    def build_tx(self, params: SwapParams, quote: Mapping[str, Any], recipient: str) -> dict[str, Any]:
        if params.chain == "solana" and not self.api_key:
            raise HelmswapApiError(
                "A free HelmSwap API key is required to build Solana transactions. Create one at https://helmswap.com/developers.",
                401,
                "API_KEY_REQUIRED",
            )
        if not is_live_build_chain(params.chain):
            raise HelmswapApiError(
                f"build-tx is not available on chain {params.chain} (quote-only).",
                503,
                "FEE_ROUTER_NOT_CONFIGURED",
            )
        return self._request("POST", "/api/v1/build-tx", build_body(params, quote, recipient))

    def trending_tokens(self, chain: str | None = None, feed: str | None = None, limit: int | None = None) -> dict[str, Any]:
        """Live trending, new, gainers/losers and (Solana) final-stretch / migrated tokens. Read-only, no key."""
        return trending_tokens(self, chain=chain, feed=feed, limit=limit)

    def helm_score(self, address: str, chain: str | int | None = None, tier: str | None = None, wallet_address: str | None = None) -> dict[str, Any]:
        """Informational 0-100 Helm Score with telemetry and a live buy quote. Read-only, no key."""
        return helm_score(self, address, chain=chain, tier=tier, wallet_address=wallet_address)

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if self.api_key:
            headers["X-Helm-Key"] = self.api_key
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with self._opener(req) as resp:
                raw = resp.read()
                status = getattr(resp, "status", 200)
        except urllib.error.HTTPError as err:
            raw = err.read()
            status = err.code
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError as err:
            raise HelmswapApiError(f"HelmSwap returned a non-JSON response ({status})", status) from err
        if not isinstance(payload, dict):
            raise HelmswapApiError(f"HelmSwap returned a non-object response ({status})", status, body=payload)
        if status >= 400 or payload.get("ok") is False:
            raise HelmswapApiError(
                payload.get("error") if isinstance(payload.get("error"), str) else f"HelmSwap request failed ({status})",
                status,
                payload.get("code") if isinstance(payload.get("code"), str) else None,
                payload,
            )
        return payload


# --- Token discovery and Helm Score (public, zero-auth HelmSwap MCP endpoint) ---

TRENDING_CHAINS = ("solana", "base", "hyperevm", "ethereum", "bnb", "ink", "elysium", "arc", "robinhood")
TRENDING_FEEDS = ("trending", "new", "final-stretch", "migrated", "gainers", "losers")
_SLUG_BY_ID = {
    "8453": "base", "56": "bnb", "1": "ethereum", "4663": "robinhood", "57073": "ink",
    "999": "hyperevm", "99901": "elysium", "5042": "arc", "sol": "solana", "bsc": "bnb", "eth": "ethereum",
}
_HEX_KEY = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")
_B58_KEY = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{86,90}$")


def looks_like_secret_key(value: Any) -> bool:
    """32-byte hex, a 64-byte base58 secret, or a 12-24 word phrase. Refused everywhere."""
    if not isinstance(value, str):
        return False
    t = value.strip()
    if _HEX_KEY.match(t) or _B58_KEY.match(t):
        return True
    words = t.split()
    return len(words) in (12, 15, 18, 21, 24) and all(w.isalpha() and w.islower() for w in words)


def open_in_helmswap_url(chain: str | int, address: str, origin: str = DEFAULT_BASE_URL) -> str:
    """HelmSwap token page where the user reviews and trades in their own wallet: https://helmswap.com/t/<chain>/<address>."""
    c = str(chain).strip().lower()
    slug = _SLUG_BY_ID.get(c, c)
    return f"{origin.rstrip('/')}/t/{urllib.parse.quote(slug, safe='')}/{urllib.parse.quote(str(address).strip(), safe='')}"


def _parse_rpc(raw: bytes) -> dict[str, Any] | None:
    text = raw.decode("utf-8", errors="replace")
    try:
        out = json.loads(text)
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        last = None
        for line in text.splitlines():
            if line.startswith("data:"):
                try:
                    last = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
        return last if isinstance(last, dict) else None


def _mcp_tool(api: "HelmswapApi", name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """POST <base_url>/mcp JSON-RPC tools/call. The API key is never sent to /mcp."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": dict(arguments)}}).encode("utf-8")
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    req = urllib.request.Request(api.base_url + "/mcp", data=body, headers=headers, method="POST")
    try:
        with api._opener(req) as resp:
            raw = resp.read()
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as err:
        raw = err.read()
        status = err.code
    rpc = _parse_rpc(raw)
    if status >= 400 or rpc is None:
        raise HelmswapApiError(f"HelmSwap {name} failed ({status})", status or 502, body=rpc)
    if isinstance(rpc.get("error"), Mapping):
        err = rpc["error"]
        raise HelmswapApiError(str(err.get("message") or f"HelmSwap {name} failed"), 502, str(err.get("code")) if err.get("code") is not None else None, rpc)
    result = rpc.get("result") if isinstance(rpc.get("result"), Mapping) else {}
    content = result.get("content") if isinstance(result.get("content"), list) else []
    text = next((c.get("text") for c in content if isinstance(c, Mapping) and c.get("type") == "text" and isinstance(c.get("text"), str)), "")
    if result.get("isError"):
        raise HelmswapApiError(text or f"HelmSwap {name} returned an error", 400, "TOOL_ERROR", result)
    if isinstance(result.get("structuredContent"), Mapping):
        return dict(result["structuredContent"])
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    raise HelmswapApiError(f"HelmSwap {name} returned no structured result", 502, "NO_RESULT", result)


def trending_tokens(api: "HelmswapApi", chain: str | None = None, feed: str | None = None, limit: int | None = None) -> dict[str, Any]:
    """Live trending / new / gainers / losers / (Solana) final-stretch and migrated tokens. Read-only, no key."""
    args: dict[str, Any] = {}
    if chain:
        c = str(chain).strip().lower()
        c = _SLUG_BY_ID.get(c, c)
        if c not in TRENDING_CHAINS:
            raise HelmswapApiError(f"chain must be one of {', '.join(TRENDING_CHAINS)}.", 400, "BAD_CHAIN")
        args["chain"] = c
    if feed:
        if feed not in TRENDING_FEEDS:
            raise HelmswapApiError(f"feed must be one of {', '.join(TRENDING_FEEDS)}.", 400, "BAD_FEED")
        if feed in ("final-stretch", "migrated") and args.get("chain", "solana") != "solana":
            raise HelmswapApiError(f"feed '{feed}' is Solana only.", 400, "BAD_FEED")
        args["feed"] = feed
    if limit is not None:
        n = int(limit)
        if n < 1 or n > 20:
            raise HelmswapApiError("limit must be 1 to 20.", 400, "BAD_LIMIT")
        args["limit"] = n
    out = _mcp_tool(api, "get_trending_tokens", args)
    items = out.get("items") if isinstance(out.get("items"), list) else []
    for it in items:
        if isinstance(it, dict) and not it.get("openInHelmSwapUrl") and isinstance(it.get("address"), str):
            it["openInHelmSwapUrl"] = open_in_helmswap_url(it.get("chain") or args.get("chain", "solana"), it["address"])
    out["items"] = items
    return out


def helm_score(
    api: "HelmswapApi",
    address: str,
    chain: str | int | None = None,
    tier: str | None = None,
    wallet_address: str | None = None,
) -> dict[str, Any]:
    """Informational 0-100 Helm Score with telemetry and a live buy quote. Read-only, no key. Adds tokenUrl."""
    address = (address or "").strip()
    if not address:
        raise HelmswapApiError("address (token contract or Solana mint) is required.", 400, "NO_ADDRESS")
    for label, value in (("address", address), ("wallet_address", wallet_address)):
        if looks_like_secret_key(value):
            raise HelmswapApiError(f"{label} looks like a private key or seed phrase. Pass public addresses only; HelmSwap never accepts keys.", 400, "KEY_REFUSED")
    args: dict[str, Any] = {"address": address}
    if chain is not None and str(chain).strip():
        args["chain"] = str(chain).strip().lower()
    if tier:
        if tier not in ("fast", "full"):
            raise HelmswapApiError("tier must be 'fast' or 'full'.", 400, "BAD_TIER")
        args["tier"] = tier
    if wallet_address and wallet_address.strip():
        args["walletAddress"] = wallet_address.strip()
    out = _mcp_tool(api, "get_helm_score", args)
    hs = out.get("helmScore") if isinstance(out.get("helmScore"), Mapping) else {}
    slug = hs.get("chain") or args.get("chain") or ("base" if address.startswith("0x") else "solana")
    token_url = open_in_helmswap_url(slug, hs.get("address") or address)
    out["tokenUrl"] = token_url
    out.setdefault("openInHelmSwapUrl", token_url)
    if not out.get("openInHelmSwapUrl"):
        out["openInHelmSwapUrl"] = token_url
    return out
