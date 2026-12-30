# BitHeir Backend

FastAPI simulation engine for BTC collateral, Aave USDC borrowing, and Uniswap liquidity.

This service does not place live trades.

## Local run

1. Copy `.env.example` to `.env`.
2. Set `MONGODB_URI`.
3. Install and start:

```
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

Health check: `http://127.0.0.1:8000/api/health`

## Hosting

Set these environment variables on the host:

- `MONGODB_URI`
- `MONGODB_DB=bitheir`
- `FRONTEND_ORIGIN` = the live frontend URL
- optional: `COINGECKO_API_KEY`, `THE_GRAPH_API_KEY`

Start command:

```
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

Do not commit `.env`.
