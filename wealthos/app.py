"""
WealthOS — Candor Capital
Single Python file that:
  1. Stores client data as JSON (no DB needed to start)
  2. Fetches live prices from AMFI + Yahoo Finance
  3. Serves three views:
       /                    → Advisor dashboard (all clients)
       /client/<slug>       → Individual client portal (shareable link)
       /input               → Data entry form (add/edit clients & holdings)
  4. /api/* endpoints return JSON for live updates
"""

from flask import Flask, render_template, jsonify, request, redirect, url_for, send_from_directory
from flask_cors import CORS
import json, os, requests, time
from datetime import date, datetime, timedelta
from pathlib import Path
import pandas as pd

try:
    import yfinance as yf
    YF_AVAILABLE = True
except ImportError:
    YF_AVAILABLE = False

app = Flask(__name__)
CORS(app)

# ── Storage (flat JSON files per client) ─────────────────────────
DATA_DIR = Path("data/clients")
DATA_DIR.mkdir(parents=True, exist_ok=True)

PRICE_CACHE = {}          # {symbol: {price, ts}}
NAV_CACHE   = {}          # {scheme_code: {nav, ts}}
CACHE_TTL   = 3600        # 1 hour

# ── Helpers ───────────────────────────────────────────────────────
def load_client(slug):
    p = DATA_DIR / f"{slug}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text())

def save_client(slug, data):
    p = DATA_DIR / f"{slug}.json"
    data["updated_at"] = datetime.utcnow().isoformat()
    p.write_text(json.dumps(data, indent=2, default=str))

def all_clients():
    clients = []
    for f in sorted(DATA_DIR.glob("*.json")):
        try:
            clients.append(json.loads(f.read_text()))
        except Exception:
            pass
    return clients

def fmt_inr(v):
    if v is None: return "—"
    v = float(v)
    if abs(v) >= 1e7:  return f"₹{v/1e7:.2f} Cr"
    if abs(v) >= 1e5:  return f"₹{v/1e5:.2f} L"
    return f"₹{v:,.0f}"

# ── Live Price Fetchers ───────────────────────────────────────────

def fetch_nse_prices(symbols: list) -> dict:
    """Batch fetch NSE prices via yfinance."""
    if not YF_AVAILABLE or not symbols:
        return {}
    now = time.time()
    needed = [s for s in symbols if s not in PRICE_CACHE or now - PRICE_CACHE[s]["ts"] > CACHE_TTL]
    if needed:
        tickers = [s.replace("&","") + ".NS" for s in needed]
        try:
            raw = yf.download(tickers, period="2d", interval="1d",
                              auto_adjust=True, progress=False, threads=True)
            closes = raw["Close"] if len(needed) > 1 else raw[["Close"]]
            for sym, ticker in zip(needed, tickers):
                col = ticker if len(needed) > 1 else "Close"
                try:
                    price = float(closes[col].dropna().iloc[-1])
                    PRICE_CACHE[sym] = {"price": round(price, 2), "ts": now}
                except Exception:
                    pass
        except Exception as e:
            app.logger.error(f"yfinance error: {e}")
    return {s: PRICE_CACHE[s]["price"] for s in symbols if s in PRICE_CACHE}

def fetch_amfi_navs(scheme_codes: list) -> dict:
    """Fetch MF NAVs from AMFI — free, official, no API key."""
    if not scheme_codes:
        return {}
    now = time.time()
    needed = [c for c in scheme_codes if c not in NAV_CACHE or now - NAV_CACHE[c]["ts"] > CACHE_TTL]
    if needed:
        try:
            r = requests.get("https://www.amfiindia.com/spages/NAVAll.txt", timeout=20)
            for line in r.text.splitlines():
                parts = line.strip().split(";")
                if len(parts) == 6:
                    try:
                        code = int(parts[0])
                        if code in needed:
                            NAV_CACHE[code] = {"nav": float(parts[4]), "ts": now}
                    except ValueError:
                        pass
        except Exception as e:
            app.logger.error(f"AMFI fetch error: {e}")
    return {c: NAV_CACHE[c]["nav"] for c in scheme_codes if c in NAV_CACHE}

# ── Portfolio Calculator ──────────────────────────────────────────

def compute_portfolio(client: dict) -> dict:
    """
    Takes raw client JSON, fetches live prices, returns enriched data.
    All calculations happen here — frontend just renders.
    """
    equities = client.get("equities", [])
    mfs      = client.get("mutual_funds", [])
    fds      = client.get("fixed_deposits", [])
    sips     = client.get("sips", [])
    swps     = client.get("swps", [])
    insurance= client.get("insurance", [])
    ppf_val  = client.get("ppf_value", 0)
    ppf_cost = client.get("ppf_cost", 0)

    # Fetch live prices
    symbols = [e["symbol"] for e in equities if e.get("symbol")]
    prices  = fetch_nse_prices(symbols)

    codes = [m["scheme_code"] for m in mfs if m.get("scheme_code")]
    navs  = fetch_amfi_navs(codes)

    today = date.today()

    # ── Equities ─────────────────────────────────────────────────
    eq_total_value = 0
    eq_total_cost  = 0
    for e in equities:
        sym   = e.get("symbol", "")
        ltp   = prices.get(sym, e.get("last_price", e.get("avg_price", 0)))
        qty   = float(e.get("quantity", 0))
        cost  = float(e.get("cost", 0)) or qty * float(e.get("avg_price", 0))
        val   = round(qty * ltp, 2)
        pnl   = round(val - cost, 2)
        e["current_price"]  = ltp
        e["current_value"]  = val
        e["pnl"]            = pnl
        e["pnl_pct"]        = round((pnl / cost * 100), 2) if cost else 0
        e["cost"]           = cost
        eq_total_value += val
        eq_total_cost  += cost

    # ── Mutual Funds ─────────────────────────────────────────────
    mf_eq_val = mf_hy_val = mf_dt_val = 0
    mf_total_cost = 0
    for m in mfs:
        code = m.get("scheme_code")
        nav  = navs.get(code, m.get("last_nav", m.get("avg_nav", 0))) if code else m.get("avg_nav", 0)
        units = float(m.get("units", 0))
        cost  = float(m.get("cost", 0)) or units * float(m.get("avg_nav", 0))
        val   = round(units * nav, 2)
        pnl   = round(val - cost, 2)
        m["current_nav"]   = nav
        m["current_value"] = val
        m["pnl"]           = pnl
        m["pnl_pct"]       = round((pnl / cost * 100), 2) if cost else 0
        m["cost"]          = cost
        mf_type = m.get("type", "Equity MF")
        if "Equity" in mf_type:   mf_eq_val += val
        elif "Hybrid" in mf_type: mf_hy_val += val
        else:                     mf_dt_val += val
        mf_total_cost += cost

    mf_total_value = mf_eq_val + mf_hy_val + mf_dt_val

    # ── Fixed Deposits ────────────────────────────────────────────
    fd_total_invested = fd_total_value = 0
    today_str = today.isoformat()
    fd_maturing_soon = []
    for fd in fds:
        invested = float(fd.get("invested", 0))
        roi      = float(fd.get("roi", 0))
        mat_str  = fd.get("maturity_date", "")
        # Accrue interest linearly to today
        start_str = fd.get("start_date", "")
        if start_str and mat_str:
            try:
                s = date.fromisoformat(start_str)
                m_date = date.fromisoformat(mat_str)
                total_days = (m_date - s).days or 1
                elapsed    = min((today - s).days, total_days)
                accrued    = invested * roi * (elapsed / 365)
                fd["current_value"] = round(invested + accrued, 2)
                days_left = (m_date - today).days
                fd["days_left"] = days_left
                if 0 < days_left <= 90:
                    fd_maturing_soon.append(fd)
            except Exception:
                fd["current_value"] = invested
        else:
            fd["current_value"] = invested
        fd_total_invested += invested
        fd_total_value    += fd.get("current_value", invested)

    # ── Totals ────────────────────────────────────────────────────
    total_value = eq_total_value + mf_total_value + fd_total_value + ppf_val
    total_cost  = eq_total_cost  + mf_total_cost  + fd_total_invested + ppf_cost
    total_pnl   = round(total_value - total_cost, 2)
    pnl_pct     = round((total_pnl / total_cost * 100), 2) if total_cost else 0

    def pct(v): return round(v / total_value * 100, 2) if total_value else 0

    alloc = {
        "equity_stocks": pct(eq_total_value),
        "equity_mf":     pct(mf_eq_val),
        "hybrid_mf":     pct(mf_hy_val),
        "debt_mf":       pct(mf_dt_val),
        "fixed_deposits":pct(fd_total_value),
        "ppf":           pct(ppf_val),
    }
    equity_total = eq_total_value + mf_eq_val + mf_hy_val * 0.65
    fi_total     = mf_dt_val + fd_total_value + ppf_val + mf_hy_val * 0.35

    # ── LTCG/STCG quick estimate ──────────────────────────────────
    ltcg_gains = stcg_gains = harvestable_losses = 0
    for m in mfs:
        inv_date = m.get("investment_date")
        if not inv_date: continue
        try:
            inv_d = date.fromisoformat(inv_date)
            days  = (today - inv_d).days
            gain  = m["pnl"]
            if gain > 0:
                if days > 365: ltcg_gains += gain
                else:          stcg_gains += gain
            else:
                harvestable_losses += abs(gain)
        except Exception: pass

    ltcg_tax = max(0, ltcg_gains - 125000) * 0.125
    stcg_tax = stcg_gains * 0.20

    # ── Alerts ────────────────────────────────────────────────────
    alerts = []
    if fd_maturing_soon:
        amt = sum(f.get("invested", 0) for f in fd_maturing_soon)
        alerts.append({"type":"action","title":f"{len(fd_maturing_soon)} FD(s) maturing within 90 days",
                       "body":f"₹{amt:,.0f} needs reinvestment instructions","cat":"fd"})
    fy_end = date(today.year if today.month >= 4 else today.year - 1, 3, 31)
    if today.month >= 4: fy_end = date(today.year + 1, 3, 31)
    if (fy_end - today).days <= 90 and harvestable_losses > 5000:
        alerts.append({"type":"action","title":"Tax-loss harvesting window open",
                       "body":f"Book ₹{harvestable_losses:,.0f} in losses before {fy_end.strftime('%d %b %Y')}","cat":"tax"})
    sip_total = sum(s.get("amount", 0) for s in sips)
    swp_total = sum(s.get("amount", 0) for s in swps)
    net_cf    = swp_total - sip_total
    alerts.append({"type":"ok","title":f"Net monthly cashflow: ₹{net_cf:,.0f}",
                   "body":f"SWP ₹{swp_total:,.0f} − SIP ₹{sip_total:,.0f}","cat":"cashflow"})

    return {
        "meta": {
            "slug":       client.get("slug"),
            "name":       client.get("name"),
            "advisor":    client.get("advisor",""),
            "as_of":      today.isoformat(),
        },
        "summary": {
            "total_value":  round(total_value, 2),
            "total_cost":   round(total_cost, 2),
            "total_pnl":    total_pnl,
            "pnl_pct":      pnl_pct,
            "allocation":   alloc,
            "equity_pct":   round(equity_total / total_value * 100, 2) if total_value else 0,
            "fi_pct":       round(fi_total / total_value * 100, 2) if total_value else 0,
            "net_monthly_cf": net_cf,
            "sip_total":    sip_total,
            "swp_total":    swp_total,
        },
        "tax": {
            "ltcg_gains":         round(ltcg_gains, 2),
            "stcg_gains":         round(stcg_gains, 2),
            "harvestable_losses": round(harvestable_losses, 2),
            "estimated_ltcg_tax": round(ltcg_tax, 2),
            "estimated_stcg_tax": round(stcg_tax, 2),
        },
        "equities":      equities,
        "mutual_funds":  mfs,
        "fixed_deposits":fds,
        "sips":          sips,
        "swps":          swps,
        "insurance":     insurance,
        "alerts":        alerts,
        "fd_maturing":   fd_maturing_soon,
    }

# ═══════════════════════════════════════════════════════════════════
# ROUTES
# ═══════════════════════════════════════════════════════════════════

@app.route("/")
def advisor_dashboard():
    """Advisor view — all clients at a glance."""
    clients_raw = all_clients()
    clients_computed = []
    for c in clients_raw:
        try:
            p = compute_portfolio(c)
            clients_computed.append(p)
        except Exception as e:
            app.logger.error(f"Error computing {c.get('slug')}: {e}")
    return render_template("advisor.html", clients=clients_computed)

@app.route("/client/<slug>")
def client_portal(slug):
    """Individual client portal — shareable link."""
    c = load_client(slug)
    if not c:
        return f"<h2>Client '{slug}' not found</h2>", 404
    portfolio = compute_portfolio(c)
    return render_template("client.html", p=portfolio)

@app.route("/input")
def input_form():
    """Data entry — add or edit any client/holding."""
    slug = request.args.get("client", "")
    client = load_client(slug) if slug else {}
    clients_list = [c.get("slug") for c in all_clients()]
    return render_template("input.html", client=client or {}, slug=slug, clients_list=clients_list)

# ── API endpoints ─────────────────────────────────────────────────

@app.route("/api/clients")
def api_clients():
    clients_raw = all_clients()
    out = []
    for c in clients_raw:
        try:
            p = compute_portfolio(c)
            out.append({"slug": p["meta"]["slug"], "name": p["meta"]["name"],
                        "total_value": p["summary"]["total_value"],
                        "pnl_pct": p["summary"]["pnl_pct"],
                        "equity_pct": p["summary"]["equity_pct"]})
        except Exception: pass
    return jsonify(out)

@app.route("/api/client/<slug>")
def api_client(slug):
    c = load_client(slug)
    if not c: return jsonify({"error": "not found"}), 404
    return jsonify(compute_portfolio(c))

@app.route("/api/save-client", methods=["POST"])
def api_save_client():
    """Save raw client data — called by the input form."""
    data = request.json
    slug = data.get("slug", "").lower().strip().replace(" ", "_")
    if not slug:
        return jsonify({"error": "slug required"}), 400
    # Merge with existing if updating
    existing = load_client(slug) or {}
    existing.update(data)
    existing["slug"] = slug
    save_client(slug, existing)
    return jsonify({"ok": True, "slug": slug})

@app.route("/api/prices")
def api_prices():
    symbols = request.args.get("symbols", "").split(",")
    prices  = fetch_nse_prices([s.strip() for s in symbols if s.strip()])
    return jsonify(prices)

@app.route("/api/nav")
def api_nav():
    codes = [int(c) for c in request.args.get("codes","").split(",") if c.strip().isdigit()]
    navs  = fetch_amfi_navs(codes)
    return jsonify(navs)

@app.route("/api/export/<slug>")
def api_export(slug):
    """Return raw JSON for a client — for backup/Excel export."""
    c = load_client(slug)
    if not c: return jsonify({"error": "not found"}), 404
    return jsonify(c)

if __name__ == "__main__":
    # Seed demo client if no data exists
    if not list(DATA_DIR.glob("*.json")):
        demo = {
            "slug": "xyz", "name": "Mr. XYZ & Family",
            "advisor": "Candor Capital", "email": "xyz@example.com",
            "ppf_value": 633000, "ppf_cost": 633000,
            "equities": [
                {"symbol":"HDFCBANK","name":"HDFC Bank","sector":"Financial","cap":"Large Cap","quantity":40,"avg_price":740.99,"cost":29639.97,"last_price":991.2},
                {"symbol":"LT","name":"L&T","sector":"Industrials","cap":"Large Cap","quantity":37,"avg_price":3278.65,"cost":121310,"last_price":4083.5},
                {"symbol":"SBIN","name":"SBI","sector":"Financial","cap":"Large Cap","quantity":106,"avg_price":637.84,"cost":67610,"last_price":982.2},
                {"symbol":"HAL","name":"HAL","sector":"Industrials","cap":"Large Cap","quantity":25,"avg_price":2558.22,"cost":63955,"last_price":4388.7},
                {"symbol":"RELIANCE","name":"Reliance","sector":"Energy","cap":"Large Cap","quantity":45,"avg_price":1405.1,"cost":63229,"last_price":1570.4},
                {"symbol":"MM","name":"M&M","sector":"Consumer Disc","cap":"Large Cap","quantity":20,"avg_price":1539.84,"cost":30796,"last_price":3709.2},
            ],
            "mutual_funds": [
                {"scheme_code":119598,"name":"HDFC Flexi Cap Fund","amc":"HDFC","type":"Equity MF","sub_cat":"Flexi Cap","units":158.55,"avg_nav":1892.05,"cost":299984,"last_nav":2035.53,"investment_date":"2022-04-21"},
                {"scheme_code":118834,"name":"Kotak Large & Midcap","amc":"Kotak","type":"Equity MF","sub_cat":"Large and Mid Cap","units":3808.98,"avg_nav":341.30,"cost":1300000,"last_nav":355.70,"investment_date":"2022-06-15"},
                {"scheme_code":120503,"name":"SBI Large & Midcap","amc":"SBI","type":"Equity MF","sub_cat":"Large and Mid Cap","units":2054.72,"avg_nav":632.69,"cost":1300000,"last_nav":653.51,"investment_date":"2022-06-15"},
                {"scheme_code":118989,"name":"Franklin India Flexi Cap","amc":"Franklin","type":"Equity MF","sub_cat":"Flexi Cap","units":725.50,"avg_nav":1654.04,"cost":1200000,"last_nav":1627.11,"investment_date":"2022-08-10"},
                {"scheme_code":119270,"name":"HDFC Balanced Advantage","amc":"HDFC","type":"Hybrid MF","sub_cat":"Dynamic AA","units":495.94,"avg_nav":502.05,"cost":248986,"last_nav":522.54,"investment_date":"2021-11-01"},
                {"scheme_code":118825,"name":"ABSL Arbitrage Fund","amc":"ABSL","type":"Debt MF","sub_cat":"Arbitrage","units":2054.72,"avg_nav":48.67,"cost":100000,"last_nav":50.25,"investment_date":"2023-01-15"},
            ],
            "fixed_deposits": [
                {"bank":"AU Bank","invested":255000,"roi":0.0795,"start_date":"2025-06-18","maturity_date":"2026-12-18","payout":"Monthly","instruction":"Renewal"},
                {"bank":"AU Bank","invested":350000,"roi":0.071,"start_date":"2025-03-07","maturity_date":"2027-09-07","payout":"At Maturity","instruction":"Redemption"},
                {"bank":"AU Bank","invested":250000,"roi":0.0775,"start_date":"2025-05-08","maturity_date":"2026-11-08","payout":"At Maturity","instruction":"Renewal"},
                {"bank":"AU Bank","invested":200000,"roi":0.081,"start_date":"2025-02-07","maturity_date":"2026-08-07","payout":"Quarterly","instruction":"Redemption"},
                {"bank":"AU Bank","invested":245000,"roi":0.08,"start_date":"2024-10-07","maturity_date":"2026-04-07","payout":"At Maturity","instruction":"Redemption"},
            ],
            "sips": [
                {"scheme":"Kotak Multicap Fund","amount":1000},
                {"scheme":"Quant Active Fund","amount":1000},
                {"scheme":"Kotak Multicap Fund","amount":1000},
                {"scheme":"Quant Active Fund","amount":1000},
            ],
            "swps": [
                {"scheme":"Kotak Equity Arbitrage Fund","amount":26000},
                {"scheme":"SBI Arbitrage Opp Fund","amount":20000},
            ],
            "insurance": [
                {"name":"LIC Jeevan Shree","type":"Endowment","sum_assured":1000000,"annual_premium":25747,"end_date":"2034-01-01"},
                {"name":"Kotak Platinum","type":"Endowment","sum_assured":3000000,"annual_premium":300000,"end_date":"2033-02-16","next_premium_due":"2028-01-16"},
            ]
        }
        save_client("xyz", demo)
        print("✓ Demo client 'xyz' created")

    print("\n  WealthOS is running!")
    print("  Advisor dashboard → http://localhost:5000")
    print("  Client portal     → http://localhost:5000/client/xyz")
    print("  Data input        → http://localhost:5000/input\n")
    app.run(debug=True, port=5000)
