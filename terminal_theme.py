"""Visual theme for the Streamlit terminal: colourful tabs, buttons, fonts, hero banner. CSS only, no logic touches.
Light theme is kept on purpose (the cards and tables elsewhere in the app set their own light colours).
Use: st.markdown(THEME_CSS, unsafe_allow_html=True) once after the base <style> block; hero_html() for the top banner."""
import html

# one accent per main tab, in tab order (Dashboard, Signals, Option Chain, Paper, History, Backtest, RSI, Live, Pre-Market)
TAB_COLORS = ["#2563eb", "#7c3aed", "#0891b2", "#16a34a", "#d97706", "#db2777", "#dc2626", "#0d9488", "#ea580c"]


def _tab_rules():
    out = []
    for i, c in enumerate(TAB_COLORS, 1):
        out.append(
            f'body [role="tablist"] [role="tab"]:nth-child({i}){{--tc:{c} !important;}}'
        )
    return "\n".join(out)


THEME_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;600;700&display=swap');

:root { --ui-font:'Inter',-apple-system,'Segoe UI',Roboto,sans-serif; --num-font:'JetBrains Mono',ui-monospace,Menlo,Consolas,monospace;
        --g1:#2563eb; --g2:#7c3aed; --up:#0f8a3c; --dn:#c62828; }

/* ---------- fonts ---------- */
html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stSidebar"], button, input, textarea, select,
[data-testid="stMarkdownContainer"], [data-testid="stWidgetLabel"] { font-family: var(--ui-font) !important; }
.term, .term *, [data-testid="stMetricValue"], [data-testid="stDataFrame"], table.oc-chain, .profit-positive, .profit-negative,
code { font-family: var(--num-font) !important; font-variant-numeric: tabular-nums; }
h1, h2, h3 { font-weight: 800 !important; letter-spacing: -.01em; }
h2 { border-left: 5px solid var(--g1); padding-left: 10px; }
h3 { border-left: 4px solid var(--g2); padding-left: 9px; }

/* ---------- page background ---------- */
.stApp { background: linear-gradient(180deg, #f4f7fd 0%, #eef2fa 100%); }

/* ---------- hero banner ---------- */
.hero { display:flex; align-items:center; justify-content:space-between; gap:16px; flex-wrap:wrap;
  background: linear-gradient(110deg, #1e3a8a 0%, #2563eb 40%, #7c3aed 100%); color:#fff; border-radius:14px;
  padding:14px 22px; margin:0 0 14px; box-shadow:0 6px 20px rgba(37,99,235,.28); }
.hero .ttl { font-size:22px; font-weight:800; letter-spacing:.01em; color:#fff; }
.hero .sub { font-size:12px; opacity:.85; margin-top:2px; color:#fff; }
.hero .chips { display:flex; gap:8px; flex-wrap:wrap; }
.hero .chip { background:rgba(255,255,255,.16); border:1px solid rgba(255,255,255,.32); color:#fff; border-radius:999px;
  padding:4px 12px; font-size:12px; font-weight:600; font-family:var(--num-font); backdrop-filter:blur(4px); }
.hero .chip.live::before { content:""; display:inline-block; width:8px; height:8px; border-radius:50%; background:#4ade80; margin-right:6px;
  box-shadow:0 0 0 0 rgba(74,222,128,.7); animation:pulse 1.8s infinite; }
@keyframes pulse { 70% { box-shadow:0 0 0 8px rgba(74,222,128,0); } 100% { box-shadow:0 0 0 0 rgba(74,222,128,0); } }

/* ---------- tabs: coloured pills, active one filled ---------- */
body [role="tablist"] { gap:5px !important; background:#ffffff !important; padding:6px !important; border-radius:14px !important; border:1px solid #d5deea !important;
  box-shadow:0 2px 8px rgba(30,58,138,.06) !important; flex-wrap:wrap !important;}
.stTabs [data-baseweb="tab-highlight"], .stTabs [data-baseweb="tab-border"], [role="tab"] .react-aria-SelectionIndicator { display:none !important; }
body [role="tab"] { cursor:pointer !important; box-shadow:none !important; border-bottom-width:1px !important;}
body [role="tab"] { --tc:#2563eb; height:auto !important; padding:7px 11px !important; border-radius:10px !important; font-weight:600 !important; font-size:13px !important;
  color:var(--tc)  !important; background:color-mix(in srgb, var(--tc) 9%, white) !important; border:1px solid color-mix(in srgb, var(--tc) 25%, white) !important;
  transition:transform .12s ease, box-shadow .12s ease, background .12s ease !important;}
body [role="tab"] p { color:inherit  !important; font-weight:600 !important;}
body [role="tab"]:hover { transform:translateY(-1px) !important; background:color-mix(in srgb, var(--tc) 18%, white) !important;
  box-shadow:0 4px 10px color-mix(in srgb, var(--tc) 28%, transparent) !important;}
body [role="tab"][aria-selected="true"] { color:#fff  !important;
  background:linear-gradient(135deg, var(--tc), color-mix(in srgb, var(--tc) 60%, #000)) !important; border-color:transparent !important;
  box-shadow:0 6px 14px color-mix(in srgb, var(--tc) 40%, transparent) !important;}
body [role="tab"][aria-selected="true"] p { color:#fff  !important;}
@@TABRULES@@

/* ---------- buttons ---------- */
.stButton > button, [data-testid="stBaseButton-primary"], [data-testid="stBaseButton-secondary"], [data-testid="stDownloadButton"] button {
  border-radius:10px; font-weight:700; padding:.5rem 1.1rem; transition:transform .12s ease, box-shadow .12s ease, filter .12s ease; }
.stButton > button:hover, [data-testid="stDownloadButton"] button:hover { transform:translateY(-1px); filter:brightness(1.06); }
.stButton > button:active { transform:translateY(0); }
[data-testid="stBaseButton-primary"] { background:linear-gradient(135deg,#16a34a,#0d9488) !important; color:#fff !important; border:0 !important;
  box-shadow:0 4px 12px rgba(22,163,74,.35); }
[data-testid="stBaseButton-primary"] p { color:#fff !important; }
[data-testid="stBaseButton-primary"]:hover { box-shadow:0 7px 18px rgba(22,163,74,.45); }
[data-testid="stBaseButton-secondary"] { background:linear-gradient(135deg,#eff4ff,#f3edff) !important; color:#3730a3 !important;
  border:1.5px solid #a5b4fc !important; }
[data-testid="stBaseButton-secondary"] p { color:#3730a3 !important; }
[data-testid="stBaseButton-secondary"]:hover { border-color:#6366f1 !important; box-shadow:0 5px 14px rgba(99,102,241,.28); }
[data-testid="stBaseButton-secondary"]:disabled, [data-testid="stBaseButton-primary"]:disabled { filter:grayscale(.7); opacity:.55; box-shadow:none; }
/* destructive-looking actions */
div[class*="st-key-close_"] button, div[class*="st-key-pms_stop"] button, div[class*="st-key-ctx_clear"] button {
  background:linear-gradient(135deg,#fee2e2,#fecaca) !important; border:1.5px solid #f87171 !important; }
div[class*="st-key-close_"] button p, div[class*="st-key-pms_stop"] button p, div[class*="st-key-ctx_clear"] button p { color:#991b1b !important; }

/* ---------- metrics ---------- */
[data-testid="stMetric"] { background:#fff; border:1px solid #d5deea; border-top:4px solid var(--g1); border-radius:12px; padding:10px 14px;
  box-shadow:0 2px 8px rgba(30,58,138,.06); }
[data-testid="stMetricLabel"] p { text-transform:uppercase; letter-spacing:.07em; font-size:11px; font-weight:700; color:#5b6b7f !important; }
[data-testid="stMetricValue"] { font-weight:800; color:#1b2430; }
[data-testid="column"]:nth-child(4n+2) [data-testid="stMetric"] { border-top-color:#7c3aed; }
[data-testid="column"]:nth-child(4n+3) [data-testid="stMetric"] { border-top-color:#0891b2; }
[data-testid="column"]:nth-child(4n+4) [data-testid="stMetric"] { border-top-color:#16a34a; }

/* ---------- radios as pills ---------- */
[data-testid="stRadio"] [role="radiogroup"] { gap:6px; }
body [data-testid="stRadio"] label[data-baseweb="radio"], body [data-testid="stRadioOption"] { background:#fff !important; border:1px solid #c7d2fe !important; border-radius:999px !important;
  padding:3px 14px !important; margin:0 !important; transition:background .12s ease; cursor:pointer; }
[data-testid="stRadio"] label[data-baseweb="radio"]:hover, body [data-testid="stRadioOption"]:hover { background:#eef2ff; }
[data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked), body [data-testid="stRadioOption"][data-selected="true"] {
  background:linear-gradient(135deg,#2563eb,#7c3aed) !important; border-color:transparent; }
[data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked) p, body [data-testid="stRadioOption"][data-selected="true"] p { color:#fff !important; font-weight:700; }
[data-testid="stRadio"] label[data-baseweb="radio"] > div:first-child { display:none; }

/* ---------- sidebar, expanders, tables ---------- */
[data-testid="stSidebar"] { background:linear-gradient(180deg,#eef2ff 0%,#f5f3ff 100%); border-right:3px solid; border-image:linear-gradient(180deg,#2563eb,#7c3aed) 1; }
[data-testid="stExpander"] { background:#fff; border:1px solid #d5deea !important; border-radius:12px; overflow:hidden; }
[data-testid="stExpander"] summary { font-weight:700; }
[data-testid="stExpander"] summary:hover { background:#f1f5ff; }
[data-testid="stDataFrame"] { border-radius:12px; overflow:hidden; box-shadow:0 2px 8px rgba(30,58,138,.06); }
.t-panel { border-radius:12px !important; box-shadow:0 2px 8px rgba(30,58,138,.06); }
.t-head { background:linear-gradient(90deg,#e0e9ff,#efe9ff) !important; }
.t-tile { border-radius:12px !important; border-top:3px solid var(--g1) !important; }
.t-tile:nth-child(4n+2) { border-top-color:#7c3aed !important; }
.t-tile:nth-child(4n+3) { border-top-color:#0891b2 !important; }
.t-tile:nth-child(4n+4) { border-top-color:#16a34a !important; }
.term .up, .profit-positive { color:#0f8a3c; font-weight:700; } .term .dn, .profit-negative { color:#c62828; font-weight:700; }
::selection { background:#c7d2fe; }
</style>
""".replace("@@TABRULES@@", _tab_rules())


def hero_html(title="Rantv Intraday Terminal Pro", subtitle="NSE F&O · Pre-market pivot reversal · Option chain · Paper book", chips=()):
    """Top banner. chips = iterable of (text, is_live) pairs, e.g. [("MARKET OPEN", True), ("09:41:07 IST", False)]."""
    cs = "".join(f"<span class='chip{' live' if live else ''}'>{html.escape(str(t))}</span>" for t, live in chips)
    return (f"<div class='hero'><div><div class='ttl'>{html.escape(title)}</div><div class='sub'>{html.escape(subtitle)}</div></div>"
            f"<div class='chips'>{cs}</div></div>")
