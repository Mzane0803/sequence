import { useCallback, useState } from "react";

const API = import.meta.env?.VITE_SEQUENCE_API_URL || "http://127.0.0.1:8765";
const F = "'Geist', 'Helvetica Neue', -apple-system, sans-serif";
const M = "'SF Mono', 'Cascadia Mono', 'Consolas', monospace";
const c = { bg:"#0a0a0e", sf:"#111116", sr:"#18181f", bd:"#1f1f28", t:"#d4d4dc", t2:"#8a8a98", t3:"#555562", g:"#22c55e", r:"#ef4444", bl:"#3b82f6", am:"#eab308" };

function money(n) {
  if (!Number.isFinite(n)) return "$0";
  if (n >= 1e6) return `$${(n / 1e6).toFixed(1)}M`;
  if (n >= 1000) return `$${(n / 1000).toFixed(0)}K`;
  return `$${n.toFixed(0)}`;
}

function pct(n, d = 1) {
  return `${((Number(n) || 0) * 100).toFixed(d)}%`;
}

export default function Demo() {
  const [markets, setMarkets] = useState([]);
  const [signals, setSignals] = useState([]);
  const [analysis, setAnalysis] = useState(null);
  const [orders, setOrders] = useState([]);
  const [bankroll, setBankroll] = useState(1000);
  const [loading, setLoading] = useState("");
  const [error, setError] = useState("");

  const hdr = { fontSize: 9, fontWeight: 700, fontFamily: M, color: c.t3, letterSpacing: "0.06em", textTransform: "uppercase", padding: "8px 0" };
  const cell = { fontSize: 12, fontFamily: M, fontVariantNumeric: "tabular-nums", padding: "10px 0", borderBottom: `1px solid ${c.bd}` };

  const api = useCallback(async (path, options = {}) => {
    const resp = await fetch(`${API}${path}`, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || `Request failed: ${resp.status}`);
    return data;
  }, []);

  const loadMarkets = useCallback(async () => {
    setLoading("markets");
    setError("");
    setAnalysis(null);
    try {
      const data = await api("/markets?limit=30");
      setMarkets(data.markets || []);
    } catch (e) {
      setError(`Backend unavailable or market fetch failed: ${e.message}`);
    } finally {
      setLoading("");
    }
  }, [api]);

  const loadSignals = useCallback(async () => {
    setLoading("signals");
    setError("");
    try {
      const data = await api("/signals?limit=15");
      setSignals(data.signals || []);
    } catch (e) {
      setError(`Signal scan failed: ${e.message}`);
    } finally {
      setLoading("");
    }
  }, [api]);

  const analyzeMarket = useCallback(async (market) => {
    setLoading(`analysis:${market.id}`);
    setError("");
    try {
      const data = await api("/analyze", { method: "POST", body: JSON.stringify({ market }) });
      setAnalysis(data);
    } catch (e) {
      setError(`Analysis failed: ${e.message}`);
    } finally {
      setLoading("");
    }
  }, [api]);

  const executePaper = useCallback(async (payload) => {
    setLoading("execute");
    setError("");
    try {
      const data = await api("/execute-paper", { method: "POST", body: JSON.stringify(payload) });
      setOrders(data.orders || []);
      setBankroll(data.bankroll);
    } catch (e) {
      setError(`Paper execution failed: ${e.message}`);
    } finally {
      setLoading("");
    }
  }, [api]);

  const executeAnalysis = useCallback(() => {
    if (!analysis?.market || analysis.recommendation === "NO TRADE") return;
    const buyYes = analysis.recommendation === "BUY YES";
    executePaper({
      venue: analysis.market.venue,
      market_id: analysis.market.id,
      question: analysis.market.question,
      side: "BUY",
      outcome: buyYes ? "YES" : "NO",
      price: buyYes ? analysis.market.yes_price : analysis.market.no_price,
      size_usd: Math.min(25, Math.max(5, 1000 * Math.max(analysis.kelly_yes || 0, analysis.kelly_no || 0))),
    });
  }, [analysis, executePaper]);

  return (
    <div style={{ minHeight: "100vh", background: c.bg, color: c.t, fontFamily: F }}>
      <div style={{ maxWidth: 1180, margin: "0 auto", padding: "24px 28px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", gap: 16, alignItems: "center", marginBottom: 24 }}>
          <div>
            <h1 style={{ margin: 0, fontSize: 20, fontWeight: 700 }}>Sequence <span style={{ color: c.t3, fontWeight: 400, fontSize: 14 }}>/ Paper Terminal</span></h1>
            <p style={{ margin: "4px 0 0", fontSize: 12, color: c.t3 }}>Backend-owned data, analysis, signals, risk sizing, and paper execution</p>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <div style={{ fontFamily: M, fontSize: 11, color: c.t2, padding: "7px 10px", border: `1px solid ${c.bd}`, borderRadius: 6 }}>Paper cash {money(bankroll)}</div>
            <button onClick={loadMarkets} disabled={!!loading} style={button(c.bl)}>{loading === "markets" ? "Loading..." : "Markets"}</button>
            <button onClick={loadSignals} disabled={!!loading} style={button(c.am)}>{loading === "signals" ? "Scanning..." : "Signals"}</button>
          </div>
        </div>

        {error && <div style={{ padding: 12, background: c.r+"14", border: `1px solid ${c.r}33`, borderRadius: 6, color: c.r, fontSize: 12, marginBottom: 16 }}>{error}</div>}

        <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1.35fr) minmax(340px, 0.65fr)", gap: 20, alignItems: "start" }}>
          <section>
            <div style={{ display: "grid", gridTemplateColumns: "minmax(280px,1fr) 72px 72px 78px 88px 88px 86px", gap: "0 12px" }}>
              <div style={hdr}>Market</div>
              <div style={{ ...hdr, textAlign: "right" }}>Yes</div>
              <div style={{ ...hdr, textAlign: "right" }}>No</div>
              <div style={{ ...hdr, textAlign: "right" }}>Venue</div>
              <div style={{ ...hdr, textAlign: "right" }}>Vol 24h</div>
              <div style={{ ...hdr, textAlign: "right" }}>Liquidity</div>
              <div style={hdr}></div>
              <div style={{ gridColumn: "1/-1", height: 1, background: c.bd }} />

              {markets.map((m) => (
                <div key={`${m.venue}:${m.id}`} style={{ display: "contents" }}>
                  <div style={{ ...cell, fontFamily: F, color: c.t, lineHeight: 1.4 }}>{m.question}</div>
                  <div style={{ ...cell, color: c.g, textAlign: "right", fontWeight: 700 }}>{(m.yes_price * 100).toFixed(1)}¢</div>
                  <div style={{ ...cell, color: c.r, textAlign: "right" }}>{(m.no_price * 100).toFixed(1)}¢</div>
                  <div style={{ ...cell, color: c.t3, textAlign: "right", fontSize: 10, textTransform: "uppercase" }}>{m.venue.slice(0, 5)}</div>
                  <div style={{ ...cell, color: c.t2, textAlign: "right" }}>{money(m.volume_24h)}</div>
                  <div style={{ ...cell, color: c.t3, textAlign: "right" }}>{money(m.liquidity)}</div>
                  <div style={cell}><button onClick={() => analyzeMarket(m)} disabled={!!loading} style={smallButton(c.bl)}>{loading === `analysis:${m.id}` ? "..." : "Analyze"}</button></div>
                </div>
              ))}
            </div>

            {!markets.length && (
              <div style={{ padding: "72px 0", textAlign: "center", color: c.t3, fontSize: 13 }}>
                Start the local API, then load markets.
              </div>
            )}
          </section>

          <aside style={{ display: "grid", gap: 16 }}>
            <Panel title="Analysis">
              {!analysis && <div style={{ fontSize: 12, color: c.t3 }}>Select a market to estimate probability, edge, EV, and sizing.</div>}
              {analysis && (
                <div>
                  <div style={{ fontSize: 13, fontWeight: 700, lineHeight: 1.4, marginBottom: 12 }}>{analysis.market.question}</div>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 12 }}>
                    <Metric label="Model" value={pct(analysis.probability)} />
                    <Metric label="Edge" value={pct(analysis.edge)} color={Math.abs(analysis.edge) > 0.05 ? c.g : c.t2} />
                    <Metric label="EV YES" value={pct(analysis.ev_yes)} color={analysis.ev_yes > 0 ? c.g : c.r} />
                    <Metric label="EV NO" value={pct(analysis.ev_no)} color={analysis.ev_no > 0 ? c.g : c.r} />
                  </div>
                  <div style={{ fontSize: 12, color: c.t2, lineHeight: 1.55, marginBottom: 10 }}>{analysis.reasoning}</div>
                  <div style={{ fontSize: 11, color: c.t3, lineHeight: 1.5, marginBottom: 12 }}>{analysis.news_summary}</div>
                  <button onClick={executeAnalysis} disabled={loading === "execute" || analysis.recommendation === "NO TRADE"} style={button(analysis.recommendation === "NO TRADE" ? c.t3 : c.g)}>
                    {analysis.recommendation === "NO TRADE" ? "No Trade" : `Paper ${analysis.recommendation}`}
                  </button>
                </div>
              )}
            </Panel>

            <Panel title="Signals">
              {!signals.length && <div style={{ fontSize: 12, color: c.t3 }}>Run a signal scan to rank arbitrage and quant opportunities.</div>}
              {signals.slice(0, 7).map((s) => (
                <div key={`${s.strategy}:${s.market_id}:${s.outcome}`} style={{ padding: "9px 0", borderBottom: `1px solid ${c.bd}` }}>
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8, marginBottom: 5 }}>
                    <span style={{ fontFamily: M, fontSize: 10, color: c.bl }}>{s.strategy}</span>
                    <span style={{ fontFamily: M, fontSize: 10, color: s.ev > 0 ? c.g : c.t3 }}>Score {s.score}</span>
                  </div>
                  <div style={{ fontSize: 12, color: c.t, lineHeight: 1.35, marginBottom: 7 }}>{s.question}</div>
                  <button onClick={() => executePaper({ ...s, size_usd: Math.min(25, s.size_usd || 10), price: s.price })} style={smallButton(c.g)}>
                    Paper {s.side} {s.outcome} {(s.price * 100).toFixed(0)}¢
                  </button>
                </div>
              ))}
            </Panel>

            <Panel title="Paper Orders">
              {!orders.length && <div style={{ fontSize: 12, color: c.t3 }}>Filled paper orders will appear here.</div>}
              {orders.slice().reverse().map((o) => (
                <div key={o.order_id} style={{ fontSize: 11, fontFamily: M, color: c.t2, padding: "7px 0", borderBottom: `1px solid ${c.bd}` }}>
                  {o.outcome} {(o.price * 100).toFixed(0)}¢ / {money(o.size_usd)} / {o.status}
                </div>
              ))}
            </Panel>
          </aside>
        </div>
      </div>

      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Geist:wght@300;400;500;600;700&display=swap');
        * { box-sizing: border-box; }
      `}</style>
    </div>
  );
}

function Panel({ title, children }) {
  return (
    <section style={{ background: c.sf, border: `1px solid ${c.bd}`, borderRadius: 8, padding: 16 }}>
      <div style={{ fontSize: 10, fontFamily: M, color: c.t3, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 12 }}>{title}</div>
      {children}
    </section>
  );
}

function Metric({ label, value, color = c.t }) {
  return (
    <div>
      <div style={{ fontSize: 9, fontFamily: M, color: c.t3, textTransform: "uppercase", marginBottom: 4 }}>{label}</div>
      <div style={{ fontSize: 17, fontFamily: M, fontWeight: 800, color }}>{value}</div>
    </div>
  );
}

function button(color) {
  return {
    border: `1px solid ${color}55`,
    background: `${color}14`,
    color,
    borderRadius: 6,
    padding: "8px 14px",
    fontSize: 12,
    fontWeight: 700,
    cursor: "pointer",
    whiteSpace: "nowrap",
  };
}

function smallButton(color) {
  return { ...button(color), padding: "4px 9px", borderRadius: 4, fontFamily: M, fontSize: 10 };
}
