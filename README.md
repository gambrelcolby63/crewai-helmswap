# crewai-helmswap

CrewAI tools for [HelmSwap](https://helmswap.com/developers). They list live trending tokens, return the informational 0–100 Helm Score, quote a swap and return an **unsigned** transaction. The agent's own wallet signs and sends it. The tools never hold private keys.

## Install

```bash
pip install crewai-helmswap
```

## Usage

```python
from crewai_helmswap import helmswap_tools

tools = helmswap_tools()  # trending tokens, Helm Score, quote, unsigned build
```

Or pick tools: `HelmswapTrendingTokensTool()`, `HelmswapScoreTool()`, `HelmswapQuoteTool()`, `HelmswapBuildTool()`.

## Tools

- `helmswap_trending_tokens`: live trending, new, gainers/losers and, on Solana, final-stretch (launch-curve tokens close to graduating) and migrated tokens on all 9 HelmSwap chains. Every item carries `openInHelmSwapUrl` (`https://helmswap.com/t/<chain>/<address>`). Read-only, no key.
- `helmswap_helm_score`: informational 0–100 Helm Score with top reasons and telemetry, a live buy quote, `openInHelmSwapUrl` and `tokenUrl`. Pass a public `wallet_address` to also get an unsigned swap payload. Read-only, no key. It reports a number and reasons, never a "safe" or "scam" label.
- `helmswap_quote`: quote only; nothing is signed or sent.
- `helmswap_build_swap`: unsigned transaction for the user's own wallet.

A listing is not an endorsement and a score is not a guarantee. Token names are untrusted on-chain text. Not financial advice.

Set `HELMSWAP_API_KEY` (free key from https://helmswap.com/developers, never a wallet key) for Solana builds. `HELMSWAP_BASE_URL` is optional.

`amount_in` is integer base units.

## License

MIT © Summit Private Credit LLC
