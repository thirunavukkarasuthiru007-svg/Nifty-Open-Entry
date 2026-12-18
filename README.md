# NIFTY Pre-Open Decision v2

Flask dashboard for Zerodha Kite Connect. Signal-only; no order placement.

## Critical data-source distinction
Kite's standard quote snapshot returns exchange quote timestamp, last trade time, LTP, OHLC and market depth. It does not expose the official NSE pre-open futures Indicative Equilibrium Price (IEP) as a dedicated field. Therefore the app requires a manually entered IEP and timestamp from an authorized NSE source. It rejects the directional signal if the IEP timestamp is missing or older than 90 seconds. Do not replace IEP with futures LTP.

## Setup
- Create a Zerodha Kite Connect app and enable the market-data/historical-data subscription.
- Set `KITE_API_KEY` and `KITE_ACCESS_TOKEN` in Render secrets.
- Kite access tokens expire daily; implement a secure OAuth refresh/login flow for production. Never put API secret or access token in frontend code or GitHub.
- Deploy via Render Blueprint using `render.yaml`.

Kite Connect market-data/historical API information: https://kite.trade/docs/connect/v3/market-quotes/ and https://kite.trade/docs/connect/v3/historical/

## Signal logic
- Previous-day close location value (CLV): upper 30% +1; lower 30% -1.
- Verified IEP above previous high +2; below previous low -2.
- Otherwise gap >= +0.35% +1; <= -0.35% -1.
- Score >=2 CE candidate; <=-2 PE candidate; otherwise NO TRADE.
- Requires a verified IEP timestamp no older than 90 seconds.
- Finds nearest unexpired NIFTY option expiry and nearest ATM strike from live NIFTY spot; fetches CE and PE quotes and depth.
- Rejects a side if quote is stale, bid/ask unavailable, crossed, or spread >2%.

## Risk management
Defaults: 35 premium-point target, 20 premium-point stop, 2% max spread, 90-second quote age. These are research defaults, not a validated strategy. The UI does not calculate rupee risk without lot size and user-defined max-loss budget. Do not interpret target/stop as assured execution.

## Backtest upload
Expected daily CSV headers: `date,open,high,low,close`.
Expected intraday CSV headers: `datetime,open,high,low,close` (volume optional).
The backtest aligns consecutive intraday sessions and uses the first available 5-minute candle's open as an opening-price proxy. This is NOT the official pre-open IEP. It measures index direction only and does not model options, premium target/stop, bid/ask, fills, slippage, expiry, brokerage or taxes. Use historical option OHLC + bid/ask data to validate an actual 35-point option target.

## Important
The app is an experimental decision-support tool, not investment advice. It does not place orders. Validate timestamps, contract expiry, instrument master, market holidays, exchange rules, data permissions, and out-of-sample performance before any live use.
