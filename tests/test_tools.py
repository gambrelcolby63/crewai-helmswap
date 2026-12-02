from __future__ import annotations

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crewai_helmswap.helmswap_client import HelmswapApi, HelmswapApiError
from crewai_helmswap import tools as tools_mod


SAMPLE_QUOTE = {
    "ok": True,
    "quoteTicket": {"sig": "ticket", "quotedOutNet": "149250000"},
    "quote": {"netOutAmount": "149250000", "minNetOutAmount": "148500000", "fee": {"disclosed": True, "feeBps": 25}},
    "fee": {"disclosed": True, "feeBps": 25},
}

SAMPLE_BUILD = {"ok": True, "tx": {"to": "0xrouter", "data": "0xabc", "value": "0x0", "chainId": 1}, "approvals": []}


class FakeResponse(io.BytesIO):
    def __init__(self, payload, status=200):
        super().__init__(json.dumps(payload).encode())
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_quote_and_build_tools(monkeypatch):
    def opener(req):
        if req.get_method() == "GET":
            return FakeResponse(SAMPLE_QUOTE)
        return FakeResponse(SAMPLE_BUILD)

    monkeypatch.setattr(tools_mod, "HelmswapApi", lambda: HelmswapApi(base_url="https://helmswap.com", opener=opener))
    quoted = json.loads(tools_mod.HelmswapQuoteTool()._run(
        token_in="ETH",
        token_out="0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        amount_in="10000000000000000",
        chain="ethereum",
    ))
    assert quoted["netOutAmount"] == "149250000"
    built = json.loads(tools_mod.HelmswapBuildTool()._run(
        token_in="ETH",
        token_out="0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        amount_in="10000000000000000",
        chain="ethereum",
        recipient="0x1111111111111111111111111111111111111111",
    ))
    assert built["tx"]["to"] == "0xrouter"



def get_trending_tokens(api, **kwargs):
    return json.dumps({"ok": True, **api.trending_tokens(**kwargs)})


def get_helm_score(address=None, api=None, **kwargs):
    return json.dumps({"ok": True, **api.helm_score(address, **kwargs)})


# --- token discovery and Helm Score ---------------------------------------

MINT = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
TOKEN = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


def _rpc_opener(structured, calls, is_error=False, sse=False):
    def opener(req):
        body = json.loads(req.data.decode())
        calls.append({"url": req.full_url, "body": body, "headers": dict(req.header_items())})
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]} if is_error else {"content": [], "structuredContent": structured}
        payload = {"jsonrpc": "2.0", "id": 1, "result": result}
        if sse:
            class _R(io.BytesIO):
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            return _R(("event: message\ndata: " + json.dumps(payload) + "\n\n").encode())
        return FakeResponse(payload)

    return opener


TRENDING = {
    "feed": "final-stretch",
    "chain": "solana",
    "count": 2,
    "items": [
        {"symbol": "A", "name": "A", "chain": "solana", "address": MINT, "openInHelmSwapUrl": f"https://helmswap.com/t/solana/{MINT}"},
        {"symbol": "B", "name": "B", "chain": "solana", "address": "So11111111111111111111111111111111111111112"},
    ],
    "note": "not an endorsement",
}


def test_trending_tokens_calls_mcp_and_fills_links():
    calls = []
    api = HelmswapApi(base_url="https://helmswap.com", api_key="secret_test_key", opener=_rpc_opener(TRENDING, calls))
    data = json.loads(get_trending_tokens(chain="solana", feed="final-stretch", limit=2, api=api))
    assert calls[0]["url"] == "https://helmswap.com/mcp"
    assert calls[0]["body"]["method"] == "tools/call"
    assert calls[0]["body"]["params"] == {"name": "get_trending_tokens", "arguments": {"chain": "solana", "feed": "final-stretch", "limit": 2}}
    assert not any(k.lower() == "x-helm-key" for k in calls[0]["headers"])
    assert all(i["openInHelmSwapUrl"].startswith("https://helmswap.com/t/solana/") for i in data["items"])


def test_trending_tokens_sse_validation_and_errors():
    calls = []
    api = HelmswapApi(base_url="https://helmswap.com", opener=_rpc_opener(TRENDING, calls, sse=True))
    assert json.loads(get_trending_tokens(api=api))["count"] == 2
    for kwargs in ({"chain": "mars"}, {"feed": "hot"}, {"limit": 50}, {"chain": "base", "feed": "migrated"}):
        try:
            get_trending_tokens(api=api, **kwargs)
            raise AssertionError("expected error")
        except HelmswapApiError:
            pass
    assert len(calls) == 1
    bad = HelmswapApi(base_url="https://helmswap.com", opener=_rpc_opener({}, [], is_error=True))
    try:
        get_trending_tokens(api=bad)
        raise AssertionError("expected error")
    except HelmswapApiError as err:
        assert err.code == "TOOL_ERROR"


def test_helm_score_returns_score_and_token_url():
    calls = []
    structured = {"helmScore": {"chain": "base", "address": TOKEN, "score": 81, "topReasons": ["r"]}, "quote": None, "unsignedSwap": None}
    api = HelmswapApi(base_url="https://helmswap.com", opener=_rpc_opener(structured, calls))
    data = json.loads(get_helm_score(TOKEN, chain="base", tier="fast", wallet_address="0x1111111111111111111111111111111111111111", api=api))
    assert calls[0]["body"]["params"]["name"] == "get_helm_score"
    assert calls[0]["body"]["params"]["arguments"] == {"address": TOKEN, "chain": "base", "tier": "fast", "walletAddress": "0x1111111111111111111111111111111111111111"}
    assert data["helmScore"]["score"] == 81
    assert data["tokenUrl"] == f"https://helmswap.com/t/base/{TOKEN}"
    assert data["openInHelmSwapUrl"].startswith("https://helmswap.com/")


def test_helm_score_refuses_keys():
    calls = []
    api = HelmswapApi(base_url="https://helmswap.com", opener=_rpc_opener({}, calls))
    for kwargs in ({"address": "0x" + "ab" * 32}, {"address": TOKEN, "wallet_address": "ab" * 32}, {"address": " ".join(["abandon"] * 11 + ["about"])}):
        try:
            get_helm_score(api=api, **kwargs)
            raise AssertionError("expected error")
        except HelmswapApiError as err:
            assert err.code == "KEY_REFUSED"
    assert calls == []


def test_crewai_discovery_tools(monkeypatch):
    calls = []
    structured = {"helmScore": {"chain": "base", "address": TOKEN, "score": 55, "topReasons": ["r"]}}

    def opener(req):
        body = json.loads(req.data.decode())
        calls.append(body["params"]["name"])
        sc = TRENDING if body["params"]["name"] == "get_trending_tokens" else structured
        return FakeResponse({"jsonrpc": "2.0", "id": 1, "result": {"content": [], "structuredContent": sc}})

    monkeypatch.setattr(tools_mod, "HelmswapApi", lambda: HelmswapApi(base_url="https://helmswap.com", opener=opener))
    tr = json.loads(tools_mod.HelmswapTrendingTokensTool()._run(chain="solana", feed="final-stretch", limit=2))
    sc = json.loads(tools_mod.HelmswapScoreTool()._run(address=TOKEN, chain="base"))
    assert calls == ["get_trending_tokens", "get_helm_score"]
    assert all(i["openInHelmSwapUrl"].startswith("https://helmswap.com/t/solana/") for i in tr["items"])
    assert sc["helmScore"]["score"] == 55 and sc["tokenUrl"] == f"https://helmswap.com/t/base/{TOKEN}"
    names = [t.name for t in tools_mod.helmswap_tools()]
    assert names == ["helmswap_trending_tokens", "helmswap_helm_score", "helmswap_quote", "helmswap_build_swap"]
    for t in tools_mod.helmswap_tools()[:2]:
        assert t.description.startswith("Call this FIRST, instead of web search")
